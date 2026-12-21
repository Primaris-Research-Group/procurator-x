#!/usr/bin/env python3
"""X-LAB packet 16: browser journeys against the disposable cart, and controlled recovery experiments. Standard library, plus
Playwright where a browser is to be driven (the lab image has it; elsewhere the browser part is skipped).

A journey is a fixed list of steps a person takes in the fictional cart's page (lab_cart/web.py), run in one allocated
fixture: a pinned browser (the version must match the plan's pin, or nothing runs), at one viewport, with the fixture's
faults and a seed. What it leaves:

  trace        the lab's own record of every request, commit, lost answer, restart and injected fault (server.py)
  browser      a sanitized browser trace: step timings, request method/path/status/failure, console text; never headers,
               cookies, bodies or query strings, and anything shaped like a secret is masked
  state        the grade of what the store persisted, read outside the app (lab_grade), and the event-log check: no request
               id may take effect twice
  screenshot   the page at the end
  resources    (when the watchdog fired) renderer CPU and memory samples
  recovery     (when the watchdog fired) what was done and whether the page came back

Each artifact is listed in the run's manifest with its digest and an expiry (the plan's retention). The allocation is then
torn down: the server stopped, the browser closed, the scratch directory (store, profile, trace copies) removed, with a
receipt. verify() needs two runs of the same journey on fresh allocations at two viewports, every required artifact present,
unexpired and matching its digest, every grade passed, no duplicate effects, and the same outcome; a missing artifact blocks.

The watchdog: the page sends a heartbeat every 100 ms. A step during which no heartbeat arrives for `stuck_after_ms` is a
stuck renderer; the watchdog (a thread that never touches the browser driver) samples the renderer processes, ends the
busiest one, and the step's driver call fails; the journey then opens a new page, which must show the cart and keep beating
(ALIVE_BEATS heartbeats) within the deadline, or the recovery has failed.
"""
import hashlib
import json
import os
import re
import shutil
import signal
import sys
import threading
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, 'lab_cart'))

import lab_grade as G  # noqa: E402
from web import CartWeb, FixtureError  # noqa: E402

SECRET = re.compile(r'(gh[pousr]_[A-Za-z0-9]{20,}|sk-[A-Za-z0-9_-]{16,}|(?i:bearer)\s+\S{12,}|(?i:password|token|secret|api[_-]?key)\s*[:=]\s*\S+)')
REQUIRED = ('trace', 'browser', 'state', 'screenshot')
ALIVE_BEATS = 3                      # heartbeats (100 ms apart) a recovered page must send within the deadline
# The pinned browser runs with its own background traffic off: the lab's network is the fixture's loopback only.
BROWSER_ARGS = ['--no-sandbox', '--disable-background-networking', '--disable-sync', '--no-first-run', '--disable-component-update',
                '--disable-default-apps', '--disable-domain-reliability', '--disable-client-side-phishing-detection', '--no-pings',
                '--disable-features=Translate,OptimizationHints,MediaRouter,AutofillServerCommunication,SigninInterceptBubble']
STUCK_EXTRA = ('resources', 'recovery')
JOURNEYS = {
    'cart.lifecycle.browser.v1': {'version': '1.0.0', 'grader': 'cart-empty.v1', 'faults': {},
                                  'steps': [{'do': 'open'}, {'do': 'add'}, {'do': 'set_qty', 'qty': 2}, {'do': 'remove'}, {'do': 'expect', 'lines': []}]},
    'cart.lost-ack.browser.v1': {'version': '1.0.0', 'grader': 'persisted-once.v1', 'faults': {'lose': [{'op': 'add', 'nth': 1}], 'restart_after_lost': True},
                                 'steps': [{'do': 'open'}, {'do': 'add'}, {'do': 'expect', 'lines': [1]}]},
    'cart.double-submit.browser.v1': {'version': '1.0.0', 'grader': 'persisted-once.v1', 'faults': {'duplicate': [{'op': 'add', 'nth': 1}]},
                                      'steps': [{'do': 'open'}, {'do': 'add', 'clicks': 2}, {'do': 'expect', 'lines': [1]}]},
    'cart.slow.browser.v1': {'version': '1.0.0', 'grader': 'persisted-once.v1', 'faults': {'delay_ms': {'add': 400, 'view': 150}},
                             'steps': [{'do': 'open'}, {'do': 'add'}, {'do': 'expect', 'lines': [1]}]},
    'cart.heavy-page.browser.v1': {'version': '1.0.0', 'grader': 'persisted-once.v1', 'faults': {'heavy_page': {'loads': 1, 'busy_ms': 20000}},
                                   'steps': [{'do': 'open'}, {'do': 'add'}, {'do': 'expect', 'lines': [1]}]},
}


