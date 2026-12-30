"""X-LAB packet 15: optimization experiments under measured noise. Synthetic latency and CPU fixtures
(lab_fixtures/perf), the project store, and an in-process or command-line simulator. Nothing runs on a real machine."""
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE / 'lab_fixtures' / 'perf'))

import experiments as X
import project_store as PS
import sim

P, OWNER = 'cart', ('owner@example.com', 'owner')
BASE, NOOP, LOSSY, BETTER, SMALL, WORSE_HEAD, GOOD_HEAD, SILENT, ERRORS, OVERFIT = ('%d' % i * 40 for i in range(10))
MODEST = 'a' * 40


def spec(**kw):
    s = {'metric': {'name': 'p95_latency_ms', 'direction': 'lower'},
         'constraints': [{'output': 'items_processed', 'equals': 'baseline'}, {'output': 'errors', 'max': 0}],
         'command': ['python3', 'bench.py', '--seed', '{seed}'], 'min_effect': 0.05, 'baseline_repeats': 3, 'repeats': 3, 'patience': 50,
         'dev_seeds': [1, 2, 3, 4], 'confirm_seeds': [101, 102, 103, 104], 'retest_seeds': [201, 202, 203, 204], 'machines': ['m1', 'm2'],
         'spend_limit_usd': 20, 'trial_seconds_max': 60, 'base': BASE,
         'hypotheses': [{'id': 'batched-writes', 'revision': BETTER, 'description': 'Batch the cart writes.'}]}
    s.update(kw)
    return s


class Base(unittest.TestCase):
    FIXTURE = 'latency.json'

    def setUp(self):
        self.td = tempfile.TemporaryDirectory()
        self.store = PS.ProjectStore(os.path.join(self.td.name, 'p.sqlite3'))
        self.store.run(P, 'project.create', {'owner': OWNER[0], 'title': 'Cart', 'repos': [], 'spend_ceiling_usd': 100}, *OWNER)
        self.store.run(P, 'budget.set', {'ceiling_usd': 100, 'prices': {'runner': {'unit': 'minute', 'usd': 0.1}}, 'max_units': {'runner': 1000}}, *OWNER)
        self.store.run(P, 'goal.revise', {'goal_id': 'g', 'text': 'A faster cart.', 'allowed_paths': ['api/']}, *OWNER)
        self.store.run(P, 'work.add', {'item': {'id': 'w-perf', 'goal_id': 'g', 'kind': 'implementation', 'title': 'perf', 'write_paths': ['api/']}}, 'controller', 'controller')
        self.runner = sim.FixtureRunner(self.FIXTURE)
        self.x = X.Experiments(os.path.join(self.td.name, 'x.sqlite3'), self.store, self.runner)

    def tearDown(self):
        self.td.cleanup()

    def declare(self, approve=True, **kw):
        eid, d = self.x.create(P, 'w-perf', spec(**kw))
        if approve:
            self.store.run(P, 'approval.record', {'approval_id': 'ap-' + eid, 'subject': 'experiment:' + eid, 'digest': d}, *OWNER)
        return eid

    def receipts(self):
        return self.store.state(P)['spend']['receipts']


