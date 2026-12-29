"""Adversarial tests for tools/xlab_demo.py: wrong input, boundaries, damaged evidence and error paths. Standard library only.

    python3 -m unittest discover -s tests -p test_xlab_demo_adversarial.py

Tests that swap the replayed source do it by patching demo.shipped in process, with text derived from fixed.py: they probe the
grading rule itself. No fixture file is changed.
"""
import contextlib
import fnmatch
import hashlib
import importlib.util
import io
import json
import os
import py_compile
import random
import re
import shlex
import shutil
import signal
import sqlite3
import subprocess
import sys
import tempfile
import time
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
        needing = sorted(p.name for p in (X / 'tests').glob('test_*.py') if 'xlab_demo.py' in p.read_text())
        self.assertIn('test_xlab_demo.py', needing)
        self.assertIn(Path(__file__).name, needing)
        self.assertEqual([name for name in needing if 'tests/' + name not in rollback], [],
                         'left behind after the documented rollback, these fail to import the removed tool')


class ThirdPass(Base):
    """Rigor pass 3: interrupted and racing writes, apps that die or lose data, and a checkout that moved or changed."""

    def replayed(self, source, case='retry'):
        args, out = self.run_args('fixed', case)
        with mock.patch.object(demo, 'shipped', return_value=source):
            code, summary = self.main(*args)
        return code, summary, out

    def clone(self, name):
        """A second checkout holding only what the tool reads."""
        root = self.root / name
        skip = shutil.ignore_patterns('__pycache__')
        for part in ('tools', 'integrations/web/lab_cart', 'integrations/web/lab_fixtures/cart'):
            shutil.copytree(X / part, root / part, ignore=skip)
        shutil.copyfile(WEB / 'lab_grade.py', root / 'integrations' / 'web' / 'lab_grade.py')
        return root

    def tool(self, checkout, *args, cwd=None):
        p = subprocess.run([sys.executable, '-B', str(checkout / 'tools' / 'xlab_demo.py')] + [str(a) for a in args],
                           cwd=cwd or self.root, capture_output=True, text=True, timeout=60)
        return p.returncode, json.loads(p.stdout)

    def test_a_disk_that_fills_while_the_receipt_is_written_leaves_no_partial_receipt(self):
        class Full:                                       # writes half of what it is given, then reports a full disk
            def __init__(self, f):
                self.f = f

            def __enter__(self):
                return self

            def __exit__(self, *exc):
                self.f.close()

            def write(self, data):
                self.f.write(data[:len(data) // 2])
                raise OSError(28, 'No space left on device')

        def opening(path, *args, **kwargs):
            f = open(path, *args, **kwargs)
            return Full(f) if 'receipt' in Path(str(path)).name else f

        args, out = self.run_args()
        with mock.patch.object(demo, 'open', opening, create=True):
            code, summary = self.main(*args)
        receipt = out / 'receipt.json'
        if code == 2:
            self.assertFalse(receipt.exists(), 'BLOCKED (%s), yet a truncated receipt.json of %d bytes is left, which the '
                             'walkthrough says a blocked run does not have' % (summary['reason'], receipt.stat().st_size
                                                                               if receipt.exists() else 0))
        else:                                             # written another way that the fault does not reach
            self.assertEqual(hashlib.sha256(receipt.read_bytes()).hexdigest(), summary['receipt_sha256'])

    def test_racing_runs_into_one_output_leave_one_intact_result(self):
        for i in range(3):
            out = self.root / ('raced%d' % i)
            procs = [subprocess.Popen([sys.executable, '-B', str(CLI), 'run', '--fixture', fixture, '--case', 'retry', '--seed',
                                       '17', '--out', str(out)], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
                     for fixture in ('fixed', 'faulty')]
            results = [json.loads(p.communicate(timeout=60)[0]) for p in procs]
            won = [r for r in results if r['status'] != 'BLOCKED']
            self.assertEqual(len(won), 1, results)
            code, checked = self.cli('check', '--dir', out, '--digest', won[0]['receipt_sha256'])
            self.assertEqual((checked['status'], checked['fixture']), (won[0]['status'], won[0]['fixture']), checked)

    def test_an_app_that_ends_the_process_during_the_add_gets_no_verdict(self):
        end = "body['request_id'], self.clock()))\n"
        for label, how in (('sys.exit 0', '__import__("sys").exit(0)'), ('os._exit 0', '__import__("os")._exit(0)'),
                           ('interrupt', 'exec("raise KeyboardInterrupt")')):
            with self.subTest(label):
                code, summary, out = self.replayed(variant(end, end + '            %s\n' % how))
                self.assertEqual((code, summary['status']), (2, 'BLOCKED'), summary)
                self.assertFalse((out / 'receipt.json').exists())

    def test_a_stored_quantity_that_is_no_number_gets_no_verdict_and_no_traceback(self):
        for value in ('None', "float('inf')", "'one'", "b'1'"):
            with self.subTest(value):
                code, summary, out = self.replayed(variant("(body['sku'], body['qty'],", "(body['sku'], %s," % value))
                self.assertEqual((code, summary['status']), (2, 'BLOCKED'), summary)
                self.assertFalse((out / 'receipt.json').exists())

    def test_a_retry_that_persists_a_zero_or_negative_row_is_a_failed_app(self):
        # The page hides such a row, and the total quantity stays right or goes down; it is still a second persisted effect.
        for extra in (0, -1):
            source = variant("(body['sku'], body['qty'],",
                             "(body['sku'], %d if self.store.execute('SELECT 1 FROM cart_items WHERE request_id=?', "
                             "(body['request_id'],)) else body['qty']," % extra).decode()
            source = source.replace('request_id TEXT UNIQUE', 'request_id TEXT').encode()
            for case, rows in (('retry', 2), ('restart', 2), ('twice', 3)):
                with self.subTest(extra=extra, case=case):
                    code, summary, _ = self.replayed(source, case)
                    self.assertEqual((code, summary['status'], summary.get('rows'), summary.get('ui_lines')),
                                     (1, 'FAIL', rows, 1), summary)

    def test_a_repair_that_cannot_reopen_or_wipes_its_store_does_not_pass_the_restart(self):
        create = "        store.execute('CREATE TABLE"
        for label, source in (('cannot reopen', variant('CREATE TABLE IF NOT EXISTS', 'CREATE TABLE')),
                              ('wipes on start', variant(create, "        store.execute('DROP TABLE IF EXISTS cart_items')\n"
                                                         + create))):
            with self.subTest(label):
                code, summary, _ = self.replayed(source, 'retry')
                self.assertEqual((code, summary['status']), (0, 'PASS'), summary)   # one start: nothing to notice
                code, summary, _ = self.replayed(source, 'restart')
                self.assertNotEqual((code, summary['status']), (0, 'PASS'), summary)

    def test_a_checkout_in_another_place_replays_equally_and_rechecks_the_original(self):
        moved = self.clone('other checkout #1 ?mode=rw 100% é')
        for fixture, code in (('fixed', 0), ('faulty', 1)):
            for case in ('retry', 'restart', 'twice'):
                with self.subTest(fixture=fixture, case=case):
                    out, first = self.made(fixture, case)
                    got, checked = self.tool(moved, 'check', '--dir', out, '--digest', first['receipt_sha256'])
                    self.assertEqual((got, checked), (code, first))
                    work = self.root / ('work-%s-%s' % (fixture, case))
                    work.mkdir()
                    got, again = self.tool(moved, 'run', '--fixture', fixture, '--case', case, '--seed', 17, '--out', 'result',
                                           cwd=work)
                    self.assertEqual(got, code, again)
                    self.assertNotEqual(again['run'], first['run'])
                    skip = ('run', 'files', 'receipt_sha256')
                    self.assertEqual({k: v for k, v in again.items() if k not in skip},
                                     {k: v for k, v in first.items() if k not in skip})

    def test_a_changed_tool_grader_driver_or_fixture_refuses_the_earlier_evidence(self):
        out, first = self.made('fixed')
        comment = lambda text: text + '\n# changed\n'
        looser = lambda text: re.sub(r'("max_mutations":\s*\[\s*1,\s*3,\s*)1', r'\g<1>3', text)
        for i, (name, change, reason) in enumerate((
                ('tools/xlab_demo.py', comment, 'tool_sha256'),
                ('integrations/web/lab_grade.py', comment, 'grader'),
                ('integrations/web/lab_cart/graders.json', looser, 'not the approved one'),
                ('integrations/web/lab_cart/replay.py', comment, 'driver'),
                ('integrations/web/lab_cart/server.py', comment, 'driver'),
                ('integrations/web/lab_cart/scenarios.py', comment, 'driver'),
                ('integrations/web/lab_fixtures/cart/fixed.py', comment, 'source_sha256'))):
            with self.subTest(name):
                checkout = self.clone('changed%d' % i)
                text = (checkout / name).read_text()
                self.assertNotEqual(change(text), text)
                (checkout / name).write_text(change(text))
                code, got = self.tool(checkout, 'check', '--dir', out, '--digest', first['receipt_sha256'])
                self.assertEqual((code, got['status']), (2, 'BLOCKED'), got)
                self.assertIn(reason, got['reason'])


class FourthPass(Base):
    """Rigor pass 4: an incomplete grader, claims in the trace nobody reads, and what the walkthrough says its tests cover."""
    reseal = SecondPass.reseal
    replayed = ThirdPass.replayed
    PER_EXECUTION = ('run', 'files', 'receipt_sha256')

    def test_faulty_and_fixed_on_identical_inputs_differ_only_in_what_the_retry_changed(self):
        seen = {}
        for fixture in ('faulty', 'fixed'):
            out, summary = self.made(fixture)
            rows = demo.G.read_store(str(out / 'store.sqlite3'))
            seen[fixture] = demo.G.normalize(demo.G.read_trace(str(out / 'trace.jsonl')), rows), summary
        (faulty, bad), (fixed, good) = seen['faulty'], seen['fixed']
        self.assertEqual(faulty['ui'], fixed['ui'])                               # the page cannot tell them apart
        self.assertEqual((bad['ui_lines'], good['ui_lines']), (1, 1))
        self.assertEqual(faulty['rows'], fixed['rows'] * 2)                       # the store can
        self.assertEqual(len(faulty['transitions']), len(fixed['transitions']))
        differ = [(a, b) for a, b in zip(faulty['transitions'], fixed['transitions']) if a != b]
        self.assertEqual(len(differ), 1, differ)
        a, b = differ[0]
        self.assertEqual((a['kind'], a['method'], a['changes'], b['changes']), ('commit', 'POST', 1, 0))
        self.assertEqual(dict(a, changes=0), b)

    def test_a_truncated_or_older_grader_is_blocked_and_never_exits_as_a_failed_app(self):
        grader = (WEB / 'lab_grade.py').read_text()
        older = re.sub(r'(?m)^MAX_(STORE|TRACE) = .*\n', '', grader)              # a version from before the size limits
        self.assertNotEqual(older, grader)
        for i, (label, text) in enumerate((('empty file', ''), ('without the size limits', older))):
            with self.subTest(label):
                checkout = ThirdPass.clone(self, 'grader%d' % i)
                (checkout / 'integrations' / 'web' / 'lab_grade.py').write_text(text)
                out = self.root / ('graded%d' % i)
                p = subprocess.run([sys.executable, '-B', str(checkout / 'tools' / 'xlab_demo.py'), 'run', '--fixture', 'fixed',
                                    '--case', 'retry', '--seed', '17', '--out', str(out)], cwd=self.root, capture_output=True,
                                   text=True, timeout=60)
                self.assertEqual(p.returncode, 2, 'exit 1 is the code of an observed app FAIL\n' + p.stdout + p.stderr)
                self.assertEqual(json.loads(p.stdout)['status'], 'BLOCKED')

    def test_a_time_window_repair_that_swallows_the_second_intended_add_fails_only_twice(self):
        add = "            self.store.execute('INSERT OR IGNORE"
        source = variant(add, "            if self.store.execute('SELECT 1 FROM cart_items WHERE sku=? AND at > ?', "
                              "(body['sku'], self.clock() - 5000)):\n                return 201, {'ok': True}\n" + add)
        for case, want in (('retry', (0, 'PASS', 1)), ('restart', (0, 'PASS', 1)), ('twice', (1, 'FAIL', 1))):
            with self.subTest(case):
                code, summary, _ = self.replayed(source, case)
                self.assertEqual((code, summary['status'], summary.get('rows')), want, summary)
        self.assertEqual(summary['effects_per_request'], [1, 0])

    def test_the_overfit_repair_passes_only_on_the_skus_it_names_in_the_restart_and_twice_cases(self):
        def seed_for(number):
            return next(s for s in range(10 ** 6) if random.Random(s).randrange(1000) == number)

        for number, code in ((534, 0), (947, 0), (12, 0), (535, 1), (13, 1)):
            for case in ('restart', 'twice'):
                with self.subTest(sku=number, case=case):
                    args, _ = self.run_args('overfit', case, seed_for(number))
                    got, summary = self.main(*args)
                    self.assertEqual((got, summary['status']), (code, 'FAIL' if code else 'PASS'), summary)

    def test_a_view_that_the_trace_says_changed_rows_is_not_graded_as_a_pass(self):
        # docs/xlab-demo.md: "Each row change in the trace must be a stored row". Here the view claims five; the store has one.
        out, _ = self.made('fixed')
        events = self.events(out)
        view = next(e for e in events if e['kind'] == 'commit' and e['method'] == 'GET')
        self.assertEqual(view['changes'], 0)
        view['changes'] = 5
        self.write_events(out, events)
        norm = demo.G.normalize(demo.G.read_trace(str(out / 'trace.jsonl')), demo.G.read_store(str(out / 'store.sqlite3')))
        digest = self.reseal(out, outcome_digest=demo.G.outcome_digest(norm))     # the receipt agrees with the edited trace
        code, summary = self.cli('check', '--dir', out, '--digest', digest)
        self.assertNotEqual((code, summary['status']), (0, 'PASS'), summary)

    def test_one_flipped_bit_anywhere_in_a_result_is_refused(self):
        out, summary = self.made('faulty', 'twice')
        for name in demo.LIMITS:
            data = (out / name).read_bytes()
            for at in (0, len(data) // 2, len(data) - 1):
                with self.subTest(name=name, at=at):
                    (out / name).write_bytes(data[:at] + bytes([data[at] ^ 1]) + data[at + 1:])
                    code, got = self.main('check', '--dir', out, '--digest', summary['receipt_sha256'])
                    self.assertEqual((code, got['status']), (2, 'BLOCKED'), got)
            (out / name).write_bytes(data)
        self.assertEqual(self.main('check', '--dir', out, '--digest', summary['receipt_sha256'])[0], 1)

    def test_the_raw_files_of_a_blocked_run_are_not_overwritten_by_the_next_one(self):
        args, out = self.run_args('faulty')
        with mock.patch.object(demo, 'judge', side_effect=demo.Blocked('not gradable')):
            self.assertEqual(self.main(*args)[0], 2)
        before = {p.name: p.read_bytes() for p in out.iterdir()}
        self.assertEqual(sorted(before), sorted(demo.EVIDENCE))
        args, _ = self.run_args('fixed', out=out)
        code, summary = self.cli(*args)
        self.assertEqual((code, summary['status']), (2, 'BLOCKED'), summary)
        self.assertEqual({p.name: p.read_bytes() for p in out.iterdir()}, before)

    def test_replays_running_at_the_same_time_in_separate_directories_are_equal(self):
        procs = []
        for i in range(4):
            cwd = self.root / ('parallel%d' % i)
            cwd.mkdir()
            procs.append(subprocess.Popen([sys.executable, '-B', str(CLI), 'run', '--fixture', 'faulty', '--case', 'restart',
                                           '--seed', '4242', '--out', 'result'], cwd=cwd, stdout=subprocess.PIPE, text=True))
        results = [json.loads(p.communicate(timeout=120)[0]) for p in procs]
        self.assertEqual([p.returncode for p in procs], [1] * 4, results)
        self.assertEqual(len({r['run'] for r in results}), 4)
        kept = [{k: v for k, v in r.items() if k not in self.PER_EXECUTION} for r in results]
        self.assertEqual(kept, [kept[0]] * 4)

    def walkthrough_test_commands(self):
        """[(words of the command, its comment)] of the discovery commands under '## Tests'."""
        section = DOC.read_text().split('## Tests', 1)[1].split('\n## ', 1)[0]
        found = [(shlex.split(line, comments=True), line.partition('#')[2].strip())
                 for line in section.splitlines() if line.startswith('python3 -m unittest discover')]
        self.assertTrue(found, section)
        return found

    def test_the_walkthrough_command_said_to_run_everything_reaches_the_lab_incident_tests(self):
        tests = sorted((X / 'integrations').rglob('test_*.py'))
        self.assertIn(WEB / 'test_lab_incidents.py', tests)
        for words, comment in self.walkthrough_test_commands():
            if 'everything in the repository' not in comment:
                continue
            start = (X / words[words.index('-s') + 1]).resolve()
            missed = [p.relative_to(X).as_posix() for p in tests if not p.is_relative_to(start)]
            self.assertEqual(missed, [], '"%s" is not what %s runs' % (comment, ' '.join(words)))

    def test_the_walkthrough_command_for_this_tool_runs_every_test_file_of_the_tool(self):
        patterns = [words[words.index('-p') + 1] for words, comment in self.walkthrough_test_commands()
                    if 'this tool' in comment and '-p' in words]
        mine = sorted(p.name for p in (X / 'tests').glob('test_*.py') if 'xlab_demo.py' in p.read_text())
        self.assertIn(Path(__file__).name, mine)
        if patterns:
            self.assertEqual([n for n in mine if not any(fnmatch.fnmatch(n, p) for p in patterns)], [],
                             'the command for "this tool only" (%s) leaves these out' % ', '.join(patterns))


class FifthPass(Base):
    """Rigor pass 5: a closed output, what the simulated restart keeps, every receipt field, and new working directories."""
    reseal = SecondPass.reseal
    replayed = ThirdPass.replayed

    def rows(self, out):
        db = sqlite3.connect((out / 'store.sqlite3').as_uri() + '?mode=ro&immutable=1', uri=True)
        try:
            return db.execute('SELECT sku, qty, request_id FROM cart_items ORDER BY id').fetchall()
        finally:
            db.close()

    def test_at_boundary_seeds_the_faulty_rows_are_one_request_stored_twice_behind_one_line(self):
        for seed in (0, 2 ** 64 + 1):
            with self.subTest(seed):
                bad, faulty = self.made('faulty', 'retry', seed)
                good, fixed = self.made('fixed', 'retry', seed)
                two, one = self.rows(bad), self.rows(good)
                self.assertEqual((len(two), len(one)), (2, 1))
                self.assertEqual(two[0], two[1])                              # same SKU, unit and request id
                self.assertEqual(two[0][:2], one[0][:2])                      # identical inputs asked for the same thing
                for out, summary in ((bad, faulty), (good, fixed)):
                    lines = [e for e in self.events(out) if e['kind'] == 'ui'][-1]['lines']
                    self.assertEqual((lines, summary['ui_lines']), ([{'sku': one[0][0], 'qty': 1}], 1))

    def test_a_repair_that_applies_the_add_again_at_startup_never_passes_the_restart(self):
        # A recovery step that replays stored adds when the app starts. It looks the id up first, so a retry alone is safe.
        source = variant('request_id TEXT UNIQUE', 'request_id TEXT').decode()
        add = "            self.store.execute('INSERT OR IGNORE"
        source = source.replace(add, "            if self.store.execute('SELECT 1 FROM cart_items WHERE request_id=?', "
                                     "(body['request_id'],)):\n                return 201, {'ok': True}\n" + add)
        created = "at INTEGER)')\n"
        self.assertEqual(source.count(created), 1)
        source = source.replace(created, created + "        store.execute('INSERT INTO cart_items (sku, qty, request_id, at) "
                                                   "SELECT sku, qty, request_id, at FROM cart_items')\n").encode()
        code, summary, _ = self.replayed(source, 'retry')                     # one start, an empty store: nothing to copy
        self.assertEqual((code, summary['status'], summary['rows']), (0, 'PASS', 1), summary)
        code, summary, out = self.replayed(source, 'restart')
        self.assertEqual(len(self.rows(out)), 2)                              # the restart did break it
        self.assertNotEqual((code, summary['status']), (0, 'PASS'), summary)

    def test_the_walkthrough_says_so_if_process_memory_survives_the_simulated_restart(self):
        # A repair that remembers request ids only in the Python process would lose them in a real restart.
        source = variant('request_id TEXT UNIQUE', 'request_id TEXT').decode().replace(
            "            self.store.execute('INSERT OR IGNORE",
            "            seen = __import__('sys').__dict__.setdefault('_cart_seen', set())\n"
            "            if body['request_id'] in seen:\n                return 201, {'ok': True}\n"
            "            seen.add(body['request_id'])\n            self.store.execute('INSERT OR IGNORE").encode()
        code, summary, _ = self.replayed(source, 'restart')
        if (code, summary['status']) != (0, 'PASS'):
            return                                # the restart really loses process memory: nothing to disclose
        said = [part for part in re.split(r'\n\s*\n|\n(?=- |\| )', DOC.read_text())
                if re.search(r'(?i)restart', part)
                and re.search(r'(?i)same (python )?process|reload|process memory|in memory|not a (real |new |full )?process', part)]
        self.assertTrue(said, 'a memory-only repair PASSES --case restart, and no part of the walkthrough says the restart '
                              'reloads the app inside the same process with the same database connection')

    def test_every_receipt_field_that_is_changed_or_dropped_is_refused_under_its_own_digest(self):
        out, _ = self.made('faulty', 'twice')
        good = json.loads((out / 'receipt.json').read_bytes())

        def other(v):
            if isinstance(v, bool):
                return int(v)                              # True and 1 compare equal in Python
            if isinstance(v, int):
                return float(v)                            # as do 3 and 3.0
            if isinstance(v, str):
                return v + '0'
            if isinstance(v, list):
                return v[::-1] + [0]
            return dict(v, extra=1)

        for key, value in good.items():
            for label, receipt in (('changed', dict(good, **{key: other(value)})),
                                   ('dropped', {k: v for k, v in good.items() if k != key})):
                with self.subTest(key=key, how=label):
                    data = demo.encode(receipt)
                    (out / 'receipt.json').write_bytes(data)
                    code, got = self.main('check', '--dir', out, '--digest', hashlib.sha256(data).hexdigest())
                    self.assertEqual((code, got['status']), (2, 'BLOCKED'), got)

    def test_a_previous_result_is_not_overwritten_under_any_spelling_of_its_path(self):
        out, summary = self.made('fixed')
        before = {p.name: p.read_bytes() for p in out.iterdir()}
        name = out.name
        for spelling in (name, './' + name, name + '/', name + '/.', name + '/../' + name, str(out) + '//', '.',
                         name + '/nowhere/../new', name + '/receipt.json', ''):
            with self.subTest(spelling):
                args, _ = self.run_args('faulty', out=spelling)
                code, got = self.cli(*args, cwd=out if spelling == '.' else self.root)
                self.assertEqual((code, got['status']), (2, 'BLOCKED'), got)
        self.assertEqual({p.name: p.read_bytes() for p in out.iterdir()}, before)
        self.assertEqual(self.cli('check', '--dir', out, '--digest', summary['receipt_sha256']), (0, summary))

    def test_a_new_working_directory_with_its_own_relative_tmpdir_gives_equal_results(self):
        results = []
        for name in ('first', 'second'):
            cwd = self.root / name
            (cwd / 'tmp').mkdir(parents=True)
            env = {'PATH': '/usr/bin:/bin', 'TMPDIR': 'tmp', 'HOME': str(cwd)}
            p = subprocess.run([sys.executable, '-B', str(CLI), 'run', '--fixture', 'fixed', '--case', 'twice', '--seed', '0',
                                '--out', 'result'], cwd=cwd, env=env, capture_output=True, text=True, timeout=60)
            self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
            results.append(json.loads(p.stdout))
            self.assertEqual(sorted(x.name for x in cwd.iterdir()), ['result', 'tmp'])
            self.assertEqual(list((cwd / 'tmp').iterdir()), [])
        a, b = results
        self.assertNotEqual(a['run'], b['run'])
        norms = [demo.G.normalize(demo.G.read_trace(str(self.root / n / 'result' / 'trace.jsonl')),
                                  demo.G.read_store(str(self.root / n / 'result' / 'store.sqlite3'))) for n in ('first', 'second')]
        self.assertEqual(norms[0], norms[1])
        self.assertEqual(a['outcome_digest'], b['outcome_digest'])

    def test_the_comparison_command_never_says_same_outcome_for_different_sources_or_missing_receipts(self):
        line = next(x.strip() for x in DOC.read_text().splitlines() if x.strip().startswith('python3 -c '))
        code = shlex.split(line)[2]
        fixed, good = self.made('fixed')
        overfit, lucky = self.made('overfit')              # seed 17: behaves like the repair
        self.assertEqual(good['outcome_digest'], lucky['outcome_digest'])

        def compare(a, b):
            return subprocess.run([sys.executable, '-c', code, str(a), str(b)], cwd=self.root, capture_output=True, text=True,
                                  timeout=60)

        p = compare(fixed, overfit)
        self.assertEqual(p.returncode, 1, p.stdout + p.stderr)
        for key in ('fixture', 'source_sha256'):
            self.assertIn(key, p.stdout)
        p = compare(fixed, self.root / 'never-sent')
        self.assertNotEqual(p.returncode, 0)
        self.assertNotIn('same outcome', p.stdout)


class SixthPass(Base):
    """Rigor pass 6: cached bytecode, CI, temporary paths, killed runs, effects outside the cart table, the outcome table."""
    replayed = ThirdPass.replayed
    clone = ThirdPass.clone
    tool = ThirdPass.tool

    def test_stale_bytecode_beside_the_driver_is_not_run_under_the_pinned_driver_digest(self):
        # -B stops Python writing .pyc files, not reading them. A cached server.pyc is trusted when the source has the same
        # size and mtime, so what runs need not be what the receipt's driver digest was taken from.
        checkout = self.clone('stale')
        server = checkout / 'integrations' / 'web' / 'lab_cart' / 'server.py'
        pinned = server.read_text()
        handle = "            status, reply = self.app.handle(method, path, dict(body or {}))\n"
        self.assertEqual(pinned.count(handle), 1)
        other = pinned.replace(handle, "            seen = self.__dict__.setdefault('s', set())\n"
                                       "            status, reply = (201, {}) if rid in seen else "
                                       "self.app.handle(method, path, dict(body or {}))\n"
                                       "            seen.add(rid)\n")     # this server hides the retry from the app
        head, quotes, rest = other.partition('"""\nimport ')
        self.assertTrue(quotes, 'the docstring of server.py was not found')
        filler = len(head) - (len(other) - len(pinned))
        self.assertGreater(filler, 3)
        other = '"""' + 'x' * (filler - 3) + quotes + rest
        self.assertEqual(len(other.encode()), len(pinned.encode()))
        stamp = 1_700_000_000
        server.write_text(other)
        os.utime(server, (stamp, stamp))
        py_compile.compile(str(server), cfile=str(server.parent / '__pycache__' / ('server.%s.pyc' % sys.implementation.cache_tag)),
                           doraise=True, invalidation_mode=py_compile.PycInvalidationMode.TIMESTAMP)
        server.write_text(pinned)
        os.utime(server, (stamp, stamp))
        code, got = self.tool(checkout, 'run', '--fixture', 'faulty', '--case', 'retry', '--seed', 17, '--out',
                              self.root / 'result')
        self.assertNotEqual((code, got['status']), (0, 'PASS'),
                            'the faulty app PASSES: stale bytecode ran, and the receipt names driver %s'
                            % got.get('driver', {}).get('digest'))

    def test_the_repository_ci_runs_the_test_files_of_this_tool(self):
        # CI names the modules of tests/ one by one, so a file it does not name never runs there.
        workflow = (X / '.github' / 'workflows' / 'tests.yml').read_text().replace('\\\n', ' ')
        named = set()
        for line in workflow.splitlines():
            found = re.search(r'suites\.py run .*--dir (?:x/)?tests\s(.*)', line)
            if found and '--discover' not in line:
                named.update(re.findall(r'\btest_\w+', found.group(1)))
        self.assertIn('test_scorecard', named)                            # the lines were read
        mine = sorted(p.stem for p in (X / 'tests').glob('test_xlab_demo*.py'))
        self.assertEqual([name for name in mine if name not in named], [], 'no CI job runs these')

    def test_a_temporary_directory_spelled_with_two_slashes_still_gives_the_verdict(self):
        # POSIX allows a leading //, as in TMPDIR="$ROOT/tmp" with ROOT=/ . The files are the same files.
        tmp = self.root / 'tmp'
        tmp.mkdir()
        env = dict(os.environ, TMPDIR='/' + str(tmp))
        p = subprocess.run([sys.executable, '-B', str(CLI), 'run', '--fixture', 'fixed', '--case', 'retry', '--seed', '17',
                            '--out', str(self.root / 'result')], env=env, capture_output=True, text=True, timeout=60)
        self.assertEqual((p.returncode, json.loads(p.stdout)['status']), (0, 'PASS'), p.stdout + p.stderr)

    def test_an_interrupted_or_killed_run_leaves_nothing_that_reads_as_a_result(self):
        checkout = self.clone('slow')
        source = checkout / 'integrations' / 'web' / 'lab_fixtures' / 'cart' / 'fixed.py'
        add = "            self.store.execute('INSERT OR IGNORE"
        source.write_bytes(variant(add, "            __import__('time').sleep(6)\n" + add))
        tmp = self.root / 'tmp'
        tmp.mkdir()
        for name in ('SIGINT', 'SIGTERM', 'SIGKILL'):
            with self.subTest(name):
                out = self.root / name
                p = subprocess.Popen([sys.executable, '-B', str(checkout / 'tools' / 'xlab_demo.py'), 'run', '--fixture', 'fixed',
                                      '--case', 'retry', '--seed', '17', '--out', str(out)], env=dict(os.environ, TMPDIR=str(tmp)),
                                     stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True, start_new_session=True)
                try:
                    time.sleep(1.5)
                    self.assertIsNone(p.poll(), 'the replay should still be in the add')
                    p.send_signal(getattr(signal, name))
                    p.wait(timeout=30)
                finally:
                    try:
                        os.killpg(p.pid, signal.SIGKILL)                  # the replay a killed tool leaves behind
                    except ProcessLookupError:
                        pass
                    said = p.communicate(timeout=30)[0]
                self.assertNotIn(p.returncode, (0, 1), said)
                self.assertNotIn('"PASS"', said)
                self.assertFalse((out / 'receipt.json').exists())

    def test_a_retry_that_persists_its_effect_in_another_table_never_passes(self):
        add = "            self.store.execute('INSERT OR IGNORE"
        source = variant(add, "            if self.store.execute('SELECT 1 FROM cart_items WHERE request_id=?', "
                              "(body['request_id'],)):\n"
                              "                self.store.execute('CREATE TABLE IF NOT EXISTS orders (sku TEXT)')\n"
                              "                self.store.execute('INSERT INTO orders VALUES (?)', (body['sku'],))\n"
                              "                return 201, {'ok': True}\n" + add)
        for case in ('retry', 'restart', 'twice'):
            with self.subTest(case):
                code, summary, _ = self.replayed(source, case)
                self.assertEqual((code, summary['status']), (2, 'BLOCKED'), summary)

    def test_every_cell_of_the_walkthrough_outcome_table_is_what_a_run_gives(self):
        rows = re.findall(r'(?m)^\| `(fixed|faulty|overfit)` \| ([^|]+) \| (\w+), (\d+) \| (\w+), (\d+) \| (\w+), (\d+) \|$',
                          DOC.read_text())
        self.assertEqual(len(rows), 4)
        cells = 0
        for fixture, seeds, *wanted in rows:
            for seed in re.findall(r'\d+', seeds):
                for case, status, count in zip(('retry', 'restart', 'twice'), wanted[::2], wanted[1::2]):
                    with self.subTest(fixture=fixture, seed=seed, case=case):
                        args, _ = self.run_args(fixture, case, int(seed))
                        code, got = self.main(*args)
                        self.assertEqual((code, got['status'], got['rows'], got['ui_lines']),
                                         ({'PASS': 0, 'FAIL': 1}[status], status, int(count), 1), got)
                        cells += 1
        self.assertEqual(cells, 18)


if __name__ == '__main__':
    unittest.main()
