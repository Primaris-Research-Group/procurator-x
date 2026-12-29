"""X-LAB packet 04: budgets, approvals and worker leases on the project store, with a fake clock. Synthetic data only."""
import json
import os
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import project_store as PS

P, SHA_A = 'cart-fix', 'a' * 40
PRICES = {'api': {'unit': 'mtok', 'usd': 3.0}, 'runner': {'unit': 'minute', 'usd': 0.5}}
MAXU = {'api': 4, 'runner': 60}


class FakeClock:
    def __init__(self, t=1800000000):
        self.t = t

    def __call__(self):
        return self.t


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = os.path.join(self.tmp.name, 'projects.sqlite3')
        self.clock = FakeClock()
        self.s = PS.ProjectStore(self.path, now=self.clock)
        s = self.s
        s.run(P, 'project.create', {'owner': 'owner@example.com', 'title': 'Repair the double add', 'spend_ceiling_usd': 10,
                                    'repos': [{'repo': 'example-org/shop', 'base': 'main', 'sha': SHA_A}]}, 'owner@example.com', 'owner')
        s.run(P, 'budget.set', {'ceiling_usd': 10, 'cleanup_reserve_usd': 0, 'prices': PRICES, 'max_units': MAXU}, 'owner@example.com', 'owner')
        s.run(P, 'goal.revise', {'goal_id': 'g1', 'text': 'A lost acknowledgement never adds an item twice.', 'plan_digest': 'c' * 16,
                                 'baselines': {'example-org/shop': SHA_A}, 'allowed_paths': ['src/', 'tests/'], 'lab_digest': 'd' * 16, 'grader_version': 'eval-1'},
              'owner@example.com', 'owner')
        for wid, deps, kind in (('w1', [], 'implementation'), ('w2', [], 'implementation'), ('w3', [], 'review')):
            s.run(P, 'work.add', {'item': {'id': wid, 'goal_id': 'g1', 'kind': kind, 'title': 'Work ' + wid, 'depends': deps,
                                           'write_paths': ['src/cart/'] if kind == 'implementation' else [], 'retry_ceiling': 3}}, 'controller', 'controller')
        self.approve()

    def tearDown(self):
        self.tmp.cleanup()

    def approve(self, n=[0]):
        n[0] += 1
        b = PS.binding(self.s.state(P), 'g1')
        self.s.run(P, 'approval.record', {'approval_id': 'ap%d-%s' % (n[0], b[:6]), 'subject': 'goal:g1', 'digest': b}, 'owner@example.com', 'owner')

    def claim(self, wid='w1', who='worker-a', role='builder', ttl=60, **kw):
        return self.s.claim(P, wid, who, role, ttl_s=ttl, **kw)['lease']


