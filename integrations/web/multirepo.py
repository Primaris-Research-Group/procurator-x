"""Multi-repository changes and linked draft PRs (X-LAB packet 11). Standard library only.

A change that spans repositories is described by a plan: per repository, its remote, base branch and pinned base commit, the
paths a change may touch, the contracts it provides (an artifact path) and the contracts it consumes (with the consumer's
check). From the candidate commits, `build_manifest` makes the integration manifest:
  - each repository's commit, the files it changed and its artifacts with their digests;
  - each repository's own suite result;
  - each consumer check, bound to the exact producer artifact digest and consumer commit;
  - the merge order (producers first) and a verdict.
An incompatible consumer blocks verification even when every repository's own suite passes.

`check_current` makes evidence stale when a head moves:
  - a candidate branch moved: that repository's evidence, and every check that depends on it;
  - a base moved past its pin: the plan must be re-pinned and approved again.

`Publisher` publishes linked draft PRs through a Git host, one repository at a time in merge order. Each publication is a
distinct operation with its own key in an operation log, so a failed one can be retried without repeating the ones that
succeeded. The PR bodies carry the merge order, each other PR and a rollback plan. Nothing is ever merged: there is no merge
operation here. Publishing uses exactly one credential. A repository it cannot reach blocks the tasks that need it, and the
publisher never asks for a broader credential. A single-repository plan publishes one draft PR, as before.

Checks are declarative (a consumer's expected fields against the provider's contract file, both read from git); nothing
from a repository is executed.
"""
import hashlib
import json
import os
import re
import sqlite3
import subprocess
import time
from contextlib import contextmanager

FORMAT = 'procurator-x/integration-manifest@1'
SHA = re.compile(r'^[0-9a-f]{40}$')
NAME = re.compile(r'^[a-z0-9][a-z0-9-]{0,40}$')
REMOTE = re.compile(r'^[A-Za-z0-9][A-Za-z0-9._-]*/[A-Za-z0-9._-]+$')


class MultiRepoError(ValueError):
    pass


class NoAccess(RuntimeError):
    """The Git host refuses this credential for this repository."""


class HostError(RuntimeError):
    """The Git host failed this operation; it can be retried."""


def canon(v):
    return json.dumps(v, sort_keys=True, separators=(',', ':'), ensure_ascii=True)


def digest(v):
    return hashlib.sha256(canon(v).encode()).hexdigest()


# ------------------------------------------------------------------------------------------------------------- the plan
def check_plan(plan):
    """The plan's shape: repositories with remote, base, 40-hex pin and paths; contracts each provided once and consumed with
    a known check; no repository consuming what it provides; no cycle."""
    repos = plan.get('repos') if isinstance(plan, dict) else None
    if not isinstance(repos, dict) or not repos:
        raise MultiRepoError('A plan names at least one repository.')
    provided = {}
    for name, r in repos.items():
        if not NAME.match(name) or not isinstance(r, dict):
            raise MultiRepoError('Repository names are lower-case words.')
        if not REMOTE.match(str(r.get('remote'))) or not isinstance(r.get('base'), str) or not SHA.match(str(r.get('pin'))):
            raise MultiRepoError('%s needs remote (owner/name), base and a 40-hex pin.' % name)
        if not isinstance(r.get('paths'), list) or not r['paths'] or not all(isinstance(p, str) and p and '..' not in p for p in r['paths']):
            raise MultiRepoError('%s needs path scopes.' % name)
        for c, art in (r.get('provides') or {}).items():
            if c in provided:
                raise MultiRepoError('Contract %s is provided twice.' % c)
            provided[c] = (name, art)
    for name, r in repos.items():
        for c, chk in (r.get('consumes') or {}).items():
            if c not in provided:
                raise MultiRepoError('%s consumes %s, which no repository provides.' % (name, c))
            if provided[c][0] == name:
                raise MultiRepoError('%s consumes its own contract %s.' % (name, c))
            if not isinstance(chk, dict) or chk.get('check') not in CHECKS or not isinstance(chk.get('expects'), str):
                raise MultiRepoError('%s: a consumed contract names a check (%s) and its expectations file.' % (name, ', '.join(CHECKS)))
    merge_order(plan)                                         # raises on a cycle
    return provided


def merge_order(plan):
    """Producers before consumers (a topological order, ties by name)."""
    repos = plan['repos']
    prov = {c: n for n, r in repos.items() for c in (r.get('provides') or {})}
    deps = {n: sorted({prov[c] for c in (r.get('consumes') or {}) if c in prov}) for n, r in repos.items()}
    out, done = [], set()
    while len(out) < len(repos):
        ready = sorted(n for n in repos if n not in done and all(d in done for d in deps[n]))
        if not ready:
            raise MultiRepoError('The repositories\' contracts form a cycle.')
        out.append(ready[0])
        done.add(ready[0])
    return out


