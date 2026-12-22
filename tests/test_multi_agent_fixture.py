"""The synthetic records the v0.4.0 multi-agent tests share with PROCURATOR Core (plan MA-00). X keeps a byte-identical copy of
Core's tests/fixtures/multi_agent.json, so a test on either side describes the same owners, projects, runs and week."""
import hashlib
import json
import os
import re
import unittest
from pathlib import Path

X = Path(__file__).resolve().parents[1]
FIXTURE = X / 'fixtures' / 'multi-agent' / 'multi_agent.json'
CORE = os.environ.get('PROCURATOR_CORE_DIR')


class Fixture(unittest.TestCase):
    def setUp(self):
        self.d = json.loads(FIXTURE.read_text())

    def test_it_covers_the_cases_the_plan_names(self):
        d = self.d
        owners = {o['id'] for o in d['owners']}
        self.assertEqual(len(owners), 2, 'a second owner')
        a_projects = [p for p in d['projects'] if p['owner'] == 'owner-a']
        self.assertGreaterEqual(len(a_projects), 2, 'two projects')
        atlas = [r for r in d['runs'] if r['owner'] == 'owner-a' and r['project'] == 'atlas']
        self.assertEqual(len({r['repo'] for r in atlas}), 1)
        self.assertEqual(len(atlas), 2, 'a second run on the same repository')
        self.assertTrue(any(r['project'] is None for r in d['runs']), 'a legacy run without a project')
        self.assertIn(d['providers']['missing_case'], d['providers']['present'], 'a missing provider case')
        self.assertEqual([e['day'] for e in d['story']][:4], ['Monday', 'Tuesday', 'Wednesday', 'Wednesday'])
        for r in d['runs']:
            self.assertRegex(r['job'], r'^[0-9a-f]{16}$')

    def test_it_is_synthetic(self):
        text = FIXTURE.read_text()
        for addr in re.findall(r'[\w.+-]+@[\w-]+(?:\.[\w-]+)+', text):
            self.assertTrue(addr.endswith('@example.com'), addr)
        for repo in re.findall(r'"repo": "([^"]+)"', text):
            self.assertRegex(repo, r'^(example-org|other-org)/')

    @unittest.skipUnless(CORE, 'set PROCURATOR_CORE_DIR to compare with Core')
    def test_it_matches_cores_copy_byte_for_byte(self):
        core = Path(CORE) / 'tests' / 'fixtures' / 'multi_agent.json'
        self.assertTrue(core.is_file(), 'Core at the pinned commit carries tests/fixtures/multi_agent.json (MA-00 and later)')
        self.assertEqual(hashlib.sha256(core.read_bytes()).hexdigest(), hashlib.sha256(FIXTURE.read_bytes()).hexdigest())


if __name__ == '__main__':
    unittest.main()
