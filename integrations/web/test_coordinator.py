"""X-LAB packet 10: parallel builders and serialized integration. A synthetic repository, deterministic fake builders, and
checks that read files from git (nothing in the repository is executed). No network, no provider, no spending."""
import ast
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import coordinator as C
import project_store as PS

OWN = ('owner@example.com', 'owner')
DATE = '2027-01-05T12:00:00+0000'
# item: (write paths, depends, {file: content}); d1 copies b's mode into d: it needs b1's output
ITEMS = {'a1': (['a/'], [], {'a/limit': '2\n'}), 'b1': (['b/'], [], {'b/mode': 'strict\n'}),
         'c1': (['a/'], [], {'a/name': 'cart\n'}), 'd1': (['d/'], ['b1'], {'d/derived': None})}


def show(git, head, path):
    r = subprocess.run(['git', 'show', '%s:%s' % (head, path)], cwd=git.repo, env=git.env, capture_output=True)
    return r.stdout.decode() if r.returncode == 0 else None


class World:
    """A repository with a main branch, a project store with one approved goal and its work items, and a coordinator."""

    def __init__(self, root, builders=2, items=ITEMS, retry=2, combined_regression=False, policy=None, verify=True):
        self.root, self.calls = root, []
        self.repo = os.path.join(root, 'repo')
        os.makedirs(self.repo)
        self.git = C.Git(self.repo, date=DATE)
        self.git.run('init', '-q', '-b', 'main')
        for p, text in (('a/limit', '1\n'), ('b/mode', 'lenient\n'), ('README.md', 'shop\n')):
            Path(self.repo, p).parent.mkdir(parents=True, exist_ok=True)
            Path(self.repo, p).write_text(text)
        self.git.run('add', '-A')
        self.git.run('commit', '-qm', 'base')
        self.base = self.git.head('refs/heads/main')
        self.store = PS.ProjectStore(os.path.join(root, 'p.sqlite3'), now=lambda: 1800000000)
        self.store.run('p', 'project.create', {'owner': OWN[0], 'title': 'Shop', 'repos': [{'repo': 'example-org/shop', 'base': 'main', 'sha': self.base}]}, *OWN)
        if policy:
            self.store.run('p', 'policy.revise', {'policy': policy}, *OWN)
        self.store.run('p', 'goal.revise', {'goal_id': 'g', 'text': 'Configure the shop.', 'baselines': {'example-org/shop': self.base}}, *OWN)
        for wid, (paths, deps, _) in sorted(items.items(), key=lambda kv: (len(kv[1][1]), kv[0])):
            self.store.run('p', 'work.add', {'item': {'id': wid, 'goal_id': 'g', 'kind': 'implementation', 'title': 'Item ' + wid, 'depends': deps,
                                                      'write_paths': paths, 'retry_ceiling': retry, 'verification': ['config is consistent']}},
                           'controller', 'controller')
        self.store.run('p', 'approval.record', {'approval_id': 'ap-g', 'subject': 'goal:g', 'digest': PS.binding(self.store.state('p'), 'g')}, *OWN)
        self.items, self.combined = items, combined_regression
        self.co = self.coordinator(builders, verify)
        self.co.add_target('main', 'main')

    def coordinator(self, builders=2, verify=True):
        return C.Coordinator(self.store, 'p', self.git, os.path.join(self.root, 'work'), os.path.join(self.root, 'coord.sqlite3'),
                             builders=builders, verify=self.verify if verify else None, lab=self.lab, now=lambda: 1800000000)

    def verify(self, git, head, item):
        self.calls.append(('verify', head))
        limit, mode = show(git, head, 'a/limit'), show(git, head, 'b/mode')
        if self.combined and limit == '2\n' and mode == 'strict\n':
            return {'passed': False, 'reasons': ['limit 2 with strict mode rejects every cart']}
        return {'passed': True, 'reasons': []}

    def lab(self, head):
        self.calls.append(('lab', head))
        return {'verdict': 'NEEDS_CHANGES' if show(self.git, head, 'lab-breaks') else 'VERIFIED'}

    def build(self, attempt, fail=()):
        """A deterministic builder: writes its item's files in its own worktree and commits them."""
        wid = attempt['item']
        if wid in fail:
            return None
        for p, text in self.items[wid][2].items():
            if text is None:                                 # d1: derived from its dependency's output in this worktree
                text = 'derived from %s' % Path(attempt['worktree'], 'b/mode').read_text()
            Path(attempt['worktree'], p).parent.mkdir(parents=True, exist_ok=True)
            Path(attempt['worktree'], p).write_text(text)
        self.git.run('add', '-A', cwd=attempt['worktree'])
        self.git.run('commit', '-qm', 'item %s' % wid, cwd=attempt['worktree'])
        return self.git.run('rev-parse', 'HEAD', cwd=attempt['worktree'])

    def status(self):
        return {w: x['status'] for w, x in self.store.state('p')['work'].items()}


