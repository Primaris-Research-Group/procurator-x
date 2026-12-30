"""Grade a lab run from what was persisted (X-LAB packet 07). Standard library only. Runs on the controller.

The cart lab's replay (lab_cart/replay.py, inside the lab) hands back the raw datastore and the lab's trace. This module opens
the datastore read-only here, outside the app's process, and judges what the store holds and what the lab saw committed, never
what the page showed. A page that looks right while the store holds two rows fails.

    grade(case, spec, files, expect=None)    -> {'status': passed|failed|blocked, 'predicates', 'diffs', 'normalized', ...}
    normalize(events, rows)                  -> the run with its run id, clock origin and request ids taken out
    envelope(...)                            -> the packet 05 evidence envelope for one target's attempt
    holdout(private_dir, suite, digest)      -> held-out variants, only when the file matches the approved digest
    sanitize(grade, hidden)                  -> what a builder may see: predicate results; for held-out variants, no expectations
    contract(plan)                           -> the evidence contract: required proof, optional kinds, the lifecycle record (S01)
    proof_problems(env, plan, artifact_dir)  -> [] when a result's retained bytes match its record, else what is wrong (S01)

A grade that cannot be made (no store, no trace, a script or grader that is not the approved one) is 'blocked', never passed.
"""
import hashlib
import json
import os
import re
import sqlite3
import time
from urllib.parse import quote

GRADERS = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'lab_cart', 'graders.json')
MAX_STORE = 8 * 1024 * 1024
MAX_TRACE = 4 * 1024 * 1024
# S01: the evidence contract. A grade reads the trace and the persisted store (kind state-diff), so a result without both was
# never graded; other kinds the plan lists are optional; the cleanup receipt is the service's record of retiring the lab (it is
# judged through the envelope's `cleanup`), not proof of the run.
GRADER_INPUTS = ('state-diff', 'trace')
LIFECYCLE = ('cleanup-receipt',)
KEPT = re.compile(r'^lab-artifact://([A-Za-z0-9][A-Za-z0-9._-]{0,99})/([0-9a-f]{64})$')


def canon(v):
    return json.dumps(v, sort_keys=True, separators=(',', ':'), ensure_ascii=True)


def spec_digest(spec):
    return 'sha256:' + hashlib.sha256(canon(spec).encode()).hexdigest()


def load_graders(path=GRADERS):
    with open(path) as f:
        return json.load(f)


# ------------------------------------------------------------------------------------------------------------- reading
def read_store(path):
    """The cart rows the store holds, or None when there is no readable store. Opened read-only and immutable, with the
    schema untrusted: the file came out of a lab."""
    if not path or not os.path.isfile(path) or os.path.getsize(path) > MAX_STORE:
        return None
    try:
        db = sqlite3.connect('file:%s?mode=ro&immutable=1' % quote(os.path.abspath(path)), uri=True)
        try:
            db.execute('PRAGMA trusted_schema=OFF')
            if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='cart_items'").fetchone():
                return []
            return [{'sku': str(s), 'qty': int(q)} for s, q in db.execute('SELECT sku, qty FROM cart_items ORDER BY id')]
        finally:
            db.close()
    except (sqlite3.Error, ValueError, TypeError):
        return None


def read_trace(path):
    if not path or not os.path.isfile(path) or os.path.getsize(path) > MAX_TRACE:
        return None
    out = []
    try:
        with open(path) as f:
            for line in f:
                if line.strip():
                    e = json.loads(line)
                    if not isinstance(e, dict) or not isinstance(e.get('kind'), str):
                        return None
                    out.append(e)
    except (OSError, ValueError):
        return None
    return out or None


# ------------------------------------------------------------------------------------------------------------- normalizing
def normalize(events, rows):
    """The run without what may differ between equivalent runs: run id, clock origin and request ids. Times become offsets
    from the case's start; request ids become their order of first appearance."""
    head = next((e for e in events if e['kind'] == 'case'), {})
    origin = head.get('t') or 0
    rids, trans, ui = {}, [], None
    for e in events:
        if e['kind'] == 'case':
            continue
        rid = e.get('rid')
        if rid is not None and rid not in rids:
            rids[rid] = 'rid#%d' % (len(rids) + 1)
        t = {k: v for k, v in e.items() if k not in ('run', 't', 'rid')}
        t['dt'] = (e.get('t') or 0) - origin
        if rid is not None:
            t['rid'] = rids[rid]
        trans.append(t)
        if e['kind'] == 'ui':
            ui = e.get('lines')
    return {'rows': [[r['sku'], r['qty']] for r in rows or []], 'transitions': trans, 'ui': ui}


