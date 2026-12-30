"""X-LAB stage 1: the pool adapter on DigitalOcean, against a stand-in for its API (lab_fixtures/pool/cloud.py). No account, no internet, no
machine: what the program inside a lab does is .github/ci/lab_vm_gate.py, on real virtual machines."""
import hashlib
import io
import json
import os
import re
import socket
import subprocess
import sys
import tarfile
import tempfile
import threading
import time
import unittest
from unittest import mock
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE), str(HERE / 'lab_fixtures' / 'pool'), str(HERE / 'lab_guest')]

import cloud as C
import guest as GUEST
import lab_image as I
import lab_pool_do as P
import lab_service as S

REQ = {'image': 'sha256:' + 'a' * 64, 'limits': {'cpu': 1, 'memory_mb': 1024, 'disk_mb': 4096, 'minutes': 10}, 'network': 'none', 'labels': {}}
GOOD = {'state': 'ready', 'isolation': 'vm', 'network': 'none', 'runner': True, 'fresh': True, 'boot_id': 'b', 'limits': {'cpu': 1, 'memory_mb': 960, 'disk_mb': 3951},
        'env_names': ['PATH'], 'home_files': [], 'image': REQ['image'], 'problems': []}


class Clock:
    def __init__(self):
        self.t = 1798500000.0

    def __call__(self):
        return self.t

    def sleep(self, s):
        self.t += max(0.05, s)


class Quiet(P.Pool):
    """The adapter with a lab that answers as told, instead of ssh."""
    said, ssh_ok, asked = None, True, ()

    def _ssh(self, row, ip, command, data=b'', timeout=60):
        self.asked = list(self.asked) + [(row['name'], command, data, timeout)]
        if command == 'true' or 'tar -C /opt' in command:
            return subprocess.CompletedProcess([], 0 if self.ssh_ok else 255, b'placed\n', b'' if self.ssh_ok else b'Connection refused')
        op = command.split()[-1]
        r = (self.said or {}).get(op, {'health': GOOD, 'run': {'exit': 0, 'timed_out': False, 'seconds': 1.5}, 'collect': [], 'seal': {}}[op])
        return subprocess.CompletedProcess([], 0, json.dumps(r if isinstance(r, dict) and 'ok' in r else {'ok': True, 'result': r}).encode(), b'')


class Base(unittest.TestCase):
    def setUp(self):
        td = tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        self.dir, self.clock, self.cloud = td.name, Clock(), C.Cloud()
        self.http = C.server(self.cloud)
        self.addCleanup(self.http.server_close)
        self.addCleanup(self.http.shutdown)
        Path(self.dir, 'token').write_text(C.TOKEN + '\n')
        Path(self.dir, 'pool.json').write_text(json.dumps({'api': 'http://127.0.0.1:%d' % self.http.server_port}))
        self.quiet = mock.patch.object(P, 'log', lambda *a: self.logs.append(' '.join(map(str, a))))
        self.logs = []
        self.quiet.start()
        self.addCleanup(self.quiet.stop)
        self.pool = self.new()

    def new(self):
        return Quiet(self.dir, now=self.clock, sleep=self.clock.sleep)

    def ready(self, **kw):
        P.setup(self.pool, 'nyc3', '203.0.113.9')
        snap = self.cloud.id()
        self.cloud.snapshots[snap] = {'id': str(snap), 'name': 'x', 'resource_type': 'droplet', 'file': None}
        self.pool.save(images={REQ['image']: {'snapshot_id': snap}}, **kw)
        self.cloud.calls.clear()
        return self.pool

    def orders(self):
        return [c for c in self.cloud.calls if c[:2] == ('POST', '/v2/droplets')]


