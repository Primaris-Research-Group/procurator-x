#!/usr/bin/env python3
"""S01 acceptance 3: Empty proof for a required trace, deleted bytes and changed bytes block at grading or finalization; an optional absent artifact alone does not block.
Runs the named repo tests on synthetic data and temporary stores. Exits 0 only when every named test ran and passed;
a missing test, an error or a skip fails the check."""
import os
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
WEB = ROOT / 'integrations' / 'web'
sys.path[:0] = [str(WEB), str(ROOT / 'integrations' / 'builder')]
os.environ.update(PROCURATOR_NO_KEYS='1', GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM='1', GIT_TERMINAL_PROMPT='0')
os.chdir(WEB)

NAMES = ['test_lab_grading.Proof', 'test_lab_plan.Evidence.test_s01_retained_proof_is_checked_when_the_controller_asks', 'test_lab_incidents.RequiredBaseline.test_s01_deleted_or_changed_bytes_block_at_grading', 'test_lab_incidents.RequiredBaseline.test_s01_deleted_or_changed_bytes_block_at_finalization', 'test_lab_incidents.RequiredBaseline.test_s01_a_repair_whose_kept_bytes_are_lost_is_not_verified', 'test_lab_incidents.RequiredBaseline.test_s01_an_optional_absent_artifact_alone_does_not_block']
MIN_TESTS = 10


def run_named():
    suite = unittest.defaultTestLoader.loadTestsFromNames(NAMES)
    with open(os.devnull, 'w') as sink:
        res = unittest.TextTestRunner(stream=sink, verbosity=0).run(suite)
    bad = [str(t) for t, _ in res.failures + res.errors] + ['skipped: %s' % t for t, _ in res.skipped]
    if res.testsRun < MIN_TESTS:
        bad.append('only %d of at least %d tests ran' % (res.testsRun, MIN_TESTS))
    return res.testsRun, bad

SAYS = 'empty, absent, deleted, changed and out-of-store proof blocks at grading and at issue time; a missing optional run-log alone does not'


if __name__ == '__main__':
    ran, bad = run_named()
    bad += extra() if 'extra' in globals() else []
    if bad:
        print('FAIL: %s' % '; '.join(bad)[:500])
        sys.exit(1)
    print('ok: %d tests: %s' % (ran, SAYS))
