"""Tests for the CI helper (S00): a run counts as passing only if it really ran, with nothing unexplained skipped."""
import json
import os
import subprocess
import sys
import tempfile
import textwrap
import unittest
from pathlib import Path

HELPER = Path(__file__).resolve().with_name('suites.py')


class Helper(unittest.TestCase):
    def setUp(self):
        self.td = tempfile.TemporaryDirectory()
        self.root = Path(self.td.name)
        self.out = self.root / 'results'
        (self.root / 'suite').mkdir()

    def tearDown(self):
        self.td.cleanup()

    def module(self, name, body):
        (self.root / 'suite' / (name + '.py')).write_text(textwrap.dedent(body))

    def call(self, *args, stdin=None):
        env = dict(os.environ, CI_RESULTS=str(self.out))
        env.pop('GITHUB_STEP_SUMMARY', None)
        return subprocess.run([sys.executable, str(HELPER), *args], capture_output=True, text=True, env=env,
                              input=stdin, timeout=120)

    def summary(self, name):
        return json.loads((self.out / (name + '.json')).read_text())

    def run_suite(self, *extra, modules=('test_a',)):
        return self.call('run', '--name', 's', '--dir', str(self.root / 'suite'), *extra, *modules)

    def test_a_passing_suite_passes_and_records_its_count(self):
        self.module('test_a', '''
            import unittest
            class T(unittest.TestCase):
                def test_one(self): pass
                def test_two(self): pass
        ''')
        self.assertEqual(self.run_suite('--min', '2').returncode, 0)
        s = self.summary('s')
        self.assertEqual((s['ok'], s['tests'], s['failures'], s['errors'], s['skipped']), (True, 2, 0, 0, []))

    def test_a_failure_an_error_or_an_import_error_fails(self):
        self.module('test_a', '''
            import unittest
            class T(unittest.TestCase):
                def test_one(self): self.assertEqual(1, 2)
        ''')
        self.assertEqual(self.run_suite().returncode, 1)
        self.module('test_a', '''
            import unittest
            class T(unittest.TestCase):
                def test_one(self): raise RuntimeError('boom')
        ''')
        self.assertEqual(self.run_suite().returncode, 1)
        self.module('test_a', 'import no_such_module_anywhere\n')
        r = self.run_suite()
        self.assertEqual(r.returncode, 1)
        self.assertIn('error', ' '.join(self.summary('s')['problems']))

    def test_too_few_tests_fails_and_nothing_to_run_is_refused(self):
        self.module('test_a', '''
            import unittest
            class T(unittest.TestCase):
                def test_one(self): pass
        ''')
        self.assertEqual(self.run_suite('--min', '2').returncode, 1)
        self.assertIn('only 1 test(s) ran', self.summary('s')['problems'][0])
        self.assertNotEqual(self.call('run', '--name', 's', '--dir', str(self.root / 'suite')).returncode, 0)

    def test_skips_need_a_named_reason_and_no_skips_allows_none(self):
        self.module('test_a', '''
            import unittest
            class Browser(unittest.TestCase):
                def test_page(self): self.skipTest('no browser here')
            class Plain(unittest.TestCase):
                def test_ok(self): pass
        ''')
        self.assertEqual(self.run_suite().returncode, 1)
        self.assertIn('not allowed', self.summary('s')['problems'][0])
        r = self.run_suite('--allow-skip', 'test_a.Browser.*=runs in the browser lane')
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.summary('s')['skipped'][0]['allowed_because'], 'runs in the browser lane')
        self.assertEqual(self.run_suite('--no-skips', '--allow-skip', 'test_a.Browser.*=x').returncode, 1)
        self.assertNotEqual(self.run_suite('--allow-skip', 'test_a.Browser.*').returncode, 0)  # a reason is required

    def test_discovery_runs_a_folder(self):
        (self.root / 'suite' / 'tests').mkdir()
        (self.root / 'suite' / 'tests' / 'test_b.py').write_text('import unittest\nclass T(unittest.TestCase):\n    def test_x(self): pass\n')
        r = self.call('run', '--name', 'd', '--dir', str(self.root / 'suite'), '--discover', 'tests')
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.summary('d')['tests'], 1)

    def test_the_manifest_selects_every_shipped_web_test_and_refuses_a_missing_one(self):
        web = self.root / 'repo' / 'integrations' / 'web'
        web.mkdir(parents=True)
        for n in ('test_core.py', 'test_x1.py', 'x1.py'):
            (web / n).write_text('')
        man = self.root / 'repo' / 'x.json'
        man.write_text(json.dumps({'files': ['integrations/web/x1.py', 'integrations/web/test_x1.py', 'integrations/web/test_x2.py']}))
        r = subprocess.run([sys.executable, str(HELPER), 'manifest', '--manifest', str(man), '--dir', 'integrations/web', 'test_core'],
                           cwd=self.root / 'repo', capture_output=True, text=True, timeout=60)
        self.assertEqual(r.returncode, 1)
        self.assertIn('test_x2.py', r.stderr)
        (web / 'test_x2.py').write_text('')
        r = subprocess.run([sys.executable, str(HELPER), 'manifest', '--manifest', str(man), '--dir', 'integrations/web', 'test_core'],
                           cwd=self.root / 'repo', capture_output=True, text=True, timeout=60)
        self.assertEqual((r.returncode, r.stdout.split()), (0, ['test_core', 'test_x1', 'test_x2']))

    def test_node_tap_is_counted_and_unexplained_skips_fail(self):
        tap = 'TAP version 13\nok 1 - adds\nok 2 - parses MASTER.md # SKIP\n1..2\n# tests 2\n# pass 1\n# fail 0\n# cancelled 0\n# skipped 1\n# todo 0\n'
        r = self.call('tap', '--name', 'n', stdin=tap)
        self.assertEqual(r.returncode, 1)
        self.assertIn('ok 1 - adds', r.stdout)
        self.assertEqual(self.call('tap', '--name', 'n', '--allow-skip', 'parses MASTER.md=example absent', stdin=tap).returncode, 0)
        self.assertEqual(self.call('tap', '--name', 'n', stdin=tap.replace('# fail 0', '# fail 1')).returncode, 1)
        self.assertEqual(self.call('tap', '--name', 'n', stdin='ok 1 - started\n').returncode, 1)  # never finished

    def test_a_todo_test_fails_unless_it_is_allowed_by_name(self):
        tap = ('TAP version 13\nok 1 - adds\nnot ok 2 - mobile mode narrows the viewport # TODO re-baseline\n1..2\n'
               '# tests 2\n# pass 1\n# fail 0\n# cancelled 0\n# skipped 0\n# todo 1\n')
        r = self.call('tap', '--name', 'n', stdin=tap)
        self.assertEqual(r.returncode, 1)
        self.assertIn('TODO test(s) not allowed', ' '.join(self.summary('n')['problems']))
        r = self.call('tap', '--name', 'n', '--allow-todo', 'mobile mode narrows the viewport=known Core TODO', stdin=tap)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.summary('n')['todo'][0]['allowed_because'], 'known Core TODO')
        self.assertEqual(self.call('tap', '--name', 'n', '--allow-todo', 'some other test=x', stdin=tap).returncode, 1)
        self.assertEqual(self.call('tap', '--name', 'n', '--allow-todo', 'mobile mode narrows the viewport=x',
                                   stdin=tap.replace('# todo 1', '# todo 2')).returncode, 1)   # a TODO it could not name

    def test_the_aggregate_needs_every_job_and_every_suite(self):
        self.module('test_a', 'import unittest\nclass T(unittest.TestCase):\n    def test_one(self): pass\n')
        self.run_suite()
        ok = json.dumps({'one': {'result': 'success'}, 'two': {'result': 'success'}})
        self.assertEqual(self.call('aggregate', '--dir', str(self.out), '--needs-json', ok, '--expect', 's').returncode, 0)
        self.assertEqual(self.call('aggregate', '--dir', str(self.out), '--needs-json', ok, '--expect', 's,browser').returncode, 1)
        skipped = json.dumps({'one': {'result': 'success'}, 'two': {'result': 'skipped'}})
        r = self.call('aggregate', '--dir', str(self.out), '--needs-json', skipped, '--expect', 's')
        self.assertEqual(r.returncode, 1)
        self.assertIn('job two finished as skipped', r.stdout)
        self.module('test_a', 'import unittest\nclass T(unittest.TestCase):\n    def test_one(self): self.fail()\n')
        self.run_suite()
        self.assertEqual(self.call('aggregate', '--dir', str(self.out), '--needs-json', ok, '--expect', 's').returncode, 1)


if __name__ == '__main__':
    unittest.main()
