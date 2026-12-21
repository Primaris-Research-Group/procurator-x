"""Evidence envelopes and the run decision for a lab plan (X-LAB packet 05). Standard library only.

An envelope records one attempt of one case on one revision. It carries both source revisions (base and candidate, and which
one ran), the image digest, the case (scenario) and grader versions, the seed, the attempt number and lab id, start and finish
times, a status with reasons, artifact references with their digests, usage, cleanup and retention.

    check(env, plan)                      -> [] or the problems that make an envelope malformed
    classify(env, plan, current, now)     -> 'usable' | 'rejected' | 'stale' | 'expired', with a reason
    decide(plan, envelopes, current, now, proof=None)
                                          -> the run's verdict, a terminal status for every case, and every envelope that did
                                             not count, kept for inspection. `proof` (the controller's retained-bytes check,
                                             lab_grade.proof_problems) blocks a case whose counted result lost its bytes.

S01: a case the plan says must pass on the base counts only with a passing baseline on the current inputs; a failed baseline is
BASELINE_FAILURE and an absent, blocked, rejected, expired, stale or flaky one is inconclusive. One result counts once: a second
usable envelope with the same case and target and the same attempt number, lab or trace bytes is a copy, kept for inspection.

Rejected, stale and expired evidence is listed under 'inspectable' and never counts toward a verdict, so it cannot turn a run
green. `plan` is the resolved plan (lab_plan.resolve); `current` is {'plan': digest, 'base_sha', 'candidate_sha', 'image'}.
"""
import re
from datetime import datetime, timezone

FORMAT = 'procurator-x/evidence@1'
SHA = re.compile(r'^[0-9a-f]{40}$')
HEX64 = re.compile(r'^[0-9a-f]{64}$')
DIG = re.compile(r'^sha256:[0-9a-f]{64}$')
WHEN = re.compile(r'^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$')
ID = re.compile(r'^[A-Za-z0-9][A-Za-z0-9._:-]{0,99}$')

# What one attempt can report.
ATTEMPT = ('passed', 'failed', 'blocked')
# What a case can end as. Each has one meaning; a required case always ends in one of TERMINAL.
MEANING = {
    'passed': 'Ran on the current revisions and the grader passed it, with no conflicting result for the same inputs.',
    'failed': 'Ran on the current revisions and the grader failed it every time it gave a result: a reproducible failure.',
    'flaky': 'The same inputs gave both a pass and a fail. Every attempt is kept; no best-of-N.',
    'blocked': 'Attempts were made but none produced a result: lab, timeout, grader or evidence trouble. Not a product verdict.',
    'missing': 'No usable evidence on the current revisions: never ran, or only rejected, stale or expired records exist.',
    'disabled': 'An optional case the plan switched off: out of scope by the owner\'s plan. A required case can never be disabled.',
}
TERMINAL = ('passed', 'failed', 'flaky', 'blocked', 'missing')
VERDICTS = ('NEEDS_CHANGES', 'FLAKY', 'BASELINE_FAILURE', 'BLOCKED', 'STALE', 'VERIFIED')   # most to least severe
FIELDS = ('format', 'id', 'plan', 'case', 'case_version', 'grader', 'target', 'base_sha', 'candidate_sha', 'image', 'seed',
          'attempt', 'lab_id', 'started_at', 'finished_at', 'status', 'reasons', 'artifacts', 'cleanup', 'retention_days')
OPTIONAL = ('observed', 'usage', 'review')


def _t(s):
    return datetime.strptime(s, '%Y-%m-%dT%H:%M:%SZ').replace(tzinfo=timezone.utc).timestamp()


def expires_at(env):
    return _t(env['finished_at']) + 86400 * int(env['retention_days'])


