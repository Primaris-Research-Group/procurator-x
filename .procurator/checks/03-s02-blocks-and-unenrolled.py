#!/usr/bin/env python3
"""S02 acceptance 3: An unresolved product issue or a failed holdout blocks a pass; missing controller configuration stays incomplete; unenrolled runs work unchanged.
The unenrolled and enrolled master runs run end to end over PROCURATOR Core at the pinned commit (_core.py). Exits 0 only when every named test ran and passed; a missing test, an error or a skip fails the check."""
import json
import os
import sys
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
WEB, BUILDER = ROOT / 'integrations' / 'web', ROOT / 'integrations' / 'builder'
sys.path[:0] = [str(HERE), str(WEB), str(BUILDER)]
os.environ.update(PROCURATOR_NO_KEYS='1', GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM='1', GIT_TERMINAL_PROMPT='0')
os.chdir(WEB)

NAMES = ['test_lab_incidents.FinalReceipts.test_s02_an_unresolved_product_incident_withholds_the_final', 'test_lab_incidents.FinalReceipts.test_s02_a_failed_held_out_variant_is_the_final_verdict', 'test_lab_incidents.FinalReceipts.test_s02_missing_controller_configuration_stays_incomplete', 'test_lab_incidents.Box.test_a_master_run_round_trip']


def run_named():
    suite = unittest.defaultTestLoader.loadTestsFromNames(NAMES)
    with open(os.devnull, 'w') as sink:
        res = unittest.TextTestRunner(stream=sink, verbosity=0).run(suite)
    bad = [str(t) for t, _ in res.failures + res.errors] + ['skipped: %s' % t for t, _ in res.skipped]
    if res.testsRun < len(NAMES):
        bad.append('only %d of %d tests ran' % (res.testsRun, len(NAMES)))
    return res.testsRun, bad


def extra():
    import _core
    core, done = _core.overlay()
    try:
        ran, bad = _core.unittest_in(core, 'integrations/builder', [
            'test_builder.MasterRunTests.test_one_goal_reaches_all_checks_pass_and_two_clean_rigor_passes',
            'test_builder.MasterRunTests.test_an_enrolled_run_without_a_lab_receipt_is_never_verified'])
    finally:
        done()
    return '%d master runs over Core' % ran, bad


SAYS = 'open product incidents and a failed held-out variant block; no or incomplete lab configuration is incomplete; an unenrolled run verifies as before'


if __name__ == '__main__':
    ran, bad = run_named()
    more, bad2 = extra()
    bad += bad2
    if bad:
        print('FAIL: %s' % '; '.join(bad)[:600])
        sys.exit(1)
    print('ok: %d tests%s: %s' % (ran, (' + ' + more) if more else '', SAYS))
