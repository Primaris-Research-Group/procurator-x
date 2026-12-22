#!/usr/bin/env bash
# PROCURATOR-X report (0.3.1): what a tester sends back from a PROCURATOR droplet or a workbench box, with nothing secret in it.
#
#   sudo bash x-report.sh > x-report-$(hostname).txt          on either box; it finds which one it is on
#   sudo bash x-report.sh --log install.txt > report.txt      also the end of a saved installer output (repeatable)
#   bash x-report.sh --redact < some.txt                      only the filter, for anything else you want to send
#
# What it collects:
#   both boxes      the system (Ubuntu release, memory, disk, uptime) and this script's version
#   PROCURATOR box  procurator version, the edition and install folder (instance.env: those two lines only), PROCURATOR-X's
#                   manifest range, procurator status, features (which switches are on), doctor and machine list, each builder's last check-in
#   workbench box   the procurator-builder service (enabled, active, restarts), worker.py check as the user procurator, the
#                   box's rules from config.json (never its contents), whether an API key is in the service's environment
#                   (yes or no), whether the user procurator can use sudo, and the service's warnings and errors
# What it never collects: keys, tokens, passwords, mail, chat or build transcripts, repository contents, docker logs.
# Everything it prints goes through the filter below first: keys and tokens become [hidden], email addresses <email>,
# public addresses <ip>, phone numbers <phone>, long tokens in links [hidden]. If a key-shaped string still got through, it
# prints nothing and says so. Read the report before you send it.
set -uo pipefail
VERSION=0.4.0
HERE="$(cd "$(dirname "$0")" && pwd)"

read -r -d '' REDACT <<'PY'
import re, sys
text = sys.stdin.read()
# a value that says only whether something is there is kept: it helps and it is not a secret
PLAIN = re.compile(r'(?i)(?:set|unset|present|missing|none|empty|ok|yes|no|true|false|on|off|required|optional|not set|\[hidden\]|\d{1,6}|)')
rules = [
    (r'-----BEGIN [A-Z ]*PRIVATE KEY-----.*?(-----END [A-Z ]*PRIVATE KEY-----|\Z)', '[private key removed]', re.S),
    (r'\b(ssh-(?:ed25519|rsa|dss)|ecdsa-sha2-[a-z0-9]+|sk-ssh-ed25519@openssh\.com) [A-Za-z0-9+/=]{16,}([A-Za-z0-9+/=]{6})\b', r'\1 …\2', 0),
    (r'\bsk-ant-[A-Za-z0-9_-]{8,}', '[hidden]', 0),
    (r'\bsk-(?:proj-)?[A-Za-z0-9_-]{20,}', '[hidden]', 0),
    (r'\bgh[pousr]_[A-Za-z0-9]{20,}', '[hidden]', 0),
    (r'\bgithub_pat_[A-Za-z0-9_]{20,}', '[hidden]', 0),
    (r'\bxox[abprs]-[A-Za-z0-9-]{10,}', '[hidden]', 0),
    (r'\bAKIA[0-9A-Z]{16}\b', '[hidden]', 0),
    (r'\bAIza[0-9A-Za-z_-]{30,}', '[hidden]', 0),
    (r'\b\d{8,10}:[A-Za-z0-9_-]{30,}', '[hidden]', 0),                                   # a Telegram bot token
    (r'(?i)\b(bearer|basic)\s+[A-Za-z0-9._~+/=-]{8,}', r'\1 [hidden]', 0),
    (r'(?i)\b([A-Z0-9_.-]*(?:TOKEN|SECRET|PASSWORD|PASSWD|PASSPHRASE|API_?KEY|PRIVATE_KEY|AUTH|COOKIE|SESSION)[A-Z0-9_.-]*)(\s*[=:]\s*)("[^"]*"|\'[^\']*\'|\S+)',
     lambda m: m.group(0) if PLAIN.fullmatch(m.group(3).strip('"\'')) else m.group(1) + m.group(2) + '[hidden]', 0),
    (r'([?&#][A-Za-z0-9_.-]+=)[^&\s#]{12,}', r'\1[hidden]', 0),                          # long values in links
    (r'(/)[A-Za-z0-9_-]{32,}(?=[/?#\s"\')]|$)', r'\1[hidden]', re.M),                    # long tokens in a link's path
    (r'(?<![\w.+-])[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b', '<email>', 0),
    (r'\b(?!127\.|0\.0\.0\.0\b|10\.|192\.168\.|172\.(?:1[6-9]|2\d|3[01])\.)(?:\d{1,3}\.){3}\d{1,3}\b', '<ip>', 0),
    (r'\b(?:\d{1,3}-){3}\d{1,3}(?=\.sslip\.io)', '<ip>', 0),
    (r'\+\d{10,15}\b', '<phone>', 0),
    (r'\(\d{3}\)\s?\d{3}-\d{4}\b|\b\d{3}-\d{3}-\d{4}\b', '<phone>', 0),
]
for pattern, repl, flags in rules:
    text = re.sub(pattern, repl, text, flags=flags)
