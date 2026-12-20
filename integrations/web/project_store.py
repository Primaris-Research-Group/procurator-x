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
       'work.add': ('owner', 'controller', 'planner'), 'work.depends': ('owner', 'controller', 'planner'), 'work.assign': ('owner', 'controller'),
       'work.status': ('owner', 'controller', 'planner', 'builder', 'scenario_designer', 'reviewer', 'integrator'),
       'attempt.record': ('controller', 'builder', 'scenario_designer', 'reviewer', 'integrator', 'grader'),
       'job.link': ('owner', 'controller'), 'decision.record': ('owner', 'reviewer', 'controller'), 'approval.record': ('owner',),
       'spend.record': ('controller',), 'note.add': ROLES, 'project.archive': ('owner',), 'project.restore': ('owner',)}


class StoreError(ValueError):
    """A command that is not allowed or not well formed. Nothing was written."""


class Duplicate(Exception):
    """The command repeats what the state already holds (the same receipt again): nothing to write."""


class Conflict(StoreError):
    """A stale expected revision, or an id reused for other content. Nothing was written."""

    def __init__(self, message, current=None):
        super().__init__(message)
        self.current = current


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
            'spend': {'ceiling_usd': None, 'total_usd': 0.0, 'receipts': {}, 'quarantined': []}}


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
        rev = {k: p.get(k) for k in ('text', 'plan_digest', 'baselines', 'lab_digest', 'grader_version')}
        rev.update({'revision': len(g['history']) + 1, 'by': event['actor'], 'at': at})
        g['history'].append(rev)
        g.update({k: rev[k] for k in ('text', 'plan_digest', 'baselines', 'lab_digest', 'grader_version', 'revision')})
        s['goals'][p['goal_id']] = g
    elif t == 'work.add':
        it = dict(p['item'])
        it.update({'status': 'open', 'attempts': 0, 'assigned': None, 'added_at': at, 'reason': ''})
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
        if p['key'] in s['spend']['receipts']:
            s['spend']['quarantined'].append({'key': p['key'], 'usd': p['usd'], 'source': p['source'], 'at': at})
        else:
            s['spend']['receipts'][p['key']] = {'usd': p['usd'], 'source': p['source'], 'work_id': p.get('work_id'), 'at': at}
            s['spend']['total_usd'] = round(s['spend']['total_usd'] + p['usd'], 6)
    elif t == 'note.add':
        s['notes'].append({k: p.get(k) for k in ('note_id', 'kind', 'text', 'scope', 'visibility', 'roles', 'source')})
        s['notes'][-1].update({'by': event['actor'], 'at': at})
    elif t == 'project.archive':
        s['status'], s['archived'] = 'archived', {'by': event['actor'], 'at': at, 'reason': p.get('reason') or ''}
    elif t == 'project.restore':
        s['status'] = 'active'
        s.setdefault('restored', []).append({'by': event['actor'], 'at': at, 'reason': p.get('reason') or ''})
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
def check(state, kind, payload, actor, role):
    """The event payload for one command against the current state, or StoreError. Pure."""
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
        return {'goal_id': _id(p.get('goal_id'), 'goal_id'), 'text': _txt(p.get('text'), 'text', 4000), 'plan_digest': p.get('plan_digest'),
                'baselines': base, 'lab_digest': p.get('lab_digest'), 'grader_version': _txt(p.get('grader_version'), 'grader_version', 40, required=False) or None}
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
        return {'work_id': wid, 'status': new, 'reason': _txt(p.get('reason'), 'reason', 1000, required=new == 'parked')}
    if kind == 'attempt.record':
        wid = p.get('work_id')
        if wid not in state['work']:
            raise StoreError('Unknown work item.')
        if role != 'controller' and (state['work'][wid]['assigned'] or {}).get('worker') != actor:
            raise StoreError('Only the worker assigned to %s may record its attempts.' % wid)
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
        out = {'key': key, 'usd': _num(p.get('usd'), 'usd', 0, 10000), 'source': _txt(p.get('source'), 'source', 60), 'work_id': p.get('work_id')}
        had = state['spend']['receipts'].get(key)
        if had and all(had.get(k) == out[k] for k in ('usd', 'source', 'work_id')):
            raise Duplicate()                           # the same receipt again: counted once
        return out                                      # a different receipt under a key already used is quarantined (apply)
    raise StoreError('Unknown command %s.' % kind)


def outbound(state, event):
    """Messages that leave with an event (written in the same transaction; delivered once per idempotency key)."""
    t, p = event['type'], event['payload']
    if t == 'work.status' and p['status'] == 'parked':
        return [('owner', {'text': 'Project %s: work item %s is parked: %s' % (state['id'], p['work_id'], p['reason'])})]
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
                raise Conflict('The project is at revision %d, not %s. Read it again and retry.' % (state['revision'], expected_revision), state['revision'])
            try:
                body = check(state, kind, payload, actor, role)
            except Duplicate:
                return {'revision': state['revision'], 'event_id': None, 'duplicate': True}
            event = {'revision': state['revision'] + 1, 'event_id': event_id, 'type': kind, 'actor': actor, 'role': role,
                     'at': time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime(self.now())), 'correlation_id': correlation_id, 'payload': body}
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
