"""X-LAB packet 07: independent replay and server-state grading on the invented cart service.

A fake VM provider stands in for the disposable lab: it unpacks the read-only source archive into a scratch directory and runs
the lab's own replay there in a separate, isolated Python process (`-I`, empty environment). Nothing is provisioned or paid for.
"""
import copy
import hashlib
import io
import json
import os
import stat
import subprocess
import sys
import tarfile
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import lab_archive as A
import lab_evidence as E
import lab_grade as G
import lab_plan as L
import lab_service as S

CART = HERE / 'lab_fixtures' / 'cart'
REPLAY = HERE / 'lab_cart' / 'replay.py'
CAT = json.loads((HERE / 'lab_cart' / 'catalog.json').read_text())
LABMD = (HERE / 'lab_cart' / 'LAB.md').read_text()


class GuestPool(S.FakePool):
    """A fake VM: the replay runs in its own isolated process over an unpacked, read-only copy of the archive."""

    def __init__(self, root, **kw):
        super().__init__(**kw)
        self.root, self.tamper = root, None

    def run(self, lab_id, job):
        self.calls.append(('run', lab_id))
        lab = self._lab(lab_id)
        self.jobs.append(json.loads(json.dumps(job)))
        lab['marker'] = True
        if 'smoke' in job:
            return {'exit': 0, 'timed_out': False, 'seconds': 0.0}
        d = os.path.join(self.root, lab_id)
        src, out = os.path.join(d, 'src'), os.path.join(d, 'out')
        os.makedirs(src)
        import base64
        with tarfile.open(fileobj=io.BytesIO(base64.b64decode(job['source']['data_b64']))) as t:
            t.extractall(src, filter='data')
        for root, dirs, files in os.walk(src):
            for n in files:
                os.chmod(os.path.join(root, n), stat.S_IRUSR)
        with open(os.path.join(d, 'job.json'), 'w') as f:
            json.dump({k: v for k, v in job.items() if k != 'source'}, f)
        r = subprocess.run([sys.executable, '-I', str(REPLAY), os.path.join(d, 'job.json'), src, out], cwd=d, env={'PATH': '/usr/bin:/bin'},
                           capture_output=True, timeout=60)
        if self.tamper:
            self.tamper(out)
        return {'exit': r.returncode, 'timed_out': False, 'seconds': 0.1}

    def collect(self, lab_id):
        self.calls.append(('collect', lab_id))
        out = os.path.join(self.root, lab_id, 'out')
        arts = []
        for name, kind in (('store.sqlite3', 'state-diff'), ('trace.jsonl', 'trace'), ('run.log', 'run-log')):
            p = os.path.join(out, name)
            if os.path.isfile(p):
                arts.append({'kind': kind, 'name': name, 'data': Path(p).read_bytes()})
        return arts


def repo(td, commits):
    """A synthetic repository: one commit per (message, {path: fixture file or text}). Returns the commit shas."""
    env = dict(os.environ, GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM='1', GIT_AUTHOR_NAME='t', GIT_AUTHOR_EMAIL='t@example.com',
               GIT_COMMITTER_NAME='t', GIT_COMMITTER_EMAIL='t@example.com')
    git = lambda *a: subprocess.run(['git', '-C', td] + list(a), check=True, capture_output=True, env=env).stdout.decode().strip()
    git('init', '-q')
    shas = []
    for msg, files in commits:
        for path, content in files.items():
            p = Path(td, path)
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text((CART / content).read_text() if content.endswith('.py') and (CART / content).is_file() else content)
            git('add', path)
        git('commit', '-qm', msg)
        shas.append(git('rev-parse', 'HEAD'))
    return shas


class Clock:
    def __init__(self):
        self.t = 1800000000.0

    def __call__(self):
        self.t += 1
        return self.t


