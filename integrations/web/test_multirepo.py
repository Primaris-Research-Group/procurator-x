"""X-LAB packet 11: multi-repository changes and linked draft PRs. Two synthetic repositories (an API and its consumer) and
a mocked Git host. Nothing is pushed or published anywhere real, and nothing is merged."""
import ast
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import coordinator as C
import multirepo as M
import project_store as PS

DATE = '2027-01-06T12:00:00+0000'
CONTRACT = {'operations': {'addItem': {'fields': ['sku', 'qty', 'request_id']}, 'removeItem': {'fields': ['sku']}}}
EXPECTS = {'uses': {'addItem': ['sku', 'qty', 'request_id'], 'removeItem': ['sku']}}


class FakeHost:
    """A mocked Git host: credentials scoped to repositories, draft PRs, optional failures. It has a merge operation so a
    test can prove nobody calls it, and a scope request so a test can prove nobody asks for more."""

    def __init__(self, scopes):
        self.scopes, self.prs, self.branches, self.calls, self.fail = scopes, {}, {}, [], {}

    def _ok(self, token, repo, op):
        self.calls.append((op, token, repo))
        if repo not in self.scopes.get(token, ()):
            raise M.NoAccess('%s cannot reach %s' % (token[:6], repo))
        n = self.fail.get((op, repo), 0)
        if n:
            self.fail[(op, repo)] = n - 1
            raise M.HostError('%s on %s: 502 from the host' % (op, repo))

    def can_access(self, token, repo):
        self.calls.append(('can_access', token, repo))
        return repo in self.scopes.get(token, ())

    def push(self, token, repo, branch, sha):
        self._ok(token, repo, 'push')
        self.branches[(repo, branch)] = sha

    def find_pr(self, token, repo, head):
        self._ok(token, repo, 'find_pr')
        return next((p for p in self.prs.get(repo, []) if p['head'] == head and p['state'] == 'open'), None)

    def create_pr(self, token, repo, head, base, title, body, draft):
        self._ok(token, repo, 'create_pr')
        n = sum(len(v) for v in self.prs.values()) + 1
        pr = {'number': n, 'url': 'https://git.example.com/%s/pull/%d' % (repo, n), 'head': head, 'base': base, 'title': title,
              'body': body, 'draft': draft, 'state': 'open'}
        self.prs.setdefault(repo, []).append(pr)
        if self.fail.get(('after_create', repo)):
            self.fail[('after_create', repo)] -= 1
            raise M.HostError('the host timed out after creating the PR')
        return pr

    def update_pr(self, token, repo, number, body):
        self._ok(token, repo, 'update_pr')
        next(p for p in self.prs[repo] if p['number'] == number)['body'] = body

    def merge(self, *a, **k):
        self.calls.append(('merge',) + a)
        raise AssertionError('nothing may merge')

    def request_scope(self, *a, **k):
        self.calls.append(('request_scope',) + a)
        raise AssertionError('nothing may ask for a broader credential')


def make_repo(root, name, files):
    d = os.path.join(root, name)
    os.makedirs(d)
    g = C.Git(d, date=DATE)
    g.run('init', '-q', '-b', 'main')
    for p, text in files.items():
        Path(d, p).parent.mkdir(parents=True, exist_ok=True)
        Path(d, p).write_text(text)
    g.run('add', '-A')
    g.run('commit', '-qm', 'base')
    return g


def commit(g, files, branch='change', msg='change'):
    if not g.head('refs/heads/' + branch):
        g.run('branch', branch, 'main')
    wt = g.repo + '-wt-' + branch.replace('/', '-')
    if not os.path.isdir(wt):
        g.worktree(wt, branch, 'refs/heads/' + branch)
    for p, text in files.items():
        Path(wt, p).parent.mkdir(parents=True, exist_ok=True)
        if text is None:
            os.remove(os.path.join(wt, p))
        else:
            Path(wt, p).write_text(text)
    g.run('add', '-A', cwd=wt)
    g.run('commit', '-qm', msg, cwd=wt)
    return g.run('rev-parse', 'HEAD', cwd=wt)


def suites(repo, sha):
    return {'passed': True, 'reasons': []}


