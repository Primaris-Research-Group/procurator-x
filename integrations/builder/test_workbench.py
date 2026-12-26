"""Builder 1.8.7 (master 1.3.0): what the first long run on the owner's own code showed (Dec 26 2026).
A normal stop of the builder pauses a master run (E22); the workbench can have a browser of its own; a plan says what it needs
and a check that cannot run is asked about at the start; the scope can grow by the owner's approval.
Run: python3 -m unittest -q test_workbench (from integrations/builder)."""
import hashlib, json, os, signal, subprocess, sys, time, unittest

import test_builder                      # by module, so that its test classes are not collected a second time from here
from test_references import only_own

WORKER, load_worker = test_builder.WORKER, test_builder.load_worker

# The suite's fake Claude Code, wrapped. FAKE_SLOW=<planner|cycle N>: that session says it is there, leaves half a change and
# waits to be stopped. FAKE_SAY=<file>: a JSON list; session n of the cycles takes entry n: {'write': {path: text}, 'say': text}.
WRAP = r'''#!/usr/bin/env python3
import json, os, sys, time
a = sys.argv[1:]
here = os.path.dirname(os.path.abspath(__file__))
prompt = a[a.index('-p') + 1] if '-p' in a and a.index('-p') + 1 < len(a) else ''
log = os.environ['FAKE_LOG']
cycle, planner = 'THIS CYCLE\'S OBJECTIVE' in prompt, prompt.startswith('You are the planner')
def count(name):
    p = os.path.join(os.path.dirname(log), 'wrap-' + name)
    n = int(open(p).read()) + 1 if os.path.exists(p) else 1
    open(p, 'w').write(str(n)); return n
if prompt:
    open(log + '.prompts', 'a').write(json.dumps({'kind': 'cycle' if cycle else 'planner' if planner else 'other', 'prompt': prompt,
        'env': {k: os.environ.get(k) for k in ('PROCURATOR_TEST_CHROME', 'PROCURATOR_PLAYWRIGHT_PATH', 'CHROME_BIN')}}) + '\n')
slow = os.environ.get('FAKE_SLOW', '')
n = count('cycle') if cycle else count('planner') if planner else 0
if slow == ('cycle %d' % n if cycle else 'planner' if planner and n == 1 else '-'):
    os.makedirs('src', exist_ok=True); open('src/half.txt', 'w').write('half done\n')
    open(log + '.slow', 'w').write(str(os.getpid()))
    time.sleep(120)
say = os.environ.get('FAKE_SAY')
if say and cycle:
    script = json.load(open(say))
    e = script[min(n, len(script)) - 1]
    for path, text in (e.get('write') or {}).items():
        os.makedirs(os.path.dirname(path) or '.', exist_ok=True); open(path, 'w').write(text)
    open(log, 'a').write(json.dumps(['master-cycle', n, prompt.split("THIS CYCLE'S OBJECTIVE (")[1][:2]]) + '\n')
    print(json.dumps({'type': 'result', 'subtype': 'success', 'is_error': False, 'result': e['say'], 'total_cost_usd': 0.1})); sys.exit(0)
os.execv(sys.executable, [sys.executable, os.path.join(here, 'claude-master-real')] + a)
'''


