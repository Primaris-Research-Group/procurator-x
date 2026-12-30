"""PROCURATOR-X project store (X-LAB packet 03, Dec 20 2026).

One long-lived engineering project outlives the BUILD and MASTER jobs that work on it: its owner, policy revisions, goal
revisions, repositories, work items with their dependencies, attempts, decisions, approvals, spend, notes, and the jobs it
links to. Opt-in: nothing in PROCURATOR opens this store unless a caller does, and ordinary builds and master runs never
depend on it. No network listener and standard library only (sqlite3).

How it holds together
  * Every change is a command that becomes ONE event in the append-only events table, in the same SQLite transaction as the
    projection (projects.state), the command record (for repeats), a snapshot every SNAPSHOT_EVERY revisions, and any
    outbound message (the outbox, one idempotency key per delivery). A crash leaves all of it or none of it.
  * Every command names the project revision it expects; a stale one is a Conflict that names the current revision. A
    repeated event id or command id returns the first result and adds nothing; the same id with other content is a Conflict.
  * The state is apply()'s fold of the events (pure). rebuild() replays them from the start or from the last snapshot, and
    verify() checks both against the projection, digest for digest.
  * Dependencies may not form a cycle. An item is ready only when everything it depends on is done; a parked prerequisite
    keeps every descendant blocked (they are never released, unlike the legacy master-run next_without_pick), while an
    independent sibling stays ready.
  * Notes are kept apart from instructions (only the owner writes instructions), each tagged with its source and visibility.
    context_for(role) gives a role only what it may see: 'private' items (assessment data: hidden cases, expected outcomes)
    reach the owner and the grader only, never a builder.
  * Policies and goals are revised, never rewritten: a revision is a new entry and earlier ones stay as they were approved.
  * Archive stops every change but restore; the events stay as the audit trail.

  python3 project_store.py DB show|events|audit|verify PROJECT     (for the operator; an existing store only)
"""
import hashlib
import json
import os
import re
import sqlite3
import sys
import time
import uuid
from contextlib import contextmanager

SCHEMA_VERSION = 2
MIGRATIONS = {
    1: ['CREATE TABLE projects(id TEXT PRIMARY KEY, revision INTEGER NOT NULL, status TEXT NOT NULL, state TEXT NOT NULL, digest TEXT NOT NULL, updated_at TEXT NOT NULL)',
        'CREATE TABLE events(seq INTEGER PRIMARY KEY AUTOINCREMENT, project_id TEXT NOT NULL, revision INTEGER NOT NULL, event_id TEXT NOT NULL UNIQUE, '
        'command_id TEXT, type TEXT NOT NULL, actor TEXT NOT NULL, role TEXT NOT NULL, at TEXT NOT NULL, correlation_id TEXT, payload TEXT NOT NULL, '
        'UNIQUE(project_id, revision))',
        'CREATE TABLE commands(project_id TEXT NOT NULL, command_id TEXT NOT NULL, digest TEXT NOT NULL, result TEXT NOT NULL, PRIMARY KEY(project_id, command_id))',
        'CREATE TABLE snapshots(project_id TEXT NOT NULL, revision INTEGER NOT NULL, state TEXT NOT NULL, digest TEXT NOT NULL, PRIMARY KEY(project_id, revision))'],
    2: ['CREATE TABLE outbox(id INTEGER PRIMARY KEY AUTOINCREMENT, project_id TEXT NOT NULL, event_id TEXT NOT NULL, idempotency_key TEXT NOT NULL UNIQUE, '
        'channel TEXT NOT NULL, payload TEXT NOT NULL, status TEXT NOT NULL DEFAULT \'pending\', attempts INTEGER NOT NULL DEFAULT 0, delivered_at TEXT)',
        'CREATE INDEX events_project ON events(project_id, revision)'],
}
SNAPSHOT_EVERY = 20
ID = re.compile(r'^[a-z0-9][a-z0-9._-]{0,63}$')
JOB_ID = re.compile(r'^[a-f0-9]{16}$')
SHA = re.compile(r'^[0-9a-f]{40}$')
DIGEST = re.compile(r'^[0-9a-f]{16,64}$')
REPO = re.compile(r'^[A-Za-z0-9-]{1,39}/[A-Za-z0-9._-]{1,100}$')
PATH = re.compile(r'^[A-Za-z0-9._/*-]{1,200}$')
BRANCH = re.compile(r'^[A-Za-z0-9._/-]{1,120}$')
ROLES = ('owner', 'controller', 'planner', 'builder', 'scenario_designer', 'reviewer', 'integrator', 'grader')
KINDS = {'planning': 'planner', 'implementation': 'builder', 'scenario_design': 'scenario_designer', 'review': 'reviewer',
         'integration': 'integrator', 'release_approval': 'owner'}
VISIBILITY = ('shared', 'roles', 'private')       # private: assessment data, for the owner and the grader only
PRIVATE_ROLES = ('owner', 'grader')
STATUSES = ('open', 'in_progress', 'parked', 'done', 'cancelled')
OUTCOMES = ('passed', 'failed', 'blocked', 'needs_changes', 'stale', 'cancelled')
# who may issue what (packet 04 adds leases and budgets on top)
WHO = {'project.create': ('owner',), 'policy.revise': ('owner',), 'goal.revise': ('owner',), 'repo.set': ('owner',),
       'lab.register': ('owner', 'controller'),                                     # packet 05: an immutable, canonical lab plan
       'work.add': ('owner', 'controller', 'planner'), 'work.depends': ('owner', 'controller', 'planner'), 'work.assign': ('owner', 'controller'),
       'work.status': ('owner', 'controller', 'planner', 'builder', 'scenario_designer', 'reviewer', 'integrator'),
       'attempt.record': ('controller', 'builder', 'scenario_designer', 'reviewer', 'integrator', 'grader'),
       'job.link': ('owner', 'controller'), 'decision.record': ('owner', 'reviewer', 'controller'), 'approval.record': ('owner',),
       'spend.record': ('controller',), 'note.add': ROLES, 'project.archive': ('owner',), 'project.restore': ('owner',),
       # packet 04: budgets, approvals, leases
       'budget.set': ('owner',), 'project.pause': ('owner', 'controller'), 'project.resume': ('owner',),
       'budget.reserve': ('controller', 'builder', 'scenario_designer', 'reviewer', 'integrator', 'grader', 'planner'),
       'lease.claim': ('controller', 'planner', 'builder', 'scenario_designer', 'reviewer', 'integrator', 'grader'),
       'lease.renew': ('controller', 'planner', 'builder', 'scenario_designer', 'reviewer', 'integrator', 'grader'),
       'lease.complete': ('controller', 'planner', 'builder', 'scenario_designer', 'reviewer', 'integrator', 'grader'),
       'lease.cancel': ('owner', 'controller'), 'lease.expire': ('controller',), 'usage.subscription': ('controller',),
       'budget.release': ('owner', 'controller'),                                  # packet 08: give back an unused reservation
       # packet S06: the last word on a reservation, and on a charge that is late, unknown or contradicted
       'budget.settle': ('owner', 'controller'), 'budget.reconcile': ('owner', 'controller')}
HELD = ('open', 'unsettled', 'unknown')          # a reservation whose unspent part is still held against the ceiling (S06)
PAID = ('api', 'runner', 'storage')              # dollars, against the ceiling; subscription time is counted apart, in minutes
CATEGORIES = PAID + ('cleanup',)
# What each role may do with money and time (the policy may set its own per role: policy.capabilities.<role>)
CAPABILITIES = {'planner': {'max_lease_s': 1800, 'max_reserve_usd': 2.0, 'categories': ['api']},
                'builder': {'max_lease_s': 3600, 'max_reserve_usd': 5.0, 'categories': ['api', 'runner']},
                'scenario_designer': {'max_lease_s': 1800, 'max_reserve_usd': 3.0, 'categories': ['api']},
                'reviewer': {'max_lease_s': 1800, 'max_reserve_usd': 2.0, 'categories': ['api']},
                'integrator': {'max_lease_s': 3600, 'max_reserve_usd': 3.0, 'categories': ['runner', 'storage']},
                'grader': {'max_lease_s': 3600, 'max_reserve_usd': 5.0, 'categories': ['api', 'runner', 'storage']},
                'controller': {'max_lease_s': 7200, 'max_reserve_usd': 50.0, 'categories': list(CATEGORIES)},
                'owner': {'max_lease_s': 7200, 'max_reserve_usd': 0.0, 'categories': []}}


class StoreError(ValueError):
    """A command that is not allowed or not well formed. Nothing was written."""


class Duplicate(Exception):
    """The command repeats what the state already holds (the same receipt again): nothing to write."""


class Conflict(StoreError):
    """A stale expected revision, or an id reused for other content. Nothing was written."""

    def __init__(self, message, current=None):
        super().__init__(message)
        self.current = current


class Stale(Conflict):
    """The expected revision is not the project's revision: read it again and retry (the only conflict worth retrying)."""


def canon(v):
    return json.dumps(v, sort_keys=True, separators=(',', ':'), ensure_ascii=True)


def digest(v):
    return hashlib.sha256(canon(v).encode()).hexdigest()


def _txt(v, name, n, required=True):
    s = ' '.join(str(v if v is not None else '').split())
    if required and not s:
        raise StoreError('%s is required.' % name)
    if len(s) > n:
        raise StoreError('%s is at most %d characters.' % (name, n))
    return s


def _id(v, name):
    if not isinstance(v, str) or not ID.match(v):
        raise StoreError('%s must be 1-64 lowercase letters, digits, dots, underscores or hyphens.' % name)
    return v


def _num(v, name, lo=0.0, hi=1e7):
    if isinstance(v, bool) or not isinstance(v, (int, float)) or not lo <= v <= hi:
        raise StoreError('%s must be a number from %s to %s.' % (name, lo, hi))
    return round(float(v), 6)


