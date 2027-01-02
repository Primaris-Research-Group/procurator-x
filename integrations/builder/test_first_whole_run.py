"""Builder 1.8.14 (master 1.6.3): what the first change built wholly by a master run showed (Dec 30 and 31 2026).
The four objectives were built in 20 minutes. The run took 41 hours and could not end by itself:
  - its tests did not finish on the workbench's disk before anything was changed (902 s, limit 900 s); it started anyway and threw five cycles away;
  - after the disk was fixed, the start that had timed out excused every failure nobody could list: "adversarial tests: all pass", 7 of 19 failed;
  - the status offered /mastercontinue while the run waited for the approval of a scope change, which that command does not give (17 hours);
  - the review named one missing line twice, and the second finding could only end in "no change" three times and a question;
  - a kept cycle settled every failing test, the objective stayed open, and three more cycles found nothing to change;
  - a test's output put the workbench's home folder into the run's own ledger on the branch, where the repository's privacy check refused it.
Run: python3 -m unittest -q test_first_whole_run (from integrations/builder)."""
import json, os, subprocess, sys, unittest

import test_builder                      # by module, so that its test classes are not collected a second time from here
import test_workbench
from test_references import only_own

HERE = os.path.dirname(os.path.abspath(__file__))
load_worker = test_builder.load_worker

# A stand-in for Claude Code whose every session is written down beforehand. FAKE_SCRIPT is a JSON object with a list for each kind of
# session (cycle, adversarial, review, judge); session n of a kind takes entry n, and the last entry again after that. An entry:
# {'write': {path: text, or null to delete}, 'say': what it answers}. Without an entry: a cycle says it did nothing, a review approves.
AGENT = r'''#!/usr/bin/env python3
import json, os, sys
a = sys.argv[1:]
if '--version' in a: print('fake 1.0'); sys.exit(0)
if '--help' in a: print('--permission-mode --disallowedTools --allowedTools -p --output-format'); sys.exit(0)
prompt, log = a[a.index('-p') + 1], os.environ['FAKE_LOG']
readonly = '--permission-mode' in a and a[a.index('--permission-mode') + 1] == 'default'
kind = ('cycle' if "THIS CYCLE'S OBJECTIVE" in prompt else 'adversarial' if 'ADVERSARIAL' in prompt else 'judge' if 'judge failing tests' in prompt
        else 'review' if readonly else 'other')
p = os.path.join(os.path.dirname(log), 'script-' + kind)
n = int(open(p).read()) + 1 if os.path.exists(p) else 1
open(p, 'w').write(str(n))
o = prompt.split("THIS CYCLE'S OBJECTIVE (")[1].split(')')[0] if kind == 'cycle' else ''
open(log + '.prompts', 'a').write(json.dumps({'kind': kind, 'n': n, 'o': o, 'prompt': prompt}) + '\n')
open(log, 'a').write(json.dumps(['script-' + kind, n, o]) + '\n')
steps = json.load(open(os.environ['FAKE_SCRIPT'])).get(kind) or []
e = steps[min(n, len(steps)) - 1] if steps else {}
for path, text in (e.get('write') or {}).items():
    if text is None:
        if os.path.exists(path): os.remove(path)
        continue
    os.makedirs(os.path.dirname(path) or '.', exist_ok=True)
    open(path, 'w').write(text)
    if path.endswith('.sh'): os.chmod(path, 0o755)
say = e.get('say') or {'cycle': 'I changed nothing.', 'adversarial': 'No new tests needed.', 'judge': json.dumps({'valid': {}}),
                       'review': 'Review: ' + json.dumps({'verdict': 'approve', 'summary': 'The change meets the goals.', 'issues': []})}.get(kind, 'Nothing.')
print(json.dumps({'type': 'result', 'subtype': 'success', 'is_error': False, 'result': say, 'total_cost_usd': 0.1}))
'''


def asks(*issues):
    return {'say': 'Review: ' + json.dumps({'verdict': 'request_changes', 'summary': 'Changes are needed.', 'issues': [dict({'severity': 'high'}, **i) for i in issues]})}