class Setup(Base):
    def test_it_refuses_a_team_that_holds_any_other_machine(self):
        self.cloud.add('procurator-main')
        with self.assertRaisesRegex(P.PoolError, r'reaches 1 other machine\(s\) \(procurator-main\).*a DigitalOcean team of their own'):
            P.setup(self.pool, 'nyc3', '203.0.113.9')
        self.assertEqual([c for c in self.cloud.calls if c[0] != 'GET'], [], 'nothing was made')

    def test_two_machines_do_not_share_a_team(self):
        """The firewall and the sweeper are the team's: a second controller would lock the first one out and destroy its labs."""
        P.setup(self.pool, 'nyc3', '203.0.113.9')
        with tempfile.TemporaryDirectory() as other:
            with open(os.path.join(other, 'token'), 'w') as f:
                f.write(C.TOKEN)
            second = Quiet(other)
            second.cloud, wall = self.pool.cloud, json.dumps(self.cloud.firewalls, sort_keys=True)
            with self.assertRaisesRegex(P.PoolError, r'another machine \(203\.0\.113\.9\) already controls the labs of this DigitalOcean team.*--take-over'):
                P.setup(second, 'nyc3', '203.0.113.77')
            self.assertEqual(json.dumps(self.cloud.firewalls, sort_keys=True), wall, 'nothing was changed')
            P.setup(second, 'nyc3', '203.0.113.77', take_over=True)
            self.assertEqual(len(self.cloud.firewalls), 1)
            self.assertIn('203.0.113.77', json.dumps(self.cloud.firewalls))

    def test_the_wall_lets_one_address_in_and_nothing_out(self):
        out = P.setup(self.pool, 'nyc3', '203.0.113.9')
        self.assertEqual((out['size'], out['usd_per_hour']), ('s-1vcpu-1gb', 0.00893), 'the cheapest that is big enough')
        f, = self.cloud.firewalls.values()
        self.assertEqual((f['inbound_rules'], f['outbound_rules'], f['tags']), ([{'protocol': 'tcp', 'ports': '22', 'sources': {'addresses': ['203.0.113.9']}}], [], [P.TAG]))
        P.setup(self.pool, 'nyc3', '203.0.113.10')
        self.assertEqual((len(self.cloud.firewalls), len(self.cloud.keys)), (1, 1), 'again: the same ones, not more')
        self.assertTrue(self.pool.walled())
        for bad in ({'outbound_rules': [{'protocol': 'tcp', 'ports': '443'}]}, {'tags': []}, {'inbound_rules': f['inbound_rules'] * 2},
                    {'inbound_rules': [{'protocol': 'tcp', 'ports': '22', 'sources': {'addresses': ['0.0.0.0/0']}}]}):
            now = next(iter(self.cloud.firewalls.values()))
            with mock.patch.dict(now, bad):
                self.assertFalse(self.pool.walled(), bad)
        for p in ('pool.json', 'id_ed25519'):
            self.assertEqual(os.stat(os.path.join(self.dir, p)).st_mode & 0o77, 0, p)
        self.assertEqual(os.stat(self.dir).st_mode & 0o77 if os.path.basename(self.dir) == 'x' else 0, 0)

    def test_what_is_missing_is_said_in_words(self):
        os.remove(os.path.join(self.dir, 'token'))
        with self.assertRaisesRegex(P.PoolError, 'No DigitalOcean token'):
            P.setup(self.pool, 'nyc3', '203.0.113.9')
        Path(self.dir, 'token').write_text('wrong')
        with self.assertRaisesRegex(P.PoolError, '401'):
            P.setup(self.pool, 'nyc3', '203.0.113.9')
        with self.assertRaisesRegex(P.PoolError, 'not set up'):
            self.pool.provision('pxlab-a', REQ)
        self.assertNotIn(C.TOKEN, json.dumps(self.logs))


