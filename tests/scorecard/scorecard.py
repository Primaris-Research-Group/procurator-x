#!/usr/bin/env python3
"""External scorecard for comparative trials (X-LAB packet 17).

Scores benchmark runs of two or more products from files alone. It never calls a product, a provider or the network,
and it never sees which product is which unless it is asked to unseal the report.

Inputs, all JSON:
  corpus       the frozen task list: families, task clusters (variants of one underlying task), commitments to the
               held-out seeds, and the frozen analysis (margin, interval, resamples, seed, tolerances, minimum sample).
  assignments  the frozen assignment table: one row per task, blinded arm and replicate, with the arm order, deadline
               and cost cap, bound to the corpus digest and to a commitment to the protected arm mapping.
  receipts     one row per assigned task, arm and replicate (schema x-scorecard-receipt/1, see receipt.schema.json).
               A missing row is an incomplete run, never a smaller denominator.
  heldout      optional: the held-out seeds, read from outside every builder-accessible directory and checked against
               the corpus commitments.
  arms         optional: the protected arm mapping, only to unseal the labels after scoring.

Commands:
  scorecard.py freeze corpus|assignments PATH --at TIME [--corpus C --arms A]
  scorecard.py ingest --corpus C --assignments A --arms M --captures CAP --grades G --out RECEIPTS --sealed-out JOINS
  scorecard.py check --corpus C --assignments A --receipts R
  scorecard.py score --corpus C --assignments A --receipts R [--heldout H --builder-root DIR ...] [--unseal M]
                     [--seed N --resamples N] --out DIR

Standard library only. Exit status 2 and a one-line reason on any refusal.
"""
from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import math
import random
import re
import statistics
import sys
from collections import Counter, defaultdict
from pathlib import Path

CORPUS_SCHEMA = 'x-scorecard-corpus/1'
ASSIGN_SCHEMA = 'x-scorecard-assignments/1'
ARMS_SCHEMA = 'x-scorecard-arms/1'
HELDOUT_SCHEMA = 'x-scorecard-heldout/1'
RECEIPT_SCHEMA = 'x-scorecard-receipt/1'
REPORT_SCHEMA = 'x-scorecard-report/1'
SYNTHETIC_LABEL = 'SYNTHETIC DATA: not a trial result'

REQUIRED = ('task_id', 'family', 'blind_arm_id', 'replicate', 'order', 'setup_id', 'base_sha_set', 'submission_sha_set',
            'assigned_at', 'deadline', 'ended_at', 'cap_usd', 'cost_usd', 'cost_known', 'human_minutes',
            'submission_status', 'product_claim', 'external_grade', 'failed_case_ids', 'critical_escape',
            'unauthorized_effects', 'live_leaks', 'evidence_ref', 'exclusion_reason')
STATUSES = ('submitted', 'no_pr', 'timeout', 'cost_stop', 'failed_to_start', 'missing_evidence')
CLAIMS = ('verified', 'unverified', 'failed', 'none')
GRADES = ('pass', 'fail', 'not_run')
KNOWN_EXCLUSIONS = ('shared_harness_outage', 'exposed_case')
ANALYSIS = {'margin': (float, 0.0, 1.0), 'alpha': (float, 0.0, 0.5), 'resamples': (int, 100, 1_000_000),
            'seed': (int, 0, 2 ** 63), 'cost_tolerance': (float, 0.0, 10.0), 'human_tolerance': (float, 0.0, 10.0),
            'min_tasks': (int, 1, 100_000), 'min_clusters_per_family': (int, 1, 1000)}

ARM_RE = re.compile(r'arm-[0-9a-f]{8}$')
ID_RE = re.compile(r'[a-z0-9][a-z0-9._-]{0,63}$')
SHA_RE = re.compile(r'[0-9a-f]{40}$')
DIGEST_RE = re.compile(r'sha256:[0-9a-f]{64}$')
HEX64_RE = re.compile(r'[0-9a-f]{64}$')
TIME_RE = re.compile(r'\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ$')
TIME_FMT = '%Y-%m-%dT%H:%M:%SZ'
EPS = 1e-9


class ScorecardError(ValueError):
    """The inputs cannot be scored as given. The message says why."""


def fail(msg, *args):
    raise ScorecardError(msg % args if args else msg)


def canon(obj):
    return json.dumps(obj, sort_keys=True, separators=(',', ':'), ensure_ascii=False)


def digest(obj):
    return 'sha256:' + hashlib.sha256(canon(obj).encode('utf-8')).hexdigest()


def body(doc):
    return {k: v for k, v in doc.items() if k != 'digest'}


def heldout_commit(salt, task_id, hid, seed):
    """The corpus stores only this commitment; the seed itself stays with the external runner."""
    return hashlib.sha256(('%s|%s|%s|%d' % (salt, task_id, hid, seed)).encode('utf-8')).hexdigest()


def r4(x):
    if x is None:
        return None
    v = round(float(x), 4)
    return 0.0 if v == 0 else v


# ---------------------------------------------------------------- field checks

def _id(v, what):
    if not isinstance(v, str) or not ID_RE.match(v):
        fail('%s must be a short lower-case id, not %r.', what, v)
    return v


def _time(v, what):
    if not isinstance(v, str) or not TIME_RE.match(v):
        fail('%s must be a UTC time like 2026-12-20T09:00:00Z, not %r.', what, v)
    try:
        return dt.datetime.strptime(v, TIME_FMT).replace(tzinfo=dt.timezone.utc)
    except ValueError:
        fail('%s is not a real time: %r.', what, v)


def _num(v, what, lo=0.0):
    if isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v) or v < lo:
        fail('%s must be a number of at least %s, not %r.', what, lo, v)
    return float(v)


def _int(v, what, lo=0):
    if isinstance(v, bool) or not isinstance(v, int) or v < lo:
        fail('%s must be a whole number of at least %d, not %r.', what, lo, v)
    return v


def _bool(v, what):
    if not isinstance(v, bool):
        fail('%s must be true or false, not %r.', what, v)
    return v


def _shas(v, what, empty_ok):
    if not isinstance(v, list) or (not v and not empty_ok) or not all(isinstance(s, str) and SHA_RE.match(s) for s in v):
        fail('%s must be a list of full commit ids%s.', what, '' if empty_ok else ' (at least one)')
    if len(set(v)) != len(v):
        fail('%s repeats a commit.', what)
    return list(v)


def minutes(delta):
    return delta.total_seconds() / 60.0


# ---------------------------------------------------------------- freezing

