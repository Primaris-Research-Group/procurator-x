#!/usr/bin/env python3
"""S08 acceptance 1: Seed a prior 01-a passing script and a new failing 01-z for a different goal; the old script cannot satisfy the new acceptance item.
This packet's check folder is .procurator/checks/74ef5c15bb217df0/ (the build id is sha256("px-s08-r1-20261221")[:16]); the S02
scripts beside it are history and stay as they are. The end-to-end build runs over Core (_core.py). Exits 0 only when every named test ran and passed."""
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

NAMES = ['test_builder.CheckSelectionTests.test_s08_an_older_script_with_the_same_number_cannot_satisfy_a_new_item']
CORE = ['test_builder.BuilderTest.test_s08_an_older_check_with_the_same_number_cannot_pass_a_new_build']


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


SAYS = 'a passing 01-a from an earlier build (flat and in its own folder) never answers item 1; this build\'s failing 01-z does, end to end'


if __name__ == '__main__':
    ran, bad = run_named()
    ran2, bad2 = over_core()
    bad += bad2 + (extra() if 'extra' in globals() else [])
    if bad:
        print('FAIL: %s' % '; '.join(bad)[:600])
        sys.exit(1)
    print('ok: %d unit + %d end-to-end tests: %s' % (ran, ran2, SAYS))
