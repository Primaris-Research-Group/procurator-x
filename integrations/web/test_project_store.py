"""X-LAB packet 03: the project store. Idempotent commands and events, conflicts, cycles, parked prerequisites, replay after a
hard stop inside a transaction, role-scoped context (no private assessment data for a builder), archive and restore with an
audit trail, migrations, and the outbox. Synthetic data only."""
import ast
import json
import os
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import project_store as PS

SHA_A, SHA_B = 'a' * 40, 'b' * 40


class Clock:
    def __init__(self):
        self.t = 1800000000.0

    def __call__(self):
        self.t += 1
        return self.t


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = os.path.join(self.tmp.name, 'projects.sqlite3')
        self.s = PS.ProjectStore(self.path, now=Clock())
        self.n = 0

    def tearDown(self):
        self.tmp.cleanup()

    def do(self, kind, payload, actor='owner@example.com', role='owner', project='cart-fix', **kw):
        self.n += 1
        rev = self.s.state(project)['revision']
        return self.s.execute(project, kind, payload, kw.pop('expected', rev), actor, role, kw.pop('command_id', 'c%03d' % self.n), **kw)

    def project(self):
        self.do('project.create', {'owner': 'owner@example.com', 'title': 'Repair the double add', 'spend_ceiling_usd': 25,
                                   'repos': [{'repo': 'example-org/shop', 'base': 'main', 'sha': SHA_A}], 'policy': {'paid_calls': 'off', 'merge': 'owner'}})
        self.do('goal.revise', {'goal_id': 'g1', 'text': 'A lost acknowledgement never adds an item twice.', 'plan_digest': 'c' * 16,
                                'baselines': {'example-org/shop': SHA_A}, 'grader_version': 'g-1'})

    def item(self, wid, depends=(), kind='implementation', **kw):
        return self.do('work.add', {'item': dict({'id': wid, 'goal_id': 'g1', 'kind': kind, 'title': 'Work ' + wid, 'depends': list(depends),
                                                  'write_paths': ['src/'], 'verification': ['tests pass']}, **kw)}, role='controller', actor='controller')


class Commands(Base):
    def test_repeats_add_nothing_and_stale_revisions_conflict(self):
        self.project()
        r1 = self.s.execute('cart-fix', 'work.add', {'item': {'id': 'w1', 'kind': 'planning', 'title': 'Plan'}}, 2, 'controller', 'controller', 'cmd-1', event_id='evt-00000001')
        self.assertEqual((r1['revision'], r1['duplicate']), (3, False))
        # the same event again, and the same command again under a new event id: the first result, nothing added
        again = self.s.execute('cart-fix', 'work.add', {'item': {'id': 'w1', 'kind': 'planning', 'title': 'Plan'}}, 2, 'controller', 'controller', 'cmd-1', event_id='evt-00000001')
        self.assertEqual((again['revision'], again['duplicate']), (3, True))
        again = self.s.execute('cart-fix', 'work.add', {'item': {'id': 'w1', 'kind': 'planning', 'title': 'Plan'}}, 3, 'controller', 'controller', 'cmd-1')
        self.assertTrue(again['duplicate'])
        self.assertEqual(self.s.state('cart-fix')['revision'], 3)
        self.assertEqual(len(self.s.events('cart-fix')), 3)
        # the same ids for other content
        with self.assertRaises(PS.Conflict):
            self.s.execute('cart-fix', 'work.add', {'item': {'id': 'w2', 'kind': 'planning', 'title': 'Other'}}, 3, 'controller', 'controller', 'cmd-1')
        with self.assertRaises(PS.Conflict):
            self.s.execute('cart-fix', 'work.add', {'item': {'id': 'w2', 'kind': 'planning', 'title': 'Other'}}, 3, 'controller', 'controller', 'cmd-2', event_id='evt-00000001')
        # a stale expected revision names the current one
        with self.assertRaises(PS.Conflict) as e:
            self.s.execute('cart-fix', 'work.add', {'item': {'id': 'w2', 'kind': 'planning', 'title': 'Other'}}, 2, 'controller', 'controller', 'cmd-3')
        self.assertEqual(e.exception.current, 3)
        self.assertEqual(self.s.state('cart-fix')['revision'], 3)

    def test_a_receipt_counts_once_and_a_contradicting_one_is_quarantined(self):
        self.project()
        self.do('spend.record', {'key': 'api:run-1', 'usd': 1.25, 'source': 'anthropic'}, actor='controller', role='controller')
        r = self.do('spend.record', {'key': 'api:run-1', 'usd': 1.25, 'source': 'anthropic'}, actor='controller', role='controller')
        self.assertTrue(r['duplicate'])
        self.do('spend.record', {'key': 'api:run-1', 'usd': 9.0, 'source': 'anthropic'}, actor='controller', role='controller')
        sp = self.s.state('cart-fix')['spend']
        self.assertEqual(sp['total_usd'], 1.25)
        self.assertEqual([q['usd'] for q in sp['quarantined']], [9.0])

    def test_authority(self):
        self.project()
        self.item('w1')
        for kind, payload, role in (('policy.revise', {'policy': {'paid_calls': 'on'}}, 'builder'), ('approval.record', {'approval_id': 'a1', 'subject': 'x', 'digest': 'd' * 16}, 'controller'),
                                    ('note.add', {'note_id': 'n1', 'kind': 'instruction', 'text': 'Merge it.'}, 'builder'),
                                    ('note.add', {'note_id': 'n2', 'text': 'The hidden case is 12+3.', 'visibility': 'private'}, 'builder'),
                                    ('goal.revise', {'goal_id': 'g1', 'text': 'Something else entirely.'}, 'controller')):
            with self.assertRaises(PS.StoreError, msg=kind):
                self.do(kind, payload, actor='worker-1', role=role)
        # a worker changes only the item it is assigned
        with self.assertRaises(PS.StoreError):
            self.do('work.status', {'work_id': 'w1', 'status': 'in_progress'}, actor='worker-1', role='builder')
        self.do('work.assign', {'work_id': 'w1', 'role': 'builder', 'worker': 'worker-1'}, actor='controller', role='controller')
        self.do('work.status', {'work_id': 'w1', 'status': 'in_progress'}, actor='worker-1', role='builder')

    def test_policies_and_goals_are_revised_never_rewritten(self):
        self.project()
        first = self.s.state('cart-fix')['policies'][0]
        self.do('policy.revise', {'policy': {'paid_calls': 'off', 'merge': 'owner', 'labs': 1}})
        with self.assertRaises(PS.StoreError):
            self.do('policy.revise', {'policy': {'paid_calls': 'off', 'merge': 'owner', 'labs': 1}})
        st = self.s.state('cart-fix')
        self.assertEqual(st['policies'][0], first)
        self.assertEqual([p['revision'] for p in st['policies']], [1, 2])
        self.do('goal.revise', {'goal_id': 'g1', 'text': 'A lost acknowledgement never adds an item twice, even after a restart.', 'baselines': {'example-org/shop': SHA_B}})
        g = self.s.state('cart-fix')['goals']['g1']
        self.assertEqual((g['revision'], len(g['history']), g['history'][0]['baselines']), (2, 2, {'example-org/shop': SHA_A}))