def outcome_digest(norm):
    return hashlib.sha256(canon(norm).encode()).hexdigest()


# ------------------------------------------------------------------------------------------------------------- grading
def _predicates(kind, expect, thresholds, rows, events):
    commits = [e for e in events if e['kind'] == 'commit']
    adds = sum(int(e.get('changes') or 0) for e in commits if e.get('method') == 'POST' and e.get('path') == '/cart/items')
    live = [r for r in rows if r['qty'] > 0]
    if kind == 'persisted-once':
        return {'one_item': (len(rows) == expect['rows'], expect['rows'], len(rows)),
                'one_mutation': (adds <= thresholds.get('max_mutations', 1), '<= %g' % thresholds.get('max_mutations', 1), adds)}
    if kind == 'cart-empty':
        return {'cart_empty': (len(live) == expect['live_rows'], expect['live_rows'], len(live)),
                'no_orphan_rows': (len(rows) == expect['rows'], expect['rows'], len(rows))}
    raise ValueError('unknown grader kind %r' % kind)


def grade(case, spec, files, expect=None, script_digest=None):
    """Grade one target's run of one case. `case` is the resolved plan case; `spec` the grader's spec from graders.json;
    `files` {'store': path, 'trace': path}. `expect` and `script_digest` are given for a held-out variant only."""
    out = {'status': 'blocked', 'predicates': {}, 'diffs': [], 'reasons': [], 'normalized': None, 'outcome_digest': None}
    if spec is None or spec_digest(spec) != case['grader']['digest']:
        out['reasons'].append('the grader is not the approved one (%s)' % case['grader']['id'])
        return out
    events = read_trace(files.get('trace'))
    if events is None:
        out['reasons'].append('no readable trace: no grade')
        return out
    head = next((e for e in events if e['kind'] == 'case'), None)
    want = script_digest or case['scenario']['digest']
    if head is None or head.get('script_digest') != want:
        out['reasons'].append('the lab ran a different case definition (script %s, approved %s)' % ((head or {}).get('script_digest'), want))
        return out
    out['script_digest'] = head.get('script_digest')
    if head.get('seed') != case['seed']:
        out['reasons'].append('the lab ran seed %s, not %s' % (head.get('seed'), case['seed']))
        return out
    if any(e['kind'] == 'error' for e in events):
        out['reasons'].append('the lab reported an error during the run')
    rows = read_store(files.get('store'))
    if rows is None:
        out['reasons'].append('no readable persisted store: no grade')
        return out
    thresholds = dict({k: v[2] for k, v in (spec.get('thresholds') or {}).items()}, **(case.get('thresholds') or {}))
    res = _predicates(spec['kind'], expect or spec['expect'], thresholds, rows, events)
    chosen = [p for p in case.get('predicates') or spec['predicates'] if p in res]
    if not chosen:
        out['reasons'].append('none of the case\'s predicates is offered by %s' % case['grader']['id'])
        return out
    out['predicates'] = {p: res[p][0] for p in chosen}
    out['diffs'] = [{'predicate': p, 'expected': res[p][1], 'observed': res[p][2]} for p in chosen if not res[p][0]]
    out['normalized'] = normalize(events, rows)
    out['outcome_digest'] = outcome_digest(out['normalized'])
    if not out['reasons']:
        out['status'] = 'passed' if all(out['predicates'].values()) else 'failed'
    return out


def sanitize(g, hidden=False):
    """What a builder may see. For a held-out variant: only which checks failed, never what was expected or the trace."""
    out = {'status': g['status'], 'predicates': dict(g['predicates']), 'reasons': list(g['reasons'])}
    if hidden:
        out['failed'] = sorted(p for p, ok in g['predicates'].items() if not ok)
        del out['predicates']
    else:
        out['diffs'] = [dict(d) for d in g['diffs']]
        out['observed_rows'] = (g['normalized'] or {}).get('rows')
    return out


# ------------------------------------------------------------------------------------------------------------- held-out variants
def holdout(private_dir, suite, approved_digest):
    """The variants of a held-out suite from the controller's private directory, only if the file is exactly the approved
    one. Each variant: {id, scenario, seed, script, grader, expect}. They are never in git, a case description or a prompt."""
    path = os.path.join(private_dir or '', suite + '.json')
    if not private_dir or not os.path.isfile(path):
        return None, 'held-out suite %s is not on this controller' % suite
    with open(path) as f:
        data = json.load(f)
    if spec_digest(data) != approved_digest:
        return None, 'held-out suite %s is not the approved version' % suite
    return data['variants'], None


# ------------------------------------------------------------------------------------------------------------- evidence
def _iso(t):
    return time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime(t))


