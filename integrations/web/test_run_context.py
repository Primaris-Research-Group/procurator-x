"""x.run_context (v0.4.0 plan, MA-02): a run conversation's view of its Master Run, from the run's own evidence.

Pass conditions covered: one snapshot per job (a second job on the same repository has its own); the final report replacing the
live summary keeps the last structured progress with its time; an older report arriving late changes nothing; a terminal run
never goes back to running; an offline builder shows as delayed; unknown fields stay unknown; a run thread reads only its own
job whatever the request says. With PROCURATOR_CORE_DIR set, the same through Core's conversations and the add-on manifest.
All records are synthetic."""
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import run_context as RC

# X's copy, or Core's when X is laid over Core (the two are byte-identical: tests/test_multi_agent_fixture.py).
FIXTURE = json.loads(next(p for p in (HERE.parent.parent / 'fixtures' / 'multi-agent' / 'multi_agent.json',
                                      HERE.parent.parent / 'tests' / 'fixtures' / 'multi_agent.json') if p.exists()).read_text())
RUN_A, RUN_B = (r['job'] for r in FIXTURE['runs'][:2])
SHA1, SHA2 = 'a' * 40, 'b' * 40
T0 = 1_800_000_000.0


def state(checks=(8, 10), phase='cycles', sl=0, why='', objectives=3, more=0):
    o = [['O%d' % i, 'd' if i % 2 else 'o', i, 'objective %d' % i] for i in range(objectives)]
    return 'MASTER-STATE ' + json.dumps({'v': 1, 'ph': phase, 'c': 4, 'k': 3, 'x': 1, 'cp': 0, 'gp': list(checks), 'sl': sl, 'why': why,
                                         'am': 120, 'ab': 600, 'o': o, 'more': more})


class Base(unittest.TestCase):
    def setUp(self):
        self.td = tempfile.TemporaryDirectory()
        self.addCleanup(self.td.cleanup)
        self.gw = Path(self.td.name) / 'gateway'
        (self.gw / 'procurator-build' / 'reports').mkdir(parents=True)
        self.st = Path(self.td.name) / 'broker'
        self.now = T0
        self.jobs = []
        for r in FIXTURE['runs'][:2]:
            self.job(r['job'], 'running', title=r['title'], repo=r['repo'])

    def job(self, jid, status, title='Atlas installer', repo='example-org/atlas-installer'):
        self.jobs = [j for j in self.jobs if j['id'] != jid] + [{'id': jid, 'status': status, 'approvedAt': (T0 - 3600) * 1000,
                                                                  'plan': {'kind': 'master', 'title': title, 'repo': repo}}]
        (self.gw / 'procurator-build' / 'jobs.json').write_text(json.dumps({'jobs': self.jobs}))

    def report(self, jid, at, **kw):
        r = {'status': kw.pop('status', 'running'), 'updated_at': at * 1000}
        r.update(kw)
        (self.gw / 'procurator-build' / 'reports' / (jid + '.json')).write_text(json.dumps(r))

    def read(self, role='run', job=RUN_A, ref=None):
        return RC.read({'role': role, 'job_key': job if role == 'run' else '', 'owner': 'owner-a'}, ref,
                       {'gateway_state': str(self.gw), 'state': str(self.st), 'now': self.now})