class WhatATimeoutExcuses(unittest.TestCase):
    """worker.py, pure: a baseline that did not finish says nothing about which tests failed there."""

    def setUp(self):
        self.W = load_worker()

    def run_(self, status, **kw):
        return dict({'status': status, 'exit': {'passed': 0, 'timed_out': 124}.get(status, 1), 'output_tail': 'it failed', 'cases': None, 'duration_s': 3, 'report_note': ''}, **kw)

    def test_a_failure_is_already_failing_only_when_the_base_commit_ran_to_its_end_and_failed(self):
        W = self.W
        for base, excused in (('failed', True), ('timed_out', False), ('passed', False)):
            t = W.classify([self.run_('failed')], {'status': base, 'commit': 'c' * 40, 'cases': None})
            self.assertEqual(t['already_failing_suite'], excused, base)
            self.assertEqual(W.needs_fixing(t), not excused, base)
            self.assertEqual(W.needs_rerun(self.run_('failed'), {'status': base, 'cases': None}), not excused, base)
        self.assertIn('already failing on the base commit', W.tests_line(W.classify([self.run_('failed')], {'status': 'failed', 'commit': '', 'cases': None})))
        self.assertNotIn('already failing', W.tests_line(W.classify([self.run_('failed')], {'status': 'timed_out', 'commit': '', 'cases': None})))

    def test_a_timeout_says_how_long_and_the_limit_and_is_not_the_agents_when_the_base_commit_timed_out_too(self):
        W = self.W
        slow = self.run_('timed_out', duration_s=902, limit_s=900)
        t = W.classify([slow], {'status': 'passed', 'commit': '', 'cases': None, 'duration_s': 140})
        self.assertEqual(W.tests_line(t), 'TIMED OUT after 902 s (the limit on this machine is 900 s)')
        self.assertTrue(W.needs_fixing(t))
        said = W.test_feedback(t, 'make test')
        self.assertIn('`make test` timed out after 902 s (the limit on this machine is 900 s). On the base commit it took 140 s.', said)
        t = W.classify([slow], {'status': 'timed_out', 'commit': '', 'cases': None, 'duration_s': 901})
        self.assertFalse(W.needs_fixing(t), 'nothing a change made slow: the agent is not sent to look for it')
        self.assertIsNone(W.test_feedback(t, 'make test'))
        self.assertEqual(W.tests_line(t), 'TIMED OUT after 902 s (the limit on this machine is 900 s); they did not finish on the base commit either')
        self.assertEqual(W.tests_line({'status': 'timed_out', 'state': 'failed'}), 'TIMED OUT', 'a result of an older worker, as before')
        self.assertNotIn('limit_s', W.tests_report(t), 'the server takes the fields it knows')


class OneFileOneObjective(unittest.TestCase):
    """master.py, pure."""

    def setUp(self):
        sys.path.insert(0, HERE)
        import master
        self.M = master

    def test_the_remarks_of_one_review_on_one_file_are_one_objective(self):
        first = 'The Rollback section lists the files to delete but omits test_rigor.py.'
        second = 'The rollback list (lines 125-129) does not name test_rigor.py; the repeat command on line 107 omits it too.'
        c, f = self.M.review_outcome({'verdict': 'request_changes', 'summary': 'x', 'issues': [
            {'severity': 'high', 'file': 'docs/M0.md', 'text': first}, {'severity': 'medium', 'file': 'docs/M0.md', 'text': second},
            {'severity': 'high', 'file': 'src/a.py', 'text': 'It divides by zero.'}, {'severity': 'high', 'text': 'No test covers the new path.'},
            {'severity': 'high', 'text': 'The changelog is missing.'}, {'severity': 'low', 'file': 'src/a.py', 'text': 'A nit.'}]})
        self.assertEqual((c['outcome'], c['reason']), ('failed', 'the review asked for changes (5 issue(s))'))
        self.assertEqual([x['title'][:34] for x in f], ['Review (2 remarks on docs/M0.md): ', 'Review: It divides by zero.', 'Review: No test covers the new pat', 'Review: The changelog is missing.'])
        self.assertIn('- ' + first, f[0]['detail']); self.assertIn('- ' + second, f[0]['detail'])
        self.assertEqual(f[1]['detail'], 'src/a.py: It divides by zero.', 'one remark reads as it always did')
        self.assertTrue(all(x['review'] is True and set(x) == {'title', 'detail', 'review'} for x in f))

    def test_what_goes_on_the_branch_names_no_folder_of_this_machine(self):
        class Run:
            repo, job_dir, clean = '/srv/builds/abc/repo', '/srv/builds/abc', self.M.MasterRun.clean
        home, mac = os.path.expanduser('~'), '/' + 'Users' + '/somebody'      # a home folder on a Mac, not written out here
        got = Run().clean({'detail': 'File "/srv/builds/abc/repo/tests/test_a.py", line 3\n/srv/builds/abc/home/.cache x %s/Procurator/builder y' % home,
                           'more': ['/home/somebody/Procurator/builds/abc/repo/a.py:9', mac + '/work/a.py', 'C:\\Users\\somebody\\work\\a.py', 'src/a.py and https://example.com/home/x', 7]})
        self.assertEqual(got['detail'], 'File "./tests/test_a.py", line 3\n(run folder)/home/.cache x ~/Procurator/builder y')
        self.assertEqual(got['more'], ['~/Procurator/builds/abc/repo/a.py:9', '~/work/a.py', '~\\work\\a.py', 'src/a.py and https://example.com/home/x', 7])