class Base(unittest.TestCase):
    def setUp(self):
        self.td = tempfile.TemporaryDirectory()
        self.root = self.td.name
        self.lab = L.load(LABMD, CAT)
        self.plan, self.digest = self.lab['resolved'], self.lab['digest']
        self.pool = GuestPool(os.path.join(self.root, 'vms'), network='none')
        self.svc = S.LabService(os.path.join(self.root, 'labs.sqlite3'), self.pool, now=Clock())
        self.assertEqual(self.svc.smoke(self.plan['template']['image'])['status'], 'passed')
        self.graders = G.load_graders()

    def tearDown(self):
        self.td.cleanup()

    def archives(self, base_file, cand_file, extra=None):
        d = os.path.join(self.root, 'repo-%d' % len(os.listdir(self.root)))
        os.makedirs(d)
        base, cand = repo(d, [('base', {'cart/app.py': base_file, 'README.md': 'cart\n'}), ('candidate', dict({'cart/app.py': cand_file}, **(extra or {})))])
        return base, cand, {'base': A.from_git(d, base), 'candidate': A.from_git(d, cand)}

    def run_case(self, case_id, archives, base, cand, attempt=1, **kw):
        return G.run_and_grade(self.svc, 'cart', self.plan, self.digest, case_id, base, cand, archives, attempt, self.graders, **kw)


class QueuedReplay(Base):
    """Packet L02A with the real cart, the real driver and the real grader."""

    def test_a_replay_gives_what_the_direct_run_gives_also_after_a_crash(self):
        base, cand, arch = self.archives('faulty.py', 'fixed.py')
        _, direct = self.run_case('lost-ack', arch, base, cand)
        rep = S.Replays(self.svc, G.replay_grader(self.svc, self.graders))
        out = []
        for n, crash in ((1, None), (2, 'collect-candidate'), (3, 'run-base')):
            rid = rep.enqueue('cart', 'run-1', self.plan, self.digest, 'lost-ack', base, cand, arch, repetition=n)['id']
            if crash:
                with self.assertRaises(S._Crash):
                    rep.work(rid, 'w1', _crash=crash)
                self.svc.now.t += 7200
            r = rep.work(rid, 'w2')
            self.assertEqual(r['state'], 'done', r)
            g, envs = r['result']['graded']['grades'], r['result']['graded']['envelopes']
            self.assertEqual({t: x['status'] for t, x in g.items()}, {'base': 'failed', 'candidate': 'passed'})
            self.assertEqual({t: x['outcome_digest'] for t, x in g.items()}, {t: x['outcome_digest'] for t, x in direct.items()}, 'the same normalized outcome')
            for e in envs.values():
                self.assertEqual(E.check(e, self.plan), [])
                self.assertEqual(G.proof_problems(e, self.plan, self.svc.artifacts), [])
            out += [e['id'] for e in envs.values()]
        self.assertEqual(len(set(out)), 6)
        self.assertEqual(self.pool.list(), [])


