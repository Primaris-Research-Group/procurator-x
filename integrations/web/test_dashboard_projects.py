"""X-LAB packet 13: the project review page on the Builds tab. A real dashboard on a temporary state folder, a soft passkey,
the project store, the PR feedback router with a fake host, and synthetic lab runs. Nothing leaves the machine."""
import hashlib
import json
import os
import re
import shutil
import subprocess
import threading
import time
import unittest
from pathlib import Path

import dashboard
import dashboard_projects as DP
import pr_feedback as PF
import project_store as PS
import test_dashboard as TD
import test_dashboard_builds as TDB
from test_pr_feedback import FakeHost, check, comment

P, OTHER, REPO = 'cart', 'other', 'example-org/cart'
A, B, C = 'a' * 40, 'b' * 40, 'c' * 40
LAB, LAB2 = '1' * 64, '2' * 64
OWNER = ('owner@example.com', 'owner')


def iso(t):
    return time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime(t))


def envelope(eid, case, target, base, cand, status, observed, arts=(), plan=LAB, attempt=1, finished=None, retention=30, fmt=None):
    fin = finished if finished is not None else time.time() - 3600
    return {'format': fmt or 'procurator-x/evidence@1', 'id': eid, 'plan': plan, 'case': case, 'case_version': '1.0.0',
            'grader': {'id': 'cart.v1', 'digest': 'sha256:' + 'e' * 64}, 'target': target, 'base_sha': base, 'candidate_sha': cand,
            'image': 'sha256:' + 'f' * 64, 'seed': 7, 'attempt': attempt, 'lab_id': 'lab-' + eid, 'started_at': iso(fin - 60),
            'finished_at': iso(fin), 'status': status, 'reasons': [] if status == 'passed' else ['see the trace'], 'artifacts': list(arts),
            'cleanup': 'done', 'retention_days': retention, 'observed': observed}


def run(rid, role, rev, envs, group='inc-1', lab=LAB, project=P, expected=None, finished=None):
    return {'format': 'procurator-x/run@1', 'id': rid, 'project': project, 'group': group, 'role': role, 'revision': rev, 'repo': REPO,
            'lab_version': lab, 'image': 'sha256:' + 'f' * 64, 'finished_at': iso(finished or time.time() - 3000), 'goal': 'g',
            'minutes': 12, 'expected': expected or {}, 'envelopes': envs}