class Base(unittest.TestCase):
    def setUp(self):
        self.td = tempfile.TemporaryDirectory()
        self.root = self.td.name
        self.api = make_repo(self.root, 'api', {'api/contract.json': json.dumps(CONTRACT), 'README.md': 'api\n'})
        self.web = make_repo(self.root, 'web', {'web/expects.json': json.dumps(EXPECTS), 'web/page.html': '<p>cart</p>\n'})
        self.gits = {'api': self.api, 'web': self.web}
        self.plan = {'goal': 'g', 'repos': {
            'api': {'remote': 'example-org/cart-api', 'base': 'main', 'pin': self.api.head('refs/heads/main'), 'paths': ['api/'],
                    'provides': {'cart-api@1': 'api/contract.json'}, 'tasks': ['api-1']},
            'web': {'remote': 'example-org/cart-web', 'base': 'main', 'pin': self.web.head('refs/heads/main'), 'paths': ['web/'],
                    'consumes': {'cart-api@1': {'check': 'fields-subset', 'expects': 'web/expects.json'}}, 'tasks': ['web-1']}}}
        self.host = FakeHost({'tok-both': {'example-org/cart-api', 'example-org/cart-web'}, 'tok-api': {'example-org/cart-api'}})

    def tearDown(self):
        self.td.cleanup()

    def compatible(self):
        extra = json.loads(json.dumps(CONTRACT))
        extra['operations']['addItem']['fields'].append('note')
        return {'api': commit(self.api, {'api/contract.json': json.dumps(extra)}), 'web': commit(self.web, {'web/page.html': '<p>cart, with notes</p>\n'})}

    def publisher(self, token='tok-both'):
        return M.Publisher(self.host, token, os.path.join(self.root, 'ops.sqlite3'))


class Manifest(Base):
    def test_an_incompatible_consumer_blocks_verification_though_every_suite_passes(self):
        renamed = json.loads(json.dumps(CONTRACT))
        renamed['operations']['addItem']['fields'] = ['sku', 'qty', 'idempotency_key']
        cands = {'api': commit(self.api, {'api/contract.json': json.dumps(renamed)}), 'web': commit(self.web, {'web/page.html': '<p>new</p>\n'})}
        m = M.build_manifest(self.plan, cands, self.gits, suites)
        self.assertTrue(all(r['suite']['passed'] for r in m['repos'].values()), 'each repository\'s own suite passes')
        self.assertEqual(m['verdict'], 'NEEDS_CHANGES')
        self.assertEqual(m['contracts'][0]['result'], {'passed': False, 'reasons': ['addItem.request_id is gone']})
        self.assertIn('web is incompatible with api', m['reasons'][0][1])
        with self.assertRaisesRegex(M.MultiRepoError, 'Only a verified manifest'):
            self.publisher().publish(m)
        self.assertEqual(self.host.prs, {})

    def test_a_compatible_change_is_verified_and_the_manifest_binds_every_part(self):
        cands = self.compatible()
        m = M.build_manifest(self.plan, cands, self.gits, suites)
        self.assertEqual((m['verdict'], m['merge_order']), ('VERIFIED', ['api', 'web']))
        c = m['contracts'][0]
        self.assertEqual((c['provider_sha'], c['consumer_sha'], c['provider_artifact']),
                         (cands['api'], cands['web'], m['repos']['api']['artifacts']['cart-api@1']['digest']))
        self.assertEqual(m['repos']['api']['changed'], ['api/contract.json'])
        self.assertEqual(M.build_manifest(self.plan, cands, self.gits, suites)['digest'], m['digest'], 'deterministic')

    def test_scopes_pins_and_suites(self):
        good = self.compatible()
        out = commit(self.api, {'README.md': 'changed outside api/\n'}, branch='outside')
        m = M.build_manifest(self.plan, dict(good, api=out), self.gits, suites)
        self.assertEqual(m['verdict'], 'NEEDS_CHANGES')
        self.assertIn('outside its path scope: README.md', ' '.join(r[1] for r in m['reasons']))
        orphan = self.api.run('commit-tree', self.api.tree('main'), '-m', 'not on the pin')
        m = M.build_manifest(self.plan, dict(good, api=orphan), self.gits, suites)
        self.assertIn('not built on the pinned base', ' '.join(r[1] for r in m['reasons']))
        m = M.build_manifest(self.plan, good, self.gits, lambda repo, sha: {'passed': repo != 'web', 'reasons': ['1 test fails']})
        self.assertEqual(m['verdict'], 'NEEDS_CHANGES')
        m = M.build_manifest(self.plan, {'api': good['api']}, self.gits, suites)
        self.assertEqual(m['verdict'], 'BLOCKED')

    def test_a_moved_head_invalidates_dependent_evidence(self):
        cands = self.compatible()
        m = M.build_manifest(self.plan, cands, self.gits, suites)
        moved = commit(self.api, {'api/extra.txt': 'more\n'}, msg='more')
        cur = M.check_current(m, {'api': moved, 'web': cands['web']}, {'api': m['repos']['api']['pin'], 'web': m['repos']['web']['pin']})
        self.assertFalse(cur['current'])
        self.assertEqual([s.get('repo') or s.get('contract') for s in cur['stale']], ['api', 'cart-api@1'], 'the consumer check that used api is stale too')
        with self.assertRaisesRegex(M.MultiRepoError, 'stale'):
            self.publisher().publish(m, heads={'api': moved, 'web': cands['web']})
        cur = M.check_current(m, cands, {'api': moved, 'web': m['repos']['web']['pin']})
        self.assertIn('re-pin, re-verify and approve again', cur['stale'][0]['why'])

    def test_producers_merge_before_consumers_whatever_their_names(self):
        plan = {'goal': 'g', 'repos': {'zapi': self.plan['repos']['api'], 'app': self.plan['repos']['web'],
                                       'lone': dict(self.plan['repos']['web'], consumes={}, remote='example-org/lone')}}
        self.assertEqual(M.merge_order(plan), ['lone', 'zapi', 'app'])

    def test_plans_are_checked(self):
        bad = json.loads(json.dumps(self.plan))
        bad['repos']['web']['consumes'] = {'cart-api@2': {'check': 'fields-subset', 'expects': 'x'}}
        with self.assertRaisesRegex(M.MultiRepoError, 'no repository provides'):
            M.check_plan(bad)
        cyc = json.loads(json.dumps(self.plan))
        cyc['repos']['web']['provides'] = {'web-ui@1': 'web/page.html'}
        cyc['repos']['api']['consumes'] = {'web-ui@1': {'check': 'fields-subset', 'expects': 'api/contract.json'}}
        with self.assertRaisesRegex(M.MultiRepoError, 'cycle'):
            M.check_plan(cyc)
        pin = json.loads(json.dumps(self.plan))
        pin['repos']['api']['pin'] = 'main'
        with self.assertRaisesRegex(M.MultiRepoError, '40-hex pin'):
            M.check_plan(pin)
        own = json.loads(json.dumps(self.plan))
        own['repos']['api']['consumes'] = {'cart-api@1': {'check': 'fields-subset', 'expects': 'x'}}
        with self.assertRaisesRegex(M.MultiRepoError, 'its own contract'):
            M.check_plan(own)


