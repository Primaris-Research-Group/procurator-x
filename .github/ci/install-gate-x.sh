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
# builder registered from the console gets no "not installed" note.
# workbench checks: the installer exits 0 and prints the one-line registration for the server console; the user procurator
# exists without sudo; the service is enabled; an API key put in the service manager's environment does not reach the
# builder; worker.py check names this worker; the box's rules (subscription_only, require_protected); x-report.sh on the
# box; the installer refuses a PROCURATOR box; --remove takes the service away.
# 0.3.12, the browser: Chrome and Node are taken off the runner first and Ubuntu's limit on unprivileged user namespaces is
# asserted on, as on a new server. The installer puts Chrome, Node and Playwright in; Chrome starts with its sandbox on as the
# builder's user under the service's own restrictions; the same Chrome in another folder does not (control); the builder's
# user cannot change any of it; --browser off takes it away. And the restart: a master run that is open is announced, and a
# builder older than 1.8.7 is stopped abruptly so that it cannot cancel the run.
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

  echo "== X 2. --undo puts every file back"
  (cd "$X" && sudo bash install-x.sh --undo) > "$LOGS/undo.log" 2>&1; RC=$?
  check "install-x.sh --undo exits 0" "[[ $RC -eq 0 ]]" "exit $RC: $(tailof "$LOGS/undo.log")"
  snapshot "$LOGS/after-undo.sha256"
  check "every file in the install's code folders is as before, byte for byte" "diff -q '$LOGS/before.sha256' '$LOGS/after-undo.sha256' >/dev/null" "$(diff "$LOGS/before.sha256" "$LOGS/after-undo.sha256" | head -n 6 | tr '\n' ' ' | cut -c1-300)"
  check "EDITION back to standard" "[[ \"\$(edition)\" == standard ]]" "EDITION=$(edition)"

  echo "== X 3. install, --remove, install again"
  (cd "$X" && sudo bash install-x.sh) > "$LOGS/install-x-2.log" 2>&1; RC=$?
  check "a second install exits 0" "[[ $RC -eq 0 && \"\$(edition)\" == x ]]" "exit $RC, EDITION=$(edition): $(tailof "$LOGS/install-x-2.log")"
  (cd "$X" && sudo bash install-x.sh --remove) > "$LOGS/remove.log" 2>&1; RC=$?
  check "install-x.sh --remove exits 0 and PROCURATOR is standard" "[[ $RC -eq 0 && \"\$(edition)\" == standard ]] && ! sudo test -f '$DEST/integrations/web/addons/x.json'" "exit $RC, EDITION=$(edition): $(tailof "$LOGS/remove.log")"
  snapshot "$LOGS/after-remove.sha256"
  check "--remove leaves every file in the install's code folders as before the add-on, byte for byte" "diff -q '$LOGS/before.sha256' '$LOGS/after-remove.sha256' >/dev/null" "$(diff "$LOGS/before.sha256" "$LOGS/after-remove.sha256" | head -n 6 | tr '\n' ' ' | cut -c1-300)"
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

