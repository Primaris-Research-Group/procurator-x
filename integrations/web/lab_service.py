"""Disposable labs (X-LAB packet 06): the trusted service that leases, uses and retires them. Standard library only.

Nothing here runs the code under test. A lab is a disposable, isolated Linux VM from a provider:
  - FakePool: deterministic and in memory, for tests and demonstrations.
  - PoolProvider: an operator-managed pool of VMs, reached through the pool's own narrowly scoped local adapter (a Unix socket
    on this host speaking one JSON object per line; see docs/disposable-labs.md). The adapter owns the pool's credentials.

There is no other way to run a lab. When no provider is available, or a lab cannot show VM isolation, a known network policy and
a working runner, the attempt is blocked: the controller never falls back to running the target itself.

    svc = LabService(ledger_path, provider)
    rec = svc.run_case(plan, plan_digest, case_id, base_sha, candidate_sha, archives, fixtures, attempt)
    svc.sweep()        # separately, on a timer: expire, reconcile with the pool, retry and quarantine

What enters a guest: a read-only source archive of one commit, synthetic fixtures, and the plan's driver by name. Never an
environment, a token or a key; archives and fixtures that look like they hold credentials are refused. What comes out: artifacts
of the plan's evidence kinds, within its size limit.

Every allocation is written to the ledger before the pool is asked for a lab, so a crash at any point leaves a record that the
sweeper can finish. A lab whose destruction cannot be confirmed is quarantined: an alert is raised and no new lab is leased from
that provider until a later sweep confirms it is gone.
"""
import base64
import hashlib
import io
import json
import os
import re
import socket
import sqlite3
import sys
import tarfile
import time
from contextlib import contextmanager

STATES = ('requested', 'provisioned', 'ready', 'running', 'collected', 'destroying', 'destroyed', 'quarantined', 'refused')
ACTIVE = ('requested', 'provisioned', 'ready', 'running', 'collected', 'destroying')
MOVES = {'requested': {'provisioned', 'destroying', 'destroyed', 'refused'},
         'provisioned': {'ready', 'destroying'},
         'ready': {'running', 'destroying', 'ready'},
         'running': {'collected', 'destroying'},
         'collected': {'ready', 'destroying'},
         'destroying': {'destroyed', 'quarantined'},
         'quarantined': {'destroyed', 'quarantined'},
         'destroyed': set(), 'refused': set()}
NAMESPACE = 'pxlab-'                  # every lab key this service makes starts with it; the sweeper touches nothing else
GRACE_S = 120                         # a 'requested' allocation older than this, with no live job, is the sweeper's
ISOLATION = ('vm',)
MAX_ARCHIVE = 64 * 1024 * 1024
MAX_FIXTURES = 16 * 1024 * 1024
MAX_ARTIFACTS = 64
SAFE_NAME = re.compile(r'^[A-Za-z0-9][A-Za-z0-9._-]{0,79}$')
SHA = re.compile(r'^[0-9a-f]{40}$')

# Credentials: names and contents that never enter a guest.
SECRET_FILES = re.compile(r'(^|/)(\.env(?!(?:\.[^/.]+)*\.(?:example|sample|template|dist)$)(\..*)?|id_(rsa|dsa|ecdsa|ed25519)(\.pub)?|\.npmrc|\.netrc|\.pypirc|\.git-credentials|'
                          r'credentials(\.json)?|\.dockercfg|config\.json\.secret|.*\.pem|.*\.p12|.*\.pfx|\.ssh/.*|\.aws/.*|\.config/gh/.*)$')
SECRET_TEXT = re.compile(rb'(gh[pousr]_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,}|sk-ant-[A-Za-z0-9_-]{10,}|sk-[A-Za-z0-9]{32,}|'
                         rb'AKIA[0-9A-Z]{16}|dop_v1_[0-9a-f]{20,}|xox[abprs]-[A-Za-z0-9-]{10,}|-----BEGIN [A-Z ]*PRIVATE KEY-----)')
SECRET_ENV = re.compile(r'(TOKEN|SECRET|PASSWORD|PASSWD|API_KEY|ACCESS_KEY|PRIVATE_KEY|CREDENTIAL)', re.I)


class LabBlocked(RuntimeError):
    """This attempt cannot run. Nothing ran; any lab it had is being destroyed."""

    def __init__(self, message, allocation=None):
        super().__init__(message)
        self.allocation = allocation


class ProviderError(RuntimeError):
    pass


class ProviderUnavailable(ProviderError):
    pass


class NotFound(ProviderError):
    pass


