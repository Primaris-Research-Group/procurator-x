#!/usr/bin/env bash
# PROCURATOR-X install gate (0.3.1, installer plan I5). Runs on a THROWAWAY machine only (a CI runner): it installs for real.
#
#   bash .github/ci/install-gate-x.sh addon      after Core's own fresh-install gate has installed PROCURATOR on this machine:
#                                                install-x.sh, undo, remove, reinstall, and a builder registered with X on
#   bash .github/ci/install-gate-x.sh workbench  on another new machine with no PROCURATOR: the workbench box installer
#
# addon checks: install-x.sh exits 0; EDITION=x; Core's addons.py check and list; the plugin registry and tool contracts
# carry the builds module; the gateway healthy again and the dashboard answering; --undo puts every file under the install's
# code folders back byte for byte; --remove does too and leaves PROCURATOR standard and healthy; a second install works; with X on, a
# builder registered from the console gets no "not installed" note. 0.4.0: installing switches conversations and shared_recall on, --undo and
# --remove switch every agent switch off, and an update from the previous X in place works and is undone byte for byte.
# workbench checks: the installer exits 0 and prints the one-line registration for the server console; the user procurator
# exists without sudo; the service is enabled; an API key put in the service manager's environment does not reach the
# builder; worker.py check names worker 1.8.1; the box's rules (subscription_only, require_protected); x-report.sh on the
# box; the installer refuses a PROCURATOR box; --remove takes the service away.
# Exit 0 only when every check passed. Nothing here reaches a real PROCURATOR server or a real account.
set -uo pipefail
MODE="${1:-}"
[[ "${CI:-}" == true || "${PROCURATOR_GATE_THROWAWAY:-}" == 1 ]] || { echo "GATE REFUSED: this installs for real; run it only on a throwaway machine (CI=true)."; exit 2; }
X="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
LOGS=/var/tmp/procurator-x-gate; sudo mkdir -p "$LOGS"; sudo chmod 777 "$LOGS"
FAILS=0; N=0
ok()  { N=$((N+1)); printf '  ok    %2d  %s\n' "$N" "$1"; }
bad() { N=$((N+1)); FAILS=$((FAILS+1)); printf '  FAIL  %2d  %s\n' "$N" "$1"; [[ -z "${2:-}" ]] || printf '            %s\n' "$2"; }
check() { if eval "$2"; then ok "$1"; else bad "$1" "${3:-}"; fi; }
tailof() { tail -n "${2:-4}" "$1" 2>/dev/null | tr '\n' ' ' | cut -c1-300; }
PREVIOUS_X=0.3.4   # the release this one updates in place (X 5)
WORKER_VERSION="$(sed -n "s/^VERSION = '\([^']*\)'.*/\1/p" "$X/integrations/builder/worker.py" | head -n 1)"

healthy() { # the gateway reports healthy within five minutes
  local i
  for i in $(seq 1 60); do
    sudo docker ps --filter name=openclaw-gateway --format '{{.Status}}' 2>/dev/null | grep -q '(healthy)' && return 0
    sleep 5
  done
  return 1
}
snapshot() { # sha256 of every file in the install's code folders (state, caches and dependencies left out)
  sudo bash -c "cd '$DEST' && find integrations bin config -type f ! -path '*/__pycache__/*' ! -path '*/node_modules/*' ! -name '*.pyc' -print0 | sort -z | xargs -0 sha256sum" > "$1"
}
edition() { sudo grep '^EDITION=' /etc/procurator/instance.env | cut -d= -f2-; }
switches() { sudo procurator features list 2>/dev/null | awk '$2 == "on" {print $1}' | sort | tr '\n' ' ' | sed 's/ $//'; }   # the switches that are on

