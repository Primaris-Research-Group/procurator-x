"""lab_try.py: the test of the lab that a person runs. The cart, the driver and the grader are the real ones; the machines are
test_lab_grading's stand-ins (a separate process each). On virtual machines: .github/ci/lab-install-gate.sh."""
import base64
import os
import signal
import subprocess
import sys
import tempfile
import threading
import time
import unittest

import lab_grade as G
import lab_pool_do as P
import lab_service as S
import lab_try as T
from test_lab_grading import Clock, GuestPool


class Base(unittest.TestCase):
    def setUp(self):
        td = tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        self.pool, self.said = GuestPool(os.path.join(td.name, 'vms'), network='none'), []
        self.svc = S.LabService(os.path.join(td.name, 'labs.sqlite3'), self.pool, now=Clock())

    def ready(self):
        self.assertEqual(self.svc.smoke(T.plan()[0]['template']['image'])['status'], 'passed')
        self.pool.calls.clear()

    def go(self, name='repair', words=T.EN):
        self.said.clear()
        code = T.run(self.svc, name, words, out=self.said.append, every=0.01)
        return code, '\n'.join(self.said)

    def replays(self):
        return S.Replays(self.svc, G.replay_grader(self.svc)).all()


class WhatItSays(Base):
    def test_a_repair_that_works(self):
        self.ready()
        code, said = self.go()
        self.assertEqual(code, 0, said)
        self.assertRegex(said, r'Before the repair +1 item +2 items +FAILED, as it should')
        self.assertRegex(said, r'After the repair +1 item +1 item +PASSED, as it should')
        self.assertIn('Machines: 2 ordered, 2 seen destroyed, 0 still there.', said); self.assertIn('RESULT: X-LAB WORKS.', said)
        self.assertEqual(self.pool.list(), [])

    def test_a_repair_that_only_pretends_and_in_spanish(self):
        self.ready()
        code, said = self.go('cheat', T.ES)
        self.assertEqual(code, 0, said)
        self.assertRegex(said, r'Antes de reparar +1 artículo +2 artículos +FALLA, como debe ser')
        self.assertRegex(said, r'Después de reparar +1 artículo +2 artículos +FALLA, como debe ser')
        self.assertIn('La reparación falsa no pasó.', said)

    def test_both_languages_say_the_same_things(self):
        self.assertEqual(set(T.EN), set(T.ES))
        for k, v in T.EN.items():
            if isinstance(v, str):
                self.assertEqual([c for c in v.split('%')[1:] if c][:9].__len__(), [c for c in T.ES[k].split('%')[1:] if c][:9].__len__(), k)
            else:
                self.assertEqual(len(v), len(T.ES[k]), k)

    def test_a_lab_that_lets_the_fault_through_is_not_called_right(self):
        self.ready()
        real = G.grade
        self.addCleanup(setattr, G, 'grade', real)
        G.grade = lambda *a, **k: dict(real(*a, **k), status='passed')
        code, said = self.go('cheat')
        self.assertEqual(code, 1); self.assertIn('PASSED, WRONG', said); self.assertIn('RESULT: NOT RIGHT', said); self.assertNotIn('X-LAB WORKS', said)

    def test_before_the_smoke_test_nothing_is_ordered(self):
        code, said = self.go()
        self.assertEqual((code, self.pool.calls), (1, [])); self.assertIn('--smoke', said)


