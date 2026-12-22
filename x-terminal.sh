#!/usr/bin/env bash
# PROCURATOR-X 0.2.0 (0.3.0: the default folder): the workbench terminal in the dashboard (a test; off by default). Run as root ON THE PROCURATOR
# DROPLET (the control droplet), after turning the terminal on at the workbench box:
#   sudo bash x-terminal.sh on '<the box's terminal key, as its installer printed it>' [--hours 8]
#   sudo bash x-terminal.sh off
#   sudo bash x-terminal.sh status
# How it works:
#   - the box runs ttyd + tmux on its own loopback and dials OUT to this droplet as the user procurator-tunnel, whose key
#     may do one thing only: hold port 7681 on this droplet's loopback (no shell, no other forward, no command);
#   - Caddy serves https://<your domain>/assistant/x-terminal/ from that port, but first asks the dashboard
#     (forward_auth GET /assistant/dashboard/api/x/terminal-auth). The dashboard says yes only while this setting is on
#     and the browser's session signed in with an active passkey; a Telegram-link session, no session or a revoked
#     passkey gets 404, and so does everyone once the setting is off or past its end;
#   - --hours (default 8) sets the end; --hours 0 keeps it on until "off".
# A core reinstall rewrites the Caddyfile and so removes the route: the terminal is then off at the proxy (the safe side);
# run "on" again. This script changes nothing else in PROCURATOR.
set -euo pipefail
say()  { printf '\033[1;38;5;214m==>\033[0m %s\n' "$*"; }
fail() { printf '\033[1;31mSTOP:\033[0m %s\n' "$*" >&2; exit 1; }
[[ $EUID -eq 0 ]] || fail "Run as root (sudo)."
INST=/etc/procurator/instance.env
[[ -f $INST ]] || fail "PROCURATOR is not installed on this server ($INST is missing). Run this on the PROCURATOR droplet."
DIR=$(grep '^INSTALL_DIR=' $INST | cut -d= -f2-)
[[ -n $DIR ]] || { [[ -d /opt/procurator ]] && DIR=/opt/procurator || DIR=/opt/personal-admin-assistant; }   # 0.3.0: new installs live in /opt/procurator
DOMAIN=$(grep '^DOMAIN=' $INST | cut -d= -f2-)
STATE=$DIR/state/procurator-build
FLAG=$STATE/terminal.json
CADDY=/etc/caddy/Caddyfile
TUSER=procurator-tunnel
THOME=/var/lib/$TUSER
PORT=7681
BEGIN='# BEGIN procurator-x terminal'
END='# END procurator-x terminal'
[[ -d $STATE ]] || fail "No build folder ($STATE). Register a builder first (sudo procurator machine add NAME KEY --builder; see docs/tester-guide.md)."

caddy_owned() { [[ -f $CADDY ]] && head -1 $CADDY | grep -q 'Written by bin/install.sh'; }

write_flag() { # on(true|false) until(epoch)
  python3 - "$FLAG" "$1" "$2" <<'PY'
import json, os, sys, time
p, on, until = sys.argv[1], sys.argv[2] == 'true', int(sys.argv[3])
st = os.stat(os.path.dirname(p))
tmp = p + '.tmp'
with open(tmp, 'w') as f:
    json.dump({'on': on, 'until': until, 'changed_at': int(time.time())}, f)
os.chown(tmp, st.st_uid, st.st_gid)
os.chmod(tmp, 0o600)
os.replace(tmp, p)
PY
}

caddy_edit() { # add|remove — keeps a backup and puts it back if the result does not validate
  local mode=$1 bak; bak=$CADDY.before-x-terminal
  cp -p $CADDY "$bak"
  python3 - "$CADDY" "$mode" "$BEGIN" "$END" "$PORT" <<'PY'
import re, sys
path, mode, begin, end, port = sys.argv[1:6]
s = open(path).read()
s = re.sub(r'\n?\t' + re.escape(begin) + r'.*?' + re.escape(end) + r'\n', '\n', s, flags=re.S)
if mode == 'add':
    block = ('\t%s (x-terminal.sh; removed by "x-terminal.sh off" and by a core reinstall)\n'
             '\thandle /assistant/x-terminal* {\n'
             '\t\tforward_auth 127.0.0.1:3343 {\n'
             '\t\t\turi /assistant/dashboard/api/x/terminal-auth\n'
             '\t\t}\n'
             '\t\treverse_proxy 127.0.0.1:%s\n'
             '\t}\n'
             '\t%s\n') % (begin, port, end)
    catch = '\thandle {\n\t\trespond "Not found" 404'
    if s.count(catch) != 1:
        sys.exit('The Caddyfile does not end with the installer\'s "Not found" handler; add the route yourself (see status).')
    s = s.replace(catch, block + catch)
open(path, 'w').write(s)
PY
  if ! caddy validate --config $CADDY --adapter caddyfile >/dev/null 2>&1; then
    cp -p "$bak" $CADDY
    fail "Caddy did not accept the changed Caddyfile; it is back as it was. Nothing else was changed."
  fi
  systemctl reload caddy 2>/dev/null || systemctl restart caddy
}