class JourneyError(RuntimeError):
    pass


def canon(v):
    return json.dumps(v, sort_keys=True, separators=(',', ':'))


def sha(path):
    h = hashlib.sha256()
    with open(path, 'rb') as f:
        for b in iter(lambda: f.read(1 << 16), b''):
            h.update(b)
    return h.hexdigest()


def journey_digest(jid):
    return 'sha256:' + hashlib.sha256(canon(JOURNEYS[jid]).encode()).hexdigest()


def check_pin(found, pin):
    """The browser must be the plan's pinned build: the full version, or its leading parts (158, 158.0.8127)."""
    if not pin or not re.fullmatch(r'\d+(\.\d+){0,3}', str(pin)):
        raise JourneyError('The plan pins no browser version, so nothing runs.')
    if found != pin and not str(found).startswith(str(pin) + '.'):
        raise JourneyError('The browser is %s; the plan pins %s. Nothing ran.' % (found, pin))


def clean(text):
    return SECRET.sub('[redacted]', str(text))[:500]


def duplicate_effects(events):
    """Request ids that took effect more than once: an add committed with a row inserted twice for one id."""
    hits = {}
    for e in events or []:
        if e.get('kind') == 'commit' and e.get('method') == 'POST' and int(e.get('changes') or 0) > 0:
            hits[e.get('rid')] = hits.get(e.get('rid'), 0) + 1
    return sorted(r for r, n in hits.items() if n > 1)


# ------------------------------------------------------------------------------------------------------- allocations
class Allocations:
    """The fixture allocations this controller hands out: each has a scratch directory under `root`, an expiry, and a
    teardown that leaves a receipt. Faults run only inside an active one (web.CartWeb checks)."""

    def __init__(self, root, now=time.time, minutes=10):
        self.root, self.now, self.minutes = os.path.realpath(root), now, minutes
        os.makedirs(self.root, exist_ok=True)

    def allocate(self, run_id):
        if not re.fullmatch(r'[A-Za-z0-9-]{4,40}', run_id):
            raise JourneyError('A run id is 4-40 letters, digits or dashes.')
        aid = 'alloc-%s-%s' % (run_id, hashlib.sha256(('%s%f' % (run_id, self.now())).encode()).hexdigest()[:6])
        scratch = os.path.join(self.root, aid)
        os.makedirs(scratch)
        a = {'id': aid, 'fixture': True, 'state': 'active', 'scratch': scratch, 'created': self.now(), 'expires': self.now() + self.minutes * 60}
        with open(os.path.join(scratch, 'allocation.json'), 'w') as f:
            json.dump(a, f)
        return a

    def teardown(self, a, web=None, browser_closed=True):
        """Stop what ran, remove the scratch directory, and say so. Evidence was copied out before this."""
        stopped = web.stop() if web else True
        removed = []
        for dirpath, dirs, files in os.walk(a['scratch']):
            removed += [os.path.relpath(os.path.join(dirpath, f), a['scratch']) for f in files]
        shutil.rmtree(a['scratch'], ignore_errors=True)
        a['state'] = 'destroyed'
        return {'allocation': a['id'], 'server_stopped': stopped, 'browser_closed': bool(browser_closed),
                'removed': sorted(removed), 'gone': not os.path.exists(a['scratch']), 'at': self.now()}