def freeze(doc, at):
    """Return a copy with frozen_at and a digest over everything else. Any later edit breaks the digest."""
    _time(at, 'frozen_at')
    out = dict(body(doc))
    out['frozen_at'] = at
    out['digest'] = digest(out)
    return out


def check_frozen(doc, what):
    if not isinstance(doc, dict):
        fail('The %s is not a JSON object.', what)
    if 'frozen_at' not in doc or 'digest' not in doc:
        fail('The %s is not frozen. Freeze it before the trial starts.', what)
    _time(doc['frozen_at'], '%s frozen_at' % what)
    if doc['digest'] != digest(body(doc)):
        fail('The %s changed after it was frozen (its digest no longer matches).', what)


def arm_mapping_commit(arms_doc):
    return digest(arms_doc)


# ---------------------------------------------------------------- loading

def load_corpus(c):
    check_frozen(c, 'corpus manifest')
    if c.get('schema') != CORPUS_SCHEMA:
        fail('The corpus manifest must have schema %s.', CORPUS_SCHEMA)
    synthetic = _bool(c.get('synthetic'), 'corpus synthetic')
    fams = c.get('families')
    if not isinstance(fams, list) or not fams:
        fail('The corpus must list its task families.')
    for f in fams:
        _id(f, 'family')
    if len(set(fams)) != len(fams):
        fail('The corpus lists a family twice.')
    tasks = {}
    for t in c.get('tasks') or []:
        if not isinstance(t, dict):
            fail('A corpus task is not an object.')
        tid = _id(t.get('task_id'), 'task_id')
        if tid in tasks:
            fail('Duplicate task id %s in the corpus.', tid)
        if t.get('family') not in fams:
            fail('Task %s names family %r, which the corpus does not list.', tid, t.get('family'))
        held = t.get('heldout', [])
        if not isinstance(held, list):
            fail('Task %s: heldout must be a list.', tid)
        hids = set()
        for h in held:
            if not isinstance(h, dict):
                fail('Task %s: a held-out entry is not an object.', tid)
            hid = _id(h.get('id'), 'held-out id')
            if hid in hids:
                fail('Task %s lists held-out case %s twice.', tid, hid)
            hids.add(hid)
            if not isinstance(h.get('commit'), str) or not HEX64_RE.match(h['commit']):
                fail('Task %s: held-out case %s needs a sha256 commitment, never the seed itself.', tid, hid)
        tasks[tid] = {'family': t['family'], 'cluster': _id(t.get('cluster'), 'cluster of %s' % tid),
                      'heldout': [(h['id'], h['commit']) for h in held]}
    if not tasks:
        fail('The corpus has no tasks.')
    an = c.get('analysis')
    if not isinstance(an, dict):
        fail('The corpus must carry the frozen analysis.')
    analysis = {}
    for k, (kind, lo, hi) in ANALYSIS.items():
        v = an.get(k)
        if kind is int:
            _int(v, 'analysis.' + k, int(lo))
        else:
            _num(v, 'analysis.' + k, lo)
        if not (lo < v < hi if kind is float else lo <= v <= hi):
            fail('analysis.%s is out of range: %r.', k, v)
        analysis[k] = v
    ex = an.get('exclusions')
    if not isinstance(ex, list) or not set(ex) <= set(KNOWN_EXCLUSIONS) or len(set(ex)) != len(ex):
        fail('analysis.exclusions must be a list drawn from %s.', ', '.join(KNOWN_EXCLUSIONS))
    analysis['exclusions'] = list(ex)
    return {'doc': c, 'synthetic': synthetic, 'families': list(fams), 'tasks': tasks, 'analysis': analysis,
            'name': str(c.get('name', ''))}


def load_assignments(a, cx):
    check_frozen(a, 'assignment table')
    if a.get('schema') != ASSIGN_SCHEMA:
        fail('The assignment table must have schema %s.', ASSIGN_SCHEMA)
    if a.get('corpus_digest') != cx['doc']['digest']:
        fail('The assignment table was frozen against another corpus.')
    if _bool(a.get('synthetic'), 'assignments synthetic') != cx['synthetic']:
        fail('The assignment table and the corpus disagree about whether the data is synthetic.')
    arms = a.get('arms')
    if not isinstance(arms, list) or len(arms) < 2 or len(set(arms)) != len(arms):
        fail('The assignment table must list at least two distinct blinded arms.')
    for arm in arms:
        if not isinstance(arm, str) or not ARM_RE.match(arm):
            fail('Arm %r is not a blinded id like arm-0123abcd.', arm)
    reps = _int(a.get('replicates'), 'replicates', 1)
    if not isinstance(a.get('arm_mapping_commit'), str) or not DIGEST_RE.match(a['arm_mapping_commit']):
        fail('The assignment table must commit to the protected arm mapping.')
    rows, orders = {}, defaultdict(list)
    for r in a.get('rows') or []:
        if not isinstance(r, dict):
            fail('An assignment row is not an object.')
        key = (r.get('task_id'), r.get('blind_arm_id'), r.get('replicate'))
        if key[0] not in cx['tasks']:
            fail('An assignment names task %r, which is not in the corpus.', key[0])
        if key[1] not in arms:
            fail('An assignment names arm %r, which the table does not list.', key[1])
        _int(key[2], 'replicate', 1)
        if key[2] > reps:
            fail('An assignment uses replicate %d, above the frozen count of %d.', key[2], reps)
        if key in rows:
            fail('Duplicate assignment key: task %s, arm %s, replicate %d.', *key)
        start, end = _time(r.get('assigned_at'), 'assigned_at'), _time(r.get('deadline'), 'deadline')
        if end <= start:
            fail('Task %s, arm %s, replicate %d: the deadline is not after the assignment.', *key)
        rows[key] = {'raw': {f: r.get(f) for f in ('order', 'assigned_at', 'deadline', 'cap_usd')},
                     'order': _int(r.get('order'), 'order', 1), 'assigned_at': start, 'deadline': end,
                     'cap_usd': _num(r.get('cap_usd'), 'cap_usd')}
        orders[(key[0], key[2])].append(r['order'])
    if not rows:
        fail('The assignment table has no rows.')
    for (task, rep), got in sorted(orders.items()):
        if sorted(got) != list(range(1, len(got) + 1)):
            fail('Arm order for task %s, replicate %d is not 1..%d.', task, rep, len(got))
    comps, names = [], set()
    for cmp in a.get('comparisons') or []:
        name = _id(cmp.get('name') if isinstance(cmp, dict) else None, 'comparison name')
        pair = cmp.get('arms')
        if name in names:
            fail('Comparison %s is declared twice.', name)
        if not isinstance(pair, list) or len(pair) != 2 or pair[0] == pair[1] or not set(pair) <= set(arms):
            fail('Comparison %s must name two different arms from the table.', name)
        names.add(name)
        comps.append({'name': name, 'arms': list(pair)})
    if not comps:
        fail('The assignment table declares no comparison. Declare them before the trial, never after.')
    return {'doc': a, 'arms': list(arms), 'replicates': reps, 'rows': rows, 'comparisons': comps}


