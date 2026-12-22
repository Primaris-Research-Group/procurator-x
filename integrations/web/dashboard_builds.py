"""Builds on the dashboard (0.44.0, Nov 21 2026): read every retained build and act on it as the owner. PROCURATOR-X.

0.46.1: an add-on (addons/x.json). Passkey sign-in, the attention list and the shared page helpers moved to core
(dashboard_passkeys.py); this file only adds the builds routes, pages and inbox items, through addons.py.

Mixed into dashboard.Dashboard. The build store (state/procurator-build) stays read-only here: every change is an owner action
filed in build_actions.py and carried out by the gateway plugin, the single writer, with the same rules as Telegram.

Who may do what:
  * Any signed-in session (Telegram link, Mini App, passkey) may READ builds.
  * Preparing, answering, steering or stopping a build needs a session signed in with an enrolled passkey.
  * Approving needs a FRESH passkey assertion whose server-side challenge names this build, its plan digest and the
    pinned starting commit. A changed plan, a moved commit or an old question is a conflict and shows the current state.
  * A recovery-code session can only add a passkey and revoke old ones.

PROCURATOR-X 0.2.0 (Dec 19 2026):
  * Master runs (worker 1.8.0, master.py) show their phase, cycles, goal checks, objectives, the plan window and why they
    sleep, from the "MASTER-STATE {json}" summary the box reports while the run goes. The orchestrator's own progress lines
    (master:need, master:data) stay out of the live log.
  * The terminal on the workbench (a test, off by default): x-terminal.sh on the control droplet writes
    procurator-build/terminal.json and a Caddy route whose forward_auth asks GET api/x/terminal-auth here. That answers 200
    only while the setting is on and the session signed in with an active passkey; anything else is "Not found." (404).
"""
import json
import re
import secrets

import dashboard_assets as A
from build_actions import BuildActions
from dashboard_projects import ProjectViews, JS as PROJECTS_JS
import webauthn as W

esc = A.esc
ID = re.compile(r'^[a-f0-9]{16}$')
SHA = re.compile(r'^[a-f0-9]{40}$')
FINAL = ('done', 'failed', 'cancelled', 'expired', 'rejected')
ACTIVE = ('queued', 'claimed', 'preparing', 'running', 'waiting_owner', 'testing', 'pushing', 'cancel_requested')
PAGE = 25
LABEL = {'cancel_requested': 'stopping', 'waiting_owner': 'needs your answer', 'pending': 'awaiting approval', 'done': 'build complete', 'failed': 'build failed'}
AGENTS = {'claude': 'Claude Code', 'codex': 'Codex'}
# Preview 1, since X 0.3.0 (docs/preview-1.md): on are Builds, Master Runs and the read-only project review page. What is off is said
# once on the Builds tab and on each project page, never shown as working and never filled with demo rows.
PREVIEW_OFF = ('the lab (X-LAB: disposable labs, graded cases, lab repairs)', 'parallel builders and the integration queue',
               'multi-repository publishing', 'experiments', 'team schedules', 'model-designed scenarios')


# PROCURATOR-X's own mark (PROCURATOR's octagons, with a terminal prompt where the keyhole and check are) and its wordmark, at the top
# of every X page. The mark is inline: the dashboard loads nothing from elsewhere. Its octagons take the page's text colour, so it
# reads on a light and on a dark page; the prompt keeps the brand's blue and amber, and the X of the wordmark is always red.
X_RED = '#E03131'
X_MARK = ('<svg class="x-mark" viewBox="223 223 577 577" width="40" height="40" aria-hidden="true" focusable="false" style="flex:none">'
          '<path fill="currentColor" d="M397 240H625L782 397V626L625 783H399V727L414 742H608L742 609V414L608 280H414L280 414V609L302 631V687L240 625V397Z"/>'
          '<path fill="currentColor" d="M589 328H434L330 432V715L370 755V450L452 368H571L652 449V574L571 655H451L399 603V660L434 695H589L691 593V430Z"/>'
          '<path fill="#3BB8EE" d="M448 441L518 511L448 581L430 563L482 511L430 459Z"/><path fill="#F1A429" d="M512 556H593V581H512Z"/></svg>')
X_WORDMARK = 'PROCURATOR-<span class="x-red" style="color:%s">X</span>' % X_RED


def x_head(title, section='Code builds'):
    """The top of an X page: the mark and the wordmark, then a small amber label over the page's name, as on the landing page.
    PROCURATOR 0.58.9 gives every page such a heading and leaves its own out where a page starts with class="pagehead"; the sizes
    are written here so that the heading is the same on 0.58.8, which has neither the class nor a heading."""
    return ('<div class="pagehead" id="x-brand" style="margin:4px 0 24px"><div style="display:flex;align-items:center;gap:12px;margin:0 0 20px">%s'
            '<b style="font-size:16px;letter-spacing:.1em">%s</b></div>'
            '<p class="kicker" style="font:500 12px/1 var(--mono);letter-spacing:.12em;text-transform:uppercase;color:var(--signal);margin:0 0 12px">%s</p>'
            '<h1 style="font-size:clamp(28px,4vw,34px);line-height:1.1;letter-spacing:-.03em;font-weight:600;margin:0">%s</h1></div>') % (
        X_MARK, X_WORDMARK, esc(section), esc(title))


def preview_note():
    return ('<section class="card" aria-label="Preview 1"><p class="sub" id="x-preview"><b>%s · Preview 1.</b> Builds and master runs '
            'work. Not available in this preview: %s. A master run whose plan asks for the lab hands off a draft that is NOT verified.</p></section>'
            % (X_WORDMARK, esc('; '.join(PREVIEW_OFF))))


def secs(v):
    """Epoch seconds from seconds or milliseconds (the plugin writes ms, older records seconds, some ISO text)."""
    if isinstance(v, str):
        try:
            import datetime as dt
            return dt.datetime.fromisoformat(v.replace('Z', '+00:00')).timestamp()
        except ValueError:
            return 0.0
    try:
        f = float(v or 0)
    except (TypeError, ValueError):
        return 0.0
    return f / 1000.0 if f > 1e11 else f


def D():
    import dashboard
    return dashboard