class Leases(Base):
    def test_two_claims_for_one_task_have_one_winner(self):
        first = self.claim()
        with self.assertRaises(PS.Conflict):
            self.claim(who='worker-b')
        self.assertEqual(self.s.state(P)['work']['w1']['lease'], first['lease_id'])
        # a race between two processes' stores: still one winner
        wins, errors = [], []

        def go(who):
            try:
                wins.append(PS.ProjectStore(self.path, now=self.clock).claim(P, 'w2', who, 'builder', ttl_s=60)['lease']['worker'])
            except PS.StoreError as e:
                errors.append(str(e))
        ts = [threading.Thread(target=go, args=('racer-%d' % i,)) for i in range(4)]
        [t.start() for t in ts]
        [t.join() for t in ts]
        self.assertEqual(len(wins), 1, (wins, errors))
        self.assertEqual(len(errors), 3)
        self.assertEqual(self.s.state(P)['work']['w2']['generation'], 1)

    def test_an_expired_worker_cannot_overwrite_the_replacement(self):
        old = self.claim(ttl=60)
        self.clock.t += 61
        new = self.claim(who='worker-b', ttl=600)
        self.assertEqual((old['generation'], new['generation']), (1, 2))
        for attempt in (lambda: self.s.complete(P, old, 'passed', 'worker-a', 'builder', commit='b' * 40),
                        lambda: self.s.renew(P, old, 'worker-a', 'builder'),
                        lambda: self.s.reserve(P, 'w1', 'r-old', 'api', 'worker-a', 'builder', units=1, lease=old),
                        lambda: self.s.run(P, 'work.status', {'work_id': 'w1', 'status': 'done'}, 'worker-a', 'builder'),
                        lambda: self.s.run(P, 'attempt.record', {'attempt_id': 'x1', 'work_id': 'w1', 'outcome': 'passed'}, 'worker-a', 'builder')):
            with self.assertRaises(PS.StoreError):
                attempt()
        with self.assertRaisesRegex(PS.Conflict, 'generation'):        # the right lease id with another generation number
            self.s.complete(P, dict(new, generation=1), 'passed', 'worker-b', 'builder')
        self.s.complete(P, new, 'passed', 'worker-b', 'builder', commit='c' * 40)
        st = self.s.state(P)
        self.assertEqual((st['work']['w1']['status'], st['leases'][old['lease_id']]['status'], st['attempts']['w1-g2']['by']), ('done', 'expired', 'worker-b'))
        # and without a replacement: past its deadline a lease writes nothing; the timer expires it and cleanup follows
        l = self.claim('w2', ttl=60)
        self.clock.t += 61
        with self.assertRaises(PS.Conflict):
            self.s.complete(P, l, 'passed', 'worker-a', 'builder')
        self.assertEqual(len(self.s.sweep(P)), 1)
        st = self.s.state(P)
        self.assertEqual((st['leases'][l['lease_id']]['status'], st['work']['w2']['status']), ('expired', 'open'))
        self.assertIn({'lease_id': l['lease_id'], 'work_id': 'w2', 'why': 'expired'}, [m['payload'] for m in self.s.pending() if m['channel'] == 'cleanup'])

    def test_renew_moves_the_deadline_and_a_failed_attempt_reopens_until_the_ceiling(self):
        l = self.claim(ttl=60)
        self.clock.t += 50
        l = self.s.renew(P, l, 'worker-a', 'builder', ttl_s=300)['lease']
        self.assertEqual(l['deadline'], self.clock.t + 300)
        self.clock.t += 200
        self.s.complete(P, l, 'failed', 'worker-a', 'builder')
        self.assertEqual(self.s.state(P)['work']['w1']['status'], 'open')
        for _ in range(2):
            l = self.claim()
            self.s.complete(P, l, 'failed', 'worker-a', 'builder')
        w = self.s.state(P)['work']['w1']
        self.assertEqual((w['status'], w['attempts']), ('parked', 3))


class Money(Base):
    def test_two_six_dollar_reservations_against_a_ten_dollar_cap(self):
        self.s.reserve(P, 'w1', 'r1', 'api', 'controller', 'controller', units=2)          # 2 Mtok x $3 = $6
        with self.assertRaises(PS.StoreError):
            self.s.reserve(P, 'w2', 'r2', 'api', 'controller', 'controller', units=2)
        self.assertEqual(PS.money(self.s.state(P))['reserved'], 6.0)
        # racing: two stores, two $6 reservations, one succeeds
        self.s.run(P, 'budget.set', {'ceiling_usd': 16, 'prices': PRICES, 'max_units': MAXU}, 'owner@example.com', 'owner')   # $10 free beside r1's $6
        ok, refused = [], []

        def go(rid):
            try:
                ok.append(PS.ProjectStore(self.path, now=self.clock).reserve(P, 'w2', rid, 'api', 'controller', 'controller', units=2)['reservation'])
            except PS.StoreError as e:
                refused.append(str(e))
        ts = [threading.Thread(target=go, args=('race-%d' % i,)) for i in range(2)]
        [t.start() for t in ts]
        [t.join() for t in ts]
        self.assertEqual((len(ok), len(refused)), (1, 1), (ok, refused))
        self.assertIn('available under the ceiling', refused[0])
        self.assertLessEqual(PS.money(self.s.state(P))['reserved'], 16)

    def test_usage_callbacks_charge_once_and_late_receipts_reconcile_once(self):
        l = self.claim()
        self.s.reserve(P, 'w1', 'r1', 'api', 'worker-a', 'builder', units=1, lease=l)        # $3 bound
        for _ in range(3):
            self.s.usage(P, 'anthropic:msg_1', 1.2, 'anthropic', reservation_id='r1')
        st = self.s.state(P)
        self.assertEqual((st['spend']['total_usd'], st['reservations']['r1']['status'], st['reservations']['r1']['actual_usd']), (1.2, 'settled', 1.2))
        # a reservation released when its lease ended; its receipt arrives late: counted once, marked late
        self.s.reserve(P, 'w1', 'r2', 'api', 'worker-a', 'builder', units=1, lease=l)
        self.s.complete(P, l, 'passed', 'worker-a', 'builder')
        self.assertEqual(self.s.state(P)['reservations']['r2']['status'], 'released')
        for _ in range(2):
            self.s.usage(P, 'anthropic:msg_2', 0.7, 'anthropic', reservation_id='r2')
        st = self.s.state(P)
        self.assertEqual((st['spend']['total_usd'], st['reservations']['r2']['status']), (1.9, 'settled_late'))
        self.s.usage(P, 'anthropic:msg_2', 7.0, 'anthropic', reservation_id='r2')           # a contradicting copy: set aside
        self.assertEqual(self.s.state(P)['spend']['total_usd'], 1.9)
        self.assertEqual(len(self.s.state(P)['spend']['quarantined']), 1)

    def test_roles_and_leases_bound_what_may_be_reserved(self):
        l = self.claim()
        with self.assertRaises(PS.StoreError):
            self.s.reserve(P, 'w1', 'r1', 'storage', 'worker-a', 'builder', units=1, lease=l)   # not a builder's category
        with self.assertRaises(PS.StoreError):
            self.s.reserve(P, 'w1', 'r2', 'api', 'worker-a', 'builder', units=2, lease=l)      # $6 > a builder's $5 at a time
        with self.assertRaises(PS.StoreError):
            self.s.reserve(P, 'w1', 'r3', 'api', 'worker-a', 'builder', units=1)               # a worker reserves under its lease
        self.s.run(P, 'usage.subscription', {'key': 'plan:cycle-1', 'minutes': 42}, 'controller', 'controller')
        st = self.s.state(P)
        self.assertEqual((st['subscription_minutes'], st['spend']['total_usd']), (42.0, 0.0), 'plan time is never dollars')


