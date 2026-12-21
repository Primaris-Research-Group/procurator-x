"""X-LAB packet 16: browser journeys against the disposable cart and controlled recovery experiments. The fictional cart's
fixed and faulty apps (lab_fixtures/cart), a pinned Chrome driven by Playwright where this machine has them (skipped, and
said so, where it does not), synthetic clocks and seeds. Nothing leaves loopback."""
import http.client
import json
import os
import shutil
import sys
import tempfile
import time
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE / 'lab_cart'))

import browser_journey as BJ
import web as W

DESKTOP, PHONE = {'width': 1280, 'height': 900}, {'width': 390, 'height': 844}
SP, EXE = BJ.playwright()


def pinned():
    """The installed Chrome's version, as the lab plan would pin it."""
    from playwright.sync_api import sync_playwright
    with sync_playwright() as p:
        b = p.chromium.launch(executable_path=EXE, args=['--no-sandbox', '--disable-background-networking'])
        try:
            return b.version
        finally:
            b.close()


class Base(unittest.TestCase):
    def setUp(self):
        self.td = tempfile.TemporaryDirectory()
        root = Path(self.td.name)
        self.src = {}
        for name in ('fixed', 'faulty'):
            d = root / ('src-' + name) / 'cart'
            d.mkdir(parents=True)
            shutil.copy(HERE / 'lab_fixtures' / 'cart' / (name + '.py'), d / 'app.py')
            self.src[name] = str(d.parent)
        self.allocs = BJ.Allocations(str(root / 'labs'))
        self.evidence = str(root / 'evidence')

    def tearDown(self):
        self.td.cleanup()


