#!/usr/bin/env python3
"""S01 acceptance 4: Two healthy rounds on fresh labs plus valid holdouts verify; repeated copies of one result cannot count twice; test_lab_plan, test_lab_grading and test_lab_incidents pass.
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

NAMES = ['test_lab_plan', 'test_lab_grading', 'test_lab_incidents']
MIN_TESTS = 65


def run_named():
    suite = unittest.defaultTestLoader.loadTestsFromNames(NAMES)
    with open(os.devnull, 'w') as sink:
        res = unittest.TextTestRunner(stream=sink, verbosity=0).run(suite)
    bad = [str(t) for t, _ in res.failures + res.errors] + ['skipped: %s' % t for t, _ in res.skipped]
    if res.testsRun < MIN_TESTS:
        bad.append('only %d of at least %d tests ran' % (res.testsRun, MIN_TESTS))
    return res.testsRun, bad


def extra():
    import unittest as u
    names = ['test_lab_incidents.RequiredBaseline.test_s01_healthy_rounds_on_fresh_labs_and_held_out_variants_verify',
             'test_lab_plan.Evidence.test_s01_copies_of_one_result_count_once',
             'test_lab_incidents.RequiredBaseline.test_s01_held_out_trouble_is_inconclusive_not_a_product_failure']
    found = {t.id() for t in _flat(u.defaultTestLoader.loadTestsFromNames(NAMES))}
    return ['%s is not in the suites run' % n for n in names if n not in found]


def _flat(s):
    for t in s:
        if isinstance(t, unittest.TestSuite):
            yield from _flat(t)
        else:
            yield t


SAYS = 'test_lab_plan, test_lab_grading and test_lab_incidents pass, including healthy rounds with held-out variants and one-result-counts-once'


if __name__ == '__main__':
    ran, bad = run_named()
    bad += extra() if 'extra' in globals() else []
    if bad:
        print('FAIL: %s' % '; '.join(bad)[:500])
        sys.exit(1)
    print('ok: %d tests: %s' % (ran, SAYS))
