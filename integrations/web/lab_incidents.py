"""Reproduced lab failures become bounded repair tasks (X-LAB packet 09). Standard library only. Runs on the controller.

A lab round (`evaluate`) runs every case of the approved plan, plus the kept regression cases, on the base and the candidate in
fresh labs. Each case runs twice, so a failure is reproduced before it is reported. The round returns a receipt for the exact
revisions and what the failures are:
  product      the candidate fails a case the base passes, or one the plan expects the change to fix: one incident, one repair
               objective, however often it is reported again on the same lineage
  baseline     both revisions fail a case the plan did not expect to fail, or the base contradicts what the plan says about
               it (fails a case it must pass, passes one it must fail): labeled apart, for the owner; no code edit
  infrastructure  the lab produced no result, or a result lost its retained proof: for the operator; no code edit
  flaky        the same inputs passed and failed (on either revision): investigated; no code edit

S02: the answer to the box is protocol 2 (docs/lab-incidents.md). A final receipt is made only when no product incident of
the lineage is still open, is bound to the run, project, plan, base, head and lab configuration, is kept in the incident store
(`finals`), and reaches the box only as a block `resolve_final` read back from that record; anything else is withheld.

S01: every round checks each graded result against the bytes the controller kept (lab_grade.proof_problems), and a case the plan
says must pass on the base counts only with a passing baseline. A final receipt is issued only after its round's proof is checked
again and every declared held-out variant gave a result; lab trouble there is BLOCKED, never a product failure.

An incident is immutable once created. It holds:
  - its id, the parent revision and the lineage;
  - the public reproduction (case, scenario, seed, public steps and the normalized transitions of the public run);
  - the expected and actual behavior;
  - the log references, the owner and the allowed files.
Later reports only add to its report count. `check_repair` re-runs the same failing case on a proposed fix, then the whole
regression set and the held-out variants in fresh labs. Success emits before and after receipts and keeps the reproduction as a
regression case. Each incident gets at most `max_attempts` repairs (default two), each reserved within the parent budget when a
project store is given. The last unsuccessful one parks the incident with its evidence, and other work goes on.
"""
import hashlib
import json
import os
import re
import sqlite3
import time
from contextlib import contextmanager

import lab_evidence as E
import lab_grade as G
import lab_plan as L

MAX_ATTEMPTS = 2
REPRODUCE = 2                  # a case runs this many times per round; a failure counts only when it reproduces
PROTOCOL = 'procurator-x/lab@2'   # S02: the compact T7 answer (docs/lab-incidents.md); a pass needs its resolved final block
NOTE_LIMIT = 2000                 # the relay's note: "ORCH <r> <json>"
BINDING = ('run', 'project', 'plan', 'base', 'head', 'config')
RUN_ID = re.compile(r'^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$')
REPO = re.compile(r'^[A-Za-z0-9][A-Za-z0-9._-]{0,99}/[A-Za-z0-9][A-Za-z0-9._-]{0,99}$')


def canon(v):
    return json.dumps(v, sort_keys=True, separators=(',', ':'), ensure_ascii=True)


def digest(v):
    return hashlib.sha256(canon(v).encode()).hexdigest()


class IncidentError(ValueError):
    pass


# ------------------------------------------------------------------------------------------------------------- receipts
def receipt(plan_digest, base, candidate, decision, envelopes, kind='round', extra=None):
    """A receipt names the exact revisions and plan, the verdict, every case's result and the envelopes it rests on."""
    body = {'kind': kind, 'plan': plan_digest, 'base': base, 'candidate': candidate, 'verdict': decision['verdict'],
            'cases': {c: v['status'] for c, v in sorted(decision['cases'].items())}, 'reasons': [list(r) for r in decision['reasons']],
            'envelopes': sorted((e['id'], e['target'], e['status'], digest(e)) for e in envelopes)}
    body.update(extra or {})
    return dict(body, digest=digest(body))


