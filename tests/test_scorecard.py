"""External scorecard for comparative trials (X-LAB packet 17). Needs nothing but this repository and Python.

    python3 -m unittest discover -s tests

Every scenario is synthetic and built from a fixed seed, so every assertion is deterministic.
"""
import contextlib
import copy
import io
import json
import random
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

X = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(X / 'tests' / 'scorecard'))

import make_sample as M  # noqa: E402
import scorecard as S  # noqa: E402

SAMPLE = X / 'fixtures' / 'scorecard' / 'synthetic-v1'
CMD = X / 'tests' / 'scorecard' / 'scorecard.py'
XA, CA, XO = M.ARM_X, M.ARM_C, M.ARM_XO


def scenario(**kw):
    kw.setdefault('quirks', False)
    kw.setdefault('subset_per_family', 0)
    kw.setdefault('resamples', 2000)
    s = M.build(**kw)
    receipts, sealed = S.ingest(s['corpus'], s['assignments'], s['arms'], s['captures'], s['grades'])
    return s, receipts, sealed


def winner(**kw):
    kw.setdefault('rates', {XA: 0.85, CA: 0.45})
    return scenario(**kw)


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.builder = self.tmp / 'builder'
        self.builder.mkdir()
        self.runner = self.tmp / 'runner'
        self.runner.mkdir()

    def score(self, s, receipts, heldout=True, **kw):
        path = None
        if heldout:
            path = self.runner / 'heldout.json'
            path.write_text(json.dumps(s['heldout']))
        kw.setdefault('builder_roots', [str(self.builder)])
        return S.score(s['corpus'], s['assignments'], receipts, heldout_path=str(path) if path else None, **kw)

    def primary(self, s, receipts, **kw):
        return self.score(s, receipts, **kw)['comparisons'][0]

    def refused(self, fn, *words):
        with self.assertRaises(S.ScorecardError) as cm:
            fn()
        for w in words:
            self.assertIn(w, str(cm.exception))
        return str(cm.exception)