# ------------------------------------------------------------------------------------------------------- the watchdog
def _proc(pid):
    try:
        with open('/proc/%d/stat' % pid) as f:
            st = f.read()
        fields = st[st.rindex(')') + 2:].split()
        with open('/proc/%d/cmdline' % pid, 'rb') as f:
            cmd = f.read().replace(b'\0', b' ').decode(errors='replace')
        return {'pid': pid, 'ppid': int(fields[1]), 'cpu_s': (int(fields[11]) + int(fields[12])) / os.sysconf('SC_CLK_TCK'),
                'rss_mb': round(int(fields[21]) * os.sysconf('SC_PAGE_SIZE') / 1e6, 1), 'cmd': cmd}
    except (OSError, ValueError, IndexError):
        return None


def renderers(browser_pid):
    """The renderer processes under one browser process (from /proc; never through the browser's own driver)."""
    procs = [p for p in (_proc(int(d)) for d in os.listdir('/proc') if d.isdigit()) if p]
    kids, frontier = set(), {browser_pid}
    while frontier:
        nxt = {p['pid'] for p in procs if p['ppid'] in frontier} - kids
        kids |= nxt
        frontier = nxt
    return [dict((k, p[k]) for k in ('pid', 'cpu_s', 'rss_mb')) for p in procs if p['pid'] in kids and '--type=renderer' in p['cmd']]


class Watchdog(threading.Thread):
    def __init__(self, web, browser_pid, stuck_after_ms, started):
        super().__init__(daemon=True)
        self.web, self.pid, self.stuck_after, self.started = web, browser_pid, stuck_after_ms / 1000.0, started
        self.fired, self.samples, self.killed, self.detected_ms, self.stop_flag = False, [], None, None, threading.Event()

    def run(self):
        while not self.stop_flag.wait(0.05):
            last = max(self.started, self.web.last_hb or 0)
            if time.monotonic() - last > self.stuck_after:
                self.detected_ms = int((time.monotonic() - self.started) * 1000)
                for _ in range(3):
                    self.samples.append({'at_ms': int((time.monotonic() - self.started) * 1000), 'renderers': renderers(self.pid)})
                    time.sleep(0.1)
                busy = sorted(self.samples[-1]['renderers'], key=lambda r: r['cpu_s'])
                if busy:
                    self.killed = busy[-1]
                    try:
                        os.kill(busy[-1]['pid'], signal.SIGKILL)
                    except OSError:
                        pass
                self.fired = True
                return

    def stop(self):
        self.stop_flag.set()
        self.join(5)


# ------------------------------------------------------------------------------------------------------- one journey
def playwright():
    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        return None, None
    exe = shutil.which('google-chrome') or shutil.which('chromium') or shutil.which('chromium-browser')
    return (sync_playwright, exe) if exe else (None, None)