elif [[ "$MODE" == workbench ]]; then
  ! sudo test -f /etc/procurator/instance.env || { echo "GATE REFUSED: PROCURATOR is installed here; the workbench gate needs a machine without it."; exit 2; }
  INST="$X/integrations/builder/dist/install-procurator-builder-server.sh"
  echo "== W 0. this runner as a new server: no Chrome, no Node, Ubuntu's limit on user namespaces on"
  sudo apt-get purge -y -qq google-chrome-stable >/dev/null 2>&1; sudo rm -rf /opt/google /etc/apt/sources.list.d/google-chrome* /etc/default/google-chrome
  sudo rm -f /usr/local/bin/node /usr/local/bin/npm /usr/local/bin/npx /usr/local/bin/corepack /usr/bin/node
  sudo sysctl -q -w kernel.apparmor_restrict_unprivileged_userns=1
  check "no Chrome and no Node here" "[[ ! -e /opt/google/chrome/chrome ]] && ! sudo -u nobody env PATH=/usr/local/bin:/usr/bin:/bin sh -c 'command -v node'"
  check "Ubuntu's security profile for Chrome is loaded" "sudo grep -q '^chrome ' /sys/kernel/security/apparmor/profiles" "$(sudo grep -c . /sys/kernel/security/apparmor/profiles) profiles"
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
  echo "== W 2. the browser"
  B=/home/procurator/Procurator/builder
  # a command as the builder's user under the service's own restrictions
  confined() { sudo systemd-run --quiet --wait --pipe --collect --uid=procurator --gid=procurator -p NoNewPrivileges=yes -p PrivateTmp=yes -p ProtectSystem=full -p WorkingDirectory=/home/procurator -E PATH=/usr/local/bin:/usr/bin:/bin -E HOME=/home/procurator "$@"; }
  check "a new box has the browser: the installer said it started with its sandbox on" "grep -q 'Chrome [0-9.]* · Playwright [0-9.]* · Node v[0-9.]*: it started with its sandbox on' '$LOGS/workbench.log'" "$(grep -A3 'A browser for tests' "$LOGS/workbench.log" | tr '\n' ' ' | cut -c1-900)"
  check "browser.json says ok, and Chrome and Playwright belong to root" "grep -q '\"ok\": true' /opt/procurator-browser/browser.json && [[ \"\$(stat -c %U:%G /opt/procurator-browser /opt/procurator-browser/browser.json /opt/google/chrome/chrome | sort -u)\" == root:root ]]"
  check "Ubuntu's limit is still on after the install" "[[ \"\$(cat /proc/sys/kernel/apparmor_restrict_unprivileged_userns)\" == 1 ]]"
  check "control: the builder's user cannot make a user namespace of its own" "! (cd / && sudo -u procurator unshare -U -r true) 2>/dev/null"
  confined /usr/bin/python3 $B/worker.py browser-check --json > "$LOGS/browser.txt" 2>&1
  check "Chrome starts with its sandbox on as the builder's user, under the service's restrictions" "grep -q '^BROWSER-CHECK {\"ok\": true' '$LOGS/browser.txt'" "$(tailof "$LOGS/browser.txt" 4)"
  sudo cp -r /opt/google/chrome /opt/chrome-elsewhere
  confined /usr/bin/python3 $B/worker.py browser-check --chrome /opt/chrome-elsewhere/chrome --json > "$LOGS/browser-elsewhere.txt" 2>&1
  check "control: the same Chrome in another folder cannot start its sandbox, and the check says so" "grep -q 'could not start its sandbox' '$LOGS/browser-elsewhere.txt'" "$(tailof "$LOGS/browser-elsewhere.txt" 4)"
  sudo rm -rf /opt/chrome-elsewhere
  check "the builder's user cannot change Chrome or Playwright" "! (cd / && sudo -u procurator sh -c 'touch /opt/procurator-browser/x || touch /opt/procurator-browser/node_modules/playwright-core/x || touch /opt/google/chrome/x') 2>/dev/null"
  sudo tee /home/procurator/env.py >/dev/null <<'PY'