# ------------------------------------------------------------------------------------------------------------- providers
class Provider:
    """The six operations every lab provider offers, plus list(). Each call names the lab by the id provision() returned.

    provision(key, request) -> {'lab_id'}      idempotent per key: asking again with the same key returns the same lab
    health(lab_id)          -> {'state': 'ready'|'starting'|'gone', 'isolation', 'network', 'runner': bool, 'fresh': bool,
                                'boot_id', 'limits': {cpu, memory_mb, disk_mb}, 'env_names': [...], 'home_files': [...]}
    reset(lab_id)           -> health after a reset to the image's fresh state
    run(lab_id, job)        -> {'exit': int, 'timed_out': bool, 'seconds': float}
    collect(lab_id)         -> [{'kind', 'name', 'data': bytes}]
    destroy(lab_id)         -> None; NotFound when the lab is already gone
    list()                  -> [{'lab_id', 'key'}] for every lab the provider holds
    """
    name = 'abstract'
    paid = False

    def provision(self, key, request):
        raise ProviderUnavailable('No lab provider is configured.')

    def health(self, lab_id):
        raise ProviderUnavailable('No lab provider is configured.')

    def reset(self, lab_id):
        raise ProviderUnavailable('No lab provider is configured.')

    def run(self, lab_id, job):
        raise ProviderUnavailable('No lab provider is configured.')

    def collect(self, lab_id):
        raise ProviderUnavailable('No lab provider is configured.')

    def destroy(self, lab_id):
        raise ProviderUnavailable('No lab provider is configured.')

    def list(self):
        raise ProviderUnavailable('No lab provider is configured.')


class FakePool(Provider):
    """A deterministic pool in memory. Knobs simulate every failure the service must survive."""
    name = 'fake'

    def __init__(self, paid=False, isolation='vm', network='fixture-only', runner=True, fresh=True, fail_destroy=0,
                 same_lab=False, limits=None, env_names=(), home_files=(), artifacts=None, linger_after_destroy=False):
        self.paid, self.isolation, self.network, self.runner, self.fresh = paid, isolation, network, runner, fresh
        self.fail_destroy, self.same_lab, self.limits = fail_destroy, same_lab, limits
        self.env_names, self.home_files, self.artifacts, self.linger = list(env_names), list(home_files), artifacts, linger_after_destroy
        self.labs, self.calls, self.jobs, self.n, self.on_run = {}, [], [], 0, None

    def _lab(self, lab_id):
        if lab_id not in self.labs or self.labs[lab_id]['gone']:
            raise NotFound(lab_id)
        return self.labs[lab_id]

    def provision(self, key, request):
        self.calls.append(('provision', key))
        for lid, l in self.labs.items():
            if l['key'] == key and not l['gone']:
                return {'lab_id': lid}
        live = sorted(lid for lid, l in self.labs.items() if not l['gone'])
        if self.same_lab and live:
            return {'lab_id': live[0]}
        self.n += 1
        lid = 'fake-%03d' % self.n
        self.labs[lid] = {'key': key, 'gone': False, 'boot': 'boot-%03d' % self.n, 'request': json.loads(json.dumps(request)), 'marker': False}
        return {'lab_id': lid}

    def health(self, lab_id):
        self.calls.append(('health', lab_id))
        if lab_id not in self.labs or self.labs[lab_id]['gone']:
            return {'state': 'gone'}
        l = self.labs[lab_id]
        lim = self.limits or {k: l['request']['limits'][k] for k in ('cpu', 'memory_mb', 'disk_mb')}
        return {'state': 'ready', 'isolation': self.isolation, 'network': self.network, 'runner': self.runner,
                'fresh': self.fresh and not l['marker'], 'boot_id': l['boot'], 'limits': lim,
                'env_names': list(self.env_names), 'home_files': list(self.home_files)}

    def reset(self, lab_id):
        self.calls.append(('reset', lab_id))
        self._lab(lab_id)['marker'] = False
        return self.health(lab_id)

    def run(self, lab_id, job):
        self.calls.append(('run', lab_id))
        l = self._lab(lab_id)
        self.jobs.append(json.loads(json.dumps(job)))
        l['marker'] = True
        if self.on_run:
            self.on_run(lab_id, job)
        return {'exit': 0, 'timed_out': False, 'seconds': 1.5}

    def collect(self, lab_id):
        self.calls.append(('collect', lab_id))
        self._lab(lab_id)
        if self.artifacts is not None:
            return [dict(a) for a in self.artifacts]
        return [{'kind': 'state-diff', 'name': 'state-diff.json', 'data': b'{"items":1,"mutations":1}'},
                {'kind': 'run-log', 'name': 'run.log', 'data': b'synthetic run log\n'}]

    def destroy(self, lab_id):
        self.calls.append(('destroy', lab_id))
        if self.fail_destroy:
            self.fail_destroy -= 1
            raise ProviderError('the pool could not stop %s' % lab_id)
        l = self._lab(lab_id)
        if not self.linger:
            l['gone'] = True

    def list(self):
        self.calls.append(('list', None))
        return [{'lab_id': lid, 'key': l['key']} for lid, l in sorted(self.labs.items()) if not l['gone']]


