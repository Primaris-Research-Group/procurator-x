#!/usr/bin/env python3
"""S01 acceptance 2: Absent, expired, stale, mixed and failed baseline fixtures never verify when pass is required; expected failure still needs reproduction; the any policy stays compatible.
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

NAMES = ['test_lab_plan.Evidence.test_s01_a_required_baseline_pass_needs_a_passing_baseline', 'test_lab_plan.Evidence.test_s01_simultaneous_baseline_reasons_are_all_kept', 'test_lab_plan.Evidence.test_s01_an_expected_failure_still_needs_reproduction_and_any_stays_compatible', 'test_lab_plan.Evidence.test_rules_that_hold_back_a_pass', 'test_lab_incidents.RequiredBaseline.test_s01_a_failing_required_baseline_is_a_baseline_failure_not_a_repair']
MIN_TESTS = 5


def run_named():
    suite = unittest.defaultTestLoader.loadTestsFromNames(NAMES)
    with open(os.devnull, 'w') as sink:
        res = unittest.TextTestRunner(stream=sink, verbosity=0).run(suite)
    bad = [str(t) for t, _ in res.failures + res.errors] + ['skipped: %s' % t for t, _ in res.skipped]
    if res.testsRun < MIN_TESTS:
        bad.append('only %d of at least %d tests ran' % (res.testsRun, MIN_TESTS))
    return res.testsRun, bad

SAYS = 'absent, blocked, expired, rejected, stale, mixed and failed baselines never verify under pass; fail still needs reproduction; any unchanged'


if __name__ == '__main__':
    ran, bad = run_named()
    bad += extra() if 'extra' in globals() else []
    if bad:
        print('FAIL: %s' % '; '.join(bad)[:500])
        sys.exit(1)
    print('ok: %d tests: %s' % (ran, SAYS))