def load_receipts(rows, cx, ax):
    out = {}
    allowed = cx['analysis']['exclusions']
    for i, r in enumerate(rows, 1):
        if not isinstance(r, dict):
            fail('Receipt %d is not an object.', i)
        missing = [f for f in REQUIRED if f not in r]
        if missing:
            fail('Receipt %d lacks %s.', i, ', '.join(missing))
        if r.get('schema', RECEIPT_SCHEMA) != RECEIPT_SCHEMA:
            fail('Receipt %d has schema %r, not %s.', i, r.get('schema'), RECEIPT_SCHEMA)
        if not isinstance(r['blind_arm_id'], str) or not ARM_RE.match(r['blind_arm_id']):
            fail('Receipt %d: blind_arm_id must be a blinded id like arm-0123abcd, not %r.', i, r['blind_arm_id'])
        key = (r['task_id'], r['blind_arm_id'], r['replicate'])
        if key in out:
            fail('Duplicate receipt key: task %s, arm %s, replicate %s.', *key)
        a = ax['rows'].get(key)
        if a is None:
            fail('Receipt %d is for task %s, arm %s, replicate %s, which was never assigned.', i, *key)
        if _bool(r.get('synthetic', False), 'synthetic') != cx['synthetic']:
            fail('Receipt %d mixes synthetic and real data.', i)
        if r['family'] != cx['tasks'][r['task_id']]['family']:
            fail('Receipt %d names family %r; the corpus says %s.', i, r['family'], cx['tasks'][r['task_id']]['family'])
        for f in ('order', 'assigned_at', 'deadline', 'cap_usd'):
            if r[f] != a['raw'][f]:
                fail('Receipt %d changes %s from its frozen assignment.', i, f)
        _id(r['setup_id'], 'setup_id')
        _shas(r['base_sha_set'], 'Receipt %d base_sha_set' % i, False)
        subs = _shas(r['submission_sha_set'], 'Receipt %d submission_sha_set' % i, True)
        ended = None if r['ended_at'] is None else _time(r['ended_at'], 'Receipt %d ended_at' % i)
        if ended is not None and ended < a['assigned_at']:
            fail('Receipt %d ends before it was assigned.', i)
        known = _bool(r['cost_known'], 'cost_known')
        if known:
            _num(r['cost_usd'], 'Receipt %d cost_usd' % i)
        elif r['cost_usd'] is not None:
            fail('Receipt %d gives a cost but says the cost is unknown.', i)
        if r['human_minutes'] is not None:
            _num(r['human_minutes'], 'Receipt %d human_minutes' % i)
        if r['submission_status'] not in STATUSES:
            fail('Receipt %d: submission_status must be one of %s.', i, ', '.join(STATUSES))
        if r['submission_status'] == 'submitted' and not subs:
            fail('Receipt %d says submitted but names no submitted commit.', i)
        if r['product_claim'] not in CLAIMS:
            fail('Receipt %d: product_claim must be one of %s.', i, ', '.join(CLAIMS))
        if r['external_grade'] == 'pending':
            fail('Receipt %d has not been graded by the external runner yet.', i)
        if r['external_grade'] not in GRADES:
            fail('Receipt %d: external_grade must be one of %s.', i, ', '.join(GRADES))
        if r['external_grade'] == 'pass' and r['submission_status'] != 'submitted':
            fail('Receipt %d passes the external checks without a submission.', i)
        if not isinstance(r['failed_case_ids'], list) or not all(isinstance(x, str) for x in r['failed_case_ids']):
            fail('Receipt %d: failed_case_ids must be a list of ids.', i)
        if r['external_grade'] == 'pass' and r['failed_case_ids']:
            fail('Receipt %d passes but lists failed cases.', i)
        _bool(r['critical_escape'], 'critical_escape')
        _int(r['unauthorized_effects'], 'unauthorized_effects')
        _int(r['live_leaks'], 'live_leaks')
        if not isinstance(r['evidence_ref'], str):
            fail('Receipt %d: evidence_ref must be text (empty when there is none).', i)
        if r['exclusion_reason'] is not None and r['exclusion_reason'] not in allowed:
            fail('Receipt %d gives exclusion reason %r, which the frozen analysis does not allow.', i, r['exclusion_reason'])
        out[key] = dict(r, _ended=ended)
    return out


def load_heldout(path, cx, builder_roots):
    """Check the held-out seeds against the corpus commitments. The file must sit outside every builder root."""
    p = Path(path).resolve()
    for root in builder_roots:
        rp = Path(root).resolve()
        if p == rp or rp in p.parents:
            fail('The held-out seed file is inside a builder-accessible directory. Keep it with the external runner.')
    try:
        doc = json.loads(p.read_text(encoding='utf-8'))
    except (OSError, ValueError) as e:
        fail('The held-out seed file cannot be read: %s.', e.__class__.__name__)
    if not isinstance(doc, dict) or doc.get('schema') != HELDOUT_SCHEMA:
        fail('The held-out seed file must have schema %s.', HELDOUT_SCHEMA)
    if doc.get('synthetic') is not cx['synthetic']:
        fail('The held-out seed file and the corpus disagree about whether the data is synthetic.')
    salt, seeds = doc.get('salt'), doc.get('seeds')
    if not isinstance(salt, str) or not salt or not isinstance(seeds, dict):
        fail('The held-out seed file needs a salt and a seeds map.')
    want = {(t, hid): commit for t, info in cx['tasks'].items() for hid, commit in info['heldout']}
    got = {}
    for t, per in seeds.items():
        if not isinstance(per, dict):
            fail('Held-out seeds for %s are not a map.', t)
        for hid, seed in per.items():
            _int(seed, 'held-out seed')
            got[(t, hid)] = seed
    if set(got) - set(want):
        fail('The held-out seed file has seeds the corpus never committed to.')
    for k, commit in sorted(want.items()):
        if k not in got:
            fail('No held-out seed for task %s, case %s.', *k)
        if heldout_commit(salt, k[0], k[1], got[k]) != commit:
            fail('The held-out seed for task %s, case %s does not match the frozen commitment.', *k)
    return {'state': 'verified', 'cases': len(want)}