@only_own
class Fixture(test_builder.MasterRunTests):
    def setUp(self):
        super().setUp()
        os.rename(self.t('bin', 'claude-master'), self.t('bin', 'claude-master-real'))
        with open(self.t('bin', 'claude-master'), 'w') as f:
            f.write(WRAP)
        os.chmod(self.t('bin', 'claude-master'), 0o755)
        self.env['PROCURATOR_BROWSER_FILE'] = self.t('browser.json')   # not there: this box has no browser, whatever this machine has

    def browser(self, version='151.0.7922.34', ok=True):
        """What the installer leaves when --browser on worked: a Chrome that says its version, playwright-core, browser.json."""
        chrome, pw = self.t('chrome'), self.t('playwright-core')
        with open(chrome + '.new', 'w') as f:
            f.write('#!/bin/sh\necho "Google Chrome %s "\n' % version)
        os.chmod(chrome + '.new', 0o755); os.replace(chrome + '.new', chrome)
        os.makedirs(pw, exist_ok=True)
        json.dump({'name': 'playwright-core', 'version': '1.64.1'}, open(os.path.join(pw, 'package.json'), 'w'))
        json.dump({'ok': ok, 'chrome': chrome, 'playwright': pw}, open(self.t('browser.new'), 'w')); os.replace(self.t('browser.new'), self.t('browser.json'))
        return chrome, pw

    def here(self):
        """worker.py as a module that looks at this test's browser.json."""
        W = load_worker()
        W.BROWSER_FILE = self.t('browser.json')
        return W

    def progress(self, i, name=None):
        out = [json.loads(l) for l in open(self.t('state', 'procurator-build', 'progress', i + '.jsonl'))]
        return [e for e in out if name is None or e.get('name') == name]

    def master_plan(self, **changes):
        m = json.loads(json.dumps(test_builder.ONE_GOAL))
        m['rigor'].update({'passes': 1, 'adversarial': False})
        m.update(changes)
        return {k: v for k, v in m.items() if v is not None}

    def start(self, **env):
        p = subprocess.Popen([sys.executable, WORKER, 'once'], env=dict(self.env, FAKE_MODE='ok', **env), stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        self.addCleanup(lambda: (p.poll() is None and p.kill(), p.communicate()))
        return p

    def until(self, ok, p=None, seconds=90):
        end = time.time() + seconds
        while time.time() < end:
            try:
                v = ok()
                if v:
                    return v
            except (OSError, ValueError, KeyError):
                pass
            if p is not None and p.poll() is not None:
                break
            time.sleep(0.1)
        self.fail('it did not happen in time: %s' % ((p.stderr.read()[-1500:] if p is not None and p.poll() is not None else '')))

    def slow_pid(self):
        return int(open(self.t('calls.log.slow')).read())

    def journal(self, i):
        return self.branch_file(i, '.procurator/master/journal.md')

    def prompts(self, kind):
        return [e for e in map(json.loads, open(self.t('calls.log.prompts'))) if e['kind'] == kind]


@only_own
class StoppedBuilder(Fixture):
    """E22: an update or a reboot of the workbench stops the service normally (SIGTERM). Until 1.8.6 that cancelled an open
    master run, for good, on the server too."""

    def stop(self, p, session=None):
        """As systemd does it: every process of the service gets the signal, the session a moment before the builder."""
        if session:
            os.kill(session, signal.SIGTERM)
        p.send_signal(signal.SIGTERM)
        p.wait(60)

    def test_a_stop_in_the_middle_of_a_cycle_pauses_the_run_and_the_next_start_goes_on(self):
        i = self.queue_master(master=self.master_plan())
        p = self.start(FAKE_SLOW='cycle 2')
        self.until(self.slow_pid, p)
        self.stop(p, self.slow_pid())
        r = self.report(i)
        self.assertEqual(r['status'], 'running', r)
        self.assertIn('Paused: the builder on this box is being stopped', r['message'])
        self.assertIn('continues by itself', r['message'])
        self.assertTrue(os.path.exists(self.t('builder', 'current.json')), 'the next start finds the run')
        out = self.worker('once', timeout=170)
        r = self.report(i)
        self.assertEqual(r['status'], 'done', (r, out.stderr[-1500:]))
        j = self.journal(i)
        self.assertIn('Cycle 1 (o1): kept', j)
        self.assertIn('Paused: the builder was stopped (an update or a restart).', j)
        self.assertIn('Resumed after a builder restart (cycle 1).', j)
        self.assertIn('Cycle 2 (o1): kept, objective done', j)
        self.assertNotIn('discarded', j, 'the session that was cut short is not a failed try')
        self.assertEqual(self.branch_file(i, 'src/half.txt'), '', 'and nothing of it is kept')
        self.assertFalse(os.path.exists(self.t('builder', 'current.json')))

    def test_a_stop_while_the_owner_reads_the_drafted_checks_keeps_the_draft_and_its_code(self):
        """Before 1.3.0 a restart here (even an abrupt one) ended the run with "unknown phase: setup"."""
        i = self.queue_master(master=self.master_plan(checks=None, objectives=None))
        p = self.start()
        q = self.until(lambda: self.report(i).get('question') if self.report(i)['status'] == 'waiting_owner' else None, p)
        code = q.split('/masterapprove %s ' % i)[1].split()[0]
        self.stop(p)
        self.assertEqual(self.report(i)['status'], 'running')
        p = self.start()
        again = self.until(lambda: self.report(i).get('question') if self.report(i)['status'] == 'waiting_owner' else None, p)
        self.assertEqual(again, q, 'the same question with the same code: the owner is not asked twice')
        self.note(i, 'CONTROL: approve-checks ' + code, 1)
        p.wait(150)
        self.assertEqual(self.report(i)['status'], 'done', self.report(i))
        self.assertEqual(len([c for c in self.calls() if c[0] == 'master-planner']), 1, 'drafted once')

    def test_a_stop_while_the_planner_works_starts_the_plan_again(self):
        i = self.queue_master(master=self.master_plan(checks=None, objectives=None))
        p = self.start(FAKE_SLOW='planner')
        self.until(self.slow_pid, p)
        self.stop(p, self.slow_pid())
        self.assertEqual(self.report(i)['status'], 'running')
        p = self.start()
        q = self.until(lambda: self.report(i).get('question') if self.report(i)['status'] == 'waiting_owner' else None, p)
        self.assertIn('drafted 1 goal check(s)', q)

    def test_the_owners_stop_is_final_also_when_the_builder_is_stopped_at_the_same_moment(self):
        i = self.queue_master(master=self.master_plan())
        p = self.start(FAKE_SLOW='cycle 2')
        self.until(self.slow_pid, p)
        open(self.t('state', 'procurator-build', 'cancel', i), 'w').close()
        self.stop(p)
        self.assertEqual(self.report(i)['status'], 'cancelled', self.report(i))
        self.assertFalse(os.path.exists(self.t('builder', 'current.json')))

    def test_a_note_that_had_arrived_is_kept_and_an_ordinary_build_is_still_stopped(self):
        W = load_worker()
        sys.path.insert(0, test_builder.HERE)
        import master as M
        job = W.Job({'id': 'f' * 16, 'plan': {'kind': 'master', 'master': test_builder.ONE_GOAL}}, W.load_config())
        self.assertTrue(job.is_master())
        run = M.MasterRun(job, W)
        run.dir = self.t('run'); os.makedirs(run.dir)
        run.st = {'cycle': 3, 'win_start': 5, 'win_used': 10.0, 'agent_s': 10.0, 'objectives': [{'id': 'o1', 'status': 'parked', 'title': 'x', 'question': 'q'}], 'journal': [], 'notes': []}
        run.save()
        run.st.update({'cycle': 4, 'win_used': 70.0, 'agent_s': 70.0})          # a cycle that will not be finished
        run.inbox = ['ANSWER o1 Spanish, please']
        run.keep_for_later()
        disk = json.load(open(os.path.join(run.dir, 'state.json')))
        self.assertEqual((disk['cycle'], disk['win_used'], disk['objectives'][0]['status'], disk['objectives'][0]['answer']), (3, 70.0, 'open', 'Spanish, please'))
        self.assertFalse(W.Job({'id': 'e' * 16, 'plan': {'repo': 'example-user/demo'}}, W.load_config()).is_master())


def master():
    sys.path.insert(0, test_builder.HERE)
    import master as M
    return M


@only_own
class OwnBrowser(Fixture):
    """The browser the installer put on the box: what counts as one, and who is told."""

    def test_only_a_proven_browser_that_is_still_there_counts(self):
        W = self.here()
        self.assertIsNone(W.browser_info(), 'no file')
        chrome, pw = self.browser()
        b = W.browser_info()
        self.assertEqual((b['chrome'], b['playwright'], W.browser_line(b)), (chrome, pw, 'Chrome 151.0.7922.34 · Playwright 1.64.1'))
        self.browser(version='152.0.1.1')
        self.assertEqual(W.browser_info()['chrome_version'], '152.0.1.1', 'an update of Chrome is seen without a restart')
        self.browser(ok=False)
        self.assertIsNone(W.browser_info(), 'its proof failed')
        self.browser()
        for bad in ('', '[]', '{"ok": true}', '{"ok": true, "chrome": "chrome", "playwright": "%s"}' % pw, '{"ok": "true", "chrome": "%s", "playwright": "%s"}' % (chrome, pw)):
            open(self.t('browser.json'), 'w').write(bad)
            self.assertIsNone(W.browser_info(), bad)
        self.browser(); os.remove(chrome)
        self.assertIsNone(W.browser_info(), 'Chrome is gone')

    def test_checks_tests_and_the_agent_find_it_and_the_repos_own_settings_win(self):
        W = self.here()
        cfg = dict(W.load_config(), scrub_env=True)
        self.assertNotIn('PROCURATOR_TEST_CHROME', W.test_env_for(cfg, {'id': 'a' * 16, 'test_env': {}}, self.t('job')) or {})
        chrome, pw = self.browser()
        env = W.test_env_for(cfg, {'id': 'a' * 16, 'test_env': {}}, self.t('job'))
        self.assertEqual({k: env[k] for k in W.BROWSER_NAMES}, {'PROCURATOR_TEST_CHROME': chrome, 'PROCURATOR_PLAYWRIGHT_PATH': pw, 'CHROME_BIN': chrome,
                                                                'PUPPETEER_EXECUTABLE_PATH': chrome, 'PLAYWRIGHT_SKIP_BROWSER_DOWNLOAD': '1'})
        own = {'CHROME_BIN': '/opt/theirs/chrome'}
        self.assertEqual(W.test_env_for(cfg, {'id': 'a' * 16, 'test_env': own}, self.t('job'))['CHROME_BIN'], '/opt/theirs/chrome')
        self.assertEqual(W.agent_env(cfg)['PROCURATOR_TEST_CHROME'], chrome)
        old = {'PATH': '/usr/bin', 'CHROME_BIN': '/opt/theirs/chrome'}          # an environment made before the browser came
        self.assertEqual(W.refresh_browser(old, own)['PROCURATOR_TEST_CHROME'], chrome); self.assertEqual(old['CHROME_BIN'], '/opt/theirs/chrome')
        os.remove(self.t('browser.json'))
        self.assertNotIn('PROCURATOR_TEST_CHROME', W.refresh_browser(old, own)); self.assertEqual(old['CHROME_BIN'], '/opt/theirs/chrome')

    def test_the_check_in_says_what_the_builder_can_do(self):
        W = self.here()
        self.assertEqual(W.hello_payload(W.load_config(), heads=({}, 0))['features'], {'references': ''})
        self.browser()
        self.assertEqual(W.hello_payload(W.load_config(), heads=({}, 0))['features'], {'references': '', 'browser': 'Chrome 151.0.7922.34 · Playwright 1.64.1'})
        out = self.worker('check')
        self.assertIn('browser for tests: Chrome 151.0.7922.34 · Playwright 1.64.1', out.stdout)
        json.dump({'ok': False, 'why': 'Chrome could not start its sandbox here.'}, open(self.t('browser.json'), 'w'))
        self.assertIn('browser for tests: none (Chrome could not start its sandbox here. Try again with the installer: --browser on)', self.worker('check').stdout)

    def test_every_session_is_told_and_a_box_without_one_says_so(self):
        W = self.here()
        self.assertEqual(W.browser_lines({}), [], 'a PC or a Mac without the setting: nothing new is said')
        none = '\n'.join(W.browser_lines({'subscription_only': True}))
        self.assertIn('this box has none', none); self.assertIn('BLOCKED: <what needs it>', none)
        self.browser()
        some = '\n'.join(W.browser_lines({'subscription_only': True}, True))
        for want in ('Chrome 151.0.7922.34 · Playwright 1.64.1', 'sandbox on', 'PROCURATOR_TEST_CHROME', 'test pages only', 'Never start it without its sandbox'):
            self.assertIn(want, some)
        i = self.queue_master(master=self.master_plan(checks=None, objectives=None))
        p = self.start()
        q = self.until(lambda: self.report(i).get('question') if self.report(i)['status'] == 'waiting_owner' else None, p)
        self.note(i, 'CONTROL: approve-checks ' + q.split('/masterapprove %s ' % i)[1].split()[0], 1)
        p.wait(150)
        self.assertEqual(self.report(i)['status'], 'done', self.report(i))
        for kind in ('planner', 'cycle'):
            for e in self.prompts(kind):
                self.assertIn('BROWSER: this box has Chrome 151.0.7922.34', e['prompt'], kind)
                self.assertEqual(e['env']['PROCURATOR_TEST_CHROME'], self.t('chrome'), 'and its own commands find it')
        self.assertIn('- Browser for the tests: Chrome 151.0.7922.34 · Playwright 1.64.1', self.pr_body())

    def test_another_chrome_between_two_rigor_passes_makes_the_earlier_one_stale(self):
        W, M = self.here(), master()
        run = M.MasterRun(W.Job({'id': 'f' * 16, 'plan': {'kind': 'master', 'master': test_builder.ONE_GOAL}}, W.load_config()), W)
        run.dir, run.checks, run.repo_cfg, run.jobd = self.t('run'), [], {}, {'test': 'true'}
        run.spec = M.normalize_spec(test_builder.ONE_GOAL)
        a = run.inputs_digest()
        self.browser(); b = run.inputs_digest()
        self.assertEqual(b, run.inputs_digest())
        self.browser(version='152.0.1.1'); c = run.inputs_digest()
        self.assertEqual(len({a, b, c}), 3)

    def test_the_proof_says_what_is_wrong_in_words(self):
        """browser-check with a stand-in for node. The real thing, on a new server with the service's own restrictions, is in the
        install gate (.github/ci/install-gate-x.sh workbench)."""
        W = self.here()
        chrome, pw = self.browser()
        os.makedirs(self.t('nodebin'), exist_ok=True)

        def node(body):
            open(self.t('nodebin', 'node'), 'w').write('#!/bin/sh\n' + body); os.chmod(self.t('nodebin', 'node'), 0o755)
            return W.prove_browser(chrome, pw, self.t('nodebin') + ':/usr/bin:/bin')
        ok, facts = node('echo \'BROWSER-PROOF {"ok": true, "version": "151.0.7922.34", "sandboxed": "2 of 2"}\'\n')
        self.assertTrue(ok); self.assertEqual((facts['chrome'], facts['sandboxed']), (chrome, '2 of 2'))
        for body, want in (('echo \'BROWSER-PROOF {"ok": false, "sandboxed": "0 of 2", "page": "ready 42"}\'\n', 'not all in a sandbox (0 of 2)'),
                           ('echo \'BROWSER-PROOF {"ok": false, "error": "FATAL: No usable sandbox! If you are running"}\'; exit 1\n', 'could not start its sandbox here, and it is never used without it'),
                           ('echo \'BROWSER-PROOF {"ok": false, "error": "error while loading shared libraries: libnss3.so"}\'; exit 1\n', 'libnss3.so'),
                           ('echo broken >&2; exit 7\n', 'broken')):
            ok, why = node(body)
            self.assertFalse(ok); self.assertIn(want, why)
        self.assertIn('Chrome is not at', W.prove_browser(self.t('no-chrome'), pw, self.t('nodebin'))[1])
        self.assertIn('Node is not installed', W.prove_browser(chrome, pw, self.t('empty'))[1])

    def test_an_ordinary_build_that_needs_a_browser_does_not_start_without_one(self):
        W = self.here()
        cfg = json.load(open(self.t('builder', 'config.json')))
        W.load_config = lambda: cfg
        plan = {'repo': 'example-user/demo', 'title': 'Test the page', 'goal': 'Test the page in a browser.', 'needs': ['browser']}
        packet = {'id': 'f' * 16, 'plan': plan}
        with self.assertRaisesRegex(W.JobError, r'needs a browser, and this builder has none\. Nothing was run\..*--browser on'):
            W.validate(packet, W.load_config())
        self.browser()
        self.assertEqual(W.validate(packet, W.load_config())['needs'], ['browser'])
        for needs, ok in (([], True), (None, True), ('browser', False), (['a b'], False), (['x'] * 6, False)):
            plan['needs'] = needs
            if ok:
                self.assertEqual(W.validate(packet, W.load_config())['needs'], needs)
            else:
                with self.assertRaisesRegex(W.JobError, 'Malformed'):
                    W.validate(packet, W.load_config())


@only_own
class RunReadiness(Fixture):
    """Dec 26: a run found out at 6 AM, five hours in, that one of its frozen checks needed a browser the box did not have."""

    def test_what_a_check_says_when_it_cannot_run_here(self):
        M = master()
        for code, out, want in (
                (127, '/x/g9-01.sh: line 3: node: command not found\n', ('program', 'node')),
                (127, 'sh: 1: php: not found\n', ('program', 'php')),
                (127, "env: 'node': No such file or directory\n", ('program', 'node')),
                (1, "browserType.launch: Executable doesn't exist at /root/.cache/ms-playwright/chromium", ('browser', '')),
                (1, "Error: Cannot find module 'playwright-core'\nRequire stack:", ('browser', '')),
                (1, "Error: Cannot find module 'express'\nRequire stack:", ('package', 'express')),
                (1, "ModuleNotFoundError: No module named 'yaml'", ('package', 'yaml')),
                # what the run is there to build is not missing from the box
                (127, './bin/newtool: No such file or directory', None), (127, 'newtool: command not found', None),
                (1, "Error: Cannot find module './src/new.js'", None), (1, "ModuleNotFoundError: No module named 'procurator_new'", None),
                (1, 'expected hola, found hello', None), (0, 'node: command not found', None)):
            self.assertEqual(M.missing_tool(code, out), want, out)

    TWO = {'goals': [{'id': 'g1', 'text': 'src/hello.txt greets the reader in Spanish.'}, {'id': 'g2', 'text': 'The page shows the greeting in a browser.'}],
           'checks': [{'goal': 'g1', 'name': '01-hola', 'script': '#!/bin/sh\ngrep -q hola src/hello.txt\n'},
                      {'goal': 'g2', 'name': '01-page', 'script': '#!/bin/sh\ngrep -q hola src/hello.txt && "$PROCURATOR_TEST_CHROME" | grep -q Chrome\n'}],
           'objectives': [{'id': 'o1', 'title': 'Say hola in src/hello.txt', 'goals': ['g1']}, {'id': 'o2', 'title': 'Show it in the page', 'goals': ['g2']}]}

    def test_a_check_that_needs_a_browser_is_asked_about_at_the_start_and_the_run_goes_on_by_itself_when_it_comes(self):
        i = self.queue_master(master=self.master_plan(**self.TWO))
        p = self.start()
        q = self.until(lambda: self.report(i).get('question') if self.report(i)['status'] == 'waiting_owner' else None, p)
        self.assertIn('o2: Goal check g2-01-page.sh cannot run on this workbench: it needs a browser', q)
        names = [e.get('name') for e in self.progress(i)]
        self.assertLess(names.index('master:park'), names.index('master:cycle'), 'asked before the first cycle')
        self.assertEqual(names.count('master:park'), 1, 'and once')
        self.assertIn('--browser on', self.progress(i, 'master:park')[0]['text'])
        self.assertEqual({c[2] for c in self.calls() if c[0] == 'master-cycle'}, {'o1'}, 'the other objective was worked on meanwhile')
        self.assertIn('on this box it stops for want of a browser', self.report_prompt())
        self.browser()                                                    # the owner turns it on; he answers nothing
        p.wait(150)
        r = self.report(i)
        self.assertEqual(r['status'], 'done', r)
        self.assertTrue(r['verification']['passed'], r['verification'])
        j = self.journal(i)
        self.assertIn('The workbench has a browser now: Chrome 151.0.7922.34', j)
        self.assertIn('With a browser on the workbench: 1 goal check(s) pass that did not before (2/2); o2 goes on.', j)

    def report_prompt(self):
        """A cycle about every goal shows each check; o1's names only its own, so the text is made here from the run's state."""
        W, M = self.here(), master()
        run = M.MasterRun(W.Job({'id': 'f' * 16, 'plan': {}}, W.load_config()), W)
        run.spec, run.jobd, run.branch, run.checks = M.normalize_spec(self.master_plan(**self.TWO)), {'repo': 'a/b', 'test': '', 'references': []}, 'b', [{'file': 'g2-01-page.sh', 'goal': 'g2', 'name': '01-page'}]
        run.ref_files, run.ref_dir = [], ''
        run.st = {'cycle': 0, 'objectives': [], 'journal': [], 'passing': [], 'cannot': {'g2-01-page.sh': ['browser', '']}, 'known_failing': []}
        return run.cycle_prompt({'id': 'o2', 'title': 'x', 'goals': ['g2']}, '')

    def test_an_answer_lets_the_objective_go_on_without_the_browser_and_it_is_not_asked_again(self):
        i = self.queue_master(master=self.master_plan(**self.TWO))
        p = self.start()
        self.until(lambda: self.report(i)['status'] == 'waiting_owner', p)
        self.note(i, 'ANSWER o2 build the page anyway; I test it by hand', 1)
        self.until(lambda: any(c[0] == 'master-cycle' and c[2] == 'o2' for c in self.calls()), p)
        self.assertEqual(len(self.progress(i, 'master:park')), 1)
        p.kill()

    def test_a_plan_that_says_it_needs_nothing_is_not_judged_by_a_word_in_a_check(self):
        W, M = self.here(), master()
        run = M.MasterRun(W.Job({'id': 'f' * 16, 'plan': {}}, W.load_config()), W)
        run.dir = self.t('run'); os.makedirs(os.path.join(run.dir, 'goals'))
        open(os.path.join(run.dir, 'goals', 'g1-01-x.sh'), 'w').write('grep -q playwright package.json\n')
        run.checks, run.st = [{'file': 'g1-01-x.sh', 'goal': 'g1', 'name': '01-x'}], {'passing': []}
        run.check_out = {'g1-01-x.sh': (1, '')}
        run.jobd = {'needs': None}
        self.assertEqual(run.missing_now(), {'g1-01-x.sh': ['browser', '']})
        run.jobd = {'needs': []}
        self.assertEqual(run.missing_now(), {})
        run.jobd = {'needs': None}; self.browser()
        self.assertEqual(run.missing_now(), {}, 'there is one: the check just is not met yet')


@only_own
class ScopeChange(Fixture):
    """Dec 26: a kept cycle left two tests failing because the fix was in files outside the plan. The checks and the limits of a
    run could be changed by the owner's approval; what it may touch could not."""
    SAY = [{'write': {'src/hello.txt': 'hola\n'}, 'say': 'Said hola.\nBLOCKED: scope: docs/guide.md: the guide lists every greeting and its test fails without this one'},
           {'write': {'docs/guide.md': 'hola\n'}, 'say': 'The guide names it.'}]

    def script(self, entries):
        json.dump(entries, open(self.t('say.json'), 'w'))
        return self.t('say.json')

    def asked(self, i, p):
        self.until(lambda: self.report(i)['status'] == 'waiting_owner', p)
        paths, q = self.progress(i, 'master:scope-path'), self.progress(i, 'master:scope')
        return [e['text'] for e in paths], [e['text'] for e in q]

    def test_what_may_be_asked_for(self):
        M, W = master(), self.here()
        ask = lambda listed, allowed=('src/',), frozen=('migrations/', 'docs/legal.md'): M.scope_request(
            listed, list(allowed), list(frozen), blocked=lambda p: bool(W.FORBIDDEN_FILE.search(p) or W.FORBIDDEN_DIR.match(p.rstrip('/') + '/')), permitted=W.path_allowed)
        self.assertEqual(ask('bin/b.py, ./bin/a.py `docs/*.md`')[0], ['bin/a.py', 'bin/b.py', 'docs/*.md'])
        self.assertEqual(ask('src/x.py, bin/a.py')[0], ['bin/a.py'], 'what is allowed already is left out')
        for listed, why in (('src/x.py', 'already'), ('migrations/1.sql', 'never changes'), ('docs/legal.md', 'never changes'), ('../x', 'not a path inside'), ('/etc/x', 'not a path inside'),
                            ('*', 'not a path inside'), ('.', 'not a path inside'), ('**/x', 'not a path inside'), ('.git/config', 'can never'), ('.procurator/master/goals/x.sh', 'can never'),
                            ('.procurator', 'can never'), ('.env', 'can never'), ('state/', 'can never'), ('a b;c', 'not a path inside'), (', '.join('d%d/' % n for n in range(11)), 'at most 10')):
            got, problem = ask(listed)
            self.assertEqual(got, [], listed); self.assertIn(why, problem, listed)
        self.assertIn('already lets you change any file', ask('bin/x', allowed=())[1])
        d = M.digest_scope('d' * 16, ['b', 'a'])
        self.assertEqual(d, hashlib.sha256(('d' * 16 + '\na\nb').encode()).hexdigest()[:16])
        self.assertNotEqual(d, M.digest_scope('d' * 16, ['a', 'b', 'c'])); self.assertNotEqual(d, M.digest_scope('e' * 16, ['a', 'b']))

    def test_the_owner_approves_exactly_these_paths_and_a_restart_keeps_them(self):
        i = self.queue_master(master=self.master_plan())
        p = self.start(FAKE_SAY=self.script([self.SAY[0], self.SAY[1]]), FAKE_SLOW='cycle 2')
        paths, q = self.asked(i, p)
        d = master().digest_scope(i, ['docs/guide.md'])
        self.assertEqual(paths, [d + ' docs/guide.md'])
        self.assertEqual(q, ['k2 %s 1 the guide lists every greeting and its test fails without this one' % d], 'o1 is done, so what is left is an objective of its own')
        self.assertIn('/masterapprove %s %s' % (i, d), self.report(i)['question'])
        self.note(i, 'CONTROL: approve-checks ' + '0' * 16, 1)            # another code does nothing
        time.sleep(1.5)
        self.assertEqual(self.report(i)['status'], 'waiting_owner')
        self.note(i, 'CONTROL: approve-checks ' + d, 2)
        self.until(self.slow_pid, p)
        prompt = self.prompts('cycle')[-1]['prompt']
        self.assertIn('- Change only: src/, docs/guide.md.', prompt); self.assertIn('The owner allows you to change docs/guide.md too.', prompt)
        p.kill(); p.wait(20); os.kill(self.slow_pid(), signal.SIGKILL)
        out = self.start(FAKE_SAY=self.t('say.json'))
        out.wait(150)
        r = self.report(i)
        self.assertEqual(r['status'], 'done', r)
        self.assertEqual(self.branch_file(i, 'docs/guide.md'), 'hola\n')
        self.assertEqual(len([l for l in self.journal(i).splitlines() if 'asks for a scope change' in l]), 1)
        self.assertIn('- `docs/guide.md` (%s): the guide lists every greeting' % d, self.pr_body())
        st = json.load(open(os.path.join(self.t('builds'), i, 'master', 'state.json')))
        self.assertIsNone(st.get('approved_digest') if st.get('approved_digest') == d else None, 'it approved the paths, not the goal checks')

    def test_an_answer_in_words_does_not_widen_the_plan(self):
        i = self.queue_master(master=self.master_plan(limits={'cycle_minutes': 5, 'attempts': 2, 'stall': 5}))
        p = self.start(FAKE_SAY=self.script([self.SAY[0], self.SAY[1], {'write': {}, 'say': self.SAY[0]['say']}, {'write': {}, 'say': self.SAY[0]['say']}]))
        self.asked(i, p)
        self.note(i, 'ANSWER k2 yes, go ahead', 1)
        self.until(lambda: len(self.prompts('cycle')) >= 3, p)
        self.until(lambda: self.report(i)['status'] == 'waiting_owner', p)
        self.assertIn('was not approved: leave them as they are.) yes, go ahead', self.prompts('cycle')[1]['prompt'])
        j = '\n'.join(json.load(open(os.path.join(self.t('builds'), i, 'master', 'state.json')))['journal'])
        self.assertIn('discarded: outside the allowed paths: docs/guide.md', j)
        self.assertIn('the owner was asked about these files and did not allow them', j)
        self.assertEqual(self.branch_file(i, 'docs/guide.md'), '')
        self.assertEqual(len(self.progress(i, 'master:scope')), 1, 'the same request is not sent twice')
        p.kill()

    def test_a_folder_is_asked_for_as_a_folder(self):
        W, M = self.here(), master()
        run = M.MasterRun(W.Job({'id': 'f' * 16, 'plan': {}}, W.load_config()), W)
        run.dir = run.repo = self.t('run'); os.makedirs(os.path.join(run.dir, 'bin'))
        run.spec = M.normalize_spec(self.master_plan())
        o = {'id': 'o1', 'status': 'open', 'title': 'x', 'attempts': 0}
        run.st, sent = {'cycle': 0, 'objectives': [o], 'journal': []}, []
        run.report = lambda status, progress=None, **f: sent.extend(progress or [])
        said = run.owner_must(o, 'scope: bin, tools/new.py: both are needed')
        d = M.digest_scope('f' * 16, ['bin/', 'tools/new.py'])
        self.assertEqual([e['text'] for e in sent], [d + ' bin/', d + ' tools/new.py', 'o1 %s 2 both are needed' % d]); self.assertIn('bin/, tools/new.py', said)
        self.assertIn('/masterapprove %s %s   Files: bin/, tools/new.py. Why: both are needed' % ('f' * 16, d), o['question'])
        long = {'id': 'o2', 'status': 'open', 'title': 'x'}
        run.park_scope(long, ['d%d/%s.py' % (n, 'x' * 60) for n in range(9)], 'a' * 16, 'w' * 300)
        self.assertIn('Files: 9 files, listed in the SCOPE CHANGE message', long['question'][:460]); self.assertIn('/masterapprove', long['question'][:200])
        run.allow_scope(d)
        self.assertEqual(run.spec['paths'], ['src/', 'bin/', 'tools/new.py']); self.assertEqual((o['status'], o['answer']), ('open', 'The owner allows you to change bin/, tools/new.py too.'))
        self.assertTrue(W.path_allowed('bin/x.py', run.spec['paths'])); self.assertFalse(W.path_allowed('binary.py', run.spec['paths']))

    def test_a_kept_cycle_that_ends_blocked_parks_its_objective_at_once(self):
        """The run of Dec 26 tried o9 for two more cycles after it had said what it needed."""
        i = self.queue_master(master=self.master_plan())
        p = self.start(FAKE_SAY=self.script([{'write': {'src/hello.txt': 'hello again\n'}, 'say': 'Half of it.\nBLOCKED: which Spanish, Spain or Mexico?'},
                                             {'write': {'src/hello.txt': 'hola\n'}, 'say': 'Done.\nBLOCKED: none'}]))
        q = self.until(lambda: self.report(i).get('question') if self.report(i)['status'] == 'waiting_owner' else None, p)
        self.assertIn('o1: which Spanish, Spain or Mexico?', q)
        self.assertEqual(self.branch_file(i, 'src/hello.txt'), 'hello again\n', 'the work is kept')
        self.note(i, 'ANSWER o1 Mexico', 1)
        p.wait(150)
        self.assertEqual(self.report(i)['status'], 'done', self.report(i))
        self.assertEqual(len(self.prompts('cycle')), 2)

    def test_an_approval_never_comes_from_the_box_itself(self):
        W, M = self.here(), master()
        for hash_, want in (('x' * 16, ['CONTROL: pause']), ('local', ['CONTROL: approve-checks ' + 'a' * 16, 'CONTROL: pause'])):
            run = M.MasterRun(W.Job({'id': 'f' * 16, 'plan': {}, 'hash': hash_}, W.load_config()), W)
            run.dir = self.t('run-' + hash_[:1]); os.makedirs(os.path.join(run.dir, 'control'))
            open(os.path.join(run.dir, 'control', '1.txt'), 'w').write('CONTROL: approve-checks ' + 'a' * 16)
            open(os.path.join(run.dir, 'control', '2.txt'), 'w').write('CONTROL: pause')
            run._local_notes()
            self.assertEqual(run.inbox, want)


@only_own
class WhatItIsDoing(Fixture):
    """Dec 26: five minutes into a cycle, `master status` looked exactly as before it. The owner could not tell a run that works from one that hangs."""

    def status(self, i):
        out = self.worker('master', 'status', i).stdout
        return next(l for l in out.splitlines() if l.startswith('Now: '))

    def test_status_says_what_the_run_does_from_the_first_minute_to_the_end(self):
        i = self.queue_master(master=self.master_plan())
        p = self.start(FAKE_SLOW='cycle 2')
        self.until(self.slow_pid, p)
        self.assertRegex(self.status(i), r'^Now: Claude Code is working on o1 \(cycle 2\), less than a minute of at most 5\.   \(this box says \d\d:\d\d \S+\)$')
        self.until(lambda: '"nw":{"k":"agent"' in self.report(i).get('summary', ''), p)
        nw = json.loads(self.report(i)['summary'].split(' ', 1)[1])['nw']
        self.assertEqual({k: nw[k] for k in ('k', 'n', 'o', 'm')}, {'k': 'agent', 'n': 2, 'o': 'o1', 'm': 5}); self.assertLess(abs(time.time() - nw['s']), 60)
        p.kill(); p.wait(20); os.kill(self.slow_pid(), signal.SIGKILL)
        self.assertIn('Now: nothing: the builder that ran it is not running. When it starts, the run goes on by itself.', self.status(i))
        self.assertEqual(self.worker('once', timeout=170).returncode, 0)
        self.assertEqual(self.report(i)['status'], 'done')
        self.assertTrue(self.status(i).startswith('Now: finished (done). https://github.com/example-user/demo/pull/7'), self.status(i))

    def test_waiting_sleeping_and_a_run_of_an_older_builder(self):
        M, d, t = master(), self.t('run'), time.time()
        os.makedirs(d)
        st = {'phase': 'cycles'}
        self.assertEqual(M.now_line(d, st, t), 'working (this builder does not say on what).')
        json.dump({'k': 'agent', 'n': 14, 'o': 'o9', 'm': 35, 's': int(t) - 330, 'pid': os.getpid()}, open(os.path.join(d, 'activity.json'), 'w'))
        self.assertEqual(M.now_line(d, st, t), 'Claude Code is working on o9 (cycle 14), 5 min of at most 35.')
        self.assertIn('waiting for you: Master run x is waiting', M.now_line(d, dict(st, awaiting='Master run x is waiting on'), t))
        self.assertRegex(M.now_line(d, dict(st, sleep={'until': t + 600, 'why': 'quiet hours (22:00-06:00)'}), t), r'^sleeping until \w{3} \d\d:\d\d: quiet hours \(22:00-06:00\)\. It goes on by itself\.$')
        for bad in ('', '[]', '{"k": "agent"}', '{"pid": "x"}'):
            open(os.path.join(d, 'activity.json'), 'w').write(bad)
            self.assertIn('working', M.now_line(d, st, t), bad)
        self.assertEqual([M.now_words({'k': k, 's': t, 'n': 1, 'o': 'o1'}, t) == '' for k in M.NOW], [False] * 8)
        self.assertEqual(M.now_words({'k': 'nonsense', 's': t}, t), '')


@only_own
class WhatAChecksResultMeans(Fixture):
    """Dec 26, live: goal check g10 passed while its browser tests were skipped. With a browser it ran past 120 seconds and was cut off.
    1.3.0 kept it as passing ("10/10"), so the next cycle was discarded for having broken it, and every later one would have been."""

    def run_(self, checks, passing):
        W, M = self.here(), master()
        run = M.MasterRun(W.Job({'id': 'f' * 16, 'plan': {}}, W.load_config()), W)
        run.dir, run.repo = self.t('run'), self.t('repo')
        for d in (os.path.join(run.dir, 'goals'), os.path.join(run.dir, 'logs'), run.repo):
            os.makedirs(d)
        for f, body in checks.items():
            open(os.path.join(run.dir, 'goals', f), 'w').write(body)
        run.checks = [{'file': f, 'goal': f.split('-')[0], 'name': f} for f in checks]
        run.jobd, run.lines = {'needs': None, 'test_env': None, 'test': '', 'references': []}, []
        run.st = {'phase': 'cycles', 'cycle': 13, 'passing': list(passing), 'journal': [], 'objectives': [
            {'id': 'o9', 'status': 'parked', 'waits_for': 'browser', 'goals': ['g9'], 'question': 'q', 'attempts': 3}, {'id': 'o10', 'status': 'done', 'goals': ['g10']}]}
        for name in ('restore', 'write_branch_state', 'save', 'doing'):
            setattr(run, name, lambda *a, **k: None)
        run.commit, run.journal = lambda *a: 'c' * 40, run.lines.append
        run.report = lambda *a, **k: None
        return run

    def test_a_check_that_fails_once_there_is_a_browser_is_no_longer_counted_as_passing(self):
        run = self.run_({'g9-01.sh': 'test -n "$PROCURATOR_TEST_CHROME"\n', 'g10-01.sh': 'echo "ok 1 - a"; test -z "$PROCURATOR_TEST_CHROME" || { echo "not ok 2 - a page that goes somewhere else"; exit 1; }\n',
                         'g1-01.sh': 'true\n'}, ['g10-01.sh', 'g1-01.sh'])
        self.browser()
        self.assertTrue(run.sync_tools())
        self.assertEqual(run.st['passing'], ['g9-01.sh', 'g1-01.sh'])
        self.assertIn('With a browser on the workbench: 1 goal check(s) pass that did not before (2/3); o9 goes on. 1 that passed before does not pass now: g10-01.sh '
                      "(not ok 2 - a page that goes somewhere else). It is work to do, not a cycle's fault.", run.lines)
        self.assertEqual([o['status'] for o in run.st['objectives']], ['done', 'done'])
        run.next_without_pick()                                           # nothing open is about it: it gets an objective of its own
        self.assertEqual((run.st['phase'], run.st['objectives'][-1]['title'], run.st['objectives'][-1]['status']), ('cycles', 'Make goal check g10-01.sh pass', 'open'))

    def test_a_check_has_ten_minutes_and_one_that_is_cut_off_says_so(self):
        run = self.run_({'g1-01.sh': 'echo "ok 1 - first"; exec sleep 30\n', 'g2-01.sh': 'echo "FAIL: test_x (test_y.Z)"; echo ----; echo "FAILED (failures=1)"; exit 1\n', 'g3-01.sh': 'true\n'}, [])
        limits, real = [], run.j.run_cmd
        run.j.run_cmd = lambda argv, cwd, timeout, **k: (limits.append(timeout), real(argv, cwd, 1, **k))[1]
        passing, out = run.run_checks()
        self.assertEqual((passing, limits), (['g3-01.sh'], [600, 600, 600]))
        self.assertEqual(out, {'g1-01.sh': 'it was stopped after 600 seconds, the limit for one check; until then: ok 1 - first', 'g2-01.sh': 'FAIL: test_x (test_y.Z); FAILED (failures=1)', 'g3-01.sh': ''})
        run.cfg['check_timeout_s'] = 900; limits.clear(); run.run_checks()
        self.assertEqual(limits, [900, 900, 900], 'a longer limit in the settings holds')
        run.mcfg['check_timeout_s'] = 5; limits.clear(); run.run_checks()
        self.assertEqual(limits, [5, 5, 5])
        self.assertEqual(open(os.path.join(run.dir, 'logs', 'check-g2-01.sh.log')).read().count('FAIL:'), 1, 'the words of this time only')

    def test_the_line_says_what_failed(self):
        M = master()
        tap = "TAP version 13\nok 1 - a\n  ---\n  type: 'test'\n  ...\nnot ok 2 - known # TODO later\nnot ok 3 - hostile words\n  ---\n  error: 'x'\n  ...\n1..3\n# fail 1\n"
        self.assertEqual(M.why_failed(1, tap, 600), 'not ok 3 - hostile words')
        self.assertEqual(M.why_failed(1, 'Traceback (most recent call last):\n  File "x"\nAssertionError: 1 != 2\n', 600), 'AssertionError: 1 != 2')
        self.assertEqual(M.why_failed(1, 'one\ntwo\nthree\n.......\n', 600), 'two; three')
        self.assertEqual((M.why_failed(1, '', 600), M.why_failed(124, '.....', 600)), ('', 'it was stopped after 600 seconds, the limit for one check'))


if __name__ == '__main__':
    unittest.main()
