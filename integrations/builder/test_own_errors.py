"""Builder 1.8.13 (master 1.6.2): the first live run that reached its cycle limit (Dec 29 2026). The question "extend it?" put a commit where
a number belongs; the error ended the run as failed, with 16 kept cycles and every goal check passing. The question is asked now, and an
error of the builder's own, whatever it is, leaves the run waiting with its work.
Run: python3 -m unittest -q test_own_errors (from integrations/builder)."""
import json, os, shutil, signal, subprocess, sys, unittest

import test_builder                      # by module, so that its test classes are not collected a second time from here
import test_env_example
from test_references import only_own

BOTH = '#!/bin/sh\n[ -f src/a.txt ] && [ -f src/b.txt ] || { echo "a or b is missing"; exit 1; }\n'
WORK = (({'src/a.txt': 'a\n'}, 'Done with a.'), ({'src/b.txt': 'b\n'}, 'Done with b.'))
FAULT = '''

_pick, _times = MasterRun.pick, [%d]


def _broken(self):
    if self.st['kept_total'] >= 1 and _times[0]:
        _times[0] -= 1
        return '%%d' %% 'not a number'
    return _pick(self)


MasterRun.pick = _broken
'''


@only_own
class ErrorsOfTheBuilder(test_env_example.ARunThatNeedsOne):
    def plan(self, **limits):
        p = self.master_plan(goals=[{'id': 'g1', 'text': 'Both files are there.'}], checks=[{'goal': 'g1', 'name': '01-both', 'script': BOTH}],
                             objectives=[{'id': 'o1', 'title': 'Write a and b', 'goals': ['g1']}], paths=[])
        p['limits'] = dict(p.get('limits') or {}, **limits)
        return p

    def broken(self, times):
        """This builder with a fault in it that shows after the first kept cycle, `times` times."""
        d = self.t('broken')
        shutil.copytree(os.path.dirname(test_builder.WORKER), d, ignore=shutil.ignore_patterns('test_*', '__pycache__', 'dist'))
        with open(os.path.join(d, 'master.py'), 'a') as f:
            f.write(FAULT % times)
        p = subprocess.Popen([sys.executable, os.path.join(d, 'worker.py'), 'once'], env=dict(self.env, FAKE_MODE='ok', **self.says(*WORK)),
                             stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        self.addCleanup(lambda: (p.poll() is None and p.kill(), p.communicate()))
        return p

    def settings(self, **kw):
        path = self.env['PROCURATOR_BUILDER_CONFIG'] if 'PROCURATOR_BUILDER_CONFIG' in self.env else self.t('builder', 'config.json')
        with open(path) as f:
            cfg = json.load(f)
        cfg.setdefault('master', {}).update(kw)
        with open(path, 'w') as f:
            json.dump(cfg, f)

    def test_at_the_cycle_limit_it_asks_and_goes_on_when_extended(self):
        i = self.queue_master(master=self.plan(max_cycles=1))
        p = self.start(**self.says(*WORK))
        q = self.waits(i, p, 'reached its limit')
        self.assertIn('Master run %s reached its limit of 1 cycles (1 kept). Extend it: /masterextend %s cycles 50' % (i, i), q)
        self.note(i, 'CONTROL: extend cycles 5', 1)
        self.assertEqual(p.wait(170), 0)
        r = self.report(i)
        self.assertEqual(r['status'], 'done', (r, self.journal(i))); self.assertTrue(r['verification']['passed'], r['verification'])
        self.assertIn('The owner extended the run by 5 cycles.', self.journal(i))

    def test_an_error_that_shows_once_costs_nothing(self):
        self.settings(stumble_wait_s=0.1)
        i = self.queue_master(master=self.plan())
        p = self.broken(1)
        self.assertEqual(p.wait(170), 0)
        r, j = self.report(i), self.journal(i)
        self.assertEqual(r['status'], 'done', (r, j)); self.assertTrue(r['verification']['passed'], r['verification'])
        self.assertRegex(j, r'The builder had an error of its own: TypeError in _broken, line \d+ \(%d format: .*\)\. It tries again\.')

    def test_an_error_that_stays_leaves_the_run_waiting_and_a_repaired_builder_finishes_it(self):
        self.settings(stumble_wait_s=0.1)
        i = self.queue_master(master=self.plan())
        p = self.broken(9)
        q = self.waits(i, p, 'an error of its own')
        self.assertIn('Nothing is lost and nothing is wrong with your plan: 1 kept cycles are on branch procurator/%s.' % i, q)
        self.assertIn('Try again now: /mastercontinue %s' % i, q)
        with open(self.t('builds', i, 'master', 'logs', 'error-1.log')) as f:
            self.assertIn('Traceback', f.read())
        self.assertEqual(self.branch_file(i, 'src/a.txt'), 'a\n')
        self.note(i, 'CONTROL: continue', 1)              # the same builder: it tries, fails and waits again; the run is still there
        self.until(lambda: os.path.exists(self.t('builds', i, 'master', 'logs', 'error-3.log')), p)
        self.waits(i, p, 'an error of its own')
        p.send_signal(signal.SIGTERM); p.wait(60)
        p = self.start(FAKE_SAY=self.t('say.json'))
        self.assertEqual(p.wait(170), 0)
        r = self.report(i)
        self.assertEqual(r['status'], 'done', (r, self.journal(i))); self.assertTrue(r['verification']['passed'], r['verification'])


for _n in dir(test_env_example.ARunThatNeedsOne):        # the base is borrowed for its helpers; its own tests run in their own file
    if _n.startswith('test_') and _n not in ErrorsOfTheBuilder.__dict__:
        setattr(ErrorsOfTheBuilder, _n, None)

if __name__ == '__main__':
    unittest.main()