# ------------------------------------------------------------------------------------------------------------- the store
class IncidentStore:
    SCHEMA = '''
    CREATE TABLE IF NOT EXISTS incidents (id TEXT PRIMARY KEY, key TEXT UNIQUE NOT NULL, kind TEXT NOT NULL, project TEXT, record TEXT NOT NULL,
        status TEXT NOT NULL, attempts INTEGER NOT NULL DEFAULT 0, max_attempts INTEGER NOT NULL, reports INTEGER NOT NULL DEFAULT 1,
        created REAL, updated REAL, outcome TEXT);
    CREATE TABLE IF NOT EXISTS events (n INTEGER PRIMARY KEY AUTOINCREMENT, incident TEXT, at REAL, kind TEXT, data TEXT);
    CREATE TABLE IF NOT EXISTS regressions (version INTEGER PRIMARY KEY, body TEXT NOT NULL, digest TEXT NOT NULL, at REAL);
    CREATE TABLE IF NOT EXISTS finals (ref TEXT PRIMARY KEY, digest TEXT UNIQUE NOT NULL, run TEXT, project TEXT, plan TEXT NOT NULL,
        base TEXT NOT NULL, head TEXT NOT NULL, config TEXT NOT NULL, verdict TEXT NOT NULL, body TEXT NOT NULL, at REAL);
    '''

    def __init__(self, path, now=time.time):
        self.path, self.now = path, now
        db = sqlite3.connect(path)
        try:
            db.executescript(self.SCHEMA)
        finally:
            db.close()

    @contextmanager
    def _db(self):
        db = sqlite3.connect(self.path, timeout=30, isolation_level=None)
        db.row_factory = sqlite3.Row
        try:
            db.execute('BEGIN IMMEDIATE')
            yield db
            db.execute('COMMIT')
        except BaseException:
            db.execute('ROLLBACK')
            raise
        finally:
            db.close()

    def _row(self, r):
        if r is None:
            return None
        d = dict(r)
        d['record'] = json.loads(d['record'])
        d['outcome'] = json.loads(d['outcome']) if d['outcome'] else None
        return d

    def get(self, iid):
        with self._db() as db:
            return self._row(db.execute('SELECT * FROM incidents WHERE id=?', (iid,)).fetchone())

    def all(self, kind=None):
        with self._db() as db:
            rows = [self._row(r) for r in db.execute('SELECT * FROM incidents ORDER BY created, id')]
        return [r for r in rows if not kind or r['kind'] == kind]

    def events(self, iid):
        with self._db() as db:
            return [dict(r) for r in db.execute('SELECT * FROM events WHERE incident=? ORDER BY n', (iid,))]

    def report(self, key, kind, project, record, max_attempts=MAX_ATTEMPTS):
        """Create the incident for this key, or add a report to the one that exists. Returns (incident, created)."""
        with self._db() as db:
            r = db.execute('SELECT * FROM incidents WHERE key=?', (key,)).fetchone()
            t = self.now()
            if r is not None:
                db.execute('UPDATE incidents SET reports=reports+1, updated=? WHERE id=?', (t, r['id']))
                db.execute('INSERT INTO events (incident, at, kind, data) VALUES (?,?,?,?)', (r['id'], t, 'report', canon({'candidate': record.get('parent')})))
                return self._row(db.execute('SELECT * FROM incidents WHERE id=?', (r['id'],)).fetchone()), False
            iid = 'inc-' + key[:16]
            record = dict(record, id=iid)
            db.execute('INSERT INTO incidents (id, key, kind, project, record, status, max_attempts, created, updated) VALUES (?,?,?,?,?,?,?,?,?)',
                       (iid, key, kind, project, canon(record), 'open', int(max_attempts), t, t))
            db.execute('INSERT INTO events (incident, at, kind, data) VALUES (?,?,?,?)', (iid, t, 'created', canon({'kind': kind})))
            return self._row(db.execute('SELECT * FROM incidents WHERE id=?', (iid,)).fetchone()), True

    def update(self, iid, status=None, attempts=None, outcome=None, event=None):
        """Status, attempts and outcome only: the incident's record never changes."""
        with self._db() as db:
            r = db.execute('SELECT * FROM incidents WHERE id=?', (iid,)).fetchone()
            if r is None:
                raise IncidentError('No incident %s.' % iid)
            sets = {'updated': self.now()}
            if status is not None:
                sets['status'] = status
            if attempts is not None:
                sets['attempts'] = attempts
            if outcome is not None:
                sets['outcome'] = canon(outcome)
            db.execute('UPDATE incidents SET %s WHERE id=?' % ', '.join('%s=?' % k for k in sets), list(sets.values()) + [iid])
            if event:
                db.execute('INSERT INTO events (incident, at, kind, data) VALUES (?,?,?,?)', (iid, self.now(), event[0], canon(event[1])))

    # --- final receipts (S02): the controller's own record, one row per final, never changed -------------------------------
    def record_final(self, fin):
        """Keep a final receipt (final_receipt's result, bound to its request). Recording the same receipt again is a no-op."""
        body = {k: v for k, v in fin.items() if k != 'digest'}
        d = digest(body)
        if d != fin.get('digest') or any(k not in body for k in BINDING):
            raise IncidentError('A final receipt must carry its binding and its own digest.')
        with self._db() as db:
            r = db.execute('SELECT digest FROM finals WHERE ref=?', (d[:16],)).fetchone()
            if r is not None:
                if r['digest'] != d:
                    raise IncidentError('Final reference %s is already taken.' % d[:16])
                return d[:16]
            db.execute('INSERT INTO finals (ref, digest, run, project, plan, base, head, config, verdict, body, at) VALUES (?,?,?,?,?,?,?,?,?,?,?)',
                       (d[:16], d, body['run'], body['project'], body['plan'], body['base'], body['head'], body['config'], body['verdict'],
                        canon(body), self.now()))
        return d[:16]

    def final(self, ref):
        with self._db() as db:
            r = db.execute('SELECT * FROM finals WHERE ref=?', (ref,)).fetchone()
        return dict(r) if r else None

    def open_product(self, lineage):
        """Product incidents of this lineage that are not verified or parked: their repairs are not proven yet."""
        return [i for i in self.all('product') if i['record'].get('lineage') == lineage and i['status'] in ('open', 'repairing')]

    # --- regression cases: an append-only list, one immutable version per addition -----------------------------------------
    def regressions(self):
        with self._db() as db:
            r = db.execute('SELECT * FROM regressions ORDER BY version DESC LIMIT 1').fetchone()
        if r is None:
            return {'version': 0, 'cases': []}
        body = json.loads(r['body'])
        if digest(body) != r['digest']:
            raise IncidentError('Regression set version %d does not match its digest.' % r['version'])
        return body

    def add_regression(self, case):
        with self._db() as db:
            r = db.execute('SELECT body FROM regressions ORDER BY version DESC LIMIT 1').fetchone()
            prev = json.loads(r['body']) if r else {'version': 0, 'cases': []}
            if any(c['incident'] == case['incident'] for c in prev['cases']):
                return prev
            body = {'version': prev['version'] + 1, 'cases': prev['cases'] + [case]}
            db.execute('INSERT INTO regressions (version, body, digest, at) VALUES (?,?,?,?)', (body['version'], canon(body), digest(body), self.now()))
            return body