leak = re.search(r'sk-ant-[A-Za-z0-9_-]{8}|gh[pousr]_[A-Za-z0-9]{20}|github_pat_[A-Za-z0-9_]{20}|PRIVATE KEY-----\s*\S|\b\d{8,10}:[A-Za-z0-9_-]{30}', text)
if leak:
    sys.stderr.write('x-report: something key-shaped survived the filter, so nothing is printed. Report this instead.\n')
    sys.exit(3)
sys.stdout.write(text)
PY

redact() { python3 -c "$REDACT"; }

if [[ "${1:-}" == "--redact" ]]; then redact; exit $?; fi
if [[ "${1:-}" == "-h" || "${1:-}" == "--help" ]]; then sed -n '2,19p' "$0"; exit 0; fi
LOGS=()
while [[ $# -gt 0 ]]; do
  case "$1" in
    --log) [[ -n "${2:-}" ]] || { echo "--log needs a file" >&2; exit 2; }; LOGS+=("$2"); shift 2 ;;
    *) echo "Unknown option $1 (use --log FILE, --redact or --help)." >&2; exit 2 ;;
  esac
done

section() { printf '\n== %s\n' "$*"; }
run() { # label, command...: the command's output, or why there is none (never stops the report)
  local label="$1"; shift
  printf -- '-- %s\n' "$label"
  local out rc
  out="$(timeout 120 "$@" 2>&1)"; rc=$?
  [[ -n "$out" ]] && printf '%s\n' "$out"
  [[ $rc -eq 0 ]] || printf '(exit %s)\n' "$rc"
}