class Decisions(Base):
    def test_noise_alone_cannot_promote_a_no_op(self):
        eid = self.declare(hypotheses=[{'id': 'noop-%d' % i, 'revision': NOOP, 'description': 'a refactor, take %d' % i} for i in range(8)])
        self.assertEqual(self.x.run(eid), 'NO_EFFECT')
        r = self.x.report(eid)
        means = [json.loads(h['decision'])['mean'] for h in r['hypotheses'] if h['stage'] == 'select']
        self.assertTrue(any(m > 0.05 for m in means), 'one no-op looks 5% faster by noise alone, and still is not selected')
        self.assertEqual({h['status'] for h in r['hypotheses'] if h['stage'] == 'select'}, {'discarded'})
        self.assertGreater(r['noise_sd'], 0.03, 'the noise was measured, not assumed')
        self.assertEqual(len([h for h in r['hypotheses'] if h['stage'] == 'select']), 8, 'all eight were tried and logged')

    def test_the_decision_rule(self):
        lucky = X.decide([0.07, 0.072], noise_sd=0.04, min_effect=0.05)
        self.assertFalse(lucky['clears'], 'two pairs that agree by chance do not beat the measured noise')
        self.assertTrue(X.decide([0.07, 0.072], noise_sd=0.0001, min_effect=0.05)['clears'])
        near = X.decide([0.03, 0.09, 0.05, 0.07, 0.04, 0.08], noise_sd=0.01, min_effect=0.05)
        self.assertTrue(near['mean'] > 0.05 and not near['clears'], 'a mean over the margin is not enough: the lower bound must clear it')
        self.assertTrue(X.decide([0.1] * 6 + [0.11] * 6, noise_sd=0.03, min_effect=0.05)['clears'])
        self.assertFalse(X.decide([], noise_sd=0.03, min_effect=0.05)['clears'])

    def test_a_faster_candidate_that_fails_requests_is_rejected(self):
        eid = self.declare(hypotheses=[{'id': 'skip-retries', 'revision': ERRORS, 'description': 'Drop the retry path.'}])
        self.assertEqual(self.x.run(eid), 'REJECTED_CORRECTNESS')
        self.assertIn('errors is 2, more than 0', self.x.report(eid)['why'] + ''.join(h['reason'] or '' for h in self.x.report(eid)['hypotheses']))

    def test_a_change_tuned_to_the_development_seeds_is_not_confirmed(self):
        eid = self.declare(hypotheses=[{'id': 'tuned', 'revision': OVERFIT, 'description': 'Special-cases the dev workload.'}])
        self.assertEqual(self.x.run(eid), 'NOT_CONFIRMED')
        r = self.x.report(eid)
        self.assertEqual(r['selected'], 'tuned', 'it looked good on the development seeds')
        self.assertIn('on unseen seeds', r['why'])

    def test_a_faster_candidate_that_silently_loses_work_is_rejected(self):
        eid = self.declare(hypotheses=[{'id': 'drop-items', 'revision': LOSSY, 'description': 'Skip the slow items.'}])
        self.assertEqual(self.x.run(eid), 'REJECTED_CORRECTNESS')
        h = [h for h in self.x.report(eid)['hypotheses'] if h['id'] == 'drop-items' and h['stage'] == 'select'][0]
        self.assertEqual(h['status'], 'discarded')
        self.assertIn('items_processed is 400, the base did 500', h['reason'])

    def test_a_known_improvement_clears_the_margin_on_held_out_seeds_and_promotes(self):
        eid = self.declare(hypotheses=[{'id': 'tiny', 'revision': SMALL, 'description': '2%, under the margin'},
                                       {'id': 'fewer-allocs', 'revision': MODEST, 'description': '8%: clears, but less than the next'},
                                       {'id': 'batched-writes', 'revision': BETTER, 'description': 'Batch the cart writes.'},
                                       {'id': 'drop-items', 'revision': LOSSY, 'description': 'Skip the slow items.'}])
        self.assertEqual(self.x.run(eid), 'CONFIRMED')
        self.assertEqual(self.x.run(eid), 'CONFIRMED', 'running again changes nothing and confirms nothing twice')
        r = self.x.report(eid)
        conf = json.loads(next(h['decision'] for h in r['hypotheses'] if h['stage'] == 'confirm'))
        self.assertGreaterEqual(conf['lower'], 0.05, 'the lower bound on unseen seeds clears the predeclared 5%')
        self.assertEqual(r['selected'], 'batched-writes', 'the larger of two gains that both clear')
        fewer = [h for h in r['hypotheses'] if h['id'] == 'fewer-allocs' and h['stage'] == 'select'][0]
        self.assertEqual((fewer['status'], fewer['reason']), ('discarded', 'a later hypothesis gained more'))
        self.assertEqual(self.x.retest(eid, GOOD_HEAD), 'PROMOTED')
        self.assertIn('merging stays with people', X.RESULTS['PROMOTED'])

    def test_a_regression_after_integration_blocks_acceptance(self):
        eid = self.declare()
        self.assertEqual(self.x.run(eid), 'CONFIRMED')
        self.assertEqual(self.x.retest(eid, WORSE_HEAD), 'REGRESSION_AFTER_INTEGRATION')
        self.assertIn('worse than the base by', self.x.report(eid)['why'])
        with self.assertRaises(X.ExperimentError):
            self.x.retest(eid, GOOD_HEAD)                        # a blocked experiment is not retried into acceptance
        e2 = self.declare(hypotheses=[{'id': 'batched-writes', 'revision': BETTER, 'description': 'Batch the cart writes (again).'}])
        self.x.run(e2)
        self.assertEqual(self.x.retest(e2, SMALL), 'IMPROVEMENT_LOST')
        e3 = self.declare(hypotheses=[{'id': 'batched-writes', 'revision': BETTER, 'description': 'Batch the cart writes (third).'}])
        self.x.run(e3)
        self.assertEqual(self.x.retest(e3, LOSSY), 'REGRESSION_AFTER_INTEGRATION', 'a head that loses work is a regression, however fast')
        self.assertIn('breaks a correctness constraint', self.x.report(e3)['why'])

    def test_selection_and_confirmation_seeds_are_disjoint_and_confirmation_happens_once(self):
        with self.assertRaisesRegex(X.ExperimentError, 'unseen'):
            self.x.create(P, 'w-perf', spec(confirm_seeds=[4, 5]))
        eid = self.declare()
        self.x.run(eid)
        seen = self.x.report(eid)['seeds_by_stage']
        self.assertEqual((seen['calibrate'], seen['select'], seen['confirm']), ([1, 2, 3, 4], [1, 2, 3, 4], [101, 102, 103, 104]))
        first_confirm = next(i for i, c in enumerate(self.runner.calls) if c[2] >= 100)
        self.assertFalse([c for c in self.runner.calls[:first_confirm] if c[2] >= 100], 'no confirmation seed before confirmation')
        with self.assertRaises(X.Stop):
            self.x._confirm(self.x._exp(eid))

    def test_pairs_are_interleaved_on_one_matched_machine(self):
        eid = self.declare()
        self.x.run(eid)
        rows = self.x._rows('SELECT pair, arm, machine, position, n FROM trials WHERE exp = ? ORDER BY n', (eid,))
        pairs = {}
        for r in rows:
            pairs.setdefault(r['pair'], []).append(r)
        for k, (a, b) in pairs.items():
            self.assertEqual(a['machine'], b['machine'])
            self.assertEqual(b['n'], a['n'] + 1, 'back to back')
            self.assertEqual(a['arm'], 'base' if k % 2 else 'cand', 'the order alternates pair by pair')
        x2 = X.Experiments(os.path.join(self.td.name, 'x2.sqlite3'), self.store,
                           sim.FixtureRunner('latency.json', profiles={'m2': dict(sim.PROFILE, cpu='synthetic-16c')}))
        e2, d2 = x2.create(P, 'w-perf', spec())
        self.store.run(P, 'approval.record', {'approval_id': 'ap2-' + e2, 'subject': 'experiment:' + e2, 'digest': d2}, *OWNER)
        with self.assertRaisesRegex(X.ExperimentError, 'not matched'):
            x2.run(e2)

    def test_the_owner_approves_the_declared_experiment_and_nothing_else(self):
        eid = self.declare(approve=False)
        with self.assertRaisesRegex(X.ExperimentError, 'not approved'):
            self.x.run(eid)
        e2, d2 = self.x.create(P, 'w-perf', spec(min_effect=0.01))
        self.store.run(P, 'approval.record', {'approval_id': 'ap-x-' + eid, 'subject': 'experiment:' + eid, 'digest': d2}, *OWNER)
        with self.assertRaisesRegex(X.ExperimentError, 'not approved'):
            self.x.run(eid)                                      # an approval of another declaration does not count
        self.assertEqual(self.receipts(), {}, 'nothing ran, nothing was spent')