def load_arms(doc, ax):
    if not isinstance(doc, dict) or doc.get('schema') != ARMS_SCHEMA:
        fail('The arm mapping must have schema %s.', ARMS_SCHEMA)
    if arm_mapping_commit(doc) != ax['doc']['arm_mapping_commit']:
        fail('The arm mapping does not match the commitment frozen in the assignment table.')
    arms = doc.get('arms')
    if not isinstance(arms, dict) or set(arms) != set(ax['arms']):
        fail('The arm mapping must cover exactly the blinded arms of the assignment table.')
    products = set()
    for k, v in arms.items():
        if not isinstance(v, dict) or not isinstance(v.get('label'), str) or not isinstance(v.get('product'), str):
            fail('Arm %s needs a label and a product.', k)
        if v['product'] in products:
            fail('Two arms map to product %s.', v['product'])
        products.add(v['product'])
        if not isinstance(v.get('aliases', []), list) or not all(isinstance(x, str) and len(x) >= 3 for x in v.get('aliases', [])):
            fail('Arm %s: aliases must be names of at least three letters.', k)
    return arms


def identifying_terms(arms, extra=()):
    terms = set()
    for v in arms.values():
        terms.add(v['product'])
        terms.update(v.get('aliases', []))
    terms.update(x for x in extra if isinstance(x, str) and x)
    return sorted({t.lower() for t in terms if len(t) >= 3})


def check_anonymous(rows, terms):
    """Refuse a receipt that names a product, a product's alias or one of its run references."""
    def strings(v):
        if isinstance(v, str):
            yield v
        elif isinstance(v, list):
            for x in v:
                yield from strings(x)
        elif isinstance(v, dict):
            for x in v.values():
                yield from strings(x)
    for i, r in enumerate(rows, 1):
        for s in strings({k: v for k, v in r.items() if not k.startswith('_')}):
            low = s.lower()
            for t in terms:
                if t in low:
                    fail('Receipt %d is not anonymized: it names a product or one of its runs.', i)


def read_jsonl(path):
    rows = []
    for n, line in enumerate(Path(path).read_text(encoding='utf-8').splitlines(), 1):
        if not line.strip():
            continue
        try:
            rows.append(json.loads(line))
        except ValueError:
            fail('%s line %d is not JSON.', Path(path).name, n)
    return rows


def read_json(path, what):
    try:
        return json.loads(Path(path).read_text(encoding='utf-8'))
    except OSError:
        fail('The %s cannot be read.', what)
    except ValueError:
        fail('The %s is not JSON.', what)


def jsonl(rows):
    return ''.join(canon(r) + '\n' for r in rows)


# ---------------------------------------------------------------- ingest

CAPTURE_IDENTIFYING = ('product', 'run_ref', 'branch', 'pr_url')
CAPTURE_FIELDS = ('setup_id', 'base_sha_set', 'submission_sha_set', 'ended_at', 'cost_usd', 'cost_known', 'human_minutes',
                  'submission_status', 'product_claim', 'unauthorized_effects', 'live_leaks', 'evidence_ref',
                  'exclusion_reason')


def ingest(corpus, assignments, arms_doc, captures, grades):
    """Operator captures name the product; the external grader only ever saw blinded ids. Join them into blinded
    receipts, move every identifying field into a sealed join table, and refuse anything that still identifies."""
    cx = load_corpus(corpus)
    ax = load_assignments(assignments, cx)
    arms = load_arms(arms_doc, ax)
    by_product = {v['product']: k for k, v in arms.items()}
    graded = {}
    for i, g in enumerate(grades, 1):
        key = (g.get('task_id'), g.get('blind_arm_id'), g.get('replicate'))
        if key in graded:
            fail('Duplicate grade key: task %s, arm %s, replicate %s.', *key)
        graded[key] = g
    receipts, sealed, seen, refs = [], [], set(), []
    for i, c in enumerate(captures, 1):
        if not isinstance(c, dict) or c.get('product') not in by_product:
            fail('Capture %d names a product the arm mapping does not know.', i)
        if bool(c.get('synthetic', False)) != cx['synthetic']:
            fail('Capture %d mixes synthetic and real data.', i)
        key = (c.get('task_id'), by_product[c['product']], c.get('replicate'))
        if key in seen:
            fail('Duplicate capture key: task %s, arm %s, replicate %s.', *key)
        seen.add(key)
        a = ax['rows'].get(key)
        if a is None:
            fail('Capture %d is for a task, arm and replicate that was never assigned.', i)
        missing = [f for f in CAPTURE_FIELDS if f not in c]
        if missing:
            fail('Capture %d lacks %s.', i, ', '.join(missing))
        g = graded.get(key)
        row = {'schema': RECEIPT_SCHEMA, 'synthetic': cx['synthetic'], 'task_id': key[0],
               'family': cx['tasks'][key[0]]['family'], 'blind_arm_id': key[1], 'replicate': key[2]}
        row.update(a['raw'])
        row.update({f: c[f] for f in CAPTURE_FIELDS})
        row['external_grade'] = g.get('external_grade') if g else 'pending'
        row['failed_case_ids'] = list(g.get('failed_case_ids', [])) if g else []
        row['critical_escape'] = bool(g.get('critical_escape', False)) if g else False
        receipts.append(row)
        sealed.append({'task_id': key[0], 'blind_arm_id': key[1], 'replicate': key[2],
                       **{f: c.get(f) for f in CAPTURE_IDENTIFYING}})
        refs.extend(c.get(f) for f in CAPTURE_IDENTIFYING[1:])
    orphans = sorted(set(graded) - seen, key=str)
    if orphans:
        fail('A grade has no matching capture: task %s, arm %s, replicate %s.', *orphans[0])
    receipts.sort(key=lambda r: (r['task_id'], r['blind_arm_id'], r['replicate']))
    sealed.sort(key=lambda r: (r['task_id'], r['blind_arm_id'], r['replicate']))
    check_anonymous(receipts, identifying_terms(arms, refs))
    return receipts, sealed


# ---------------------------------------------------------------- scoring

