"""Adversarial tests for tools/xlab_demo.py: wrong input, boundaries, damaged evidence and error paths. Standard library only.

    python3 -m unittest discover -s tests -p test_xlab_demo_adversarial.py

Tests that swap the replayed source do it by patching demo.shipped in process, with text derived from fixed.py: they probe the
grading rule itself. No fixture file is changed.
"""
import contextlib
import hashlib
import importlib.util
import io
import json
import os
import re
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
WEB = X / 'integrations' / 'web'
CART = WEB / 'lab_fixtures' / 'cart'
DOC = X / 'docs' / 'xlab-demo.md'

_spec = importlib.util.spec_from_file_location('xlab_demo_adversarial_target', CLI)
demo = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(demo)


def variant(old, new):
    """fixed.py with one piece of text replaced, as bytes."""
    text = (CART / 'fixed.py').read_text()
    assert text.count(old) == 1, old
    return text.replace(old, new).encode()


class Base(unittest.TestCase):
    def setUp(self):
        self.td = tempfile.TemporaryDirectory()
        self.addCleanup(self.td.cleanup)
        self.root = Path(self.td.name)
        self.count = 0

    def cli(self, *args, cwd=None):
        p = subprocess.run([sys.executable, '-B', str(CLI)] + [str(a) for a in args], cwd=cwd, capture_output=True, text=True,
                           timeout=60)
        return p.returncode, json.loads(p.stdout)

    def main(self, *args):
        with contextlib.redirect_stdout(io.StringIO()) as out:
            code = demo.main([str(a) for a in args])
        return code, json.loads(out.getvalue())

    def run_args(self, fixture='fixed', case='retry', seed=17, out=None):
        if out is None:
            self.count += 1
            out = self.root / ('out%d' % self.count)
        return ['run', '--fixture', fixture, '--case', case, '--seed', str(seed), '--out', str(out)], out

    def made(self, fixture='fixed', case='retry', seed=17):
        args, out = self.run_args(fixture, case, seed)
        _, summary = self.cli(*args)
        self.assertIn(summary['status'], ('PASS', 'FAIL'), summary)
        return out, summary

    def events(self, out):
        return [json.loads(line) for line in (out / 'trace.jsonl').read_text().splitlines()]

    def write_events(self, out, events):
        (out / 'trace.jsonl').write_text(''.join(json.dumps(e) + '\n' for e in events))

    def sql(self, out, statement):
        db = sqlite3.connect(out / 'store.sqlite3')
        with db:
            db.execute(statement)
        db.close()

    def assert_no_verdict(self, out, case, seed=17):
        """judge() must refuse this directory; show the verdict it gave when it does not."""
        try:
            got = demo.judge(out, case, seed)
        except demo.Blocked:
            return
        self.fail('invalid evidence was graded %s: %s' % (got['status'], got))


