"""0.44.0: builds on the dashboard — direct lookup and paging, honest states, passkey sign-in, owner build actions."""
import http.cookies
import json
import re
import threading
import time
import unittest
from pathlib import Path

import dashboard
import test_dashboard as TD
from test_webauthn import SoftKey
import webauthn as W

ORIGIN = dashboard.ORIGIN
RP = __import__('urllib.parse').parse.urlsplit(ORIGIN).hostname
C1 = 'c' * 40


def job(i, **kw):
    return {'id': '%016x' % (0xa000000000000000 + i), 'status': 'done', 'createdAt': 1795000000000 + i * 60000,
            'plan': {'repo': 'owner/demo', 'base': 'main', 'agent': 'claude', 'title': 'Build number %d' % i, 'goal': 'Do the thing %d well.' % i, 'acceptance': [], 'paths': [], 'max_minutes': 30}, **kw}


class FakePlugin:
    """Stands in for the gateway plugin: takes owner actions off the channel, records them, answers like builds.mjs."""
    def __init__(self, dash, state):
        self.dash, self.state, self.seen, self.stop = dash, Path(state) / 'procurator-build', [], False
        self.t = threading.Thread(target=self.run, daemon=True)
        self.t.start()

    def close(self):
        # 0.44.1: stop and wait, so the thread never touches the temporary folder while it is being removed
        self.stop = True
        self.t.join(3)

    def run(self):
        while not self.stop:
            for a in self.dash.actions.wait(0.5)['actions']:
                self.seen.append(a)
                if a['kind'] == 'prepare':
                    j = json.loads((self.state / 'jobs.json').read_text())
                    nj = job(999, status='pending', hash='d' * 16, expiresAt=int(time.time() * 1000) + 1800000)
                    nj['id'] = 'f' * 16
                    nj['plan']['base_commit'] = C1
                    nj['plan']['title'] = 'From packet ' + a['body']['packet']
                    j['jobs'].append(nj)
                    (self.state / 'jobs.json').write_text(json.dumps(j))
                    rec = {'ok': True, 'id': nj['id'], 'status': 'awaiting_approval'}
                elif a['kind'] == 'answers' and a['body']['question_id'] != 'q' * 12:
                    rec = {'error': 'The builder asked a newer question. Read it and answer again.', 'conflict': True}
                else:
                    rec = {'ok': True, 'status': 'queued' if a['kind'] == 'approve' else 'running', 'message': a['kind'] + ' done'}
                self.dash.actions.done(a['request_id'], rec)