class Account(Base):
    """Packet S06: one account. A reservation holds its unspent part until it is settled; what is late, unknown or contradicted stops
    new work until somebody has looked."""

    ALL = dict(PRICES, storage={'unit': 'call', 'usd': 1.0})

    def setUp(self):
        super().setUp()
        self.s.run(P, 'budget.set', {'ceiling_usd': 25, 'prices': self.ALL, 'max_units': {'api': 9, 'runner': 90, 'storage': 90}}, 'owner@example.com', 'owner')
        self.approve()

    def hold(self, rid, usd, wid='w1', store=None):
        return (store or self.s).reserve(P, wid, rid, 'storage', 'controller', 'controller', units=usd)

    def m(self):
        m = PS.money(self.s.state(P))
        self.assertAlmostEqual(m['spent'] + m['reserved'] + m['available'], m['ceiling'], 6)
        return (m['spent'], m['reserved'], m['available'])

    def res(self, rid):
        return self.s.state(P)['reservations'][rid]

    # 1. the hold is what is not spent yet
    def test_a_competing_reservation_sees_the_unspent_hold(self):
        self.hold('exp', 20)
        self.s.usage(P, 'trial-1', 4.8, 'runner', reservation_id='exp', final=False)
        self.assertEqual(self.m(), (4.8, 15.2, 5.0))
        for usd in (23, 20.2, 5.01):
            with self.assertRaisesRegex(PS.StoreError, r'\$5.00 is available'):
                self.hold('other', usd, 'w2')
        self.hold('other', 5, 'w2')
        self.assertEqual(self.m(), (4.8, 20.2, 0.0), 'spent and held together are the cap, never more')

    def test_partial_charges_come_off_the_same_hold_and_the_last_word_frees_the_rest_once(self):
        self.hold('exp', 10)
        for i, usd in enumerate((1, 2.5, 0.5)):
            self.s.usage(P, 'trial-%d' % i, usd, 'runner', reservation_id='exp', final=False)
            self.s.usage(P, 'trial-%d' % i, usd, 'runner', reservation_id='exp', final=False)      # the callback, again
        self.assertEqual(self.m(), (4.0, 6.0, 15.0)); self.assertEqual(self.res('exp')['status'], 'open')
        with self.assertRaisesRegex(PS.Conflict, 'was used'):
            self.s.release(P, 'exp')                                                               # used: not "never happened"
        self.s.settle(P, 'exp', 'done')
        self.assertEqual(self.m(), (4.0, 0.0, 21.0)); self.assertEqual((self.res('exp')['status'], self.res('exp')['unused_usd']), ('settled', 6.0))
        rev = self.s.state(P)['revision']
        self.assertTrue(self.s.settle(P, 'exp', 'done')['duplicate'])
        self.assertEqual((self.m(), self.s.state(P)['revision']), ((4.0, 0.0, 21.0), rev), 'nothing is given back twice')
        self.hold('one', 5)                                                                        # a receipt that says it is the last does the same
        self.s.usage(P, 'a', 2, 'x', reservation_id='one', final=False); self.s.usage(P, 'b', 1, 'x', reservation_id='one')
        self.assertEqual((self.m(), self.res('one')['status']), ((7.0, 0.0, 18.0), 'settled'))

    def test_more_than_was_held_is_counted_in_full(self):
        self.hold('exp', 3)
        self.s.usage(P, 'big', 4, 'x', reservation_id='exp', final=False)
        self.assertEqual((self.m(), self.res('exp')['overrun']), ((4.0, 0.0, 21.0), True))

    # 2. a cancelled or lost worker
    def test_a_cut_off_worker_keeps_its_hold_until_somebody_closes_it(self):
        l = self.claim()
        self.s.reserve(P, 'w1', 'r1', 'api', 'worker-a', 'builder', units=1, lease=l)              # $3
        self.s.usage(P, 'm1', 1.0, 'x', reservation_id='r1', final=False)
        self.s.cancel(P, l['lease_id'], 'owner@example.com')
        self.assertEqual((self.res('r1')['status'], self.m()), ('unsettled', (1.0, 2.0, 22.0)), 'its last call may still be billed')
        self.assertEqual([m['payload']['unsettled'] for m in self.s.pending() if m['channel'] == 'cleanup'], [['r1']], 'the cleanup is told which')
        self.s.usage(P, 'm2', 0.5, 'x', reservation_id='r1')                                       # the bill comes: nothing late about it
        self.assertEqual((self.res('r1')['status'], self.m(), PS.unreconciled(self.s.state(P))), ('settled', (1.5, 0.0, 23.5), {}))
        l = self.claim()                                                                           # and the next worker, whose lease runs out
        self.s.reserve(P, 'w1', 'r2', 'api', 'worker-a', 'builder', units=1, lease=l)
        self.clock.t += 120
        l3 = self.claim(who='worker-b')                                                            # replaced before the sweep saw it
        self.assertEqual((self.res('r2')['status'], self.m()), ('unsettled', (1.5, 3.0, 20.5)))
        self.s.release(P, 'r2', 'the provider has no call of it')
        self.assertEqual((self.res('r2')['status'], self.m()), ('released', (1.5, 0.0, 23.5)))
        self.s.reserve(P, 'w1', 'r3', 'api', 'worker-b', 'builder', units=1, lease=l3)
        self.s.usage(P, 'm3', 1, 'x', reservation_id='r3', final=False)
        self.s.complete(P, l3, 'passed', 'worker-b', 'builder')                                    # a worker that finished gives the rest back itself
        self.assertEqual((self.res('r3')['status'], self.m()), ('settled', (2.5, 0.0, 22.5)))

    # 3. at the boundary, together, and from another process
    def test_reservations_at_the_same_moment_admit_only_what_fits(self):
        self.hold('exp', 10)
        self.s.usage(P, 't', 4, 'x', reservation_id='exp', final=False)                            # $4 spent, $6 held: $15 left
        ok, refused, go = [], [], threading.Barrier(6)

        def one(i):
            s = PS.ProjectStore(self.path, now=self.clock)
            go.wait()
            try:
                self.hold('c%d' % i, 5, 'w2', s); ok.append(i)
            except PS.StoreError as e:
                refused.append(str(e))
        ts = [threading.Thread(target=one, args=(i,)) for i in range(6)]
        [t.start() for t in ts]; [t.join() for t in ts]
        self.assertEqual((len(ok), len(refused), self.m()), (3, 3, (4.0, 21.0, 0.0)), refused)
        r = subprocess.run([sys.executable, '-c', 'import sys, json; sys.path.insert(0, sys.argv[1]); import project_store as PS\n'
                            's = PS.ProjectStore(sys.argv[2]); print(json.dumps([PS.money(s.state(sys.argv[3])), s.verify(sys.argv[3])["ok"]]))',
                            str(HERE), self.path, P], capture_output=True, text=True, timeout=60)
        self.assertEqual(json.loads(r.stdout), [PS.money(self.s.state(P)), True], r.stderr)

    # 4. late, unknown, contradicted
    def waits(self, key, why):
        self.assertEqual(PS.unreconciled(self.s.state(P))[key]['why'], why)
        for work in (lambda: self.hold('new', 1, 'w2'), lambda: self.claim('w2', who='worker-b')):
            with self.assertRaisesRegex(PS.StoreError, r'%s is %s\)\. budget\.reconcile' % (key, why)):
                work()
        self.assertEqual(self.s.reserve(P, 'w2', 'clean-' + key, 'cleanup', 'controller', 'controller', usd=0)['reservation']['bound_usd'], 0, 'cleanup goes on')
        self.s.settle(P, 'clean-' + key)
        self.assertIn(key, [m['payload']['text'] for m in self.s.pending() if m['channel'] == 'owner'][-1], 'the owner is told')

    def goes_on(self):
        self.assertEqual(PS.unreconciled(self.s.state(P)), {})
        before = self.m()
        self.hold('probe-%d' % self.s.state(P)['revision'], 1, 'w2')
        self.assertEqual(self.m()[1], before[1] + 1)

    def test_a_late_charge_counts_at_once_and_new_work_waits(self):
        self.hold('r', 5); self.s.settle(P, 'r')
        self.s.usage(P, 'late', 2, 'x', reservation_id='r')
        self.assertEqual(self.m(), (2.0, 0.0, 23.0))
        self.waits('late', 'late')
        with self.assertRaisesRegex(PS.StoreError, 'counted as it came'):
            self.s.reconcile(P, 'late', 'x', usd=0)
        with self.assertRaises(PS.StoreError):
            self.s.run(P, 'budget.reconcile', {'key': 'late', 'reason': 'seen'}, 'worker-a', 'builder')     # not the worker's to wave through
        self.s.reconcile(P, 'late', 'the invoice came a day later')
        self.assertEqual(self.m(), (2.0, 0.0, 23.0)); self.goes_on()
        self.s.usage(P, 'late-0', 0, 'x', reservation_id='r')
        self.assertEqual(PS.unreconciled(self.s.state(P)), {}, 'nothing was spent: nothing to look at')

    def test_an_unknown_amount_keeps_the_whole_rest_held_until_it_is_known(self):
        with self.assertRaisesRegex(PS.StoreError, 'nothing else bounds it'):
            self.s.usage(P, 'lost', None, 'x')
        self.hold('r', 5)
        self.s.usage(P, 'known', 1, 'x', reservation_id='r', final=False)
        for _ in range(2):
            self.s.usage(P, 'lost', None, 'x', reservation_id='r')
        self.assertEqual((self.m(), self.res('r')['status']), ((1.0, 4.0, 20.0), 'unknown'))
        self.waits('lost', 'unknown')
        for f in (self.s.settle, self.s.release):
            with self.assertRaises(PS.Conflict):
                f(P, 'r')                                                                          # its money is not given back while that is open
        self.s.usage(P, 'other', 1, 'x', reservation_id='r')                                       # "the last one", but one is still missing
        self.assertEqual((self.m(), self.res('r')['status']), ((2.0, 3.0, 20.0), 'unknown'))
        self.s.reconcile(P, 'lost', 'the provider says so', usd=0.75)
        self.assertEqual((self.m(), self.res('r')['status']), ((2.75, 0.0, 22.25), 'settled')); self.goes_on()
        self.assertTrue(self.s.usage(P, 'lost', None, 'x', reservation_id='r')['duplicate'], 'its amount is known now')

    def test_the_amount_may_come_from_the_provider_itself_and_a_closed_reservation_holds_again(self):
        self.hold('r', 5); self.s.settle(P, 'r')
        self.s.usage(P, 'lost', None, 'x', reservation_id='r')
        self.assertEqual((self.m(), self.res('r')['status']), ((0.0, 5.0, 20.0), 'unknown'), 'the liability is back')
        with self.assertRaisesRegex(PS.StoreError, 'belongs to reservation r'):
            self.s.usage(P, 'lost', 2, 'x', reservation_id='none')
        self.s.usage(P, 'lost', 2, 'x', final=False)                                               # it need not say whose it is: that is on record
        self.assertEqual((self.m(), self.res('r')['status']), ((2.0, 3.0, 20.0), 'unsettled')); self.goes_on()
        self.s.settle(P, 'r')
        self.assertEqual(self.res('r')['unused_usd'], 3.0)

    def test_a_contradicted_receipt_holds_the_difference(self):
        self.hold('r', 5)
        self.s.usage(P, 'k', 2, 'x', reservation_id='r')
        for usd in (9, 4):
            self.s.usage(P, 'k', usd, 'x', reservation_id='r')
        self.assertEqual(self.m(), (2.0, 7.0, 16.0), 'as much as the higher copy says it could be')
        self.waits('k', 'disputed')
        with self.assertRaises(PS.StoreError):
            self.s.reconcile(P, 'k', 'no amount given')
        self.s.reconcile(P, 'k', 'the invoice says 4', usd=4)
        self.assertEqual((self.m(), self.res('r')['actual_usd']), ((4.0, 0.0, 21.0), 4.0)); self.goes_on()
        self.assertEqual(self.s.state(P)['spend']['receipts']['k']['reconciled_from'], 2)
        with self.assertRaisesRegex(PS.StoreError, 'No charge k waits'):
            self.s.reconcile(P, 'k', 'again', usd=0)
        self.assertTrue(self.s.verify(P)['ok'], self.s.verify(P))

    # 5. projects written before this
    BEFORE = [
        ['project.create', 'owner@example.com', 'owner', '2027-01-15T08:00:00Z', {'owner': 'owner@example.com', 'policy': None, 'repos': [], 'spend_ceiling_usd': None, 'title': 'Old'}],
        ['budget.set', 'owner@example.com', 'owner', '2027-01-15T08:00:00Z', {'ceiling_usd': 50.0, 'cleanup_reserve_usd': 0.0, 'max_units': {'api': 9.0}, 'prices': {'api': {'unit': 'mtok', 'usd': 1.0}}}],
        ['goal.revise', 'owner@example.com', 'owner', '2027-01-15T08:00:00Z', {'allowed_paths': None, 'baselines': {}, 'goal_id': 'g', 'grader_version': None, 'lab_digest': None, 'plan_digest': None, 'text': 'x'}],
        ['work.add', 'controller', 'controller', '2027-01-15T08:00:00Z', {'item': {'depends': [], 'goal_id': 'g', 'id': 'w1', 'kind': 'implementation', 'output_contract': '', 'read_paths': [], 'retry_ceiling': 3, 'role': 'builder', 'title': 'w1', 'verification': [], 'write_paths': []}}],
        ['work.add', 'controller', 'controller', '2027-01-15T08:00:00Z', {'item': {'depends': [], 'goal_id': 'g', 'id': 'w2', 'kind': 'implementation', 'output_contract': '', 'read_paths': [], 'retry_ceiling': 3, 'role': 'builder', 'title': 'w2', 'verification': [], 'write_paths': []}}],
        ['approval.record', 'owner@example.com', 'owner', '2027-01-15T08:00:00Z', {'approval_id': 'a', 'digest': 'f713bc3bbed39cb3c566abb8bf1e9491', 'subject': 'goal:g'}],
        ['budget.reserve', 'controller', 'controller', '2027-01-15T08:00:00Z', {'bound_usd': 5.0, 'category': 'api', 'lease_id': None, 'reservation_id': 'r1', 'units': 5, 'work_id': 'w1'}],
        ['spend.record', 'controller', 'controller', '2027-01-15T08:00:00Z', {'key': 'k1', 'reservation_id': 'r1', 'source': 'x', 'usd': 1.0, 'work_id': None}],
        ['spend.record', 'controller', 'controller', '2027-01-15T08:00:00Z', {'key': 'k2', 'reservation_id': 'r1', 'source': 'x', 'usd': 2.0, 'work_id': None}],
        ['lease.claim', 'b', 'builder', '2027-01-15T08:00:00Z', {'deadline': 1800000060, 'generation': 1, 'lease_id': 'w1#1', 'parent': None, 'replaces': None, 'role': 'builder', 'scope': {'categories': ['api', 'runner'], 'deadline': 1800000060, 'max_usd': 5.0, 'write_paths': []}, 'work_id': 'w1', 'worker': 'b'}],
        ['budget.reserve', 'b', 'builder', '2027-01-15T08:00:00Z', {'bound_usd': 2.0, 'category': 'api', 'lease_id': 'w1#1', 'reservation_id': 'r2', 'units': 2, 'work_id': 'w1'}],
        ['lease.cancel', 'owner@example.com', 'owner', '2027-01-15T08:00:00Z', {'lease_id': 'w1#1', 'reason': 'Cancelled by the owner.', 'work_id': 'w1'}],
        ['spend.record', 'controller', 'controller', '2027-01-15T08:00:00Z', {'key': 'k3', 'reservation_id': 'r2', 'source': 'x', 'usd': 0.5, 'work_id': None}],
        ['spend.record', 'controller', 'controller', '2027-01-15T08:00:00Z', {'key': 'k3', 'reservation_id': 'r2', 'source': 'x', 'usd': 4.0, 'work_id': None}],
        ['lease.claim', 'b', 'builder', '2027-01-15T08:00:00Z', {'deadline': 1800000060, 'generation': 1, 'lease_id': 'w2#1', 'parent': None, 'replaces': None, 'role': 'builder', 'scope': {'categories': ['api', 'runner'], 'deadline': 1800000060, 'max_usd': 5.0, 'write_paths': []}, 'work_id': 'w2', 'worker': 'b'}],
        ['budget.reserve', 'b', 'builder', '2027-01-15T08:00:00Z', {'bound_usd': 2.0, 'category': 'api', 'lease_id': 'w2#1', 'reservation_id': 'r3', 'units': 2, 'work_id': 'w2'}],
        ['lease.expire', 'controller', 'controller', '2027-01-15T08:01:40Z', {'lease_id': 'w2#1', 'work_id': 'w2'}],
    ]

    def test_a_project_from_before_replays_to_the_state_it_had(self):
        st = PS.empty('old')
        for i, (t, actor, role, at, payload) in enumerate(self.BEFORE):
            st = PS.apply(st, {'revision': i + 1, 'event_id': 'e%07d' % i, 'type': t, 'actor': actor, 'role': role, 'at': at, 'correlation_id': None, 'payload': payload})
        self.assertEqual(PS.digest(st), 'ccd9e137821e68762a0a45252dba6b8f114aefffed2a9024efcaee0e9ffae68b', 'the digest the store wrote beside it then')
        m = PS.money(st)
        self.assertEqual((m['spent'], m['reserved'], m['available'], PS.unreconciled(st)), (3.5, 0.0, 46.5, {}), 'and nothing of it starts to wait now')


