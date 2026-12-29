"""Coordinate parallel builders and serialize integration (X-LAB packet 10). Standard library only.

The coordinator sits above the existing jobs. A goal's work is the project store's DAG of work items (packet 03): each item
has its owner role, its tests (verification), its dependencies and its write set. The coordinator:
  - starts up to `builders` attempts at once (two by default; one is serial mode). Each attempt gets a lease (packet 04) and an
    independent git worktree on its own branch, started from the latest target head, which holds every dependency's output;
  - keeps items whose write sets overlap apart: one waits until the other is integrated;
  - takes a finished attempt's commit only from a live lease of the current generation, so a cancelled or replaced worker
    cannot publish, and only when it changed files inside its write set;
  - keeps one integration queue per target. Each queued patch is applied to the target's latest head, checked again (its
    tests and the lab on the combined result), and the target advances by compare-and-swap. A patch that is green alone but
    breaks the combination is rejected and goes back to its owner; its candidate branch and evidence are kept;
  - integrates fresh whenever the target moved. When the project's policy asks for it, a target moved outside the coordinator
    waits for the owner's approval of the new head;
  - survives a restart: leases are in the project store, branches and worktrees have deterministic names, and the queue is
    in its own SQLite file. A patch already on the target (same patch id) is never applied again.

It runs no code from the repositories: git runs with hooks off, and the checks are the `verify` and `lab` functions the host
gives it. Parked dependencies keep their descendants blocked (packet 03); the coordinator never drops a dependency edge.

What lets a target advance (packets S03 and S04):
  - validators are required. The set is frozen when the coordinator is made (`policy`, or the validators it was given). With none,
    or with a required one missing, nothing is integrated;
  - a validator's answer is a receipt for one commit. It counts only when it names the exact temporary merge (`head`, and for the
    lab `candidate` with a final receipt, the pinned plan and the base it compared with). A receipt for the parent, for the
    worker's own commit, for another plan or another base is refused, and so is one that is missing, blocked or partial;
  - what was measured and what could not be measured are kept apart: a check that failed sends the patch back to its owner
    ("rejected"); a check that could not be made holds it ("held") and the target stays where it was;
  - every decision is stored with the queue entry: the candidate, the target's head before and after, the policy's digest, and
    for each receipt whether it was accepted, the commit it names and the reason;
  - cancelling and promoting exclude each other (one gate). The promotion is written down as an intent before the target moves,
    so a process that dies on either side of the move is reconciled exactly once after a restart; a target found at a third
    commit blocks and waits for the owner.
"""
import hashlib
import json
import os
import re
import sqlite3
import subprocess
import time
from contextlib import contextmanager

import project_store as PS

SHA = re.compile(r'^[0-9a-f]{40}$')
NAME = re.compile(r'^[A-Za-z0-9][A-Za-z0-9._/-]{0,99}$')
VALIDATORS = ('tests', 'lab')
LAB_MEASURED = ('NEEDS_CHANGES', 'FLAKY', 'BASELINE_FAILURE')   # the lab ran and found this: the patch goes back. Anything else but VERIFIED is no result.


def _digest(obj):
    return hashlib.sha256(json.dumps(obj, sort_keys=True, separators=(',', ':')).encode()).hexdigest()


def tests_receipt(v, candidate):
    """One validator's answer about the tests, as a receipt: {validator, accepted, measured, observed, reason}. Pure.
    accepted: it passed, on this exact commit. measured: it speaks about this commit at all (so a failure is the patch's)."""
    out = {'validator': 'tests', 'accepted': False, 'measured': False, 'observed': None, 'reason': ''}
    if not isinstance(v, dict):
        return dict(out, reason='the tests gave no result')
    out['observed'] = v.get('head') if v.get('head') is not None else v.get('candidate')
    if out['observed'] != candidate:
        return dict(out, reason='the test result is for %s, not for the combined commit %s' % (str(out['observed'])[:12], candidate[:12]))
    if v.get('passed') is True:
        return dict(out, accepted=True, measured=True, reason='passed on %s' % candidate[:12])
    if v.get('passed') is False:
        return dict(out, measured=True, reason='the tests fail on %s: %s' % (candidate[:12], '; '.join(str(r) for r in v.get('reasons') or [])[:300] or 'no reason given'))
    return dict(out, reason='the test result does not say whether it passed')


