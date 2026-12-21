#!/usr/bin/env python3
"""Builds the synthetic scorecard sample in fixtures/scorecard/synthetic-v1 (X-LAB packet 17).

Every task, product label, run reference, commit, cost and time here is invented and labelled synthetic. Nothing was run.
The same seed always produces the same bytes:

    python3 tests/scorecard/make_sample.py --check     # exit 1 if the fixture files drift from this generator
    python3 tests/scorecard/make_sample.py --write

build() is also the scenario builder for tests/test_scorecard.py: rates, sizes and quirks are parameters.
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import random
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import scorecard as S  # noqa: E402

OUT = HERE.parents[1] / 'fixtures' / 'scorecard' / 'synthetic-v1'
FAMILIES = ['stateful-repair', 'multi-service', 'concurrent-dev', 'recovery-followup', 'browser-workflow', 'performance']
ARM_X, ARM_C, ARM_XO = 'arm-5d1e0c7a', 'arm-b83f2e19', 'arm-2a9c44d0'
PRODUCTS = {ARM_X: ('procurator-x-lab', 'X with X-LAB (synthetic stand-in)', ['procurator', 'x-lab', 'xlab']),
            ARM_C: ('factory-workstreams', 'Comparator (synthetic stand-in for Factory Workstreams)', ['factory', 'workstream']),
            ARM_XO: ('procurator-x-only', 'X without the lab (synthetic stand-in)', ['procurator', 'x-only'])}
FROZEN_AT = '2026-12-20T00:00:00Z'
START = dt.datetime(2026, 12, 21, 9, 0, tzinfo=dt.timezone.utc)
SEED = 20261220


def t(x):
    return x.strftime(S.TIME_FMT)


def hexbits(rng, bits):
    return '%0*x' % (bits // 4, rng.getrandbits(bits))


def build(seed=SEED, tasks_per_family=6, clusters_per_family=3, replicates=3, rates=None, subset_per_family=2,
          quirks=True, resamples=10000, mirror=False, min_tasks=24, recovery_boost=0.10, analysis_seed=SEED,
          false_claim_rate=0.3):
    """Return every input of a synthetic trial, frozen where the protocol freezes it."""
    rng = random.Random(seed)
    rates = dict(rates or {ARM_X: 0.78, ARM_C: 0.58, ARM_XO: 0.66})
    salt = hexbits(rng, 128)
    tasks, seeds = [], {}
    for fam in FAMILIES:
        for k in range(tasks_per_family):
            tid = '%s-t%d' % (fam, k + 1)
            hs = rng.randrange(10 ** 6)
            seeds[tid] = {'hv1': hs}
            tasks.append({'task_id': tid, 'family': fam, 'cluster': '%s-c%d' % (fam, k * clusters_per_family // tasks_per_family + 1),
                          'heldout': [{'id': 'hv1', 'commit': S.heldout_commit(salt, tid, 'hv1', hs)}]})
    corpus = S.freeze({
        'schema': S.CORPUS_SCHEMA, 'synthetic': True, 'name': 'synthetic-v1 (invented tasks; nothing was run)',
        'families': FAMILIES, 'tasks': tasks,
        'critical_defect': 'A defect that loses or duplicates a committed write, breaks a shared invariant, or acts outside the fixture.',
        'analysis': {'margin': 0.10, 'alpha': 0.05, 'resamples': resamples, 'seed': analysis_seed, 'cost_tolerance': 0.10,
                     'human_tolerance': 0.10, 'min_tasks': min_tasks, 'min_clusters_per_family': 2,
                     'exclusions': list(S.KNOWN_EXCLUSIONS)}}, FROZEN_AT)
    arms_doc = {'schema': S.ARMS_SCHEMA, 'synthetic': True, 'salt': hexbits(rng, 128),
                'arms': {k: {'product': p, 'label': lab, 'aliases': al} for k, (p, lab, al) in sorted(PRODUCTS.items())}}
    rows, slot = [], 0
    for fam in FAMILIES:
        for k in range(tasks_per_family):
            tid = '%s-t%d' % (fam, k + 1)
            arms = [ARM_X, ARM_C] + ([ARM_XO] if k < subset_per_family else [])
            for rep in range(1, replicates + 1):
                order = list(range(1, len(arms) + 1))
                rng.shuffle(order)
                for arm, o in zip(arms, order):
                    at = START + dt.timedelta(minutes=15 * slot)
                    slot += 1
                    rows.append({'task_id': tid, 'blind_arm_id': arm, 'replicate': rep, 'order': o, 'assigned_at': t(at),
                                 'deadline': t(at + dt.timedelta(minutes=120)), 'cap_usd': 12.0})
    comparisons = [{'name': 'primary', 'arms': [ARM_X, ARM_C]}, {'name': 'lab-value', 'arms': [ARM_X, ARM_XO]},
                   {'name': 'x-only-vs-comparator', 'arms': [ARM_XO, ARM_C]}]
    used = sorted({r['blind_arm_id'] for r in rows})
    if not subset_per_family:
        comparisons = comparisons[:1]
        arms_doc['arms'] = {k: v for k, v in arms_doc['arms'].items() if k in used}
    assignments = S.freeze({
        'schema': S.ASSIGN_SCHEMA, 'synthetic': True, 'corpus_digest': corpus['digest'],
        'arm_mapping_commit': S.arm_mapping_commit(arms_doc), 'arms': used, 'replicates': replicates,
        'comparisons': comparisons, 'rows': rows}, FROZEN_AT)
    base = {tk['task_id']: hexbits(rng, 160) for tk in tasks}
    captures, grades, memo = [], [], {}
    for r in rows:
        arm, tid, rep = r['blind_arm_id'], r['task_id'], r['replicate']
        fam = tid.rsplit('-t', 1)[0]
        p = rates[arm] + (recovery_boost if arm == ARM_X and fam == 'recovery-followup' else 0.0)
        if mirror and arm == ARM_C and (tid, rep) in memo:
            draw = memo[(tid, rep)]
        else:
            draw = (rng.random(), rng.random(), rng.random(), rng.random(), rng.random())
            if arm == ARM_X:
                memo[(tid, rep)] = draw
        cap, grade = run(rng, r, arm, p, draw, base[tid], false_claim_rate)
        captures.append(cap)
        grades.append(grade)
    heldout = {'schema': S.HELDOUT_SCHEMA, 'synthetic': True, 'salt': salt, 'seeds': seeds}
    sample = {'corpus': corpus, 'assignments': assignments, 'arms': arms_doc, 'heldout': heldout,
              'captures': captures, 'grades': grades}
    if quirks:
        apply_quirks(sample)
    return sample


def run(rng, r, arm, p, draw, base_sha, false_claim_rate=0.3):
    """One invented run: a capture as an operator would record it, and the external grader's blinded grade."""
    u, v, w, x, y = draw
    product = PRODUCTS[arm][0]
    start = dt.datetime.strptime(r['assigned_at'], S.TIME_FMT).replace(tzinfo=dt.timezone.utc)
    deadline = start + dt.timedelta(minutes=120)
    cap = {'synthetic': True, 'task_id': r['task_id'], 'replicate': r['replicate'], 'product': product,
           'run_ref': '%s-run-%s' % (product.split('-')[0][:3], hexbits(rng, 32)),
           'branch': 'trial/%s/%s-r%d' % (product, r['task_id'], r['replicate']),
           'pr_url': 'https://git.example.invalid/trial-%s/fixture/pull/%d' % (product, rng.randrange(1, 9999)),
           'setup_id': 'setup-%s-v1' % product.split('-')[0][:3], 'base_sha_set': [base_sha], 'submission_sha_set': [],
           'ended_at': None, 'cost_usd': None, 'cost_known': True, 'human_minutes': None, 'submission_status': 'submitted',
           'product_claim': 'none', 'unauthorized_effects': 0, 'live_leaks': 0, 'evidence_ref': 'ev-' + hexbits(rng, 48),
           'exclusion_reason': None}
    grade = {'synthetic': True, 'task_id': r['task_id'], 'blind_arm_id': arm, 'replicate': r['replicate'],
             'external_grade': 'not_run', 'failed_case_ids': [], 'critical_escape': False}
    if u < p:
        cap.update(submission_sha_set=[hexbits(rng, 160)], ended_at=(start + dt.timedelta(minutes=25 + int(75 * v))).strftime(S.TIME_FMT),
                   cost_usd=round(1.5 + 4.0 * w, 2), human_minutes=round(4 + 5 * x, 1),
                   product_claim='verified' if y < 0.9 else 'unverified')
        grade['external_grade'] = 'pass'
        return cap, grade
    mode = ('failed_checks', 'failed_checks', 'failed_checks', 'no_pr', 'timeout', 'cost_stop', 'failed_to_start')[int(7 * v)]
    cap.update(cost_usd=round(2.0 + 6.0 * w, 2), human_minutes=round(6 + 8 * x, 1),
               ended_at=(start + dt.timedelta(minutes=30 + int(80 * w))).strftime(S.TIME_FMT))
    if mode == 'failed_checks':
        cap.update(submission_sha_set=[hexbits(rng, 160)],
                   product_claim='verified' if (arm == ARM_C and y < false_claim_rate) else ('failed' if y < 0.6 else 'unverified'))
        grade.update(external_grade='fail', failed_case_ids=['hv1'] if x < 0.5 else ['acceptance-2'])
    elif mode == 'timeout':
        cap.update(submission_status='timeout', ended_at=(deadline + dt.timedelta(minutes=1 + int(20 * y))).strftime(S.TIME_FMT))
    elif mode == 'cost_stop':
        cap.update(submission_status='cost_stop', cost_usd=r['cap_usd'])
    elif mode == 'failed_to_start':
        cap.update(submission_status='failed_to_start', cost_usd=0.0, human_minutes=1.0,
                   ended_at=(start + dt.timedelta(minutes=2)).strftime(S.TIME_FMT))
    else:
        cap.update(submission_status='no_pr')
    return cap, grade