class Lease(Base):
    def test_one_key_is_one_machine(self):
        p = self.ready()
        a = p.provision('pxlab-a', REQ)
        self.assertEqual(p.provision('pxlab-a', REQ), a); self.assertEqual(len(self.orders()), 1)
        body = self.orders()[0][2]
        self.assertEqual((body['name'], body['tags'], body['size'], body['ipv6']), ('pxlab-a', [P.TAG], 's-1vcpu-1gb', False))
        ud = json.loads(body['user_data'].split('\n', 1)[1])
        self.assertIn('PRIVATE KEY', ud['ssh_keys']['ed25519_private']); self.assertFalse(ud['ssh_pwauth']); self.assertNotIn(C.TOKEN, body['user_data'])
        self.assertEqual(ud['ssh_keys']['ed25519_public'], p.rows()[0]['host_key'], 'the machine that answers is the one that was ordered')
        with self.assertRaisesRegex(P.PoolError, 'given before with another request'):       # L01A: a key is one request's
            p.provision('pxlab-a', dict(REQ, limits=dict(REQ['limits'], memory_mb=REQ['limits']['memory_mb'] + 1)))
        self.assertEqual(len(self.orders()), 1); self.assertEqual(p.provision('pxlab-a', REQ), a, 'the first request still gets its lab')
        p.destroy(a['lab_id'])
        with self.assertRaisesRegex(P.PoolError, 'was used before'):
            p.provision('pxlab-a', REQ)

    def test_the_request_is_on_record_before_anything_is_ordered(self):
        p = self.ready()
        seen, real = [], p.cloud.call
        def call(method, path, body=None, missing_ok=False):
            if method == 'POST' and path == '/v2/droplets':
                seen.append([(r['name'], json.loads(r['request']) == REQ, r['lab_id']) for r in p.rows()])
            return real(method, path, body, missing_ok)
        p.cloud.call = call
        p.provision('pxlab-a', REQ)
        self.assertEqual(seen, [[('pxlab-a', True, None)]], 'the key and its request were written down before the order went out')

    def test_an_order_whose_answer_was_lost_is_found_not_repeated(self):
        p = self.ready()
        self.cloud.fault = lambda m, path, b: 'lost' if (m, path) == ('POST', '/v2/droplets') else None
        a = p.provision('pxlab-a', REQ)['lab_id']
        self.assertEqual((len(self.orders()), len(self.cloud.droplets)), (1, 1)); self.assertEqual(p.list(), [{'lab_id': a, 'key': 'pxlab-a'}])

    def test_an_order_that_was_refused_costs_nothing_and_can_be_made_again(self):
        p = self.ready()
        self.cloud.fault = lambda m, path, b: 422 if (m, path) == ('POST', '/v2/droplets') else None
        with self.assertRaisesRegex(P.PoolError, '422'):
            p.provision('pxlab-a', REQ)
        self.assertEqual((p.rows(), p.spent()), ([], 0)); self.cloud.fault = None
        p.provision('pxlab-a', REQ)

    def test_it_waits_when_there_are_too_many_calls_and_does_not_order_twice(self):
        p, n = self.ready(), []
        self.cloud.fault = lambda m, path, b: 429 if m == 'POST' and len(n) < 3 and not n.append(1) else None
        p.provision('pxlab-a', REQ)
        self.assertEqual(len(self.cloud.droplets), 1)
        self.cloud.fault = lambda m, path, b: 429
        with self.assertRaisesRegex(P.PoolError, '429'):
            p.list()

    def test_the_adapter_stopped_between_the_order_and_its_answer(self):
        p = self.ready()
        a = p.provision('pxlab-a', REQ)['lab_id']
        p._set('pxlab-a', lab_id=None)
        self.assertEqual(self.new().provision('pxlab-a', REQ)['lab_id'], a); self.assertEqual(len(self.orders()), 1)
        self.cloud.droplets.clear(); p._set('pxlab-a', lab_id=None)
        with self.assertRaisesRegex(P.PoolError, 'was lost; ask again'):
            self.new().provision('pxlab-a', REQ)

    def test_a_lab_that_never_answers_is_destroyed(self):
        p = self.ready()
        p.ssh_ok = False
        with self.assertRaisesRegex(P.PoolError, 'not ready after 300 s: Connection refused'):
            p.provision('pxlab-a', REQ)
        self.assertEqual(self.cloud.alive(), {}); self.assertIsNotNone(p.rows()[0]['gone'])

    def test_what_it_does_not_offer_it_refuses_before_it_orders(self):
        p = self.ready()
        for key, change, why in (('pxlab-a', {'image': 'sha256:' + 'b' * 64}, 'no image'), ('pxlab-a', {'network': 'internet'}, 'network policies'), ('other', {}, 'a lab key'),
                                 ('pxlab-A;x', {}, 'a lab key'), ('pxlab-a', {'limits': {'cpu': 1}}, 'names its limits'), ('pxlab-a', {'limits': dict(REQ['limits'], disk_mb=90000)}, 'has room for')):
            with self.assertRaisesRegex(P.PoolError, why):
                p.provision(key, dict(REQ, **change))
        self.assertEqual(self.orders(), [])


