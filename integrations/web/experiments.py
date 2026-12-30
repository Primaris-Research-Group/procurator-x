#!/usr/bin/env python3
"""X-LAB packet 15: optimization experiments judged against measured noise. Standard library only.

An experiment is declared before it runs, and its digest is what the owner approves (approval.record, subject
"experiment:<id>"): one primary metric and its direction, correctness constraints, the measurement command, the minimum
effect, how often the baseline is repeated, the development seeds, the confirmation seeds (disjoint from them), the
retest seeds, the machines, the plan of pairs, the spending limit and the hypotheses. Nothing in it changes afterwards.

How it runs:
  calibrate  baseline against baseline, paired and interleaved, on the development seeds: the measured noise
  select     each hypothesis against the base on the development seeds; a candidate must keep every correctness
             constraint in every pair and clear the minimum effect with a lower bound that uses the larger of its own
             spread and the measured noise. Stops at the end, or early when `patience` hypotheses in a row bring no
             gain over the best so far.
  confirm    once, the selected candidate on the confirmation seeds, which nothing before has touched
  retest     the integrated head against the base on the retest seeds; a confident regression, or a gain that no
             longer clears the margin, blocks acceptance

Every trial is a pair member on one machine: the two arms of a pair run on the same machine, back to back, in an order
that alternates (AB, BA, AB, ...) so drift cancels. All machines must report the same profile. Every trial, kept or
discarded, measured or not, is in the experiment's ledger and in the project store's spend receipts, under one runner
reservation for the spending limit; a trial that could take the spend past the limit is not started. Each trial's cost comes
off that reservation, and what is left stays held against the project's ceiling, so no other work can take it, until the
experiment is over: at its result, or, when it is confirmed, after the retest. Then the unused rest is given back, once
(packet S06). Every hypothesis and why it was kept or discarded is logged.

Results (each its own word): PROMOTED, CONFIRMED, NO_EFFECT, PLATEAU, REJECTED_CORRECTNESS, NOT_CONFIRMED,
REGRESSION_AFTER_INTEGRATION, IMPROVEMENT_LOST, BUDGET_EXHAUSTED, MISSING_MEASUREMENT, CANCELLED. Promoting means
recommending: merging stays with people.
"""
import hashlib
import json
import math
import re
import sqlite3
import statistics
import subprocess
import time

import project_store as PS

SHA = re.compile(r'^[0-9a-f]{40}$')
ID = re.compile(r'^[a-z0-9][a-z0-9._-]{0,40}$')
Z = 2.0
RESULTS = {
    'PROMOTED': 'Cleared the margin on unseen seeds and kept it on the integrated head. A recommendation: merging stays with people.',
    'CONFIRMED': 'Cleared the margin on unseen seeds; waiting for the retest on the integrated head.',
    'NO_EFFECT': 'No hypothesis cleared the minimum effect against the measured noise on the development seeds.',
    'PLATEAU': 'Stopped early: several hypotheses in a row brought no gain, and none had cleared the margin.',
    'REJECTED_CORRECTNESS': 'The only candidates that were faster broke a correctness constraint (for example, they did less work).',
    'NOT_CONFIRMED': 'Selected on the development seeds but did not clear the margin on the unseen confirmation seeds.',
    'REGRESSION_AFTER_INTEGRATION': 'The integrated head is confidently worse than the base: acceptance is blocked.',
    'IMPROVEMENT_LOST': 'The integrated head no longer clears the margin over the base: acceptance is blocked.',
    'BUDGET_EXHAUSTED': 'The next trial could have taken spending past the limit, so the experiment stopped.',
    'MISSING_MEASUREMENT': 'A measurement the decision needs is missing, so no decision is made.',
    'CANCELLED': 'Cancelled by the owner; trials already run stay in the ledger.',
}
TERMINAL = set(RESULTS) - {'CONFIRMED'}


class ExperimentError(ValueError):
    pass