if [[ "$MODE" == addon ]]; then
  # /etc/procurator is root's alone (mode 700), so the runner's own user sees nothing there: ask as root.
  sudo test -f /etc/procurator/instance.env || { echo "GATE FAILED: PROCURATOR is not installed here (run Core's install gate first)."; exit 1; }
  DEST="$(sudo grep '^INSTALL_DIR=' /etc/procurator/instance.env | cut -d= -f2-)"
  echo "== X 1. install-x.sh on a PROCURATOR box that has just been installed"
  check "Core is standard before the add-on" "[[ \"\$(edition)\" == standard ]]" "EDITION=$(edition)"
  snapshot "$LOGS/before.sha256"
  (cd "$X" && sudo bash install-x.sh) > "$LOGS/install-x.log" 2>&1; RC=$?
  check "install-x.sh exits 0" "[[ $RC -eq 0 ]]" "exit $RC: $(tailof "$LOGS/install-x.log")"
  check "PROCURATOR said it takes this release" "grep -q 'ok: x fits PROCURATOR' '$LOGS/install-x.log'" "$(grep -m1 -i 'fits\|refus' "$LOGS/install-x.log" | cut -c1-200)"
  check "EDITION=x" "[[ \"\$(edition)\" == x ]]" "EDITION=$(edition)"
  check "Core's add-on check passes and lists x" "sudo python3 '$DEST/integrations/web/addons.py' check >/dev/null && sudo python3 '$DEST/integrations/web/addons.py' list | grep -q '^x '"
  check "the plugin registry and tool contracts carry the builds module" "sudo grep -q 'builds.mjs' '$DEST/integrations/web-plugin/addons.mjs' && sudo grep -q '\"build_prepare\"' '$DEST/integrations/web-plugin/openclaw.plugin.json'"
  check "every file the manifest lists is in place, byte for byte" "sudo python3 - '$X' '$DEST' <<'PY'