@only_own
class Fixture(test_workbench.Fixture):
    def setUp(self):
        super().setUp()
        with open(self.t('bin', 'claude-master'), 'w') as f:
            f.write(AGENT)
        os.chmod(self.t('bin', 'claude-master'), 0o755)

    def settings(self, test=None, **kw):
        path = self.t('builder', 'config.json')
        with open(path) as f:
            cfg = json.load(f)
        if test is not None:
            cfg['repos']['example-user/demo']['test'] = test
        cfg.update(kw)
        with open(path + '.new', 'w') as f:
            json.dump(cfg, f)
        os.replace(path + '.new', path)

    def go(self, plan, **script):
        with open(self.t('script.json'), 'w') as f:
            json.dump(script, f)
        i = self.queue_master(master=plan)
        return i, self.start(FAKE_SCRIPT=self.t('script.json'))

    def again(self):
        return self.start(FAKE_SCRIPT=self.t('script.json'))

    def waits(self, i, p, what):
        def ok():
            r = self.report(i)
            return r['question'] if r.get('status') == 'waiting_owner' and what in (r.get('question') or '') else None
        return self.until(ok, p)

    def state(self, i):
        with open(self.t('builds', i, 'master', 'state.json')) as f:
            return json.load(f)

    def said(self, i):
        """The run's whole journal, from its state on the box (the branch has it up to the last commit the run made there)."""
        return '\n'.join(self.state(i)['journal'])

    def wait_kind(self, i):
        return json.loads(self.report(i)['summary'][13:]).get('wk')

    def sessions(self, kind='cycle'):
        return [c[1:] for c in self.calls() if c[0] == 'script-' + kind]

    def verified(self, i, p, seconds=240):
        self.assertEqual(p.wait(seconds), 0, p.stderr.read()[-2000:] if p.stderr else '')
        r = self.report(i)
        self.assertEqual(r['status'], 'done', (r, self.journal(i)))
        self.assertTrue(r['verification']['passed'], (r['verification'], self.journal(i)))
        return r

    HOLA = {'write': {'src/hello.txt': 'hola\n'}, 'say': 'It says hola.\nDONE: src/hello.txt says hola'}


