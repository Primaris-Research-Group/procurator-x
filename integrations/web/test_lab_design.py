"""X-LAB packet 08: lab scenarios proposed by a designer and checked independently. An offline stub and a Gemini 4 Carbon
adapter with a mock transport; dry runs in the fake VM of test_lab_grading. No network, no key, no spending."""
import copy
import json
import os
import stat
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import lab_archive as A
import lab_design as D
import lab_grade as G
import lab_plan as L
import lab_service as S
import project_store as PS
from test_lab_grading import GuestPool, Clock, repo

CAT = json.loads((HERE / 'lab_cart' / 'catalog.json').read_text())
GRADERS = json.loads((HERE / 'lab_cart' / 'graders.json').read_text())
CALIB = json.loads((HERE / 'lab_cart' / 'calibration.json').read_text())
LABMD = (HERE / 'lab_cart' / 'LAB.md').read_text()
GOAL = {'id': 'cart-retry', 'text': 'A lost acknowledgement never adds an item twice.'}
CONTRACTS = [{'method': 'POST', 'path': '/cart/items', 'fields': ['sku', 'qty', 'request_id'], 'summary': 'Add an item; request_id makes a retry safe.'},
             {'method': 'DELETE', 'path': '/cart/items', 'fields': ['sku'], 'summary': 'Remove an item.'}]
FAKE_KEY = 'AIza' + 'Q' * 35                     # built at run time: not a real key, and not a literal in the source
CONFIG = {'provider': 'carbon', 'model': 'gemini-4-carbon', 'max_output_tokens': 4096, 'max_input_tokens': 16000,
          'usd_per_mtok_in': 2.0, 'usd_per_mtok_out': 12.0}


def request():
    return D.build_request(GOAL, CONTRACTS, CAT, GRADERS, 'cart-lab-v1')


def cand(cid='c1', steps=None, grader='persisted-once.v1', caps=('cart-api', 'lossy-network', 'synthetic-clock'), seed=500, **kw):
    c = {'id': cid, 'scenario': {'version': '1', 'steps': steps or [{'op': 'add', 'sku': '$sku', 'qty': 1, 'lose_response': 2}, {'op': 'view'}]},
         'fixture_recipe': {'template': 'cart-lab-v1', 'capabilities': list(caps), 'seed': seed},
         'edge_cases': ['two lost answers'], 'rationale': 'Retries must stay idempotent.', 'grader': grader}
    c.update(kw)
    return c


def answer(*cands, schema=D.SCHEMA):
    return {'schema': schema, 'candidates': list(cands)}


class Base(unittest.TestCase):
    def setUp(self):
        self.td = tempfile.TemporaryDirectory()
        self.root = self.td.name
        self.sleeps = []

    def tearDown(self):
        self.td.cleanup()

    def session(self, provider, **kw):
        kw.setdefault('sleep', self.sleeps.append)
        return D.DesignSession(provider, os.path.join(self.root, 'sessions'), CAT, GRADERS, **kw)