# ------------------------------------------------------------------------------------------------------------- one round
def _failure(grade):
    """A failure's normalized form: which predicates failed and what they expected. Observed counts are kept apart, so the
    same defect seen as two or three duplicate rows is one failure."""
    return sorted((d['predicate'], d['expected']) for d in (grade or {}).get('diffs') or [])


def _runs(svc, plan, plan_digest, case_id, base, cand, archives, attempt0, graders):
    envs, grades = [], []
    for i in range(REPRODUCE):
        e, g = G.run_and_grade(svc, 'lab', plan, plan_digest, case_id, base, cand, archives, attempt0 + i, graders)
        envs += list(e.values())
        grades.append(g)
    return envs, grades


def _proof(svc, plan):
    return lambda env: G.proof_problems(env, plan, svc.artifacts)


def _baseline_trouble(c, bst):
    """S01: the incident kind when the candidate passed but the baseline does not show what the plan says about it, else None."""
    want = {'pass': 'passed', 'fail': 'failed'}.get(c['expect_baseline'])
    if want is None or bst == want:
        return None
    if bst == 'flaky':
        return 'flaky'
    return 'baseline' if bst in ('passed', 'failed') else 'infrastructure'


def evaluate(svc, plan, plan_digest, catalog, base, cand, archives, graders, incidents, lineage, owner, allowed_files,
             attempt0=1, project=None):
    """One lab round on (base, candidate). Returns {'receipt', 'incidents': [...], 'new': [...], 'joined': [...], 'envelopes',
    'unproven': ids of graded envelopes whose retained bytes do not hold}."""
    envs, by_case = [], {}
    for i, c in enumerate(plan['cases']):
        if not c['enabled']:
            continue
        e, g = _runs(svc, plan, plan_digest, c['id'], base, cand, archives, attempt0 + REPRODUCE * i, graders)
        envs += e
        by_case[c['id']] = (e, g)
    current = {'plan': plan_digest, 'base_sha': base, 'candidate_sha': cand, 'image': plan['template']['image']}
    proof = _proof(svc, plan)
    decision = E.decide(plan, envs, current, proof=proof)
    out = {'receipt': receipt(plan_digest, base, cand, decision, envs), 'incidents': [], 'new': [], 'joined': [], 'envelopes': envs,
           'unproven': sorted(x['id'] for x in envs if x['status'] in ('passed', 'failed') and proof(x))}
    for c in plan['cases']:
        if not c['enabled'] or not c['required']:
            continue
        st, bst = decision['cases'][c['id']]['status'], decision['cases'][c['id']]['baseline']
        e, grades = by_case[c['id']]
        if st == 'blocked' or (st == 'missing'):
            kind = 'infrastructure'
        elif st == 'flaky':
            kind = 'flaky'
        elif st == 'failed':
            kind = 'baseline' if bst == 'failed' and c['expect_baseline'] != 'fail' else 'product'
        elif any(proof(x) for x in e if x['status'] in ('passed', 'failed')):
            kind = 'infrastructure'                          # a pass whose retained bytes are gone or changed proves nothing
        else:
            kind = _baseline_trouble(c, bst)
            if kind is None:
                continue
        cand_grades = [g['candidate'] for g in grades if g.get('candidate')]
        fails = [x for x in cand_grades if x['status'] == 'failed']
        if kind == 'product' and (len(fails) < REPRODUCE or len({canon(_failure(x)) for x in fails}) != 1):
            kind = 'flaky'                                   # not reproduced the same way twice: no repair is asked for
        sig = _failure(fails[0]) if kind == 'product' else [kind]          # lab trouble and flakiness: one incident per case
        key = digest({'case': c['id'], 'version': c['scenario']['version'], 'failure': sig, 'lineage': lineage, 'kind': kind})
        record = {'kind': kind, 'case': c['id'], 'scenario': c['scenario'], 'seed': c['seed'], 'parent': cand, 'base': base,
                  'lineage': lineage, 'plan': plan_digest, 'owner': owner, 'allowed_files': list(allowed_files),
                  'reproduction': L.case_description(plan, c['id'], catalog),
                  'transitions': (fails[0].get('normalized') or {}).get('transitions') if fails else None,
                  'expected_actual': [dict(d) for d in (fails[0]['diffs'] if fails else [])],
                  'logs': sorted({a['ref'] for env in e if env['target'] == 'candidate' for a in env['artifacts'] if a['kind'] in ('trace', 'run-log')}),
                  'before': {'envelopes': [env['id'] for env in e], 'receipt': out['receipt']['digest']}}
        inc, created = incidents.report(key, kind, project, record)
        out['incidents'].append({'id': inc['id'], 'kind': kind, 'status': inc['status'], 'reports': inc['reports'], 'created': created})
        (out['new'] if created else out['joined']).append(inc['id'])
    return out


