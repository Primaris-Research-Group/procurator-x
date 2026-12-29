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

SHA40 = __import__('re').compile(r'^[0-9a-f]{40}$')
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
            return {'head': head, 'passed': False, 'reasons': ['limit 2 with strict mode rejects every cart']}
        return {'head': head, 'passed': True, 'reasons': []}                 # S03: a result names the commit it is for

    def lab(self, head):
        self.calls.append(('lab', head))
        return {'candidate': head, 'head': head, 'verdict': 'NEEDS_CHANGES' if show(self.git, head, 'lab-breaks') else 'VERIFIED', 'receipt': 'c' * 16, 'final': 'd' * 16}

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
        ev = w.co.queue('main', ('rejected',))[0]['evidence']
        self.assertEqual((ev['checks']['lab']['verdict'], ev['checks']['lab']['candidate']), ('NEEDS_CHANGES', ev['candidate']))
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
            w.co.integrate_next('main', _crash='after-advance')       # main moved; the queue still says the move was under way
        self.assertEqual([q['status'] for q in w.co.queue('main')], ['promoting'])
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


class Validators(Base):
    """Packet S03: the target advances only on validators that passed on the exact combined commit, under the policy frozen at the
    start. Every case records the target's ref before and after."""

    def one(self, **kw):
        """A world where a1 waits to be integrated and the target has moved since a1 started (b1 went in first): the combined commit
        is a new one, neither the target's head nor the worker's own commit. w.base: the target's head now."""
        w = self.world(**kw)
        s = {a['item']: a for a in w.co.schedule('main')}
        w.co.submit(s['b1']['lease']['lease_id'], s['b1']['worker'], w.build(s['b1']))
        if w.co.verify or w.co.lab:
            self.assertEqual(w.co.integrate_next('main')['status'], 'applied')
            w.base = w.git.head('refs/heads/main')
        else:
            w.co.cancel('b1')
        w.co.submit(s['a1']['lease']['lease_id'], s['a1']['worker'], w.build(s['a1']))
        w.worker_head = w.git.head('refs/heads/' + s['a1']['branch'])
        w.calls.clear()
        return w

    def stopped(self, w, status='held', reason=''):
        """integrate once; the target did not move, the item is not done, and the decision says why. The stored evidence."""
        before = w.git.head('refs/heads/main')
        r = w.co.integrate_next('main')
        after = w.git.head('refs/heads/main')
        self.assertEqual((r['status'], before, after), (status, w.base, w.base), r)
        self.assertNotEqual(w.status()['a1'], 'done')
        ev = w.co.queue('main', (status,))[0]['evidence']
        self.assertIn(reason, r['why'] if status == 'held' else json.dumps(ev))
        self.assertEqual((ev['checks']['ref_before'], ev['checks']['ref_after'], ev['checks']['decision']), (w.base, w.base, status))
        self.assertTrue(SHA40.match(ev['checks']['candidate']))
        if w.co.verify or w.co.lab:
            self.assertNotIn(ev['checks']['candidate'], (w.base, w.worker_head), 'the commit that was checked is the temporary merge')
        return ev

    # 1. no validators; a check for something else
    def test_without_validators_nothing_is_integrated(self):
        w = self.one()
        w.co.verify = w.co.lab = None                         # taken away after the policy was frozen: still required
        ev = self.stopped(w, reason='the tests validator is required and not there')
        self.assertEqual([(r['validator'], r['accepted']) for r in ev['checks']['receipts']], [('tests', False)])
        w = self.one(name='none', verify=False)
        w.co = C.Coordinator(w.store, 'p', w.git, os.path.join(w.root, 'work'), os.path.join(w.root, 'coord.sqlite3'), now=lambda: 1800000000)
        self.assertEqual(w.co.policy['validators'], [])
        self.stopped(w, reason='no validator is required: nothing would have checked the combined commit')

    def test_a_check_for_the_parent_or_the_workers_own_commit_is_refused(self):
        for name, other in (('parent', lambda w: w.base), ('worker', lambda w: w.worker_head)):
            w = self.one(name=name)
            real = w.verify
            w.co.verify = lambda git, head, item: dict(real(git, head, item), head=other(w))
            ev = self.stopped(w, reason='the test result is for %s, not for the combined commit' % other(w)[:12])
            self.assertEqual(ev['checks']['receipts'][0]['observed'], other(w), 'the commit the receipt names is stored')
        w = self.one(name='unnamed')
        w.co.verify = lambda git, head, item: {'passed': True}
        self.stopped(w, reason='the test result is for None')
        w = self.one(name='truthy')
        real = w.verify
        w.co.verify = lambda git, head, item: dict(real(git, head, item), passed='yes')
        self.stopped(w, reason='does not say whether it passed')

    # 2. the lab's receipt
    def lab_case(self, name, change, reason, status='held', policy=None):
        w = self.one(name=name)
        if policy:
            w.co.policy = dict(w.co.policy, **policy)
        real = w.lab
        w.co.lab = lambda head: change(dict(real(head)), w)
        return self.stopped(w, status=status, reason=reason)

    def test_lab_evidence_for_another_head_plan_or_base_does_not_count(self):
        self.lab_case('head', lambda r, w: dict(r, candidate=w.base, head=w.base), 'the lab receipt is for %s' % '')
        self.lab_case('head2', lambda r, w: dict(r, head=w.worker_head), 'not for the combined commit')
        self.lab_case('plan', lambda r, w: dict(r, plan='b' * 32), 'the lab receipt is for plan bbbbbbbbbbbbbbbb, not the pinned plan aaaaaaaaaaaaaaaa', policy={'lab_plan': 'a' * 32})
        self.lab_case('noplan', lambda r, w: r, 'not the pinned plan', policy={'lab_plan': 'a' * 32})
        self.lab_case('base', lambda r, w: dict(r, base='e' * 40), 'the lab compared with base eeeeeeeeeeee, not with the target head')

    def test_a_missing_blocked_partial_or_failed_lab_result_keeps_the_target(self):
        self.lab_case('missing', lambda r, w: None, 'the lab gave no result')
        self.lab_case('blocked', lambda r, w: dict(r, verdict='BLOCKED', why='no lab was free'), 'the lab could not decide (BLOCKED): no lab was free')
        self.lab_case('stale', lambda r, w: dict(r, verdict='STALE'), 'the lab could not decide (STALE)')
        self.lab_case('partial', lambda r, w: {k: v for k, v in r.items() if k != 'final'}, 'without a final receipt')
        self.lab_case('noverdict', lambda r, w: {k: v for k, v in r.items() if k != 'verdict'}, 'no verdict')
        ev = self.lab_case('failed', lambda r, w: dict(r, verdict='NEEDS_CHANGES'), 'the lab says NEEDS_CHANGES', status='rejected')
        self.assertEqual(ev['why'], 'the combined result fails its checks', 'measured on this commit: the patch goes back to its owner')
        w = self.one(name='broke')
        def broke(head):
            raise RuntimeError('socket closed')
        w.co.lab = broke
        self.stopped(w, reason='the lab validator broke: socket closed')

    def test_a_held_patch_is_taken_up_again_and_checked_afresh(self):
        w = self.one()
        real, w.co.lab = w.co.lab, lambda head: {'candidate': head, 'verdict': 'BLOCKED'}
        self.stopped(w)
        q = w.co.queue('main', ('held',))[0]
        self.assertEqual(w.git.head(q['evidence']['ref']), q['evidence']['candidate'], 'the candidate is kept')
        self.assertEqual(w.co.integrate_next('main'), {'status': 'idle'}, 'a held patch is not retried by itself')
        w.co.lab = real
        w.co.requeue(q['seq'])
        self.assertEqual(w.co.integrate_next('main')['status'], 'applied')
        self.assertEqual(w.status()['a1'], 'done')

    # 3. all of them, on the same commit and policy: one move
    def test_all_validators_on_the_exact_commit_move_the_target_once(self):
        w = self.one()
        before = w.git.head('refs/heads/main')
        r = w.co.integrate_next('main')
        after = w.git.head('refs/heads/main')
        self.assertEqual((r['status'], before, after), ('applied', w.base, r['head']))
        ev = w.co.queue('main', ('applied',))[-1]['evidence']['checks']
        self.assertEqual((ev['decision'], ev['ref_before'], ev['ref_after'], ev['candidate']), ('promoted', w.base, after, after))
        self.assertEqual([(x['validator'], x['accepted'], x['observed']) for x in ev['receipts']], [('tests', True, after), ('lab', True, after)])
        self.assertEqual([c for c in w.calls if c[1] == after], [('verify', after), ('lab', after)], 'both ran on the commit that became the head')
        self.assertEqual(w.co.integrate_next('main'), {'status': 'idle'})

    def test_a_plan_or_policy_changed_during_the_check_prevents_the_move(self):
        w = self.one()
        real = w.co.lab
        def lab(head):
            w.store.run('p', 'policy.revise', {'policy': {'rules': {'approve_moved_target': True}}}, *OWN)
            return real(head)
        w.co.lab = lab
        r = w.co.integrate_next('main')
        self.assertEqual((r['status'], w.git.head('refs/heads/main')), ('dropped', w.base), r)
        self.assertIn('the plan or the policy changed while it was checked', r['why'])
        self.assertEqual(w.co.queue('main', ('dropped',))[0]['evidence']['checks']['decision'], 'dropped')
        w = self.one(name='validators')
        real2 = w.co.lab
        def lab2(head):
            w.co.policy = dict(w.co.policy, validators=['tests'])   # someone makes the lab optional while it runs
            return real2(head)
        w.co.lab = lab2
        self.assertEqual((w.co.integrate_next('main')['status'], w.git.head('refs/heads/main')), ('dropped', w.base))

    def test_an_unknown_validator_in_a_policy_is_refused(self):
        w = self.world()
        with self.assertRaises(C.CoordinatorError):
            C.Coordinator(w.store, 'p', w.git, os.path.join(w.root, 'w2'), os.path.join(w.root, 'c2.sqlite3'), verify=w.verify, policy={'validators': ['tests', 'vibes']})