@only_own
class TestsThatDoNotFinish(Fixture):
    def test_at_the_start_the_owner_is_asked_before_any_cycle_and_the_run_goes_on_when_they_finish(self):
        self.settings(test='sh -c "sleep 3"', test_timeout_s=1)
        i, p = self.go(self.master_plan(), cycle=[self.HOLA])
        q = self.waits(i, p, 'has not started')
        self.assertIn("Master run %s has not started: the repository's tests did not finish on this workbench before anything was changed." % i, q)
        self.assertRegex(q, r'`sh -c "sleep 3"` was stopped after [1-3] s; the limit here is 1 s\.')
        self.assertIn('no cycle was tried and no agent time was used', q)
        self.assertIn('\nTo see the time there: worker.py time-tests example-user/demo\n', q)
        self.assertIn('\nMeasure again and go on: /mastercontinue %s\n' % i, q)
        self.assertEqual(self.wait_kind(i), 'continue')
        self.assertEqual(self.sessions(), [], 'no session was spent on a change that could never pass')
        self.note(i, 'CONTROL: continue', 1)             # nothing was changed on the box: it measures, and asks again
        self.until(lambda: self.state(i)['journal'][-1].count('did not finish') and len([l for l in self.state(i)['journal'] if 'did not finish on the starting commit' in l]) == 2, p)
        self.assertEqual(self.sessions(), [])
        self.settings(test_timeout_s=60)                 # the limit is raised in the builder's settings; no restart
        self.note(i, 'CONTROL: continue', 2)
        self.verified(i, p)
        j = self.journal(i)
        self.assertRegex(j, r'The tests did not finish on the starting commit \([1-3] s, limit 1 s\)\. The owner is asked; nothing is tried until they finish\.')
        self.assertIn('Cycle 1 (o1): kept, objective done', j)
        self.assertEqual(self.state(i)['baseline']['status'], 'passed', 'what the run compares with is a start that finished')

    def test_a_change_that_makes_them_slow_is_discarded_and_says_how_slow(self):
        self.settings(test='sh -c "if [ -f src/slow.txt ]; then sleep 6; fi"', test_timeout_s=2)
        i, p = self.go(self.master_plan(), cycle=[{'write': {'src/hello.txt': 'hola\n', 'src/slow.txt': 'x\n'}, 'say': 'Done.'}, self.HOLA])
        self.verified(i, p)
        j = self.journal(i)
        self.assertRegex(j, r'Cycle 1 \(o1\): discarded: tests that passed now fail: \(the suite timed out after [2-5] s; the limit on this machine is 2 s\)')
        self.assertIn('Cycle 2 (o1): kept, objective done', j)
        self.assertNotIn('neither do the tests of the last kept commit', j)

    def test_when_the_kept_commit_does_not_finish_either_the_cycle_does_not_count_and_the_owner_is_asked(self):
        flag = self.t('busy')
        self.settings(test='sh -c "if [ -f %s ]; then sleep 6; fi"' % flag, test_timeout_s=2)
        i, p = self.go(self.master_plan(), cycle=[{'write': {'src/hello.txt': 'hola\n', flag: 'x'}, 'say': 'Done.'}, self.HOLA])
        q = self.waits(i, p, 'on the last kept commit')
        self.assertIn('Master run %s waits:' % i, q); self.assertIn('so no change is to blame', q)
        self.assertIn('the run stops here instead of throwing cycles away', q)
        st = self.state(i)
        self.assertEqual((st['objectives'][0]['status'], st['objectives'][0].get('attempts', 0)), ('open', 0), 'a slow machine is not an attempt of the objective')
        self.assertIn('Cycle 1 (o1): its tests did not finish, and neither do the tests of the last kept commit. It does not count against o1.', st['journal'][-2])
        os.remove(flag)
        self.note(i, 'CONTROL: continue', 1)
        self.verified(i, p)
        self.assertIn('Cycle 2 (o1): kept, objective done', self.journal(i))

    def test_a_run_that_an_older_builder_started_on_a_timed_out_start_is_measured_again(self):
        """Under 1.8.13 the run of Dec 30 went on with baseline.status "timed_out", and kept what it could not judge."""
        self.settings(test='sh -c "! test -f src/broken.txt"')
        i, p = self.go(self.master_plan(), cycle=[{'write': {'src/hello.txt': 'hello\n'}, 'say': 'BLOCKED: Spanish or Portuguese?'},
                                                  {'write': {'src/broken.txt': None}, 'say': 'I took out what broke the tests.\nDONE: the tests pass'}, self.HOLA])
        self.waits(i, p, 'o1: ')
        p.kill(); p.wait(20)
        repo, env = self.t('builds', i, 'repo'), self.env
        open(os.path.join(repo, 'src', 'broken.txt'), 'w').write('kept while nobody could tell\n')
        for c in (['add', '-A'], ['commit', '-qm', 'master cycle 0: kept blind']):
            subprocess.run(['git'] + c, cwd=repo, check=True, env=env)
        st = self.state(i)
        st['kept'] = subprocess.run(['git', 'rev-parse', 'HEAD'], cwd=repo, capture_output=True, text=True).stdout.strip()
        st['baseline'] = dict(st['baseline'], status='timed_out', duration_s=902)
        st['clean_passes'] = 1
        with open(self.t('builds', i, 'master', 'state.json'), 'w') as f:
            json.dump(st, f)
        p = self.again()
        self.until(lambda: self.report(i).get('status') == 'waiting_owner' and any(o['title'] == 'Make the tests pass again' and o['status'] == 'done' for o in self.state(i)['objectives']), p)
        st = self.state(i)
        said = next(l for l in st['journal'] if 'Measured again' in l)
        self.assertIn('When this run began the tests had not finished on the starting commit, so failing tests were not counted. Measured again: at the start they pass; now FAILED.', said)
        self.assertIn('An objective was added for it, and no rigor pass before this counts.', said)
        self.assertEqual((st['baseline']['status'], st['clean_passes'], st['kept_suite']), ('passed', 0, 'passed'))
        fix = [e for e in self.prompts('cycle') if e['o'] == 'r2'][0]['prompt']
        self.assertIn('the test command passed on the starting commit and fails now', fix)
        self.note(i, 'ANSWER o1 Spanish', 1)
        self.verified(i, p)
        self.assertEqual(self.branch_file(i, 'src/broken.txt'), '')