# ------------------------------------------------------------------------------------------------------------- checks
def _read(git, sha, path):
    try:
        return git.run('show', '%s:%s' % (sha, path))
    except Exception:
        return None


def fields_subset(provider_text, consumer_text):
    """The consumer's expected operations and fields all exist in the provider's contract. Both files are JSON:
    provider {"operations": {name: {"fields": [...]}}}, consumer {"uses": {name: [fields]}}."""
    try:
        p, c = json.loads(provider_text), json.loads(consumer_text)
    except (TypeError, ValueError):
        return {'passed': False, 'reasons': ['the contract or the expectations file is not JSON']}
    ops = (p or {}).get('operations') or {}
    missing = []
    for op, fields in sorted(((c or {}).get('uses') or {}).items()):
        if op not in ops:
            missing.append('%s is gone' % op)
            continue
        have = set(ops[op].get('fields') or [])
        missing += ['%s.%s is gone' % (op, f) for f in fields if f not in have]
    return {'passed': not missing, 'reasons': missing}


CHECKS = {'fields-subset': fields_subset}


# ------------------------------------------------------------------------------------------------------------- the manifest
def build_manifest(plan, candidates, gits, suites):
    """The integration manifest for these candidate commits. `gits` {repo: coordinator.Git}; `suites(repo, sha)` returns that
    repository's own suite result {'passed', 'reasons'}."""
    provided = check_plan(plan)
    reasons, repos = [], {}
    for name, r in sorted(plan['repos'].items()):
        sha = candidates.get(name)
        g = gits[name]
        entry = {'remote': r['remote'], 'base': r['base'], 'pin': r['pin'], 'candidate': sha, 'paths': list(r['paths']), 'changed': [],
                 'artifacts': {}, 'suite': None}
        if not SHA.match(str(sha)):
            reasons.append(['BLOCKED', '%s has no candidate commit' % name])
            repos[name] = entry
            continue
        if not _is_ancestor(g, r['pin'], sha):
            reasons.append(['BLOCKED', '%s: the candidate is not built on the pinned base %s' % (name, r['pin'][:12])])
        entry['changed'] = g.changed(r['pin'], sha)
        outside = [f for f in entry['changed'] if not any(f == p.rstrip('/') or f.startswith(p if p.endswith('/') else p + '/') for p in r['paths'])]
        if outside:
            reasons.append(['NEEDS_CHANGES', '%s changes files outside its path scope: %s' % (name, ', '.join(outside[:5]))])
        for c, art in sorted((r.get('provides') or {}).items()):
            text = _read(g, sha, art)
            entry['artifacts'][c] = {'path': art, 'digest': hashlib.sha256((text or '').encode()).hexdigest() if text is not None else None}
            if text is None:
                reasons.append(['BLOCKED', '%s does not have its contract artifact %s' % (name, art)])
        s = suites(name, sha)
        entry['suite'] = {'passed': bool(s.get('passed')), 'reasons': list(s.get('reasons') or [])}
        if not entry['suite']['passed']:
            reasons.append(['NEEDS_CHANGES', '%s: its own suite fails' % name])
        repos[name] = entry
    contracts = []
    for name, r in sorted(plan['repos'].items()):
        for c, chk in sorted((r.get('consumes') or {}).items()):
            prov, art = provided[c]
            ps, cs = repos[prov]['candidate'], repos[name]['candidate']
            rec = {'contract': c, 'provider': prov, 'consumer': name, 'check': chk['check'],
                   'provider_artifact': (repos[prov]['artifacts'].get(c) or {}).get('digest'), 'provider_sha': ps, 'consumer_sha': cs}
            if not (SHA.match(str(ps)) and SHA.match(str(cs))):
                rec['result'] = {'passed': False, 'reasons': ['a side has no candidate'], 'checked': False}
                reasons.append(['BLOCKED', '%s against %s\'s %s was not checked: a side has no candidate' % (name, prov, c)])
                contracts.append(rec)
                continue
            rec['result'] = CHECKS[chk['check']](_read(gits[prov], ps, art), _read(gits[name], cs, chk['expects']))
            if not rec['result']['passed']:
                reasons.append(['NEEDS_CHANGES', '%s is incompatible with %s\'s %s: %s' % (name, prov, c, '; '.join(rec['result']['reasons'])[:300])])
            contracts.append(rec)
    order = ['NEEDS_CHANGES', 'BLOCKED', 'STALE']
    codes = {r[0] for r in reasons}
    body = {'format': FORMAT, 'goal': plan.get('goal'), 'repos': repos, 'contracts': contracts, 'merge_order': merge_order(plan),
            'verdict': next((v for v in order if v in codes), 'VERIFIED'), 'reasons': reasons}
    return dict(body, digest=digest(body))