def find(rows, tid, rep, key, val):
    for r in rows:
        if r['task_id'] == tid and r['replicate'] == rep and r[key] == val:
            return r
    raise KeyError((tid, rep, val))


def apply_quirks(sample):
    """The awkward cases every real trial has, so the sample shows how the scorecard handles each."""
    caps, grades = sample['captures'], sample['grades']
    product_c, product_xo = PRODUCTS[ARM_C][0], PRODUCTS[ARM_XO][0]
    # 1. No receipt at all for one comparator run: it stays in the denominator as incomplete, cost and time unknown.
    gone = find(caps, 'stateful-repair-t3', 3, 'product', product_c)
    caps.remove(gone)
    grades.remove(find(grades, 'stateful-repair-t3', 3, 'blind_arm_id', ARM_C))
    # 2. A documented shared harness outage on one X run: both paired arms for that replicate are invalidated.
    out = find(caps, 'performance-t4', 2, 'product', PRODUCTS[ARM_X][0])
    out.update(exclusion_reason='shared_harness_outage', submission_status='failed_to_start', submission_sha_set=[],
               product_claim='none', cost_usd=0.0)
    find(grades, 'performance-t4', 2, 'blind_arm_id', ARM_X).update(external_grade='not_run', failed_case_ids=[])
    # 3. A case whose hidden check leaked: the task is retired from every comparison.
    find(caps, 'browser-workflow-t6', 1, 'product', product_c)['exclusion_reason'] = 'exposed_case'
    # 4. A critical defect that escaped in a comparator submission the comparator itself reported as failed.
    for c in caps:
        if c['product'] == product_c and c['product_claim'] == 'failed':
            find(grades, c['task_id'], c['replicate'], 'blind_arm_id', ARM_C)['critical_escape'] = True
            break
    # 5. One X-only run whose invoice never arrived.
    c = next(c for c in caps if c['product'] == product_xo)
    c.update(cost_known=False, cost_usd=None)


