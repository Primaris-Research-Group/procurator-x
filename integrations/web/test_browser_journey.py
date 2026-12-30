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


class Cleanup(Base):
    """Packet B1: the cleanup receipt is part of what verify() consumes, and it is written whatever happened before it. The browser is
    played (a driver object that records what was asked of it); the cart, its server, the store, the grader and the files are real."""

    PIN = '158'

    def setUp(self):
        super().setUp()
        from contextlib import nullcontext
        from unittest.mock import MagicMock, patch
        self.patch = patch
        self.driver = MagicMock()
        self.browser = self.driver.chromium.launch.return_value
        self.browser.version = self.PIN
        self.browser.new_browser_cdp_session.return_value.send.return_value = {'processInfo': [{'type': 'browser', 'id': os.getpid()}]}
        page = self.browser.new_context.return_value.new_page.return_value
        page.screenshot.side_effect = lambda path, **kw: Path(path).write_bytes(b'played-image')
        dog = MagicMock()
        dog.return_value.fired = False
        self.ports = []
        for target, name, new in ((BJ, 'playwright', lambda: ((lambda: nullcontext(self.driver)), 'played')), (BJ, 'Watchdog', dog),
                                  (BJ, '_settle', lambda *a: None), (BJ, '_step', self.step)):
            pt = patch.object(target, name, new)
            pt.start()
            self.addCleanup(pt.stop)

    def step(self, page, url, step, sku, deadline):
        """What the page would send for a step, over loopback."""
        port = int(url.rsplit(':', 1)[1].strip('/'))
        self.ports.append(port)

        def request(method, path, body=None):
            c = http.client.HTTPConnection('127.0.0.1', port, timeout=5)
            try:
                c.request(method, path, json.dumps(body) if body else None, {'Content-Type': 'application/json'})
                r = c.getresponse()
                r.read()
                self.assertLess(r.status, 300)
            finally:
                c.close()
        methods = {'add': 'POST', 'set_qty': 'PUT', 'remove': 'DELETE'}
        if step['do'] in methods:
            body = {'sku': sku, 'request_id': 'req-' + step['do'].replace('_', '-')}
            if step['do'] != 'remove':
                body['qty'] = step.get('qty', 1)
            request(methods[step['do']], '/api/items', body)
        if step['do'] != 'expect':
            request('GET', '/api/cart')

    def run_j(self, viewport, run_id, **kw):
        return BJ.run_journey(self.allocs, 'cart.lifecycle.browser.v1', 17, viewport, self.src['fixed'], self.evidence, self.PIN, run_id, **kw)

    def pair(self):
        return self.run_j(DESKTOP, 'desk-1'), self.run_j(PHONE, 'phone-1')

    def receipt(self, run):
        return json.loads(Path(self.evidence, run, 'teardown.json').read_text())

    def rewrite(self, m, record):
        """Put another receipt in a run's place and list it truthfully (digest, size): only what it says can decide."""
        f = Path(self.evidence, m['run'], 'teardown.json')
        f.write_text(json.dumps(record))
        return dict(m, artifacts=dict(m['artifacts'], teardown=dict(m['artifacts']['teardown'], sha256=BJ.sha(str(f)), bytes=f.stat().st_size)))

    def verdict(self, a, b):
        v = BJ.verify([a, b], self.evidence)
        return v['verdict'], ' '.join(v['reasons'])

    def listening(self, port):
        c = http.client.HTTPConnection('127.0.0.1', port, timeout=1)
        try:
            c.request('GET', '/api/cart')
            c.getresponse().read()
            return True
        except OSError:
            return False
        finally:
            c.close()

    def allocations(self):
        return sorted(x for x in os.listdir(self.allocs.root) if x.startswith('alloc-'))

    # 1. the happy path
    def test_a_passing_result_needs_its_own_cleanup_receipt(self):
        a, b = self.pair()
        self.assertEqual(self.verdict(a, b)[0], 'VERIFIED')
        r = self.receipt('phone-1')
        self.assertEqual((r['run'], r['allocation'], r['browser_closed'], r['server_stopped'], r['gone'], r['errors']), ('phone-1', b['allocation'], True, True, True, []))
        self.assertIn('run/store.sqlite3', r['removed'], 'the per-run storage is named as removed')
        self.assertEqual(self.allocations(), [])
        self.assertFalse(self.listening(self.ports[-1]), 'the server no longer answers')
        self.browser.close.assert_called()
        t = b['artifacts']['teardown']
        self.assertEqual((t['file'], t['sha256'], t['bytes']), ('teardown.json', BJ.sha(os.path.join(self.evidence, 'phone-1', 'teardown.json')),
                                                                 os.path.getsize(os.path.join(self.evidence, 'phone-1', 'teardown.json'))))
        unlisted = dict(b, artifacts={k: v for k, v in b['artifacts'].items() if k != 'teardown'})
        self.assertEqual(self.verdict(a, unlisted), ('BLOCKED', 'phone-1: the cleanup receipt is missing.'))
        self.assertEqual(BJ.verify([a, b], self.evidence, required=())['verdict'], 'VERIFIED')
        self.assertEqual(BJ.verify([a, unlisted], self.evidence, required=())['verdict'], 'BLOCKED', 'whatever else is required, the receipt is')

    # 2. a receipt that is not this run's, whole and unchanged
    def test_a_missing_cut_edited_or_swapped_receipt_is_refused(self):
        a, b = self.pair()
        f = Path(self.evidence, 'phone-1', 'teardown.json')
        whole = f.read_bytes()
        f.unlink()
        self.assertEqual(self.verdict(a, b), ('BLOCKED', 'phone-1: the cleanup receipt is missing.'))
        f.write_bytes(whole[:len(whole) // 2])
        self.assertEqual(self.verdict(a, b), ('BLOCKED', 'phone-1: the cleanup receipt changed since it was recorded.'))
        cut = dict(b, artifacts=dict(b['artifacts'], teardown=dict(b['artifacts']['teardown'], sha256=BJ.sha(str(f)), bytes=f.stat().st_size)))
        self.assertEqual(self.verdict(a, cut), ('BLOCKED', 'phone-1: the cleanup receipt cannot be read.'), 'cut short, and listed as it is')
        f.write_bytes(whole.replace(b'"gone": true', b'"gone":  true'))
        self.assertEqual(self.verdict(a, b)[0], 'BLOCKED', 'edited')
        f.write_bytes(whole + b' ')
        same_digest = dict(b, artifacts=dict(b['artifacts'], teardown=dict(b['artifacts']['teardown'], sha256=BJ.sha(str(f)))))
        self.assertEqual(self.verdict(a, same_digest), ('BLOCKED', 'phone-1: the cleanup receipt changed since it was recorded.'), 'the size is checked too')
        f.write_bytes(whole)
        self.assertEqual(self.verdict(a, b)[0], 'VERIFIED')
        f.write_bytes(Path(self.evidence, 'desk-1', 'teardown.json').read_bytes())          # the other run's receipt in its place
        swapped = dict(b, artifacts=dict(b['artifacts'], teardown=dict(b['artifacts']['teardown'], sha256=BJ.sha(str(f)), bytes=f.stat().st_size)))
        v = self.verdict(a, swapped)
        self.assertEqual(v[0], 'BLOCKED'); self.assertIn('is for run desk-1 on %s, not for this run on %s' % (a['allocation'], b['allocation']), v[1])
        f.write_bytes(whole)
        for name in ('../desk-1/teardown.json', os.path.join(self.evidence, 'desk-1', 'teardown.json'), 'state.json'):     # pointed elsewhere
            g = Path(self.evidence, 'desk-1', 'teardown.json') if 'desk-1' in name else Path(self.evidence, 'phone-1', name)
            away = dict(b, artifacts=dict(b['artifacts'], teardown=dict(b['artifacts']['teardown'], file=name, sha256=BJ.sha(str(g)), bytes=g.stat().st_size)))
            self.assertEqual(self.verdict(a, away)[0], 'BLOCKED', name)
        f.unlink(); os.symlink(os.path.join(self.evidence, 'desk-1', 'teardown.json'), f)   # a link to a real receipt
        g = Path(self.evidence, 'desk-1', 'teardown.json')
        linked = dict(b, artifacts=dict(b['artifacts'], teardown=dict(b['artifacts']['teardown'], sha256=BJ.sha(str(g)), bytes=g.stat().st_size)))
        self.assertEqual(self.verdict(a, linked), ('BLOCKED', "phone-1: the cleanup receipt is not in the run's own folder."))

    def test_the_receipt_names_this_run_and_this_allocation(self):
        a, b = self.pair()
        r = self.receipt('phone-1')
        for change in ({'run': 'desk-1'}, {'allocation': a['allocation']}, {'run': None}, {'allocation': None}):
            v = self.verdict(a, self.rewrite(b, dict(r, **change)))
            self.assertEqual(v[0], 'BLOCKED', change); self.assertIn('not for this run on', v[1])
        self.assertEqual(self.verdict(a, self.rewrite(b, r))[0], 'VERIFIED', 'the control: the same record, written again')
        other = dict(self.rewrite(b, r), allocation='alloc-elsewhere-000000')
        self.assertEqual(self.verdict(a, other)[0], 'BLOCKED', 'a manifest that claims another allocation than its receipt')

    # 3. three answers, each a plain yes
    def test_anything_but_yes_to_each_cleanup_step_blocks(self):
        a, b = self.pair()
        r = self.receipt('phone-1')
        said = {'browser_closed': 'the browser closed', 'server_stopped': 'the server stopped', 'gone': 'the scratch directory is gone'}
        for key, words in said.items():
            for value in (False, None, 'unknown', 'true', 1, '__missing__'):
                rec = {k: v for k, v in r.items() if k != key} if value == '__missing__' else dict(r, **{key: value})
                v = self.verdict(a, self.rewrite(b, rec))
                self.assertEqual(v, ('BLOCKED', 'phone-1: cleanup not confirmed (%s) for allocation %s.' % (words, b['allocation'])), (key, value))

    def test_a_scratch_directory_that_could_not_be_removed_stays_visible(self):
        a = self.run_j(DESKTOP, 'desk-1')
        with self.patch.object(BJ.shutil, 'rmtree', return_value=None):
            b = self.run_j(PHONE, 'phone-2')
        r = self.receipt('phone-2')
        self.assertEqual((r['gone'], r['server_stopped'], r['browser_closed']), (False, True, True))
        self.assertEqual(self.allocations(), [b['allocation']])
        left = self.allocs.leftovers()
        self.assertEqual([(x['id'], x['run'], x['state']) for x in left], [(b['allocation'], 'phone-2', 'teardown_failed')])
        v = self.verdict(a, b)
        self.assertEqual(v, ('BLOCKED', 'phone-2: cleanup not confirmed (the scratch directory is gone) for allocation %s.' % b['allocation']))
        again = BJ.reconcile(self.allocs, self.evidence)                # recovery removes it; the run's own record still says what happened
        self.assertEqual(again, [{'run': 'phone-2', 'allocation': b['allocation'], 'gone': True, 'manifest': 'kept'}])
        self.assertEqual((self.allocations(), self.verdict(a, b)[0], self.receipt('phone-2')['gone']), ([], 'BLOCKED', False))
        self.assertEqual(BJ.reconcile(self.allocs, self.evidence), [], 'a second cleanup finds nothing and breaks nothing')

    # 4. something raises: every cleanup step is still tried, and the first failure is the one reported
    def failing(self, run, target, name, error, **more):
        with self.patch.object(target, name, side_effect=error, **more):
            with self.assertRaises(type(error)) as caught:
                self.run_j(PHONE, run)
        return caught.exception

    def after_failure(self, run, steps=(True, True, True)):
        r = self.receipt(run)
        self.assertEqual((r['browser_closed'], r['server_stopped'], r['gone']), steps, r)
        self.assertEqual(r['run'], run)
        m = json.loads(Path(self.evidence, run, 'manifest.json').read_text())
        self.assertEqual((m['status'], m['allocation'], sorted(m['artifacts'])), ('error', r['allocation'], ['teardown']))
        self.assertEqual(self.allocations(), [], 'no scratch directory is left')
        if self.ports:
            self.assertFalse(self.listening(self.ports[-1]))
        self.browser.close.assert_called()
        return m

    def test_a_driver_that_raises(self):
        e = self.failing('phone-3', BJ, '_step', RuntimeError('the page went away'))
        self.assertIsInstance(e.__cause__ or e, Exception)
        m = self.after_failure('phone-3')
        good = self.run_j(DESKTOP, 'desk-1')
        v = self.verdict(good, m)
        self.assertEqual(v[0], 'BLOCKED'); self.assertIn('phone-3: no grade could be made.', v[1])

    def test_a_grader_that_raises(self):
        e = self.failing('phone-3', BJ.G, 'grade', RuntimeError('grading interrupted'))
        self.assertEqual(str(e), 'grading interrupted', 'the first failure is the one that is raised')
        m = self.after_failure('phone-3')
        self.assertTrue(Path(self.evidence, 'phone-3', 'browser.jsonl').is_file(), 'what the run saw is kept')
        self.assertEqual(self.verdict(self.run_j(DESKTOP, 'desk-1'), m)[0], 'BLOCKED')

    def test_collecting_the_evidence_raises(self):
        e = self.failing('phone-3', BJ.shutil, 'copy', OSError('disk full'))
        self.assertEqual(str(e), 'disk full')
        self.after_failure('phone-3')
        e = self.failing('phone-4', BJ.G, 'read_store', KeyboardInterrupt())      # also what is not an ordinary error
        self.after_failure('phone-4')

    def test_cleanup_steps_that_fail_too_are_each_recorded_and_hide_nothing(self):
        import web as real_web
        self.browser.close.side_effect = RuntimeError('the browser is stuck')
        with self.patch.object(real_web.CartWeb, 'stop', side_effect=RuntimeError('the server is stuck')):
            e = self.failing('phone-3', BJ.G, 'grade', RuntimeError('grading interrupted'))
        self.assertEqual(str(e), 'grading interrupted')
        r = self.receipt('phone-3')
        self.assertEqual((r['browser_closed'], r['server_stopped'], r['gone']), (False, False, True), 'the scratch was removed all the same')
        m = json.loads(Path(self.evidence, 'phone-3', 'manifest.json').read_text())
        self.browser.close.side_effect = None
        v = self.verdict(self.run_j(DESKTOP, 'desk-1'), m)
        self.assertIn('cleanup not confirmed (the browser closed, the server stopped)', v[1])

    def test_a_receipt_that_cannot_be_written_never_replaces_the_first_failure(self):
        real = BJ._write
        def no_receipt(d, name, text):
            if name == 'teardown.json':
                raise OSError('read-only evidence folder')
            return real(d, name, text)
        with self.patch.object(BJ, '_write', no_receipt):
            e = self.failing('phone-3', BJ.G, 'grade', RuntimeError('grading interrupted'))
        self.assertEqual(str(e), 'grading interrupted')
        self.assertFalse(Path(self.evidence, 'phone-3', 'manifest.json').exists(), 'no manifest without a receipt')
        self.assertEqual(self.allocations(), [], 'the scratch was removed')

    def test_a_second_cleanup_is_safe(self):
        a = self.allocs.allocate('twice-1')
        Path(a['scratch'], 'run').mkdir(); Path(a['scratch'], 'run', 'store.sqlite3').write_text('x')
        first, second = self.allocs.teardown(a), self.allocs.teardown(a)
        self.assertEqual((first['gone'], first['removed'], second['gone'], second['removed'], second['errors']), (True, ['allocation.json', 'run/store.sqlite3'], True, [], []))

    # 5. a writer that is interrupted
    def test_a_run_is_never_shown_as_complete_before_its_cleanup_is_on_record(self):
        order, real = [], BJ._write
        def spy(d, name, text):
            order.append(name)
            return real(d, name, text)
        with self.patch.object(BJ, '_write', spy):
            self.run_j(DESKTOP, 'desk-1')
        self.assertEqual(order[-2:], ['teardown.json', 'manifest.json'], 'the manifest is the last thing written, after the receipt')
        def cut(d, name, text):
            if name == 'manifest.json':
                raise KeyboardInterrupt()                         # the process is lost while it writes the manifest
            return real(d, name, text)
        with self.patch.object(BJ, '_write', cut):
            with self.assertRaises(KeyboardInterrupt):
                self.run_j(PHONE, 'phone-5')
        d = Path(self.evidence, 'phone-5')
        self.assertFalse((d / 'manifest.json').exists())
        self.assertTrue(self.receipt('phone-5')['gone'])
        with self.patch.object(BJ.os, 'replace', side_effect=OSError('power lost')):
            with self.assertRaises(OSError):
                real(str(d), 'manifest.json', '{"status": "passed"}')
        self.assertEqual([x for x in os.listdir(d) if 'manifest' in x], [], 'a write that did not finish leaves nothing: no half file, no temporary one')

    def test_recovery_closes_a_lost_run_as_interrupted_never_as_a_pass(self):
        good = self.run_j(DESKTOP, 'desk-1')
        with self.patch.object(BJ, '_receipt', side_effect=SystemExit('the process was killed before the cleanup')):
            with self.assertRaises(SystemExit):
                self.run_j(PHONE, 'phone-6')
        d = Path(self.evidence, 'phone-6')
        self.assertTrue((d / 'state.json').is_file() and not (d / 'manifest.json').exists() and not (d / 'teardown.json').exists())
        self.assertEqual(len(self.allocations()), 1)
        out = BJ.reconcile(self.allocs, self.evidence)
        self.assertEqual([(x['run'], x['gone'], x['manifest']) for x in out], [('phone-6', True, 'interrupted')])
        self.assertEqual(self.allocations(), [])
        m = json.loads((d / 'manifest.json').read_text())
        r = self.receipt('phone-6')
        self.assertEqual((m['status'], r['interrupted'], r['gone'], r['browser_closed'], r['server_stopped']), ('interrupted', True, True, False, False))
        v = self.verdict(good, m)
        self.assertEqual(v[0], 'BLOCKED')
        self.assertIn('phone-6: no grade could be made.', v[1]); self.assertIn('cleanup not confirmed (the browser closed, the server stopped)', v[1])
        self.assertEqual(BJ.reconcile(self.allocs, self.evidence), [])
        claimed = dict(good, run='phone-6', allocation=m['allocation'], viewport=PHONE, artifacts=dict(good['artifacts'], teardown=m['artifacts']['teardown']))
        self.assertEqual(self.verdict(good, claimed)[0], 'BLOCKED', 'a manifest made up for the lost run still meets its receipt')


class Wiring(unittest.TestCase):
    def test_registered_in_the_add_on(self):
        files = json.loads((HERE / 'addons' / 'x.json').read_text())['files']
        for f in ('browser_journey.py', 'test_browser_journey.py', 'lab_cart/web.py'):
            self.assertIn('integrations/web/' + f, files)


if __name__ == '__main__':
    unittest.main()