import hashlib, json, sys
x, dest = sys.argv[1], sys.argv[2]
files = json.load(open(x + '/integrations/web/addons/x.json'))['files']
bad = [f for f in files if hashlib.sha256(open(x + '/' + f, 'rb').read()).digest() != hashlib.sha256(open(dest + '/' + f, 'rb').read()).digest()]
sys.exit(1 if bad else 0)
PY"
  check "the gateway is healthy again" "healthy"
  check "the dashboard answers for the Builds page (sign-in asked, not an error)" "code=\$(curl -s -o /dev/null -w '%{http_code}' --max-time 15 http://127.0.0.1:3343/assistant/dashboard/builds); [[ \$code == 401 || \$code == 302 || \$code == 303 || \$code == 200 ]]"

  check "installing it switched two agents on: conversations and shared_recall, and nothing else" "[[ \"\$(switches)\" == 'conversations shared_recall' ]]" "on: $(switches)"
  check "the dashboard answers for the Conversations page" "code=\$(curl -s -o /dev/null -w '%{http_code}' --max-time 15 http://127.0.0.1:3343/assistant/dashboard/conversations); [[ \$code == 401 || \$code == 302 || \$code == 303 || \$code == 200 ]]"

  echo "== X 2. --undo puts every file back"
  (cd "$X" && sudo bash install-x.sh --undo) > "$LOGS/undo.log" 2>&1; RC=$?
  check "install-x.sh --undo exits 0" "[[ $RC -eq 0 ]]" "exit $RC: $(tailof "$LOGS/undo.log")"
  snapshot "$LOGS/after-undo.sha256"
  check "every file in the install's code folders is as before, byte for byte" "diff -q '$LOGS/before.sha256' '$LOGS/after-undo.sha256' >/dev/null" "$(diff "$LOGS/before.sha256" "$LOGS/after-undo.sha256" | head -n 6 | tr '\n' ' ' | cut -c1-300)"
  check "EDITION back to standard" "[[ \"\$(edition)\" == standard ]]" "EDITION=$(edition)"
  check "--undo switched every agent switch off" "[[ -z \"\$(switches)\" ]]" "on: $(switches)"

  echo "== X 3. install, --remove, install again"
  (cd "$X" && sudo bash install-x.sh) > "$LOGS/install-x-2.log" 2>&1; RC=$?
  check "a second install exits 0" "[[ $RC -eq 0 && \"\$(edition)\" == x ]]" "exit $RC, EDITION=$(edition): $(tailof "$LOGS/install-x-2.log")"
  sudo procurator features on progress_drafts >/dev/null 2>&1; sudo procurator features on controls >/dev/null 2>&1   # the two an owner may add
  check "control: the progress email and the run controls can be switched on" "[[ \"\$(switches)\" == 'controls conversations progress_drafts shared_recall' ]]" "on: $(switches)"
  (cd "$X" && sudo bash install-x.sh --remove) > "$LOGS/remove.log" 2>&1; RC=$?
  check "install-x.sh --remove exits 0 and PROCURATOR is standard" "[[ $RC -eq 0 && \"\$(edition)\" == standard ]] && ! sudo test -f '$DEST/integrations/web/addons/x.json'" "exit $RC, EDITION=$(edition): $(tailof "$LOGS/remove.log")"
  snapshot "$LOGS/after-remove.sha256"
  check "--remove leaves every file in the install's code folders as before the add-on, byte for byte" "diff -q '$LOGS/before.sha256' '$LOGS/after-remove.sha256' >/dev/null" "$(diff "$LOGS/before.sha256" "$LOGS/after-remove.sha256" | head -n 6 | tr '\n' ' ' | cut -c1-300)"
  check "--remove switched every agent switch off, the added ones too" "[[ -z \"\$(switches)\" ]]" "on: $(switches)"
  check "PROCURATOR stays healthy without the add-on" "healthy && sudo python3 '$DEST/integrations/web/addons.py' check >/dev/null"
  (cd "$X" && sudo bash install-x.sh) > "$LOGS/install-x-3.log" 2>&1; RC=$?
  check "installing again after --remove works" "[[ $RC -eq 0 && \"\$(edition)\" == x ]] && healthy" "exit $RC, EDITION=$(edition): $(tailof "$LOGS/install-x-3.log")"

  echo "== X 4. a builder registered with the add-on on"
  KEYLINE="$(python3 -c "import base64,os;print('ssh-ed25519 '+base64.b64encode(b'\x00\x00\x00\x0bssh-ed25519\x00\x00\x00\x20'+os.urandom(32)).decode())")"
  ( sleep 4; echo '{"repos":["gate/fixture"],"label":"Gate workbench","version":"'"$WORKER_VERSION"'"}' | sudo env SSH_ORIGINAL_COMMAND=hello python3 "$DEST/bin/build-relay.py" --builder xgate >/dev/null 2>&1 ) &
  sudo timeout 200 procurator machine add xgate "$KEYLINE" --builder > "$LOGS/builder.txt" 2>&1; wait
  check "machine add --builder registers it, with no 'not installed' note, and sees its check-in" "grep -q 'Registered builder \"xgate\"' '$LOGS/builder.txt' && ! grep -q 'not installed on this server' '$LOGS/builder.txt' && grep -q 'Gate workbench checked in' '$LOGS/builder.txt'" "$(tailof "$LOGS/builder.txt" 5)"
  check "x-report.sh on the PROCURATOR box: edition, the builder, no key" "sudo bash '$X/x-report.sh' > '$LOGS/report.txt' 2>&1 && grep -q 'This box: procurator' '$LOGS/report.txt' && grep -q 'EDITION=x' '$LOGS/report.txt' && grep -q '^xgate · Gate workbench' '$LOGS/report.txt' && ! grep -q 'AAAAC3NzaC1lZDI1NTE5' '$LOGS/report.txt'" "$(tailof "$LOGS/report.txt" 6)"
  sudo procurator machine remove xgate --builder >/dev/null 2>&1

  echo "== X 5. an update from the previous X in place, and back"
  # The newest commit in this history that is the previous release, as a tester's clone of its tag would be. It has to be there:
  # the workflow checks out the whole history.
  PREV="$(git -C "$X" rev-list HEAD -- RELEASE.json | while read -r c; do [[ "$(git -C "$X" show "$c:RELEASE.json" | sed -n 's/^  "version": "\(.*\)",$/\1/p')" == "$PREVIOUS_X" ]] && { echo "$c"; break; }; done)"
  check "X $PREVIOUS_X is in this checkout's history" "[[ -n '$PREV' ]]"
  if [[ -n "$PREV" ]]; then
    rm -rf /var/tmp/x-previous; mkdir -p /var/tmp/x-previous; git -C "$X" archive "$PREV" | tar -x -C /var/tmp/x-previous
    (cd "$X" && sudo bash install-x.sh --remove) > "$LOGS/remove-2.log" 2>&1
    (cd /var/tmp/x-previous && sudo bash install-x.sh) > "$LOGS/previous.log" 2>&1; RC=$?
    check "X $PREVIOUS_X installs, with every agent switch off" "[[ $RC -eq 0 && \"\$(edition)\" == x && -z \"\$(switches)\" ]] && healthy" "exit $RC, EDITION=$(edition), on: $(switches): $(tailof "$LOGS/previous.log")"
    snapshot "$LOGS/previous.sha256"
    (cd "$X" && sudo bash install-x.sh) > "$LOGS/update.log" 2>&1; RC=$?
    check "this X installs over it and switches two agents on" "[[ $RC -eq 0 && \"\$(switches)\" == 'conversations shared_recall' ]] && healthy" "exit $RC, on: $(switches): $(tailof "$LOGS/update.log")"
    (cd "$X" && sudo bash install-x.sh --undo) > "$LOGS/undo-update.log" 2>&1; RC=$?
    snapshot "$LOGS/after-undo-update.sha256"
    check "--undo is X $PREVIOUS_X again, byte for byte" "[[ $RC -eq 0 && \"\$(edition)\" == x ]] && diff -q '$LOGS/previous.sha256' '$LOGS/after-undo-update.sha256' >/dev/null" "exit $RC: $(diff "$LOGS/previous.sha256" "$LOGS/after-undo-update.sha256" | head -n 6 | tr '\n' ' ' | cut -c1-300)"
    check "with every agent switch off and the gateway healthy" "[[ -z \"\$(switches)\" ]] && healthy" "on: $(switches)"
  fi