class Base(unittest.TestCase):
    setUp_ = TD.Tests.setUp
    req = TD.Tests.req
    login = TD.Tests.login
    enroll = TDB.Builds.enroll
    public = TDB.Builds.public
    csrf_from = TDB.Builds.csrf_from

    def setUp(self):
        self.setUp_()
        self.x = Path(self.tmp.name) / 'state' / 'procurator-build' / 'x-lab'
        (self.x / 'artifacts').mkdir(parents=True)
        self.store = PS.ProjectStore(str(self.x / 'projects.sqlite3'))
        s = self.store
        s.run(P, 'project.create', {'owner': OWNER[0], 'title': 'Cart notes', 'repos': [{'repo': REPO, 'base': 'main', 'sha': A}], 'spend_ceiling_usd': 20}, *OWNER)
        s.run(P, 'budget.set', {'ceiling_usd': 20, 'cleanup_reserve_usd': 1, 'prices': {'runner': {'unit': 'minute', 'usd': 0.5}}, 'max_units': {'runner': 60}}, *OWNER)
        s.run(P, 'goal.revise', {'goal_id': 'g', 'text': 'A lost acknowledgement never adds an item twice.', 'allowed_paths': ['api/', 'web/']}, *OWNER)
        s.run(P, 'goal.revise', {'goal_id': 'g2', 'text': 'Notes survive a reload.', 'allowed_paths': ['web/']}, *OWNER)
        for wid, gid, paths in (('w-api', 'g', ['api/']), ('w-web', 'g', ['web/']), ('w-notes', 'g2', ['web/'])):
            s.run(P, 'work.add', {'item': {'id': wid, 'goal_id': gid, 'kind': 'implementation', 'title': 'Work ' + wid, 'write_paths': paths}}, 'controller', 'controller')
        b = PS.binding(s.state(P), 'g')
        s.run(P, 'approval.record', {'approval_id': 'ap-g', 'subject': 'goal:g', 'digest': b}, *OWNER)
        self.lease = s.claim(P, 'w-api', 'builder-1', 'builder', ttl_s=1800)['lease']
        s.run(OTHER, 'project.create', {'owner': OWNER[0], 'title': 'Another project', 'repos': []}, *OWNER)
        # PR feedback: one enrolled draft PR with a failing check and a trusted reviewer's request outside the paths
        self.host = FakeHost(head=B)
        router = PF.Router(s, self.host, str(self.x / 'pr-feedback.sqlite3'))
        self.pr = router.enroll(REPO, 7, P, 'w-web', *OWNER, mode='observe', token='tok', required=['unit'], authorizers=['rev-ana'])
        self.host.emit(check('u1', 'unit', B, 'failure', paths=['web/cart.js'], summary='notes are lost'))
        self.host.emit(comment('c1', 'rev-ana', 'This also needs the deploy setting.', path='config/deploy.yml', line=3, head=B))
        router.poll(self.pr)
        # lab runs: base, failing and repaired; plus a group with the other states, and another project's artifact
        self.arts = {}
        tr = lambda name, text, **kw: self.artifact(name, text, **kw)
        base = run('r-base', 'base', A, [envelope('e1', 'double-add', 'base', A, A, 'passed', {'items': 1, 'requests': 1}, [tr('base-trace', 'POST /cart 200\n')]),
                                         envelope('e2', 'remove', 'base', A, A, 'passed', {'items': 0}, [tr('base-rm', 'DELETE /cart 200\n')])],
                   expected={'double-add': {'items': 1, 'requests': 1}})
        failing = run('r-fail', 'failing', B, [envelope('e3', 'double-add', 'candidate', A, B, 'failed', {'items': 2, 'requests': 1}, [tr('fail-trace', 'POST /cart 200\nPOST /cart (retry) 200: added twice\n')]),
                                               envelope('e4', 'remove', 'candidate', A, B, 'passed', {'items': 0}, [tr('fail-rm', 'DELETE /cart 200\n')])])
        repaired = run('r-fix', 'repaired', C, [envelope('e5', 'double-add', 'candidate', A, C, 'passed', {'items': 1, 'requests': 1}, [tr('fix-trace', 'POST /cart 200\nretry deduplicated\n')], plan=LAB2),
                                                envelope('e6', 'remove', 'candidate', A, C, 'passed', {'items': 0}, [tr('fix-rm-1', 'ok\n')], attempt=1, plan=LAB2),
                                                envelope('e7', 'remove', 'candidate', A, C, 'failed', {'items': 1}, [tr('fix-rm-2', 'race\n')], attempt=2, plan=LAB2)],
                       lab=LAB2)                                      # a newer lab version: the comparison says so
        states = run('r-states', 'failing', B, [envelope('e8', 'blocked-case', 'candidate', A, B, 'blocked', {}, [tr('blk', 'lab timeout\n')], plan=LAB2),
                                                envelope('e9', 'stale-case', 'candidate', A, C, 'passed', {}, [tr('stl', 'old\n')], plan=LAB2),
                                                envelope('e10', 'rejected-case', 'candidate', A, B, 'passed', {}, [], fmt='something-else', plan=LAB2),
                                                envelope('e11', 'expired-case', 'candidate', A, B, 'passed', {'items': 1}, [tr('old-trace', 'kept too long\n')],
                                                         finished=time.time() - 40 * 86400, retention=7, plan=LAB2),
                                                envelope('e12', 'private-case', 'candidate', A, B, 'passed', {'items': 1}, [tr('held-out', 'held-out variant\n', visibility='private')], plan=LAB2)],
                     group='states', lab=LAB2)
        other = run('r-other', 'base', A, [envelope('o1', 'x', 'base', A, A, 'passed', {}, [tr('other-trace', 'not yours\n')])], project=OTHER)
        older = run('r-fail-old', 'failing', 'd' * 40, [envelope('e0', 'double-add', 'candidate', A, 'd' * 40, 'failed', {'items': 3, 'requests': 1})],
                    finished=time.time() - 9000)                       # an earlier failing run: the newest one is compared
        for r in (base, failing, repaired, states, older):
            self.write_run(P, r)
        self.write_run(OTHER, other)

    def artifact(self, name, text, visibility=None):
        data = text.encode()
        sha = hashlib.sha256(data).hexdigest()
        (self.x / 'artifacts' / sha).write_bytes(data)
        self.arts[name] = sha
        return dict({'kind': 'trace', 'ref': 'lab-artifact://%s/%s' % (name, sha), 'sha256': sha, 'bytes': len(data)}, **({'visibility': visibility} if visibility else {}))

    def write_run(self, pid, r):
        d = self.x / 'runs' / pid
        d.mkdir(parents=True, exist_ok=True)
        (d / (r['id'] + '.json')).write_text(json.dumps(r))

    def page(self):
        status, html = self.req('/builds/projects/' + P)
        self.assertEqual(status, 200)
        return html

    def rev(self):
        return self.store.state(P)['revision']

    def post(self, verb, body, rid=None):
        body = dict(body, request_id=rid or ('req-' + os.urandom(6).hex()))
        body.setdefault('expected_revision', self.rev())
        return self.req('/api/x/projects/%s/%s' % (P, verb), body)


