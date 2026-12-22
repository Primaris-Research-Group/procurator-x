"""x.run_context (v0.4.0 plan, MA-02): what a run's conversation knows about its Master Run, read from the run's own evidence.

Core calls read(scope, ref, env) for a conversation session (Core conversations.py, through this add-on's manifest). Whose run it
is comes from the session's binding, never from the request:
  run thread   its own job (scope['job_key']); ref is ignored as an identity
  X or Core    the owner's run named by ref (a 16-hex job ID); the box has one owner, so every run here is theirs

What it reads: the build store the gateway plugin writes (gateway_state/procurator-build: jobs.json, reports/<id>.json). It never
reaches a builder (no SSH), writes nothing there and starts nothing. What it keeps (state/x-run-snapshots.sqlite3): the last
STRUCTURED progress line (MASTER-STATE) with the time the box reported it, because the final report replaces the live summary;
the final evidence (verification, tested commit, pull request head, review, pull request) kept apart from progress; and a
short timeline of status changes. Rules:
  - a report older than the one already seen changes nothing (out of order);
  - a terminal run never goes back to running (a late live report is ignored and said so);
  - counts are "reported" by the box, never a percentage; a field the report does not give stays unknown (None);
  - freshness: a run's report older than five minutes while it is active is "delayed", and the answer says so;
  - a test result on a commit the pull request has moved past is stale.
  - `material` (v0.4.0 MA-06): what a progress email may not go out over once it changed: status, open question, checks and
    objectives as reported, and the final evidence (tests, tested commit, pull request head and state, verification, review).
    No report time, freshness, sleep or note: a heartbeat changes none of it. Core fingerprints this block before a send.
Standard library only.
"""
import datetime as dt
import hashlib
import json
import re
import sqlite3
import time
from pathlib import Path

ID = re.compile(r'^[a-f0-9]{16}$')
SHA = re.compile(r'^[a-f0-9]{40}$')
PR = re.compile(r'^https://github\.com/[A-Za-z0-9-]{1,39}/[A-Za-z0-9._-]{1,100}/pull/\d{1,7}$')
FINAL = ('done', 'failed', 'cancelled', 'expired', 'rejected')
ACTIVE = ('queued', 'claimed', 'preparing', 'running', 'waiting_owner', 'testing', 'pushing', 'cancel_requested')
WORKING = ('claimed', 'preparing', 'running', 'testing', 'pushing')
FRESH_S = 300
TIMELINE = 24


class Unavailable(ValueError):
    pass


def secs(v):
    """Epoch seconds from seconds, milliseconds or ISO text (the plugin writes ms, the builder ISO)."""
    if isinstance(v, str):
        try:
            return dt.datetime.fromisoformat(v.replace('Z', '+00:00')).timestamp()
        except ValueError:
            return 0.0
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        return 0.0
    return v / 1000.0 if v > 1e11 else float(v)


def master_state(summary):
    """The box's MASTER-STATE line, checked field by field (the same reading as the Builds page and master.mjs)."""
    s = str(summary or '')
    if not s.startswith('MASTER-STATE '):
        return None
    try:
        v = json.loads(s[len('MASTER-STATE '):])
    except ValueError:
        return None
    if not isinstance(v, dict):
        return None
    num = lambda x: x if isinstance(x, (int, float)) and not isinstance(x, bool) else 0
    objs = []
    for o in (v.get('o') if isinstance(v.get('o'), list) else [])[:40]:
        if isinstance(o, list) and len(o) == 4:
            objs.append({'id': str(o[0])[:16], 'status': {'o': 'open', 'd': 'done', 'p': 'parked'}.get(o[1], '?'), 'attempts': int(num(o[2])), 'title': str(o[3])[:60]})
    gp = v.get('gp') if isinstance(v.get('gp'), list) and len(v['gp']) == 2 else None
    return {'phase': str(v.get('ph') or '')[:12], 'cycle': int(num(v.get('c'))), 'kept': int(num(v.get('k'))), 'discarded': int(num(v.get('x'))),
            'clean_passes': int(num(v.get('cp'))),
            'checks_passing': int(num(gp[0])) if gp else None, 'checks_total': int(num(gp[1])) if gp else None,
            'sleep_until': num(v.get('sl')), 'sleep_why': str(v.get('why') or '')[:80], 'agent_min': num(v.get('am')), 'budget_min': num(v.get('ab')),
            'objectives': objs, 'more': int(num(v.get('more'))), 'awaiting': str(v.get('q') or '')[:60]}