def _is_ancestor(g, a, b):
    r = subprocess.run(['git', 'merge-base', '--is-ancestor', a, b], cwd=g.repo, env=g.env, capture_output=True)
    return r.returncode == 0


def check_current(manifest, heads, base_heads):
    """Is the manifest still about the heads that exist? `heads` {repo: current candidate branch head}, `base_heads`
    {repo: current base branch head}. Returns {'current', 'stale': [...]}: a moved candidate makes its own evidence and every
    contract check that used it stale; a base that moved past its pin needs a new pin and a new approval."""
    stale = []
    for name, r in sorted(manifest['repos'].items()):
        if heads.get(name) != r['candidate']:
            stale.append({'repo': name, 'why': 'the candidate moved from %s to %s' % (str(r['candidate'])[:12], str(heads.get(name))[:12])})
            for c in manifest['contracts']:
                if name in (c['provider'], c['consumer']):
                    stale.append({'contract': c['contract'], 'consumer': c['consumer'], 'why': 'its check used %s at %s' % (name, str(r['candidate'])[:12])})
        if base_heads.get(name) != r['pin']:
            stale.append({'repo': name, 'why': 'base %s moved past the pin %s: re-pin, re-verify and approve again' % (r['base'], r['pin'][:12])})
    return {'current': not stale, 'stale': stale}


# ------------------------------------------------------------------------------------------------------------- publishing
def pr_body(manifest, repo, links=None):
    order = manifest['merge_order']
    links = links or {}
    lines = ['Part %d of %d of a linked change. Integration manifest %s.' % (order.index(repo) + 1, len(order), manifest['digest'][:16]), '']
    if len(order) > 1:
        lines.append('Merge order (a person merges; nothing is merged automatically):')
        for i, n in enumerate(order, 1):
            r = manifest['repos'][n]
            lines.append('%d. %s %s at %s%s' % (i, r['remote'], links.get(n, '(PR pending)'), str(r['candidate'])[:12], '  <- this PR' if n == repo else ''))
        lines += ['', 'Rollback, in reverse order:']
        for n in reversed(order):
            lines.append('- %s: revert the merge of %s (or close it, if not merged), then re-run the consumers\' checks.' % (manifest['repos'][n]['remote'], links.get(n, 'its PR')))
        lines.append('')
    lines.append('Verification: %s. Contract checks: %s.' % (manifest['verdict'], ', '.join('%s->%s %s' % (c['provider'], c['consumer'], 'ok' if c['result']['passed'] else 'FAILED')
                                                                                          for c in manifest['contracts']) or 'none (single repository)'))
    return '\n'.join(lines)


