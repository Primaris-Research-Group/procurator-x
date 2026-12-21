"""X-LAB packet 05: immutable lab plans (LAB.md) and evidence records. Synthetic catalog and evidence only."""
import ast
import copy
import json
import os
import random
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import lab_evidence as E
import lab_plan as L
import project_store as PS

FIX = HERE / 'lab_fixtures'
GOOD = (FIX / 'LAB.good.md').read_text()
CAT = json.loads((FIX / 'catalog.json').read_text())
EVID = json.loads((FIX / 'evidence.json').read_text())
NOW = 1799000000          # 2027-01-03: before the fixtures' evidence expires


def render_source(src):
    return '# A plan\n\n```json\n' + json.dumps(src, indent=1) + '\n```\n'


def dset(obj, path, value=None, drop=False):
    keys = path.split('.')
    for k in keys[:-1]:
        obj = obj[int(k)] if isinstance(obj, list) else obj[k]
    last = keys[-1]
    if drop:
        del obj[last]
    elif isinstance(obj, list):
        obj[int(last)] = value
    else:
        obj[last] = value


def good_source():
    return json.loads(L.fenced(GOOD))


class Format(unittest.TestCase):
    def test_the_good_plan_resolves_and_pins_every_reference(self):
        lab = L.load(GOOD, CAT, now=NOW)
        r = lab['resolved']
        self.assertEqual(r['template']['image'], CAT['templates']['synthetic-store-v1']['image'])
        self.assertEqual([c['id'] for c in r['cases']], ['edit-remove', 'lost-ack', 'restart'])
        self.assertEqual(r['cases'][1]['driver']['digest'], CAT['executables']['cart-client.v1']['digest'])
        self.assertEqual(r['cases'][1]['thresholds'], {'max_mutations': 1.0}, 'grader defaults are written out')
        self.assertEqual(len(lab['digest']), 64)

    def test_every_negative_fails_before_anything_is_created(self):
        cases = json.loads((FIX / 'negatives.json').read_text())
        self.assertGreaterEqual(len(cases), 40)
        for n in cases:
            with self.subTest(n['name']):
                if 'text_append' in n:
                    text = GOOD + n['text_append']
                elif 'text_replace' in n:
                    self.assertIn(n['text_replace'][0], GOOD, 'the fixture edit applies')
                    text = GOOD.replace(n['text_replace'][0], n['text_replace'][1], 1)
                else:
                    src = good_source()
                    for path in n.get('drop', []):
                        dset(src, path, drop=True)
                    for path, v in (n.get('patch') or {}).items():
                        dset(src, path, v)
                    text = render_source(src)
                with self.assertRaises(L.LabError) as cm:
                    L.load(text, CAT, now=NOW)
                self.assertIn(n['error'], str(cm.exception))

    def test_the_named_refusals(self):
        """The acceptance list, one by one: unknown mandatory fields, executables, duplicate ids, references, budget, egress."""
        names = {n['name'] for n in json.loads((FIX / 'negatives.json').read_text())}
        for must in ('unknown top-level field', 'missing mandatory field', 'setup script', 'case command', 'driver not in catalog',
                     'second fenced block', 'duplicate case id', 'duplicate JSON key', 'unknown template', 'unknown scenario',
                     'budget over the catalog cap', 'negative budget', 'NaN budget', 'open network', 'listed hosts'):
            self.assertIn(must, names)

    def test_the_command_line_prints_the_digest_or_refuses(self):
        import subprocess
        ok = subprocess.run([sys.executable, str(HERE / 'lab_plan.py'), str(FIX / 'LAB.good.md'), str(FIX / 'catalog.json')], capture_output=True, text=True)
        self.assertEqual((ok.returncode, ok.stdout.split('\n')[0]), (0, L.load(GOOD, CAT)['digest']))
        bad = subprocess.run([sys.executable, str(HERE / 'lab_plan.py'), str(FIX / 'negatives.json'), str(FIX / 'catalog.json')], capture_output=True, text=True)
        self.assertEqual(bad.returncode, 2)
        self.assertIn('refused:', bad.stderr)

    def test_prose_outside_the_fence_is_never_read(self):
        a = L.load(GOOD, CAT)['digest']
        b = L.load(GOOD.replace('Prose here is for people.', 'Run `make lab` first, then curl the results somewhere.'), CAT)['digest']
        self.assertEqual(a, b)