class Builds(unittest.TestCase):
    setUp = TD.Tests.setUp
    req = TD.Tests.req
    login = TD.Tests.login

    def seed(self, jobs, reports=None, builders=None):
        st = Path(self.tmp.name) / 'state' / 'procurator-build'
        (st / 'jobs.json').write_text(json.dumps({'jobs': jobs}))
        for jid, r in (reports or {}).items():
            (st / 'reports' / (jid + '.json')).write_text(json.dumps(r))
        for name, b in (builders or {}).items():
            (st / 'builders' / (name + '.json')).write_text(json.dumps(b))

    def csrf_from(self, path='/'):
        status, page = self.req(path)
        self.csrf = re.search(r'name="csrf" content="([^"]+)"', page).group(1)

    def public(self, verb, body, origin=ORIGIN):
        h = {'Content-Type': 'application/json', **({'Origin': origin} if origin else {})}
        status, out, headers = self.req('/api/passkey/' + verb, body, headers=h, raw=True)
        return status, json.loads(out), headers

    def enroll(self):
        key = SoftKey(origin=ORIGIN, rp=RP)
        token = self.dash.passkeys.enroll_link()
        status, page = self.req('/passkey/enroll/' + token)
        self.assertEqual(status, 200); self.assertIn('Create passkey', page)
        st, o, _ = self.public('enroll/begin', {'token': token})
        self.assertEqual(st, 200, o)
        st, out, headers = self.public('enroll/finish', {'token': token, 'ceremony': o['ceremony'], 'label': 'Test phone', 'credential_id': W.b64u(key.cred), 'response': key.create(o)})
        self.assertEqual(st, 200, out); self.assertEqual(len(out['recovery_codes']), 8)
        c = http.cookies.SimpleCookie(headers['Set-Cookie'])[dashboard.COOKIE]
        self.assertEqual(c['path'], '/'); self.assertTrue(c['secure'] and c['httponly'])
        self.cookie = c.value
        self.csrf_from()
        return key, out['recovery_codes']

    # ------------------------------------------------------------------ reading
    def test_61_builds_paging_direct_links_and_real_timestamps(self):
        self.login()
        self.seed([job(i) for i in range(61)])
        oldest = '%016x' % 0xa000000000000000
        status, page = self.req('/builds/' + oldest)
        self.assertEqual(status, 200); self.assertIn('Build number 0', page); self.assertNotIn('No build with that id', page)
        self.assertNotIn('<b>Created</b><span>—', page, 'a createdAt in milliseconds still shows a time')
        self.assertIn('Starting commit unrecorded', page)
        status, page = self.req('/builds?page=3')
        self.assertIn('Page 3 of 3', page); self.assertIn('Build number 0', page)
        _, out = self.req('/api/builds?page=2')
        self.assertEqual((out['total'], out['page'], len(out['builds'])), (61, 2, 25))
        _, out = self.req('/api/builds')
        self.assertEqual(len(out['builds']), 60, 'the pre-0.44 list response is unchanged')
        _, out = self.req('/api/builds/' + oldest)
        self.assertEqual(out['build']['title'], 'Build number 0')

    def test_terminal_state_wins_and_not_run_unavailable_are_never_verified(self):
        self.login()
        a, b = job(1, status='cancelled'), job(2, status='done')
        self.seed([a, b], {a['id']: {'status': 'waiting_owner', 'question': 'Old question?'},
                           b['id']: {'status': 'done', 'pr_url': 'https://github.com/owner/demo/pull/3',
                                     'verification': {'checks': [], 'review': None, 'passed': True, 'gaps': []}}})
        _, page = self.req('/builds/' + a['id'])
        self.assertNotIn('Old question?', page, 'a cancelled build shows no question')
        _, page = self.req('/builds/' + b['id'])
        self.assertIn('not verified', page); self.assertIn('Not run: the packet had no acceptance items', page)
        self.assertIn('Unavailable: no independent review ran', page); self.assertIn('Merge blocked by this run: tests did not run', page)
        self.assertIn('draft pr open', page)
        self.assertNotIn('chip ok">verified', page)

    def test_a_gap_or_a_review_asking_for_changes_is_never_shown_verified(self):
        """X-LAB packet 01: the dashboard reads a run as the messenger does (builds.mjs verificationLines): every reported gap
        and a review that asked for changes withhold "verified", even when an older builder said passed."""
        self.login()
        head, ok = 'a' * 40, {'status': 'passed', 'state': 'passed', 'command': './test.sh', 'commit': 'a' * 40}
        rev = lambda verdict: {'verdict': verdict, 'agent': 'claude', 'model': 'opus', 'summary': 'Reviewed.', 'issues': []}
        good, gap, changes, honest = job(5), job(6), job(7), job(8)
        base = {'status': 'done', 'pr_url': 'https://github.com/owner/demo/pull/9', 'pr_head': head, 'tests': ok}
        self.seed([good, gap, changes, honest], {
            good['id']: dict(base, verification={'checks': [], 'review': rev('approve'), 'passed': True, 'gaps': [], 'rounds': 2}),
            gap['id']: dict(base, verification={'checks': [], 'review': rev('approve'), 'passed': True, 'rounds': 2,
                                                'gaps': ['The plan asks for 85% coverage but this box has no coverage command for the repo.']}),
            changes['id']: dict(base, verification={'checks': [], 'review': rev('request_changes'), 'passed': True, 'gaps': [], 'rounds': 2}),
            honest['id']: dict(base, verification={'checks': [], 'review': rev('request_changes'), 'passed': False, 'rounds': 2,
                                                   'gaps': ['T4 the whole-diff review: the review asked for changes without listing any issue: Reviewed.']})})
        _, page = self.req('/builds/' + good['id'])
        self.assertIn('chip verified ok">verified', page); self.assertIn('Ready for your review on GitHub', page)
        _, page = self.req('/builds/' + gap['id'])
        self.assertNotIn('chip verified ok', page); self.assertIn('not verified', page); self.assertIn('85% coverage', page); self.assertIn('Merge blocked by this run: not verified', page)
        _, page = self.req('/builds/' + changes['id'])
        self.assertNotIn('chip verified ok', page); self.assertIn('not verified', page); self.assertIn('The review asked for changes.', page)
        _, page = self.req('/builds/' + honest['id'])
        self.assertNotIn('chip verified ok', page); self.assertIn('not verified', page); self.assertIn('without listing any issue', page)
        self.assertNotIn('The review asked for changes.', page, 'the builder\'s own reason is shown, not a second one')

    # ------------------------------------------------------------------ authority
    def test_telegram_session_reads_but_cannot_act(self):
        self.login()
        q = job(3, status='waiting_owner')
        self.seed([q], {q['id']: {'status': 'waiting_owner', 'question': 'Keep the old API?'}})
        _, page = self.req('/builds/' + q['id'])
        self.assertIn('Needs your answer', page); self.assertIn('passkey sign-in', page); self.assertNotIn('id="b-answer"', page)
        st, out = self.req('/api/builds/' + q['id'] + '/answers', {'request_id': 'r-00000001', 'question_id': 'q' * 12, 'text': 'yes'})
        self.assertEqual(st, 400); self.assertIn('passkey sign-in', out['error'])
        st, out = self.req('/api/builds/prepare', {'request_id': 'r-00000002', 'packet': 'demo'})
        self.assertIn('passkey sign-in', out['error'])

    def test_passkey_pages_need_this_origin_and_a_server_link(self):
        st, out, _ = self.public('enroll/begin', {}, origin=None)
        self.assertEqual(st, 403)
        st, out, _ = self.public('enroll/begin', {}, origin='https://evil.example')
        self.assertEqual(st, 403)
        st, out, _ = self.public('enroll/begin', {})
        self.assertEqual(st, 403); self.assertIn('enrollment link', out['error'])
        self.assertEqual(self.req('/passkey/enroll/' + 'x' * 43)[0], 410)
        st, out, _ = self.public('signin/begin', {})
        self.assertEqual(st, 403, 'nothing to sign in with before enrollment')

    def test_enroll_sign_in_answer_note_cancel_through_the_plugin(self):
        key, codes = self.enroll()
        plugin = FakePlugin(self.dash, Path(self.tmp.name) / 'state'); self.addCleanup(plugin.close)
        # sign in again on a "second device" with the passkey
        self.cookie = None
        st, o, _ = self.public('signin/begin', {})
        cred, resp = key.get(o)
        st, out, headers = self.public('signin/finish', {'ceremony': o['ceremony'], 'credential_id': cred, 'response': resp})
        self.assertEqual(st, 200, out)
        self.cookie = http.cookies.SimpleCookie(headers['Set-Cookie'])[dashboard.COOKIE].value
        self.csrf_from()
        q = job(4, status='waiting_owner')
        self.seed([q], {q['id']: {'status': 'waiting_owner', 'question': 'Keep the old API?'}})
        _, page = self.req('/')
        self.assertIn('Needs your attention', page); self.assertIn('/builds/' + q['id'], page)
        _, page = self.req('/builds/' + q['id'])
        self.assertLess(page.index('Needs your answer'), page.index('<h2>Details</h2>'), 'the open question comes before the metadata')
        self.assertIn('id="b-answer"', page)
        st, out = self.req('/api/builds/' + q['id'] + '/answers', {'request_id': 'ans-0000001', 'question_id': 'x' * 12, 'text': 'yes'})
        self.assertEqual(st, 400); self.assertIn('newer question', out['error'])
        st, out = self.req('/api/builds/' + q['id'] + '/answers', {'request_id': 'ans-0000002', 'question_id': 'q' * 12, 'text': 'Yes, keep it.'})
        self.assertEqual(st, 200, out)
        st, again = self.req('/api/builds/' + q['id'] + '/answers', {'request_id': 'ans-0000002', 'question_id': 'q' * 12, 'text': 'Yes, keep it.'})
        self.assertEqual(again['message'], out['message'])
        self.assertEqual(len([a for a in plugin.seen if a['request_id'] == 'ans-0000002']), 1, 'a repeated click is one action')
        st, out = self.req('/api/builds/' + q['id'] + '/answers', {'request_id': 'ans-0000002', 'question_id': 'q' * 12, 'text': 'Something else'})
        self.assertEqual(st, 400, 'same request id, different body')
        self.req('/api/builds/' + q['id'] + '/notes', {'request_id': 'note-000001', 'text': 'Also the README.'})
        self.req('/api/builds/' + q['id'] + '/cancel', {'request_id': 'stop-000001', 'expected_status': 'waiting_owner'})
        kinds = [a['kind'] for a in plugin.seen]
        self.assertEqual(kinds, ['answers', 'answers', 'notes', 'cancel'])
        self.assertTrue(all(a['owner'] == {'principal': 'owner', 'method': 'passkey', 'cred_id': cred} for a in plugin.seen))

    def test_prepare_review_and_passkey_bound_approval(self):
        key, _ = self.enroll()
        plugin = FakePlugin(self.dash, Path(self.tmp.name) / 'state'); self.addCleanup(plugin.close)
        self.seed([job(5)], builders={'mac': {'label': 'Mac', 'seen_at': time.time() * 1000, 'repos': ['owner/demo'], 'contract': 2}})
        st, out = self.req('/api/builds/prepare', {'request_id': 'prep-0000001', 'packet': 'demo'})
        self.assertEqual(st, 200, out); self.assertTrue(out['go'].endswith('/builds/' + 'f' * 16))
        bid = 'f' * 16
        _, page = self.req('/builds/' + bid)
        for want in ('Review before it runs', 'owner/demo', 'cccccccccccc', 'dddddddddddddddd', 'Mac (online)', 'Approve and queue'):
            self.assertIn(want, page)
        st, out = self.req('/api/builds/%s/approve/begin' % bid, {'hash': 'd' * 16, 'base_commit': 'e' * 40})
        self.assertEqual(st, 400); self.assertIn('changed since this page loaded', out['error'])
        st, o = self.req('/api/builds/%s/approve/begin' % bid, {'hash': 'd' * 16, 'base_commit': C1})
        self.assertEqual(st, 200, o)
        cred, resp = key.get(o)
        st, out = self.req('/api/builds/%s/approve' % bid, {'request_id': 'appr-000001', 'ceremony': o['ceremony'], 'credential_id': cred, 'response': resp, 'hash': 'd' * 16, 'base_commit': C1})
        self.assertEqual(st, 200, out); self.assertEqual(out['status'], 'queued')
        appr = [a for a in plugin.seen if a['kind'] == 'approve']
        self.assertEqual(len(appr), 1)
        self.assertEqual(appr[0]['owner']['assertion'], {'build': bid, 'hash': 'd' * 16, 'base_commit': C1})
        st, out = self.req('/api/builds/%s/approve' % bid, {'request_id': 'appr-000002', 'ceremony': o['ceremony'], 'credential_id': cred, 'response': resp, 'hash': 'd' * 16, 'base_commit': C1})
        self.assertEqual(st, 400, 'the same passkey confirmation cannot be used twice')
        # a confirmation for one build cannot approve another
        st, o2 = self.req('/api/builds/%s/approve/begin' % bid, {'hash': 'd' * 16, 'base_commit': C1})
        cred, resp = key.get(o2)
        st, out = self.req('/api/builds/%s/approve' % ('a' * 16), {'request_id': 'appr-000003', 'ceremony': o2['ceremony'], 'credential_id': cred, 'response': resp, 'hash': 'd' * 16, 'base_commit': C1})
        self.assertEqual(st, 400); self.assertIn('different build', out['error'])

    def test_the_review_lists_the_reference_files_the_approval_covers(self):
        """0.3.11: files the owner sent in the chat go along with a build; the review page names each one and its size."""
        self.enroll()
        nj = job(7, status='pending', hash='d' * 16, expiresAt=int(time.time() * 1000) + 1800000)
        nj['plan'].update(base_commit=C1, references=[{'id': 'lib_0123456789ab', 'name': 'site <b>.zip', 'bytes': 5 * 1048576, 'sha256': 'a' * 64},
                                                        {'id': 'lib_ffffffffffff', 'name': 'notes.md', 'bytes': 27, 'sha256': 'b' * 64}])
        plain = job(8, status='pending', hash='e' * 16, expiresAt=int(time.time() * 1000) + 1800000)
        plain['plan']['base_commit'] = C1
        self.seed([nj, plain], builders={'mac': {'label': 'Mac', 'seen_at': time.time() * 1000, 'repos': ['owner/demo'], 'contract': 2}})
        _, page = self.req('/builds/' + nj['id'])
        for want in ('<h3>Reference files</h3>', 'Your approval covers exactly these files.', 'site &lt;b&gt;.zip', '(5.0 MB)', 'notes.md', '(27 bytes)'):
            self.assertIn(want, page)
        self.assertNotIn('a' * 64, page, 'the fingerprint is in the plan digest, not on the page')
        _, other = self.req('/builds/' + plain['id'])
        self.assertNotIn('Reference files', other)

    def test_the_review_says_what_the_plan_needs_and_which_builder_has_it(self):
        """0.3.12: a plan that needs a browser says so before it is approved."""
        self.enroll()
        jobs = [job(n, status='pending', hash=h * 16, expiresAt=int(time.time() * 1000) + 1800000) for n, h in ((7, 'd'), (8, 'e'))]
        for j in jobs:
            j['plan']['base_commit'] = C1
        jobs[0]['plan']['needs'] = ['browser']
        box = {'label': 'Workbench', 'seen_at': time.time() * 1000, 'repos': ['owner/demo'], 'contract': 3, 'features': {'references': '', 'browser': 'Chrome <151> · Playwright 1.64.1'}}
        self.seed(jobs, builders={'workbench': box})
        self.assertIn('<b>Needs</b><span>a browser: Workbench has Chrome &lt;151&gt; · Playwright 1.64.1</span>', self.req('/builds/' + jobs[0]['id'])[1])
        self.assertNotIn('<b>Needs</b>', self.req('/builds/' + jobs[1]['id'])[1])
        for features in (None, {}, [], {'browser': 7}):
            self.seed(jobs, builders={'workbench': dict(box, features=features)})
            self.assertIn('a browser: no builder that allows this repository has one now, so it waits', self.req('/builds/' + jobs[0]['id'])[1])

    def test_recovery_code_only_adds_a_passkey(self):
        key, codes = self.enroll()
        self.cookie = None
        st, out, headers = self.public('recover', {'code': codes[0]})
        self.assertEqual(st, 200, out)
        self.cookie = http.cookies.SimpleCookie(headers['Set-Cookie'])[dashboard.COOKIE].value
        st, _, h = self.req('/builds', raw=True)
        self.assertEqual(st, 303); self.assertTrue(h['Location'].endswith('/passkey/add'))
        self.assertEqual(self.req('/passkey/add')[0], 200)
        st, out = self.req('/api/builds/prepare', {'request_id': 'r-00000009', 'packet': 'demo'}, headers={'X-Procurator-CSRF': 'x'})
        self.assertEqual(st, 403)
        st, o, _ = self.public('enroll/begin', {})
        self.assertEqual(st, 200, o)

    def test_revoking_a_passkey_signs_out_its_sessions(self):
        key, _ = self.enroll()
        self.assertEqual(self.req('/')[0], 200)
        self.dash.passkeys.revoke(W.b64u(key.cred))
        self.assertEqual(self.req('/')[0], 401)


