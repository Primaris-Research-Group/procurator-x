"""X-LAB packet 09: reproduced lab failures become bounded repair tasks. Fake VMs (test_lab_grading), synthetic repositories,
a synthetic held-out suite in a temporary private directory. Nothing is provisioned or paid for."""
import contextlib
import copy
import json
import os
import re
import sqlite3
import sys
import tempfile
import unittest
import unittest.mock
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import lab_archive as A
import lab_grade as G
import lab_incidents as I
import lab_plan as L
import lab_service as S
import master_orchestrator as MO
import project_store as PS
from test_lab_grading import GuestPool, Clock, repo

CAT = json.loads((HERE / 'lab_cart' / 'catalog.json').read_text())
GRADERS = G.load_graders()
HOLDOUT = {'suite': 'cart-private-v1', 'variants': [
    {'id': 'v1', 'scenario': 'cart.retry.v1', 'seed': 4242, 'grader': 'persisted-once.v1', 'expect': {'rows': 1},
     'script': {'version': 'holdout', 'steps': [{'op': 'add', 'sku': '$sku', 'qty': 1, 'lose_response': 1}, {'op': 'view'}]}}]}


def shows_seed(obj, seed=4242):
    """Does the held-out seed appear as a number of its own? (Digests and ids are hex: '4242' inside one is chance, not a leak.)"""
    return bool(re.search(r'(?<![0-9A-Za-z])%d(?![0-9A-Za-z])' % seed, json.dumps(obj)))


def plan_for(root, expect='any'):
    """The cart plan with its held-out suite. `restart` is optional and off, so one defect is one failing case, and no case
    expects the base to fail: the base is the working app, and the candidates introduce the regression. S01's tests pass
    expect='pass', which says every case must pass on that base."""
    d = os.path.join(root, 'private')
    os.makedirs(d, exist_ok=True)
    Path(d, 'cart-private-v1.json').write_text(json.dumps(HOLDOUT))
    cat = copy.deepcopy(CAT)
    cat['holdout_suites']['cart-private-v1'] = {'digest': G.spec_digest(HOLDOUT), 'scenarios': ['cart.retry.v1']}
    src = json.loads(L.fenced((HERE / 'lab_cart' / 'LAB.md').read_text()))
    src['holdout_suite'] = 'cart-private-v1'
    for c in src['cases']:
        if c['id'] == 'restart':
            c.update(required=False, enabled=False)
        c['expect_baseline'] = expect                   # the base here is the working app: a failure is a regression
    lab = L.load('```json\n%s\n```\n' % json.dumps(src), cat)
    return lab['resolved'], lab['digest'], cat, d


class Base(unittest.TestCase):
    def setUp(self):
        self.td = tempfile.TemporaryDirectory()
        self.root = self.td.name
        self.plan, self.digest, self.cat, self.private = plan_for(self.root)
        self.pool = GuestPool(os.path.join(self.root, 'vms'), network='none')
        self.svc = S.LabService(os.path.join(self.root, 'labs.sqlite3'), self.pool, now=Clock())
        self.svc.smoke(self.plan['template']['image'])
        self.inc = I.IncidentStore(os.path.join(self.root, 'incidents.sqlite3'))
        d = os.path.join(self.root, 'repo')
        os.makedirs(d)
        # base: the fixed app; then commits that break it (a regression) and later repairs of it
        names = ['fixed.py', 'faulty.py', 'faulty.py', 'faulty.py', 'faulty.py', 'overfit.py', 'overfit.py', 'fixed.py', 'orphans.py']
        shas = repo(d, [('c%d' % i, {'cart/app.py': n, 'NOTES.md': 'commit %d\n' % i}) for i, n in enumerate(names)])
        self.base, self.broken, self.overfit1, self.overfit2, self.good, self.regressing = shas[0], shas[1:5], shas[5], shas[6], shas[7], shas[8]
        self.tar = {s: A.from_git(d, s) for s in shas}

    def tearDown(self):
        self.td.cleanup()

    def round(self, cand, attempt0=1):
        return I.evaluate(self.svc, self.plan, self.digest, self.cat, self.base, cand, {'base': self.tar[self.base], 'candidate': self.tar[cand]},
                          GRADERS, self.inc, self.base, 'owner@example.com', ['cart/'], attempt0=attempt0)

    def repair(self, iid, fix, **kw):
        inc = self.inc.get(iid)
        return I.check_repair(self.svc, self.plan, self.digest, self.cat, iid, fix, {'parent': self.tar[inc['record']['parent']], 'fix': self.tar[fix]},
                              GRADERS, self.inc, self.private, **kw)