def _final(report):
    """The final evidence, each field on its own: unknown stays None."""
    t = report.get('tests') if isinstance(report.get('tests'), dict) else {}
    v = report.get('verification') if isinstance(report.get('verification'), dict) else {}
    rv = v.get('review') if isinstance(v.get('review'), dict) else {}
    tested = t.get('commit') if SHA.match(str(t.get('commit') or '')) else None
    head = report.get('pr_head') if SHA.match(str(report.get('pr_head') or '')) else None
    state = t.get('state') if t.get('state') in ('passed', 'failed', 'not_run', 'unavailable') else (
        {'passed': 'passed', 'failed': 'failed', 'timed_out': 'failed'}.get(str(t.get('status') or ''), None) if t else None)
    if state in ('passed', 'failed', 'unavailable') and tested and head and tested != head:
        state = 'stale'
    url = report.get('pr_url') if PR.match(str(report.get('pr_url') or '')) else None
    return {'tests': state, 'tested_sha': tested, 'pr_head': head, 'pr_url': url,
            'pr_state': report.get('pr_state') if report.get('pr_state') in ('OPEN', 'MERGED', 'CLOSED') else ('OPEN' if url else None),
            'verified': (v.get('passed') is True) if v else None, 'review': str(rv.get('verdict') or '')[:20] or None if rv else None,
            'unresolved': str(v.get('unresolved') or '')[:20] or None if v else None}


class Snapshots:
    def __init__(self, path, now=time.time):
        self.path, self.now = str(path), now
        Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        with self.db() as db:
            db.executescript('''
                CREATE TABLE IF NOT EXISTS snapshots(
                  job TEXT PRIMARY KEY CHECK(length(job)=16), status TEXT NOT NULL, observed REAL NOT NULL, received REAL NOT NULL,
                  fingerprint TEXT NOT NULL, progress TEXT, progress_at REAL, final TEXT, note TEXT, revision INTEGER NOT NULL DEFAULT 1);
                CREATE TABLE IF NOT EXISTS timeline(
                  job TEXT NOT NULL, at REAL NOT NULL, event TEXT NOT NULL CHECK(length(event) <= 120), PRIMARY KEY(job, at, event));
            ''')

    def db(self):
        con = sqlite3.connect(self.path, timeout=15)
        con.row_factory = sqlite3.Row
        return con

    def observe(self, job, status, report):
        """Record what this report says, by the rules above; return the snapshot as now kept."""
        observed = secs(report.get('updated_at')) or secs(report.get('finished_at')) or 0.0
        fp = hashlib.sha256(json.dumps(report, sort_keys=True, default=str).encode()).hexdigest()[:24]
        progress = master_state(report.get('summary'))
        final = _final(report)
        t = self.now()
        with self.db() as db:
            old = db.execute('SELECT * FROM snapshots WHERE job=?', (job,)).fetchone()
            note = None
            if old and old['fingerprint'] == fp and old['status'] == status:
                return self._out(old)
            if old and observed and observed < old['observed']:
                note = 'an older report arrived after a newer one; it was ignored'
                db.execute('UPDATE snapshots SET note=? WHERE job=?', (note, job))
                return self._out(db.execute('SELECT * FROM snapshots WHERE job=?', (job,)).fetchone())
            if old and old['status'] in FINAL and status not in FINAL:
                note = 'a live report arrived after the run ended; the run stays %s' % old['status']
                db.execute('UPDATE snapshots SET note=? WHERE job=?', (note, job))
                return self._out(db.execute('SELECT * FROM snapshots WHERE job=?', (job,)).fetchone())
            keep_progress = json.dumps(progress) if progress else (old['progress'] if old else None)
            progress_at = (observed or t) if progress else (old['progress_at'] if old else None)
            keep_final = json.dumps(final) if any(v is not None for v in final.values()) else (old['final'] if old else None)
            db.execute('INSERT OR REPLACE INTO snapshots(job, status, observed, received, fingerprint, progress, progress_at, final, note, revision) '
                       'VALUES(?,?,?,?,?,?,?,?,?,?)', (job, status, observed or (old['observed'] if old else 0.0), t, fp, keep_progress, progress_at,
                                                         keep_final, None, (old['revision'] + 1) if old else 1))
            if not old or old['status'] != status:
                db.execute('INSERT OR IGNORE INTO timeline(job, at, event) VALUES(?,?,?)', (job, observed or t, 'status ' + status))
            db.commit()
            return self._out(db.execute('SELECT * FROM snapshots WHERE job=?', (job,)).fetchone())

    def timeline(self, job):
        with self.db() as db:
            rows = db.execute('SELECT at, event FROM timeline WHERE job=? ORDER BY at DESC LIMIT ?', (job, TIMELINE)).fetchall()
        return [{'at': r['at'], 'event': r['event']} for r in reversed(rows)]

    @staticmethod
    def _out(row):
        return {'status': row['status'], 'observed': row['observed'], 'received': row['received'],
                'progress': json.loads(row['progress']) if row['progress'] else None, 'progress_at': row['progress_at'],
                'final': json.loads(row['final']) if row['final'] else None, 'note': row['note'], 'revision': row['revision']}


