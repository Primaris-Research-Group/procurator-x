"""X-LAB packet 06: disposable labs. A deterministic fake pool and a mock pool adapter; nothing is provisioned or paid for."""
import ast
import base64
import copy
import io
import json
import os
import socketserver
import subprocess
import sys
import tarfile
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import lab_archive as A
import lab_plan as L
import lab_service as S

FIX = HERE / 'lab_fixtures'
CAT = json.loads((FIX / 'catalog.json').read_text())
LAB = L.load((FIX / 'LAB.good.md').read_text(), CAT)
PLAN, DIGEST = LAB['resolved'], LAB['digest']
IMAGE = PLAN['template']['image']
BASE, CAND = 'b' * 40, 'c' * 40


def tar(files):
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode='w') as t:
        for name, data in files.items():
            info = tarfile.TarInfo(name)
            info.size = len(data)
            t.addfile(info, io.BytesIO(data))
    return buf.getvalue()


SOURCE = tar({'app/cart.py': b'def add(cart, item):\n    cart.append(item)\n', 'tests/test_cart.py': b'# synthetic\n'})
ARCHIVES = {'base': SOURCE, 'candidate': SOURCE}
FIXTURES = {'catalog.json': b'{"items": ["synthetic widget"]}'}


class Clock:
    def __init__(self):
        self.t = 1800000000.0

    def __call__(self):
        return self.t


class Base(unittest.TestCase):
    def setUp(self):
        self.td = tempfile.TemporaryDirectory()
        self.ledger = os.path.join(self.td.name, 'labs.sqlite3')
        self.clock = Clock()
        self.pool = S.FakePool()
        self.svc = self.service(self.pool)
        self.assertEqual(self.svc.smoke(IMAGE)['status'], 'passed')
        self.pool.calls.clear()
        self.pool.jobs.clear()

    def tearDown(self):
        self.td.cleanup()

    def service(self, pool, ledger=None, **kw):
        return S.LabService(ledger or self.ledger, pool, now=self.clock, **kw)

    def case(self, svc=None, attempt=1, archives=ARCHIVES, fixtures=FIXTURES, plan=PLAN):
        return (svc or self.svc).run_case('cart', plan, DIGEST, 'lost-ack', BASE, CAND, archives, fixtures, attempt)

    def live(self, pool=None):
        return [x['lab_id'] for x in (pool or self.pool).list()]