def check(env, plan):
    """The problems that make an envelope malformed ([] when it is well formed for this plan)."""
    if not isinstance(env, dict):
        return ['not an object']
    out = []
    extra = [k for k in env if k not in FIELDS + OPTIONAL]
    if extra:
        out.append('unknown fields %s' % ', '.join(sorted(map(str, extra))))
    miss = [k for k in FIELDS if k not in env]
    if miss:
        return out + ['missing %s' % ', '.join(miss)]
    if env['format'] != FORMAT:
        out.append('format is not %s' % FORMAT)
    if not isinstance(env['id'], str) or not ID.match(env['id']) or not isinstance(env['lab_id'], str) or not ID.match(env['lab_id']):
        out.append('id and lab_id are short identifiers')
    if not isinstance(env['plan'], str) or not HEX64.match(env['plan']):
        out.append('plan is the plan digest (64 hex)')
    case = next((c for c in plan['cases'] if c['id'] == env['case']), None)
    if case is None:
        out.append('case %r is not in the plan' % (env['case'],))
    if env['target'] not in ('base', 'candidate'):
        out.append('target is base or candidate')
    for k in ('base_sha', 'candidate_sha'):
        if not isinstance(env[k], str) or not SHA.match(env[k]):
            out.append('%s is a 40-hex commit' % k)
    if not isinstance(env['image'], str) or not DIG.match(env['image']):
        out.append('image is a sha256 digest')
    g = env['grader']
    if not isinstance(g, dict) or set(g) != {'id', 'digest'} or not DIG.match(str(g.get('digest'))):
        out.append('grader is {id, digest}')
    for k in ('seed', 'attempt', 'retention_days'):
        if isinstance(env[k], bool) or not isinstance(env[k], int) or env[k] < (1 if k != 'seed' else 0):
            out.append('%s is a whole number' % k)
    if not all(isinstance(env[k], str) and WHEN.match(env[k]) for k in ('started_at', 'finished_at')):
        out.append('started_at and finished_at are UTC times like 2027-01-31T17:00:00Z')
    elif _t(env['finished_at']) < _t(env['started_at']):
        out.append('finished_at is before started_at')
    if env['status'] not in ATTEMPT:
        out.append('status is %s (flaky, missing and disabled are case results, not attempt results)' % ', '.join(ATTEMPT))
    if not isinstance(env['reasons'], list) or not all(isinstance(r, str) and r for r in env['reasons']):
        out.append('reasons is a list of text')
    elif env['status'] != 'passed' and not env['reasons']:
        out.append('a %s attempt says why' % env['status'])
    if env['cleanup'] not in ('done', 'pending', 'failed'):
        out.append('cleanup is done, pending or failed')
    arts = env['artifacts']
    if not isinstance(arts, list):
        out.append('artifacts is a list')
    else:
        total = 0
        for a in arts:
            if not isinstance(a, dict) or set(a) != {'kind', 'ref', 'sha256', 'bytes'} or not HEX64.match(str(a.get('sha256'))) \
                    or isinstance(a.get('bytes'), bool) or not isinstance(a.get('bytes'), int) or a['bytes'] < 0 or not isinstance(a.get('ref'), str):
                out.append('an artifact is {kind, ref, sha256, bytes}')
                break
            if a['kind'] not in plan['evidence']:
                out.append('artifact kind %r is not in the plan\'s evidence list' % a['kind'])
            total += a['bytes']
        if total > plan['limits']['artifact_mb'] * 1024 * 1024:
            out.append('artifacts exceed the plan\'s %d MB' % plan['limits']['artifact_mb'])
    if isinstance(env['retention_days'], int) and env['retention_days'] > plan['limits']['retention_days']:
        out.append('retention is longer than the plan allows (%d days)' % plan['limits']['retention_days'])
    rv = env.get('review')
    if rv is not None and (not isinstance(rv, dict) or rv.get('state') not in ('accepted', 'rejected') or not rv.get('by')):
        out.append('review is {state: accepted|rejected, by, reason}')
    return out