SUITE = 'sh -c "./test.sh >/dev/null || exit 1; for f in tests/*.sh; do [ -f \\"$f\\" ] || continue; sh \\"$f\\" || exit 1; done"'
EDGE = '#!/bin/sh\ngrep -q mundo src/hello.txt || { echo "no greeting for the world in $(pwd)/src/hello.txt"; exit 1; }\n'


@only_own
class TheEndOfARun(Fixture):
    def plan(self, **rigor):
        p = self.master_plan()
        p['rigor'].update(dict({'adversarial': True}, **rigor))
        return p

    def test_all_pass_is_said_only_of_tests_that_passed_one_file_is_one_objective_and_the_branch_names_no_folder(self):
        """The run's own words for Dec 30: "Adversarial tests: 1 file(s), all pass". The tests fail on the base commit here too (no src/hello.txt
        yet), the first cycle repairs that, and the new test then fails with an output that lists nothing."""
        self.settings(test=SUITE)
        twice = asks({'file': 'tests/test_edge.sh', 'text': 'It does not say which greeting it wants.'}, {'file': 'tests/test_edge.sh', 'text': 'The message names no greeting.'})
        i, p = self.go(self.plan(), cycle=[self.HOLA, {'write': {'src/hello.txt': 'hola mundo\n'}, 'say': 'It greets the world now.\nDONE: the new test passes'},
                                           {'write': {'tests/test_edge.sh': EDGE + '# it wants "mundo"\n'}, 'say': 'Said which greeting.\nDONE: both remarks are dealt with'}],
                       adversarial=[{'write': {'tests/test_edge.sh': EDGE}, 'say': 'TEST test_edge | g1 | fails | it must greet the world'}, {}],
                       review=[{}, twice, {}])
        self.verified(i, p, 300)
        j, st, repo = self.journal(i), self.state(i), self.t('builds', i, 'repo')
        self.assertNotIn('all pass', j)
        self.assertIn('Rigor pass 1: 1 finding(s), back to cycles: Settle the adversarial tests that fail', j)
        self.assertEqual([(o['id'], o['title'][:44], o['status']) for o in st['objectives']],
                         [('o1', 'Say hola in src/hello.txt', 'done'), ('r2', 'Settle the adversarial tests that fail', 'done'), ('r3', 'Review (2 remarks on tests/test_edge.sh): It', 'done')])
        self.assertEqual(self.sessions(), [[1, 'o1'], [2, 'r2'], [3, 'r3']], 'one cycle for the two remarks, and none that had nothing to change')
        self.assertEqual(self.branch_file(i, 'src/hello.txt'), 'hola mundo\n')
        # the run's own test file is outside the plan's paths (src/) and could be changed without asking the owner
        self.assertEqual(st['own_tests'], ['tests/test_edge.sh']); self.assertNotIn('scope change', j)
        self.assertIn('# it wants "mundo"', self.branch_file(i, 'tests/test_edge.sh'))
        self.assertIn("Adversarial tests went into tests/test_edge.sh, outside the plan's paths: later cycles of this run may change it.", j)
        self.assertIn('## Test files the run wrote outside the plan\'s paths', self.box_report(i))
        # the failing test printed the clone's folder; the run's state on the box has it, the branch and the pull request do not
        self.assertIn(repo + '/src/hello.txt', json.dumps(st['objectives']))
        head = self.branch_head(i)
        seen = [subprocess.run(['git', 'show', '%s:.procurator/master/%s' % (c, f)], cwd=self.t('remote.git'), capture_output=True, text=True).stdout
                for c in subprocess.run(['git', 'rev-list', head], cwd=self.t('remote.git'), capture_output=True, text=True).stdout.split() for f in ('ledger.json', 'journal.md')]
        for text in seen + [self.pr_body(), subprocess.run(['git', 'log', '--format=%B', head], cwd=self.t('remote.git'), capture_output=True, text=True).stdout]:
            self.assertNotIn(self.tmp, text)
        self.assertTrue(any('no greeting for the world in ./src/hello.txt' in text for text in seen), 'the output is there, with the folder as "."')
        self.assertIn('rigor pass 2 starts', j); self.assertIn('rigor pass 3 starts', j)

    def test_tests_that_failed_before_and_list_nothing_leave_the_new_ones_unjudged(self):
        """The tests fail in the run's clone from the start, for a reason no cycle repairs, and pass in a fresh clone."""
        self.settings(test='sh -c \'case "$(pwd)" in *procurator-t2-*) exit 0;; esac; echo it failed; exit 1\'')
        i, p = self.go(self.plan(), cycle=[self.HOLA], adversarial=[{'write': {'tests/test_edge.sh': EDGE}, 'say': 'TEST test_edge | g1 | fails | x'}, {}])
        self.assertEqual(p.wait(240), 0)
        r, j = self.report(i), self.said(i)
        self.assertFalse(r['verification']['passed'])
        self.assertNotIn('all pass', j)
        self.assertIn('Adversarial tests: 1 file(s) kept. The test command fails with them, as it did before them, and its output does not list the failing tests, so nobody can say that the new ones pass.', j)
        self.assertEqual(self.state(i)['rigor'][0]['checks']['t5'], {'outcome': 'incomplete', 'required': True, 'retry': False,
                         'reason': 'the test command failed before the new tests and fails with them, and its output does not list which tests fail'})

    def test_new_tests_that_stop_the_suite_from_finishing_are_dropped_and_said(self):
        self.settings(test='sh -c "./test.sh >/dev/null && if [ -f tests/test_hang.sh ]; then sleep 6; fi"', test_timeout_s=2)
        i, p = self.go(self.plan(), cycle=[self.HOLA], adversarial=[{'write': {'tests/test_hang.sh': '#!/bin/sh\nsleep 600\n'}, 'say': 'TEST test_hang | g1 | fails | x'}, {}])
        self.assertEqual(p.wait(240), 0)
        r, j = self.report(i), self.said(i)
        self.assertRegex(j, r'Adversarial tests: with them the test command did not finish after [2-5] s \(the limit on this machine is 2 s\)\. They were dropped')
        self.assertEqual(self.branch_file(i, 'tests/test_hang.sh'), '')
        self.assertTrue(os.path.getsize(self.t('builds', i, 'master', 'adversarial-1.patch')) > 50)
        self.assertTrue(r['verification']['passed'], 'the next pass, without them, is complete: %s' % r['verification'])

    def test_an_objective_whose_tests_pass_already_is_closed_by_a_cycle_that_changes_nothing(self):
        """Dec 31: a kept cycle had settled the failing tests, the objective stayed open, three cycles changed nothing, the owner was asked."""
        flag = self.t('world')
        self.settings(test=SUITE)
        edge = '#!/bin/sh\n[ -f %s ] || { echo "not yet"; exit 1; }\n' % flag
        i, p = self.go(self.plan(), cycle=[self.HOLA, {'write': {flag: 'x'}, 'say': 'They pass as the code stands; I changed nothing.'}],
                       adversarial=[{'write': {'tests/test_edge.sh': edge}, 'say': 'TEST test_edge | g1 | fails | x'}, {}])
        self.verified(i, p, 300)
        j, st = self.journal(i), self.state(i)
        self.assertIn('Cycle 2 (r2): nothing changed. The tests it is about pass on the kept commit: done.', j)
        self.assertEqual(self.sessions(), [[1, 'o1'], [2, 'r2']]); self.assertEqual(st['objectives'][1]['status'], 'done')
        self.assertNotIn('Parked', j)

    def test_while_they_still_fail_the_objective_stays_open_and_says_what_fails(self):
        self.settings(test=SUITE)
        i, p = self.go(self.plan(), cycle=[self.HOLA, {'say': 'They pass as the code stands; I changed nothing.\nDONE: nothing to do'}],
                       adversarial=[{'write': {'tests/test_edge.sh': EDGE}, 'say': 'TEST test_edge | g1 | fails | x'}, {}])
        q = self.waits(i, p, 'r2: ')
        self.assertIn('Tried 3 times without a change that passes the checks', q)
        o = self.state(i)['objectives'][1]
        self.assertEqual((o['status'], o['attempts']), ('parked', 3), 'an agent that says DONE does not settle a failing test')
        self.assertIn('Nothing was changed, and `%s` still fails' % SUITE, [e for e in self.prompts('cycle') if e['o'] == 'r2'][1]['prompt'])

    def test_a_finding_with_nothing_left_to_change_closes_on_the_agents_word_and_the_next_pass_reads_again(self):
        """Dec 31: the second of two findings about one line. Its cycles could only say "no change", three times, then a question."""
        i, p = self.go(self.plan(adversarial=False), cycle=[self.HOLA, {'say': 'The line is there already, from the cycle before.\nDONE: src/hello.txt says hola'}],
                       review=[asks({'file': 'docs/guide.md', 'text': 'The list omits a file.'}, {'text': 'The repeat command omits the same file.'}), {}])
        self.verified(i, p)
        j, st = self.journal(i), self.state(i)
        self.assertEqual(self.sessions(), [[1, 'o1'], [2, 'r2'], [3, 'r3']])
        self.assertIn('Cycle 2 (r2): nothing changed. Nothing is left to change, in its words: src/hello.txt says hola. The next rigor pass reads the whole change again.', j)
        self.assertEqual([(o['status'], o.get('said')) for o in st['objectives'][1:]], [('done', 'src/hello.txt says hola')] * 2)
        self.assertIn('The agent, on closing it: src/hello.txt says hola', self.box_report(i))

    def test_a_review_that_keeps_asking_and_an_agent_that_keeps_saying_done_end_with_the_owner(self):
        i, p = self.go(self.plan(adversarial=False), cycle=[self.HOLA, {'say': 'It is fine.\nDONE: nothing is wrong'}], review=[asks({'file': 'src/hello.txt', 'text': 'It should greet in French.'})])
        q = self.waits(i, p, 'keeps finding something')
        self.assertIn('r4: The final review keeps finding something, and the agent keeps answering that it is done already, with nothing changed.', q)
        self.assertEqual(self.wait_kind(i), 'answers')
        st = self.state(i)
        self.assertEqual(st['objectives'][3]['question'], 'The final review keeps finding something, and the agent keeps answering that it is done already, with nothing changed. '
                         'The finding: src/hello.txt: It should greet in French. The agent: nothing is wrong. Is it done as it is, or what should change?')
        self.assertEqual([o['status'] for o in st['objectives']], ['done', 'done', 'done', 'parked'], 'twice on its word, the third time the owner decides')
        self.assertNotIn('mastercontinue', q)


