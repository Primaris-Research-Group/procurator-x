"""release_assets.py and the release and install-gate workflows (0.3.1, installer plan I4 and I5)."""
import importlib.util
import json
import re
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
X = HERE.parents[1]
spec = importlib.util.spec_from_file_location('release_assets', HERE / 'release_assets.py')
ra = importlib.util.module_from_spec(spec)
spec.loader.exec_module(ra)
VERSION = json.loads((X / 'RELEASE.json').read_text())['version']


class Assets(unittest.TestCase):
    def test_this_tree_is_releasable_as_its_own_tag(self):
        self.assertEqual(ra.check('v' + VERSION), VERSION)

    def test_another_tag_is_refused(self):
        with self.assertRaisesRegex(ra.ReleaseError, 'is not this release'):
            ra.check('v0.0.1')
        with self.assertRaisesRegex(ra.ReleaseError, 'is not this release'):
            ra.check(VERSION)                      # the tag needs its v

    def tree(self):
        """A copy of the files the checks read, to break one at a time."""
        t = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, t)
        for f in ['RELEASE.json', 'integrations/web/addons/x.json', 'integrations/builder/worker.py'] + list(ra.ASSETS):
            (t / f).parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(X / f, t / f)
        return t

    def test_a_disagreeing_range_a_stale_installer_or_a_missing_file_is_refused(self):
        t = self.tree()
        m = json.loads((t / 'integrations/web/addons/x.json').read_text())
        m['requires']['core'] = '>=0.1.0 <0.2.0'
        (t / 'integrations/web/addons/x.json').write_text(json.dumps(m))
        with self.assertRaisesRegex(ra.ReleaseError, 'manifest says'):
            ra.check('v' + VERSION, t)
        t = self.tree()
        p = t / 'integrations/builder/dist/install-procurator-builder-server.sh'
        p.write_text(re.sub(r'with worker [0-9.]+', 'with worker 0.0.1', p.read_text()))
        with self.assertRaisesRegex(ra.ReleaseError, 'does not carry worker'):
            ra.check('v' + VERSION, t)
        t = self.tree()
        (t / 'x-report.sh').unlink()
        with self.assertRaisesRegex(ra.ReleaseError, 'x-report.sh is missing'):
            ra.check('v' + VERSION, t)

    def test_collect_writes_the_assets_and_checksums_that_verify(self):
        if not (X / '.git').exists():
            self.skipTest('needs a git checkout for the source archive')
        out = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, out)
        names = ra.collect('v' + VERSION, out)
        self.assertEqual(names, sorted(['install-procurator-builder-server.sh', 'install-procurator-builder-wsl.sh', 'x-report.sh',
                                        'procurator-x-%s.tar.gz' % VERSION]) + ['SHA256SUMS.txt'])
        r = subprocess.run(['sha256sum', '--check', 'SHA256SUMS.txt'], cwd=out, capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        listing = subprocess.run(['tar', '-tzf', str(out / ('procurator-x-%s.tar.gz' % VERSION))], capture_output=True, text=True).stdout
        self.assertIn('procurator-x-%s/install-x.sh' % VERSION, listing)

    def test_notes_are_this_versions_own_and_never_an_older_ones(self):
        # v0.3.2 went out with 0.3.1's list under "New", because its own paragraph was a sentence, not a list.
        import json, tempfile
        from unittest import mock
        older = '\n\n**New in 0.0.1 (old):**\n- the older thing\n\n## What works\n'
        for own, want in (('**New in 9.9.9 (x):**\n- the new thing\n- and another', '- the new thing\n- and another'),
                          ('**New in 9.9.9 (x):** the new thing.', 'the new thing.')):
            with tempfile.TemporaryDirectory() as d:
                root = Path(d)
                (root / 'P.md').write_text('# X\n\n' + own + older)
                (root / 'RELEASE.json').write_text(json.dumps({'version': '9.9.9', 'channel': 'preview', 'preview': {'doc': 'P.md'},
                                                               'requires': {'procurator': '>=1', 'layer_api': 1}}))
                with mock.patch.object(ra, 'check', return_value='9.9.9'):
                    n = ra.notes('v9.9.9', root)
                self.assertIn('### New\n\n%s\n\n### Needs' % want, n)
                self.assertNotIn('the older thing', n)

    def test_notes_say_what_is_new_what_it_needs_and_how_to_install(self):
        n = ra.notes('v' + VERSION)
        rel = json.loads((X / 'RELEASE.json').read_text())
        self.assertIn('## PROCURATOR-X %s' % VERSION, n)
        self.assertIn('### New', n)
        self.assertRegex(n, r'### New\n\n(?:- )?\S', 'v0.3.15 went out with an empty list')
        self.assertIn(rel['requires']['procurator'], n)
        self.assertIn('git clone --branch v%s' % VERSION, n)
        self.assertIn("sudo procurator machine add workbench", n)
        self.assertIn('sha256sum --check', n)


class Workflows(unittest.TestCase):
    def wf(self, name):
        return (X / '.github' / 'workflows' / name).read_text()

    def test_both_workflows_pin_the_same_core(self):
        pins = {name: re.search(r'^  CORE_SHA: ([0-9a-f]{40})$', self.wf(name), re.M) for name in ('tests.yml', 'install-gate.yml')}
        for name, m in pins.items():
            self.assertIsNotNone(m, name)
        self.assertEqual(pins['tests.yml'].group(1), pins['install-gate.yml'].group(1))

    def test_only_the_release_job_can_write_and_only_on_a_tag(self):
        rel = self.wf('release.yml')
        self.assertIn("tags: ['v*']", rel)
        self.assertRegex(rel, r'(?m)^permissions:\n  contents: read$')
        self.assertEqual(rel.count('contents: write'), 1)
        self.assertIn('release_assets.py check "$TAG"', rel)
        self.assertNotRegex(rel, r'\bsecrets\.')
        for name in ('tests.yml', 'install-gate.yml'):
            self.assertNotIn('contents: write', self.wf(name), name)

    def test_the_install_gate_runs_both_parts(self):
        gate = self.wf('install-gate.yml')
        self.assertIn('install-gate-x.sh addon', gate)
        self.assertIn('install-gate-x.sh workbench', gate)
        self.assertIn('bin/install-gate.sh --here', gate)
        script = (HERE / 'install-gate-x.sh').read_text()
        self.assertIn('CI:-}" == true', script, 'the gate refuses to run outside a throwaway machine')
        r = subprocess.run(['bash', '-n', str(HERE / 'install-gate-x.sh')], capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)

    def test_the_gate_refuses_a_machine_that_is_not_throwaway(self):
        import os
        env = {k: v for k, v in os.environ.items() if k not in ('CI', 'PROCURATOR_GATE_THROWAWAY')}
        r = subprocess.run(['bash', str(HERE / 'install-gate-x.sh'), 'addon'], env=env, capture_output=True, text=True, timeout=30)
        self.assertEqual(r.returncode, 2)
        self.assertIn('GATE REFUSED', r.stdout)


if __name__ == '__main__':
    unittest.main()
