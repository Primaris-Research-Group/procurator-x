"""Shared by the S02 checks that need PROCURATOR Core (not a check: the worker runs only NN-*.py files).

overlay() returns a temporary Core at the commit X's CI pins (CORE_SHA in .github/workflows/tests.yml), with this X checkout
laid over it as the CI lays it (every file x.json ships, plus config/MASTER.example.md) and the add-on policies regenerated.
Core comes from $PROCURATOR_CORE_DIR (a local clone holding that commit) when set, otherwise it is cloned read-only from the
procurator-core repository beside this checkout's origin. Nothing is pushed, published or paid for.
"""
import json
import os
import re
import shutil
import subprocess
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def pinned():
    m = re.search(r'CORE_SHA:\s*([0-9a-f]{40})', (ROOT / '.github' / 'workflows' / 'tests.yml').read_text())
    if not m:
        raise SystemExit('FAIL: no CORE_SHA in .github/workflows/tests.yml')
    return m.group(1)


def _source():
    if os.environ.get('PROCURATOR_CORE_DIR'):
        return os.environ['PROCURATOR_CORE_DIR']
    url = subprocess.run(['git', '-C', str(ROOT), 'remote', 'get-url', 'origin'], capture_output=True, text=True).stdout.strip()
    m = re.match(r'^(https://github\.com/[A-Za-z0-9._-]+/)procurator-x(?:\.git)?$', url)
    if not m:
        raise SystemExit('FAIL: set PROCURATOR_CORE_DIR to a procurator-core clone (origin %r is not a GitHub procurator-x)' % url[:80])
    return m.group(1) + 'procurator-core.git'


def overlay():
    """(core_dir, cleanup)."""
    sha, tmp = pinned(), tempfile.mkdtemp(prefix='x-check-core-')
    core = os.path.join(tmp, 'core')
    env = dict(os.environ, GIT_TERMINAL_PROMPT='0', GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM='1')
    try:
        for cmd in (['git', 'clone', '-q', '--no-checkout', _source(), core], ['git', '-C', core, 'checkout', '-q', '--detach', sha]):
            r = subprocess.run(cmd, capture_output=True, text=True, env=env, timeout=600)
            if r.returncode:
                raise SystemExit('FAIL: %s: %s' % (' '.join(cmd[:3]), (r.stderr or r.stdout).strip()[-200:]))
        files = json.loads((ROOT / 'integrations' / 'web' / 'addons' / 'x.json').read_text())['files'] + ['config/MASTER.example.md']
        for f in files:
            os.makedirs(os.path.dirname(os.path.join(core, f)), exist_ok=True)
            shutil.copy2(ROOT / f, os.path.join(core, f))
        steps = [['python3', 'integrations/web/addons.py', 'accepts', 'integrations/web/addons/x.json'], ['python3', 'integrations/web/addons.py', 'generate']]
        steps += [['python3', 'integrations/web/connectors.py', 'policy', 'integrations/%s/connector-policy.json' % p] for p in ('web-plugin', 'mail-plugin', 'voice-plugin')]
        steps += [['python3', 'integrations/web/addons.py', 'check']]
        for cmd in steps:
            r = subprocess.run(cmd, cwd=core, capture_output=True, text=True, timeout=300)
            if r.returncode:
                raise SystemExit('FAIL: laying X over Core: %s: %s' % (' '.join(cmd[1:3]), (r.stderr or r.stdout).strip()[-200:]))
    except BaseException:
        shutil.rmtree(tmp, ignore_errors=True)
        raise
    return core, lambda: shutil.rmtree(tmp, ignore_errors=True)


def unittest_in(core, subdir, names, extra_env=None, timeout=900):
    """Run named tests inside the overlay. Returns (ran, problems); a skip, an error or too few tests is a problem."""
    env = dict(os.environ, PROCURATOR_NO_KEYS='1', GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM='1', **(extra_env or {}))
    r = subprocess.run(['python3', '-B', '-m', 'unittest', '-v'] + names, cwd=os.path.join(core, subdir), capture_output=True, text=True,
                       env=env, timeout=timeout)
    out = r.stderr + r.stdout
    m = re.search(r'^Ran (\d+) tests?', out, re.M)
    ran = int(m.group(1)) if m else 0
    bad = []
    if r.returncode:
        bad.append('%s: %s' % (subdir, '; '.join(re.findall(r'^(?:FAIL|ERROR): (\S+)', out, re.M))[:300] or out.strip()[-300:]))
    if re.search(r'\.\.\. skipped|skipped=\d', out):
        bad.append('%s: a test was skipped' % subdir)
    if ran < len(names):
        bad.append('%s: only %d of %d tests ran' % (subdir, ran, len(names)))
    return ran, bad


def node_test(core, pattern, timeout=600):
    """Run builds.test.mjs tests whose names match `pattern` in the overlay. Returns (passed, problems)."""
    r = subprocess.run(['node', '--test', '--test-reporter=tap', '--test-name-pattern=' + pattern, 'builds.test.mjs'],
                       cwd=os.path.join(core, 'integrations', 'web-plugin'), capture_output=True, text=True, timeout=timeout)
    out = r.stdout + r.stderr
    count = lambda k: int((re.search(r'^# %s (\d+)' % k, out, re.M) or [0, 0])[1])
    bad = [] if r.returncode == 0 else ['node: %s' % '; '.join(re.findall(r'^not ok \d+ - (.*)$', out, re.M))[:300]]
    if count('skipped') or count('todo'):
        bad.append('node: a test was skipped')
    return count('pass'), bad