class LostResponse(Base):
    def test_one_persisted_item_after_retry_and_a_good_looking_page_with_two_rows_fails(self):
        base, cand, arch = self.archives('faulty.py', 'fixed.py')
        envs, grades = self.run_case('lost-ack', arch, base, cand)
        b, c = grades['base'], grades['candidate']
        self.assertEqual(b['normalized']['ui'], [{'sku': b['normalized']['rows'][0][0], 'qty': 1}], 'the faulty page shows one line')
        self.assertEqual(len(b['normalized']['rows']), 2, 'while the store holds two rows')
        self.assertEqual((b['status'], b['predicates']), ('failed', {'one_item': False, 'one_mutation': False}))
        self.assertIn({'predicate': 'one_item', 'expected': 1, 'observed': 2}, b['diffs'])
        self.assertEqual((c['status'], len(c['normalized']['rows'])), ('passed', 1))
        kinds = [t['kind'] for t in c['normalized']['transitions']]
        self.assertEqual(kinds[:6], ['boot', 'request', 'commit', 'lost', 'retry', 'request'])
        self.assertEqual((envs['base']['status'], envs['candidate']['status']), ('failed', 'passed'))
        for e in envs.values():
            self.assertEqual(E.check(e, self.plan), [], e['id'])
            self.assertEqual({a['kind'] for a in e['artifacts']}, {'state-diff', 'trace', 'run-log', 'cleanup-receipt'})

    def test_the_faulty_fixture_fails_and_the_fix_passes_on_identical_inputs(self):
        base, cand, arch = self.archives('faulty.py', 'fixed.py')
        envs = []
        for attempt in (1, 2):
            for cid in ('lost-ack', 'edit-remove', 'restart'):
                e, g = self.run_case(cid, arch, base, cand, attempt=attempt, clock_origin=5000)
                envs += list(e.values())
        jobs = [j for j in self.pool.jobs if 'smoke' not in j]
        for a, b in zip(jobs[0::2], jobs[1::2]):                 # each case's base and candidate jobs
            strip = lambda j: {k: v for k, v in j.items() if k not in ('source', 'run')}
            self.assertEqual(strip(a), strip(b))
            self.assertEqual(a['run']['clock_origin'], b['run']['clock_origin'])
            self.assertNotEqual(a['source']['sha256'], b['source']['sha256'])
        d = E.decide(self.plan, envs, {'plan': self.digest, 'base_sha': base, 'candidate_sha': cand, 'image': self.plan['template']['image']})
        self.assertEqual((d['verdict'], d['green']), ('VERIFIED', True), d['reasons'])
        self.assertEqual({c: v['baseline'] for c, v in d['cases'].items()}, {'lost-ack': 'failed', 'edit-remove': 'passed', 'restart': 'failed'})

    def test_pre_existing_failures_are_labeled_separately(self):
        base, cand, arch = self.archives('faulty_orphans.py', 'orphans.py')
        envs = []
        for attempt in (1, 2):
            for cid in ('lost-ack', 'edit-remove', 'restart'):
                envs += list(self.run_case(cid, arch, base, cand, attempt=attempt)[0].values())
        d = E.decide(self.plan, envs, {'plan': self.digest, 'base_sha': base, 'candidate_sha': cand, 'image': self.plan['template']['image']})
        self.assertEqual(d['verdict'], 'BASELINE_FAILURE')
        labeled = [r for r in d['reasons'] if r[0] == 'BASELINE_FAILURE']
        self.assertEqual(len(labeled), 1)
        self.assertIn('edit-remove', labeled[0][1])
        self.assertEqual((d['cases']['lost-ack']['status'], d['cases']['edit-remove']['status']), ('passed', 'failed'))


class Stability(Base):
    def test_run_id_and_clock_origin_leave_normalized_outcomes_stable(self):
        base, cand, arch = self.archives('faulty.py', 'fixed.py')
        seen = {}
        for i, (rid, origin) in enumerate((('run-A', 0), ('run-B', 1800000000123), ('another', 7))):
            _, g = self.run_case('lost-ack', arch, base, cand, attempt=i + 1, run_id=rid, clock_origin=origin)
            for t in ('base', 'candidate'):
                seen.setdefault(t, set()).add(g[t]['outcome_digest'])
        self.assertEqual({t: len(v) for t, v in seen.items()}, {'base': 1, 'candidate': 1})
        raw = set()
        for r in self.svc.allocations(('destroyed',)):
            for p in Path(self.svc.artifacts, r['id']).glob('*'):
                if p.read_bytes().startswith(b'{"kind": "case"'):
                    raw.add(p.read_bytes())
        self.assertGreater(len(raw), 2, 'the raw traces do differ (run ids, times)')

    def test_inconsistent_repetitions_are_flaky(self):
        base, cand, arch = self.archives('faulty.py', 'flaky.py')
        envs, statuses = [], []
        for i, origin in enumerate((1300, 0, 1300)):          # the flaky app drops the request id on odd seconds
            e, g = self.run_case('lost-ack', arch, base, cand, attempt=i + 1, clock_origin=origin)
            envs += list(e.values())
            statuses.append(g['candidate']['status'])
        self.assertEqual(statuses, ['passed', 'failed', 'passed'])
        d = E.decide(self.plan, envs, {'plan': self.digest, 'base_sha': base, 'candidate_sha': cand, 'image': self.plan['template']['image']})
        self.assertEqual(d['cases']['lost-ack']['status'], 'flaky')
        self.assertIn('FLAKY', [r[0] for r in d['reasons']])
        self.assertFalse(d['green'])