class Stop(Exception):
    def __init__(self, result, why):
        super().__init__(why)
        self.result = result


def canon(v):
    return json.dumps(v, sort_keys=True, separators=(',', ':'))


def digest(v):
    return hashlib.sha256(canon(v).encode()).hexdigest()


def gain(base, cand, direction):
    """The candidate's relative improvement over its paired base trial (positive is better)."""
    return (base - cand) / base if direction == 'lower' else (cand - base) / base


def decide(gains, noise_sd, min_effect):
    n = len(gains)
    mean = statistics.fmean(gains) if n else 0.0
    sd = statistics.stdev(gains) if n > 1 else float('inf')
    se = max(sd, noise_sd) / math.sqrt(n) if n else float('inf')
    return {'n': n, 'mean': round(mean, 6), 'sd': round(sd, 6) if sd != float('inf') else None, 'lower': round(mean - Z * se, 6),
            'upper': round(mean + Z * se, 6), 'min_effect': min_effect, 'clears': n > 0 and mean - Z * se >= min_effect}


def check_spec(spec):
    s = spec if isinstance(spec, dict) else {}
    m = s.get('metric') or {}
    if not isinstance(m.get('name'), str) or m.get('direction') not in ('lower', 'higher'):
        raise ExperimentError('The primary metric is {name, direction: lower|higher}.')
    for c in s.get('constraints') or []:
        if not isinstance(c, dict) or not isinstance(c.get('output'), str) or not (('equals' in c and c['equals'] == 'baseline') or isinstance(c.get('max'), (int, float))):
            raise ExperimentError('A constraint is {output, equals: "baseline"} or {output, max: n}.')
    if not s.get('constraints'):
        raise ExperimentError('At least one correctness constraint: a faster result that does less work must not win.')
    cmd = s.get('command')
    if not isinstance(cmd, list) or not cmd or not all(isinstance(a, str) for a in cmd):
        raise ExperimentError('The measurement command is a list of arguments (no shell).')
    if not (isinstance(s.get('min_effect'), (int, float)) and 0 < s['min_effect'] < 1):
        raise ExperimentError('The minimum effect is a fraction between 0 and 1 (0.05 is 5%).')
    for k, lo in (('baseline_repeats', 2), ('repeats', 1), ('patience', 1)):
        if not (isinstance(s.get(k), int) and lo <= s[k] <= 50):
            raise ExperimentError('%s is a whole number from %d to 50.' % (k, lo))
    seeds = {k: s.get(k) for k in ('dev_seeds', 'confirm_seeds', 'retest_seeds')}
    for k, v in seeds.items():
        if not isinstance(v, list) or len(v) < 2 or not all(isinstance(x, int) for x in v) or len(set(v)) != len(v):
            raise ExperimentError('%s is a list of at least two distinct whole numbers.' % k)
    if set(seeds['dev_seeds']) & set(seeds['confirm_seeds']):
        raise ExperimentError('Confirmation seeds must be unseen: they share %s with the development seeds.' % sorted(set(seeds['dev_seeds']) & set(seeds['confirm_seeds'])))
    if not isinstance(s.get('machines'), list) or not s['machines'] or not all(isinstance(x, str) for x in s['machines']):
        raise ExperimentError('machines is a list of machine names.')
    if not (isinstance(s.get('spend_limit_usd'), (int, float)) and 0 < s['spend_limit_usd'] <= 50):
        raise ExperimentError('The spending limit is from $0 to $50.')
    if not (isinstance(s.get('trial_seconds_max'), int) and 1 <= s['trial_seconds_max'] <= 3600):
        raise ExperimentError('trial_seconds_max bounds one trial, 1 to 3600 seconds.')
    if not SHA.match(str(s.get('base') or '')):
        raise ExperimentError('base is the 40-hex base revision.')
    hs = s.get('hypotheses')
    if not isinstance(hs, list) or not hs or len({h.get('id') for h in hs if isinstance(h, dict)}) != len(hs) \
            or not all(isinstance(h, dict) and ID.match(str(h.get('id'))) and SHA.match(str(h.get('revision'))) and isinstance(h.get('description'), str) for h in hs):
        raise ExperimentError('hypotheses are [{id, revision (40 hex), description}], ids unique.')
    return s