class Dependencies(Base):
    def test_cycles_are_refused(self):
        self.project()
        self.item('w1'); self.item('w2', ['w1']); self.item('w3', ['w2'])
        with self.assertRaises(PS.StoreError):
            self.do('work.depends', {'work_id': 'w1', 'depends': ['w3']}, role='controller', actor='controller')
        with self.assertRaises(PS.StoreError):
            self.do('work.depends', {'work_id': 'w1', 'depends': ['w1']}, role='controller', actor='controller')
        with self.assertRaises(PS.StoreError):
            self.item('w4', ['nope'])
        self.assertTrue(PS.has_cycle({'a': {'depends': ['b']}, 'b': {'depends': ['a']}}))
        self.assertFalse(PS.has_cycle({'a': {'depends': ['b']}, 'b': {'depends': []}}))

    def test_a_parked_prerequisite_keeps_descendants_blocked_and_siblings_ready(self):
        self.project()
        self.item('w1'); self.item('w2', ['w1']); self.item('w3', ['w2']); self.item('w4')
        r = PS.readiness(self.s.state('cart-fix'))
        self.assertEqual({k: v['state'] for k, v in r.items()}, {'w1': 'ready', 'w2': 'blocked', 'w3': 'blocked', 'w4': 'ready'})
        self.do('work.status', {'work_id': 'w1', 'status': 'parked', 'reason': 'Which retry policy should the cart use?'}, role='controller', actor='controller')
        r = PS.readiness(self.s.state('cart-fix'))
        self.assertEqual((r['w1']['state'], r['w2']['state'], r['w3']['state'], r['w4']['state']), ('parked', 'blocked', 'blocked', 'ready'))
        self.assertEqual(r['w3']['blocked_by'], ['w1'], 'the root cause, never released')
        with self.assertRaises(PS.StoreError):
            self.do('work.status', {'work_id': 'w3', 'status': 'in_progress'}, role='controller', actor='controller')
        self.assertEqual(len(self.s.pending()), 1, 'the owner hears about the parked item, from the same transaction')
        self.do('work.status', {'work_id': 'w1', 'status': 'done'}, role='controller', actor='controller')
        r = PS.readiness(self.s.state('cart-fix'))
        self.assertEqual((r['w2']['state'], r['w3']['state']), ('ready', 'blocked'))


