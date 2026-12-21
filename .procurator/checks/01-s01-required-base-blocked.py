#!/usr/bin/env python3
"""S01 acceptance 1: With edit-remove required to pass on base, block every base attempt in the synthetic cart round; the final verdict is BLOCKED and no repair is invented.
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

NAMES = ['test_lab_incidents.RequiredBaseline.test_s01_a_blocked_required_baseline_blocks_and_invents_no_repair', 'test_lab_incidents.RequiredBaseline.test_s01_healthy_rounds_on_fresh_labs_and_held_out_variants_verify']
MIN_TESTS = 2


def run_named():
    suite = unittest.defaultTestLoader.loadTestsFromNames(NAMES)
    with open(os.devnull, 'w') as sink:
        res = unittest.TextTestRunner(stream=sink, verbosity=0).run(suite)
    bad = [str(t) for t, _ in res.failures + res.errors] + ['skipped: %s' % t for t, _ in res.skipped]
    if res.testsRun < MIN_TESTS:
        bad.append('only %d of at least %d tests ran' % (res.testsRun, MIN_TESTS))
    return res.testsRun, bad


def extra():
    """The master run's reading of that answer: incomplete (retry), with no repair objective and no parked work."""
    import master
    import test_lab_incidents as T
    t = T.RequiredBaseline('test_s01_a_blocked_required_baseline_blocks_and_invents_no_repair')
    t.setUp()
    try:
        hits = t.block_base('edit-remove')
        ans = t.box()
        chk, findings, parks = master.lab_outcome(ans, t.good, [])
        got = (bool(hits), ans['lab']['verdict'], 'final' in ans['lab'], chk['outcome'], findings, parks, len(t.inc.all('product')))
    finally:
        t.tearDown()
    want = (True, 'BLOCKED', False, 'incomplete', [], [], 0)
    return [] if got == want else ['blocked base gave %r, want %r' % (got, want)]


SAYS = 'every edit-remove base attempt blocked: lab BLOCKED, no final receipt, master run incomplete, no repair objective; healthy control VERIFIED'


if __name__ == '__main__':
    ran, bad = run_named()
    bad += extra() if 'extra' in globals() else []
    if bad:
        print('FAIL: %s' % '; '.join(bad)[:500])
        sys.exit(1)
    print('ok: %d tests: %s' % (ran, SAYS))