class EvidenceConsistency(Base):
    """g3: evidence in which the trace and the store, or the trace and itself, disagree must give no verdict."""

    def test_a_stored_quantity_the_trace_never_saw_gives_no_verdict(self):
        out, _ = self.made('fixed')
        self.sql(out, 'UPDATE cart_items SET qty = 999')          # the page in the trace showed qty 1
        self.assert_no_verdict(out, 'retry')

    def test_a_page_quantity_that_differs_from_the_store_gives_no_verdict(self):
        out, _ = self.made('fixed')
        events = self.events(out)
        for e in events:
            if e['kind'] == 'ui':
                e['lines'][0]['qty'] = 7
        self.write_events(out, events)
        self.assert_no_verdict(out, 'retry')

    def test_a_lost_and_retry_naming_another_request_give_no_verdict(self):
        out, _ = self.made('fixed')
        events = self.events(out)
        for e in events:
            if e['kind'] in ('lost', 'retry'):
                e['rid'] = 'req-never-sent'
        self.write_events(out, events)
        self.assert_no_verdict(out, 'retry')

    def test_a_loss_recorded_after_the_retry_already_finished_gives_no_verdict(self):
        out, _ = self.made('fixed')
        events = self.events(out)
        moved = [e for e in events if e['kind'] in ('lost', 'retry')]
        self.write_events(out, [e for e in events if e['kind'] not in ('lost', 'retry')] + moved)
        self.assert_no_verdict(out, 'retry')

    def test_a_trace_whose_request_ids_are_all_null_gives_no_verdict(self):
        out, _ = self.made('fixed')
        events = self.events(out)
        for e in events:
            if 'rid' in e:
                e['rid'] = None                   # what the lab writes for a request that carries no id
        self.write_events(out, events)
        self.assert_no_verdict(out, 'retry')

    def test_negative_row_changes_that_cancel_a_duplicate_give_no_verdict(self):
        out, _ = self.made('fixed')
        events = self.events(out)
        first, again = [e for e in events if e['kind'] == 'commit' and e['method'] == 'POST']
        first['changes'], again['changes'] = 2, -1
        self.write_events(out, events)
        self.assert_no_verdict(out, 'retry')

    def test_damaged_traces_and_stores_give_no_verdict(self):
        out, _ = self.made('fixed')
        kept = {name: (out / name).read_bytes() for name in demo.EVIDENCE}
        events = self.events(out)
        damage = {
            'empty trace': ('trace.jsonl', b''),
            'truncated line': ('trace.jsonl', kept['trace.jsonl'][:-20]),
            'not an object': ('trace.jsonl', b'[]\n'),
            'no ui': ('trace.jsonl', ''.join(json.dumps(e) + '\n' for e in events if e['kind'] != 'ui').encode()),
            'error event': ('trace.jsonl', kept['trace.jsonl'] + b'{"kind": "error"}\n'),
            'empty store': ('store.sqlite3', b''),
            'not a database': ('store.sqlite3', b'not sqlite' * 100),
        }
        for label, (name, data) in damage.items():
            with self.subTest(label):
                (out / name).write_bytes(data)
                self.assert_no_verdict(out, 'retry')
                (out / name).write_bytes(kept[name])

    def test_evidence_of_one_case_or_seed_is_not_graded_as_another(self):
        out, _ = self.made('fixed', 'retry', 17)
        for case, seed in (('restart', 17), ('twice', 17), ('retry', 18)):
            with self.subTest(case=case, seed=seed):
                self.assert_no_verdict(out, case, seed)