@only_own
class WhatTheWaitSays(Fixture):
    def test_a_scope_change_is_asked_with_its_approval_line_whole_and_never_offers_mastercontinue(self):
        """Dec 30: the run waited 17 hours. Its status offered /mastercontinue, which does nothing while a scope change waits."""
        i, p = self.go(self.master_plan(), cycle=[{'write': {'src/hello.txt': 'hola\n'}, 'say': 'It says hola.\nBLOCKED: scope: bin/deploy.sh: the server check must copy the docs too'},
                                                  {'write': {'bin/deploy.sh': '#!/bin/sh\ncp -r docs out\n'}, 'say': 'It copies them.\nDONE: bin/deploy.sh copies docs'}])
        q = self.waits(i, p, 'waiting for your answer')
        d = self.state(i)['objectives'][1]['scope']['digest']
        lines = q.split('\n')
        self.assertEqual(lines[1], 'k2 asks to change files outside the plan: bin/deploy.sh. Why: the server check must copy the docs too')
        self.assertEqual(lines[2:5], ['To allow exactly these files, send this line as it is:', '/masterapprove %s %s' % (i, d), 'Or say what to do instead: /masteranswer %s k2 YOUR ANSWER' % i])
        self.assertNotIn('mastercontinue', q); self.assertNotIn('Answer each one in a message of its own', q)
        self.assertEqual(self.wait_kind(i), 'answers')
        self.note(i, 'CONTROL: continue', 1)             # what the owner sent that day: it changes nothing, and the run still waits
        self.until(lambda: 'The owner said to continue.' in self.state(i)['journal'][-1], p)
        self.assertEqual((self.report(i)['status'], self.sessions()), ('waiting_owner', [[1, 'o1']]))
        self.note(i, 'CONTROL: approve-checks ' + d, 2)
        self.verified(i, p)
        self.assertIn('cp -r docs out', self.branch_file(i, 'bin/deploy.sh'))

    def test_the_kind_of_wait_is_told_for_a_limit_too(self):
        plan = self.master_plan()
        plan['limits']['max_cycles'] = 1
        i, p = self.go(plan, cycle=[{'write': {'src/hello.txt': 'hello\n'}, 'say': 'A first step.'}, self.HOLA])
        self.waits(i, p, 'reached its limit')
        self.assertEqual(self.wait_kind(i), 'extend')
        self.note(i, 'CONTROL: extend cycles 5', 1)
        self.verified(i, p)
        self.assertNotIn('"wk"', self.report(i)['summary'])