class StubSessions(Base):
    def test_the_default_stub_proposes_and_a_saved_session_replays_the_same(self):
        rec = self.session(D.StubDesigner()).run(request())
        self.assertEqual((rec['status'], rec['attempts']), ('proposed', 1))
        self.assertEqual([c['id'] for c in rec['parsed']['candidates']], ['double-lost-ack', 'remove-after-lost-ack'])
        again = D.replay(os.path.join(self.root, 'sessions', rec['id'] + '.json'), CAT, GRADERS)
        self.assertEqual([c['digest'] for c in again['parsed']['candidates']], [c['digest'] for c in rec['parsed']['candidates']])
        self.assertEqual(D.StubDesigner().propose(request(), 1)['text'], D.StubDesigner().propose(request(), 1)['text'], 'deterministic')

    def test_invalid_output_is_retried_within_the_limit(self):
        rec = self.session(D.StubDesigner(['not json at all', '{"schema": "%s", "candidates": 3}' % D.SCHEMA, answer(cand())])).run(request())
        self.assertEqual((rec['status'], rec['attempts']), ('proposed', 3))
        self.assertTrue(any('not JSON' in r for r in rec['reasons']))
        rec = self.session(D.StubDesigner(['x', 'y', 'z', answer(cand())])).run(request())
        self.assertEqual((rec['status'], rec['attempts']), ('invalid', 3), 'three attempts, then it stops')
        rec = self.session(D.StubDesigner(['{"schema": "%s", "candidates": [], "candidates": []}' % D.SCHEMA])).run(request())
        self.assertIn('duplicate key', ' '.join(rec['reasons']))

    def test_timeouts_retry_with_backoff_and_quota_exhaustion_stops(self):
        rec = self.session(D.StubDesigner([D.Timeout('slow'), D.Timeout('slow'), answer(cand())])).run(request())
        self.assertEqual((rec['status'], rec['attempts'], self.sleeps), ('proposed', 3, [2, 4]))
        rec = self.session(D.StubDesigner([D.Timeout('slow')] * 5)).run(request())
        self.assertEqual(rec['status'], 'timeout')
        rec = self.session(D.StubDesigner([D.QuotaExhausted('429'), answer(cand())])).run(request())
        self.assertEqual((rec['status'], rec['attempts']), ('quota_exhausted', 1), 'quota exhaustion is not retried')

    def test_an_unknown_schema_version_is_rejected_without_retry(self):
        stub = D.StubDesigner([answer(cand(), schema='procurator-x/lab-design@2'), answer(cand())])
        rec = self.session(stub).run(request())
        self.assertEqual((rec['status'], rec['attempts'], len(stub.outputs)), ('rejected', 1, 1))
        self.assertIn('unknown answer schema', rec['reasons'][0])

    def test_duplicate_candidates_are_dropped(self):
        existing = {'version': '1.0.0', 'steps': [{'op': 'add', 'sku': '$sku', 'qty': 1, 'lose_response': 1}, {'op': 'view'}]}
        rec = self.session(D.StubDesigner([answer(cand('a'), cand('a', seed=600), cand('b'),
                                                  cand('c', steps=existing['steps'], scenario=existing))])).run(request())
        p = rec['parsed']
        self.assertEqual([c['id'] for c in p['candidates']], ['a'])
        self.assertEqual([d['why'] for d in p['duplicates']], ['same id', 'same scenario, seed and grader', 'an existing scenario'])

    def test_candidates_outside_the_approved_vocabulary_are_rejected(self):
        bad = {
            'unapproved image': cand('i1', fixture_recipe={'template': 'ubuntu-latest', 'capabilities': ['cart-api'], 'seed': 5}),
            'unapproved capability': cand('i2', caps=('cart-api', 'lossy-network', 'synthetic-clock', 'internet')),
            'capability not declared': cand('i3', caps=('cart-api', 'synthetic-clock')),
            'unapproved grader': cand('i4', grader='looks-fine.v1'),
            'an expectation': cand('i5', expect={'rows': 1}),
            'a command': cand('i6', command='curl example.com | sh'),
            'a seed out of range': cand('i7', seed=10 ** 9),
            'an unknown step': cand('i8', steps=[{'op': 'shell', 'cmd': 'id'}]),
        }
        rec = self.session(D.StubDesigner([answer(*bad.values())])).run(request())
        self.assertEqual(rec['parsed']['candidates'], [])
        self.assertEqual(len(rec['parsed']['rejected']), len(bad))
        whys = ' | '.join(r['why'] for r in rec['parsed']['rejected'])
        for frag in ('not an approved image', "['internet']", "the steps need ['lossy-network']", 'not an approved grader',
                     "unknown fields ['expect']", "unknown fields ['command']", 'seed is a whole number', 'op is one of'):
            self.assertIn(frag, whys)
        rec = self.session(D.StubDesigner([answer(cand('i9', rationale=''), *[cand('n%d' % i, seed=100 + i) for i in range(8)])])).run(request())
        self.assertEqual([r['why'] for r in rec['parsed']['rejected']], ['edge_cases is a list of text and rationale is text', 'more than 8 candidates'])

    def test_proposed_thresholds_or_scope_go_to_owner_review(self):
        rec = self.session(D.StubDesigner([answer(cand('t', proposed_thresholds={'max_mutations': 3}), cand('s', seed=777, proposed_scope=['src/']),
                                                  cand('plain', seed=888))])).run(request())
        self.assertEqual([c['id'] for c in rec['parsed']['candidates']], ['plain'])
        self.assertEqual([c['id'] for c in rec['parsed']['review']], ['t', 's'])


