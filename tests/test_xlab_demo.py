"""tools/xlab_demo.py on the shipped synthetic cart fixtures, in temporary directories. Standard library only.

    python3 -m unittest discover -s tests
"""
import contextlib
import hashlib
import importlib.util
import io
import json
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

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

    def run_case(self, fixture, case, seed, name=None):
        out = self.root / (name or '%s-%s-%d' % (fixture, case, seed))
        code, summary = self.cli('run', '--fixture', fixture, '--case', case, '--seed', seed, '--out', out)
        return code, summary, out

    def run_retry(self, fixture, seed, name=None):
        return self.run_case(fixture, 'retry', seed, name)

    def events(self, out):
        return [json.loads(line) for line in (out / 'trace.jsonl').read_text().splitlines()]

    def write_events(self, out, events):
        (out / 'trace.jsonl').write_text(''.join(json.dumps(e) + '\n' for e in events))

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

    def test_a_restart_between_commit_and_retry_keeps_the_repair(self):
        for fixture, code, rows in (('fixed', 0, 1), ('faulty', 1, 2)):
            with self.subTest(fixture):
                got, summary, out = self.run_case(fixture, 'restart', 4242)
                self.assertEqual((got, summary['rows'], summary['effects'], summary['requests'], summary['ui_lines']),
                                 (code, rows, rows, 1, 1), summary)
                self.assertEqual(self.stored_rows(out), rows)
                events = self.events(out)
                first, again = [i for i, e in enumerate(events) if e['kind'] == 'commit' and e['method'] == 'POST']
                self.assertIn('boot', [e['kind'] for e in events[first:again]])

    def test_two_intended_adds_of_one_sku_persist_once_each_though_the_page_shows_one_line(self):
        for fixture, code, per_request in (('fixed', 0, [1, 1]), ('faulty', 1, [2, 1])):
            with self.subTest(fixture):
                got, summary, out = self.run_case(fixture, 'twice', 17)
                rows = sum(per_request)
                self.assertEqual((got, summary['rows'], summary['effects'], summary['requests'], summary['ui_lines']),
                                 (code, rows, rows, 2, 1), summary)
                self.assertEqual(summary['effects_per_request'], per_request)
                self.assertEqual(summary['predicates']['one_effect_per_request'], code == 0)
                self.assertEqual(self.stored_rows(out), rows)
                posts = [e for e in self.events(out) if e['kind'] == 'commit' and e['method'] == 'POST']
                self.assertEqual(len(posts), 3)
                self.assertEqual(posts[0]['rid'], posts[1]['rid'])
                self.assertNotEqual(posts[0]['rid'], posts[2]['rid'])

    def test_the_right_totals_with_one_request_applied_twice_and_one_dropped_fail(self):
        _, _, out = self.run_case('fixed', 'twice', 17)
        events = self.events(out)
        first, _, other = [e for e in events if e['kind'] == 'commit' and e['method'] == 'POST']
        first['changes'], other['changes'] = 2, 0
        self.write_events(out, events)
        got = demo.judge(out, 'twice', 17)
        self.assertEqual((got['status'], got['rows'], got['effects'], got['effects_per_request']), ('FAIL', 2, 2, [2, 0]))
        self.assertEqual(got['predicates'], {'one_item': True, 'one_mutation': True, 'one_effect_per_request': False})

    def test_a_restart_case_without_the_restart_gives_no_verdict(self):
        _, _, out = self.run_case('fixed', 'restart', 17)
        events = self.events(out)
        second = [i for i, e in enumerate(events) if e['kind'] == 'boot'][1]
        del events[second]
        self.write_events(out, events)
        with self.assertRaisesRegex(demo.Blocked, 'restarts'):
            demo.judge(out, 'restart', 17)

    def test_an_existing_output_is_never_overwritten(self):
        _, first, out = self.run_retry('fixed', 17, 'once')
        before = {p.name: p.read_bytes() for p in out.iterdir()}
        code, summary, _ = self.run_retry('faulty', 17, 'once')
        self.assertEqual((code, summary['status']), (2, 'BLOCKED'))
        self.assertEqual({p.name: p.read_bytes() for p in out.iterdir()}, before)

    def test_nothing_is_written_below_a_complete_or_blocked_result_also_through_a_link(self):
        _, _, done = self.run_retry('fixed', 17, 'done')
        partial = self.root / 'partial'                        # what a run blocked while grading leaves behind
        shutil.copytree(done, partial)
        (partial / 'receipt.json').unlink()
        (done / 'sub').mkdir()
        (self.root / 'link').symlink_to(partial, target_is_directory=True)
        for out in (done / 'sub' / 'again', partial / 'again', self.root / 'link' / 'again'):
            with self.subTest(str(out.relative_to(self.root))):
                code, summary = self.cli('run', '--fixture', 'fixed', '--case', 'retry', '--seed', 17, '--out', out)
                self.assertEqual((code, summary['status']), (2, 'BLOCKED'), summary)
                self.assertIn('previous result', summary['reason'])
                self.assertFalse(out.exists())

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

    def test_a_trace_out_of_order_or_under_mixed_request_ids_gives_no_verdict(self):
        _, _, out = self.run_case('fixed', 'restart', 17)
        good = self.events(out)
        kinds = [e['kind'] for e in good]
        retry, lost, last = kinds.index('retry'), kinds.index('lost'), len(good) - 1
        boot = kinds.index('boot', lost)
        answer = kinds.index('response')

        def swapped(a, b):
            events = list(good)
            events[a], events[b] = events[b], events[a]
            return events

        for name, events in (('restart after the retry', swapped(boot, retry)),
                             ('view before the adds', good[:2] + good[-4:] + good[2:-4]),
                             ('response of another request', good[:answer] + [dict(good[answer], rid='other')] + good[answer + 1:]),
                             ('extra event', good[:last] + [good[lost]] + good[last:])):
            with self.subTest(name):
                self.write_events(out, events)
                with self.assertRaises(demo.Blocked):
                    demo.judge(out, 'restart', 17)
        self.write_events(out, good)
        self.assertEqual(demo.judge(out, 'restart', 17)['status'], 'PASS')

    def test_stored_rows_the_trace_cannot_account_for_give_no_verdict(self):
        _, _, out = self.run_case('fixed', 'twice', 17)
        kept = (out / 'store.sqlite3').read_bytes()
        for name, change, reason in (
                ('both rows under one request', None, 'request id'),
                ('an id the trace never sent', "request_id = 'req-other' WHERE id > 1", 'request id'),
                ('a row without an id', 'request_id = NULL WHERE id > 1', 'request id'),
                ('a fraction of a unit', 'qty = 1.5 WHERE id > 1', 'quantity'),
                ('bytes for a SKU', 'sku = CAST(sku AS BLOB) WHERE id > 1', 'SKU')):
            with self.subTest(name):
                (out / 'store.sqlite3').write_bytes(kept)
                db = sqlite3.connect(out / 'store.sqlite3')
                with db:
                    if change is None:                             # the column is unique: rebuild the table without that
                        first = db.execute('SELECT request_id FROM cart_items WHERE id = 1').fetchone()[0]
                        db.execute('CREATE TABLE copy (id INTEGER PRIMARY KEY, sku TEXT, qty INTEGER, request_id TEXT, at INTEGER)')
                        db.execute('INSERT INTO copy SELECT * FROM cart_items')
                        db.execute('DROP TABLE cart_items')
                        db.execute('ALTER TABLE copy RENAME TO cart_items')
                        db.execute('UPDATE cart_items SET request_id = ?', (first,))
                    else:
                        db.execute('UPDATE cart_items SET ' + change)
                db.close()
                with self.assertRaisesRegex(demo.Blocked, reason):
                    demo.judge(out, 'twice', 17)

    def test_a_page_that_omits_the_stored_line_gives_no_verdict(self):
        _, _, out = self.run_retry('fixed', 17)
        events = self.events(out)
        events[-1]['lines'] = []
        self.write_events(out, events)
        with self.assertRaisesRegex(demo.Blocked, 'do not match'):
            demo.judge(out, 'retry', 17)


    def replay_variant(self, old, new, case='retry'):
        """fixed.py with one piece of text replaced, run in process in place of the shipped source."""
        text = (CART / 'fixed.py').read_text()
        self.assertEqual(text.count(old), 1, old)
        out = self.root / ('variant-%d' % len(list(self.root.iterdir())))
        with mock.patch.object(demo, 'shipped', return_value=text.replace(old, new).encode()), \
                contextlib.redirect_stdout(io.StringIO()) as printed:
            code = demo.main(['run', '--fixture', 'fixed', '--case', case, '--seed', '17', '--out', str(out)])
        return code, json.loads(printed.getvalue())

    def test_another_sku_than_the_requested_one_is_a_failed_app(self):
        code, summary = self.replay_variant("(body['sku'], body['qty'],", "('W-000', body['qty'],")
        self.assertEqual((code, summary['status'], summary['rows'], summary['units']), (1, 'FAIL', 1, 1), summary)
        self.assertFalse(summary['predicates']['one_effect_per_request'])

    def test_a_row_change_the_store_does_not_show_gives_no_verdict(self):
        insert = "INSERT OR IGNORE INTO cart_items (sku, qty, request_id, at) VALUES (?,?,?,?)'"
        upsert = insert.replace('OR IGNORE ', '')[:-1] + " ON CONFLICT(request_id) DO UPDATE SET qty = excluded.qty'"
        code, summary = self.replay_variant(insert, upsert)
        self.assertEqual((code, summary['status']), (2, 'BLOCKED'), summary)
        self.assertIn('do not match', summary['reason'])

    def test_a_trace_with_impossible_ids_counts_or_statuses_gives_no_verdict(self):
        _, _, out = self.run_retry('fixed', 17)
        good = self.events(out)
        post = next(i for i, e in enumerate(good) if e['kind'] == 'commit')
        answer = next(i for i, e in enumerate(good) if e['kind'] == 'response')

        def changed(at, **values):
            return [dict(e, **values) if i in at else e for i, e in enumerate(good)]

        every = range(len(good))
        for name, events, reason in (('null run ids', changed(every, run=None), 'run id'),
                                     ('another run id', changed([post], run='other'), 'run id'),
                                     ('empty request ids', [dict(e, rid='') if e.get('rid') else e for e in good], 'request id'),
                                     ('boolean count', changed([post], changes=True), 'row changes'),
                                     ('no count', changed([post], changes=None), 'row changes'),
                                     ('other status', changed([answer], status=200), 'status')):
            with self.subTest(name):
                self.write_events(out, events)
                with self.assertRaisesRegex(demo.Blocked, reason):
                    demo.judge(out, 'retry', 17)


    def test_lab_written_fields_that_contradict_the_case_seed_or_run_give_no_verdict(self):
        _, _, out = self.run_case('fixed', 'twice', 17)
        good = self.events(out)
        kinds = [e['kind'] for e in good]
        retry = kinds.index('retry')
        first = good[kinds.index('request')]['rid']

        def changed(at, **values):
            return [dict(e, **values) if i == at else e for i, e in enumerate(good)]

        for name, events, reason in (
                ('header of a catalog scenario', changed(0, scenario='cart.retry.v1'), 'header'),
                ('not a variant', changed(0, variant=False), 'header'),
                ('seed as a float', changed(0, seed=17.0), 'header'),
                ('another clock origin', changed(0, t=1), 'header'),
                ('an extra header field', changed(0, note='x'), 'header'),
                ('a late view', changed(len(good) - 1, t=good[-1]['t'] + 700), 'clock'),
                ('no time', [{k: v for k, v in e.items() if i != retry or k != 't'} for i, e in enumerate(good)], 'clock'),
                ('a third attempt', changed(retry, attempt=3), 'retry'),
                ('another request id', [dict(e, rid='req-other') if e.get('rid') == first else e for e in good], 'driver')):
            with self.subTest(name):
                self.write_events(out, events)
                with self.assertRaisesRegex(demo.Blocked, reason):
                    demo.judge(out, 'twice', 17)
        self.write_events(out, good)
        self.assertEqual(demo.judge(out, 'twice', 17)['status'], 'PASS')

    def test_a_claim_in_the_trace_that_the_lab_does_not_write_gives_no_verdict(self):
        _, _, out = self.run_retry('fixed', 17)
        good = self.events(out)

        def changed(kind, **values):
            return [dict(e, **values) if e['kind'] == kind else e for e in good]

        sku = good[-1]['lines'][0]['sku']
        for name, events, reason in (
                ('a row change on the lost answer', changed('lost', changes=1), 'fields'),
                ('a status on a request', changed('request', status=500), 'fields'),
                ('lines at a restart', changed('boot', lines=[]), 'fields'),
                ('status as a float', [dict(e, status=201.0) if 'status' in e and e.get('method') == 'POST' else e
                                       for e in good], 'did not succeed'),
                ('a quantity of true on the page', changed('ui', lines=[{'sku': sku, 'qty': True}]), 'do not match')):
            with self.subTest(name):
                self.write_events(out, events)
                with self.assertRaisesRegex(demo.Blocked, reason):
                    demo.judge(out, 'retry', 17)

    def test_a_view_that_rewrites_a_row_gives_no_verdict(self):
        view = "            rows = self.store.execute('SELECT sku, MAX(qty)"
        code, summary = self.replay_variant(view, "            self.store.execute('UPDATE cart_items SET at = at')\n" + view)
        self.assertEqual((code, summary['status']), (2, 'BLOCKED'), summary)
        self.assertIn('view in the trace changed rows', summary['reason'])