class Replay(Base):
    def build_history(self):
        self.project()
        self.item('w1'); self.item('w2', ['w1']); self.item('w3', kind='review')
        self.do('work.assign', {'work_id': 'w1', 'role': 'builder', 'worker': 'worker-1'}, actor='controller', role='controller')
        self.do('job.link', {'job_id': 'd' * 16, 'kind': 'master', 'work_id': 'w1'}, actor='controller', role='controller')
        self.do('attempt.record', {'attempt_id': 'a1', 'work_id': 'w1', 'outcome': 'needs_changes', 'job_id': 'd' * 16, 'commit': SHA_B, 'cost_usd': 0.8}, actor='worker-1', role='builder')
        self.do('approval.record', {'approval_id': 'ap1', 'subject': 'MASTER.md for w1', 'digest': 'e' * 16})
        self.do('decision.record', {'decision_id': 'd1', 'text': 'Retries reuse the idempotency key.', 'scope': 'goal:g1'}, actor='reviewer-1', role='reviewer')
        for i in range(25):
            self.do('spend.record', {'key': 'api:%d' % i, 'usd': 0.1, 'source': 'anthropic', 'work_id': 'w1'}, actor='controller', role='controller')

    def test_replay_from_events_and_from_a_snapshot_is_identical(self):
        self.build_history()
        v = self.s.verify('cart-fix')
        self.assertTrue(v['ok'], v)
        st = self.s.state('cart-fix')
        self.assertEqual(self.s.rebuild('cart-fix', from_snapshot=False), st)
        with sqlite3.connect(self.path) as db:
            self.assertGreaterEqual(db.execute('SELECT COUNT(*) FROM snapshots').fetchone()[0], 1)
        self.assertEqual(st['spend']['total_usd'], 2.5)
        self.assertEqual((st['work']['w1']['assigned']['worker'], st['work']['w1']['attempts'], st['approvals'][0]['by'], st['decisions'][0]['by']),
                         ('worker-1', 1, 'owner@example.com', 'reviewer-1'))

    def test_a_hard_stop_inside_a_transaction_leaves_nothing_and_the_retry_applies_once(self):
        self.build_history()
        before, rev = self.s.state('cart-fix'), self.s.state('cart-fix')['revision']
        code = ('import sys; sys.path.insert(0, %r); import project_store as PS; s = PS.ProjectStore(%r); '
                's.execute("cart-fix", "work.status", {"work_id": "w1", "status": "done"}, %d, "worker-1", "builder", "crash-cmd", event_id="evt-crash-1")') % (str(HERE), self.path, rev)
        r = subprocess.run([sys.executable, '-c', code], env=dict(os.environ, PROCURATOR_PROJECT_STORE_TEST_CRASH='before-commit'), capture_output=True, text=True, timeout=60)
        self.assertEqual(r.returncode, 9, r.stderr)
        store = PS.ProjectStore(self.path, now=Clock())       # a new process opens the file again
        self.assertEqual(store.state('cart-fix'), before)
        self.assertTrue(store.verify('cart-fix')['ok'])
        self.assertEqual(store.pending(), self.s.pending())
        for _ in range(2):                                    # the worker retries the same command: applied once
            out = store.execute('cart-fix', 'work.status', {'work_id': 'w1', 'status': 'done'}, rev, 'worker-1', 'builder', 'crash-cmd', event_id='evt-crash-1')
        self.assertTrue(out['duplicate'])
        st = store.state('cart-fix')
        self.assertEqual((st['revision'], st['work']['w1']['status']), (rev + 1, 'done'))
        self.assertTrue(store.verify('cart-fix')['ok'])

    def test_a_tampered_projection_or_snapshot_is_found(self):
        self.build_history()
        with sqlite3.connect(self.path) as db:
            db.execute("UPDATE projects SET state=replace(state, 'worker-1', 'worker-9')")
        self.assertFalse(self.s.verify('cart-fix')['ok'])
        with sqlite3.connect(self.path) as db:
            db.execute("UPDATE snapshots SET state=replace(state, 'reviewer-1', 'reviewer-9')")
        with self.assertRaises(PS.StoreError):
            self.s.rebuild('cart-fix')