def files_of(record, artifact_dir):
    """{'store', 'trace', 'log'} paths of a lab record's artifacts, by kind and file name hint."""
    out = {}
    for a in record.get('artifacts') or []:
        p = os.path.join(artifact_dir, record['allocation'], a['sha256'])
        if a['kind'] == 'state-diff':
            out['store'] = p
        elif a['kind'] == 'trace':
            out['trace'] = p
        elif a['kind'] == 'run-log':
            out['log'] = p
    return out


def contract(plan):
    """{'required', 'optional', 'lifecycle'}: what a result must keep, may keep, and the lab's own retirement record."""
    listed = list(plan.get('evidence') or [])
    return {'required': list(GRADER_INPUTS), 'optional': sorted(k for k in listed if k not in GRADER_INPUTS + LIFECYCLE),
            'lifecycle': [k for k in LIFECYCLE if k in listed]}


def artifact_path(a, artifact_dir):
    """Where the controller keeps one artifact's bytes, or None when the reference is not one of its own."""
    m = KEPT.match(str(a.get('ref') or ''))
    if not m or m.group(2) != a.get('sha256') or '..' in m.group(1) or not artifact_dir:
        return None
    root = os.path.realpath(artifact_dir)
    p = os.path.realpath(os.path.join(root, m.group(1), m.group(2)))
    return p if p.startswith(root + os.sep) else None


def _sha256_file(path, limit):
    h, n = hashlib.sha256(), 0
    with open(path, 'rb') as f:
        for chunk in iter(lambda: f.read(65536), b''):
            n += len(chunk)
            if n > limit:
                return None, n
            h.update(chunk)
    return h.hexdigest(), n


def proof_problems(env, plan, artifact_dir):
    """S01: is a graded result (passed or failed) backed by the bytes the controller kept? Every required kind must be listed
    with non-empty bytes, and every listed artifact other than the lifecycle record must still be in the store, the same size
    and the same digest. An optional kind that was never listed is fine. Returns [] or what is wrong, one line each."""
    c = contract(plan)
    arts = [a for a in env.get('artifacts') or [] if isinstance(a, dict)]
    out = []
    for kind in c['required']:
        if not any(a.get('kind') == kind for a in arts):
            out.append('required %s is absent from the record' % kind)
    limit = plan['limits']['artifact_mb'] * 1048576
    for a in arts:
        kind = a.get('kind')
        if kind in c['lifecycle']:
            continue
        if kind in c['required'] and not a.get('bytes'):
            out.append('required %s is empty' % kind)
            continue
        path = artifact_path(a, artifact_dir)
        if path is None:
            out.append('%s has a reference outside the controller\'s artifact store' % kind)
            continue
        if not os.path.isfile(path):
            out.append('%s is not in the artifact store' % kind)
            continue
        try:
            digest, size = _sha256_file(path, limit)
        except OSError as e:
            out.append('%s cannot be read: %s' % (kind, e.strerror or e))
            continue
        if digest != a.get('sha256') or size != a.get('bytes'):
            out.append('%s bytes changed since grading (%d bytes on record, %d kept)' % (kind, a.get('bytes') or 0, size))
    return out


def save(g, record, artifact_dir):
    """Keep the grade (normalized transitions, expected-versus-observed differences) beside the lab's artifacts."""
    data = json.dumps({'allocation': record.get('allocation'), 'target': record.get('target'), 'grade': g}, sort_keys=True, indent=1).encode()
    digest = hashlib.sha256(data).hexdigest()
    d = os.path.join(artifact_dir, record.get('allocation') or 'unallocated')
    os.makedirs(d, exist_ok=True)
    with open(os.path.join(d, digest), 'wb') as f:
        f.write(data)
    return {'kind': 'state-diff', 'ref': 'lab-artifact://%s/%s' % (record.get('allocation'), digest), 'sha256': digest, 'bytes': len(data)}