class Lifecycle(Base):
    def test_base_and_candidate_run_in_two_labs_and_both_are_retired(self):
        out = self.case()
        self.assertEqual((out['base']['status'], out['candidate']['status']), ('ran', 'ran'), out)
        self.assertNotEqual(out['base']['lab_id'], out['candidate']['lab_id'])
        for r in out.values():
            self.assertEqual(r['cleanup'], 'done')
            self.assertTrue(r['cleanup_receipt']['observed_gone'])
            self.assertEqual({a['kind'] for a in r['artifacts']}, {'state-diff', 'run-log'})
            for a in r['artifacts']:
                self.assertTrue(os.path.isfile(os.path.join(self.svc.artifacts, r['allocation'], a['sha256'])))
        self.assertEqual(self.live(), [])
        moves = [m['to_state'] for m in self.svc.moves(out['candidate']['allocation'])]
        self.assertEqual(moves, ['requested', 'provisioned', 'ready', 'running', 'collected', 'destroying', 'destroyed'])

    def test_illegal_moves_are_refused(self):
        a = self.svc.allocate('cart', PLAN, DIGEST, 'lost-ack', 'base', BASE, 1)
        self.svc.destroy(a['id'])
        for to in ('ready', 'running', 'provisioned', 'requested'):
            with self.assertRaises(S.LabBlocked):
                self.svc._move(a['id'], to)
        with self.assertRaisesRegex(S.LabBlocked, 'already has a lab'):
            self.svc.allocate('cart', PLAN, DIGEST, 'lost-ack', 'base', BASE, 1)

    def test_a_worker_crash_after_allocation_is_finished_by_the_sweeper(self):
        with self.assertRaises(SystemExit):
            self.svc.allocate('cart', PLAN, DIGEST, 'lost-ack', 'base', BASE, 1, _crash='after-provision')
        row = self.svc.allocations()[0]
        self.assertEqual((row['state'], row['lab_id']), ('requested', None))
        self.assertEqual(len(self.live()), 1, 'the pool made the lab; the ledger does not know its id')
        later = self.service(self.pool)                       # a new process, after the crash
        self.assertEqual(later.sweep(), [])                   # within the grace period, a live job may still be provisioning
        self.clock.t += S.GRACE_S + 1
        did = later.sweep()
        self.assertEqual(did, [{'allocation': row['id'], 'why': 'abandoned after allocation', 'state': 'destroyed'}])
        self.assertEqual(self.live(), [])
        self.assertEqual(later.get(row['id'])['state'], 'destroyed')

    def test_cancellation_before_and_during_a_run(self):
        a = self.svc.allocate('cart', PLAN, DIGEST, 'lost-ack', 'base', BASE, 1)
        self.assertEqual(self.svc.cancel(a['id'])['state'], 'destroyed')
        with self.assertRaisesRegex(S.LabBlocked, 'destroyed, not ready'):
            self.svc.run(a['id'], PLAN, 'lost-ack', SOURCE, FIXTURES)
        svc = self.svc
        self.pool.on_run = lambda lab, job: svc.cancel(next(r['id'] for r in svc.allocations(('running',)) if r['lab_id'] == lab))
        out = self.case(attempt=2)
        for r in out.values():
            self.assertEqual(r['status'], 'blocked')
            self.assertTrue(any('cancelled while it ran' in x for x in r['reasons']), r['reasons'])
            self.assertEqual(r['cleanup'], 'done')
        self.assertEqual(self.live(), [])

    def test_duplicate_destroy_and_a_lab_the_pool_already_lost(self):
        a = self.svc.allocate('cart', PLAN, DIGEST, 'lost-ack', 'base', BASE, 1)
        first = self.svc.destroy(a['id'])
        n = len([c for c in self.pool.calls if c[0] == 'destroy'])
        self.assertEqual(self.svc.destroy(a['id']), first)
        self.assertEqual(len([c for c in self.pool.calls if c[0] == 'destroy']), n, 'the second destroy asks the pool nothing')
        b = self.svc.allocate('cart', PLAN, DIGEST, 'lost-ack', 'base', BASE, 2)
        self.pool.labs[b['lab_id']]['gone'] = True            # the pool lost it on its own
        self.assertEqual(self.svc.destroy(b['id'])['state'], 'destroyed')
        c = self.svc.allocate('cart', PLAN, DIGEST, 'lost-ack', 'base', BASE, 3)
        self.svc._move(c['id'], 'destroying', note='crash mid-destroy')
        self.assertEqual(self.svc.sweep()[0]['state'], 'destroyed')
        self.assertEqual(self.live(), [])

    def test_expiry_and_the_concurrency_limit(self):
        a = self.svc.allocate('cart', PLAN, DIGEST, 'lost-ack', 'base', BASE, 1)
        self.svc.allocate('cart', PLAN, DIGEST, 'lost-ack', 'candidate', CAND, 1)
        with self.assertRaisesRegex(S.LabBlocked, 'allows 2 labs at once'):
            self.svc.allocate('cart', PLAN, DIGEST, 'edit-remove', 'base', BASE, 1)
        self.clock.t += 60 * PLAN['limits']['allocation_minutes'] + 1
        with self.assertRaisesRegex(S.LabBlocked, 'expired'):
            self.svc.run(a['id'], PLAN, 'lost-ack', SOURCE, FIXTURES)
        did = self.svc.sweep()
        self.assertEqual([d['why'] for d in did], ['expired'])
        self.assertEqual(self.live(), [])

    def test_leaked_labs_are_reconciled_and_foreign_ones_left_alone(self):
        self.pool.provision(S.NAMESPACE + 'leaked0000', {'limits': {'cpu': 1, 'memory_mb': 1, 'disk_mb': 1}})
        self.pool.provision('someone-else-123', {'limits': {'cpu': 1, 'memory_mb': 1, 'disk_mb': 1}})
        did = self.svc.sweep()
        self.assertEqual([d['why'] for d in did], ['leaked: no live allocation'])
        self.assertEqual([x['key'] for x in self.pool.list()], ['someone-else-123'])