class Review(Base):
    def test_from_an_unexpected_value_to_its_case_revision_trace_and_replay(self):
        self.enroll()
        html = self.page()
        cells = re.findall(r'<td class="unexpected">(.*?)</td>', html, re.S)
        self.assertTrue(cells, 'the failing run\'s unexpected value is marked')
        cell = next(c for c in cells if '<b>2</b>' in c)
        anchor = re.search(r'href="#(case-[^"]+)"', cell).group(1)
        self.assertIn('id="%s" tabindex="-1"><th scope="row">double-add</th>' % anchor, html)
        self.assertIn('href="https://github.com/%s/commit/%s"' % (REPO, B), cell)
        trace = re.search(r'href="([^"]+/artifacts/([0-9a-f]{64}))"', cell)
        self.assertEqual(trace.group(2), self.arts['fail-trace'])
        status, art = self.req(trace.group(1)[len(dashboard.ROOT):])
        self.assertEqual(status, 200)
        self.assertIn('added twice', art)
        btn = re.search(r'<button type="button" class="" data-px="replay" data-request="([^"]+)" data-run="r-fail" data-case="double-add"', cell)
        self.assertTrue(btn, cell)
        st, out = self.post('replay', {'run': 'r-fail', 'case': 'double-add'}, rid=btn.group(1))
        self.assertEqual(st, 200, out)
        work = self.store.state(P)['work'][out['work_id']]
        self.assertEqual((work['role'], work['write_paths'], json.loads(work['output_contract'])['replay']['revision']), ('grader', [], B))
        self.assertEqual(self.store.state(P)['reservations'][out['reservation_id']]['bound_usd'], 6.0)
        self.assertIn('double-add', out['message'])

    def test_states_have_their_own_words_and_the_header_agrees_with_the_pr_report(self):
        self.login()
        html = self.page()
        words = {k: DP.STATE[k] for k in ('blocked', 'stale', 'flaky', 'rejected', 'approved')}
        self.assertEqual(len({w[0] for w in words.values()}), 5)
        self.assertEqual(len({w[2] for w in words.values()}), 5)
        for k, (text, tone, why) in words.items():
            self.assertIn('title="%s">%s</span>' % (why, text), html.replace('&#x27;', "'"), k)
        header = dict(re.findall(r'data-pr-line="([^"]+)">([^<]+)<', html))
        report = dict(re.findall(r'data-pr-report="([^"]+)">([^<]+)<', html))
        self.assertEqual(header, report)
        self.assertEqual(header, {'%s#7' % REPO: 'not verified: 3 blockers'})
        v = self.req('/api/x/projects/' + P)[1]['project']
        self.assertEqual(len(v['prs'][0]['blockers']), 3)
        self.assertEqual(v['header']['state'], 'needs_you')
        order = [html.index(h) for h in ('Waiting for you', '>Goals<', '>Budget<', '>Tasks<', '>Draft PRs<', 'Runs compared', 'Unresolved risks')]
        self.assertEqual(order, sorted(order), 'decisions first, then goals, money, tasks, PRs, runs, risks')
        for text in ('Approve goal g2', 'scope', 'builder-1', 'Reserved', 'different lab versions', 'still does not pass after the repair'):
            self.assertIn(text, html)

    def test_flaky_blocked_stale_rejected_and_expired_cases(self):
        self.login()
        cmp = {c['group']: c for c in self.req('/api/x/projects/' + P)[1]['project']['comparisons']}
        self.assertEqual(cmp['inc-1']['cases'][1]['states'], {'base': 'passed', 'failing': 'passed', 'repaired': 'flaky'})
        got = {c['case']: c['states']['failing'] for c in cmp['states']['cases']}
        self.assertEqual(got, {'blocked-case': 'blocked', 'stale-case': 'stale', 'rejected-case': 'rejected', 'expired-case': 'expired', 'private-case': 'passed'})
        self.assertIn('No base run in this comparison yet.', cmp['states']['risks'])
        self.assertEqual([f['unexpected'] for c in cmp['states']['cases'] for f in c['fields']], [[]], 'no base run: nothing to call unexpected')


