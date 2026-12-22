"""v0.4.0 MA-05 (X side): PROCURATOR-X's conversations on Core's dashboard, through the real dashboard over HTTP.

  * the Builds page offers "Talk to PROCURATOR-X" and, on a Master Run that has a conversation, "Open agent"; nothing while
    conversations are off, and no "Open agent" for a plain build or a run that has no conversation (a page never makes one);
  * a run's conversation shows its header from x.run_context, the same evidence its agent sees: repository, state, whether
    the builder is working, the last report, the checks as the builder reported them;
  * writing to it needs the session's CSRF token and a signed-in session; a run's page is never created by visiting it;
  * the header's words are in Spanish on a Spanish server.
Needs Core (the with-core lane lays X over it). Every record is synthetic."""
import json
import re
import time
import unittest
from pathlib import Path

import dashboard
import test_dashboard as TD

try:
    import conversations as C
except ImportError:                       # X alone: Core's conversations are not here
    C = None


def job(i, **kw):
    return {'id': '%016x' % (0xb000000000000000 + i), 'status': 'running', 'createdAt': int(time.time() * 1000) - 600000,
            'plan': {'repo': 'example/atlas', 'base': 'main', 'agent': 'claude', 'title': 'Atlas installer %d' % i, 'goal': 'Ship it.',
                     'acceptance': [], 'paths': [], 'max_minutes': 30}, **kw}