class Pausing(Base):
    def test_pause_stops_new_work_cancel_cleans_up_and_a_price_gap_holds_dispatch_only(self):
        l = self.claim()
        self.s.run(P, 'project.pause', {'reason': 'The owner is reviewing the plan.'}, 'owner@example.com', 'owner')
        with self.assertRaises(PS.StoreError):
            self.claim('w2', who='worker-b')
        with self.assertRaises(PS.StoreError):
            self.s.reserve(P, 'w1', 'r1', 'api', 'worker-a', 'builder', units=1, lease=l)
        with self.assertRaises(PS.StoreError):
            self.s.renew(P, l, 'worker-a', 'builder')
        self.s.cancel(P, l['lease_id'], 'owner@example.com')
        cleanup = [m['payload'] for m in self.s.pending() if m['channel'] == 'cleanup']
        self.assertEqual(cleanup, [{'lease_id': l['lease_id'], 'work_id': 'w1', 'why': 'cancelled'}])
        r = self.s.reserve(P, 'w1', 'clean-1', 'cleanup', 'controller', 'controller', usd=0.5)            # cleanup goes on, paused
        self.assertEqual(r['reservation']['bound_usd'], 0.5)
        self.s.run(P, 'project.resume', {}, 'owner@example.com', 'owner')
        # a price gap: storage has no price; the work is held, nothing reserved, dispatch refused; cleanup still allowed
        r = self.s.reserve(P, 'w2', 'r9', 'storage', 'controller', 'controller', units=5)
        self.assertEqual(r['hold'], 'no price for storage')
        with self.assertRaises(PS.StoreError):
            self.claim('w2', who='worker-b')
        self.s.reserve(P, 'w2', 'clean-2', 'cleanup', 'controller', 'controller', usd=0.25)
        r = self.s.reserve(P, 'w3', 'r10', 'api', 'controller', 'controller', units=None)                 # unbounded
        self.assertIn('no bound', r['hold'])
        r = self.s.reserve(P, 'w3', 'r11', 'api', 'controller', 'controller', units=999)                  # beyond max_units
        self.assertIn('no bound', r['hold'])
        # the price arrives: the hold on storage lifts, but the binding changed, so dispatch waits for a new approval
        self.s.run(P, 'budget.set', {'ceiling_usd': 10, 'prices': dict(PRICES, storage={'unit': 'gb_hour', 'usd': 0.1}), 'max_units': dict(MAXU, storage=10)},
                   'owner@example.com', 'owner')
        self.assertNotIn('w2', self.s.state(P)['holds'])
        with self.assertRaises(PS.StoreError):
            self.claim('w2', who='worker-b')
        self.approve()
        self.claim('w2', who='worker-b')