class Quarantine(Base):
    def test_a_failed_destroy_alerts_and_blocks_reuse_until_destruction_is_confirmed(self):
        self.pool.fail_destroy = 1
        seen = []
        svc = self.service(self.pool, notify=seen.append)
        out = self.case(svc)
        failed = [r for r in out.values() if r['cleanup'] == 'failed']
        self.assertEqual(len(failed), 1)
        self.assertEqual(failed[0]['status'], 'ran', 'the run\'s own result stands beside the failed cleanup')
        self.assertEqual(len(svc.alerts(open_only=True)), 1)
        self.assertIn('could not be confirmed destroyed', seen[0])
        with self.assertRaisesRegex(S.LabBlocked, 'no new lab is leased'):
            svc.allocate('cart', PLAN, DIGEST, 'edit-remove', 'base', BASE, 1)
        r = subprocess.run([sys.executable, str(HERE / 'lab_service.py'), self.ledger, 'alerts'], capture_output=True, text=True)
        self.assertIn('open', r.stdout)
        self.assertIn('could not be confirmed destroyed', r.stdout)
        did = svc.sweep()                                     # the pool recovers: the retry confirms it gone
        self.assertEqual([d['state'] for d in did], ['destroyed'])
        self.assertEqual(svc.alerts(open_only=True), [])
        svc.allocate('cart', PLAN, DIGEST, 'edit-remove', 'base', BASE, 1)

    def test_a_lab_that_lingers_after_destroy_stays_quarantined(self):
        a = self.svc.allocate('cart', PLAN, DIGEST, 'lost-ack', 'base', BASE, 1)
        self.pool.linger = True
        self.assertEqual(self.svc.destroy(a['id'])['state'], 'quarantined')
        self.assertEqual(self.svc.sweep()[0]['state'], 'quarantined')
        self.assertEqual(len(self.svc.alerts()), 1, 'one alert, not one per retry')
        with self.assertRaises(S.LabBlocked):
            self.svc.allocate('cart', PLAN, DIGEST, 'lost-ack', 'candidate', CAND, 1)