class Publisher:
    """Publishes a verified manifest as linked draft PRs, one distinct operation per step, with an operation log so a retry
    repeats nothing that succeeded. It holds one credential for its whole life and never asks for another."""

    SCHEMA = 'CREATE TABLE IF NOT EXISTS ops (key TEXT PRIMARY KEY, manifest TEXT, repo TEXT, step TEXT, status TEXT, result TEXT, error TEXT, tries INTEGER, at REAL)'

    def __init__(self, host, token, ops_path, now=time.time):
        self.host, self.__token, self.path, self.now = host, token, ops_path, now
        db = sqlite3.connect(ops_path)
        try:
            db.execute(self.SCHEMA)
            db.commit()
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

    def ops(self, manifest_digest):
        with self._db() as db:
            return [dict(r, result=json.loads(r['result'] or 'null')) for r in db.execute('SELECT * FROM ops WHERE manifest=? ORDER BY at, key', (manifest_digest,))]

    def _op(self, manifest, repo, step, fn):
        key = digest([manifest['digest'], repo, step])[:24]
        with self._db() as db:
            r = db.execute('SELECT * FROM ops WHERE key=?', (key,)).fetchone()
            if r is not None and r['status'] == 'done':
                return json.loads(r['result'])
            tries = (r['tries'] if r else 0) + 1
            db.execute('INSERT OR REPLACE INTO ops (key, manifest, repo, step, status, result, error, tries, at) VALUES (?,?,?,?,?,?,?,?,?)',
                       (key, manifest['digest'], repo, step, 'running', None, None, tries, r['at'] if r else self.now()))
        try:
            res = fn()
        except NoAccess as e:
            self._end(key, 'blocked', error='no access: %s' % e)
            raise
        except HostError as e:
            self._end(key, 'failed', error=str(e))
            raise
        self._end(key, 'done', result=res)
        return res

    def _end(self, key, status, result=None, error=None):
        with self._db() as db:
            db.execute('UPDATE ops SET status=?, result=?, error=? WHERE key=?', (status, json.dumps(result) if result is not None else None, error, key))

    def publish(self, manifest, heads=None, base_heads=None):
        """Publish what can be published and say what remains. Refuses a manifest that is not verified or not current."""
        if manifest.get('verdict') != 'VERIFIED':
            raise MultiRepoError('Only a verified manifest is published; this one is %s.' % manifest.get('verdict'))
        if heads is not None:
            cur = check_current(manifest, heads, base_heads or {n: r['pin'] for n, r in manifest['repos'].items()})
            if not cur['current']:
                raise MultiRepoError('The manifest is stale: %s' % '; '.join(s['why'] for s in cur['stale'][:4]))
        links, blocked, failed = {}, {}, {}
        for repo in manifest['merge_order']:
            r = manifest['repos'][repo]
            branch = 'procurator/linked/%s' % manifest['digest'][:12]

            def open_pr(r=r, repo=repo, branch=branch):
                self.host.push(self.__token, r['remote'], branch, r['candidate'])
                have = self.host.find_pr(self.__token, r['remote'], branch)
                if have:                                     # created by an earlier try that did not record it
                    return {'number': have['number'], 'url': have['url'], 'adopted': True}
                pr = self.host.create_pr(self.__token, r['remote'], head=branch, base=r['base'], title='Linked change %s: %s (%d of %d)' % (
                    manifest['digest'][:8], repo, manifest['merge_order'].index(repo) + 1, len(manifest['merge_order'])),
                    body=pr_body(manifest, repo), draft=True)
                return {'number': pr['number'], 'url': pr['url']}
            try:
                links[repo] = self._op(manifest, repo, 'draft-pr', open_pr)['url']
            except NoAccess as e:
                blocked[repo] = str(e)
            except HostError as e:
                failed[repo] = str(e)
        if len(manifest['merge_order']) > 1 and len(links) == len(manifest['merge_order']):
            for repo in manifest['merge_order']:            # every PR exists: each body gets the others' links
                r = manifest['repos'][repo]
                pr = next(o for o in self.ops(manifest['digest']) if o['repo'] == repo and o['step'] == 'draft-pr')['result']
                try:
                    self._op(manifest, repo, 'link', lambda r=r, pr=pr, repo=repo: self.host.update_pr(
                        self.__token, r['remote'], pr['number'], body=pr_body(manifest, repo, links)) or {'linked': True})
                except HostError as e:
                    failed[repo + ' (links)'] = str(e)
        return delivery(manifest, self.ops(manifest['digest']), blocked, failed)


def delivery(manifest, ops, blocked=None, failed=None):
    """What was delivered, what remains and how to reverse it. Nothing here was merged."""
    blocked, failed = blocked or {}, failed or {}
    done = {(o['repo'], o['step']): o for o in ops if o['status'] == 'done'}
    multi = len(manifest['merge_order']) > 1
    published = [{'repo': n, 'pr': done[(n, 'draft-pr')]['result']['url']} for n in manifest['merge_order'] if (n, 'draft-pr') in done]
    remaining = []
    for n in manifest['merge_order']:
        if (n, 'draft-pr') not in done:
            why = 'no access to %s with this credential: give it access, or leave this repository out of the plan' % manifest['repos'][n]['remote'] \
                if n in blocked else 'the Git host failed: %s; publish again to retry this step only' % failed.get(n, 'not attempted')
            remaining.append({'repo': n, 'step': 'draft-pr', 'why': why})
        elif multi and (n, 'link') not in done:
            remaining.append({'repo': n, 'step': 'link', 'why': 'link the PRs once all exist; publish again to retry'})
    reversal = ['Nothing was merged.'] + ['Close %s and delete its branch procurator/linked/%s.' % (p['pr'], manifest['digest'][:12])
                                          for p in reversed(published)]
    return {'manifest': manifest['digest'], 'complete': not remaining, 'published': published, 'remaining': remaining,
            'merge_order': [manifest['repos'][n]['remote'] for n in manifest['merge_order']],
            'reversal': reversal if remaining else ['Nothing was merged. To withdraw: ' + ' '.join(reversal[1:])]}


def access(plan, host, token):
    """Which repositories this one credential can reach. A repository it cannot reach blocks the tasks that need it."""
    out = {}
    for name, r in sorted(plan['repos'].items()):
        out[name] = bool(host.can_access(token, r['remote']))
    return out


def block_tasks(plan, reach, store=None, project=None):
    """The tasks of unreachable repositories (plan repos[...]['tasks']) are blocked: parked in the project store when one is
    given, with the reason. Tasks of reachable repositories go on."""
    out = []
    for name, ok in sorted(reach.items()):
        if ok:
            continue
        for wid in plan['repos'][name].get('tasks') or []:
            out.append(wid)
            if store is not None:
                store.run(project, 'work.status', {'work_id': wid, 'status': 'parked', 'reason': 'No access to %s with the configured credential.' % plan['repos'][name]['remote']},
                          'controller', 'controller')
    return out