class Approvals(Base):
    def test_changed_goals_scope_or_ceiling_need_a_new_approval(self):
        l = self.claim()
        for change in (lambda: self.s.run(P, 'goal.revise', {'goal_id': 'g1', 'text': 'A lost acknowledgement never adds an item twice.', 'plan_digest': 'c' * 16,
                                                              'baselines': {'example-org/shop': SHA_A}, 'allowed_paths': ['src/'], 'lab_digest': 'd' * 16,
                                                              'grader_version': 'eval-1'}, 'owner@example.com', 'owner'),       # scope: tests/ dropped
                       lambda: self.s.run(P, 'budget.set', {'ceiling_usd': 12, 'prices': PRICES, 'max_units': MAXU}, 'owner@example.com', 'owner'),
                       lambda: self.s.run(P, 'policy.revise', {'policy': {'paid_calls': 'off', 'rev': len(self.s.state(P)['policies'])}}, 'owner@example.com', 'owner')):
            before = PS.binding(self.s.state(P), 'g1')
            change()
            self.assertNotEqual(PS.binding(self.s.state(P), 'g1'), before)
            self.assertFalse(PS.approved(self.s.state(P), 'g1'))
            with self.assertRaises(PS.StoreError):
                self.claim('w2', who='worker-b')
            with self.assertRaises(PS.StoreError):
                self.s.renew(P, l, 'worker-a', 'builder')
            self.approve()
            l = self.s.renew(P, l, 'worker-a', 'builder')['lease']
        self.claim('w2', who='worker-b')

    def test_a_child_lease_never_gets_more_than_its_parent(self):
        self.s.run(P, 'work.add', {'item': {'id': 'w4', 'goal_id': 'g1', 'kind': 'implementation', 'title': 'Child', 'write_paths': ['src/cart/retry/']}}, 'controller', 'controller')
        self.s.run(P, 'work.add', {'item': {'id': 'w5', 'goal_id': 'g1', 'kind': 'implementation', 'title': 'Wide', 'write_paths': ['src/']}}, 'controller', 'controller')
        parent = self.claim(ttl=300, scope={'max_usd': 3})
        child = self.claim('w4', who='worker-c', ttl=3000, parent_lease=parent['lease_id'], scope={'max_usd': 2})
        self.assertEqual((child['deadline'], child['scope']['max_usd']), (parent['deadline'], 2.0), 'the deadline is capped by the parent')
        broader = 'broader rights than its parent'
        with self.assertRaisesRegex(PS.StoreError, broader):        # paths wider than the parent's
            self.claim('w5', who='worker-d', parent_lease=parent['lease_id'])
        self.s.cancel(P, child['lease_id'], 'owner@example.com')
        with self.assertRaisesRegex(PS.StoreError, broader):        # more money than the parent ($4 is within a builder's $5)
            self.claim('w4', who='worker-c', parent_lease=parent['lease_id'], scope={'max_usd': 4})
        rev = self.claim('w3', who='worker-r', role='reviewer', ttl=300)
        with self.assertRaisesRegex(PS.StoreError, broader):        # a builder under a reviewer's lease: a broader role
            self.claim('w4', who='worker-c', parent_lease=rev['lease_id'], scope={'categories': ['api'], 'max_usd': 1})
        with self.assertRaisesRegex(PS.StoreError, 'more than its work item'):
            self.claim('w5', who='worker-d', scope={'write_paths': ['src/', 'docs/']})
        with self.assertRaisesRegex(PS.StoreError, 'allowed'):      # a work item writing outside its goal's allowed paths
            self.s.run(P, 'work.add', {'item': {'id': 'w6', 'goal_id': 'g1', 'kind': 'implementation', 'title': 'Out', 'write_paths': ['infra/']}}, 'controller', 'controller')
        # the owner's policy can narrow a role, never widen it
        self.s.run(P, 'policy.revise', {'policy': {'capabilities': {'builder': {'max_reserve_usd': 1, 'max_lease_s': 99999, 'categories': ['api', 'storage']}}}},
                   'owner@example.com', 'owner')
        caps = PS.capability(self.s.state(P), 'builder')
        self.assertEqual((caps['max_reserve_usd'], caps['max_lease_s'], caps['categories']), (1, 3600, ['api']))


