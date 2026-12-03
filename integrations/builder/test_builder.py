"""End-to-end tests: droplet relay + builder worker (Mac or WSL) with a fake gh and fake coding agents and a local git remote.
Run: python3 -m unittest -q  (from integrations/builder). No network, no real Claude/Codex/GitHub."""
import json, os, subprocess, sys, tempfile, textwrap, time, unittest

HERE = os.path.dirname(os.path.abspath(__file__))
RELAY = os.path.join(HERE, 'build-relay.py')
WORKER = os.path.join(HERE, 'worker.py')

FAKE_GH = r'''#!/usr/bin/env python3
import json, os, subprocess, sys
a = sys.argv[1:]
log = os.environ['FAKE_LOG']
open(log, 'a').write(json.dumps(a) + '\n')
if a[:2] == ['repo', 'clone']:
    extra = [x for x in a[4:] if x not in ('--',) and not x.startswith('--filter')]
    sys.exit(subprocess.call(['git', 'clone', '-q', os.environ['FAKE_REMOTE'], a[3]] + extra))
if a[:2] == ['auth', 'status']: sys.exit(0)
if a[:2] == ['auth', 'git-credential']: sys.exit(0)
if a[:2] == ['repo', 'view']: print(json.dumps({'nameWithOwner': a[2], 'viewerPermission': 'WRITE'})); sys.exit(0)
if a[:1] == ['api'] and '/git/ref/heads/' in a[1]:   # 1.7.0: branch heads for the hello
    r = subprocess.run(['git', '--git-dir', os.environ['FAKE_REMOTE'], 'rev-parse', a[1].rsplit('/heads/', 1)[1]], capture_output=True, text=True)
    print(r.stdout.strip()); sys.exit(r.returncode)
if a[:2] == ['pr', 'create']:
    repo = a[a.index('--repo') + 1]
    print('https://github.com/%s/pull/7' % repo); sys.exit(0)
sys.exit(3)
'''

FAKE_AGENT = r'''#!/usr/bin/env python3
import json, os, sys, time
mode = os.environ.get('FAKE_MODE', 'ok')
if '--version' in sys.argv: print('fake 1.0'); sys.exit(0)
if '--help' in sys.argv: print('--permission-mode --disallowedTools --allowedTools -p --output-format --sandbox --color -C --output-last-message'); sys.exit(0)
if os.environ.get('CLAUDE_CODE_OAUTH_TOKEN'): open(os.environ['FAKE_LOG'], 'a').write(json.dumps(['token-seen', len(os.environ['CLAUDE_CODE_OAUTH_TOKEN'])]) + '\n')
stream = '--input-format' in sys.argv            # Claude Code live mode (1.4.0): the prompt arrives on stdin
if ('--permission-mode' in sys.argv and 'default' in sys.argv) or 'read-only' in sys.argv:   # 1.5.0: this run is the REVIEWER
    open(os.environ['FAKE_LOG'], 'a').write(json.dumps(['review', os.path.basename(sys.argv[0]), '-m' in sys.argv or '--model' in sys.argv]) + '\n')
    n = len([l for l in open(os.environ['FAKE_LOG']) if l.startswith('["review"')])
    verdict = {'verdict': 'request_changes' if (os.environ.get('FAKE_REVIEW') == 'strict' and n == 1) else 'approve',
               'summary': 'Looks fine.' if n > 1 or os.environ.get('FAKE_REVIEW') != 'strict' else 'Add a trailing comment.', 'issues': [] if n > 1 or os.environ.get('FAKE_REVIEW') != 'strict' else [{'severity': 'low', 'file': 'src/hello.txt', 'text': 'Mark it reviewed.'}]}
    last = [sys.argv[i + 1] for i, x in enumerate(sys.argv) if x == '--output-last-message']
    if last: open(last[0], 'w').write(json.dumps(verdict))
    else: print(json.dumps({'type': 'result', 'subtype': 'success', 'is_error': False, 'result': 'Here is my review: ' + json.dumps(verdict), 'total_cost_usd': 0.01}))
    sys.exit(0)
def emit(ev): print(json.dumps(ev), flush=True)
def read_user():
    line = sys.stdin.readline()
    if not line: sys.exit(0)
    return json.loads(line)['message']['content'][0]['text']
def result(text, cost=0.42): emit({'type': 'result', 'subtype': 'success', 'is_error': False, 'result': text, 'total_cost_usd': cost, 'num_turns': 1})
def write_check():                                 # 1.5.0: the acceptance check for "src/hello.txt exists"
    os.makedirs('.procurator/checks', exist_ok=True); open('.procurator/checks/01-hello.sh', 'w').write('#!/bin/sh\ntest -f src/hello.txt || { echo missing; exit 1; }\n')
argv_log = ['agent'] + sys.argv[1:4]
if stream:
    prompt = read_user()
    argv_log = ['agent', '-p', prompt, 'stream']
if '-m' in sys.argv: argv_log.append('model=' + sys.argv[sys.argv.index('-m') + 1])
if '--model' in sys.argv: argv_log.append('model=' + sys.argv[sys.argv.index('--model') + 1])
open(os.environ['FAKE_LOG'], 'a').write(json.dumps(argv_log) + '\n')
if mode == 'sleep': time.sleep(60)
if mode == 'ask' and stream:
    emit({'type': 'assistant', 'message': {'content': [{'type': 'text', 'text': 'Looking at the repo.'}, {'type': 'tool_use', 'name': 'Read', 'input': {'file_path': 'README.md'}}]}})
    result('QUESTION: Should the greeting be in English or Spanish?')
    answer = read_user()                           # the owner's note, relayed as "OWNER: …"
    emit({'type': 'assistant', 'message': {'content': [{'type': 'tool_use', 'name': 'Write', 'input': {'file_path': 'src/hello.txt'}}]}})
    os.makedirs('src', exist_ok=True); open('src/hello.txt', 'w').write(answer + '\n'); write_check()
    result('Wrote src/hello.txt as the owner asked: ' + answer)
    read_user()                                    # EOF: PROCURATOR closed stdin
if mode == 'verify' and stream:
    # round 1: the file but a failing check; PROCURATOR's VERIFICATION message makes round 2 fix it
    os.makedirs('src', exist_ok=True); os.makedirs('.procurator/checks', exist_ok=True)
    open('src/hello.txt', 'w').write('hello\n')
    open('.procurator/checks/01-hello-exists.sh', 'w').write('#!/bin/sh\ntest -f src/hello.txt || { echo missing; exit 1; }\n')
    open('.procurator/checks/02-says-hola.sh', 'w').write('#!/bin/sh\ngrep -q hola src/hello.txt || { echo "no hola yet"; exit 1; }\n')
    result('Added src/hello.txt with checks.')
    fb = read_user()
    open(os.environ['FAKE_LOG'], 'a').write(json.dumps(['feedback', fb[:60]]) + '\n')
    if fb.startswith('VERIFICATION: CHECKS'):
        open('src/hello.txt', 'w').write('hola\n')
        result('Now says hola.')
        fb = read_user()
        open(os.environ['FAKE_LOG'], 'a').write(json.dumps(['feedback', fb[:60]]) + '\n')
    if fb.startswith('VERIFICATION: REVIEW'):
        open('src/hello.txt', 'a').write('# reviewed\n')
        result('Addressed the review.')
        read_user()
    sys.exit(0)
if mode == 'json-codex':
    emit({'type': 'item.started', 'item': {'type': 'command_execution', 'command': 'ls src'}})
    emit({'type': 'item.completed', 'item': {'type': 'agent_message', 'text': 'Adding the file now.'}})
    os.makedirs('src', exist_ok=True); open('src/hello.txt', 'w').write('hello from codex\n'); write_check()
    emit({'type': 'item.completed', 'item': {'type': 'file_change', 'changes': [{'path': 'src/hello.txt'}]}})
if mode == 'ok':
    os.makedirs('src', exist_ok=True); open('src/hello.txt', 'w').write('hello from the agent\n'); write_check()
if mode == 'secret':
    open('src/config.js', 'w').write('const k = "sk-ant-' + 'A' * 40 + '";\n')
if mode == 'outside':
    open('README.md', 'a').write('changed\n')
if mode == 'envfile':
    open('.env', 'w').write('X=1\n')
last = [sys.argv[i + 1] for i, x in enumerate(sys.argv) if x == '--output-last-message']
if last: open(last[0], 'w').write('Codex summary: added src/hello.txt')
if stream:
    emit({'type': 'assistant', 'message': {'content': [{'type': 'tool_use', 'name': 'Write', 'input': {'file_path': 'src/hello.txt'}}]}})
    result('Added src/hello.txt and tested it.')
    read_user()                                    # wait for PROCURATOR to close stdin (no question, no notes)
elif '--json' not in sys.argv:
    print(json.dumps({'type': 'result', 'subtype': 'success', 'is_error': False, 'result': 'Added src/hello.txt and tested it.', 'total_cost_usd': 0.42}))
'''