class Base(unittest.TestCase):
    def setUp(self):
        self.td = tempfile.TemporaryDirectory()

    def tearDown(self):
        self.td.cleanup()

    def world(self, name='w', **kw):
        d = os.path.join(self.td.name, name)
        os.makedirs(d)
        return World(d, **kw)


class Scheduling(Base):
    def test_disjoint_items_run_together_and_overlapping_writes_wait(self):
        w = self.world()
        first = w.co.schedule('main')
        self.assertEqual(sorted(s['item'] for s in first), ['a1', 'b1'], 'two disjoint items at once; c1 overlaps a1; d1 waits for b1')
        self.assertEqual(len(w.co.attempts(('running',))), 2)
        self.assertNotEqual(first[0]['worktree'], first[1]['worktree'])
        for s in first:
            w.co.submit(s['lease']['lease_id'], s['worker'], w.build(s))
        self.assertEqual(w.co.schedule('main'), [], 'c1 overlaps a1, still queued; d1 needs b1 integrated')
        self.assertEqual(w.co.integrate_next('main')['item'], 'a1')
        self.assertEqual(w.co.integrate_next('main')['item'], 'b1')
        nxt = w.co.schedule('main')
        self.assertEqual(sorted(s['item'] for s in nxt), ['c1', 'd1'])
        for s in nxt:
            w.co.submit(s['lease']['lease_id'], s['worker'], w.build(s))
        log = w.co.run('main', w.build)
        self.assertEqual(set(w.status().values()), {'done'})
        self.assertEqual(show(w.git, 'main', 'd/derived'), 'derived from strict\n', 'd1 was built on its dependency\'s output')
        self.assertEqual(show(w.git, 'main', 'a/name'), 'cart\n')
        self.assertTrue(log)

    def test_a_parked_dependency_blocks_its_descendants_while_siblings_continue(self):
        w = self.world(retry=1)
        w.co.run('main', lambda a: w.build(a, fail=('b1',)))
        st = w.status()
        self.assertEqual((st['b1'], st['d1'], st['a1'], st['c1']), ('parked', 'open', 'done', 'done'))
        self.assertEqual(PS.readiness(w.store.state('p'))['d1'], {'state': 'blocked', 'blocked_by': ['b1']})
        self.assertIn('b1', w.store.state('p')['work']['d1']['depends'], 'the edge is never dropped')

    def test_a_commit_outside_its_write_set_or_empty_is_refused(self):
        w = self.world()
        a = next(s for s in w.co.schedule('main') if s['item'] == 'a1')
        Path(a['worktree'], 'b').mkdir(exist_ok=True)
        Path(a['worktree'], 'b', 'mode').write_text('sneaky\n')
        w.git.run('commit', '-qam', 'outside', cwd=a['worktree'])
        with self.assertRaisesRegex(C.CoordinatorError, 'outside its write set'):
            w.co.submit(a['lease']['lease_id'], a['worker'], w.git.run('rev-parse', 'HEAD', cwd=a['worktree']))
        with self.assertRaisesRegex(C.CoordinatorError, 'changes nothing'):
            w.co.submit(a['lease']['lease_id'], a['worker'], a['start_head'])