elif [[ "$MODE" == workbench ]]; then
  ! sudo test -f /etc/procurator/instance.env || { echo "GATE REFUSED: PROCURATOR is installed here; the workbench gate needs a machine without it."; exit 2; }
  INST="$X/integrations/builder/dist/install-procurator-builder-server.sh"
  echo "== W 1. the workbench box installer on a new machine"
  sudo PROCURATOR_HOST=root@192.0.2.10 bash "$INST" > "$LOGS/workbench.log" 2>&1; RC=$?
  check "the installer exits 0" "[[ $RC -eq 0 ]]" "exit $RC: $(tailof "$LOGS/workbench.log" 6)"
  check "it prints the one-line registration for the server console" "grep -q \"sudo procurator machine add workbench 'ssh-ed25519 [A-Za-z0-9+/=]*' --builder\" '$LOGS/workbench.log'" "$(grep -m1 'machine add' "$LOGS/workbench.log" | cut -c1-200)"
  check "it never sends the tester to a deploy folder" "! grep -qi 'deploy folder' '$LOGS/workbench.log'"
  check "the user procurator exists and cannot use sudo" "id procurator >/dev/null 2>&1 && ! sudo -l -U procurator 2>/dev/null | grep -q 'may run' && ! id -nG procurator | grep -Eqw 'sudo|admin|wheel'"
  check "the service procurator-builder is enabled" "[[ \"\$(systemctl is-enabled procurator-builder 2>/dev/null)\" == enabled ]]"
  check "the box's rules: subscription only, protected repositories only" "sudo python3 -c \"import json,sys;c=json.load(open('/home/procurator/Procurator/builder/config.json'));sys.exit(0 if c.get('subscription_only') is True and c.get('require_protected') is True and c.get('name')=='workbench' else 1)\""
  (cd / && sudo -u procurator -H python3 /home/procurator/Procurator/builder/worker.py check) > "$LOGS/check.txt" 2>&1   # from /: the runner's folder is closed to procurator
  check "worker.py check names worker $WORKER_VERSION" "grep -q 'PROCURATOR builder $WORKER_VERSION' '$LOGS/check.txt'" "$(tailof "$LOGS/check.txt")"
  # An API key in the service manager's environment reaches every service that does not unset it. The builder's must not see it.
  FAKE="gate-not-a-key-$RANDOM"
  sudo systemctl set-environment ANTHROPIC_API_KEY="$FAKE"; sudo systemctl restart procurator-builder; sleep 3
  PID="$(systemctl show -p MainPID --value procurator-builder)"
  check "control: the fake key is in the service manager's environment" "systemctl show-environment | grep -q '^ANTHROPIC_API_KEY=$FAKE'"
  check "an API key in the service manager's environment does not reach the builder" "[[ -n '$PID' && '$PID' != 0 ]] && sudo cat /proc/$PID/environ > '$LOGS/env.bin' && [[ -s '$LOGS/env.bin' ]] && ! tr '\\0' '\\n' < '$LOGS/env.bin' | grep -q '^ANTHROPIC_API_KEY='" "MainPID=$PID"
  sudo rm -f "$LOGS/env.bin"
  sudo systemctl unset-environment ANTHROPIC_API_KEY; sudo systemctl restart procurator-builder
  sudo bash "$X/x-report.sh" > "$LOGS/report.txt" 2>&1
  check "x-report.sh on the box: workbench, no API key, no sudo, the rules" "grep -q 'This box: workbench' '$LOGS/report.txt' && grep -q \"API key in the builder's environment: no\" '$LOGS/report.txt' && grep -q 'user procurator can use sudo: no' '$LOGS/report.txt' && grep -q 'subscription_only=True · require_protected=True' '$LOGS/report.txt'" "$(tailof "$LOGS/report.txt" 8)"
  echo "== W 2. refusal and removal"
  sudo mkdir -p /etc/procurator; echo 'INSTALL_DIR=/opt/procurator' | sudo tee /etc/procurator/instance.env >/dev/null
  sudo PROCURATOR_HOST=root@192.0.2.10 bash "$INST" > "$LOGS/refuse.log" 2>&1; RC=$?
  check "the installer refuses a PROCURATOR box and changes nothing" "[[ $RC -ne 0 ]] && grep -q 'PROCURATOR itself is installed here' '$LOGS/refuse.log'" "exit $RC: $(tailof "$LOGS/refuse.log")"
  sudo rm -f /etc/procurator/instance.env; sudo rmdir /etc/procurator 2>/dev/null
  sudo bash "$INST" --remove > "$LOGS/remove.log" 2>&1; RC=$?
  check "--remove takes the service away and says how to remove the key on the server" "[[ $RC -eq 0 ]] && ! systemctl list-unit-files procurator-builder.service 2>/dev/null | grep -q procurator-builder && grep -q 'sudo procurator machine remove workbench --builder' '$LOGS/remove.log'" "exit $RC: $(tailof "$LOGS/remove.log")"
else
  sed -n '2,18p' "$0"; exit 2
fi

echo
if [[ $FAILS -eq 0 ]]; then echo "X INSTALL GATE PASSED: $N checks."; exit 0; fi
echo "X INSTALL GATE FAILED: $FAILS of $N checks. Logs: $LOGS"
exit 1