def repair_task(inc):
    """What the implementer gets for a product incident: public facts only. Never held-out variants or their expectations."""
    r = inc['record']
    if inc['kind'] != 'product':
        raise IncidentError('Incident %s is %s: it asks for no code edit.' % (inc['id'], inc['kind']))
    return {'incident': inc['id'], 'parent': r['parent'], 'owner': r['owner'], 'allowed_files': r['allowed_files'],
            'title': 'Repair lab incident %s: case %s fails on %s' % (inc['id'], r['case'], r['parent'][:12]),
            'reproduction': r['reproduction'], 'transitions': r['transitions'], 'expected_actual': r['expected_actual'],
            'logs': r['logs'], 'attempts_left': max(0, inc['max_attempts'] - inc['attempts'])}


def check_repair(svc, plan, plan_digest, catalog, inc_id, fix_sha, archives, graders, incidents, private_dir=None,
                 store=None, project=None, work_id=None, units=None, attempt0=100):
    """One repair attempt of a product incident: the same failing case on the fix, then the whole regression set and the
    held-out variants, each in fresh labs. `archives` holds 'parent' and 'fix' tar bytes. Returns the incident's new state."""
    inc = incidents.get(inc_id)
    if inc is None or inc['kind'] != 'product':
        raise IncidentError('No product incident %s.' % inc_id)
    if inc['status'] in ('verified', 'parked'):
        raise IncidentError('Incident %s is %s.' % (inc_id, inc['status']))
    if inc['attempts'] >= inc['max_attempts']:
        raise IncidentError('Incident %s has used its %d repair attempts.' % (inc_id, inc['max_attempts']))
    r = inc['record']
    res_id = None
    if store is not None:                                   # within the parent budget: the attempt's labs are reserved first
        res_id = 'repair-%s-%d' % (inc_id, inc['attempts'] + 1)
        got = store.reserve(project, work_id, res_id, 'runner', 'controller', 'controller', units=units)
        if got.get('hold'):
            raise IncidentError('No budget for a repair attempt of %s: %s. The attempt was not used.' % (inc_id, got['hold']))
    n = inc['attempts'] + 1
    arch = {'base': archives['parent'], 'candidate': archives['fix']}
    steps, ok = [], True
    envs, grades = _runs(svc, plan, plan_digest, r['case'], r['parent'], fix_sha, arch, attempt0 + 10 * n, graders)
    same = [g['candidate'] for g in grades if g.get('candidate')]
    proof = _proof(svc, plan)
    passed = len(same) == REPRODUCE and all(x['status'] == 'passed' for x in same) and \
        not any(proof(e) for e in envs if e['status'] in ('passed', 'failed'))   # S01: a pass without its kept bytes proves nothing
    steps.append({'step': 'reproduction', 'passed': passed, 'envelopes': [e['id'] for e in envs]})
    ok &= passed
    after = list(envs)
    if ok:                                                  # the whole regression set, on fresh labs
        reg = evaluate(svc, plan, plan_digest, catalog, r['parent'], fix_sha, arch, graders, _Scratch(),
                       r['lineage'], r['owner'], r['allowed_files'], attempt0=attempt0 + 10 * n + 2)
        kept = incidents.regressions()['cases']
        reg_ok = reg['receipt']['cases'].get(r['case']) == 'passed' and all(
            st == 'passed' for c, st in reg['receipt']['cases'].items()
            if next(x for x in plan['cases'] if x['id'] == c)['required']) and not reg['unproven']
        steps.append({'step': 'regression set', 'passed': reg_ok, 'receipt': reg['receipt']['digest'], 'kept_cases': len(kept)})
        ok &= reg_ok
    if ok and plan.get('holdout_suite'):                     # the held-out variants: only which checks failed is ever recorded
        hold = G.run_holdout(svc, 'lab', plan, plan_digest, private_dir, r['parent'], fix_sha, arch, attempt0 + 10 * n + 9, graders)
        hold_ok = bool(hold) and all(v.get('candidate', {}).get('status') == 'passed' for k, v in hold.items() if k != '(suite)') and '(suite)' not in hold
        steps.append({'step': 'held-out variants', 'passed': hold_ok,
                      'failed': {k: v.get('candidate', {}).get('failed', []) for k, v in hold.items() if k != '(suite)'}, 'blocked': '(suite)' in hold})
        ok &= hold_ok
    if res_id:
        store.usage(project, 'lab:%s' % res_id, 0.0, 'lab', reservation_id=res_id)
    if ok:
        before = r['before']
        after_receipt = receipt(plan_digest, r['parent'], fix_sha, E.decide(plan, after, {'plan': plan_digest, 'base_sha': r['parent'],
                                'candidate_sha': fix_sha, 'image': plan['template']['image']}, proof=proof), after, kind='repair',
                                extra={'incident': inc_id, 'before_receipt': before['receipt']})
        regression = incidents.add_regression({'incident': inc_id, 'case': r['case'], 'scenario': r['scenario'], 'seed': r['seed'],
                                               'plan': plan_digest, 'parent': r['parent'], 'fix': fix_sha})
        outcome = {'status': 'verified', 'attempt': n, 'steps': steps,
                   'receipts': {'before': {'revision': r['parent'], 'receipt': before['receipt'], 'envelopes': before['envelopes']},
                                'after': {'revision': fix_sha, 'receipt': after_receipt['digest']}},
                   'regression_version': regression['version']}
        incidents.update(inc_id, status='verified', attempts=n, outcome=outcome, event=('verified', {'fix': fix_sha, 'attempt': n}))
        return outcome
    parked = n >= inc['max_attempts']
    outcome = {'status': 'parked' if parked else 'open', 'attempt': n, 'steps': steps, 'fix': fix_sha}
    incidents.update(inc_id, status='parked' if parked else 'repairing', attempts=n, outcome=outcome,
                     event=('parked' if parked else 'repair failed', {'fix': fix_sha, 'attempt': n, 'steps': [s['step'] for s in steps if not s['passed']]}))
    if parked and store is not None and work_id:
        try:
            store.run(project, 'work.status', {'work_id': work_id, 'status': 'parked', 'reason': 'Lab incident %s: %d repairs did not hold.' % (inc_id, n)},
                      'controller', 'controller')
        except Exception:
            pass
    return outcome