class Blocked(Base):
    def test_a_missing_grade_is_blocked(self):
        base, cand, arch = self.archives('faulty.py', 'fixed.py')
        cases = {'no store': lambda out: os.remove(os.path.join(out, 'store.sqlite3')),
                 'no trace': lambda out: os.remove(os.path.join(out, 'trace.jsonl')),
                 'garbage store': lambda out: Path(out, 'store.sqlite3').write_bytes(b'not a database'),
                 'garbage trace': lambda out: Path(out, 'trace.jsonl').write_text('{"no kind": 1}\n')}
        for i, (name, tamper) in enumerate(cases.items()):
            with self.subTest(name):
                self.pool.tamper = tamper
                envs, grades = self.run_case('lost-ack', arch, base, cand, attempt=10 + i)
                self.assertEqual(envs['candidate']['status'], 'blocked')
                self.assertEqual(grades['candidate']['status'], 'blocked')
                d = E.decide(self.plan, list(envs.values()), {'plan': self.digest, 'base_sha': base, 'candidate_sha': cand, 'image': self.plan['template']['image']})
                self.assertEqual(d['cases']['lost-ack']['status'], 'blocked')
                self.assertFalse(d['green'])
        self.pool.tamper = None
        _, _, bad = self.archives('faulty.py', 'fixed.py', extra={'.env': 'TOKEN=synthetic\n'})
        envs, grades = self.run_case('lost-ack', {'base': arch['base'], 'candidate': bad['candidate']}, base, cand, attempt=20)
        self.assertIsNone(grades['candidate'], 'a lab that did not run is not graded')
        self.assertEqual(envs['candidate']['status'], 'blocked')
        self.assertTrue(any('Refused to send' in r for r in envs['candidate']['reasons']))
        g = G.grade(self.plan['cases'][1], self.graders['persisted-once.v1'], {})
        self.assertEqual((g['status'], g['reasons']), ('blocked', ['no readable trace: no grade']))

    def test_the_implementation_worker_cannot_change_the_case(self):
        own_script = 'SCRIPTS = {"cart.retry.v1": {"version": "1.0.0", "steps": [{"op": "add", "sku": "$sku", "qty": 1}]}}\n'
        base, cand, arch = self.archives('faulty.py', 'faulty.py', extra={
            'scenarios.py': own_script, 'lab_cart/scenarios.py': own_script, 'server.py': 'raise SystemExit("not the lab")\n',
            'tests/test_cart.py': '# the worker\'s own test, which the lab never reads\n'})
        envs, grades = self.run_case('lost-ack', arch, base, cand)
        self.assertEqual(grades['candidate']['status'], 'failed', 'the lab ran its own script, with the lost response')
        self.assertEqual(grades['candidate']['script_digest'], CAT['scenarios']['cart.retry.v1']['digest'])

        def rewrite_head(out):
            p = Path(out, 'trace.jsonl')
            lines = p.read_text().split('\n')
            head = json.loads(lines[0])
            head['script_digest'] = 'sha256:' + '0' * 64
            p.write_text('\n'.join([json.dumps(head)] + lines[1:]))
        self.pool.tamper = rewrite_head
        envs, grades = self.run_case('lost-ack', arch, base, cand, attempt=2)
        self.assertEqual(grades['candidate']['status'], 'blocked')
        self.assertIn('different case definition', grades['candidate']['reasons'][0])

        def other_seed(out):
            p = Path(out, 'trace.jsonl')
            lines = p.read_text().split('\n')
            head = json.loads(lines[0])
            head['seed'] = head['seed'] + 1
            p.write_text('\n'.join([json.dumps(head)] + lines[1:]))
        self.pool.tamper = other_seed
        envs, grades = self.run_case('lost-ack', arch, base, cand, attempt=4)
        self.assertEqual(grades['candidate']['status'], 'blocked')
        self.assertIn('seed', grades['candidate']['reasons'][0])
        self.pool.tamper = None
        changed = copy.deepcopy(self.graders)
        changed['persisted-once.v1']['expect']['rows'] = 2           # a grader edited to accept the bug
        envs, grades = G.run_and_grade(self.svc, 'cart', self.plan, self.digest, 'lost-ack', base, cand, arch, 3, changed)
        self.assertEqual(grades['candidate']['status'], 'blocked')
        self.assertIn('not the approved one', grades['candidate']['reasons'][0])

    def test_the_catalog_is_what_the_lab_runs(self):
        r = subprocess.run([sys.executable, str(HERE / 'lab_cart' / 'make_catalog.py'), '--check'], capture_output=True)
        self.assertEqual(r.returncode, 0, 'catalog.json is out of date: run lab_cart/make_catalog.py')