def _paths(v, name):
    if v is None:
        return []
    if not isinstance(v, list) or len(v) > 50 or not all(isinstance(p, str) and PATH.match(p) and '..' not in p for p in v):
        raise StoreError('%s must be a list of up to 50 repository paths.' % name)
    return list(v)


# ---------------------------------------------------------------------------------------------------------------- the fold
def empty(project_id):
    return {'id': project_id, 'revision': 0, 'status': 'new', 'owner': None, 'title': '', 'repos': {}, 'policy': None, 'policies': [],
            'goals': {}, 'work': {}, 'attempts': {}, 'decisions': [], 'approvals': [], 'notes': [], 'jobs': {},
            'spend': {'ceiling_usd': None, 'total_usd': 0.0, 'receipts': {}, 'quarantined': []},
            **parts04()}


def parts04():
    """Packet 04's part of a project (also added to a state written before it)."""
    return {'budget': {'cleanup_reserve_usd': 0.0, 'prices': {}, 'max_units': {}}, 'reservations': {}, 'leases': {},
            'holds': {}, 'paused': None, 'subscription_minutes': 0.0}


def _unreconciled(s, key, why, p, at, recorded=None):
    """S06: one charge that somebody has to look at. New work waits until it is reconciled. (Added to a state only when there is one, so
    events written before S06 replay to the state they had.)"""
    was = s['spend'].setdefault('unreconciled', {}).get(key) or {}
    s['spend']['unreconciled'][key] = {'why': why, 'usd': max(p['usd'], was.get('usd') or 0.0) if why == 'disputed' else p.get('usd'), 'recorded_usd': recorded,
                                       'reservation_id': p.get('reservation_id'), 'source': p['source'], 'at': at}


def _charge(s, p, at):
    """One receipt, once: into the total, and off its reservation's hold. A receipt is the reservation's last unless it says more will
    follow (final: false); the last one frees what was not used. A receipt for a reservation that was closed already counts too."""
    s['spend']['receipts'][p['key']] = {'usd': p['usd'], 'source': p['source'], 'work_id': p.get('work_id'), 'at': at,
                                       'reservation_id': p.get('reservation_id')}
    s['spend']['total_usd'] = round(s['spend']['total_usd'] + p['usd'], 6)
    r = (s.get('reservations') or {}).get(p.get('reservation_id') or '')
    if not r:
        return
    r['actual_usd'] = round(r.get('actual_usd', 0.0) + p['usd'], 6)
    r['overrun'] = r['actual_usd'] > r['bound_usd']
    last = p.get('final') is not False
    if r['status'] == 'unknown':
        (s['spend'].get('unreconciled') or {}).pop(p['key'], None)
        r['last'] = bool(r.get('last') or last)
        if not any(u['why'] == 'unknown' and u['reservation_id'] == r['reservation_id'] for u in s['spend']['unreconciled'].values()):
            r['status'] = 'settled' if r.pop('last') else r['was']
            r.pop('was')
    elif r['status'] in HELD:
        r['status'] = 'settled' if last else r['status']
    elif r['status'] in ('released', 'settled_late'):
        r['status'] = 'settled_late'


def apply(state, event):
    """The state after one event. Pure and deterministic: the same events give the same state, digest for digest."""
    s = json.loads(canon(state))
    t, p, at = event['type'], event['payload'], event['at']
    s['revision'] = event['revision']
    if t == 'project.create':
        s.update({'status': 'active', 'owner': p['owner'], 'title': p['title'], 'created_at': at})
        s['spend']['ceiling_usd'] = p.get('spend_ceiling_usd')
        for r in p.get('repos') or []:
            s['repos'][r['repo']] = {'base': r['base'], 'sha': r.get('sha')}
        if p.get('policy') is not None:
            s['policy'] = {'revision': 1, 'rules': p['policy'], 'digest': digest(p['policy'])[:16], 'by': event['actor'], 'at': at}
            s['policies'].append({k: s['policy'][k] for k in ('revision', 'digest', 'by', 'at')})
    elif t == 'policy.revise':
        n = (s['policy'] or {}).get('revision', 0) + 1
        s['policy'] = {'revision': n, 'rules': p['policy'], 'digest': digest(p['policy'])[:16], 'by': event['actor'], 'at': at}
        s['policies'].append({k: s['policy'][k] for k in ('revision', 'digest', 'by', 'at')})
    elif t == 'repo.set':
        s['repos'][p['repo']] = {'base': p['base'], 'sha': p.get('sha')}
    elif t == 'goal.revise':
        g = s['goals'].get(p['goal_id']) or {'history': []}
        rev = {k: p.get(k) for k in ('text', 'plan_digest', 'baselines', 'lab_digest', 'grader_version', 'allowed_paths')}
        rev.update({'revision': len(g['history']) + 1, 'by': event['actor'], 'at': at})
        g['history'].append(rev)
        g.update({k: rev[k] for k in ('text', 'plan_digest', 'baselines', 'lab_digest', 'grader_version', 'allowed_paths', 'revision')})
        s['goals'][p['goal_id']] = g
    elif t == 'work.add':
        it = dict(p['item'])
        it.update({'status': 'open', 'attempts': 0, 'assigned': None, 'added_at': at, 'reason': '', 'generation': 0, 'lease': None})
        s['work'][it['id']] = it
    elif t == 'work.depends':
        s['work'][p['work_id']]['depends'] = list(p['depends'])
    elif t == 'work.assign':
        s['work'][p['work_id']]['assigned'] = {'role': p['role'], 'worker': p['worker'], 'at': at}
    elif t == 'work.status':
        w = s['work'][p['work_id']]
        w['status'], w['reason'] = p['status'], p.get('reason') or ''
    elif t == 'attempt.record':
        s['attempts'][p['attempt_id']] = {k: p.get(k) for k in ('work_id', 'outcome', 'job_id', 'commit', 'cost_usd', 'summary')}
        s['attempts'][p['attempt_id']].update({'by': event['actor'], 'at': at})
        s['work'][p['work_id']]['attempts'] += 1
    elif t == 'job.link':
        s['jobs'][p['job_id']] = {'kind': p['kind'], 'work_id': p.get('work_id'), 'at': at}
    elif t == 'decision.record':
        s['decisions'].append({k: p.get(k) for k in ('decision_id', 'text', 'scope', 'visibility', 'roles', 'source')})
        s['decisions'][-1].update({'by': event['actor'], 'at': at})
    elif t == 'approval.record':
        s['approvals'].append({k: p.get(k) for k in ('approval_id', 'subject', 'digest')})
        s['approvals'][-1].update({'by': event['actor'], 'at': at})
    elif t == 'spend.record':
        if p.get('unknown'):                             # S06: money was spent, how much is not known: the whole rest of the hold stays
            r = s['reservations'][p['reservation_id']]
            if r['status'] != 'unknown':
                r['was'], r['status'] = r['status'] if r['status'] in HELD else 'unsettled', 'unknown'
            _unreconciled(s, p['key'], 'unknown', p, at)
        elif p['key'] in s['spend']['receipts']:
            s['spend']['quarantined'].append({'key': p['key'], 'usd': p['usd'], 'source': p['source'], 'at': at})
            if p.get('disputed'):
                _unreconciled(s, p['key'], 'disputed', p, at, s['spend']['receipts'][p['key']]['usd'])
        else:
            _charge(s, p, at)
            if p.get('late'):
                _unreconciled(s, p['key'], 'late', p, at)
    elif t == 'note.add':
        s['notes'].append({k: p.get(k) for k in ('note_id', 'kind', 'text', 'scope', 'visibility', 'roles', 'source')})
        s['notes'][-1].update({'by': event['actor'], 'at': at})
    elif t == 'project.archive':
        s['status'], s['archived'] = 'archived', {'by': event['actor'], 'at': at, 'reason': p.get('reason') or ''}
    elif t == 'project.restore':
        s['status'] = 'active'
        s.setdefault('restored', []).append({'by': event['actor'], 'at': at, 'reason': p.get('reason') or ''})
    elif t == 'lab.register':
        s.setdefault('labs', {})[p['digest']] = {'digest': p['digest'], 'goal': p['goal'], 'canonical': p['canonical'], 'by': event['actor'], 'at': at}
    elif t in APPLY04:
        for k, v in parts04().items():
            s.setdefault(k, v)
        APPLY04[t](s, p, event)
    else:
        raise StoreError('Unknown event type %s.' % t)
    return s


# ---------------------------------------------------------------------------------------------------------------- reading the state
def has_cycle(work, start=None, depends=None):
    """True when the dependency graph has a cycle (with start's dependencies replaced by depends, when given)."""
    graph = {k: list(v.get('depends') or []) for k, v in work.items()}
    if start is not None:
        graph[start] = list(depends or [])
    seen, stack = set(), set()

    def visit(n):
        if n in stack:
            return True
        if n in seen:
            return False
        seen.add(n)
        stack.add(n)
        bad = any(visit(d) for d in graph.get(n, []))
        stack.discard(n)
        return bad
    return any(visit(n) for n in list(graph))


def readiness(state):
    """{work id: {'state': ready | blocked | in_progress | parked | done | cancelled, 'blocked_by': [...]}}. An item is ready
    only when every dependency is done; blocked_by names the roots that hold it (a parked or unfinished prerequisite)."""
    work, out = state['work'], {}

    def roots(wid, seen):
        found = []
        for d in work[wid].get('depends') or []:
            if d in seen:
                continue
            seen.add(d)
            st = work[d]['status']
            if st == 'done':
                continue
            if st in ('parked', 'cancelled') or all(work[x]['status'] == 'done' for x in work[d].get('depends') or []):
                found.append(d)
            found += roots(d, seen)
        return found
    for wid, w in sorted(work.items()):
        if w['status'] in ('done', 'cancelled', 'parked', 'in_progress'):
            out[wid] = {'state': w['status'], 'blocked_by': []}
            continue
        held = sorted(set(roots(wid, set())))
        out[wid] = {'state': 'blocked' if held else 'ready', 'blocked_by': held}
    return out