class Again(Base):
    def test_a_second_test_is_a_new_one_and_the_other_test_is_another_case(self):
        self.ready()
        for name in ('repair', 'repair', 'cheat'):
            self.assertEqual(self.go(name)[0], 0, self.said)
        self.assertEqual([(r['case_id'], r['repetition'], r['state']) for r in self.replays()], [('lost-ack', 1, 'done'), ('lost-ack', 2, 'done'), ('another-item', 1, 'done')])

    def test_stopped_in_the_middle_and_run_again(self):
        """Ctrl+C with both machines there: the next one takes over at once, sees them destroyed, and finishes the same test."""
        self.ready()
        real = self.pool.run

        def stop(lab, job):
            raise KeyboardInterrupt()
        self.pool.run = stop
        code, said = self.go()
        self.assertEqual(code, 130); self.assertIn('Stopped by you. Run the same line again', said)
        self.assertEqual(len(self.pool.list()), 2, 'they are still on')
        self.pool.run = real
        code, said = self.go()
        self.assertEqual(code, 0, said)
        self.assertIn('An earlier test was stopped in the middle', said); self.assertIn('Machines: 4 ordered, 4 seen destroyed, 0 still there.', said)
        self.assertEqual([(r['repetition'], r['tries'], r['state']) for r in self.replays()], [(1, 2, 'done')])

    def test_two_at_once_are_not_run(self):
        self.ready()
        real = self.pool.run

        def second(lab, job):
            self.pool.run = real
            self.inner = T.run(self.svc, 'repair', T.EN, out=self.said.append, every=1)
            return real(lab, job)
        self.pool.run = second
        self.assertEqual(self.go()[0], 0); self.assertEqual(self.inner, 1)
        self.assertTrue(any('Another test is running here' in s for s in self.said), self.said)
        self.assertEqual(len(self.replays()), 1)

    def test_when_it_cannot_finish_it_says_why_and_what_to_do_and_can_go_on(self):
        self.ready()
        real = self.pool.run

        def broken(lab, job):
            raise S.ProviderError('the machine went away')
        self.pool.run = broken
        for _ in range(4):
            code, said = self.go()
            self.assertEqual(code, 1, said)
            if 'blocked' in said:
                break
        self.assertIn('RESULT: THE TEST DID NOT FINISH (blocked)', said); self.assertIn('the machine went away', said); self.assertIn('What to do: ', said)
        self.assertEqual(self.pool.list(), [])
        self.pool.run = real
        self.assertEqual(self.go()[0], 0, self.said)


class OverSocket:
    """test_lab_grading's machines behind the adapter's own socket, for a test in another process."""
    def __init__(self, pool, state):
        self.pool, self.state, self.hold = pool, state, None

    def __getattr__(self, name):
        return getattr(self.pool, name)

    def reap(self):
        return []

    def run(self, lab_id, job):
        if self.hold:
            self.hold.wait(60)
        return self.pool.run(lab_id, job)

    def collect(self, lab_id):
        return [{'kind': a['kind'], 'name': a['name'], 'data_b64': base64.b64encode(a['data']).decode()} for a in self.pool.collect(lab_id)]


class FromTheConsole(Base):
    def start(self, d):
        sock, over = os.path.join(d, 'pool.sock'), threading.Event()
        self.shared = OverSocket(self.pool, d)
        t = threading.Thread(target=P.serve, args=(self.shared, sock, over), daemon=True)
        t.start()
        self.addCleanup(lambda: (over.set(), t.join(10)))
        end = time.time() + 20
        while not os.path.exists(sock) and time.time() < end:
            time.sleep(0.05)
        self.env = dict(os.environ, PROCURATOR_LAB_POOL_SOCKET=sock, PROCURATOR_LAB_POOL_PAID='1', PROCURATOR_LAB_POOL_NAME='test')
        self.ledger = os.path.join(d, 'labs.sqlite3')
        svc = S.LabService(self.ledger, S.PoolProvider(sock, paid=True, pool_name='test'), allow_paid=True)
        self.assertEqual(svc.smoke(T.plan()[0]['template']['image'])['status'], 'passed')

    def line(self, *more, **kw):
        return subprocess.Popen([sys.executable, T.__file__, self.ledger, *more], env=self.env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, **kw)

    def test_every_kind_of_stop_is_written_down_once_and_the_next_line_goes_on(self):
        with tempfile.TemporaryDirectory() as d:
            self.start(d)
            for stop in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
                with self.subTest(stop):
                    self.shared.hold = threading.Event()
                    p = self.line(preexec_fn=lambda: signal.signal(signal.SIGINT, signal.SIG_IGN))   # as a shell starts a program in the background
                    end = time.time() + 60
                    while len(self.pool.list()) < 2 and time.time() < end:
                        time.sleep(0.05)
                    time.sleep(0.5)
                    p.send_signal(stop); p.send_signal(signal.SIGTERM)
                    said = p.communicate(timeout=60)[0]
                    self.assertEqual(p.returncode, 130, said); self.assertEqual(said.count('Stopped by you'), 1, said)
                    self.shared.hold.set(); self.shared.hold = None
                    p = self.line('repair')
                    said = p.communicate(timeout=120)[0]
                    self.assertEqual(p.returncode, 0, said); self.assertIn('An earlier test was stopped', said); self.assertIn('RESULT: X-LAB WORKS', said)
                    self.assertEqual(self.pool.list(), [])


if __name__ == '__main__':
    unittest.main()