class _Scratch:
    """A throwaway incident sink for the regression set run inside a repair check: what it finds belongs to the repair's
    own outcome, not to new incidents."""
    def report(self, key, kind, project, record, max_attempts=MAX_ATTEMPTS):
        return {'id': 'scratch-' + key[:8], 'status': 'open', 'reports': 1}, True


def final_receipt(svc, plan, plan_digest, catalog, base, head, archives, graders, incidents, private_dir=None, attempt0=500, binding=None):
    """A fresh receipt for the final integrated head: every case, the kept regression cases and the held-out variants.
    S01: the verdict is the most severe of the round's, the held-out variants' and a second proof check made just before the
    receipt is issued. A declared held-out suite that is missing, unapproved, empty, or whose variants gave no result is BLOCKED;
    only a held-out variant that ran and failed is NEEDS_CHANGES. Reasons name variants by id only, never their contents."""
    rnd = evaluate(svc, plan, plan_digest, catalog, base, head, archives, graders, _Scratch(), 'final', 'owner', [], attempt0=attempt0)
    hold = G.run_holdout(svc, 'lab', plan, plan_digest, private_dir, base, head, archives, attempt0 + 99, graders) if plan.get('holdout_suite') else {}
    reasons = []
    if plan.get('holdout_suite'):
        if '(suite)' in hold:
            reasons.append(['BLOCKED', 'the held-out suite could not run on this controller'])
        elif not hold:
            reasons.append(['BLOCKED', 'the held-out suite ran no variant: nothing hidden was checked'])
    for k, v in sorted(hold.items()):
        if k == '(suite)':
            continue
        st = (v.get('candidate') or {}).get('status')
        if st == 'failed':
            reasons.append(['NEEDS_CHANGES', 'held-out variant %s fails on the head' % k])
        elif st != 'passed':
            reasons.append(['BLOCKED', 'held-out variant %s gave no result on the head' % k])
    proof = _proof(svc, plan)
    for e in sorted(rnd['envelopes'], key=lambda e: e['id']):            # the round's bytes, checked again just before issuing
        bad = proof(e) if e['status'] in ('passed', 'failed') else []
        if bad:
            reasons.append(['BLOCKED', 'case %s: the %s %s attempt %d has no retained proof at issue time: %s' % (
                e['case'], e['target'], e['status'], e['attempt'], '; '.join(bad)[:300])])
    codes = {rnd['receipt']['verdict']} | {r[0] for r in reasons}
    verdict = next(v for v in E.VERDICTS if v in codes)
    body = {'kind': 'final', 'head': head, 'base': base, 'plan': plan_digest, 'round': rnd['receipt']['digest'], 'verdict': verdict,
            'held_out': {k: v.get('candidate', {}).get('status') for k, v in hold.items() if k != '(suite)'},
            'reasons': reasons, 'regressions': incidents.regressions()['version']}
    if binding:                                      # S02: the request it answers and the lab that made it
        body.update({k: binding[k] for k in ('run', 'project', 'config')})
    return dict(body, digest=digest(body))