class Material(Base):
    """v0.4.0 MA-06: the material state a progress email is checked against before it is sent."""
    def test_a_heartbeat_leaves_the_material_state_alone(self):
        self.job(RUN_A, 'waiting_owner')
        self.report(RUN_A, T0 - 60, summary=state(), status='waiting_owner', question='Sign the Windows build now?')
        a = self.read()['material']
        self.now += 240
        self.report(RUN_A, T0 + 170, summary=state(sl=T0 + 3600, why='quiet hours'), status='waiting_owner', question='Sign the Windows build now?')
        b = self.read()['material']
        self.assertEqual(a, b)
        self.assertEqual(a['checks'], [8, 10])
        self.assertEqual(a['question'], 'Sign the Windows build now?')
        self.assertNotIn('observed_at', json.dumps(a))

    def test_a_changed_blocker_check_or_objective_changes_it(self):
        self.job(RUN_A, 'waiting_owner')
        self.report(RUN_A, T0 - 60, summary=state(), status='waiting_owner', question='Sign the Windows build now?')
        base = self.read()['material']
        for kw, what in ((dict(summary=state(checks=(9, 10)), status='waiting_owner', question='Sign the Windows build now?'), 'checks'),
                         (dict(summary=state(), status='waiting_owner', question='Pick the certificate?'), 'question'),
                         (dict(summary=state(objectives=4), status='waiting_owner', question='Sign the Windows build now?'), 'objectives')):
            with self.subTest(what):
                self.now += 60
                self.report(RUN_A, self.now - 10, **kw)
                self.assertNotEqual(self.read()['material'][what], base[what])

    def test_the_final_evidence_is_material(self):
        self.job(RUN_A, 'done')
        self.report(RUN_A, T0 - 60, status='done', summary='done', tests={'state': 'passed', 'commit': SHA1}, pr_head=SHA1,
                    pr_url='https://github.com/example-org/atlas-installer/pull/7')
        m = self.read()['material']
        self.assertEqual((m['status'], m['tests'], m['tested_sha'], m['pr_head']), ('done', 'passed', SHA1, SHA1))


class Snapshot(Base):
    def test_progress_is_reported_counts_with_its_time_never_a_percentage(self):
        self.report(RUN_A, T0 - 60, summary=state(objectives=15, more=4))
        out = self.read()
        self.assertEqual((out['job'], out['condition'], out['fresh']), (RUN_A, 'running', True))
        self.assertEqual(out['progress']['checks'], {'passing': 8, 'total': 10, 'as': 'reported by the box'})
        self.assertEqual(len(out['progress']['objectives']), 12)
        self.assertEqual(out['progress']['more'], 4 + 3)
        self.assertNotIn('%', json.dumps(out))
        self.assertTrue(any('more objectives' in n for n in out['notes']))

    def test_the_final_report_keeps_the_last_structured_progress_and_the_final_evidence_apart(self):
        self.report(RUN_A, T0 - 600, summary=state(checks=(9, 10), phase='finish'))
        self.read()
        self.job(RUN_A, 'done')
        self.report(RUN_A, T0 - 60, status='done', summary='Opened the draft PR; all goal checks pass.',
                    tests={'state': 'passed', 'commit': SHA1}, pr_head=SHA1, pr_url='https://github.com/example-org/atlas-installer/pull/7',
                    verification={'passed': True, 'review': {'verdict': 'approve'}})
        out = self.read()
        self.assertEqual((out['status'], out['condition'], out['fresh']), ('done', 'terminal', None))
        self.assertEqual(out['progress']['checks']['passing'], 9, 'the last structured line survives the final summary')
        self.assertEqual(out['progress']['observed_at'], T0 - 600)
        self.assertEqual(out['final'], {'tests': 'passed', 'tested_sha': SHA1, 'pr_head': SHA1, 'pr_url': 'https://github.com/example-org/atlas-installer/pull/7',
                                        'pr_state': 'OPEN', 'verified': True, 'review': 'approve', 'unresolved': None})
        self.assertEqual([e['event'] for e in out['timeline']], ['status running', 'status done'])

    def test_an_older_report_arriving_late_changes_nothing(self):
        self.report(RUN_A, T0 - 60, summary=state(checks=(8, 10)))
        self.read()
        self.report(RUN_A, T0 - 900, summary=state(checks=(3, 10)))
        out = self.read()
        self.assertEqual(out['progress']['checks']['passing'], 8)
        self.assertIn('older report', ' '.join(out['notes']))

    def test_a_terminal_run_never_goes_back_to_running(self):
        self.job(RUN_A, 'failed')
        self.report(RUN_A, T0 - 300, status='failed', message='checks failed')
        self.assertEqual(self.read()['condition'], 'terminal')
        self.job(RUN_A, 'running')
        self.report(RUN_A, T0 - 60, summary=state())
        out = self.read()
        self.assertEqual((out['status'], out['condition']), ('failed', 'terminal'))
        self.assertIn('stays failed', ' '.join(out['notes']))

    def test_an_offline_builder_shows_as_delayed_and_a_quiet_one_as_no_report(self):
        self.report(RUN_A, T0 - 1200, summary=state())
        out = self.read()
        self.assertFalse(out['fresh'])
        self.assertIn('20 minutes old', ' '.join(out['notes']))
        self.assertIn('no report from the builder yet', ' '.join(self.read(job=RUN_B)['notes']))

    def test_paused_sleeping_waiting_and_queued_are_told_apart(self):
        self.report(RUN_A, T0 - 30, summary=state(sl=T0 + 3600, why='paused by you'))
        self.assertEqual(self.read()['condition'], 'paused')
        self.report(RUN_A, T0 - 20, summary=state(sl=T0 + 600, why='plan window: next cycle at 9:00'))
        self.assertEqual(self.read()['condition'], 'sleeping')
        self.job(RUN_A, 'waiting_owner')
        self.report(RUN_A, T0 - 10, status='waiting_owner', question='Skip Windows signing for the pilot?')
        out = self.read()
        self.assertEqual((out['condition'], out['question']), ('waiting', 'Skip Windows signing for the pilot?'))
        self.job(RUN_B, 'queued')
        self.assertEqual(self.read(job=RUN_B)['condition'], 'queued')

    def test_a_test_result_on_a_commit_the_pull_request_moved_past_is_stale_and_unknowns_stay_unknown(self):
        self.report(RUN_A, T0 - 30, summary=state(), tests={'state': 'passed', 'commit': SHA1}, pr_head=SHA2)
        out = self.read()
        self.assertEqual(out['final']['tests'], 'stale')
        self.report(RUN_B, T0 - 30, summary=state())
        self.assertIsNone(self.read(job=RUN_B)['final'], 'no final evidence reported: none invented')

    def test_two_runs_on_one_repository_keep_their_own_snapshots(self):
        self.report(RUN_A, T0 - 30, summary=state(checks=(8, 10)))
        self.report(RUN_B, T0 - 30, summary=state(checks=(2, 6)))
        self.assertEqual(self.read()['progress']['checks']['total'], 10)
        self.assertEqual(self.read(job=RUN_B)['progress']['checks']['total'], 6)