def visible(item, role):
    v = item.get('visibility') or 'shared'
    if v == 'private':
        return role in PRIVATE_ROLES
    if v == 'roles':
        return role == 'owner' or role in (item.get('roles') or [])
    return True


def in_scope(item, goal_id, work_id):
    sc = item.get('scope') or 'project'
    return sc == 'project' or (goal_id and sc == 'goal:' + goal_id) or (work_id and sc == 'work:' + work_id)


def context_for(state, role, work_id=None):
    """What one role gets for one work item: the goal and the item's contract, the owner's instructions, and the notes and
    decisions it may see (each tagged with its source and visibility), apart from one another. Private assessment data
    never reaches a builder; items scoped to another goal or work item are left out."""
    if role not in ROLES:
        raise StoreError('Unknown role.')
    w = state['work'].get(work_id) if work_id else None
    if work_id and not w:
        raise StoreError('Unknown work item.')
    gid = (w or {}).get('goal_id')
    g = state['goals'].get(gid) if gid else None
    keep = lambda it: visible(it, role) and in_scope(it, gid, work_id)
    tag = lambda it: {k: it.get(k) for k in ('text', 'source', 'visibility', 'scope', 'by', 'at')}
    out = {'project': {'id': state['id'], 'title': state['title'], 'policy_revision': (state['policy'] or {}).get('revision')},
           'goal': {'id': gid, 'revision': g['revision'], 'text': g['text']} if g else None,
           'work': {k: w.get(k) for k in ('id', 'title', 'kind', 'output_contract', 'read_paths', 'write_paths', 'verification', 'retry_ceiling')} if w else None,
           'instructions': [tag(n) for n in state['notes'] if n['kind'] == 'instruction' and keep(n)],
           'notes': [tag(n) for n in state['notes'] if n['kind'] == 'note' and keep(n)],
           'decisions': [tag(d) for d in state['decisions'] if keep(d)]}
    return out


