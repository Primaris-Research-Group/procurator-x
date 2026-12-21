"""Every PROCURATOR-X test module runs in a CI lane (v0.4.0 plan, MA-00).

X's lanes name their modules (tests.yml), and the lanes laid over Core run every test the manifest ships (web suites, builder,
web-plugin). A test file that is neither named in the workflow nor shipped by the manifest never runs; this check fails on it."""
import json
import re
import subprocess
import unittest
from pathlib import Path

X = Path(__file__).resolve().parents[2]


def tracked():
    return subprocess.run(['git', '-C', str(X), 'ls-files'], capture_output=True, text=True, check=True).stdout.split()


class Discovery(unittest.TestCase):
    def setUp(self):
        if not (X / '.git').exists():
            self.skipTest('needs a git checkout')
        self.files = tracked()
        self.wf = (X / '.github' / 'workflows' / 'tests.yml').read_text()
        self.shipped = set(json.loads((X / 'integrations' / 'web' / 'addons' / 'x.json').read_text())['files'])

    def runs(self, f):
        if f.startswith('fixtures/x-fixture-repo/'):
            return 'fixture-repo' in self.wf           # that lane discovers its own tests
        if f in self.shipped and (f.startswith('integrations/web/') or f.startswith('integrations/builder/') or f.startswith('integrations/web-plugin/')):
            return True                                 # laid over Core: the web lane takes the manifest's tests, builder and web-plugin discover
        mod = Path(f).name.split('.')[0] if f.endswith('.py') else Path(f).name
        return re.search(r'\b%s\b' % re.escape(mod), self.wf) is not None

    def test_every_test_module_runs_somewhere(self):
        tests = [f for f in self.files if re.search(r'(^|/)test_[^/]*\.py$', f) or re.search(r'\.test\.(mjs|cjs|js)$', f)]
        self.assertGreater(len(tests), 20)
        stray = [f for f in tests if not self.runs(f)]
        self.assertEqual(stray, [], 'test modules no lane runs: name them in tests.yml or ship them in the manifest')

    def test_a_stray_module_would_be_caught(self):
        self.assertFalse(self.runs('tests/test_nobody_runs_this.py'))
        self.assertFalse(self.runs('integrations/web/test_not_shipped.py'))


if __name__ == '__main__':
    unittest.main()