class Incidents(Base):
    def test_a_new_product_failure_is_one_objective_and_repeated_reports_join_it(self):
        r1 = self.round(self.broken[0])
        self.assertEqual(r1['receipt']['verdict'], 'NEEDS_CHANGES')
        self.assertEqual((len(r1['new']), [i['kind'] for i in r1['incidents']]), (1, ['product']))
        iid = r1['new'][0]
        for n, cand in enumerate(self.broken[1:]):                # three more commits on the same lineage, same failure
            r = self.round(cand, attempt0=20 + 10 * n)
            self.assertEqual((r['new'], r['joined']), ([], [iid]))
        inc = self.inc.get(iid)
        self.assertEqual((inc['reports'], len(self.inc.all('product'))), (4, 1))
        task = I.repair_task(inc)
        self.assertEqual((task['parent'], task['allowed_files'], task['owner']), (self.broken[0], ['cart/'], 'owner@example.com'))
        self.assertEqual(task['reproduction']['case'], 'lost-ack')
        self.assertIn({'predicate': 'one_item', 'expected': 1, 'observed': 2}, task['expected_actual'])
        self.assertTrue(task['transitions'] and task['logs'])
        shown = json.dumps(task)
        for hidden in ('cart-private', '"expect"'):
            self.assertNotIn(hidden, shown)
        self.assertFalse(shows_seed(task))
        before = json.dumps(inc['record'], sort_keys=True)
        self.round(self.broken[1], attempt0=90)
        self.assertEqual(json.dumps(self.inc.get(iid)['record'], sort_keys=True), before, 'an incident never changes')

    def test_a_failure_seen_once_is_not_a_repair_task(self):
        """Reproduce before repairing: the second run of the failing case gives no result, so the failure was seen once."""
        calls = []

        def second_candidate_run_breaks(out):
            calls.append(out)
            if len(calls) == 8:                              # edit-remove: runs 1-4; lost-ack: base, candidate, base, CANDIDATE
                os.remove(os.path.join(out, 'store.sqlite3'))
        self.pool.tamper = second_candidate_run_breaks
        r = self.round(self.broken[0])
        self.assertEqual(r['receipt']['cases']['lost-ack'], 'failed')
        self.assertEqual([(self.inc.get(i['id'])['record']['case'], i['kind']) for i in r['incidents']], [('lost-ack', 'flaky')])
        self.assertEqual(I.answer_for_box(r, self.inc, self.broken[0])['incidents'], [], 'no repair objective')

    def test_infrastructure_failures_create_no_code_edit(self):
        self.pool.tamper = lambda out: os.remove(os.path.join(out, 'store.sqlite3'))
        r = self.round(self.broken[0])
        self.assertEqual(r['receipt']['verdict'], 'BLOCKED')
        kinds = sorted({i['kind'] for i in r['incidents']})
        self.assertEqual(kinds, ['infrastructure'])
        for i in r['incidents']:
            with self.assertRaisesRegex(I.IncidentError, 'asks for no code edit'):
                I.repair_task(self.inc.get(i['id']))
        ans = I.answer_for_box(r, self.inc, self.broken[0])
        self.assertEqual(ans['incidents'], [])
        self.assertEqual({o['kind'] for o in ans['other']}, {'infrastructure'})
        self.pool.tamper = None
        r = self.round(self.broken[1], attempt0=40)
        self.assertEqual(len(self.inc.all('infrastructure')), 2, 'one per case, joined across rounds: lost-ack and edit-remove')