# ---------------------------------------------------------------------------------------------------------------- checking a command
def check(state, kind, payload, actor, role, now=0):
    """The event payload for one command against the current state, or StoreError. Pure (now: the store's clock, seconds)."""
    if kind not in WHO:
        raise StoreError('Unknown command %s.' % kind)
    if role not in ROLES:
        raise StoreError('Unknown role %s.' % role)
    if role not in WHO[kind]:
        raise StoreError('The %s role may not %s.' % (role, kind))
    _txt(actor, 'actor', 120)
    p = payload if isinstance(payload, dict) else {}
    if kind == 'project.create':
        if state['status'] != 'new':
            raise Conflict('That project already exists.', state['revision'])
        repos = []
        for r in p.get('repos') or []:
            if not isinstance(r, dict) or not REPO.match(str(r.get('repo') or '')) or not BRANCH.match(str(r.get('base') or '')) or '..' in str(r.get('base')):
                raise StoreError('Each repository is {repo: owner/name, base: a branch}.')
            if r.get('sha') is not None and not SHA.match(str(r['sha'])):
                raise StoreError('A repository sha is 40 hex characters.')
            repos.append({'repo': r['repo'], 'base': _txt(r['base'], 'base', 120), 'sha': r.get('sha')})
        ceiling = _num(p['spend_ceiling_usd'], 'spend_ceiling_usd', 0, 100000) if p.get('spend_ceiling_usd') is not None else None
        pol = p.get('policy')
        if pol is not None and (not isinstance(pol, dict) or len(canon(pol)) > 20000):
            raise StoreError('The policy is an object of at most 20,000 characters.')
        return {'owner': _txt(p.get('owner'), 'owner', 120), 'title': _txt(p.get('title'), 'title', 200), 'repos': repos,
                'spend_ceiling_usd': ceiling, 'policy': pol}
    if state['status'] == 'new':
        raise StoreError('No such project.')
    if state['status'] == 'archived' and kind != 'project.restore':
        raise StoreError('The project is archived; restore it first. Nothing was changed.')
    if kind == 'lab.register':
        lab_plan = _lab_plan()
        try:
            res, d = lab_plan.from_canonical(p.get('canonical') if isinstance(p.get('canonical'), str) else '')
        except lab_plan.LabError as e:
            raise StoreError('Lab plan refused: %s' % e)
        if p.get('digest') is not None and p['digest'] != d:
            raise StoreError('Those bytes have digest %s, not %s.' % (d[:16], str(p['digest'])[:16]))
        if d in (state.get('labs') or {}):
            raise Conflict('Lab plan %s is already registered; plans never change, a new plan has a new digest.' % d[:16], state['revision'])
        return {'digest': d, 'goal': res['goal'], 'canonical': p['canonical']}
    if kind in CHECK04:
        st = dict(state)
        for k, v in parts04().items():
            st.setdefault(k, v)
        return CHECK04[kind](st, payload if isinstance(payload, dict) else {}, actor, role, int(now))
    if kind == 'project.restore':
        if state['status'] != 'archived':
            raise StoreError('The project is not archived.')
        return {'reason': _txt(p.get('reason'), 'reason', 500, required=False)}
    if kind == 'project.archive':
        return {'reason': _txt(p.get('reason'), 'reason', 500, required=False)}
    if kind == 'policy.revise':
        pol = p.get('policy')
        if not isinstance(pol, dict) or len(canon(pol)) > 20000:
            raise StoreError('The policy is an object of at most 20,000 characters.')
        if state['policy'] and digest(pol)[:16] == state['policy']['digest']:
            raise StoreError('That is the policy already in force.')
        return {'policy': pol}
    if kind == 'repo.set':
        if not REPO.match(str(p.get('repo') or '')):
            raise StoreError('repo is owner/name.')
        if p.get('sha') is not None and not SHA.match(str(p['sha'])):
            raise StoreError('A repository sha is 40 hex characters.')
        if not BRANCH.match(str(p.get('base') or '')) or '..' in str(p.get('base')):
            raise StoreError('base is a branch name.')
        return {'repo': p['repo'], 'base': p['base'], 'sha': p.get('sha')}
    if kind == 'goal.revise':
        base = {}
        for repo, sha in (p.get('baselines') or {}).items():
            if repo not in state['repos'] or not SHA.match(str(sha)):
                raise StoreError('Baselines are {owner/name: 40-hex sha} for the project\'s repositories.')
            base[repo] = sha
        for k in ('plan_digest', 'lab_digest'):
            if p.get(k) is not None and not DIGEST.match(str(p[k])):
                raise StoreError('%s is 16 to 64 hex characters.' % k)
        lab = (state.get('labs') or {}).get(p.get('lab_digest') or '')
        if p.get('lab_digest') is not None and len(str(p['lab_digest'])) == 64 and (not lab or lab['goal'] != p.get('goal_id')):
            # packet 05: a full digest names a lab plan, so it must be one the controller registered, for this goal. A shorter
            # digest is the earlier free-form label: accepted as before, and no lab can run under it.
            raise StoreError('Lab plan %s is not registered for goal %s: register its canonical bytes (lab.register) first.' % (p['lab_digest'][:16], p.get('goal_id')))
        return {'goal_id': _id(p.get('goal_id'), 'goal_id'), 'text': _txt(p.get('text'), 'text', 4000), 'plan_digest': p.get('plan_digest'),
                'baselines': base, 'lab_digest': p.get('lab_digest'), 'grader_version': _txt(p.get('grader_version'), 'grader_version', 40, required=False) or None,
                'allowed_paths': _paths(p.get('allowed_paths'), 'allowed_paths') or None}
    if kind == 'work.add':
        it = p.get('item') if isinstance(p.get('item'), dict) else {}
        wid = _id(it.get('id'), 'item id')
        if wid in state['work']:
            raise Conflict('Work item %s already exists.' % wid, state['revision'])
        if it.get('kind') not in KINDS:
            raise StoreError('kind is one of %s.' % ', '.join(KINDS))
        gid = it.get('goal_id')
        if gid is not None and gid not in state['goals']:
            raise StoreError('Unknown goal %s.' % gid)
        deps = it.get('depends') or []
        if not isinstance(deps, list) or len(deps) > 30 or any(d not in state['work'] for d in deps):
            raise StoreError('Every dependency must be an existing work item.')
        role_ = it.get('role') or KINDS[it['kind']]
        if role_ not in ROLES:
            raise StoreError('Unknown role %s.' % role_)
        ver = it.get('verification') or []
        if not isinstance(ver, list) or len(ver) > 20 or not all(isinstance(v, str) and 0 < len(v) <= 300 for v in ver):
            raise StoreError('verification is a list of up to 20 requirements.')
        item = {'id': wid, 'goal_id': gid, 'kind': it['kind'], 'title': _txt(it.get('title'), 'title', 200),
                'depends': list(deps), 'output_contract': _txt(it.get('output_contract'), 'output_contract', 2000, required=False),
                'read_paths': _paths(it.get('read_paths'), 'read_paths'), 'write_paths': _paths(it.get('write_paths'), 'write_paths'),
                'role': role_, 'retry_ceiling': int(_num(it.get('retry_ceiling', 3), 'retry_ceiling', 0, 20)), 'verification': list(ver)}
        if has_cycle(dict(state['work'], **{wid: item})):
            raise StoreError('That dependency would make a cycle.')
        allowed = (state['goals'].get(gid) or {}).get('allowed_paths') if gid else None
        if allowed and not within(item['write_paths'], allowed):
            raise StoreError('Work item %s would write outside its goal\'s allowed paths (%s).' % (wid, ', '.join(allowed)))
        return {'item': item}
    if kind in ('work.depends', 'work.assign', 'work.status'):
        wid = p.get('work_id')
        if wid not in state['work']:
            raise StoreError('Unknown work item.')
        w = state['work'][wid]
        if kind == 'work.depends':
            deps = p.get('depends') or []
            if not isinstance(deps, list) or any(d not in state['work'] for d in deps) or wid in deps:
                raise StoreError('Every dependency must be another existing work item.')
            if has_cycle(state['work'], wid, deps):
                raise StoreError('That dependency would make a cycle.')
            return {'work_id': wid, 'depends': list(deps)}
        if kind == 'work.assign':
            if p.get('role') not in ROLES:
                raise StoreError('Unknown role.')
            return {'work_id': wid, 'role': p['role'], 'worker': _txt(p.get('worker'), 'worker', 120)}
        new = p.get('status')
        if new not in STATUSES:
            raise StoreError('status is one of %s.' % ', '.join(STATUSES))
        if w['status'] in ('done', 'cancelled'):
            raise StoreError('Work item %s is %s; add a new item instead.' % (wid, w['status']))
        if new in ('in_progress', 'done') and readiness(state)[wid]['state'] == 'blocked':
            raise StoreError('Work item %s is blocked by %s.' % (wid, ', '.join(readiness(state)[wid]['blocked_by'])))
        if role not in ('owner', 'controller') and (w['assigned'] or {}).get('worker') != actor:
            raise StoreError('Only the worker assigned to %s may change it.' % wid)
        if role not in ('owner', 'controller') and w.get('generation') and not holds_lease(state, wid, actor, now):
            raise Conflict('%s has no live lease on %s: it no longer has write authority.' % (actor, wid))
        return {'work_id': wid, 'status': new, 'reason': _txt(p.get('reason'), 'reason', 1000, required=new == 'parked')}
    if kind == 'attempt.record':
        wid = p.get('work_id')
        if wid not in state['work']:
            raise StoreError('Unknown work item.')
        if role != 'controller' and (state['work'][wid]['assigned'] or {}).get('worker') != actor:
            raise StoreError('Only the worker assigned to %s may record its attempts.' % wid)
        if role != 'controller' and state['work'][wid].get('generation') and not holds_lease(state, wid, actor, now):
            raise Conflict('%s has no live lease on %s: it no longer has write authority.' % (actor, wid))
        aid = _id(p.get('attempt_id'), 'attempt_id')
        if aid in state['attempts']:
            raise Conflict('Attempt %s is already recorded.' % aid, state['revision'])
        if p.get('outcome') not in OUTCOMES:
            raise StoreError('outcome is one of %s.' % ', '.join(OUTCOMES))
        if p.get('job_id') is not None and not JOB_ID.match(str(p['job_id'])):
            raise StoreError('job_id is 16 hex characters.')
        if p.get('commit') is not None and not SHA.match(str(p['commit'])):
            raise StoreError('commit is 40 hex characters.')
        return {'attempt_id': aid, 'work_id': wid, 'outcome': p['outcome'], 'job_id': p.get('job_id'), 'commit': p.get('commit'),
                'cost_usd': _num(p.get('cost_usd', 0), 'cost_usd', 0, 10000), 'summary': _txt(p.get('summary'), 'summary', 2000, required=False)}
    if kind == 'job.link':
        if not JOB_ID.match(str(p.get('job_id') or '')) or p.get('kind') not in ('build', 'master'):
            raise StoreError('A link is {job_id: 16 hex, kind: build or master}.')
        if p.get('work_id') is not None and p['work_id'] not in state['work']:
            raise StoreError('Unknown work item.')
        return {'job_id': p['job_id'], 'kind': p['kind'], 'work_id': p.get('work_id')}
    if kind in ('decision.record', 'note.add'):
        vis = p.get('visibility') or 'shared'
        if vis not in VISIBILITY:
            raise StoreError('visibility is one of %s.' % ', '.join(VISIBILITY))
        roles = p.get('roles') or []
        if vis == 'roles' and (not isinstance(roles, list) or not roles or any(r not in ROLES for r in roles)):
            raise StoreError('visibility "roles" needs the roles that may see it.')
        if vis == 'private' and role not in PRIVATE_ROLES:
            raise StoreError('Only the owner or the grader adds private assessment data.')
        scope = p.get('scope') or 'project'
        if not isinstance(scope, str) or not (scope == 'project' or (scope.startswith('goal:') and scope[5:] in state['goals']) or (scope.startswith('work:') and scope[5:] in state['work'])):
            raise StoreError('scope is project, goal:<id> or work:<id> of this project.')
        out = {'text': _txt(p.get('text'), 'text', 4000), 'scope': scope, 'visibility': vis, 'roles': list(roles) if vis == 'roles' else [],
               'source': _txt(p.get('source') or role, 'source', 120)}
        if kind == 'decision.record':
            did = _id(p.get('decision_id'), 'decision_id')
            if any(d['decision_id'] == did for d in state['decisions']):
                raise Conflict('Decision %s is already recorded; a change is a new decision.' % did, state['revision'])
            return dict(out, decision_id=did)
        nk = p.get('kind') or 'note'
        if nk not in ('note', 'instruction'):
            raise StoreError('A note\'s kind is note or instruction.')
        if nk == 'instruction' and role != 'owner':
            raise StoreError('Only the owner writes instructions; anything else is a note.')
        nid = _id(p.get('note_id'), 'note_id')
        if any(n['note_id'] == nid for n in state['notes']):
            raise Conflict('Note %s already exists.' % nid, state['revision'])
        return dict(out, note_id=nid, kind=nk)
    if kind == 'approval.record':
        if not DIGEST.match(str(p.get('digest') or '')):
            raise StoreError('An approval is bound to a digest (16 to 64 hex characters).')
        aid = _id(p.get('approval_id'), 'approval_id')
        if any(a['approval_id'] == aid for a in state['approvals']):
            raise Conflict('Approval %s is already recorded.' % aid, state['revision'])
        return {'approval_id': aid, 'subject': _txt(p.get('subject'), 'subject', 300), 'digest': p['digest']}
    if kind == 'spend.record':
        key = _txt(p.get('key'), 'key', 120)
        if p.get('work_id') is not None and p['work_id'] not in state['work']:
            raise StoreError('Unknown work item.')
        unknown = p.get('unknown') is True               # S06: a call was made and its price never came (a timeout, a lost answer)
        out = {'key': key, 'usd': None if unknown else _num(p.get('usd'), 'usd', 0, 10000), 'source': _txt(p.get('source'), 'source', 60), 'work_id': p.get('work_id')}
        r, wait = None, (state['spend'].get('unreconciled') or {}).get(key) or {}
        if wait.get('why') == 'unknown':                # the amount of a charge that was waiting for it: the same reservation, said or not
            if p.get('reservation_id') not in (None, wait['reservation_id']):
                raise StoreError('Charge %s belongs to reservation %s.' % (key, wait['reservation_id']))
            p = dict(p, reservation_id=wait['reservation_id'])
        if p.get('reservation_id') is not None:
            if p['reservation_id'] not in (state.get('reservations') or {}):
                raise StoreError('Unknown reservation %s.' % p['reservation_id'])
            out['reservation_id'] = p['reservation_id']
            r = state['reservations'][p['reservation_id']]
        if p.get('final') not in (None, True, False):
            raise StoreError('final is true (the last receipt of its reservation) or false (more will follow).')
        had = state['spend']['receipts'].get(key)
        if unknown:
            if r is None:
                raise StoreError('A charge of an unknown amount names its reservation: nothing else bounds it.')
            if had or key in (state['spend'].get('unreconciled') or {}):
                raise Duplicate()                       # its amount is known by now, or it is waiting already
            return dict(out, unknown=True)
        if had and all(had.get(k) == out.get(k) for k in ('usd', 'source', 'work_id', 'reservation_id')):
            raise Duplicate()                           # the same receipt again: counted once
        if had:
            return dict(out, disputed=True)             # a different receipt under a key already used is quarantined (apply), and to be looked at
        if r is not None and p.get('final') is False:
            out['final'] = False
        if r is not None and r['status'] not in HELD and out['usd'] > 0:
            out['late'] = True                          # its money was given back already: counted all the same, and to be looked at
        return out
    raise StoreError('Unknown command %s.' % kind)


# ---------------------------------------------------------------------------------------------------------------- packet 04
# Budgets, approvals and leases. Money is reserved at its upper bound before work starts (api, runner and storage, priced by
# the owner's price table; subscription time is counted apart, in minutes); a reservation that cannot be bounded or priced
# puts the work item on hold instead of dispatching it. A cleanup reserve is kept back for cleanup only. Work is done under a
# lease: one live lease per work item, with a generation that only grows and an explicit deadline; a worker whose lease
# expired or was replaced cannot renew it, complete it or spend under it. A claim needs the owner's approval of the goal's
# current binding (base shas, allowed paths, limits, lab and evaluation policy versions): a change to any of them needs a
# new approval. A child lease never gets more than its parent: paths, money, categories and deadline.
def _lab_plan():
    """lab_plan.py beside this file (packet 05), loaded only when a lab plan is registered."""
    if 'lab_plan' not in sys.modules:
        import importlib.util
        spec = importlib.util.spec_from_file_location('lab_plan', os.path.join(os.path.dirname(os.path.abspath(__file__)), 'lab_plan.py'))
        mod = importlib.util.module_from_spec(spec)
        sys.modules['lab_plan'] = mod
        spec.loader.exec_module(mod)
    return sys.modules['lab_plan']


def within(paths, allowed):
    """Every path in paths is inside one of the allowed paths (prefix by directory; "src/" covers "src/a/")."""
    def inside(p, a):
        a, p = a.rstrip('*'), p.rstrip('*')
        return p == a or p.startswith(a if a.endswith('/') else a + '/') or a == ''
    return all(any(inside(p, a) for a in allowed) for p in paths or [])