class Binding(Base):
    """g3: what the receipt names, and what check accepts."""

    def test_the_receipt_names_the_source_bytes_that_were_replayed(self):
        faulty, fixed = (CART / 'faulty.py').read_bytes(), (CART / 'fixed.py').read_bytes()
        reads = []

        def changing(fixture):                    # the file is replaced after it was read for the replay
            reads.append(fixture)
            return faulty if len(reads) == 1 else fixed

        args, _ = self.run_args('faulty')
        with mock.patch.object(demo, 'shipped', side_effect=changing):
            code, summary = self.main(*args)
        if code == 2:
            return                                # refusing a source that changed under the run is also right
        self.assertEqual(summary['source_sha256'], hashlib.sha256(faulty).hexdigest(),
                         'the faulty bytes ran (%s), but the receipt names bytes that never did' % summary['status'])

    def test_a_receipt_of_the_wrong_shape_is_blocked_even_when_its_digest_matches(self):
        out, _ = self.made('fixed')
        good = json.loads((out / 'receipt.json').read_bytes())
        shapes = {'not json': b'{', 'empty': b'', 'list': b'[]\n', 'null': b'null\n', 'no format': b'{}\n',
                  'seed true': demo.encode(dict(good, seed=True)), 'seed float': demo.encode(dict(good, seed=17.0)),
                  'case list': demo.encode(dict(good, case=[])), 'files null': demo.encode(dict(good, files=None)),
                  'extra key': demo.encode(dict(good, signed_by='someone')), 'nested': b'[' * 30000 + b']' * 30000}
        for label, data in shapes.items():
            with self.subTest(label):
                (out / 'receipt.json').write_bytes(data)
                code, summary = self.cli('check', '--dir', out, '--digest', hashlib.sha256(data).hexdigest())
                self.assertEqual((code, summary['status']), (2, 'BLOCKED'), summary)

    def test_oversized_and_fifo_evidence_is_blocked_without_hanging(self):
        out, summary = self.made('fixed')
        for name, limit in demo.LIMITS.items():
            path = out / name
            original = path.read_bytes()
            with self.subTest('oversized', name=name):
                path.write_bytes(b'x' * (limit + 1))
                code, got = self.cli('check', '--dir', out, '--digest', summary['receipt_sha256'])
                self.assertEqual((code, got['status']), (2, 'BLOCKED'), got)
                self.assertIn('too large', got['reason'])
            with self.subTest('fifo', name=name):
                path.unlink()
                os.mkfifo(path)
                code, got = self.cli('check', '--dir', out, '--digest', summary['receipt_sha256'])
                self.assertEqual((code, got['status']), (2, 'BLOCKED'), got)
                path.unlink()
            path.write_bytes(original)

    def test_malformed_digests_and_directories_are_blocked(self):
        out, summary = self.made('fixed')
        digest = summary['receipt_sha256']
        for where, what in ((out, ''), (out, 'sha256:' + digest), (out, digest + '0'), (out, ' ' + digest), (out, 'g' * 64),
                            (out / 'receipt.json', digest), (self.root / 'absent', digest), (self.root, digest)):
            with self.subTest(where=where.name, what=what[:12]):
                code, got = self.cli('check', '--dir', where, '--digest', what)
                self.assertEqual((code, got['status']), (2, 'BLOCKED'), got)

    def test_nothing_that_already_exists_is_written_into(self):
        empty, plain, target = self.root / 'empty', self.root / 'plain', self.root / 'target'
        empty.mkdir()
        target.mkdir()
        plain.write_bytes(b'mine')
        link = self.root / 'link'
        link.symlink_to(target, target_is_directory=True)
        for out in (empty, plain, link, plain / 'below', self.root / 'no-parent' / 'out'):
            with self.subTest(out.name):
                args, _ = self.run_args(out=out)
                code, got = self.cli(*args)
                self.assertEqual((code, got['status']), (2, 'BLOCKED'), got)
        self.assertEqual((list(empty.iterdir()), list(target.iterdir()), plain.read_bytes()), ([], [], b'mine'))
        self.assertFalse((self.root / 'no-parent').exists())