class Sample(Base):
    def test_the_sample_is_current_and_reproduces_its_report_byte_for_byte(self):
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(M.main(['--check']), 0)
        corpus = json.loads((SAMPLE / 'corpus.json').read_text())
        assign = json.loads((SAMPLE / 'assignments.json').read_text())
        rows = S.read_jsonl(SAMPLE / 'receipts.jsonl')
        runs = [S.score(corpus, assign, copy.deepcopy(rows), heldout_path=str(SAMPLE / 'heldout.synthetic.json'))
                for _ in range(2)]
        self.assertEqual(S.dump(runs[0]), S.dump(runs[1]))
        self.assertEqual(S.dump(runs[0]), (SAMPLE / 'report.json').read_text())
        self.assertEqual(S.render_md(runs[0]), (SAMPLE / 'report.md').read_text())
        shuffled = copy.deepcopy(rows)
        random.Random(7).shuffle(shuffled)
        self.assertEqual(S.dump(S.score(corpus, assign, shuffled, heldout_path=str(SAMPLE / 'heldout.synthetic.json'))),
                         S.dump(runs[0]))

    def test_the_sample_is_labelled_synthetic_and_shows_raw_counts(self):
        rep = json.loads((SAMPLE / 'report.json').read_text())
        md = (SAMPLE / 'report.md').read_text()
        self.assertTrue(rep['synthetic'])
        self.assertEqual(rep['label'], S.SYNTHETIC_LABEL)
        self.assertTrue(md.startswith('# ' + S.SYNTHETIC_LABEL))
        self.assertIn('SYNTHETIC', (SAMPLE / 'README.md').read_text().splitlines()[0])
        for name in ('corpus.json', 'assignments.json', 'arms.sealed.json', 'heldout.synthetic.json'):
            self.assertIs(json.loads((SAMPLE / name).read_text())['synthetic'], True, name)
        for name in ('captures.synthetic.jsonl', 'grades.synthetic.jsonl', 'receipts.jsonl'):
            self.assertTrue(all(r['synthetic'] is True for r in S.read_jsonl(SAMPLE / name)), name)
        self.assertIn('| Arm | Assigned | Receipts | Missing | Excluded | Successes |', md)
        c = rep['comparisons'][0]
        self.assertEqual(c['verdict'], 'qualified')  # a clear completion lead, but one missing receipt leaves cost unknown
        self.assertEqual(c['cost']['claim'], 'none')
        self.assertIn('83 of 104', md)
        self.assertEqual([x['verdict'] for x in rep['comparisons'][1:]], ['exploratory', 'exploratory'])
        self.assertEqual(rep['missing_receipts'], [['stateful-repair-t3', CA, 3]])
        self.assertEqual(rep['exclusions']['exposed_tasks'], ['browser-workflow-t6'])
        self.assertEqual(rep['exclusions']['rerun_required'], [['performance-t4', 2]])

    def test_the_command_line_writes_the_same_report_and_refuses_with_status_2(self):
        out = self.tmp / 'out'
        base = [sys.executable, str(CMD), 'score', '--corpus', str(SAMPLE / 'corpus.json'),
                '--assignments', str(SAMPLE / 'assignments.json'), '--receipts', str(SAMPLE / 'receipts.jsonl'),
                '--heldout', str(SAMPLE / 'heldout.synthetic.json'), '--out', str(out)]
        done = subprocess.run(base, capture_output=True, text=True, timeout=120)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual((out / 'report.json').read_text(), (SAMPLE / 'report.json').read_text())
        self.assertEqual((out / 'report.md').read_text(), (SAMPLE / 'report.md').read_text())
        self.assertIn('primary: qualified', done.stdout)
        check = subprocess.run([sys.executable, str(CMD), 'check', '--corpus', str(SAMPLE / 'corpus.json'),
                                '--assignments', str(SAMPLE / 'assignments.json'), '--receipts', str(SAMPLE / 'receipts.jsonl')],
                               capture_output=True, text=True, timeout=60)
        self.assertEqual(check.returncode, 0, check.stderr)
        self.assertIn('251 receipts for 252 assignments (1 missing)', check.stdout)
        bad = self.tmp / 'dup.jsonl'
        rows = (SAMPLE / 'receipts.jsonl').read_text().splitlines(True)
        bad.write_text(''.join(rows + rows[:1]))
        done = subprocess.run(base[:8] + [str(bad), '--out', str(out)], capture_output=True, text=True, timeout=60)
        self.assertEqual(done.returncode, 2)
        self.assertIn('Duplicate receipt key', done.stderr)

    def test_the_schema_file_says_what_the_code_enforces(self):
        schema = json.loads((X / 'tests' / 'scorecard' / 'receipt.schema.json').read_text())
        self.assertEqual(tuple(schema['required']), S.REQUIRED)
        props = schema['properties']
        self.assertEqual(tuple(props['submission_status']['enum']), S.STATUSES)
        self.assertEqual(tuple(props['product_claim']['enum']), S.CLAIMS)
        self.assertEqual(tuple(props['external_grade']['enum']), S.GRADES)
        self.assertEqual(tuple(props['exclusion_reason']['enum'][1:]), S.KNOWN_EXCLUSIONS)
        for r in S.read_jsonl(SAMPLE / 'receipts.jsonl'):
            self.assertLessEqual(set(r), set(props))

    def test_freezing_from_the_command_line(self):
        s = M.build(quirks=False, subset_per_family=0, resamples=500)
        corpus, assign = S.body(s['corpus']), S.body(s['assignments'])
        for doc in (corpus, assign):
            doc.pop('frozen_at')
        cp, ap, mp = self.tmp / 'c.json', self.tmp / 'a.json', self.tmp / 'm.json'
        cp.write_text(json.dumps(corpus))
        ap.write_text(json.dumps(dict(assign, corpus_digest='', arm_mapping_commit='')))
        mp.write_text(json.dumps(s['arms']))
        run = lambda *a: subprocess.run([sys.executable, str(CMD), 'freeze', *a], capture_output=True, text=True, timeout=60)  # noqa: E731
        self.assertEqual(run('corpus', str(cp), '--at', M.FROZEN_AT).returncode, 0)
        self.assertEqual(run('assignments', str(ap), '--at', M.FROZEN_AT, '--corpus', str(cp), '--arms', str(mp)).returncode, 0)
        self.assertEqual(json.loads(cp.read_text()), s['corpus'])
        self.assertEqual(json.loads(ap.read_text()), s['assignments'])