def capability(state, role):
    """A role's ceiling: the built-in profile, narrowed (never widened) by the owner's policy rules['capabilities'][role]."""
    caps = dict(CAPABILITIES.get(role) or CAPABILITIES['owner'])
    caps['categories'] = list(caps['categories'])
    own = (((state.get('policy') or {}).get('rules') or {}).get('capabilities') or {}).get(role)
    if isinstance(own, dict):
        for k in ('max_lease_s', 'max_reserve_usd'):
            if isinstance(own.get(k), (int, float)) and not isinstance(own[k], bool) and own[k] >= 0:
                caps[k] = min(caps[k], own[k])
        if isinstance(own.get('categories'), list):
            caps['categories'] = [c for c in caps['categories'] if c in own['categories']]
    return caps


def binding(state, goal_id):
    """What the owner approves for a goal: 32 hex characters over its revision, plan, base shas, allowed paths, lab and
    evaluation policy versions, and the project's limits and policy revision. Any change makes a new binding."""
    g = state['goals'].get(goal_id)
    if not g:
        return None
    b = state.get('budget') or {}
    return digest({'goal': goal_id, 'revision': g.get('revision'), 'plan_digest': g.get('plan_digest'), 'baselines': g.get('baselines') or {},
                   'allowed_paths': g.get('allowed_paths') or [], 'lab_digest': g.get('lab_digest'), 'eval_policy': g.get('grader_version'),
                   'limits': {'ceiling_usd': state['spend'].get('ceiling_usd'), 'cleanup_reserve_usd': b.get('cleanup_reserve_usd', 0.0),
                              'prices': b.get('prices') or {}, 'max_units': b.get('max_units') or {}},
                   'policy_revision': (state.get('policy') or {}).get('revision')})[:32]


def approved(state, goal_id):
    want = binding(state, goal_id)
    return bool(want) and any(a.get('subject') == 'goal:' + goal_id and a.get('digest') == want for a in state['approvals'])


def held(r):
    """What a reservation still holds of the ceiling: its bound less what was charged to it, until it is settled or released (S06)."""
    return max(0.0, round(r['bound_usd'] - r.get('actual_usd', 0.0), 6)) if r['status'] in HELD else 0.0


def unreconciled(state):
    """{key: {why, usd, recorded_usd, reservation_id, ...}}: the charges that are late, unknown or contradicted. New work waits for them."""
    return (state.get('spend') or {}).get('unreconciled') or {}


def _reconcile_first(st):
    u = unreconciled(st)
    if u:
        k = sorted(u)[0]
        raise StoreError('%d charge(s) need a look before new work is dispatched (%s is %s). budget.reconcile settles each.' % (len(u), k, u[k]['why']))


def money(state):
    """{'ceiling', 'spent', 'reserved' (what open reservations still hold, and what contradicted receipts could add), 'available' (for
    work), 'available_cleanup'}. S06: a charge moves money from reserved to spent; only settling or releasing gives any back."""
    ceiling = state['spend'].get('ceiling_usd')
    reserved = round(sum(held(r) for r in state['reservations'].values()) +
                     sum(max(0.0, u['usd'] - u['recorded_usd']) for u in unreconciled(state).values() if u['why'] == 'disputed'), 6)
    spent = state['spend']['total_usd']
    if ceiling is None:
        return {'ceiling': None, 'spent': spent, 'reserved': reserved, 'available': 0.0, 'available_cleanup': 0.0}
    left = round(ceiling - spent - reserved, 6)
    return {'ceiling': ceiling, 'spent': spent, 'reserved': reserved, 'available': round(left - state['budget'].get('cleanup_reserve_usd', 0.0), 6),
            'available_cleanup': left}


def holds_lease(state, work_id, actor, now):
    """Packet 04: once a work item has had a lease, only the worker of its live lease writes to it."""
    l = (state.get('leases') or {}).get(state['work'][work_id].get('lease') or '')
    return bool(l) and l['status'] == 'active' and l['deadline'] >= now and l['worker'] == actor


def live_lease(state, work_id, now):
    w = state['work'][work_id]
    l = state['leases'].get(w.get('lease') or '')
    return l if l and l['status'] == 'active' and l['deadline'] >= now else None


def _lease_of(state, p, actor, role, now, need_live=True):
    lid = p.get('lease_id')
    l = state['leases'].get(lid) if isinstance(lid, str) else None
    if not l:
        raise StoreError('Unknown lease.')
    w = state['work'][l['work_id']]
    if p.get('generation') != l['generation']:
        raise Conflict('Lease %s is generation %s; the work item is at %s.' % (lid, l['generation'], w['generation']))
    if role != 'controller' and l['worker'] != actor:
        raise StoreError('Lease %s belongs to %s.' % (lid, l['worker']))
    if need_live:
        if l['status'] != 'active' or w['generation'] != l['generation']:
            raise Conflict('Lease %s is %s: its worker no longer has write authority.' % (lid, 'replaced' if w['generation'] != l['generation'] else l['status']))
        if l['deadline'] < now:
            raise Conflict('Lease %s expired at %d: its worker no longer has write authority.' % (lid, l['deadline']))
    return l


def c_budget_set(st, p, actor, role, now):
    out = {'ceiling_usd': _num(p.get('ceiling_usd'), 'ceiling_usd', 0, 100000), 'cleanup_reserve_usd': _num(p.get('cleanup_reserve_usd', 0), 'cleanup_reserve_usd', 0, 100000)}
    if out['cleanup_reserve_usd'] > out['ceiling_usd']:
        raise StoreError('The cleanup reserve cannot be more than the ceiling.')
    prices, maxu = {}, {}
    for cat, v in (p.get('prices') or {}).items():
        if cat not in PAID or not isinstance(v, dict) or v.get('unit') not in ('mtok', 'minute', 'gb_hour', 'call'):
            raise StoreError('A price is {api|runner|storage: {unit: mtok|minute|gb_hour|call, usd: n}}.')
        prices[cat] = {'unit': v['unit'], 'usd': _num(v.get('usd'), 'price', 0, 10000)}
    for cat, n in (p.get('max_units') or {}).items():
        if cat not in PAID:
            raise StoreError('max_units are per api, runner or storage.')
        maxu[cat] = _num(n, 'max_units', 0, 1e9)
    out.update({'prices': prices, 'max_units': maxu})
    return out


def c_pause(st, p, actor, role, now):
    if st['paused']:
        raise StoreError('The project is already paused.')
    return {'reason': _txt(p.get('reason'), 'reason', 500)}


def c_resume(st, p, actor, role, now):
    if not st['paused']:
        raise StoreError('The project is not paused.')
    return {'reason': _txt(p.get('reason'), 'reason', 500, required=False)}


def c_reserve(st, p, actor, role, now):
    """Reserve the upper bound before work: units x the owner's price. An unknown price or no bound holds the work item
    (nothing is reserved). Cleanup reserves dollars directly and may use the cleanup reserve, paused or held."""
    cat = p.get('category')
    if cat not in CATEGORIES:
        raise StoreError('category is one of %s.' % ', '.join(CATEGORIES))
    rid = _id(p.get('reservation_id'), 'reservation_id')
    if rid in st['reservations']:
        raise Conflict('Reservation %s already exists.' % rid)
    wid = p.get('work_id')
    if wid not in st['work']:
        raise StoreError('Unknown work item.')
    lease = None
    if p.get('lease_id') is not None:
        lease = _lease_of(st, p, actor, role, now)
        if lease['work_id'] != wid:
            raise StoreError('That lease is for another work item.')
    elif role != 'controller':
        raise StoreError('A worker reserves under its lease.')
    caps = capability(st, role)
    m = money(st)
    if cat == 'cleanup':
        usd = _num(p.get('usd'), 'usd', 0, 100000)
        if usd > m['available_cleanup']:
            raise StoreError('Cleanup needs $%.2f; $%.2f is left, the cleanup reserve included.' % (usd, max(0, m['available_cleanup'])))
        return {'reservation_id': rid, 'work_id': wid, 'lease_id': p.get('lease_id'), 'category': cat, 'units': None, 'bound_usd': usd}
    if st['paused']:
        raise StoreError('The project is paused: no new work is dispatched.')
    _reconcile_first(st)
    if cat not in caps['categories'] or (lease and cat not in lease['scope']['categories']):
        raise StoreError('The %s role may not reserve %s.' % (role, cat))
    price, units = st['budget']['prices'].get(cat), p.get('units')
    bounded = isinstance(units, (int, float)) and not isinstance(units, bool) and 0 < units <= st['budget']['max_units'].get(cat, 0)
    if not price or not bounded:
        return {'hold': True, 'work_id': wid, 'reservation_id': rid, 'category': cat,
                'reason': ('no price for %s' % cat) if not price else 'the request has no bound within max_units for %s' % cat}
    usd = round(units * price['usd'], 6)
    if usd > caps['max_reserve_usd']:
        raise StoreError('The %s role may reserve at most $%.2f at a time; this needs $%.2f.' % (role, caps['max_reserve_usd'], usd))
    if lease:
        used = sum(held(r) + r.get('actual_usd', 0.0) for r in st['reservations'].values() if r.get('lease_id') == lease['lease_id'])
        if used + usd > lease['scope']['max_usd']:
            raise StoreError('Lease %s may spend $%.2f in all; $%.2f is taken.' % (lease['lease_id'], lease['scope']['max_usd'], used))
    if m['ceiling'] is None or usd > m['available']:
        raise StoreError('That needs $%.2f; $%.2f is available under the ceiling (the cleanup reserve kept back). Nothing was reserved.'
                         % (usd, max(0.0, m['available'])))
    return {'reservation_id': rid, 'work_id': wid, 'lease_id': p.get('lease_id'), 'category': cat, 'units': units, 'bound_usd': usd}