class Rule(Base):
    """g1, g2: one persisted effect per distinct request, and the public controls."""

    def replay_source(self, source, case='retry'):
        args, out = self.run_args('fixed', case)
        with mock.patch.object(demo, 'shipped', return_value=source):
            code, summary = self.main(*args)
        return code, summary, out

    def test_a_retry_that_doubles_the_stored_quantity_is_a_failed_app(self):
        source = variant("INSERT OR IGNORE INTO cart_items (sku, qty, request_id, at) VALUES (?,?,?,?)'",
                         "INSERT INTO cart_items (sku, qty, request_id, at) VALUES (?,?,?,?) "
                         "ON CONFLICT(request_id) DO UPDATE SET qty = qty + 1'")
        code, summary, _ = self.replay_source(source)
        self.assertEqual((code, summary['status']), (1, 'FAIL'), summary)

    def test_one_add_of_one_that_persists_two_units_does_not_pass(self):
        source = variant("(body['sku'], body['qty'],", "(body['sku'], body['qty'] * 2,")
        code, summary, _ = self.replay_source(source)
        self.assertNotEqual((code, summary['status']), (0, 'PASS'), summary)

    def test_a_repair_that_forgets_request_ids_on_restart_fails_only_the_restart_case(self):
        source = variant("        store.execute('CREATE TABLE", "        self.seen = set()\n        store.execute('CREATE TABLE")
        source = source.decode().replace('request_id TEXT UNIQUE', 'request_id TEXT').replace(
            "            self.store.execute('INSERT OR IGNORE",
            "            if body['request_id'] in self.seen:\n                return 201, {'ok': True}\n"
            "            self.seen.add(body['request_id'])\n            self.store.execute('INSERT OR IGNORE").encode()
        for case, want, rows in (('retry', 0, 1), ('restart', 1, 2)):
            with self.subTest(case):
                code, summary, _ = self.replay_source(source, case)
                self.assertEqual((code, summary.get('rows')), (want, rows), summary)

    def test_a_repair_that_deduplicates_by_sku_fails_the_two_intended_adds(self):
        source = variant('request_id TEXT UNIQUE', 'request_id TEXT').decode().replace(
            'sku TEXT,', 'sku TEXT UNIQUE,').encode()
        code, summary, _ = self.replay_source(source, 'twice')
        self.assertNotEqual((code, summary['status']), (0, 'PASS'), summary)

    def test_an_app_that_raises_or_drops_every_add_never_passes(self):
        add = "            self.store.execute('INSERT OR IGNORE"
        for label, old, new, want in (('raises', add, "            raise ValueError('boom')\n" + add, (2, 'BLOCKED')),
                                      ('drops', add, "            return 201, {'ok': True}\n" + add, (1, 'FAIL')),
                                      ('will not import', 'class Cart:', 'class Cart(:', (2, 'BLOCKED'))):
            with self.subTest(label):
                code, summary, out = self.replay_source(variant(old, new))
                self.assertEqual((code, summary['status']), want, summary)
                self.assertEqual((out / 'receipt.json').exists(), want[0] == 1)

    def test_the_lost_acknowledgment_is_the_first_one_in_every_real_replay(self):
        for case in ('retry', 'restart', 'twice'):
            with self.subTest(case):
                out, _ = self.made('faulty', case)
                events = self.events(out)
                sent = [e['rid'] for e in events if e['kind'] == 'request' and e['method'] == 'POST']
                for kind in ('lost', 'retry'):
                    self.assertEqual([e['rid'] for e in events if e['kind'] == kind], [sent[0]])

    def test_the_overfit_verdict_at_boundary_and_large_seeds_follows_the_stored_sku(self):
        public = ('W-534', 'W-947', 'W-012')
        for seed in (0, 1, 9999, 10000, 2 ** 64 + 1):
            with self.subTest(seed):
                out, summary = self.made('overfit', 'retry', seed)
                sku = next(e for e in self.events(out) if e['kind'] == 'ui')['lines'][0]['sku']
                self.assertEqual((summary['status'], summary['rows']), ('PASS', 1) if sku in public else ('FAIL', 2), summary)
                self.assertEqual(summary['ui_lines'], 1)

    def test_missing_and_malformed_arguments_are_blocked_as_json(self):
        args, out = self.run_args()
        bad = {'nothing': [], 'unknown command': ['replay'], 'no out': args[:-2], 'float seed': args[:6] + ['1.5'] + args[7:],
               'empty seed': args[:6] + [''] + args[7:], 'huge seed': args[:6] + ['9' * 5000] + args[7:],
               'upper fixture': args[:2] + ['FIXED'] + args[3:], 'unshipped fixture': args[:2] + ['flaky'] + args[3:],
               'traversal': args[:2] + ['../cart/fixed'] + args[3:], 'extra': args + ['--source', str(CART)]}
        for label, argv in bad.items():
            with self.subTest(label):
                code, summary = self.cli(*argv)
                self.assertEqual((code, summary['status']), (2, 'BLOCKED'), summary)
                self.assertFalse(out.exists())