class BuildViews(ProjectViews):
    # ---------------------------------------------------------------- setup
    def builds_init(self):
        """0.46.1: called by dashboard.py for this add-on (addons.py, dashboard.init). Passkeys come from core."""
        self.actions = BuildActions(self.sessions, now=self.now)

    def build_attention_li(self):
        """Overview's inbox items for builds (addons.py, dashboard.attention)."""
        items = self.attention()
        return ''.join('<li><a href="%s/builds/%s"><b>%s</b>: %s</a> <span class="sub">%s</span></li>' % (D().ROOT, esc(b['id']), esc(why), esc(b['title']), esc(b['repo'])) for b, why in items[:6])

    def build_pages(self, rest, query, sid):
        """(body, tab) for a builds page, or None (addons.py, dashboard.pages)."""
        if rest == '/builds':
            pg = (query.get('page') or ['1'])[0]
            return x_head('Builds') + self.page_builds(int(pg) if pg.isdigit() else 1), 'builds'
        if re.fullmatch(r'/builds/[a-f0-9]{16}', rest):
            bid = rest.rsplit('/', 1)[1]
            b = self.build(bid) or {}
            return x_head(b.get('title') or 'Build', 'Master run' if b.get('kind') == 'master' else 'Build') + self.page_build(bid, sid), 'builds'
        m = re.fullmatch(r'/builds/projects/([a-z0-9][a-z0-9._-]{0,63})(?:/artifacts/([0-9a-f]{64}))?', rest)
        if m:                                           # X-LAB packet 13: the project review page (dashboard_projects.py)
            if m.group(2):
                return x_head('Kept file', 'Project') + self.artifact_page(m.group(1), m.group(2), sid), 'builds'
            v = self.project_view(m.group(1)) or {}
            return x_head(v.get('title') or m.group(1), 'Project') + self.project_page(m.group(1), sid), 'builds'
        return None

    # ---------------------------------------------------------------- reading
    def _jobs(self):
        j = self.read_json(self.state / 'procurator-build' / 'jobs.json', {}) or {}
        return [x for x in (j.get('jobs') if isinstance(j.get('jobs'), list) else []) if isinstance(x, dict)]

    def _builder_files(self):
        out = {}
        import glob
        import os
        for f in glob.glob(str(self.state / 'procurator-build' / 'builders' / '*.json')):
            b = self.read_json(f, None)
            if isinstance(b, dict):
                out[os.path.basename(f)[:-5]] = b
        return out

    def master_state(self, summary):
        """The box's MASTER-STATE line as a dict (only the fields this page shows, checked), else None."""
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
        gp = v.get('gp') if isinstance(v.get('gp'), list) and len(v['gp']) == 2 else [0, 0]
        return {'phase': str(v.get('ph') or '')[:12], 'cycle': int(num(v.get('c'))), 'kept': int(num(v.get('k'))), 'discarded': int(num(v.get('x'))),
                'clean_passes': int(num(v.get('cp'))), 'checks_passing': int(num(gp[0])), 'checks_total': int(num(gp[1])), 'sleep_until': num(v.get('sl')),
                'sleep_why': str(v.get('why') or '')[:80], 'agent_min': num(v.get('am')), 'budget_min': num(v.get('ab')), 'objectives': objs,
                'more': int(num(v.get('more'))), 'awaiting': str(v.get('q') or '')[:60]}

    def _view(self, job, builders=None):
        jid = str(job.get('id') or '')
        r = self.read_json(self.state / 'procurator-build' / 'reports' / (jid + '.json'), {}) if ID.match(jid) else {}
        r = r if isinstance(r, dict) else {}
        plan = job.get('plan') if isinstance(job.get('plan'), dict) else {}
        tests = r.get('tests') if isinstance(r.get('tests'), dict) else {}
        status = str(job.get('status') or r.get('status') or '')
        expires = secs(job.get('expiresAt'))
        if status == 'pending' and expires and expires <= self.now():
            status = 'expired'
        question = str(r.get('question') or '')[:1500] if status == 'waiting_owner' and r.get('status') == 'waiting_owner' else ''
        import hashlib
        pr_url = r.get('pr_url') if isinstance(r.get('pr_url'), str) and re.match(r'^https://github\.com/[A-Za-z0-9-]+/[A-Za-z0-9._-]+/pull/\d+$', r['pr_url']) else None
        bc = plan.get('base_commit') if SHA.match(str(plan.get('base_commit') or '')) else None
        sc = r.get('base_commit') if SHA.match(str(r.get('base_commit') or '')) else None
        v = {'id': jid, 'status': status, 'status_label': LABEL.get(status, status.replace('_', ' ')), 'title': str(plan.get('title') or '')[:100], 'repo': str(plan.get('repo') or '')[:140],
             'base': str(plan.get('base') or '')[:100], 'base_commit': bc, 'started_commit': sc,
             'agent': str(plan.get('agent') or '')[:10], 'builder': str(r.get('builder') or job.get('builder') or plan.get('builder') or '')[:20],
             'mission': str(job.get('mission') or '')[:24], 'step': str(job.get('step') or '')[:48],
             'created': secs(job.get('createdAt') or job.get('created_at') or job.get('created')),
             'updated': max(secs(r.get('updated_at')), secs(job.get('finishedAt')), secs(job.get('approvedAt')), secs(job.get('createdAt') or job.get('created_at'))),
             'expires': expires, 'hash': str(job.get('hash') or '')[:16] if status == 'pending' else '',
             'duration_s': r.get('duration_s') if isinstance(r.get('duration_s'), int) else None, 'cost_usd': r.get('cost_usd') if isinstance(r.get('cost_usd'), (int, float)) else None,
             'pr_url': pr_url, 'pr_state': r.get('pr_state') if r.get('pr_state') in ('OPEN', 'MERGED', 'CLOSED') else ('OPEN' if pr_url else None),
             'tests': self.build_tests(tests, r.get('pr_head')) if tests else None,
             'summary': '' if str(r.get('summary') or '').startswith('MASTER-STATE ') else str(r.get('summary') or '')[:3000], 'message': str(r.get('message') or '')[:600], 'files': r.get('file_count'),
             'log_tail': str((tests or {}).get('output_tail') or '')[-2000:],
             'model': str(plan.get('model') or r.get('model') or '')[:64], 'question': question,
             'question_id': hashlib.sha256(question.encode()).hexdigest()[:12] if question else '',
             'late_result': str(job.get('lateResult') or '')[:12], 'notes': int(job.get('notes') or 0), 'approved_via': str(job.get('approvedVia') or '')[:12],
             'progress': [e for e in (self.build_progress(jid) if status in ACTIVE or status in FINAL else []) if not str(e.get('name') or '').startswith(('master:need', 'master:data'))],
             'verification': self.build_verification(r.get('verification')), 'kind': 'master' if plan.get('kind') == 'master' else 'build',
             'master': self.master_state(r.get('summary')),
             'plan': {k: plan.get(k) for k in ('goal', 'acceptance', 'paths', 'max_minutes', 'review', 'review_model', 'builder')} if status == 'pending' else None}
        if status == 'pending':
            bl = builders if builders is not None else self._builder_files()
            el = [(n, b) for n, b in bl.items() if (plan.get('builder') in (None, '', 'any') or n == plan.get('builder')) and plan.get('repo') in (b.get('repos') or [])]
            v['eligible'] = [{'name': n, 'label': str(b.get('label') or n)[:30], 'online': self.now() * 1000 - float(b.get('seen_at') or 0) < D().ONLINE_MS,
                              'contract': b.get('contract') if isinstance(b.get('contract'), int) else 1} for n, b in el]
        return v

    def builds(self, limit=None, offset=0):
        """Every retained build (the plugin keeps 200), newest first; limit/offset page the list."""
        jobs = list(reversed(self._jobs()))
        jobs = jobs[offset:offset + limit] if limit else jobs[offset:]
        bl = self._builder_files()
        return [self._view(j, bl) for j in jobs]

    def builds_count(self):
        return len(self._jobs())

    def build(self, bid):
        if not ID.match(str(bid or '')):
            return None
        job = next((j for j in self._jobs() if j.get('id') == bid), None)
        return self._view(job) if job else None

    def attention(self):
        """Overview: builds that wait on the owner (a question, or a review to approve)."""
        out = []
        for b in self.builds(limit=40):
            if b['status'] == 'waiting_owner' and b['question']:
                out.append((b, 'Needs your answer'))
            elif b['status'] == 'pending':
                out.append((b, 'Waiting for your approval'))
        return out

    # ---------------------------------------------------------------- API
    def terminal_on(self):
        """X 0.2.0: the workbench terminal setting (written by x-terminal.sh on this droplet): on, and not past its end."""
        t = self.read_json(self.state / 'procurator-build' / 'terminal.json', {}) or {}
        if not isinstance(t, dict) or t.get('on') is not True:
            return False
        until = secs(t.get('until'))
        return not until or until > self.now()

    def build_api(self, method, parts, body, sid):
        """None when the path is not a build route (0.46.1: passkey routes moved to dashboard_passkeys.py)."""
        if parts[:2] == ['x', 'projects']:               # X-LAB packet 13
            return self.project_api(method, parts, body, sid)
        if method == 'GET' and parts == ['x', 'terminal-auth']:
            # Caddy's forward_auth for the workbench terminal. 2xx lets the request through; anything else is returned as is.
            if not self.terminal_on():
                raise ValueError('Not found.')
            try:
                self.need_passkey(sid)
            except Exception:                            # no session, a Telegram session, a revoked passkey: all the same answer
                raise ValueError('Not found.')
            return {'terminal': 'allowed'}
        if method == 'GET':
            if parts == ['builds']:
                if not str(body.get('page') or '').isdigit():
                    return {'builds': self.builds(60), 'total': self.builds_count()}      # the pre-0.44 response: newest 60
                page = max(1, int(body['page']))
                return {'builds': self.builds(PAGE, (page - 1) * PAGE), 'total': self.builds_count(), 'page': page, 'per_page': PAGE}
            if len(parts) == 2 and parts[0] == 'builds':
                b = self.build(parts[1])
                if not b:
                    raise ValueError('Not found.')
                return {'build': b}
            if len(parts) == 3 and parts[0] == 'builds' and parts[2] == 'log':
                b = self.build(parts[1])
                if not b:
                    raise ValueError('Not found.')
                return {'id': b['id'], 'status': b['status'], 'progress': b['progress'], 'log_tail': b['log_tail']}
            if len(parts) == 3 and parts[:2] == ['builds', 'actions']:
                return {'receipt': self.actions.receipt(parts[2])}
            return None
        # POST
        if parts == ['builds', 'prepare']:
            o = self.need_passkey(sid)
            r = self._act('prepare', {'packet': str(body.get('packet') or '')[:24]}, o, body)
            if r.get('ok') is not False and r.get('id'):
                r['go'] = D().PUBLIC + D().ROOT + '/builds/' + r['id']
            return r
        if len(parts) >= 3 and parts[0] == 'builds' and ID.match(parts[1]):
            bid, verb = parts[1], '/'.join(parts[2:])
            o = self.need_passkey(sid)
            if verb == 'approve/begin':
                b = self.build(bid)
                if not b or b['status'] != 'pending':
                    raise ValueError('This build is no longer waiting for approval.')
                if not b['base_commit']:
                    raise ValueError('No builder reported the starting commit, so this build cannot be approved here. Update the builder to worker 1.7.0, or approve in Telegram.')
                if str(body.get('hash') or '') != b['hash'] or str(body.get('base_commit') or '') != b['base_commit']:
                    raise ValueError('The build changed since this page loaded. Reload and review it again.')
                return self.passkeys.begin_assert('approve', {'build': bid, 'hash': b['hash'], 'base_commit': b['base_commit']})
            if verb == 'approve':
                proof = self.passkeys.finish_assert(body.get('ceremony'), 'approve', body.get('credential_id'), body.get('response'))
                want = {'build': bid, 'hash': str(body.get('hash') or ''), 'base_commit': str(body.get('base_commit') or '')}
                if proof['binding'] != want:
                    raise ValueError('That passkey confirmation was for a different build or plan. Nothing was queued.')
                return self._act('approve', {'id': bid, 'hash': want['hash'], 'base_commit': want['base_commit']},
                                 {**o, 'cred_id': proof['cred_id'], 'assertion': proof['binding']}, body)
            if verb == 'answers':
                return self._act('answers', {'id': bid, 'question_id': str(body.get('question_id') or '')[:12], 'text': str(body.get('text') or '')[:2000]}, o, body)
            if verb == 'notes':
                return self._act('notes', {'id': bid, 'text': str(body.get('text') or '')[:2000]}, o, body)
            if verb == 'confirm':                        # v0.4.0 MA-07: a change a conversation proposed
                return self._act('confirm', {'id': bid, 'op': str(body.get('op') or '')[:12], 'code': str(body.get('code') or '')[:12]}, o, body)
            if verb == 'cancel':
                return self._act('cancel', {'id': bid, **({'expected_status': str(body['expected_status'])[:20]} if body.get('expected_status') else {})}, o, body)
            raise ValueError('Not found.')
        return None

    def _act(self, kind, payload, owner, body):
        rid = str(body.get('request_id') or '')
        if not re.fullmatch(r'[A-Za-z0-9_-]{8,64}', rid):
            raise ValueError('Reload the page and try again (missing request id).')
        self.actions.submit(kind, payload, {k: v for k, v in owner.items() if v is not None}, rid)
        rec = self.actions.receipt(rid, 8.0)
        if rec.get('error'):
            out = {'ok': False, 'error': rec['error'], 'conflict': bool(rec.get('conflict'))}
            if rec.get('current'):
                out['current'] = rec['current']
            return out
        return {**rec, 'message': rec.get('message') or ('On its way.' if rec.get('pending') else 'Done.')}

    # ---------------------------------------------------------------- pages
    def stage_chips(self, b):
        build = A.chip(b['status_label'], {'done': 'ok', 'failed': 'bad', 'cancelled': 'warn', 'expired': 'warn', 'waiting_owner': 'warn', 'pending': 'warn'}.get(b['status'], ''))
        pr = ''
        if b['pr_url']:
            pr = A.chip({'MERGED': 'PR merged', 'CLOSED': 'PR closed'}.get(b['pr_state'], 'Draft PR open'), {'MERGED': 'ok', 'CLOSED': 'warn'}.get(b['pr_state'], ''))
        tests = self.tests_cell(b['tests']) if b['tests'] else A.chip('tests not run', 'warn') if b['status'] in FINAL else ''
        return ' '.join(x for x in (build, pr, tests) if x)

    def terminal_html(self):
        if not self.terminal_on():
            return ''
        return ('<section class="card"><div class="row"><h2 class="inline">Workbench terminal</h2><a class="button" href="/assistant/x-terminal/" target="_blank" rel="noopener">Open terminal</a></div>'
                '<p class="sub">A test: Claude Code and a shell on the workbench box, in a session that stays open when you close the tab. It needs your passkey sign-in. '
                'What you run there skips build review; only the box\'s GitHub token and branch protection limit it. Turn it off on the droplet: <code>sudo bash x-terminal.sh off</code>.</p></section>')

    def page_builds(self, page=1):
        total = self.builds_count()
        new = '<a class="button" href="%s/compose?coding=1">New build</a>' % D().ROOT
        talk = self.x_conversation()          # v0.4.0 MA-05
        if talk:
            new = '<a class="button" href="%s">Talk to PROCURATOR-X</a> ' % esc(talk) + new
        if not total:
            return preview_note() + self.terminal_html() + self.projects_section() + ('<section class="card"><div class="row"><h2 class="inline">Builds</h2>%s</div><p class="empty">No builds yet. <b>New build</b> opens Compose: describe the change, '
                    'save the coding packet, then <b>Review build</b> on the packet. You approve it here with your passkey.</p></section>') % new
        pages = max(1, (total + PAGE - 1) // PAGE)
        page = min(max(1, page), pages)
        rows = []
        for b in self.builds(PAGE, (page - 1) * PAGE):
            meta = ' · '.join(x for x in (esc(b['repo']), esc(AGENTS.get(b['agent'], b['agent'] or '?')), 'on ' + esc(b['builder'] or 'any'),
                                          esc(D().when(b['updated'] or b['created'])) if (b['updated'] or b['created']) else '',
                                          ('%d min' % round(b['duration_s'] / 60)) if b['duration_s'] is not None else '', A.fmt_usd(b['cost_usd']) if b['cost_usd'] is not None else '') if x)
            agent = self.x_conversation(b['id']) if b.get('kind') == 'master' else ''
            rows.append('<li><div class="chips">%s</div><a class="title" href="%s/builds/%s">%s</a><div class="sub">%s%s · <span class="id">%s</span>%s%s</div></li>' % (
                self.stage_chips(b), D().ROOT, esc(b['id']), esc(b['title'] or 'Untitled build'), meta,
                (' · packet %s' % esc(b['mission'])) if b['mission'] else '', esc(b['id'][:8]), (' · <a href="%s">PR</a>' % esc(b['pr_url'])) if b['pr_url'] else '',
                (' · <a href="%s">Open agent</a>' % esc(agent)) if agent else ''))
        nav = ''
        if pages > 1:
            nav = '<p class="sub">%s Page %d of %d %s</p>' % (
                ('<a href="%s/builds?page=%d">&larr; Newer</a> ·' % (D().ROOT, page - 1)) if page > 1 else '', page, pages,
                ('· <a href="%s/builds?page=%d">Older &rarr;</a>' % (D().ROOT, page + 1)) if page < pages else '')
        return preview_note() + self.terminal_html() + self.projects_section() + '<section class="card"><div class="row"><h2 class="inline">Builds (%d)</h2>%s</div><ul class="builds">%s</ul>%s</section>' % (total, new, ''.join(rows), nav)

    def build_review_html(self, b, can_act):
        p = b['plan'] or {}
        el = b.get('eligible') or []
        builders = ', '.join('%s (%s%s)' % (esc(x['label']), 'online' if x['online'] else 'offline', '' if x['contract'] >= 2 else '; worker older than 1.7.0, cannot pin the commit') for x in el) or 'none allows this repo'
        acc = ''.join('<li>%s</li>' % esc(x) for x in (p.get('acceptance') or [])) or '<li class="sub">No acceptance checks.</li>'
        approve = ''
        if not b['base_commit']:
            approve = '<div class="msg warn">No builder reported the starting commit, so this build cannot be approved here. Update the builder to worker 1.7.0, or approve in Telegram.</div>'
        elif not can_act:
            approve = '<div class="msg warn">Approving needs a passkey. <a href="%s/signin">Sign in with a passkey</a>.</div>' % D().ROOT
        else:
            approve = ('<div class="actions"><button class="primary" id="b-approve" data-act="1" data-build="%s" data-hash="%s" data-commit="%s">Approve and queue</button>'
                       '<button class="danger" data-act="1" data-build-act="cancel" data-confirm="Discard this build? Nothing has run yet." data-build="%s">Discard</button></div><p class="sub">Your passkey confirms this exact plan and starting commit.</p>') % (
                esc(b['id']), esc(b['hash']), esc(b['base_commit']), esc(b['id']))
        return ('<section class="card wide" aria-labelledby="rv-h"><h2 id="rv-h">Review before it runs</h2><div class="kv">'
                '<b>Repository</b><span>%s</span><b>Starts from</b><span>%s at %s</span><b>Agent</b><span>%s%s</span><b>Review</b><span>%s</span>'
                '<b>Builder</b><span>%s</span><b>May change</b><span>%s</span><b>Time limit</b><span>%s min</span><b>Tests</b><span>%s</span>'
                '<b>Packet</b><span>%s</span><b>Plan digest</b><span><code class="wrap">%s</code></span><b>Expires</b><span>%s</span></div>'
                '<h3>Goal</h3><p>%s</p><h3>Done when</h3><ul>%s</ul>%s</section>') % (
            esc(b['repo']), esc(b['base']), ('<details class="inline"><summary><code>%s</code></summary><code class="wrap">%s</code></details>' % (esc(b['base_commit'][:12]), esc(b['base_commit']))) if b['base_commit'] else 'the newest commit when it starts (not pinned)', esc(AGENTS.get(b['agent'], b['agent'])), (' (' + esc(b['model']) + ')') if b['model'] else '',
            esc(p.get('review') or 'auto'), builders, esc(', '.join(p.get('paths') or []) or 'any file'), esc(p.get('max_minutes') or 30),
            esc('the test command saved on %s for this repo (shown in the result)' % (' or '.join(x['label'] for x in el) or 'the builder')),
            (esc(b['mission']) + (' step ' + esc(b['step']) if b['step'] else '')) if b['mission'] else '—', esc(b['hash']), esc(D().when(b['expires'])) if b['expires'] else '—',
            esc(p.get('goal') or ''), acc, approve)

    def master_html(self, b):
        m = b.get('master')
        if b.get('kind') != 'master':
            return ''
        if not m:
            return '<section class="card wide"><h2>Master run</h2><p class="sub">Waiting for the workbench to report the run\'s state.</p></section>'
        phase = {'setup': 'setting up', 'cycles': 'building', 'rigor': 'rigor pass', 'finish': 'finishing', 'done': 'done'}.get(m['phase'], m['phase'] or '?')
        sleep = ''
        if m['sleep_until'] and m['sleep_until'] > self.now():
            sleep = '<div class="msg">Sleeping until %s: %s.</div>' % (esc(D().when(m['sleep_until'])), esc(m['sleep_why'] or ''))
        chip = {'done': 'ok', 'open': '', 'parked': 'warn'}
        rows = ''.join('<tr><td><code>%s</code></td><td>%s</td><td>%s</td><td>%s</td></tr>' % (
            esc(o['id']), A.chip(o['status'], chip.get(o['status'], '')), esc(o['title']), o['attempts'] or '') for o in m['objectives'])
        if m['more']:
            rows += '<tr><td colspan="4" class="sub">%d more (see ledger.json on the branch)</td></tr>' % m['more']
        return ('<section class="card wide" aria-labelledby="m-h"><h2 id="m-h">Master run</h2>%s<div class="kv"><b>Phase</b><span>%s</span><b>Cycles</b><span>%d (%d kept, %d discarded)</span>'
                '<b>Goal checks</b><span>%d of %d pass</span><b>Clean rigor passes</b><span>%d in a row</span><b>Plan window</b><span>%s of %s min of agent time</span></div>'
                '<table class="mini"><thead><tr><th>Objective</th><th>Status</th><th>Title</th><th>Attempts</th></tr></thead><tbody>%s</tbody></table>'
                '<p class="sub">Steer: a note goes to the next cycle. Pause, resume, answers and limits: /masterpause, /masterresume, /masteranswer, /masterextend in Telegram. '
                'Ledger and journal: <code>.procurator/master/</code> on branch <code>procurator/%s</code>.</p></section>') % (
            sleep, esc(phase), m['cycle'], m['kept'], m['discarded'], m['checks_passing'], m['checks_total'], m['clean_passes'],
            esc('%g' % m['agent_min']), esc('%g' % m['budget_min']), rows or '<tr><td colspan="4" class="sub">No objectives yet.</td></tr>', esc(b['id']))

    def page_build(self, bid, sid=None):
        b = self.build(bid)
        if not b:
            return '<section class="card"><p class="empty">No build with that id.</p></section>'
        can_act = False
        if sid:
            o = self.owner_of(sid)
            can_act = o['method'] == 'passkey' and self.passkeys.credential_active(o['cred_id'])
        first = ''
        signin = '' if can_act else '<p class="sub">Answering, steering and stopping need a <a href="%s/signin">passkey sign-in</a>.</p>' % D().ROOT
        if b['status'] == 'pending':
            first = self.build_review_html(b, can_act)
        elif b['question']:
            first = ('<section class="card wide attention" aria-labelledby="q-h"><h2 id="q-h">Needs your answer</h2><p id="b-question-text">%s</p>%s</section>') % (esc(b['question']), (
                '<form id="b-answer" data-build="%s" data-question="%s"><label for="b-answer-text">Your answer</label><textarea id="b-answer-text" name="text" rows="3" required minlength="2" maxlength="2000"></textarea>'
                '<button class="primary" type="submit" data-act="1">Send answer</button></form>' % (esc(b['id']), esc(b['question_id']))) if can_act else signin)
        steer = ''
        if b['status'] in ACTIVE and b['status'] not in ('queued',) and b['status'] != 'cancel_requested':
            steer = ('<form id="b-note" data-build="%s"><label for="b-note-text">Note for the agent</label><textarea id="b-note-text" name="text" rows="2" maxlength="2000"></textarea>'
                     '<button type="submit" data-act="1">Send note</button></form>') % esc(b['id']) if can_act else signin
        stop = ''
        if b['status'] in ACTIVE and b['status'] != 'cancel_requested' and can_act:
            stop = ('<button class="danger" data-act="1" data-build-act="cancel" data-build="%s" data-status="%s" data-confirm="Stop this build? The builder stops within about 30 seconds. '
                    'Anything it already pushed, such as an open draft pull request, stays until you close it.">Stop this build</button>') % (esc(b['id']), esc(b['status']))
        agent = self.x_conversation(b['id']) if b.get('kind') == 'master' else ''
        if agent:                             # v0.4.0 MA-05: the run's own conversation (it explains; it steers nothing)
            stop = '<a class="button" href="%s">Open agent</a>' % esc(agent) + stop
        late = ''
        if b['late_result'] == 'done' and b['pr_url']:
            late = '<div class="msg warn">Stopped, but the builder had already opened the pull request before the stop reached it. It is not verified by this run.</div>'
        live = self.verification_html(b) + self.tests_section(b['tests'])
        if b['progress']:
            icon = {'tool': '&#9656;', 'say': '', 'question': '&#10067;', 'note': 'You: ', 'result': '&#10004; ', 'info': '&#8505; '}
            rows_ = ''.join('<div class="pl"><span class="sub">%s</span> %s%s%s</div>' % (esc(D().when(e['at'])) if e['at'] else '', icon.get(e['t'], ''),
                            ('<b>%s</b> ' % esc(e['name'])) if e['t'] == 'tool' and e['name'] else '', esc(e['text'])) for e in b['progress'])
            live += '<h2 style="margin-top:12px">Live log</h2><div class="plog" aria-live="polite">%s</div>' % rows_
        commit = ('<code>%s</code>' % esc(b['started_commit'][:12])) if b['started_commit'] else ('<code>%s</code> (pinned)' % esc(b['base_commit'][:12])) if b['base_commit'] else 'Starting commit unrecorded'
        meta = ('<div class="kv"><b>Title</b><span>%s</span><b>Repo</b><span>%s (%s)</span><b>Started from</b><span>%s</span><b>Agent</b><span>%s%s on %s</span><b>Packet</b><span>%s</span>'
                '<b>Created</b><span>%s</span><b>Updated</b><span>%s</span><b>Duration</b><span>%s</span><b>Cost</b><span>%s</span><b>PR</b><span>%s</span><b>Files</b><span>%s</span>'
                '<b>Notes sent</b><span>%d</span><b>Approved</b><span>%s</span><b>Message</b><span>%s</span></div>') % (
            esc(b['title']), esc(b['repo']), esc(b['base'] or '?'), commit, esc(AGENTS.get(b['agent'], b['agent'] or '?')), (' (' + esc(b['model']) + ')') if b['model'] else '', esc(b['builder'] or 'any'),
            ('<a href="%s/packets/%s">%s</a>%s' % (D().ROOT, esc(b['mission']), esc(b['mission']), (' step ' + esc(b['step'])) if b['step'] else '')) if b['mission'] else '—',
            esc(D().when(b['created'])) if b['created'] else '—', esc(D().when(b['updated'])) if b['updated'] else '—',
            ('%d min' % round(b['duration_s'] / 60)) if b['duration_s'] is not None else '—', A.fmt_usd(b['cost_usd']) if b['cost_usd'] is not None else '—',
            ('<a href="%s">%s</a>' % (esc(b['pr_url']), esc(b['pr_url']))) if b['pr_url'] else '—', esc(b['files'] if b['files'] is not None else '—'), b['notes'],
            esc({'dashboard': 'on the dashboard (passkey)', 'telegram': 'in Telegram'}.get(b['approved_via'], '—')), esc(b['message'] or '—'))
        return ('<div id="build" data-build="%s" data-status="%s" data-updated="%s"><p id="b-conn" class="msg" role="status" aria-live="polite" hidden></p>'
                '<p id="b-msg" class="msg" role="status" aria-live="polite" tabindex="-1" hidden></p>%s'
                '%s<section class="card wide"><div class="row"><h2 class="inline">%s %s</h2>%s</div>%s<div class="actions">%s</div>%s%s</section>'
                '%s<section class="card wide"><h2>Details</h2>%s<h2 style="margin-top:12px">Agent summary</h2><pre>%s</pre><h2>Test output (tail)</h2><pre>%s</pre></section></div>') % (
            esc(b['id']), esc(b['status']), esc(int(b['updated'])), first + self.proposals_html(b, can_act), self.master_html(b), 'Master run' if b.get('kind') == 'master' else 'Build', esc(b['id'][:8]),
            self.stage_chips(b), late, stop, steer, self.merge_line(b), live, meta,
            esc(b['summary'] or '(none)'), esc(b['log_tail'] or '(none)'))

    # ---------------------------------------------------------------- v0.4.0 MA-05: conversations
    def x_conversation(self, job=None):
        """The page of the PROCURATOR-X conversation (job None) or of a Master Run's, or '' when there is none to open: Core
        has no conversations or they are off, or the run has no conversation (only an approved Master Run gets one)."""
        c = getattr(self.broker, 'conversations', None)
        try:
            if c is None or not c.on():
                return ''
            if job is None:
                return '%s/conversations/x' % D().ROOT
            return ('%s/conversations/run/%s' % (D().ROOT, job)) if ID.match(str(job)) and c.find_thread(c.box_owner, 'run', job) else ''
        except Exception:
            return ''

    def proposals_html(self, b, can_act):
        """v0.4.0 MA-07: changes a conversation proposed for this run and not yet applied (the plugin's proposals.json,
        read only). Confirming needs the passkey session, like every other change on this page."""
        j = self.read_json(self.state / 'procurator-build' / 'proposals.json', {}) or {}
        now_ms = self.now() * 1000
        rows = [p for p in (j.get('items') if isinstance(j.get('items'), list) else []) if isinstance(p, dict) and p.get('job') == b['id']
                and p.get('state') == 'proposed' and float(p.get('expires') or 0) > now_ms]
        if not rows:
            return ''
        what = {'note': 'Send the agent this note', 'answer': 'Answer its question', 'pause': 'Pause when the current cycle ends',
                'resume': 'Resume', 'cancel': 'Stop the run'}
        items = ''.join('<li><b>%s</b>%s <span class="sub">(%s, proposed in the %s conversation)</span> %s</li>' % (
            esc(what.get(p.get('kind'), str(p.get('kind')))), (': "%s"' % esc(p.get('text'))) if p.get('text') else '', esc(p.get('op')), esc(p.get('from') or ''),
            ('<button class="small" data-act="1" data-build-act="confirm" data-build="%s" data-op="%s" data-code="%s" data-confirm="Apply this change to the run?">Confirm</button>'
             % (esc(b['id']), esc(p.get('op')), esc(p.get('code')))) if can_act else '') for p in rows[-5:])
        return ('<section class="card wide" aria-labelledby="px-h"><h2 id="px-h">Proposed in a conversation</h2><ul>%s</ul>'
                '<p class="sub">Nothing changes until you confirm, here with your passkey or with the /xconfirm line in Telegram.%s</p></section>') % (
                    items, '' if can_act else ' Confirming here needs a <a href="%s/signin">passkey sign-in</a>.' % D().ROOT)

    def x_conversation_header(self, t, sid=None):
        """Above a conversation on Core's dashboard (addons.py, dashboard.conversation). A run: what its own agent sees now, from
        x.run_context through the conversation's own binding (the same evidence, the same rules). PROCURATOR-X: the runs."""
        if t.get('role') == 'x':
            jobs = [j for j in self._jobs() if str(j.get('status') or '') in ACTIVE]
            waiting = sum(1 for j in jobs if j.get('status') == 'waiting_owner')
            return '<dl><dt>Runs</dt><dd><span>%s</span> · <a href="%s/builds">Builds</a></dd></dl>' % (esc('%d active, %d waiting for you' % (len(jobs), waiting)), D().ROOT)
        if t.get('role') != 'run':
            return None
        c = self.broker.conversations
        try:
            key = c.bind_session(c.box_owner, t['id'])['session_key']
            r = c.context(key, 'x.run_context')
        except Exception as e:
            return '<p class="sub">%s</p>' % esc('The run\'s current state could not be read (%s).' % type(e).__name__)
        e = r.get('result') if r.get('available') else None
        if not isinstance(e, dict) or not e.get('known'):
            return '<p class="sub">%s</p>' % esc('No current evidence for this run: %s.' % ((e or {}).get('why') or r.get('why') or 'not available'))
        cond = str(e.get('condition') or 'unknown')
        state = {'queued': 'queued', 'running': 'running', 'waiting': 'waiting for your answer', 'sleeping': 'sleeping', 'paused': 'paused by you',
                 'finishing': 'finishing', 'not approved': 'not approved'}.get(cond, str(e.get('status') or cond) if cond == 'terminal' else 'unknown')
        rows = [('Run', '<a href="%s/builds/%s">%s</a>' % (D().ROOT, esc(e['job']), esc(e.get('title') or e['job']))),
                ('Repository', esc(e.get('repo') or '—')),
                ('State', esc(state)),
                ('Builder', esc('working' if cond == 'running' else 'not working now'))]
        seen = e.get('observed_at')
        rows.append(('Last report', (esc(D().when(seen)) + (' <span class="chip warn">%s</span>' % esc('delayed') if e.get('fresh') is False else ''))
                     if seen else esc('none yet')))
        chk = ((e.get('progress') or {}).get('checks') or {})
        if isinstance(chk.get('total'), int) and chk['total']:
            rows.append(('Checks', esc('%d of %d pass, as the builder reported' % (chk.get('passing') or 0, chk['total']))))
        if e.get('question'):
            rows.append(('Open question', esc(e['question'])))
        pr = (e.get('final') or {}).get('pr_url')
        if pr:
            rows.append(('Pull request', '<a href="%s">%s</a>' % (esc(pr), esc(pr))))
        notes = ''.join('<li>%s</li>' % esc(n) for n in e.get('notes') or [])
        return '<dl>%s</dl>%s' % (''.join('<dt>%s</dt><dd>%s</dd>' % (esc(k), v) for k, v in rows), ('<ul class="sub">%s</ul>' % notes) if notes else '')

    @staticmethod
    def blocking(b):
        """X-LAB packet 01: why a run is not verified, the same rules as the messenger (builds.mjs verificationLines): the
        builder's own passed flag, the tests at the PR head, every gap it reported, and a review that asked for changes."""
        v = b.get('verification')
        if not v:
            return None
        tstate = (b['tests'] or {}).get('state', 'not_run')
        out = (['The pull request moved past the tested commit.'] if tstate == 'stale' else []) + list(v.get('gaps') or [])
        if (v.get('review') or {}).get('verdict') == 'request_changes' and not any('review' in g.lower() for g in out):
            out.append('The review asked for changes.')
        if not v['passed'] or tstate != 'passed':
            out = out or ['Nothing was tested.' if tstate == 'not_run' else 'The tests did not pass.' if tstate in ('failed', 'unavailable') else 'Not every check passed.']
        return out

    def merge_line(self, b):
        if not b['pr_url'] or b['pr_state'] in ('MERGED', 'CLOSED'):
            return ''
        st = (b['tests'] or {}).get('state', 'not_run')
        v = b.get('verification')
        if st == 'passed' and v and v['passed'] and not self.blocking(b):
            return '<p class="sub">Ready for your review on GitHub. Nothing is merged until you merge it.</p>'
        why = {'failed': 'tests failed', 'not_run': 'tests did not run', 'unavailable': 'the test command could not start', 'stale': 'the PR moved past the tested commit'}.get(st, 'not verified')
        return '<div class="msg warn">Merge blocked by this run: %s. The draft PR is there for you to read.</div>' % esc(why)

    def verification_html(self, b):
        v = b.get('verification')
        if not v:
            return ''
        gaps = self.blocking(b)
        verified = not gaps
        gaps_html = ('<ul class="gaps">%s</ul>' % ''.join('<li>%s</li>' % esc(g) for g in gaps)) if gaps and not verified else ''
        mark = {'passed': 'ok', 'failed': 'bad', 'timed_out': 'warn', 'missing': 'warn'}
        checks = ''.join('<tr><td>%d</td><td>%s</td><td>%s</td><td class="small">%s</td></tr>' % (c['n'], esc(c['text']), A.chip(c['status'], mark.get(c['status'], '')), esc(c['output'][-300:])) for c in v['checks'])
        rv = v['review']
        review = ('<p><b>%s</b> by %s%s. %s</p>%s' % (esc(rv['verdict'].replace('_', ' ')), esc(AGENTS.get(rv['agent'], 'reviewer')), (' (' + esc(rv['model']) + ')') if rv['model'] else '', esc(rv['summary']),
                  ('<ul>%s</ul>' % ''.join('<li><b>%s</b> %s%s</li>' % (esc(i['severity']), ('<code>%s</code> — ' % esc(i['file'])) if i['file'] else '', esc(i['text'])) for i in rv['issues'])) if rv['issues'] else '')) if rv else '<p class="sub">Unavailable: no independent review ran for this build.</p>'
        return ('<section class="card wide"><h2>Verification %s</h2>%s%s<h3>Acceptance checks</h3>%s<h3>Independent review</h3>%s<p class="sub">Screenshots in the PR: %d%s</p></section>') % (
            A.chip('verified' if verified else 'not verified', 'ok' if verified else 'warn'), gaps_html,
            ('<p class="sub">%d fix round(s) were sent back to the agent.</p>' % v['rounds']) if v['rounds'] else '',
            ('<table><tr><th>#</th><th>Item</th><th>Check</th><th>Output</th></tr>%s</table>' % checks) if checks else '<p class="sub">Not run: the packet had no acceptance items.</p>',
            review, v['screenshots'], (' · ' + esc(v['screenshot_note'])) if v['screenshot_note'] else '')



JS = r'''
(function(){
// 0.46.1: the build page (PROCURATOR-X). The passkey helpers come from core (dashboard_passkeys.JS).
const PK=window.__procuratorPK;if(!PK)return;
const {base,$,$$,say,post,must,newId,hhmm,pubGet,asResp,passkeyError}=PK;
const page=$('#build');if(!page)return;
const id=page.dataset.build,msg=$('#b-msg'),conn=$('#b-conn');
const st={busy:false,signedOut:false,offline:false,intents:{},snap:{status:page.dataset.status,updated:page.dataset.updated,question_id:($('#b-answer')||{dataset:{}}).dataset.question||''}};
const drafts=()=>$$('#build textarea');
const typing=()=>drafts().some(t=>t.value.trim());
const key=t=>'procurator-draft:'+id+':'+t.id;
// drafts survive a reload, a sign-in or a lost connection (sessionStorage: this tab only, cleared when sent)
drafts().forEach(t=>{try{const v=sessionStorage.getItem(key(t));if(v&&!t.value)t.value=v;}catch{}t.addEventListener('input',()=>{try{t.value?sessionStorage.setItem(key(t),t.value):sessionStorage.removeItem(key(t));}catch{}});});
const forget=t=>{try{sessionStorage.removeItem(key(t));}catch{}};
function lock(on){$$('#build [data-act]').forEach(c=>{c.disabled=on||st.signedOut||st.offline;});}
function banner(text,kind,link){if(!conn)return;conn.hidden=!text;conn.className='msg '+(kind||'');conn.textContent=text||'';
 if(link){const a=document.createElement('a');a.href=link;a.textContent=' Sign in again';conn.appendChild(a);}}
function signedOut(){st.signedOut=true;lock(false);banner('You are signed out. Your text is kept on this page.','bad',base+'/signin?next='+encodeURIComponent('/builds/'+id));}
function forbidden(text){st.signedOut=true;lock(false);banner(text||'This sign-in can read this build but not act on it.','warn',base+'/signin?next='+encodeURIComponent('/builds/'+id));}
// One intent = one request id until it gets a definite answer; a resend after "no answer" reuses it, so it cannot happen twice.
async function act(verb,body){
 if(st.busy||st.signedOut)return null;
 const k=verb+':'+JSON.stringify(body);st.intents[k]=st.intents[k]||newId();
 st.busy=true;lock(true);say(msg,'Sending…','');
 try{const o=await post('/builds/'+id+'/'+verb,{request_id:st.intents[k],...body});
  if(o.kind==='ok'||o.kind==='refused'||o.kind==='conflict')delete st.intents[k];
  if(o.kind==='signed_out')signedOut();else if(o.kind==='forbidden')forbidden(o.error);
  say(msg,o.kind==='ok'?(o.j.message||'Done.'):o.error,o.kind==='ok'?'ok':o.kind==='unreached'?'warn':'bad');
  return o;}
 finally{st.busy=false;lock(false);}
}
// The current build, in place: status, question, and whether the page is out of date.
function applySnapshot(b){
 const qs=$('#b-question-text'),form=$('#b-answer');
 if(form&&b.question&&b.question_id!==form.dataset.question){form.dataset.question=b.question_id;if(qs)qs.textContent=b.question;
  say(msg,'The builder asked a newer question. Your text is kept: read the question, change your answer if needed, and send it.','warn');}
 const changed=b.status!==st.snap.status||String(Math.floor(b.updated))!==String(st.snap.updated);
 st.snap={status:b.status,updated:Math.floor(b.updated)};
 if(changed&&b.status!==page.dataset.status){if(typing())banner('This build is now '+b.status_label+'. Your text is kept; reload to see the full update.','warn');else location.reload();}
}
async function snapshot(){
 let r;try{r=await fetch(base+'/api/builds/'+id,{credentials:'same-origin',headers:{Accept:'application/json'}});}
 catch{st.offline=true;lock(false);banner('Connection lost at '+hhmm()+'. Showing the last state; retrying.','warn');return;}
 if(st.offline){st.offline=false;lock(false);banner('');}
 if(r.status===401){signedOut();return;}
 if(r.status===403){forbidden();return;}
 if(!r.ok){banner('Could not refresh at '+hhmm()+' (server answered '+r.status+'). Showing the last state.','warn');return;}
 let j;try{j=await r.json();}catch{banner('Could not read the update at '+hhmm()+'. Showing the last state.','warn');return;}
 if(st.signedOut){st.signedOut=false;lock(false);banner('');}
 if(j.build)applySnapshot(j.build);
}
let polling=false;
setInterval(async()=>{if(polling||st.busy||document.hidden)return;polling=true;try{await snapshot();}finally{polling=false;}},5000);
window.addEventListener('online',()=>snapshot());window.addEventListener('offline',()=>{st.offline=true;lock(false);banner('Connection lost at '+hhmm()+'. Showing the last state; retrying.','warn');});
// answer, note, stop
const fa=$('#b-answer');if(fa)fa.addEventListener('submit',async e=>{e.preventDefault();const t=$('#b-answer-text');if(t.value.trim().length<2)return;
 const o=await act('answers',{question_id:fa.dataset.question,text:t.value});if(!o)return;
 if(o.kind==='ok'){forget(t);t.value='';setTimeout(()=>{if(!typing())location.reload();},1500);}
 else if(o.kind==='conflict')await snapshot();});
const fn=$('#b-note');if(fn)fn.addEventListener('submit',async e=>{e.preventDefault();const t=$('#b-note-text');if(t.value.trim().length<2)return;
 const o=await act('notes',{text:t.value});if(o&&o.kind==='ok'){forget(t);t.value='';}});
document.addEventListener('click',async e=>{const b=e.target.closest('button[data-build-act]');if(!b||b.disabled)return;
 if(!confirm(b.dataset.confirm||'Stop this build?'))return;
 const o=await act(b.dataset.buildAct,b.dataset.op?{op:b.dataset.op,code:b.dataset.code}:b.dataset.status?{expected_status:b.dataset.status}:{});
 if(o&&(o.kind==='ok'||o.kind==='conflict'))setTimeout(()=>{if(!typing())location.reload();else snapshot();},1200);});
// approve: the passkey confirms this exact plan and commit; a definite failure gives the button back for a fresh attempt
const ap=$('#b-approve');if(ap)ap.addEventListener('click',async()=>{if(ap.disabled||st.busy)return;ap.disabled=true;
 const hash=ap.dataset.hash,base_commit=ap.dataset.commit;
 try{const o=await must('/builds/'+id+'/approve/begin',{hash,base_commit});const c=await navigator.credentials.get(pubGet(o));
  const r=await act('approve',{ceremony:o.ceremony,...asResp(c),hash,base_commit});
  if(r&&(r.kind==='ok'||r.kind==='conflict')){setTimeout(()=>location.reload(),1500);return;}}
 catch(e){say(msg,passkeyError(e),'bad');}
 ap.disabled=false;});
})();
'''

JS = JS + PROJECTS_JS     # X-LAB packet 13: the project page's actions
