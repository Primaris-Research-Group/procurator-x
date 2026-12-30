#!/usr/bin/env bash
# install-lab-pool.sh on a new machine, against the stand-in for DigitalOcean with real virtual machines (lab_vm_gate.py made their system image).
#   sudo bash .github/ci/lab-install-gate.sh DIR
set -Eeuo pipefail
D="$(cd "$1" && pwd)"; R="$(cd "$(dirname "$0")/../.." && pwd)"; V=$(mktemp -d "$D/inst-XXXX"); LOG=$V/log
trap 'echo "FAIL line $LINENO"; tail -n 40 "$LOG" 2>/dev/null; kill $CLOUD 2>/dev/null; exit 1' ERR
ln "$D/vmlinuz" "$V/vmlinuz"; ln "$D/base.qcow2" "$V/base.qcow2"
python3 "$R/integrations/web/lab_fixtures/pool/cloud.py" --port 8099 --vms "$V" > "$V/cloud.log" 2>&1 & CLOUD=$!
sleep 2
ok() { echo "PASS  $*"; }
printf 'dop_v1_0000000000000000\n' > "$V/token"
export PROCURATOR_LAB_API=http://127.0.0.1:8099 PROCURATOR_LAB_TOKEN_FILE=$V/token

printf 'not a token' > "$V/bad"
if PROCURATOR_LAB_TOKEN_FILE=$V/bad bash "$R/install-lab-pool.sh" --controller-ip 203.0.113.9 > "$LOG" 2>&1; then false; fi
grep -q 'That is not a DigitalOcean token' "$LOG"; [[ ! -e /var/lib/procurator-xlab/token ]]; ok "a wrong token is refused and not kept"

bash "$R/install-lab-pool.sh" --controller-ip 203.0.113.9 > "$LOG" 2>&1
grep -q '^READY' "$LOG"; grep -q 'PASSED: each lab was fresh' "$LOG"; ok "installed: image, services, smoke test"
[[ "$(stat -c '%U %a' /var/lib/procurator-xlab/token)" == "xlab 600" && "$(stat -c '%U %a' /var/lib/procurator-xlab)" == "xlab 700" ]]; ok "the token is the user xlab's alone"
systemctl is-active --quiet procurator-xlab-pool.service procurator-xlab-sweep.timer; ok "the pool and the sweeper run"
if runuser -u nobody -- python3 -c 'import socket; s = socket.socket(socket.AF_UNIX); s.connect("/run/procurator-xlab/pool.sock")' 2>/dev/null; then false; fi; ok "another user cannot speak to the pool"
if journalctl -u procurator-xlab-pool --no-pager | grep -q dop_v1_; then false; fi; if grep -q dop_v1_ "$LOG"; then false; fi; ok "the token is in no log"
bash "$R/install-lab-pool.sh" --status > "$LOG" 2>&1; grep -q '"open": \[\]' "$LOG"; grep -q '"status": "passed"' "$LOG"; ok "status: nothing open, the smoke passed"
systemctl start procurator-xlab-sweep.service; ok "a sweep"
python3 /opt/procurator-xlab/lab_pool_do.py cost > "$LOG" 2>&1; [[ -z "$(find /var/lib/procurator-xlab ! -user xlab)" ]]; ok "a command of root's leaves no file of root's"

bash "$R/install-lab-pool.sh" --try > "$LOG" 2>&1; grep -q 'RESULT: X-LAB WORKS' "$LOG"; grep -q '2 ordered, 2 seen destroyed, 0 still there' "$LOG"; cat "$LOG"; ok "--try: a repair that works"
bash "$R/install-lab-pool.sh" --try cheat --lang es > "$LOG" 2>&1; grep -q 'La reparación falsa no pasó' "$LOG"; cat "$LOG"; ok "--try cheat: a repair that only pretends, in Spanish"
setsid bash "$R/install-lab-pool.sh" --try > "$LOG" 2>&1 & T=$!
for _ in $(seq 600); do grep -q 'Ordering machine 2' "$LOG" && break; sleep 0.5; done; grep -q 'Ordering machine 2' "$LOG"; kill -INT -- "-$T"; wait $T || true
grep -q 'Stopped by you' "$LOG"; ok "Ctrl+C in the middle"
bash "$R/install-lab-pool.sh" --try > "$LOG" 2>&1; grep -q 'An earlier test was stopped' "$LOG"; grep -q 'RESULT: X-LAB WORKS' "$LOG"; grep -q '0 still there' "$LOG"; ok "the same line again finishes it"

n=$(ls "$V" | grep -c '^snap' || true)
bash "$R/install-lab-pool.sh" --controller-ip 203.0.113.9 > "$LOG" 2>&1; grep -q '^READY' "$LOG"; [[ "$(ls "$V" | grep -c '^snap')" == "$n" ]]; ok "installed again: the same image, not a new one"
bash "$R/install-lab-pool.sh" --remove > "$LOG" 2>&1; [[ ! -e /opt/procurator-xlab && ! -e /var/lib/procurator-xlab/token && ! -e /etc/systemd/system/procurator-xlab-pool.service ]]; ok "removed, the token with it"
kill $CLOUD; echo "LAB INSTALL GATE PASSED"