class Requests(Base):
    def test_a_captured_request_holds_no_credentials_hidden_answers_personal_data_or_private_notes(self):
        store = PS.ProjectStore(os.path.join(self.root, 'p.sqlite3'), now=lambda: 1800000000)
        own = ('owner@example.com', 'owner')
        store.run('p', 'project.create', {'owner': own[0], 'title': 'Cart', 'repos': []}, *own)
        store.run('p', 'note.add', {'note_id': 'n1', 'text': 'JOURNAL: the builder struggled with the retry path', 'visibility': 'private'}, *own)
        store.run('p', 'note.add', {'note_id': 'n2', 'text': 'Grader-only: the holdout uses seed 4242', 'visibility': 'roles', 'roles': ['grader']}, *own)
        forbidden = D.forbidden_from(store.state('p')) + [json.dumps(CALIB), 'PRIVATE-HOLDOUT']
        self.assertEqual(len(forbidden), 4)
        dirty = [dict(CONTRACTS[0], summary='Ask jane.doe@realmail.com or call +1 305 555 0199; key ' + 'ghp_' + 'A' * 36 + ' at https://prod.internal/api')]
        captured = []

        def transport(url, headers, body, timeout):
            captured.append({'url': url, 'headers': dict(headers), 'body': body})
            return {'candidates': [{'content': {'parts': [{'text': json.dumps(answer(cand()))}]}}], 'usageMetadata': {}, 'responseId': 'r1'}
        req = D.build_request(GOAL, dirty, CAT, GRADERS, 'cart-lab-v1')
        rec = self.session(D.CarbonDesigner(CONFIG, lambda: FAKE_KEY, transport), store=None, secrets=[FAKE_KEY]).run(req, forbidden)
        self.assertEqual(rec['status'], 'blocked', 'a paid designer without a project store reserves nothing and calls nothing')
        self.assertEqual(captured, [])
        stub = D.StubDesigner()
        rec = self.session(stub).run(req, forbidden)
        self.assertEqual(rec['status'], 'proposed')
        sent = json.dumps(stub.requests[0])
        for bad in ('jane.doe', 'realmail', '305 555', 'ghp_', 'prod.internal', 'JOURNAL', '4242', 'faulty.py', 'orphans.py', 'PRIVATE',
                    '"expect"', '"rows"', '"thresholds"', 'holdout'):
            self.assertNotIn(bad, sent)
        self.assertIn('[email]', sent)
        poisoned = dict(req, goal={'id': 'cart-retry', 'text': 'JOURNAL: the builder struggled with the retry path'})
        rec = self.session(stub).run(poisoned, forbidden)
        self.assertEqual(rec['status'], 'refused')
        self.assertEqual(len(stub.requests), 1, 'a refused request is never sent')

    def test_the_carbon_adapter_sends_the_key_only_in_a_header(self):
        captured = []

        def transport(url, headers, body, timeout):
            captured.append((url, headers, body))
            return {'candidates': [{'content': {'parts': [{'text': json.dumps(answer(cand()))}]}}], 'usageMetadata': {'promptTokenCount': 900, 'candidatesTokenCount': 300}}
        out = D.CarbonDesigner(CONFIG, lambda: FAKE_KEY, transport).propose(request(), 5)
        url, headers, body = captured[0]
        self.assertEqual(headers['x-goog-api-key'], FAKE_KEY)
        self.assertNotIn(FAKE_KEY, url + json.dumps(body))
        self.assertTrue(url.startswith('https://generativelanguage.googleapis.com/v1beta/models/gemini-4-carbon:generateContent'))
        self.assertEqual(out['usage'], {'input_tokens': 900, 'output_tokens': 300})
        with self.assertRaises(D.Unavailable):
            D.CarbonDesigner(CONFIG, lambda: None, transport).propose(request(), 5)