class Ingest(Base):
    def test_receipts_are_blinded_and_identifying_fields_are_sealed_apart(self):
        s, receipts, sealed = scenario(subset_per_family=2, quirks=True)
        text = S.jsonl(receipts).lower()
        for words in ('factory', 'workstream', 'procurator', 'x-lab', 'pr_url', 'run_ref', 'git.example.invalid', 'trial/'):
            self.assertNotIn(words, text)
        self.assertEqual(len(sealed), len(receipts))
        self.assertTrue(all(j['pr_url'] and j['run_ref'] and j['product'] for j in sealed))
        self.assertTrue(all(S.ARM_RE.match(r['blind_arm_id']) for r in receipts))

    def test_ingest_refuses_identifying_text_and_duplicate_or_orphan_rows(self):
        s = M.build(quirks=False, subset_per_family=0, resamples=500)
        go = lambda caps, grades: S.ingest(s['corpus'], s['assignments'], s['arms'], caps, grades)  # noqa: E731
        caps = copy.deepcopy(s['captures'])
        caps[3]['evidence_ref'] = 'ev-factory-17'
        self.refused(lambda: go(caps, s['grades']), 'not anonymized')
        caps = copy.deepcopy(s['captures'])
        caps[5]['evidence_ref'] = caps[2]['run_ref']
        self.refused(lambda: go(caps, s['grades']), 'not anonymized')
        self.refused(lambda: go(s['captures'] + s['captures'][:1], s['grades']), 'Duplicate capture key')
        self.refused(lambda: go(s['captures'], s['grades'] + s['grades'][:1]), 'Duplicate grade key')
        self.refused(lambda: go(s['captures'][1:], s['grades']), 'no matching capture')
        caps = copy.deepcopy(s['captures'])
        caps[0]['product'] = 'someone-else'
        self.refused(lambda: go(caps, s['grades']), 'product the arm mapping does not know')
        receipts, _ = go(s['captures'], s['grades'][1:])
        self.refused(lambda: self.score(s, receipts), 'not been graded')


