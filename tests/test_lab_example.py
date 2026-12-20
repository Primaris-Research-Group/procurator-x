"""config/LAB.example.md (X-LAB packet 05) is a valid lab plan: it resolves against the synthetic catalog to the same digest as
the fixture the web tests use, and it round-trips. Needs nothing but this repository.

    python3 -m unittest discover -s tests
"""
import json
import sys
import unittest
from pathlib import Path

X = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(X / 'integrations' / 'web'))

import lab_plan as L  # noqa: E402


class LabExample(unittest.TestCase):
    def test_the_owner_example_is_the_fixture_plan_and_round_trips(self):
        cat = json.loads((X / 'integrations/web/lab_fixtures/catalog.json').read_text())
        example = L.load((X / 'config/LAB.example.md').read_text(), cat)
        fixture = L.load((X / 'integrations/web/lab_fixtures/LAB.good.md').read_text(), cat)
        self.assertEqual(example['digest'], fixture['digest'])
        self.assertEqual(L.load(L.render(example['resolved']), cat)['digest'], example['digest'])


if __name__ == '__main__':
    unittest.main()