class Integration(Base):
    def test_two_green_changes_with_a_combined_regression_cannot_advance(self):
        w = self.world(combined_regression=True)
        first = {s['item']: s for s in w.co.schedule('main')}
        commits = {k: w.build(s) for k, s in first.items()}
        for k in ('a1', 'b1'):
            self.assertTrue(w.verify(w.git, commits[k], None)['passed'], '%s is green on its own' % k)
            w.co.submit(first[k]['lease']['lease_id'], first[k]['worker'], commits[k])
        a = w.co.integrate_next('main')
        head_after_a = w.git.head('refs/heads/main')
        b = w.co.integrate_next('main')
        self.assertEqual((a['status'], b['status']), ('applied', 'rejected'))
        self.assertEqual(w.git.head('refs/heads/main'), head_after_a, 'the target did not advance')
        self.assertIn('combined result fails', b['why'])
        q = w.co.queue('main', ('rejected',))[0]
        self.assertEqual(q['evidence']['checks']['tests']['reasons'], ['limit 2 with strict mode rejects every cart'])
        self.assertEqual(w.git.head(b['ref']), q['evidence']['candidate'], 'the rejected candidate is kept')
        self.assertEqual(w.status()['b1'], 'open', 'back to its owner')
        self.assertEqual(w.store.state('p')['work']['b1']['attempts'], 1)

    def test_the_lab_reruns_on_the_combined_result(self):
        items = dict(ITEMS, a1=(['a/', 'lab-breaks'], [], {'a/limit': '2\n', 'lab-breaks': 'x\n'}))
        w = self.world(items=items)
        for s in w.co.schedule('main'):
            w.co.submit(s['lease']['lease_id'], s['worker'], w.build(s))
        r = w.co.integrate_next('main')
        self.assertEqual(r['status'], 'rejected')
        self.assertEqual(w.co.queue('main', ('rejected',))[0]['evidence']['checks']['lab'], {'verdict': 'NEEDS_CHANGES'})
        self.assertIn('lab', [c[0] for c in w.calls])

    def test_target_movement_forces_fresh_integration_and_renewed_approval_when_required(self):
        for policy in (None, {'approve_moved_target': True}):
            with self.subTest(policy=policy):
                w = self.world(name='p%d' % bool(policy), policy=policy)
                started = {s['item']: s for s in w.co.schedule('main')}
                for k, s in started.items():
                    w.co.submit(s['lease']['lease_id'], s['worker'], w.build(s))
                self.assertEqual(w.co.integrate_next('main')['status'], 'applied')
                ext = os.path.join(w.root, 'ext')                    # someone moves main outside the coordinator
                w.git.worktree(ext, 'external', 'main')
                Path(ext, 'NOTICE').write_text('moved\n')
                w.git.run('add', '-A', cwd=ext)
                w.git.run('commit', '-qm', 'external', cwd=ext)
                moved = w.git.run('rev-parse', 'HEAD', cwd=ext)
                w.git.run('update-ref', 'refs/heads/main', moved)
                r = w.co.integrate_next('main')
                if policy:
                    self.assertEqual(r['status'], 'paused')
                    self.assertIn('renewed approval', r['why'])
                    self.assertEqual(w.co.schedule('main'), [], 'nothing starts on a paused target')
                    w.co.approve_head('main', moved)
                    r = w.co.integrate_next('main')
                self.assertEqual(r['status'], 'applied')
                q = w.co.queue('main', ('applied',))[-1]
                self.assertEqual(q['base_head'], moved, 'integrated fresh on the moved head')
                self.assertEqual(show(w.git, 'main', 'NOTICE'), 'moved\n')

    def test_a_cancelled_or_replaced_worker_cannot_publish(self):
        w = self.world()
        s = {x['item']: x for x in w.co.schedule('main')}
        commit_a = w.build(s['a1'])
        w.co.cancel('a1')
        with self.assertRaisesRegex(C.CoordinatorError, 'cannot publish'):
            w.co.submit(s['a1']['lease']['lease_id'], s['a1']['worker'], commit_a)
        w.co.submit(s['b1']['lease']['lease_id'], s['b1']['worker'], w.build(s['b1']))
        w.co.cancel('b1')
        before = w.git.head('refs/heads/main')
        self.assertEqual(w.co.integrate_next('main'), {'status': 'idle'})
        self.assertEqual(w.git.head('refs/heads/main'), before)
        self.assertEqual([q['status'] for q in w.co.queue('main')], ['dropped'])
        with self.assertRaisesRegex(C.CoordinatorError, 'cannot publish'):
            w.co.submit(s['a1']['lease']['lease_id'], 'builder-9', commit_a)
        c = next(x for x in w.co.schedule('main') if x['item'] == 'a1')       # a new generation of a1
        w.co.submit(c['lease']['lease_id'], c['worker'], w.build(c))
        w.store.cancel('p', c['lease']['lease_id'], *OWN, reason='the owner stops it in the store')
        self.assertEqual(w.co.integrate_next('main')['status'], 'dropped', 'a lease cancelled anywhere never publishes')
        self.assertEqual(w.git.head('refs/heads/main'), before)

    def test_a_target_that_moves_during_integration_is_integrated_fresh(self):
        w = self.world()
        s = next(x for x in w.co.schedule('main') if x['item'] == 'a1')
        w.co.submit(s['lease']['lease_id'], s['worker'], w.build(s))
        ext = os.path.join(w.root, 'ext')
        w.git.worktree(ext, 'external', 'main')
        Path(ext, 'NOTICE').write_text('moved\n')
        w.git.run('add', '-A', cwd=ext)
        w.git.run('commit', '-qm', 'external', cwd=ext)
        moved = w.git.run('rev-parse', 'HEAD', cwd=ext)
        real = w.co.verify

        def verify_while_someone_pushes(git, head, item):
            w.git.run('update-ref', 'refs/heads/main', moved)              # main moves while the checks run
            w.co.verify = real
            return real(git, head, item)
        w.co.verify = verify_while_someone_pushes
        r = w.co.integrate_next('main')
        self.assertEqual((r['status'], w.git.head('refs/heads/main')), ('requeued', moved), 'the move is kept; the patch is not forced over it')
        r = w.co.integrate_next('main')
        self.assertEqual(r['status'], 'applied')
        self.assertEqual(w.co.queue('main', ('applied',))[0]['base_head'], moved)
        self.assertEqual((show(w.git, 'main', 'NOTICE'), show(w.git, 'main', 'a/limit')), ('moved\n', '2\n'))