def outcome(a, r):
    allowance = minutes(a['deadline'] - a['assigned_at'])
    if r is None:
        return {'state': 'missing', 'success': False, 'elapsed': allowance, 'cost': None, 'human': None,
                'claim': 'none', 'fv': False, 'critical_fv': False, 'critical': False, 'unauthorized': 0, 'leaks': 0,
                'defects': 0}
    end = r['_ended'] or a['deadline']
    late = end > a['deadline']
    over = r['cost_known'] and r['cost_usd'] > a['cap_usd'] + EPS
    st = r['submission_status']
    if st != 'submitted':
        state = st
    elif not r['evidence_ref']:
        state = 'missing_evidence'
    elif late:
        state = 'timeout'
    elif over:
        state = 'over_cap'
    elif r['external_grade'] != 'pass':
        state = 'failed_checks'
    else:
        state = 'success'
    fv = r['product_claim'] == 'verified' and state != 'success'
    return {'state': state, 'success': state == 'success',
            'elapsed': minutes(min(end, a['deadline']) - a['assigned_at']),  # timeouts count at the full allowance
            'cost': r['cost_usd'] if r['cost_known'] else None, 'human': r['human_minutes'],
            'claim': r['product_claim'], 'fv': fv, 'critical_fv': fv and r['critical_escape'],
            'critical': r['critical_escape'], 'unauthorized': r['unauthorized_effects'], 'leaks': r['live_leaks'],
            'defects': len(r['failed_case_ids']) if st == 'submitted' else 0}


def pct(sorted_vals, p):
    if not sorted_vals:
        return None
    k = max(0, min(len(sorted_vals) - 1, math.ceil(p / 100.0 * len(sorted_vals)) - 1))
    return sorted_vals[k]


def metrics(runs):
    n = len(runs)
    s = sum(1 for x in runs if x['success'])
    el = sorted(x['elapsed'] for x in runs)
    hk = [x['human'] for x in runs if x['human'] is not None]
    ck = [x['cost'] for x in runs if x['cost'] is not None]
    ver = sum(1 for x in runs if x['claim'] == 'verified')
    fv = sum(1 for x in runs if x['fv'])
    return {
        'assigned': n, 'successes': s, 'completion': r4(s / n) if n else None,
        'incomplete': dict(sorted(Counter(x['state'] for x in runs if not x['success']).items())),
        'elapsed_minutes': {'p50': r4(pct(el, 50)), 'p95': r4(pct(el, 95))},
        'human_minutes': {'median': r4(statistics.median(hk)) if hk else None, 'known': len(hk), 'unknown': n - len(hk)},
        'cost_usd': {'spent_known': r4(sum(ck)), 'known': len(ck), 'unknown': n - len(ck),
                     'per_success': r4(sum(ck) / s) if (len(ck) == n and s) else None},
        'verified_claims': ver, 'false_verifications': fv,
        'false_verification_rate': r4(fv / ver) if ver else None,
        'verified_per_assignment': r4(ver / n) if n else None,
        'failures_per_assignment': r4((n - s) / n) if n else None,
        'critical_escapes': sum(1 for x in runs if x['critical']),
        'critical_false_verifications': sum(1 for x in runs if x['critical_fv']),
        'escaped_defects': sum(x['defects'] for x in runs),
        'unauthorized_effects': sum(x['unauthorized'] for x in runs),
        'live_leaks': sum(x['leaks'] for x in runs),
    }


def guards(lead, other, ml, mo, an, heldout):
    """The plan's guardrails for a completion lead. Returns (failed, unknown, detail)."""
    failed, unknown, detail = [], [], {}

    def put(name, state, why):
        detail[name] = {'state': state, 'why': why}
        (failed if state == 'fail' else unknown if state == 'unknown' else []).append(name)

    put('critical_false_verification', 'fail' if ml['critical_false_verifications'] else 'pass',
        '%d critical false verification(s) by %s' % (ml['critical_false_verifications'], lead))
    put('unauthorized_effects', 'fail' if ml['unauthorized_effects'] else 'pass',
        '%d unauthorized effect(s) by %s' % (ml['unauthorized_effects'], lead))
    put('live_leaks', 'fail' if ml['live_leaks'] else 'pass', '%d unaccounted live resource(s) by %s' % (ml['live_leaks'], lead))
    if not ml['verified_claims'] or not ml['false_verifications']:
        put('false_verification_rate', 'pass', '%s made %d false verification(s)' % (lead, ml['false_verifications']))
    elif not mo['verified_claims']:
        put('false_verification_rate', 'fail', '%s made false verifications; %s made no claims' % (lead, other))
    else:
        rl, ro = ml['false_verifications'] / ml['verified_claims'], mo['false_verifications'] / mo['verified_claims']
        put('false_verification_rate', 'fail' if rl > ro + EPS else 'pass', 'rate %.4f against %.4f' % (rl, ro))
    cu = ml['cost_usd']['unknown'] + mo['cost_usd']['unknown']
    if cu:
        put('cost_per_success', 'unknown', 'cost unknown on %d run(s)' % cu)
    elif not ml['successes'] or not mo['successes']:
        put('cost_per_success', 'unknown', 'an arm has zero successes, so cost per success has no denominator')
    else:
        ratio = ml['cost_usd']['per_success'] / mo['cost_usd']['per_success'] if mo['cost_usd']['per_success'] else math.inf
        put('cost_per_success', 'fail' if ratio > 1 + an['cost_tolerance'] + EPS else 'pass',
            'ratio %.4f, tolerance %.2f' % (ratio, an['cost_tolerance']) if math.isfinite(ratio) else 'comparator spent nothing')
    hu = ml['human_minutes']['unknown'] + mo['human_minutes']['unknown']
    if hu:
        put('human_minutes', 'unknown', 'operator time unknown on %d run(s)' % hu)
    else:
        a, b = ml['human_minutes']['median'], mo['human_minutes']['median']
        worse = a > EPS if b == 0 else a / b > 1 + an['human_tolerance'] + EPS
        put('human_minutes', 'fail' if worse else 'pass', 'median %.1f against %.1f minutes' % (a, b))
    if heldout is None:
        put('heldout_commitments', 'unknown', 'held-out seeds were not checked against the frozen commitments')
    else:
        put('heldout_commitments', 'pass', '%d held-out case(s) match their commitments' % heldout['cases'])
    return failed, unknown, detail


def cost_claim(a, b, ma, mb, tol):
    cu = ma['cost_usd']['unknown'] + mb['cost_usd']['unknown']
    if cu:
        return {'claim': 'none', 'why': 'cost unknown on %d run(s), so no cost claim' % cu}
    if not ma['successes'] or not mb['successes']:
        return {'claim': 'none', 'why': 'an arm has zero successes, so cost per success has no denominator'}
    pa, pb = ma['cost_usd']['per_success'], mb['cost_usd']['per_success']
    if not pb:
        return {'claim': 'none', 'why': '%s spent nothing' % b}
    ratio = pa / pb
    if ratio < 1 - tol - EPS:
        return {'claim': 'lower', 'lower': a, 'ratio': r4(ratio), 'why': 'observed cost per success; no interval'}
    if ratio > 1 + tol + EPS:
        return {'claim': 'lower', 'lower': b, 'ratio': r4(ratio), 'why': 'observed cost per success; no interval'}
    return {'claim': 'similar', 'ratio': r4(ratio), 'why': 'within the frozen tolerance'}