case "${1:-}" in
  on)
    KEYLINE="${2:-}"; HOURS=8
    [[ "${3:-}" == "--hours" ]] && HOURS="${4:-}"
    [[ "$HOURS" =~ ^[0-9]{1,3}$ ]] || fail "--hours takes a whole number (0 = until you turn it off)."
    [[ "$KEYLINE" =~ ^ssh-ed25519\ [A-Za-z0-9+/]{60,80}={0,2}$ ]] || fail "Give the box's terminal key in quotes, as its installer printed it: 'ssh-ed25519 AAAA...'"
    T=$(mktemp); echo "$KEYLINE" > "$T"; ssh-keygen -l -f "$T" >/dev/null 2>&1 || { rm -f "$T"; fail "That is not a valid key."; }; rm -f "$T"
    caddy_owned || {
      say "Caddy here is not the one PROCURATOR's installer wrote (another proxy owns ports 80/443?). Add this route yourself, in front"
      echo "    of the dashboard's, with your proxy's 'ask first' (nginx: auth_request) pointing at http://127.0.0.1:3343/assistant/dashboard/api/x/terminal-auth"
      echo "    and the route itself proxying /assistant/x-terminal/ (with WebSocket upgrade) to http://127.0.0.1:$PORT."
      echo "    The tunnel user and the setting are made below; the route is yours."
    }
    TF=$(sshd -T 2>/dev/null | awk '$1=="allowtcpforwarding"{print $2}')
    [[ "$TF" != "no" ]] || fail "sshd here has AllowTcpForwarding no; the box cannot hold its port. This script will not change sshd's settings."
    AU=$(sshd -T 2>/dev/null | awk '$1=="allowusers"{$1="";print}')
    [[ -z "$AU" || " $AU " == *" $TUSER "* ]] || say "sshd lets only these users in:$AU. Add $TUSER to AllowUsers yourself, or the tunnel cannot connect."

    say "1/3 The tunnel user $TUSER (no shell; its key can only hold 127.0.0.1:$PORT here)"
    id $TUSER >/dev/null 2>&1 || useradd --system --create-home --home-dir $THOME --shell /usr/sbin/nologin $TUSER
    install -d -o $TUSER -g $TUSER -m 700 $THOME/.ssh
    printf 'restrict,port-forwarding,permitlisten="127.0.0.1:%s",command="/bin/false" %s procurator-terminal\n' "$PORT" "$KEYLINE" > $THOME/.ssh/authorized_keys
    chown $TUSER:$TUSER $THOME/.ssh/authorized_keys; chmod 600 $THOME/.ssh/authorized_keys

    say "2/3 The route /assistant/x-terminal/ (asks the dashboard first)"
    caddy_owned && caddy_edit add && echo "  Caddy reloaded"

    say "3/3 The setting"
    UNTIL=0; [[ "$HOURS" == 0 ]] || UNTIL=$(( $(date +%s) + HOURS * 3600 ))
    write_flag true $UNTIL
    if [[ $UNTIL == 0 ]]; then echo "  on until you turn it off"; else echo "  on until $(date -d @$UNTIL '+%a %d %b %H:%M %Z')"; fi
    echo
    echo "  Open https://${DOMAIN:-<your domain>}/assistant/x-terminal/ from a browser signed in to the dashboard with your passkey"
    echo "  (or the Builds tab: Workbench terminal). Turn off: sudo bash x-terminal.sh off  (and --terminal off on the box)."
    ;;
  off)
    write_flag false 0
    : > $THOME/.ssh/authorized_keys 2>/dev/null || true
    pkill -u $TUSER 2>/dev/null || true
    if caddy_owned && grep -q "$BEGIN" $CADDY; then caddy_edit remove; fi
    say "Terminal off here: the setting is off, the route is gone and the tunnel key is removed. On the box: --terminal off"
    ;;
  status)
    python3 - "$FLAG" <<'PY'
import json, sys, time
try:
    t = json.load(open(sys.argv[1]))
except (OSError, ValueError):
    t = {}
on = t.get('on') is True and (not t.get('until') or t['until'] > time.time())
end = time.strftime('%a %d %b %H:%M', time.localtime(t['until'])) if t.get('until') else 'none'
print('setting:', 'on' if on else 'off', '(end: %s)' % end if on else '')
PY
    if caddy_owned; then grep -q "$BEGIN" $CADDY && echo "route:   in the Caddyfile" || echo "route:   not in the Caddyfile (off, or a core reinstall removed it)"
    else echo "route:   Caddy is not PROCURATOR's here; check your proxy"; fi
    ss -ltnH "sport = :$PORT" 2>/dev/null | grep -q 127.0.0.1 && echo "tunnel:  the box is connected (127.0.0.1:$PORT)" || echo "tunnel:  the box is not connected"
    ;;
  *) sed -n 2,6p "$0"; exit 2 ;;
esac