class CommandRunner:
    """Runs the measurement command (argv, no shell) with {machine}, {revision}, {seed} and {trial} filled in, and reads one
    JSON object from its output. Anything else (a non-zero exit, no output, bad JSON, a timeout) is a missing measurement."""

    def __init__(self, command, profiles, timeout=120):
        self.command, self.profiles, self.timeout = command, profiles, timeout

    def profile(self, machine):
        return self.profiles.get(machine)

    def measure(self, machine, revision, seed, trial):
        argv = [a.format(machine=machine, revision=revision, seed=seed, trial=trial) for a in self.command]
        try:
            r = subprocess.run(argv, capture_output=True, text=True, timeout=self.timeout)
            out = json.loads(r.stdout[:100000]) if r.returncode == 0 and r.stdout.strip() else None
        except (subprocess.TimeoutExpired, ValueError, OSError):
            return None
        return out if isinstance(out, dict) else None


class Experiments:
    def __init__(self, path, store, runner, now=time.time):
        self.path, self.store, self.runner, self.now = path, store, runner, now
        db = sqlite3.connect(path, timeout=30)
        try:
            db.executescript('''
            CREATE TABLE IF NOT EXISTS experiments (id TEXT PRIMARY KEY, project TEXT, work_id TEXT, spec TEXT, digest TEXT, state TEXT,
                result TEXT, why TEXT, noise_sd REAL, selected TEXT, confirmed INTEGER DEFAULT 0, reservation TEXT, cancelled_by TEXT, at REAL);
            CREATE TABLE IF NOT EXISTS hypotheses (exp TEXT, id TEXT, revision TEXT, description TEXT, stage TEXT, status TEXT, reason TEXT,
                decision TEXT, at REAL, PRIMARY KEY (exp, id, stage));
            CREATE TABLE IF NOT EXISTS trials (exp TEXT, n INTEGER, stage TEXT, hypothesis TEXT, pair INTEGER, arm TEXT, revision TEXT, seed INTEGER,
                machine TEXT, position INTEGER, metric REAL, outputs TEXT, status TEXT, seconds REAL, cost_usd REAL, receipt TEXT, at REAL,
                PRIMARY KEY (exp, n));''')
        finally:
            db.close()

    def _db(self):
        db = sqlite3.connect(self.path, timeout=30)
        db.row_factory = sqlite3.Row
        return db

    def _rows(self, sql, args=()):
        with self._db() as db:
            return [dict(r) for r in db.execute(sql, args)]

    def _exp(self, eid):
        e = self._rows('SELECT * FROM experiments WHERE id = ?', (eid,))
        if not e:
            raise ExperimentError('No experiment %s.' % eid)
        e = e[0]
        e['spec'] = json.loads(e['spec'])
        return e

    def _set(self, eid, **kw):
        with self._db() as db:
            db.execute('UPDATE experiments SET %s WHERE id = ?' % ', '.join('%s = ?' % k for k in kw), list(kw.values()) + [eid])

    # ------------------------------------------------------------------------------------------------------ declaring
    def create(self, project, work_id, spec):
        s = check_spec(spec)
        st = self.store.state(project)
        if work_id not in st['work']:
            raise ExperimentError('The experiment belongs to an existing work item.')
        d = digest(s)
        eid = 'x-' + d[:12]
        with self._db() as db:
            if db.execute('SELECT 1 FROM experiments WHERE id = ?', (eid,)).fetchone():
                raise ExperimentError('That exact experiment is already declared as %s.' % eid)
            db.execute('INSERT INTO experiments (id, project, work_id, spec, digest, state, at) VALUES (?,?,?,?,?,?,?)',
                       (eid, project, work_id, canon(s), d, 'declared', self.now()))
            for h in s['hypotheses']:
                db.execute('INSERT INTO hypotheses VALUES (?,?,?,?,?,?,?,?,?)', (eid, h['id'], h['revision'], h['description'], 'declared', 'declared', None, None, self.now()))
        return eid, d

    def cancel(self, eid, actor):
        """A running experiment stops before its next trial. One that only waits for its retest is over at once, and its money with it."""
        self._set(eid, cancelled_by=str(actor)[:120])
        if self._exp(eid)['state'] == 'waiting':
            self._finish(eid, 'CANCELLED', 'Cancelled by %s.' % str(actor)[:120])

    # ----------------------------------------------------------------------------------------------------------- running
    def run(self, eid):
        """Calibrate, select and confirm; returns the result (CONFIRMED waits for retest). A finished experiment answers
        with its result and runs nothing."""
        e = self._exp(eid)
        if e['result'] in TERMINAL:
            self._settle(e)                                  # again, in case the last process ended between the result and this
            return e['result']
        if e['result'] == 'CONFIRMED':
            return e['result']
        try:
            self._start(e)
            if e['noise_sd'] is None:
                self._calibrate(e)
                e = self._exp(eid)
            if not e['selected']:
                self._select(e)
                e = self._exp(eid)
            self._confirm(e)
            return self._finish(eid, 'CONFIRMED', 'Waiting for the retest on the integrated head.', terminal=False)
        except Stop as s:
            return self._finish(eid, s.result, str(s))

    def retest(self, eid, head):
        e = self._exp(eid)
        if e['result'] != 'CONFIRMED':
            raise ExperimentError('Only a confirmed experiment is retested (this one is %s).' % (e['result'] or e['state']))
        if not SHA.match(str(head)):
            raise ExperimentError('The integrated head is a 40-hex revision.')
        s = e['spec']
        try:
            pairs = self._pairs(e, 'retest', 'integrated', head, s['retest_seeds'], s['repeats'])
            self._constraints(pairs, s)
            d = decide([p['gain'] for p in pairs], e['noise_sd'], s['min_effect'])
            self._log(e, 'integrated', head, 'retest on %s' % head[:7], 'retest', 'kept' if d['clears'] else 'blocked',
                      None if d['clears'] else 'regression' if d['upper'] < 0 else 'gain below the margin', d)
            if d['upper'] < 0:
                raise Stop('REGRESSION_AFTER_INTEGRATION', 'The integrated head %s is worse than the base by %.1f%% (upper bound %.1f%%).' % (head[:7], -100 * d['mean'], 100 * d['upper']))
            if not d['clears']:
                raise Stop('IMPROVEMENT_LOST', 'On the integrated head the gain is %.1f%% (lower bound %.1f%%), under the %.1f%% margin.' % (100 * d['mean'], 100 * d['lower'], 100 * s['min_effect']))
            return self._finish(eid, 'PROMOTED', 'Gain %.1f%% (lower bound %.1f%%) on the integrated head %s.' % (100 * d['mean'], 100 * d['lower'], head[:7]))
        except Stop as st:
            if st.result == 'REJECTED_CORRECTNESS':
                st = Stop('REGRESSION_AFTER_INTEGRATION', 'The integrated head breaks a correctness constraint: %s' % st)
            return self._finish(eid, st.result, str(st))

    def _finish(self, eid, result, why, terminal=True):
        self._set(eid, result=result, why=why, state='finished' if terminal else 'waiting')
        if terminal:
            self._settle(self._exp(eid))
        return result

    def _settle(self, e):
        """The experiment is over: what its reservation did not use is given back. A second time changes nothing."""
        if e['reservation']:
            self.store.settle(e['project'], e['reservation'], 'experiment %s: %s' % (e['id'], e['result']), 'experiments')

    def _start(self, e):
        s, st = e['spec'], self.store.state(e['project'])
        want = [a for a in st['approvals'] if a.get('subject') == 'experiment:' + e['id']]
        if not any(a['digest'] == e['digest'] for a in want):
            raise ExperimentError('The owner has not approved experiment %s as declared (digest %s).' % (e['id'], e['digest'][:16]))
        profiles = [self.runner.profile(m) for m in s['machines']]
        if any(p is None for p in profiles) or any(canon(p) != canon(profiles[0]) for p in profiles):
            raise ExperimentError('The machines are not matched: %s.' % ', '.join('%s %s' % (m, canon(p)) for m, p in zip(s['machines'], profiles)))
        if not e['reservation']:
            price = (st['budget'].get('prices') or {}).get('runner')
            if not price or price['unit'] != 'minute':
                raise ExperimentError('The project budget has no per-minute runner price, so the spend cannot be bounded.')
            units = math.floor(s['spend_limit_usd'] / price['usd'])
            rid = 'xr-' + e['id'][2:]
            self.store.run(e['project'], 'budget.reserve', {'reservation_id': rid, 'work_id': e['work_id'], 'category': 'runner', 'units': units},
                           'experiments', 'controller', command_id=rid)
            st = self.store.state(e['project'])
            if rid not in st['reservations']:
                raise ExperimentError('The project store held the reservation: %s.' % st['holds'].get(e['work_id']))
            self._set(e['id'], reservation=rid, state='running')
            e['reservation'] = rid

    # ------------------------------------------------------------------------------------------------------------ trials
    def _spent(self, eid):
        return round(sum(r['cost_usd'] or 0 for r in self._rows('SELECT cost_usd FROM trials WHERE exp = ?', (eid,))), 6)

    def _trial(self, e, stage, hyp, pair, arm, revision, seed, machine, position):
        """One measurement, ledgered whatever happens to it."""
        s = e['spec']
        if self._exp(e['id'])['cancelled_by']:
            raise Stop('CANCELLED', 'Cancelled by %s.' % self._exp(e['id'])['cancelled_by'])
        st = self.store.state(e['project'])
        price = st['budget']['prices']['runner']['usd']
        limit = min(s['spend_limit_usd'], st['reservations'][e['reservation']]['bound_usd'])   # what is held for it, which whole units may put below the limit
        if self._spent(e['id']) + s['trial_seconds_max'] / 60.0 * price > limit + 1e-9:
            raise Stop('BUDGET_EXHAUSTED', 'Spent $%.2f of $%.2f; one more trial could cost $%.2f.' % (self._spent(e['id']), limit, s['trial_seconds_max'] / 60.0 * price))
        n = len(self._rows('SELECT n FROM trials WHERE exp = ?', (e['id'],))) + 1
        out = self.runner.measure(machine, revision, seed, n)
        metric = ((out or {}).get('metrics') or {}).get(s['metric']['name'])
        ok = isinstance(metric, (int, float)) and math.isfinite(metric) and metric > 0
        seconds = min(float((out or {}).get('seconds') or s['trial_seconds_max']), s['trial_seconds_max'])
        cost = round(seconds / 60.0 * price, 6)
        key = 'exp-%s-t%d' % (e['id'], n)
        self.store.run(e['project'], 'spend.record', {'key': key, 'usd': cost, 'source': 'experiment trial', 'work_id': e['work_id'],
                                                      'reservation_id': e['reservation'], 'final': False}, 'experiments', 'controller', command_id=key)
        with self._db() as db:
            db.execute('INSERT INTO trials VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)', (e['id'], n, stage, hyp, pair, arm, revision, seed, machine, position,
                       metric if ok else None, canon((out or {}).get('outputs') or {}), 'measured' if ok else 'missing', seconds, cost, key, self.now()))
        return {'metric': metric if ok else None, 'outputs': (out or {}).get('outputs') or {}}

    def _pairs(self, e, stage, hyp, revision, seeds, repeats, base_revision=None):
        """Paired, interleaved trials: both arms on one machine, back to back, the order alternating pair by pair."""
        s = e['spec']
        base = base_revision or s['base']
        pairs, k = [], len(self._rows('SELECT DISTINCT pair FROM trials WHERE exp = ?', (e['id'],)))
        for i, seed in enumerate(seeds):
            machine = s['machines'][i % len(s['machines'])]
            for r in range(repeats):
                k += 1
                order = (('base', base), ('cand', revision)) if k % 2 else (('cand', revision), ('base', base))
                got = {}
                for pos, (arm, rev) in enumerate(order):
                    got[arm] = self._trial(e, stage, hyp, k, arm, rev, seed, machine, pos)
                if got['base']['metric'] is None or got['cand']['metric'] is None:
                    raise Stop('MISSING_MEASUREMENT', '%s: no %s from %s on seed %d (pair %d).' % (stage, s['metric']['name'],
                               'the base' if got['base']['metric'] is None else revision[:7], seed, k))
                pairs.append({'seed': seed, 'machine': machine, 'base': got['base'], 'cand': got['cand'],
                              'gain': gain(got['base']['metric'], got['cand']['metric'], s['metric']['direction'])})
        return pairs

    @staticmethod
    def _constraints(pairs, s):
        for p in pairs:
            for c in s['constraints']:
                v = p['cand']['outputs'].get(c['output'])
                if c.get('equals') == 'baseline' and v != p['base']['outputs'].get(c['output']):
                    raise Stop('REJECTED_CORRECTNESS', '%s is %s, the base did %s (seed %d).' % (c['output'], v, p['base']['outputs'].get(c['output']), p['seed']))
                if 'max' in c and (not isinstance(v, (int, float)) or v > c['max']):
                    raise Stop('REJECTED_CORRECTNESS', '%s is %s, more than %s (seed %d).' % (c['output'], v, c['max'], p['seed']))

    def _log(self, e, hid, revision, description, stage, status, reason, decision):
        with self._db() as db:
            db.execute('INSERT OR REPLACE INTO hypotheses VALUES (?,?,?,?,?,?,?,?,?)', (e['id'], hid, revision, description, stage, status, reason,
                                                                                        canon(decision) if decision else None, self.now()))

    # ------------------------------------------------------------------------------------------------------------ stages
    def _calibrate(self, e):
        s = e['spec']
        pairs = self._pairs(e, 'calibrate', 'baseline', s['base'], s['dev_seeds'], s['baseline_repeats'], base_revision=s['base'])
        g = [p['gain'] for p in pairs]
        noise = statistics.stdev(g)
        self._log(e, 'baseline', s['base'], 'baseline against itself', 'calibrate', 'measured', None, {'n': len(g), 'noise_sd': round(noise, 6), 'mean': round(statistics.fmean(g), 6)})
        self._set(e['id'], noise_sd=noise)

    def _select(self, e):
        s, best, best_gain, quiet, broke, missing = e['spec'], None, None, 0, [], []
        for i, h in enumerate(s['hypotheses']):
            try:
                pairs = self._pairs(e, 'select', h['id'], h['revision'], s['dev_seeds'], s['repeats'])
                self._constraints(pairs, s)
            except Stop as st:
                if st.result == 'REJECTED_CORRECTNESS':
                    broke.append(h['id'])
                    self._log(e, h['id'], h['revision'], h['description'], 'select', 'discarded', 'correctness: %s' % st, None)
                    quiet += 1
                elif st.result == 'MISSING_MEASUREMENT':
                    missing.append(h['id'])
                    self._log(e, h['id'], h['revision'], h['description'], 'select', 'discarded', 'missing measurement: %s' % st, None)
                    quiet += 1
                else:
                    self._log(e, h['id'], h['revision'], h['description'], 'select', 'stopped', str(st), None)
                    raise
            else:
                d = decide([p['gain'] for p in pairs], e['noise_sd'], s['min_effect'])
                better = d['clears'] and (best is None or d['mean'] >= best_gain + s['min_effect'])    # a real step forward
                if d['clears'] and (best is None or d['mean'] > best_gain):
                    if best:
                        self._log(e, best['id'], best['revision'], best['description'], 'select', 'discarded', 'a later hypothesis gained more', best['d'])
                    best, best_gain = dict(h, d=d), d['mean']
                    self._log(e, h['id'], h['revision'], h['description'], 'select', 'selected', None, d)
                else:
                    self._log(e, h['id'], h['revision'], h['description'], 'select', 'discarded',
                              'below the margin against the measured noise' if not d['clears'] else 'no more gain than %s' % best['id'], d)
                quiet = 0 if better else quiet + 1
            if quiet >= s['patience'] and i + 1 < len(s['hypotheses']):
                for h2 in s['hypotheses'][i + 1:]:
                    self._log(e, h2['id'], h2['revision'], h2['description'], 'select', 'not tried', 'plateau: %d hypotheses in a row gained nothing' % quiet, None)
                if not best:
                    raise Stop('PLATEAU', '%d hypotheses in a row gained nothing; %d were not tried.' % (quiet, len(s['hypotheses']) - i - 1))
                break
        if not best:
            if broke:
                raise Stop('REJECTED_CORRECTNESS', 'Nothing cleared the margin without breaking a constraint (broken: %s).' % ', '.join(broke))
            if missing and len(missing) == len(s['hypotheses']):
                raise Stop('MISSING_MEASUREMENT', 'No hypothesis could be measured.')
            raise Stop('NO_EFFECT', 'None of %d hypotheses cleared %.1f%% against the measured noise.' % (len(s['hypotheses']), 100 * s['min_effect']))
        self._set(e['id'], selected=best['id'])

    def _confirm(self, e):
        s = e['spec']
        with self._db() as db:                               # once: a second confirmation can never be attempted
            if db.execute('UPDATE experiments SET confirmed = 1 WHERE id = ? AND confirmed = 0', (e['id'],)).rowcount != 1:
                raise Stop('NOT_CONFIRMED', 'The confirmation seeds were already used once.')
        h = next(x for x in s['hypotheses'] if x['id'] == e['selected'])
        pairs = self._pairs(e, 'confirm', h['id'], h['revision'], s['confirm_seeds'], s['repeats'])
        self._constraints(pairs, s)
        d = decide([p['gain'] for p in pairs], e['noise_sd'], s['min_effect'])
        self._log(e, h['id'], h['revision'], h['description'], 'confirm', 'confirmed' if d['clears'] else 'not confirmed',
                  None if d['clears'] else 'below the margin on unseen seeds', d)
        if not d['clears']:
            raise Stop('NOT_CONFIRMED', '%s gained %.1f%% on unseen seeds (lower bound %.1f%%), under the %.1f%% margin.' % (h['id'], 100 * d['mean'], 100 * d['lower'], 100 * s['min_effect']))

    # ------------------------------------------------------------------------------------------------------------ report
    def report(self, eid):
        e = self._exp(eid)
        trials = self._rows('SELECT * FROM trials WHERE exp = ? ORDER BY n', (eid,))
        return {'id': eid, 'digest': e['digest'], 'result': e['result'], 'meaning': RESULTS.get(e['result']), 'why': e['why'],
                'noise_sd': e['noise_sd'], 'selected': e['selected'], 'spent_usd': self._spent(eid), 'limit_usd': e['spec']['spend_limit_usd'],
                'hypotheses': self._rows('SELECT id, stage, status, reason, decision FROM hypotheses WHERE exp = ? ORDER BY at, id', (eid,)),
                'trials': len(trials), 'missing': sum(1 for t in trials if t['status'] == 'missing'),
                'seeds_by_stage': {st: sorted({t['seed'] for t in trials if t['stage'] == st}) for st in ('calibrate', 'select', 'confirm', 'retest')}}