class Limits(Base):
    def test_two_labs_at_once(self):
        p = self.ready()
        a = p.provision('pxlab-a', REQ)['lab_id']; p.provision('pxlab-b', REQ)
        with self.assertRaisesRegex(P.PoolError, '2 labs are open, the most'):
            p.provision('pxlab-c', REQ)
        p.destroy(a); p.provision('pxlab-c', REQ)

    def test_the_daily_limit_counts_what_open_machines_could_still_cost(self):
        p = self.ready(price_hourly=1.0, usd_per_day=2.5)
        a = p.provision('pxlab-a', REQ)['lab_id']; p.provision('pxlab-b', REQ)
        self.clock.t += 60; p.destroy(a)
        self.assertLess(p.spent(), 0.2)
        p.provision('pxlab-c', REQ)                            # 0.02 spent, one open at most 1.00, one more 1.00
        p.save(max_labs=9)
        with self.assertRaisesRegex(P.PoolError, r'the daily limit of \$2\.50'):
            p.provision('pxlab-d', REQ)
        self.clock.t += 86400
        self.assertEqual(p.spent(), 0)

    def test_the_least_a_machine_costs_is_a_cent(self):
        self.assertEqual(P.Pool.price_of(3, 0.00893), 0.01); self.assertAlmostEqual(P.Pool.price_of(1800, 0.0357), 0.01785); self.assertAlmostEqual(P.Pool.price_of(5, 6.0), 0.1)

    def test_its_own_clock_ends_every_machine_that_is_too_old(self):
        p = self.ready()
        a = p.provision('pxlab-a', REQ)['lab_id']
        old = self.cloud.add('pxbuild-x', [P.TAG], created_at='2026-01-01T00:00:00Z')      # one this adapter has no record of
        other, tagged = self.cloud.add('web-1'), self.cloud.add('someone-else', [P.TAG])
        self.assertEqual(p.reap(), ['pxbuild-x']); self.assertIn(int(a), self.cloud.alive())
        self.clock.t += 61 * 60
        self.assertEqual(self.new().reap(), ['pxlab-a'])
        self.assertEqual(set(self.cloud.alive()), {other, tagged}, 'what is not its own stays'); self.assertNotIn(old, self.cloud.alive())
        p.save(max_labs=2); b = p.provision('pxlab-b', REQ)['lab_id']; del self.cloud.droplets[int(b)]; self.clock.t += 400
        p.reap(); self.assertEqual([r['why'] for r in p.rows("name='pxlab-b'")], ['found gone'])