class Handoff(Base):
    """g4: replays elsewhere, the walkthrough as written, and the existing lab tests."""

    def test_replays_under_another_locale_zone_and_hash_seed_are_equal(self):
        results = []
        for i, env in enumerate(({'LANG': 'C', 'TZ': 'UTC', 'PYTHONHASHSEED': '1'},
                                 {'LANG': 'C.UTF-8', 'TZ': 'Pacific/Kiritimati', 'PYTHONHASHSEED': '2', 'PYTHONOPTIMIZE': '2'})):
            cwd = self.root / ('dir with space #?%% %d é' % i)
            cwd.mkdir()
            p = subprocess.run([sys.executable, '-B', str(CLI), 'run', '--fixture', 'faulty', '--case', 'twice', '--seed', '17',
                                '--out', 'result'], cwd=cwd, env=dict(env, PATH='/usr/bin:/bin'), capture_output=True, text=True,
                               timeout=60)
            self.assertEqual(p.returncode, 1, p.stdout + p.stderr)
            results.append(json.loads(p.stdout))
        a, b = results
        self.assertNotEqual(a['run'], b['run'])
        skip = ('run', 'files', 'receipt_sha256')
        self.assertEqual({k: v for k, v in a.items() if k not in skip}, {k: v for k, v in b.items() if k not in skip})

    def test_hostile_modules_in_the_working_directory_change_nothing(self):
        for name in ('json.py', 'scenarios.py', 'server.py', 'lab_grade.py', 'sqlite3.py'):
            (self.root / name).write_text('raise SystemExit(0)\n')
        args, _ = self.run_args('faulty', out='result')
        code, summary = self.cli(*args, cwd=self.root)
        self.assertEqual((code, summary['status'], summary['rows']), (1, 'FAIL', 2), summary)

    def test_the_walkthrough_commands_run_as_written(self):
        blocks = re.findall(r'```sh\n(.*?)```', DOC.read_text(), re.S)
        lines = [line.strip() for block in blocks for line in block.splitlines() if line.strip()]
        work = self.root / 'work'
        work.mkdir()
        env = dict(os.environ, work=str(work))

        def shell(command):
            return subprocess.run(['sh', '-c', command], cwd=X, env=env, capture_output=True, text=True, timeout=60)

        first = [line for line in lines if '--out "$work/' in line]
        self.assertEqual(len(first), 2, lines)
        digests = {}
        for line, want in zip(first, (1, 0)):
            p = shell(line)
            self.assertEqual(p.returncode, want, line + p.stdout + p.stderr)
            digests[want] = json.loads(p.stdout)['receipt_sha256']
        p = shell(next(line for line in lines if 'check --dir "$work/faulty"' in line).replace('HEX_SHA256_OF_RECEIPT', digests[1]))
        self.assertEqual(p.returncode, 1, p.stdout + p.stderr)
        compare = next(line for line in lines if line.startswith('python3 -c '))
        shutil.copytree(work / 'faulty', work / 'copy')
        for other, want, text in (('copy', 0, 'same outcome'), ('fixed', 1, 'differs in: ')):
            with self.subTest(other):
                p = shell(compare.replace('A_DIRECTORY', '"$work/faulty"').replace('B_DIRECTORY', '"$work/%s"' % other))
                self.assertEqual(p.returncode, want, p.stdout + p.stderr)
                self.assertIn(text, p.stdout)

    def test_the_existing_lab_incident_and_grading_tests_still_pass_unchanged(self):
        p = subprocess.run([sys.executable, '-B', '-m', 'unittest', 'test_lab_grading.LostResponse', 'test_lab_incidents.Repairs',
                            'test_lab_incidents.Box.test_a_master_run_round_trip'], cwd=WEB, capture_output=True, text=True,
                           timeout=300, env=dict(os.environ, PROCURATOR_NO_KEYS='1'))
        self.assertEqual(p.returncode, 0, p.stderr[-3000:])
        self.assertNotIn('skipped', p.stderr)


