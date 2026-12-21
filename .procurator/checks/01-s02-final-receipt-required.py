#!/usr/bin/env python3
"""S02 acceptance 1: A matching candidate plus VERIFIED without final, or with just a round reference, is incomplete; empty, unknown and stale references never pass.
Standalone (no Core needed). Exits 0 only when every named test ran and passed; a missing test, an error or a skip fails the check."""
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

NAMES = ['test_builder.MasterRunTests.test_s02_a_pass_needs_a_resolved_final_receipt_for_this_run', 'test_builder.MasterRunTests.test_the_lab_phase_is_pure_and_bounded', 'test_lab_incidents.FinalReceipts.test_s02_empty_unknown_stale_swapped_or_altered_finals_never_resolve']


def run_named():
    suite = unittest.defaultTestLoader.loadTestsFromNames(NAMES)
    with open(os.devnull, 'w') as sink:
        res = unittest.TextTestRunner(stream=sink, verbosity=0).run(suite)
    bad = [str(t) for t, _ in res.failures + res.errors] + ['skipped: %s' % t for t, _ in res.skipped]
    if res.testsRun < len(NAMES):
        bad.append('only %d of %d tests ran' % (res.testsRun, len(NAMES)))
    return res.testsRun, bad


def extra():
    """The box's own reading of the cases the item names, beside a control that passes."""
    import master as M
    c, b, run, repo = 'c' * 40, 'b' * 40, 'd' * 16, 'example-org/shop'
    fin = {'protocol': M.LAB_PROTOCOL, 'kind': 'final', 'ref': 'f' * 16, 'verdict': 'VERIFIED', 'run': run, 'project': repo, 'base': b, 'head': c,
           'plan': '1' * 16, 'config': '2' * 16}
    out = lambda final: M.lab_outcome({'lab': {'candidate': c, 'verdict': 'VERIFIED', 'receipt': 'e' * 16, 'final': final}, 'incidents': []},
                                      c, [], run=run, base=b, project=repo)[0]['outcome']
    got = {'control': out(fin), 'without final': out(None), 'empty': out(''), 'round reference': out('e' * 16),
           'round reference in the block': out(dict(fin, ref='e' * 16)), 'stale head': out(dict(fin, head='a' * 40))}
    want = dict(dict.fromkeys(got, 'incomplete'), control='passed')
    return '6 direct readings', [] if got == want else ['lab_outcome gave %r' % got]


SAYS = 'VERIFIED needs a resolved final for this head, run, base and project; missing, empty, bare, round, unknown, stale and altered references never pass'


if __name__ == '__main__':
    ran, bad = run_named()
    more, bad2 = extra()
    bad += bad2
    if bad:
        print('FAIL: %s' % '; '.join(bad)[:600])
        sys.exit(1)
    print('ok: %d tests%s: %s' % (ran, (' + ' + more) if more else '', SAYS))