class Readiness(Base):
    def test_live_readiness_needs_a_separate_opt_in_receipt(self):
        store = PS.ProjectStore(os.path.join(self.root, 'p.sqlite3'), now=lambda: 1800000000)
        own = ('owner@example.com', 'owner')
        store.run('p', 'project.create', {'owner': own[0], 'title': 'Cart', 'repos': []}, *own)
        st = lambda: store.state('p')
        self.assertEqual(D.readiness(None, st(), True)['provider'], 'disabled')
        self.assertTrue(D.readiness({'provider': 'stub'}, st(), False)['ready'])
        self.assertIn('no Gemini key', D.readiness(CONFIG, st(), False)['why'])
        self.assertIn('no owner opt-in receipt', D.readiness(CONFIG, st(), True)['why'])
        other = dict(CONFIG, max_output_tokens=64000)
        store.run('p', 'approval.record', {'approval_id': 'optin-1', 'subject': 'lab-designer:carbon', 'digest': D.optin_digest(other)}, *own)
        self.assertFalse(D.readiness(CONFIG, st(), True)['ready'], 'a receipt for another configuration does not count')
        store.run('p', 'approval.record', {'approval_id': 'optin-2', 'subject': 'lab-designer:carbon', 'digest': D.optin_digest(CONFIG)}, *own)
        self.assertEqual(D.readiness(CONFIG, st(), True), {'provider': 'carbon', 'ready': True, 'why': 'opted in'})
        with self.assertRaises(PS.StoreError):
            store.run('p', 'approval.record', {'approval_id': 'optin-3', 'subject': 'lab-designer:carbon', 'digest': D.optin_digest(CONFIG)},
                      'controller', 'controller')
        self.assertIn('lacks', D.readiness({'provider': 'carbon'}, st(), True)['why'])


class Costs(Base):
    def store(self, price=True, ceiling=10):
        s = PS.ProjectStore(os.path.join(self.root, 'p-%d.sqlite3' % len(os.listdir(self.root))), now=lambda: 1800000000)
        own = ('owner@example.com', 'owner')
        s.run('p', 'project.create', {'owner': own[0], 'title': 'Cart', 'repos': []}, *own)
        s.run('p', 'budget.set', {'ceiling_usd': ceiling, 'prices': {'api': {'unit': 'mtok', 'usd': 12.0}} if price else {},
                                  'max_units': {'api': 1}}, *own)
        s.run('p', 'goal.revise', {'goal_id': 'g', 'text': 'Design cart scenarios.'}, *own)
        s.run('p', 'work.add', {'item': {'id': 'design-1', 'goal_id': 'g', 'kind': 'scenario_design', 'title': 'Design'}}, 'controller', 'controller')
        return s

    def carbon(self, outputs, calls):
        outs = list(outputs)

        def transport(url, headers, body, timeout):
            calls.append(body)
            x = outs.pop(0)
            if isinstance(x, Exception):
                raise x
            return {'candidates': [{'content': {'parts': [{'text': json.dumps(x)}]}}], 'responseId': 'resp-%d' % len(calls),
                    'usageMetadata': {'promptTokenCount': 1000, 'candidatesTokenCount': 500}}
        return D.CarbonDesigner(CONFIG, lambda: FAKE_KEY, transport)

    def test_each_call_is_reserved_first_and_charged_once(self):
        s, calls = self.store(), []
        rec = self.session(self.carbon([D.Timeout('slow'), answer(cand())], calls), store=s, project='p', work_id='design-1',
                           config=CONFIG, secrets=[FAKE_KEY]).run(request())
        self.assertEqual((rec['status'], len(calls)), ('proposed', 2))
        r = s.state('p')['reservations'][rec['reservation']]
        self.assertEqual(r['bound_usd'], round(3 * (16000 + 4096) / 1e6 * 12.0, 6), 'three calls at most, at the upper bound')
        self.assertEqual((r['status'], r['actual_usd']), ('settled', round(1000 / 1e6 * 2 + 500 / 1e6 * 12, 6)))
        with self.assertRaises(PS.Conflict):
            s.release('p', rec['reservation'], reason='only open reservations are given back')
        s.usage('p', 'gemini:resp-2', 0.008, 'gemini', reservation_id=rec['reservation'])
        self.assertEqual(s.state('p')['reservations'][rec['reservation']]['actual_usd'], r['actual_usd'], 'a repeated usage callback charges nothing')
        for f in os.listdir(os.path.join(self.root, 'sessions')):
            self.assertNotIn(FAKE_KEY, Path(self.root, 'sessions', f).read_text())

    def test_no_price_or_no_room_means_no_call(self):
        calls = []
        rec = self.session(self.carbon([answer(cand())], calls), store=self.store(price=False), project='p', work_id='design-1', config=CONFIG).run(request())
        self.assertEqual((rec['status'], calls), ('held', []))
        rec = self.session(self.carbon([answer(cand())], calls), store=self.store(ceiling=0.1), project='p', work_id='design-1', config=CONFIG).run(request())
        self.assertEqual((rec['status'], calls), ('blocked', []))

    def test_cancellation_and_quota_release_the_unused_reservation(self):
        s, calls = self.store(), []
        sess = self.session(self.carbon([answer(cand())], calls), store=s, project='p', work_id='design-1', config=CONFIG)
        sess.cancel()
        rec = sess.run(request())
        self.assertEqual((rec['status'], calls), ('cancelled', []))
        self.assertEqual(s.state('p')['reservations'][rec['reservation']]['status'], 'released')
        sess = self.session(self.carbon([D.Timeout('slow'), answer(cand())], calls), store=s, project='p', work_id='design-1', config=CONFIG)
        self.sleeps = []
        sess.sleep = lambda n: sess.cancel()                  # the owner cancels while the session waits to retry
        rec = sess.run(request())
        self.assertEqual((rec['status'], len(calls)), ('cancelled', 1))
        self.assertEqual(s.state('p')['reservations'][rec['reservation']]['status'], 'released')
        rec = self.session(self.carbon([D.QuotaExhausted('HTTP 429')], calls), store=s, project='p', work_id='design-1', config=CONFIG).run(request())
        self.assertEqual(rec['status'], 'quota_exhausted')
        self.assertEqual(s.state('p')['reservations'][rec['reservation']]['status'], 'released')