class Publishing(Base):
    def test_linked_draft_prs_in_merge_order_with_rollback_and_no_merge(self):
        m = M.build_manifest(self.plan, self.compatible(), self.gits, suites)
        d = self.publisher().publish(m)
        self.assertTrue(d['complete'], d)
        self.assertEqual([p['repo'] for p in d['published']], ['api', 'web'])
        prs = [self.host.prs['example-org/cart-api'][0], self.host.prs['example-org/cart-web'][0]]
        self.assertTrue(all(p['draft'] for p in prs))
        for p in prs:
            self.assertIn(prs[0]['url'], p['body'])
            self.assertIn(prs[1]['url'], p['body'])
            self.assertIn('Rollback, in reverse order', p['body'])
            self.assertIn('nothing is merged automatically', p['body'])
        self.assertLess(prs[0]['body'].index('cart-api'), prs[0]['body'].index('cart-web'), 'the producer merges first')
        self.assertNotIn('merge', [c[0] for c in self.host.calls])
        self.assertEqual(self.publisher().publish(m)['published'], d['published'], 'publishing again repeats nothing')
        self.assertEqual(sum(1 for c in self.host.calls if c[0] == 'create_pr'), 2)

    def test_a_failed_second_publication_retries_without_duplicating_the_first(self):
        m = M.build_manifest(self.plan, self.compatible(), self.gits, suites)
        self.host.fail[('create_pr', 'example-org/cart-web')] = 1
        d = self.publisher().publish(m)
        self.assertFalse(d['complete'])
        self.assertEqual([p['repo'] for p in d['published']], ['api'])
        self.assertEqual([(r['repo'], r['step']) for r in d['remaining']], [('api', 'link'), ('web', 'draft-pr')], 'links wait until every PR exists')
        self.assertIn('publish again to retry this step only', d['remaining'][1]['why'])
        self.assertEqual(d['reversal'][0], 'Nothing was merged.')
        self.assertIn(d['published'][0]['pr'], d['reversal'][1])
        d = self.publisher().publish(m)
        self.assertTrue(d['complete'], d)
        self.assertEqual(len(self.host.prs['example-org/cart-api']), 1, 'the first PR was not opened again')
        self.assertEqual(len(self.host.prs['example-org/cart-web']), 1)
        ops = {(o['repo'], o['step']): o for o in self.publisher().ops(m['digest'])}
        self.assertEqual((ops[('api', 'draft-pr')]['tries'], ops[('web', 'draft-pr')]['tries']), (1, 2))

    def test_a_pr_created_before_a_failure_is_adopted_on_retry(self):
        m = M.build_manifest(self.plan, self.compatible(), self.gits, suites)
        self.host.fail[('after_create', 'example-org/cart-web')] = 1
        self.assertFalse(self.publisher().publish(m)['complete'])
        d = self.publisher().publish(m)
        self.assertTrue(d['complete'])
        self.assertEqual(len(self.host.prs['example-org/cart-web']), 1, 'found and adopted, not opened twice')

    def test_missing_access_blocks_its_tasks_and_never_broadens_the_credential(self):
        store = PS.ProjectStore(os.path.join(self.root, 'p.sqlite3'), now=lambda: 1800000000)
        own = ('owner@example.com', 'owner')
        store.run('p', 'project.create', {'owner': own[0], 'title': 'Cart', 'repos': []}, *own)
        store.run('p', 'goal.revise', {'goal_id': 'g', 'text': 'Notes on cart items.'}, *own)
        for wid in ('api-1', 'web-1'):
            store.run('p', 'work.add', {'item': {'id': wid, 'goal_id': 'g', 'kind': 'implementation', 'title': wid}}, 'controller', 'controller')
        reach = M.access(self.plan, self.host, 'tok-api')
        self.assertEqual(reach, {'api': True, 'web': False})
        self.assertEqual(M.block_tasks(self.plan, reach, store, 'p'), ['web-1'])
        st = store.state('p')
        self.assertEqual((st['work']['web-1']['status'], PS.readiness(st)['api-1']['state']), ('parked', 'ready'))
        m = M.build_manifest(self.plan, self.compatible(), self.gits, suites)
        d = self.publisher('tok-api').publish(m)
        self.assertEqual(([p['repo'] for p in d['published']], [(r['repo'], r['step']) for r in d['remaining']]), (['api'], [('api', 'link'), ('web', 'draft-pr')]))
        self.assertIn('no access to example-org/cart-web', d['remaining'][1]['why'])
        self.assertEqual({c[1] for c in self.host.calls if len(c) > 1}, {'tok-api'}, 'one credential, never another')
        self.assertNotIn('request_scope', [c[0] for c in self.host.calls])
        self.assertEqual([o['status'] for o in self.publisher('tok-api').ops(m['digest']) if o['repo'] == 'web'], ['blocked'])

    def test_single_pr_mode(self):
        plan = {'goal': 'g', 'repos': {'api': dict(self.plan['repos']['api'])}}
        m = M.build_manifest(plan, {'api': self.compatible()['api']}, {'api': self.api}, suites)
        self.assertEqual((m['verdict'], m['merge_order'], m['contracts']), ('VERIFIED', ['api'], []))
        d = self.publisher().publish(m)
        self.assertTrue(d['complete'])
        pr = self.host.prs['example-org/cart-api'][0]
        self.assertTrue(pr['draft'])
        self.assertNotIn('Merge order', pr['body'])
        self.assertIn('none (single repository)', pr['body'])
        self.assertNotIn('link', [o['step'] for o in self.publisher().ops(m['digest'])])

    def test_no_merge_and_no_other_credential_in_the_code(self):
        src = (HERE / 'multirepo.py').read_text()
        tree = ast.parse(src)
        calls = {n.func.attr for n in ast.walk(tree) if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute)}
        self.assertFalse(calls & {'merge', 'request_scope', 'enable_auto_merge'})
        subs = [n for n in ast.walk(tree) if isinstance(n, ast.Call) and getattr(n.func, 'attr', '') == 'run' and getattr(n.func.value, 'id', '') == 'subprocess']
        self.assertTrue(all(s.args[0].elts[0].value == 'git' for s in subs))

    def test_registered_in_the_add_on(self):
        files = json.loads((HERE / 'addons' / 'x.json').read_text())['files']
        for f in ('multirepo.py', 'test_multirepo.py'):
            self.assertIn('integrations/web/' + f, files)


if __name__ == '__main__':
    unittest.main()
