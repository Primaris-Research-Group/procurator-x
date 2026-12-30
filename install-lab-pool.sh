#!/usr/bin/env bash
# PROCURATOR-X 0.3.15: the lab pool (X-LAB, stage 1). Labs are DigitalOcean machines that live for one case; this installs the program
# that orders and destroys them, on the machine that controls the lab (for now: the workbench box).
#
#   sudo bash install-lab-pool.sh                  install or update: asks for the token, makes the image, runs the smoke test
#   sudo bash install-lab-pool.sh --region fra1    another DigitalOcean region (default nyc3)
#   sudo bash install-lab-pool.sh --token          a new token
#   sudo bash install-lab-pool.sh --smoke          the smoke test again
#   sudo bash install-lab-pool.sh --try            see the lab work: a repair that is right (about 5 minutes, $0.02). In Spanish: --try --lang es
#   sudo bash install-lab-pool.sh --try cheat      and one that only pretends, which the lab must not let through
#   sudo bash install-lab-pool.sh --status         what is open, what it cost
#   sudo bash install-lab-pool.sh --remove         destroy every lab machine and take the program off (images stay at DigitalOcean)
#
# The token comes from a DigitalOcean team of its own, with no other machine in it. The program refuses any other: labs run code nobody
# has read yet. One team for each machine that controls labs: two in one team would end each other's (--take-over when the other is gone).
# It is kept in /var/lib/procurator-xlab/token, readable by the user "xlab" only. The builder and Claude Code on this box run
# as another user and can neither read it nor ask for a lab.
set -Eeuo pipefail
U=xlab; APP=/opt/procurator-xlab; ST=/var/lib/procurator-xlab; SOCK=/run/procurator-xlab/pool.sock; LEDGER=$ST/labs.sqlite3
HERE="$(cd "$(dirname "$0")" && pwd)"
REGION=nyc3; DO=install; ASK=0; CIP=""; TRY=repair; LNG=en; OVER=""
say()  { printf '%s\n' "$*"; }
fail() { printf 'STOPPED: %s\n' "$*" >&2; exit 1; }
trap 'fail "line $LINENO ended with an error; nothing after it was done. Run it again when the cause is gone."' ERR
while [[ $# -gt 0 ]]; do case "$1" in
  --region) REGION="${2:?--region needs a name}"; shift 2;;
  --controller-ip) CIP="${2:?--controller-ip needs an address}"; shift 2;;
  --token) ASK=1; shift;;
  --smoke) DO=smoke; shift;;
  --try) DO=try; shift; case "${1:-}" in repair|cheat) TRY=$1; shift;; esac;;
  --lang) LNG="${2:?--lang needs en or es}"; shift 2;;
  --take-over) OVER=--take-over; shift;;
  --status) DO=status; shift;;
  --remove) DO=remove; shift;;
  *) fail "Unknown option $1. See the first lines of this file.";;
esac; done
[[ $EUID -eq 0 ]] || fail "Run as root (sudo)."
as() { runuser -u $U -- env PROCURATOR_LAB_POOL_STATE=$ST PROCURATOR_LAB_POOL_SOCKET=$SOCK PROCURATOR_LAB_POOL_NAME=digitalocean PROCURATOR_LAB_POOL_PAID=1 PYTHONDONTWRITEBYTECODE=1 "$@"; }
pool() { as python3 $APP/lab_pool_do.py "$@"; }

smoke() {
  local digest; digest="$(as python3 $APP/lab_image.py | tail -n 1)"
  say "The smoke test: two machines, one after the other (about 4 minutes, about \$0.02)"
  install -m 600 -o $U -g $U /dev/null $ST/smoke.json; install -m 600 -o $U -g $U /dev/null $ST/smoke.err
  if as python3 $APP/lab_service.py $LEDGER smoke "$digest" > $ST/smoke.json 2> $ST/smoke.err; then
    say "  PASSED: each lab was fresh, inside its limits, without credentials, and seen destroyed."
  else
    cat $ST/smoke.json $ST/smoke.err >&2 || true
    say "What the pool said:" >&2; journalctl -u procurator-xlab-pool -n 15 --no-pager -o cat >&2 || true
    fail "The smoke test did not pass, so no lab can be leased. The lines above say why."
  fi
}

case $DO in
  status)
    [[ -f $APP/lab_pool_do.py ]] || fail "The lab pool is not installed here."
    systemctl is-active procurator-xlab-pool procurator-xlab-sweep.timer || true
    pool status; pool cost
    as python3 $APP/lab_service.py $LEDGER status; as python3 $APP/lab_service.py $LEDGER alerts; exit 0;;
  smoke) smoke; exit 0;;
  try)
    [[ -f $APP/lab_try.py ]] || fail "The lab pool of this version is not installed here: sudo bash install-lab-pool.sh"
    trap - ERR; as python3 $APP/lab_try.py $LEDGER "$TRY" --lang "$LNG"; exit $?;;
  remove)
    if [[ -f $ST/token ]]; then pool destroy-all || fail "Not every machine could be destroyed. Look at https://cloud.digitalocean.com/droplets of the lab team, then run this again."; fi
    systemctl disable --now procurator-xlab-pool.service procurator-xlab-sweep.timer 2>/dev/null || true
    rm -f /etc/systemd/system/procurator-xlab-pool.service /etc/systemd/system/procurator-xlab-sweep.service /etc/systemd/system/procurator-xlab-sweep.timer
    systemctl daemon-reload; rm -rf $APP; rm -f $ST/token
    say "Removed. The records stay in $ST. Delete the token in the lab team too: https://cloud.digitalocean.com/account/api/tokens"; exit 0;;