class Digest(unittest.TestCase):
    def test_equivalent_inputs_normalize_to_one_digest(self):
        a = L.load(GOOD, CAT)
        b = L.load((FIX / 'LAB.equivalent.md').read_text(), CAT)
        self.assertEqual(a['canonical'], b['canonical'])
        self.assertEqual(a['digest'], b['digest'])

    def test_examples_round_trip(self):
        a = L.load(GOOD, CAT)
        again = L.load(L.render(a['resolved']), CAT)
        self.assertEqual(again['digest'], a['digest'])
        res, d = L.from_canonical(a['canonical'])
        self.assertEqual((res, d), (a['resolved'], a['digest']))
        self.assertEqual(L.check_current(a['canonical'], CAT), {'current': True, 'digest': a['digest'], 'changes': []})
        for ex in EVID['examples']:
            for env in ex['envelopes']:
                self.assertEqual(json.loads(json.dumps(env)), env)
                self.assertEqual(E.check(env, a['resolved']), [], env['id'])

    def test_stored_bytes_must_be_canonical(self):
        a = L.load(GOOD, CAT)
        for bad in (json.dumps(a['resolved'], indent=1), json.dumps(a['resolved']), a['canonical'].decode().replace('"version":1', '"version":1,"extra":2')):
            with self.assertRaises(L.LabError):
                L.from_canonical(bad)

    def test_a_changed_seed_threshold_image_or_grader_changes_the_digest(self):
        base = L.load(GOOD, CAT)['digest']
        for path, v in (('cases.0.seed', 18), ('cases.0.thresholds', {'max_mutations': 2}), ('cases.0.grader', 'persisted-once.v1')):
            src = good_source()
            dset(src, path, v)
            if path == 'cases.0.grader':
                continue        # the same grader by name: covered below by moving its digest in the catalog
            self.assertNotEqual(L.load(render_source(src), CAT)['digest'], base, path)
        for kind, name, field, word in (('templates', 'synthetic-store-v1', 'image', 'image'), ('graders', 'persisted-once.v1', 'digest', 'grader'),
                                        ('scenarios', 'cart.lifecycle.v1', 'digest', 'scenario'), ('executables', 'cart-client.v1', 'digest', 'driver')):
            cat = copy.deepcopy(CAT)
            cat[kind][name][field] = 'sha256:' + 'e' * 64
            self.assertNotEqual(L.load(GOOD, cat)['digest'], base, name)
            moved = L.check_current(L.load(GOOD, CAT)['canonical'], cat)
            self.assertFalse(moved['current'], name)
            self.assertTrue(any(word in ch for ch in moved['changes']), moved['changes'])
        cat = copy.deepcopy(CAT)
        del cat['scenarios']['cart.lifecycle.v1']
        self.assertIn('no longer valid', L.check_current(L.load(GOOD, CAT)['canonical'], cat)['changes'][0])

    def test_a_changed_plan_revokes_the_old_approval_in_the_store(self):
        with tempfile.TemporaryDirectory() as td:
            s = PS.ProjectStore(os.path.join(td, 'p.sqlite3'), now=lambda: NOW)
            owner = ('owner@example.com', 'owner')
            s.run('p', 'project.create', {'owner': owner[0], 'title': 'Cart', 'repos': [{'repo': 'example-org/shop', 'base': 'main', 'sha': 'b' * 40}]}, *owner)
            a = L.load(GOOD, CAT)
            src = good_source()
            src['cases'][0]['seed'] = 18
            b = L.load(render_source(src), CAT)
            for lab in (a, b):
                s.run('p', 'lab.register', {'canonical': lab['canonical'].decode()}, *owner)
            goal = {'goal_id': 'cart-retry', 'text': 'One add, one row.', 'baselines': {'example-org/shop': 'b' * 40}, 'lab_digest': a['digest'], 'grader_version': 'eval-1'}
            s.run('p', 'goal.revise', goal, *owner)
            bind = PS.binding(s.state('p'), 'cart-retry')
            s.run('p', 'approval.record', {'approval_id': 'ap1', 'subject': 'goal:cart-retry', 'digest': bind}, *owner)
            self.assertTrue(PS.approved(s.state('p'), 'cart-retry'))
            s.run('p', 'goal.revise', dict(goal, lab_digest=b['digest']), *owner)
            self.assertFalse(PS.approved(s.state('p'), 'cart-retry'), 'a new seed is a new plan: the old approval no longer covers it')