@only_own
class HowLongTheTestsTake(test_builder.BuilderTest):
    def test_time_tests_runs_them_once_as_a_build_would_and_says_what_the_time_means(self):
        out = self.worker('time-tests', 'example-user/demo')
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertRegex(out.stdout, r'The tests took \d+ s on this machine \(`\./test\.sh`\); the builder stops them at 900 s\.')
        self.assertIn('They FAILED here (exit code 1) before any change was made.', out.stdout, 'this demo has no src/hello.txt yet')
        self.cfg.update(test_timeout_s=1); self.cfg['repos']['example-user/demo']['test'] = 'sh -c "sleep 5"'
        json.dump(self.cfg, open(self.t('builder', 'config.json'), 'w'))
        out = self.worker('time-tests', 'example-user/demo')
        self.assertEqual(out.returncode, 1)
        self.assertIn('The tests did NOT finish on this machine: `sh -c "sleep 5"` was stopped after 1 s, the limit here.', out.stdout)
        self.assertIn('No build or master run of example-user/demo can pass its tests on this machine as it is.', out.stdout)
        self.assertEqual([d for d in os.listdir(self.t('builds')) if d.startswith('time-tests-')], [], 'the clone is gone')
        self.assertEqual(self.worker('time-tests', 'example-user/other').returncode, 1)

    def test_add_repo_measures_them_unless_told_not_to(self):
        out = self.worker('add-repo', 'example-user/demo', '--test', 'sh -c "exit 0"')
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertIn('Allowed: example-user/demo', out.stdout)
        self.assertRegex(out.stdout, r'Now the tests run once on this machine.*\nThe tests took \d+ s on this machine')
        quiet = self.worker('add-repo', 'example-user/demo', '--test', 'sh -c "exit 0"', '--no-time')
        self.assertEqual(quiet.returncode, 0); self.assertNotIn('The tests took', quiet.stdout)
        self.assertNotIn('The tests took', self.worker('add-repo', 'example-user/demo').stdout, 'no test command, nothing to measure')


if __name__ == '__main__':
    unittest.main()