def c_claim(st, p, actor, role, now):
    wid = p.get('work_id')
    if wid not in st['work']:
        raise StoreError('Unknown work item.')
    w = st['work'][wid]
    if st['paused']:
        raise StoreError('The project is paused: no new work is dispatched.')
    _reconcile_first(st)
    if wid in st['holds']:
        raise StoreError('Work item %s is on hold: %s.' % (wid, st['holds'][wid]))
    if live_lease(st, wid, now):
        raise Conflict('Work item %s is already claimed (lease %s).' % (wid, w['lease']))
    state_ = readiness(st)[wid]['state']
    if state_ == 'in_progress' and w.get('lease'):       # its lease's deadline passed before the sweep: a new generation may claim it
        state_ = 'ready'
    if state_ != 'ready':
        raise StoreError('Work item %s is %s.' % (wid, state_))
    if not w.get('goal_id') or not approved(st, w['goal_id']):
        raise StoreError('Work item %s needs the owner\'s approval of its goal as it stands now (binding %s).' % (wid, binding(st, w.get('goal_id') or '') or 'none'))
    worker = _txt(p.get('worker') if role == 'controller' else actor, 'worker', 120)
    wrole = w['role'] if role == 'controller' else role
    if wrole != w['role']:
        raise StoreError('Work item %s is for the %s role.' % (wid, w['role']))
    caps = capability(st, wrole)
    ttl = int(_num(p.get('ttl_s', 900), 'ttl_s', 30, caps['max_lease_s']))
    scope = {'write_paths': list(w['write_paths']), 'categories': list(caps['categories']), 'max_usd': caps['max_reserve_usd'], 'deadline': now + ttl}
    want = p.get('scope') or {}
    if want:
        scope['write_paths'] = _paths(want.get('write_paths', scope['write_paths']), 'write_paths')
        scope['categories'] = list(want.get('categories', scope['categories']))
        scope['max_usd'] = _num(want.get('max_usd', scope['max_usd']), 'max_usd', 0, 100000)
        if not within(scope['write_paths'], w['write_paths']) or not set(scope['categories']) <= set(caps['categories']) or scope['max_usd'] > caps['max_reserve_usd']:
            raise StoreError('A lease cannot have more than its work item and role allow.')
    parent = None
    if p.get('parent_lease') is not None:
        parent = st['leases'].get(p['parent_lease'])
        if not parent or parent['status'] != 'active' or parent['deadline'] < now:
            raise StoreError('The parent lease is not live.')
        pc = capability(st, parent['role'])
        if (not within(scope['write_paths'], parent['scope']['write_paths']) or not set(scope['categories']) <= set(parent['scope']['categories'])
                or scope['max_usd'] > parent['scope']['max_usd'] or not set(caps['categories']) <= set(pc['categories'])
                or caps['max_reserve_usd'] > pc['max_reserve_usd']):
            raise StoreError('A child lease cannot have broader rights than its parent (paths, categories, money or role).')
        scope['deadline'] = min(scope['deadline'], parent['deadline'])
    gen = w['generation'] + 1
    old = st['leases'].get(w.get('lease') or '')
    return dict({'lease_id': '%s#%d' % (wid, gen), 'work_id': wid, 'worker': worker, 'role': wrole, 'generation': gen, 'deadline': scope['deadline'],
                 'scope': scope, 'parent': p.get('parent_lease'), 'replaces': w.get('lease')}, **(_unsettled(st, old['lease_id']) if old and old['status'] == 'active' else {}))


def _unsettled(st, lease_id):
    """S06: the open reservations of a lease whose worker is cut off (cancelled, expired, replaced). Nobody can say what its last call cost,
    so their money stays held until a last receipt, budget.settle or budget.release says it is over."""
    rs = sorted(r['reservation_id'] for r in st['reservations'].values() if r.get('lease_id') == lease_id and r['status'] == 'open')
    return {'unsettled': rs} if rs else {}


def c_renew(st, p, actor, role, now):
    l = _lease_of(st, p, actor, role, now)
    w = st['work'][l['work_id']]
    if st['paused']:
        raise StoreError('The project is paused: leases are not renewed.')
    if not approved(st, w['goal_id']):
        raise StoreError('The goal changed since it was approved; a new approval is needed before more work.')
    ttl = int(_num(p.get('ttl_s', 900), 'ttl_s', 30, capability(st, l['role'])['max_lease_s']))
    deadline = now + ttl
    if l.get('parent'):
        deadline = min(deadline, st['leases'][l['parent']]['deadline'])
    return {'lease_id': l['lease_id'], 'generation': l['generation'], 'deadline': deadline}


def c_complete(st, p, actor, role, now):
    l = _lease_of(st, p, actor, role, now)
    if p.get('outcome') not in OUTCOMES:
        raise StoreError('outcome is one of %s.' % ', '.join(OUTCOMES))
    if p.get('commit') is not None and not SHA.match(str(p['commit'])):
        raise StoreError('commit is 40 hex characters.')
    w = st['work'][l['work_id']]
    status = 'done' if p['outcome'] == 'passed' else 'parked' if w['attempts'] + 1 >= w['retry_ceiling'] else 'open'
    return {'lease_id': l['lease_id'], 'generation': l['generation'], 'work_id': l['work_id'], 'outcome': p['outcome'], 'commit': p.get('commit'),
            'summary': _txt(p.get('summary'), 'summary', 2000, required=False), 'status': status,
            'attempt_id': '%s-g%d' % (l['work_id'], l['generation'])}


def c_cancel(st, p, actor, role, now):
    l = st['leases'].get(p.get('lease_id') or '')
    if not l or l['status'] != 'active':
        raise StoreError('No active lease %s.' % p.get('lease_id'))
    return dict({'lease_id': l['lease_id'], 'work_id': l['work_id'], 'reason': _txt(p.get('reason'), 'reason', 500)}, **_unsettled(st, l['lease_id']))


def c_expire(st, p, actor, role, now):
    l = st['leases'].get(p.get('lease_id') or '')
    if not l or l['status'] != 'active':
        raise StoreError('No active lease %s.' % p.get('lease_id'))
    if l['deadline'] >= now:
        raise StoreError('Lease %s is live until %d.' % (l['lease_id'], l['deadline']))
    return dict({'lease_id': l['lease_id'], 'work_id': l['work_id']}, **_unsettled(st, l['lease_id']))


def c_subscription(st, p, actor, role, now):
    return {'key': _txt(p.get('key'), 'key', 120), 'minutes': _num(p.get('minutes'), 'minutes', 0, 100000), 'work_id': p.get('work_id')}


def c_release(st, p, actor, role, now):
    """Packet 08: give back a reservation that was never used (a call that never happened, a cancelled design session)."""
    r = st['reservations'].get(p.get('reservation_id') or '')
    if not r:
        raise StoreError('Unknown reservation.')
    if r['status'] not in ('open', 'unsettled'):
        raise Conflict('Reservation %s is %s; only an open reservation is released.' % (r['reservation_id'], r['status']))
    if r.get('actual_usd', 0.0) > 0:
        raise Conflict('Reservation %s was used ($%.2f): settle it, and what is left is given back.' % (r['reservation_id'], r['actual_usd']))
    return {'reservation_id': r['reservation_id'], 'reason': _txt(p.get('reason'), 'reason', 300, required=False)}


def a_release(s, p, e):
    s['reservations'][p['reservation_id']]['status'] = 'released'


def c_settle(st, p, actor, role, now):
    """S06: no more charges will come for a reservation. What it did not use is given back, once."""
    r = st['reservations'].get(p.get('reservation_id') or '')
    if not r:
        raise StoreError('Unknown reservation.')
    if r['status'] == 'unknown':
        raise Conflict('Reservation %s has a charge of an unknown amount: reconcile that first.' % r['reservation_id'])
    if r['status'] not in HELD:
        raise Duplicate()                               # over already: nothing is held, nothing more is given back
    return {'reservation_id': r['reservation_id'], 'unused_usd': held(r), 'reason': _txt(p.get('reason'), 'reason', 300, required=False)}


def a_settle(s, p, e):
    r = s['reservations'][p['reservation_id']]
    r['status'], r['unused_usd'] = 'settled', p['unused_usd']


def c_reconcile(st, p, actor, role, now):
    """S06: the last word on one charge. late: it was counted; this says it was seen. unknown: usd is what it cost (0 if nothing).
    disputed: usd is the right amount, in place of the one recorded."""
    key = _txt(p.get('key'), 'key', 120)
    u = unreconciled(st).get(key)
    if not u:
        raise StoreError('No charge %s waits to be reconciled.' % key)
    out = {'key': key, 'why': u['why'], 'reason': _txt(p.get('reason'), 'reason', 500)}
    if u['why'] == 'late':
        if p.get('usd') is not None:
            raise StoreError('A late charge was counted as it came; its amount is not changed here.')
        return out
    return dict(out, usd=_num(p.get('usd'), 'usd', 0, 10000))


def a_reconcile(s, p, e):
    u = s['spend']['unreconciled'][p['key']]
    if u['why'] == 'unknown':
        _charge(s, {'key': p['key'], 'usd': p['usd'], 'source': u['source'], 'reservation_id': u['reservation_id']}, e['at'])
    elif u['why'] == 'disputed':
        rec = s['spend']['receipts'][p['key']]
        more = round(p['usd'] - rec['usd'], 6)
        rec.update({'reconciled_from': rec['usd'], 'usd': p['usd']})
        s['spend']['total_usd'] = round(s['spend']['total_usd'] + more, 6)
        r = s['reservations'].get(rec.get('reservation_id') or '')
        if r:
            r['actual_usd'] = round(r.get('actual_usd', 0.0) + more, 6)
            r['overrun'] = r['actual_usd'] > r['bound_usd']
    s['spend']['unreconciled'].pop(p['key'], None)


CHECK04 = {'budget.settle': c_settle, 'budget.reconcile': c_reconcile, 'budget.set': c_budget_set, 'budget.release': c_release, 'project.pause': c_pause, 'project.resume': c_resume, 'budget.reserve': c_reserve,
           'lease.claim': c_claim, 'lease.renew': c_renew, 'lease.complete': c_complete, 'lease.cancel': c_cancel,
           'lease.expire': c_expire, 'usage.subscription': c_subscription}