class Blocking(Base):
    def blocked(self, pool, plan=PLAN, text=None, ledger=None):
        svc = self.service(pool, ledger)
        out = self.case(svc, plan=plan)
        for r in out.values():
            self.assertEqual(r['status'], 'blocked', out)
        joined = ' '.join(out['base']['reasons'] + out['candidate']['reasons'])
        if text:
            self.assertIn(text, joined)
        self.assertFalse([c for c in pool.calls if c[0] == 'run'], 'nothing ran')
        self.assertEqual([x for x in pool.list() if not x['key'].startswith('pxlab-smoke')], [])
        return joined

    def test_missing_isolation_unknown_network_or_no_runner_blocks_execution(self):
        for kw, text in (({'isolation': 'container'}, 'not a VM'), ({'isolation': None}, 'not a VM'),
                         ({'network': 'open'}, 'network policy is'), ({'network': None}, 'network policy is'),
                         ({'runner': False}, 'runner is unavailable'), ({'fresh': False}, 'fresh state'),
                         ({'env_names': ['PATH', 'GITHUB_TOKEN']}, 'credential-like environment'),
                         ({'home_files': ['.ssh/id_ed25519']}, 'credential files'),
                         ({'limits': {'cpu': 64, 'memory_mb': 4096, 'disk_mb': 20480}}, 'limit cpu')):
            with self.subTest(kw):
                pool = S.FakePool(**kw)
                ledger = os.path.join(self.td.name, 'l-%d.sqlite3' % len(os.listdir(self.td.name)))
                svc = self.service(pool, ledger)
                svc.smoke(IMAGE)
                with svc._db() as db:                          # the per-lab check must hold even if a smoke record says passed
                    db.execute("UPDATE smoke SET status='passed' WHERE provider=?", (pool.name,))
                pool.calls.clear()
                self.blocked(pool, text=text, ledger=ledger)

    def test_an_unknown_plan_network_or_no_provider_blocks_before_any_lab(self):
        plan = copy.deepcopy(PLAN)
        plan['network'] = 'internet'
        self.blocked(self.pool, plan=plan, text='Unknown network policy')
        self.assertFalse([c for c in self.pool.calls if c[0] == 'provision'])
        for i, prov in enumerate((S.Provider(), S.PoolProvider(os.path.join(self.td.name, 'no-such.sock')))):
            svc = self.service(prov)
            out = self.case(svc, attempt=10 + i)
            self.assertIn('smoke protocol is pending', out['base']['reasons'][0])
            self.assertIn('not run', out['candidate']['reasons'][0])
            with svc._db() as db:
                db.execute("INSERT OR REPLACE INTO smoke VALUES (?,?,?,?)", (prov.name, 0, 'passed', '{}'))
            out = self.case(svc, attempt=20 + i)
            self.assertIn('No lab', out['base']['reasons'][0])
            self.assertEqual(svc.get(out['base']['allocation'])['state'], 'refused')

    def test_no_fallback_to_running_the_target_on_the_controller(self):
        sentinel = os.path.join(self.td.name, 'RAN-ON-CONTROLLER')
        evil = tar({'run.sh': ('#!/bin/sh\ntouch %s\n' % sentinel).encode(), 'setup.py': ('open(%r, "w")\n' % sentinel).encode()})
        svc = self.service(S.PoolProvider(os.path.join(self.td.name, 'no-such.sock')))
        with svc._db() as db:
            db.execute("INSERT OR REPLACE INTO smoke VALUES (?,?,?,?)", (svc.provider.name, 0, 'passed', '{}'))
        out = svc.run_case('cart', PLAN, DIGEST, 'lost-ack', BASE, CAND, {'base': evil, 'candidate': evil}, FIXTURES, 1)
        self.assertEqual({r['status'] for r in out.values()}, {'blocked'})
        self.assertFalse(os.path.exists(sentinel))
        tree = ast.parse((HERE / 'lab_service.py').read_text())
        mods = {n.names[0].name.split('.')[0] for n in ast.walk(tree) if isinstance(n, ast.Import)} | \
               {n.module.split('.')[0] for n in ast.walk(tree) if isinstance(n, ast.ImportFrom) and n.module}
        self.assertFalse(mods & {'subprocess', 'pty', 'multiprocessing', 'runpy', 'importlib', 'ctypes'}, mods)
        names = {n.attr for n in ast.walk(tree) if isinstance(n, ast.Attribute)} | {n.id for n in ast.walk(tree) if isinstance(n, ast.Name)}
        self.assertFalse(names & {'system', 'popen', 'execv', 'execve', 'execvp', 'spawnv', 'spawnl', 'startfile', 'exec', 'eval', 'extractall'}, names)
        tree = ast.parse((HERE / 'lab_archive.py').read_text())
        calls = [n for n in ast.walk(tree) if isinstance(n, ast.Call) and getattr(n.func, 'attr', '') == 'run']
        self.assertEqual(len(calls), 1)
        self.assertEqual([e.value for e in calls[0].args[0].elts if isinstance(e, ast.Constant)][:2], ['git', '-C'])
        self.assertIn('archive', [e.value for e in calls[0].args[0].elts if isinstance(e, ast.Constant)])