class SecondPass(Base):
    """Rigor pass 2: what the grader's reading of the store loses, what the trace header claims, what a restart keeps."""

    def reseal(self, out, **changes):
        """Relist the raw files and rewrite the receipt; returns the new digest, so check reaches its regrade."""
        receipt = dict(json.loads((out / 'receipt.json').read_bytes()), **changes)
        for name in demo.EVIDENCE:
            data = (out / name).read_bytes()
            receipt['files'][name] = {'bytes': len(data), 'sha256': hashlib.sha256(data).hexdigest()}
        data = demo.encode(receipt)
        (out / 'receipt.json').write_bytes(data)
        return hashlib.sha256(data).hexdigest()

    def assert_not_pass(self, out, case, seed=17):
        try:
            got = demo.judge(out, case, seed)
        except demo.Blocked:
            return
        self.assertNotEqual(got['status'], 'PASS', got)

    def test_a_fractional_stored_quantity_is_not_read_as_the_whole_unit_the_page_showed(self):
        out, _ = self.made('fixed')
        for qty in ('1.5', '1.999'):                              # the trace's page says 1; the store says more
            with self.subTest(qty):
                self.sql(out, 'UPDATE cart_items SET qty = ' + qty)
                self.assert_not_pass(out, 'retry')

    def test_an_app_that_persists_a_unit_and_a_half_and_shows_one_does_not_pass(self):
        source = variant("(body['sku'], body['qty'],", "(body['sku'], body['qty'] * 1.5,").decode()
        self.assertEqual(source.count('SELECT sku, MAX(qty)'), 1)
        source = source.replace('SELECT sku, MAX(qty)', 'SELECT sku, CAST(MAX(qty) AS INTEGER)').encode()
        args, _ = self.run_args('fixed')
        with mock.patch.object(demo, 'shipped', return_value=source):
            code, summary = self.main(*args)
        self.assertNotEqual((code, summary['status']), (0, 'PASS'), summary)

    def test_a_store_taken_from_another_execution_gives_no_verdict(self):
        out, _ = self.made('fixed')
        other, _ = self.made('fixed')                             # same inputs, other run id and request ids
        shutil.copyfile(other / 'store.sqlite3', out / 'store.sqlite3')
        self.assert_no_verdict(out, 'retry')

    def test_a_trace_header_that_contradicts_the_case_or_seed_gives_no_verdict(self):
        out, _ = self.made('fixed')
        good = self.events(out)
        self.assertEqual(good[0]['kind'], 'case')
        for label, change in (('another scenario', {'scenario': 'cart.restart.v1'}), ('another version', {'version': '9.9.9'}),
                              ('variant flag', {'variant': True})):
            with self.subTest(label):
                self.write_events(out, [dict(good[0], **change)] + good[1:])
                self.assert_no_verdict(out, 'retry')

    def test_check_refuses_a_negative_seed_that_run_would_refuse(self):
        args, refused = self.run_args(seed=-17)
        code, summary = self.cli(*args)
        self.assertEqual((code, summary['status']), (2, 'BLOCKED'), summary)
        self.assertFalse(refused.exists())
        out, _ = self.made('fixed')                               # measured with seed 17, as its trace says
        digest = self.reseal(out, seed=-17)                       # only the receipt claims -17: mismatched evidence
        code, summary = self.cli('check', '--dir', out, '--digest', digest)
        self.assertEqual((code, summary['status']), (2, 'BLOCKED'), summary)

    def test_a_new_run_cannot_be_written_inside_a_previous_result(self):
        out, summary = self.made('fixed')
        args, _ = self.run_args(out=out / 'again')
        code, got = self.cli(*args)
        with self.subTest('the second run is refused'):
            self.assertEqual((code, got['status']), (2, 'BLOCKED'), got)
        with self.subTest('the previous result still rechecks'):
            code, got = self.cli('check', '--dir', out, '--digest', summary['receipt_sha256'])
            self.assertEqual((code, got['status']), (0, 'PASS'), got)

    def test_a_repair_that_remembers_requests_only_in_memory_does_not_pass_the_restart(self):
        # Memory of the app's own module, which a restart loads afresh. The store handle is not the app's memory: the app
        # contract gives it store.execute only, and the simulated restart keeps that object.
        source = variant('class Cart:', 'SEEN = set()\n\n\nclass Cart:').decode()
        source = source.replace('request_id TEXT UNIQUE', 'request_id TEXT').replace(
            "            self.store.execute('INSERT OR IGNORE",
            "            if body['request_id'] in SEEN:\n                return 201, {'ok': True}\n"
            "            SEEN.add(body['request_id'])\n            self.store.execute('INSERT OR IGNORE").encode()
        for case, want, rows in (('retry', 0, 1), ('restart', 1, 2)):
            with self.subTest(case):
                args, _ = self.run_args('fixed', case)
                with mock.patch.object(demo, 'shipped', return_value=source):
                    code, summary = self.main(*args)
                self.assertEqual((code, summary.get('rows')), (want, rows), summary)

    def test_the_rollback_steps_name_every_test_that_needs_the_tool(self):
        rollback = DOC.read_text().split('## Rollback', 1)[1]
        # The walkthrough names what the tool ships; this file of review probes is not part of that.
        needing = sorted(p.name for p in (X / 'tests').glob('test_*.py')
                         if p.name != Path(__file__).name and 'xlab_demo.py' in p.read_text())
        self.assertIn('test_xlab_demo.py', needing)
        self.assertEqual([name for name in needing if 'tests/' + name not in rollback], [],
                         'left behind after the documented rollback, these fail to import the removed tool')


if __name__ == '__main__':
    unittest.main()
