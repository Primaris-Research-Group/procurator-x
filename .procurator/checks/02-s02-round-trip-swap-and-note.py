#!/usr/bin/env python3
"""S02 acceptance 2: Run the cart round trip, then swap a prior final receipt across heads or plans; reject it; the valid response survives serialization within 2,000 characters.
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

NAMES = ['test_lab_incidents.FinalReceipts.test_s02_the_round_trip_returns_a_final_resolved_from_the_controller_record', 'test_lab_incidents.FinalReceipts.test_s02_a_prior_final_swapped_onto_a_new_plan_or_head_is_withheld', 'test_lab_incidents.FinalReceipts.test_s02_the_answer_fits_the_relay_note_at_its_largest']


def run_named():
    suite = unittest.defaultTestLoader.loadTestsFromNames(NAMES)
    with open(os.devnull, 'w') as sink:
        res = unittest.TextTestRunner(stream=sink, verbosity=0).run(suite)
    bad = [str(t) for t, _ in res.failures + res.errors] + ['skipped: %s' % t for t, _ in res.skipped]
    if res.testsRun < len(NAMES):
        bad.append('only %d of %d tests ran' % (res.testsRun, len(NAMES)))
    return res.testsRun, bad


def extra():
    """The cart round trip end to end: the controller's answer as a relay note, read back by the box; then the same final on
    another head and in another run."""
    import master as M
    import test_lab_incidents as T
    t = T.FinalReceipts('test_s02_the_round_trip_returns_a_final_resolved_from_the_controller_record')
    t.setUp()
    try:
        ans = t.round_trip()
        note = 'ORCH abcd0123 ' + json.dumps(ans, separators=(',', ':'))
        back = json.loads(note[len('ORCH abcd0123 '):])
        kw = dict(run=t.RUN, base=t.base, project=t.REPO)
        got = (len(note) <= 2000, M.lab_outcome(back, t.good, [], **kw)[0]['outcome'],
               M.lab_outcome({'lab': dict(back['lab'], candidate=t.broken[1]), 'incidents': []}, t.broken[1], [], **kw)[0]['outcome'],
               M.lab_outcome(back, t.good, [], **dict(kw, run='f' * 16))[0]['outcome'],
               T.I.resolve_final(t.inc, back['lab']['final']['ref'], t.expect(plan='a' * 64))[0])
    finally:
        t.tearDown()
    want = (True, 'passed', 'incomplete', 'incomplete', None)
    return 'the round trip read back by master.lab_outcome', [] if got == want else ['round trip gave %r, want %r' % (got, want)]


SAYS = 'the cart round trip passes from a relay note within 2,000 characters; the same final on another head, run or plan is rejected'


if __name__ == '__main__':
    ran, bad = run_named()
    more, bad2 = extra()
    bad += bad2
    if bad:
        print('FAIL: %s' % '; '.join(bad)[:600])
        sys.exit(1)
    print('ok: %d tests%s: %s' % (ran, (' + ' + more) if more else '', SAYS))