class Guest(Base):
    def test_no_credentials_enter_the_guest(self):
        with mock.patch.dict(os.environ, {'GITHUB_TOKEN': 'ghp_' + 'A' * 36, 'ANTHROPIC_API_KEY': 'sk-ant-' + 'b' * 40,
                                          'PROCURATOR_LAB_POOL_SOCKET': '/run/pool.sock'}):
            out = self.case()
        self.assertEqual(out['candidate']['status'], 'ran')
        for job in self.pool.jobs:
            self.assertEqual(set(job), {'source', 'fixtures', 'driver', 'scenario', 'seed', 'timeout_s', 'env', 'run'})
            self.assertEqual(job['env'], {})
            self.assertEqual(job['source']['mode'], 'read-only')
            text = json.dumps(job)
            for secret in ('ghp_', 'sk-ant-', 'GITHUB_TOKEN', 'pool.sock'):
                self.assertNotIn(secret, text)
        self.assertEqual(self.pool.jobs[0]['driver'], PLAN['cases'][1]['driver'])

    def test_archives_and_fixtures_that_look_like_credentials_are_refused(self):
        bad = {'dotenv': tar({'app.py': b'x', '.env': b'A=1'}), 'key file': tar({'deploy/id_ed25519': b'k'}),
               'token text': tar({'config.py': b'TOKEN = "ghp_' + b'x' * 36 + b'"'}),
               'private key': tar({'k.txt': b'-----BEGIN OPENSSH PRIVATE KEY-----\nabc'}),
               'aws dir': tar({'.aws/credentials': b'[default]'}), 'traversal': tar({'../outside.py': b'x'}),
               'not a tar': b'plain bytes'}
        for i, (name, archive) in enumerate(bad.items()):
            with self.subTest(name):
                out = self.case(attempt=10 + i, archives={'base': SOURCE, 'candidate': archive})
                self.assertEqual(out['candidate']['status'], 'blocked')
                self.assertIn('Refused to send', out['candidate']['reasons'][0])
        n = len(self.pool.jobs)
        out = self.case(attempt=99, fixtures={'seed.json': b'{"key": "sk-ant-' + b'z' * 30 + b'"}'})
        self.assertEqual({r['status'] for r in out.values()}, {'blocked'})
        self.assertEqual(len(self.pool.jobs), n, 'refused before the lab saw anything')
        self.assertEqual(self.live(), [])

    def test_artifacts_are_bounded(self):
        small = copy.deepcopy(PLAN)
        small['limits']['artifact_mb'] = 1
        cases = {'over the size limit': [{'kind': 'state-diff', 'name': 'big.bin', 'data': b'x' * (1048576 + 1)}],
                 'a kind the plan does not keep': [{'kind': 'screenshot', 'name': 'shot.png', 'data': b'png'}],
                 'the service writes cleanup receipts': [{'kind': 'cleanup-receipt', 'name': 'r.json', 'data': b'{}'}],
                 'an unsafe name': [{'kind': 'trace', 'name': '../escape', 'data': b'x'}],
                 'too many': [{'kind': 'trace', 'name': 't%d' % i, 'data': b'x'} for i in range(S.MAX_ARTIFACTS + 1)]}
        for i, (name, arts) in enumerate(cases.items()):
            with self.subTest(name):
                self.pool.artifacts = arts
                out = self.case(attempt=20 + i, plan=small)
                self.assertEqual(out['candidate']['status'], 'blocked')
                self.assertIn('Artifacts refused', out['candidate']['reasons'][0])
                self.assertFalse(os.listdir(os.path.join(self.svc.artifacts, out['candidate']['allocation'])) if os.path.isdir(
                    os.path.join(self.svc.artifacts, out['candidate']['allocation'])) else False)
                self.assertEqual(out['candidate']['cleanup'], 'done')

    def test_the_pool_handing_out_one_lab_twice_is_refused(self):
        pool = S.FakePool(same_lab=True)
        svc = self.service(pool, os.path.join(self.td.name, 'same.sqlite3'))
        self.assertEqual(svc.smoke(IMAGE)['status'], 'passed')
        out = self.case(svc)
        self.assertEqual(out['candidate']['status'], 'blocked')
        self.assertIn('never share a lab', out['candidate']['reasons'][0])
        self.assertEqual(out['base']['status'], 'blocked')
        self.assertEqual(svc.get(out['candidate']['allocation'])['state'], 'refused')
        self.assertEqual(svc.get(out['base']['allocation'])['state'], 'destroyed')