class Scope(Base):
    def test_a_run_thread_reads_only_its_own_job_whatever_the_request_names(self):
        self.report(RUN_B, T0 - 30, summary=state(checks=(2, 6)))
        out = self.read(role='run', job=RUN_A, ref=RUN_B)
        self.assertEqual(out['job'], RUN_A)

    def test_the_x_thread_reads_a_run_it_names_and_nothing_without_one(self):
        self.assertEqual(self.read(role='x', ref=RUN_B)['job'], RUN_B)
        self.assertFalse(self.read(role='x', ref=None)['known'])
        self.assertFalse(self.read(role='x', ref='../../etc/passwd')['known'])
        self.assertFalse(self.read(role='x', ref='f' * 16)['known'], 'an unknown run')

    def test_a_run_that_was_never_approved_has_no_evidence(self):
        self.job('c' * 16, 'pending')
        out = self.read(role='x', ref='c' * 16)
        self.assertEqual(out['condition'], 'not approved')

    def test_the_same_reading_as_the_builds_page(self):
        try:
            from dashboard_builds import BuildViews
        except Exception:
            self.skipTest('the Builds page needs Core (PROCURATOR_CORE_DIR)')
        line = state(objectives=5, more=2, sl=T0, why='paused by you')
        mine, page = RC.master_state(line), BuildViews.master_state(None, line)
        for k in page:
            if k in mine:
                self.assertEqual(mine[k], page[k], k)


def core_web():
    """Core's broker folder: PROCURATOR_CORE_DIR, or this folder when X is laid over Core (the with-core lane)."""
    if os.environ.get('PROCURATOR_CORE_DIR'):
        return Path(os.environ['PROCURATOR_CORE_DIR']) / 'integrations' / 'web'
    return HERE if (HERE / 'addons.py').exists() else None