def config_digest(ctx):
    """S02: the lab configuration a final was made with: the plan, catalog, graders, held-out suite, image and provider."""
    return digest({'plan': ctx.plan_digest, 'catalog': digest(ctx.catalog), 'graders': digest(ctx.graders), 'holdout': ctx.plan.get('holdout_suite'),
                   'image': ctx.plan['template']['image'], 'provider': getattr(getattr(ctx.svc, 'provider', None), 'name', None)})


def resolve_final(incidents, ref, expect):
    """S02: the compact final block for `ref`, read back from the controller's own record, only when that record is intact and
    bound to exactly `expect` (run, project, plan, base, head and lab configuration). Returns (block, '') or (None, why)."""
    if not isinstance(ref, str) or not re.match(r'^[0-9a-f]{16}$', ref):
        return None, 'empty or malformed final reference'
    row = incidents.final(ref)
    if row is None:
        return None, 'unknown final reference %s' % ref
    try:
        body = json.loads(row['body'])
    except ValueError:
        body = None
    if not isinstance(body, dict) or digest(body) != row['digest'] or row['digest'][:16] != ref:
        return None, 'the final record %s does not match its digest' % ref
    for k in BINDING:
        if body.get(k) != row[k] or body.get(k) != expect.get(k):
            return None, 'stale final reference: %s was recorded for another %s' % (ref, k)
    return {'protocol': PROTOCOL, 'kind': 'final', 'ref': ref, 'verdict': body['verdict'], 'run': body['run'], 'project': body['project'],
            'base': body['base'], 'head': body['head'], 'plan': body['plan'][:16], 'config': body['config'][:16]}, ''


