"""Project review on the Builds tab (X-LAB packet 13): one page per project in the opt-in project store.

Read in priority order: what waits on the owner (decisions from PR feedback, goals that need approval again, parked or held
work), the goals, the money (ceiling, reserved, spent, cleanup reserve), elapsed time, every task with its owner and what
blocks it, the draft PRs (the PR feedback router's own report, so the header and the PR section say the same thing), and a
comparison of the base, failing and repaired lab runs: each case's state per run, the observed values side by side, the
unexpected ones marked, and from each of those a link to the case, the revision, the trace and a replay. Lab versions that
differ and other unresolved risks are listed.

Where the data lives (all opt-in; a box without it shows Builds as before), under state/procurator-build/x-lab/:
  projects.sqlite3        the project store (packets 03-04), written here only by owner actions, with revision checks
  pr-feedback.sqlite3     the PR feedback router (packet 12), read here; owner decisions are answered through it
  runs/<project>/*.json   lab run records ("procurator-x/run@1"), written by the lab controller
  artifacts/<sha256>      lab artifacts by content digest; served only to a signed-in session, only when a run of that
                          project lists it, unexpired, with matching bytes; private ones (assessment data) need a passkey
  x-actions.sqlite3       this page's receipts: one per request id

Actions: pause, resume, cancel a task, replay a case, answer a decision, change the budget, approve a goal. Every one needs a
passkey sign-in and the store revision the page showed; budget changes and goal approvals also need a fresh passkey
assertion naming the project, the revision and the exact change. Each gives a receipt, and the same request id gives the
same receipt. A replay is keyed by run, case and revision, so a double click reserves one run. Nothing here runs a lab:
the replay is a work item with a runner reservation that the lab controller picks up. Standard library only.
"""
import datetime as dt
import glob
import hashlib
import json
import os
import re
import sqlite3
import time

import dashboard_assets as A
import lab_evidence as LE
import project_store as PS

esc = A.esc
PID = re.compile(r'^[a-z0-9][a-z0-9._-]{0,63}$')
SHA = re.compile(r'^[0-9a-f]{40}$')
HEX64 = re.compile(r'^[0-9a-f]{64}$')
REPO = re.compile(r'^[A-Za-z0-9-]{1,39}/[A-Za-z0-9._-]{1,100}$')
REQ = re.compile(r'^[A-Za-z0-9_-]{8,64}$')
RUN_FORMAT = 'procurator-x/run@1'
ROLES = ('base', 'failing', 'repaired')
ROLE_LABEL = {'base': 'Base', 'failing': 'Failing', 'repaired': 'Repaired'}
MAX_RUN_BYTES, MAX_ARTIFACT_BYTES = 2_000_000, 262_144
# One wording per state, used by the header, the tables and the API alike: (chip text, tone, sentence).
STATE = {
    'approved': ('approved', 'ok', 'Approved by you for this goal as it stands now.'),
    'needs_approval': ('needs your approval', 'warn', 'The goal changed since you approved it: nothing is claimed until you approve it again.'),
    'blocked': ('blocked', 'warn', 'Blocked: the lab, a timeout, the grader or the evidence failed, so there is no result. Not a product verdict.'),
    'stale': ('stale', 'warn', 'Stale: this evidence is for another revision or lab version, so it does not count.'),
    'flaky': ('flaky', 'warn', 'Flaky: the same inputs both passed and failed. Every attempt is kept; none is picked.'),
    'rejected': ('rejected', 'bad', 'Rejected: the evidence is malformed for its run and never counts.'),
    'passed': ('passed', 'ok', 'Passed on this revision.'),
    'failed': ('failed', 'bad', 'Failed every time it gave a result: a reproducible failure.'),
    'missing': ('no evidence', 'warn', 'No evidence for this case in this run.'),
    'expired': ('expired', 'warn', 'Expired: kept past its retention, so it no longer counts and its artifacts are gone.'),
}


def label(state):
    t, tone, why = STATE[state]
    return '<span class="chip %s" title="%s">%s</span>' % (tone, esc(why), esc(t))


def digest(v):
    return hashlib.sha256(json.dumps(v, sort_keys=True, separators=(',', ':'), default=str).encode()).hexdigest()


def iso_s(v):
    try:
        return dt.datetime.strptime(str(v), '%Y-%m-%dT%H:%M:%SZ').replace(tzinfo=dt.timezone.utc).timestamp()
    except ValueError:
        return 0.0