esac

say "1/5 The program and its user"
python3 -c 'import sys; sys.exit(sys.version_info < (3, 10))' || fail "Python 3.10 or newer is needed."
command -v git >/dev/null || fail "git is needed: apt-get install -y git"
command -v ssh >/dev/null && command -v ssh-keygen >/dev/null || fail "openssh-client is needed: apt-get install -y openssh-client"
id $U >/dev/null 2>&1 || useradd --system --home-dir $ST --shell /usr/sbin/nologin --user-group $U
install -d -m 755 $APP $APP/lab_guest $APP/lab_cart $APP/lab_fixtures $APP/lab_fixtures/cart
install -d -m 700 -o $U -g $U $ST; chown -R $U:$U $ST
for f in lab_pool_do.py lab_image.py lab_service.py lab_guest/guest.py lab_cart/replay.py lab_cart/scenarios.py lab_cart/server.py \
         lab_try.py lab_plan.py lab_archive.py lab_grade.py lab_cart/LAB.md lab_cart/catalog.json lab_cart/graders.json \
         lab_fixtures/cart/faulty.py lab_fixtures/cart/fixed.py lab_fixtures/cart/overfit.py; do
  [[ -f $HERE/integrations/web/$f ]] || fail "$f is missing. Run this from a clone of procurator-x."
  install -m 644 "$HERE/integrations/web/$f" $APP/$f
done
if [[ -n "${PROCURATOR_LAB_API:-}" && ! -f $ST/pool.json ]]; then   # the tests' stand-in for DigitalOcean
  printf '{"api": "%s"}\n' "$PROCURATOR_LAB_API" > $ST/pool.json; chown $U:$U $ST/pool.json; chmod 600 $ST/pool.json
fi

say "2/5 The token"
if [[ $ASK -eq 1 || ! -s $ST/token ]]; then
  if [[ -n "${PROCURATOR_LAB_TOKEN_FILE:-}" ]]; then T="$(cat "$PROCURATOR_LAB_TOKEN_FILE")"
  else
    say "  In DigitalOcean: a new team for labs only, then API, Generate New Token, Full Access."
    read -rsp "  Paste the token (it does not show) and press Enter: " T; echo
  fi
  T="$(printf '%s' "$T" | tr -d '[:space:]')"
  [[ $T =~ ^dop_v1_[0-9a-f]{16,}$ ]] || fail "That is not a DigitalOcean token (they begin with dop_v1_). Nothing was kept."
  ( umask 077; printf '%s' "$T" > $ST/token ); chown $U:$U $ST/token; unset T
fi
say "  kept in $ST/token, for the user $U only"

say "3/5 The key, the firewall and the machine size"
pool setup --region "$REGION" ${CIP:+--controller-ip "$CIP"} $OVER | sed 's/^/  /'

say "4/5 The lab image (one machine for about 5 minutes; a later run with the same files skips this)"
systemctl stop procurator-xlab-pool.service 2>/dev/null || true
pool build-image | sed 's/^/  /'

say "5/5 The services"
cat > /etc/systemd/system/procurator-xlab-pool.service <<EOF
[Unit]
Description=PROCURATOR-X lab pool (DigitalOcean)
After=network-online.target
Wants=network-online.target
[Service]
User=$U
Group=$U
Environment=PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
ExecStart=/usr/bin/python3 $APP/lab_pool_do.py --state $ST serve --socket $SOCK
RuntimeDirectory=procurator-xlab
RuntimeDirectoryMode=0750
Restart=always
RestartSec=5
NoNewPrivileges=yes
PrivateTmp=yes
ProtectSystem=strict
ProtectHome=yes
ReadWritePaths=$ST
[Install]
WantedBy=multi-user.target
EOF
cat > /etc/systemd/system/procurator-xlab-sweep.service <<EOF
[Unit]
Description=PROCURATOR-X lab sweeper: ends labs that expired or were left behind
[Service]
Type=oneshot
User=$U
Group=$U
Environment=PROCURATOR_LAB_POOL_SOCKET=$SOCK PROCURATOR_LAB_POOL_NAME=digitalocean PROCURATOR_LAB_POOL_PAID=1 PYTHONDONTWRITEBYTECODE=1
ExecStart=/usr/bin/python3 $APP/lab_service.py $LEDGER sweep
EOF
cat > /etc/systemd/system/procurator-xlab-sweep.timer <<EOF
[Unit]
Description=PROCURATOR-X lab sweeper, every five minutes
[Timer]
OnBootSec=3min
OnUnitActiveSec=5min
[Install]
WantedBy=timers.target
EOF
systemctl daemon-reload
systemctl enable --now procurator-xlab-pool.service >/dev/null 2>&1
systemctl restart procurator-xlab-pool.service
answers() { python3 -c 'import socket, sys; s = socket.socket(socket.AF_UNIX); s.settimeout(3); s.connect(sys.argv[1]); s.close()' "$SOCK" 2>/dev/null; }
for _ in $(seq 100); do answers && break; sleep 0.2; done               # the pool itself, not only its socket's name
answers || { journalctl -u procurator-xlab-pool -n 15 --no-pager -o cat >&2; fail "The pool did not start."; }
systemctl enable --now procurator-xlab-sweep.timer >/dev/null 2>&1
say "  the pool answers; the sweeper runs every five minutes"
smoke
pool cost | sed 's/^/  spent: /'
say "READY. Labs can be leased from this machine. See one work: sudo bash install-lab-pool.sh --try     What is open: --status"