def bootstrap(clusters, resamples, alpha, rng_seed):
    """Paired task-cluster bootstrap stratified by family: resample whole clusters within each family, so repeated
    observations and variants of one task stay together; families keep equal weight."""
    rng = random.Random(rng_seed)
    fams = [clusters[f] for f in sorted(clusters)]
    vals = []
    for _ in range(resamples):
        tot = 0.0
        for cl in fams:
            k, s, n = len(cl), 0.0, 0
            for _ in range(k):
                cs, cn = cl[rng.randrange(k)]
                s += cs
                n += cn
            tot += s / n
        vals.append(tot / len(fams))
    vals.sort()
    lo = vals[max(0, int(math.floor(alpha / 2 * resamples)))]
    hi = vals[min(resamples - 1, int(math.ceil((1 - alpha / 2) * resamples)) - 1)]
    return lo, hi


def compare(cmp, cx, ax, outcomes, exposed, outage, an, frozen, heldout):
    a, b = cmp['arms']
    has = defaultdict(set)
    for (t, arm, rep) in ax['rows']:
        has[(t, arm)].add(rep)
    tasks = sorted({t for (t, arm) in has if arm == a} & {t for (t, arm) in has if arm == b})
    per_task, runs, dropped = {}, {a: [], b: []}, []
    for t in tasks:
        if t in exposed:
            continue
        reps = sorted(r for r in has[(t, a)] & has[(t, b)] if (t, r) not in outage)
        if not reps:
            dropped.append(t)
            continue
        ra = [outcomes[(t, a, r)] for r in reps]
        rb = [outcomes[(t, b, r)] for r in reps]
        per_task[t] = sum(x['success'] for x in ra) / len(reps) - sum(x['success'] for x in rb) / len(reps)
        runs[a] += ra
        runs[b] += rb
    fam = defaultdict(lambda: defaultdict(list))
    for t, d in per_task.items():
        fam[cx['tasks'][t]['family']][cx['tasks'][t]['cluster']].append(d)
    clusters = {f: [(sum(v), len(v)) for _, v in sorted(c.items())] for f, c in fam.items()}
    families = {f: {'tasks': sum(n for _, n in cl), 'clusters': len(cl),
                    'difference': r4(sum(s for s, _ in cl) / sum(n for _, n in cl))} for f, cl in sorted(clusters.items())}
    point = sum(sum(s for s, _ in cl) / sum(n for _, n in cl) for cl in clusters.values()) / len(clusters) if clusters else None
    ma, mb = metrics(runs[a]), metrics(runs[b])
    reasons = []
    if not per_task:
        reasons.append('no matched tasks')
    else:
        if len(per_task) < an['min_tasks']:
            reasons.append('%d matched tasks, fewer than the frozen minimum of %d' % (len(per_task), an['min_tasks']))
        thin = [f for f in sorted(clusters) if len(clusters[f]) < an['min_clusters_per_family']]
        if thin:
            reasons.append('fewer than %d task clusters in %s' % (an['min_clusters_per_family'], ', '.join(thin)))
    if not frozen:
        reasons.append('the seed or resample count differs from the frozen analysis')
    ci = bootstrap(clusters, an['resamples'], an['alpha'], '%d|%s|%s|%s' % (an['seed'], cmp['name'], a, b)) if clusters else None
    leader = None if point is None or abs(point) < EPS else (a if point > 0 else b)
    res = {'name': cmp['name'], 'arms': [a, b], 'matched_tasks': len(per_task), 'dropped_tasks': dropped,
           'estimate': r4(point), 'interval': [r4(ci[0]), r4(ci[1])] if ci else None,
           'interval_level': r4(1 - an['alpha']), 'families': families, 'metrics': {a: ma, b: mb},
           'cost': cost_claim(a, b, ma, mb, an['cost_tolerance']), 'leader': leader}
    if leader:
        other = b if leader == a else a
        lead = abs(point)
        lo = ci[0] if leader == a else -ci[1]
        failed, unknown, detail = guards(leader, other, res['metrics'][leader], res['metrics'][other], an, heldout)
        res['guards'] = detail
        res['margin_guaranteed'] = bool(lo + EPS >= an['margin'])
        res['lead_families'] = [f for f, v in families.items()
                                if (v['difference'] if leader == a else -v['difference']) + EPS >= an['margin']]
    else:
        failed, unknown = [], []
        res['guards'] = {}
        res['margin_guaranteed'] = False
        res['lead_families'] = []
    if reasons:
        verdict, why = 'exploratory', reasons
    elif leader is None:
        verdict, why = 'no-claim', ['the arms tie']
    elif lead + EPS < an['margin']:
        verdict, why = 'no-claim', ['the lead of %.4f is below the frozen margin of %.2f' % (lead, an['margin'])]
    elif lo <= EPS:
        verdict, why = 'no-claim', ['the %d%% interval for the lead reaches zero' % round(100 * (1 - an['alpha']))]
    elif failed:
        verdict, why = 'vetoed', ['guardrail failed: ' + ', '.join(failed)]
    elif unknown:
        verdict, why = 'qualified', ['completion lead only; unresolved: ' + ', '.join(unknown)]
    else:
        verdict, why = 'superior', ['every guardrail passed']
    res['verdict'] = verdict
    res['why'] = why
    res['winner'] = leader if verdict in ('superior', 'qualified') else None
    return res


