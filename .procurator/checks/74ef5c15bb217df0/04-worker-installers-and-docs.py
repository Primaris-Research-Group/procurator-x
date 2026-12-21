#!/usr/bin/env python3
"""S08 acceptance 4: Run worker tests and compare regenerated installers; document how the operator can detect an outdated worker.
This packet's check folder is .procurator/checks/74ef5c15bb217df0/ (the build id is sha256("px-s08-r1-20261221")[:16]); the S02
scripts beside it are history and stay as they are. The worker tests here are the check-related ones; the whole builder suite runs in CI's with-core lane. Exits 0 only when every named test ran and passed."""
import os
import sys
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]
BUILDER = ROOT / 'integrations' / 'builder'
sys.path[:0] = [str(HERE.parent), str(BUILDER)]
os.environ.update(PROCURATOR_NO_KEYS='1', GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM='1', GIT_TERMINAL_PROMPT='0')
os.chdir(BUILDER)

NAMES = ['test_builder.CheckSelectionTests', 'test_builder.TestGateTests']
CORE = []


def run_named():
    suite = unittest.defaultTestLoader.loadTestsFromNames(NAMES)
    with open(os.devnull, 'w') as sink:
        res = unittest.TextTestRunner(stream=sink, verbosity=0).run(suite)
    bad = [str(t) for t, _ in res.failures + res.errors] + ['skipped: %s' % t for t, _ in res.skipped]
    if res.testsRun < len(NAMES):
        bad.append('only %d of %d tests ran' % (res.testsRun, len(NAMES)))
    return res.testsRun, bad


def over_core():
    """The worker end to end needs Core's build relay: the named end-to-end tests run in a temporary Core with this X laid over."""
    if not CORE:
        return 0, []
    import _core
    core, done = _core.overlay()
    try:
        return _core.unittest_in(core, 'integrations/builder', list(CORE), timeout=880)
    finally:
        done()


def extra():
    """Regenerate both installers in a scratch copy (no host, no local.env) and compare them with the committed ones."""
    import importlib.util
    import re
    import shutil
    import subprocess
    import tempfile
    bad = []
    with tempfile.TemporaryDirectory() as td:
        b = os.path.join(td, 'integrations', 'builder')
        shutil.copytree(BUILDER, b, ignore=shutil.ignore_patterns('__pycache__', 'dist'))
        env = {k: v for k, v in os.environ.items() if k != 'PROCURATOR_HOST'}
        r = subprocess.run([sys.executable, os.path.join(b, 'bundle.py')], capture_output=True, text=True, env=env)
        if r.returncode:
            return ['bundle.py failed: %s' % r.stderr.strip()[-200:]]
        date = re.compile(r'Generated \d{4}-\d{2}-\d{2} with worker')
        for name in ('install-procurator-builder-server.sh', 'install-procurator-builder-wsl.sh'):
            new = open(os.path.join(b, 'dist', name)).read()
            old = open(BUILDER / 'dist' / name).read()
            if date.sub('Generated DATE with worker', new) != date.sub('Generated DATE with worker', old):
                bad.append('%s differs from a fresh build of its sources' % name)
            if subprocess.run(['bash', '-n', str(BUILDER / 'dist' / name)]).returncode:
                bad.append('%s does not parse' % name)
    spec = importlib.util.spec_from_file_location('w', BUILDER / 'worker.py')
    w = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(w)
    if tuple(int(x) for x in w.VERSION.split('.')) < (1, 8, 1):
        bad.append('the worker is %s, older than 1.8.1' % w.VERSION)
    for name in ('install-procurator-builder-server.sh', 'install-procurator-builder-wsl.sh'):
        if ('with worker %s' % w.VERSION) not in open(BUILDER / 'dist' / name).read():
            bad.append('%s does not carry worker %s' % (name, w.VERSION))
    doc = (ROOT / 'docs' / 'builds.md').read_text()
    for want in ('Spotting an outdated worker', 'worker.py check', 'Acceptance scripts (this build only', 'Keeping an earlier check (migration)'):
        if want not in doc:
            bad.append('docs/builds.md lacks %r' % want)
    return bad


SAYS = 'check-related worker tests pass; both installers rebuild byte for byte (date line aside) with the current worker; the docs say how to spot an outdated worker'


if __name__ == '__main__':
    ran, bad = run_named()
    ran2, bad2 = over_core()
    bad += bad2 + (extra() if 'extra' in globals() else [])
    if bad:
        print('FAIL: %s' % '; '.join(bad)[:600])
        sys.exit(1)
    print('ok: %d unit + %d end-to-end tests: %s' % (ran, ran2, SAYS))