class Ledger(Base):
    def test_every_trial_is_in_the_spend_ledger(self):
        eid = self.declare(hypotheses=[{'id': 'drop-items', 'revision': LOSSY, 'description': 'Skip items.'},
                                       {'id': 'batched-writes', 'revision': BETTER, 'description': 'Batch the cart writes.'}])
        self.x.run(eid)
        trials = self.x._rows('SELECT * FROM trials WHERE exp = ? ORDER BY n', (eid,))
        rec = self.receipts()
        self.assertEqual(sorted(t['receipt'] for t in trials), sorted(k for k in rec if k.startswith('exp-' + eid)))
        self.assertAlmostEqual(sum(rec[t['receipt']]['usd'] for t in trials), self.x.report(eid)['spent_usd'])
        res = self.store.state(P)['reservations']['xr-' + eid[2:]]
        self.assertAlmostEqual(res['actual_usd'], self.x.report(eid)['spent_usd'])
        self.assertIn('drop-items', {t['hypothesis'] for t in trials}, 'discarded hypotheses\' trials are kept and paid for too')


class Allowance(Base):
    """Packet S06: what an experiment has not spent stays its own until it is over."""

    def compete(self, usd):
        """Another work item asks for money, in the middle. True when it got it."""
        n = self.store.state(P)['revision']
        try:
            self.store.run(P, 'budget.reserve', {'reservation_id': 'other-%d' % n, 'work_id': 'w-other', 'category': 'runner', 'units': round(usd / 0.1)}, 'controller', 'controller')
        except PS.StoreError:
            return False
        self.store.release(P, 'other-%d' % n)
        return True

    def setUp(self):
        super().setUp()
        self.store.run(P, 'budget.set', {'ceiling_usd': 25, 'prices': {'runner': {'unit': 'minute', 'usd': 0.1}}, 'max_units': {'runner': 1000}}, *OWNER)
        self.store.run(P, 'work.add', {'item': {'id': 'w-other', 'goal_id': 'g', 'kind': 'implementation', 'title': 'other', 'write_paths': ['api/']}}, 'controller', 'controller')

    def test_no_trial_frees_what_the_next_ones_need(self):
        seen = []

        def look(n):
            m = PS.money(self.store.state(P))
            seen.append((round(m['spent'] + m['reserved'], 6), self.compete(23), self.compete(5), self.compete(5.2)))
        self.runner.hook = look
        eid = self.declare()
        self.assertEqual(self.x.run(eid), 'CONFIRMED')
        look(0)                                              # waiting for the retest: still its own
        self.assertEqual(set(seen), {(20.0, False, True, False)}, 'at every trial: $20 is spent or held, $5 is free')
        self.runner.hook = None
        self.assertEqual(self.x.retest(eid, BETTER), 'PROMOTED')
        m, r = PS.money(self.store.state(P)), self.store.state(P)['reservations']['xr-' + eid[2:]]
        self.assertEqual((m['reserved'], r['status']), (0.0, 'settled'))
        self.assertAlmostEqual(r['unused_usd'], 20 - self.x.report(eid)['spent_usd'], 6)
        self.assertAlmostEqual(m['available'], 25 - self.x.report(eid)['spent_usd'], 6)
        self.assertEqual(PS.unreconciled(self.store.state(P)), {})

    def test_every_way_it_ends_gives_the_rest_back_once(self):
        for kw, want in (({'spend_limit_usd': 1.0}, 'BUDGET_EXHAUSTED'), ({'hypotheses': [{'id': 'noop', 'revision': NOOP, 'description': 'n'}]}, 'NO_EFFECT'),
                         ({'hypotheses': [{'id': 'silent', 'revision': SILENT, 'description': 's'}]}, 'MISSING_MEASUREMENT')):
            eid = self.declare(**kw)
            self.assertEqual(self.x.run(eid), want)
            self.assertEqual(PS.money(self.store.state(P))['reserved'], 0.0, want)
            rev = self.store.state(P)['revision']
            self.assertEqual((self.x.run(eid), self.store.state(P)['revision']), (want, rev), 'asked again, nothing changes')

    def test_cancelled_while_it_waits_for_its_retest_it_is_over(self):
        eid = self.declare()
        self.x.run(eid)
        self.assertGreater(PS.money(self.store.state(P))['reserved'], 0)
        self.x.cancel(eid, 'owner')
        self.assertEqual((self.x.report(eid)['result'], PS.money(self.store.state(P))['reserved']), ('CANCELLED', 0.0))

    def test_a_process_lost_between_the_result_and_the_settling(self):
        eid = self.declare(spend_limit_usd=1.0)
        real, self.x._settle = self.x._settle, lambda e: (_ for _ in ()).throw(SystemExit('lost'))
        with self.assertRaises(SystemExit):
            self.x.run(eid)
        self.x._settle = real
        self.assertGreater(PS.money(self.store.state(P))['reserved'], 0, 'held, not lost')
        self.assertEqual(self.x.run(eid), 'BUDGET_EXHAUSTED')
        self.assertEqual(PS.money(self.store.state(P))['reserved'], 0.0)

    def test_whole_minutes_below_the_limit_are_the_limit(self):
        eid = self.declare(spend_limit_usd=1.05)             # $1.05 at $0.10 a minute: ten minutes are held, $1.00
        self.assertEqual(self.x.run(eid), 'BUDGET_EXHAUSTED')
        r = self.store.state(P)['reservations']['xr-' + eid[2:]]
        self.assertEqual((r['bound_usd'], r['overrun']), (1.0, False))