class HeldOut(Base):
    def private(self, data=None):
        data = data or {'suite': 'cart-private-v1', 'variants': [
            {'id': 'v1', 'scenario': 'cart.retry.v1', 'seed': 4242, 'grader': 'persisted-once.v1', 'expect': {'rows': 1},
             'script': {'version': 'holdout', 'steps': [{'op': 'add', 'sku': 'H-$sku', 'qty': 3, 'lose_response': 2, 'restart_before_retry': True},
                                                        {'op': 'view'}]}}]}
        d = os.path.join(self.root, 'private')
        os.makedirs(d, exist_ok=True)
        Path(d, 'cart-private-v1.json').write_text(json.dumps(data))
        cat = copy.deepcopy(CAT)
        cat['holdout_suites']['cart-private-v1'] = {'digest': G.spec_digest(data), 'scenarios': ['cart.retry.v1']}
        src = json.loads(L.fenced(LABMD))
        src['holdout_suite'] = 'cart-private-v1'
        lab = L.load('```json\n%s\n```\n' % json.dumps(src), cat)
        return d, lab, data

    def test_a_held_out_variant_runs_without_the_builder_seeing_its_expectation(self):
        d, lab, data = self.private()
        base, cand, arch = self.archives('faulty.py', 'fixed.py')
        res = G.run_holdout(self.svc, 'cart', lab['resolved'], lab['digest'], d, base, cand, arch, 1, self.graders)
        self.assertEqual((res['v1']['base']['status'], res['v1']['candidate']['status']), ('failed', 'passed'))
        self.assertEqual(res['v1']['base']['failed'], ['one_item', 'one_mutation'])
        shown = json.dumps(res)
        for secret in ('expect', 'H-$sku', 'restart_before_retry', '"rows"'):
            self.assertNotIn(secret, shown)
        self.assertNotRegex(shown, r'(?<![0-9A-Za-z])4242(?![0-9A-Za-z])', 'the held-out seed, as a number of its own')
        for c in lab['resolved']['cases']:
            self.assertNotIn('cart-private', json.dumps(L.case_description(lab['resolved'], c['id'], CAT)))
        variant_jobs = [j for j in self.pool.jobs if j.get('variant')]
        self.assertEqual(len(variant_jobs), 2, 'base and candidate, each in its own lab')

    def test_a_missing_or_changed_suite_is_blocked(self):
        d, lab, data = self.private()
        base, cand, arch = self.archives('faulty.py', 'fixed.py')
        os.remove(os.path.join(d, 'cart-private-v1.json'))
        res = G.run_holdout(self.svc, 'cart', lab['resolved'], lab['digest'], d, base, cand, arch, 1, self.graders)
        self.assertEqual(res['(suite)']['status'], 'blocked')
        changed = copy.deepcopy(data)
        changed['variants'][0]['expect']['rows'] = 2
        Path(d, 'cart-private-v1.json').write_text(json.dumps(changed))
        res = G.run_holdout(self.svc, 'cart', lab['resolved'], lab['digest'], d, base, cand, arch, 2, self.graders)
        self.assertIn('not the approved version', res['(suite)']['reasons'][0])


