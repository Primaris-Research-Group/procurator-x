"""tools/xlab_demo.py on the shipped synthetic cart fixtures, in temporary directories. Standard library only.

    python3 -m unittest discover -s tests
"""
import hashlib
import importlib.util
import json
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

X = Path(__file__).resolve().parents[1]
CLI = X / 'tools' / 'xlab_demo.py'
CART = X / 'integrations' / 'web' / 'lab_fixtures' / 'cart'

_spec = importlib.util.spec_from_file_location('xlab_demo', CLI)
demo = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(demo)


class Retry(unittest.TestCase):
    def setUp(self):
        self.td = tempfile.TemporaryDirectory()
        self.addCleanup(self.td.cleanup)
        self.root = Path(self.td.name)

    def cli(self, *args):
        p = subprocess.run([sys.executable, '-B', str(CLI)] + [str(a) for a in args], capture_output=True, text=True, timeout=60)
        return p.returncode, json.loads(p.stdout)

    def run_retry(self, fixture, seed, name=None):
        out = self.root / (name or '%s-%d' % (fixture, seed))
        code, summary = self.cli('run', '--fixture', fixture, '--case', 'retry', '--seed', seed, '--out', out)
        return code, summary, out

    def stored_rows(self, out):
        db = sqlite3.connect((out / 'store.sqlite3').as_uri() + '?mode=ro', uri=True)
        try:
            return db.execute('SELECT count(*) FROM cart_items').fetchone()[0]
        finally:
            db.close()

    def test_faulty_shows_one_line_and_persists_two_rows_while_fixed_persists_one(self):
        for fixture, code, status, rows in (('faulty', 1, 'FAIL', 2), ('fixed', 0, 'PASS', 1)):
            with self.subTest(fixture):
                got, summary, out = self.run_retry(fixture, 17)
                self.assertEqual((got, summary['status']), (code, status), summary)
                data = (out / 'receipt.json').read_bytes()
                receipt = json.loads(data)
                self.assertEqual(summary['receipt_sha256'], hashlib.sha256(data).hexdigest())
                self.assertEqual((receipt['synthetic'], receipt['status'], receipt['fixture'], receipt['case'], receipt['seed']),
                                 (True, status, fixture, 'retry', 17))
                self.assertEqual((receipt['rows'], receipt['effects'], receipt['ui_lines']), (rows, rows, 1))
                self.assertEqual(self.stored_rows(out), rows)
                self.assertEqual(receipt['source_sha256'], hashlib.sha256((CART / (fixture + '.py')).read_bytes()).hexdigest())

    def test_the_overfitted_repair_passes_one_public_seed_and_fails_another(self):
        for seed, code, rows in ((17, 0, 1), (4242, 1, 2)):
            with self.subTest(seed):
                got, summary, _ = self.run_retry('overfit', seed)
                self.assertEqual((got, summary['rows']), (code, rows), summary)

    def test_an_existing_output_is_never_overwritten(self):
        _, first, out = self.run_retry('fixed', 17, 'once')
        before = {p.name: p.read_bytes() for p in out.iterdir()}
        code, summary, _ = self.run_retry('faulty', 17, 'once')
        self.assertEqual((code, summary['status']), (2, 'BLOCKED'))
        self.assertEqual({p.name: p.read_bytes() for p in out.iterdir()}, before)

    def test_only_the_shipped_fixtures_and_known_cases_are_accepted(self):
        good = {'--fixture': 'fixed', '--case': 'retry', '--seed': '17', '--out': str(self.root / 'no')}
        for flag, value in (('--fixture', str(CART / 'fixed.py')), ('--fixture', 'flaky'), ('--case', 'other'), ('--seed', '-1'), ('--seed', 'x')):
            with self.subTest(flag=flag, value=value):
                code, summary = self.cli('run', *['%s=%s' % kv for kv in dict(good, **{flag: value}).items()])
                self.assertEqual((code, summary['status']), (2, 'BLOCKED'))
                self.assertFalse((self.root / 'no').exists())

    def test_a_trace_and_store_that_disagree_give_no_verdict(self):
        _, _, out = self.run_retry('faulty', 17)
        self.assertEqual(demo.judge(out, 'retry', 17)['status'], 'FAIL')
        db = sqlite3.connect(out / 'store.sqlite3')
        with db:
            db.execute('DELETE FROM cart_items WHERE id = 2')      # the store now looks repaired; the trace saw two inserts
        db.close()
        with self.assertRaisesRegex(demo.Blocked, 'do not match'):
            demo.judge(out, 'retry', 17)


if __name__ == '__main__':
    unittest.main()