class KeysAndFreezing(Base):
    def test_duplicate_task_arm_and_replicate_keys_are_refused_everywhere(self):
        s, receipts, _ = winner()
        self.refused(lambda: self.score(s, receipts + receipts[4:5]), 'Duplicate receipt key')
        a = copy.deepcopy(s['assignments'])
        a['rows'].append(dict(a['rows'][0]))
        a = S.freeze(a, M.FROZEN_AT)
        self.refused(lambda: S.score(s['corpus'], a, receipts), 'Duplicate assignment key')
        c = copy.deepcopy(s['corpus'])
        c['tasks'].append(dict(c['tasks'][0]))
        self.refused(lambda: S.load_corpus(S.freeze(c, M.FROZEN_AT)), 'Duplicate task id')

    def test_frozen_manifests_cannot_change_and_receipts_cannot_rewrite_them(self):
        s, receipts, _ = winner()
        c = copy.deepcopy(s['corpus'])
        c['analysis']['margin'] = 0.05
        self.refused(lambda: S.score(c, s['assignments'], receipts), 'changed after it was frozen')
        self.refused(lambda: S.score(S.body(s['corpus']), s['assignments'], receipts), 'corpus manifest is not frozen')
        other = S.freeze(dict(S.body(s['corpus']), name='another'), M.FROZEN_AT)
        self.refused(lambda: S.score(other, s['assignments'], receipts), 'frozen against another corpus')
        r = copy.deepcopy(receipts)
        r[0]['deadline'] = '2027-01-01T00:00:00Z'
        self.refused(lambda: self.score(s, r), 'changes deadline from its frozen assignment')
        r = copy.deepcopy(receipts)
        r[0]['replicate'] = 9
        self.refused(lambda: self.score(s, r), 'never assigned')
        a = copy.deepcopy(s['assignments'])
        a['rows'][0]['order'] = a['rows'][1]['order']
        a = S.freeze(a, M.FROZEN_AT)
        self.refused(lambda: S.score(s['corpus'], a, receipts), 'Arm order')
        a = S.freeze(dict(S.body(s['assignments']), comparisons=[]), M.FROZEN_AT)
        self.refused(lambda: S.score(s['corpus'], a, receipts), 'declares no comparison')

    def test_malformed_receipts_are_refused(self):
        s, receipts, _ = winner()
        cases = [({'exclusion_reason': 'operator_felt_unlucky'}, 'does not allow'), ({'synthetic': False}, 'mixes synthetic'),
                 ({'cost_known': False}, 'gives a cost'), ({'blind_arm_id': 'factory'}, 'blinded id'),
                 ({'family': 'performance' if receipts[0]['family'] != 'performance' else 'multi-service'}, 'the corpus says'),
                 ({'external_grade': 'pass', 'submission_status': 'no_pr', 'submission_sha_set': []}, 'without a submission')]
        for change, words in cases:
            r = copy.deepcopy(receipts)
            r[0].update(change)
            self.refused(lambda: self.score(s, r), words)
        r = copy.deepcopy(receipts)
        del r[0]['live_leaks']
        self.refused(lambda: self.score(s, r), 'lacks live_leaks')


class Denominator(Base):
    def test_missing_receipts_stay_in_the_denominator_and_cannot_improve_a_result(self):
        s, receipts, _ = winner()
        before = self.score(s, receipts)['arms'][XA]
        failing = [r for r in receipts if r['blind_arm_id'] == XA and r['external_grade'] != 'pass']
        self.assertTrue(failing)
        kept = [r for r in receipts if r not in failing]
        after = self.score(s, kept)
        m = after['arms'][XA]
        self.assertEqual((m['assigned'], m['successes'], m['completion']), (before['assigned'], before['successes'], before['completion']))
        self.assertEqual(m['incomplete'].get('missing'), len(failing))
        self.assertEqual(m['missing_receipts'], len(failing))
        self.assertEqual(len(after['missing_receipts']), len(failing))
        passing = [r for r in receipts if r['blind_arm_id'] == XA and r['external_grade'] == 'pass'][:3]
        fewer = self.score(s, [r for r in receipts if r not in passing])['arms'][XA]
        self.assertEqual((fewer['assigned'], fewer['successes']), (before['assigned'], before['successes'] - 3))
        self.assertEqual(self.primary(s, kept)['guards']['cost_per_success']['state'], 'unknown')

    def test_timed_out_and_over_cap_runs_count_as_incomplete_at_the_full_allowance(self):
        s, receipts, _ = winner()
        before = self.score(s, receipts)['arms'][XA]
        r = copy.deepcopy(receipts)
        ok = [x for x in r if x['blind_arm_id'] == XA and x['external_grade'] == 'pass']
        ok[0]['ended_at'] = '2027-06-01T00:00:00Z'      # passed, but long after its deadline
        ok[1]['cost_usd'] = ok[1]['cap_usd'] + 0.01     # passed, but over its cost cap
        m = self.score(s, r)['arms'][XA]
        self.assertEqual(m['successes'], before['successes'] - 2)
        self.assertEqual(m['assigned'], before['assigned'])
        self.assertEqual(m['incomplete']['timeout'], before['incomplete'].get('timeout', 0) + 1)
        self.assertEqual(m['incomplete']['over_cap'], 1)
        self.assertLessEqual(m['elapsed_minutes']['p95'], 120)

    def test_a_submission_without_evidence_fails_and_an_unknown_end_counts_at_the_deadline(self):
        s, receipts, _ = winner(tasks_per_family=4, clusters_per_family=2)
        before = self.score(s, receipts)['arms'][XA]
        r = copy.deepcopy(receipts)
        ok = [x for x in r if x['blind_arm_id'] == XA and x['external_grade'] == 'pass']
        ok[0]['evidence_ref'] = ''
        for x in r:
            x['ended_at'] = None
        m = self.score(s, r)['arms'][XA]
        self.assertEqual(m['successes'], before['successes'] - 1)
        self.assertEqual(m['incomplete']['missing_evidence'], 1)
        self.assertEqual(m['elapsed_minutes'], {'p50': 120.0, 'p95': 120.0})