def envelope(plan, plan_digest, case, record, g, attempt, base_sha, candidate_sha, grade_ref=None):
    """The packet 05 envelope for one target's attempt: the grade decides passed or failed; a blocked run or grade is blocked."""
    status = 'blocked' if record['status'] != 'ran' or g is None else g['status']
    reasons = list(record.get('reasons') or []) + (list(g['reasons']) if g else ['no grade'])
    if status == 'failed':
        reasons += ['%s: expected %s, observed %s' % (d['predicate'], d['expected'], d['observed']) for d in g['diffs']]
    arts = [a for a in record.get('artifacts') or []] + ([grade_ref] if grade_ref else [])
    rc = record.get('cleanup_receipt')
    if rc:
        data = canon(rc).encode()
        arts.append({'kind': 'cleanup-receipt', 'ref': 'lab-receipt://%s' % record.get('allocation'), 'sha256': hashlib.sha256(data).hexdigest(), 'bytes': len(data)})
    return {'format': 'procurator-x/evidence@1', 'id': 'ev-%s-%s-%d' % (record.get('allocation') or 'none', record['target'], attempt),
            'plan': plan_digest, 'case': case['id'], 'case_version': case['scenario']['version'], 'grader': case['grader'],
            'target': record['target'], 'base_sha': base_sha, 'candidate_sha': candidate_sha, 'image': plan['template']['image'],
            'seed': case['seed'], 'attempt': attempt, 'lab_id': record.get('lab_id') or record.get('allocation') or 'none',
            'started_at': _iso(record['started_at']), 'finished_at': _iso(record['finished_at']), 'status': status,
            'reasons': [] if status == 'passed' else (reasons or ['no reason given']), 'artifacts': arts,
            'cleanup': record.get('cleanup') if record.get('cleanup') in ('done', 'failed') else 'pending',
            'retention_days': plan['limits']['retention_days'],
            'observed': {'rows': ((g or {}).get('normalized') or {}).get('rows'), 'outcome': (g or {}).get('outcome_digest')}}


def run_and_grade(svc, project, plan, plan_digest, case_id, base_sha, candidate_sha, archives, attempt, graders=None,
                  run_id=None, clock_origin=None):
    """One case on both revisions in separate labs, graded here. Returns (envelopes, grades) keyed by target."""
    graders = graders if graders is not None else load_graders()
    case = next(c for c in plan['cases'] if c['id'] == case_id)
    recs = svc.run_case(project, plan, plan_digest, case_id, base_sha, candidate_sha, archives, {}, attempt, run_id=run_id, clock_origin=clock_origin)
    return _grade_records(svc, plan, plan_digest, case, recs, base_sha, candidate_sha, attempt, graders)


def replay_grader(svc, graders=None):
    """L02A: what lab_service.Replays grades with: grade(plan, replay, records) -> {'envelopes', 'grades'} by target."""
    def grade_replay(plan, r, recs):
        case = next(c for c in plan['cases'] if c['id'] == r['case_id'])
        envs, grades = _grade_records(svc, plan, r['plan'], case, recs, r['base'], r['candidate'], r['attempt'], graders if graders is not None else load_graders())
        return {'envelopes': envs, 'grades': grades}
    return grade_replay


def _grade_records(svc, plan, plan_digest, case, recs, base_sha, candidate_sha, attempt, graders):
    envs, grades = {}, {}
    for t, rec in recs.items():
        g = grade(case, graders.get(case['grader']['id']), files_of(rec, svc.artifacts)) if rec['status'] == 'ran' else None
        ref = save(g, rec, svc.artifacts) if g else None
        grades[t] = g
        envs[t] = envelope(plan, plan_digest, case, rec, g, attempt, base_sha, candidate_sha, ref)
    return envs, grades


def run_holdout(svc, project, plan, plan_digest, private_dir, base_sha, candidate_sha, archives, attempt, graders=None):
    """Run every held-out variant on both revisions and grade it against expectations the builder never sees. Returns
    {variant id: {target: sanitized grade}}; a suite that is missing or not the approved version is reported blocked."""
    graders = graders if graders is not None else load_graders()
    hs = plan.get('holdout_suite')
    if not hs:
        return {}
    variants, why = holdout(private_dir, hs['id'], hs['digest'])
    if variants is None:
        return {'(suite)': {'status': 'blocked', 'reasons': [why]}}
    out = {}
    for v in variants:
        spec = graders.get(v['grader'])
        case = {'id': 'holdout-' + v['id'], 'seed': v['seed'], 'scenario': {'id': v['scenario'], 'version': 'holdout'},
                'grader': {'id': v['grader'], 'digest': spec_digest(spec) if spec else None}, 'predicates': spec['predicates'] if spec else []}
        recs = svc.run_case(project, plan, plan_digest, case['id'], base_sha, candidate_sha, archives, {}, attempt,
                            variant={'scenario': v['scenario'], 'seed': v['seed'], 'script': v['script']})
        res = {}
        for t, rec in recs.items():
            g = grade(case, spec, files_of(rec, svc.artifacts), expect=v['expect'], script_digest=_script_digest(v['script'])) \
                if rec['status'] == 'ran' else {'status': 'blocked', 'predicates': {}, 'diffs': [], 'reasons': rec['reasons'], 'normalized': None}
            res[t] = sanitize(g, hidden=True)
        out[v['id']] = res
    return out


def _script_digest(script):
    return 'sha256:' + hashlib.sha256(canon(script).encode()).hexdigest()