class Recheck(unittest.TestCase):
    setUp, cli, run_case, events, write_events = Retry.setUp, Retry.cli, Retry.run_case, Retry.events, Retry.write_events
    NAMES = ('receipt.json', 'store.sqlite3', 'trace.jsonl')

    def made(self, fixture='fixed', case='retry', name=None):
        _, summary, out = self.run_case(fixture, case, 17, name)
        return out, summary['receipt_sha256']

    def check(self, out, digest):
        return self.cli('check', '--dir', out, '--digest', digest)

    def refused(self, out, digest, reason):
        code, summary = self.check(out, digest)
        self.assertEqual((code, summary['status']), (2, 'BLOCKED'), summary)
        self.assertRegex(summary['reason'], reason)

    def resealed(self, out, **changes):
        """Rewrite the receipt as someone who also controls the kept digest would, to reach the checks behind it."""
        receipt = dict(json.loads((out / 'receipt.json').read_bytes()), **changes)
        data = demo.encode(receipt)
        (out / 'receipt.json').write_bytes(data)
        return hashlib.sha256(data).hexdigest()

    def relisted(self, out, name):
        data = (out / name).read_bytes()
        files = json.loads((out / 'receipt.json').read_bytes())['files']
        files[name] = {'bytes': len(data), 'sha256': hashlib.sha256(data).hexdigest()}
        return self.resealed(out, files=files)

    def snapshot(self, root):
        return {str(p.relative_to(root)): p.read_bytes() for p in root.rglob('*') if p.is_file()}

    def test_every_case_rechecks_to_the_same_verdict_and_leaves_the_files_and_sources_unchanged(self):
        sources = self.snapshot(X / 'integrations' / 'web')
        for fixture, code in (('fixed', 0), ('faulty', 1)):
            for case in ('retry', 'restart', 'twice'):
                with self.subTest(fixture=fixture, case=case):
                    out, digest = self.made(fixture, case)
                    before = self.snapshot(out)
                    got, summary = self.check(out, digest)
                    self.assertEqual((got, summary['receipt_sha256']), (code, digest), summary)
                    self.assertEqual(self.snapshot(out), before)
        self.assertEqual(self.snapshot(X / 'integrations' / 'web'), sources)

    def test_the_receipt_lists_the_raw_files_and_what_measured_them(self):
        out, _ = self.made()
        receipt = json.loads((out / 'receipt.json').read_bytes())
        for name in ('trace.jsonl', 'store.sqlite3'):
            data = (out / name).read_bytes()
            self.assertEqual(receipt['files'][name], {'bytes': len(data), 'sha256': hashlib.sha256(data).hexdigest()})
        catalog = json.loads((X / 'integrations' / 'web' / 'lab_cart' / 'catalog.json').read_text())
        self.assertEqual(receipt['driver']['digest'], catalog['executables']['cart-client.v1']['digest'])
        self.assertEqual(receipt['scenario']['digest'], catalog['scenarios']['cart.retry.v1']['digest'])
        self.assertEqual(receipt['grader']['code_sha256'], hashlib.sha256((X / 'integrations' / 'web' / 'lab_grade.py').read_bytes()).hexdigest())
        self.assertEqual(receipt['tool_sha256'], hashlib.sha256(CLI.read_bytes()).hexdigest())

    def test_incomplete_extra_or_indirect_data_is_refused(self):
        out, digest = self.made()
        for name in self.NAMES:
            path, aside = out / name, self.root / ('aside-' + name)
            original = path.read_bytes()
            with self.subTest('missing', name=name):
                path.rename(aside)
                self.refused(out, digest, 'exactly')
            with self.subTest('symlink', name=name):
                path.symlink_to(aside)
                self.refused(out, digest, 'symbolic link')
                path.unlink()
            with self.subTest('not a file', name=name):
                path.mkdir()
                self.refused(out, digest, 'regular file')
                path.rmdir()
            aside.rename(path)
            self.assertEqual(path.read_bytes(), original)
        extra = out / 'store.sqlite3-journal'
        extra.write_bytes(b'')
        self.refused(out, digest, 'exactly')
        extra.unlink()
        link = self.root / 'link'
        link.symlink_to(out, target_is_directory=True)
        for path in (str(link), str(link) + '/'):
            self.refused(path, digest, 'NotADirectoryError|symbolic link')
        self.assertEqual(self.check(out, digest)[0], 0)

    def test_only_the_exact_receipt_bytes_match_the_kept_digest(self):
        out, digest = self.made()
        data = (out / 'receipt.json').read_bytes()
        self.assertEqual(self.check(out, digest.upper())[0], 0)
        self.refused(out, '0' * 64, 'supplied digest')
        self.refused(out, digest[:-1], '64 hex')
        (out / 'receipt.json').write_bytes(json.dumps(json.loads(data)).encode())      # same content, other bytes
        self.refused(out, digest, 'supplied digest')
        self.refused(out, hashlib.sha256((out / 'receipt.json').read_bytes()).hexdigest(), 'encoding')

    def test_wrong_source_measurements_or_counts_are_refused_even_with_a_matching_digest(self):
        out, _ = self.made('faulty')
        data = (out / 'receipt.json').read_bytes()
        receipt = json.loads(data)
        other = hashlib.sha256((CART / 'fixed.py').read_bytes()).hexdigest()
        for key, value in (('source_sha256', other), ('fixture', 'fixed'), ('status', 'PASS'), ('rows', 1), ('run', 'another'),
                           ('tool_sha256', other), ('driver', dict(receipt['driver'], digest='sha256:' + other)),
                           ('grader', dict(receipt['grader'], code_sha256=other))):
            with self.subTest(key):
                self.refused(out, self.resealed(out, **{key: value}), 'differs in')
                (out / 'receipt.json').write_bytes(data)
        for key, value in (('seed', 18), ('case', 'restart')):
            with self.subTest(key):
                self.refused(out, self.resealed(out, **{key: value}), 'seed|case definition')
                (out / 'receipt.json').write_bytes(data)

    def test_changed_raw_files_are_refused_and_relisted_ones_are_regraded(self):
        out, digest = self.made('faulty')
        kept = self.snapshot(out)

        def delete_a_row():
            db = sqlite3.connect(out / 'store.sqlite3')
            with db:
                db.execute('DELETE FROM cart_items WHERE id = 2')
            db.close()

        for name, change in (('store.sqlite3', delete_a_row), ('trace.jsonl', lambda: self.write_events(out, self.events(out)[:-1]))):
            with self.subTest(name):
                change()
                self.refused(out, digest, name + ' is not the file')
                self.refused(out, self.relisted(out, name), 'do not match|did not succeed')
                for restore, data in kept.items():
                    (out / restore).write_bytes(data)
                self.assertEqual(self.check(out, digest)[0], 1)

    def test_output_cannot_collide_or_land_in_the_supplied_sources(self):
        dangling = self.root / 'dangling'
        dangling.symlink_to(self.root / 'nowhere')
        inside = CART / 'xlab-demo-out'
        for out in (dangling, inside):
            with self.subTest(out.name):
                code, summary = self.cli('run', '--fixture', 'fixed', '--case', 'retry', '--seed', 17, '--out', out)
                self.assertEqual((code, summary['status']), (2, 'BLOCKED'), summary)
        self.assertFalse((self.root / 'nowhere').exists())
        self.assertFalse(inside.exists())