report() {
  echo "PROCURATOR-X report $VERSION · $(date -u +%Y-%m-%dT%H:%M:%SZ)"
  [[ $EUID -eq 0 ]] || echo "Not run as root: some parts are missing. Run it with sudo."
  BOX=none
  [[ -f /etc/procurator/instance.env ]] && BOX=procurator
  [[ $BOX == none && -f /home/procurator/Procurator/builder/worker.py ]] && BOX=workbench
  echo "This box: $BOX"
  [[ -f "$HERE/RELEASE.json" ]] && echo "procurator-x clone: $(python3 -c 'import json,sys;d=json.load(open(sys.argv[1]));print(d.get("product"),d.get("version"),d.get("channel"))' "$HERE/RELEASE.json" 2>/dev/null)"

  section "system"
  . /etc/os-release 2>/dev/null && echo "${PRETTY_NAME:-unknown}"
  echo "kernel $(uname -r) · $(nproc 2>/dev/null || echo ?) CPU · uptime $(uptime -p 2>/dev/null || echo ?)"
  free -h 2>/dev/null | awk 'NR==2{print "memory: " $2 " total, " $7 " available"}'
  df -h / 2>/dev/null | awk 'NR==2{print "disk /: " $4 " free of " $2}'

  if [[ $BOX == procurator ]]; then
    local dest edition
    dest="$(grep '^INSTALL_DIR=' /etc/procurator/instance.env | cut -d= -f2-)"
    edition="$(grep '^EDITION=' /etc/procurator/instance.env | cut -d= -f2-)"
    section "PROCURATOR"
    run "procurator version" procurator version
    echo "EDITION=${edition:-?} · INSTALL_DIR=${dest:-?}"
    if [[ -f "$dest/integrations/web/addons/x.json" ]]; then
      echo "PROCURATOR-X manifest: $(python3 -c 'import json,sys;d=json.load(open(sys.argv[1]));print("requires", d.get("requires"), "·", len(d.get("files") or []), "files")' "$dest/integrations/web/addons/x.json" 2>/dev/null)"
    else
      echo "PROCURATOR-X: not installed on this box"
    fi
    run "procurator status" procurator status
    run "procurator features" procurator features list
    run "procurator machine list" procurator machine list
    section "builders (last check-in)"
    python3 - "$dest/state/procurator-build/builders" <<'PYB' 2>&1
import json, os, sys, time
d = sys.argv[1]
names = sorted(f for f in os.listdir(d) if f.endswith('.json')) if os.path.isdir(d) else []
if not names:
    print('no builder has checked in')
for f in names:
    try:
        b = json.load(open(os.path.join(d, f)))
        ago = int(time.time() - b.get('seen_at', 0) / 1000)
        print('%s · %s · worker %s · %d s ago · agents %s · %d repos' % (b.get('name'), b.get('label'), b.get('version'), ago,
              ','.join(k for k, v in (b.get('agents') or {}).items() if v) or 'none', len(b.get('repos') or [])))
    except (OSError, ValueError) as e:
        print(f, 'unreadable:', e)
PYB
    section "procurator doctor"
    run "procurator doctor" procurator doctor
  fi

  if [[ $BOX == workbench ]]; then
    local base=/home/procurator/Procurator/builder pid
    section "workbench box"
    echo "service: enabled=$(systemctl is-enabled procurator-builder 2>/dev/null) active=$(systemctl is-active procurator-builder 2>/dev/null) restarts=$(systemctl show -p NRestarts --value procurator-builder 2>/dev/null)"
    pid="$(systemctl show -p MainPID --value procurator-builder 2>/dev/null)"
    if [[ -n "$pid" && "$pid" != 0 && -r /proc/$pid/environ ]]; then
      tr '\0' '\n' < /proc/$pid/environ | grep -Eq '^(ANTHROPIC_API_KEY|ANTHROPIC_AUTH_TOKEN|CLAUDE_API_KEY)=' \
        && echo "API key in the builder's environment: YES (it must not be; stop and report)" || echo "API key in the builder's environment: no"
    fi
    if sudo -l -U procurator 2>/dev/null | grep -q 'may run'; then echo "user procurator can use sudo: YES (it must not)"; else echo "user procurator can use sudo: no"; fi
    python3 - "$base/config.json" <<'PYC' 2>&1
import json, sys
try:
    c = json.load(open(sys.argv[1]))
except (OSError, ValueError) as e:
    print('config.json unreadable:', e); sys.exit(0)
print('builder %s (%s) · subscription_only=%s · require_protected=%s · default agent %s' % (
    c.get('name'), c.get('label'), c.get('subscription_only'), c.get('require_protected'), c.get('default_agent')))
print('allowed repositories: %s' % (', '.join(sorted(c.get('repos') or {})) or 'none yet'))
PYC
    [[ -f /home/procurator/.ssh/procurator_builder.pub ]] && echo "builder key: present" || echo "builder key: missing"
    run "worker.py check (as procurator)" bash -c "cd / && sudo -u procurator -H python3 '$base/worker.py' check"   # from /: this folder may be closed to procurator
    run "warnings and errors of the service (last 40)" journalctl -u procurator-builder -p warning -n 40 --no-pager -o short-iso
  fi

  local f
  for f in "${LOGS[@]}"; do
    section "log $(basename "$f") (last 200 lines)"
    [[ -r "$f" ]] && tail -n 200 "$f" || echo "cannot read $f"
  done
  echo
  echo "End of report. Read it before you send it."
}

report | redact