def classify(env, plan, current, now):
    """('usable' | 'rejected' | 'stale' | 'expired', why). Only usable evidence counts."""
    bad = check(env, plan)
    if bad:
        return 'rejected', 'malformed: ' + '; '.join(bad)
    rv = env.get('review') or {}
    if rv.get('state') == 'rejected':
        return 'rejected', 'rejected by %s: %s' % (rv.get('by'), rv.get('reason') or 'no reason given')
    case = next(c for c in plan['cases'] if c['id'] == env['case'])
    want = {'plan': current['plan'], 'base_sha': current['base_sha'], 'candidate_sha': current['candidate_sha'], 'image': current['image'],
            'case_version': case['scenario']['version'], 'grader': case['grader'], 'seed': case['seed']}
    moved = [k for k, v in want.items() if env[k] != v]
    if moved:
        return 'stale', 'recorded for another %s' % ', '.join(moved)
    if now is not None and expires_at(env) <= now:
        return 'expired', 'retention ended'
    return 'usable', ''


def _case_status(attempts):
    results = {a['status'] for a in attempts}
    if not attempts:
        return 'missing'
    if 'passed' in results and 'failed' in results:
        return 'flaky'
    if 'failed' in results:
        return 'failed'
    if 'passed' in results:
        return 'passed'
    return 'blocked'


def clean_rounds(attempts):
    """Consecutive passing attempts at the end (blocked attempts skipped), each on a different lab."""
    n, labs = 0, set()
    for a in sorted((a for a in attempts if a['status'] != 'blocked'), key=lambda a: a['attempt'], reverse=True):
        if a['status'] != 'passed' or a['lab_id'] in labs:
            break
        n, labs = n + 1, labs | {a['lab_id']}
    return n


def _identities(env):
    """What makes an attempt one result (S01): its attempt number, its lab and its trace bytes, within one case and target.
    A second usable envelope sharing any of them is a copy of a result already counted."""
    case, target = env['case'], env['target']
    out = [((case, target, 'attempt', env['attempt']), 'attempt %d' % env['attempt'])]
    if env['lab_id'] != 'none':                       # 'none': no lab was leased, so there is no lab to share
        out.append(((case, target, 'lab', env['lab_id']), 'lab %s' % env['lab_id']))
    out += [((case, target, 'trace', a['sha256']), 'trace bytes') for a in env['artifacts'] if a['kind'] == 'trace']
    return out