class PaidAndSmoke(Base):
    def test_paid_labs_are_off(self):
        pool = S.FakePool(paid=True)
        for svc, reservation, text in ((self.service(pool), None, 'paid labs are off'),
                                       (self.service(pool, allow_paid=True), None, 'paid labs are off')):
            with svc._db() as db:
                db.execute("INSERT OR REPLACE INTO smoke VALUES (?,?,?,?)", (pool.name, 0, 'passed', '{}'))
            with self.assertRaisesRegex(S.LabBlocked, text):
                svc.allocate('cart', PLAN, DIGEST, 'lost-ack', 'base', BASE, 1, reservation)
        self.assertFalse([c for c in pool.calls if c[0] == 'provision'], 'no paid provision happened')
        a = self.service(pool, allow_paid=True).allocate('cart', PLAN, DIGEST, 'lost-ack', 'base', BASE, 1, 'r-lab-1')
        self.assertEqual(a['reservation'], 'r-lab-1')

    def test_the_smoke_protocol_records_four_checks_and_starts_pending(self):
        fresh = S.LabService(os.path.join(self.td.name, 'other.sqlite3'), S.FakePool(), now=self.clock)
        self.assertEqual(fresh.smoke_status(), {'status': 'pending', 'record': None})
        with self.assertRaisesRegex(S.LabBlocked, 'pending'):
            fresh.allocate('cart', PLAN, DIGEST, 'lost-ack', 'base', BASE, 1)
        rec = fresh.smoke(IMAGE)
        self.assertEqual(rec['checks'], {'fresh_state': True, 'resource_limits': True, 'no_credentials': True, 'observed_destruction': True})
        self.assertEqual(fresh.smoke_status()['status'], 'passed')
        for kw, check in (({'fresh': False}, 'fresh_state'), ({'limits': {'cpu': 99, 'memory_mb': 1, 'disk_mb': 1}}, 'resource_limits'),
                          ({'env_names': ['AWS_SECRET_ACCESS_KEY']}, 'no_credentials'), ({'linger_after_destroy': True}, 'observed_destruction')):
            with self.subTest(check):
                svc = S.LabService(os.path.join(self.td.name, check + '.sqlite3'), S.FakePool(**kw), now=self.clock)
                rec = svc.smoke(IMAGE)
                self.assertEqual(rec['status'], 'failed')
                self.assertFalse(rec['checks'][check])
                with self.assertRaisesRegex(S.LabBlocked, 'failed'):
                    svc.allocate('cart', PLAN, DIGEST, 'lost-ack', 'base', BASE, 1)

    def test_the_real_pool_smoke_is_pending_until_someone_runs_it(self):
        r = subprocess.run([sys.executable, str(HERE / 'lab_service.py'), os.path.join(self.td.name, 'box.sqlite3'), 'status'],
                           capture_output=True, text=True, env={'PATH': '/usr/bin:/bin'})
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(json.loads(r.stdout)['smoke']['status'], 'pending')
        r = subprocess.run([sys.executable, str(HERE / 'lab_service.py'), os.path.join(self.td.name, 'box.sqlite3'), 'smoke', IMAGE],
                           capture_output=True, text=True, env={'PATH': '/usr/bin:/bin'})
        self.assertEqual(r.returncode, 1)
        self.assertIn('provider error', r.stdout)