class Channel(unittest.TestCase):
    def test_unpicked_action_is_answered_not_run_late(self):
        import tempfile
        from test_webauthn import FakeSessions
        from build_actions import BuildActions
        tmp = tempfile.TemporaryDirectory(); self.addCleanup(tmp.cleanup)
        s = FakeSessions(str(Path(tmp.name) / 'x.sqlite3'))
        t = [1000.0]
        ba = BuildActions(s, now=lambda: t[0])
        ba.submit('notes', {'id': 'a' * 16, 'text': 'hi'}, {'principal': 'owner'}, 'req-000001')
        self.assertEqual(ba.receipt('req-000001'), {'pending': True, 'request_id': 'req-000001'})
        t[0] += 121
        self.assertTrue(ba.receipt('req-000001')['not_run'])
        self.assertEqual(ba.wait(0)['actions'], [], 'a late plugin never gets it')
        with self.assertRaises(PermissionError):
            ba.submit('notes', {}, {'principal': 'model'}, 'req-000002')
        with self.assertRaises(ValueError):
            ba.submit('merge', {}, {'principal': 'owner'}, 'req-000003')
        with self.assertRaises(ValueError):
            ba.call('build_actions_wait', {}, False)


if __name__ == '__main__':
    unittest.main()


class Audit0441(unittest.TestCase):
    """0.44.1: the dashboard frontend audit's server-side fixes (the browser behaviour is in browser_tests/)."""
    setUp = TD.Tests.setUp
    req = TD.Tests.req
    login = TD.Tests.login

    def test_signed_out_pages_link_to_passkey_sign_in_and_come_back(self):
        status, page = self.req('/builds/' + 'a' * 16)
        self.assertEqual(status, 401)
        self.assertIn('<a href="%s/signin?next=/builds/%s"' % (dashboard.ROOT, 'a' * 16), page)
        status, out = self.req('/api/builds')
        self.assertEqual((status, out['signed_out']), (401, True))
        import dashboard_passkeys as DP
        for good in ('/', '/settings', '/builds/' + 'a' * 16, '/packets/demo'):
            self.assertEqual(DP.safe_next(good), good)
        for bad in ('https://evil.example/', '//evil.example', '/api/builds', '/logout', '/../x', '/settings?x=1', 'settings', '/passkey/add'):
            self.assertEqual(DP.safe_next(bad), '/', bad)
        _, page = self.req('/signin?next=/settings')
        self.assertIn('data-next="/settings"', page)
        _, page = self.req('/signin?next=https://evil.example/')
        self.assertIn('data-next="/"', page)

    def test_telegram_link_sign_in_accepts_a_null_origin_but_not_another_site(self):
        link = self.b.call('dashboard_link', {'return_link': True}, True)['link']
        token = link.rsplit('/', 1)[1]
        self.assertEqual(self.req('/login/' + token, raw=True, method='POST', headers={'Origin': 'https://evil.example', 'Content-Length': '0'})[0], 403)
        self.assertEqual(self.req('/login/' + token, raw=True, method='POST', headers={'Origin': 'null', 'Content-Length': '0'})[0], 303,
                         'Chrome sends Origin: null from this no-referrer page')

    def test_pages_name_themselves_mark_the_current_section_and_allow_style_attributes(self):
        self.login()
        status, page, headers = self.req('/settings', raw=True)
        self.assertIn('<title>Settings · PROCURATOR</title>', page)
        self.assertIn('class="on" aria-current="page">Settings</a>', page)
        self.assertIn('<a class="skip" href="#main">', page)
        self.assertIn('<span aria-current="page">Settings</span>', page, 'the compact menu names the section')
        self.assertIn('id="msg" class="msg" role="status"', page)
        self.assertIn("style-src-attr 'unsafe-inline'", headers['Content-Security-Policy'])
        self.assertIn("script-src 'nonce-", headers['Content-Security-Policy'])
        self.assertLess(page.index('Dashboard devices'), page.index('Sign-in and passkeys'))
        self.assertIn('aria-label="Daily budget in dollars"', page)
        self.assertIn('Pause packet work (quiet mode)', page)

    def test_new_build_opens_a_coding_compose_and_overview_carries_the_inbox(self):
        self.login()
        _, page = self.req('/compose?coding=1')
        self.assertIn('<h2>New build</h2>', page); self.assertIn('<label for="c-seed">Repository and change</label>', page)
        _, page = self.req('/compose')
        self.assertIn('<h2>New packet</h2>', page)
        _, out = self.req('/api/overview')
        self.assertIn('id="attention"', out['attention_html'])
        _, page = self.req('/')
        self.assertIn('id="att-age"', page)