def load_worker():
    """worker.py as a module, for its pure helpers (no network, no subprocess)."""
    import importlib.util
    spec = importlib.util.spec_from_file_location('procurator_worker_under_test', WORKER)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class BuilderTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        t = lambda *p: os.path.join(self.tmp, *p)
        os.makedirs(t('bin')); os.makedirs(t('home'))
        for d in ('queue', 'cancel', 'claims', 'reports'):
            os.makedirs(t('state', 'procurator-build', d))  # the gateway plugin creates these
        for name, body in (('gh', FAKE_GH), ('claude', FAKE_AGENT), ('codex', FAKE_AGENT)):
            with open(t('bin', name), 'w') as f:
                f.write(body)
            os.chmod(t('bin', name), 0o755)
        self.env = dict(os.environ, HOME=t('home'), FAKE_LOG=t('calls.log'), FAKE_REMOTE=t('remote.git'),
                        PROCURATOR_BUILD_DIR=t('state', 'procurator-build'), PROCURATOR_BUILDER_HOME=t('builder'),
                        GIT_AUTHOR_NAME='A', GIT_AUTHOR_EMAIL='a@example.com', GIT_COMMITTER_NAME='A', GIT_COMMITTER_EMAIL='a@example.com')
        subprocess.run(['git', 'init', '-q', '--bare', '-b', 'main', t('remote.git')], check=True)
        subprocess.run(['git', 'init', '-q', '-b', 'main', t('seed')], check=True)
        open(t('seed', 'README.md'), 'w').write('seed\n')
        os.makedirs(t('seed', 'src')); open(t('seed', 'src', 'app.txt'), 'w').write('app\n')
        open(t('seed', 'test.sh'), 'w').write('#!/bin/sh\ntest -f src/hello.txt && echo all good\n'); os.chmod(t('seed', 'test.sh'), 0o755)
        for c in (['add', '-A'], ['commit', '-qm', 'seed'], ['push', '-q', t('remote.git'), 'main']):
            subprocess.run(['git'] + c, cwd=t('seed'), check=True, env=self.env)
        os.makedirs(t('builder'))
        self.cfg = {'relay': [sys.executable, RELAY, '--builder', 'mac'], 'label': 'Mac', 'builds_dir': t('builds'), 'path': t('bin') + ':' + os.environ['PATH'],
                    'tools': {'gh': t('bin', 'gh'), 'claude': t('bin', 'claude'), 'codex': t('bin', 'codex'), 'git': 'git'},
                    'progress_s': 5, 'wait_minutes': 1,
                    'repos': {'example-user/demo': {'branch': 'main', 'test': './test.sh', 'agents': ['claude', 'codex']}}}
        json.dump(self.cfg, open(t('builder', 'config.json'), 'w'))
        self.t = t

    def queue(self, build_id='a' * 16, **plan):
        p = {'repo': 'example-user/demo', 'base': 'main', 'agent': 'claude', 'title': 'Add hello file', 'goal': 'Add src/hello.txt saying hello.',
             'acceptance': ['src/hello.txt exists'], 'paths': ['src/'], 'max_minutes': 5}
        p.update(plan)
        json.dump({'id': build_id, 'approved_at': int(time.time() * 1000), 'plan': p, 'hash': 'x' * 16, 'version': 1},
                  open(self.t('state', 'procurator-build', 'queue', build_id + '.json'), 'w'))
        return build_id

    def relay(self, cmd, data=None, name='mac'):
        p = subprocess.run([sys.executable, RELAY, '--builder', name] + cmd.split(), input=json.dumps(data or {}), capture_output=True, text=True, env=self.env)
        return json.loads(p.stdout.strip().splitlines()[-1])

    def worker(self, *args, mode='ok', timeout=120, **extra):
        env = dict(self.env, FAKE_MODE=mode, **extra)
        return subprocess.run([sys.executable, WORKER] + list(args), capture_output=True, text=True, env=env, timeout=timeout)

    def report(self, build_id):
        return json.load(open(self.t('state', 'procurator-build', 'reports', build_id + '.json')))

    def test_relay_hello_pull_report_contract(self):
        self.assertEqual(self.relay('hello', {'repos': ['example-user/demo'], 'agents': {'claude': True}})['cancel'], [])
        b = json.load(open(self.t('state', 'procurator-build', 'builders', 'mac.json')))
        self.assertEqual(b['repos'], ['example-user/demo']); self.assertTrue(b['agents']['claude']); self.assertFalse(b['agents']['codex'])
        self.assertFalse(self.relay('hello', {'repos': ['not a repo']})['ok'])
        self.assertIsNone(self.relay('pull')['job'])
        i = self.queue()
        self.assertEqual(self.relay('pull')['job']['id'], i)
        self.assertIsNone(self.relay('pull')['job'], 'claimed once only')
        self.assertFalse(self.relay('report ' + 'b' * 16, {'status': 'running'})['ok'], 'unclaimed id refused')
        self.assertFalse(self.relay('report ' + i, {'status': 'done', 'pr_url': 'https://evil.example/pull/1'})['ok'])
        self.assertFalse(self.relay('report ' + i, {'status': 'running', 'branch': 'main'})['ok'])
        self.assertTrue(self.relay('report ' + i, {'status': 'running', 'message': 'x' * 5000})['ok'])
        self.assertEqual(len(self.report(i)['message']), 600)
        # live builds (1.4.0): progress is appended, notes come back once, waiting_owner carries the question
        self.assertFalse(self.relay('report ' + i, {'status': 'running', 'progress': [{'t': 'hack', 'text': 'x'}]})['ok'])
        out = self.relay('report ' + i, {'status': 'running', 'progress': [{'t': 'say', 'text': 'Reading'}, {'t': 'tool', 'name': 'Edit', 'text': 'src/a.py'}], 'model': 'opus'})
        self.assertEqual(out['notes'], [])
        self.assertEqual([json.loads(l)['t'] for l in open(self.t('state', 'procurator-build', 'progress', i + '.jsonl'))], ['say', 'tool'])
        self.assertEqual(self.report(i)['progress_count'], 2); self.assertEqual(self.report(i)['model'], 'opus')
        notes = self.t('state', 'procurator-build', 'notes', i); os.makedirs(notes)
        json.dump({'text': 'use Spanish', 'at': 5}, open(os.path.join(notes, '1700000000000-abcd.json'), 'w'))
        open(os.path.join(notes, 'evil.txt'), 'w').write('x')
        out = self.relay('report ' + i, {'status': 'waiting_owner', 'question': 'Which language?'})
        self.assertEqual([n['text'] for n in out['notes']], ['use Spanish']); self.assertEqual(self.report(i)['question'], 'Which language?')
        self.assertEqual(self.relay('report ' + i, {'status': 'running'})['notes'], [], 'each note is delivered once')
        self.assertNotIn('question', self.report(i), 'moving on clears the question')
        open(self.t('state', 'procurator-build', 'cancel', i), 'w').write('1')
        self.assertEqual(self.relay('hello', {})['cancel'], [i])
        self.assertTrue(self.relay('report ' + i, {'status': 'cancelled'})['cancel'])
        self.assertFalse(self.relay('report ' + i, {'status': 'running'})['ok'], 'final status is final')
        self.assertFalse(self.relay('rm -rf /')['ok'])
        self.relay('hello', {'repos': ['example-user/demo']})
        old = self.queue('c' * 16)
        q = self.t('state', 'procurator-build', 'queue', old + '.json'); j = json.load(open(q)); j['approved_at'] = 0; json.dump(j, open(q, 'w'))
        self.assertIsNone(self.relay('pull')['job'])
        self.assertEqual(self.report(old)['status'], 'failed'); self.assertIn('24 hours', self.report(old)['message'])

    def test_claude_build_end_to_end_opens_draft_pr(self):
        i = self.queue()
        out = self.worker('once')
        self.assertEqual(out.returncode, 0, out.stderr)
        r = self.report(i)
        self.assertEqual(r['status'], 'done', r)
        self.assertEqual(r['pr_url'], 'https://github.com/example-user/demo/pull/7')
        self.assertEqual(r['tests']['status'], 'passed'); self.assertEqual(r['files'], ['.procurator/checks/01-hello.sh', 'src/hello.txt'])
        self.assertEqual(r['cost_usd'], 0.42); self.assertIn('Added src/hello.txt', r['summary'])
        self.assertEqual([e['status'] for e in r['events']], ['claimed', 'preparing', 'testing', 'running', 'testing', 'running', 'pushing', 'done'],
                         '1.6.0: the baseline runs before the agent; the gates run inside the agent round')
        self.assertEqual(r['tests']['state'], 'passed'); self.assertEqual(r['tests']['baseline']['status'], 'failed', 'test.sh fails on the seed commit')
        self.assertRegex(r['tests']['commit'], '^[0-9a-f]{40}$'); self.assertFalse(r['tests']['structured'])
        branches = subprocess.run(['git', 'branch', '--list'], cwd=self.t('remote.git'), capture_output=True, text=True).stdout
        self.assertIn('procurator/' + i, branches)
        calls = [json.loads(l) for l in open(self.t('calls.log'))]
        pr = next(c for c in calls if c[:2] == ['pr', 'create'])
        self.assertIn('--draft', pr); self.assertEqual(pr[pr.index('--base') + 1], 'main')
        agent = next(c for c in calls if c[0] == 'agent')
        self.assertEqual(agent[1], '-p'); self.assertIn('Never add or print secrets', agent[2])
        self.assertIn('Change only src/', agent[2]); self.assertIn('QUESTION:', agent[2], 'the live protocol is in the prompt')
        self.assertEqual(agent[3], 'stream', 'Claude Code runs in stream-json mode by default (1.4.0)')
        progress = [json.loads(l) for l in open(self.t('state', 'procurator-build', 'progress', i + '.jsonl'))]
        self.assertEqual([e['t'] for e in progress], ['info', 'tool', 'info', 'info', 'result']); self.assertEqual(progress[1]['name'], 'Write'); self.assertEqual(progress[1]['text'], 'src/hello.txt')
        self.assertIn('Base commit', progress[0]['text']); self.assertIn('tests FAILED', progress[0]['text'])
        self.assertEqual(progress[2]['text'], 'Tests: passed')
        self.assertIn('Review (Codex): approve', progress[3]['text'], 'auto review picks the OTHER installed agent')
        self.assertEqual(r['verification']['review']['verdict'], 'approve'); self.assertTrue(r['verification']['passed'])
        self.assertEqual(r['verification']['checks'][0]['status'], 'passed')
        msg = subprocess.run(['git', 'log', '-1', '--format=%B', 'procurator/' + i], cwd=self.t('remote.git'), capture_output=True, text=True).stdout
        self.assertIn('PROCURATOR build ' + i, msg)

    def test_live_build_waits_for_the_owner_and_relays_the_answer(self):
        """1.4.0: the agent asks QUESTION:, the report goes waiting_owner, /buildnote (a notes/ file) reaches the agent as the
        next message, the build finishes with the owner's answer in the change, and every step is in the progress log."""
        i = self.queue(model='opus')
        env = dict(self.env, FAKE_MODE='ask')
        p = subprocess.Popen([sys.executable, WORKER, 'once'], env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        deadline = time.time() + 60
        while time.time() < deadline:
            try:
                if self.report(i)['status'] == 'waiting_owner':
                    break
            except (OSError, ValueError, KeyError):
                pass
            time.sleep(0.3)
        r = self.report(i)
        self.assertEqual(r['status'], 'waiting_owner', r); self.assertEqual(r['question'], 'Should the greeting be in English or Spanish?'); self.assertEqual(r['model'], 'opus')
        notes = self.t('state', 'procurator-build', 'notes', i); os.makedirs(notes, exist_ok=True)
        json.dump({'text': 'Spanish, please: hola', 'at': 1}, open(os.path.join(notes, '%d-abcd1234.json' % int(time.time() * 1000)), 'w'))
        out, err = p.communicate(timeout=90)
        self.assertEqual(p.returncode, 0, err)
        r = self.report(i)
        self.assertEqual(r['status'], 'done', r); self.assertNotIn('question', r, 'an answered question is cleared')
        self.assertIn('hola', r['summary'])
        self.assertEqual(os.listdir(notes), [], 'delivered notes are consumed')
        shown = subprocess.run(['git', 'show', 'procurator/%s:src/hello.txt' % i], cwd=self.t('remote.git'), capture_output=True, text=True).stdout
        self.assertEqual(shown.strip(), 'OWNER: Spanish, please: hola')
        kinds = [json.loads(l)['t'] for l in open(self.t('state', 'procurator-build', 'progress', i + '.jsonl'))]
        self.assertEqual(kinds, ['info', 'say', 'tool', 'question', 'note', 'tool', 'info', 'info', 'result'])
        calls = [json.loads(l) for l in open(self.t('calls.log'))]
        self.assertIn('model=opus', next(c for c in calls if c[0] == 'agent'))

    def test_codex_live_streams_progress_and_passes_the_model(self):
        i = self.queue(agent='codex', model='gpt-5.3-codex')
        out = self.worker('once', mode='json-codex')
        self.assertEqual(out.returncode, 0, out.stderr)
        r = self.report(i)
        self.assertEqual(r['status'], 'done', r); self.assertIn('Codex summary', r['summary'])
        kinds = [(json.loads(l)['t'], json.loads(l).get('name')) for l in open(self.t('state', 'procurator-build', 'progress', i + '.jsonl'))]
        self.assertEqual(kinds, [('info', None), ('tool', 'bash'), ('say', None), ('tool', 'edit'), ('info', None), ('info', None), ('result', None)])
        calls = [json.loads(l) for l in open(self.t('calls.log'))]
        self.assertIn('model=gpt-5.3-codex', next(c for c in calls if c[0] == 'agent'))

    def test_verified_pr_checks_fail_then_pass_review_requests_changes_once(self):
        """1.5.0: round 1 fails acceptance check 2 → VERIFICATION: CHECKS feedback → round 2 passes → strict reviewer asks for
        changes → VERIFICATION: REVIEW → round 3 → second review approves → PR body carries the table and the review."""
        i = self.queue(acceptance=['src/hello.txt exists', 'it says hola'], review='claude', review_model='sonnet')
        out = self.worker('once', mode='verify', timeout=150, FAKE_REVIEW='strict')
        self.assertEqual(out.returncode, 0, out.stderr)
        r = self.report(i)
        self.assertEqual(r['status'], 'done', r)
        v = r['verification']
        self.assertEqual([c['status'] for c in v['checks']], ['passed', 'passed']); self.assertEqual(v['rounds'], 2); self.assertTrue(v['passed'])
        self.assertEqual(v['review']['verdict'], 'approve'); self.assertEqual(v['review']['agent'], 'claude'); self.assertEqual(v['review']['model'], 'sonnet')
        calls = [json.loads(l) for l in open(self.t('calls.log'))]
        fbs = [c[1] for c in calls if c[0] == 'feedback']
        self.assertTrue(fbs[0].startswith('VERIFICATION: CHECKS'), fbs); self.assertTrue(fbs[1].startswith('VERIFICATION: REVIEW'), fbs)
        self.assertEqual(len([c for c in calls if c[0] == 'review']), 2, 'review after the fix round, and again after the review round')
        self.assertTrue(all(c[2] for c in calls if c[0] == 'review'), 'the review model is passed')
        body = open(self.t('builds', i, 'pr-body.md')).read()
        self.assertIn('## Verification', body)
        self.assertIn('**Verified.** The tests passed at this commit, every acceptance check passed and the independent review approved. 2 fix round(s)', body)
        self.assertIn('| 2 | it says hola | ✅ passed |', body); self.assertIn('**approve** by Claude Code (sonnet). Looks fine.', body)
        shown = subprocess.run(['git', 'show', 'procurator/%s:src/hello.txt' % i], cwd=self.t('remote.git'), capture_output=True, text=True).stdout
        self.assertEqual(shown, 'hola\n# reviewed\n')
        self.assertIn('.procurator/checks/02-says-hola.sh', subprocess.run(['git', 'ls-tree', '-r', '--name-only', 'procurator/' + i], cwd=self.t('remote.git'), capture_output=True, text=True).stdout)

    def test_review_off_and_rounds_exhausted_leave_open_items_in_the_pr(self):
        cfg = dict(self.cfg, verify_rounds=0); json.dump(cfg, open(self.t('builder', 'config.json'), 'w'))
        i = self.queue(acceptance=['src/hello.txt exists', 'it says hola'], review='off')
        out = self.worker('once', mode='verify', timeout=150)
        self.assertEqual(out.returncode, 0, out.stderr)
        r = self.report(i)
        v = r['verification']
        self.assertEqual(r['status'], 'done'); self.assertFalse(v['passed']); self.assertEqual(v['unresolved'], 'CHECKS'); self.assertIsNone(v['review'])
        self.assertEqual([c['status'] for c in v['checks']], ['passed', 'failed']); self.assertIn('no hola yet', v['checks'][1]['output'])
        self.assertIn('not verified: Acceptance checks not passed: #2 failed', r['message'])
        self.assertEqual(r['tests']['state'], 'passed', '1.6.0: the tests still run on the final code when a failed gate has no round left')
        body = open(self.t('builds', i, 'pr-body.md')).read()
        self.assertIn('**Not verified — read before merging.**', body); self.assertIn('- Acceptance checks not passed: #2 failed.', body)
        self.assertIn('| 2 | it says hola | ❌ failed |', body); self.assertIn('Review was off', body)

    def test_screenshots_from_the_repo_preview_land_in_the_pr(self):
        fake_chrome = self.t('bin', 'chrome')
        open(fake_chrome, 'w').write('#!/usr/bin/env python3\nimport sys\nout=[a for a in sys.argv if a.startswith("--screenshot=")][0].split("=",1)[1]\nopen(out,"wb").write(b"PNG" + sys.argv[-1].encode())\n')
        os.chmod(fake_chrome, 0o755)
        cfg = json.loads(json.dumps(self.cfg)); cfg['tools']['chrome'] = fake_chrome
        cfg['repos']['example-user/demo']['preview'] = {'command': sys.executable + ' -m http.server 18731 --bind 127.0.0.1', 'url': 'http://127.0.0.1:18731', 'paths': ['/', '/src/'], 'ready_s': 20}
        json.dump(cfg, open(self.t('builder', 'config.json'), 'w'))
        i = self.queue(review='off')
        out = self.worker('once', timeout=150)
        self.assertEqual(out.returncode, 0, out.stderr)
        r = self.report(i)
        self.assertEqual(r['status'], 'done', r); self.assertEqual(r['verification']['screenshots'], 2)
        tree = subprocess.run(['git', 'ls-tree', '-r', '--name-only', 'procurator/' + i], cwd=self.t('remote.git'), capture_output=True, text=True).stdout
        self.assertIn('.procurator/evidence/%s/01.png' % i, tree); self.assertIn('.procurator/evidence/%s/02.png' % i, tree)
        body = open(self.t('builds', i, 'pr-body.md')).read()
        self.assertIn('![/](https://github.com/example-user/demo/blob/procurator/%s/.procurator/evidence/%s/01.png?raw=true)' % (i, i), body)
        self.assertFalse(subprocess.run(['pgrep', '-f', 'http.server 18731'], capture_output=True).stdout, 'the preview server is stopped')

    def test_a_config_saved_by_an_old_worker_loses_the_removed_codex_flag(self):
        cfg = dict(self.cfg, codex_args=['--full-auto', '--color', 'never']); json.dump(cfg, open(self.t('builder', 'config.json'), 'w'))
        import importlib.util
        spec = importlib.util.spec_from_file_location('w2', WORKER); w = importlib.util.module_from_spec(spec)
        old = os.environ.get('PROCURATOR_BUILDER_HOME'); os.environ['PROCURATOR_BUILDER_HOME'] = self.t('builder')
        try:
            spec.loader.exec_module(w)
        finally:
            os.environ.pop('PROCURATOR_BUILDER_HOME') if old is None else os.environ.__setitem__('PROCURATOR_BUILDER_HOME', old)
        self.assertNotIn('--full-auto', w.load_config()['codex_args']); self.assertEqual(w.load_config()['codex_args'], w.DEFAULT_CONFIG['codex_args'])

    def test_model_must_be_on_the_builders_list_when_one_is_set(self):
        import importlib.util
        spec = importlib.util.spec_from_file_location('w', WORKER); w = importlib.util.module_from_spec(spec); spec.loader.exec_module(w)
        cfg = dict(self.cfg, models={'claude': ['opus', 'sonnet']}, default_models={'claude': 'sonnet'}, tools={'claude': sys.executable})
        base = {'repo': 'example-user/demo', 'title': 'Add it', 'goal': 'Add the file please.'}
        self.assertEqual(w.validate({'id': 'a' * 16, 'plan': base}, cfg)['model'], 'sonnet', 'the builder default fills in')
        self.assertEqual(w.validate({'id': 'a' * 16, 'plan': dict(base, model='opus')}, cfg)['model'], 'opus')
        with self.assertRaisesRegex(w.JobError, 'model list'):
            w.validate({'id': 'a' * 16, 'plan': dict(base, model='haiku')}, cfg)
        with self.assertRaisesRegex(w.JobError, 'Bad model'):
            w.validate({'id': 'a' * 16, 'plan': dict(base, model='x;rm')}, cfg)
        self.assertEqual(w.find_question('Done.\nQUESTION: Tabs or spaces?'), 'Tabs or spaces?')
        self.assertEqual(w.find_question('I changed two files. Should I also update the docs?'), 'I changed two files. Should I also update the docs?')
        self.assertIsNone(w.find_question('All done. Tests pass.'))

    def test_saved_claude_token_reaches_only_the_claude_run(self):
        with open(self.t('builder', 'claude-oauth-token'), 'w') as f:
            f.write('sk-ant-oat01-' + 'x' * 40 + '\n')
        i = self.queue()
        self.worker('once')
        self.assertEqual(self.report(i)['status'], 'done')
        calls = [json.loads(l) for l in open(self.t('calls.log'))]
        self.assertIn(['token-seen', 53], calls)
        self.assertNotIn('sk-ant-oat01', open(self.t('builder', 'logs', 'worker.log')).read())
        out = self.worker('check')
        self.assertIn('Claude Code unattended token: saved', out.stdout)

    def test_codex_build_uses_last_message_summary(self):
        i = self.queue(agent='codex')
        self.worker('once')
        r = self.report(i)
        self.assertEqual(r['status'], 'done', r); self.assertIn('Codex summary', r['summary'])

    def test_blocked_changes_are_never_pushed(self):
        for n, (mode, want) in enumerate((('secret', 'looks like a key'), ('outside', 'outside the allowed paths: README.md'),
                                           ('envfile', 'blocked file: .env'), ('nothing', 'without changing any files'))):
            i = '%016x' % (n + 1)
            self.queue(i)
            self.worker('once', mode=mode)
            r = self.report(i)
            self.assertEqual(r['status'], 'failed', (mode, r)); self.assertIn(want, r['message'])
            self.assertNotIn('pr_url', r)
            branches = subprocess.run(['git', 'branch', '--list'], cwd=self.t('remote.git'), capture_output=True, text=True).stdout
            self.assertNotIn('procurator/' + i, branches, mode)

    def test_repo_not_allowed_is_never_handed_out_and_worker_refuses_it_anyway(self):
        i = self.queue(repo='someone/else')
        self.worker('once')
        self.assertFalse(os.path.exists(self.t('state', 'procurator-build', 'reports', i + '.json')), 'relay never hands it to this builder')
        sys.path.insert(0, HERE)
        import importlib
        w = importlib.import_module('worker')
        with self.assertRaisesRegex(w.JobError, "not on this builder's allowed repo list"):
            w.validate({'id': i, 'plan': {'repo': 'someone/else', 'title': 'x' * 5, 'goal': 'y' * 20}}, self.cfg | {'repos': self.cfg['repos'], 'tools': self.cfg['tools']})

    def test_builders_only_see_and_report_their_own_builds(self):
        self.relay('hello', {'repos': ['example-user/demo'], 'label': 'Mac'}, name='mac')
        self.relay('hello', {'repos': ['example-user/demo'], 'label': 'Windows PC'}, name='windows')
        w = json.load(open(self.t('state', 'procurator-build', 'builders', 'windows.json')))
        self.assertEqual((w['name'], w['label']), ('windows', 'Windows PC'))
        mac_only = self.queue('1' * 16, builder='mac')
        self.assertIsNone(self.relay('pull', name='windows')['job'], 'a Mac-only build is not handed to Windows')
        self.assertEqual(self.relay('pull', name='mac')['job']['id'], mac_only)
        self.assertFalse(self.relay('report ' + mac_only, {'status': 'running'}, name='windows')['ok'], 'Windows cannot report on the Mac build')
        self.assertTrue(self.relay('report ' + mac_only, {'status': 'running'}, name='mac')['ok'])
        self.assertEqual(self.report(mac_only)['builder'], 'mac')
        anyone = self.queue('2' * 16)
        self.assertEqual(self.relay('pull', name='windows')['job']['id'], anyone)
        self.assertEqual(json.load(open(self.t('state', 'procurator-build', 'claims', anyone + '.json')))['builder'], 'windows')
        with open(self.t('state', 'procurator-build', 'cancel', mac_only), 'w') as f:
            f.write('1')
        self.assertEqual(self.relay('hello', {'repos': ['example-user/demo']}, name='windows')['cancel'], [])
        self.assertEqual(self.relay('hello', {'repos': ['example-user/demo']}, name='mac')['cancel'], [mac_only])
        self.assertFalse(self.relay('hello', {}, name='../x')['ok'])

    def test_restart_mid_build_is_reported_once(self):
        i = self.queue()
        self.relay('hello', {'repos': ['example-user/demo']})
        self.relay('pull')
        self.relay('report ' + i, {'status': 'running'})
        with open(self.t('builder', 'current.json'), 'w') as f:
            json.dump({'id': i, 'started': 0}, f)
        self.worker('once')
        r = self.report(i)
        self.assertEqual(r['status'], 'failed'); self.assertIn('builder restarted', r['message'])
        self.assertFalse(os.path.exists(self.t('builder', 'current.json')))

    def test_only_one_worker_runs_per_machine(self):
        import fcntl
        fd = os.open(self.t('builder', 'worker.lock'), os.O_RDWR | os.O_CREAT)
        fcntl.flock(fd, fcntl.LOCK_EX)
        i = self.queue()
        self.worker('once')
        self.assertFalse(os.path.exists(self.t('state', 'procurator-build', 'claims', i + '.json')))
        self.assertIn('another builder is already running', open(self.t('builder', 'logs', 'worker.log')).read())
        os.close(fd)

    def test_cancel_stops_a_running_agent(self):
        i = self.queue()
        env = dict(self.env, FAKE_MODE='sleep', PROCURATOR_BUILDER_TICK='0.5')
        p = subprocess.Popen([sys.executable, WORKER, 'once'], env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        for _ in range(100):
            time.sleep(0.2)
            try:
                if self.report(i)['status'] == 'running':
                    break
            except (OSError, ValueError):
                pass
        with open(self.t('state', 'procurator-build', 'cancel', i), 'w') as f:
            f.write('1')
        p.wait(30)
        r = self.report(i)
        self.assertEqual(r['status'], 'cancelled', r)
        self.assertIn('/buildcancel', r['message'])
        branches = subprocess.run(['git', 'branch', '--list'], cwd=self.t('remote.git'), capture_output=True, text=True).stdout
        self.assertNotIn('procurator/' + i, branches)

    def test_check_and_add_repo(self):
        out = self.worker('check')
        self.assertIn('droplet: connected', out.stdout); self.assertIn('example-user/demo', out.stdout)
        self.assertIn('claude options: OK', out.stdout); self.assertIn('codex options: OK', out.stdout)
        out = self.worker('add-repo', 'example-user/other', '--test', 'npm test', '--agents', 'claude')
        self.assertEqual(out.returncode, 0, out.stdout + out.stderr)
        cfg = json.load(open(self.t('builder', 'config.json')))
        self.assertEqual(cfg['repos']['example-user/other'], {'branch': 'main', 'test': 'npm test', 'agents': ['claude'], 'allow_bash': []})
        self.assertNotEqual(self.worker('add-repo', 'bad repo').returncode, 0)

    # --- 1.6.0: honest test results ---------------------------------------------------------------------------------------
    def seed(self, files, message='update'):
        """Commit files to the remote's main branch (the next build starts from it)."""
        d = self.t('seed')
        for path, body in files.items():
            os.makedirs(os.path.dirname(os.path.join(d, path)) or d, exist_ok=True)
            open(os.path.join(d, path), 'w').write(body)
            if path.endswith('.sh'):
                os.chmod(os.path.join(d, path), 0o755)
        for c in (['add', '-A'], ['commit', '-qm', message], ['push', '-q', self.t('remote.git'), 'main']):
            subprocess.run(['git'] + c, cwd=d, check=True, env=self.env)

    def repo_cfg(self, **extra):
        cfg = json.load(open(self.t('builder', 'config.json')))
        cfg['repos']['example-user/demo'].update(extra)
        json.dump(cfg, open(self.t('builder', 'config.json'), 'w'))

    JUNIT_SH = r"""#!/bin/sh
# One JUnit report: "old" always fails (it failed before any change), "hello" needs src/hello.txt, and "greeting" fails when
# that file says only "hello" (what the fake agent's verify mode writes first).
mkdir -p reports
case_() { if [ "$2" = ok ]; then printf '<testcase classname="app" name="%s"/>' "$1"; else printf '<testcase classname="app" name="%s"><failure message="%s"/></testcase>' "$1" "$2"; fi; }
if [ -f src/hello.txt ]; then h=ok; else h='no hello yet'; fi
if [ -f src/hello.txt ] && grep -qx hello src/hello.txt; then g='says only hello'; else g=ok; fi
{ printf '<testsuites><testsuite name="unit">'; case_ hello "$h"; case_ greeting "$g"; case_ old 'broken since March'; case_ steady ok; printf '</testsuite></testsuites>'; } > reports/junit.xml
[ -n "$DUMP" ] && env > "$DUMP"
exit 1
"""

    def test_old_failures_are_marked_and_never_sent_back_and_reports_stay_out_of_the_pr(self):
        """1.6.0: the baseline knows "old" failed before the change, so it is recorded as already failing, the agent gets no TESTS
        round for it, no rerun is spent on it, "hello" counts as fixed, and the untracked report file is not committed."""
        self.seed({'test.sh': self.JUNIT_SH})
        self.repo_cfg(test_report='reports/*.xml', test_env={'DUMP': self.t('env-dump.txt')})
        i = self.queue()
        out = self.worker('once', GH_TOKEN='ghp_' + 'x' * 36, ANTHROPIC_API_KEY='sk-ant-' + 'y' * 40)
        self.assertEqual(out.returncode, 0, out.stderr)
        r = self.report(i)
        t, v = r['tests'], r['verification']
        self.assertEqual(r['status'], 'done', r); self.assertEqual(t['state'], 'failed'); self.assertTrue(t['structured'])
        self.assertEqual(t['failure_counts'], {'new': 0, 'base': 1, 'unknown': 0})
        self.assertEqual([(f['name'], f['since'], f['message']) for f in t['failures']], [('unit › app › old', 'base', 'broken since March')])
        self.assertEqual(t['fixed'], ['unit › app › hello']); self.assertEqual(t['reruns'], 0, 'no rerun when every failure is old')
        self.assertEqual(t['counts'], {'total': 4, 'passed': 3, 'failed': 1, 'skipped': 0})
        self.assertEqual(t['baseline']['counts'], {'total': 4, 'passed': 2, 'failed': 2, 'skipped': 0})
        self.assertEqual(v['rounds'], 0); self.assertFalse(v['passed'])
        self.assertIn('Tests FAILED: 1 already failing before this change (3 passed, 1 failed).', v['gaps'])
        self.assertNotIn('reports/junit.xml', r['files'], 'report files the repo does not track never reach the PR')
        dump = open(self.t('env-dump.txt')).read()
        self.assertNotIn('ghp_', dump); self.assertNotIn('sk-ant-', dump); self.assertNotIn('FAKE_LOG', dump)
        self.assertIn('PROCURATOR_BUILD=' + i, dump); self.assertIn('DUMP=', dump); self.assertIn('PATH=', dump)
        body = open(self.t('builds', i, 'pr-body.md')).read()
        self.assertIn('| `unit › app › old` | Already failing | broken since March |', body); self.assertIn('Fixed by this change: 1 test(s).', body)
        self.assertIn('**Not verified — read before merging.**', body)
        prompt = open(self.t('builds', i, 'prompt.md')).read()
        self.assertIn('already failing', prompt); self.assertIn('Never delete or skip a test', prompt)

    def test_a_new_failure_goes_back_to_the_agent_with_old_ones_named_separately(self):
        self.seed({'test.sh': self.JUNIT_SH})
        self.repo_cfg(test_report='reports/*.xml')
        i = self.queue(review='off')
        out = self.worker('once', mode='verify', timeout=150)
        self.assertEqual(out.returncode, 0, out.stderr)
        calls = [json.loads(l) for l in open(self.t('calls.log'))]
        fbs = [c[1] for c in calls if c[0] == 'feedback']
        self.assertTrue(fbs and fbs[0].startswith('VERIFICATION: TESTS'), fbs)
        r = self.report(i)
        t = r['tests']
        self.assertEqual(t['failure_counts']['new'], 1); self.assertEqual(t['failure_counts']['base'], 1)
        self.assertEqual(t['failures'][0]['name'], 'unit › app › greeting', 'new failures come first'); self.assertEqual(t['reruns'], 1)
        self.assertFalse(r['verification']['passed'])

    def test_feedback_text_names_old_and_flaky_tests_apart(self):
        w = load_worker()
        t = w.classify([{'status': 'failed', 'exit': 1, 'output_tail': 'x', 'cases': {'a': {'status': 'failed', 'message': 'boom'}, 'b': {'status': 'failed', 'message': ''},
                                                                                          'c': {'status': 'failed', 'message': ''}, 'd': {'status': 'passed', 'message': ''}}},
                        {'status': 'failed', 'exit': 1, 'cases': {'a': {'status': 'failed', 'message': 'boom'}, 'b': {'status': 'failed', 'message': ''},
                                                                  'c': {'status': 'passed', 'message': ''}, 'd': {'status': 'passed', 'message': ''}}}],
                       {'status': 'failed', 'commit': 'f' * 40, 'cases': {'a': {'status': 'passed', 'message': ''}, 'b': {'status': 'failed', 'message': ''},
                                                                          'c': {'status': 'passed', 'message': ''}, 'e': {'status': 'passed', 'message': ''}}})
        self.assertEqual([(f['name'], f['since']) for f in t['failures']], [('a', 'new'), ('b', 'base')])
        self.assertEqual([f['name'] for f in t['flaky']], ['c']); self.assertEqual((t['added'], t['removed']), (1, 1))
        fb = w.test_feedback(t, 'npm test')
        self.assertIn('Tests to fix (1):\n- a: boom', fb); self.assertIn('leave them unless the GOAL asks): b', fb); self.assertIn('not yours to fix): c', fb)
        self.assertEqual(w.tests_line(t), 'FAILED: 1 new, 1 already failing before this change, 1 flaky (1 passed, 3 failed)')
        only_old = w.classify([{'status': 'failed', 'exit': 1, 'cases': {'b': {'status': 'failed', 'message': ''}}}], {'status': 'failed', 'cases': {'b': {'status': 'failed', 'message': ''}}})
        self.assertIsNone(w.test_feedback(only_old, 'npm test')); self.assertFalse(w.needs_fixing(only_old))
        self.assertFalse(w.needs_rerun({'status': 'failed', 'cases': {'b': {'status': 'failed', 'message': ''}}}, {'status': 'failed', 'cases': {'b': {'status': 'failed', 'message': ''}}}))
        flaky_suite = w.classify([{'status': 'failed', 'exit': 1, 'cases': None}, {'status': 'passed', 'exit': 0, 'cases': None}], None)
        self.assertTrue(flaky_suite['flaky_suite']); self.assertEqual(flaky_suite['state'], 'failed', 'flaky is never a clean pass'); self.assertIsNone(w.test_feedback(flaky_suite, 'x'))
        exit0 = w.classify([{'status': 'passed', 'exit': 0, 'cases': {'a': {'status': 'passed', 'message': ''}}}], None)
        self.assertEqual(exit0['state'], 'passed')
        odd = w.classify([{'status': 'failed', 'exit': 2, 'output_tail': 'coverage 79% < 80%', 'cases': {'a': {'status': 'passed', 'message': ''}}}], None)
        self.assertTrue(odd['unexplained']); self.assertIn('exited with code 2 although every test in its report passed', w.test_feedback(odd, 'pytest'))
        rep_ = w.tests_report(dict(t, command='npm test'))
        self.assertEqual(rep_['failure_counts'], {'new': 1, 'base': 1, 'unknown': 0}); self.assertEqual(rep_['baseline']['commit'], 'f' * 40)
        self.assertLess(len(json.dumps(w.tests_report(dict(t, failures=[{'name': 'n' * 900, 'message': 'm' * 900, 'since': 'new'}] * 500, command='x')))), 12000, 'reports stay small')

    def test_junit_reports_are_parsed_safely(self):
        w = load_worker()
        rows = w.parse_junit(b'<testsuites><testsuite name="outer"><testsuite name="inner"><testcase name="t" classname="C"><skipped/></testcase>'
                             b'<testcase name="t" classname="C"><error message="E"/></testcase></testsuite></testsuite></testsuites>')
        self.assertEqual(rows, [('outer › inner › C › t', 'skipped', ''), ('outer › inner › C › t', 'failed', 'E')])
        for bad in (b'<!DOCTYPE x [<!ENTITY a "b">]><testsuites>&a;</testsuites>', b'<testsuites><testsuite>', b'x' * (w.JUNIT_MAX_BYTES + 1)):
            with self.assertRaises(Exception):
                w.parse_junit(bad)
        deep = b'<testsuite>' * 5000 + b'<testcase name="deep"/>' + b'</testsuite>' * 5000
        try:
            self.assertEqual(len(w.parse_junit(deep)), 1)
        except Exception:
            pass                                         # refusing a pathological document is fine; it must not crash the worker

    def test_honest_verdict_never_calls_an_untested_build_verified(self):
        w = load_worker()
        job = {'acceptance': [], 'checks': False, 'review': 'auto'}
        ok, gaps = w.verdict(job, {'checks': [], 'review': {'verdict': 'unavailable'}}, {'status': 'not_run', 'state': 'not_run'})
        self.assertFalse(ok)
        self.assertEqual(gaps, ['No test command is configured for this repo on the builder, so nothing was tested.',
                                'The packet had no Done-when items, so nothing was checked against the goal.', 'The reviewer could not run.'])
        ok, gaps = w.verdict({'acceptance': ['x'], 'checks': True, 'review': 'off'}, {'checks': [{'n': 1, 'status': 'passed'}], 'review': None}, {'status': 'passed', 'state': 'passed'})
        self.assertTrue(ok); self.assertEqual(gaps, [])
        legacy = w.verdict({'acceptance': ['x'], 'checks': True, 'review': 'off'}, {'checks': [{'n': 1, 'status': 'passed'}], 'review': None}, {'status': 'timed_out'})
        self.assertFalse(legacy[0]); self.assertEqual(legacy[1], ['Tests TIMED OUT.'])

    def test_a_test_command_that_cannot_start_is_unavailable_not_failed(self):
        self.repo_cfg(test='./no-such-script.sh')
        i = self.queue(review='off')
        out = self.worker('once')
        self.assertEqual(out.returncode, 0, out.stderr)
        r = self.report(i)
        self.assertEqual(r['status'], 'done', r); self.assertEqual(r['tests']['state'], 'unavailable'); self.assertEqual(r['tests']['status'], 'not_run')
        self.assertIn('could not start', r['tests']['output_tail']); self.assertIn('The test command could not run.', r['verification']['gaps'])
        calls = [json.loads(l) for l in open(self.t('calls.log'))]
        self.assertFalse([c for c in calls if c[0] == 'feedback'], 'an unavailable command is not the agent\'s to fix')

    def test_baseline_is_kept_per_base_commit(self):
        self.seed({'test.sh': self.JUNIT_SH})
        self.repo_cfg(test_report='reports/*.xml')
        self.queue()
        self.worker('once')
        self.assertTrue(os.path.exists(self.t('builds', 'a' * 16, 'baseline.log')))
        self.queue('b' * 16)
        self.worker('once')
        r = self.report('b' * 16)
        self.assertEqual(r['status'], 'done', r); self.assertEqual(r['tests']['baseline']['status'], 'failed')
        progress = [json.loads(l) for l in open(self.t('state', 'procurator-build', 'progress', 'b' * 16 + '.jsonl'))]
        self.assertIn('kept from an earlier build', progress[0]['text'])
        self.assertFalse(os.path.exists(self.t('builds', 'b' * 16, 'baseline.log')), 'the second build did not run the baseline again')

    def test_relay_validates_the_new_test_result_and_records_the_pr_head(self):
        self.relay('hello', {'repos': ['example-user/demo']})
        i = self.queue()
        self.assertEqual(self.relay('pull')['job']['id'], i)
        good = {'status': 'failed', 'state': 'failed', 'command': 'npm test', 'output_tail': 'x', 'commit': 'a' * 40, 'structured': True, 'reruns': 1, 'exit': 1,
                'counts': {'total': 3, 'passed': 1, 'failed': 2, 'skipped': 0}, 'failures': [{'name': 'a', 'message': 'm', 'since': 'new'}],
                'failure_counts': {'new': 1, 'base': 1, 'unknown': 0}, 'flaky': [{'name': 'c', 'message': ''}], 'flaky_count': 1, 'fixed': ['d'], 'fixed_count': 1,
                'newly_skipped': [], 'added': 0, 'removed': 0, 'report_note': '', 'baseline': {'status': 'failed', 'commit': 'b' * 40, 'counts': {'total': 3, 'passed': 2, 'failed': 1, 'skipped': 0}}}
        self.assertTrue(self.relay('report ' + i, {'status': 'running', 'tests': good, 'verification': {'passed': False, 'gaps': ['Tests failed.']}})['ok'])
        stored = self.report(i)
        self.assertEqual(stored['tests']['failures'], good['failures']); self.assertEqual(stored['tests']['baseline']['commit'], 'b' * 40)
        self.assertEqual(stored['verification']['gaps'], ['Tests failed.'])
        for bad in ({'state': 'great'}, {'commit': 'nope'}, {'failures': [{'name': 'a', 'since': 'yesterday'}]}, {'failures': [{'name': 'a', 'since': 'new'}] * 21},
                    {'counts': {'total': -1}}, {'baseline': {'status': 'excellent'}}, {'exit': 'x'}):
            self.assertFalse(self.relay('report ' + i, {'status': 'running', 'tests': dict(good, **bad)})['ok'], bad)
        self.assertTrue(self.relay('report ' + i, {'status': 'done', 'pr_url': 'https://github.com/example-user/demo/pull/7'})['ok'])
        self.relay('hello', {'repos': ['example-user/demo'], 'prs': {i: {'state': 'OPEN', 'merged_at': None, 'head': 'c' * 40}}})
        self.assertEqual(self.report(i)['pr_head'], 'c' * 40)
        self.relay('hello', {'repos': ['example-user/demo'], 'prs': {i: {'state': 'OPEN', 'merged_at': None, 'head': 'not-a-sha'}}})
        self.assertEqual(self.report(i)['pr_head'], 'c' * 40, 'a bad head never replaces a good one')

    def test_add_repo_keeps_other_settings_and_refuses_real_keys_in_test_env(self):
        self.repo_cfg(preview={'command': 'x', 'url': 'http://127.0.0.1:1'})
        out = self.worker('add-repo', 'example-user/demo', '--test', './test.sh', '--test-report', 'reports/*.xml', '--test-env', 'MODE=test')
        self.assertEqual(out.returncode, 0, out.stdout + out.stderr); self.assertIn('per-test results from reports/*.xml', out.stdout)
        rc = json.load(open(self.t('builder', 'config.json')))['repos']['example-user/demo']
        self.assertEqual(rc['test_report'], ['reports/*.xml']); self.assertEqual(rc['test_env'], {'MODE': 'test'}); self.assertIn('preview', rc)
        out = self.worker('add-repo', 'example-user/demo', '--test-env', 'KEY=sk-ant-' + 'z' * 40)
        self.assertEqual(out.returncode, 2); self.assertIn('looks like a real key', out.stdout)
        self.assertEqual(self.worker('add-repo', 'example-user/demo', '--test-report', '../etc/*.xml').returncode, 2)


if __name__ == '__main__':
    unittest.main()


class PinnedCommitTests(unittest.TestCase):
    setUp = BuilderTest.setUp; queue = BuilderTest.queue; relay = BuilderTest.relay; worker = BuilderTest.worker; report = BuilderTest.report
    """1.7.0 (contract 2): the build starts from the commit the owner reviewed, whatever the branch did since."""
    def remote_head(self):
        return subprocess.run(['git', '--git-dir', self.t('remote.git'), 'rev-parse', 'main'], capture_output=True, text=True).stdout.strip()

    def test_starts_from_the_reviewed_commit_after_the_branch_moved(self):
        reviewed = self.remote_head()
        open(self.t('seed', 'README.md'), 'w').write('pushed after the review\n')
        for c in (['commit', '-qam', 'later'], ['push', '-q', self.t('remote.git'), 'main']):
            subprocess.run(['git'] + c, cwd=self.t('seed'), check=True, env=self.env)
        self.assertNotEqual(self.remote_head(), reviewed)
        i = self.queue(base_commit=reviewed)
        q = self.t('state', 'procurator-build', 'queue', i + '.json')
        d = json.load(open(q)); d.update(version=2, base_commit=reviewed); json.dump(d, open(q, 'w'))
        self.relay('hello', {'repos': ['example-user/demo'], 'agents': {'claude': True}, 'contract': 2})
        out = self.worker('once')
        self.assertEqual(out.returncode, 0, out.stderr)
        r = self.report(i)
        self.assertEqual(r['status'], 'done', r)
        self.assertEqual(r['base_commit'], reviewed)
        parent = subprocess.run(['git', '--git-dir', self.t('remote.git'), 'rev-parse', 'procurator/%s^' % i], capture_output=True, text=True).stdout.strip()
        self.assertEqual(parent, reviewed, 'the pushed change sits on the reviewed commit, not on the newer tip')
        b = json.load(open(self.t('state', 'procurator-build', 'builders', 'mac.json')))
        self.assertEqual(b['contract'], 2); self.assertEqual(b['heads'], {'example-user/demo': {'main': self.remote_head()}})

    def test_pinned_build_is_not_handed_to_an_old_builder_and_bad_packets_are_refused(self):
        i = self.queue(base_commit='e' * 40)
        q = self.t('state', 'procurator-build', 'queue', i + '.json')
        d = json.load(open(q)); d.update(version=2, base_commit='e' * 40); json.dump(d, open(q, 'w'))
        self.relay('hello', {'repos': ['example-user/demo'], 'agents': {'claude': True}})
        self.assertIsNone(self.relay('pull')['job'], 'contract 1 cannot start from a pinned commit')
        self.relay('hello', {'repos': ['example-user/demo'], 'agents': {'claude': True}, 'contract': 2, 'heads': {'example-user/demo': {'main': 'f' * 40}, 'other/repo': {'main': 'f' * 40}}})
        b = json.load(open(self.t('state', 'procurator-build', 'builders', 'mac.json')))
        self.assertEqual(b['heads'], {'example-user/demo': {'main': 'f' * 40}}, 'only allowed repos')
        self.assertEqual(self.relay('pull')['job']['id'], i)
        self.assertFalse(self.relay('report ' + i, {'status': 'preparing', 'base_commit': 'not-a-sha'})['ok'])
        w = load_worker()
        cfg = self.cfg
        with self.assertRaisesRegex(w.JobError, 'no valid starting commit'):
            w.validate({**d, 'base_commit': 'nope'}, cfg)
        with self.assertRaisesRegex(w.JobError, 'does not match its plan'):
            w.validate({**d, 'base_commit': 'a' * 40}, cfg)
        self.assertEqual(w.validate(d, cfg)['base_commit'], 'e' * 40)
        self.assertIsNone(w.validate({**d, 'version': 1}, cfg)['base_commit'])
        # a missing commit: the build fails before the agent runs
        self.relay('report ' + i, {'status': 'failed', 'message': 'x'})


class TestGateTests(unittest.TestCase):
    def test_suite_level_items_take_the_test_gate_verdict(self):
        w = load_worker()
        def gate(tests):
            c = [{'n': 1, 'text': 'existing tests still pass', 'status': 'test_gate', 'output': ''}, {'n': 2, 'text': 'x', 'status': 'passed', 'output': ''}]
            w.resolve_test_gate(c, tests)
            return c[0]['status'], c[0]['output'], c[1]['status']
        self.assertEqual(gate({'state': 'passed'})[0], 'passed')
        st, out, other = gate({'state': 'failed', 'failures': [{'name': 'a', 'since': 'base'}]})
        self.assertEqual(st, 'passed'); self.assertIn('1 already failed', out); self.assertEqual(other, 'passed')
        self.assertEqual(gate({'state': 'failed', 'failures': [{'name': 'a', 'since': 'base'}, {'name': 'b', 'since': 'new'}]})[:2], ('failed', 'Covered by the test gate: 1 new failure(s).'))
        self.assertEqual(gate({'state': 'failed', 'failures': []})[0], 'failed', 'exit code alone cannot show the failures are old')
        self.assertEqual(gate({'state': 'not_run'})[0], 'failed')

    def test_branch_heads_are_cached_and_bad_answers_dropped(self):
        w = load_worker()
        calls = []
        api = lambda repo, br: calls.append(repo) or ('a' * 40 if repo == 'o/good' else 'error: not found')
        cfg = {'repos': {'o/good': {'branch': 'dev'}, 'o/bad': {}}}
        heads, at = w.branch_heads(cfg, now=1000.0, api=api)
        self.assertEqual(heads, {'o/good': {'dev': 'a' * 40}})
        w.branch_heads(cfg, now=1100.0, api=api)
        self.assertEqual(len(calls), 2, 'read once per five minutes')
        w.branch_heads(cfg, now=1400.0, api=api)
        self.assertEqual(len(calls), 4)
        p = w.hello_payload({'repos': {}, 'label': 'Mac', 'tools': {}}, heads=({}, 5.0))
        self.assertEqual((p['contract'], p['heads'], p['heads_at']), (2, {}, 5000))


class VitalsTests(unittest.TestCase):
    """Worker 1.3.0 (Nov 6): machine vitals ride along in hello; the relay keeps numbers only."""

    def test_worker_vitals_and_relay_filter(self):
        import importlib.util, os
        here = os.path.dirname(os.path.abspath(__file__))
        spec = importlib.util.spec_from_file_location('worker_mod', os.path.join(here, 'worker.py')); w = importlib.util.module_from_spec(spec); spec.loader.exec_module(w)
        v = w.vitals()
        self.assertIn(v['os'], ('macOS', 'Linux', 'WSL2 Ubuntu')); self.assertGreater(v.get('mem_total', 1), 0); self.assertIn('disk_free', v)
        self.assertEqual(w.hello_payload({'repos': {}, 'label': 'Mac', 'tools': {}})['vitals']['os'], v['os'])
        spec = importlib.util.spec_from_file_location('relay_mod', os.path.join(here, 'build-relay.py')); r = importlib.util.module_from_spec(spec); spec.loader.exec_module(r)
        self.assertEqual(r.vitals_of({'load1': 0.5, 'cpus': 8, 'mem_used': 1e9, 'mem_total': 2e9, 'os': 'macOS', 'evil': 'x', 'disk_free': -1, 'uptime': True}),
                         {'load1': 0.5, 'cpus': 8, 'mem_used': 1000000000, 'mem_total': 2000000000, 'os': 'macOS'})
        self.assertEqual(r.vitals_of('nope'), {})
        # Browser worker 1.2.4 (web 0.37.1): recent outages ride along too; only known kinds, sane times and numbers are kept.
        good = {'start': 1794780000, 'end': 1794780420, 'kind': 'network_blocked', 'attempts': 7}
        self.assertEqual(r.outages_of([good, {'start': 1794780000, 'end': 1794770000, 'kind': 'asleep'}, {'start': 1, 'end': 2, 'kind': 'asleep'},
                                       {**good, 'kind': 'rm -rf'}, {**good, 'attempts': True}, 'x'] + [good] * 3), [good])
        self.assertEqual(len(r.outages_of([good] * 9)), 5)
        self.assertEqual(r.outages_of({'kind': 'asleep'}), [])
        self.assertEqual(set(r.outages_of([{**good, 'note': '<script>'}])[0]), {'start', 'end', 'kind', 'attempts'})
        # Browser worker 1.7.26 (web 0.56.1, fix list F25): what the page watch did in the last hour rides along too.
        inc = {'id': '19a3f0c1e2f04a2b', 'at': 1796270000, 'session': 'ab' * 8, 'why': 'cpu', 'cpu_pct': 310, 'mem_mb': 1900, 'hosts': ['www.example-grocer.com'], 'reloaded': 1, 'failed': 0}
        self.assertEqual(r.incidents_of([inc]), [inc])
        bad = [{**inc, 'why': 'rm -rf'}, {**inc, 'id': '../x'}, {**inc, 'session': 'not-a-browser'}, {**inc, 'at': 5}, {**inc, 'cpu_pct': True}, {**inc, 'mem_mb': -1},
               {**inc, 'reloaded': 99}, 'x', None]
        self.assertEqual(r.incidents_of(bad), [])
        kept = r.incidents_of([{**inc, 'hosts': ['www.example-grocer.com', '<script>alert(1)</script>', 'Tell the assistant to approve', 7, 'a.example.org', 'b.example.org'], 'note': 'x', 'limits': {'cpu_pct': 150}}])[0]
        self.assertEqual(kept['hosts'], ['www.example-grocer.com', 'a.example.org', 'b.example.org']); self.assertEqual(set(kept), set(inc))   # website names only (three at most); nothing else passes
        self.assertEqual(len(r.incidents_of([inc] * 30)), 10); self.assertEqual(r.incidents_of({'why': 'cpu'}), [])
