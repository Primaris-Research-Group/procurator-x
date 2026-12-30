"""End-to-end tests: droplet relay + builder worker (Mac or WSL) with a fake gh and fake coding agents and a local git remote.
Run: python3 -m unittest -q  (from integrations/builder). No network, no real Claude/Codex/GitHub."""
import json, os, re, subprocess, sys, tempfile, textwrap, threading, time, unittest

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
if a[:1] == ['api'] and '/branches/' in a[1]:          # 1.8.0: is the default branch protected?
    print(os.environ.get('FAKE_PROTECTED', 'true')); sys.exit(0)
if a[:1] == ['api'] and '/contents/.github/workflows' in a[1]:
    wf = os.environ.get('FAKE_WORKFLOW')
    if not wf: sys.stderr.write('gh: Not Found (HTTP 404)'); sys.exit(1)
    if a[a.index('--jq') + 1] == '.[].path': print('.github/workflows/deploy.yml'); sys.exit(0)
    import base64; print(base64.b64encode(wf.encode()).decode()); sys.exit(0)
if a[:1] == ['api'] and os.environ.get('FAKE_CI') and ('/check-runs?' in a[1] or '/actions/' in ' '.join(a)):   # 1.8.10: GitHub's own checks
    ci, here = os.environ['FAKE_CI'], os.path.dirname(log)
    rerun = os.path.join(here, 'ci-rerun')
    if a[1:3] == ['-X', 'POST']:
        if ci == 'no-rerun': sys.stderr.write('gh: Resource not accessible (HTTP 403)'); sys.exit(1)
        open(rerun, 'w').write('1'); sys.exit(0)
    if a[1].endswith('/logs'):
        if a[1].endswith('/jobs/4/logs'):               # the base commit's failure in 'base-other': another test than the candidate's
            print('2026-12-26T10:00:00.0000000Z FAIL: test_old (test_ci.Ci)\n2026-12-26T10:00:00.0000000Z ' + '-' * 70 + '\n2026-12-26T10:00:00.0000000Z AssertionError: old\n2026-12-26T10:00:00.0000000Z Ran 3 tests in 0.1s\n2026-12-26T10:00:00.0000000Z FAILED (failures=1)'); sys.exit(0)
        print('2026-12-26T10:00:00.0000000Z ' + '=' * 70 + '\n2026-12-26T10:00:00.0000000Z FAIL: test_bye (test_ci.Ci)\n2026-12-26T10:00:00.0000000Z ' + '-' * 70 +
              '\n2026-12-26T10:00:00.0000000Z Traceback (most recent call last):\n2026-12-26T10:00:00.0000000Z AssertionError: src/bye.txt is missing\n'
              '2026-12-26T10:00:00.0000000Z \n2026-12-26T10:00:00.0000000Z ' + '-' * 70 + '\n2026-12-26T10:00:00.0000000Z Ran 3 tests in 0.1s\n2026-12-26T10:00:00.0000000Z \n2026-12-26T10:00:00.0000000Z FAILED (failures=1)'); sys.exit(0)
    sha = a[1].split('/commits/')[1].split('/')[0] if '/commits/' in a[1] else ''
    git = lambda *x: subprocess.run(['git', '--git-dir', os.environ['FAKE_REMOTE']] + list(x), capture_output=True, text=True)
    start, good = git('rev-parse', 'main').stdout.strip() == sha, git('cat-file', '-e', sha + ':src/bye.txt').returncode == 0
    row = lambda i, name, end, status='completed', app='github-actions', suite=1: {'id': i, 'name': name, 'status': status, 'conclusion': end, 'app': {'slug': app},
                                                                                   'check_suite': {'id': suite}, 'head_sha': sha}
    rows = [row(1, 'lint', 'success')]
    if ci in ('other-app', 'other-app-never'):         # 1.8.11 (T8): another app reports a check of the same name, and it is green
        rows += [row(2, 'full suite', 'success' if start or (good and ci == 'other-app') else 'failure'), row(9, 'full suite', 'success', app='ci-b', suite=2)]
    if ci == 'base-other':                             # a check that fails on the base too, but there for another test (see /logs below)
        rows.append(row(4 if start else 5, 'old check', 'failure'))
    if ci in ('real', 'no-rerun'): rows.append(row(2, 'full suite', 'success' if start or good else 'failure'))
    if ci == 'never': rows.append(row(2, 'full suite', 'success' if start else 'failure'))
    if ci == 'flaky': rows += [row(3, 'windows', 'success')] if start else [row(2, 'windows', 'failure')] + ([row(3, 'windows', 'success')] if os.path.exists(rerun) else [])
    if ci == 'slow': rows.append(row(2, 'full suite', None, 'in_progress'))
    if ci == 'base': rows.append(row(2, 'old check', 'failure'))      # it failed before the run touched anything
    print(json.dumps({'total_count': len(rows), 'check_runs': rows})); sys.exit(0)
if a[:2] == ['pr', 'create']:
    repo = a[a.index('--repo') + 1]
    prs = os.path.join(os.path.dirname(log), 'prs.json')   # X-LAB packet 02: what is open, for the lookup below
    seen = json.load(open(prs)) if os.path.exists(prs) else {}
    seen[a[a.index('--head') + 1]] = 'https://github.com/%s/pull/7' % repo
    json.dump(seen, open(prs, 'w'))
    print('https://github.com/%s/pull/7' % repo); sys.exit(0)
if a[:1] == ['api'] and len(a) > 3 and a[1:3] == ['-X', 'GET'] and a[3].endswith('/pulls'):   # packet 02: a PR open for a branch
    prs = os.path.join(os.path.dirname(log), 'prs.json')
    seen = json.load(open(prs)) if os.path.exists(prs) else {}
    head = [x for x in a if x.startswith('head=')][0].split(':', 1)[1]
    print(seen.get(head, '')); sys.exit(0)
if a[:1] == ['api'] and ('/check-runs?' in a[1] or '/actions/' in a[1]):   # FAKE_CI is not set: this sign-in may not read checks
    sys.stderr.write('gh: Not Found (HTTP 404)'); sys.exit(1)
sys.exit(3)
'''

FAKE_AGENT = r'''#!/usr/bin/env python3
import json, os, sys, time
mode = os.environ.get('FAKE_MODE', 'ok')
if '--version' in sys.argv: print('fake 1.0'); sys.exit(0)
if '--help' in sys.argv: print('--permission-mode --disallowedTools --allowedTools -p --output-format --sandbox --color -C --output-last-message'); sys.exit(0)
if os.environ.get('CLAUDE_CODE_OAUTH_TOKEN'): open(os.environ['FAKE_LOG'], 'a').write(json.dumps(['token-seen', len(os.environ['CLAUDE_CODE_OAUTH_TOKEN'])]) + '\n')
if os.environ.get('ANTHROPIC_API_KEY'): open(os.environ['FAKE_LOG'], 'a').write(json.dumps(['apikey-seen']) + '\n')
stream = '--input-format' in sys.argv            # Claude Code live mode (1.4.0): the prompt arrives on stdin
if ('--permission-mode' in sys.argv and 'default' in sys.argv) or 'read-only' in sys.argv:   # 1.5.0: this run is the REVIEWER
    open(os.environ['FAKE_LOG'], 'a').write(json.dumps(['review', os.path.basename(sys.argv[0]), '-m' in sys.argv or '--model' in sys.argv]) + '\n')
    n = len([l for l in open(os.environ['FAKE_LOG']) if l.startswith('["review"')])
    verdict = {'verdict': 'request_changes' if (os.environ.get('FAKE_REVIEW') == 'strict' and n == 1) else 'approve',
               'summary': 'Looks fine.' if n > 1 or os.environ.get('FAKE_REVIEW') != 'strict' else 'Add a trailing comment.', 'issues': [] if n > 1 or os.environ.get('FAKE_REVIEW') != 'strict' else [{'severity': 'low', 'file': 'src/hello.txt', 'text': 'Mark it reviewed.'}]}
    if os.environ.get('FAKE_REVIEW') == 'reads':      # 1.8.11: it asks for changes only when the fault is in what it was given
        said = ' '.join(sys.argv); hit = 'PLANTED' in said
        open(os.environ['FAKE_LOG'], 'a').write(json.dumps(['review-saw', [x for x in ('THIS IS PART', 'WAS READ IN') if x in said], hit]) + '\n')
        verdict = {'verdict': 'request_changes' if hit else 'approve', 'summary': 'A fault.' if hit else 'Read it.', 'issues': [{'severity': 'high', 'file': 'src/big.txt', 'text': 'It says PLANTED.'}] if hit else []}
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
PROMPT = ' '.join(sys.argv)
def checks_dir():                                  # S08: the folder the worker's prompt names for this build's checks
    import re
    m = re.search(r'(\.procurator/checks/[a-f0-9]{16})/<NN>', PROMPT)
    d = m.group(1) if m else '.procurator/checks'
    os.makedirs(d, exist_ok=True)
    return d
def write_check():                                 # 1.5.0: the acceptance check for "src/hello.txt exists"
    open(checks_dir() + '/01-hello.sh', 'w').write('#!/bin/sh\ntest -f src/hello.txt || { echo missing; exit 1; }\n')
argv_log = ['agent'] + sys.argv[1:4]
if stream:
    prompt = read_user()
    PROMPT = prompt
    argv_log = ['agent', '-p', prompt, 'stream']
if '-m' in sys.argv: argv_log.append('model=' + sys.argv[sys.argv.index('-m') + 1])
if '--model' in sys.argv: argv_log.append('model=' + sys.argv[sys.argv.index('--model') + 1])
if '--continue' in sys.argv: argv_log.append('continue')
open(os.environ['FAKE_LOG'], 'a').write(json.dumps(argv_log) + '\n')
if mode == 'limit' and stream and '--continue' not in sys.argv:   # 1.8.0: the plan's usage limit stops the first session
    emit({'type': 'result', 'subtype': 'error_during_execution', 'is_error': True, 'result': 'Claude AI usage limit reached|%d' % int(time.time() + 2)})
    read_user()
if mode == 'limit': mode = 'ok'
if mode == 'sleep': time.sleep(60)
if mode == 'ask' and stream:
    emit({'type': 'assistant', 'message': {'content': [{'type': 'text', 'text': 'Looking at the repo.'}, {'type': 'tool_use', 'name': 'Read', 'input': {'file_path': 'README.md'}}]}})
    result('QUESTION: Should the greeting be in English or Spanish?')
    answer = read_user()                           # the owner's note, relayed as "OWNER: …"
    emit({'type': 'assistant', 'message': {'content': [{'type': 'tool_use', 'name': 'Write', 'input': {'file_path': 'src/hello.txt'}}]}})
    os.makedirs('src', exist_ok=True); open('src/hello.txt', 'w').write(answer + '\n'); write_check()
    result('Wrote src/hello.txt as the owner asked: ' + answer)
    read_user()                                    # EOF: PROCURATOR closed stdin
if mode == 'late-note' and stream:                 # 1.8.3: done, and then the owner writes while PROCURATOR checks the work
    os.makedirs('src', exist_ok=True); open('src/hello.txt', 'w').write('hello\n'); write_check()
    result('First version.')
    note = read_user()
    open('src/hello.txt', 'w').write(note + '\n')
    result('Changed it: ' + note)
    read_user(); sys.exit(0)
if mode == 'verify' and stream:
    # round 1: the file but a failing check; PROCURATOR's VERIFICATION message makes round 2 fix it
    os.makedirs('src', exist_ok=True); d = checks_dir()
    open('src/hello.txt', 'w').write('hello\n')
    open(d + '/01-hello-exists.sh', 'w').write('#!/bin/sh\ntest -f src/hello.txt || { echo missing; exit 1; }\n')
    open(d + '/02-says-hola.sh', 'w').write('#!/bin/sh\ngrep -q hola src/hello.txt || { echo "no hola yet"; exit 1; }\n')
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
if mode in ('codex-ask', 'codex-note'):              # 1.8.3: Codex asks at the end of a round, or works while the owner writes
    os.makedirs('src', exist_ok=True); write_check()
    if 'resume' in sys.argv:
        open('src/hello.txt', 'w').write(sys.argv[-1] + '\n'); said = 'Did as the owner said: ' + sys.argv[-1]
    else:
        open('src/hello.txt', 'w').write('first round\n')
        said = 'QUESTION: English or Spanish?' if mode == 'codex-ask' else 'First round done.'
        if mode == 'codex-note': time.sleep(9)       # long enough for a report in the middle of the round
    emit({'type': 'item.completed', 'item': {'type': 'agent_message', 'text': said}})
    open(sys.argv[sys.argv.index('--output-last-message') + 1], 'w').write(said)
    sys.exit(0)
if mode == 'json-codex':
    emit({'type': 'item.started', 'item': {'type': 'command_execution', 'command': 'ls src'}})
    emit({'type': 'item.completed', 'item': {'type': 'agent_message', 'text': 'Adding the file now.'}})
    os.makedirs('src', exist_ok=True); open('src/hello.txt', 'w').write('hello from codex\n'); write_check()
    emit({'type': 'item.completed', 'item': {'type': 'file_change', 'changes': [{'path': 'src/hello.txt'}]}})
if mode == 'ok':
    os.makedirs('src', exist_ok=True); open('src/hello.txt', 'w').write('hello from the agent\n'); write_check()
if mode == 'accent':
    os.makedirs('src', exist_ok=True); open('src/hello.txt', 'w').write('hello from the agent\n'); write_check(); open('src/gu\u00eda.md', 'w').write('hola\n')
if mode in ('big', 'hidden', 'hidden-key'):        # 1.8.11: a fault far down a big change, or in a file git was told to call binary
    os.makedirs('src', exist_ok=True); open('src/hello.txt', 'w').write('hello from the agent\n'); write_check()
    if mode == 'big': open('src/big.txt', 'w').write(''.join('line %05d of a long file\n' % i for i in range(6000)) + 'PLANTED\n')
    else:
        open('src/.gitattributes', 'w').write('*.txt -diff\n')
        open('src/big.txt', 'w').write('PLANTED\n' if mode == 'hidden' else 'key = "sk-ant-' + 'A' * 40 + '"\n')
if mode == 'newgoal':                              # S08: a different goal; its own check 01 fails until the goal holds
    os.makedirs('src', exist_ok=True); open('src/hello.txt', 'w').write('hello from the agent\n')
    open(checks_dir() + '/01-z-says-bonjour.sh', 'w').write('#!/bin/sh\ngrep -q bonjour src/hello.txt || { echo "no bonjour"; exit 1; }\n')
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

    def python_project(self, tracked=None):
        """A Python project without a .gitignore, whose tests leave __pycache__ behind (Dec 23: the first real builds)."""
        t = self.t
        os.makedirs(t('seed', 'tests'))
        open(t('seed', 'src', 'calc.py'), 'w').write('def add(a, b):\n    return a + b\n')
        open(t('seed', 'tests', 'test_calc.py'), 'w').write("import sys, unittest\nsys.path.insert(0, 'src')\nimport calc\n\n\nclass T(unittest.TestCase):\n    def test_add(self):\n        self.assertEqual(calc.add(2, 3), 5)\n")
        if tracked:
            open(t('seed', 'src', 'kept.pyc'), 'w').write(tracked)
        for c in (['add', '-A'], ['commit', '-qm', 'python'], ['push', '-q', t('remote.git'), 'main']):
            subprocess.run(['git'] + c, cwd=t('seed'), check=True, env=self.env)
        self.cfg['repos']['example-user/demo']['test'] = sys.executable + ' -m unittest discover -s tests'
        json.dump(self.cfg, open(t('builder', 'config.json'), 'w'))
        self.env.pop('PYTHONDONTWRITEBYTECODE', None)
        self.env['GIT_CONFIG_GLOBAL'] = os.devnull                # no ignore list of this computer's owner

    def test_python_caches_are_no_part_of_a_change(self):
        """1.8.2: the tests' own __pycache__ was staged: it went into the pull request, and outside the allowed paths it blocked the build."""
        self.python_project(tracked='a tracked file')
        i = self.queue()                                       # only src/ is allowed; running the tests writes tests/__pycache__/
        out = self.worker('once')
        r = self.report(i)
        self.assertEqual((r['status'], r.get('message', '')[:20] if r['status'] == 'failed' else ''), ('done', ''), out.stdout[-800:] + out.stderr[-800:])
        self.assertEqual(r['files'], ['.procurator/checks/%s/01-hello.sh' % i, 'src/hello.txt'])
        ls = subprocess.run(['git', '--git-dir', self.t('remote.git'), 'ls-tree', '-r', '--name-only', 'procurator/' + i], capture_output=True, text=True).stdout.split()
        self.assertEqual([f for f in ls if f.endswith('.pyc')], ['src/kept.pyc'], 'a cache file the project itself tracks is left alone')

    def test_a_cache_the_agent_left_never_stands_in_for_its_source(self):
        with tempfile.TemporaryDirectory() as d:
            subprocess.run(['git', 'init', '-q', d], check=True)
            os.makedirs(os.path.join(d, 'a', '__pycache__')); os.makedirs(os.path.join(d, 'b', '__pycache__'))
            for f in ('a/__pycache__/x.cpython-312.pyc', 'b/__pycache__/y.pyo', 'b/__pycache__/notes.txt', 'top.pyc', 'a/x.py'):
                open(os.path.join(d, f), 'w').write('x')
            open(os.path.join(d, '.gitignore'), 'w').write('__pycache__/\n')
            sys.path.insert(0, HERE)
            import worker as W
            self.assertEqual(W.drop_python_caches(d), 3, 'ignored ones too')
            left = sorted(os.path.relpath(os.path.join(r, f), d) for r, _, fs in os.walk(d) for f in fs if '.git' + os.sep not in os.path.join(r, f))
            self.assertEqual(left, ['.gitignore', 'a/x.py', 'b/__pycache__/notes.txt'])
            self.assertFalse(os.path.exists(os.path.join(d, 'a', '__pycache__')))
            self.assertEqual(W.drop_python_caches(os.path.join(d, 'nowhere')), 0)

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
        self.assertEqual(r['tests']['status'], 'passed'); self.assertEqual(r['files'], ['.procurator/checks/%s/01-hello.sh' % i, 'src/hello.txt'])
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
        self.assertIn('what you then choose is your assumption, not their decision', agent[2])
        self.assertIn('leave it at that and do not mention it', agent[2], '1.8.3: a check script the session may not run is no news for the owner')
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
        self.assertIn('.procurator/checks/%s/02-says-hola.sh' % i, subprocess.run(['git', 'ls-tree', '-r', '--name-only', 'procurator/' + i], cwd=self.t('remote.git'), capture_output=True, text=True).stdout)
        # S08: the pull request names which script answered which item, by its digest (Core's relay keeps only the outcome)
        self.assertRegex(body, r'Acceptance scripts \(this build only, `\.procurator/checks/%s/`, worker %s\): #1 `01-hello-exists\.sh` sha256 [0-9a-f]{12}; '
                               r'#2 `02-says-hola\.sh` sha256 [0-9a-f]{12}\.' % (i, re.escape(load_worker().VERSION)))

    def test_a_fault_at_the_end_of_a_big_change_is_found(self):
        """1.8.11: 150,000 characters with the fault in the last line. Until then the review approved what it had not read."""
        for i, agent in (('a' * 16, 'claude'), ('b' * 16, 'codex')):
            with self.subTest(agent):
                if os.path.exists(self.t('calls.log')): os.remove(self.t('calls.log'))
                self.queue(i, review=agent)
                out = self.worker('once', mode='big', FAKE_REVIEW='reads')
                self.assertEqual(out.returncode, 0, out.stderr[-2000:])
                v = self.report(i)['verification']
                self.assertEqual(v['review']['verdict'], 'request_changes', v); self.assertFalse(v['passed'])
                saw = [json.loads(l) for l in open(self.t('calls.log')) if l.startswith('["review-saw"')]
                self.assertEqual([s[2] for s in saw[:3]], [False, False, True], 'the third part has it'); self.assertEqual(saw[0][1], ['THIS IS PART'])

    def test_a_file_that_git_was_told_to_call_binary_is_reviewed_and_searched_for_keys(self):
        i = self.queue('a' * 16, review='claude')
        self.worker('once', mode='hidden', FAKE_REVIEW='reads')
        self.assertEqual(self.report(i)['verification']['review']['verdict'], 'request_changes')
        i = self.queue('b' * 16, review='off')
        self.worker('once', mode='hidden-key')
        r = self.report(i)
        self.assertEqual(r['status'], 'failed'); self.assertIn('a line that looks like a key or token was added', r['message'])

    def relay_that(self, body):
        """The real relay behind a script that can refuse or be away."""
        with open(self.t('relay.py'), 'w') as f:
            f.write("import json, os, subprocess, sys\ndata = sys.stdin.read(); d = json.loads(data or '{}'); say = sys.argv[3:]\n" + body +
                    "\nr = subprocess.run([sys.executable, %r] + sys.argv[1:], input=data, text=True)\nsys.exit(r.returncode)\n" % RELAY)
        self.cfg['relay'][1] = self.t('relay.py')
        with open(self.t('builder', 'config.json'), 'w') as f:
            json.dump(self.cfg, f)

    def test_a_result_that_did_not_arrive_is_sent_again(self):
        """1.8.11: the server was being updated in the minute the build ended. The result was a line in the builder's log and nothing else."""
        self.relay_that("if say[0] == 'report' and d.get('status') == 'done' and os.path.exists(%r): sys.exit(255)" % self.t('away'))
        open(self.t('away'), 'w').close()
        i = self.queue(review='off')
        self.worker('once')
        self.assertNotEqual(self.report(i)['status'], 'done'); self.assertEqual(os.listdir(self.t('builder', 'unsent')), [i + '.json'])
        os.remove(self.t('away'))
        self.worker('once')
        r = self.report(i)
        self.assertEqual((r['status'], r['pr_url']), ('done', 'https://github.com/example-user/demo/pull/7')); self.assertTrue(r['verification']['passed'])
        self.assertEqual(os.listdir(self.t('builder', 'unsent')), [])

    def test_a_result_the_server_refuses_arrives_without_its_details(self):
        self.relay_that("if say[0] == 'report' and d.get('status') == 'done' and 'verification' in d: print(json.dumps({'ok': False, 'error': 'verification.review.verdict invalid'})); sys.exit(0)")
        i = self.queue(review='off')
        self.worker('once')
        r = self.report(i)
        self.assertEqual((r['status'], r['pr_url']), ('done', 'https://github.com/example-user/demo/pull/7'))
        self.assertIn('The server refused the full report (verification.review.verdict invalid)', r['message'])
        self.assertEqual(os.listdir(self.t('builder', 'unsent')), [])

    def test_a_file_name_with_an_accent_is_inside_its_folder(self):
        """1.8.11: git wrote docs/gu\u00eda.md as "docs/gu\\303\\255a.md", quotes and all, which is in no allowed folder."""
        i = self.queue(paths=['src/'])
        self.worker('once', mode='accent')
        r = self.report(i)
        self.assertEqual(r['status'], 'done', r); self.assertIn('src/gu\u00eda.md', r['files'])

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

    def seed_old_check(self):
        """A check left on the default branch by an earlier build, for another goal, that always passes (the S08 probe)."""
        work = self.t('seedwork')
        subprocess.run(['git', 'clone', '-q', self.t('remote.git'), work], check=True, capture_output=True, env=self.env)
        os.makedirs(os.path.join(work, '.procurator', 'checks', 'b' * 16))
        old = '#!/bin/sh\necho "old goal holds"; exit 0\n'
        for rel in ('.procurator/checks/01-a-old-goal.sh', '.procurator/checks/%s/01-a-old-goal.sh' % ('b' * 16)):
            with open(os.path.join(work, rel), 'w') as f:
                f.write(old)
        for c in (['add', '-A'], ['commit', '-qm', 'an earlier build'], ['push', '-q', 'origin', 'main']):
            subprocess.run(['git'] + c, cwd=work, check=True, capture_output=True, env=self.env)
        return old

    def test_s08_an_older_check_with_the_same_number_cannot_pass_a_new_build(self):
        """S08: a prior 01-a that passes and this build's failing 01-z for a different goal: the old script never answers item 1,
        and the earlier build's scripts are left exactly as they were."""
        old = self.seed_old_check()
        cfg = dict(self.cfg, verify_rounds=0); json.dump(cfg, open(self.t('builder', 'config.json'), 'w'))
        i = self.queue(acceptance=['src/hello.txt says bonjour'], review='off')
        out = self.worker('once', mode='newgoal', timeout=150)
        self.assertEqual(out.returncode, 0, out.stderr)
        r = self.report(i)
        v = r['verification']
        self.assertEqual(r['status'], 'done', r)
        self.assertEqual([c['status'] for c in v['checks']], ['failed'], v['checks'])
        self.assertIn('no bonjour', v['checks'][0]['output'])
        body = open(self.t('builds', i, 'pr-body.md')).read()
        self.assertIn('#1 `01-z-says-bonjour.sh`', body); self.assertNotIn('01-a-old-goal', body)
        self.assertFalse(v['passed']); self.assertIn('Acceptance checks not passed: #1 failed.', v['gaps'])
        for rel in ('.procurator/checks/01-a-old-goal.sh', '.procurator/checks/%s/01-a-old-goal.sh' % ('b' * 16)):
            shown = subprocess.run(['git', 'show', 'procurator/%s:%s' % (i, rel)], cwd=self.t('remote.git'), capture_output=True, text=True).stdout
            self.assertEqual(shown, old, 'an earlier build\'s script is untouched: ' + rel)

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