class Actions(Base):
    def test_an_expired_or_non_passkey_session_cannot_change_anything(self):
        self.login()                                           # a sign-in link session: reads, never acts
        before = self.rev()
        st, out = self.post('pause', {})
        self.assertEqual(st, 400)
        self.assertIn('passkey', out['error'])
        self.assertNotIn('data-px="pause"', self.page())
        self.enroll()
        real = self.dash.sessions.now
        self.dash.sessions.now = lambda: real() + 8 * 86400   # the passkey session's 7 days are over
        try:
            st, out = self.post('pause', {})
            self.assertIn(st, (401, 403))
        finally:
            self.dash.sessions.now = real
        self.assertEqual(self.rev(), before)
        self.assertIsNone(self.store.state(P)['paused'])

    def test_double_clicking_replay_reserves_one_run(self):
        self.enroll()
        rid, exp = 'req-double-1', self.rev()
        first = self.post('replay', {'run': 'r-fail', 'case': 'double-add', 'expected_revision': exp}, rid=rid)[1]
        again = self.post('replay', {'run': 'r-fail', 'case': 'double-add', 'expected_revision': exp}, rid=rid)[1]
        self.assertEqual({k: v for k, v in again.items() if k != 'duplicate'}, first)
        self.assertTrue(again['duplicate'])
        other_click = self.post('replay', {'run': 'r-fail', 'case': 'double-add', 'expected_revision': exp}, rid='req-double-2')[1]
        self.assertTrue(other_click['already'], other_click)
        outs = []
        exp = self.rev()
        ts = [threading.Thread(target=lambda i=i: outs.append(self.post('replay', {'run': 'r-fix', 'case': 'remove', 'expected_revision': exp}, rid='req-race-%d' % i)[1])) for i in range(4)]
        [t.start() for t in ts]
        [t.join() for t in ts]
        res = [r for r in self.store.state(P)['reservations'] if r.startswith('rp-')]
        self.assertEqual(len(res), 2, 'one per run, case and revision, however many clicks')
        self.assertEqual(sum(1 for o in outs if o.get('ok') and not o.get('already')), 1, outs)
        self.assertTrue(all(o.get('ok') for o in outs), 'every click gets an answer: reserved, or already reserved')

    def test_a_charge_that_needs_a_look_is_shown_and_stops_a_new_replay(self):
        self.enroll()
        first = self.post('replay', {'run': 'r-fail', 'case': 'double-add', 'expected_revision': self.rev()}, rid='req-late-1')[1]
        self.store.release(P, first['reservation_id'], 'never started')
        self.store.usage(P, 'runner:late-1', 0.5, 'runner', reservation_id=first['reservation_id'])      # S06: and then its bill came
        out = self.post('replay', {'run': 'r-fix', 'case': 'remove', 'expected_revision': self.rev()}, rid='req-late-2')[1]
        self.assertEqual((out['ok'], out['error']), (False, 'A charge waits to be reconciled: no replay is reserved until then.'))
        self.assertIn('Charge runner:late-1 is late: no new work starts until it is reconciled.', self.page())
        self.store.reconcile(P, 'runner:late-1', 'seen')
        self.assertTrue(self.post('replay', {'run': 'r-fix', 'case': 'remove', 'expected_revision': self.rev()}, rid='req-late-3')[1]['ok'])

    def test_a_stale_page_or_decision_asks_for_a_refresh(self):
        self.enroll()
        html = self.page()
        allow = re.search(r'data-px="answer" data-request="([^"]+)" data-decision="([^"]+)" data-outcome="allow" data-seen="([^"]+)"', html)
        st, out = self.post('answer', {'decision': allow.group(2), 'outcome': 'decline', 'seen': allow.group(3)})
        self.assertEqual(st, 200, out)
        st, out = self.post('answer', {'decision': allow.group(2), 'outcome': 'allow', 'seen': allow.group(3)}, rid=allow.group(1))
        self.assertEqual(st, 400)
        self.assertIn('changed since the page loaded', out['error'])
        self.assertIn('Refresh', out['error'])
        st, out = self.req('/api/x/projects/%s/answer' % OTHER, {'decision': allow.group(2), 'outcome': 'allow', 'seen': allow.group(3), 'request_id': 'req-cross-1'})
        self.assertEqual(out['error'], 'Not found.', 'a decision is answered only on its own project')
        old = self.rev()
        self.store.run(P, 'note.add', {'note_id': 'n1', 'text': 'meanwhile'}, *OWNER)
        self.assertIn('missing revision', self.post('pause', {'expected_revision': 'latest'})[1]['error'])
        st, out = self.post('pause', {'expected_revision': old})
        self.assertEqual(st, 400)
        self.assertIn('Refresh to see it before acting', out['error'])
        self.assertIsNone(self.store.state(P)['paused'])

    def test_pause_resume_and_cancel_give_receipts(self):
        self.enroll()
        rid, exp = 'req-pause-1', self.rev()
        st, out = self.post('pause', {'expected_revision': exp}, rid=rid)
        self.assertEqual((st, out['action'], out['revision_after']), (200, 'pause', out['revision_before'] + 1))
        self.assertEqual(self.req('/api/x/projects/%s/receipts/%s' % (P, rid))[1]['receipt']['events'], out['events'])
        self.assertIn('data-px="resume"', self.page())
        st, out = self.post('pause', {'expected_revision': exp}, rid=rid)
        self.assertTrue(out['duplicate'])
        st, out = self.post('pause', {'reason': 'other', 'expected_revision': exp}, rid=rid)
        self.assertIn('already used for another change', out['error'])
        st, out = self.post('replay', {'run': 'r-fail', 'case': 'double-add'})
        self.assertIn('paused', out['error'])
        self.assertFalse([w for w in self.store.state(P)['work'] if w.startswith('replay-')])
        self.assertEqual(self.post('resume', {})[0], 200)
        st, out = self.post('cancel', {'work_id': 'w-api'})
        self.assertEqual(st, 200, out)
        s = self.store.state(P)
        self.assertEqual((s['work']['w-api']['status'], s['leases'][self.lease['lease_id']]['status']), ('cancelled', 'cancelled'))
        st, out = self.post('cancel', {'work_id': 'w-api'})
        self.assertIn('Refresh', out['error'])

    def test_budget_and_goal_approval_need_a_fresh_passkey_for_the_exact_change(self):
        key, _ = self.enroll()
        o = self.req('/api/x/projects/%s/budget/begin' % P, {'ceiling_usd': '30', 'cleanup_reserve_usd': '2', 'expected_revision': self.rev()})[1]
        cred, resp = key.get(o)
        st, out = self.post('budget', {'ceremony': o['ceremony'], 'credential_id': cred, 'response': resp, 'ceiling_usd': '300', 'cleanup_reserve_usd': '2'})
        self.assertEqual(st, 400)
        self.assertIn('different project, revision or change', out['error'])
        self.assertEqual(self.store.state(P)['spend']['ceiling_usd'], 20)
        o = self.req('/api/x/projects/%s/budget/begin' % P, {'ceiling_usd': '30', 'cleanup_reserve_usd': '2', 'expected_revision': self.rev()})[1]
        cred, resp = key.get(o)
        st, out = self.post('budget', {'ceremony': o['ceremony'], 'credential_id': cred, 'response': resp, 'ceiling_usd': '30', 'cleanup_reserve_usd': '2'})
        self.assertEqual(st, 200, out)
        self.assertEqual((self.store.state(P)['spend']['ceiling_usd'], self.store.state(P)['budget']['cleanup_reserve_usd']), (30.0, 2.0))
        st, out = self.req('/api/x/projects/%s/approve/begin' % P, {'goal': 'g2', 'binding': PS.binding(self.store.state(P), 'g2'), 'expected_revision': self.rev() - 1})
        self.assertEqual(st, 400)
        self.assertIn('Refresh', out['error'])
        forged = 'f' * 32
        o = self.req('/api/x/projects/%s/approve/begin' % P, {'goal': 'g2', 'binding': forged, 'expected_revision': self.rev()})[1]
        cred, resp = key.get(o)
        st, out = self.post('approve', {'ceremony': o['ceremony'], 'credential_id': cred, 'response': resp, 'goal': 'g2', 'binding': forged})
        self.assertIn('Refresh', out['error'], 'an approval is only for the goal as it stands now')
        self.assertFalse(PS.approved(self.store.state(P), 'g2'))
        b = PS.binding(self.store.state(P), 'g2')
        o = self.req('/api/x/projects/%s/approve/begin' % P, {'goal': 'g2', 'binding': b, 'expected_revision': self.rev()})[1]
        cred, resp = key.get(o)
        st, out = self.post('approve', {'ceremony': o['ceremony'], 'credential_id': cred, 'response': resp, 'goal': 'g2', 'binding': b})
        self.assertEqual(st, 200, out)
        self.assertTrue(PS.approved(self.store.state(P), 'g2'))
        self.assertNotIn('Approve goal g2', self.page())