class Use(Base):
    def test_health_is_what_the_lab_measured_and_every_doubt_stops_it(self):
        p = self.ready()
        a = p.provision('pxlab-a', REQ)['lab_id']
        h = p.health(a)
        self.assertEqual(S.attest(h, {'network': 'none'}, REQ['limits']), [])
        for change in ({'image': 'sha256:' + 'b' * 64}, {'problems': ['it can write in /etc']}, {'runner': False}, {'network': 'open'}):
            p.said = {'health': dict(GOOD, **change)}
            self.assertNotEqual(S.attest(p.health(a), {'network': 'none'}, REQ['limits']), [], change)
        p.said = None
        next(iter(self.cloud.firewalls.values()))['outbound_rules'] = [{'protocol': 'tcp', 'ports': '443'}]
        self.assertIn('network policy', ' '.join(S.attest(p.health(a), {'network': 'none'}, REQ['limits'])))
        self.assertEqual(p.health('999')['state'], 'gone'); self.assertEqual(p.health('../x')['state'], 'gone')

    def test_a_record_of_a_machine_that_is_gone_is_not_taken_for_the_one_that_is_there(self):
        p = self.ready(); a = p.provision('pxlab-a', REQ)
        with p._db() as db:                                   # an older record with the same machine number, long gone
            db.execute("INSERT INTO machines (name, lab_id, ordered, gone, price, request, host_key, why) VALUES ('pxlab-old', ?, 1, 2, 0.01, '{}', 'ssh-ed25519 OLD', 'asked')", (a['lab_id'],))
        self.assertEqual(p._open(a['lab_id'])[1]['name'], 'pxlab-a')

    def test_it_touches_only_its_own_machines(self):
        p = self.ready()
        mine = self.cloud.add('web-1')
        for f in (p.destroy, p.health, p.collect):
            with self.assertRaisesRegex(P.PoolError, 'not one of this pool'):
                f(str(mine))
        self.assertIn(mine, self.cloud.alive()); self.assertEqual(p.list(), [])

    def test_destroyed_means_seen_gone(self):
        p = self.ready()
        a = p.provision('pxlab-a', REQ)['lab_id']
        self.cloud.gone_s = 3600                               # it says yes, and the machine stays
        with self.assertRaisesRegex(P.PoolError, 'is still there'):
            p.destroy(a, wait_s=20)
        self.assertIsNone(p.rows()[0]['gone'])
        self.cloud.droplets.clear()
        with self.assertRaises(P.Gone):
            p.destroy(a)

    def test_the_way_to_the_lab(self):
        p = P.Pool(self.dir, now=self.clock, sleep=self.clock.sleep)
        P.setup(p, 'nyc3', '203.0.113.9')
        with mock.patch.object(P.subprocess, 'run') as run:
            run.return_value = subprocess.CompletedProcess([], 0, b'{"ok": true, "result": 1}\n', b'')
            self.assertEqual(p._guest({'name': 'pxlab-a', 'host_key': 'ssh-ed25519 AAAA'}, '198.51.100.7', 'collect', {}), 1)
        argv = run.call_args[0][0]
        for o in ('StrictHostKeyChecking=yes', 'BatchMode=yes', 'IdentitiesOnly=yes', 'ForwardAgent=no', 'HostKeyAlias=pxlab-a', 'GlobalKnownHostsFile=/dev/null'):
            self.assertIn(o, argv)
        self.assertEqual(argv[-2:], ['root@198.51.100.7', 'python3 -I /opt/pxlab/guest.py collect']); self.assertEqual(argv[1:3], ['-F', '/dev/null'])
        self.assertEqual(Path(self.dir, 'known-pxlab-a').read_text(), 'pxlab-a ssh-ed25519 AAAA\n')

    def test_a_run_gets_its_own_time_on_the_whole_way(self):
        """0.3.15: the client gave up after 60 seconds, whatever the job's own limit was, and a machine needs longer than that to start."""
        p = self.ready()
        a = p.provision('pxlab-a', REQ)['lab_id']
        p.run(a, {'timeout_s': 600, 'source': {}})
        self.assertGreaterEqual(p.asked[-1][3], 600)
        q = S.PoolProvider('/nowhere')
        self.assertGreater(q.patience('run', {'job': {'timeout_s': 600}}), p.asked[-1][3], 'the client outlasts the adapter, so the adapter\'s reason arrives')
        self.assertGreater(q.patience('provision', {}), p.cfg['ready_s'] + 60); self.assertGreater(q.patience('destroy', {}), 120); self.assertEqual(q.patience('list', {}), 60)