class Review(unittest.TestCase):
    """What docs/xlab-demo.md tells two reviewers and an operator to rely on."""
    setUp = Retry.setUp
    PER_EXECUTION = {'run', 'files', 'receipt_sha256'}                  # what two replays of the same inputs may differ in

    def cli_from(self, cwd, *args, tool=CLI):
        p = subprocess.run([sys.executable, '-B', str(tool)] + [str(a) for a in args], cwd=cwd, capture_output=True, text=True, timeout=60)
        return p.returncode, json.loads(p.stdout)

    def fresh(self, name):
        path = self.root / name
        path.mkdir()
        return path

    def replayed(self, who, fixture, case, seed):
        """One replay from its own new working directory, with a relative --out: (exit code, summary, result directory)."""
        cwd = self.fresh('%s-%s-%s-%d' % (who, fixture, case, seed))
        code, summary = self.cli_from(cwd, 'run', '--fixture', fixture, '--case', case, '--seed', seed, '--out', 'result')
        return code, summary, cwd / 'result'

    def same(self, a, b):
        self.assertEqual(set(a), set(b))
        self.assertEqual({k: v for k, v in a.items() if k not in self.PER_EXECUTION},
                         {k: v for k, v in b.items() if k not in self.PER_EXECUTION})

    def main(self, *args):
        with contextlib.redirect_stdout(io.StringIO()) as out:
            code = demo.main([str(a) for a in args])
        return code, json.loads(out.getvalue())

    def test_the_rollback_removes_every_file_that_needs_the_tool(self):
        rollback = (X / 'docs' / 'xlab-demo.md').read_text().split('## Rollback', 1)[1]
        tests = [p for p in (X / 'tests').glob('test_*.py') if 'xlab_demo.py' in p.read_text()]
        for path in [CLI, X / 'docs' / 'xlab-demo.md'] + tests:
            with self.subTest(path.name):
                self.assertIn('`%s`' % path.relative_to(X).as_posix(), rollback)

    def test_fresh_replays_of_every_control_have_distinct_run_ids_and_equal_outcomes(self):
        # the walkthrough's table: (fixture, seed) -> exit code, then stored rows for retry, restart and twice
        table = {('fixed', 17): (0, 1, 1, 2), ('faulty', 17): (1, 2, 2, 3), ('overfit', 17): (0, 1, 1, 2),
                 ('fixed', 4242): (0, 1, 1, 2), ('faulty', 4242): (1, 2, 2, 3), ('overfit', 4242): (1, 2, 2, 3)}
        for (fixture, seed), (code, *rows) in table.items():
            for case, stored in zip(('retry', 'restart', 'twice'), rows):
                with self.subTest(fixture=fixture, case=case, seed=seed):
                    runs = [self.replayed(who, fixture, case, seed) for who in ('a', 'b')]
                    self.assertEqual([(c, s['rows']) for c, s, _ in runs], [(code, stored)] * 2, runs)
                    a, b = runs[0][1], runs[1][1]
                    self.assertNotEqual(a['run'], b['run'])
                    self.same(a, b)
                    for _, summary, out in runs:                        # the digest is what the stored files normalize to
                        norm = demo.G.normalize(demo.G.read_trace(str(out / 'trace.jsonl')), demo.G.read_store(str(out / 'store.sqlite3')))
                        self.assertEqual(demo.G.outcome_digest(norm), summary['outcome_digest'])

    def test_a_second_reviewer_rechecks_a_copy_and_replays_the_same_inputs(self):
        for fixture, code in (('fixed', 0), ('faulty', 1)):
            with self.subTest(fixture):
                _, first, out = self.replayed('first', fixture, 'retry', 17)
                cwd = self.fresh('second-' + fixture)
                shutil.copytree(out, cwd / 'received')
                got, checked = self.cli_from(cwd, 'check', '--dir', 'received', '--digest', first['receipt_sha256'])
                self.assertEqual(got, code, checked)
                self.assertEqual(checked, first)
                got, own = self.cli_from(cwd, 'run', '--fixture', fixture, '--case', 'retry', '--seed', 17, '--out', 'own')
                self.assertEqual(got, code, own)
                self.same(first, own)
                self.assertNotEqual(own['receipt_sha256'], first['receipt_sha256'])

    def test_a_replay_that_crashes_or_hangs_is_blocked_and_leaves_nothing(self):
        for name, behaviour in (('crash', {'return_value': subprocess.CompletedProcess([], 1)}),
                                ('hang', {'side_effect': subprocess.TimeoutExpired('replay', 30)})):
            with self.subTest(name), mock.patch.object(demo.subprocess, 'run', **behaviour):
                out = self.root / name
                code, summary = self.main('run', '--fixture', 'fixed', '--case', 'retry', '--seed', 17, '--out', out)
                self.assertEqual((code, summary['status']), (2, 'BLOCKED'), summary)
                self.assertNotIn('receipt_sha256', summary)
                self.assertFalse(out.exists())

    def test_a_run_blocked_while_grading_leaves_no_receipt_and_does_not_check(self):
        out = self.root / 'partial'
        with mock.patch.object(demo, 'judge', side_effect=demo.Blocked('not gradable')):
            code, summary = self.main('run', '--fixture', 'faulty', '--case', 'retry', '--seed', 17, '--out', out)
        self.assertEqual((code, summary), (2, {'status': 'BLOCKED', 'reason': 'not gradable'}))
        self.assertEqual(sorted(p.name for p in out.iterdir()), ['store.sqlite3', 'trace.jsonl'])
        code, summary = self.main('check', '--dir', out, '--digest', '0' * 64)
        self.assertEqual((code, summary['status']), (2, 'BLOCKED'), summary)

    def test_a_write_that_fails_leaves_no_half_written_file(self):
        real, written = open, ['trace.jsonl', 'store.sqlite3', 'receipt.json']
        for i, name in enumerate(written):
            def opening(path, mode='r', *args, **kwargs):
                f = real(path, mode, *args, **kwargs)
                if mode == 'xb' and name in Path(path).name:
                    write = f.write

                    def full(data):
                        write(data[:len(data) // 2])
                        raise OSError(28, 'No space left on device')
                    f.write = full
                return f

            with self.subTest(name):
                out = self.root / ('full%d' % i)
                with mock.patch.object(demo, 'open', opening, create=True):
                    code, summary = self.main('run', '--fixture', 'fixed', '--case', 'retry', '--seed', 17, '--out', out)
                self.assertEqual((code, summary['status']), (2, 'BLOCKED'), summary)
                self.assertIn('No space left', summary['reason'])
                self.assertEqual(sorted(p.name for p in out.iterdir()), sorted(written[:i]))

    def test_a_missing_grader_is_blocked_and_not_a_failed_app(self):
        alone = self.fresh('tools') / CLI.name                          # the tool without the repository around it
        shutil.copyfile(CLI, alone)
        code, summary = self.cli_from(self.root, 'run', '--fixture', 'fixed', '--case', 'retry', '--seed', 17, '--out', 'no', tool=alone)
        self.assertEqual((code, summary['status']), (2, 'BLOCKED'), summary)
        self.assertIn('grader cannot be loaded', summary['reason'])
        self.assertFalse((self.root / 'no').exists())

    def test_a_summary_that_cannot_be_written_never_exits_as_a_pass_or_a_failed_app(self):
        with mock.patch.object(demo, 'print', side_effect=BrokenPipeError(32, 'Broken pipe'), create=True):
            for status in ('PASS', 'FAIL', 'BLOCKED'):
                with self.subTest(status):
                    self.assertEqual(demo.emit({'status': status}), 2)


if __name__ == '__main__':
    unittest.main()