class Repairs(Base):
    def incident(self):
        return self.round(self.broken[0])['new'][0]

    def test_a_repair_that_only_passes_the_public_case_fails_the_held_out_variant(self):
        iid = self.incident()
        out = self.repair(iid, self.overfit1)
        steps = {s['step']: s['passed'] for s in out['steps']}
        self.assertEqual(steps, {'reproduction': True, 'regression set': True, 'held-out variants': False})
        self.assertEqual(out['status'], 'open')
        self.assertEqual(out['steps'][-1]['failed'], {'v1': ['one_item', 'one_mutation']})
        self.assertEqual(self.inc.get(iid)['status'], 'repairing', 'not verified')
        shown = json.dumps(out)
        for hidden in ('"expect"', 'holdout', '"script"'):
            self.assertNotIn(hidden, shown, 'the held-out variant stays hidden')
        self.assertFalse(shows_seed(out), 'the held-out seed stays hidden')
        fin = I.final_receipt(self.svc, self.plan, self.digest, self.cat, self.base, self.overfit1,
                              {'base': self.tar[self.base], 'candidate': self.tar[self.overfit1]}, GRADERS, self.inc, self.private, attempt0=700)
        self.assertEqual((fin['held_out'], fin['verdict']), ({'v1': 'failed'}, 'NEEDS_CHANGES'), 'the head is not verified either')

    def test_a_repair_that_breaks_another_case_fails_the_regression_set(self):
        iid = self.incident()
        out = self.repair(iid, self.regressing)                # retries fixed, but removal now leaves an orphan row
        self.assertEqual({s['step']: s['passed'] for s in out['steps']}, {'reproduction': True, 'regression set': False})
        self.assertEqual((out['status'], self.inc.get(iid)['status']), ('open', 'repairing'))

    def test_a_second_unsuccessful_repair_parks_the_incident_and_other_work_goes_on(self):
        store = PS.ProjectStore(os.path.join(self.root, 'p.sqlite3'), now=lambda: 1800000000)
        own = ('owner@example.com', 'owner')
        store.run('p', 'project.create', {'owner': own[0], 'title': 'Cart', 'repos': []}, *own)
        store.run('p', 'budget.set', {'ceiling_usd': 5, 'prices': {'runner': {'unit': 'minute', 'usd': 0.01}}, 'max_units': {'runner': 60}}, *own)
        store.run('p', 'goal.revise', {'goal_id': 'g', 'text': 'Retries never add twice.'}, *own)
        for wid in ('repair-1', 'other-1'):
            store.run('p', 'work.add', {'item': {'id': wid, 'goal_id': 'g', 'kind': 'implementation', 'title': wid}}, 'controller', 'controller')
        iid = self.incident()
        kw = dict(store=store, project='p', work_id='repair-1', units=40)
        self.assertEqual(self.repair(iid, self.overfit1, **kw)['status'], 'open')
        out = self.repair(iid, self.overfit2, attempt0=300, **kw)
        self.assertEqual(out['status'], 'parked')
        inc = self.inc.get(iid)
        self.assertEqual((inc['status'], inc['attempts']), ('parked', 2))
        self.assertEqual([e['kind'] for e in self.inc.events(iid)], ['created', 'repair failed', 'parked'])
        self.assertEqual(inc['outcome']['steps'][-1]['step'], 'held-out variants', 'the evidence of the last attempt is kept')
        with self.assertRaisesRegex(I.IncidentError, 'parked'):
            self.repair(iid, self.good, attempt0=400, **kw)
        self.inc.update(iid, status='repairing', event=('reopened', {'by': 'owner'}))      # reopened without more attempts
        with self.assertRaisesRegex(I.IncidentError, 'used its 2 repair attempts'):
            self.repair(iid, self.good, attempt0=450, **kw)
        st = store.state('p')
        self.assertEqual((st['work']['repair-1']['status'], PS.readiness(st)['other-1']['state']), ('parked', 'ready'))
        self.assertEqual(sorted(r['status'] for r in st['reservations'].values()), ['settled', 'settled'], 'each attempt reserved and settled')

    def test_a_repair_with_no_budget_is_not_attempted(self):
        store = PS.ProjectStore(os.path.join(self.root, 'p.sqlite3'), now=lambda: 1800000000)
        own = ('owner@example.com', 'owner')
        store.run('p', 'project.create', {'owner': own[0], 'title': 'Cart', 'repos': []}, *own)
        store.run('p', 'budget.set', {'ceiling_usd': 5, 'prices': {}, 'max_units': {'runner': 60}}, *own)
        store.run('p', 'goal.revise', {'goal_id': 'g', 'text': 'Retries never add twice.'}, *own)
        store.run('p', 'work.add', {'item': {'id': 'repair-1', 'goal_id': 'g', 'kind': 'implementation', 'title': 'r'}}, 'controller', 'controller')
        iid = self.incident()
        with self.assertRaisesRegex(I.IncidentError, 'No budget'):
            self.repair(iid, self.good, store=store, project='p', work_id='repair-1', units=40)
        self.assertEqual(self.inc.get(iid)['attempts'], 0, 'the attempt was not used')

    def test_a_successful_repair_has_receipts_on_the_right_revisions_and_keeps_the_reproduction(self):
        iid = self.incident()
        failing = self.inc.get(iid)['record']
        out = self.repair(iid, self.good)
        self.assertEqual(out['status'], 'verified', out['steps'])
        rc = out['receipts']
        self.assertEqual((rc['before']['revision'], rc['after']['revision']), (self.broken[0], self.good))
        self.assertEqual(rc['before']['receipt'], failing['before']['receipt'], 'the original failure is preserved, not replaced')
        self.assertNotEqual(rc['before']['receipt'], rc['after']['receipt'])
        reg = self.inc.regressions()
        self.assertEqual((reg['version'], [(c['incident'], c['case'], c['seed']) for c in reg['cases']]), (1, [(iid, 'lost-ack', 17)]))
        self.assertEqual(self.inc.get(iid)['status'], 'verified')
        fin = I.final_receipt(self.svc, self.plan, self.digest, self.cat, self.base, self.good, {'base': self.tar[self.base], 'candidate': self.tar[self.good]},
                              GRADERS, self.inc, self.private)
        self.assertEqual((fin['verdict'], fin['head'], fin['held_out'], fin['regressions']), ('VERIFIED', self.good, {'v1': 'passed'}, 1))