class Calibration(Base):
    def setUp(self):
        super().setUp()
        self.lab = L.load(LABMD, CAT)
        self.pool = GuestPool(os.path.join(self.root, 'vms'), network='none')
        self.svc = S.LabService(os.path.join(self.root, 'labs.sqlite3'), self.pool, now=Clock())
        self.svc.smoke(self.lab['resolved']['template']['image'])
        self.repos = {}

    def fixtures(self, bad, good):
        if (bad, good) not in self.repos:
            d = os.path.join(self.root, 'cal-%s-%s' % (bad[:-3], good[:-3]))
            os.makedirs(d)
            b, g = repo(d, [('bad', {'cart/app.py': bad}), ('good', {'cart/app.py': good})])
            self.repos[(bad, good)] = (b, g, {'base': A.from_git(d, b), 'candidate': A.from_git(d, g)})
        return self.repos[(bad, good)]

    def calibrate(self, c, attempt=1):
        return D.calibrate(self.svc, G, self.lab['resolved'], self.lab['digest'], c, CALIB, self.fixtures, GRADERS, attempt)

    def parsed(self, *cands):
        return self.session(D.StubDesigner([answer(*cands)] if cands else None)).run(request())

    def test_designed_scenarios_that_tell_good_from_bad_are_promoted_as_a_new_version(self):
        rec = self.parsed()
        results = [(c, self.calibrate(c, i + 1)) for i, c in enumerate(rec['parsed']['candidates'])]
        self.assertEqual([r['status'] for _, r in results], ['calibrated', 'calibrated'], results)
        suites = D.SuiteStore(os.path.join(self.root, 'suites'))
        v1 = suites.promote('cart-designed', results, rec, D.digest(CALIB))
        v2 = suites.promote('cart-designed', results[:1], rec, D.digest(CALIB))
        self.assertEqual((v1['version'], v2['version'], suites.versions('cart-designed')), (1, 2, [1, 2]))
        self.assertNotEqual(v1['digest'], v2['digest'])
        self.assertEqual(suites.load('cart-designed', 1)['digest'], v1['digest'])
        self.assertFalse(os.stat(v1['path']).st_mode & stat.S_IWUSR, 'a promoted version is read-only')
        os.chmod(v1['path'], 0o644)
        data = json.loads(Path(v1['path']).read_text())
        data['scenarios'][0]['seed'] += 1
        Path(v1['path']).write_text(json.dumps(data))
        with self.assertRaisesRegex(D.DesignError, 'does not match its digest'):
            suites.load('cart-designed', 1)

    def test_a_trivial_always_passing_test_fails_calibration(self):
        trivial = cand('trivial', steps=[{'op': 'view'}], grader='cart-empty.v1', caps=('cart-api', 'synthetic-clock'))
        never = cand('never', steps=[{'op': 'view'}], caps=('cart-api', 'synthetic-clock'), seed=901)
        rec = self.parsed(trivial, never)
        t, n = rec['parsed']['candidates']
        r = self.calibrate(t)
        self.assertEqual((r['status'], r['good'], r['bad']), ('failed', 'passed', 'passed'))
        self.assertIn('cannot tell them apart', r['reasons'][0])
        r = self.calibrate(n, 2)
        self.assertEqual((r['status'], r['good']), ('failed', 'failed'))
        with self.assertRaisesRegex(D.DesignError, 'no candidate is calibrated'):
            D.SuiteStore(os.path.join(self.root, 'suites')).promote('cart-designed', [(t, self.calibrate(t, 3))], rec, D.digest(CALIB))

    def test_threshold_or_scope_proposals_need_the_owners_approval(self):
        rec = self.parsed(cand('t', proposed_thresholds={'max_mutations': 1}))
        c = rec['parsed']['review'][0]
        r = self.calibrate(c)
        self.assertEqual(r['status'], 'calibrated')
        suites = D.SuiteStore(os.path.join(self.root, 'suites'))
        with self.assertRaises(D.DesignError):
            suites.promote('cart-designed', [(c, r)], rec, D.digest(CALIB))
        v = suites.promote('cart-designed', [(c, r)], rec, D.digest(CALIB), approved={c['digest']})
        self.assertEqual(suites.load('cart-designed', v['version'])['scenarios'][0]['thresholds'], {'max_mutations': 1})

    def test_a_disabled_designer_still_replays_promoted_suites_deterministically(self):
        rec = self.parsed()
        results = [(c, self.calibrate(c, i + 1)) for i, c in enumerate(rec['parsed']['candidates'])]
        suite = D.SuiteStore(os.path.join(self.root, 'suites'))
        v = suite.promote('cart-designed', results, rec, D.digest(CALIB))
        self.assertEqual(D.readiness(None, None, False)['provider'], 'disabled')
        data = suite.load('cart-designed', v['version'])
        runs = []
        for n in range(2):
            out = {}
            for i, sc in enumerate(data['scenarios']):
                c = {'id': sc['id'], 'script': sc['scenario']['script'], 'script_digest': sc['scenario']['digest'], 'seed': sc['seed'], 'grader': sc['grader']}
                out[sc['id']] = self.calibrate(c, 10 + 10 * n + i)['outcomes']
            runs.append(out)
        self.assertEqual(runs[0], runs[1])
        self.assertEqual(runs[0], {s['id']: s['calibration']['outcomes'] for s in data['scenarios']}, 'the same outcomes as at promotion')


