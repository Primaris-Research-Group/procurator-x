"""X 0.3.8: GitHub access on the Builds page. The owner connects each GitHub account and organization once, with a read-only token made
from a link that fills in GitHub's own form (repo_reader.py says why one token per account, and why read-only).

Mixed into dashboard.Dashboard through dashboard_builds.BuildViews. Connecting and removing need a passkey sign-in; a token is never
shown again, never logged, and never leaves this server except to api.github.com."""
import time

import repo_reader as R

import dashboard_assets as A

esc = A.esc
SOON = 14          # days before a token ends when the page and the Overview start to say so


def D():
    import dashboard
    return dashboard


class RepoViews:
    def repo_reader(self):
        return getattr(self, '_repo_reader', None) or R.shared()

    def github_api(self, method, parts, body, sid):
        """api/v1/x/github: GET the accounts; POST account and token; POST .../remove."""
        r = self.repo_reader()
        if method == 'GET' and parts == ['x', 'github']:
            return {'accounts': r.accounts(), 'suggested': r.suggested()}
        if method != 'GET':
            self.need_passkey(sid)
            if parts == ['x', 'github']:
                return r.add(body.get('account'), body.get('token'))
            if parts == ['x', 'github', 'remove']:
                return r.remove(str(body.get('account') or ''))
        raise ValueError('Not found.')

    def github_attention_li(self):
        out = []
        try:
            for a in self.repo_reader().accounts():
                if a['refused'] or (a['days_left'] is not None and a['days_left'] < 0):
                    why = 'GitHub access ended'
                elif a['days_left'] is not None and a['days_left'] <= SOON:
                    why = 'GitHub access ends soon'
                else:
                    continue
                out.append('<li><a href="%s/builds#github"><b>%s</b>: %s</a></li>' % (D().ROOT, why, esc(a['account'])))
        except Exception:
            return ''
        return ''.join(out)

    def _github_form(self, n, account=''):
        """One account: the name (given, or typed), GitHub's form filled in, and the token."""
        named = ('<input type="hidden" name="account" value="%s"><h3>%s</h3>' % (esc(account), esc(account))) if account else (
            '<label for="gh-a%d">GitHub account or organization</label><input type="text" id="gh-a%d" name="account" autocomplete="off" autocapitalize="off" spellcheck="false" maxlength="100" required '
            'data-gh-account="gh-l%d" placeholder="the name in github.com/NAME">' % (n, n, n))
        return ('<form data-post="/x/github" data-msg="#gh-msg" class="gh-form">%s'
                '<ol class="small"><li><a class="button" id="gh-l%d" href="%s" data-gh-base="%s" target="_blank" rel="noopener">Make the token on GitHub</a>'
                '<div style="margin:8px 0 12px">The form is already filled in, read-only. Under <b>Repository access</b> choose <b>All repositories</b>, then <b>Generate token</b>, and copy it.</div></li>'
                '<li><label for="gh-t%d">Paste it here</label> <input type="password" id="gh-t%d" name="token" autocomplete="off" spellcheck="false" maxlength="400" required>'
                '<div style="margin-top:10px"><button class="primary" type="submit">Check and connect</button></div></li></ol></form>') % (named, n, esc(R.pre_filled(account or None)), esc(R.pre_filled()), n, n)

    def github_section(self, sid):
        r = self.repo_reader()
        have, more = r.accounts(), r.suggested()
        try:
            self.need_passkey(sid)
            can = True
        except Exception:
            can = False
        rows = []
        for a in have:
            left = a['days_left']
            if a['refused'] or (left is not None and left < 0):
                state = A.chip('access ended', 'bad')
            elif left is not None and left <= SOON:
                state = A.chip('ends in %d days' % left, 'warn')
            else:
                state = A.chip('connected', 'ok')
            facts = ['%d repositories, %d private' % (a['repositories'] or 0, a['private'] or 0)] + (['until %s' % time.strftime('%b %-d, %Y', time.gmtime(a['expires']))] if a['expires'] else [])
            gone = ' <button class="small danger" data-post="/x/github/remove" data-body=\'{"account":"%s"}\' data-msg="#gh-msg" data-confirm="Stop reading %s?">Remove</button>' % (esc(a['account']), esc(a['account'])) if can else ''
            short = ('<div class="sub">This token cannot read: %s. Make it again to add that.</div>' % esc(', '.join(a['missing']))) if a['missing'] else ''
            rows.append('<li><b>%s</b> %s%s<div class="sub">%s</div>%s</li>' % (esc(a['account']), state, gone, esc(' · '.join(facts)), short))
        if can:
            forms = ''.join(self._github_form(i + 1, o) for i, o in enumerate(more[:5]))
            again = [a['account'] for a in have if a['refused'] or a['missing'] or (a['days_left'] is not None and a['days_left'] <= SOON)]
            forms += ''.join(self._github_form(20 + i, o) for i, o in enumerate(again))
            other = self._github_form(40)
            forms += other if not have else '<details><summary>Connect another account or organization</summary>%s</details>' % other
        else:
            forms = '<p class="msg warn">Connecting needs a passkey. <a href="%s/signin">Sign in with a passkey</a>.</p>' % D().ROOT
        return ('<section class="card wide" id="github"><h2>GitHub access</h2><p class="small">PROCURATOR reads your repositories, private ones too, so that it can review the code and advise you before it sends a task. '
                'It cannot change anything there: only your own machines build, after you approve. Connect your own account and each organization once.</p>%s%s'
                '<p id="gh-msg" class="msg" role="status" aria-live="polite" tabindex="-1" hidden></p></section>') % ('<ul class="plain">%s</ul>' % ''.join(rows) if rows else '', forms)


# The link follows the name that is typed, so that GitHub's form opens for that account.
JS = r'''
(function(){
document.querySelectorAll('input[data-gh-account]').forEach(i=>{const l=document.getElementById(i.dataset.ghAccount);if(!l)return;
 i.addEventListener('input',()=>{const n=i.value.trim().replace(/^(https?:\/\/)?(www\.)?github\.com\//i,'').replace(/[\/@\s]/g,'');
  const u=new URL(l.dataset.ghBase);
  if(/^[A-Za-z0-9-]{1,39}$/.test(n)){u.searchParams.set('target_name',n);u.searchParams.set('name',u.searchParams.get('name').replace('PROCURATOR','PROCURATOR '+n.slice(0,20)));}
  l.href=u.href;});});
})();
'''