class Fixtures(Base):
    """The fixture rules and the server's faults, with a plain HTTP client that retries like the page does."""

    def web(self, faults, app='fixed', seed=7):
        a = self.allocs.allocate('srv-%d' % seed)
        scratch = os.path.join(a['scratch'], 'run')
        os.makedirs(scratch)
        w = W.CartWeb(a, self.src[app], scratch, 'srv', 1_800_000_000_000, seed, 'W-001', faults)
        w.start({'kind': 'case', 'scenario': 'x', 'seed': seed, 'script_digest': 'sha256:x', 'run': 'srv', 't': 1_800_000_000_000})
        return a, w

    def call(self, w, method, path, body=None, tries=4):
        for _ in range(tries):
            c = http.client.HTTPConnection('127.0.0.1', w.httpd.server_address[1], timeout=5)
            try:
                c.request(method, path, json.dumps(body) if body is not None else None, {'Content-Type': 'application/json'})
                r = c.getresponse()
                return r.status, json.loads(r.read() or b'{}')
            except (http.client.HTTPException, ConnectionError):
                continue
            finally:
                c.close()
        return None, None

    def test_faults_run_only_inside_an_active_fixture_allocation(self):
        a = self.allocs.allocate('rule-1')
        ok = os.path.join(a['scratch'], 'run')
        for alloc, scratch in ((dict(a, state='destroyed'), ok), (dict(a, fixture=False), ok), (a, self.td.name), (None, ok)):
            with self.assertRaises(W.FixtureError):
                W.CartWeb(alloc, self.src['fixed'], scratch, 'r', 0, 1, 'W-1', {'lose': [{'op': 'add', 'nth': 1}]})
        for bad in ({'drop_database': True}, {'lose': [{'op': 'add', 'nth': 0}]}, {'delay_ms': {'add': 99999}}, {'heavy_page': {'loads': 1}}):
            with self.assertRaises(W.FixtureError):
                W.check_faults(bad)

    def test_a_lost_confirmation_and_a_restart_cannot_repeat_a_committed_add(self):
        for app, rows in (('fixed', 1), ('faulty', 2)):
            a, w = self.web({'lose': [{'op': 'add', 'nth': 1}], 'restart_after_lost': True}, app)
            body = {'sku': 'W-001', 'qty': 1, 'request_id': 'req-1'}
            self.assertEqual(self.call(w, 'POST', '/api/items', body)[0], 201, 'the retry with the same request id is answered')
            self.assertEqual(self.call(w, 'GET', '/api/cart')[1]['lines'], [{'sku': 'W-001', 'qty': 1}])
            w.stop()
            ev = BJ.G.read_trace(w.trace_path)
            self.assertEqual([e['kind'] for e in ev if e['kind'] in ('lost', 'boot')], ['boot', 'lost', 'boot'], 'committed, lost, restarted')
            self.assertEqual(len(BJ.G.read_store(os.path.join(a['scratch'], 'run', 'store.sqlite3'))), rows)
            self.assertEqual(BJ.duplicate_effects(ev), [] if app == 'fixed' else ['req-1'])

    def test_duplicate_delivery_and_delays(self):
        for app, dups in (('fixed', []), ('faulty', ['req-2'])):
            a, w = self.web({'duplicate': [{'op': 'add', 'nth': 1}], 'delay_ms': {'add': 200}}, app)
            t = time.monotonic()
            self.call(w, 'POST', '/api/items', {'sku': 'W-001', 'qty': 1, 'request_id': 'req-2'})
            self.assertGreaterEqual(time.monotonic() - t, 0.2)
            w.stop()
            ev = BJ.G.read_trace(w.trace_path)
            self.assertEqual(BJ.duplicate_effects(ev), dups)
            self.assertEqual([e['fault'] for e in ev if e['kind'] == 'fault'], ['delay', 'duplicate'])
            commits = [e['t'] for e in ev if e['kind'] == 'commit']
            self.assertEqual([c - ev[0]['t'] for c in commits], [900, 1600], 'the synthetic clock moved by the delay (200) and one tick (700) per delivery')

    def test_sanitizing_pins_and_the_event_log(self):
        self.assertEqual(BJ.clean('token=abc123 ghp_' + 'A' * 30 + ' Bearer abcdefghijklmnop ok'), '[redacted] [redacted] [redacted] ok')
        for found, pin in (('158.0.8127.107', '158'), ('158.0.8127.107', '158.0.8127.107')):
            BJ.check_pin(found, pin)
        for found, pin in (('159.0.1.1', '158'), ('158.0.8127.107', '15'), ('158.1.0.0', 'latest')):
            with self.assertRaises(BJ.JourneyError):
                BJ.check_pin(found, pin)
        for pin in ('', None, 'latest'):
            with self.assertRaisesRegex(BJ.JourneyError, 'pins no browser version'):
                BJ.check_pin('158.0.8127.107', pin)
        ev = [{'kind': 'commit', 'method': 'POST', 'rid': 'r1', 'changes': 1}, {'kind': 'commit', 'method': 'POST', 'rid': 'r1', 'changes': 0},
              {'kind': 'commit', 'method': 'PUT', 'rid': 'r2', 'changes': 1}, {'kind': 'commit', 'method': 'PUT', 'rid': 'r2', 'changes': 1}]
        self.assertEqual(BJ.duplicate_effects(ev), [], 'a retried add that changed nothing, and an idempotent update, are not duplicates')
        ev.append({'kind': 'commit', 'method': 'POST', 'rid': 'r1', 'changes': 1})
        self.assertEqual(BJ.duplicate_effects(ev), ['r1'])

    def test_teardown_and_evidence_expiry(self):
        a, w = self.web({})
        receipt = self.allocs.teardown(a, w)
        self.assertTrue(receipt['server_stopped'] and receipt['gone'])
        self.assertIn('run/store.sqlite3', receipt['removed'])
        with self.assertRaises(W.FixtureError):
            W.CartWeb(a, self.src['fixed'], os.path.join(a['scratch'], 'run'), 'r', 0, 1, 'W-1', {})
        os.makedirs(os.path.join(self.evidence, 'old'))
        os.makedirs(os.path.join(self.evidence, 'new'))
        for run, exp in (('old', 100.0), ('new', time.time() + 86400)):
            Path(self.evidence, run, 'manifest.json').write_text(json.dumps({'expires': exp}))
        self.assertEqual(BJ.sweep_evidence(self.evidence), ['old'])
        self.assertEqual(sorted(os.listdir(self.evidence)), ['new'])