@unittest.skipUnless(C is not None and hasattr(C.Conversations, 'post'), 'needs Core with dashboard conversations (v0.4.0 MA-05)')
class XConversations(unittest.TestCase):
    setUp_core = TD.Tests.setUp
    req = TD.Tests.req
    login = TD.Tests.login

    def setUp(self):
        self.setUp_core()
        self.root = Path(self.tmp.name)
        conv = self.b.conversations
        conv.provider_env.update(gateway_state=str(self.root / 'state'), state=str(self.root))

    def on(self):
        self.b.conversations.features.set('conversations', True)
        self.b.conversations.features.set('shared_recall', True)

    def seed(self, jobs, reports=None):
        st = self.root / 'state' / 'procurator-build'
        (st / 'reports').mkdir(parents=True, exist_ok=True)
        (st / 'jobs.json').write_text(json.dumps({'jobs': jobs}))
        for jid, r in (reports or {}).items():
            (st / 'reports' / (jid + '.json')).write_text(json.dumps(r))

    def master(self, i, **kw):
        m = job(i, **kw)
        m['plan']['kind'] = 'master'
        return m

    def state(self, checks=(1, 2)):
        return 'MASTER-STATE ' + json.dumps({'v': 1, 'ph': 'cycles', 'c': 2, 'k': 1, 'x': 1, 'cp': 0, 'gp': list(checks), 'am': 10, 'ab': 150,
                                             'o': [['o1', 'p', 1, 'Sign the Windows installer']]})

    def test_nothing_while_conversations_are_off(self):
        self.login()
        m = self.master(1)
        self.seed([m], {m['id']: {'status': 'running', 'summary': self.state(), 'updated_at': int(time.time() * 1000)}})
        _, page = self.req('/builds')
        self.assertNotIn('Talk to PROCURATOR-X', page)
        self.assertNotIn('Open agent', page)
        _, page = self.req('/conversations')
        self.assertIn('Conversations are off on this server', page)

    def test_builds_offer_x_and_open_agent_only_where_there_is_a_conversation(self):
        self.login()
        self.on()
        m, plain, other = self.master(2), job(3), self.master(4)
        self.seed([m, plain, other], {x['id']: {'status': 'running', 'summary': self.state(), 'updated_at': int(time.time() * 1000)} for x in (m, plain, other)})
        conv = self.b.conversations
        conv.ensure_thread(conv.box_owner, 'run', m['id'], project='atlas', title=m['plan']['title'])
        _, page = self.req('/builds')
        self.assertIn('Talk to PROCURATOR-X', page)
        self.assertEqual(page.count('Open agent'), 1)
        self.assertIn('/conversations/run/' + m['id'], page)
        self.assertNotIn('/conversations/run/' + other['id'], page, 'a run with no conversation gets no link')
        _, one = self.req('/builds/' + m['id'])
        self.assertIn('/conversations/run/' + m['id'], one)
        _, two = self.req('/builds/' + other['id'])
        self.assertNotIn('Open agent', two)
        self.assertIn(('conversations', 'Conversations'), dashboard.TABS)
        status, page = self.req('/conversations/run/' + other['id'])
        self.assertIn('A Master Run gets one when you approve it', page)
        self.assertIsNone(conv.find_thread(conv.box_owner, 'run', other['id']), 'visiting a run page makes no conversation')

    def test_the_run_header_is_what_its_agent_sees(self):
        self.login()
        self.on()
        m = self.master(5)
        self.seed([m], {m['id']: {'status': 'running', 'summary': self.state((1, 2)), 'updated_at': int(time.time() * 1000)}})
        conv = self.b.conversations
        conv.ensure_thread(conv.box_owner, 'run', m['id'], project='atlas', title=m['plan']['title'])
        _, page = self.req('/conversations/run/' + m['id'])
        for want in ('Conversation with Run Atlas installer 5', '<dt>Repository</dt><dd>example/atlas</dd>', '<dt>State</dt><dd>running</dd>',
                     '<dt>Builder</dt><dd>working</dd>', '1 of 2 pass, as the builder reported', '<dt>Last report</dt>',
                     'href="%s/builds/%s"' % (dashboard.ROOT, m['id'])):
            self.assertIn(want, page)
        _, xpage = self.req('/conversations/x')
        self.assertIn('1 active, 0 waiting for you', xpage)

    def test_writing_needs_the_session_and_its_csrf_token(self):
        self.login()
        self.on()
        conv = self.b.conversations
        t = conv.ensure_thread(conv.box_owner, 'x', title='PROCURATOR-X')
        csrf, self.csrf = self.csrf, 'wrong'
        status, out = self.req('/api/conversations/%s/post' % t['id'], {'text': 'Status?', 'request_id': 'req-x0000000001'})
        self.assertEqual(status, 403)
        self.csrf = csrf
        status, out = self.req('/api/conversations/%s/post' % t['id'], {'text': 'Status?', 'request_id': 'req-x0000000001'})
        self.assertEqual((status, out['state']), (200, 'queued'))
        status, out = self.req('/api/conversations/' + t['id'] + '?after=0')
        self.assertEqual([u['body'] for u in out['turns']], ['Status?'])
        self.cookie = None
        status, out = self.req('/api/conversations/%s/post' % t['id'], {'text': 'Again', 'request_id': 'req-x0000000002'})
        self.assertEqual(status, 401)
        self.assertEqual(len(conv.recent(conv.box_owner, t['id'])), 1)

    def test_the_header_in_spanish(self):
        import page_i18n as P
        self.on()
        m = self.master(6, status='waiting_owner')
        self.seed([m], {m['id']: {'status': 'waiting_owner', 'question': 'Sign the Windows build now?', 'summary': self.state((0, 2)),
                                  'updated_at': int(time.time() * 1000) - 3600 * 1000}})
        conv = self.b.conversations
        t = conv.ensure_thread(conv.box_owner, 'run', m['id'], project='atlas', title=m['plan']['title'])
        html = self.dash.x_conversation_header(dict(t))
        es = P.page(html, 'es')
        for word in ('Repository', 'State', 'Builder', 'Last report', 'Open question', 'waiting for your answer', 'not working now', 'delayed'):
            self.assertNotIn('>%s<' % word, es, word)
        self.assertIn('Sign the Windows build now?', es, "the builder's question is data")
        self.assertIn('0 de 2', es)
        xh = P.page(self.dash.x_conversation_header({'role': 'x', 'id': 'x'}), 'es')
        self.assertNotIn('waiting for you', xh)


if __name__ == '__main__':
    unittest.main()