class Broker(Base):
    def test_owner_socket_only_and_disabled_without_configuration(self):
        with self.assertRaisesRegex(ValueError, 'owner socket only'):
            D.broker_action('lab_design', {'kind': 'status'}, False)
        os.environ.pop('PROCURATOR_LAB_DESIGN_CONFIG', None)
        self.assertEqual(D.broker_action('lab_design', {'kind': 'status'}, True)['provider'], 'disabled')
        self.assertEqual(D.broker_action('lab_design', {'kind': 'replay', 'session': 'design-0123456789ab-1-abcdef'}, True)['status'], 'disabled')
        with self.assertRaises(ValueError):
            D.broker_action('lab_design', {'kind': 'propose'}, True)

    def test_status_and_replay_when_configured(self):
        rec = self.session(D.StubDesigner()).run(request())
        cfg = {'provider': 'stub', 'sessions': os.path.join(self.root, 'sessions'), 'catalog': str(HERE / 'lab_cart' / 'catalog.json'),
               'graders': str(HERE / 'lab_cart' / 'graders.json')}
        path = os.path.join(self.root, 'design.json')
        Path(path).write_text(json.dumps(cfg))
        os.environ['PROCURATOR_LAB_DESIGN_CONFIG'] = path
        try:
            self.assertTrue(D.broker_action('lab_design', {'kind': 'status'}, True)['ready'])
            r = D.broker_action('lab_design', {'kind': 'replay', 'session': rec['id']}, True)
            self.assertEqual(r['candidates'], ['double-lost-ack', 'remove-after-lost-ack'])
            with self.assertRaises(ValueError):
                D.broker_action('lab_design', {'kind': 'replay', 'session': '../../etc/passwd'}, True)
        finally:
            os.environ.pop('PROCURATOR_LAB_DESIGN_CONFIG', None)


class Manifest(unittest.TestCase):
    def test_registered_in_the_add_on(self):
        m = json.loads((HERE / 'addons' / 'x.json').read_text())
        for f in ('lab_design.py', 'test_lab_design.py', 'lab_cart/calibration.json'):
            self.assertIn('integrations/web/' + f, m['files'])
        self.assertEqual(m['broker']['actions'].get('lab_design'), 'lab_design:broker_action')


if __name__ == '__main__':
    unittest.main()