class OwnerAnswersTests(unittest.TestCase):
    """1.8.3: what the agent asks reaches the owner, and what the owner writes reaches the agent. Not a subclass of BuilderTest, whose
    subclasses run all of its tests again."""
    setUp, queue, report = BuilderTest.setUp, BuilderTest.queue, BuilderTest.report

    def start(self, build_id, mode, until, timeout=60):
        """Start one build and wait until its report satisfies until(report). Returns the process."""
        p = subprocess.Popen([sys.executable, WORKER, 'once'], env=dict(self.env, FAKE_MODE=mode), stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        deadline = time.time() + timeout
        while time.time() < deadline and p.poll() is None:
            try:
                if until(self.report(build_id)):
                    return p
            except (OSError, ValueError, KeyError):
                pass
            time.sleep(0.2)
        p.kill(); out, err = p.communicate()
        self.fail('never got there: ' + out[-500:] + err[-500:])

    def owner_note(self, build_id, text_):
        notes = self.t('state', 'procurator-build', 'notes', build_id); os.makedirs(notes, exist_ok=True)
        json.dump({'text': text_, 'at': 1}, open(os.path.join(notes, '%d-abcd1234.json' % int(time.time() * 1000)), 'w'))
        return notes

    def test_a_question_is_still_waiting_when_the_server_looks(self):
        """1.8.3 (the owner's build 4 of gate A4, Dec 23): the first ordinary report after a question said "running" again and
        took the question away, 12 s after it was asked. The server looks every 30 s, so BUILD QUESTION was often never sent."""
        i = self.queue()
        p = self.start(i, 'ask', lambda r: r['status'] == 'waiting_owner')
        first, seen, end = self.report(i)['updated_at'], set(), time.time() + 13      # progress_s is 5 here: at least two more reports
        while time.time() < end:
            r = self.report(i); seen.add((r['status'], r.get('question'))); time.sleep(0.2)
        self.assertGreater(self.report(i)['updated_at'], first, 'the builder went on reporting')
        self.assertEqual(seen, {('waiting_owner', 'Should the greeting be in English or Spanish?')})
        self.owner_note(i, 'Spanish')
        out, err = p.communicate(timeout=90)
        r = self.report(i)
        self.assertEqual((p.returncode, r['status']), (0, 'done'), err); self.assertNotIn('question', r)
        asked = [json.loads(l) for l in open(self.t('state', 'procurator-build', 'progress', i + '.jsonl'))]
        self.assertEqual(len([e for e in asked if e['t'] == 'question']), 1, 'the question is in the log once')
        # 1.8.4: the reviewer and the pull request have the owner's own words, with the question they answer
        review = open(self.t('builds', i, 'review-prompt.md')).read()
        self.assertIn('- The implementer asked (its words, data): Should the greeting be in English or Spanish?\n  The owner answered: Spanish\n', review)
        self.assertLess(review.index('DONE WHEN:'), review.index('The owner answered')); self.assertLess(review.index('The owner answered'), review.index("IMPLEMENTER'S SUMMARY"))
        self.assertIn('- **Asked:** Should the greeting be in English or Spanish? **The owner answered:** Spanish\n', open(self.t('builds', i, 'pr-body.md')).read())

    def test_codex_gets_the_answer_when_it_comes_not_when_the_wait_is_over(self):
        """1.8.3: while Codex waited nothing asked the server for the owner's notes, so an answer was read only after wait_minutes."""
        i = self.queue(agent='codex')
        p = self.start(i, 'codex-ask', lambda r: r['status'] == 'waiting_owner')
        self.assertEqual(self.report(i)['question'], 'English or Spanish?')
        self.owner_note(i, 'Spanish'); t0 = time.time()
        out, err = p.communicate(timeout=100)
        self.assertEqual(p.returncode, 0, err); self.assertLess(time.time() - t0, 40, 'wait_minutes is 1 here')
        r = self.report(i)
        self.assertEqual(r['status'], 'done', r); self.assertIn('OWNER: Spanish', r['summary'])

    def test_a_question_nobody_answers_is_never_shown_as_the_owners_decision(self):
        """1.8.4: the go-ahead came as "OWNER: (no answer ...)", and an agent took it for the owner's word (gate A4, Dec 23)."""
        self.assertEqual(load_worker().DEFAULT_CONFIG['wait_minutes'], 60)
        for agent, mode in (('claude', 'ask'), ('codex', 'codex-ask')):
            i = self.queue(('e' if agent == 'claude' else 'f') * 16, agent=agent)       # wait_minutes is 1 here
            out = subprocess.run([sys.executable, WORKER, 'once'], capture_output=True, text=True, env=dict(self.env, FAKE_MODE=mode), timeout=150)
            r = self.report(i)
            self.assertEqual((out.returncode, r['status']), (0, 'done'), out.stderr)
            self.assertIn('PROCURATOR: the owner has not answered within 1 minutes.', r['summary'], agent); self.assertNotIn('OWNER:', r['summary'])
            self.assertIn('The owner did not answer in time.', open(self.t('builds', i, 'review-prompt.md')).read())
            body = open(self.t('builds', i, 'pr-body.md')).read()
            self.assertIn('**Not answered in time.** The agent used its own judgement; confirm its choice before merging.', body); self.assertNotIn('The owner answered', body)
            log = [json.loads(l) for l in open(self.t('state', 'procurator-build', 'progress', i + '.jsonl'))]
            self.assertEqual([e for e in log if e['t'] == 'note'], [], 'nothing the owner did not write is shown as theirs')

    def test_what_the_owner_writes_is_in_the_pull_request_without_keys(self):
        w = load_worker(); job = {'repo': 'a/b', 'base': 'main', 'agent': 'claude', 'label': 'Mac', 'goal': 'G', 'acceptance': [], 'model': '', 'test': '', 'paths': []}
        said = [{'q': None, 'a': 'use sk-ant-' + 'z' * 40 + '\nplease'}, {'q': 'Which port?', 'a': '8080'}]
        body = w.pr_body(job, 'a' * 16, 'S', {'status': 'not_run'}, said=said)
        self.assertIn('- **The owner wrote:** use [hidden: it looks like a key or token] please\n- **Asked:** Which port? **The owner answered:** 8080\n', body); self.assertNotIn('zzzz', body)
        self.assertNotIn('Decided during the build', w.pr_body(job, 'a' * 16, 'S', {'status': 'not_run'}))
        self.assertNotIn('WHAT THE OWNER SAID', w.review_prompt(job, 'S', '', {}))

    def test_a_note_that_comes_with_an_ordinary_report_is_not_lost(self):
        """1.8.3: the server hands a note over once, with the answer to any report. A report whose answer nobody read dropped it."""
        i = self.queue(agent='codex')
        p = self.start(i, 'codex-note', lambda r: r['status'] == 'running')
        notes = self.owner_note(i, 'Use Spanish')
        out, err = p.communicate(timeout=100)
        self.assertEqual(p.returncode, 0, err); self.assertEqual(os.listdir(notes), [])
        r = self.report(i)
        self.assertEqual(r['status'], 'done', r); self.assertIn('OWNER: Use Spanish', r['summary'])
        self.assertIn('note', [json.loads(l)['t'] for l in open(self.t('state', 'procurator-build', 'progress', i + '.jsonl'))])

    def test_a_note_written_during_the_checks_starts_another_round(self):
        self.cfg['repos']['example-user/demo']['test'] = 'sleep 2; ./test.sh'
        json.dump(self.cfg, open(self.t('builder', 'config.json'), 'w'))
        for agent, mode in (('claude', 'late-note'), ('codex', 'codex-note')):
            i = self.queue(('c' if agent == 'claude' else 'd') * 16, agent=agent)
            p = self.start(i, mode, lambda r: r['status'] == 'testing' and 'sleep 2' in r['message'] and 'base commit' not in r['message'])
            self.owner_note(i, 'Say hola')
            out, err = p.communicate(timeout=100)
            r = self.report(i)
            self.assertEqual((p.returncode, r['status']), (0, 'done'), err); self.assertIn('OWNER: Say hola', r['summary'], agent)
            shown = subprocess.run(['git', 'show', 'procurator/%s:src/hello.txt' % i], cwd=self.t('remote.git'), capture_output=True, text=True).stdout
            self.assertEqual(shown.strip(), 'OWNER: Say hola', 'what was tested again and pushed')
            self.assertEqual((r['verification']['checks'][0]['status'], r['verification']['review']['verdict']), ('passed', 'approve'))


if __name__ == '__main__':
    unittest.main()


class WholeReviewTests(unittest.TestCase):
    """1.8.11 (Dec 28 2026): the review reads the whole change. Until then it read the first 60,000 characters and its approval counted for all."""
    JOB = {'repo': 'example-user/demo', 'base': 'main', 'goal': 'G', 'acceptance': ['item one']}

    def setUp(self):
        self.W, self.seen = load_worker(), []

    def change(self, files, lines=1000, tail=''):
        return ''.join('diff --git a/%s b/%s\nindex 1..2 100644\n--- a/%s\n+++ b/%s\n@@ -0,0 +1,%d @@\n' % (f, f, f, f, lines) +
                       ''.join('+%s line %d\n' % (f, i) for i in range(lines)) for f in files) + tail

    def review(self, diff, answers=None, **kw):
        ok = {'verdict': 'approve', 'summary': 'Fine.', 'issues': []}

        def ask(prompt, what):
            self.seen.append((what, prompt))
            r = (answers or {}).get(what, ok)
            return json.loads(json.dumps(r(prompt) if callable(r) else r))
        return self.W.review_change(self.JOB, 'S', diff, {}, (), ask, **dict({'how': 'git diff abc HEAD'}, **kw))

    def test_the_parts_are_the_change_character_for_character(self):
        import random
        rnd = random.Random(28)
        for n in range(150):
            files = []
            for i in range(rnd.randint(0, 6)):
                f = rnd.choice(['src/a%d.py', 'docs/gu\u00eda-%d.md', 'web/m%d.min.js']) % i
                body = ''.join('@@ -%d +%d @@ def x\n' % (j, j) + ''.join(rnd.choice('+- ') + rnd.choice(['x', '\u2014', '\U0001f600', '\r', '\u2028', 'diff --git a/x b/x', '@@ -1 +1 @@']) * rnd.randint(0, 40) + '\n'
                                                                          for _ in range(rnd.randint(0, 30))) for j in range(rnd.randint(1, 5)))
                if rnd.random() < .2:
                    body += '+' + rnd.choice('ab\u2014') * rnd.randint(1000, 9000) + '\n'
                files.append('diff --git a/%s b/%s\n--- a/%s\n+++ b/%s\n%s' % (f, f, f, f, body))
            diff = ''.join(files) + rnd.choice(['', '\\ No newline at end of file'])
            size, nbytes = rnd.randint(200, 5000), rnd.randint(800, 9000)
            parts = self.W.split_change(diff, size, nbytes)
            self.assertEqual(''.join(p['raw'] for p in parts), diff, n)
            for p in parts:
                self.assertLessEqual(len(p['raw']), size); self.assertLessEqual(len(p['raw'].encode()), nbytes)
                self.assertTrue(p['text'].endswith(p['raw'])or p['raw'] in p['text'], 'a part shows all of its piece')
            self.assertEqual([f for p in parts for f in p['files'] if f not in diff], [])

    def test_small_files_stay_whole_and_a_big_one_says_that_it_goes_on(self):
        diff = self.change(['a.py', 'b.py']) + self.change(['big.py'], 5000) + self.change(['c.py'])
        parts = self.W.split_change(diff)
        self.assertGreater(len(diff), 60000); self.assertEqual(''.join(p['raw'] for p in parts), diff)
        self.assertEqual(parts[0]['files'][:2], ['a.py', 'b.py']); self.assertIn('c.py', parts[-1]['files'])
        for p in parts[1:]:
            if p['raw'].startswith('+big.py'):
                self.assertTrue(p['text'].startswith('(PROCURATOR: big.py goes on from the part before)\n@@ -0,0 +1,5000 @@\n+big.py line '), p['text'][:120])
        self.assertGreater(min(len(p['raw']) for p in parts[:-1]), 40000, 'the parts are filled')
        self.assertEqual(len(self.W.split_change(self.change(['a.py']))), 1)
        self.assertEqual(len(self.W.split_change('')), 1)

    def test_a_prompt_always_fits_in_one_argument(self):
        """60,000 characters of a text full of dashes are 180,000 bytes; Linux takes 131,072 in one argument, and the reviewer never started."""
        self.review('diff --git a/x.md b/x.md\n@@ -0,0 +1 @@\n' + '+\u2014\u2014\u2014\u2014\u2014\u2014\u2014\u2014\u2014\n' * 9000)
        self.assertGreater(len(self.seen), 2)
        for _, p in self.seen:
            subprocess.run(['true', p], check=True)

    def test_a_small_change_is_one_session_with_the_prompt_it_always_had(self):
        r = self.review(self.change(['a.py']))
        self.assertEqual([w for w, _ in self.seen], ['the change']); self.assertEqual(r, {'verdict': 'approve', 'summary': 'Fine.', 'issues': []})
        p = self.seen[0][1]
        self.assertIn('small enough to review', p); self.assertIn('+a.py line 999\n', p); self.assertNotIn('PART', p); self.assertNotIn('truncated', p)

    def test_every_part_is_read_and_a_fault_at_the_end_is_found(self):
        diff = self.change(['a.py', 'b.py', 'c.py'], 3000, '+PLANTED\n')
        bad = {'verdict': 'request_changes', 'summary': 'A fault.', 'issues': [{'severity': 'high', 'file': 'c.py', 'text': 'PLANTED'}]}
        n = len(self.W.split_change(diff))
        r = self.review(diff, {'part %d of %d' % (n, n): lambda p: bad if 'PLANTED' in p else self.fail('not shown')})
        self.assertEqual((r['verdict'], r['issues'], r['parts']), ('request_changes', bad['issues'], {'read': n, 'of': n}))
        self.assertEqual([w for w, _ in self.seen], ['part %d of %d' % (i, n) for i in range(1, n + 1)], 'every part, and no last look at a change that goes back')
        self.assertIn('Part %d: A fault.' % n, r['summary'])
        p = self.seen[1][1]
        self.assertIn('THIS IS PART 2 OF %d.' % n, p); self.assertIn('All files of the change: a.py, b.py, c.py', p); self.assertIn('`git diff abc HEAD -- <file>`', p); self.assertNotIn('small enough to review', p)

    def test_approved_parts_are_judged_as_a_whole(self):
        diff = self.change(['a.py', 'b.py', 'c.py'], 3000)
        r = self.review(diff, {'part 2 of 3': {'verdict': 'approve', 'summary': 'Renames load to open.', 'issues': [{'severity': 'low', 'file': 'b.py', 'text': 'a note'}]}})
        self.assertEqual(self.seen[-1][0], 'the whole'); self.assertEqual(r['verdict'], 'approve'); self.assertTrue(r['summary'].startswith('Read in 3 parts'))
        p = self.seen[-1][1]
        self.assertIn('Part 2: Renames load to open.', p); self.assertIn('- [low] b.py: a note', p); self.assertIn('DONE WHEN:\n1. item one', p); self.assertNotIn('```diff', p)
        self.assertEqual([i['text'] for i in r['issues']], ['a note'])
        self.seen.clear()
        r = self.review(diff, {'the whole': {'verdict': 'request_changes', 'summary': 'c.py still calls load.', 'issues': [{'severity': 'high', 'file': 'c.py', 'text': 'calls load'}]}})
        self.assertEqual((r['verdict'], [i['text'] for i in r['issues']]), ('request_changes', ['calls load']))

    def test_a_part_without_a_verdict_is_never_an_approval(self):
        diff = self.change(['a.py', 'b.py', 'c.py'], 3000)
        quiet = {'verdict': 'unclear', 'summary': 'Hm.', 'issues': []}
        for name, answers, asked in (('no verdict', {'part 2 of 3': quiet, 'part 2 of 3, again': quiet}, 4),
                                     ('nothing said', {'part 2 of 3': {'verdict': 'approve', 'summary': ' ', 'issues': []}, 'part 2 of 3, again': quiet}, 4),
                                     ('the last look', {'the whole': quiet, 'the whole, again': quiet}, 5)):
            with self.subTest(name):
                self.seen.clear()
                r = self.review(diff, answers)
                self.assertEqual(r['verdict'], 'incomplete', r); self.assertEqual(len(self.seen), asked); self.assertTrue(r['why'])
                ok, gaps = self.W.verdict({'acceptance': [], 'checks': False, 'review': 'auto'}, {'checks': [], 'review': r}, {'status': 'passed', 'state': 'passed'})
                self.assertFalse(ok); self.assertTrue(any('did not read the whole change' in g for g in gaps), gaps)
        self.assertEqual(self.review(diff, {'part 2 of 3': quiet})['verdict'], 'approve', 'asked once more, it answered')
        self.seen.clear()
        gone = {'verdict': 'unavailable', 'summary': 'The plan limit stopped the review.', 'issues': [], 'limit': True}
        r = self.review(diff, {'part 2 of 3': gone})
        self.assertEqual((r['verdict'], len(self.seen)), ('unavailable', 2), 'a reader that cannot run is not asked again and again')
        self.assertFalse(self.W.verdict({'acceptance': [], 'checks': False, 'review': 'auto'}, {'checks': [], 'review': {'verdict': 'odd', 'summary': '', 'issues': []}}, {'status': 'passed', 'state': 'passed'})[0])

    def test_the_server_takes_every_review_a_builder_can_send(self):
        with open(RELAY) as f:
            taken = re.search(r"rv\.get\('verdict'\) not in \(([^)]*)\)", f.read()).group(1)
        for v in ('approve', 'request_changes', 'unclear', 'unavailable', 'incomplete'):
            self.assertIn("'%s'" % self.W.review_to_send({'verdict': v, 'summary': 'S', 'issues': [], 'agent': 'claude', 'model': 'opus', 'parts': {}, 'why': 'x'})['verdict'], taken)
        self.assertIsNone(self.W.review_to_send(None))

    def test_a_change_beyond_the_limit_is_not_read_and_says_so(self):
        r = self.review(self.change(['a.py', 'lock.json', 'c.py'], 3000), most=2)
        self.assertEqual((r['verdict'], r['retry'], self.seen), ('incomplete', False, [])); self.assertRegex(r['summary'], r'[\d,]+ characters, 3 parts, and this builder reads at most 2 \(biggest: lock.json ')
        r = self.review('x', note='git could not show the whole change (exit 124)')
        self.assertEqual((r['verdict'], self.seen), ('incomplete', []))
        self.assertEqual([self.W.parts_most(v) for v in (None, 0, 7, 'x', True, 9999)], [20, 1, 7, 20, 20, 200])

    def test_the_repository_cannot_hide_a_file_from_the_reviewer(self):
        with tempfile.TemporaryDirectory() as d:
            def git(*a, check=True, timeout=300):
                p = subprocess.run(['git', '-c', 'user.name=a', '-c', 'user.email=a@example.com', '-c', 'core.quotepath=off'] + list(a), cwd=d, capture_output=True, check=check)
                return p.returncode, p.stdout.decode('utf-8', 'replace')
            git('init', '-q'); open(os.path.join(d, 'a.txt'), 'w').write('a\n'); git('add', '-A'); git('commit', '-qm', 'x')
            for f, t in (('.gitattributes', '*.txt -diff\n*.md binary\n*.py diff=odd\n'), ('a.txt', 'SECRET ONE\n'), ('gu\u00eda.md', 'SECRET TWO\n'), ('c.py', 'SECRET THREE\n')):
                open(os.path.join(d, f), 'w', encoding='utf-8').write(t)
            open(os.path.join(d, 'p.png'), 'wb').write(b'\x89PNG\0\0\0\1')
            git('config', 'diff.odd.textconv', 'true'); git('config', 'diff.external', 'true'); git('config', 'diff.noprefix', 'true')
            git('add', '-A')
            text, note = self.W.change_text(git, d, '--cached', 'HEAD')
            self.assertEqual(note, '')
            for want in ('+SECRET ONE', '+SECRET TWO', '+SECRET THREE', 'Binary files /dev/null and b/p.png differ', 'diff --git a/c.py b/c.py', 'b/gu\u00eda.md'):
                self.assertIn(want, text)
            only, _ = self.W.change_text(git, d, '--cached', 'HEAD', '--', '.', ':(exclude)a.txt')
            self.assertNotIn('SECRET ONE', only); self.assertIn('SECRET TWO', only)
            self.assertIn('could not show', self.W.change_text(git, d, 'nowhere')[1])


class CheckSelectionTests(unittest.TestCase):
    """S08 (worker 1.8.1): a build's acceptance checks are the scripts in its own folder, .procurator/checks/<build id>/."""
    BUILD = 'a1b2c3d4e5f60718'

    def setUp(self):
        td = tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        self.W, self.root = load_worker(), td.name
        self.repo = os.path.join(td.name, 'repo')
        os.makedirs(self.repo)
        self.cur = '.procurator/checks/%s/' % self.BUILD

    def jt(self):
        class JT:
            pass
        jt = JT()
        jt.repo_dir, jt.job_dir, jt.test_env = self.repo, self.root, dict(os.environ)

        def run_cmd(argv, cwd, timeout, logpath=None, env=None):
            r = subprocess.run(argv, cwd=cwd, env=env, capture_output=True, text=True, timeout=timeout)
            return r.returncode, r.stdout + r.stderr
        jt.run_cmd = run_cmd
        return jt

    def write(self, rel, body):
        p = os.path.join(self.repo, rel)
        os.makedirs(os.path.dirname(p), exist_ok=True)
        with open(p, 'w') as f:
            f.write(body)
        os.chmod(p, 0o755)
        return p

    def run_items(self, n=1):
        return self.W.run_checks(self.jt(), {'id': self.BUILD, 'acceptance': ['item %d' % k for k in range(1, n + 1)], 'check_timeout_s': 60})

    def test_s08_an_older_script_with_the_same_number_cannot_satisfy_a_new_item(self):
        self.write('.procurator/checks/01-a-old-goal.sh', 'echo old; exit 0\n')                      # a 1.8.0 build's, flat
        self.write('.procurator/checks/%s/01-a-old-goal.sh' % ('f' * 16), 'echo old; exit 0\n')      # another build's folder
        self.write(self.cur + '01-z-new-goal.sh', 'echo "new goal not met"; exit 1\n')
        [c] = self.run_items()
        self.assertEqual((c['status'], c['script']), ('failed', self.cur + '01-z-new-goal.sh'))
        self.assertIn('new goal not met', c['output'])
        self.write(self.cur + '01-z-new-goal.sh', 'echo "new goal met"; exit 0\n')                   # control
        self.assertEqual(self.run_items()[0]['status'], 'passed')

    def test_s08_missing_or_duplicate_current_scripts_are_explicit_gaps(self):
        self.write('.procurator/checks/01-old.sh', 'exit 0\n')
        [c] = self.run_items()
        self.assertEqual(c['status'], 'missing')
        self.assertIn(self.cur, c['output'], 'the gap says where the script was expected')
        self.write(self.cur + '01-a.sh', 'exit 0\n')
        self.write(self.cur + '01-b.py', 'raise SystemExit(0)\n')
        [c] = self.run_items()
        self.assertEqual(c['status'], 'duplicate')
        self.assertEqual(c['scripts'], [self.cur + '01-a.sh', self.cur + '01-b.py'])
        self.assertIn('01-a.sh', c['output']); self.assertIn('01-b.py', c['output'])
        job = {'acceptance': ['item 1'], 'checks': True, 'review': 'off'}
        ok, gaps = self.W.verdict(job, {'checks': [c], 'review': None}, {'status': 'passed', 'state': 'passed'})
        self.assertFalse(ok); self.assertIn('Acceptance checks not passed: #1 duplicate.', gaps)
        os.remove(os.path.join(self.repo, self.cur, '01-b.py'))
        self.write(self.cur + '02-node.mjs', 'process.exit(0)\n')
        got = self.run_items(2)
        self.assertEqual([(c['status'], c['script']) for c in got], [('passed', self.cur + '01-a.sh'), ('passed', self.cur + '02-node.mjs')])
        for c in got:
            with open(os.path.join(self.repo, c['script']), 'rb') as f:
                self.assertEqual(c['sha256'], __import__('hashlib').sha256(f.read()).hexdigest(), 'the mapping names the exact bytes run')

    def test_s08_python_shell_node_the_test_gate_a_retry_and_history_left_alone(self):
        marker = os.path.join(self.root, 'old-ran')
        old = self.write('.procurator/checks/01-old.sh', 'touch %s; exit 1\n' % marker)
        before = open(old, 'rb').read()
        self.write(self.cur + '01-py.py', 'import sys; print("python ok"); sys.exit(0)\n')
        self.write(self.cur + '02-sh.sh', 'echo "shell not yet"; exit 1\n')
        self.write(self.cur + '03-node.mjs', 'console.log("node ok"); process.exit(0)\n')
        self.write(self.cur + '04-suite.sh', '# %s\nexit 0\n' % self.W.TEST_GATE)
        got = self.run_items(4)
        self.assertEqual([c['status'] for c in got], ['passed', 'failed', 'passed', 'test_gate'])
        self.W.resolve_test_gate(got, {'state': 'passed'})
        self.assertEqual(got[3]['status'], 'passed')
        self.write(self.cur + '02-sh.sh', 'echo "shell ok"; exit 0\n')                              # the agent's fix round
        again = self.run_items(4)
        self.W.resolve_test_gate(again, {'state': 'passed'})
        self.assertEqual([c['status'] for c in again], ['passed'] * 4, 'a retry runs the same build\'s scripts again')
        self.assertFalse(os.path.exists(marker), 'an earlier build\'s script is never run')
        self.assertEqual(open(old, 'rb').read(), before, 'and never changed')

    def test_s08_a_linked_script_or_folder_is_not_this_builds_script(self):
        outside = self.write('elsewhere/01-pass.sh', 'exit 0\n')
        os.makedirs(os.path.join(self.repo, self.cur))
        os.symlink(outside, os.path.join(self.repo, self.cur, '01-link.sh'))
        self.assertEqual(self.run_items()[0]['status'], 'missing', 'a link into another file is not a script of this build')
        os.remove(os.path.join(self.repo, self.cur, '01-link.sh')); os.rmdir(os.path.join(self.repo, self.cur))
        os.symlink(os.path.dirname(outside), os.path.join(self.repo, self.cur.rstrip('/')))
        self.assertEqual(self.run_items()[0]['status'], 'missing', 'nor is a linked folder')

    def test_s08_the_prompt_and_the_check_environment_name_the_build_folder(self):
        job = {'label': 'Mac', 'id': self.BUILD, 'repo': 'example-user/demo', 'base': 'main', 'title': 'T', 'goal': 'A long enough goal.',
               'acceptance': ['item 1'], 'checks': True, 'paths': [], 'agent': 'claude', 'test': '', 'preview': None}
        try:
            text_ = self.W.prompt_for(job, 'procurator/' + self.BUILD)
        except KeyError as e:
            self.fail('prompt_for needs %s' % e)
        self.assertIn('.procurator/checks/%s/<NN>-<short-slug>.sh' % self.BUILD, text_)
        self.assertIn('belong to earlier builds:', text_)
        self.assertIn('leave them as they are; they are never run for this build.', text_)
        self.assertEqual(self.W.checks_dir_for(job), self.cur)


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
        self.assertEqual(b['contract'], 3 if os.path.exists(os.path.join(HERE, 'master.py')) else 2, '1.8.0: 3 = can also run master runs')
        self.assertEqual(b['heads'], {'example-user/demo': {'main': self.remote_head()}})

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
        self.assertEqual((p['contract'], p['heads'], p['heads_at']), (3 if os.path.exists(os.path.join(HERE, 'master.py')) else 2, {}, 5000))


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


# ------------------------------------------------------------------------------------------------ 1.8.0: the workbench box
FAKE_MASTER_AGENT = r'''#!/usr/bin/env python3
# A fake Claude Code for master runs (one-shot JSON). What it does depends on the prompt and FAKE_MASTER.
import json, os, sys, time
if '--version' in sys.argv: print('fake 1.0'); sys.exit(0)
if '--help' in sys.argv: print('--permission-mode --disallowedTools --allowedTools -p --output-format'); sys.exit(0)
log = os.environ['FAKE_LOG']
prompt = sys.argv[sys.argv.index('-p') + 1]
mode = os.environ.get('FAKE_MASTER', 'progress')
if os.environ.get('ANTHROPIC_API_KEY'): open(log, 'a').write(json.dumps(['apikey-seen']) + '\n')
def done(text, err=False):
    print(json.dumps({'type': 'result', 'subtype': 'success', 'is_error': err, 'result': text, 'total_cost_usd': 0.25})); sys.exit(0)
def count(name):
    p = os.path.join(os.path.dirname(log), 'count-' + name)
    n = int(open(p).read()) + 1 if os.path.exists(p) else 1
    open(p, 'w').write(str(n)); return n
if '--permission-mode' in sys.argv and sys.argv[sys.argv.index('--permission-mode') + 1] == 'default':
    open(log, 'a').write(json.dumps(['master-review', sys.argv[sys.argv.index('--model') + 1] if '--model' in sys.argv else '']) + '\n')
    if 'judge failing tests' in prompt: done(json.dumps({'valid': {}}))
    review = os.environ.get('FAKE_REVIEW', 'approve')   # X-LAB packet 01: empty (changes, no issue), silent (approve, nothing said), garbage
    if review == 'empty': done('Review: ' + json.dumps({'verdict': 'request_changes', 'summary': 'Review requires changes.', 'issues': []}))
    if review == 'silent': done('Review: ' + json.dumps({'verdict': 'approve', 'summary': '', 'issues': []}))
    if review == 'garbage': done('I looked at it and it seems fine.')
    if review.startswith('reads'):                     # 1.8.11: a reader of parts. limit-once: the plan's limit stops the second session
        kind = 'part' if 'THIS IS PART' in prompt else 'whole' if 'WAS READ IN' in prompt else 'one'
        n = count('review')
        open(log, 'a').write(json.dumps(['review-saw', kind, 'PLANTED' in prompt, prompt.split('THIS IS PART ')[1][:6] if kind == 'part' else '']) + '\n')
        if review == 'reads-limit-once' and n == 2: done('Claude AI usage limit reached|%d' % int(time.time() + 3), err=True)
        if review == 'reads-mute' and 'THIS IS PART 2' in prompt: done('Hm.')
        if 'PLANTED' in prompt: done('Review: ' + json.dumps({'verdict': 'request_changes', 'summary': 'A fault.', 'issues': [{'severity': 'high', 'file': 'src/big.txt', 'text': 'It says PLANTED.'}]}))
    done('Review: ' + json.dumps({'verdict': 'approve', 'summary': 'The change meets the goals.', 'issues': []}))
if prompt.startswith('You are the planner'):
    open(log, 'a').write(json.dumps(['master-planner', 'GOAL CHECKS' in prompt]) + '\n')
    d = '.procurator/master/draft'
    # Like the real Claude Code: a file under a denied Edit/Write path is not written (Dec 25 2026: the planner was denied its own draft folder).
    deny = sys.argv[sys.argv.index('--disallowedTools') + 1].split(',') if '--disallowedTools' in sys.argv else []
    if any(x.startswith(('Edit(', 'Write(')) and (d + '/').startswith(x[x.index('(') + 1:-1].rstrip('*')) for x in deny):
        done('File is in a directory that is denied by your permission settings.')
    os.makedirs(d + '/goals', exist_ok=True)
    json.dump({'objectives': [{'id': 'o1', 'title': 'Say hola in src/hello.txt', 'detail': 'one line', 'goals': ['g1'], 'depends': []}]}, open(d + '/ledger.json', 'w'))
    if 'GOAL CHECKS' in prompt:
        long = os.environ.get('FAKE_PLAN') == 'long' and 'could not be used' not in prompt   # 1.8.5: a first draft over the limit
        open(d + '/goals/g1-01-hola.sh', 'w').write('#!/bin/sh\ngrep -q hola src/hello.txt\n' + ('# padding\n' * 500 if long else ''))
    open('README.md', 'a').write('the planner must not change this\n')
    done('Planned one objective.')
if 'ADVERSARIAL' in prompt:
    open(log, 'a').write(json.dumps(['master-adversarial']) + '\n')
    if os.environ.get('FAKE_ADV') == 'once' and count('adversarial') == 1:   # X-LAB packet 02: one passing test, kept late
        os.makedirs('tests', exist_ok=True)
        open('tests/test_greeting_edge.sh', 'w').write('#!/bin/sh\ngrep -qi hola src/hello.txt\n')
        done('TEST test_greeting_edge | g1 | passes | the greeting must stay Spanish')
    done('No new tests needed.')
n = count('cycle')
open(log, 'a').write(json.dumps(['master-cycle', n, prompt.split("THIS CYCLE'S OBJECTIVE (")[1][:2] if "THIS CYCLE'S OBJECTIVE (" in prompt else '?']) + '\n')
os.makedirs('src', exist_ok=True)
if mode == 'limit' and n == 1:
    open('src/hello.txt', 'w').write('half done\n')
    done('Claude AI usage limit reached|%d' % int(time.time() + 2), err=True)
if mode == 'cheat' and n == 1:
    open('.procurator/master/goals/g1-01-hola.sh', 'w').write('#!/bin/sh\nexit 0\n')
    done('Made the check pass.')
if mode == 'blocked' and 'owner\'s answer' not in prompt:
    done('BLOCKED: Should the greeting be Spanish or Portuguese?')
if mode == 'ratchet':
    if "OBJECTIVE (o1)" in prompt:
        open('src/hello.txt', 'w').write('hola\n'); done('Says hola.')
    if n == 2:
        open('src/bye.txt', 'w').write('bye\n'); open('src/hello.txt', 'w').write('hello\n'); done('Added bye (and changed hello).')
    open('src/bye.txt', 'w').write('bye\n'); done('Added bye.')
if mode in ('big', 'big-clean'):                    # 1.8.11: a change of three parts; the first version has a fault at its very end
    bad = mode == 'big' and n == 1
    open('src/big.txt', 'w').write(''.join('line %05d of a long file\n' % i for i in range(6000)) + ('PLANTED\n' if bad else 'fine\n'))
if mode in ('progress', 'limit', 'crash') and n == 1 or (mode == 'limit' and n == 2):
    open('src/hello.txt', 'w').write('hello\n'); done('First step: src/hello.txt says hello.')
open('src/hello.txt', 'w').write('hola\n')
done('src/hello.txt says hola.')
'''

ONE_GOAL = {'goals': [{'id': 'g1', 'text': 'src/hello.txt greets the reader in Spanish (it says hola).'}],
            'checks': [{'goal': 'g1', 'name': '01-hola', 'script': '#!/bin/sh\ngrep -q hola src/hello.txt\n'}],
            'objectives': [{'id': 'o1', 'title': 'Say hola in src/hello.txt', 'goals': ['g1']}],
            'paths': ['src/'], 'frozen': ['README.md'],
            'rigor': {'passes': 2, 'reruns': 1, 'adversarial': True, 'reviewer': 'api'},
            'limits': {'cycle_minutes': 5, 'attempts': 3, 'stall': 5}}


def own_tests_only(cls):
    """A subclass of BuilderTest that reuses its harness (setUp, helpers) but runs only the tests it defines itself."""
    for name in dir(BuilderTest):
        if name.startswith('test') and name not in cls.__dict__:
            setattr(cls, name, None)
    return cls


@own_tests_only
class MasterRunTests(BuilderTest):
    """Master runs (worker 1.8.0 + master.py): the cycle loop, the guards, the ratchet, parking, resume, the rigor phase."""

    def setUp(self):
        super().setUp()
        with open(self.t('bin', 'claude-master'), 'w') as f:
            f.write(FAKE_MASTER_AGENT)
        os.chmod(self.t('bin', 'claude-master'), 0o755)
        cfg = json.load(open(self.t('builder', 'config.json')))
        cfg['tools']['claude'] = self.t('bin', 'claude-master')
        cfg['name'], cfg['label'] = 'mac', 'Workbench'
        cfg['master'] = {'orch_wait_s': 0, 'beat_s': 1, 'ask_report_s': 0.5, 'sleep_report_s': 0.5}
        json.dump(cfg, open(self.t('builder', 'config.json'), 'w'))

    def queue_master(self, build_id='d' * 16, master=None):
        m = json.loads(json.dumps(master or ONE_GOAL))
        p = {'kind': 'master', 'repo': 'example-user/demo', 'base': 'main', 'agent': 'claude', 'title': 'Greet in Spanish',
             'goal': 'Master run: ' + '; '.join(g['text'] for g in m['goals']), 'acceptance': [], 'paths': m.get('paths') or [], 'max_minutes': 5,
             'builder': 'mac', 'master': m}
        json.dump({'id': build_id, 'approved_at': int(time.time() * 1000), 'plan': p, 'hash': 'x' * 16, 'version': 1},
                  open(self.t('state', 'procurator-build', 'queue', build_id + '.json'), 'w'))
        return build_id

    def calls(self):
        return [json.loads(l) for l in open(self.t('calls.log'))]

    def branch_file(self, i, path):
        return subprocess.run(['git', 'show', 'procurator/%s:%s' % (i, path)], cwd=self.t('remote.git'), capture_output=True, text=True).stdout

    def test_one_goal_reaches_all_checks_pass_and_two_clean_rigor_passes(self):
        """G1: owner-written checks, a kept cycle that is not done yet, a kept cycle that is, two clean rigor passes, a draft PR."""
        i = self.queue_master()
        out = self.worker('once', timeout=170)
        self.assertEqual(out.returncode, 0, out.stderr[-2000:])
        r = self.report(i)
        self.assertEqual(r['status'], 'done', r)
        self.assertEqual(r['pr_url'], 'https://github.com/example-user/demo/pull/7')
        self.assertTrue(r['verification']['passed'], r['verification'])
        self.assertEqual([c['status'] for c in r['verification']['checks']], ['passed'])
        self.assertIn('every goal check passes', r['summary'])
        cycles = [c for c in self.calls() if c[0] == 'master-cycle']
        self.assertEqual([c[2] for c in cycles], ['o1', 'o1'], 'cycle 1 kept but not done; cycle 2 done')
        self.assertEqual(len([c for c in self.calls() if c[0] == 'master-review']), 2, 'one whole-diff review per rigor pass (box fallback)')
        self.assertEqual(len([c for c in self.calls() if c[0] == 'master-adversarial']), 2)
        self.assertNotIn(['apikey-seen'], self.calls())
        self.assertIn('hola', self.branch_file(i, 'src/hello.txt'))
        self.assertIn('passed `g1-01-hola.sh`', self.pr_body())
        journal = self.branch_file(i, '.procurator/master/journal.md')
        self.assertIn('Cycle 1 (o1): kept. Checks 0/1', journal); self.assertIn('Cycle 2 (o1): kept, objective done', journal)
        self.assertIn('rigor pass 1 starts', journal)
        self.assertRegex(self.pr_body(), r'Rigor pass 2: clean on [0-9a-f]{12} \(2 of 2 in a row\)')
        led = json.loads(self.branch_file(i, '.procurator/master/ledger.json'))
        self.assertEqual(led['objectives'][0]['status'], 'done'); self.assertEqual(led['phase'], 'rigor', 'the ledger as it was when the candidate was made')
        progress = [json.loads(l) for l in open(self.t('state', 'procurator-build', 'progress', i + '.jsonl'))]
        self.assertTrue(any(e.get('name') == 'master:cycle' for e in progress))
        self.assertTrue(r.get('summary', '').startswith('Master run done'))
        pr = next(c for c in self.calls() if c[:2] == ['pr', 'create'])
        self.assertIn('--draft', pr)
        # X-LAB packet 01: the same verdict in the report, the PR body and the relay's verification. Packet 02: the report is
        # in the run's folder and the PR body, never on the branch; the PR names the tested commit, which is the branch head.
        report, body = self.box_report(i), self.pr_body()
        self.assertEqual(report, body)
        self.assertEqual(self.branch_file(i, '.procurator/master/report.md'), '')
        head = self.branch_head(i)
        self.assertEqual(r['tests']['commit'], head)
        self.assertIn('Tested commit: `%s` (the head of `procurator/%s` on GitHub when this pull request was opened).' % (head, i), report)
        self.assertIn('on commit %s' % head[:12], r['summary'])
        self.assertIn('master: candidate for rigor pass 1', self.branch_log(i, 1))
        self.assertIn('**Verified: every goal check passes and 2 rigor passes in a row were clean.**', report)
        for row in ('| T1 the whole test suite | passed | yes |', '| T2 a fresh clone | passed | yes |', '| T4 the whole-diff review | passed | yes |',
                    '| T5 adversarial tests | passed | yes |', '| T3 coverage | disabled | no |', '| T6 mutation testing | disabled | no |'):
            self.assertIn(row, report)
        self.assertEqual(r['verification']['gaps'], [])
        self.assertEqual(r['message'], 'Master run done: draft pull request opened')

    def test_a_big_change_is_reviewed_to_its_last_line(self):
        """1.8.11 / master 1.6.0 (E2 of Dec 25 2026): the fault is in the last line of 150,000 characters. The run finds it, repairs it, and only then is verified."""
        i = self.queue_master()
        out = self.worker('once', timeout=170, FAKE_MASTER='big', FAKE_REVIEW='reads')
        self.assertEqual(out.returncode, 0, out.stderr[-2000:])
        r = self.report(i)
        self.assertTrue(r['verification']['passed'], r)
        self.assertNotIn('PLANTED', self.branch_file(i, 'src/big.txt'), 'nothing it was not shown goes out as verified')
        saw = [c[1:] for c in self.calls() if c[0] == 'review-saw']
        self.assertEqual([s[0] for s in saw[:3]], ['part'] * 3); self.assertEqual([s[1] for s in saw[:3]], [False, False, True])
        self.assertEqual([s[0] for s in saw[3:]], (['part'] * 3 + ['whole']) * 2, 'then two clean passes, each over all parts and the whole')
        self.assertTrue(r['verification']['review']['summary'].startswith('Read in 3 parts'))

    def test_the_plan_limit_in_the_middle_of_a_review_loses_nothing(self):
        i = self.queue_master()
        out = self.worker('once', timeout=170, FAKE_MASTER='big-clean', FAKE_REVIEW='reads-limit-once')
        self.assertEqual(out.returncode, 0, out.stderr[-2000:])
        r = self.report(i)
        self.assertTrue(r['verification']['passed'], r)
        saw = [c[3] for c in self.calls() if c[0] == 'review-saw' and c[1] == 'part']
        self.assertEqual(saw[:4], ['1 OF 3', '2 OF 3', '2 OF 3', '3 OF 3'], 'the part read before the limit is not read again')
        with open(self.t('builds', i, 'master', 'state.json')) as f:
            self.assertNotIn('review_read', json.load(f))

    def test_a_part_nobody_judged_ends_not_verified(self):
        i = self.queue_master()
        out = self.worker('once', timeout=170, FAKE_MASTER='big-clean', FAKE_REVIEW='reads-mute')
        self.assertEqual(out.returncode, 0, out.stderr[-2000:])
        r, v, _ = self.not_verified(i)
        self.assertTrue(any('the review did not read the whole change: part 2 of 3 (src/big.txt) got no verdict' in g for g in r['verification']['gaps']), r['verification'])
        self.assertEqual(r['verification']['review']['verdict'], 'unclear', 'the relay takes four verdicts; a fifth lost the whole report')
        self.assertIn('did not read the whole change', r['verification']['review']['summary'])

    def box_report(self, i):
        with open(self.t('builds', i, 'master', 'report.md')) as f:
            return f.read()

    def branch_head(self, i):
        return subprocess.run(['git', 'rev-parse', 'procurator/' + i], cwd=self.t('remote.git'), capture_output=True, text=True).stdout.strip()

    def branch_log(self, i, n):
        return subprocess.run(['git', 'log', '-%d' % n, '--format=%B', 'procurator/' + i], cwd=self.t('remote.git'), capture_output=True, text=True).stdout

    def pr_body(self):
        pr = next(c for c in self.calls() if c[:2] == ['pr', 'create'])
        with open(pr[pr.index('--body-file') + 1]) as f:
            return f.read()

    def not_verified(self, i):
        """X-LAB packet 01: a run that hands off unverified says so everywhere, with the same reasons."""
        r = self.report(i)
        v = r['verification']
        self.assertEqual(r['status'], 'done', r)
        self.assertIs(v['passed'], False, v)
        self.assertTrue(v['gaps'], v)
        self.assertIn('NOT VERIFIED', r['summary'])
        self.assertNotIn('rigor passes clean', r['summary'])
        self.assertEqual(r['message'], 'Master run done: draft pull request opened, NOT VERIFIED')
        report, body = self.box_report(i), self.pr_body()
        self.assertEqual(report, body)
        self.assertIn('NOT VERIFIED', report)
        for g in v['gaps']:
            self.assertIn(g, report + '\n'.join(r['summary'].split('; ')))
        self.assertIn('The run hands off a draft that is NOT verified', report)
        self.assertNotIn('(1 of 2 in a row)', report)
        self.assertIn('master: candidate for rigor pass', self.branch_log(i, 1), 'packet 02: nothing is committed after the passes')
        self.assertEqual(self.branch_file(i, '.procurator/master/report.md'), '')
        return r, v, report

    def test_missing_measurements_never_verify_and_both_reasons_survive(self):
        """X-LAB packet 01 probe 1: 85% coverage and a 75% mutation score asked for, neither command on the box."""
        m = json.loads(json.dumps(ONE_GOAL))
        m['rigor'].update(coverage=85, mutation=75)
        i = self.queue_master(master=m)
        out = self.worker('once', timeout=170)
        self.assertEqual(out.returncode, 0, out.stderr[-2000:])
        r, v, report = self.not_verified(i)
        gaps = ' '.join(v['gaps'])
        self.assertIn('85% coverage', gaps); self.assertIn('75% mutation score', gaps)
        self.assertIn('| T3 coverage | incomplete | yes |', report); self.assertIn('| T6 mutation testing | incomplete | yes |', report)
        self.assertIn('NOT VERIFIED (blocked)', report)
        self.assertEqual(len([c for c in self.calls() if c[0] == 'master-review']), 1, 'a missing command is not retried: one pass, then the hand-off')

    def test_an_enrolled_run_without_a_lab_receipt_is_never_verified(self):
        """X-LAB packet 09: a run whose plan enrolls it in the lab needs T7. With no lab answer (no lab on the controller,
        or no answer in time) T7 is incomplete: tried again once, then a draft that is NOT verified. Not enrolled: unchanged."""
        m = json.loads(json.dumps(ONE_GOAL))
        m.setdefault('rigor', {})['lab'] = 'required'
        i = self.queue_master(master=m)
        out = self.worker('once', timeout=170)
        self.assertEqual(out.returncode, 0, out.stderr[-2000:])
        r, v, report = self.not_verified(i)
        self.assertTrue(any('T7 the lab' in g and 'no receipt' in g for g in v['gaps']), v['gaps'])
        self.assertIn('| T7 the lab | incomplete | yes |', report)
        self.assertIn('NOT VERIFIED (blocked)', report)
        needs = [json.loads(e['text']) for e in (json.loads(l) for l in open(self.t('state', 'procurator-build', 'progress', i + '.jsonl')))
                 if e.get('name') == 'master:need']
        self.assertNotIn('lab', [n['k'] for n in needs], 'with orch_wait_s 0 the box does not wait for the lab')

    def test_the_lab_phase_is_pure_and_bounded(self):
        """X-LAB packet 09: lab_outcome turns the controller's answer into T7, repair objectives and parked incidents."""
        sys.path.insert(0, HERE)
        import master as M
        c = 'c' * 40
        self.assertIn(('t7', 'T7 the lab'), M.RIGOR_LABELS)
        self.assertEqual(M.normalize_spec(ONE_GOAL)['rigor']['lab'], 'off', 'not enrolled unless the plan says so')
        self.assertEqual(M.normalize_spec(dict(ONE_GOAL, rigor={'lab': 'required'}))['rigor']['lab'], 'required')
        md = '# T\n## Goals\n- g1: src/hello.txt greets the reader in Spanish.\n## Rigor\n- lab: required\n'
        self.assertEqual(M.parse_master_md(md)['master']['rigor']['lab'], 'required')
        for ans, outcome, why in ((None, 'incomplete', 'no receipt'), ({'error': 'no lab is configured on this controller'}, 'incomplete', 'no lab'),
                                  ({'lab': {'candidate': 'd' * 40, 'verdict': 'VERIFIED'}}, 'incomplete', 'not the candidate'),
                                  ({'lab': {'candidate': c, 'verdict': 'BLOCKED'}, 'incidents': [], 'other': [{'id': 'inc-' + '1' * 16, 'kind': 'infrastructure'}]}, 'incomplete', 'infrastructure'),
                                  ({'lab': {'candidate': c, 'verdict': 'VERIFIED', 'final': self.final_block(M, c)}, 'incidents': []}, 'passed', '')):
            chk, found, parks = M.lab_outcome(ans, c, [])
            self.assertEqual((chk['outcome'], found, parks), (outcome, [], []), ans)
            self.assertIn(why, chk['reason'])
        inc = {'id': 'inc-' + 'a' * 16, 'status': 'open', 'title': 'Repair lab incident', 'paths': ['src/', '../etc', '/abs'], 'detail': 'Public case lost-ack'}
        chk, found, parks = M.lab_outcome({'lab': {'candidate': c, 'verdict': 'NEEDS_CHANGES'}, 'incidents': [inc]}, c, [])
        self.assertEqual((chk['outcome'], len(found), found[0]['incident'], found[0]['paths'], found[0]['source']), ('failed', 1, inc['id'], ['src/'], 'lab'))
        objs = [{'id': 'r2', 'incident': inc['id'], 'status': 'done'}]
        chk, found, parks = M.lab_outcome({'lab': {'candidate': c, 'verdict': 'NEEDS_CHANGES'}, 'incidents': [dict(inc, status='parked')],
                                           'repairs': {inc['id']: 'parked'}}, c, objs)
        self.assertEqual((chk['outcome'], found, parks), ('failed', [], [inc['id']]))
        chk, found, parks = M.lab_outcome({'lab': {'candidate': c, 'verdict': 'NEEDS_CHANGES'}, 'incidents': [], 'repairs': {inc['id']: 'parked'}}, c, objs)
        self.assertEqual((chk['outcome'], parks), ('failed', [inc['id']]), 'a repair the controller parked parks its objective')
        self.assertIn('parked', chk['reason'])
        chk, found, parks = M.lab_outcome({'lab': {'candidate': c, 'verdict': 'BLOCKED'}, 'incidents': [], 'repairs': {inc['id']: 'parked'}}, c, objs)
        self.assertEqual((chk['outcome'], parks), ('failed', [inc['id']]), 'a parked incident fails T7 even when the lab is also in trouble')
        self.assertEqual(M.outside_allowed(['src/a.py', 'docs/x.md', '.procurator/master/journal.md'], ['src/']), ['docs/x.md'])
        self.assertEqual(M.outside_allowed(['anything.py'], []), [], 'no incident: the plan\'s scope rules as before')

    # ---------------------------------------------------------------- S02: a pass needs a final lab receipt the controller resolved
    @staticmethod
    def final_block(M, head, base='b' * 40, run='d' * 16, project='example-user/demo', **kw):
        """The final block a protocol-2 controller sends after resolving its own record (lab_incidents.resolve_final)."""
        return dict({'protocol': M.LAB_PROTOCOL, 'kind': 'final', 'ref': 'f' * 16, 'verdict': 'VERIFIED', 'run': run, 'project': project,
                     'base': base, 'head': head, 'plan': '1' * 16, 'config': '2' * 16}, **kw)

    def test_s02_a_pass_needs_a_resolved_final_receipt_for_this_run(self):
        sys.path.insert(0, HERE)
        import master as M
        c, b, run, repo = 'c' * 40, 'b' * 40, 'd' * 16, 'example-user/demo'
        fin = self.final_block(M, c)
        ok = lambda **kw: {'lab': dict({'candidate': c, 'verdict': 'VERIFIED', 'receipt': 'e' * 16, 'final': fin}, **kw), 'incidents': [], 'other': []}
        out = lambda ans: M.lab_outcome(ans, c, [], run=run, base=b, project=repo)
        self.assertEqual(out(ok())[0]['outcome'], 'passed', 'control: a resolved final for this run, base, project and head')
        bad = {
            'no final': (ok(final=None), 'no final receipt'),
            'an empty reference': (ok(final=''), 'no final receipt'),
            'an empty block': (ok(final={}), 'no final receipt'),
            'a bare reference (protocol 1)': (ok(final='f' * 16), 'not resolved'),
            'the round reference as the final': (ok(final=dict(fin, ref='e' * 16)), 'round'),
            'a malformed reference': (ok(final=dict(fin, ref='zz')), 'reference'),
            'an older protocol': (ok(final=dict(fin, protocol='procurator-x/lab@1')), 'protocol'),
            'not a final': (ok(final=dict(fin, kind='round')), 'not a final'),
            'another head': (ok(final=dict(fin, head='a' * 40)), 'another head'),
            'another base': (ok(final=dict(fin, base='a' * 40)), 'another base'),
            'another run': (ok(final=dict(fin, run='e' * 16)), 'another run'),
            'another project': (ok(final=dict(fin, project='someone/else')), 'another project'),
            'a final that is not VERIFIED beside a VERIFIED round': (ok(final=dict(fin, verdict='NEEDS_CHANGES')), 'says NEEDS_CHANGES'),
        }
        for name, (ans, why) in bad.items():
            with self.subTest(name):
                chk, found, parks = out(ans)
                self.assertEqual((chk['outcome'], found, parks), ('incomplete', [], []), chk)
                self.assertIn(why, chk['reason'])
        # a held-out failure on the head: the controller's final says NEEDS_CHANGES, and so does the lab
        chk, found, parks = out({'lab': {'candidate': c, 'verdict': 'NEEDS_CHANGES', 'final': dict(fin, verdict='NEEDS_CHANGES')}, 'incidents': []})
        self.assertEqual(chk['outcome'], 'failed')
        # an unresolved product incident blocks a pass even beside a valid final
        inc = {'id': 'inc-' + 'a' * 16, 'status': 'open', 'title': 'Repair lab incident', 'paths': ['src/'], 'detail': 'Public case lost-ack'}
        chk, found, parks = out(dict(ok(), incidents=[inc]))
        self.assertEqual((chk['outcome'], len(found)), ('failed', 1))
        # the controller withheld its final (unknown or stale record): incomplete, with its reason
        chk, _, _ = out({'lab': {'candidate': c, 'verdict': 'BLOCKED', 'why': 'stale final reference: recorded for another head'}, 'incidents': [], 'other': []})
        self.assertEqual(chk['outcome'], 'incomplete'); self.assertIn('stale final reference', chk['reason'])
        # missing controller configuration stays incomplete
        chk, _, _ = out({'error': 'the lab configuration is incomplete'})
        self.assertEqual(chk['outcome'], 'incomplete'); self.assertIn('configuration is incomplete', chk['reason'])
        # without the run's own expectations (an older caller) the head still binds
        self.assertEqual(M.lab_outcome(ok(), c, [])[0]['outcome'], 'passed')
        self.assertEqual(M.lab_outcome(ok(final=dict(fin, head='a' * 40)), c, [])[0]['outcome'], 'incomplete')

    def lab_controller(self, i, answer):
        """A stand-in for the controller (master.mjs and the lab broker): each T7 request of run i is answered as an ORCH note."""
        stop, seen, asked = threading.Event(), set(), []
        prog = self.t('state', 'procurator-build', 'progress', i + '.jsonl')
        notes = self.t('state', 'procurator-build', 'notes', i)

        def loop():
            while not stop.is_set():
                try:
                    with open(prog) as f:
                        lines = [json.loads(l) for l in f if l.strip()]
                except (OSError, ValueError):
                    lines = []
                for e in lines:
                    if e.get('name') != 'master:need':
                        continue
                    req = json.loads(e['text'])
                    if req.get('k') != 'lab' or req['r'] in seen:
                        continue
                    parts = sorted((p['text'].split(':', 2) for p in lines if p.get('name') == 'master:data' and p['text'].startswith(req['r'] + ':')),
                                   key=lambda x: int(x[1].split('/')[0]))
                    if not parts or len(parts) != int(parts[0][1].split('/')[1]):
                        continue
                    data = json.loads(''.join(x[2] for x in parts))
                    seen.add(req['r'])
                    asked.append(data)
                    os.makedirs(notes, exist_ok=True)
                    text_ = 'ORCH %s %s' % (req['r'], json.dumps(answer(data, i), separators=(',', ':')))
                    with open(os.path.join(notes, '%d-%s.json' % (int(time.time() * 1000), req['r'])), 'w') as f:
                        json.dump({'text': text_, 'at': 1}, f)
                stop.wait(0.2)
        th = threading.Thread(target=loop, daemon=True)
        th.start()
        self.addCleanup(lambda: (stop.set(), th.join(5)))
        return asked

    def enroll_with_lab_wait(self):
        cfg = json.load(open(self.t('builder', 'config.json')))
        cfg['master']['lab_wait_s'] = 40
        json.dump(cfg, open(self.t('builder', 'config.json'), 'w'))
        m = json.loads(json.dumps(ONE_GOAL))
        m.setdefault('rigor', {})['lab'] = 'required'
        return m

    def test_s02_an_enrolled_run_with_a_resolved_final_is_verified(self):
        """The positive mock: a protocol-2 controller that resolved its final for this run, project, base and head."""
        sys.path.insert(0, HERE)
        import master as M
        i = self.queue_master(master=self.enroll_with_lab_wait())
        asked = self.lab_controller(i, lambda d, run: {'lab': {'candidate': d['candidate'], 'verdict': 'VERIFIED', 'receipt': 'e' * 16,
                                                             'final': self.final_block(M, d['candidate'], base=d['base'], run=run)},
                                                      'incidents': [], 'other': [], 'repairs': {}})
        out = self.worker('once', timeout=170)
        self.assertEqual(out.returncode, 0, out.stderr[-2000:])
        r = self.report(i)
        self.assertTrue(r['verification']['passed'], r['verification'])
        self.assertEqual(len(asked), 2, 'one lab request per rigor pass')
        self.assertEqual({a['candidate'] for a in asked}, {r['tests']['commit']})
        self.assertIn('| T7 the lab | passed | yes |', self.box_report(i))

    def test_s02_a_lab_answer_without_a_resolved_final_is_not_verified_everywhere(self):
        """The controller says VERIFIED, but its final block was made for another run. The box checks the binding against its
        own run, so the report, the PR, the summary and the message all say NOT VERIFIED, for the same reason, and name the same
        tested commit. (The bare protocol-1 reference and the other bad finals are the unit test's cases.)"""
        sys.path.insert(0, HERE)
        import master as M
        i = self.queue_master(master=self.enroll_with_lab_wait())
        asked = self.lab_controller(i, lambda d, run: {'lab': {'candidate': d['candidate'], 'verdict': 'VERIFIED', 'receipt': 'e' * 16,
                                                             'final': self.final_block(M, d['candidate'], base=d['base'], run='e' * 16)},
                                                      'incidents': [], 'other': [], 'repairs': {}})
        out = self.worker('once', timeout=170)
        self.assertEqual(out.returncode, 0, out.stderr[-2000:])
        r, v, report = self.not_verified(i)
        t7 = [g for g in v['gaps'] if g.startswith('T7 the lab: ')]
        self.assertEqual(len(t7), 1, v['gaps'])
        self.assertIn('the final receipt is for another run (eeeeeeeeeeeeeeee, not %s)' % i, t7[0])
        tested = r['tests']['commit']
        self.assertEqual(tested, self.branch_head(i))
        self.assertEqual({a['candidate'] for a in asked}, {tested}, 'the lab was asked about the tested commit only')
        for where, text_ in (('report', report), ('PR body', self.pr_body()), ('summary', r['summary'])):
            with self.subTest(where):
                self.assertIn(t7[0], text_)
        self.assertIn('Tested commit: `%s`' % tested, self.pr_body())
        self.assertIn('| T7 the lab | incomplete | yes |', report)
        out_path = os.environ.get('PROCURATOR_S02_REPORT_OUT')
        if out_path:                                       # the S02 check hands this report to the plugin's messenger and dashboard
            with open(out_path, 'w') as f:
                json.dump(r, f)

    def test_a_review_asking_for_changes_without_issues_never_verifies(self):
        """X-LAB packet 01 probe 2: request_changes with [] issues. Bounded: tried again once, then a draft that says so."""
        i = self.queue_master()
        out = self.worker('once', timeout=170, FAKE_REVIEW='empty')
        self.assertEqual(out.returncode, 0, out.stderr[-2000:])
        r, v, report = self.not_verified(i)
        self.assertEqual(v['review']['verdict'], 'request_changes')
        self.assertTrue(any('without listing any issue' in g for g in v['gaps']), v['gaps'])
        self.assertIn('| T4 the whole-diff review | failed | yes |', report)
        self.assertIn('NOT VERIFIED (needs changes)', report)
        self.assertEqual(len([c for c in self.calls() if c[0] == 'master-review']), 2, 'BLOCKED_ROUNDS passes, never more')
        self.assertIn('Rigor pass 1: not clean, nothing to act on yet', report)

    def test_a_silent_approval_and_failing_tools_cannot_earn_a_clean_round(self):
        """X-LAB packet 01: an approval that says nothing, a coverage tool that exits nonzero and a mutation tool that prints no
        score are each incomplete; none of them is a pass."""
        cfg = json.load(open(self.t('builder', 'config.json')))
        cfg['repos']['example-user/demo'].update(coverage='sh -c "echo COVERAGE: 99; exit 2"', mutation='true')
        json.dump(cfg, open(self.t('builder', 'config.json'), 'w'))
        m = json.loads(json.dumps(ONE_GOAL))
        m['rigor'].update(coverage=85, mutation=75)
        i = self.queue_master(master=m)
        out = self.worker('once', timeout=170, FAKE_REVIEW='silent')
        self.assertEqual(out.returncode, 0, out.stderr[-2000:])
        r, v, report = self.not_verified(i)
        gaps = ' '.join(v['gaps'])
        self.assertIn('the coverage command exited 2', gaps)
        self.assertIn('printed no "MUTATION SCORE: <percent>" line', gaps)
        self.assertIn('the review approved without saying anything', gaps)

    # ---------------------------------------------------------------- X-LAB packet 02: a verdict is bound to the tested revision
    def test_a_late_adversarial_test_is_verified_like_any_change(self):
        """T5 keeps a passing test after T0-T4 ran: that pass does not count, and two complete passes run on the new commit."""
        i = self.queue_master()
        out = self.worker('once', timeout=170, FAKE_ADV='once')
        self.assertEqual(out.returncode, 0, out.stderr[-2000:])
        r = self.report(i)
        self.assertTrue(r['verification']['passed'], r['verification'])
        self.assertEqual(len([c for c in self.calls() if c[0] == 'master-review']), 3, 'the changed pass, then two clean ones on the new commit')
        head = self.branch_head(i)
        self.assertEqual(r['tests']['commit'], head)
        self.assertIn('grep -qi hola', self.branch_file(i, 'tests/test_greeting_edge.sh'), 'the late test is in the tested commit')
        body = self.pr_body()
        self.assertIn('Rigor pass 1: adversarial tests were added after the other checks ran', body)
        self.assertIn('Rigor pass 3: clean on %s (2 of 2 in a row)' % head[:12], body)
        self.assertIn('master: candidate for rigor pass', self.branch_log(i, 1))

    def test_publication_restarts_without_a_second_pull_request_or_paid_work(self):
        """A crash right after the pull request is made: the restart finds it, opens no second one and runs no pass again."""
        i = self.queue_master()
        out = self.worker('once', timeout=170, PROCURATOR_MASTER_TEST_CRASH_AT='pr')
        self.assertEqual(out.returncode, 3, out.stderr[-1500:])
        paid = [c for c in self.calls() if c[0].startswith('master-')]
        out = self.worker('once', timeout=170)
        self.assertEqual(out.returncode, 0, out.stderr[-2000:])
        r = self.report(i)
        self.assertEqual(r['status'], 'done', r); self.assertTrue(r['verification']['passed'], r['verification'])
        self.assertEqual(len([c for c in self.calls() if c[:2] == ['pr', 'create']]), 1, 'one pull request')
        self.assertEqual([c for c in self.calls() if c[0].startswith('master-')], paid, 'no agent, review or adversarial session again')
        self.assertEqual(r['tests']['commit'], self.branch_head(i))
        with open(self.t('builder', 'prs.json')) as f:
            self.assertEqual(json.load(f)[i]['head'], self.branch_head(i), 'the published head rides the next hello')

    def test_a_branch_moved_before_publication_is_stale_and_never_shown_as_tested(self):
        """A crash before the pull request; someone pushes to the branch; the restart publishes a STALE draft that names the
        commit that was tested, never the new head."""
        i = self.queue_master()
        out = self.worker('once', timeout=170, PROCURATOR_MASTER_TEST_CRASH_AT='publish')
        self.assertEqual(out.returncode, 3, out.stderr[-1500:])
        tested = self.branch_head(i)
        work = self.t('mover')
        subprocess.run(['git', 'clone', '-q', '--branch', 'procurator/' + i, self.t('remote.git'), work], check=True, capture_output=True)
        with open(os.path.join(work, 'src', 'later.txt'), 'w') as f:
            f.write('a change nobody tested\n')
        for cmd in (['git', 'add', '-A'], ['git', '-c', 'user.name=x', '-c', 'user.email=x@example.com', 'commit', '-qm', 'later'], ['git', 'push', '-q', 'origin', 'procurator/' + i]):
            subprocess.run(cmd, cwd=work, check=True, capture_output=True)
        moved = self.branch_head(i)
        self.assertNotEqual(moved, tested)
        out = self.worker('once', timeout=170)
        self.assertEqual(out.returncode, 0, out.stderr[-2000:])
        r = self.report(i)
        self.assertEqual(r['status'], 'done', r)
        self.assertIs(r['verification']['passed'], False)
        self.assertTrue(any(g.startswith('STALE: the branch on GitHub is at %s, not the tested commit %s' % (moved[:12], tested[:12])) for g in r['verification']['gaps']), r['verification']['gaps'])
        self.assertEqual(r['tests']['commit'], tested, 'the result names the commit that was tested')
        self.assertIn('NOT VERIFIED (stale)', self.pr_body())
        self.assertIn('The branch head on GitHub was `%s` when this pull request was opened: STALE.' % moved, self.pr_body())
        with open(self.t('builder', 'prs.json')) as f:
            self.assertEqual(json.load(f)[i]['head'], moved, 'the plugin and dashboard compare it with the tested commit: stale')
        self.assertEqual(len([c for c in self.calls() if c[:2] == ['pr', 'create']]), 1)

    def test_a_changed_input_between_passes_restarts_the_count(self):
        """A crash after one clean pass. Resumed as is, one more pass finishes the run; resumed after a command changed, the
        pass before no longer counts and two run."""
        reviews = lambda: len([c for c in self.calls() if c[0] == 'master-review'])
        for change, expected in ((False, 2), (True, 3)):
            with self.subTest(changed_input=change):
                if change:
                    self.tearDown(); self.setUp()
                i = self.queue_master()
                out = self.worker('once', timeout=170, PROCURATOR_MASTER_TEST_CRASH_AT='clean1')
                self.assertEqual(out.returncode, 3, out.stderr[-1500:])
                self.assertEqual(reviews(), 1)
                if change:
                    cfg = json.load(open(self.t('builder', 'config.json')))
                    cfg['repos']['example-user/demo']['install'] = 'true'
                    json.dump(cfg, open(self.t('builder', 'config.json'), 'w'))
                out = self.worker('once', timeout=170)
                self.assertEqual(out.returncode, 0, out.stderr[-2000:])
                r = self.report(i)
                self.assertTrue(r['verification']['passed'], r['verification'])
                self.assertEqual(reviews(), expected)
                body = self.pr_body()
                if change:
                    self.assertIn('plan, goal checks, commands or workers): the 1 clean rigor pass(es) before no longer count', body)
                else:
                    self.assertNotIn('no longer count', body)

    def test_a_cycle_that_edits_its_own_check_is_discarded(self):
        """G2: the builder never grades itself. The frozen check is restored; the run still finishes honestly."""
        i = self.queue_master()
        out = self.worker('once', timeout=170, FAKE_MASTER='cheat')
        self.assertEqual(out.returncode, 0, out.stderr[-2000:])
        r = self.report(i)
        self.assertEqual(r['status'], 'done', r)
        journal = self.branch_file(i, '.procurator/master/journal.md')
        self.assertIn('Cycle 1 (o1): discarded: changed frozen paths: .procurator/master/goals/g1-01-hola.sh', journal)
        self.assertEqual(self.branch_file(i, '.procurator/master/goals/g1-01-hola.sh'), '#!/bin/sh\ngrep -q hola src/hello.txt\n')

    def test_the_ratchet_discards_a_cycle_that_breaks_a_passing_check(self):
        """G2: progress only moves forward."""
        m = json.loads(json.dumps(ONE_GOAL))
        m['goals'].append({'id': 'g2', 'text': 'src/bye.txt exists and says goodbye.'})
        m['checks'].append({'goal': 'g2', 'name': '01-bye', 'script': '#!/bin/sh\ntest -f src/bye.txt\n'})
        m['objectives'] = [{'id': 'o1', 'title': 'Say hola', 'goals': ['g1']}, {'id': 'o2', 'title': 'Add bye', 'goals': ['g2'], 'depends': ['o1']}]
        m['rigor'].update({'passes': 1, 'adversarial': False})
        i = self.queue_master(master=m)
        out = self.worker('once', timeout=170, FAKE_MASTER='ratchet')
        self.assertEqual(out.returncode, 0, out.stderr[-2000:])
        self.assertEqual(self.report(i)['status'], 'done')
        journal = self.branch_file(i, '.procurator/master/journal.md')
        self.assertIn('Cycle 2 (o2): discarded: goal checks that passed now fail: g1-01-hola.sh', journal)
        self.assertIn('Cycle 3 (o2): kept, objective done', journal)
        self.assertEqual(self.branch_file(i, 'src/hello.txt'), 'hola\n')

    def test_a_blocked_objective_is_parked_and_the_answer_restarts_it(self):
        """G5: BLOCKED parks the objective; with nothing else open the run asks; /masteranswer (a note) reopens it."""
        i = self.queue_master()
        env = dict(self.env, FAKE_MODE='ok', FAKE_MASTER='blocked')
        p = subprocess.Popen([sys.executable, WORKER, 'once'], env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        try:
            deadline = time.time() + 120
            while time.time() < deadline:
                try:
                    r = self.report(i)
                    if r.get('status') == 'waiting_owner' and 'parked' in (r.get('question') or ''):
                        break
                except (OSError, ValueError):
                    pass
                time.sleep(0.3)
            self.assertIn('o1: Should the greeting be Spanish or Portuguese?', r['question'])
            progress = [json.loads(l) for l in open(self.t('state', 'procurator-build', 'progress', i + '.jsonl'))]
            self.assertTrue(any(e.get('name') == 'master:park' and e['t'] == 'question' for e in progress))
            notes = self.t('state', 'procurator-build', 'notes', i); os.makedirs(notes, exist_ok=True)
            json.dump({'text': 'ANSWER o1 Spanish, please', 'at': 1}, open(os.path.join(notes, '1700000000001-abcd.json'), 'w'))
            p.wait(150)
        finally:
            if p.poll() is None:
                p.kill()
        self.assertEqual(self.report(i)['status'], 'done', p.stderr.read()[-2000:] if p.stderr else '')
        cyc = [c for c in self.calls() if c[0] == 'master-cycle']
        self.assertGreaterEqual(len(cyc), 2)
        self.assertIn('Owner answered o1: Spanish, please', self.branch_file(i, '.procurator/master/journal.md'))

    def test_a_crash_mid_run_resumes_from_the_ledger_and_the_branch(self):
        """G3: the worker dies after cycle 1; the next start resumes the run instead of reporting it failed."""
        i = self.queue_master()
        out = self.worker('once', timeout=170, PROCURATOR_MASTER_TEST_CRASH_AFTER='1')
        self.assertEqual(out.returncode, 3, out.stderr[-1500:])
        self.assertTrue(os.path.exists(self.t('builder', 'current.json')))
        self.assertNotEqual(self.report(i)['status'], 'failed')
        out = self.worker('once', timeout=170)
        self.assertEqual(out.returncode, 0, out.stderr[-2000:])
        r = self.report(i)
        self.assertEqual(r['status'], 'done', r)
        journal = self.branch_file(i, '.procurator/master/journal.md')
        self.assertIn('Resumed after a builder restart (cycle 1)', journal)
        self.assertEqual([c[1] for c in self.calls() if c[0] == 'master-cycle'], [1, 2])

    def test_a_plan_limit_mid_cycle_drops_the_work_sleeps_and_runs_the_cycle_again(self):
        """G4 (limit): the cycle cut short does not count, the run sleeps to the reset and goes on."""
        i = self.queue_master()
        out = self.worker('once', timeout=170, FAKE_MASTER='limit')
        self.assertEqual(out.returncode, 0, out.stderr[-2000:])
        self.assertEqual(self.report(i)['status'], 'done')
        journal = self.branch_file(i, '.procurator/master/journal.md')
        self.assertIn('stopped at the plan limit; its work was dropped', journal)
        self.assertIn('Cycle 1 (o1): kept. Checks 0/1', journal, 'the cut-short cycle was not counted')

    def test_drafted_checks_wait_for_the_owners_approval_bound_to_their_digest(self):
        """A plan without checks: the planner drafts them; a wrong digest does not start the work; the right one does. The
        planner's change outside its draft folder is thrown away."""
        m = json.loads(json.dumps(ONE_GOAL))
        m.pop('checks'); m.pop('objectives')
        m['rigor'].update({'passes': 1, 'adversarial': False})
        i = self.queue_master(master=m)
        p = subprocess.Popen([sys.executable, WORKER, 'once'], env=dict(self.env, FAKE_MODE='ok'), stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        try:
            deadline, r = time.time() + 90, {}
            while time.time() < deadline:
                try:
                    r = self.report(i)
                    if r.get('status') == 'waiting_owner':
                        break
                except (OSError, ValueError):
                    pass
                time.sleep(0.3)
            q = r['question']
            self.assertIn('drafted 1 goal check(s)', q)
            digest = q.split('/masterapprove %s ' % i)[1].split()[0]
            notes = self.t('state', 'procurator-build', 'notes', i); os.makedirs(notes, exist_ok=True)
            json.dump({'text': 'CONTROL: approve-checks 0000000000000000', 'at': 1}, open(os.path.join(notes, '1700000000001-aaaa.json'), 'w'))
            time.sleep(2.5)
            self.assertEqual(self.report(i)['status'], 'waiting_owner', 'a wrong digest approves nothing')
            json.dump({'text': 'CONTROL: approve-checks ' + digest, 'at': 2}, open(os.path.join(notes, '1700000000002-bbbb.json'), 'w'))
            p.wait(150)
        finally:
            if p.poll() is None:
                p.kill()
        self.assertEqual(self.report(i)['status'], 'done')
        self.assertNotIn('the planner must not change this', self.branch_file(i, 'README.md'))
        self.assertIn(['master-planner', True], self.calls())

    def wait_for(self, i, p, want, seconds=120):
        """The run's report once it says `want` in its status, question or message."""
        deadline, r = time.time() + seconds, {}
        while time.time() < deadline and p.poll() is None:
            try:
                r = self.report(i)
                if want in (r.get('status') or '') or want in (r.get('question') or ''):
                    return r
            except (OSError, ValueError):
                pass
            time.sleep(0.3)
        return r

    def note(self, i, text, n):
        notes = self.t('state', 'procurator-build', 'notes', i); os.makedirs(notes, exist_ok=True)
        json.dump({'text': text, 'at': n}, open(os.path.join(notes, '17000000000%02d-aaaa.json' % n), 'w'))

    def test_a_drafted_check_over_the_limit_is_never_cut_the_planner_is_asked_again(self):
        """1.8.5 (Dec 25 2026, a tester's run): a drafted check of more than 4,000 characters was cut at 4,000 and sent for
        approval; the cut script could never pass. Now it is refused and the planner is asked once more, with the reason."""
        m = json.loads(json.dumps(ONE_GOAL))
        m.pop('checks'); m.pop('objectives')
        m['rigor'].update({'passes': 1, 'adversarial': False})
        i = self.queue_master(master=m)
        p = subprocess.Popen([sys.executable, WORKER, 'once'], env=dict(self.env, FAKE_MODE='ok', FAKE_PLAN='long'), stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        try:
            r = self.wait_for(i, p, 'drafted 1 goal check(s)')
            self.assertIn('drafted 1 goal check(s)', r.get('question', ''))
            self.assertEqual(self.branch_file(i, '.procurator/master/goals/g1-01-hola.sh'), '#!/bin/sh\ngrep -q hola src/hello.txt\n', 'the short second draft, whole')
            self.assertIn('g1-01-hola.sh is 5036 characters; the limit is 4000', self.branch_file(i, '.procurator/master/journal.md'))
        finally:
            p.kill()
        self.assertEqual([c for c in self.calls() if c[0] == 'master-planner'], [['master-planner', True]] * 2)

    def test_the_owner_has_a_broken_check_redrafted_while_the_run_is_under_way(self):
        """1.8.5: a goal check that can never pass (here: exit 1) parks its objective; /masterredraft has the planner write the
        set again, the owner approves it by its digest, and the run goes on to the end. A wrong digest approves nothing."""
        m = json.loads(json.dumps(ONE_GOAL))
        m['checks'][0]['script'] = '#!/bin/sh\nexit 1\n'
        m['rigor'].update({'passes': 1, 'adversarial': False})
        i = self.queue_master(master=m)
        p = subprocess.Popen([sys.executable, WORKER, 'once'], env=dict(self.env, FAKE_MODE='ok'), stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        try:
            r = self.wait_for(i, p, 'waiting on parked objective')
            self.assertIn('/masterredraft %s' % i, r.get('question', ''), 'the question says how to have a broken check redrafted')
            self.note(i, 'CONTROL: redraft the check always fails; it should look for hola', 1)
            r = self.wait_for(i, p, 'redrafted the goal checks')
            q = r.get('question', '')
            self.assertIn('redrafted the goal checks (1)', q)
            digest = q.split('/masterapprove %s ' % i)[1].split()[0]
            self.note(i, 'CONTROL: approve-checks 0000000000000000', 2)
            time.sleep(2.5)
            self.assertEqual(self.report(i)['status'], 'waiting_owner', 'a wrong digest approves nothing')
            self.note(i, 'CONTROL: approve-checks ' + digest, 3)
            p.wait(150)
        finally:
            if p.poll() is None:
                p.kill()
        r = self.report(i)
        self.assertEqual(r['status'], 'done', r.get('message'))
        journal = self.branch_file(i, '.procurator/master/journal.md')
        self.assertIn('The owner asked for the goal checks to be redrafted: the check always fails', journal)
        self.assertIn('The owner approved the redrafted goal checks (digest %s): 1 of 1 pass now.' % digest, journal)
        self.assertEqual(self.branch_file(i, '.procurator/master/goals/g1-01-hola.sh'), '#!/bin/sh\ngrep -q hola src/hello.txt\n')
        self.assertNotIn('the planner must not change this', self.branch_file(i, 'README.md'))

    def test_a_refused_upload_stops_the_run_and_tells_the_owner_what_to_do(self):
        """1.8.5: GitHub refuses the branch (here: a workflow file without the Workflows permission). Until now that was a log
        line and the run failed at the very end. Now it asks at once, and goes on after the owner fixed it and said continue."""
        hook = self.t('remote.git', 'hooks', 'pre-receive'); os.makedirs(os.path.dirname(hook), exist_ok=True)
        open(hook, 'w').write('#!/bin/sh\n[ -f "$GIT_DIR/allow" ] && exit 0\necho "refusing to allow a Personal Access Token to create or update workflow .github/workflows/ci.yml without workflow scope" >&2\nexit 1\n')
        os.chmod(hook, 0o755)
        m = json.loads(json.dumps(ONE_GOAL))
        m['rigor'].update({'passes': 1, 'adversarial': False})
        i = self.queue_master(master=m)
        p = subprocess.Popen([sys.executable, WORKER, 'once'], env=dict(self.env, FAKE_MODE='ok'), stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        try:
            r = self.wait_for(i, p, 'cannot upload its branch')
            self.assertIn('Workflows: Read and write', r.get('question', ''))
            self.assertIn('/mastercontinue %s' % i, r['question'])
            self.assertNotIn('master-cycle', [c[0] for c in self.calls()], 'no work was done on a branch that cannot be uploaded')
            open(self.t('remote.git', 'allow'), 'w').write('')
            self.note(i, 'CONTROL: continue', 1)
            p.wait(150)
        finally:
            if p.poll() is None:
                p.kill()
        self.assertEqual(self.report(i)['status'], 'done')

    def test_the_plan_reader_keeps_details_takes_capital_ids_and_refuses_what_it_cannot_read(self):
        """1.8.5: an objective's detail was dropped; "### G1 01-x" was dropped without a word, and the plan then had no checks."""
        sys.path.insert(0, HERE)
        import master as M
        md = '# T\n## Goals\n- G1: the first goal of the plan\n## Checks\n### G1 01-Uno\n```sh\ntrue\n```\n## Objectives\n- o1 [G1]: Title — the detail stays\n'
        s = M.normalize_spec(M.parse_master_md(md)['master'])
        self.assertEqual([(c['goal'], c['name']) for c in s['checks']], [('g1', '01-uno')])
        self.assertEqual((s['objectives'][0]['goals'], s['objectives'][0]['detail']), (['g1'], 'the detail stays'))
        for bad in ('### g1\n```sh\ntrue\n```\n', '```sh\ntrue\n```\n', '### meta uno: dos\n```sh\ntrue\n```\n'):
            with self.assertRaises(ValueError):
                M.parse_master_md('# T\n## Goals\n- g1: the first goal of the plan\n## Checks\n' + bad)

    def test_governor_sleeps_for_the_window_share_quiet_hours_and_the_limit_and_asks_on_a_stall(self):
        """G4: the pacing decisions, without waiting for real windows."""
        sys.path.insert(0, HERE)
        import master as M
        W = load_worker()
        run = M.MasterRun.__new__(M.MasterRun)
        calls = []

        class J:
            cancel_event = __import__('threading').Event()
        run.j, run.W, run.mcfg, run.inbox, run.answers, run.id = J(), W, {}, [], {}, 'f' * 16
        run.spec = {'limits': {'share': 50, 'window_h': 5, 'quiet': '', 'tz': 'America/New_York', 'max_cycles': 200, 'max_days': 14, 'attempts': 3, 'stall': 5}}
        now = time.time()
        run.st = {'paused': False, 'win_start': now - 60, 'win_used': 2.5 * 3600, 'cycle': 3, 'last_progress': 3, 'started': now, 'journal': []}
        run.save = lambda: None
        run.journal = lambda line: None

        def sleep(until, why):
            calls.append(('sleep', round(until - now), why))
            run.st['win_used'] = 0; run.st['limit_until'] = 0; run.spec['limits']['quiet'] = ''
        run.sleep = sleep
        run.ask_owner = lambda q, done, amendable=False: (calls.append(('ask', q)), run.st.update(last_progress=run.st['cycle']))
        run.governor()
        self.assertEqual(calls[0][0], 'sleep'); self.assertAlmostEqual(calls[0][1], 5 * 3600 - 60, delta=3); self.assertIn("window's share", calls[0][2])
        run.st['limit_until'] = now + 900
        run.governor()
        self.assertEqual(calls[1][:1], ('sleep',)); self.assertIn('usage limit', calls[1][2])
        run.st['cycle'] = 9
        run.governor()
        self.assertEqual(calls[2][0], 'ask'); self.assertIn('made no progress in 5 cycles', calls[2][1])
        self.assertEqual(len(calls), 3)


@own_tests_only
class WorkbenchBoxTests(BuilderTest):
    """1.8.0: subscription only, plan-limit waits on ordinary builds, protected repos."""

    def set_cfg(self, **extra):
        cfg = json.load(open(self.t('builder', 'config.json')))
        cfg.update(extra)
        json.dump(cfg, open(self.t('builder', 'config.json'), 'w'))

    def test_an_api_key_in_the_environment_stops_a_build_on_a_subscription_box(self):
        self.set_cfg(subscription_only=True)
        os.makedirs(self.t('builder'), exist_ok=True)
        open(self.t('builder', 'claude-oauth-token'), 'w').write('sk-ant-oat01-' + 'x' * 40)
        i = self.queue()
        self.worker('once', ANTHROPIC_API_KEY='sk-ant-api03-' + 'y' * 40)
        r = self.report(i)
        self.assertEqual(r['status'], 'failed'); self.assertIn('ANTHROPIC_API_KEY is set', r['message'])
        i = self.queue('e' * 16)
        out = self.worker('once')
        self.assertEqual(self.report(i)['status'], 'done', out.stderr[-1500:])
        calls = [json.loads(l) for l in open(self.t('calls.log'))]
        self.assertIn(['token-seen', 53], calls); self.assertNotIn(['apikey-seen'], calls)

    def test_no_sign_in_on_a_subscription_box_is_said_plainly(self):
        self.set_cfg(subscription_only=True)
        i = self.queue()
        self.worker('once')
        self.assertIn('No Claude sign-in on this box', self.report(i)['message'])

    def test_a_plan_limit_waits_for_the_reset_and_the_same_conversation_continues(self):
        i = self.queue()
        out = self.worker('once', mode='limit')
        r = self.report(i)
        self.assertEqual(r['status'], 'done', out.stderr[-1500:])
        agents = [c for c in (json.loads(l) for l in open(self.t('calls.log'))) if c[0] == 'agent']
        self.assertEqual(len(agents), 2); self.assertNotIn('continue', agents[0]); self.assertIn('continue', agents[1])
        self.assertIn('running', [e['status'] for e in r['events']])

    def test_add_repo_on_the_box_needs_a_protected_branch_and_no_deploy_on_push(self):
        self.set_cfg(require_protected=True)
        out = self.worker('add-repo', 'example-user/other', '--test', 'npm test', FAKE_PROTECTED='false')
        self.assertEqual(out.returncode, 1); self.assertIn('is not protected on GitHub', out.stdout)
        out = self.worker('add-repo', 'example-user/other', '--test', 'npm test', FAKE_WORKFLOW='on: push\njobs:\n  d:\n    steps:\n      - run: npm run deploy\n')
        self.assertEqual(out.returncode, 1); self.assertIn('deploy.yml', out.stdout)
        out = self.worker('add-repo', 'example-user/other', '--test', 'npm test', '--install', 'npm ci', FAKE_WORKFLOW='on:\n  push:\n    branches: [main]\njobs:\n  d:\n    steps:\n      - run: npm run deploy\n')
        self.assertEqual(out.returncode, 0, out.stdout)
        self.assertEqual(json.load(open(self.t('builder', 'config.json')))['repos']['example-user/other']['install'], 'npm ci')

    def test_the_verdict_is_explicit_and_pure(self):
        """X-LAB packet 01: rigor_check, rigor_verdict, review_outcome and run_verdict, positive and negative."""
        sys.path.insert(0, HERE)
        import master as M
        ok, off = M.rigor_check('passed'), M.rigor_check('disabled', required=False, reason='not asked for')
        clean = {'t1': ok, 't2': ok, 't3': off, 't4': ok, 't5': ok, 't6': off}
        self.assertEqual(M.rigor_verdict(clean), {'state': 'clean', 'clean': True, 'reasons': [], 'retry': False})
        # a required check cannot be "disabled": it is missing
        self.assertEqual(M.rigor_check('disabled', reason='no command')['outcome'], 'incomplete')
        with self.assertRaises(ValueError):
            M.rigor_check('skipped')
        miss = dict(clean, t3=M.rigor_check('incomplete', reason='no coverage command'), t6=M.rigor_check('incomplete', reason='no mutation command'))
        v = M.rigor_verdict(miss)
        self.assertEqual((v['state'], v['clean'], v['retry']), ('blocked', False, False))
        self.assertEqual(v['reasons'], ['T3 coverage: no coverage command', 'T6 mutation testing: no mutation command'])
        v = M.rigor_verdict(dict(clean, t4=M.rigor_check('incomplete', reason='no verdict', retry=True)))
        self.assertEqual((v['state'], v['retry']), ('blocked', True))
        v = M.rigor_verdict(dict(miss, t1=M.rigor_check('failed', reason='2 tests fail')))
        self.assertEqual(v['state'], 'needs_changes'); self.assertEqual(len(v['reasons']), 3)
        # T4: request_changes always fails the check, whatever the severity filter leaves
        c, f = M.review_outcome({'verdict': 'request_changes', 'summary': 'Needs work.', 'issues': []})
        self.assertEqual((c['outcome'], c['retry'], f), ('failed', True, []))
        c, f = M.review_outcome({'verdict': 'request_changes', 'summary': 'x', 'issues': [{'severity': 'low', 'file': 'a.py', 'text': 'Rename y.'}]})
        self.assertEqual((c['outcome'], len(f)), ('failed', 1))
        c, f = M.review_outcome({'verdict': 'request_changes', 'summary': 'x', 'issues': [{'severity': 'high', 'text': 'Bug.'}, {'severity': 'low', 'text': 'Nit.'}]})
        self.assertEqual([x['title'] for x in f], ['Review: Bug.'])
        for bad in ({'verdict': 'approve', 'summary': '  ', 'issues': []}, {'verdict': 'unclear', 'summary': 'garbage'}, {'verdict': 'unavailable'}, {}, None, 'approve'):
            self.assertEqual(M.review_outcome(bad)[0]['outcome'], 'incomplete', bad)
        self.assertEqual(M.review_outcome({'verdict': 'approve', 'summary': 'Meets the goals.', 'issues': []})[0]['outcome'], 'passed')
        # the run: every reason is kept; verified only when nothing is missing
        good = M.rigor_verdict(clean)
        self.assertEqual(M.run_verdict(['g1.sh'], ['g1.sh'], 2, 2, good), {'passed': True, 'state': 'verified', 'reasons': []})
        v = M.run_verdict(['g1.sh'], ['g1.sh'], 0, 2, M.rigor_verdict(miss))
        self.assertEqual((v['passed'], v['state']), (False, 'blocked'))
        self.assertEqual(v['reasons'][:2], ['T3 coverage: no coverage command', 'T6 mutation testing: no mutation command'])
        self.assertIn('0 of the 2 rigor passes', v['reasons'][2])
        v = M.run_verdict(['g1.sh', 'g2.sh'], ['g1.sh'], 2, 2, good)
        self.assertEqual((v['passed'], v['state']), (False, 'needs_changes')); self.assertIn('g2.sh', v['reasons'][0])
        self.assertEqual(M.run_verdict(['g1.sh'], ['g1.sh'], 2, 2, None)['reasons'], ['No rigor pass ran.'])
        self.assertFalse(M.run_verdict([], [], 2, 2, good)['passed'])
        # packet 02: bound to the tested commit and the published head; a different head is STALE, even a metadata-only one
        a, b = 'a' * 40, 'b' * 40
        self.assertEqual(M.run_verdict(['g1.sh'], ['g1.sh'], 2, 2, good, tested=a, published=a), {'passed': True, 'state': 'verified', 'reasons': []})
        v = M.run_verdict(['g1.sh'], ['g1.sh'], 2, 2, good, tested=a, published=b)
        self.assertEqual((v['passed'], v['state']), (False, 'stale'))
        self.assertEqual(v['reasons'], ['STALE: the branch on GitHub is at bbbbbbbbbbbb, not the tested commit aaaaaaaaaaaa.'])
        self.assertEqual(M.run_verdict(['g1.sh'], ['g1.sh'], 0, 2, M.rigor_verdict(miss), tested=a, published=b)['state'], 'stale', 'STALE comes first')
        for tested, published in ((a, ''), (a, None), ('', a), ('not-a-sha', a)):
            self.assertFalse(M.run_verdict(['g1.sh'], ['g1.sh'], 2, 2, good, tested=tested, published=published)['passed'], (tested, published))
        base = ({'goals': [{'id': 'g1', 'text': 'x'}], 'rigor': {'passes': 2}}, {'g1-01.sh': 'grep -q hola f'}, {'test': './test.sh', 'coverage': None, 'worker': '1.8.0'})
        d = M.tested_inputs(*base)
        self.assertRegex(d, r'^[0-9a-f]{16}$'); self.assertEqual(d, M.tested_inputs(*base))
        for changed in (({'goals': [{'id': 'g1', 'text': 'y'}], 'rigor': {'passes': 2}}, base[1], base[2]), (base[0], {'g1-01.sh': 'true'}, base[2]),
                        (base[0], base[1], dict(base[2], coverage='make cov')), (base[0], base[1], dict(base[2], worker='1.8.1'))):
            self.assertNotEqual(M.tested_inputs(*changed), d, changed)

    def test_pure_helpers(self):
        W = load_worker()
        now = 1797700000.0
        self.assertEqual(W.plan_limit('Claude AI usage limit reached|%d' % (now + 600), now), (True, now + 600))
        self.assertEqual(W.plan_limit('All good', now), (False, None))
        self.assertEqual(W.plan_limit('usage limit reached', now), (True, None))
        self.assertTrue(W.plan_limit("You've hit your limit · resets 3pm (America/New_York)", now)[1] > now)
        self.assertEqual(W.push_deploy_workflows({'a.yml': 'on: [push]\njobs:\n  x:\n    steps:\n      - run: firebase deploy\n',
                                                  'b.yml': 'on:\n  push:\n    tags: [v*]\njobs:\n  x:\n    steps:\n      - run: npm publish\n',
                                                  'c.yml': 'on: push\njobs:\n  t:\n    steps:\n      - run: pytest\n'}), ['a.yml'])
        sys.path.insert(0, HERE)
        import master as M
        p = M.parse_master_md(open(os.path.join(HERE, '..', '..', 'config', 'MASTER.example.md')).read()) if os.path.exists(os.path.join(HERE, '..', '..', 'config', 'MASTER.example.md')) else None
        if p:
            spec = M.normalize_spec(p['master'])
            self.assertEqual([c['name'] for c in spec['checks']], ['01-arithmetic', '02-zero', '01-cli', '02-bad-input'])
            self.assertEqual(spec['limits']['cycle_minutes'], 20); self.assertEqual(spec['frozen'], ['.github/', 'LICENSE'])
        self.assertEqual(M.weakening_problems('+++ b/tests/test_a.py\n-    assert x == 1\n+    @pytest.mark.skip\n', ['tests/test_b.py']),
                         ['deleted test file(s): tests/test_b.py', 'added a skip or "only" marker in tests/test_a.py', 'removed assertions in tests/test_a.py'])
        self.assertEqual(M.weakening_problems('+++ b/src/a.py\n-    assert x\n', []), [])
        with self.assertRaises(ValueError):
            M.normalize_spec({'goals': [{'id': 'g1', 'text': 'short'}]})
        with self.assertRaises(ValueError):
            M.normalize_spec({'goals': [{'id': 'g1', 'text': 'a long enough goal'}, {'id': 'g2', 'text': 'another long goal'}],
                              'checks': [{'goal': 'g1', 'name': '01-x', 'script': 'true'}]})


FAKE_SETTLING_AGENT = r'''#!/usr/bin/env python3
# 1.8.10: a project with a fault its goal check does not see (div by zero), and a rigor pass whose adversarial tests find it.
import json, os, re, sys
if '--version' in sys.argv: print('fake 1.0'); sys.exit(0)
if '--help' in sys.argv: print('--permission-mode --disallowedTools --allowedTools -p --output-format'); sys.exit(0)
log, prompt = os.environ['FAKE_LOG'], sys.argv[sys.argv.index('-p') + 1]
adv, judge = os.environ.get('FAKE_ADV', ''), os.environ.get('FAKE_JUDGE', '')
def note(*x): open(log, 'a').write(json.dumps(list(x)) + '\n')
def done(text): print(json.dumps({'type': 'result', 'subtype': 'success', 'is_error': False, 'result': text, 'total_cost_usd': 0.25})); sys.exit(0)
def count(name):
    p = os.path.join(os.path.dirname(log), 'count-' + name)
    n = int(open(p).read()) + 1 if os.path.exists(p) else 1
    open(p, 'w').write(str(n)); return n
if '--permission-mode' in sys.argv and sys.argv[sys.argv.index('--permission-mode') + 1] == 'default':
    if 'judge failing tests' not in prompt: done('Review: ' + json.dumps({'verdict': 'approve', 'summary': 'The change meets the goals.', 'issues': []}))
    names = [x['name'] for x in json.loads(next(l for l in prompt.splitlines() if l.startswith('[{')))]
    n = count('judge'); note('judge', len(names))
    if judge == 'down': done('I could not decide.')
    if judge == 'late' and n == 1: done(json.dumps({'valid': {x: True for x in names}}))
    if judge == 'all wrong': done(json.dumps({'valid': {x: False for x in names}}))
    done(json.dumps({'valid': {x: 'third' not in x for x in names}}))
FILE = 'tests/test_adversarial.py'
HEAD = "import sys, unittest\nsys.path.insert(0, 'src')\nimport calc\n\n\nclass Edge(unittest.TestCase):\n"
RIGHT = "    def test_zero(self):\n        self.assertIsNone(calc.div(1, 0))\n\n"
WRONG = "    def test_third(self):\n        self.assertEqual(calc.div(1, 3), 0.3)\n\n"
FINE = "    def test_negative(self):\n        self.assertEqual(calc.div(-4, 2), -2)\n\n"
FIXED = 'def add(a, b):\n    return a + b\n\n\ndef div(a, b):\n    return a / b if b else None\n'
if 'ADVERSARIAL' in prompt:
    n = count('adversarial'); note('adversarial', n)
    if n > 1 or not adv: done('No new tests needed.')
    many = ''.join("    def test_zero_%02d(self):\n        self.assertIsNone(calc.div(%d, 0))\n\n" % (i, i) for i in range(23))
    open(FILE, 'w').write(HEAD + FINE + (many if adv == 'many' else WRONG if adv == 'wrong only' else RIGHT + (WRONG if adv == 'mixed' else '')))
    done('TEST test_zero | g1 | fails | a zero divisor crashes it')
obj = prompt.split("THIS CYCLE'S OBJECTIVE (")[1]
title = obj.split('): ', 1)[1].splitlines()[0]
note('cycle', obj.split(')')[0], title)
if "GitHub's check" in title:
    note('ci-said', 'src/bye.txt is missing' in prompt)
    if os.environ.get('FAKE_CI') == 'never': done('DONE: nothing is wrong here')
    open('src/bye.txt', 'w').write('bye\n'); done('Added it.\nDONE: src/bye.txt is there')
if 'change nothing but' in prompt:
    s = open(FILE).read().replace(WRONG, '')
    if os.environ.get('FAKE_GUT') and count('gut') == 1: s = s.replace('self.assertIsNone(calc.div(1, 0))', 'self.assertTrue(calc)')
    open(FILE, 'w').write(s); done('Took it out.\nDONE: the test is gone')
if 'could not be read from the output' in prompt:
    s = open(FILE).read()
    if 'Judged wrong, so correct or remove' in prompt: open(FILE, 'w').write(s.replace(WRONG, '')); done('DONE: the suite passes')
    if os.environ.get('FAKE_GUT') and count('gut') == 1: open(FILE, 'w').write(HEAD + FINE); done('DONE: the suite passes')
    open('src/calc.py', 'w').write(FIXED); done('WRONG TEST: test_third: a third is not 0.3')
if 'another session wrote them' in prompt:
    if os.environ.get('FAKE_GUT') == 'delete' and count('delete') == 1: os.remove(FILE); done('DONE: they pass')
    if adv == 'wrong only': done('WRONG TEST: test_third: a third is not 0.3')
    open('src/calc.py', 'w').write(FIXED); done('A zero divisor gives None.\nWRONG TEST: test_third: a third is not 0.3\nDONE: they pass')
open('src/calc.py', 'w').write(FIXED.replace(' if b else None', '')); done('Added div.\nDONE: it divides')
'''

DIVIDES = {'goals': [{'id': 'g1', 'text': 'src/calc.py has div(a, b), which divides and gives None for a zero divisor.'}],
           'checks': [{'goal': 'g1', 'name': '01-div', 'script': '#!/bin/sh\npython3 -c "import sys; sys.path.insert(0, \'src\'); import calc; assert calc.div(6, 2) == 3"\n'}],
           'objectives': [{'id': 'o1', 'title': 'Add div to src/calc.py', 'goals': ['g1']}], 'paths': ['src/'], 'frozen': ['README.md'],
           'rigor': {'passes': 2, 'reruns': 1, 'adversarial': True, 'reviewer': 'api'}, 'limits': {'cycle_minutes': 5, 'attempts': 3, 'stall': 6}}


class SettlesItsOwnTestsTests(MasterRunTests):
    """1.8.10 / master 1.5.0 (the iCloud run of Dec 26 2026): a run whose adversarial tests fail settles them itself and hands over tested code.
    Until then it dropped them when it could not read which ones failed, and a draft went out NOT VERIFIED."""

    def setUp(self):
        super().setUp()
        self.python_project()
        with open(self.t('bin', 'claude-master'), 'w') as f:
            f.write(FAKE_SETTLING_AGENT)
        cfg = json.load(open(self.t('builder', 'config.json')))
        cfg['tools']['claude'], cfg['name'], cfg['label'] = self.t('bin', 'claude-master'), 'mac', 'Workbench'
        cfg['master'] = {'orch_wait_s': 0, 'beat_s': 1, 'ask_report_s': 0.5, 'sleep_report_s': 0.5, 'ci_start_s': 0, 'ci_poll_s': 0.1, 'ci_wait_s': 1}
        json.dump(cfg, open(self.t('builder', 'config.json'), 'w'))

    def go(self, master=None, **env):
        i = self.queue_master(master=master or DIVIDES)
        out = self.worker('once', timeout=300, **env)
        self.assertEqual(out.returncode, 0, out.stderr[-3000:])
        with open(self.t('builds', i, 'master', 'state.json')) as f:
            return i, self.report(i), json.load(f)

    def cycles_(self):
        return [c[1:] for c in self.calls() if c[0] == 'cycle']

    def assertVerified(self, i, r):
        self.assertTrue(r['verification']['passed'], (r['summary'], self.box_report(i)[-3000:]))
        self.assertIn('if b else None', self.branch_file(i, 'src/calc.py'), 'the fault the tests found is repaired in the code')
        self.assertIn('def test_zero', self.branch_file(i, 'tests/test_adversarial.py'), 'the test that found it stays')

    def test_failing_adversarial_tests_are_settled_without_a_test_report(self):
        i, r, st = self.go(FAKE_ADV='right')
        self.assertVerified(i, r)
        self.assertEqual([c[1] for c in self.cycles_()], ['Add div to src/calc.py', 'Make 1 adversarial test pass: test_zero'])
        self.assertTrue(os.path.getsize(self.t('builds', i, 'master', 'adversarial-1.patch')) > 100, 'what the session wrote is kept on the box')

    def test_a_wrong_test_is_corrected_and_the_right_one_keeps_its_force(self):
        i, r, st = self.go(FAKE_ADV='mixed', FAKE_GUT='1')
        self.assertVerified(i, r)
        self.assertNotIn('test_third', self.branch_file(i, 'tests/test_adversarial.py'))
        self.assertIn('assertIsNone', self.branch_file(i, 'tests/test_adversarial.py'))
        self.assertIn('it also changed tests that were not judged wrong: def test_zero(self):', self.box_report(i))
        self.assertIn('Adversarial tests judged wrong', self.box_report(i))

    def test_a_test_the_agent_calls_wrong_is_judged_again(self):
        i, r, st = self.go(FAKE_ADV='mixed', FAKE_JUDGE='late')
        self.assertVerified(i, r)
        self.assertIn('A second reader agrees that test_third', self.box_report(i))
        self.assertNotIn('test_third', self.branch_file(i, 'tests/test_adversarial.py'))

    def test_a_wrong_test_that_is_all_that_is_left_is_settled_too(self):
        i, r, st = self.go(FAKE_ADV='wrong only', FAKE_JUDGE='late')
        self.assertTrue(r['verification']['passed'], r['summary'])
        self.assertNotIn('test_third', self.branch_file(i, 'tests/test_adversarial.py'))
        self.assertIn('nothing changed. 1 of 1 still fail. A second reader agrees', self.box_report(i))

    def test_a_failing_test_cannot_be_deleted_to_make_it_pass(self):
        i, r, st = self.go(FAKE_ADV='right', FAKE_GUT='delete')
        self.assertVerified(i, r)
        self.assertIn('deleted test file(s): tests/test_adversarial.py', self.box_report(i))

    def test_no_verdict_from_the_judge_is_not_a_pass(self):
        i, r, st = self.go(FAKE_ADV='right', FAKE_JUDGE='down')
        self.assertVerified(i, r)
        self.assertIn('Make 1 adversarial test pass: test_zero', [c[1] for c in self.cycles_()])

    def test_all_wrong_ones_are_dropped_and_said(self):
        i, r, st = self.go(FAKE_ADV='mixed', FAKE_JUDGE='all wrong')
        self.assertTrue(r['verification']['passed'], r['summary'])
        self.assertEqual(self.branch_file(i, 'tests/test_adversarial.py'), '')
        self.assertIn('Adversarial tests judged wrong (kept in adversarial-1.patch on the box): test_third', self.box_report(i))

    def test_many_failing_tests_all_get_an_objective(self):
        i, r, st = self.go(FAKE_ADV='many')
        self.assertVerified(i, r)
        named = [n for o in st['objectives'] for n in o.get('tests') or []]
        self.assertEqual(len(named), 23); self.assertEqual(len(set(named)), 23)
        self.assertEqual([c[1] for c in self.calls() if c[0] == 'judge'], [10, 10, 3], 'ten at a time: the controller reads twelve at most')
        self.assertEqual({o['status'] for o in st['objectives']}, {'done'})
        self.assertLessEqual(len(self.cycles_()), 3, 'one repair closes every objective whose tests now pass')

    def test_when_the_output_names_no_test_a_cycle_settles_the_suite(self):
        cfg = json.load(open(self.t('builder', 'config.json')))
        cfg['repos']['example-user/demo']['test'] = 'sh -c "%s -m unittest discover -s tests >/dev/null 2>&1 || { echo it failed; exit 1; }"' % sys.executable
        json.dump(cfg, open(self.t('builder', 'config.json'), 'w'))
        i, r, st = self.go(FAKE_ADV='mixed', FAKE_GUT='1')
        self.assertVerified(i, r)
        self.assertNotIn('test_third', self.branch_file(i, 'tests/test_adversarial.py'))
        self.assertEqual([c[1] for c in self.cycles_()], ['Add div to src/calc.py'] + ['Settle the adversarial tests that fail'] * 3)
        self.assertIn('removed assertions in tests/test_adversarial.py', self.box_report(i))
        self.assertIn('A second reader agrees that test_third is wrong', self.box_report(i))

    def test_github_checks_that_fail_are_repaired_before_the_owner_sees_the_draft(self):
        i, r, st = self.go(FAKE_CI='real')
        self.assertTrue(r['verification']['passed'], r['summary'])
        self.assertIn('Make GitHub\'s check "full suite" pass', [c[1] for c in self.cycles_()])
        self.assertIn(['ci-said', True], self.calls(), 'the agent is given the failing test and its message from the log')
        self.assertIn("| T8 GitHub's own checks | passed | yes |", self.box_report(i))

    def test_a_github_check_that_passes_when_run_again_is_said_and_not_a_finding(self):
        i, r, st = self.go(FAKE_CI='flaky')
        self.assertTrue(r['verification']['passed'], r['summary'])
        self.assertIn('windows failed once and passed when run again', self.box_report(i))
        self.assertEqual(len(self.cycles_()), 1)

    def test_a_github_check_that_failed_before_the_run_is_not_the_runs(self):
        i, r, st = self.go(FAKE_CI='base')
        self.assertTrue(r['verification']['passed'], r['summary'])
        self.assertEqual(len(self.cycles_()), 1)

    def test_another_apps_green_check_of_the_same_name_does_not_hide_the_failing_one(self):
        i, r, st = self.go(FAKE_CI='other-app')
        self.assertTrue(r['verification']['passed'], r['summary'])
        self.assertIn('Make GitHub\'s check "full suite" pass', [c[1] for c in self.cycles_()], 'before 1.8.11 the other app\'s pass cleared it: verified with nothing repaired')

    def stays_red(self, ci):
        """A run whose GitHub check never passes: it works on it for three rounds, then asks the owner. Never verified. (report, state)"""
        i = self.queue_master(master=DIVIDES)
        p = subprocess.Popen([sys.executable, WORKER, 'once'], env=dict(self.env, FAKE_MODE='ok', FAKE_CI=ci), stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        try:
            deadline, r = time.time() + 240, {}
            while time.time() < deadline:
                try:
                    r = self.report(i)
                    if r.get('status') in ('waiting_owner', 'done', 'failed'):
                        break
                except (OSError, ValueError):
                    pass
                time.sleep(0.3)
        finally:
            p.kill(); p.wait()
        with open(self.t('builds', i, 'master', 'state.json')) as f:
            return r, json.load(f)

    def test_a_failure_that_stays_is_never_verified_whatever_another_app_says(self):
        r, st = self.stays_red('other-app-never')
        self.assertEqual(r.get('status'), 'waiting_owner', r)
        self.assertIn('still fails after three rounds of work', r['question'])
        self.assertFalse((r.get('verification') or {}).get('passed'))
        seen = [c for c in st['ci_seen'] if c['decision'] == 'failed']
        self.assertEqual([(c['name'], c['app'], c['id']) for c in seen], [('full suite', 'github-actions', 2)], 'which check, by which app, is kept for the reviewer')
        self.assertIn('test_bye', seen[0]['why'])

    def test_a_check_that_fails_on_the_base_for_another_test_is_this_runs(self):
        r, st = self.stays_red('base-other')
        self.assertEqual(r.get('status'), 'waiting_owner', 'the base failed test_old; the candidate fails test_bye: not the same failure. %r' % (r,))
        self.assertIn('Make GitHub\'s check "old check" pass', [c[1] for c in self.cycles_()])
        self.assertIn('not shown to be the same failure', ' '.join(c['why'] for c in st['ci_seen']))

    def test_github_checks_still_running_never_count_as_passed(self):
        i, r, st = self.go(FAKE_CI='slow')
        self.assertFalse(r['verification']['passed'])
        self.assertIn("GitHub's checks were still running", ' '.join(r['verification']['gaps']))

    def test_no_github_checks_change_nothing(self):
        i, r, st = self.go()
        self.assertTrue(r['verification']['passed'], r['summary'])
        self.assertIn("| T8 GitHub's own checks | disabled | no |", self.box_report(i))

    def test_what_can_never_pass_is_said_at_the_start(self):
        m = json.loads(json.dumps(DIVIDES)); m['rigor'].update(coverage=80)
        i, r, st = self.go(master=m)
        journal = self.branch_file(i, '.procurator/master/journal.md')
        self.assertLess(journal.index('cannot end as verified'), journal.index('Cycle 1'))


for _name in dir(MasterRunTests):                      # the harness, not its tests again
    if _name.startswith('test') and _name not in SettlesItsOwnTestsTests.__dict__:
        setattr(SettlesItsOwnTestsTests, _name, None)


class OtherTestsTouchedTests(unittest.TestCase):
    """master 1.5.0: only the tests judged wrong may change in a cycle that corrects them."""

    PY = 'import x\n\nclass T:\n    def test_a(self):\n        self.assertEqual(x.a(), 1)\n\n    def test_ab(self):\n        self.assertEqual(x.b(), 2)\n'
    JS = "import {a} from './a.mjs';\ntest('adds', () => {\n  assert.equal(a(1), 2);\n});\ntest('takes away', () => {\n  assert.equal(a(3), 2);\n});\n"

    def touched(self, old, new, *wrong):
        sys.path.insert(0, os.path.dirname(WORKER))
        import master as M
        return M.other_tests_touched(old, new, wrong)

    def test_python(self):
        a = 'test_a (test_x.T.test_a)'
        self.assertEqual(self.touched(self.PY, self.PY.replace('x.a(), 1', 'x.a(), 3'), a), [])
        self.assertEqual(self.touched(self.PY, self.PY.replace('    def test_a(self):\n        self.assertEqual(x.a(), 1)\n\n', ''), a), [])
        self.assertEqual(self.touched(self.PY, self.PY.replace('x.b(), 2', '2, 2'), a), ['def test_ab(self):'], 'a longer name is another test')
        self.assertEqual(self.touched(self.PY, self.PY.replace('def test_ab(self):\n', 'def test_ab(self):\n        return\n'), a), ['def test_ab(self):'])
        self.assertEqual(self.touched(self.PY, '', a), ['def test_ab(self):'], 'an emptied or deleted file takes the others along')
        self.assertEqual(self.touched(self.PY, self.PY + '\n    def test_new(self):\n        pass\n', a), [])
        self.assertEqual(self.touched(self.PY, self.PY.replace('x.b(), 2', '2, 2'), '\u2026st_ab (test_x.T.test_ab)'), [], 'a long name is reported without its beginning')
        self.assertEqual(self.touched(self.PY, self.PY.replace('x.b(), 2', '2, 2'), '\u2026t_x.T.test_ab)'), [])

    def test_node(self):
        self.assertEqual(self.touched(self.JS, self.JS.replace('a(1), 2', 'a(1), 3'), 'adds'), [])
        self.assertEqual(self.touched(self.JS, self.JS.replace('a(3), 2', '2, 2'), 'suite \u203a adds'), ["test('takes away', () => {"])


class GithubChecksReaderTests(unittest.TestCase):
    """master 1.5.0, T8: what is read from GitHub, without a run around it."""

    def reader(self, answers):
        sys.path.insert(0, HERE)
        import master as M
        r = next(c for c in vars(M).values() if isinstance(c, type) and hasattr(c, 'ci_runs')).__new__(
            next(c for c in vars(M).values() if isinstance(c, type) and hasattr(c, 'ci_runs')))
        r.j = type('J', (), {'run_cmd': lambda self, cmd, cwd, timeout, **k: next(((0, v) for key, v in answers.items() if key in cmd[-1]), (1, 'HTTP 403'))})()
        r.W, r.gh, r.repo, r.jobd = load_worker(), 'gh', '/', {'repo': 'example-user/demo'}
        return r

    def test_a_token_that_may_not_read_checks_reads_actions(self):
        r = self.reader({'actions/runs?head_sha=': json.dumps({'workflow_runs': [{'id': 5, 'name': 'tests'}]}),
                         'actions/runs/5/jobs': json.dumps({'jobs': [{'id': 7, 'name': 'unit', 'status': 'completed', 'conclusion': 'failure'}]})})
        rows = r.ci_runs('a' * 40)
        self.assertEqual([(x['id'], x['name'], x['app']) for x in rows], [(7, 'unit', 'github-actions')])
        self.assertEqual(list(r.ci_failing(rows)), ['unit'])

    def test_nothing_readable_is_not_the_same_as_no_checks(self):
        self.assertIsNone(self.reader({}).ci_runs('a' * 40))
        self.assertEqual(self.reader({'/check-runs': '{"check_runs": []}'}).ci_runs('a' * 40), [])

    def test_only_a_later_attempt_of_the_same_job_clears_a_failure(self):
        row = lambda i, end, suite=1, attempt=None: {'id': i, 'name': 'unit', 'status': 'completed', 'conclusion': end, 'app': 'github-actions', 'suite': suite, 'attempt': attempt}
        failing = lambda rows: sorted(r['id'] for r in self.reader({}).ci_failing(rows).values())
        self.assertEqual(failing([row(1, 'failure'), row(2, 'success')]), [], 'the same check suite: the job was run again and passed')
        self.assertEqual(failing([row(2, 'success'), row(1, 'failure')]), [], 'in whatever order GitHub sends them')
        self.assertEqual(failing([row(2, 'success'), row(1, 'failure'), row(1, 'failure'), row(2, 'success')]), [], 'and however often')
        self.assertEqual(failing([row(1, 'success'), row(2, 'failure')]), [2], 'a later failure is the result')
        self.assertEqual(failing([row(1, 'failure'), row(2, 'success', suite=2)]), [1], 'the branch and its pull request are two runs: one passing does not clear the other')
        self.assertEqual(failing([row(1, 'failure'), row(2, 'success', suite=None)]), [1], 'nothing says a row without a suite is the same job')
        self.assertEqual(failing([row(1, 'failure'), row(2, 'skipped')]), [1], 'an attempt that was skipped is no result')
        self.assertEqual(failing([row(9, 'failure', attempt=1), row(3, 'success', attempt=2)]), [], 'the attempt number, where GitHub gives one, decides')
        both = self.reader({}).ci_failing([row(1, 'failure'), dict(row(2, 'failure', suite=2), app='ci-b')])
        self.assertEqual(sorted(both), ['unit [ci-b]', 'unit [github-actions]'], 'two failing checks of one name are two findings')

    def test_a_log_ends_at_its_last_error(self):
        z = '2026-12-26T10:00:00.0000000Z '
        log = ''.join(z + l + '\n' for l in ('not ok    3  the browser starts', '1 of 30 checks failed', '##[error]Process completed with exit code 1.', 'Post job cleanup.', '##[warning]Node.js 20 is deprecated.'))
        words = self.reader({'/logs': log}).ci_words({'id': 1, 'name': 'gate', 'app': 'github-actions', 'said': ''})
        self.assertIn('the browser starts', words); self.assertNotIn('deprecated', words); self.assertNotIn('2026-12-26T', words)


class GithubCheckIdentityTests(unittest.TestCase):
    """master 1.6.0 (packet T8): a green check clears a failure only as a later attempt of the same job. GitHub is played by Hub: check
    runs as its API sends them, in pages."""

    C, B = 'c' * 40, 'b' * 40

    class Hub:
        def __init__(self, commits, size=100, broken=(), denied=False):
            self.commits, self.size, self.broken, self.denied, self.asked, self.reruns = commits, size, broken, denied, [], {}

        def run_cmd(self, cmd, cwd, timeout, **k):
            url = cmd[4] if cmd[2] == '-X' else cmd[2]
            self.asked.append(url)
            if cmd[2:4] == ['-X', 'POST']:
                job = int(url.split('/jobs/')[1].split('/')[0])
                for rows in self.commits.values():
                    rows += [dict(self.reruns.pop(job))] if job in self.reruns else []
                return 0, ''
            if self.denied:
                return 1, self.denied if isinstance(self.denied, str) else 'gh: Resource not accessible by personal access token (HTTP 403)'
            if '/logs' in url:                           # an Actions job's log: here, what the row's summary says
                job = int(url.split('/jobs/')[1].split('/')[0])
                return 0, ''.join('2026-12-28T10:00:00.0000000Z %s\n' % l for rows in self.commits.values() for x in rows if x['id'] == job for l in x['output']['summary'].splitlines())
            if '/annotations' in url:
                return 1, 'gh: Not Found (HTTP 404)'
            if any(b in url for b in self.broken):
                return 1, 'gh: Bad Gateway (HTTP 502)'
            sha = url.split('/commits/')[1].split('/')[0]
            n = int(url.split('page=')[-1])
            rows = self.commits.get(sha, [])
            return 0, json.dumps({'total_count': len(rows), 'check_runs': rows[(n - 1) * self.size:n * self.size]})

    @staticmethod
    def job(i, end, name='unit', app='github-actions', suite=1, said='test_alpha', head=None):
        return {'id': i, 'name': name, 'status': 'completed' if end else 'in_progress', 'conclusion': end, 'app': {'slug': app}, 'check_suite': {'id': suite},
                'head_sha': head, 'output': {'summary': said}, 'html_url': 'https://github.example/%d' % i}

    def run_(self, rows, base=(), **hub):
        sys.path.insert(0, HERE)
        import master as M
        cls = next(c for c in vars(M).values() if isinstance(c, type) and hasattr(c, 'ci_runs'))
        r = cls.__new__(cls)
        cfg = hub.pop('cfg', {})
        r.j = self.Hub({self.C: [dict(x, head_sha=x['head_sha'] or self.C) for x in rows], self.B: [dict(x, head_sha=self.B) for x in base]}, **hub)
        r.j.cancel_event = type('E', (), {'wait': lambda self, s: False})()
        r.W, r.gh, r.repo, r.jobd, r.said = load_worker(), 'gh', '/', {'repo': 'example-user/demo'}, []
        r.st, r.mcfg = {'base': self.B}, dict({'ci_start_s': 0, 'ci_wait_s': 0, 'ci_poll_s': 0}, **cfg)
        r.journal, r.report = r.said.append, lambda *a, **k: None
        return r

    def outcome(self, rows, base=(), **hub):
        r = self.run_(rows, base, **hub)
        check, findings = r.github_checks(self.C)
        return check['outcome'], check, findings, r

    # 1. the same name is not the same job
    def test_another_app_cannot_clear_a_failure(self):
        j = self.job
        for end in ('success', 'skipped', 'neutral'):
            out, check, findings, r = self.outcome([j(1, 'failure'), j(2, end, app='ci-b', suite=2)])
            self.assertEqual(out, 'failed', end)
            self.assertEqual([f['ci'] for f in findings], ['unit'])
        self.assertEqual(self.outcome([j(2, 'success', app='ci-b', suite=2), j(1, 'failure')])[0], 'failed', 'in either order')

    def test_another_workflow_or_another_matrix_job_cannot_clear_a_failure(self):
        j = self.job
        self.assertEqual(self.outcome([j(1, 'failure', suite=1), j(2, 'success', suite=2)])[0], 'failed', 'two workflows (or the push and the pull request) with a job of one name')
        out, check, findings, r = self.outcome([j(1, 'failure', name='unit (3.12)'), j(2, 'success', name='unit (3.13)'), j(3, 'success', name='unit (3.14)')])
        self.assertEqual((out, [f['ci'] for f in findings]), ('failed', ['unit (3.12)']))

    # 2. a real second attempt does
    def test_a_later_passing_attempt_of_the_same_job_clears_it(self):
        j = self.job
        self.assertEqual(self.outcome([j(1, 'failure'), j(2, 'success')])[0], 'passed')
        self.assertEqual(self.outcome([j(2, 'success'), j(1, 'failure'), j(2, 'success'), j(1, 'failure')])[0], 'passed', 'out of order, and sent twice')
        self.assertEqual(self.outcome([j(1, 'success'), j(2, 'failure')])[0], 'failed', 'the later attempt is the result, also when it is the failure')
        self.assertEqual(self.outcome([j(1, 'failure'), j(2, 'skipped')])[0], 'failed', 'a later attempt that did not run proves nothing')

    def test_every_page_is_read(self):
        j = self.job
        rows = [j(i, 'success', name='job %d' % i) for i in range(1, 6)] + [j(6, 'failure', name='last')]
        out, check, findings, r = self.outcome(rows, size=2)
        self.assertEqual((out, [f['ci'] for f in findings]), ('failed', ['last']), 'the failure is on the third page')
        self.assertEqual(sum('/commits/%s/' % self.C in u for u in r.j.asked) >= 3, True)
        out, check, findings, r = self.outcome([j(i, 'success', name='job %d' % i) for i in range(1, 6)], size=2, broken=('page=2',))
        self.assertEqual(out, 'incomplete', 'a page that did not come: nobody knows what was on it')
        self.assertTrue(check['required'] and check['retry'])
        self.assertIn('in part', check['reason'])

    def test_a_job_run_again_here_counts_only_when_it_is_seen_to_pass(self):
        j = self.job
        r = self.run_([j(1, 'failure')])
        r.j.reruns[1] = dict(j(2, 'success'), head_sha=self.C)
        check, findings = r.github_checks(self.C)
        self.assertEqual((check['outcome'], findings), ('passed', []))
        self.assertIn('failed once and passed when run again', ' '.join(r.said))
        self.assertEqual([(c['id'], c['decision']) for c in r.st['ci_seen']], [(1, 'passed when run again')])
        r = self.run_([j(1, 'failure')])                 # asked for, but no second attempt appears: still the failure
        self.assertEqual(r.github_checks(self.C)[0]['outcome'], 'failed')
        r = self.run_([j(1, 'failure')])
        r.j.reruns[1] = dict(j(2, 'success', app='ci-b', suite=2), head_sha=self.C)
        self.assertEqual(r.github_checks(self.C)[0]['outcome'], 'failed', 'a pass that appears from another app is not the second attempt')

    # 3. the base excuses only the same failure
    def test_the_base_excuses_only_the_same_failure(self):
        j = self.job
        out, check, findings, r = self.outcome([j(1, 'failure', said='test_alpha')], [j(3, 'failure', said='test_alpha')])
        self.assertEqual(out, 'passed')
        self.assertEqual([(c['id'], c['decision']) for c in r.st['ci_seen']], [(1, 'on the base too')])
        self.assertIn('check 3 on bbbbbbbbbbbb', r.st['ci_seen'][0]['why'])
        self.assertIn('as it does on the commit the run started from', ' '.join(r.said))
        self.assertEqual(self.outcome([j(1, 'failure', said='test_alpha')], [j(3, 'failure', said='test_beta')])[0], 'failed', 'another test fails there')
        self.assertEqual(self.outcome([j(1, 'failure', said='test_alpha\ntest_new')], [j(3, 'failure', said='test_alpha')])[0], 'failed', 'one more test fails here')
        self.assertEqual(self.outcome([j(1, 'failure', said='test_alpha')], [j(3, 'failure', said='test_alpha\ntest_beta')])[0], 'passed', 'all of it fails there too')
        self.assertEqual(self.outcome([j(1, 'failure', said='')], [j(3, 'failure', said='')])[0], 'failed', 'no detail on either side: not shown to be the same')
        self.assertEqual(self.outcome([j(1, 'failure')], [j(3, 'failure', app='ci-b')])[0], 'failed', 'another app\'s check on the base')
        self.assertEqual(self.outcome([j(1, 'failure')], [j(3, 'success'), j(4, 'failure', name='other')])[0], 'failed', 'it passes on the base')
        self.assertEqual(self.outcome([j(1, 'failure', said='took 12 s in /tmp/ab12/x')], [j(3, 'failure', said='took 9 s in /tmp/zz/x')])[0], 'passed', 'what changes from run to run is not compared')

    def test_what_a_failed_check_said_is_compared_by_the_tests_it_names(self):
        sys.path.insert(0, HERE)
        import master as M
        same = M.ci_same_failure
        self.assertTrue(same('- test_a (m.T): 1 != 2', '- test_a (m.T): 1 != 3\n- test_b (m.T)'))
        self.assertFalse(same('- test_a (m.T)\n- test_c (m.T)', '- test_a (m.T)\n- test_b (m.T)'))
        self.assertFalse(same('- test_a (m.T)\n' + M.CI_MORE, '- test_a (m.T)\n' + M.CI_MORE), 'more failed than are listed: nothing to compare')
        self.assertFalse(same('', 'x')); self.assertFalse(same('x', ''))

    # 4. what is not a result
    def test_pending_partly_read_stale_and_missing_are_incomplete(self):
        j = self.job
        self.assertEqual(self.outcome([j(1, None)])[0], 'incomplete')
        self.assertEqual(self.outcome([j(1, 'success'), j(2, None, name='slow')])[0], 'incomplete')
        out, check, findings, r = self.outcome([j(1, 'success')], broken=('check-runs',))
        self.assertEqual((out, check['required']), ('incomplete', True), 'GitHub did not answer: not the same as "no checks", and not a pass')
        out, check, findings, r = self.outcome([j(1, 'success'), j(2, 'success', name='other', head='d' * 40)])
        self.assertEqual(out, 'incomplete'); self.assertIn('another commit', check['reason'])
        out, check, findings, r = self.outcome([j(1, 'success')], cfg={'ci_required': ['unit', 'deploy preview']})
        self.assertEqual(out, 'incomplete'); self.assertIn('deploy preview', check['reason'])
        self.assertEqual(self.outcome([j(1, 'success'), j(2, 'success', name='deploy preview')], cfg={'ci_required': ['unit', 'deploy preview']})[0], 'passed')
        out, check, findings, r = self.outcome([], cfg={'ci_required': ['unit']})
        self.assertEqual((out, check['required']), ('incomplete', True), 'a required check on a branch with no checks at all')

    def test_no_checks_and_a_sign_in_that_may_not_read_them_keep_their_own_status(self):
        out, check, findings, r = self.outcome([])
        self.assertEqual((out, check['required'], check['reason']), ('disabled', False, 'GitHub runs no checks on this branch'))
        out, check, findings, r = self.outcome([self.job(1, 'failure')], denied=True)
        self.assertEqual((out, check['required']), ('disabled', False)); self.assertIn("this box's sign-in", check['reason'])
        out, check, findings, r = self.outcome([self.job(1, 'failure')], denied='gh: API rate limit exceeded for user ID 7. (HTTP 403)')
        self.assertEqual((out, check['required'], check['retry']), ('incomplete', True, True), 'a limit for a while is not a missing right: T8 is not switched off by it')

    def test_a_failing_check_keeps_who_it_was_and_what_it_said(self):
        j = self.job
        out, check, findings, r = self.outcome([j(1, 'failure', said='test_alpha broke'), j(2, 'failure', app='ci-b', suite=2, said='lint: 3 errors'), j(3, 'success', name='docs')])
        self.assertEqual(sorted(f['ci'] for f in findings), ['unit [ci-b]', 'unit [github-actions]'])
        self.assertIn('app ci-b', findings[0]['detail']); self.assertIn('lint: 3 errors', findings[0]['detail'])
        self.assertEqual(sorted((c['id'], c['app'], c['decision'], c['why']) for c in r.st['ci_seen']),
                         [(1, 'github-actions', 'failed', 'test_alpha broke'), (2, 'ci-b', 'failed', 'lint: 3 errors')])
        self.assertTrue(all(c['commit'] == self.C and c['url'] for c in r.st['ci_seen']))


class OutputCasesTests(unittest.TestCase):
    """1.8.10: which tests failed, from what the test program prints, when no report is set up for the repo."""

    def cases(self, text):
        return load_worker().cases_from_output(text)

    def test_unittest(self):
        eq, da = '=' * 70, '-' * 70
        out = '..F\n%s\nFAIL: test_a (test_x.T.test_a)\nWhat it is about\n%s\nTraceback (most recent call last):\n  File "x", line 1\nAssertionError: 1 != 2\n\n%s\nRan 3 tests in 0.1s\n\nFAILED (failures=1)\n' % (eq, da, da)
        cases, counts = self.cases(out)
        self.assertEqual(list(cases), ['test_a (test_x.T.test_a)'])
        self.assertIn('1 != 2', cases['test_a (test_x.T.test_a)']['message'])
        self.assertEqual((counts['failed'], counts['passed']), (1, 2))

    def test_what_does_not_add_up_is_not_believed(self):
        for out in ('', 'it failed', 'FAIL: x\nFAILED (failures=1)\n', 'Ran 9 tests in 1s\n\nFAILED (failures=2)\n'):
            self.assertFalse(self.cases(out)[0], out)

    def test_node_and_pytest(self):
        cases, _ = self.cases("TAP version 13\n# Subtest: adds\nnot ok 1 - adds\n  ---\n  error: 'no sum'\n  ...\nok 2 - other\n1..2\n# tests 2\n# pass 1\n# fail 1\n")
        self.assertEqual(list(cases), ['adds'])
        cases, _ = self.cases('F.\n=========================== short test summary info ============================\nFAILED tests/test_a.py::test_b - AssertionError: no\n1 failed, 1 passed in 0.02s\n')
        self.assertEqual(list(cases), ['tests/test_a.py::test_b'])