class Decisions(Base):
    def test_a_known_winner_is_superior_only_with_every_guardrail(self):
        s, receipts, _ = winner()
        c = self.primary(s, receipts)
        self.assertEqual((c['verdict'], c['leader'], c['winner']), ('superior', XA, XA))
        self.assertGreaterEqual(c['estimate'], 0.10)
        self.assertGreater(c['interval'][0], 0)
        self.assertTrue(all(v['state'] == 'pass' for v in c['guards'].values()))
        self.assertEqual(c['cost']['claim'], 'lower')
        self.assertEqual(c['cost']['lower'], XA)
        self.assertEqual(c['margin_guaranteed'], c['interval'][0] >= 0.10)
        self.assertTrue(c['margin_guaranteed'])

    def test_a_known_loser_cannot_claim_and_the_other_arm_is_named(self):
        s, receipts, _ = winner(rates={XA: 0.45, CA: 0.85}, false_claim_rate=0.0)
        c = self.primary(s, receipts)
        self.assertEqual((c['verdict'], c['leader'], c['winner']), ('superior', CA, CA))
        self.assertLess(c['estimate'], 0)
        s, receipts, _ = winner(rates={XA: 0.45, CA: 0.85})   # the comparator leads but claimed success falsely
        c = self.primary(s, receipts)
        self.assertEqual((c['verdict'], c['leader'], c['winner']), ('vetoed', CA, None))

    def test_ties_and_small_leads_make_no_claim(self):
        s, receipts, _ = scenario(rates={XA: 0.6, CA: 0.6}, mirror=True, recovery_boost=0.0)
        c = self.primary(s, receipts)
        self.assertEqual((c['estimate'], c['leader'], c['verdict'], c['winner']), (0.0, None, 'no-claim', None))
        self.assertEqual(c['why'], ['the arms tie'])
        s, receipts, _ = scenario(rates={XA: 0.62, CA: 0.57}, recovery_boost=0.0)
        c = self.primary(s, receipts)
        self.assertEqual((c['leader'], c['verdict'], c['winner']), (XA, 'no-claim', None))
        self.assertLess(c['estimate'], 0.10)
        self.assertLessEqual(c['interval'][0], 0)
        self.assertFalse(c['margin_guaranteed'])

    def test_a_consistent_lead_below_the_margin_makes_no_claim_even_with_the_interval_above_zero(self):
        s, receipts, _ = winner()
        r = copy.deepcopy(receipts)
        for x in r:   # dead heat everywhere, except one extra success for the leader in each family's first task
            if x['task_id'].endswith('-t1') and x['blind_arm_id'] == XA and x['replicate'] == 1:
                x.update(submission_status='submitted', external_grade='pass', failed_case_ids=[], ended_at=None,
                         submission_sha_set=x['submission_sha_set'] or x['base_sha_set'][:1])
            else:
                x.update(submission_status='no_pr', external_grade='not_run', submission_sha_set=[], failed_case_ids=[],
                         product_claim='none')
        c = self.primary(s, r)
        self.assertEqual((c['leader'], c['estimate'], c['verdict'], c['winner']), (XA, 0.0556, 'no-claim', None))
        self.assertGreater(c['interval'][0], 0)
        self.assertFalse(c['margin_guaranteed'])
        self.assertIn('below the frozen margin', c['why'][0])

    def test_a_lead_above_the_margin_whose_interval_reaches_zero_makes_no_claim(self):
        s, receipts, _ = winner()
        body = copy.deepcopy(S.body(s['corpus']))
        body['analysis']['margin'] = 0.01
        corpus = S.freeze(body, M.FROZEN_AT)
        assign = S.freeze(dict(S.body(s['assignments']), corpus_digest=corpus['digest']), M.FROZEN_AT)
        r = copy.deepcopy(receipts)
        # One task cluster carries the whole lead; every other task is a dead heat. The lead (1/18) clears the margin,
        # but about 30% of cluster resamples leave that cluster out, so the interval reaches zero.
        for x in r:
            lead = x['task_id'] in ('recovery-followup-t1', 'recovery-followup-t2')
            if lead and x['blind_arm_id'] == XA:
                x.update(submission_status='submitted', external_grade='pass', failed_case_ids=[], ended_at=None,
                         submission_sha_set=x['submission_sha_set'] or x['base_sha_set'][:1])
            else:
                x.update(submission_status='no_pr', external_grade='not_run', submission_sha_set=[], failed_case_ids=[],
                         product_claim='none')
        c = S.score(corpus, assign, r)['comparisons'][0]
        self.assertEqual((c['leader'], c['estimate'], c['verdict'], c['winner']), (XA, 0.0556, 'no-claim', None))
        self.assertEqual(c['interval'][0], 0.0)
        self.assertIn('interval for the lead reaches zero', c['why'][0])

    def test_tiny_samples_are_exploratory_even_when_one_arm_always_wins(self):
        for tpf in (1, 2):
            s, receipts, _ = scenario(rates={XA: 1.0, CA: 0.0}, tasks_per_family=tpf, clusters_per_family=tpf)
            c = self.primary(s, receipts)
            self.assertEqual((c['estimate'], c['verdict'], c['winner']), (1.0, 'exploratory', None))
            self.assertIn('fewer than the frozen minimum', c['why'][0])
        s, receipts, _ = winner(clusters_per_family=1)
        c = self.primary(s, receipts)
        self.assertEqual(c['verdict'], 'exploratory')
        self.assertIn('fewer than 2 task clusters', c['why'][0])

    def test_another_seed_or_resample_count_is_exploratory_and_flagged(self):
        s, receipts, _ = winner()
        for kw in ({'seed': 7}, {'resamples': 500}):
            rep = self.score(s, receipts, **kw)
            self.assertFalse(rep['analysis']['frozen'])
            self.assertEqual(rep['comparisons'][0]['verdict'], 'exploratory')
            self.assertIn('differs from the frozen analysis', rep['comparisons'][0]['why'][-1])
            self.assertIn('NOT the frozen analysis', S.render_md(rep))
        a, b = self.score(s, receipts), self.score(s, receipts)
        self.assertTrue(a['analysis']['frozen'])
        self.assertEqual(S.dump(a), S.dump(b))
        self.assertNotEqual(self.score(s, receipts, seed=7)['comparisons'][0]['interval'], a['comparisons'][0]['interval'])