class Stops(Base):
    def test_budget_plateau_missing_and_cancel_are_distinct_results(self):
        out = {}
        e = self.declare(spend_limit_usd=1.0)
        out['budget'] = self.x.run(e)
        self.assertLessEqual(self.x.report(e)['spent_usd'], 1.0, 'never past the limit')
        e = self.declare(patience=2, hypotheses=[{'id': 'noop', 'revision': NOOP, 'description': 'n'}, {'id': 'tiny', 'revision': SMALL, 'description': 't'},
                                                 {'id': 'late', 'revision': BETTER, 'description': 'never tried'}])
        out['plateau'] = self.x.run(e)
        late = [h for h in self.x.report(e)['hypotheses'] if h['id'] == 'late' and h['stage'] == 'select'][0]
        self.assertEqual(late['status'], 'not tried')
        e = self.declare(hypotheses=[{'id': 'silent', 'revision': SILENT, 'description': 'prints nothing'}])
        out['missing'] = self.x.run(e)
        e = self.declare(hypotheses=[{'id': 'batched-writes', 'revision': BETTER, 'description': 'cancelled midway'}])
        start = len(self.runner.calls)
        self.runner.hook = lambda n: self.x.cancel(e, 'owner') if n - start == 30 else None    # the owner cancels during the 30th trial
        out['cancel'] = self.x.run(e)
        self.runner.hook = None
        self.assertEqual(out, {'budget': 'BUDGET_EXHAUSTED', 'plateau': 'PLATEAU', 'missing': 'MISSING_MEASUREMENT', 'cancel': 'CANCELLED'})
        self.assertEqual(len(set(X.RESULTS.values())), len(X.RESULTS), 'each result has its own meaning')
        self.assertEqual(self.x.report(e)['trials'], 30, 'the trial under way finishes and is ledgered; no new one starts')

    def test_a_missing_measurement_at_confirmation_is_not_a_decision(self):
        real = self.runner.measure
        self.runner.measure = lambda m, rev, seed, n: None if seed == 103 and rev == BETTER else real(m, rev, seed, n)
        eid = self.declare()
        self.assertEqual(self.x.run(eid), 'MISSING_MEASUREMENT')
        self.assertIn('seed 103', self.x.report(eid)['why'])
        self.assertEqual(self.x.run(eid), 'MISSING_MEASUREMENT', 'no second confirmation')