class PoolProvider(Provider):
    """An operator-managed pool of disposable Linux VMs, through its local adapter: a Unix socket on this host, one JSON
    request and one JSON reply per connection. The client sends only the operations below and checks every reply; the adapter
    holds whatever credentials the pool needs, and none of them pass through here."""
    name = 'pool'
    OPS = ('provision', 'health', 'reset', 'run', 'collect', 'destroy', 'list')
    MAX_REPLY = 96 * 1024 * 1024
    # How long each operation may take on real machines (0.3.15; it was 60 s for all, less than a machine needs to start, and a run was
    # given up after a minute whatever its own limit was). A run has its job's time and the way there and back on top.
    PATIENCE = {'provision': 420.0, 'health': 150.0, 'collect': 240.0, 'destroy': 200.0}

    def __init__(self, socket_path, paid=False, timeout_s=60.0, pool_name='pool'):
        self.path, self.paid, self.timeout, self.name = socket_path, bool(paid), float(timeout_s), 'pool:' + pool_name

    def _call(self, op, **args):
        if op not in self.OPS:
            raise ProviderError('Operation %r is not part of the pool protocol.' % op)
        if not self.path or not os.path.exists(self.path):
            raise ProviderUnavailable('The lab pool adapter is not reachable (no socket at %s).' % self.path)
        req = json.dumps({'v': 1, 'op': op, 'args': args}, sort_keys=True).encode() + b'\n'
        try:
            with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
                s.settimeout(self.patience(op, args))
                s.connect(self.path)
                s.sendall(req)
                s.shutdown(socket.SHUT_WR)
                buf = b''
                while True:
                    part = s.recv(65536)
                    if not part:
                        break
                    buf += part
                    if len(buf) > self.MAX_REPLY:
                        raise ProviderError('The pool adapter sent more than %d bytes.' % self.MAX_REPLY)
        except (OSError, socket.timeout) as e:
            raise ProviderUnavailable('The lab pool adapter did not answer: %s' % e)
        try:
            rep = json.loads(buf.decode())
        except ValueError:
            raise ProviderError('The pool adapter sent something that is not JSON.')
        if not isinstance(rep, dict) or rep.get('v') != 1 or not isinstance(rep.get('ok'), bool):
            raise ProviderError('The pool adapter reply is not {v: 1, ok, ...}.')
        if not rep['ok']:
            if rep.get('error') == 'not_found':
                raise NotFound(str(args.get('lab_id')))
            raise ProviderError('The pool refused %s: %s' % (op, str(rep.get('error'))[:300]))
        return rep.get('result')

    def patience(self, op, args):
        if op == 'run':
            return max(self.timeout, float((args.get('job') or {}).get('timeout_s') or 60) + 240.0)
        return max(self.timeout, self.PATIENCE.get(op, 0.0))

    def provision(self, key, request):
        r = self._call('provision', key=key, request=request)
        if not isinstance(r, dict) or not isinstance(r.get('lab_id'), str) or not SAFE_NAME.match(r['lab_id']):
            raise ProviderError('provision did not return a lab id.')
        return {'lab_id': r['lab_id']}

    def health(self, lab_id):
        r = self._call('health', lab_id=lab_id)
        if not isinstance(r, dict) or r.get('state') not in ('ready', 'starting', 'gone'):
            raise ProviderError('health did not return a state.')
        return r

    def reset(self, lab_id):
        r = self._call('reset', lab_id=lab_id)
        if not isinstance(r, dict):
            raise ProviderError('reset did not return health.')
        return r

    def run(self, lab_id, job):
        r = self._call('run', lab_id=lab_id, job=job)
        if not isinstance(r, dict) or isinstance(r.get('exit'), bool) or not isinstance(r.get('exit'), int) or not isinstance(r.get('timed_out'), bool):
            raise ProviderError('run did not return {exit, timed_out}.')
        return {'exit': r['exit'], 'timed_out': r['timed_out'], 'seconds': float(r.get('seconds') or 0)}

    def collect(self, lab_id):
        r = self._call('collect', lab_id=lab_id)
        if not isinstance(r, list):
            raise ProviderError('collect did not return a list.')
        out = []
        for a in r:
            if not isinstance(a, dict) or not isinstance(a.get('data_b64'), str):
                raise ProviderError('An artifact is {kind, name, data_b64}.')
            out.append({'kind': a.get('kind'), 'name': a.get('name'), 'data': base64.b64decode(a['data_b64'], validate=True)})
        return out

    def destroy(self, lab_id):
        self._call('destroy', lab_id=lab_id)

    def list(self):
        r = self._call('list')
        if not isinstance(r, list) or not all(isinstance(x, dict) and isinstance(x.get('lab_id'), str) for x in r):
            raise ProviderError('list did not return labs.')
        return [{'lab_id': x['lab_id'], 'key': str(x.get('key') or '')} for x in r]