class Store(unittest.TestCase):
    def setUp(self):
        self.td = tempfile.TemporaryDirectory()
        self.s = PS.ProjectStore(os.path.join(self.td.name, 'p.sqlite3'), now=lambda: NOW)
        self.owner = ('owner@example.com', 'owner')
        self.s.run('p', 'project.create', {'owner': self.owner[0], 'title': 'Cart', 'repos': [{'repo': 'example-org/shop', 'base': 'main'}]}, *self.owner)
        self.lab = L.load(GOOD, CAT)

    def tearDown(self):
        self.td.cleanup()

    def test_register_is_immutable_and_checked(self):
        rev = self.s.state('p')['revision']
        for bad in ('{}', json.dumps(self.lab['resolved'], indent=1), self.lab['canonical'].decode()[:-1]):
            with self.assertRaises(PS.StoreError):
                self.s.run('p', 'lab.register', {'canonical': bad}, *self.owner)
        with self.assertRaises(PS.StoreError):
            self.s.run('p', 'lab.register', {'canonical': self.lab['canonical'].decode(), 'digest': 'f' * 64}, *self.owner)
        self.assertEqual(self.s.state('p')['revision'], rev, 'nothing was written')
        self.s.run('p', 'lab.register', {'canonical': self.lab['canonical'].decode()}, *self.owner)
        with self.assertRaises(PS.Conflict):
            self.s.run('p', 'lab.register', {'canonical': self.lab['canonical'].decode()}, *self.owner)
        with self.assertRaises(PS.StoreError):
            self.s.run('p', 'lab.register', {'canonical': self.lab['canonical'].decode()}, 'worker-a', 'builder')
        kept = self.s.state('p')['labs'][self.lab['digest']]
        self.assertEqual((kept['goal'], L.from_canonical(kept['canonical'])[1]), ('cart-retry', self.lab['digest']))
        self.assertTrue(self.s.verify('p')['ok'])

    def test_a_full_lab_digest_must_be_registered_for_its_goal_and_a_short_label_still_works(self):
        goal = {'goal_id': 'cart-retry', 'text': 'One add, one row.'}
        with self.assertRaisesRegex(PS.StoreError, 'not registered'):
            self.s.run('p', 'goal.revise', dict(goal, lab_digest=self.lab['digest']), *self.owner)
        self.s.run('p', 'goal.revise', dict(goal, lab_digest='d' * 16), *self.owner)          # the packet 03/04 label
        self.s.run('p', 'lab.register', {'canonical': self.lab['canonical'].decode()}, *self.owner)
        with self.assertRaisesRegex(PS.StoreError, 'not registered for goal other'):
            self.s.run('p', 'goal.revise', {'goal_id': 'other', 'text': 'x', 'lab_digest': self.lab['digest']}, *self.owner)
        self.s.run('p', 'goal.revise', dict(goal, lab_digest=self.lab['digest']), *self.owner)
        self.assertEqual(self.s.state('p')['goals']['cart-retry']['lab_digest'], self.lab['digest'])


class Migration(unittest.TestCase):
    def tearDown(self):
        L.MIGRATIONS.clear()

    def test_newer_missing_and_broken_versions_are_refused(self):
        src = good_source()
        for v, msg in ((2, 'reads up to version 1'), (0, 'no migration'), (None, 'whole number'), (True, 'whole number')):
            s = dict(src, version=v)
            with self.assertRaisesRegex(L.LabError, msg):
                L.parse(render_source(s))
        L.MIGRATIONS[0] = lambda p: p             # forgets to raise the version
        with self.assertRaisesRegex(L.LabError, 'did not produce version 1'):
            L.parse(render_source(dict(src, version=0)))

    def test_a_restating_migration_keeps_the_digest(self):
        def v0_to_v1(p):                          # an imagined version 0 called the network field "egress"
            p['network'] = p.pop('egress')
            p['version'] = 1
            return p
        L.MIGRATIONS[0] = v0_to_v1
        src = good_source()
        src['version'] = 0
        src['egress'] = src.pop('network')
        self.assertEqual(L.load(render_source(src), CAT)['digest'], L.load(GOOD, CAT)['digest'])