# A check as a build or master run starts it: the builder's own settings, nothing said by hand.
import subprocess, sys
sys.path.insert(0, sys.argv[1])
import worker as W
JS = '''
const {chromium} = require(process.env.PROCURATOR_PLAYWRIGHT_PATH);
(async () => {
  const b = await chromium.launch({headless: true, chromiumSandbox: true, executablePath: process.env.PROCURATOR_TEST_CHROME});
  const p = await b.newPage();
  await p.route('**/*', r => r.fulfill({contentType: 'text/html', body: '<h1>intercepted</h1>'}));
  await p.goto('https://mail.example.invalid/');
  console.log('H1 ' + await p.textContent('h1'));
  await b.close();
})().catch(e => { console.error(e); process.exit(1); });
'''
sys.exit(subprocess.run(['node', '-e', JS], env=W.test_env_for(W.load_config(), {'id': 'gate', 'test_env': {}}, '/tmp')).returncode)
PY
  sudo chmod a+r /home/procurator/env.py   # not in /var/tmp: the service has a private one
  confined /usr/bin/python3 -B /home/procurator/env.py $B > "$LOGS/env.txt" 2>&1
  check "a check run with the builder's own settings finds the browser and uses an intercepted page" "grep -q '^H1 intercepted' '$LOGS/env.txt'" "$(tailof "$LOGS/env.txt" 6)"
  sudo rm -f /home/procurator/env.py
  check "worker.py check names the browser" "grep -q 'browser for tests: Chrome [0-9.]* · Playwright [0-9.]*' '$LOGS/check.txt'" "$(grep -i browser "$LOGS/check.txt")"

  echo "== W 3. updating the builder while a master run is open"
  RUN=0123456789abcdef
  opened() { # a run that is under way, as the builder writes it
    sudo -u procurator -H bash -c "cd ~ && mkdir -p Procurator/builds/$RUN/master && echo '{\"id\": \"$RUN\"}' > Procurator/builds/$RUN/master/packet.json && echo '{\"phase\": \"cycles\"}' > Procurator/builds/$RUN/master/state.json && echo '{\"id\": \"$RUN\"}' > Procurator/builder/current.json"
  }
  sudo systemctl stop procurator-builder; opened; sudo systemctl start procurator-builder; sleep 2
  sudo bash "$INST" > "$LOGS/update-open.log" 2>&1; RC=$?
  check "an update with a run open says so and lets it pause; it knows the server without being told" "[[ $RC -eq 0 ]] && grep -q 'Master run $RUN is open. It is paused for the restart' '$LOGS/update-open.log' && grep -q 'ssh root@192.0.2.10' '$LOGS/update-open.log'" "exit $RC: $(tailof "$LOGS/update-open.log" 6)"
  check "the browser was proven again by the update" "grep -q 'it started with its sandbox on and used a test page' '$LOGS/update-open.log'"
  sudo systemctl stop procurator-builder; opened; sudo sed -i "s/^VERSION = .*/VERSION = '1.8.5'/" $B/worker.py; sudo systemctl start procurator-builder; sleep 2
  SINCE="$(date '+%Y-%m-%d %H:%M:%S')"; sleep 1
  sudo bash "$INST" > "$LOGS/update-old.log" 2>&1; RC=$?
  sudo journalctl -u procurator-builder --since "$SINCE" --no-pager > "$LOGS/update-old-journal.txt" 2>&1
  check "a builder that would cancel the run (1.8.5) is stopped abruptly instead" "[[ $RC -eq 0 ]] && grep -q 'this builder (1.8.5) would cancel it' '$LOGS/update-old.log' && grep -q 'status=9/KILL' '$LOGS/update-old-journal.txt'" "exit $RC: $(grep -i 'master run' "$LOGS/update-old.log" | cut -c1-200) · $(grep -i 'kill\|exited' "$LOGS/update-old-journal.txt" | head -n 3 | tr '\n' ' ')"
  check "and the new builder is running" "systemctl is-active --quiet procurator-builder && sudo grep -q \"^VERSION = '$WORKER_VERSION'\" $B/worker.py"
  sudo systemctl stop procurator-builder; sudo rm -rf /home/procurator/Procurator/builds/$RUN $B/current.json; sudo systemctl start procurator-builder

  echo "== W 4. the browser off and on, refusal and removal"
  sudo bash "$INST" --browser status > "$LOGS/browser-status.log" 2>&1; RC=$?
  check "--browser status proves it again" "[[ $RC -eq 0 ]] && grep -q 'just now' '$LOGS/browser-status.log'" "exit $RC: $(tailof "$LOGS/browser-status.log")"
  sudo bash "$INST" --browser off > "$LOGS/browser-off.log" 2>&1; RC=$?
  (cd / && sudo -u procurator -H python3 $B/worker.py check) > "$LOGS/check-off.txt" 2>&1
  check "--browser off takes Chrome and Playwright away, and the builder says there is none" "[[ $RC -eq 0 && ! -e /opt/procurator-browser && ! -e /opt/google/chrome/chrome ]] && grep -q 'browser for tests: none' '$LOGS/check-off.txt'" "exit $RC: $(tailof "$LOGS/browser-off.log")"
  sudo bash "$INST" --browser on > "$LOGS/browser-on.log" 2>&1; RC=$?
  check "--browser on puts it back" "[[ $RC -eq 0 ]] && grep -q 'On: Chrome' '$LOGS/browser-on.log'" "exit $RC: $(tailof "$LOGS/browser-on.log")"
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