def _release(s, lease_id, unsettled=()):
    """A lease ended. Its open reservations are given back (what was charged stays spent), but those in unsettled keep holding (S06)."""
    for r in s['reservations'].values():
        if r.get('lease_id') != lease_id:
            continue
        if r['status'] == 'open':
            r['status'] = 'unsettled' if r['reservation_id'] in unsettled else 'settled' if r.get('actual_usd') else 'released'
        elif r['status'] == 'unknown':
            r['was'] = 'unsettled'


def a_budget_set(s, p, e):
    s['spend']['ceiling_usd'] = p['ceiling_usd']
    s['budget'].update({k: p[k] for k in ('cleanup_reserve_usd', 'prices', 'max_units')})
    s['holds'] = {w: why for w, why in s['holds'].items() if not why.startswith('no price for ') or why[13:] not in p['prices']}


def a_reserve(s, p, e):
    if p.get('hold'):
        s['holds'][p['work_id']] = p['reason']
        return
    s['reservations'][p['reservation_id']] = {'reservation_id': p['reservation_id'], 'work_id': p['work_id'], 'lease_id': p.get('lease_id'),
                                              'category': p['category'], 'units': p.get('units'), 'bound_usd': p['bound_usd'],
                                              'status': 'open', 'actual_usd': 0.0, 'at': e['at']}


def a_claim(s, p, e):
    old = s['leases'].get(p.get('replaces') or '')
    if old and old['status'] == 'active':
        old['status'] = 'expired'                     # its deadline passed: the new generation replaces it
        _release(s, old['lease_id'], p.get('unsettled') or ())
    s['leases'][p['lease_id']] = {k: p[k] for k in ('lease_id', 'work_id', 'worker', 'role', 'generation', 'deadline', 'scope', 'parent')}
    s['leases'][p['lease_id']].update({'status': 'active', 'at': e['at']})
    w = s['work'][p['work_id']]
    w.update({'generation': p['generation'], 'lease': p['lease_id'], 'status': 'in_progress', 'assigned': {'role': p['role'], 'worker': p['worker'], 'at': e['at']}})


def a_renew(s, p, e):
    s['leases'][p['lease_id']]['deadline'] = p['deadline']


def a_complete(s, p, e):
    l = s['leases'][p['lease_id']]
    l['status'] = 'completed'
    _release(s, l['lease_id'])
    w = s['work'][p['work_id']]
    w['status'], w['attempts'] = p['status'], w['attempts'] + 1
    w['reason'] = '' if p['status'] != 'parked' else 'Retry ceiling reached after %d attempts.' % w['attempts']
    s['attempts'][p['attempt_id']] = {'work_id': p['work_id'], 'outcome': p['outcome'], 'job_id': None, 'commit': p.get('commit'), 'cost_usd': None,
                                      'summary': p.get('summary'), 'by': l['worker'], 'at': e['at'], 'generation': p['generation']}


def a_end(status):
    def f(s, p, e):
        l = s['leases'][p['lease_id']]
        l['status'] = status
        _release(s, l['lease_id'], p.get('unsettled') or ())
        w = s['work'][p['work_id']]
        if w.get('lease') == l['lease_id'] and w['status'] == 'in_progress':
            w['status'] = 'open'
    return f


def a_pause(s, p, e):
    s['paused'] = {'by': e['actor'], 'at': e['at'], 'reason': p['reason']}


def a_resume(s, p, e):
    s['paused'] = None


def a_subscription(s, p, e):
    s['subscription_minutes'] = round(s['subscription_minutes'] + p['minutes'], 3)


APPLY04 = {'budget.settle': a_settle, 'budget.reconcile': a_reconcile, 'budget.set': a_budget_set, 'budget.release': a_release, 'project.pause': a_pause, 'project.resume': a_resume, 'budget.reserve': a_reserve,
           'lease.claim': a_claim, 'lease.renew': a_renew, 'lease.complete': a_complete, 'lease.cancel': a_end('cancelled'),
           'lease.expire': a_end('expired'), 'usage.subscription': a_subscription}


def outbound(state, event):
    """Messages that leave with an event (written in the same transaction; delivered once per idempotency key)."""
    t, p = event['type'], event['payload']
    if t == 'work.status' and p['status'] == 'parked':
        return [('owner', {'text': 'Project %s: work item %s is parked: %s' % (state['id'], p['work_id'], p['reason'])})]
    if t in ('lease.cancel', 'lease.expire'):          # packet 04: whatever the lease started is cleaned up, paused or not
        return [('cleanup', dict({'lease_id': p['lease_id'], 'work_id': p['work_id'], 'why': 'cancelled' if t == 'lease.cancel' else 'expired'},
                                 **({'unsettled': p['unsettled']} if p.get('unsettled') else {})))]
    if t == 'spend.record' and (p.get('late') or p.get('unknown') or p.get('disputed')):
        why = 'came after its reservation was closed' if p.get('late') else 'has no known amount' if p.get('unknown') else 'contradicts the one recorded'
        return [('owner', {'text': 'Project %s: the charge %s (%s%s) %s. No new work is dispatched until it is reconciled.' % (
            state['id'], p['key'], p['source'], '' if p.get('unknown') else ', $%.2f' % p['usd'], why)})]
    if t == 'budget.reserve' and p.get('hold'):
        return [('owner', {'text': 'Project %s: work item %s is on hold: %s.' % (state['id'], p['work_id'], p['reason'])})]
    if t in ('project.archive', 'project.restore'):
        return [('owner', {'text': 'Project %s was %s by %s.' % (state['id'], 'archived' if t == 'project.archive' else 'restored', event['actor'])})]
    return []


