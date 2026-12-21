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
"""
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
    '''
    ACTOR = ('controller', 'controller')

    def __init__(self, store, project, git, work_dir, db_path, builders=2, verify=None, lab=None, now=time.time, ttl_s=1800):
        if builders < 1:
            raise CoordinatorError('At least one builder.')
        self.store, self.project, self.git, self.dir, self.db_path = store, project, git, work_dir, db_path
        self.builders, self.verify, self.lab, self.now, self.ttl = int(builders), verify, lab, now, int(ttl_s)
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
        """Cancel an item's live attempt: its lease ends (packet 04 cleanup) and anything it queued is dropped, never published."""
        st = self.store.state(self.project)
        lid = st['work'][item].get('lease')
        if lid and (st['leases'].get(lid) or {}).get('status') == 'active':
            self.store.cancel(self.project, lid, by, 'owner' if by == 'owner' else 'controller', reason='cancelled by %s' % by)
        with self._db() as db:
            db.execute("UPDATE attempts SET status='cancelled' WHERE item=? AND status IN ('running','submitted')", (item,))
            db.execute("UPDATE queue SET status='dropped', evidence=?, updated=? WHERE item=? AND status='queued'",
                       (json.dumps({'why': 'cancelled by %s' % by}), self.now(), item))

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

    def integrate_next(self, target, _crash=None):
        """Integrate the oldest queued patch on a target. Returns what happened."""
        self.keepalive()
        t = self.target(target)
        actual = self.git.head('refs/heads/' + t['branch'])
        if actual != t['head']:                              # moved outside the coordinator
            if self._needs_approval_on_move() and not self._approved_head(target, actual):
                with self._db() as db:
                    db.execute('UPDATE targets SET paused=? WHERE name=?', ('target moved to %s; the owner approves it first' % actual[:12], target))
                return {'status': 'paused', 'why': 'target %s moved to %s outside the coordinator: renewed approval needed' % (target, actual[:12])}
            with self._db() as db:                          # never reuse a verdict made on the old head: integrate fresh
                db.execute('UPDATE targets SET head=?, paused=NULL WHERE name=?', (actual, target))
            t = self.target(target)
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
        self._set(q['seq'], 'integrating', base_head=actual)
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
            checks = self._check(cand, w)
            if not checks['passed']:
                return self._reject(q, {'why': 'the combined result fails its checks', 'candidate': cand, 'base_head': actual, 'checks': checks})
            if not self.git.update_ref('refs/heads/' + t['branch'], cand, actual):
                self._set(q['seq'], 'queued', base_head=None)
                return {'status': 'requeued', 'item': q['item'], 'why': 'the target moved during integration: integrate fresh'}
            if _crash == 'after-advance':
                raise SystemExit('test crash after the target moved')
            return self._applied(q, actual, cand, checks=checks)
        finally:
            self.git.drop_worktree(path)

    def _check(self, head, item):
        out = {'passed': True, 'tests': None, 'lab': None}
        if self.verify:
            v = self.verify(self.git, head, item)
            out['tests'] = v
            out['passed'] &= bool(v.get('passed'))
        if self.lab and out['passed']:
            lab = self.lab(head)
            out['lab'] = lab
            out['passed'] &= lab.get('verdict') == 'VERIFIED'
        return out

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
            if r['status'] == 'paused':
                break
            if not started and r['status'] == 'idle':
                break
        return log