class Box(Base):
    def ctx(self):
        return I.Context(self.svc, self.plan, self.digest, self.cat, GRADERS, self.inc, lambda repo, sha: self.tar[sha], self.private,
                         'owner@example.com', ['cart/'])

    def test_a_master_run_round_trip(self):
        a = {'kind': 'lab', 'repo': 'example-org/shop', 'base': self.base, 'candidate': self.broken[0], 'round': 1, 'repaired': []}
        ans = I.box_round(a, self.ctx())
        self.assertEqual(ans['lab']['candidate'], self.broken[0])
        self.assertEqual(ans['lab']['verdict'], 'NEEDS_CHANGES')
        self.assertEqual(len(ans['incidents']), 1)
        iid = ans['incidents'][0]['id']
        self.assertEqual(ans['incidents'][0]['paths'], ['cart/'])
        self.assertLessEqual(len('ORCH aaaa0001 ' + json.dumps(ans)), 2000, 'fits the relay note')
        ans = I.box_round(dict(a, candidate=self.good, round=2, repaired=[iid]), self.ctx())
        self.assertEqual(ans['repairs'], {iid: 'verified'})
        self.assertEqual((ans['lab']['verdict'], ans['incidents']), ('VERIFIED', []))
        self.assertIn('final', ans['lab'])
        self.assertEqual(I.box_round(dict(a, candidate='x'), self.ctx()), {'error': 'the lab needs the base and candidate commits'})

    def test_the_broker_is_owner_only_and_off_without_a_lab(self):
        with self.assertRaisesRegex(ValueError, 'owner socket only'):
            MO.broker_action('master_orchestrate', {'kind': 'lab'}, False)
        os.environ.pop('PROCURATOR_LAB_CONFIG', None)
        self.assertEqual(MO.broker_action('master_orchestrate', {'kind': 'lab', 'candidate': 'c' * 40, 'base': 'b' * 40}, True),
                         {'error': 'the lab is not available in this preview: no lab is configured on this controller'})
        boom = I.broker_lab({'candidate': self.broken[0], 'base': self.base}, context_factory=lambda p: I.Context(None, None, None, None, None, None, None))
        self.assertTrue(boom['error'].startswith('the lab round failed'))