class Artifacts(Base):
    def test_expired_or_unauthorized_artifacts_cannot_be_fetched(self):
        self.login()
        get = lambda sha, pid=P: self.req('/api/x/projects/%s/artifacts/%s' % (pid, sha))
        self.assertEqual(get(self.arts['fail-trace'])[0], 200)
        for sha in (self.arts['other-trace'], '0' * 64, self.arts['held-out']):
            st, out = get(sha)
            self.assertEqual((st, out['error']), (404, 'Not found.'), sha)
        st, out = get(self.arts['old-trace'])
        self.assertIn('expired on', out['error'])
        (self.x / 'artifacts' / self.arts['base-trace']).write_text('tampered')
        self.assertEqual(get(self.arts['base-trace'])[1]['error'], 'Not found.')
        self.assertEqual(self.req('/builds/projects/%s/artifacts/../../x' % P)[0] in (200, 404), True)
        self.assertNotIn('kept too long', self.req('/builds/projects/%s/artifacts/%s' % (P, self.arts['old-trace']))[1])
        self.enroll()                                          # private assessment data needs a passkey
        self.assertIn('held-out variant', get(self.arts['held-out'])[1]['artifact']['text'])
        self.cookie = None
        st, _ = get(self.arts['fail-trace'])
        self.assertIn(st, (401, 403), 'no session, no artifact')