# ------------------------------------------------------------------------------------------------------------- what may enter a guest
def scan_archive(data):
    """Problems with a source archive (a tar of one commit): too big, unsafe paths, links, credential files or contents."""
    out = []
    if len(data) > MAX_ARCHIVE:
        return ['the archive is larger than %d MB' % (MAX_ARCHIVE // 1048576)]
    try:
        with tarfile.open(fileobj=io.BytesIO(data), mode='r:') as t:
            for m in t.getmembers():
                n = m.name[2:] if m.name.startswith('./') else m.name
                if n.startswith('/') or '..' in n.split('/'):
                    out.append('unsafe path %s' % m.name)
                elif m.issym() or m.islnk() or m.isdev():
                    out.append('link or device %s' % m.name)
                elif SECRET_FILES.search(n):
                    out.append('credential file %s' % n)
                elif m.isfile():
                    if SECRET_TEXT.search(t.extractfile(m).read()):
                        out.append('credential-like text in %s' % n)
    except tarfile.TarError as e:
        out.append('not a tar archive: %s' % e)
    return out


def scan_fixtures(fixtures):
    out, total = [], 0
    if not isinstance(fixtures, dict):
        return ['fixtures are {name: bytes}']
    for name, data in fixtures.items():
        if not isinstance(name, str) or not SAFE_NAME.match(name) or not isinstance(data, (bytes, bytearray)):
            out.append('fixture %r is not a plain name with bytes' % (name,))
            continue
        total += len(data)
        if SECRET_FILES.search(name) or SECRET_TEXT.search(bytes(data)):
            out.append('fixture %s looks like it holds a credential' % name)
    if total > MAX_FIXTURES:
        out.append('fixtures are larger than %d MB' % (MAX_FIXTURES // 1048576))
    return out


def attest(health, plan, requested):
    """Why a lab must not be used (empty when it may): VM isolation, the plan's network policy, a runner, a fresh image,
    the requested limits, and no credentials in its environment or home."""
    out = []
    if not isinstance(health, dict) or health.get('state') != 'ready':
        return ['the lab is not ready (%s)' % (health or {}).get('state')]
    if health.get('isolation') not in ISOLATION:
        out.append('isolation is %r, not a VM' % health.get('isolation'))
    if health.get('network') != plan['network']:
        out.append('network policy is %r; the plan needs %r' % (health.get('network'), plan['network']))
    if health.get('runner') is not True:
        out.append('the runner is unavailable')
    if health.get('fresh') is not True:
        out.append('the lab is not in its image\'s fresh state')
    lim = health.get('limits') if isinstance(health.get('limits'), dict) else {}
    for k in ('cpu', 'memory_mb', 'disk_mb'):
        if not isinstance(lim.get(k), (int, float)) or lim[k] > requested[k] or lim[k] <= 0:
            out.append('limit %s is %r; requested %s' % (k, lim.get(k), requested[k]))
    bad_env = [n for n in health.get('env_names') or [] if SECRET_ENV.search(str(n))]
    if bad_env or not isinstance(health.get('env_names'), list):
        out.append('credential-like environment in the guest: %s' % (', '.join(bad_env) or 'unreported'))
    bad_home = [f for f in health.get('home_files') or [] if SECRET_FILES.search(str(f))]
    if bad_home or not isinstance(health.get('home_files'), list):
        out.append('credential files in the guest: %s' % (', '.join(bad_home) or 'unreported'))
    return out


# ------------------------------------------------------------------------------------------------------------- the service
class LabService:
    SCHEMA = '''
    CREATE TABLE IF NOT EXISTS allocations (id TEXT PRIMARY KEY, key TEXT UNIQUE NOT NULL, provider TEXT NOT NULL, project TEXT,
        plan TEXT, case_id TEXT, target TEXT, sha TEXT, attempt INTEGER, lab_id TEXT, state TEXT NOT NULL, created REAL, expires REAL,
        updated REAL, reason TEXT, reservation TEXT, receipt TEXT);
    CREATE TABLE IF NOT EXISTS moves (n INTEGER PRIMARY KEY AUTOINCREMENT, alloc TEXT, at REAL, from_state TEXT, to_state TEXT, note TEXT);
    CREATE TABLE IF NOT EXISTS alerts (n INTEGER PRIMARY KEY AUTOINCREMENT, at REAL, alloc TEXT, provider TEXT, text TEXT, resolved REAL);
    CREATE TABLE IF NOT EXISTS smoke (provider TEXT PRIMARY KEY, at REAL, status TEXT, record TEXT);
    '''

    def __init__(self, ledger_path, provider, now=time.time, allow_paid=False, notify=None, artifact_dir=None):
        self.path, self.provider, self.now, self.allow_paid = ledger_path, provider, now, bool(allow_paid)
        self.notify = notify
        self.artifacts = artifact_dir or os.path.join(os.path.dirname(os.path.abspath(ledger_path)), 'lab-artifacts')
        db = sqlite3.connect(self.path, timeout=30)
        try:
            db.executescript(self.SCHEMA)          # executescript commits on its own: outside the BEGIN IMMEDIATE wrapper
        finally:
            db.close()

    @contextmanager
    def _db(self):
        db = sqlite3.connect(self.path, timeout=30, isolation_level=None)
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

    # --- ledger ---------------------------------------------------------------------------------------------------------
    def get(self, alloc):
        with self._db() as db:
            r = db.execute('SELECT * FROM allocations WHERE id=?', (alloc,)).fetchone()
        return dict(r) if r else None

    def allocations(self, states=None):
        with self._db() as db:
            rows = [dict(r) for r in db.execute('SELECT * FROM allocations ORDER BY created, id')]
        return [r for r in rows if not states or r['state'] in states]

    def moves(self, alloc):
        with self._db() as db:
            return [dict(r) for r in db.execute('SELECT * FROM moves WHERE alloc=? ORDER BY n', (alloc,))]

    def alerts(self, open_only=False):
        with self._db() as db:
            rows = [dict(r) for r in db.execute('SELECT * FROM alerts ORDER BY n')]
        return [r for r in rows if not open_only or r['resolved'] is None]

    def _move(self, alloc, to, note='', **fields):
        with self._db() as db:
            r = db.execute('SELECT state FROM allocations WHERE id=?', (alloc,)).fetchone()
            if r is None:
                raise LabBlocked('No allocation %s.' % alloc)
            if to not in MOVES[r['state']]:
                raise LabBlocked('Allocation %s is %s; it cannot become %s.' % (alloc, r['state'], to))
            sets = dict(fields, state=to, updated=self.now())
            db.execute('UPDATE allocations SET %s WHERE id=?' % ', '.join('%s=?' % k for k in sets), list(sets.values()) + [alloc])
            db.execute('INSERT INTO moves (alloc, at, from_state, to_state, note) VALUES (?,?,?,?,?)', (alloc, self.now(), r['state'], to, note))
        return to

    def _alert(self, alloc, text):
        with self._db() as db:
            db.execute('INSERT INTO alerts (at, alloc, provider, text) VALUES (?,?,?,?)', (self.now(), alloc, self.provider.name, text))
        print('LAB ALERT: %s' % text, file=sys.stderr)
        if self.notify:
            try:
                self.notify(text)
            except Exception:      # an alert channel failing must not hide the alert: it is in the ledger either way
                pass

    # --- smoke ------------------------------------------------------------------------------------------------------------
    def smoke_status(self):
        with self._db() as db:
            r = db.execute('SELECT status, record FROM smoke WHERE provider=?', (self.provider.name,)).fetchone()
        return {'status': 'pending', 'record': None} if r is None else {'status': r['status'], 'record': json.loads(r['record'])}

    def smoke(self, image, limits=None):
        """The smoke protocol for this provider. Two labs, one after the other, from the same image:
           fresh state  - the first is fresh; a marker written by a run there is absent from the second, which boots anew
           limits       - each lab reports at most the requested cpu, memory and disk
           credentials  - neither has credential-like environment variables or credential files in its home
           destruction  - after destroy, the provider reports each lab gone and no longer lists it
        Recorded per provider. Until it has passed, the service leases no lab from that provider."""
        req = {'image': image, 'limits': dict(limits or {'cpu': 1, 'memory_mb': 1024, 'disk_mb': 4096, 'minutes': 10}),
               'network': 'none', 'labels': {'purpose': 'smoke'}}
        checks, labs, notes = {'fresh_state': False, 'resource_limits': False, 'no_credentials': False, 'observed_destruction': False}, [], []
        try:
            boots = []
            for i in range(2):
                key = NAMESPACE + 'smoke-%d-%d' % (int(self.now()), i)
                lab = self.provider.provision(key, req)['lab_id']
                labs.append(lab)
                h = self.provider.health(lab)
                boots.append((h.get('boot_id'), h.get('fresh')))
                lim = h.get('limits') or {}
                checks['resource_limits'] = (i == 0 or checks['resource_limits']) and all(
                    isinstance(lim.get(k), (int, float)) and 0 < lim[k] <= req['limits'][k] for k in ('cpu', 'memory_mb', 'disk_mb'))
                creds = attest(h, {'network': h.get('network')}, req['limits'])
                creds = [c for c in creds if c.startswith('credential')]
                checks['no_credentials'] = (i == 0 or checks['no_credentials']) and not creds
                notes += creds
                if i == 0:
                    self.provider.run(lab, {'smoke': 'write-marker', 'env': {}})
                self.provider.destroy(lab)
                gone = self.provider.health(lab).get('state') == 'gone' and lab not in [x['lab_id'] for x in self.provider.list()]
                checks['observed_destruction'] = (i == 0 or checks['observed_destruction']) and gone
            checks['fresh_state'] = bool(boots[0][1] and boots[1][1] and boots[0][0] and boots[0][0] != boots[1][0])
        except ProviderError as e:
            notes.append('provider error: %s' % e)
        status = 'passed' if all(checks.values()) else 'failed'
        record = {'provider': self.provider.name, 'image': image, 'at': self.now(), 'checks': checks, 'labs': labs, 'notes': notes, 'status': status}
        with self._db() as db:
            db.execute('INSERT OR REPLACE INTO smoke (provider, at, status, record) VALUES (?,?,?,?)', (self.provider.name, self.now(), status, json.dumps(record, sort_keys=True)))
        return record

    # --- one lab ------------------------------------------------------------------------------------------------------------
    def allocate(self, project, plan, plan_digest, case_id, target, sha, attempt, reservation=None, _crash=None):
        """Lease one lab for one target and make sure it may be used. Returns the allocation; raises LabBlocked otherwise."""
        if target not in ('base', 'candidate') or not SHA.match(str(sha)):
            raise LabBlocked('A lab is for the base or the candidate, at a 40-hex commit.')
        smoke = self.smoke_status()['status']
        if smoke != 'passed':
            raise LabBlocked('The %s provider\'s smoke protocol is %s; no lab is leased until it has passed.' % (self.provider.name, smoke))
        if self.provider.paid and not (self.allow_paid and reservation):
            raise LabBlocked('The %s provider charges for labs; paid labs are off (they need allow_paid and a budget reservation).' % self.provider.name)
        if plan.get('network') not in ('none', 'fixture-only'):
            raise LabBlocked('Unknown network policy %r: no lab is leased.' % plan.get('network'))
        quarantined = [r['id'] for r in self.allocations(('quarantined',)) if r['provider'] == self.provider.name]
        if quarantined:
            raise LabBlocked('Lab %s could not be confirmed destroyed; no new lab is leased from %s until it is.' % (quarantined[0], self.provider.name))
        lim = plan['limits']
        live = [r for r in self.allocations(ACTIVE) if r['project'] == project and r['plan'] == plan_digest]
        if len(live) >= lim['concurrent_labs']:
            raise LabBlocked('The plan allows %d labs at once; %d are open.' % (lim['concurrent_labs'], len(live)))
        key = NAMESPACE + hashlib.sha256(json.dumps([project, plan_digest, case_id, target, sha, attempt]).encode()).hexdigest()[:24]
        alloc = 'alloc-' + key[len(NAMESPACE):]
        t = self.now()
        try:
            with self._db() as db:
                db.execute('INSERT INTO allocations (id, key, provider, project, plan, case_id, target, sha, attempt, state, created, expires, updated, reservation) '
                           'VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)', (alloc, key, self.provider.name, project, plan_digest, case_id, target, sha, attempt,
                                                                   'requested', t, t + 60 * lim['allocation_minutes'], t, reservation))
                db.execute('INSERT INTO moves (alloc, at, from_state, to_state, note) VALUES (?,?,?,?,?)', (alloc, t, None, 'requested', 'ledger first'))
        except sqlite3.IntegrityError:
            raise LabBlocked('Attempt %s of %s/%s already has a lab (%s); a new attempt has a new number.' % (attempt, case_id, target, alloc))
        requested = {'cpu': 2, 'memory_mb': 4096, 'disk_mb': 20480, 'minutes': lim['allocation_minutes']}
        req = {'image': plan['template']['image'], 'limits': requested, 'network': plan['network'],
               'labels': {'project': project, 'plan': plan_digest[:16], 'case': case_id, 'target': target}}
        try:
            lab = self.provider.provision(key, req)['lab_id']
        except ProviderError as e:
            self._move(alloc, 'refused', note=str(e), reason='provider: %s' % e)
            raise LabBlocked('No lab: %s' % e, alloc)
        if _crash == 'after-provision':
            raise SystemExit('test crash after the pool made the lab')
        if any(r['lab_id'] == lab for r in self.allocations(ACTIVE) if r['id'] != alloc):
            self._move(alloc, 'refused', note='the pool returned a lab already in use', reason='lab %s is already in use' % lab)
            raise LabBlocked('The pool returned lab %s, which another allocation holds; base and candidate never share a lab.' % lab, alloc)
        self._move(alloc, 'provisioned', lab_id=lab)
        try:
            problems = attest(self.provider.health(lab), plan, requested)
        except ProviderError as e:
            problems = ['health: %s' % e]
        if problems:
            self.destroy(alloc, reason='refused: ' + '; '.join(problems))
            raise LabBlocked('Lab %s may not be used: %s' % (lab, '; '.join(problems)), alloc)
        self._move(alloc, 'ready')
        return self.get(alloc)

    def run(self, alloc, plan, case_id, archive, fixtures, timeout_s=600, run_id=None, clock_origin=None, variant=None):
        """Run the plan's driver for one case in a ready lab. The guest gets the read-only archive, the fixtures, the driver's
        name and digest, the seed, a run id and clock origin, a timeout and, for a held-out variant, its script; nothing else.
        Returns the provider's {exit, timed_out, seconds}."""
        a = self.get(alloc)
        if not a or a['state'] != 'ready':
            raise LabBlocked('Allocation %s is %s, not ready.' % (alloc, a and a['state']))
        if self.now() >= a['expires']:
            self.destroy(alloc, reason='expired before it ran')
            raise LabBlocked('Allocation %s expired.' % alloc)
        bad = scan_archive(archive) + scan_fixtures(fixtures)
        if bad:
            raise LabBlocked('Refused to send these into the lab: %s' % '; '.join(bad))
        if variant:                                          # a held-out variant: its own script and seed, the plan's driver
            case = next((c for c in plan['cases'] if c['scenario']['id'] == variant.get('scenario')), plan['cases'][0])
            case = dict(case, scenario={'id': variant.get('scenario'), 'version': 'holdout'}, seed=int(variant.get('seed', 0)))
        else:
            case = next(c for c in plan['cases'] if c['id'] == case_id)
        job = {'source': {'mode': 'read-only', 'format': 'tar', 'sha256': hashlib.sha256(archive).hexdigest(), 'bytes': len(archive),
                          'data_b64': base64.b64encode(archive).decode()},
               'fixtures': {n: base64.b64encode(bytes(d)).decode() for n, d in sorted(fixtures.items())},
               'driver': case.get('driver'), 'scenario': {'id': case['scenario']['id'], 'version': case['scenario']['version']},
               'seed': case['seed'], 'timeout_s': int(min(timeout_s, plan['limits']['allocation_minutes'] * 60)), 'env': {},
               'run': {'id': str(run_id or alloc), 'clock_origin': int(clock_origin if clock_origin is not None else self.now() * 1000)}}
        if variant:
            job['variant'] = variant['script']
        self._move(alloc, 'running')
        try:
            out = self.provider.run(a['lab_id'], job)
        except ProviderError as e:
            raise LabBlocked('The lab did not run the case: %s' % e)
        if self.get(alloc)['state'] != 'running':
            raise LabBlocked('Allocation %s was cancelled while it ran.' % alloc)
        return out

    def collect(self, alloc, plan):
        """Bounded artifacts: the plan's evidence kinds only, plain names, at most MAX_ARTIFACTS and the plan's size limit.
        Over the limit, nothing is kept and the attempt is blocked."""
        a = self.get(alloc)
        if not a or a['state'] != 'running':
            raise LabBlocked('Allocation %s is %s; nothing to collect.' % (alloc, a and a['state']))
        try:
            arts = self.provider.collect(a['lab_id'])
        except ProviderError as e:
            raise LabBlocked('Collecting from the lab failed: %s' % e)
        kinds = [k for k in plan['evidence'] if k != 'cleanup-receipt']        # the service writes the cleanup receipt itself
        limit = plan['limits']['artifact_mb'] * 1048576
        problems = []
        if len(arts) > MAX_ARTIFACTS:
            problems.append('%d artifacts; at most %d' % (len(arts), MAX_ARTIFACTS))
        if sum(len(x.get('data') or b'') for x in arts) > limit:
            problems.append('artifacts exceed the plan\'s %d MB' % plan['limits']['artifact_mb'])
        for x in arts:
            if x.get('kind') not in kinds or not SAFE_NAME.match(str(x.get('name'))) or not isinstance(x.get('data'), (bytes, bytearray)):
                problems.append('artifact %r of kind %r is not allowed' % (x.get('name'), x.get('kind')))
        if problems:
            raise LabBlocked('Artifacts refused: %s' % '; '.join(problems))
        refs = []
        d = os.path.join(self.artifacts, alloc)
        os.makedirs(d, exist_ok=True)
        for x in arts:
            digest = hashlib.sha256(bytes(x['data'])).hexdigest()
            with open(os.path.join(d, digest), 'wb') as f:
                f.write(bytes(x['data']))
            refs.append({'kind': x['kind'], 'ref': 'lab-artifact://%s/%s' % (alloc, digest), 'sha256': digest, 'bytes': len(x['data'])})
        self._move(alloc, 'collected')
        return refs

    def destroy(self, alloc, reason='done'):
        """Retire a lab and confirm it is gone. Safe to call again: a destroyed allocation returns its receipt. A destroy that
        fails, or a lab still present afterwards, quarantines the allocation and raises an alert."""
        a = self.get(alloc)
        if a is None:
            raise LabBlocked('No allocation %s.' % alloc)
        if a['state'] in ('destroyed', 'refused'):
            return json.loads(a['receipt'] or 'null') or {'allocation': alloc, 'state': a['state'], 'reason': a['reason']}
        if a['state'] != 'quarantined' and a['state'] != 'destroying':
            self._move(alloc, 'destroying', note=reason, reason=reason)
        lab = a['lab_id']
        try:
            if lab is None:                                  # the pool never answered: find the lab by its key, if there is one
                lab = next((x['lab_id'] for x in self.provider.list() if x['key'] == a['key']), None)
            if lab is not None:
                try:
                    self.provider.destroy(lab)
                except NotFound:
                    pass
                gone = self.provider.health(lab).get('state') == 'gone' and lab not in [x['lab_id'] for x in self.provider.list()]
            else:
                gone = True
        except ProviderError as e:
            gone, reason = False, '%s; destroy failed: %s' % (reason, e)
        if not gone:
            first = self.get(alloc)['state'] != 'quarantined'
            self._move(alloc, 'quarantined', note=reason, lab_id=lab)
            if first:
                self._alert(alloc, 'Lab %s (%s) could not be confirmed destroyed: %s. No new lab is leased from %s until it is.'
                            % (lab, alloc, reason, self.provider.name))
            return {'allocation': alloc, 'lab_id': lab, 'state': 'quarantined', 'reason': reason}
        receipt = {'allocation': alloc, 'lab_id': lab, 'state': 'destroyed', 'reason': reason, 'observed_gone': True, 'at': self.now()}
        was = self.get(alloc)['state']
        self._move(alloc, 'destroyed', note=reason, lab_id=lab, receipt=json.dumps(receipt, sort_keys=True))
        if was == 'quarantined':
            with self._db() as db:
                db.execute('UPDATE alerts SET resolved=? WHERE alloc=? AND resolved IS NULL', (self.now(), alloc))
        return receipt

    def cancel(self, alloc, by='owner'):
        return self.destroy(alloc, reason='cancelled by %s' % by)

    def _list(self):
        try:
            return self.provider.list()
        except ProviderError:
            return []

    # --- the sweeper (runs on its own, outside any job) -------------------------------------------------------------------
    def sweep(self):
        """Expire, reconcile and retry. Returns what it did. Safe to run at any time and as often as wanted."""
        now, did = self.now(), []
        for a in self.allocations(ACTIVE + ('quarantined',)):
            if a['provider'] != self.provider.name:
                continue
            stuck = a['state'] == 'requested' and now - a['created'] > GRACE_S
            if a['state'] == 'quarantined' or a['state'] == 'destroying' or now >= a['expires'] or stuck:
                why = 'expired' if now >= a['expires'] else 'retry' if a['state'] in ('quarantined', 'destroying') else 'abandoned after allocation'
                r = self.destroy(a['id'], reason=why)
                did.append({'allocation': a['id'], 'why': why, 'state': r['state']})
        known = {a['key']: a for a in self.allocations()}
        for x in self._list():
            if not x['key'].startswith(NAMESPACE):
                continue                                     # not ours: the sweeper never touches it
            a = known.get(x['key'])
            if a is None or a['state'] in ('destroyed', 'refused'):
                try:
                    self.provider.destroy(x['lab_id'])
                    did.append({'lab_id': x['lab_id'], 'why': 'leaked: no live allocation', 'state': 'destroyed'})
                except ProviderError as e:
                    self._alert(a['id'] if a else None, 'Leaked lab %s could not be destroyed: %s' % (x['lab_id'], e))
                    did.append({'lab_id': x['lab_id'], 'why': 'leaked', 'state': 'failed'})
        return did

    # --- one case: base and candidate in separate labs ------------------------------------------------------------------
    def run_case(self, project, plan, plan_digest, case_id, base_sha, candidate_sha, archives, fixtures, attempt, reservation=None,
                 run_id=None, clock_origin=None, variant=None):
        """Run one case on the base and the candidate, each in its own lab, and retire both whatever happens.
        Returns {'base': record, 'candidate': record}; a record's status is 'ran' or 'blocked' (grading is packet 07)."""
        recs = {t: {'target': t, 'sha': sha, 'image': plan['template']['image'], 'status': 'blocked', 'reasons': [], 'allocation': None,
                    'lab_id': None, 'artifacts': [], 'cleanup': None, 'started_at': self.now()}
                for t, sha in (('base', base_sha), ('candidate', candidate_sha))}
        try:
            for t in ('base', 'candidate'):                  # both labs exist at once, so they are certainly two labs
                try:
                    a = self.allocate(project, plan, plan_digest, case_id, t, recs[t]['sha'], attempt, reservation)
                    recs[t].update(allocation=a['id'], lab_id=a['lab_id'])
                except LabBlocked as e:
                    recs[t].update(allocation=e.allocation)
                    recs[t]['reasons'].append(str(e))
                    other = recs['base' if t == 'candidate' else 'candidate']
                    if not other['reasons']:
                        other['reasons'].append('not run: the %s lab could not be leased' % t)
                    return recs
            for t in ('base', 'candidate'):
                try:
                    r = self.run(recs[t]['allocation'], plan, case_id, archives[t], fixtures, run_id=run_id and '%s-%s' % (run_id, t),
                                 clock_origin=clock_origin, variant=variant)
                    recs[t].update(exit=r['exit'], timed_out=r['timed_out'], seconds=r['seconds'])
                    recs[t]['artifacts'] = self.collect(recs[t]['allocation'], plan)
                    recs[t]['status'] = 'ran'
                except LabBlocked as e:
                    recs[t]['reasons'].append(str(e))
            return recs
        finally:
            for t, rec in recs.items():
                if rec['allocation']:
                    receipt = self.destroy(rec['allocation'], reason='attempt finished')
                    rec['cleanup'] = 'done' if receipt['state'] in ('destroyed', 'refused') else 'failed'
                    rec['cleanup_receipt'] = receipt
                    if rec['cleanup'] != 'done':             # the run's own result stands; the failed cleanup is reported beside it
                        rec['reasons'].append('cleanup not confirmed: %s' % receipt.get('reason'))
                else:
                    rec['cleanup'] = 'done'                  # nothing was leased
                rec['finished_at'] = self.now()


def main(argv):
    """lab_service.py LEDGER (status | alerts | sweep | smoke IMAGE) with the pool adapter at $PROCURATOR_LAB_POOL_SOCKET.
    Without that socket every command still reads the ledger, and sweep and smoke report the pool unavailable."""
    if len(argv) < 3 or argv[2] not in ('status', 'alerts', 'sweep', 'smoke'):
        print('usage: lab_service.py LEDGER status|alerts|sweep|smoke IMAGE', file=sys.stderr)
        return 2
    prov = PoolProvider(os.environ.get('PROCURATOR_LAB_POOL_SOCKET', ''), paid=os.environ.get('PROCURATOR_LAB_POOL_PAID') == '1',
                        pool_name=os.environ.get('PROCURATOR_LAB_POOL_NAME', 'pool'))
    svc = LabService(argv[1], prov)
    if argv[2] == 'status':
        print(json.dumps({'smoke': svc.smoke_status(), 'open': svc.allocations(ACTIVE + ('quarantined',))}, indent=1, sort_keys=True, default=str))
    elif argv[2] == 'alerts':
        for a in svc.alerts():
            print('%s %s %s' % ('open    ' if a['resolved'] is None else 'resolved', time.strftime('%Y-%m-%d %H:%M', time.gmtime(a['at'])), a['text']))
    elif argv[2] == 'sweep':
        print(json.dumps(svc.sweep(), indent=1))
    else:
        if len(argv) < 4:
            print('smoke needs the image digest to test', file=sys.stderr)
            return 2
        r = svc.smoke(argv[3])
        print(json.dumps(r, indent=1, sort_keys=True))
        return 0 if r['status'] == 'passed' else 1
    return 0


if __name__ == '__main__':
    sys.exit(main(sys.argv))