class CancelOrPromote(Base):
    """Packet S04: a cancellation and a promotion exclude each other, and a process lost around the move is reconciled once."""

    def one(self, **kw):
        w = self.world(**kw)
        s = next(a for a in w.co.schedule('main') if a['item'] == 'a1')
        w.co.submit(s['lease']['lease_id'], s['worker'], w.build(s))
        w.lease = s['lease']['lease_id']
        return w

    def completions(self, w):
        return [e for e in w.store.events('p') if e['type'] == 'lease.complete'] if hasattr(w.store, 'events') else None

    # 1. cancelled while validation waits
    def test_cancelled_at_the_barrier_nothing_moves_and_the_lease_is_never_used_again(self):
        w = self.one()
        said = []
        r = w.co.integrate_next('main', _barrier=lambda: said.append(w.co.cancel('a1')))   # the validators have passed; the owner cancels
        self.assertEqual(said, [{'cancelled': True, 'dropped': 1}])
        self.assertEqual((r['status'], w.git.head('refs/heads/main')), ('dropped', w.base), r)
        self.assertEqual(r['why'], 'it was cancelled while it was checked')
        self.assertNotEqual(w.status()['a1'], 'done')
        self.assertEqual(w.store.state('p')['leases'][w.lease]['status'], 'cancelled')
        self.assertEqual(w.co.integrate_next('main'), {'status': 'idle'}, 'nothing of the cancelled attempt is left to retry')
        self.assertEqual(w.co.recover(), [])
        self.assertEqual((w.git.head('refs/heads/main'), [q['status'] for q in w.co.queue('main')]), (w.base, ['dropped']))
        with self.assertRaises(C.CoordinatorError):
            w.co.submit(w.lease, 'builder-1', w.git.head('refs/heads/main'))

    def test_cancelled_during_a_validator_the_same(self):
        w = self.one()
        real = w.co.lab
        def lab(head):
            w.co.cancel('a1')
            return real(head)
        w.co.lab = lab
        r = w.co.integrate_next('main')
        self.assertEqual((r['status'], w.git.head('refs/heads/main'), w.status()['a1'] != 'done'), ('dropped', w.base, True))

    # 2. promoted first
    def test_a_cancellation_after_the_move_says_so_and_rewrites_nothing(self):
        w = self.one()
        r = w.co.integrate_next('main')
        head = w.git.head('refs/heads/main')
        self.assertEqual((r['status'], head), ('applied', r['head']))
        said = w.co.cancel('a1')
        self.assertEqual((said['cancelled'], said['integrated']), (False, head))
        self.assertIn('already integrated', said['why'])
        self.assertEqual((w.git.head('refs/heads/main'), w.status()['a1'], [q['status'] for q in w.co.queue('main')]), (head, 'done', ['applied']))

    def test_two_callers_one_winner(self):
        w = self.one()
        other = w.coordinator()                               # a second process on the same files
        got = []
        r = w.co.integrate_next('main', _barrier=lambda: got.append(other.integrate_next('main')))
        self.assertEqual(got[0]['status'], 'busy')
        self.assertEqual(r['status'], 'applied')
        self.assertEqual(w.git.run('log', '--format=%s', 'main').splitlines().count('item a1'), 1)
        self.assertEqual(other.integrate_next('main'), {'status': 'idle'})
        w = self.one(name='threads')                          # and at the same moment
        import threading
        cos, out = [w.co, w.coordinator(), w.coordinator()], []
        go = threading.Barrier(len(cos))
        def run(co):
            go.wait()
            out.append(co.integrate_next('main')['status'])
        ts = [threading.Thread(target=run, args=(co,)) for co in cos]
        [t.start() for t in ts]; [t.join() for t in ts]
        self.assertEqual(sorted(out).count('applied'), 1, out)
        self.assertTrue(set(out) <= {'applied', 'busy', 'idle'}, out)
        self.assertEqual(w.git.run('log', '--format=%s', 'main').splitlines().count('item a1'), 1)

    # 3. a crash on either side of the move
    def test_a_crash_before_the_move_is_integrated_fresh_once(self):
        w = self.one()
        with self.assertRaises(SystemExit):
            w.co.integrate_next('main', _crash='before-advance')
        q = w.co.queue('main')[0]
        self.assertEqual((q['status'], w.git.head('refs/heads/main')), ('promoting', w.base))
        self.assertEqual((q['evidence']['intent']['old'], q['evidence']['intent']['ref']), (w.base, 'refs/heads/main'))
        again = w.coordinator()
        self.assertEqual(again.integrate_next('main')['status'], 'busy', 'nothing new starts over an unfinished promotion')
        self.assertEqual([r['status'] for r in again.recover()], ['requeued'])
        self.assertEqual(again.recover(), [], 'reconciled once')
        self.assertEqual(again.integrate_next('main')['status'], 'applied')
        self.assertEqual(w.git.run('log', '--format=%s', 'main').splitlines().count('item a1'), 1)

    def test_a_crash_after_the_move_is_recorded_once(self):
        w = self.one()
        with self.assertRaises(SystemExit):
            w.co.integrate_next('main', _crash='after-advance')
        new = w.git.head('refs/heads/main')
        self.assertEqual(w.co.queue('main')[0]['evidence']['intent'], {'ref': 'refs/heads/main', 'old': w.base, 'new': new})
        self.assertNotEqual(w.status()['a1'], 'done')
        again = w.coordinator()
        out = again.recover()
        self.assertEqual([(r['status'], r['head']) for r in out], [('applied', new)])
        q = again.queue('main')[0]
        self.assertEqual((q['status'], q['base_head'], q['result_head'], w.status()['a1']), ('applied', w.base, new, 'done'))
        self.assertEqual(again.recover(), [])
        self.assertEqual(w.store.state('p')['work']['a1']['attempts'], 1)
        self.assertEqual(w.git.run('log', '--format=%s', 'main').splitlines().count('item a1'), 1)

    def test_the_move_is_found_under_later_commits_too(self):
        w = self.one()
        with self.assertRaises(SystemExit):
            w.co.integrate_next('main', _crash='after-advance')
        new = w.git.head('refs/heads/main')
        ext = os.path.join(w.root, 'ext')
        w.git.worktree(ext, 'external', 'main')
        Path(ext, 'NOTICE').write_text('on top\n')
        w.git.run('add', '-A', cwd=ext); w.git.run('commit', '-qm', 'on top', cwd=ext)
        w.git.run('update-ref', 'refs/heads/main', w.git.run('rev-parse', 'HEAD', cwd=ext))
        self.assertEqual([(r['status'], r['head']) for r in w.coordinator().recover()], [('applied', new)], 'someone built on it: it was applied')

    def test_a_target_at_a_third_commit_blocks_and_waits_for_the_owner(self):
        w = self.one()
        with self.assertRaises(SystemExit):
            w.co.integrate_next('main', _crash='before-advance')
        ext = os.path.join(w.root, 'ext')
        w.git.worktree(ext, 'external', 'main')
        Path(ext, 'NOTICE').write_text('unrelated\n')
        w.git.run('add', '-A', cwd=ext); w.git.run('commit', '-qm', 'unrelated', cwd=ext)
        third = w.git.run('rev-parse', 'HEAD', cwd=ext)
        w.git.run('update-ref', 'refs/heads/main', third)
        again = w.coordinator()
        out = again.recover()
        self.assertEqual([r['status'] for r in out], ['blocked'])
        self.assertIn('neither the head before', out[0]['why'])
        self.assertEqual((w.git.head('refs/heads/main'), again.queue('main')[0]['status']), (third, 'held'))
        self.assertEqual(again.integrate_next('main')['status'], 'paused')
        self.assertEqual(again.schedule('main'), [], 'no new work starts on a blocked target')
        again.approve_head('main', third)
        self.assertEqual(again.integrate_next('main'), {'status': 'idle'})
        again.requeue(again.queue('main', ('held',))[0]['seq'])
        self.assertEqual(again.integrate_next('main')['status'], 'applied')
        self.assertEqual((show(w.git, 'main', 'NOTICE'), show(w.git, 'main', 'a/limit')), ('unrelated\n', '2\n'))

    # 4. ownership that ended
    def test_an_expired_lease_a_new_lease_or_a_new_generation_cannot_publish(self):
        w = self.one()
        clock = [1800000000]
        w.store.now = w.co.now = lambda: clock[0]
        r = w.co.integrate_next('main', _barrier=lambda: clock.__setitem__(0, clock[0] + 10 ** 6))   # the lease runs out while it is checked
        self.assertEqual((r['status'], w.git.head('refs/heads/main')), ('dropped', w.base), r)
        self.assertIn('expired', r['why'])
        w = self.one(name='again')
        def handed_out_again():
            w.store.cancel('p', w.lease, 'controller', 'controller', reason='taken away')
            w.store.claim('p', 'a1', 'controller', 'controller', ttl_s=1800, worker='builder-9')
        r = w.co.integrate_next('main', _barrier=handed_out_again)
        self.assertEqual((r['status'], w.git.head('refs/heads/main')), ('dropped', w.base), r)
        st = w.store.state('p')
        self.assertEqual((st['work']['a1']['status'], st['leases'][st['work']['a1']['lease']]['worker']), ('in_progress', 'builder-9'), 'the new owner is untouched')

    def test_no_lock_is_left_and_nothing_is_settled_twice(self):
        w = self.one()
        for crash in ('before-advance',):
            with self.assertRaises(SystemExit):
                w.co.integrate_next('main', _crash=crash)
        with w.coordinator()._gate():                        # the gate of a process that died is free
            pass
        w.co.cancel('a1')                                     # and a cancellation gets through at once
        again = w.coordinator()
        again.recover(); again.recover()
        self.assertEqual(w.git.head('refs/heads/main'), w.base)
        w2 = self.one(name='settled')
        w2.co.integrate_next('main')
        w2.co.recover(); w2.co.cancel('a1'); w2.co.recover()
        done = [l for l in w2.store.state('p')['leases'].values() if l.get('status') == 'completed']
        self.assertEqual((len(done), w2.store.state('p')['work']['a1']['attempts'], w2.status()['a1']), (1, 1, 'done'))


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