def lab_receipt(lab, candidate, base, plan=None):
    """The lab's answer as a receipt, as tests_receipt. It must name the candidate (and the same head, where it names one), carry a
    final receipt, the pinned plan when the policy pins one, and the base it compared with when it names one. Pure."""
    out = {'validator': 'lab', 'accepted': False, 'measured': False, 'observed': None, 'reason': ''}
    if not isinstance(lab, dict):
        return dict(out, reason='the lab gave no result')
    out['observed'] = lab.get('candidate')
    if lab.get('candidate') != candidate or lab.get('head', candidate) != candidate:
        other = lab.get('candidate') if lab.get('candidate') != candidate else lab.get('head')
        return dict(out, observed=other, reason='the lab receipt is for %s, not for the combined commit %s' % (str(other)[:12], candidate[:12]))
    if plan is not None and lab.get('plan') != plan:
        return dict(out, reason='the lab receipt is for plan %s, not the pinned plan %s' % (str(lab.get('plan'))[:16], str(plan)[:16]))
    if lab.get('base') is not None and lab.get('base') != base:
        return dict(out, reason='the lab compared with base %s, not with the target head %s' % (str(lab.get('base'))[:12], base[:12]))
    verdict = lab.get('verdict')
    if verdict == 'VERIFIED':
        if not lab.get('receipt') or not lab.get('final'):
            return dict(out, reason='the lab says VERIFIED without a final receipt: a round is not the result')
        return dict(out, accepted=True, measured=True, reason='VERIFIED on %s (receipt %s, final %s)' % (candidate[:12], str(lab['receipt'])[:16], str(lab['final'])[:16]))
    if verdict in LAB_MEASURED:
        return dict(out, measured=True, reason='the lab says %s on %s' % (verdict, candidate[:12]))
    return dict(out, reason='the lab could not decide (%s)%s' % (verdict or 'no verdict', ': ' + str(lab.get('why'))[:200] if lab.get('why') else ''))


class CoordinatorError(RuntimeError):
    pass


# ------------------------------------------------------------------------------------------------------------- git
class Git:
    """The few git operations the coordinator needs, on one repository. Hooks and signing are off; nothing in the repository
    is executed."""

    def __init__(self, repo, ident=('PROCURATOR coordinator', 'coordinator@example.com'), date=None):
        self.repo = repo
        self.env = {'PATH': '/usr/bin:/bin', 'HOME': '/nonexistent', 'GIT_CONFIG_NOSYSTEM': '1', 'GIT_CONFIG_GLOBAL': '/dev/null',
                    'GIT_AUTHOR_NAME': ident[0], 'GIT_AUTHOR_EMAIL': ident[1], 'GIT_COMMITTER_NAME': ident[0], 'GIT_COMMITTER_EMAIL': ident[1]}
        if date:
            self.env.update(GIT_AUTHOR_DATE=date, GIT_COMMITTER_DATE=date)

    def run(self, *args, cwd=None, check=True, input=None):
        r = subprocess.run(['git', '-c', 'core.hooksPath=/dev/null', '-c', 'commit.gpgsign=false', '-c', 'push.negotiate=false'] + list(args),
                           cwd=cwd or self.repo, env=self.env, capture_output=True, input=input, timeout=120)
        if check and r.returncode != 0:
            raise CoordinatorError('git %s failed: %s' % (args[0], r.stderr.decode(errors='replace').strip()[:300]))
        return r.stdout.decode(errors='replace').strip()

    def head(self, ref):
        r = subprocess.run(['git', 'rev-parse', '--verify', '-q', ref + '^{commit}'], cwd=self.repo, env=self.env, capture_output=True)
        return r.stdout.decode().strip() or None

    def tree(self, ref):
        return self.run('rev-parse', ref + '^{tree}')

    def changed(self, a, b):
        return [f for f in self.run('diff', '--name-only', a, b).splitlines() if f]

    def patch_id(self, commit):
        diff = subprocess.run(['git', 'show', '--format=', commit], cwd=self.repo, env=self.env, capture_output=True).stdout
        out = subprocess.run(['git', 'patch-id', '--stable'], cwd=self.repo, env=self.env, capture_output=True, input=diff).stdout.decode().split()
        return out[0] if out else None

    def patch_ids(self, base, tip):
        return {self.patch_id(c) for c in self.run('rev-list', '%s..%s' % (base, tip)).splitlines() if c}

    def worktree(self, path, branch, start):
        self.run('worktree', 'add', '-q', '-B', branch, path, start)

    def drop_worktree(self, path):
        if os.path.isdir(path):
            self.run('worktree', 'remove', '--force', path, check=False)
        self.run('worktree', 'prune', check=False)

    def contains(self, tip, commit):
        """Is commit in tip's history (or tip itself)?"""
        return subprocess.run(['git', 'merge-base', '--is-ancestor', commit, tip], cwd=self.repo, env=self.env, capture_output=True).returncode == 0

    def update_ref(self, ref, new, old):
        """Compare-and-swap: move ref to new only if it is still at old."""
        r = subprocess.run(['git', 'update-ref', ref, new, old], cwd=self.repo, env=self.env, capture_output=True)
        return r.returncode == 0