class Proof(Base):
    """S01: the approved evidence contract, checked against the bytes the controller kept for each result."""
    def ran(self, **kw):
        base, cand, arch = self.archives('fixed.py', 'fixed.py', extra={'NOTES.md': 'candidate\n'})
        envs, grades = self.run_case('lost-ack', arch, base, cand, **kw)
        self.assertEqual(envs['candidate']['status'], 'passed', envs['candidate']['reasons'])
        return envs['candidate']

    def art(self, env, kind):
        a = next(a for a in env['artifacts'] if a['kind'] == kind)
        return a, G.artifact_path(a, self.svc.artifacts)

    def test_s01_the_contract_separates_required_optional_and_lifecycle(self):
        self.assertEqual(G.contract(self.plan), {'required': ['state-diff', 'trace'], 'optional': ['run-log'], 'lifecycle': ['cleanup-receipt']})
        thin = dict(self.plan, evidence=['cleanup-receipt', 'state-diff'])            # a plan that keeps no trace cannot be graded
        self.assertEqual(G.contract(thin)['required'], ['state-diff', 'trace'])

    def test_s01_a_healthy_result_has_its_proof(self):
        e = self.ran()
        self.assertEqual(G.proof_problems(e, self.plan, self.svc.artifacts), [])
        self.assertEqual({a['kind'] for a in e['artifacts']}, {'state-diff', 'trace', 'run-log', 'cleanup-receipt'})

    def test_s01_empty_deleted_or_changed_required_bytes_are_named(self):
        e = self.ran()
        tr, path = self.art(e, 'trace')
        self.assertTrue(path and os.path.isfile(path))
        keep = Path(path).read_bytes()
        empty = hashlib.sha256(b'').hexdigest()
        cases = {
            'required trace not listed': (dict(e, artifacts=[a for a in e['artifacts'] if a['kind'] != 'trace']), None, 'required trace is absent'),
            'empty trace': (dict(e, artifacts=[dict(a, sha256=empty, bytes=0, ref='lab-artifact://%s/%s' % (a['ref'].split('/')[2], empty))
                                               if a['kind'] == 'trace' else a for a in e['artifacts']]), None, 'empty'),
            'deleted bytes': (e, lambda: os.remove(path), 'not in the artifact store'),
            'changed bytes': (e, lambda: Path(path).write_bytes(keep.replace(b'"kind"', b'"kinD"', 1)), 'changed'),
            'ref outside the store': (dict(e, artifacts=[dict(a, ref='lab-artifact://../%s' % a['sha256']) if a['kind'] == 'trace' else a
                                                         for a in e['artifacts']]), None, 'reference'),
            'ref names other bytes': (dict(e, artifacts=[dict(a, ref=a['ref'][:-64] + 'f' * 64) if a['kind'] == 'trace' else a
                                                         for a in e['artifacts']]), None, 'reference'),
            'bytes kept outside the store': (e, lambda: (Path(outside).write_bytes(keep), os.remove(path), os.symlink(outside, path)), 'outside'),
        }
        outside = os.path.join(self.root, 'outside-the-store')
        for name, (env, damage, text) in cases.items():
            with self.subTest(name):
                if damage:
                    damage()
                bad = G.proof_problems(env, self.plan, self.svc.artifacts)
                self.assertTrue(bad and any(text in b for b in bad), bad)
                if os.path.islink(path):
                    os.remove(path)
                Path(path).write_bytes(keep)
                self.assertEqual(G.proof_problems(e, self.plan, self.svc.artifacts), [], 'the untouched record still holds')

    def test_s01_an_optional_absent_artifact_alone_does_not_block(self):
        e = self.ran()
        trimmed = dict(e, artifacts=[a for a in e['artifacts'] if a['kind'] != 'run-log'])
        self.assertEqual(G.proof_problems(trimmed, self.plan, self.svc.artifacts), [])
        log, path = self.art(e, 'run-log')
        os.remove(path)                                   # listed, then lost: the record no longer matches what was kept
        self.assertTrue(any('run-log' in b for b in G.proof_problems(e, self.plan, self.svc.artifacts)))

    def test_s01_an_empty_trace_blocks_at_grading(self):
        self.pool.tamper = lambda out: Path(out, 'trace.jsonl').write_bytes(b'')
        base, cand, arch = self.archives('fixed.py', 'fixed.py', extra={'NOTES.md': 'candidate\n'})
        envs, grades = self.run_case('lost-ack', arch, base, cand)
        self.assertEqual((envs['candidate']['status'], grades['candidate']['status']), ('blocked', 'blocked'))
        self.assertIn('no readable trace: no grade', envs['candidate']['reasons'])
        cur = {'plan': self.digest, 'base_sha': base, 'candidate_sha': cand, 'image': self.plan['template']['image']}
        d = E.decide(self.plan, list(envs.values()), cur, proof=lambda x: G.proof_problems(x, self.plan, self.svc.artifacts))
        self.assertEqual((d['cases']['lost-ack']['status'], d['green']), ('blocked', False))