class Restart(Base):
    def test_a_restart_rebuilds_leases_branches_and_queue_without_applying_twice(self):
        w = self.world()
        s = {x['item']: x for x in w.co.schedule('main')}
        w.co.submit(s['a1']['lease']['lease_id'], s['a1']['worker'], w.build(s['a1']))
        with self.assertRaises(SystemExit):
            w.co.integrate_next('main', _crash='after-advance')       # main moved; the queue still says integrating
        self.assertEqual([q['status'] for q in w.co.queue('main')], ['integrating'])
        again = w.coordinator()                                       # a new process
        self.assertEqual([r['status'] for r in again.recover()], ['applied'])
        self.assertEqual(again.integrate_next('main'), {'status': 'idle'})
        log = w.git.run('log', '--format=%s', 'main').splitlines()
        self.assertEqual(log.count('item a1'), 1, 'applied once')
        b = next(a for a in again.attempts(('running',)) if a['item'] == 'b1')
        self.assertTrue(os.path.isdir(b['worktree']) and w.git.head('refs/heads/' + b['branch']))
        self.assertEqual(w.store.state('p')['leases'][b['lease_id']]['status'], 'active')
        again.submit(b['lease_id'], b['worker'], w.build(dict(s['b1'], worktree=b['worktree'])))
        self.assertEqual(again.integrate_next('main')['status'], 'applied')
        self.assertEqual(w.status(), {'a1': 'done', 'b1': 'done', 'c1': 'open', 'd1': 'open'})

    def test_a_restart_with_the_queue_entry_not_yet_applied_requeues_it(self):
        w = self.world()
        s = next(x for x in w.co.schedule('main') if x['item'] == 'a1')
        w.co.submit(s['lease']['lease_id'], s['worker'], w.build(s))
        q = w.co.queue('main')[0]
        w.co._set(q['seq'], 'integrating', base_head=w.git.head('refs/heads/main'))   # crashed before the cherry-pick
        again = w.coordinator()
        self.assertEqual([r['status'] for r in again.recover()], ['requeued'])
        self.assertEqual(again.integrate_next('main')['status'], 'applied')
        self.assertEqual(w.git.run('log', '--format=%s', 'main').splitlines().count('item a1'), 1)


class Equivalence(Base):
    def test_one_and_two_builders_reach_the_same_result(self):
        out = {}
        for n in (1, 2):
            w = self.world(name='n%d' % n, builders=n)
            log = w.co.run('main', w.build)
            out[n] = {'tree': w.git.tree('refs/heads/main'), 'status': w.status(),
                      'applied': sorted(q['item'] for q in w.co.queue('main', ('applied',))),
                      'max_running': max([e.get('running', 0) for e in log] or [0])}
        self.assertEqual(out[1]['tree'], out[2]['tree'])
        self.assertEqual(out[1]['status'], out[2]['status'])
        self.assertEqual(out[1]['applied'], out[2]['applied'])
        self.assertEqual((out[1]['max_running'], out[2]['max_running']), (1, 2))


class Safety(unittest.TestCase):
    def test_only_git_is_run(self):
        tree = ast.parse((HERE / 'coordinator.py').read_text())
        for n in ast.walk(tree):
            if isinstance(n, ast.Call) and getattr(n.func, 'attr', '') in ('run', 'Popen', 'call', 'check_output') and \
                    getattr(n.func.value, 'id', '') == 'subprocess':
                first = n.args[0]
                lead = first.left if isinstance(first, ast.BinOp) else first
                self.assertIsInstance(lead, ast.List)
                self.assertEqual(lead.elts[0].value, 'git', ast.dump(n)[:120])
        names = {x.attr for x in ast.walk(tree) if isinstance(x, ast.Attribute)}
        self.assertFalse(names & {'system', 'popen', 'execv', 'execvp'})
        self.assertIn("'core.hooksPath=/dev/null'", (HERE / 'coordinator.py').read_text())

    def test_registered_in_the_add_on(self):
        files = json.loads((HERE / 'addons' / 'x.json').read_text())['files']
        for f in ('coordinator.py', 'test_coordinator.py'):
            self.assertIn('integrations/web/' + f, files)


if __name__ == '__main__':
    unittest.main()