class Layout(Base):
    def test_keyboard_and_screen_reader_structure(self):
        self.enroll()
        html = self.page()
        body = html[html.index('<div id="px"'):html.index('All builds</a></p></div>')]
        self.assertFalse(re.search(r'tabindex="[1-9]', body), 'no positive tabindex')
        for b in re.findall(r'<button[^>]*>', body):
            self.assertIn('type="', b)
        for i in re.findall(r'<input[^>]*id="([^"]+)"', body):
            self.assertIn('<label for="%s">' % i, body)
        self.assertEqual(body.count('<table'), body.count('<caption'))
        self.assertNotIn('<th>', body.replace('<th scope=', ''), 'every header cell has a scope')
        self.assertEqual(len(re.findall(r'<div role="region" aria-label="[^"]+" tabindex="0" style="overflow-x:auto"><table style="min-width:\d+px">', body)),
                         body.count('<table'), 'wide tables keep their width and scroll in their own region, by keyboard too')
        self.assertIn('role="status" aria-live="polite"', body)

    def test_the_script_parses(self):
        node = shutil.which('node')
        if not node:
            self.skipTest('node is not installed')
        p = Path(self.tmp.name) / 'px.js'
        p.write_text(DP.JS)
        r = subprocess.run([node, '--check', str(p)], capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)

    def test_without_the_store_builds_is_unchanged(self):
        self.login()
        shutil.rmtree(self.x)
        self.assertNotIn('<h2>Projects</h2>', self.req('/builds')[1])
        self.assertIn('No project with that id.', self.req('/builds/projects/' + P)[1])
        self.assertEqual(self.req('/api/x/projects')[1]['projects'], [])

    def test_the_project_page_carries_x_own_mark_and_the_projects_name_once(self):
        self.enroll()
        html = self.page()
        self.assertEqual(html.count('id="x-brand"'), 1)
        self.assertLess(html.index('id="x-brand"'), html.index('<div id="px"'))
        self.assertIn('PROCURATOR-<span class="x-red"', html)
        self.assertIn('<h2 id="px-h" class="inline">Where it stands</h2>', html, 'the heading above has the name')

    def test_projects_are_listed_on_builds(self):
        self.login()
        html = self.req('/builds')[1]
        self.assertIn('<h2>Projects</h2>', html)
        self.assertIn('href="%s/builds/projects/%s"' % (dashboard.ROOT, P), html)

    def test_registered_in_the_add_on(self):
        m = json.loads((Path(__file__).parent / 'addons' / 'x.json').read_text())
        for f in ('dashboard_projects.py', 'test_dashboard_projects.py'):
            self.assertIn('integrations/web/' + f, m['files'])
        self.assertIn('/builds/projects/[a-z0-9][a-z0-9._-]{0,63}', m['dashboard']['next'])