class Privacy(unittest.TestCase):
    def test_case_descriptions_carry_no_private_expectations(self):
        lab = L.load(GOOD, CAT)
        for c in lab['resolved']['cases']:
            text = json.dumps(L.case_description(lab['resolved'], c['id'], CAT))
            self.assertNotIn('PRIVATE', text)
            self.assertNotIn('expected', text)
            self.assertNotIn('cart-private', text)
            self.assertNotIn('max_mutations', text, 'grader thresholds stay with the grader')
            self.assertNotIn(c['grader']['digest'], text)

    def test_no_network_and_standard_library_only(self):
        for name in ('lab_plan.py', 'lab_evidence.py'):
            tree = ast.parse((HERE / name).read_text())
            mods = {n.names[0].name.split('.')[0] for n in ast.walk(tree) if isinstance(n, ast.Import)} | \
                   {n.module.split('.')[0] for n in ast.walk(tree) if isinstance(n, ast.ImportFrom) and n.module}
            self.assertEqual(mods - {'hashlib', 'json', 'math', 're', 'sys', 'datetime'}, set(), name)
            self.assertFalse(mods & {'socket', 'http', 'urllib', 'subprocess', 'ssl'}, name)


class Evidence(unittest.TestCase):
    def setUp(self):
        self.lab = L.load(GOOD, CAT)
        self.plan = self.lab['resolved']
        self.cur = EVID['current']
        self.assertEqual(self.cur['plan'], self.lab['digest'], 'the evidence fixture matches the plan fixture')
        self.n = 0

    def env(self, case, status, attempt, lab=None, target='candidate', **kw):
        self.n += 1
        base = EVID['examples'][0]['envelopes'][0]
        c = next(x for x in self.plan['cases'] if x['id'] == case)
        e = dict(copy.deepcopy(base), id='ev-%d' % self.n, case=case, case_version=c['scenario']['version'], grader=c['grader'], seed=c['seed'],
                 target=target, status=status, attempt=attempt, lab_id=lab or 'lab-%d' % self.n,
                 reasons=[] if status == 'passed' else ['%s (synthetic)' % status])
        e.update(kw)
        return e

    def green_set(self):
        return [self.env('lost-ack', 'failed', 1, target='base'), self.env('lost-ack', 'passed', 1), self.env('lost-ack', 'passed', 2),
                self.env('edit-remove', 'passed', 1), self.env('edit-remove', 'passed', 2)]

    def test_examples_give_six_distinct_case_results(self):
        seen = {}
        for ex in EVID['examples']:
            d = E.decide(self.plan, ex['envelopes'], self.cur, NOW)
            seen[ex['name']] = d['cases'][ex['case']]['status']
            self.assertEqual(d['cases'][ex['case']]['status'], ex['status'], ex['name'])
        self.assertEqual(set(seen.values()), {'missing', 'disabled', 'flaky', 'failed', 'blocked', 'passed'})
        self.assertEqual(len(set(E.MEANING.values())), 6)
        self.assertEqual(set(E.MEANING), set(seen.values()))

    def test_a_complete_clean_set_is_verified(self):
        d = E.decide(self.plan, self.green_set(), self.cur, NOW)
        self.assertEqual((d['verdict'], d['green']), ('VERIFIED', True), d['reasons'])
        self.assertEqual(d['cases']['restart']['status'], 'disabled')

    def test_rejected_stale_or_expired_evidence_is_inspectable_but_never_green(self):
        green = self.green_set()
        variants = {
            'stale candidate': [dict(e, candidate_sha='d' * 40) for e in green],
            'stale image': [dict(e, image='sha256:' + 'e' * 64) for e in green],
            'stale plan': [dict(e, plan='a' * 64) for e in green],
            'stale seed': [dict(e, seed=e['seed'] + 1) for e in green],
            'stale grader': [dict(e, grader={'id': e['grader']['id'], 'digest': 'sha256:' + '0' * 64}) for e in green],
            'rejected by review': [dict(e, review={'state': 'rejected', 'by': 'owner@example.com', 'reason': 'trace does not match'}) for e in green],
            'malformed': [dict(e, status='flaky') for e in green],
            'expired': green,
        }
        for name, envs in variants.items():
            with self.subTest(name):
                d = E.decide(self.plan, envs, self.cur, NOW + 400 * 86400 if name == 'expired' else NOW)
                self.assertFalse(d['green'])
                self.assertEqual(d['counted'], 0)
                self.assertEqual(len(d['inspectable']), len(envs), 'every record can still be inspected')
                self.assertTrue(all(c['status'] == 'missing' for cid, c in d['cases'].items() if cid != 'restart'))
                if name.startswith('stale'):
                    self.assertEqual(d['verdict'], 'STALE')
        # mixed with a current set, the stale and rejected records change nothing and are still listed
        d = E.decide(self.plan, green + variants['stale candidate'] + variants['rejected by review'], self.cur, NOW)
        self.assertEqual((d['verdict'], len(d['inspectable'])), ('VERIFIED', 10))

    def test_every_required_case_ends_in_a_terminal_state(self):
        rnd = random.Random(5)
        for _ in range(400):
            envs = []
            for case in ('lost-ack', 'edit-remove', 'restart'):
                for a in range(rnd.randint(0, 4)):
                    e = self.env(case, rnd.choice(E.ATTEMPT), a + 1, lab=rnd.choice(['lab-a', 'lab-b', 'lab-c']),
                                 target=rnd.choice(['base', 'candidate', 'candidate']), cleanup=rnd.choice(['done', 'done', 'done', 'failed']))
                    if rnd.random() < 0.15:
                        e['candidate_sha'] = 'd' * 40
                    envs.append(e)
            d = E.decide(self.plan, envs, self.cur, NOW)
            for c in self.plan['cases']:
                st = d['cases'][c['id']]['status']
                self.assertIn(st, E.TERMINAL if c['required'] else E.TERMINAL + ('disabled',))
            if d['green']:
                for c in self.plan['cases']:
                    if c['required']:
                        self.assertEqual(d['cases'][c['id']]['status'], 'passed')
                        self.assertGreaterEqual(d['cases'][c['id']]['clean_rounds'], self.plan['clean_rounds'])
                self.assertFalse(any(i['kind'] == 'usable' for i in d['inspectable']))

    def test_rules_that_hold_back_a_pass(self):
        g = self.green_set()
        cases = {
            'one clean round': (g[:2] + g[3:4], 'BLOCKED', '1 of 2 clean rounds'),
            'same lab twice': (g[:2] + [dict(g[2], lab_id=g[1]['lab_id'])] + g[3:], 'BLOCKED', 'clean rounds'),
            'failure not reproduced': ([self.env('lost-ack', 'passed', 1, target='base')] + g[1:], 'BLOCKED', 'not reproduced'),
            'baseline never ran': (g[1:], 'BLOCKED', 'not run'),
            'cleanup failed': (g[:4] + [dict(g[4], cleanup='failed')], 'BLOCKED', 'cleanup not confirmed'),
            'fails on both': (g[:3] + [self.env('edit-remove', 'failed', 1, target='base'), self.env('edit-remove', 'failed', 1), self.env('edit-remove', 'failed', 2)],
                              'BASELINE_FAILURE', 'fails on the baseline too'),
            'regression': (g[:3] + [self.env('edit-remove', 'failed', 1), self.env('edit-remove', 'failed', 2)], 'NEEDS_CHANGES', 'fails on the candidate'),
            'flaky': (g[:3] + [self.env('edit-remove', 'passed', 1), self.env('edit-remove', 'failed', 2), self.env('edit-remove', 'passed', 3)], 'FLAKY', 'both pass and fail'),
            'duplicate id': (g[:4] + [dict(g[4], id=g[3]['id'])], 'BLOCKED', '1 of 2 clean rounds'),
        }
        for name, (envs, verdict, text) in cases.items():
            with self.subTest(name):
                d = E.decide(self.plan, envs, self.cur, NOW)
                self.assertEqual(d['verdict'], verdict, d['reasons'])
                self.assertTrue(any(text in r[1] for r in d['reasons']), d['reasons'])
                self.assertFalse(d['green'])

    def test_overlapping_outcomes_keep_every_reason(self):
        envs = [self.env('lost-ack', 'failed', 1, target='base'), self.env('lost-ack', 'passed', 1), self.env('lost-ack', 'failed', 2),
                self.env('edit-remove', 'failed', 1), self.env('edit-remove', 'blocked', 2, cleanup='pending')]
        d = E.decide(self.plan, envs, self.cur, NOW)
        codes = [r[0] for r in d['reasons']]
        self.assertEqual(d['verdict'], 'NEEDS_CHANGES')
        for c in ('NEEDS_CHANGES', 'FLAKY', 'BLOCKED'):
            self.assertIn(c, codes)

    def required_pass(self, case='edit-remove'):
        plan = copy.deepcopy(self.plan)
        next(c for c in plan['cases'] if c['id'] == case)['expect_baseline'] = 'pass'
        return plan

    def test_s01_a_required_baseline_pass_needs_a_passing_baseline(self):
        """S01: when the plan says a case must pass on the base, only a passing baseline on the current inputs counts. A failed
        baseline has its own reason; absent or unusable baseline evidence is inconclusive, never a pass."""
        plan, g = self.required_pass(), self.green_set()
        base = lambda status, attempt=1, **kw: self.env('edit-remove', status, attempt, target='base', **kw)
        old = dict(started_at='2026-12-01T00:00:00Z', finished_at='2026-12-01T00:05:00Z')
        rejected = {'state': 'rejected', 'by': 'owner@example.com', 'reason': 'trace does not match'}
        cases = {
            'absent': ([], 'BLOCKED', 'baseline gave no result (not run)'),
            'blocked': ([base('blocked')], 'BLOCKED', 'baseline gave no result (blocked)'),
            'expired': ([base('passed', **old)], 'BLOCKED', 'baseline gave no result (not run)'),
            'rejected by review': ([base('passed', review=rejected)], 'BLOCKED', 'baseline gave no result (not run)'),
            'stale': ([base('passed', base_sha='d' * 40)], 'STALE', 'baseline evidence for older inputs'),
            'mixed': ([base('passed'), base('failed', 2)], 'BLOCKED', 'baseline both passed and failed'),
            'failed': ([base('failed')], 'BASELINE_FAILURE', 'fails on the baseline, which was expected to pass'),
        }
        for name, (extra, verdict, text) in cases.items():
            with self.subTest(name):
                d = E.decide(plan, g + extra, self.cur, NOW)
                self.assertEqual(d['verdict'], verdict, d['reasons'])
                self.assertFalse(d['green'])
                self.assertTrue(any(r[1].startswith('case edit-remove') and text in r[1] for r in d['reasons']), d['reasons'])
                self.assertEqual(d['cases']['edit-remove']['status'], 'passed', 'the candidate result itself is unchanged')
        d = E.decide(plan, g + [base('passed')], self.cur, NOW)                      # control: a current passing baseline
        self.assertEqual((d['verdict'], d['cases']['edit-remove']['baseline']), ('VERIFIED', 'passed'), d['reasons'])

    def test_s01_simultaneous_baseline_reasons_are_all_kept(self):
        plan = self.required_pass()
        envs = self.green_set()[:3] + [self.env('edit-remove', 'blocked', 1, target='base'), self.env('edit-remove', 'passed', 1, cleanup='pending'),
                                       self.env('edit-remove', 'passed', 2)]
        d = E.decide(plan, envs, self.cur, NOW)
        er = [r[1] for r in d['reasons'] if r[1].startswith('case edit-remove')]
        self.assertEqual(len(er), 2, d['reasons'])
        self.assertTrue(any('baseline gave no result' in t for t in er) and any('cleanup not confirmed' in t for t in er), er)

    def test_s01_an_expected_failure_still_needs_reproduction_and_any_stays_compatible(self):
        g = self.green_set()
        for name, base in (('blocked', self.env('lost-ack', 'blocked', 1, target='base')), ('passed', self.env('lost-ack', 'passed', 1, target='base')),
                           ('stale', self.env('lost-ack', 'failed', 1, target='base', base_sha='d' * 40))):
            with self.subTest('lost-ack baseline ' + name):
                d = E.decide(self.plan, [base] + g[1:], self.cur, NOW)
                self.assertEqual(d['verdict'], 'BLOCKED', d['reasons'])
                self.assertTrue(any('not reproduced' in r[1] for r in d['reasons']), d['reasons'])
        for name, extra in (('absent', []), ('blocked', [self.env('edit-remove', 'blocked', 1, target='base')]),
                            ('failed', [self.env('edit-remove', 'failed', 1, target='base')])):
            with self.subTest('edit-remove any, baseline ' + name):
                d = E.decide(self.plan, g + extra, self.cur, NOW)                   # expect_baseline any: the base does not matter
                self.assertEqual(d['verdict'], 'VERIFIED', d['reasons'])

    def test_s01_copies_of_one_result_count_once(self):
        """Two clean rounds mean two results from two fresh labs. A copy of one result under a new id, lab id or attempt number
        is kept for inspection but never counted a second time."""
        g = self.green_set()
        trace = lambda h: {'kind': 'trace', 'ref': 'artifact://t/%s' % h, 'sha256': h * 64, 'bytes': 10}
        traced = dict(g[3], artifacts=g[3]['artifacts'] + [trace('a')])
        copies = {
            'new id and lab, same attempt': (g[3], dict(g[3], id='ev-copy', lab_id='lab-copy')),
            'new id and attempt, same lab': (g[3], dict(g[3], id='ev-copy', attempt=2)),
            'new id, lab and attempt, same trace': (traced, dict(traced, id='ev-copy', lab_id='lab-copy', attempt=2)),
        }
        for name, (one, copy_) in copies.items():
            with self.subTest(name):
                d = E.decide(self.plan, g[:3] + [one, copy_], self.cur, NOW)
                self.assertEqual(d['verdict'], 'BLOCKED', d['reasons'])
                self.assertTrue(any('1 of 2 clean rounds' in r[1] for r in d['reasons']), d['reasons'])
                self.assertEqual(d['cases']['edit-remove']['attempts'], 1)
                self.assertEqual([(i['id'], i['kind']) for i in d['inspectable']], [('ev-copy', 'rejected')])
                self.assertIn('copy of', d['inspectable'][0]['why'])
        two = dict(traced, id='ev-second', lab_id='lab-second', attempt=2, artifacts=g[3]['artifacts'] + [trace('b')])
        d = E.decide(self.plan, g[:3] + [traced, two], self.cur, NOW)                   # control: two real results
        self.assertEqual((d['verdict'], d['cases']['edit-remove']['clean_rounds']), ('VERIFIED', 2), d['reasons'])

    def test_s01_retained_proof_is_checked_when_the_controller_asks(self):
        """decide() stays pure; the controller passes a proof check, and a counted result without its retained bytes blocks."""
        g = self.green_set()
        broken = g[4]['id']
        proof = lambda e: ['required trace is missing from the artifact store'] if e['id'] == broken else []
        d = E.decide(self.plan, g, self.cur, NOW, proof=proof)
        self.assertEqual(d['verdict'], 'BLOCKED', d['reasons'])
        self.assertTrue(any('case edit-remove' in r[1] and 'retained proof' in r[1] and 'trace' in r[1] for r in d['reasons']), d['reasons'])
        self.assertEqual(d['cases']['edit-remove']['status'], 'passed')
        d = E.decide(self.plan, g, self.cur, NOW, proof=lambda e: [])
        self.assertEqual(d['verdict'], 'VERIFIED')
        fail = g[:3] + [self.env('edit-remove', 'failed', 1), self.env('edit-remove', 'failed', 2)]
        d = E.decide(self.plan, fail, self.cur, NOW, proof=lambda e: ['gone'] if e['status'] == 'failed' else [])
        self.assertEqual(d['verdict'], 'NEEDS_CHANGES', 'a failure without its bytes still counts as a failure')
        self.assertIn('BLOCKED', [r[0] for r in d['reasons']])

    def test_malformed_records_say_why(self):
        e = self.env('edit-remove', 'failed', 1, reasons=[])
        self.assertIn('a failed attempt says why', E.check(e, self.plan))
        e = self.env('edit-remove', 'passed', 1, artifacts=[{'kind': 'video', 'ref': 'x', 'sha256': '0' * 64, 'bytes': 1}])
        self.assertTrue(any('video' in p for p in E.check(e, self.plan)))
        e = self.env('edit-remove', 'passed', 1, retention_days=90)
        self.assertTrue(any('retention' in p for p in E.check(e, self.plan)))
        e = dict(self.env('edit-remove', 'passed', 1), case='nope')
        self.assertTrue(any('not in the plan' in p for p in E.check(e, self.plan)))


class Manifest(unittest.TestCase):
    def test_registered_in_the_add_on(self):
        files = json.loads((HERE / 'addons' / 'x.json').read_text())['files']
        for f in ['lab_plan.py', 'lab_evidence.py', 'test_lab_plan.py'] + ['lab_fixtures/' + p.name for p in sorted(FIX.iterdir()) if p.is_file()]:
            self.assertIn('integrations/web/' + f, files)


if __name__ == '__main__':
    unittest.main()
