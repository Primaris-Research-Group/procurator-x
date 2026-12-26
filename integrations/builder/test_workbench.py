"""Builder 1.8.7 (master 1.3.0): what the first long run on the owner's own code showed (Dec 26 2026).
A normal stop of the builder pauses a master run (E22); the workbench can have a browser of its own; a plan says what it needs
and a check that cannot run is asked about at the start; the scope can grow by the owner's approval.
Run: python3 -m unittest -q test_workbench (from integrations/builder)."""
import hashlib, json, os, signal, subprocess, sys, time, unittest

import test_builder                      # by module, so that its test classes are not collected a second time from here
from test_references import only_own

WORKER, load_worker = test_builder.WORKER, test_builder.load_worker

# The suite's fake Claude Code, wrapped. FAKE_SLOW=<planner|cycle N>: that session says it is there, leaves half a change and
# waits to be stopped. FAKE_SAY=<file>: a JSON list; session n of the cycles takes entry n: {'write': {path: text}, 'say': text}.
WRAP = r'''#!/usr/bin/env python3
import json, os, sys, time
a = sys.argv[1:]
here = os.path.dirname(os.path.abspath(__file__))
prompt = a[a.index('-p') + 1] if '-p' in a and a.index('-p') + 1 < len(a) else ''
log = os.environ['FAKE_LOG']
cycle, planner = 'THIS CYCLE\'S OBJECTIVE' in prompt, prompt.startswith('You are the planner')
def count(name):
    p = os.path.join(os.path.dirname(log), 'wrap-' + name)
    n = int(open(p).read()) + 1 if os.path.exists(p) else 1
    open(p, 'w').write(str(n)); return n
if prompt:
    open(log + '.prompts', 'a').write(json.dumps({'kind': 'cycle' if cycle else 'planner' if planner else 'other', 'prompt': prompt,
        'env': {k: os.environ.get(k) for k in ('PROCURATOR_TEST_CHROME', 'PROCURATOR_PLAYWRIGHT_PATH', 'CHROME_BIN')}}) + '\n')
slow = os.environ.get('FAKE_SLOW', '')
n = count('cycle') if cycle else count('planner') if planner else 0
if slow == ('cycle %d' % n if cycle else 'planner' if planner and n == 1 else '-'):
    os.makedirs('src', exist_ok=True); open('src/half.txt', 'w').write('half done\n')
    open(log + '.slow', 'w').write(str(os.getpid()))
    time.sleep(120)
say = os.environ.get('FAKE_SAY')
if say and cycle:
    script = json.load(open(say))
    e = script[min(n, len(script)) - 1]
    for path, text in (e.get('write') or {}).items():
        os.makedirs(os.path.dirname(path) or '.', exist_ok=True); open(path, 'w').write(text)
    open(log, 'a').write(json.dumps(['master-cycle', n, prompt.split("THIS CYCLE'S OBJECTIVE (")[1][:2]]) + '\n')
    print(json.dumps({'type': 'result', 'subtype': 'success', 'is_error': False, 'result': e['say'], 'total_cost_usd': 0.1})); sys.exit(0)
os.execv(sys.executable, [sys.executable, os.path.join(here, 'claude-master-real')] + a)
'''