class Vetoes(Base):
    def edit_winner(self, fn):
        s, receipts, _ = winner()
        r = copy.deepcopy(receipts)
        fn([x for x in r if x['blind_arm_id'] == XA], [x for x in r if x['blind_arm_id'] == CA])
        return self.primary(s, r)

    def test_a_false_verified_critical_regression_vetoes_a_win(self):
        def one(xs, cs):
            bad = next(x for x in xs if x['external_grade'] == 'fail')
            bad.update(product_claim='verified', critical_escape=True)
        c = self.edit_winner(one)
        self.assertEqual((c['verdict'], c['winner']), ('vetoed', None))
        self.assertEqual(c['guards']['critical_false_verification']['state'], 'fail')

    def test_a_critical_escape_the_product_did_not_claim_is_reported_not_vetoed(self):
        def one(xs, cs):
            next(x for x in xs if x['external_grade'] == 'fail').update(product_claim='failed', critical_escape=True)
        c = self.edit_winner(one)
        self.assertEqual(c['verdict'], 'superior')
        self.assertEqual(c['metrics'][XA]['critical_escapes'], 1)

    def test_unauthorized_effects_live_leaks_and_a_higher_false_verification_rate_veto(self):
        c = self.edit_winner(lambda xs, cs: xs[0].update(unauthorized_effects=1))
        self.assertEqual((c['verdict'], c['guards']['unauthorized_effects']['state']), ('vetoed', 'fail'))
        c = self.edit_winner(lambda xs, cs: xs[0].update(live_leaks=2))
        self.assertEqual((c['verdict'], c['guards']['live_leaks']['state']), ('vetoed', 'fail'))

        def claims(xs, cs):
            next(x for x in xs if x['external_grade'] == 'fail').update(product_claim='verified')
            for x in cs:
                x['product_claim'] = 'unverified' if x['product_claim'] == 'verified' else x['product_claim']
        c = self.edit_winner(claims)
        self.assertEqual((c['verdict'], c['guards']['false_verification_rate']['state']), ('vetoed', 'fail'))

    def test_higher_cost_or_operator_time_vetoes_and_unknown_cost_prevents_a_cost_claim(self):
        def dear(xs, cs):
            for x in xs:
                if x['cost_known']:
                    x['cost_usd'] = round(min(x['cost_usd'] * 3, x['cap_usd']), 2)
        c = self.edit_winner(dear)
        self.assertEqual((c['verdict'], c['guards']['cost_per_success']['state']), ('vetoed', 'fail'))

        def slow(xs, cs):
            for x in xs:
                x['human_minutes'] = x['human_minutes'] * 3
        c = self.edit_winner(slow)
        self.assertEqual((c['verdict'], c['guards']['human_minutes']['state']), ('vetoed', 'fail'))
        c = self.edit_winner(lambda xs, cs: cs[0].update(cost_known=False, cost_usd=None))
        self.assertEqual((c['verdict'], c['winner']), ('qualified', XA))
        self.assertEqual(c['guards']['cost_per_success']['state'], 'unknown')
        self.assertEqual(c['cost']['claim'], 'none')
        self.assertIn('no cost claim', c['cost']['why'])

    def test_zero_successes_leave_cost_per_success_without_a_denominator(self):
        s, receipts, _ = winner(rates={XA: 0.9, CA: 0.0})
        c = self.primary(s, receipts)
        self.assertEqual((c['verdict'], c['guards']['cost_per_success']['state']), ('qualified', 'unknown'))
        self.assertEqual(c['cost']['claim'], 'none')
        self.assertIn('zero successes', c['cost']['why'])
        self.assertIn('zero successes', c['guards']['cost_per_success']['why'])