class RequiredBaseline(Base):
    """S01: a plan that requires every case to pass on the base; the lab controller's round and final receipt."""
    def setUp(self):
        super().setUp()
        self.plan, self.digest, self.cat, self.private = plan_for(self.root, expect='pass')

    def ctx(self):
        return I.Context(self.svc, self.plan, self.digest, self.cat, GRADERS, self.inc, lambda repo, sha: self.tar[sha], self.private,
                         'owner@example.com', ['cart/'])

    def box(self, cand=None):
        a = {'kind': 'lab', 'repo': 'example-org/shop', 'base': self.base, 'candidate': cand or self.good, 'round': 1, 'repaired': []}
        return I.box_round(a, self.ctx())

    def final(self, plan=None, attempt0=700, head=None):
        head = head or self.good
        return I.final_receipt(self.svc, plan or self.plan, self.digest, self.cat, self.base, head,
                               {'base': self.tar[self.base], 'candidate': self.tar[head]}, GRADERS, self.inc, self.private, attempt0=attempt0)

    def block_base(self, case):
        real, hits = self.svc.run, []

        def run(alloc, plan, case_id, archive, *args, **kw):
            if case_id == case and archive == self.tar[self.base]:
                hits.append(alloc)
                raise S.LabBlocked('Base lab unavailable (synthetic)')
            return real(alloc, plan, case_id, archive, *args, **kw)
        self.svc.run = run
        return hits

    def test_s01_healthy_rounds_on_fresh_labs_and_held_out_variants_verify(self):
        ans = self.box()
        self.assertEqual((ans['lab']['verdict'], ans['incidents'], ans['other']), ('VERIFIED', [], []))
        self.assertTrue(ans['lab'].get('final'))
        fin = self.final()
        self.assertEqual((fin['verdict'], fin['held_out'], fin['reasons']), ('VERIFIED', {'v1': 'passed'}, []))

    def test_s01_a_blocked_required_baseline_blocks_and_invents_no_repair(self):
        hits = self.block_base('edit-remove')
        ans = self.box()
        self.assertGreater(len(hits), 0)
        self.assertEqual(ans['lab']['verdict'], 'BLOCKED')
        self.assertNotIn('final', ans['lab'], 'no final receipt rests on an inconclusive round')
        self.assertEqual(ans['incidents'], [], 'no repair objective')
        self.assertEqual({o['kind'] for o in ans['other']}, {'infrastructure'}, 'the trouble is named, not turned into an edit')
        self.assertEqual(self.inc.all('product'), [])
        fin = self.final()
        self.assertEqual(fin['verdict'], 'BLOCKED', 'every base attempt blocked: the final receipt is blocked too')
        r = self.round(self.good, attempt0=900)
        self.assertTrue(any(x[0] == 'BLOCKED' and 'baseline gave no result (blocked)' in x[1] for x in r['receipt']['reasons']), r['receipt']['reasons'])

    def test_s01_a_failing_required_baseline_is_a_baseline_failure_not_a_repair(self):
        """The faulty app as the base: lost-ack fails there although the plan says it passes on the base."""
        r = I.evaluate(self.svc, self.plan, self.digest, self.cat, self.broken[0], self.good, {'base': self.tar[self.broken[0]], 'candidate': self.tar[self.good]},
                       GRADERS, self.inc, self.broken[0], 'owner@example.com', ['cart/'])
        self.assertEqual(r['receipt']['verdict'], 'BASELINE_FAILURE', r['receipt']['reasons'])
        self.assertEqual([(self.inc.get(i['id'])['record']['case'], i['kind']) for i in r['incidents']], [('lost-ack', 'baseline')])
        self.assertEqual(I.answer_for_box(r, self.inc, self.good)['incidents'], [], 'a baseline failure asks for no code edit')

    def damage_first(self, kind, how, phase, at=1):
        """Wrap grading or the held-out run so that one candidate artifact (of the `at`-th graded run) loses or changes its bytes."""
        real_rg, real_ho, seen = G.run_and_grade, G.run_holdout, []

        def damage(env):
            a = next(x for x in env['artifacts'] if x['kind'] == kind)
            p = G.artifact_path(a, self.svc.artifacts)
            if how == 'delete':
                os.remove(p)
            else:
                Path(p).write_bytes(Path(p).read_bytes() + b'\n')

        def rg(*a, **kw):
            envs, grades = real_rg(*a, **kw)
            seen.append(envs['candidate'])
            if phase == 'grading' and len(seen) == at:
                damage(envs['candidate'])
            return envs, grades

        def ho(*a, **kw):
            if phase == 'finalization':
                damage(seen[-1])
            return real_ho(*a, **kw)
        stack = contextlib.ExitStack()
        stack.enter_context(unittest.mock.patch.object(G, 'run_and_grade', rg))
        stack.enter_context(unittest.mock.patch.object(G, 'run_holdout', ho))
        return stack

    def test_s01_deleted_or_changed_bytes_block_at_grading(self):
        for n, (kind, how) in enumerate((('trace', 'delete'), ('trace', 'change'), ('state-diff', 'delete'))):
            with self.subTest('%s %s' % (kind, how)), self.damage_first(kind, how, 'grading'):
                r = self.round(self.good, attempt0=100 + 10 * n)
                self.assertEqual(r['receipt']['verdict'], 'BLOCKED', r['receipt']['reasons'])
                self.assertTrue(any('no retained proof' in x[1] and kind in x[1] for x in r['receipt']['reasons']), r['receipt']['reasons'])
                self.assertTrue(all(i['kind'] == 'infrastructure' for i in r['incidents']) and r['incidents'], r['incidents'])

    def test_s01_deleted_or_changed_bytes_block_at_finalization(self):
        for n, how in enumerate(('delete', 'change')):
            with self.subTest(how), self.damage_first('trace', how, 'finalization'):
                fin = self.final(attempt0=700 + 1000 * n)
                self.assertEqual(fin['verdict'], 'BLOCKED', fin)
                self.assertTrue(any('no retained proof' in x[1] for x in fin.get('reasons', [])), fin)

    def test_s01_a_repair_whose_kept_bytes_are_lost_is_not_verified(self):
        self.plan, self.digest, self.cat, self.private = plan_for(self.root)          # 'any': the regression from packet 09
        iid = self.round(self.broken[0])['new'][0]
        with self.damage_first('trace', 'delete', 'grading'):
            out = self.repair(iid, self.good)
        self.assertEqual(({s['step']: s['passed'] for s in out['steps']}, out['status']), ({'reproduction': False}, 'open'))
        self.assertEqual(self.inc.get(iid)['status'], 'repairing', 'not verified')
        with self.damage_first('trace', 'delete', 'grading', at=I.REPRODUCE + 1):       # the first run of the regression set
            out = self.repair(iid, self.good, attempt0=200)
        self.assertEqual(({s['step']: s['passed'] for s in out['steps']}, out['status']), ({'reproduction': True, 'regression set': False}, 'parked'))
        # the control, the same fix verified with its bytes kept, is Repairs.test_a_successful_repair_has_receipts_on_the_right_revisions...

    def test_s01_an_optional_absent_artifact_alone_does_not_block(self):
        self.pool.tamper = lambda out: os.remove(os.path.join(out, 'run.log'))
        ans = self.box()
        self.assertEqual(ans['lab']['verdict'], 'VERIFIED', ans)
        self.assertTrue(ans['lab'].get('final'))

    def test_s01_held_out_trouble_is_inconclusive_not_a_product_failure(self):
        empty = {'suite': 'cart-private-v1', 'variants': []}
        Path(self.private, 'cart-private-v1.json').write_text(json.dumps(empty))
        plan = copy.deepcopy(self.plan)
        plan['holdout_suite'] = dict(plan['holdout_suite'], digest=G.spec_digest(empty))
        fin = self.final(plan)
        self.assertEqual((fin['verdict'], fin['held_out']), ('BLOCKED', {}), 'a declared suite that ran nothing proves nothing')
        Path(self.private, 'cart-private-v1.json').write_text(json.dumps(HOLDOUT))
        real = self.svc.run

        def run(alloc, plan_, case_id, archive, *args, **kw):
            if kw.get('variant'):
                raise S.LabBlocked('held-out lab unavailable (synthetic)')
            return real(alloc, plan_, case_id, archive, *args, **kw)
        self.svc.run = run
        fin = self.final(attempt0=1700)
        self.assertEqual((fin['verdict'], fin['held_out']), ('BLOCKED', {'v1': 'blocked'}))
        fin = self.final(attempt0=2700, head=self.broken[0])                  # held-out trouble never hides a failing head
        self.assertEqual(fin['verdict'], 'NEEDS_CHANGES', fin)
        self.assertIn(['BLOCKED', 'held-out variant v1 gave no result on the head'], fin['reasons'])
        self.assertFalse(shows_seed(fin))
        for hidden in ('"expect"', 'holdout', '"script"', 'cart-private'):
            self.assertNotIn(hidden, json.dumps(fin))