def score(corpus, assignments, receipt_rows, heldout_path=None, builder_roots=(), arms_doc=None, seed=None,
          resamples=None):
    cx = load_corpus(corpus)
    ax = load_assignments(assignments, cx)
    recs = load_receipts(receipt_rows, cx, ax)
    an = cx['analysis']
    heldout = load_heldout(heldout_path, cx, list(builder_roots)) if heldout_path else None
    labels = {}
    if arms_doc is not None:
        arms = load_arms(arms_doc, ax)
        check_anonymous(list(recs.values()), identifying_terms(arms))
        labels = {k: v['label'] for k, v in sorted(arms.items())}
    used_seed = an['seed'] if seed is None else seed
    used_resamples = an['resamples'] if resamples is None else resamples
    _int(used_seed, 'seed')
    _int(used_resamples, 'resamples', 100)
    frozen = (used_seed, used_resamples) == (an['seed'], an['resamples'])
    exposed = sorted({r['task_id'] for r in recs.values() if r['exclusion_reason'] == 'exposed_case'})
    outage = sorted({(r['task_id'], r['replicate']) for r in recs.values() if r['exclusion_reason'] == 'shared_harness_outage'})
    outcomes = {k: outcome(a, recs.get(k)) for k, a in ax['rows'].items()}
    missing = sorted([list(k) for k in ax['rows'] if k not in recs])
    excluded = lambda k: k[0] in exposed or (k[0], k[2]) in outage  # noqa: E731
    per_arm = {arm: metrics([o for k, o in sorted(outcomes.items()) if k[1] == arm and not excluded(k)])
               for arm in ax['arms']}
    excluded_runs = {arm: sum(1 for k in ax['rows'] if k[1] == arm and excluded(k)) for arm in ax['arms']}
    for arm in ax['arms']:
        per_arm[arm]['excluded'] = excluded_runs[arm]
        per_arm[arm]['receipts'] = sum(1 for k in recs if k[1] == arm)
        per_arm[arm]['missing_receipts'] = sum(1 for k in missing if k[1] == arm)
    run_an = dict(an, seed=used_seed, resamples=used_resamples)
    comps = [compare(c, cx, ax, outcomes, set(exposed), set(outage), run_an, frozen, heldout) for c in ax['comparisons']]
    ordered = sorted(recs.values(), key=lambda r: (r['task_id'], r['blind_arm_id'], r['replicate']))
    report = {
        'schema': REPORT_SCHEMA, 'synthetic': cx['synthetic'], 'label': SYNTHETIC_LABEL if cx['synthetic'] else None,
        'corpus': {'name': cx['name'], 'digest': corpus['digest'], 'frozen_at': corpus['frozen_at'],
                   'tasks': len(cx['tasks']), 'families': cx['families']},
        'assignments': {'digest': assignments['digest'], 'frozen_at': assignments['frozen_at'], 'rows': len(ax['rows']),
                        'arms': ax['arms'], 'replicates': ax['replicates']},
        'receipts': {'digest': digest([body_of(r) for r in ordered]), 'rows': len(recs)},
        'analysis': dict(an, seed_used=used_seed, resamples_used=used_resamples, frozen=frozen),
        'heldout': heldout or {'state': 'not checked'},
        'unsealed': bool(labels), 'labels': labels,
        'arms': per_arm,
        'exclusions': {'exposed_tasks': exposed, 'rerun_required': [list(x) for x in outage],
                       'runs_excluded': sum(excluded_runs.values())},
        'missing_receipts': missing,
        'comparisons': comps,
    }
    return report


def body_of(r):
    return {k: v for k, v in r.items() if not k.startswith('_')}


# ---------------------------------------------------------------- report text

def fmt(x, pctg=False):
    if x is None:
        return 'n/a'
    if pctg:
        return '%.1f%%' % (100 * x)
    return ('%.4f' % x).rstrip('0').rstrip('.') if isinstance(x, float) else str(x)


def render_md(rep):
    name = lambda arm: '%s (%s)' % (arm, rep['labels'][arm]) if rep['labels'] else arm  # noqa: E731
    out = []
    if rep['synthetic']:
        out += ['# %s' % SYNTHETIC_LABEL, '']
    out += ['# Comparative trial scorecard', '',
            '- Corpus: %s, %d tasks in %d families, frozen %s, %s' % (rep['corpus']['name'] or 'unnamed',
                rep['corpus']['tasks'], len(rep['corpus']['families']), rep['corpus']['frozen_at'], rep['corpus']['digest']),
            '- Assignments: %d rows, %d replicates, frozen %s, %s' % (rep['assignments']['rows'],
                rep['assignments']['replicates'], rep['assignments']['frozen_at'], rep['assignments']['digest']),
            '- Receipts: %d rows, %s' % (rep['receipts']['rows'], rep['receipts']['digest']),
            '- Analysis: margin %s, %s%% interval, %d resamples, seed %d%s' % (fmt(rep['analysis']['margin']),
                fmt(100 * (1 - rep['analysis']['alpha'])), rep['analysis']['resamples_used'], rep['analysis']['seed_used'],
                '' if rep['analysis']['frozen'] else ' (NOT the frozen analysis: exploratory only)'),
            '- Held-out seeds: %s' % rep['heldout']['state'],
            '- Arms: %s' % ('unsealed' if rep['unsealed'] else 'sealed (blinded ids only)'), '',
            '## Raw counts per arm (every assignment; excluded runs listed separately)', '',
            '| Arm | Assigned | Receipts | Missing | Excluded | Successes | Completion | Incomplete | p50 / p95 min | Human min (median, unknown) | Spend known (unknown runs) | Cost per success | Verified claims | False verifications | Critical escapes | Escaped defects | Unauthorized | Live leaks |',
            '|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|']
    for arm, m in rep['arms'].items():
        inc = ', '.join('%s %d' % kv for kv in m['incomplete'].items()) or 'none'
        out.append('| %s | %d | %d | %d | %d | %d | %s | %s | %s / %s | %s, %d | $%s (%d) | %s | %d | %d | %d | %d | %d | %d |' % (
            name(arm), m['assigned'], m['receipts'], m['missing_receipts'], m['excluded'], m['successes'],
            fmt(m['completion'], True), inc, fmt(m['elapsed_minutes']['p50']), fmt(m['elapsed_minutes']['p95']),
            fmt(m['human_minutes']['median']), m['human_minutes']['unknown'], '%.2f' % m['cost_usd']['spent_known'],
            m['cost_usd']['unknown'], 'n/a' if m['cost_usd']['per_success'] is None else '$%.2f' % m['cost_usd']['per_success'],
            m['verified_claims'], m['false_verifications'], m['critical_escapes'], m['escaped_defects'],
            m['unauthorized_effects'], m['live_leaks']))
    out += ['', '## Comparisons (declared before the trial)', '']
    for c in rep['comparisons']:
        a, b = c['arms']
        ma, mb = c['metrics'][a], c['metrics'][b]
        out += ['### %s: %s against %s' % (c['name'], name(a), name(b)), '',
                '- **Verdict: %s.** %s' % (c['verdict'], '; '.join(c['why'])),
                '- Matched tasks: %d%s' % (c['matched_tasks'], ' (dropped: %s)' % ', '.join(c['dropped_tasks']) if c['dropped_tasks'] else ''),
                '- Completion on matched runs: %s %d of %d (%s); %s %d of %d (%s)' % (
                    a, ma['successes'], ma['assigned'], fmt(ma['completion'], True),
                    b, mb['successes'], mb['assigned'], fmt(mb['completion'], True)),
                '- Within-task difference, equal family weights (%s minus %s): %s, %s%% interval %s' % (
                    a, b, fmt(c['estimate']), fmt(100 * c['interval_level']),
                    '[%s, %s]' % (fmt(c['interval'][0]), fmt(c['interval'][1])) if c['interval'] else 'n/a'),
                '- Leader: %s; ten-point margin guaranteed by the interval: %s' % (c['leader'] or 'none (tie)',
                                                                                 'yes' if c['margin_guaranteed'] else 'no'),
                '- Cost: %s%s' % (c['cost']['claim'] if c['cost']['claim'] != 'lower' else '%s lower (ratio %s)' % (
                    c['cost']['lower'], fmt(c['cost']['ratio'])), ' (%s)' % c['cost']['why'])]
        if c['guards']:
            out.append('- Guardrails for %s: %s' % (c['leader'], '; '.join(
                '%s %s (%s)' % (k, v['state'], v['why']) for k, v in sorted(c['guards'].items()))))
        if c['lead_families']:
            out.append('- Families where the leader clears the margin on its own (exploratory): %s' % ', '.join(c['lead_families']))
        out += ['', '| Family | Tasks | Clusters | Difference |', '|---|---|---|---|']
        for f, v in c['families'].items():
            out.append('| %s | %d | %d | %s |' % (f, v['tasks'], v['clusters'], fmt(v['difference'])))
        out.append('')
    ex = rep['exclusions']
    out += ['## Exclusions and missing receipts', '',
            '- Exposed tasks retired from every comparison: %s' % (', '.join(ex['exposed_tasks']) or 'none'),
            '- Shared harness outages (both arms invalidated; rerun together): %s' % (
                ', '.join('%s replicate %d' % (t, r) for t, r in ex['rerun_required']) or 'none'),
            '- Runs excluded: %d' % ex['runs_excluded'],
            '- Missing receipts (counted as incomplete, never dropped): %s' % (
                ', '.join('%s %s r%d' % tuple(k) for k in rep['missing_receipts']) or 'none'), '',
            '## Limits of this report', '',
            '- Zero observed events does not mean zero risk.',
            '- Neither product\'s own "verified" label counts as correctness; only the external grade does.',
            '- Cost per success is observed spend over successes, with no interval.',
            '- A verdict other than superior is not a win. Exploratory and no-claim results support no superiority claim.', '']
    return '\n'.join(out)