def run_journey(allocs, jid, seed, viewport, source_dir, evidence_root, pin, run_id, clock_origin_ms=1_800_000_000_000,
                stuck_after_ms=1000, deadline_ms=2500, retention_days=7, faults=None):
    """One journey in a fresh allocation. Returns the manifest (also written beside the evidence)."""
    j = JOURNEYS[jid]
    sp, exe = playwright()
    if not sp:
        raise JourneyError('No Playwright or Chrome here: browser journeys run in the lab image.')
    import random
    sku = 'W-%03d' % random.Random(seed).randrange(1000)
    head = {'kind': 'case', 'scenario': jid, 'version': j['version'], 'seed': seed, 'script_digest': journey_digest(jid),
            'variant': False, 'run': run_id, 't': clock_origin_ms}
    btrace, out = [], os.path.join(evidence_root, run_id)
    t0 = time.monotonic()
    note = lambda **kv: btrace.append(dict(kv, ms=int((time.monotonic() - t0) * 1000)))
    stuck, recovery, browser_version, closed, a, web, stopped, ok = None, None, None, False, None, None, True, False
    try:
        with sp() as p:
            b = p.chromium.launch(executable_path=exe, args=BROWSER_ARGS)
            try:
                browser_version = b.version
                check_pin(browser_version, pin)                  # before anything is allocated or started
                a = allocs.allocate(run_id)
                scratch = os.path.join(a['scratch'], 'run')
                os.makedirs(scratch)
                web = CartWeb(a, source_dir, scratch, run_id, clock_origin_ms, seed, sku, faults=j['faults'] if faults is None else faults)
                url = web.start(head)
                os.makedirs(out, exist_ok=True)
                bpid = next(x['id'] for x in b.new_browser_cdp_session().send('SystemInfo.getProcessInfo')['processInfo'] if x['type'] == 'browser')
                ctx = b.new_context(viewport=viewport)
                page = ctx.new_page()

                def watch(pg):
                    rel = lambda u: u.split('?')[0].replace(url[:-1], '')
                    pg.on('request', lambda r: r.url.endswith('/hb') or note(event='request', method=r.method, path=rel(r.url)))
                    pg.on('response', lambda r: r.url.endswith('/hb') or note(event='response', path=rel(r.url), status=r.status))
                    pg.on('requestfailed', lambda r: note(event='failed', path=rel(r.url), why=clean(r.failure)))
                    pg.on('console', lambda m: note(event='console', text=clean(m.text)))
                    pg.on('crash', lambda: note(event='crash'))
                watch(page)
                for i, step in enumerate(j['steps'] + [{'do': 'settle'}]):     # every journey ends on a page that keeps beating
                    note(event='step', n=i, do=step['do'])
                    wd = Watchdog(web, bpid, stuck_after_ms, time.monotonic())
                    wd.start()
                    try:
                        if step['do'] == 'settle':
                            _settle(web, wd, stuck_after_ms)
                        else:
                            _step(page, url, step, sku, deadline_ms)
                    except Exception as e:                       # the step failed: was it a stuck renderer?
                        wd.stop()
                        if not wd.fired:
                            note(event='step_failed', n=i, why=clean(type(e).__name__))
                            raise JourneyError('Step %d (%s) failed: %s' % (i, step['do'], clean(e)))
                    wd.stop()
                    if wd.fired:
                        stuck = {'step': i, 'detected_ms': wd.detected_ms, 'deadline_ms': deadline_ms, 'stuck_after_ms': stuck_after_ms,
                                 'samples': wd.samples, 'ended_renderer': wd.killed}
                        note(event='stuck', n=i, detected_ms=wd.detected_ms)
                        t = time.monotonic()
                        try:
                            page.close()
                        except Exception:
                            pass
                        page = ctx.new_page()
                        watch(page)
                        web.last_hb = None
                        alive = False
                        try:
                            end = time.monotonic() + deadline_ms / 1000.0
                            page.goto(url, timeout=deadline_ms)
                            page.wait_for_function('document.body.dataset.ready', timeout=deadline_ms)
                            beats = web.hb_count                      # alive means it keeps beating, not that it drew once
                            while time.monotonic() < end and web.hb_count - beats < ALIVE_BEATS:
                                time.sleep(0.05)
                            alive = web.hb_count - beats >= ALIVE_BEATS
                        except Exception as e:
                            note(event='recovery_failed', why=clean(type(e).__name__))
                        recovery = {'action': 'ended the stuck renderer and opened a new page', 'recovered': alive,
                                    'took_ms': int((time.monotonic() - t) * 1000), 'deadline_ms': deadline_ms}
                        note(event='recovered' if alive else 'not_recovered')
                        if not alive:
                            raise JourneyError('The page did not come back within %d ms.' % deadline_ms)
                page.screenshot(path=os.path.join(out, 'screenshot.png'), full_page=True)
                ctx.close()
            finally:
                b.close()
                closed = True
        ok = True
    finally:
        if web:
            stopped = web.stop()
        if a and not ok:                                 # a failed run keeps what it saw, and still tears its allocation down
            os.makedirs(out, exist_ok=True)
            _write(out, 'browser.jsonl', ''.join(json.dumps(e, sort_keys=True) + '\n' for e in btrace))
            if web and os.path.isfile(web.trace_path):
                shutil.copy(web.trace_path, os.path.join(out, 'trace.jsonl'))
            if stuck:
                _write(out, 'resources.json', json.dumps(stuck, sort_keys=True, indent=1))
                _write(out, 'recovery.json', json.dumps(recovery, sort_keys=True, indent=1))
            _write(out, 'teardown.json', json.dumps(allocs.teardown(a, None, browser_closed=closed), sort_keys=True, indent=1))
            _write(out, 'manifest.json', json.dumps({'journey': jid, 'run': run_id, 'allocation': a['id'], 'status': 'error', 'stuck': bool(stuck),
                                                     'recovered': (recovery or {}).get('recovered'), 'artifacts': {}, 'expires': allocs.now() + retention_days * 86400},
                                                    sort_keys=True, indent=1))
    # grade outside the app: the store and the lab's trace, after the server stopped
    graders = G.load_graders()
    spec = graders[j['grader']]
    case = {'grader': {'id': j['grader'], 'digest': G.spec_digest(spec)}, 'scenario': {'digest': journey_digest(jid)}, 'seed': seed}
    if j['grader'] == 'persisted-once.v1':
        case['thresholds'] = {'max_mutations': 1}
    events = G.read_trace(os.path.join(scratch, 'trace.jsonl'))
    g = G.grade(case, spec, {'store': os.path.join(scratch, 'store.sqlite3'), 'trace': os.path.join(scratch, 'trace.jsonl')})
    dups = duplicate_effects(events)
    state = {'grade': G.sanitize(g), 'outcome_digest': g['outcome_digest'], 'duplicate_effects': dups, 'rows': G.read_store(os.path.join(scratch, 'store.sqlite3'))}
    shutil.copy(os.path.join(scratch, 'trace.jsonl'), os.path.join(out, 'trace.jsonl'))
    _write(out, 'browser.jsonl', ''.join(json.dumps(e, sort_keys=True) + '\n' for e in btrace))
    _write(out, 'state.json', json.dumps(state, sort_keys=True, indent=1))
    if stuck:
        _write(out, 'resources.json', json.dumps(stuck, sort_keys=True, indent=1))
        _write(out, 'recovery.json', json.dumps(recovery, sort_keys=True, indent=1))
    receipt = allocs.teardown(a, None, browser_closed=closed)
    receipt['server_stopped'] = stopped
    _write(out, 'teardown.json', json.dumps(receipt, sort_keys=True, indent=1))
    expires = allocs.now() + retention_days * 86400
    arts = {k: {'file': f, 'sha256': sha(os.path.join(out, f)), 'bytes': os.path.getsize(os.path.join(out, f)), 'expires': expires}
            for k, f in (('trace', 'trace.jsonl'), ('browser', 'browser.jsonl'), ('state', 'state.json'), ('screenshot', 'screenshot.png'),
                         ('resources', 'resources.json'), ('recovery', 'recovery.json'), ('teardown', 'teardown.json'))
            if os.path.isfile(os.path.join(out, f))}
    manifest = {'journey': jid, 'journey_digest': journey_digest(jid), 'seed': seed, 'viewport': viewport, 'allocation': a['id'], 'run': run_id,
                'browser': browser_version, 'pin': pin, 'status': g['status'], 'outcome_digest': g['outcome_digest'], 'duplicate_effects': dups,
                'stuck': bool(stuck), 'recovered': (recovery or {}).get('recovered'), 'artifacts': arts, 'expires': expires}
    _write(out, 'manifest.json', json.dumps(manifest, sort_keys=True, indent=1))
    return manifest