class Image(Base):
    def test_the_name_of_an_image_is_what_is_in_it(self):
        data, digest = I.bundle()
        with tarfile.open(fileobj=io.BytesIO(data)) as t:
            names = t.getnames(); inner = {n: t.extractfile(n).read() for n in names}
        self.assertEqual(names, sorted(['pxlab/image.json', 'pxlab/guest.py'] + ['pxlab/drivers/cart-client.v1/' + f for f in ('replay.py', 'scenarios.py', 'server.py')]))
        self.assertEqual(I.bundle(), (data, digest), 'the same files, the same image')
        cat = json.loads((HERE / 'lab_cart' / 'catalog.json').read_text())
        self.assertEqual(cat['templates']['cart-lab-v1']['image'], digest); m = I.manifest()
        self.assertEqual(m['drivers']['cart-client.v1']['digest'], cat['executables']['cart-client.v1']['digest'])
        with tempfile.TemporaryDirectory() as d:
            for n, b in inner.items():
                p = Path(d, n); p.parent.mkdir(parents=True, exist_ok=True); p.write_bytes(b)
            self.assertEqual(I.digest(GUEST.manifest_of(os.path.join(d, 'pxlab'), m)), digest)
            for n in names:
                if n.endswith('.json'):
                    continue
                p = Path(d, n); was = p.read_bytes(); p.write_bytes(was + b'#')
                self.assertNotEqual(I.digest(GUEST.manifest_of(os.path.join(d, 'pxlab'), m)), digest, n); p.write_bytes(was)

    def test_an_image_is_built_once_and_its_machine_is_destroyed(self):
        self.ready(); digest = I.bundle()[1]
        off = lambda m, path, b: self.cloud.droplets and [d.update(status='off') for d in self.cloud.droplets.values() if d['name'].startswith('pxbuild-') and any('seal' in a[1] for a in self.pool.asked)] and None
        self.cloud.fault = off; self.pool.said = {'seal': {'image': digest, 'kernel': 'k'}}
        r = P.build_image(self.pool)
        self.assertTrue(r['built']); self.assertEqual(r['digest'], digest); self.assertEqual(self.cloud.alive(), {})
        self.assertEqual(self.orders()[0][2]['image'], 'ubuntu-24-04-x64')
        self.assertFalse(P.build_image(self.pool)['built']); self.assertEqual(len(self.orders()), 1)
        self.cloud.snapshots.clear(); self.pool.said, self.pool.asked = {'seal': {'image': 'sha256:other'}}, ()
        with self.assertRaisesRegex(P.PoolError, 'the machine sealed sha256:other'):
            P.build_image(self.pool)
        self.assertEqual(self.cloud.alive(), {}, 'also when it fails')