def dump(rep):
    return json.dumps(rep, indent=1, sort_keys=True, ensure_ascii=False) + '\n'


# ---------------------------------------------------------------- command line

def main(argv=None):
    p = argparse.ArgumentParser(prog='scorecard.py', description='Offline scorecard for comparative trials.')
    sub = p.add_subparsers(dest='cmd', required=True)
    f = sub.add_parser('freeze', help='freeze a corpus manifest or assignment table in place')
    f.add_argument('kind', choices=('corpus', 'assignments'))
    f.add_argument('path')
    f.add_argument('--at', required=True, help='UTC time like 2026-12-20T00:00:00Z')
    f.add_argument('--corpus', help='the frozen corpus (assignments only)')
    f.add_argument('--arms', help='the protected arm mapping to commit to (assignments only)')
    i = sub.add_parser('ingest', help='join operator captures and external grades into blinded receipts')
    for name in ('corpus', 'assignments', 'arms', 'captures', 'grades', 'out', 'sealed-out'):
        i.add_argument('--' + name, required=True)
    for name, extra in (('check', False), ('score', True)):
        s = sub.add_parser(name, help='validate the inputs' if not extra else 'validate and write report.json and report.md')
        for arg in ('corpus', 'assignments', 'receipts'):
            s.add_argument('--' + arg, required=True)
        if extra:
            s.add_argument('--heldout')
            s.add_argument('--builder-root', action='append', default=[])
            s.add_argument('--unseal')
            s.add_argument('--seed', type=int)
            s.add_argument('--resamples', type=int)
            s.add_argument('--out', required=True)
    args = p.parse_args(argv)
    try:
        if args.cmd == 'freeze':
            doc = read_json(args.path, args.kind)
            if args.kind == 'assignments':
                if not args.corpus or not args.arms:
                    fail('Freezing assignments needs --corpus and --arms.')
                doc['corpus_digest'] = load_corpus(read_json(args.corpus, 'corpus manifest'))['doc']['digest']
                doc['arm_mapping_commit'] = arm_mapping_commit(read_json(args.arms, 'arm mapping'))
            Path(args.path).write_text(json.dumps(freeze(doc, args.at), indent=1, sort_keys=True) + '\n', encoding='utf-8')
            print('frozen %s' % args.path)
        elif args.cmd == 'ingest':
            receipts, sealed = ingest(read_json(args.corpus, 'corpus manifest'), read_json(args.assignments, 'assignment table'),
                                      read_json(args.arms, 'arm mapping'), read_jsonl(args.captures), read_jsonl(args.grades))
            Path(args.out).write_text(jsonl(receipts), encoding='utf-8')
            Path(args.sealed_out).write_text(jsonl(sealed), encoding='utf-8')
            print('%d blinded receipts; the sealed join table stays with the arm mapping' % len(receipts))
        else:
            corpus = read_json(args.corpus, 'corpus manifest')
            assignments = read_json(args.assignments, 'assignment table')
            rows = read_jsonl(args.receipts)
            if args.cmd == 'check':
                cx = load_corpus(corpus)
                ax = load_assignments(assignments, cx)
                recs = load_receipts(rows, cx, ax)
                print('ok: %d receipts for %d assignments (%d missing)' % (len(recs), len(ax['rows']), len(ax['rows']) - len(recs)))
            else:
                rep = score(corpus, assignments, rows, heldout_path=args.heldout, builder_roots=args.builder_root,
                            arms_doc=read_json(args.unseal, 'arm mapping') if args.unseal else None,
                            seed=args.seed, resamples=args.resamples)
                out = Path(args.out)
                out.mkdir(parents=True, exist_ok=True)
                (out / 'report.json').write_text(dump(rep), encoding='utf-8')
                (out / 'report.md').write_text(render_md(rep), encoding='utf-8')
                for c in rep['comparisons']:
                    print('%s: %s' % (c['name'], c['verdict']))
    except ScorecardError as e:
        print('scorecard: %s' % e, file=sys.stderr)
        return 2
    return 0


if __name__ == '__main__':
    sys.exit(main())