class Reading(unittest.TestCase):
    def test_the_store_is_read_read_only_outside_the_app(self):
        import sqlite3
        with tempfile.TemporaryDirectory(prefix='a path with spaces #? ') as td:
            p = os.path.join(td, 's.sqlite3')
            db = sqlite3.connect(p)
            db.execute('CREATE TABLE cart_items (id INTEGER PRIMARY KEY, sku TEXT, qty INTEGER)')
            db.execute("INSERT INTO cart_items (sku, qty) VALUES ('W-1', 1)")
            db.commit()
            db.close()
            before = hashlib.sha256(Path(p).read_bytes()).hexdigest()
            self.assertEqual(G.read_store(p), [{'sku': 'W-1', 'qty': 1}])
            self.assertEqual(hashlib.sha256(Path(p).read_bytes()).hexdigest(), before)
            self.assertEqual(os.listdir(td), ['s.sqlite3'], 'no journal or lock file written')
            Path(p).write_bytes(b'garbage')
            self.assertIsNone(G.read_store(p))
        tree = (HERE / 'lab_grade.py').read_text()
        self.assertNotIn('import subprocess', tree)
        self.assertNotIn('lab_cart.server', tree, 'the grader never loads the lab server or the app')

    def test_registered_in_the_add_on(self):
        files = json.loads((HERE / 'addons' / 'x.json').read_text())['files']
        for f in ('lab_grade.py', 'test_lab_grading.py', 'lab_cart/scenarios.py', 'lab_cart/server.py', 'lab_cart/replay.py',
                  'lab_cart/make_catalog.py', 'lab_cart/graders.json', 'lab_cart/catalog.json', 'lab_cart/LAB.md') + \
                tuple('lab_fixtures/cart/' + p.name for p in sorted(CART.iterdir()) if p.is_file()):
            self.assertIn('integrations/web/' + f, files)


if __name__ == '__main__':
    unittest.main()