# ---------------------------------------------------------------------------------------------------------------- the store
class ProjectStore:
    def __init__(self, path, now=time.time):
        self.path, self.now = str(path), now
        self.migrate()

    @contextmanager
    def db(self, write=False):
        db = sqlite3.connect(self.path, timeout=30, isolation_level=None)
        try:
            db.row_factory = sqlite3.Row
            db.execute('PRAGMA journal_mode=WAL')
            db.execute('PRAGMA foreign_keys=ON')
            if write:
                db.execute('BEGIN IMMEDIATE')
                try:
                    yield db
                except BaseException:
                    db.execute('ROLLBACK')
                    raise
                else:
                    db.execute('COMMIT')
            else:
                yield db
        finally:
            db.close()

    def migrate(self, upto=SCHEMA_VERSION):
        """Schema migrations, each in its own transaction, recorded in user_version."""
        with self.db() as db:
            current = db.execute('PRAGMA user_version').fetchone()[0]
        for v in range(current + 1, upto + 1):
            with self.db(write=True) as db:
                if db.execute('PRAGMA user_version').fetchone()[0] >= v:
                    continue
                for sql in MIGRATIONS[v]:
                    db.execute(sql)
                db.execute('PRAGMA user_version=%d' % v)
        return self.version()

    def version(self):
        with self.db() as db:
            return db.execute('PRAGMA user_version').fetchone()[0]

    def _state(self, db, project_id):
        r = db.execute('SELECT state FROM projects WHERE id=?', (project_id,)).fetchone()
        return json.loads(r['state']) if r else empty(project_id)

    def state(self, project_id):
        with self.db() as db:
            return self._state(db, project_id)

    def execute(self, project_id, kind, payload, expected_revision, actor, role, command_id, correlation_id=None, event_id=None):
        """One command, as one event. Returns {'revision', 'event_id', 'duplicate'}. Raises StoreError or Conflict (nothing
        written). A repeat of the same event id or command id returns the first result and adds nothing."""
        _id(project_id, 'project id')
        _id(command_id, 'command id')
        event_id = event_id or uuid.uuid4().hex
        if not isinstance(event_id, str) or not re.match(r'^[A-Za-z0-9._:-]{8,80}$', event_id):
            raise StoreError('event id must be 8-80 letters, digits, dots, underscores, colons or hyphens.')
        if correlation_id is not None:
            _txt(correlation_id, 'correlation id', 80)
        cmd_digest = digest({'kind': kind, 'payload': payload, 'actor': actor, 'role': role})
        with self.db(write=True) as db:
            ev = db.execute('SELECT * FROM events WHERE event_id=?', (event_id,)).fetchone()
            if ev:
                seen = db.execute('SELECT digest, result FROM commands WHERE project_id=? AND command_id=?', (ev['project_id'], ev['command_id'])).fetchone()
                if ev['project_id'] != project_id or not seen or seen['digest'] != cmd_digest:
                    raise Conflict('Event id %s was already used for another change.' % event_id)
                return dict(json.loads(seen['result']), duplicate=True)
            seen = db.execute('SELECT digest, result FROM commands WHERE project_id=? AND command_id=?', (project_id, command_id)).fetchone()
            if seen:
                if seen['digest'] != cmd_digest:
                    raise Conflict('Command id %s was already used for another change.' % command_id)
                return dict(json.loads(seen['result']), duplicate=True)
            state = self._state(db, project_id)
            if expected_revision != state['revision']:
                raise Stale('The project is at revision %d, not %s. Read it again and retry.' % (state['revision'], expected_revision), state['revision'])
            t_now = self.now()
            try:
                body = check(state, kind, payload, actor, role, t_now)
            except Duplicate:
                return {'revision': state['revision'], 'event_id': None, 'duplicate': True}
            event = {'revision': state['revision'] + 1, 'event_id': event_id, 'type': kind, 'actor': actor, 'role': role,
                     'at': time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime(t_now)), 'correlation_id': correlation_id, 'payload': body}
            new = apply(state, event)
            db.execute('INSERT INTO events(project_id,revision,event_id,command_id,type,actor,role,at,correlation_id,payload) VALUES(?,?,?,?,?,?,?,?,?,?)',
                       (project_id, event['revision'], event_id, command_id, kind, actor, role, event['at'], correlation_id, canon(body)))
            db.execute('INSERT INTO projects(id,revision,status,state,digest,updated_at) VALUES(?,?,?,?,?,?) ON CONFLICT(id) DO UPDATE SET '
                       'revision=excluded.revision, status=excluded.status, state=excluded.state, digest=excluded.digest, updated_at=excluded.updated_at',
                       (project_id, new['revision'], new['status'], canon(new), digest(new), event['at']))
            if new['revision'] % SNAPSHOT_EVERY == 0:
                db.execute('INSERT INTO snapshots(project_id,revision,state,digest) VALUES(?,?,?,?)', (project_id, new['revision'], canon(new), digest(new)))
            for channel, msg in outbound(new, event):
                db.execute('INSERT INTO outbox(project_id,event_id,idempotency_key,channel,payload) VALUES(?,?,?,?,?)',
                           (project_id, event_id, event_id + ':' + channel, channel, canon(msg)))
            result = {'revision': new['revision'], 'event_id': event_id}
            db.execute('INSERT INTO commands(project_id,command_id,digest,result) VALUES(?,?,?,?)', (project_id, command_id, cmd_digest, canon(result)))
            if os.environ.get('PROCURATOR_PROJECT_STORE_TEST_CRASH') == 'before-commit':
                os._exit(9)                               # tests only: a hard stop inside the transaction
        return dict(result, duplicate=False)

    # --- packet 04: the budget and lease API. One command each, retried only when the revision moved underneath it. ----
    def run(self, project_id, kind, payload, actor, role, command_id=None, tries=8):
        command_id = command_id or uuid.uuid4().hex
        for _ in range(tries):
            try:
                return self.execute(project_id, kind, payload, self.state(project_id)['revision'], actor, role, command_id)
            except Stale:
                continue
        raise Conflict('The project kept changing; nothing was written. Try again.')

    def reserve(self, project_id, work_id, reservation_id, category, actor, role, units=None, usd=None, lease=None, command_id=None):
        """Reserve the upper bound before work. Returns {'reservation': ...} or {'hold': reason} (an unknown price or no bound)."""
        p = {'work_id': work_id, 'reservation_id': reservation_id, 'category': category, 'units': units, 'usd': usd}
        if lease:
            p.update({'lease_id': lease['lease_id'], 'generation': lease['generation']})
        r = self.run(project_id, 'budget.reserve', p, actor, role, command_id)
        st = self.state(project_id)
        if reservation_id in st['reservations']:
            return dict(r, reservation=st['reservations'][reservation_id])
        return dict(r, hold=st['holds'].get(work_id))

    def claim(self, project_id, work_id, actor, role, ttl_s=900, worker=None, scope=None, parent_lease=None, command_id=None):
        p = {'work_id': work_id, 'ttl_s': ttl_s, 'worker': worker, 'scope': scope, 'parent_lease': parent_lease}
        r = self.run(project_id, 'lease.claim', {k: v for k, v in p.items() if v is not None}, actor, role, command_id)
        st = self.state(project_id)
        return dict(r, lease=st['leases'][st['work'][work_id]['lease']])

    def renew(self, project_id, lease, actor, role, ttl_s=900, command_id=None):
        r = self.run(project_id, 'lease.renew', {'lease_id': lease['lease_id'], 'generation': lease['generation'], 'ttl_s': ttl_s}, actor, role, command_id)
        return dict(r, lease=self.state(project_id)['leases'][lease['lease_id']])

    def complete(self, project_id, lease, outcome, actor, role, commit=None, summary='', command_id=None):
        return self.run(project_id, 'lease.complete', {'lease_id': lease['lease_id'], 'generation': lease['generation'], 'outcome': outcome,
                                                       'commit': commit, 'summary': summary}, actor, role, command_id)

    def cancel(self, project_id, lease_id, actor, role='owner', reason='Cancelled by the owner.', command_id=None):
        return self.run(project_id, 'lease.cancel', {'lease_id': lease_id, 'reason': reason}, actor, role, command_id)

    def expire(self, project_id, lease_id, actor='controller', command_id=None):
        return self.run(project_id, 'lease.expire', {'lease_id': lease_id}, actor, 'controller', command_id)

    def sweep(self, project_id, actor='controller'):
        """Expire every active lease past its deadline (the controller's timer; the work goes back to open, cleanup follows)."""
        now, out = self.now(), []
        for lid, l in sorted(self.state(project_id).get('leases', {}).items()):
            if l['status'] == 'active' and l['deadline'] < now:
                out.append(self.expire(project_id, lid, actor, command_id='expire-' + digest(lid)[:24]))
        return out

    def release(self, project_id, reservation_id, reason='', actor='controller', role='controller'):
        return self.run(project_id, 'budget.release', {'reservation_id': reservation_id, 'reason': reason}, actor, role)

    def settle(self, project_id, reservation_id, reason='', actor='controller', role='controller', command_id=None):
        """No more charges will come: what the reservation did not use is given back, once. A second call changes nothing."""
        return self.run(project_id, 'budget.settle', {'reservation_id': reservation_id, 'reason': reason}, actor, role, command_id)

    def reconcile(self, project_id, key, reason, usd=None, actor='controller', role='controller', command_id=None):
        """The last word on a charge that is late, unknown or contradicted (unreconciled(state)); new work waits for it."""
        p = {'key': key, 'reason': reason}
        return self.run(project_id, 'budget.reconcile', p if usd is None else dict(p, usd=usd), actor, role, command_id)

    def usage(self, project_id, key, usd, source, reservation_id=None, work_id=None, actor='controller', final=True):
        """A provider's usage callback: counted once per key, however often it arrives; late ones settle their reservation. final=False: more
        will be charged to the same reservation, so its rest stays held (settle() ends it). usd=None: spent, but how much is not known."""
        p = {'key': key, 'usd': usd, 'source': source, 'reservation_id': reservation_id, 'work_id': work_id, 'final': None if final else False,
             'unknown': True if usd is None else None}
        return self.run(project_id, 'spend.record', {k: v for k, v in p.items() if v is not None}, actor, 'controller', command_id='u-' + digest([key, p])[:30])

    # --- replay and audit ----------------------------------------------------------------------------------------------
    def events(self, project_id, after=0):
        with self.db() as db:
            rows = db.execute('SELECT * FROM events WHERE project_id=? AND revision>? ORDER BY revision', (project_id, after)).fetchall()
        return [{'revision': r['revision'], 'event_id': r['event_id'], 'command_id': r['command_id'], 'type': r['type'], 'actor': r['actor'],
                 'role': r['role'], 'at': r['at'], 'correlation_id': r['correlation_id'], 'payload': json.loads(r['payload'])} for r in rows]

    def rebuild(self, project_id, from_snapshot=True):
        """The state from the events alone (from the start, or from the last snapshot and the events after it)."""
        state, after = empty(project_id), 0
        if from_snapshot:
            with self.db() as db:
                snap = db.execute('SELECT revision, state, digest FROM snapshots WHERE project_id=? ORDER BY revision DESC LIMIT 1', (project_id,)).fetchone()
            if snap:
                state, after = json.loads(snap['state']), snap['revision']
                if digest(state) != snap['digest']:
                    raise StoreError('Snapshot %d of %s does not match its digest.' % (after, project_id))
        for ev in self.events(project_id, after):
            if ev['revision'] != state['revision'] + 1:
                raise StoreError('Event %d of %s is missing.' % (state['revision'] + 1, project_id))
            state = apply(state, ev)
        return state

    def verify(self, project_id):
        """The projection, the full replay and the snapshot replay must agree, digest for digest."""
        with self.db() as db:
            r = db.execute('SELECT state, digest, revision FROM projects WHERE id=?', (project_id,)).fetchone()
        proj = digest(json.loads(r['state'])) if r else None     # the state itself, not the digest stored beside it
        full, snap = digest(self.rebuild(project_id, False)), digest(self.rebuild(project_id, True))
        return {'ok': bool(r) and r['digest'] == proj == full == snap, 'revision': r['revision'] if r else 0, 'projection': proj,
                'replay': full, 'snapshot_replay': snap}

    def audit(self, project_id):
        """Who did what and when, in order: the events without their payloads' text (the audit trail survives archiving)."""
        return [{k: e[k] for k in ('revision', 'type', 'actor', 'role', 'at', 'correlation_id', 'event_id')} for e in self.events(project_id)]

    # --- the outbox -----------------------------------------------------------------------------------------------------
    def pending(self, limit=50):
        with self.db() as db:
            rows = db.execute("SELECT * FROM outbox WHERE status='pending' ORDER BY id LIMIT ?", (limit,)).fetchall()
        return [{'key': r['idempotency_key'], 'project_id': r['project_id'], 'channel': r['channel'], 'payload': json.loads(r['payload']), 'attempts': r['attempts']} for r in rows]

    def delivered(self, key):
        """Mark one delivery done. Idempotent: a second call changes nothing."""
        with self.db(write=True) as db:
            db.execute("UPDATE outbox SET status='delivered', attempts=attempts+1, delivered_at=? WHERE idempotency_key=? AND status='pending'",
                       (time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime(self.now())), key))

    def failed(self, key):
        with self.db(write=True) as db:
            db.execute("UPDATE outbox SET attempts=attempts+1 WHERE idempotency_key=? AND status='pending'", (key,))


def main(argv):
    if len(argv) != 3 or argv[1] not in ('show', 'events', 'verify', 'audit'):
        print(__doc__.strip().splitlines()[-1].strip())
        return 2
    if not os.path.isfile(argv[0]):
        print('No project store at %s.' % argv[0])
        return 1
    store = ProjectStore(argv[0])
    out = {'show': store.state, 'events': store.events, 'verify': store.verify, 'audit': store.audit}[argv[1]](argv[2])
    print(json.dumps(out, indent=1, sort_keys=True))
    return 0


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))