def human(s):
    s = int(max(0, s))
    return '%dd %dh' % (s // 86400, s % 86400 // 3600) if s >= 86400 else '%dh %dm' % (s // 3600, s % 3600 // 60) if s >= 3600 else '%dm' % (s // 60)


# --------------------------------------------------------------------------------------------------------- comparing runs
def env_state(env, run, now):
    """'usable', 'rejected', 'stale' or 'expired' for one evidence envelope inside a run record."""
    if not isinstance(env, dict) or env.get('format') != LE.FORMAT or any(k not in env for k in LE.FIELDS) or env.get('status') not in LE.ATTEMPT \
            or not isinstance(env.get('artifacts'), list) or not all(isinstance(a, dict) and HEX64.match(str(a.get('sha256') or '')) for a in env['artifacts']) \
            or not LE.WHEN.match(str(env.get('finished_at') or '')) or not isinstance(env.get('retention_days'), int):
        return 'rejected'
    rev = env['candidate_sha'] if env['target'] == 'candidate' else env['base_sha']
    if env['plan'] != run.get('lab_version') or rev != run.get('revision'):
        return 'stale'
    if LE.expires_at(env) <= now:
        return 'expired'
    return 'usable'


def case_state(states, usable):
    """One case in one run, from its envelopes: passed, failed, flaky, blocked, or why nothing counts."""
    got = {e['status'] for e in usable}
    if {'passed', 'failed'} <= got:
        return 'flaky'
    if got == {'passed'}:
        return 'passed'
    if 'failed' in got:
        return 'failed'
    if got == {'blocked'}:
        return 'blocked'
    for s in ('rejected', 'stale', 'expired'):
        if s in states:
            return s
    return 'missing'


def compare(runs, now):
    """The comparison of one group's newest base, failing and repaired runs."""
    by = {}
    for r in sorted(runs, key=lambda r: (iso_s(r.get('finished_at')), r.get('id'))):
        by[r['role']] = r                                           # the newest run of each role
    cases, risks = [], []
    names = sorted({e.get('case') for r in by.values() for e in r.get('envelopes') or [] if isinstance(e, dict) and isinstance(e.get('case'), str)})
    labs = {role: r.get('lab_version') for role, r in by.items()}
    if len(set(labs.values())) > 1:
        risks.append('The runs used different lab versions (%s): the comparison is not like for like.' % ', '.join(
            '%s %s' % (ROLE_LABEL[k], str(v)[:12]) for k, v in sorted(labs.items())))
    for role in ROLES:
        if role not in by:
            risks.append('No %s run in this comparison yet.' % role)
    for name in names:
        row = {'case': name, 'states': {}, 'fields': [], 'trace': {}, 'counts': {}}
        observed = {}
        for role, r in by.items():
            envs = [e for e in r.get('envelopes') or [] if isinstance(e, dict) and e.get('case') == name]
            states = [env_state(e, r, now) for e in envs]
            usable = [e for e, s in zip(envs, states) if s == 'usable']
            row['states'][role] = case_state(states, usable)
            row['counts'][role] = {s: states.count(s) for s in set(states)}
            if usable:
                last = sorted(usable, key=lambda e: (e['attempt'], e['finished_at']))[-1]
                observed[role] = last.get('observed') if isinstance(last.get('observed'), dict) else {}
                art = next((a for a in last['artifacts'] if a.get('kind') == 'trace'), None) or next((a for a in last['artifacts'] if a.get('kind') == 'state-diff'), None)
                if art:
                    row['trace'][role] = {'sha256': art['sha256'], 'kind': art.get('kind'), 'expires': LE.expires_at(last)}
        expected = ((by.get('base') or {}).get('expected') or {}).get(name)
        expected = expected if isinstance(expected, dict) else None
        for f in sorted({k for o in observed.values() for k in o}):
            values = {role: o.get(f) for role, o in observed.items()}
            known = bool(expected and f in expected) or 'base' in values       # without a base run or an expectation, nothing to compare to
            want = expected.get(f) if expected and f in expected else values.get('base')
            bad = [role for role in ROLES if known and role in values and (role != 'base' or (expected and f in expected)) and values[role] != want]
            row['fields'].append({'field': f, 'values': values, 'expected': want, 'unexpected': bad})
        for role, s in row['states'].items():
            if s in ('flaky', 'blocked', 'rejected', 'stale', 'expired'):
                risks.append('%s: %s in the %s run.' % (name, STATE[s][0], role))
        if row['states'].get('repaired') in ('failed', 'flaky'):
            risks.append('%s still does not pass after the repair.' % name)
        if row['states'].get('base') == 'failed':
            risks.append('%s already fails on the base revision.' % name)
        cases.append(row)
    return {'runs': {role: {k: r.get(k) for k in ('id', 'revision', 'lab_version', 'image', 'finished_at', 'repo', 'minutes')} for role, r in by.items()},
            'cases': cases, 'risks': risks}


# ------------------------------------------------------------------------------------------------------------- the mixin
class ProjectViews:
    """Mixed into BuildViews (dashboard_builds.py), so the Builds tab gains /builds/projects/<id>."""

    def xlab_dir(self):
        return self.state / 'procurator-build' / 'x-lab'

    def project_store(self):
        p = self.xlab_dir() / 'projects.sqlite3'
        return PS.ProjectStore(str(p), now=self.now) if p.exists() else None

    def project_ids(self):
        p = self.xlab_dir() / 'projects.sqlite3'
        if not p.exists():
            return []
        with sqlite3.connect('file:%s?mode=ro' % p, uri=True) as db:
            return [r[0] for r in db.execute('SELECT id FROM projects ORDER BY id')]

    def _router(self, store):
        p = self.xlab_dir() / 'pr-feedback.sqlite3'
        if not p.exists():
            return None
        import pr_feedback as PF
        return PF.Router(store, None, str(p), now=self.now, actor='dashboard')

    def _receipts(self):
        db = sqlite3.connect(str(self.xlab_dir() / 'x-actions.sqlite3'), timeout=30)
        db.row_factory = sqlite3.Row
        db.execute('CREATE TABLE IF NOT EXISTS receipts (request_id TEXT PRIMARY KEY, project TEXT, action TEXT, body TEXT, receipt TEXT, at REAL)')
        db.execute('CREATE TABLE IF NOT EXISTS replays (key TEXT PRIMARY KEY, request_id TEXT, receipt TEXT)')
        return db

    def _runs(self, pid):
        out, bad = [], []
        for f in sorted(glob.glob(str(self.xlab_dir() / 'runs' / pid / '*.json')))[:200]:
            try:
                if os.path.getsize(f) > MAX_RUN_BYTES:
                    raise ValueError('too large')
                r = json.loads(open(f, encoding='utf-8').read())
                if not isinstance(r, dict) or r.get('format') != RUN_FORMAT or r.get('project') != pid or r.get('role') not in ROLES \
                        or not SHA.match(str(r.get('revision') or '')) or not isinstance(r.get('envelopes'), list) or not PID.match(str(r.get('group') or '')):
                    raise ValueError('not a run record for this project')
                out.append(r)
            except (OSError, ValueError) as e:
                bad.append('%s: %s' % (os.path.basename(f), e))
        return out, bad

    # ----------------------------------------------------------------------------------------------------- the view
    def project_view(self, pid):
        if not PID.match(str(pid or '')) or pid not in self.project_ids():
            return None
        store = self.project_store()
        st = store.state(pid)
        now = self.now()
        money = PS.money(st)
        ready = PS.readiness(st)
        decisions = []
        router = self._router(store)
        prs = []
        if router:
            for r in router._rows('SELECT key FROM prs WHERE project = ? ORDER BY key', (pid,)):
                s = router.status(r['key'])
                prs.append(dict(s, line=self.pr_line(s), number=r['key'].rsplit('#', 1)[1], repo=r['key'].rsplit('#', 1)[0]))
                for d in s['decisions']:
                    if d['status'] == 'pending':
                        decisions.append({'id': d['id'], 'source': 'pr', 'pr': r['key'], 'kind': d['kind'], 'question': d['question'],
                                          'seen': digest([d['id'], d['status'], d['question']])[:16]})
        goals = []
        for gid, g in sorted(st['goals'].items()):
            ok = PS.approved(st, gid)
            goals.append({'id': gid, 'text': g.get('text'), 'allowed_paths': g.get('allowed_paths') or [], 'revision': g.get('revision'),
                          'state': 'approved' if ok else 'needs_approval', 'binding': PS.binding(st, gid)})
            if not ok and any(w.get('goal_id') == gid and w['status'] not in ('done', 'cancelled') for w in st['work'].values()):
                decisions.append({'id': 'goal:' + gid, 'source': 'goal', 'kind': 'approval', 'goal': gid, 'binding': PS.binding(st, gid),
                                  'question': 'Approve goal %s as it stands now (revision %s, allowed paths %s)? %s' % (
                                      gid, g.get('revision'), ', '.join(g.get('allowed_paths') or []) or 'any', STATE['needs_approval'][2])})
        tasks = []
        for wid, w in sorted(st['work'].items()):
            lease = PS.live_lease(st, wid, now) if w.get('lease') else None
            r = ready.get(wid) or {}
            why = []
            if wid in st['holds']:
                why.append('on hold: ' + st['holds'][wid])
            if r.get('blocked_by'):
                why.append('waits for ' + ', '.join(r['blocked_by']))
            if w['status'] == 'parked':
                why.append('parked: ' + (w.get('reason') or ''))
            if w.get('goal_id') and not PS.approved(st, w['goal_id']) and w['status'] not in ('done', 'cancelled'):
                why.append('goal %s needs your approval' % w['goal_id'])
            tasks.append({'id': wid, 'title': w['title'], 'kind': w['kind'], 'status': w['status'], 'role': w.get('role'),
                          'owner': (lease or {}).get('worker') or (w.get('assigned') or {}).get('worker') or '', 'attempts': w.get('attempts', 0),
                          'lease_until': (lease or {}).get('deadline'), 'blockers': why, 'goal': w.get('goal_id'),
                          'elapsed': now - iso_s(w.get('added_at'))})
            if w['status'] == 'parked' or wid in st['holds']:
                decisions.append({'id': 'work:' + wid, 'source': 'work', 'kind': 'parked' if w['status'] == 'parked' else 'hold',
                                  'question': '%s is %s. Cancel it, or change the budget or the plan so it can go on.' % (wid, '; '.join(why))})
        runs, bad = self._runs(pid)
        comparisons = []
        for group in sorted({r['group'] for r in runs}):
            c = compare([r for r in runs if r['group'] == group], now)
            c['group'] = group
            comparisons.append(c)
        risks = ['Run file %s is ignored.' % b for b in bad] + [r for c in comparisons for r in c['risks']] + \
            ['%s: %s' % (p['pr'], n) for p in prs for n in p['notes']]
        if st['spend']['quarantined']:
            risks.append('%d spend receipt(s) were quarantined (a key reused with different values).' % len(st['spend']['quarantined']))
        for key, u in sorted(PS.unreconciled(st).items()):   # S06: why no new work starts
            risks.append('Charge %s is %s: no new work starts until it is reconciled.' % (key, u['why']))
        v = {'id': pid, 'title': st['title'], 'status': st['status'], 'revision': st['revision'], 'paused': st['paused'],
             'elapsed': now - iso_s(st.get('created_at')), 'decisions': decisions, 'goals': goals,
             'budget': {'ceiling': money['ceiling'], 'reserved': money['reserved'], 'spent': money['spent'], 'available': money['available'],
                        'cleanup_reserve': st['budget'].get('cleanup_reserve_usd', 0.0), 'subscription_minutes': st['subscription_minutes'],
                        'prices': st['budget'].get('prices') or {}, 'max_units': st['budget'].get('max_units') or {}},
             'tasks': tasks, 'prs': prs, 'comparisons': comparisons, 'risks': risks, 'repos': sorted(st['repos'])}
        v['header'] = self.project_header(v)
        return v

    @staticmethod
    def pr_line(s):
        """The one sentence for a PR's state, used by the header and the PR report alike."""
        n = len(s['blockers'])
        return 'verified' if s['verdict'] == 'VERIFIED' else 'not verified: %d blocker%s' % (n, '' if n == 1 else 's')

    @staticmethod
    def project_header(v):
        if v['status'] == 'archived':
            state, text = 'archived', 'Archived.'
        elif v['paused']:
            state, text = 'paused', 'Paused by %s: %s' % (v['paused'].get('by'), v['paused'].get('reason') or '')
        elif v['decisions']:
            state, text = 'needs_you', '%d decision%s wait%s for you.' % (len(v['decisions']), '' if len(v['decisions']) == 1 else 's', 's' if len(v['decisions']) == 1 else '')
        elif any(p['verdict'] != 'VERIFIED' for p in v['prs']) or any(t['blockers'] for t in v['tasks'] if t['status'] not in ('done', 'cancelled')):
            state, text = 'blocked', 'Not ready: see the blockers below.'
        elif any(t['status'] == 'in_progress' for t in v['tasks']):
            state, text = 'running', 'Work is running.'
        elif v['prs']:
            state, text = 'verified', 'Every draft PR is verified.'
        else:
            state, text = 'idle', 'Nothing is running.'
        return {'state': state, 'text': text, 'prs': [{'pr': p['pr'], 'line': p['line']} for p in v['prs']]}

    # ------------------------------------------------------------------------------------------------------- pages
    def projects_section(self):
        ids = self.project_ids()
        if not ids:
            return ''
        store = self.project_store()
        rows = []
        for pid in ids:
            st = store.state(pid)
            rows.append('<li><a class="title" href="%s/builds/projects/%s">%s</a> <span class="sub">%s · revision %d</span></li>' % (
                self.root(), esc(pid), esc(st['title'] or pid), esc('paused' if st['paused'] else st['status']), st['revision']))
        return '<section class="card"><h2>Projects</h2><ul class="builds">%s</ul></section>' % ''.join(rows)

    def root(self):
        import dashboard
        return dashboard.ROOT

    def project_page(self, pid, sid):
        v = self.project_view(pid)
        if not v:
            return '<section class="card"><p class="empty">No project with that id.</p></section>'
        can = False
        if sid:
            o = self.owner_of(sid)
            can = o['method'] == 'passkey' and self.passkeys.credential_active(o['cred_id'])
        R, P = self.root(), '/builds/projects/' + pid
        req = lambda *k: 'px-' + digest([sid or '', pid, v['revision']] + list(k))[:24]     # one request id per intent per page load
        btn = lambda act, text, k, extra='', cls='': ('<button type="button" class="%s" data-px="%s" data-request="%s"%s>%s</button>' % (cls, act, req(act, *k), extra, esc(text))) if can else ''
        signin = '' if can else '<p class="sub">Acting here needs a <a href="%s/signin?next=%s">passkey sign-in</a>.</p>' % (R, esc(P))
        hd = v['header']
        tone = {'verified': 'ok', 'running': '', 'idle': '', 'archived': 'warn'}.get(hd['state'], 'warn')
        prs = ''.join('<li><a href="#pr-%s">%s</a>: <span data-pr-line="%s">%s</span></li>' % (esc(digest(p['pr'])[:8]), esc(p['pr']), esc(p['pr']), esc(p['line'])) for p in hd['prs'])
        head = ('<p class="sub" id="px-preview" style="margin:0 0 16px">Preview 1: lab runs, lab repairs, parallel builders, multi-repository publishing, experiments and schedules are '
                'not available in this preview. What this page shows comes only from your own project store.</p>'
                '<section class="card wide" aria-labelledby="px-h"><div class="row"><h2 id="px-h" class="inline">Where it stands</h2> %s</div>'
                '<p id="px-state" data-state="%s">%s</p>%s<div class="kv"><b>Project</b><span><code>%s</code> · revision %d</span><b>Elapsed</b><span>%s</span>'
                '<b>Repositories</b><span>%s</span></div><div class="actions">%s</div>%s</section>') % (
            A.chip(hd['state'].replace('_', ' '), tone), esc(hd['state']), esc(hd['text']),
            ('<ul class="plain" aria-label="Draft PRs">%s</ul>' % prs) if prs else '', esc(pid), v['revision'], esc(human(v['elapsed'])),
            esc(', '.join(v['repos']) or '—'),
            (btn('resume', 'Resume', [], ' data-confirm="Resume this project? Work can be dispatched again."') if v['paused'] else
             btn('pause', 'Pause the project', [], ' data-reason="1" data-confirm="Pause this project? Nothing new is dispatched; running leases finish or expire."', 'danger')),
            signin)
        # decisions first
        drows = []
        for d in v['decisions']:
            if d['source'] == 'pr':
                acts = (btn('answer', 'Allow', [d['id'], 'allow'], ' data-decision="%s" data-outcome="allow" data-seen="%s"' % (esc(d['id']), esc(d['seen'])), 'primary')
                        + btn('answer', 'Decline', [d['id'], 'decline'], ' data-decision="%s" data-outcome="decline" data-seen="%s"' % (esc(d['id']), esc(d['seen']))))
            elif d['source'] == 'goal':
                acts = btn('approve', 'Approve with your passkey', [d['goal']], ' data-goal="%s" data-binding="%s"' % (esc(d['goal']), esc(d['binding'])), 'primary')
            else:
                acts = btn('cancel', 'Cancel this task', [d['id'][5:]], ' data-work="%s" data-confirm="Cancel %s?"' % (esc(d['id'][5:]), esc(d['id'][5:])), 'danger')
            drows.append('<li id="d-%s"><b>%s</b> %s <div class="actions">%s</div></li>' % (
                esc(digest(d['id'])[:8]), esc(d['kind']), esc(d['question']), acts))
        dec = ('<section class="card wide attention" aria-labelledby="px-d"><h2 id="px-d">Waiting for you (%d)</h2><ul class="plain">%s</ul></section>' % (len(drows), ''.join(drows))) if drows else \
            '<section class="card wide" aria-labelledby="px-d"><h2 id="px-d">Waiting for you</h2><p class="sub">Nothing waits for you.</p></section>'
        goals = ''.join('<tr><th scope="row"><code>%s</code></th><td>%s</td><td>%s</td><td>%s</td></tr>' % (
            esc(g['id']), esc(g['text']), esc(', '.join(g['allowed_paths']) or 'any'), label(g['state'])) for g in v['goals'])
        b = v['budget']
        usd = lambda x: '—' if x is None else A.fmt_usd(x)
        budget = ('<section class="card" aria-labelledby="px-b"><h2 id="px-b">Budget</h2><div class="kv"><b>Ceiling</b><span>%s</span><b>Reserved</b><span>%s</span>'
                  '<b>Spent</b><span>%s</span><b>Available</b><span>%s</span><b>Cleanup reserve</b><span>%s</span><b>Plan minutes</b><span>%g</span></div>%s</section>') % (
            usd(b['ceiling']), usd(b['reserved']), usd(b['spent']), usd(b['available']), usd(b['cleanup_reserve']), b['subscription_minutes'],
            ('<form data-px-form="budget" data-request="%s"><label for="px-ceiling">New ceiling (US$)</label><input id="px-ceiling" name="ceiling_usd" type="number" min="0" step="0.01" required value="%s">'
             '<label for="px-cleanup">Cleanup reserve (US$)</label><input id="px-cleanup" name="cleanup_reserve_usd" type="number" min="0" step="0.01" value="%s">'
             '<button type="submit" class="primary">Change with your passkey</button></form>') % (req('budget'), esc(b['ceiling'] if b['ceiling'] is not None else ''), esc(b['cleanup_reserve'])) if can else '')
        trows = ''.join('<tr><th scope="row"><code>%s</code></th><td>%s</td><td>%s</td><td>%s</td><td>%s</td><td>%s</td><td>%s</td></tr>' % (
            esc(t['id']), esc(t['title']), A.chip(t['status']), esc(t['owner'] or t['role'] or '—'), esc(human(t['elapsed'])),
            esc('; '.join(t['blockers']) or '—'),
            btn('cancel', 'Cancel', [t['id']], ' data-work="%s" data-confirm="Cancel %s? A running lease is ended."' % (esc(t['id']), esc(t['id'])), 'danger') if t['status'] not in ('done', 'cancelled') else '')
            for t in v['tasks'])
        pr_html = ''.join(self.pr_section(p) for p in v['prs'])
        comp = ''.join(self.comparison_html(pid, c, v, btn) for c in v['comparisons'])
        risks = ''.join('<li>%s</li>' % esc(r) for r in v['risks'])
        # a wide table keeps a readable width and scrolls inside its own region on a narrow screen; the page never does
        table = lambda cap, head, body, w: ('<div role="region" aria-label="%s" tabindex="0" style="overflow-x:auto"><table style="min-width:%dpx"><caption class="sr">%s</caption>'
                                            '<thead><tr>%s</tr></thead><tbody>%s</tbody></table></div>' % (esc(cap), w, esc(cap), ''.join('<th scope="col">%s</th>' % esc(h) for h in head), body))
        return ('<div id="px" data-project="%s" data-revision="%d"><p id="px-msg" class="msg" role="status" aria-live="polite" tabindex="-1" hidden></p>%s%s'
                '<div class="grid"><section class="card" aria-labelledby="px-g"><h2 id="px-g">Goals</h2>%s</section>%s</div>'
                '<section class="card wide" aria-labelledby="px-t"><h2 id="px-t">Tasks</h2>%s</section>'
                '<section class="card wide" aria-labelledby="px-p"><h2 id="px-p">Draft PRs</h2>%s</section>%s'
                '<section class="card wide" aria-labelledby="px-r"><h2 id="px-r">Unresolved risks</h2>%s</section>'
                '<p class="sub"><a href="%s/builds">All builds</a></p></div>') % (
            esc(pid), v['revision'], head, dec,
            table('Goals', ['Goal', 'Text', 'Allowed paths', 'State'], goals, 440) if goals else '<p class="sub">No goals yet.</p>', budget,
            table('Tasks', ['Task', 'Title', 'Status', 'Owner', 'Elapsed', 'Blocked by', 'Action'], trows, 720) if trows else '<p class="sub">No tasks yet.</p>',
            pr_html or '<p class="sub">No draft PR is enrolled for feedback.</p>', comp,
            ('<ul>%s</ul>' % risks) if risks else '<p class="sub">None recorded.</p>', R)

    def pr_section(self, p):
        bl = ''.join('<li>%s</li>' % esc(x) for x in p['blockers'])
        rp = ''.join('<li><code>%s</code> for %s: %s</li>' % (esc(r['id']), esc(r['owner']), esc(r['status'])) for r in p['repairs'])
        return ('<article id="pr-%s" tabindex="-1"><h3>%s <span data-pr-report="%s">%s</span></h3><p class="sub">Head <code>%s</code> · %s mode</p>%s%s%s</article>') % (
            esc(digest(p['pr'])[:8]), esc(p['pr']), esc(p['pr']), esc(p['line']), esc((p['head'] or '?')[:12]), esc(p['mode']),
            ('<h4>Blockers</h4><ul class="gaps">%s</ul>' % bl) if bl else '', ('<h4>Repairs</h4><ul>%s</ul>' % rp) if rp else '',
            ('<h4>Notes</h4><ul>%s</ul>' % ''.join('<li>%s</li>' % esc(n) for n in p['notes'])) if p['notes'] else '')

    def comparison_html(self, pid, c, v, btn):
        R, gid = self.root(), c['group']
        runs = c['runs']
        repo = next((r['repo'] for r in runs.values() if REPO.match(str(r.get('repo') or ''))), None)
        rev = lambda sha: ('<a href="https://github.com/%s/commit/%s" data-revision="%s"><code>%s</code></a>' % (esc(repo), esc(sha), esc(sha), esc(sha[:7]))) if repo \
            else '<code data-revision="%s">%s</code>' % (esc(sha), esc(sha[:7]))
        trace = lambda t: '<a href="%s/builds/projects/%s/artifacts/%s" data-trace="%s">trace</a>' % (R, esc(pid), esc(t['sha256']), esc(t['sha256'])) if t else '<span class="sub">no trace</span>'
        head = ''.join('<th scope="col">%s<br><span class="sub">%s · lab %s</span></th>' % (ROLE_LABEL[k], rev(runs[k]['revision']), esc(str(runs[k]['lab_version'] or '?')[:12]))
                       for k in ROLES if k in runs)
        rows = []
        for row in c['cases']:
            anchor = 'case-%s-%s' % (gid, digest(row['case'])[:10])
            cells = ''.join('<td>%s</td>' % label(row['states'][k]) for k in ROLES if k in runs)
            rows.append('<tr id="%s" tabindex="-1"><th scope="row">%s</th>%s</tr>' % (anchor, esc(row['case']), cells))
            for f in row['fields']:
                fc = []
                for k in ROLES:
                    if k not in runs:
                        continue
                    val = esc(json.dumps(f['values'].get(k)))
                    if k in f['unexpected']:
                        replay = btn('replay', 'Replay', [runs[k]['id'], row['case']], ' data-run="%s" data-case="%s" data-confirm="Reserve one replay of %s on %s?"' % (
                            esc(runs[k]['id']), esc(row['case']), esc(row['case']), esc(runs[k]['revision'][:7])))
                        fc.append('<td class="unexpected"><b>%s</b> <span class="sub">expected %s</span><br><a href="#%s">case</a> · %s · %s %s</td>' % (
                            val, esc(json.dumps(f['expected'])), anchor, rev(runs[k]['revision']), trace(row['trace'].get(k)), replay))
                    else:
                        fc.append('<td>%s</td>' % val)
                rows.append('<tr><td class="sub">&nbsp;&nbsp;%s</td>%s</tr>' % (esc(f['field']), ''.join(fc)))
        risks = ''.join('<li>%s</li>' % esc(r) for r in c['risks'])
        return ('<section class="card wide" aria-labelledby="cmp-%s"><h2 id="cmp-%s">Runs compared: %s</h2>'
                '<div role="region" aria-label="Comparison %s" tabindex="0" style="overflow-x:auto"><table style="min-width:%dpx"><caption>Each case per run, then its observed values; unexpected ones are marked and link to the case, '
                'the revision, the trace and a replay.</caption><thead><tr><th scope="col">Case / value</th>%s</tr></thead><tbody>%s</tbody></table></div>%s</section>') % (
            esc(gid), esc(gid), esc(gid), esc(gid), 180 + 230 * len(runs), head, ''.join(rows), ('<h3>Risks in this comparison</h3><ul>%s</ul>' % risks) if risks else '')

    def artifact_page(self, pid, sha, sid):
        try:
            a = self.artifact(pid, sha, sid)
        except (ValueError, PermissionError) as e:
            return '<section class="card"><p class="empty">%s</p></section>' % esc(e)
        return ('<section class="card wide"><h2>%s <code>%s</code></h2><p class="sub">%d bytes · kept until %s · <a href="%s/builds/projects/%s">back to the project</a></p><pre>%s</pre></section>') % (
            esc(a['kind']), esc(sha[:12]), a['bytes'], esc(dt.datetime.fromtimestamp(a['expires'], dt.timezone.utc).strftime('%Y-%m-%d %H:%M UTC')), self.root(), esc(pid), esc(a['text']))

    def artifact(self, pid, sha, sid):
        """An artifact a run of this project lists, unexpired, whose bytes match; private ones need a passkey sign-in. Anything
        else is "Not found." (no hint whether it exists)."""
        if not PID.match(str(pid or '')) or not HEX64.match(str(sha or '')) or pid not in self.project_ids():
            raise ValueError('Not found.')
        runs, _ = self._runs(pid)
        hit = None
        for r in runs:
            for e in r['envelopes']:
                if isinstance(e, dict) and env_state(e, r, 0) != 'rejected':
                    for a in e['artifacts']:
                        if a.get('sha256') == sha:
                            hit = (a, e) if not hit or LE.expires_at(e) > LE.expires_at(hit[1]) else hit
        if not hit:
            raise ValueError('Not found.')
        a, e = hit
        if a.get('visibility') == 'private':
            o = self.owner_of(sid) if sid else {'method': None, 'cred_id': None}
            if o['method'] != 'passkey' or not self.passkeys.credential_active(o['cred_id']):
                raise ValueError('Not found.')
        until = LE.expires_at(e)
        if until <= self.now():
            raise ValueError('This artifact expired on %s and is no longer kept.' % dt.datetime.fromtimestamp(until, dt.timezone.utc).strftime('%Y-%m-%d'))
        root = os.path.realpath(str(self.xlab_dir() / 'artifacts'))
        path = os.path.realpath(os.path.join(root, sha))
        if os.path.dirname(path) != root or not os.path.isfile(path) or os.path.getsize(path) > MAX_ARTIFACT_BYTES:
            raise ValueError('Not found.')
        data = open(path, 'rb').read()
        if hashlib.sha256(data).hexdigest() != sha:
            raise ValueError('Not found.')
        return {'sha256': sha, 'kind': str(a.get('kind') or 'artifact')[:40], 'bytes': len(data), 'expires': until, 'text': data.decode('utf-8', 'replace')}

    # ------------------------------------------------------------------------------------------------------- the API
    def project_api(self, method, parts, body, sid):
        """GET/POST api/x/projects/…; None when not a project route."""
        if parts[:2] != ['x', 'projects']:
            return None
        if method == 'GET':
            if len(parts) == 2:
                return {'projects': self.project_ids()}
            pid = parts[2]
            if len(parts) == 3:
                v = self.project_view(pid)
                if not v:
                    raise ValueError('Not found.')
                return {'project': v}
            if len(parts) == 5 and parts[3] == 'artifacts':
                return {'artifact': self.artifact(pid, parts[4], sid)}
            if len(parts) == 5 and parts[3] == 'receipts':
                with self._receipts() as db:
                    r = db.execute('SELECT receipt FROM receipts WHERE request_id = ? AND project = ?', (parts[4], pid)).fetchone()
                if not r:
                    raise ValueError('Not found.')
                return {'receipt': json.loads(r['receipt'])}
            raise ValueError('Not found.')
        if len(parts) < 4:
            raise ValueError('Not found.')
        pid, verb = parts[2], '/'.join(parts[3:])
        o = self.need_passkey(sid)                         # an expired, signed-out or non-passkey session stops here
        if pid not in self.project_ids():
            raise ValueError('Not found.')
        if verb in ('budget/begin', 'approve/begin'):
            return self._begin(pid, verb.split('/')[0], body)
        rid = str(body.get('request_id') or '')
        if not REQ.match(rid):
            raise ValueError('Reload the page and try again (missing request id).')
        clean = {k: v for k, v in body.items() if k not in ('request_id', 'ceremony', 'credential_id', 'response', '_ua')}
        with self._receipts() as db:
            seen = db.execute('SELECT * FROM receipts WHERE request_id = ?', (rid,)).fetchone()
        if seen:
            if seen['project'] != pid or seen['action'] != verb or seen['body'] != digest(clean):
                raise ValueError('That request id was already used for another change. Reload the page.')
            return dict(json.loads(seen['receipt']), duplicate=True)
        handler = {'pause': self._pause, 'resume': self._resume, 'cancel': self._cancel, 'replay': self._replay, 'answer': self._answer,
                   'budget': self._budget, 'approve': self._approve}.get(verb)
        if not handler:
            raise ValueError('Not found.')
        if verb != 'answer' and not str(body.get('expected_revision', '')).isdigit():
            raise ValueError('Reload the page and try again (missing revision).')
        store = self.project_store()
        before = store.state(pid)['revision']
        out = handler(pid, store, body, o, rid)           # every write carries the page's revision to the store, which refuses a stale one
        if out.get('ok') is False:
            return out
        receipt = {'ok': True, 'request_id': rid, 'project': pid, 'action': verb, 'revision_before': before, 'revision_after': store.state(pid)['revision'],
                   'by': 'owner (passkey %s)' % str(o.get('cred_id') or '')[:8], 'at': self.now(), **out}
        with self._receipts() as db:
            db.execute('INSERT OR IGNORE INTO receipts VALUES (?,?,?,?,?,?)', (rid, pid, verb, digest(clean), json.dumps(receipt), self.now()))
        return receipt

    @staticmethod
    def _stale(current):
        return {'ok': False, 'conflict': True, 'current': current,
                'error': 'The project changed since this page loaded (it is now at revision %d). Refresh to see it before acting.' % current}

    def _cmd(self, store, pid, kind, payload, rid, n, expected=None, role='owner', actor='owner'):
        try:
            if expected is None:
                return store.run(pid, kind, payload, actor, role, command_id=('%s-%d' % (rid, n))[:64])
            return store.execute(pid, kind, payload, expected, actor, role, ('%s-%d' % (rid, n))[:64])
        except PS.Stale as e:
            raise _Refresh(e.current)

    def _guard(self, fn, *a):
        try:
            return fn(*a)
        except _Refresh as e:
            return self._stale(e.current)
        except PS.StoreError as e:
            return {'ok': False, 'error': str(e)}

    def _pause(self, pid, store, body, o, rid):
        return self._guard(lambda: {'message': 'Paused. Nothing new is dispatched.', 'events': [self._cmd(store, pid, 'project.pause',
                           {'reason': str(body.get('reason') or 'Paused from the dashboard.')[:500]}, rid, 1, int(body['expected_revision']))['event_id']]})

    def _resume(self, pid, store, body, o, rid):
        return self._guard(lambda: {'message': 'Resumed.', 'events': [self._cmd(store, pid, 'project.resume', {'reason': 'Resumed from the dashboard.'}, rid, 1,
                                                                                 int(body['expected_revision']))['event_id']]})

    def _cancel(self, pid, store, body, o, rid):
        def go():
            st = store.state(pid)
            wid = str(body.get('work_id') or '')
            w = st['work'].get(wid)
            if not w:
                raise PS.StoreError('No such task.')
            if w['status'] in ('done', 'cancelled'):
                return self._stale(st['revision'])
            ev, exp = [], int(body['expected_revision'])
            lease = PS.live_lease(st, wid, self.now())
            if lease:
                ev.append(self._cmd(store, pid, 'lease.cancel', {'lease_id': lease['lease_id'], 'reason': 'Cancelled by the owner on the dashboard.'}, rid, 1, exp)['event_id'])
                exp = None
            ev.append(self._cmd(store, pid, 'work.status', {'work_id': wid, 'status': 'cancelled', 'reason': 'Cancelled by the owner on the dashboard.'}, rid, 2, exp)['event_id'])
            return {'message': '%s is cancelled.' % wid, 'events': ev}
        return self._guard(go)

    def _replay(self, pid, store, body, o, rid):
        """One replay per run, case and revision: a review work item for the grader role, and one runner reservation."""
        runs, _ = self._runs(pid)
        run = next((r for r in runs if r.get('id') == body.get('run')), None)
        case = str(body.get('case') or '')
        if not run or not any(isinstance(e, dict) and e.get('case') == case for e in run['envelopes']):
            raise ValueError('No such run or case.')
        key = digest([pid, run['id'], case, run['revision']])[:16]
        wid, res = 'replay-' + key, 'rp-' + key
        with self._receipts() as db:
            had = db.execute('SELECT receipt FROM replays WHERE key = ?', (key,)).fetchone()
        st = store.state(pid)
        if had or wid in st['work']:
            prev = json.loads(had['receipt']) if had else {}
            return dict(prev, message='This replay is already reserved (%s); nothing new was reserved.' % wid, work_id=wid, already=True)
        if st['paused']:
            return {'ok': False, 'error': 'The project is paused: no replay is reserved until you resume it.'}
        if PS.unreconciled(st):
            return {'ok': False, 'error': 'A charge waits to be reconciled: no replay is reserved until then.'}
        goal = run.get('goal') if run.get('goal') in st['goals'] else next(iter(sorted(st['goals'])), None)

        def go():
            ev = []
            try:
                ev.append(self._cmd(store, pid, 'work.add', {'item': {'id': wid, 'goal_id': goal, 'kind': 'review', 'role': 'grader', 'write_paths': [],
                                    'title': ('Replay %s on %s (run %s)' % (case, run['revision'][:7], run['id']))[:200], 'retry_ceiling': 1,
                                    'output_contract': json.dumps({'replay': {'run': run['id'], 'case': case, 'revision': run['revision'], 'lab_version': run.get('lab_version')}})}},
                                    rid, 1, int(body['expected_revision']))['event_id'])
            except (_Refresh, PS.Conflict):
                if wid in store.state(pid)['work']:                 # a second click won the race: the same replay
                    return {'message': 'This replay is already reserved (%s); nothing new was reserved.' % wid, 'work_id': wid, 'already': True}
                raise
            minutes = run.get('minutes') if isinstance(run.get('minutes'), int) and 0 < run['minutes'] <= 240 else 10
            ev.append(self._cmd(store, pid, 'budget.reserve', {'reservation_id': res, 'work_id': wid, 'category': 'runner', 'units': minutes},
                                rid, 2, role='controller', actor='dashboard')['event_id'])
            st2 = store.state(pid)
            if wid in st2['holds']:
                msg = 'Replay %s is on hold: %s. Nothing is reserved until the budget allows it.' % (wid, st2['holds'][wid])
            else:
                msg = 'One replay of %s on %s is reserved (%s, up to %s). The lab controller runs it.' % (case, run['revision'][:7], wid, A.fmt_usd(st2['reservations'][res]['bound_usd']))
            return {'message': msg, 'events': ev, 'work_id': wid, 'reservation_id': res if res in st2['reservations'] else None}
        out = self._guard(go)
        if out.get('ok') is not False and not out.get('already'):
            with self._receipts() as db:
                db.execute('INSERT OR IGNORE INTO replays VALUES (?,?,?)', (key, rid, json.dumps(out)))
        return out

    def _answer(self, pid, store, body, o, rid):
        router = self._router(store)
        did = str(body.get('decision') or '')
        rows = router._rows('SELECT * FROM decisions WHERE id = ?', (did,)) if router else []
        if not rows or router.pr(rows[0]['pr'])['project'] != pid:
            raise ValueError('Not found.')
        d = rows[0]
        if d['status'] != 'pending' or digest([d['id'], d['status'], d['question']])[:16] != str(body.get('seen') or ''):
            return {'ok': False, 'conflict': True, 'error': 'This decision changed since the page loaded (it is %s now). Refresh to see it before answering.' % d['status']}
        if body.get('outcome') not in ('allow', 'decline'):
            raise ValueError('Answer allow or decline.')
        import pr_feedback as PF
        try:
            router.decide(did, body['outcome'], 'owner', 'owner')
        except PF.FeedbackError as e:
            return {'ok': False, 'conflict': True, 'error': '%s Refresh to see the current state.' % e}
        return {'message': 'Decision %s: %s.' % (did, 'allowed' if body['outcome'] == 'allow' else 'declined'), 'decision': did}

    # ---- fresh passkey for money and approvals
    def _change(self, pid, what, body):
        if what == 'budget':
            st = self.project_store().state(pid)
            try:
                ceiling = round(float(body.get('ceiling_usd')), 2)
                cleanup = round(float(body.get('cleanup_reserve_usd') or 0), 2)
            except (TypeError, ValueError):
                raise ValueError('The ceiling and cleanup reserve are amounts in US dollars.')
            return {'ceiling_usd': ceiling, 'cleanup_reserve_usd': cleanup, 'prices': st['budget'].get('prices') or {}, 'max_units': st['budget'].get('max_units') or {}}
        gid = str(body.get('goal') or '')
        return {'goal': gid, 'binding': str(body.get('binding') or '')}

    def _begin(self, pid, action, body):
        st = self.project_store().state(pid)
        if str(body.get('expected_revision')) != str(st['revision']):
            out = self._stale(st['revision'])
            raise ValueError(out['error'])
        change = self._change(pid, action, body)
        return self.passkeys.begin_assert('approve', {'project': pid, 'action': action, 'revision': st['revision'], 'change': digest(change)})

    def _proof(self, pid, action, body):
        proof = self.passkeys.finish_assert(body.get('ceremony'), 'approve', body.get('credential_id'), body.get('response'))
        want = {'project': pid, 'action': action, 'revision': int(body['expected_revision']), 'change': digest(self._change(pid, action, body))}
        if proof['binding'] != want:
            raise ValueError('That passkey confirmation was for a different project, revision or change. Nothing was changed.')
        return proof

    def _budget(self, pid, store, body, o, rid):
        self._proof(pid, 'budget', body)
        change = self._change(pid, 'budget', body)
        return self._guard(lambda: {'message': 'Budget set: ceiling %s, cleanup reserve %s.' % (A.fmt_usd(change['ceiling_usd']), A.fmt_usd(change['cleanup_reserve_usd'])),
                                    'events': [self._cmd(store, pid, 'budget.set', change, rid, 1, int(body['expected_revision']))['event_id']]})

    def _approve(self, pid, store, body, o, rid):
        self._proof(pid, 'approve', body)
        st = store.state(pid)
        gid, b = self._change(pid, 'approve', body)['goal'], str(body.get('binding') or '')
        if PS.binding(st, gid) != b:
            return self._stale(st['revision'])
        return self._guard(lambda: {'message': 'Goal %s approved as it stands now.' % gid, 'events': [self._cmd(
            store, pid, 'approval.record', {'approval_id': ('ap-%s-%s' % (gid, b[:8]))[:64], 'subject': 'goal:' + gid, 'digest': b}, rid, 1, int(body['expected_revision']))['event_id']]})


class _Refresh(Exception):
    def __init__(self, current):
        super().__init__('stale')
        self.current = current


JS = r'''
(function(){
// X-LAB packet 13: project actions. One request id per intent (rendered with the page), so a double click sends the same request.
const PK=window.__procuratorPK;if(!PK)return;
const {$,$$,say,post,must,pubGet,asResp,passkeyError}=PK;
const page=$('#px');if(!page)return;
const pid=page.dataset.project,rev=()=>page.dataset.revision,msg=$('#px-msg');
let busy=false;
function refreshOffer(text){say(msg,text,'warn');const b=document.createElement('button');b.type='button';b.textContent='Refresh';b.addEventListener('click',()=>location.reload());msg.appendChild(document.createTextNode(' '));msg.appendChild(b);msg.focus();}
async function act(verb,body,el){
 if(busy)return null;busy=true;$$('#px [data-px],#px [data-px-form] button').forEach(b=>b.disabled=true);say(msg,'Sending…','');
 try{const o=await post('/x/projects/'+pid+'/'+verb,{request_id:el.dataset.request,expected_revision:rev(),...body});
  if(o.kind==='ok'){say(msg,o.j.message||'Done.','ok');msg.focus();setTimeout(()=>location.reload(),1500);}
  else if(o.kind==='conflict'||/Refresh/.test(o.error||''))refreshOffer(o.error);
  else{say(msg,o.error,o.kind==='unreached'?'warn':'bad');msg.focus();}
  return o;}
 finally{busy=false;$$('#px [data-px],#px [data-px-form] button').forEach(b=>b.disabled=false);}
}
async function withPasskey(verb,body,el){
 try{const o=await must('/x/projects/'+pid+'/'+verb+'/begin',{expected_revision:rev(),...body});const c=await navigator.credentials.get(pubGet(o));
  return act(verb,{ceremony:o.ceremony,...asResp(c),...body},el);}
 catch(e){const t=passkeyError(e);if(/Refresh/.test(t))refreshOffer(t);else say(msg,t,'bad');return null;}
}
page.addEventListener('click',async e=>{const b=e.target.closest('button[data-px]');if(!b||b.disabled)return;
 if(b.dataset.confirm&&!confirm(b.dataset.confirm))return;const d=b.dataset,v=d.px;
 if(v==='approve')return withPasskey('approve',{goal:d.goal,binding:d.binding},b);
 const body=v==='answer'?{decision:d.decision,outcome:d.outcome,seen:d.seen}:v==='cancel'?{work_id:d.work}:v==='replay'?{run:d.run,case:d.case}:{};
 if(v==='pause')body.reason='Paused from the dashboard.';
 act(v,body,b);});
const bf=$('#px [data-px-form=budget]');if(bf)bf.addEventListener('submit',e=>{e.preventDefault();
 withPasskey('budget',{ceiling_usd:$('#px-ceiling').value,cleanup_reserve_usd:$('#px-cleanup').value||'0'},bf);});
})();
'''