def decide(plan, envelopes, current, now=None, proof=None):
    """{'verdict', 'green', 'reasons': [[code, text]], 'cases': {id: {...}}, 'inspectable': [...]}. Every reason is kept when
    outcomes overlap; the verdict is the most severe of them. Draft delivery is separate: a blocked run can still deliver a draft.

    `proof(env)`, when the controller gives it, returns the problems with a result's retained bytes ([] when they hold). A counted
    result without its proof keeps counting as what it reported (a failure stays a failure), and its case is also BLOCKED."""
    usable, inspect, seen, ident = {}, [], set(), {}
    for env in envelopes:
        kind, why = classify(env, plan, current, now)
        eid = env.get('id') if isinstance(env, dict) else None
        if kind == 'usable' and eid in seen:
            kind, why = 'rejected', 'duplicate envelope id'
        elif kind == 'usable':
            same = next(((ident[k], what) for k, what in _identities(env) if k in ident), None)
            if same:
                kind, why = 'rejected', 'a copy of envelope %s (same case, target and %s): one result counts once' % same
        if kind != 'usable':
            inspect.append({'id': eid, 'case': env.get('case') if isinstance(env, dict) else None, 'kind': kind, 'why': why,
                            'status': env.get('status') if isinstance(env, dict) else None,
                            'target': env.get('target') if isinstance(env, dict) else None})
            continue
        seen.add(eid)
        for k, _ in _identities(env):
            ident[k] = eid
        usable.setdefault((env['case'], env['target']), []).append(env)
    reasons, cases = [], {}
    for c in plan['cases']:
        cid = c['id']
        if not c['enabled']:
            cases[cid] = {'status': 'disabled', 'required': False, 'baseline': None, 'attempts': 0, 'clean_rounds': 0}
            continue
        cand, base = usable.get((cid, 'candidate'), []), usable.get((cid, 'base'), [])
        st, bst = _case_status(cand), _case_status(base) if base else None
        rounds = clean_rounds(cand)
        cases[cid] = {'status': st, 'required': c['required'], 'baseline': bst, 'attempts': len(cand), 'clean_rounds': rounds}
        if not c['required']:
            if st != 'passed':
                reasons.append(['NOTE', 'optional case %s is %s' % (cid, st)])
            continue
        if st == 'failed':
            if bst == 'failed' and c['expect_baseline'] != 'fail':
                reasons.append(['BASELINE_FAILURE', 'case %s fails on the baseline too' % cid])
            else:
                reasons.append(['NEEDS_CHANGES', 'case %s fails on the candidate' % cid])
        elif st == 'flaky':
            reasons.append(['FLAKY', 'case %s gave both pass and fail on the same inputs (%d attempts kept)' % (cid, len(cand))])
        elif st == 'blocked':
            reasons.append(['BLOCKED', 'case %s produced no result: %s' % (cid, '; '.join(sorted({r for a in cand for r in a['reasons']})) or 'no reason')])
        elif st == 'missing':
            old = [i for i in inspect if i['case'] == cid and i['kind'] == 'stale']
            reasons.append(['STALE', 'case %s has only evidence for older inputs' % cid] if old else ['BLOCKED', 'case %s has no usable evidence' % cid])
        else:
            if rounds < plan['clean_rounds']:
                reasons.append(['BLOCKED', 'case %s has %d of %d clean rounds on fresh labs' % (cid, rounds, plan['clean_rounds'])])
            if c['expect_baseline'] == 'fail' and bst != 'failed':
                reasons.append(['BLOCKED', 'case %s: the failure was not reproduced on the baseline (%s); a fix is not proven' % (cid, bst or 'not run')])
            if c['expect_baseline'] == 'pass' and bst != 'passed':      # S01: only a passing baseline proves "passes on the base"
                if bst == 'failed':
                    reasons.append(['BASELINE_FAILURE', 'case %s fails on the baseline, which was expected to pass' % cid])
                elif bst == 'flaky':
                    reasons.append(['BLOCKED', 'case %s must pass on the baseline, but the baseline both passed and failed; inconclusive' % cid])
                elif bst is None and any(i['case'] == cid and i['target'] == 'base' and i['kind'] == 'stale' for i in inspect):
                    reasons.append(['STALE', 'case %s has only baseline evidence for older inputs' % cid])
                else:
                    reasons.append(['BLOCKED', 'case %s must pass on the baseline, but the baseline gave no result (%s); inconclusive' % (cid, bst or 'not run')])
        open_cleanup = sorted({a['lab_id'] for a in cand + base if a['cleanup'] != 'done'})
        if open_cleanup:
            reasons.append(['BLOCKED', 'case %s: cleanup not confirmed for lab %s' % (cid, ', '.join(open_cleanup))])
        if proof is not None:
            for a in sorted(cand + base, key=lambda a: (a['target'], a['attempt'])):
                bad = proof(a) if a['status'] in ('passed', 'failed') else []
                if bad:
                    reasons.append(['BLOCKED', 'case %s: the %s %s attempt %d has no retained proof: %s' % (
                        cid, a['target'], a['status'], a['attempt'], '; '.join(bad)[:300])])
    for c in plan['cases']:                       # every required case ends in a terminal state; nothing is left pending
        if c['required'] and cases[c['id']]['status'] not in TERMINAL:
            raise RuntimeError('case %s has no terminal state' % c['id'])
    codes = {r[0] for r in reasons}
    verdict = next((v for v in VERDICTS[:-1] if v in codes), 'VERIFIED')
    return {'verdict': verdict, 'green': verdict == 'VERIFIED', 'reasons': reasons, 'cases': cases, 'inspectable': inspect,
            'counted': sum(len(v) for v in usable.values())}