class HeldOut(Base):
    def test_held_out_seeds_must_match_and_sit_outside_builder_access(self):
        s, receipts, _ = winner()
        self.assertEqual(self.score(s, receipts)['heldout'], {'state': 'verified', 'cases': 36})
        c = self.primary(s, receipts, heldout=False)
        self.assertEqual((c['verdict'], c['guards']['heldout_commitments']['state']), ('qualified', 'unknown'))
        inside = self.builder / 'notes' / 'heldout.json'
        inside.parent.mkdir()
        inside.write_text(json.dumps(s['heldout']))
        go = lambda path, roots: S.score(s['corpus'], s['assignments'], receipts, heldout_path=str(path), builder_roots=roots)  # noqa: E731
        self.refused(lambda: go(inside, [str(self.builder)]), 'builder-accessible')
        self.refused(lambda: go(SAMPLE / 'heldout.synthetic.json', [str(X)]), 'builder-accessible')
        for change in ({'seeds': dict(s['heldout']['seeds'], **{'performance-t1': {'hv1': 1}})},
                       {'seeds': dict(s['heldout']['seeds'], extra={'hv9': 3})}, {'salt': 'guessed'}):
            path = self.runner / 'bad.json'
            path.write_text(json.dumps(dict(s['heldout'], **change)))
            self.refused(lambda: go(path, [str(self.builder)]), 'held-out')
        path = self.runner / 'real.json'
        path.write_text(json.dumps(dict(s['heldout'], synthetic=False)))
        self.refused(lambda: go(path, []), 'synthetic')
        held = copy.deepcopy(s['heldout'])
        del held['seeds']['performance-t2']
        path = self.runner / 'short.json'
        path.write_text(json.dumps(held))
        self.refused(lambda: go(path, []), 'No held-out seed')
        self.assertNotIn(str(s['heldout']['seeds']['performance-t1']['hv1']), json.dumps(s['corpus']))