def overlaps(a, b):
    """Do two write sets touch a common path? An empty write set is the whole tree."""
    if not a or not b:
        return True
    pre = lambda p: p if p.endswith('/') else p + '/'
    return any(x == y or pre(x).startswith(pre(y)) or pre(y).startswith(pre(x)) for x in a for y in b)


# ------------------------------------------------------------------------------------------------------------- the coordinator
class Coordinator:
    SCHEMA = '''
    CREATE TABLE IF NOT EXISTS targets (name TEXT PRIMARY KEY, branch TEXT NOT NULL, head TEXT NOT NULL, approved_head TEXT, paused TEXT);
    -- approved_head: the target's head when the coordinator took it over; the range in which a patch counts as already applied
    CREATE TABLE IF NOT EXISTS attempts (lease_id TEXT PRIMARY KEY, item TEXT, generation INTEGER, target TEXT, worker TEXT,
        worktree TEXT, branch TEXT, start_head TEXT, status TEXT, created REAL);
    CREATE TABLE IF NOT EXISTS queue (seq INTEGER PRIMARY KEY AUTOINCREMENT, target TEXT, item TEXT, generation INTEGER, lease_id TEXT,
        commit_sha TEXT, patch_id TEXT, status TEXT, base_head TEXT, result_head TEXT, evidence TEXT, created REAL, updated REAL,
        UNIQUE(item, generation));
    -- status: queued, integrating (being checked), promoting (the intent to move the target is written), applied, rejected (a check
    -- failed: back to its owner), held (a check could not be made: nothing moved), dropped (its lease ended)
    '''
    ACTOR = ('controller', 'controller')

    def __init__(self, store, project, git, work_dir, db_path, builders=2, verify=None, lab=None, now=time.time, ttl_s=1800, policy=None):
        """policy: {'validators': ['tests', 'lab'], 'lab_plan': <digest or None>}: what must pass on the exact combined commit. Frozen
        here. Without one, every validator given is required; taking one away later does not make it optional."""
        if builders < 1:
            raise CoordinatorError('At least one builder.')
        self.store, self.project, self.git, self.dir, self.db_path = store, project, git, work_dir, db_path
        self.builders, self.verify, self.lab, self.now, self.ttl = int(builders), verify, lab, now, int(ttl_s)
        pol = dict(policy) if isinstance(policy, dict) else {'validators': [k for k, fn in (('tests', verify), ('lab', lab)) if fn]}
        need = [v for v in VALIDATORS if v in (pol.get('validators') or [])]
        if set(pol.get('validators') or []) - set(VALIDATORS):
            raise CoordinatorError('Unknown validator in the policy: %s.' % ', '.join(sorted(set(pol['validators']) - set(VALIDATORS))))
        self.policy = {'validators': need, 'lab_plan': pol.get('lab_plan')}
        os.makedirs(work_dir, exist_ok=True)
        db = sqlite3.connect(db_path)
        try:
            db.executescript(self.SCHEMA)
        finally:
            db.close()

    @contextmanager
    def _db(self):
        db = sqlite3.connect(self.db_path, timeout=30, isolation_level=None)
        db.row_factory = sqlite3.Row
        try:
            db.execute('BEGIN IMMEDIATE')
            yield db
            db.execute('COMMIT')
        except BaseException:
            db.execute('ROLLBACK')
            raise
        finally:
            db.close()

    @contextmanager
    def _gate(self):
        """One at a time, across processes: a cancellation, or the last step of a promotion (the look at the lease, the intent, the
        move of the target and its record). Held for moments only, never while a validator runs. A process that dies lets go of it."""
        db = sqlite3.connect(self.db_path + '.gate', timeout=120, isolation_level=None)
        try:
            db.execute('BEGIN EXCLUSIVE')
            yield
        finally:
            try:
                db.execute('ROLLBACK')
            except sqlite3.Error:
                pass
            db.close()

    def _rows(self, sql, args=()):
        with self._db() as db:
            return [dict(r) for r in db.execute(sql, args)]

    # --- targets ----------------------------------------------------------------------------------------------------------
    def add_target(self, name, branch):
        if not NAME.match(name) or not NAME.match(branch):
            raise CoordinatorError('A target is a plain name and branch.')
        head = self.git.head('refs/heads/' + branch)
        if not head:
            raise CoordinatorError('Branch %s does not exist.' % branch)
        with self._db() as db:
            db.execute('INSERT OR IGNORE INTO targets (name, branch, head, approved_head) VALUES (?,?,?,?)', (name, branch, head, head))
        return self.target(name)

    def target(self, name):
        r = self._rows('SELECT * FROM targets WHERE name=?', (name,))
        if not r:
            raise CoordinatorError('No target %s.' % name)
        return r[0]

    def queue(self, target=None, status=None):
        rows = self._rows('SELECT * FROM queue ORDER BY seq')
        return [dict(r, evidence=json.loads(r['evidence'] or 'null')) for r in rows
                if (target is None or r['target'] == target) and (status is None or r['status'] in status)]

    def attempts(self, status=None):
        rows = self._rows('SELECT * FROM attempts ORDER BY created, lease_id')
        return [r for r in rows if status is None or r['status'] in status]

    # --- scheduling -------------------------------------------------------------------------------------------------------
    def _busy(self, target):
        """Write sets in flight on a target: running attempts and queued patches."""
        st = self.store.state(self.project)
        ws = []
        for a in self.attempts(('running', 'submitted')):
            if a['target'] == target:
                ws.append((a['item'], st['work'][a['item']]['write_paths']))
        return ws

    def schedule(self, target):
        """Start as many attempts as there are free builders: ready items, in id order, whose write sets overlap nothing in
        flight. Returns the started attempts."""
        t = self.target(target)
        if t['paused']:
            return []
        st = self.store.state(self.project)
        ready = sorted(w for w, r in PS.readiness(st).items() if r['state'] == 'ready' and st['work'][w]['role'] == 'builder')
        busy = self._busy(target)
        running = len([a for a in self.attempts(('running',)) if a['target'] == target])
        started = []
        for wid in ready:
            if running >= self.builders:
                break
            mine = st['work'][wid]['write_paths']
            if any(overlaps(mine, ws) for _, ws in busy):
                continue                                     # overlapping writes wait their turn
            n = len([a for a in self.attempts() if a['item'] == wid]) + 1
            worker = 'builder-%d' % (running + 1)
            lease = self.store.claim(self.project, wid, *self.ACTOR, ttl_s=self.ttl, worker=worker)['lease']
            head = self.git.head('refs/heads/' + t['branch'])
            branch = 'procurator/%s/%s-g%d' % (target, wid, lease['generation'])
            path = os.path.join(self.dir, '%s-%s-g%d' % (target, wid, lease['generation']))
            self.git.worktree(path, branch, head)
            with self._db() as db:
                db.execute('INSERT INTO attempts (lease_id, item, generation, target, worker, worktree, branch, start_head, status, created) '
                           'VALUES (?,?,?,?,?,?,?,?,?,?)', (lease['lease_id'], wid, lease['generation'], target, worker, path, branch, head, 'running', self.now() + n * 1e-6))
            started.append({'item': wid, 'lease': lease, 'worktree': path, 'branch': branch, 'start_head': head, 'worker': worker})
            busy.append((wid, mine))
            running += 1
        return started

    def submit(self, lease_id, worker, commit):
        """A builder hands in its attempt's commit. Refused unless the lease is live and current and the worker is its own,
        and unless the commit changes only files in the item's write set."""
        a = next((x for x in self.attempts() if x['lease_id'] == lease_id), None)
        if a is None:
            raise CoordinatorError('No attempt %s.' % lease_id)
        st = self.store.state(self.project)
        lease = st['leases'].get(lease_id) or {}
        w = st['work'][a['item']]
        if lease.get('status') != 'active' or lease.get('deadline', 0) < self.now() or w['generation'] != a['generation'] or lease.get('worker') != worker:
            raise CoordinatorError('Lease %s is not live for %s: it cannot publish.' % (lease_id, worker))
        if a['status'] != 'running' or not SHA.match(str(commit)):
            raise CoordinatorError('Attempt %s is %s.' % (lease_id, a['status']))
        files = self.git.changed(a['start_head'], commit)
        outside = [f for f in files if not PS.within([f], w['write_paths'] or [''])] if w['write_paths'] else []
        if not files or outside:
            raise CoordinatorError('Commit %s %s.' % (commit[:12], 'changes nothing' if not files else 'writes outside its write set: %s' % ', '.join(outside[:5])))
        self.store.renew(self.project, lease, *self.ACTOR, ttl_s=self.ttl)
        with self._db() as db:
            db.execute('UPDATE attempts SET status=? WHERE lease_id=?', ('submitted', lease_id))
            db.execute('INSERT INTO queue (target, item, generation, lease_id, commit_sha, patch_id, status, created, updated) VALUES (?,?,?,?,?,?,?,?,?)',
                       (a['target'], a['item'], a['generation'], lease_id, commit, self.git.patch_id(commit), 'queued', self.now(), self.now()))
        return self.queue(a['target'], ('queued',))[-1]

    def cancel(self, item, by='owner'):
        """Cancel an item's live attempt: its lease ends (packet 04 cleanup) and anything it queued or has in checking is dropped, never
        published. S04: it excludes a promotion. Whichever comes first stands: after this returns {'cancelled': True}, that attempt
        can no longer move the target; when the target had already moved, that is said ({'cancelled': False, 'integrated': head})
        and history is not rewritten. Further work on the item can still be stopped by the owner in the project."""
        with self._gate():
            done = [q for q in self.queue(status=('applied',)) if q['item'] == item]
            st = self.store.state(self.project)
            lid = st['work'][item].get('lease')
            live = bool(lid and (st['leases'].get(lid) or {}).get('status') == 'active')
            if live:
                self.store.cancel(self.project, lid, by, 'owner' if by == 'owner' else 'controller', reason='cancelled by %s' % by)
            with self._db() as db:
                db.execute("UPDATE attempts SET status='cancelled' WHERE item=? AND status IN ('running','submitted')", (item,))
                n = db.execute("UPDATE queue SET status='dropped', evidence=?, updated=? WHERE item=? AND status IN ('queued','integrating')",
                               (json.dumps({'why': 'cancelled by %s' % by, 'decision': 'cancelled'}), self.now(), item)).rowcount
            if not live and not n and done:
                last = done[-1]
                return {'cancelled': False, 'integrated': last['result_head'], 'why': 'item %s was already integrated into %s at %s: that stands' % (
                    item, last['target'], str(last['result_head'])[:12])}
            return {'cancelled': bool(live or n), 'dropped': n}

    def keepalive(self):
        """Renew the leases of queued patches, so the queue's wait never expires a submitted attempt."""
        st = self.store.state(self.project)
        for q in self.queue(status=('queued', 'integrating')):
            l = st['leases'].get(q['lease_id']) or {}
            if l.get('status') == 'active' and l.get('deadline', 0) >= self.now():
                try:
                    self.store.renew(self.project, l, *self.ACTOR, ttl_s=self.ttl)
                except PS.StoreError:                        # paused, or the goal changed: the entry is checked again before use
                    pass

    # --- integration ------------------------------------------------------------------------------------------------------
    def approve_head(self, target, head, by='owner@example.com'):
        """The owner approves a target head that moved outside the coordinator (when the policy asks for it)."""
        if not SHA.match(str(head)):
            raise CoordinatorError('A head is a 40-hex commit.')
        self.store.run(self.project, 'approval.record', {'approval_id': 'target-%s-%s' % (target.replace('/', '-'), head[:12]),
                                                         'subject': 'target:' + target, 'digest': head}, by, 'owner')

    def _approved_head(self, target, head):
        st = self.store.state(self.project)
        return any(a.get('subject') == 'target:' + target and a.get('digest') == head for a in st['approvals'])

    def _needs_approval_on_move(self):
        rules = (self.store.state(self.project).get('policy') or {}).get('rules') or {}
        return bool(rules.get('approve_moved_target'))

    def frozen(self, item):
        """What an integration decision rests on, as one digest: the validators and the lab plan the coordinator requires, the project's
        policy, the approved goal (its plan, bases and limits) and the item as it was handed out. Taken when checking starts and again
        just before the target moves: a difference means the decision was made for something else."""
        st = self.store.state(self.project)
        w = st['work'][item]
        return _digest({'coordinator': self.policy, 'policy': st.get('policy'), 'goal': PS.binding(st, w.get('goal_id')),
                        'item': {k: w.get(k) for k in ('generation', 'verification', 'write_paths', 'depends')}})

    def integrate_next(self, target, _crash=None, _barrier=None):
        """Integrate the oldest queued patch on a target. Returns what happened. _barrier (tests): called once the validators have
        answered, before the decision is acted on."""
        self.keepalive()
        t = self.target(target)
        actual = self.git.head('refs/heads/' + t['branch'])
        if str(t['paused'] or '').startswith('blocked:'):    # an interrupted promotion left the target at a commit nobody decided on (S04)
            if not self._approved_head(target, actual):
                return {'status': 'paused', 'why': '%s. The owner approves the head %s first.' % (t['paused'], actual[:12])}
            with self._db() as db:
                db.execute('UPDATE targets SET head=?, paused=NULL WHERE name=?', (actual, target))
            t = self.target(target)
        if actual != t['head']:                              # moved outside the coordinator
            if self._needs_approval_on_move() and not self._approved_head(target, actual):
                with self._db() as db:
                    db.execute('UPDATE targets SET paused=? WHERE name=?', ('target moved to %s; the owner approves it first' % actual[:12], target))
                return {'status': 'paused', 'why': 'target %s moved to %s outside the coordinator: renewed approval needed' % (target, actual[:12])}
            with self._db() as db:                          # never reuse a verdict made on the old head: integrate fresh
                db.execute('UPDATE targets SET head=?, paused=NULL WHERE name=?', (actual, target))
            t = self.target(target)
        if self.queue(target, ('integrating', 'promoting')):
            return {'status': 'busy', 'why': 'another integration of %s is under way (after a crash: recover())' % target}
        nxt = self.queue(target, ('queued',))
        if not nxt:
            return {'status': 'idle'}
        q = nxt[0]
        st = self.store.state(self.project)
        lease, w = st['leases'].get(q['lease_id']) or {}, st['work'][q['item']]
        if lease.get('status') != 'active' or w['generation'] != q['generation']:
            self._set(q['seq'], 'dropped', evidence={'why': 'its lease is %s: a cancelled or replaced worker cannot publish' % lease.get('status')})
            return {'status': 'dropped', 'item': q['item']}
        if q['patch_id'] in self.git.patch_ids(t['approved_head'], actual):
            return self._applied(q, actual, actual, note='already on the target: not applied again')
        with self._db() as db:                              # one caller takes it
            took = db.execute("UPDATE queue SET status='integrating', base_head=?, updated=? WHERE seq=? AND status='queued'", (actual, self.now(), q['seq'])).rowcount
        if took != 1:
            return {'status': 'busy', 'why': 'another caller took %s' % q['item']}
        frozen = self.frozen(q['item'])
        path = os.path.join(self.dir, 'integrate-' + target.replace('/', '-'))
        self.git.drop_worktree(path)
        self.git.worktree(path, 'procurator/%s/integration' % target, actual)
        try:
            r = subprocess.run(['git', '-c', 'core.hooksPath=/dev/null', '-c', 'commit.gpgsign=false', 'cherry-pick', '--allow-empty', q['commit_sha']],
                               cwd=path, env=self.git.env, capture_output=True, timeout=120)
            if r.returncode != 0:
                self.git.run('cherry-pick', '--abort', cwd=path, check=False)
                return self._reject(q, {'why': 'does not apply on the target head %s' % actual[:12], 'conflict': r.stdout.decode(errors='replace')[-600:]})
            cand = self.git.run('rev-parse', 'HEAD', cwd=path)
            checks = self._check(cand, w, actual)
            checks.update(policy=frozen, candidate=cand, base_head=actual, ref_before=actual, ref_after=actual)
            if _barrier:
                _barrier()
            if checks['outcome'] == 'failed':
                return self._reject(q, {'why': 'the combined result fails its checks', 'candidate': cand, 'base_head': actual, 'checks': dict(checks, decision='rejected')})
            if checks['outcome'] != 'passed':
                return self._hold(q, cand, dict(checks, decision='held'))
            with self._gate():                               # S04: from here to the record, no cancellation can come between
                why = self._not_mine(q, frozen)
                if why:
                    with self._db() as db:                  # a cancellation has written its own record already
                        db.execute("UPDATE queue SET status='dropped', evidence=?, updated=? WHERE seq=? AND status='integrating'",
                                   (json.dumps({'why': why, 'decision': 'dropped', 'checks': dict(checks, decision='dropped')}, sort_keys=True), self.now(), q['seq']))
                    return {'status': 'dropped', 'item': q['item'], 'why': why}
                self._set(q['seq'], 'promoting', evidence={'intent': {'ref': 'refs/heads/' + t['branch'], 'old': actual, 'new': cand}, 'checks': dict(checks, decision='promoting')})
                if _crash == 'before-advance':
                    raise SystemExit('test crash before the target moved')
                if not self.git.update_ref('refs/heads/' + t['branch'], cand, actual):
                    now = self.git.head('refs/heads/' + t['branch'])
                    self._set(q['seq'], 'queued', base_head=None, evidence={'why': 'the target moved to %s while this was checked: integrate fresh' % now[:12], 'decision': 'requeued',
                                                                           'checks': dict(checks, decision='requeued', ref_after=now)})
                    return {'status': 'requeued', 'item': q['item'], 'why': 'the target moved during integration: integrate fresh'}
                if _crash == 'after-advance':
                    raise SystemExit('test crash after the target moved')
                return self._applied(q, actual, cand, checks=dict(checks, decision='promoted', ref_after=cand))
        finally:
            self.git.drop_worktree(path)

    def _not_mine(self, q, frozen):
        """Why this queue entry may not move the target now, or None. Called inside the gate."""
        row = next((x for x in self.queue(status=('integrating',)) if x['seq'] == q['seq']), None)
        if row is None:
            return 'it was cancelled while it was checked'
        st = self.store.state(self.project)
        lease, w = st['leases'].get(q['lease_id']) or {}, st['work'][q['item']]
        if lease.get('status') != 'active' or lease.get('deadline', 0) < self.now():
            return 'its lease is %s: a cancelled or expired worker cannot publish' % (lease.get('status') if lease.get('status') != 'active' else 'expired')
        if w['generation'] != q['generation'] or w.get('lease') != q['lease_id']:
            return 'the item was handed out again (generation %s, not %s): the old worker cannot publish' % (w['generation'], q['generation'])
        if self.frozen(q['item']) != frozen:
            return 'the plan or the policy changed while it was checked: the decision was made for something else'
        return None

    def _check(self, head, item, base=None):
        """Every required validator on the exact combined commit. outcome: 'passed' (all of them, on this commit), 'failed' (one ran on
        this commit and failed), else 'unavailable' (a required one is missing, or answered for something else)."""
        out = {'passed': False, 'outcome': 'unavailable', 'tests': None, 'lab': None, 'receipts': [], 'required': list(self.policy['validators'])}
        if not out['required']:
            out['receipts'].append({'validator': None, 'accepted': False, 'measured': False, 'observed': None,
                                    'reason': 'no validator is required: nothing would have checked the combined commit'})
            return out
        for name in out['required']:
            fn = self.verify if name == 'tests' else self.lab
            if fn is None:
                rc = {'validator': name, 'accepted': False, 'measured': False, 'observed': None, 'reason': 'the %s validator is required and not there' % name}
            else:
                try:
                    got = fn(self.git, head, item) if name == 'tests' else fn(head)
                except CoordinatorError:
                    raise
                except Exception as e:  # noqa: BLE001  a validator that broke is a result that is missing, never a pass
                    got, rc = None, {'validator': name, 'accepted': False, 'measured': False, 'observed': None, 'reason': 'the %s validator broke: %s' % (name, str(e)[:200])}
                else:
                    rc = tests_receipt(got, head) if name == 'tests' else lab_receipt(got, head, base or '', self.policy.get('lab_plan'))
                out[name] = got
            out['receipts'].append(rc)
            if not rc['accepted']:
                out['outcome'] = 'failed' if rc['measured'] else 'unavailable'
                return out                                   # as before: the lab is not asked about a commit whose tests fail
        out['passed'], out['outcome'] = True, 'passed'
        return out

    def _hold(self, q, cand, checks):
        """A patch that could not be checked: nothing moves, nothing is said to have failed. Its candidate stays under
        refs/procurator/held/<target>/<item>-g<n>; requeue() takes it up again once the validators answer."""
        why = next((r['reason'] for r in checks['receipts'] if not r['accepted']), 'not checked')
        ref = 'refs/procurator/held/%s/%s-g%d' % (q['target'], q['item'], q['generation'])
        self.git.run('update-ref', ref, cand)
        self._set(q['seq'], 'held', evidence={'why': why, 'decision': 'held', 'candidate': cand, 'base_head': checks.get('base_head'), 'checks': checks, 'ref': ref})
        return {'status': 'held', 'item': q['item'], 'why': why, 'ref': ref}

    def requeue(self, seq):
        """Take a held patch up again (the validators are back). It is integrated fresh; nothing of the old decision is reused."""
        with self._db() as db:
            n = db.execute("UPDATE queue SET status='queued', base_head=NULL, updated=? WHERE seq=? AND status='held'", (self.now(), seq)).rowcount
        if n != 1:
            raise CoordinatorError('Queue entry %s is not held.' % seq)

    def _set(self, seq, status, **kw):
        sets = dict(kw, status=status, updated=self.now())
        if 'evidence' in sets:
            sets['evidence'] = json.dumps(sets['evidence'], sort_keys=True)
        with self._db() as db:
            db.execute('UPDATE queue SET %s WHERE seq=?' % ', '.join('%s=?' % k for k in sets), list(sets.values()) + [seq])

    def _finish_attempt(self, q, outcome, summary):
        st = self.store.state(self.project)
        l = st['leases'].get(q['lease_id']) or {}
        if l.get('status') == 'active' and l.get('deadline', 0) >= self.now():
            self.store.complete(self.project, l, outcome, *self.ACTOR, summary=summary)
        a = next((x for x in self.attempts() if x['lease_id'] == q['lease_id']), None)
        if a:
            self.git.drop_worktree(a['worktree'])
            with self._db() as db:
                db.execute('UPDATE attempts SET status=? WHERE lease_id=?', ('integrated' if outcome == 'passed' else 'rejected', q['lease_id']))

    def _applied(self, q, base, head, checks=None, note=''):
        with self._db() as db:
            db.execute('UPDATE targets SET head=? WHERE name=?', (head, q['target']))
        self._set(q['seq'], 'applied', base_head=base, result_head=head, evidence={'checks': checks, 'note': note})
        self._finish_attempt(q, 'passed', 'integrated into %s at %s' % (q['target'], head[:12]))
        return {'status': 'applied', 'item': q['item'], 'head': head, 'note': note}

    def _reject(self, q, evidence):
        """The patch goes back to its owner. Its candidate stays: refs/procurator/rejected/<target>/<item>-g<n>, with evidence."""
        ref = 'refs/procurator/rejected/%s/%s-g%d' % (q['target'], q['item'], q['generation'])
        self.git.run('update-ref', ref, evidence.get('candidate') or q['commit_sha'])
        self._set(q['seq'], 'rejected', evidence=dict(evidence, ref=ref))
        self._finish_attempt(q, 'failed', 'rejected at integration: %s' % evidence['why'])
        return {'status': 'rejected', 'item': q['item'], 'why': evidence['why'], 'ref': ref}

    # --- restart ----------------------------------------------------------------------------------------------------------
    def recover(self):
        """After a restart: finish what an interrupted integration did, and sweep attempts whose leases ended."""
        out = []
        for q in self.queue(status=('promoting',)):          # S04: the intent says exactly which move was under way
            with self._gate():
                t = self.target(q['target'])
                actual = self.git.head('refs/heads/' + t['branch'])
                ev = q['evidence'] if isinstance(q['evidence'], dict) else json.loads(q['evidence'] or '{}')
                it, checks = ev.get('intent') or {}, ev.get('checks')
                if it.get('new') and actual and self.git.contains(actual, it['new']):
                    out.append(self._applied(q, it['old'], it['new'], checks=dict(checks or {}, decision='promoted', ref_after=actual),
                                             note='found on the target after a restart: not applied again'))
                elif actual == it.get('old'):
                    self._set(q['seq'], 'queued', base_head=None, evidence={'why': 'a restart came before the target moved: integrate fresh', 'decision': 'requeued', 'checks': checks})
                    out.append({'status': 'requeued', 'item': q['item']})
                else:
                    why = 'blocked: %s is at %s, neither the head before (%s) nor after (%s) the promotion of %s that a restart interrupted' % (
                        q['target'], actual[:12], str(it.get('old'))[:12], str(it.get('new'))[:12], q['item'])
                    with self._db() as db:
                        db.execute('UPDATE targets SET paused=? WHERE name=?', (why, q['target']))
                    self._set(q['seq'], 'held', evidence={'why': why, 'decision': 'blocked', 'candidate': it.get('new'), 'base_head': it.get('old'),
                                                          'checks': dict(checks or {}, decision='blocked', ref_after=actual)})
                    out.append({'status': 'blocked', 'item': q['item'], 'why': why})
        for q in self.queue(status=('integrating',)):
            t = self.target(q['target'])
            actual = self.git.head('refs/heads/' + t['branch'])
            if q['patch_id'] in self.git.patch_ids(q['base_head'] or t['approved_head'], actual):
                out.append(self._applied(q, q['base_head'], actual, note='found on the target after a restart: not applied again'))
            else:
                self._set(q['seq'], 'queued', base_head=None)
                out.append({'status': 'requeued', 'item': q['item']})
        self.store.sweep(self.project)
        st = self.store.state(self.project)
        for a in self.attempts(('running',)):
            if (st['leases'].get(a['lease_id']) or {}).get('status') != 'active':
                self.git.drop_worktree(a['worktree'])
                with self._db() as db:
                    db.execute("UPDATE attempts SET status='expired' WHERE lease_id=?", (a['lease_id'],))
                out.append({'status': 'expired', 'item': a['item']})
        return out

    # --- a whole goal (for tests and the serial-vs-parallel check) ------------------------------------------------------------
    def run(self, target, build, max_steps=200):
        """Drive one target until nothing is ready and the queue is empty. `build(attempt)` returns a commit (or None to give
        up). Returns the log of what happened, step by step, including how many attempts were running at once."""
        log = []
        for _ in range(max_steps):
            started = self.schedule(target)
            if started:
                log.append({'started': [s['item'] for s in started], 'running': len(self.attempts(('running',)))})
            for s in started:
                commit = build(s)
                if commit:
                    self.submit(s['lease']['lease_id'], s['worker'], commit)
                else:
                    self.store.complete(self.project, s['lease'], 'failed', *self.ACTOR, summary='the builder gave up')
                    with self._db() as db:
                        db.execute("UPDATE attempts SET status='failed' WHERE lease_id=?", (s['lease']['lease_id'],))
                    self.git.drop_worktree(s['worktree'])
            r = self.integrate_next(target)
            if r['status'] != 'idle':
                log.append(r)
            if r['status'] in ('paused', 'busy'):
                break
            if not started and r['status'] == 'idle':
                break
        return log