@only_own
class Fixture(test_builder.MasterRunTests):
    def setUp(self):
        super().setUp()
        os.rename(self.t('bin', 'claude-master'), self.t('bin', 'claude-master-real'))
        with open(self.t('bin', 'claude-master'), 'w') as f:
            f.write(WRAP)
        os.chmod(self.t('bin', 'claude-master'), 0o755)

    def master_plan(self, **changes):
        m = json.loads(json.dumps(test_builder.ONE_GOAL))
        m['rigor'].update({'passes': 1, 'adversarial': False})
        m.update(changes)
        return {k: v for k, v in m.items() if v is not None}

    def start(self, **env):
        p = subprocess.Popen([sys.executable, WORKER, 'once'], env=dict(self.env, FAKE_MODE='ok', **env), stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        self.addCleanup(lambda: (p.poll() is None and p.kill(), p.communicate()))
        return p

    def until(self, ok, p=None, seconds=90):
        end = time.time() + seconds
        while time.time() < end:
            try:
                v = ok()
                if v:
                    return v
            except (OSError, ValueError, KeyError):
                pass
            if p is not None and p.poll() is not None:
                break
            time.sleep(0.1)
        self.fail('it did not happen in time: %s' % ((p.stderr.read()[-1500:] if p is not None and p.poll() is not None else '')))

    def slow_pid(self):
        return int(open(self.t('calls.log.slow')).read())

    def journal(self, i):
        return self.branch_file(i, '.procurator/master/journal.md')

    def prompts(self, kind):
        return [e for e in map(json.loads, open(self.t('calls.log.prompts'))) if e['kind'] == kind]


@only_own
class StoppedBuilder(Fixture):
    """E22: an update or a reboot of the workbench stops the service normally (SIGTERM). Until 1.8.6 that cancelled an open
    master run, for good, on the server too."""

    def stop(self, p, session=None):
        """As systemd does it: every process of the service gets the signal, the session a moment before the builder."""
        if session:
            os.kill(session, signal.SIGTERM)
        p.send_signal(signal.SIGTERM)
        p.wait(60)

    def test_a_stop_in_the_middle_of_a_cycle_pauses_the_run_and_the_next_start_goes_on(self):
        i = self.queue_master(master=self.master_plan())
        p = self.start(FAKE_SLOW='cycle 2')
        self.until(self.slow_pid, p)
        self.stop(p, self.slow_pid())
        r = self.report(i)
        self.assertEqual(r['status'], 'running', r)
        self.assertIn('Paused: the builder on this box is being stopped', r['message'])
        self.assertIn('continues by itself', r['message'])
        self.assertTrue(os.path.exists(self.t('builder', 'current.json')), 'the next start finds the run')
        out = self.worker('once', timeout=170)
        r = self.report(i)
        self.assertEqual(r['status'], 'done', (r, out.stderr[-1500:]))
        j = self.journal(i)
        self.assertIn('Cycle 1 (o1): kept', j)
        self.assertIn('Paused: the builder was stopped (an update or a restart).', j)
        self.assertIn('Resumed after a builder restart (cycle 1).', j)
        self.assertIn('Cycle 2 (o1): kept, objective done', j)
        self.assertNotIn('discarded', j, 'the session that was cut short is not a failed try')
        self.assertEqual(self.branch_file(i, 'src/half.txt'), '', 'and nothing of it is kept')
        self.assertFalse(os.path.exists(self.t('builder', 'current.json')))

    def test_a_stop_while_the_owner_reads_the_drafted_checks_keeps_the_draft_and_its_code(self):
        """Before 1.3.0 a restart here (even an abrupt one) ended the run with "unknown phase: setup"."""
        i = self.queue_master(master=self.master_plan(checks=None, objectives=None))
        p = self.start()
        q = self.until(lambda: self.report(i).get('question') if self.report(i)['status'] == 'waiting_owner' else None, p)
        code = q.split('/masterapprove %s ' % i)[1].split()[0]
        self.stop(p)
        self.assertEqual(self.report(i)['status'], 'running')
        p = self.start()
        again = self.until(lambda: self.report(i).get('question') if self.report(i)['status'] == 'waiting_owner' else None, p)
        self.assertEqual(again, q, 'the same question with the same code: the owner is not asked twice')
        self.note(i, 'CONTROL: approve-checks ' + code, 1)
        p.wait(150)
        self.assertEqual(self.report(i)['status'], 'done', self.report(i))
        self.assertEqual(len([c for c in self.calls() if c[0] == 'master-planner']), 1, 'drafted once')

    def test_a_stop_while_the_planner_works_starts_the_plan_again(self):
        i = self.queue_master(master=self.master_plan(checks=None, objectives=None))
        p = self.start(FAKE_SLOW='planner')
        self.until(self.slow_pid, p)
        self.stop(p, self.slow_pid())
        self.assertEqual(self.report(i)['status'], 'running')
        p = self.start()
        q = self.until(lambda: self.report(i).get('question') if self.report(i)['status'] == 'waiting_owner' else None, p)
        self.assertIn('drafted 1 goal check(s)', q)

    def test_the_owners_stop_is_final_also_when_the_builder_is_stopped_at_the_same_moment(self):
        i = self.queue_master(master=self.master_plan())
        p = self.start(FAKE_SLOW='cycle 2')
        self.until(self.slow_pid, p)
        open(self.t('state', 'procurator-build', 'cancel', i), 'w').close()
        self.stop(p)
        self.assertEqual(self.report(i)['status'], 'cancelled', self.report(i))
        self.assertFalse(os.path.exists(self.t('builder', 'current.json')))

    def test_a_note_that_had_arrived_is_kept_and_an_ordinary_build_is_still_stopped(self):
        W = load_worker()
        sys.path.insert(0, test_builder.HERE)
        import master as M
        job = W.Job({'id': 'f' * 16, 'plan': {'kind': 'master', 'master': test_builder.ONE_GOAL}}, W.load_config())
        self.assertTrue(job.is_master())
        run = M.MasterRun(job, W)
        run.dir = self.t('run'); os.makedirs(run.dir)
        run.st = {'cycle': 3, 'win_start': 5, 'win_used': 10.0, 'agent_s': 10.0, 'objectives': [{'id': 'o1', 'status': 'parked', 'title': 'x', 'question': 'q'}], 'journal': [], 'notes': []}
        run.save()
        run.st.update({'cycle': 4, 'win_used': 70.0, 'agent_s': 70.0})          # a cycle that will not be finished
        run.inbox = ['ANSWER o1 Spanish, please']
        run.keep_for_later()
        disk = json.load(open(os.path.join(run.dir, 'state.json')))
        self.assertEqual((disk['cycle'], disk['win_used'], disk['objectives'][0]['status'], disk['objectives'][0]['answer']), (3, 70.0, 'open', 'Spanish, please'))
        self.assertFalse(W.Job({'id': 'e' * 16, 'plan': {'repo': 'example-user/demo'}}, W.load_config()).is_master())


if __name__ == '__main__':
    unittest.main()