class Command(Base):
    """The measurement command for real: the simulator run as a separate process, on the CPU fixture (higher is better)."""
    FIXTURE = 'cpu.json'

    def test_the_measurement_command_on_the_cpu_fixture(self):
        cmd = [sys.executable, str(HERE / 'lab_fixtures' / 'perf' / 'sim.py'), 'measure', '--fixture', 'cpu.json', '--machine', '{machine}',
               '--revision', '{revision}', '--seed', '{seed}', '--trial', '{trial}']
        self.x.runner = X.CommandRunner(cmd, {'m1': sim.PROFILE, 'm2': sim.PROFILE})
        eid = self.declare(metric={'name': 'items_per_cpu_s', 'direction': 'higher'}, command=cmd, repeats=2, baseline_repeats=2,
                           dev_seeds=[1, 2, 3], confirm_seeds=[101, 102, 103], retest_seeds=[201, 202, 203])
        self.assertEqual(self.x.run(eid), 'CONFIRMED')
        self.assertEqual(self.x.retest(eid, BETTER), 'PROMOTED')
        broken = X.CommandRunner([sys.executable, '-c', 'import sys; sys.exit(3)'], {'m1': sim.PROFILE, 'm2': sim.PROFILE})
        self.assertIsNone(broken.measure('m1', BASE, 1, 1), 'a failing command is a missing measurement')

    def test_specs_are_checked(self):
        for bad in (dict(constraints=[]), dict(command='python3 bench.py'), dict(min_effect=0), dict(dev_seeds=[1]), dict(spend_limit_usd=500),
                    dict(metric={'name': 'x', 'direction': 'sideways'}), dict(hypotheses=[{'id': 'a', 'revision': 'nope', 'description': ''}])):
            with self.assertRaises(X.ExperimentError, msg=str(bad)):
                self.x.create(P, 'w-perf', spec(**bad))


class Wiring(unittest.TestCase):
    def test_registered_in_the_add_on(self):
        files = json.loads((HERE / 'addons' / 'x.json').read_text())['files']
        for f in ('experiments.py', 'test_experiments.py', 'lab_fixtures/perf/sim.py', 'lab_fixtures/perf/latency.json', 'lab_fixtures/perf/cpu.json'):
            self.assertIn('integrations/web/' + f, files)


if __name__ == '__main__':
    unittest.main()