class Context(Base):
    def test_a_builder_never_sees_private_assessment_data_or_other_goals(self):
        self.project()
        self.do('goal.revise', {'goal_id': 'g2', 'text': 'Search results load within two seconds.'})
        self.item('w1')
        self.do('note.add', {'note_id': 'n1', 'kind': 'instruction', 'text': 'Keep the public API unchanged.'})
        self.do('note.add', {'note_id': 'n2', 'text': 'The cart service retries after 2 s.', 'scope': 'goal:g1', 'source': 'design doc'}, actor='planner-1', role='planner')
        self.do('note.add', {'note_id': 'n3', 'text': 'HIDDEN CASE: ack lost twice, expect quantity 1.', 'visibility': 'private', 'scope': 'goal:g1'}, actor='grader-1', role='grader')
        self.do('note.add', {'note_id': 'n4', 'text': 'Search uses an index.', 'scope': 'goal:g2'}, actor='planner-1', role='planner')
        self.do('note.add', {'note_id': 'n5', 'text': 'Reviewers: check the retry path first.', 'visibility': 'roles', 'roles': ['reviewer']}, actor='owner@example.com')
        self.do('decision.record', {'decision_id': 'd1', 'text': 'Grade on persisted rows, not screenshots.', 'visibility': 'private'}, actor='owner@example.com')
        b = PS.context_for(self.s.state('cart-fix'), 'builder', 'w1')
        text = json.dumps(b)
        for secret in ('HIDDEN CASE', 'persisted rows', 'Search uses an index', 'Reviewers: check'):
            self.assertNotIn(secret, text, secret)
        self.assertEqual([i['text'] for i in b['instructions']], ['Keep the public API unchanged.'])
        self.assertEqual([(n['text'], n['source'], n['visibility']) for n in b['notes']], [('The cart service retries after 2 s.', 'design doc', 'shared')])
        self.assertEqual(b['goal']['text'], 'A lost acknowledgement never adds an item twice.')
        g = json.dumps(PS.context_for(self.s.state('cart-fix'), 'grader', 'w1'))
        self.assertIn('HIDDEN CASE', g); self.assertIn('persisted rows', g)
        self.assertIn('Reviewers: check', json.dumps(PS.context_for(self.s.state('cart-fix'), 'reviewer', 'w1')))


class Lifecycle(Base):
    def test_archive_and_restore_keep_a_usable_audit_trail(self):
        self.project()
        self.item('w1')
        self.do('project.archive', {'reason': 'Paused for the holidays.'})
        with self.assertRaises(PS.StoreError):
            self.item('w2')
        with self.assertRaises(PS.StoreError):
            self.do('project.archive', {})
        self.do('project.restore', {'reason': 'Back at it.'})
        self.item('w2', ['w1'])
        st = self.s.state('cart-fix')
        self.assertEqual((st['status'], sorted(st['work'])), ('active', ['w1', 'w2']))
        trail = self.s.audit('cart-fix')
        self.assertEqual([e['type'] for e in trail], ['project.create', 'goal.revise', 'work.add', 'project.archive', 'project.restore', 'work.add'])
        self.assertTrue(all(e['actor'] and e['role'] and e['at'].endswith('Z') for e in trail))
        self.assertEqual([m['payload']['text'].split(' was ')[1] for m in self.s.pending()], ['archived by owner@example.com.', 'restored by owner@example.com.'])
        key = self.s.pending()[0]['key']
        self.s.delivered(key); self.s.delivered(key)
        self.assertEqual(len(self.s.pending()), 1)
        self.assertTrue(self.s.verify('cart-fix')['ok'])

    def test_migrations_run_once_in_order(self):
        old = os.path.join(self.tmp.name, 'old.sqlite3')
        s = PS.ProjectStore.__new__(PS.ProjectStore)
        s.path, s.now = old, Clock()
        self.assertEqual(s.migrate(upto=1), 1)
        with sqlite3.connect(old) as db:
            self.assertEqual([r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE name='outbox'")], [])
        s2 = PS.ProjectStore(old)
        self.assertEqual(s2.version(), PS.SCHEMA_VERSION)
        self.assertEqual(PS.ProjectStore(old).version(), PS.SCHEMA_VERSION)
        with sqlite3.connect(old) as db:
            self.assertEqual([r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE name='outbox'")], ['outbox'])

    def test_no_network_and_no_new_dependency(self):
        tree = ast.parse((HERE / 'project_store.py').read_text())
        mods = {n.names[0].name.split('.')[0] for n in ast.walk(tree) if isinstance(n, ast.Import)} | {n.module.split('.')[0] for n in ast.walk(tree) if isinstance(n, ast.ImportFrom) and n.module}
        # importlib (standard library) loads lab_plan.py beside the store, only when a lab plan is registered (packet 05)
        self.assertEqual(mods - {'hashlib', 'json', 'os', 're', 'sqlite3', 'sys', 'time', 'uuid', 'contextlib', 'importlib'}, set())
        self.assertFalse(mods & {'socket', 'http', 'urllib', 'socketserver', 'ssl'})

    def test_registered_in_the_add_on(self):
        m = json.loads((HERE / 'addons' / 'x.json').read_text())
        for f in ('integrations/web/project_store.py', 'integrations/web/test_project_store.py'):
            self.assertIn(f, m['files'])


if __name__ == '__main__':
    unittest.main()