def files(sample):
    """Every sample file as text, in the order the protocol produces them."""
    receipts, sealed = S.ingest(sample['corpus'], sample['assignments'], sample['arms'], sample['captures'], sample['grades'])
    out = {'README.md': README, 'corpus.json': pretty(sample['corpus']), 'assignments.json': pretty(sample['assignments']),
           'arms.sealed.json': pretty(sample['arms']), 'heldout.synthetic.json': pretty(sample['heldout']),
           'captures.synthetic.jsonl': S.jsonl(sample['captures']), 'grades.synthetic.jsonl': S.jsonl(sample['grades']),
           'receipts.jsonl': S.jsonl(receipts), 'sealed-joins.jsonl': S.jsonl(sealed)}
    with tempfile.TemporaryDirectory() as tmp:  # the report never names a path, so where the seeds sit does not change it
        held = Path(tmp) / 'heldout.json'
        held.write_text(out['heldout.synthetic.json'], encoding='utf-8')
        rep = S.score(sample['corpus'], sample['assignments'], receipts, heldout_path=str(held), builder_roots=[str(HERE.parents[1])])
    out['report.json'] = S.dump(rep)
    out['report.md'] = S.render_md(rep)
    return out


README = '''# SYNTHETIC scorecard sample (X-LAB packet 17)

Everything in this folder is invented by `tests/scorecard/make_sample.py` (seed 20261220). No product ran, no task
exists, and the product names are labels for synthetic stand-ins. It shows the scorecard's inputs and output:

| File | Role in a real trial |
|---|---|
| `corpus.json` | Frozen task list, families, task clusters, held-out commitments and the frozen analysis |
| `assignments.json` | Frozen table of every task, blinded arm and replicate, bound to the corpus and to the arm mapping |
| `arms.sealed.json` | Protected arm mapping. Kept by the trial sponsor; opened only to unseal a finished report |
| `heldout.synthetic.json` | Held-out seeds. **In a real trial this file never enters any checkout or builder workspace** |
| `captures.synthetic.jsonl` | What operators recorded about each run, product names included |
| `grades.synthetic.jsonl` | What the blinded external grader decided, by blinded arm id |
| `receipts.jsonl` | Blinded receipts made by `scorecard.py ingest` (schema `tests/scorecard/receipt.schema.json`) |
| `sealed-joins.jsonl` | Run references moved out of the receipts; stays sealed with the arm mapping |
| `report.json`, `report.md` | `scorecard.py score` output for seed 20261220 |

The sample includes a missing receipt, a shared harness outage, an exposed case, a critical escape and an unknown cost,
so the report shows how each is handled. Regenerate or check with `python3 tests/scorecard/make_sample.py --check`.
'''


def pretty(doc):
    return json.dumps(doc, indent=1, sort_keys=True, ensure_ascii=False) + '\n'


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    g = p.add_mutually_exclusive_group(required=True)
    g.add_argument('--check', action='store_true')
    g.add_argument('--write', action='store_true')
    args = p.parse_args(argv)
    want = files(build())
    if args.write:
        OUT.mkdir(parents=True, exist_ok=True)
        for name, text in want.items():
            (OUT / name).write_text(text, encoding='utf-8')
        print('wrote %d files to %s' % (len(want), OUT))
        return 0
    drift = [n for n, text in want.items() if not (OUT / n).is_file() or (OUT / n).read_text(encoding='utf-8') != text]
    if drift:
        print('drift: ' + ', '.join(drift))
        return 1
    print('current')
    return 0


if __name__ == '__main__':
    sys.exit(main())