class Replay(Base):
    def test_everything_above_replays_to_the_same_state(self):
        l = self.claim()
        self.s.reserve(P, 'w1', 'r1', 'api', 'worker-a', 'builder', units=1, lease=l)
        self.s.usage(P, 'k1', 1.0, 'anthropic', reservation_id='r1')
        self.clock.t += 30
        l = self.s.renew(P, l, 'worker-a', 'builder')['lease']
        self.s.complete(P, l, 'passed', 'worker-a', 'builder', commit='e' * 40)
        l2 = self.claim('w2', ttl=60)
        self.clock.t += 120
        self.s.sweep(P)
        self.s.reserve(P, 'w3', 'r-hold', 'storage', 'controller', 'controller', units=1)
        self.s.run(P, 'project.pause', {'reason': 'x'}, 'owner@example.com', 'owner')
        v = self.s.verify(P)
        self.assertTrue(v['ok'], v)
        st = self.s.state(P)
        self.assertEqual(PS.ProjectStore(self.path, now=self.clock).rebuild(P, from_snapshot=False), st)
        self.assertEqual((st['leases'][l2['lease_id']]['status'], st['spend']['total_usd'], bool(st['paused'])), ('expired', 1.0, True))

    def test_registered_in_the_add_on(self):
        m = json.loads((HERE / 'addons' / 'x.json').read_text())
        self.assertIn('integrations/web/test_budgets_leases.py', m['files'])


if __name__ == '__main__':
    unittest.main()