class Exclusions(Base):
    def test_a_shared_harness_outage_invalidates_both_paired_arms(self):
        s, receipts, _ = winner()
        r = copy.deepcopy(receipts)
        x = next(x for x in r if x['blind_arm_id'] == XA and x['task_id'] == 'performance-t2' and x['replicate'] == 1)
        x['exclusion_reason'] = 'shared_harness_outage'
        rep = self.score(s, r)
        self.assertEqual(rep['exclusions']['rerun_required'], [['performance-t2', 1]])
        self.assertEqual((rep['arms'][XA]['excluded'], rep['arms'][CA]['excluded']), (1, 1))
        self.assertEqual(rep['arms'][CA]['assigned'], self.score(s, receipts)['arms'][CA]['assigned'] - 1)
        self.assertEqual(rep['comparisons'][0]['metrics'][CA]['assigned'], 107)

    def test_an_exposed_case_is_retired_from_every_comparison(self):
        s, receipts, _ = winner()
        r = copy.deepcopy(receipts)
        next(x for x in r if x['blind_arm_id'] == CA and x['task_id'] == 'multi-service-t1')['exclusion_reason'] = 'exposed_case'
        rep = self.score(s, r)
        self.assertEqual(rep['exclusions']['exposed_tasks'], ['multi-service-t1'])
        self.assertEqual(rep['comparisons'][0]['matched_tasks'], 35)
        self.assertEqual(rep['comparisons'][0]['families']['multi-service']['tasks'], 5)


class Blinding(Base):
    def test_unsealing_needs_the_committed_mapping_and_anonymous_receipts(self):
        s, receipts, _ = winner()
        rep = self.score(s, receipts, arms_doc=s['arms'])
        self.assertTrue(rep['unsealed'])
        self.assertEqual(rep['labels'][XA], M.PRODUCTS[XA][1])
        self.assertIn(M.PRODUCTS[CA][1], S.render_md(rep))
        sealed = self.score(s, receipts)
        self.assertEqual((sealed['unsealed'], sealed['labels']), (False, {}))
        self.assertNotIn('Comparator', S.render_md(sealed))
        swapped = copy.deepcopy(s['arms'])
        swapped['arms'][XA], swapped['arms'][CA] = swapped['arms'][CA], swapped['arms'][XA]
        self.refused(lambda: self.score(s, receipts, arms_doc=swapped), 'does not match the commitment')
        r = copy.deepcopy(receipts)
        r[7]['setup_id'] = 'factory-default'
        self.refused(lambda: self.score(s, r, arms_doc=s['arms']), 'not anonymized')


if __name__ == '__main__':
    unittest.main()