class X020(unittest.TestCase):
    """PROCURATOR-X 0.2.0: the master run card and the workbench terminal's gate."""
    setUp = TD.Tests.setUp
    req = TD.Tests.req
    login = TD.Tests.login
    seed, csrf_from, public, enroll = Builds.seed, Builds.csrf_from, Builds.public, Builds.enroll

    def test_master_run_card_shows_the_box_state_and_hides_orchestrator_traffic(self):
        self.login()
        m = job(7, status='running')
        m['plan'].update({'kind': 'master', 'title': 'Greet in Spanish'})
        state = 'MASTER-STATE ' + json.dumps({'v': 1, 'ph': 'cycles', 'c': 4, 'k': 3, 'x': 1, 'cp': 0, 'gp': [1, 2], 'sl': int(time.time()) + 3600,
                                             'why': 'quiet hours (22:00-06:00)', 'am': 42.5, 'ab': 150, 'o': [['o1', 'd', 0, 'Say hola'], ['o2', 'p', 3, 'Add <b>bye</b>']]})
        self.seed([m], {m['id']: {'status': 'running', 'summary': state}})
        st = Path(self.tmp.name) / 'state' / 'procurator-build' / 'progress'
        st.mkdir(parents=True, exist_ok=True)
        (st / (m['id'] + '.jsonl')).write_text('\n'.join(json.dumps(e) for e in [
            {'t': 'result', 'text': 'Cycle 3 (o1): kept, objective done.', 'name': 'master:cycle', 'at': 1795000000000},
            {'t': 'info', 'text': '{"r":"aaaa0001","k":"review"}', 'name': 'master:need', 'at': 1795000000001},
            {'t': 'info', 'text': 'aaaa0001:1/1:diff --git SECRET-LOOKING-DIFF', 'name': 'master:data', 'at': 1795000000002}]) + '\n')
        _, page = self.req('/builds/' + m['id'])
        self.assertIn('<h2 id="m-h">Master run</h2>', page); self.assertIn('4 (3 kept, 1 discarded)', page); self.assertIn('1 of 2 pass', page)
        self.assertIn('42.5 of 150 min of agent time', page); self.assertIn('Sleeping until', page); self.assertIn('quiet hours', page)
        self.assertIn('Add &lt;b&gt;bye&lt;/b&gt;', page, 'titles from the box are escaped')
        self.assertIn('Cycle 3 (o1): kept, objective done.', page)
        self.assertNotIn('SECRET-LOOKING-DIFF', page); self.assertNotIn('MASTER-STATE', page)
        self.assertIn('<h2 class="inline">Master run ', page)
        _, out = self.req('/api/builds/' + m['id'])
        self.assertEqual(out['build']['master']['checks_total'], 2); self.assertEqual(out['build']['kind'], 'master'); self.assertEqual(out['build']['summary'], '')

    def test_the_master_run_card_says_what_it_is_doing_now(self):
        """0.3.12 (builder 1.8.8): the words of the box's own `master status`."""
        self.login()
        m = job(7, status='running')
        m['plan'].update({'kind': 'master', 'title': 'Greet in Spanish'})
        base = {'v': 1, 'ph': 'cycles', 'c': 13, 'gp': [10, 10], 'o': []}
        now = int(time.time())

        def page(status='running', **extra):
            m['status'] = status
            self.seed([m], {m['id']: {'status': status, 'question': 'Which one?', 'summary': 'MASTER-STATE ' + json.dumps(dict(base, **extra))}})
            return self.req('/builds/' + m['id'])[1]
        act = {'k': 'agent', 's': now - 330, 'n': 14, 'o': 'o9', 'm': 35}
        self.assertIn('<b>Now</b><span>Claude Code is working on o9 (cycle 14), 5 min of at most 35</span><b>Phase</b>', page(nw=act))
        self.assertIn('<b>Now</b><span>running the tests, less than a minute</span>', page(nw={'k': 'tests', 's': now}))
        for quiet in (page(), page(nw=act, sl=now + 3600, why='quiet hours'), page('waiting_owner', nw=act), page('done', nw=act), page(nw={'k': '<b>', 's': now}), page(nw=[1]), page(nw={'k': 'agent', 's': 'x'})):
            self.assertNotIn('<b>Now</b>', quiet)
        import dashboard_builds, sys as _sys
        builder = Path(__file__).resolve().parents[1] / 'builder'
        if (builder / 'master.py').exists():
            _sys.path.insert(0, str(builder))
            import master
            t = {'n': 3, 'o': 'o9', 's': now}
            self.assertEqual({k: dashboard_builds.BuildViews.doing(dict(t, k=k))['text'] + ', less than a minute' for k in dashboard_builds.BuildViews.NOW}, {k: master.now_words(dict(t, k=k), now) for k in master.NOW})

    def test_every_x_page_opens_with_x_own_mark_and_its_name(self):
        self.login()
        self.seed([job(1)])
        import dashboard_builds as DB
        word = 'PROCURATOR-<span class="x-red" style="color:%s">X</span>' % DB.X_RED
        title = 'Build number 1'
        for path, h1 in (('/builds', 'Builds'), ('/builds/' + job(1)['id'], title), ('/builds/projects/none', 'none')):
            _, page = self.req(path)
            self.assertEqual(page.count('id="x-brand"'), 1, path)
            self.assertEqual(page.count('class="pagehead"'), 1, "core 0.58.9 leaves its own heading out")
            main = page[page.index('<main'):]
            head = main[main.index('<div class="pagehead" id="x-brand"'):main.index('</h1>') + 5]
            self.assertNotIn('<section', main[:main.index('id="x-brand"')], 'above the first card')
            self.assertIn(word, head, path)
            self.assertIn('<svg class="x-mark" viewBox="223 223 577 577"', head, path)
            self.assertIn('aria-hidden="true"', head, 'the mark is decoration; the wordmark beside it is the name')
            self.assertEqual(head.count('fill="currentColor"'), 2, 'the octagons follow the page colour, light or dark')
            self.assertNotIn('<img', head, 'inline, so the dashboard loads nothing from elsewhere')
            self.assertTrue(head.endswith('>%s</h1>' % h1), head[-80:])
            self.assertEqual(page.count('<h1'), 1, path)
        _, page = self.req('/builds')
        self.assertIn('<b>%s · Preview 1.</b>' % word, page, 'the preview note names X with the same wordmark')
        _, page = self.req('/settings')
        self.assertNotIn('id="x-brand"', page, "Core's own pages keep Core's name")
        self.assertNotIn('x-mark', page)

    def test_a_title_in_the_heading_is_text(self):
        import dashboard_builds as DB
        self.assertIn('&lt;b&gt;bye', DB.x_head('<b>bye'))
        self.assertNotIn('<b>bye', DB.x_head('x', '<b>bye'))

    def test_workbench_terminal_is_off_by_default_and_needs_a_passkey_session(self):
        flag = Path(self.tmp.name) / 'state' / 'procurator-build' / 'terminal.json'
        self.login()
        self.seed([job(1)])
        st, _ = self.req('/api/x/terminal-auth')
        self.assertEqual(st, 404, 'off by default')
        _, page = self.req('/builds')
        self.assertNotIn('Workbench terminal', page)
        # X 0.3.0 Preview 1: what is off is said once, at the top of the Builds tab
        self.assertIn('id="x-preview"', page)
        self.assertEqual(page.count('Not available in this preview'), 1)
        for words in ('the lab (X-LAB', 'parallel builders', 'multi-repository publishing', 'experiments', 'team schedules', 'model-designed scenarios'):
            self.assertIn(words, page)
        flag.write_text(json.dumps({'on': True, 'until': 0}))
        st, _ = self.req('/api/x/terminal-auth')
        self.assertEqual(st, 404, 'a Telegram session never opens the terminal')
        _, page = self.req('/builds')
        self.assertIn('Workbench terminal', page); self.assertIn('href="/assistant/x-terminal/"', page)
        self.cookie = None
        st, _ = self.req('/api/x/terminal-auth')
        self.assertNotEqual(st, 200, 'no session, no terminal')
        self.enroll()
        st, out = self.req('/api/x/terminal-auth')
        self.assertEqual(st, 200, out); self.assertEqual(out['terminal'], 'allowed')
        flag.write_text(json.dumps({'on': True, 'until': int(time.time()) - 5}))
        st, _ = self.req('/api/x/terminal-auth')
        self.assertEqual(st, 404, 'past its end the setting is off')
        flag.write_text(json.dumps({'on': 'yes'}))
        self.assertEqual(self.req('/api/x/terminal-auth')[0], 404, 'only a real true turns it on')