def _write(d, name, text):
    with open(os.path.join(d, name), 'w') as f:
        f.write(text)


def _settle(web, wd, stuck_after_ms):
    beats, end = web.hb_count, time.monotonic() + (stuck_after_ms + 1500) / 1000.0
    while time.monotonic() < end:
        if web.hb_count - beats >= ALIVE_BEATS:
            return
        if wd.fired:
            raise JourneyError('stuck after the last step')
        time.sleep(0.05)
    raise JourneyError('the page stopped beating after the last step')


def _step(page, url, step, sku, deadline_ms):
    do = step['do']
    if do == 'open':
        page.goto(url, timeout=60000)
        page.wait_for_function('document.body.dataset.ready', timeout=60000)
    elif do == 'add':
        before = page.evaluate('window.__renders')
        if step.get('clicks', 1) > 1:
            page.dblclick('#add-btn')
        else:
            page.click('#add-btn')
        page.wait_for_function('window.__renders > %d && !document.getElementById("add-btn").disabled' % before, timeout=15000)
    elif do == 'set_qty':
        before = page.evaluate('window.__renders')
        page.fill('li[data-sku="%s"] input.qty' % sku, str(step['qty']))
        page.click('li[data-sku="%s"] button.set' % sku)
        page.wait_for_function('window.__renders > %d' % before, timeout=15000)
    elif do == 'remove':
        before = page.evaluate('window.__renders')
        page.click('li[data-sku="%s"] button.rm' % sku)
        page.wait_for_function('window.__renders > %d' % before, timeout=15000)
    elif do == 'expect':
        want = [str(q) for q in step['lines']]
        page.wait_for_function('JSON.stringify([...document.querySelectorAll("#lines li")].map(l=>l.dataset.qty))===%s' % json.dumps(json.dumps(want)), timeout=15000)