class Socket(Base):
    def test_the_service_and_the_adapter_agree_from_end_to_end(self):
        p = self.ready(); p.now, p.sleep, p.cloud.sleep = time.time, lambda s: time.sleep(0.02), lambda s: None
        path, stop = os.path.join(self.dir, 'pool.sock'), threading.Event()
        t = threading.Thread(target=P.serve, args=(p, path, stop), daemon=True); t.start()
        self.addCleanup(t.join, 5); self.addCleanup(stop.set)
        for _ in range(200):
            if os.path.exists(path): break
            time.sleep(0.01)
        self.assertEqual(os.stat(path).st_mode & 0o777, 0o660)
        prov = S.PoolProvider(path, paid=True, pool_name='do')
        boots = iter(['b1', 'b2', 'b3'])
        real = p._ssh
        p._ssh = lambda row, ip, c, data=b'', timeout=60: subprocess.CompletedProcess([], 0, json.dumps({'ok': True, 'result': dict(GOOD, boot_id=next(boots))}).encode(), b'') if c.endswith(' health') else real(row, ip, c, data, timeout)
        svc = S.LabService(os.path.join(self.dir, 'labs.sqlite3'), prov, allow_paid=True)
        r = svc.smoke(REQ['image'])
        self.assertEqual((r['status'], r['notes']), ('passed', [])); self.assertEqual(self.cloud.alive(), {})
        with self.assertRaises(S.NotFound):
            prov.destroy('123')
        with self.assertRaisesRegex(S.ProviderError, 'a lab of this pool runs one case'):
            prov.reset('123')
        with self.assertRaisesRegex(P.PoolError, 'already running'):
            P.serve(self.new(), path + '2')

    def test_a_socket_that_is_there_answers_and_a_dead_one_is_replaced(self):
        p = self.ready(); p.now, p.sleep = time.time, lambda s: time.sleep(0.01)
        path, stop = os.path.join(self.dir, 'pool.sock'), threading.Event()
        dead = socket.socket(socket.AF_UNIX); dead.bind(path); dead.close()      # left by an adapter that died: a name nobody listens at
        with self.assertRaises(ConnectionRefusedError):
            socket.socket(socket.AF_UNIX).connect(path)
        seen = []
        real = os.replace
        def replace(a, b):
            if b == path:                                     # the moment the name appears: someone must already be listening behind it
                c = socket.socket(socket.AF_UNIX); c.settimeout(3); c.connect(a); c.close(); seen.append('listening')
            return real(a, b)
        os.replace = replace
        self.addCleanup(setattr, os, 'replace', real)
        t = threading.Thread(target=P.serve, args=(p, path, stop), daemon=True); t.start()
        self.addCleanup(t.join, 5); self.addCleanup(stop.set)
        for _ in range(300):
            if seen: break
            time.sleep(0.01)
        self.assertEqual(seen, ['listening'])
        self.assertEqual(S.PoolProvider(path, paid=True, pool_name='do').list(), [])
        self.assertEqual(os.stat(path).st_mode & 0o777, 0o660); self.assertFalse(os.path.lexists(path + '.new'))
        c = socket.socket(socket.AF_UNIX); c.connect(path); c.close()            # a look without a question: no answer owed, nothing logged as a fault
        self.assertEqual(S.PoolProvider(path, paid=True, pool_name='do').list(), [])

    def test_who_may_use_the_socket(self):
        import grp, pwd
        me, gid = os.getuid(), os.getgid()
        self.assertTrue(P.allowed_peer((1, me, gid), gid)); self.assertTrue(P.allowed_peer((1, 0, 0), gid), 'root')
        self.assertFalse(P.allowed_peer(None, gid), 'a caller the system does not name')
        other = next((u for u in pwd.getpwall() if u.pw_uid not in (0, me) and u.pw_gid != gid and u.pw_name not in grp.getgrgid(gid).gr_mem), None)
        if other:
            self.assertFalse(P.allowed_peer((1, other.pw_uid, other.pw_gid), gid), 'a user outside the pool\'s group, whatever the file mode says')
            self.assertTrue(P.allowed_peer((1, other.pw_uid, other.pw_gid), other.pw_gid, own=me), 'a user whose group is the pool\'s')
        self.assertFalse(P.allowed_peer((1, 4000000, 4000000), gid, own=me), 'a user this machine does not know')
        p = self.ready(); p.now, p.sleep = time.time, lambda s: time.sleep(0.01)
        path, stop = os.path.join(self.dir, 'pool.sock'), threading.Event()
        t = threading.Thread(target=P.serve, args=(p, path, stop), kwargs={'peer': lambda c: (1, 4000000, 4000000)}, daemon=True); t.start()
        self.addCleanup(t.join, 5); self.addCleanup(stop.set)
        for _ in range(200):
            if os.path.exists(path): break
            time.sleep(0.01)
        with self.assertRaisesRegex(S.ProviderError, 'this user may not use the lab pool'):
            S.PoolProvider(path, paid=True, pool_name='do').list()
        self.assertEqual(self.orders(), [])

    def test_only_so_many_requests_at_once(self):
        p = self.ready(); p.now, p.sleep = time.time, lambda s: time.sleep(0.01)
        hold, inside = threading.Event(), threading.Semaphore(0)
        def slow():
            inside.release(); hold.wait(10)
            return []
        p.list = slow
        path, stop = os.path.join(self.dir, 'pool.sock'), threading.Event()
        t = threading.Thread(target=P.serve, args=(p, path, stop), daemon=True); t.start()
        self.addCleanup(t.join, 5); self.addCleanup(stop.set); self.addCleanup(hold.set)
        for _ in range(200):
            if os.path.exists(path): break
            time.sleep(0.01)
        prov, out = S.PoolProvider(path, paid=True, pool_name='do'), []
        ts = [threading.Thread(target=lambda: out.append(prov.list()), daemon=True) for _ in range(P.MAX_CALLERS)]
        [x.start() for x in ts]
        for _ in range(P.MAX_CALLERS):
            self.assertTrue(inside.acquire(timeout=10))
        with self.assertRaisesRegex(S.ProviderError, 'ask again'):
            prov.list()                                       # one more than the pool answers at once
        hold.set(); [x.join(10) for x in ts]
        self.assertEqual(out, [[]] * P.MAX_CALLERS)
        self.assertEqual(prov.list(), [], 'and room again afterwards')

    def test_only_the_protocol(self):
        p = self.ready()
        for raw in (b'', b'{}', b'[1]', b'{"v":1,"op":"setup","args":{}}', b'{"v":1,"op":"list","args":{"x":1}}', b'{"v":2,"op":"list","args":{}}', b'{"v":1,"op":"destroy"}', b'\xff'):
            r = P.answer(p, raw)
            self.assertFalse(r['ok'], raw); self.assertNotIn('Traceback', r['error'])
        self.assertEqual(P.answer(p, b'{"v":1,"op":"list","args":{}}'), {'v': 1, 'ok': True, 'result': []})