@unittest.skipUnless(SP, 'no Playwright or Chrome on this machine: the browser journeys run in the lab image')
class Journeys(Base):
    @classmethod
    def setUpClass(cls):
        cls.pin = pinned()

    def run_j(self, jid, viewport, run_id, app='fixed', seed=17, **kw):
        return BJ.run_journey(self.allocs, jid, seed, viewport, self.src[app], self.evidence, self.pin, run_id, **kw)

    def test_add_update_remove_ends_empty_with_no_duplicate_effects_at_two_viewports(self):
        a = self.run_j('cart.lifecycle.browser.v1', DESKTOP, 'life-1')
        b = self.run_j('cart.lifecycle.browser.v1', PHONE, 'life-2')
        for m in (a, b):
            self.assertEqual((m['status'], m['duplicate_effects']), ('passed', []))
            st = json.loads(Path(self.evidence, m['run'], 'state.json').read_text())
            self.assertEqual(st['rows'], [], 'the store is empty, read outside the app')
            tr = json.loads(Path(self.evidence, m['run'], 'teardown.json').read_text())
            self.assertTrue(tr['gone'] and tr['server_stopped'] and tr['browser_closed'])
            self.assertFalse(os.path.exists(os.path.join(self.allocs.root, m['allocation'])))
        self.assertNotEqual(a['allocation'], b['allocation'])
        self.assertEqual(a['outcome_digest'], b['outcome_digest'], 'a fresh allocation at a second viewport gives the same outcome')
        self.assertEqual(BJ.verify([a, b], self.evidence), {'verdict': 'VERIFIED', 'reasons': []})
        ops = [(e['method'], e['path']) for e in map(json.loads, Path(self.evidence, 'life-1', 'browser.jsonl').read_text().splitlines()) if e['event'] == 'request' and e['path'].startswith('/api')]
        self.assertEqual(ops, [('GET', '/api/cart'), ('POST', '/api/items'), ('GET', '/api/cart'), ('PUT', '/api/items'), ('GET', '/api/cart'),
                               ('DELETE', '/api/items'), ('GET', '/api/cart')])
        raw = Path(self.evidence, 'life-1', 'browser.jsonl').read_text()
        for leak in ('cookie', 'Cookie', 'user-agent', 'request_id', '"sku"'):
            self.assertNotIn(leak, raw, 'the browser trace keeps no headers or bodies')

    def test_a_lost_confirmation_and_a_restart_cannot_repeat_a_committed_mutation(self):
        good = self.run_j('cart.lost-ack.browser.v1', DESKTOP, 'ack-1')
        self.assertEqual((good['status'], good['duplicate_effects']), ('passed', []))
        tr = BJ.G.read_trace(str(Path(self.evidence, 'ack-1', 'trace.jsonl')))
        self.assertEqual([e['kind'] for e in tr if e['kind'] in ('lost', 'boot')], ['boot', 'lost', 'boot'])
        bad = self.run_j('cart.lost-ack.browser.v1', DESKTOP, 'ack-2', app='faulty')
        self.assertEqual(bad['status'], 'failed')
        self.assertEqual(len(bad['duplicate_effects']), 1, 'the faulty app repeated the committed add, and the event log shows it')
        self.assertEqual(BJ.verify([good, bad], self.evidence)['verdict'], 'BLOCKED', 'one viewport only')
        bad2 = self.run_j('cart.lost-ack.browser.v1', PHONE, 'ack-3', app='faulty')
        v = BJ.verify([bad, bad2], self.evidence)
        self.assertEqual(v['verdict'], 'NEEDS_CHANGES')
        self.assertIn('ack-2: the persisted state failed its grader.', v['reasons'])
        self.assertTrue(any(r.startswith('ack-3: request ids took effect twice') for r in v['reasons']))
        dbl = self.run_j('cart.double-submit.browser.v1', PHONE, 'dbl-1')
        self.assertEqual((dbl['status'], dbl['duplicate_effects']), ('passed', []))
        dbl_bad = self.run_j('cart.double-submit.browser.v1', PHONE, 'dbl-2', app='faulty')
        self.assertEqual(dbl_bad['status'], 'failed')
        slow = self.run_j('cart.slow.browser.v1', DESKTOP, 'slow-1')
        self.assertEqual(slow['status'], 'passed')

    def test_a_stuck_renderer_is_detected_within_the_deadline_and_recovered(self):
        runs = [self.run_j('cart.heavy-page.browser.v1', vp, 'heavy-%d' % i, stuck_after_ms=1000, deadline_ms=2500) for i, vp in enumerate((DESKTOP, PHONE))]
        for m in runs:
            self.assertTrue(m['stuck'] and m['recovered'])
            res = json.loads(Path(self.evidence, m['run'], 'resources.json').read_text())
            self.assertLessEqual(res['detected_ms'], res['deadline_ms'], 'detected within the configured deadline')
            self.assertTrue(all(s['renderers'] for s in res['samples']), 'renderer CPU and memory were sampled')
            self.assertGreater(res['ended_renderer']['cpu_s'], 0.5, 'the busy renderer was the one ended')
            rec = json.loads(Path(self.evidence, m['run'], 'recovery.json').read_text())
            self.assertTrue(rec['recovered'] and rec['took_ms'] <= rec['deadline_ms'] + 1000)
            self.assertEqual(m['status'], 'passed', 'and the journey went on to its end')
            ev = [json.loads(l) for l in Path(self.evidence, m['run'], 'browser.jsonl').read_text().splitlines()]
            start = next(e['ms'] for e in ev if e['event'] == 'step' and e['do'] == 'open')
            back = next(e['ms'] for e in ev if e['event'] == 'recovered')
            self.assertLess(back - start, 1000 + 2500 + 1500, 'the stuck renderer was ended, not waited out (it was busy for 20 s)')
        self.assertEqual(BJ.verify(runs, self.evidence)['verdict'], 'VERIFIED')
        os.remove(Path(self.evidence, runs[1]['run'], 'resources.json'))
        v = BJ.verify(runs, self.evidence)
        self.assertEqual(v['verdict'], 'BLOCKED')
        self.assertIn('heavy-1: the resources artifact is missing.', v['reasons'])

    def test_a_page_that_stays_stuck_is_a_failed_recovery_and_is_torn_down(self):
        heavy = {'heavy_page': {'loads': 2, 'busy_ms': 20000}}
        with self.assertRaisesRegex(BJ.JourneyError, 'did not come back within 2500 ms'):
            self.run_j('cart.heavy-page.browser.v1', DESKTOP, 'stuck-1', faults=heavy, deadline_ms=2500)
        self.assertEqual(os.listdir(self.allocs.root), [], 'the allocation was torn down after the failed run')
        late = {'heavy_page': {'loads': 2, 'busy_ms': 20000, 'when': 'after_render', 'after_ms': 150}}
        with self.assertRaisesRegex(BJ.JourneyError, 'did not come back'):
            self.run_j('cart.heavy-page.browser.v1', DESKTOP, 'stuck-2', faults=late, deadline_ms=2500)   # it shows the cart, then hangs
        rec = json.loads(Path(self.evidence, 'stuck-2', 'recovery.json').read_text())
        self.assertFalse(rec['recovered'], 'the failed recovery is recorded')
        self.assertTrue(json.loads(Path(self.evidence, 'stuck-2', 'resources.json').read_text())['samples'])
        self.assertEqual(json.loads(Path(self.evidence, 'stuck-2', 'manifest.json').read_text())['status'], 'error')
        self.assertTrue(json.loads(Path(self.evidence, 'stuck-2', 'teardown.json').read_text())['gone'])

    def test_missing_changed_or_expired_artifacts_block_verification(self):
        a = self.run_j('cart.lifecycle.browser.v1', DESKTOP, 'art-1')
        b = self.run_j('cart.lifecycle.browser.v1', PHONE, 'art-2')
        self.assertEqual(BJ.verify([a, b], self.evidence)['verdict'], 'VERIFIED')
        self.assertEqual(BJ.verify([a, b], self.evidence, now=lambda: time.time() + 8 * 86400)['verdict'], 'BLOCKED', 'past the retention')
        Path(self.evidence, 'art-2', 'state.json').write_text('{"grade": "edited"}')
        self.assertIn('art-2: the state artifact changed since it was recorded.', BJ.verify([a, b], self.evidence)['reasons'])
        os.remove(Path(self.evidence, 'art-1', 'screenshot.png'))
        v = BJ.verify([a, b], self.evidence)
        self.assertEqual(v['verdict'], 'BLOCKED')
        self.assertIn('art-1: the screenshot artifact is missing.', v['reasons'])

    def test_an_unpinned_browser_runs_nothing(self):
        made = []
        real = self.allocs.allocate
        self.allocs.allocate = lambda run_id: made.append(run_id) or real(run_id)
        with self.assertRaisesRegex(BJ.JourneyError, 'the plan pins 1.0'):
            BJ.run_journey(self.allocs, 'cart.lifecycle.browser.v1', 17, DESKTOP, self.src['fixed'], self.evidence, '1.0', 'pin-1')
        self.assertEqual(made, [], 'nothing was allocated or started')


class Wiring(unittest.TestCase):
    def test_registered_in_the_add_on(self):
        files = json.loads((HERE / 'addons' / 'x.json').read_text())['files']
        for f in ('browser_journey.py', 'test_browser_journey.py', 'lab_cart/web.py'):
            self.assertIn('integrations/web/' + f, files)


if __name__ == '__main__':
    unittest.main()
