#!/usr/bin/env python3
"""S08 acceptance 3: An unrelated historical script remains untouched; verify Python, shell and Node checks, the existing test-command gate and a retry.
This packet's check folder is .procurator/checks/74ef5c15bb217df0/ (the build id is sha256("px-s08-r1-20261221")[:16]); the S02
scripts beside it are history and stay as they are. The end-to-end builds run over Core (_core.py). Exits 0 only when every named test ran and passed."""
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

NAMES = ['test_builder.CheckSelectionTests.test_s08_python_shell_node_the_test_gate_a_retry_and_history_left_alone', 'test_builder.CheckSelectionTests.test_s08_the_prompt_and_the_check_environment_name_the_build_folder', 'test_builder.TestGateTests.test_suite_level_items_take_the_test_gate_verdict']
CORE = ['test_builder.BuilderTest.test_claude_build_end_to_end_opens_draft_pr', 'test_builder.BuilderTest.test_review_off_and_rounds_exhausted_leave_open_items_in_the_pr', 'test_builder.BuilderTest.test_restart_mid_build_is_reported_once']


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
    """The historical scripts committed beside this folder are still exactly as S02 left them."""
    import subprocess
    r = subprocess.run(['git', '-C', str(ROOT), 'diff', '--quiet', 'ac79b97', '--', '.procurator/checks/01-s02-final-receipt-required.py',
                        '.procurator/checks/02-s02-round-trip-swap-and-note.py', '.procurator/checks/03-s02-blocks-and-unenrolled.py',
                        '.procurator/checks/04-s02-one-story-everywhere.py', '.procurator/checks/_core.py'], capture_output=True, text=True)
    return [] if r.returncode == 0 else ['the S02 scripts changed since ac79b97: %s' % (r.stderr.strip() or 'they differ')[:200]]


SAYS = "Python, shell and Node checks and the test gate run from this build's folder, again after a fix; an earlier build's script is never run or changed"


if __name__ == '__main__':
    ran, bad = run_named()
    ran2, bad2 = over_core()
    bad += bad2 + (extra() if 'extra' in globals() else [])
    if bad:
        print('FAIL: %s' % '; '.join(bad)[:600])
        sys.exit(1)
    print('ok: %d unit + %d end-to-end tests: %s' % (ran, ran2, SAYS))