@unittest.skipUnless(core_web(), 'Core is not here (the with-core lane runs this)')
class ThroughCore(Base):
    """The add-on manifest registers x.run_context and grants the run role; Core's conversations call it with the binding."""
    def test_a_run_conversation_reads_its_run_through_core(self):
        sys.path.insert(0, str(core_web()))
        import addons
        import conversations as C
        import features as F
        self.assertIn('conversations.v1', F.CAPABILITIES, 'MA-02 is tested against a Core with conversations (MA-01 or later)')
        manifest = json.loads((HERE / 'addons' / 'x.json').read_text())
        saved = addons.INSTALLED
        addons.INSTALLED = [addons._validate(manifest, 'x.json')]
        self.addCleanup(setattr, addons, 'INSTALLED', saved)
        feats = F.Features(Path(self.td.name) / 'features.json')
        feats.set('conversations', True)
        c = C.Conversations(str(Path(self.td.name) / 'c.sqlite3'), installation='inst-a', features=feats, providers=addons.context_provider,
                            grants=addons.conversation_grants, provider_env={'gateway_state': str(self.gw), 'state': str(self.st)}, now=lambda: T0)
        self.report(RUN_A, T0 - 30, summary=state(checks=(8, 10)))
        t = c.ensure_thread(c.box_owner, 'run', job_key=RUN_A, title='Atlas installer: signed Windows build')
        sk = c.bind_session(c.box_owner, t['id'])['session_key']
        scope = c.session_scope(sk)
        self.assertIn('x.run_context', scope['providers'])
        self.assertIn('build_status', scope['tools'])
        self.assertNotIn('build_cancel', scope['tools'], 'a run conversation steers nothing (MA-07)')
        out = c.call('conv_context', {'session_key': sk, 'provider': 'x.run_context', 'ref': RUN_B}, True)
        self.assertTrue(out['available'])
        self.assertEqual((out['result']['job'], out['result']['progress']['checks']['passing']), (RUN_A, 8))

    def test_a_progress_email_is_checked_against_this_provider(self):
        """MA-06: Core's progress service reads this provider; a heartbeat leaves its check passing, a changed blocker fails it."""
        sys.path.insert(0, str(core_web()))
        import addons
        import conversations as C
        import features as F
        if 'progress-drafts.v1' not in F.CAPABILITIES:
            self.skipTest('Core before MA-06')
        import progress_drafts as PD
        import shared_context as S
        manifest = json.loads((HERE / 'addons' / 'x.json').read_text())
        saved = addons.INSTALLED
        addons.INSTALLED = [addons._validate(manifest, 'x.json')]
        self.addCleanup(setattr, addons, 'INSTALLED', saved)
        feats = F.Features(Path(self.td.name) / 'features.json')
        for name in ('conversations', 'shared_recall', 'progress_drafts'):
            feats.set(name, True)
        clock = [T0]
        c = C.Conversations(str(Path(self.td.name) / 'c.sqlite3'), installation='inst-a', features=feats, providers=addons.context_provider,
                            grants=addons.conversation_grants, provider_env={'gateway_state': str(self.gw), 'state': str(self.st)}, now=lambda: clock[0])
        sh = S.SharedContext(c, features=feats)
        p = PD.ProgressDrafts(c, sh)
        self.job(RUN_A, 'waiting_owner')
        self.report(RUN_A, T0 - 30, status='waiting_owner', summary=state(checks=(8, 10)), question='Sign the Windows build now?')
        c.ensure_thread(c.box_owner, 'run', job_key=RUN_A, project='atlas', title='Atlas installer')
        r = p.prepare(sh.scope('agent:main:main', chat=True), jobs=[RUN_A], recipient='Jordan')
        src = p.source(r['source_handle'])
        self.assertTrue(any('checks 8 of 10' in x and 'Sign the Windows build now?' in x for x in src['lines']), src['lines'])
        clock[0] += 300
        self.now = clock[0]
        self.report(RUN_A, clock[0] - 5, status='waiting_owner', summary=state(checks=(8, 10)), question='Sign the Windows build now?')
        self.assertTrue(p.check(r['source_handle'], src['fingerprint'])['ok'], 'a heartbeat is not a change')
        self.report(RUN_A, clock[0] - 1, status='waiting_owner', summary=state(checks=(8, 10)), question='Pick the certificate?')
        out = p.check(r['source_handle'], src['fingerprint'])
        self.assertFalse(out['ok'])
        self.assertTrue(any('open question' in x for x in out['changed']), out)


if __name__ == '__main__':
    unittest.main()