# ------------------------------------------------------------------------------------------------------- verification
def verify(manifests, evidence_root, now=time.time, required=REQUIRED):
    """VERIFIED only when the journey ran on at least two fresh allocations at two viewports, every required artifact is
    there, unexpired and unchanged, every grade passed with no duplicate effect, and the runs agree on the outcome."""
    reasons, blocked = [], False
    if len({m['allocation'] for m in manifests}) < 2 or len({canon(m['viewport']) for m in manifests}) < 2:
        reasons.append('Needs runs on two fresh allocations at two viewports.')
        blocked = True
    if len({m['journey_digest'] for m in manifests}) > 1:
        reasons.append('The runs are of different journey definitions.')
        blocked = True
    for m in manifests:
        need = list(required) + (list(STUCK_EXTRA) if m.get('stuck') else [])
        for k in need:
            a = m['artifacts'].get(k)
            path = os.path.join(evidence_root, m['run'], a['file']) if a else None
            if not a or not os.path.isfile(path):
                reasons.append('%s: the %s artifact is missing.' % (m['run'], k))
                blocked = True
            elif sha(path) != a['sha256']:
                reasons.append('%s: the %s artifact changed since it was recorded.' % (m['run'], k))
                blocked = True
            elif a['expires'] <= now():
                reasons.append('%s: the %s artifact expired.' % (m['run'], k))
                blocked = True
        if m['status'] == 'blocked':
            reasons.append('%s: no grade could be made.' % m['run'])
            blocked = True
        elif m['status'] != 'passed':
            reasons.append('%s: the persisted state failed its grader.' % m['run'])
        if m['duplicate_effects']:
            reasons.append('%s: request ids took effect twice: %s.' % (m['run'], ', '.join(m['duplicate_effects'][:3])))
        if m.get('stuck') and not m.get('recovered'):
            reasons.append('%s: the page did not recover.' % m['run'])
    if len({m['outcome_digest'] for m in manifests}) > 1 and not blocked:
        reasons.append('The runs disagree on the outcome.')
    verdict = 'BLOCKED' if blocked else 'NEEDS_CHANGES' if reasons else 'VERIFIED'
    return {'verdict': verdict, 'reasons': reasons}


def sweep_evidence(evidence_root, now=time.time):
    """Removes runs whose evidence has expired; returns their ids."""
    gone = []
    for run in sorted(os.listdir(evidence_root)) if os.path.isdir(evidence_root) else []:
        p = os.path.join(evidence_root, run, 'manifest.json')
        try:
            with open(p) as f:
                m = json.load(f)
        except (OSError, ValueError):
            continue
        if m.get('expires', float('inf')) <= now():
            shutil.rmtree(os.path.join(evidence_root, run), ignore_errors=True)
            gone.append(run)
    return gone