class Adapter(socketserver.StreamRequestHandler):
    """A mock of an operator pool's local adapter, backed by a FakePool."""
    def handle(self):
        req = json.loads(self.rfile.read().decode())
        self.server.seen.append(req)
        pool, op, args = self.server.pool, req['op'], req['args']
        try:
            if self.server.garbage:
                self.wfile.write(b'not json')
                return
            if op == 'provision':
                res = pool.provision(args['key'], args['request'])
            elif op == 'collect':
                res = [{'kind': a['kind'], 'name': a['name'], 'data_b64': base64.b64encode(a['data']).decode()} for a in pool.collect(args['lab_id'])]
            elif op == 'run':
                res = pool.run(args['lab_id'], args['job'])
            elif op == 'list':
                res = pool.list()
            else:
                res = getattr(pool, op)(args['lab_id'])
            rep = {'v': 1, 'ok': True, 'result': res}
        except S.NotFound:
            rep = {'v': 1, 'ok': False, 'error': 'not_found'}
        except S.ProviderError as e:
            rep = {'v': 1, 'ok': False, 'error': str(e)}
        self.wfile.write(json.dumps(rep).encode())


class PoolAdapter(Base):
    def setUp(self):
        super().setUp()
        self.sock = os.path.join(self.td.name, 'pool.sock')
        self.server = socketserver.ThreadingUnixStreamServer(self.sock, Adapter)
        self.server.pool, self.server.seen, self.server.garbage = S.FakePool(), [], False
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.prov = S.PoolProvider(self.sock, timeout_s=5)

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        super().tearDown()

    def test_a_case_through_the_pool_adapter(self):
        svc = self.service(self.prov)
        self.assertEqual(svc.smoke(IMAGE)['status'], 'passed')
        with mock.patch.dict(os.environ, {'GITHUB_TOKEN': 'ghp_' + 'A' * 36}):
            out = self.case(svc)
        self.assertEqual({r['status'] for r in out.values()}, {'ran'})
        self.assertEqual(self.server.pool.list(), [])
        ops = {r['op'] for r in self.server.seen}
        self.assertLessEqual(ops, set(S.PoolProvider.OPS))
        self.assertNotIn('ghp_', json.dumps(self.server.seen))
        self.assertEqual(svc.destroy(out['base']['allocation'])['state'], 'destroyed', 'duplicate destroy through the adapter')

    def test_bad_replies_and_unknown_operations(self):
        with self.assertRaisesRegex(S.ProviderError, 'not part of the pool protocol'):
            self.prov._call('shell', command='id')
        with self.assertRaises(S.NotFound):
            self.prov.destroy('fake-999')
        self.server.garbage = True
        with self.assertRaisesRegex(S.ProviderError, 'not JSON'):
            self.prov.list()


class Archive(unittest.TestCase):
    def test_git_archive_of_one_commit(self):
        with tempfile.TemporaryDirectory() as td:
            env = dict(os.environ, GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM='1', GIT_AUTHOR_NAME='t', GIT_AUTHOR_EMAIL='t@example.com',
                       GIT_COMMITTER_NAME='t', GIT_COMMITTER_EMAIL='t@example.com')
            git = lambda *a: subprocess.run(['git', '-C', td] + list(a), check=True, capture_output=True, env=env).stdout.decode().strip()
            git('init', '-q')
            Path(td, 'app.py').write_text('print(1)\n')
            git('add', 'app.py')
            git('commit', '-qm', 'one')
            sha = git('rev-parse', 'HEAD')
            Path(td, 'untracked.txt').write_text('not committed')
            Path(td, 'app.py').write_text('changed in the working tree\n')
            data = A.from_git(td, sha)
            with tarfile.open(fileobj=io.BytesIO(data)) as t:
                self.assertEqual(t.getnames(), ['app.py'])
                self.assertEqual(t.extractfile('app.py').read(), b'print(1)\n')
            self.assertEqual(S.scan_archive(data), [])
            for bad in ('HEAD', 'f' * 40, 'a; rm -rf /'):
                with self.assertRaises(A.ArchiveError):
                    A.from_git(td, bad)


class Manifest(unittest.TestCase):
    def test_registered_in_the_add_on(self):
        files = json.loads((HERE / 'addons' / 'x.json').read_text())['files']
        for f in ('lab_service.py', 'lab_archive.py', 'test_lab_service.py'):
            self.assertIn('integrations/web/' + f, files)


if __name__ == '__main__':
    unittest.main()