def fit_answer(ans, limit=NOTE_LIMIT, req='00000000'):
    """S02: keep the box's answer within the relay note. Shortens repair details, then repair paths, then the repairs map and the
    other incidents; never the lab block (verdict, receipt and final) or which objectives exist."""
    size = lambda a: len('ORCH %s %s' % (req, json.dumps(a, separators=(',', ':'))))
    if size(ans) <= limit:
        return ans
    a = json.loads(json.dumps(ans))
    steps = [lambda: [i.update(detail=i['detail'][:120]) for i in a.get('incidents') or [] if isinstance(i.get('detail'), str)],
             lambda: [i.update(paths=i['paths'][:3]) for i in a.get('incidents') or [] if isinstance(i.get('paths'), list)],
             lambda: [i.update(title=i['title'][:60]) for i in a.get('incidents') or [] if isinstance(i.get('title'), str)],
             lambda: a.update(repairs={k: v[:20] for k, v in (a.get('repairs') or {}).items()}),
             lambda: a.update(other=(a.get('other') or [])[:2]),
             lambda: [i.update(detail='') for i in a.get('incidents') or []],
             lambda: [i.update(paths=i['paths'][:1]) for i in a.get('incidents') or [] if isinstance(i.get('paths'), list)]]
    for step in steps:
        step()
        if size(a) <= limit:
            return a
    return {'error': 'the lab answer does not fit the relay note'}


# ------------------------------------------------------------------------------------------------------------- for the box
def answer_for_box(rnd, incidents, cand):
    """What goes back to the master run (a note of at most 2,000 characters): the receipt's verdict for this candidate and the
    product incidents as repair objectives. Infrastructure, baseline and flaky incidents are named, never turned into edits."""
    objs = []
    for i in rnd['incidents']:
        inc = incidents.get(i['id'])
        if inc['kind'] != 'product':
            continue
        t = repair_task(inc)
        objs.append({'id': inc['id'], 'status': inc['status'], 'title': t['title'][:120], 'paths': t['allowed_files'][:10],
                     'detail': ('Public case %s (seed %s): %s. Expected/actual: %s' % (
                         t['reproduction']['case'], t['reproduction']['seed'], t['reproduction']['summary'],
                         '; '.join('%s expected %s, got %s' % (d['predicate'], d['expected'], d['observed']) for d in t['expected_actual'])))[:300]})
    other = [{'id': i['id'], 'kind': i['kind']} for i in rnd['incidents'] if i['kind'] != 'product']
    return {'lab': {'candidate': cand, 'verdict': rnd['receipt']['verdict'], 'receipt': rnd['receipt']['digest'][:16]},
            'incidents': objs[:3], 'other': other[:5]}


# ------------------------------------------------------------------------------------------------------------- the broker
class Context:
    """What a lab round on the controller needs. `fetch(repo, sha)` returns the tar of one commit (lab_archive.from_git on the
    controller's read-only mirror); the lab service, plan, catalog, graders and incident store come from the configuration."""

    def __init__(self, svc, plan, plan_digest, catalog, graders, incidents, fetch, private_dir=None, owner='owner', allowed_files=(),
                 store=None, project=None, work_id=None, units=None):
        self.svc, self.plan, self.plan_digest, self.catalog, self.graders = svc, plan, plan_digest, catalog, graders
        self.incidents, self.fetch, self.private_dir, self.owner, self.allowed = incidents, fetch, private_dir, owner, list(allowed_files)
        self.store, self.project, self.work_id, self.units = store, project, work_id, units