class Guest(unittest.TestCase):
    """What can be checked without a machine. The walls themselves are tried from inside by lab_vm_gate.py."""

    def test_every_wall_of_the_sandbox_is_there(self):
        argv = GUEST.sandbox(['x'], {'cpu': 1, 'memory_mb': 1024}, 30)
        props = {argv[i + 1].split('=', 1)[0]: argv[i + 1].split('=', 1)[1] for i, a in enumerate(argv) if a == '-p'}
        for k, v in {'User': 'lab', 'PrivateNetwork': 'yes', 'ProtectSystem': 'strict', 'ReadWritePaths': '/lab/out', 'ProtectHome': 'yes', 'PrivateDevices': 'yes', 'NoNewPrivileges': 'yes',
                     'CapabilityBoundingSet': '', 'RestrictNamespaces': 'yes', 'RestrictSUIDSGID': 'yes', 'ProtectProc': 'invisible', 'MemoryMax': '1024M', 'MemorySwapMax': '0', 'CPUQuota': '100%',
                     'TasksMax': '256', 'RuntimeMaxSec': '30', 'KillMode': 'control-group', 'SystemCallFilter': '@system-service'}.items():
            self.assertEqual(props.get(k), v, k)
        for hidden in ('/var/lib/cloud', '/var/lib/pxlab', '/etc/ssh'):
            self.assertIn('-' + hidden, props['InaccessiblePaths'])
        self.assertEqual(argv[-2:], ['--', 'x'])

    def test_results_are_read_without_following_anything(self):
        with tempfile.TemporaryDirectory() as d:
            out = Path(d, 'out'); out.mkdir(); Path(d, 'secret').write_text('SECRET')
            m = {'drivers': {'x': {'artifacts': [['a', 'k'], ['link', 'k'], ['pipe', 'k'], ['hard', 'k'], ['dir', 'k'], ['big', 'k'], ['none', 'k']]}}}
            (out / 'a').write_text('fine'); (out / 'link').symlink_to(Path(d, 'secret')); os.mkfifo(out / 'pipe'); os.link(Path(d, 'secret'), out / 'hard'); (out / 'dir').mkdir()
            with open(out / 'big', 'wb') as f: f.truncate(GUEST.ARTIFACT_MAX + 1)
            with mock.patch.object(GUEST, 'OUT', str(out)), mock.patch.object(GUEST, 'image', lambda: (m, '', '')), mock.patch('sys.stderr', io.StringIO()) as err:
                got = GUEST.collect({})
            self.assertEqual([a['name'] for a in got], ['a']); self.assertEqual(err.getvalue().strip(), 'left out: link, pipe, hard, dir, big, none')

    def test_a_job_that_is_not_what_was_announced_is_not_run(self):
        with tempfile.TemporaryDirectory() as d:
            state = Path(d, 'state'); state.mkdir(); (state / 'limits.json').write_text('{"cpu":1,"memory_mb":64,"disk_mb":64}')
            m = {'drivers': {'x': {'digest': 'D', 'entry': 'e'}}}
            ran = []
            with mock.patch.object(GUEST, 'STATE', str(state)), mock.patch.object(GUEST, 'image', lambda: (m, 'I', 'I')), mock.patch.object(GUEST, 'in_sandbox', lambda *a: ran.append(a)):
                for job, why in (({'driver': {'id': 'y', 'digest': 'D'}}, 'not in this image'), ({'driver': {'id': 'x', 'digest': 'E'}}, 'not in this image'),
                                 ({'driver': {'id': 'x', 'digest': 'D'}, 'env': {'A': 'b'}}, 'brings no environment'),
                                 ({'driver': {'id': 'x', 'digest': 'D'}, 'source': {'data_b64': 'QQ==', 'format': 'tar', 'bytes': 1, 'sha256': 'no'}}, 'not the one that was announced')):
                    (state / 'used').unlink(missing_ok=True)
                    with self.assertRaisesRegex(ValueError, why):
                        GUEST.run(job)
                with self.assertRaisesRegex(ValueError, 'a lab runs one case'):
                    GUEST.run({'smoke': 'write-marker'})
            self.assertEqual(ran, [])


if __name__ == '__main__':
    unittest.main()