def browser():
    """Playwright and a Chrome, when this machine has them (the layout check is skipped, and says so, when it does not)."""
    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        return None, None
    exe = shutil.which('google-chrome') or shutil.which('chromium') or shutil.which('chromium-browser')
    return (sync_playwright, exe) if exe else (None, None)


class Browser(Base):
    """Keyboard, narrow and desktop layouts in a real browser. Screenshots go to PROCURATOR_X_SHOTS when it is set."""

    def test_keyboard_narrow_and_desktop_layouts(self):
        sp, exe = browser()
        if not sp:
            self.skipTest('no Playwright or Chrome on this machine')
        self.enroll()
        url = self.base + dashboard.ROOT + '/builds/projects/' + P
        shots = os.environ.get('PROCURATOR_X_SHOTS')
        with sp() as p:
            b = p.chromium.launch(executable_path=exe, args=['--no-sandbox', '--disable-background-networking', '--disable-sync', '--no-first-run'])
            try:
                for name, w, h in (('narrow', 390, 844), ('desktop', 1280, 900)):
                    ctx = b.new_context(viewport={'width': w, 'height': h})
                    ctx.set_extra_http_headers({'Cookie': '%s=%s' % (dashboard.COOKIE, self.cookie)})   # a __Host- cookie needs https
                    pg = ctx.new_page()
                    errors = []
                    pg.on('pageerror', lambda e: errors.append(str(e)))
                    pg.goto(url)
                    self.assertTrue(pg.locator('#px').is_visible())
                    self.assertEqual(errors, [], 'the page script runs without errors')
                    overflow = pg.evaluate('document.documentElement.scrollWidth - document.documentElement.clientWidth')
                    self.assertLessEqual(overflow, 0, '%s: the page itself never scrolls sideways; wide tables scroll in their own region' % name)
                    for sel in ('#px-h', '#px-d', '#px-t', '#px-p', 'td.unexpected'):
                        pg.locator(sel).first.scroll_into_view_if_needed()       # a cell of a wide table: its region scrolls to it
                        box = pg.locator(sel).first.bounding_box()
                        self.assertTrue(box and box['width'] > 0, (name, sel))
                        self.assertLessEqual(box['x'], w, (name, sel))
                    if shots:
                        pg.evaluate('window.scrollTo(0, 0)')
                        pg.screenshot(path=os.path.join(shots, 'project-%s.png' % name), full_page=True)
                    if name == 'desktop':
                        # every action in the project view is reached with Tab alone, and shows a focus ring
                        want = pg.evaluate("[...document.querySelectorAll('#px button, #px a[href], #px input, #px [tabindex=\"0\"]')].filter(e=>e.offsetParent)"
                                           ".map((e,i)=>{e.dataset.k=i;return i}).length")
                        pg.locator('#px-msg').evaluate('e=>{e.hidden=false;e.focus();}')
                        seen, rings = set(), 0
                        for _ in range(want + 40):
                            pg.keyboard.press('Tab')
                            info = pg.evaluate("(()=>{const e=document.activeElement;if(!e||!e.closest('#px')||e.dataset.k===undefined)return null;const s=getComputedStyle(e);"
                                               "return [e.dataset.k, s.outlineStyle!=='none'&&parseFloat(s.outlineWidth)>0]})()")
                            if info and info[0] not in seen:
                                seen.add(info[0])
                                rings += info[1]
                        self.assertGreaterEqual(len(seen), want, 'every link, button and scrollable table in the view takes keyboard focus')
                        self.assertGreaterEqual(rings, want, 'and shows where the focus is')
                        # from the unexpected value to its case with the keyboard
                        link = pg.locator('td.unexpected a[href^="#case-"]').first
                        link.focus()
                        pg.keyboard.press('Enter')
                        target = pg.evaluate('location.hash')
                        self.assertTrue(target.startswith('#case-'))
                        self.assertTrue(pg.locator(target).is_visible())
                    ctx.close()
            finally:
                b.close()


if __name__ == '__main__':
    unittest.main()