def box_round(a, ctx):
    """One T7 request from a master run: check the repairs the run says it made, run the round on (base, candidate), and,
    when it is clean, make a fresh receipt for the final integrated head. Returns the compact answer for the box."""
    cand, base = a.get('candidate'), a.get('base')
    if not (isinstance(cand, str) and len(cand) == 40 and isinstance(base, str) and len(base) == 40):
        return {'error': 'the lab needs the base and candidate commits'}
    run, project = a.get('run'), a.get('repo')
    if (run is not None and not (isinstance(run, str) and RUN_ID.match(run))) or (project is not None and not (isinstance(project, str) and REPO.match(project))):
        return {'error': 'the lab request names a malformed run or repository'}
    archives = {'base': ctx.fetch(a.get('repo'), base), 'candidate': ctx.fetch(a.get('repo'), cand)}
    repairs = {}
    for iid in (a.get('repaired') or [])[:10]:
        inc = ctx.incidents.get(iid)
        if not inc or inc['kind'] != 'product' or inc['status'] in ('verified', 'parked'):
            if inc:
                repairs[iid] = inc['status']
            continue
        try:
            res = check_repair(ctx.svc, ctx.plan, ctx.plan_digest, ctx.catalog, iid, cand,
                               {'parent': ctx.fetch(a.get('repo'), inc['record']['parent']), 'fix': archives['candidate']}, ctx.graders, ctx.incidents,
                               ctx.private_dir, ctx.store, ctx.project, ctx.work_id, ctx.units, attempt0=1000 + 100 * int(a.get('round') or 0))
            repairs[iid] = res['status']
        except IncidentError as e:
            repairs[iid] = 'not checked: %s' % str(e)[:80]
    rnd = evaluate(ctx.svc, ctx.plan, ctx.plan_digest, ctx.catalog, base, cand, archives, ctx.graders, ctx.incidents, base, ctx.owner,
                   ctx.allowed, attempt0=10 + 100 * int(a.get('round') or 0))
    ans = answer_for_box(rnd, ctx.incidents, cand)
    ans['repairs'] = repairs
    ans['protocol'] = PROTOCOL
    if rnd['receipt']['verdict'] == 'VERIFIED' and not ans['incidents']:
        pending = [i['id'] for i in ctx.incidents.open_product(base)]
        if pending:                                  # S02: an earlier product incident whose repair is not proven blocks the final
            ans['incidents'] = answer_for_box({'incidents': [{'id': i, 'kind': 'product'} for i in pending], 'receipt': rnd['receipt']},
                                              ctx.incidents, cand)['incidents']
            ans['lab'].update(verdict='NEEDS_CHANGES', why='%d product incident(s) of this lineage are not verified yet' % len(pending))
            return fit_answer(ans)
        binding = {'run': run, 'project': project, 'config': config_digest(ctx)}
        fin = final_receipt(ctx.svc, ctx.plan, ctx.plan_digest, ctx.catalog, base, cand, archives, ctx.graders, ctx.incidents,
                            ctx.private_dir, attempt0=5000 + 100 * int(a.get('round') or 0), binding=binding)
        try:
            ref = ctx.incidents.record_final(fin)
        except IncidentError as e:
            ref = None
            ans['lab'].update(verdict='BLOCKED', why=str(e)[:160])
        if ref:
            expect = dict(binding, plan=ctx.plan_digest, base=base, head=cand)
            block, why = resolve_final(ctx.incidents, ref, expect)
            if block is None:
                ans['lab'].update(verdict='BLOCKED', why=why[:160])
            else:
                ans['lab'].update(verdict=block['verdict'], final=block)
    return fit_answer(ans)


def broker_lab(a, context_factory=None):
    """master_orchestrate kind 'lab'. Without a configured lab on this controller the answer is an error, which the box
    counts as an incomplete T7 (never a pass)."""
    path = os.environ.get('PROCURATOR_LAB_CONFIG')
    if context_factory is None and (not path or not os.path.isfile(path)):
        return {'error': 'the lab is not available in this preview: no lab is configured on this controller'}
    ctx = (context_factory or _context_from_config)(path)
    if ctx is None:
        return {'error': 'the lab configuration is incomplete'}
    try:
        return box_round(a, ctx)
    except Exception as e:                      # a lab that breaks is an incomplete phase, never a pass
        return {'error': 'the lab round failed: %s' % type(e).__name__}


def _context_from_config(path):
    """The controller's lab from its configuration file. No pool adapter exists yet, so this stays incomplete until one does."""
    with open(path) as f:
        cfg = json.load(f)
    need = ('ledger', 'pool_socket', 'plan', 'catalog', 'graders', 'incidents', 'mirrors')
    if any(not cfg.get(k) for k in need):
        return None
    import lab_archive
    import lab_service
    with open(cfg['catalog']) as f:
        catalog = json.load(f)
    with open(cfg['graders']) as f:
        graders = json.load(f)
    with open(cfg['plan'], 'rb') as f:
        plan, plan_digest = L.from_canonical(f.read())
    svc = lab_service.LabService(cfg['ledger'], lab_service.PoolProvider(cfg['pool_socket'], paid=bool(cfg.get('pool_paid'))))
    mirrors = cfg['mirrors']
    fetch = lambda repo, sha: lab_archive.from_git(mirrors[repo], sha)
    return Context(svc, plan, plan_digest, catalog, graders, IncidentStore(cfg['incidents']), fetch, cfg.get('private_dir'),
                   cfg.get('owner', 'owner'), cfg.get('allowed_files') or [])