class FinalReceipts(Base):
    """S02: a final receipt is recorded on the controller, bound to the run, project, plan, base, head and lab configuration, and
    reaches the box only as a block resolved from that record."""
    RUN, REPO = '0123456789abcdef', 'example-org/shop'

    def ctx(self):
        return I.Context(self.svc, self.plan, self.digest, self.cat, GRADERS, self.inc, lambda repo, sha: self.tar[sha], self.private,
                         'owner@example.com', ['cart/'])

    def ask(self, cand, rnd=1, repaired=(), run=None):
        return I.box_round({'kind': 'lab', 'run': run or self.RUN, 'repo': self.REPO, 'base': self.base, 'candidate': cand, 'round': rnd,
                            'repaired': list(repaired)}, self.ctx())

    def expect(self, **kw):
        c = self.ctx()
        return dict({'run': self.RUN, 'project': self.REPO, 'plan': self.digest, 'base': self.base, 'head': self.good,
                     'config': I.config_digest(c)}, **kw)

    def round_trip(self):
        iid = self.ask(self.broken[0])['incidents'][0]['id']
        ans = self.ask(self.good, rnd=2, repaired=[iid])
        self.assertEqual((ans['repairs'], ans['lab']['verdict']), ({iid: 'verified'}, 'VERIFIED'), ans)
        return ans

    def test_s02_the_round_trip_returns_a_final_resolved_from_the_controller_record(self):
        ans = self.round_trip()
        fin = ans['lab']['final']
        self.assertEqual({k: fin[k] for k in ('protocol', 'kind', 'verdict', 'run', 'project', 'base', 'head', 'plan', 'config')},
                         {'protocol': I.PROTOCOL, 'kind': 'final', 'verdict': 'VERIFIED', 'run': self.RUN, 'project': self.REPO, 'base': self.base,
                          'head': self.good, 'plan': self.digest[:16], 'config': I.config_digest(self.ctx())[:16]})
        self.assertRegex(fin['ref'], r'^[0-9a-f]{16}$')
        self.assertNotEqual(fin['ref'], ans['lab']['receipt'], 'the final is not the round')
        self.assertEqual(I.resolve_final(self.inc, fin['ref'], self.expect()), (fin, ''))
        note = 'ORCH abcd0123 ' + json.dumps(ans, separators=(',', ':'))
        self.assertLessEqual(len(note), 2000)
        self.assertEqual(json.loads(note[len('ORCH abcd0123 '):]), ans, 'survives serialization as it is')
        shown = json.dumps(ans)
        for hidden in ('"expect"', 'holdout', '"script"', 'cart-private', '"held_out"'):
            self.assertNotIn(hidden, shown)
        self.assertFalse(shows_seed(ans))

    def test_s02_empty_unknown_stale_swapped_or_altered_finals_never_resolve(self):
        ans = self.round_trip()
        ref = ans['lab']['final']['ref']
        cases = {
            'empty': ('', self.expect(), 'empty'),
            'malformed': ('not-a-ref', self.expect(), 'empty or malformed'),
            'unknown': ('0' * 16, self.expect(), 'unknown'),
            'another head': (ref, self.expect(head=self.broken[0]), 'another head'),
            'another plan': (ref, self.expect(plan='a' * 64), 'another plan'),
            'another lab configuration': (ref, self.expect(config='b' * 64), 'another config'),
            'another run': (ref, self.expect(run='f' * 16), 'another run'),
            'another project': (ref, self.expect(project='example-org/other'), 'another project'),
            'another base': (ref, self.expect(base=self.broken[0]), 'another base'),
        }
        for name, (r, exp, why) in cases.items():
            with self.subTest(name):
                block, said = I.resolve_final(self.inc, r, exp)
                self.assertIsNone(block)
                self.assertIn(why, said)
        db = sqlite3.connect(self.inc.path)
        db.execute("UPDATE finals SET body=replace(body, '\"verdict\":\"VERIFIED\"', '\"verdict\":\"VERIFIEd\"')")
        db.commit()
        db.close()
        block, said = I.resolve_final(self.inc, ref, self.expect())
        self.assertIsNone(block)
        self.assertIn('does not match its digest', said)

    def test_s02_a_prior_final_swapped_onto_a_new_plan_or_head_is_withheld(self):
        """The controller resolves only what it recorded for this request. A final from an earlier plan or head never rides along."""
        self.round_trip()
        self.plan, self.digest, self.cat, self.private = plan_for(self.root, expect='pass')   # the owner approved another plan
        real = I.final_receipt

        def stale(*a, **kw):                                  # a controller fault: it hands back the earlier head's final
            fin = real(*a, **kw)
            prior = json.loads(sqlite3.connect(self.inc.path).execute('SELECT body FROM finals ORDER BY at LIMIT 1').fetchone()[0])
            return dict(prior, digest=I.digest(prior))
        with unittest.mock.patch.object(I, 'final_receipt', stale):
            ans = self.ask(self.good, rnd=3)
        self.assertEqual(ans['lab']['verdict'], 'BLOCKED', ans)
        self.assertNotIn('final', ans['lab'])
        self.assertIn('another plan', ans['lab']['why'])

    def test_s02_an_unresolved_product_incident_withholds_the_final(self):
        iid = self.ask(self.broken[0])['incidents'][0]['id']
        ans = self.ask(self.good, rnd=2)                       # the box did not say it repaired anything: no repair was checked
        self.assertEqual(ans['lab']['verdict'], 'NEEDS_CHANGES', ans)
        self.assertNotIn('final', ans['lab'])
        self.assertEqual([i['id'] for i in ans['incidents']], [iid], 'the open incident stays a repair objective')
        self.assertIn('not verified', ans['lab']['why'])

    def test_s02_a_failed_held_out_variant_is_the_final_verdict(self):
        ans = self.ask(self.overfit1)                          # passes the public cases, fails the held-out variant
        self.assertEqual((ans['lab']['verdict'], ans['lab']['final']['verdict'], ans['incidents']), ('NEEDS_CHANGES', 'NEEDS_CHANGES', []), ans)
        self.assertFalse(shows_seed(ans))

    def test_s02_the_answer_fits_the_relay_note_at_its_largest(self):
        long = {'id': 'inc-' + 'a' * 16, 'status': 'open', 'title': 'T' * 120, 'paths': ['p/' + 'x' * 120 + '/%d' % n for n in range(10)], 'detail': 'D' * 300}
        ans = {'lab': {'candidate': 'c' * 40, 'verdict': 'NEEDS_CHANGES', 'receipt': 'e' * 16, 'why': 'W' * 200},
               'incidents': [dict(long, id='inc-%016x' % n) for n in range(3)], 'other': [{'id': 'inc-%016x' % (9 + n), 'kind': 'infrastructure'} for n in range(5)],
               'repairs': {'inc-%016x' % n: 'not checked: ' + 'r' * 80 for n in range(10)}, 'protocol': I.PROTOCOL}
        fit = I.fit_answer(ans)
        self.assertLessEqual(len('ORCH abcd0123 ' + json.dumps(fit, separators=(',', ':'))), 2000)
        self.assertEqual((fit['lab'], [i['id'] for i in fit['incidents']]), (ans['lab'], [i['id'] for i in ans['incidents']]), 'the verdict and every objective survive')
        ok = self.round_trip()
        self.assertEqual(I.fit_answer(ok), ok, 'a final answer is never trimmed')

    def test_s02_the_configuration_digest_follows_the_actual_lab(self):
        c = self.ctx()
        base = I.config_digest(c)
        changed = {
            'catalog': dict(c.__dict__, catalog=dict(c.catalog, extra=1)),
            'graders': dict(c.__dict__, graders=dict(c.graders, extra=1)),
            'plan': dict(c.__dict__, plan_digest='a' * 64),
            'held-out suite': dict(c.__dict__, plan=dict(c.plan, holdout_suite={'id': 'other', 'digest': 'sha256:' + '0' * 64})),
            'image': dict(c.__dict__, plan=dict(c.plan, template=dict(c.plan['template'], image='sha256:' + '1' * 64))),
            'provider': dict(c.__dict__, svc=type('S', (), {'provider': type('P', (), {'name': 'pool:other'})()})()),
        }
        for name, d in changed.items():
            with self.subTest(name):
                self.assertNotEqual(I.config_digest(type('C', (), d)()), base)
        self.assertEqual(I.config_digest(self.ctx()), base, 'the same lab gives the same digest')

    def test_s02_a_malformed_run_or_repository_is_refused(self):
        for bad in ({'run': '../../etc'}, {'run': 7}, {'repo': 'not a repo'}, {'repo': '../x/y'}):
            with self.subTest(bad):
                a = dict({'kind': 'lab', 'run': self.RUN, 'repo': self.REPO, 'base': self.base, 'candidate': self.good, 'round': 1, 'repaired': []}, **bad)
                self.assertEqual(I.box_round(a, self.ctx()), {'error': 'the lab request names a malformed run or repository'})

    def test_s02_missing_controller_configuration_stays_incomplete(self):
        cfg = os.path.join(self.root, 'lab.json')
        Path(cfg).write_text(json.dumps({'ledger': os.path.join(self.root, 'l.sqlite3'), 'plan': 'x'}))
        with unittest.mock.patch.dict(os.environ, {'PROCURATOR_LAB_CONFIG': cfg}):
            self.assertEqual(I.broker_lab({'candidate': self.good, 'base': self.base}), {'error': 'the lab configuration is incomplete'})
        with unittest.mock.patch.dict(os.environ, {'PROCURATOR_LAB_CONFIG': os.path.join(self.root, 'absent.json')}):
            self.assertEqual(I.broker_lab({'candidate': self.good, 'base': self.base}), {'error': 'the lab is not available in this preview: no lab is configured on this controller'})


class Manifest(unittest.TestCase):
    def test_registered_in_the_add_on(self):
        files = json.loads((HERE / 'addons' / 'x.json').read_text())['files']
        for f in ('integrations/web/lab_incidents.py', 'integrations/web/test_lab_incidents.py', 'integrations/web/lab_fixtures/cart/overfit.py'):
            self.assertIn(f, files)


if __name__ == '__main__':
    unittest.main()