def _read_json(path, default):
    try:
        return json.loads(Path(path).read_text())
    except (OSError, ValueError):
        return default


def condition(status, progress, now):
    """queued, running, waiting, sleeping, paused, finishing or terminal, as far as the evidence shows; else unknown."""
    if status in FINAL:
        return 'terminal'
    if status == 'queued':
        return 'queued'
    if status == 'waiting_owner':
        return 'waiting'
    if status == 'cancel_requested':
        return 'finishing'
    if status in WORKING:
        if progress and progress.get('sleep_until') and progress['sleep_until'] > now:
            return 'paused' if progress.get('sleep_why') == 'paused by you' else 'sleeping'
        if progress and progress.get('phase') in ('finish', 'done'):
            return 'finishing'
        return 'running'
    return 'unknown'


def material(status, question, progress, final):
    """The run's material state for a progress email (MA-06): nothing that moves with every report."""
    p = progress or {}
    f = final or {}
    return {'status': status, 'question': question or None,
            'checks': [p.get('checks_passing'), p.get('checks_total')] if p.get('checks_total') is not None else None,
            'objectives': sorted([o['id'], o['status']] for o in p.get('objectives') or []),
            'tests': f.get('tests'), 'tested_sha': f.get('tested_sha'), 'pr_head': f.get('pr_head'), 'pr_state': f.get('pr_state'),
            'verified': f.get('verified'), 'review': f.get('review'), 'unresolved': f.get('unresolved')}


def read(scope, ref, env):
    """The run's snapshot for a conversation. Raises nothing for a missing run: says what is not known."""
    role = scope.get('role')
    job = scope.get('job_key') if role == 'run' else (ref if isinstance(ref, str) and ID.match(ref) else None)
    if not job or not ID.match(str(job)):
        return {'known': False, 'why': 'name the run (its 16-character ID)' if role != 'run' else 'this conversation has no run'}
    base = Path(env.get('gateway_state') or '/opt/procurator/state') / 'procurator-build'
    jobs = _read_json(base / 'jobs.json', {})
    rec = next((j for j in (jobs.get('jobs') if isinstance(jobs, dict) and isinstance(jobs.get('jobs'), list) else [])
                if isinstance(j, dict) and j.get('id') == job), None)
    if not rec:
        return {'known': False, 'job': job, 'why': 'no run with that ID on this server (it may be older than the 200 kept)'}
    plan = rec.get('plan') if isinstance(rec.get('plan'), dict) else {}
    report = _read_json(base / 'reports' / (job + '.json'), {})
    report = report if isinstance(report, dict) else {}
    status = str(rec.get('status') or '')
    if status in ('pending',):
        return {'known': True, 'job': job, 'title': str(plan.get('title') or '')[:100], 'status': 'pending',
                'condition': 'not approved', 'why': 'this run has not been approved; it has no conversation evidence yet'}
    now = float(env.get('now') or time.time())
    snaps = Snapshots(Path(env.get('state') or '/var/lib/procurator-web') / 'x-run-snapshots.sqlite3', now=lambda: now)
    snap = snaps.observe(job, status, report)
    progress, final = snap['progress'], snap['final']
    age = max(0.0, now - snap['observed']) if snap['observed'] else None     # None: no report from the box yet
    cond = condition(snap['status'], progress, now)
    fresh = None if cond == 'terminal' or age is None else age <= FRESH_S
    notes = [n for n in (snap['note'],) if n]
    if cond != 'terminal' and fresh is False:
        notes.append('the last report is %d minutes old: delayed, disconnected or the builder is offline' % (age // 60))
    if snap['observed'] == 0:
        notes.append('no report from the builder yet')
    if progress and progress.get('more'):
        notes.append('%d more objectives are not listed (ledger.json on the branch)' % progress['more'])
    out = {'known': True, 'job': job, 'title': str(plan.get('title') or '')[:100], 'repo': str(plan.get('repo') or '')[:140],
           'kind': 'master' if plan.get('kind') == 'master' else 'build', 'status': snap['status'], 'condition': cond,
           'observed_at': snap['observed'] or None, 'received_at': snap['received'], 'fresh': fresh,
           'progress': None, 'final': final, 'question': str(report.get('question') or '')[:600] if snap['status'] == 'waiting_owner' else None,
           'timeline': snaps.timeline(job), 'notes': notes}
    out['material'] = material(snap['status'], out['question'], progress, final)
    if progress:
        out['progress'] = {'phase': progress['phase'], 'cycle': progress['cycle'], 'observed_at': snap['progress_at'],
                           'checks': {'passing': progress['checks_passing'], 'total': progress['checks_total'], 'as': 'reported by the box'},
                           'objectives': progress['objectives'][:12], 'more': progress['more'] + max(0, len(progress['objectives']) - 12),
                           'sleep_until': progress['sleep_until'] or None, 'sleep_why': progress['sleep_why'] or None}
    return out
