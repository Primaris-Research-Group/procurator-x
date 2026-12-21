#!/usr/bin/env python3
"""S02 acceptance 4: Worker report, dashboard input, messenger and draft PR agree on the tested head and failure reason; rerun the missing metrics and empty review regressions.
Runs over PROCURATOR Core at the pinned commit (_core.py): the box end to end, then its report through the plugin. Exits 0 only when every named test ran and passed; a missing test, an error or a skip fails the check."""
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

NAMES = ['test_builder.MasterRunTests.test_s02_a_pass_needs_a_resolved_final_receipt_for_this_run']


def run_named():
    suite = unittest.defaultTestLoader.loadTestsFromNames(NAMES)
    with open(os.devnull, 'w') as sink:
        res = unittest.TextTestRunner(stream=sink, verbosity=0).run(suite)
    bad = [str(t) for t, _ in res.failures + res.errors] + ['skipped: %s' % t for t, _ in res.skipped]
    if res.testsRun < len(NAMES):
        bad.append('only %d of %d tests ran' % (res.testsRun, len(NAMES)))
    return res.testsRun, bad


AGREE = r"""
import fs from 'node:fs'; import os from 'node:os'; import path from 'node:path';
const {Builds} = await import(path.resolve('builds.mjs'));
const rep = JSON.parse(fs.readFileSync(process.argv[2], 'utf8'));
const dir = fs.mkdtempSync(path.join(os.tmpdir(), 'agree-'));
for (const d of ['reports', 'builders', 'queue', 'claims', 'progress', 'notes', 'cancel']) fs.mkdirSync(path.join(dir, d), {recursive: true});
const id = 'd'.repeat(16);
fs.writeFileSync(path.join(dir, 'reports', id + '.json'), JSON.stringify({...rep, pr_head: rep.tests.commit}));
const builds = new Builds(dir, async () => ({}), () => Date.now());
const view = builds.report(id);
const text = builds.doneText({id, plan: {title: 'Greet in Spanish', repo: 'example-user/demo', agent: 'claude'}, builder: 'workbench'}, view);
const gap = rep.verification.gaps.find(g => g.startsWith('T7 the lab: '));
const out = {gap: !!gap, dashboard: JSON.stringify(view.verification.gaps) === JSON.stringify(rep.verification.gaps) && view.verification.passed === false,
  head: view.tests.commit === rep.tests.commit, messenger: text.includes('Verification: NOT VERIFIED — ' + gap) && !/STALE/.test(text) && text.includes(gap)};
console.log(JSON.stringify(out));
process.exit(Object.values(out).every(Boolean) ? 0 : 1);
"""


def extra():
    import subprocess
    import tempfile
    import _core
    core, done = _core.overlay()
    try:
        with tempfile.TemporaryDirectory() as td:
            out = os.path.join(td, 'report.json')
            ran, bad = _core.unittest_in(core, 'integrations/builder', [
                'test_builder.MasterRunTests.test_s02_a_lab_answer_without_a_resolved_final_is_not_verified_everywhere',
                'test_builder.MasterRunTests.test_s02_an_enrolled_run_with_a_resolved_final_is_verified',
                'test_builder.MasterRunTests.test_missing_measurements_never_verify_and_both_reasons_survive',
                'test_builder.MasterRunTests.test_a_review_asking_for_changes_without_issues_never_verifies'], extra_env={'PROCURATOR_S02_REPORT_OUT': out})
            if not os.path.isfile(out):
                return '', bad + ['the box wrote no report to compare']
            script = os.path.join(td, 'agree.mjs')
            Path(script).write_text(AGREE)
            r = subprocess.run(['node', script, out], cwd=os.path.join(core, 'integrations', 'web-plugin'), capture_output=True, text=True, timeout=120)
            if r.returncode:
                bad.append('plugin view of the box report: %s' % (r.stdout.strip() or r.stderr.strip())[-300:])
            passed, nbad = _core.node_test(core, 'S02|X-LAB packet 09')
            bad += nbad
            if passed < 3:
                bad.append('only %d plugin tests passed' % passed)
    finally:
        done()
    return '%d box runs over Core, the plugin\'s view of the report, %d plugin tests' % (ran, passed), bad


SAYS = 'the box report, PR body, summary, message, dashboard input and messenger name the same T7 reason and tested commit; missing measurements and an empty review still never verify'


if __name__ == '__main__':
    ran, bad = run_named()
    more, bad2 = extra()
    bad += bad2
    if bad:
        print('FAIL: %s' % '; '.join(bad)[:600])
        sys.exit(1)
    print('ok: %d tests%s: %s' % (ran, (' + ' + more) if more else '', SAYS))
