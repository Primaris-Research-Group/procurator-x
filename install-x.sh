#!/usr/bin/env bash
# PROCURATOR-X add-on installer. Lays PROCURATOR-X over an installed PROCURATOR that accepts it.
#
#   sudo bash install-x.sh            install or update, from a checkout of this repository, on the PROCURATOR box
#   sudo bash install-x.sh --undo     put back what the last install changed (the files it replaced, and none it added)
#   sudo bash install-x.sh --remove   take PROCURATOR-X off this box (PROCURATOR itself stays as it is)
#
# What it does:
#   1. checks that PROCURATOR is installed (/etc/procurator/instance.env) and asks that PROCURATOR whether it takes this
#      add-on: core decides, from the releases the add-on names and the layer interface it was written for
#      (python3 integrations/web/addons.py accepts ...). Nothing is copied when the answer is no;
#   2. saves every file it is about to replace, and the list of files it adds, under
#      /var/lib/procurator/addon-backups/x-<time>/ (that is what --undo uses);
#   3. copies every file integrations/web/addons/x.json lists into the install directory (nothing else is touched);
#   4. re-runs the PROCURATOR installer in place, with the box's own domain and timezone: it finds the add-on, writes
#      EDITION=x, regenerates the add-on list and the connector policy, checks them, and restarts the services.
# It never asks for or prints a secret. The builder worker for your Mac or PC is set up separately (README).
set -euo pipefail
# 0.3.2: every message is written twice, English then Spanish, and the one for this server's language is shown. The language is the
# one PROCURATOR already has (nobody is asked twice): /run/procurator-web/language, else PROCURATOR_LANGUAGE in instance.env.
INSTANCE="${PROCURATOR_INSTANCE_ENV:-/etc/procurator/instance.env}"
XLANG="$(head -c 8 "${PROCURATOR_LANG_FILE:-/run/procurator-web/language}" 2>/dev/null | tr -dc 'a-z' || true)"
[[ -n "$XLANG" ]] || XLANG="$(grep '^PROCURATOR_LANGUAGE=' "$INSTANCE" 2>/dev/null | cut -d= -f2- || true)"
pick() { if [[ "$XLANG" == es && -n "${2:-}" ]]; then printf '%s' "$2"; else printf '%s' "$1"; fi; }
# 0.3.3: the top of the window: PROCURATOR-X's wordmark (the X in red, as in its logo) and, under it in amber, what this window does.
# Colour only in a terminal.
brand() {
  local b='' x='' a='' r=''
  if [[ -t 1 && -z "${NO_COLOR:-}" ]]; then b=$'\033[1m'; x=$'\033[1;38;5;203m'; a=$'\033[38;5;214m'; r=$'\033[0m'; fi
  printf '\n  %sPROCURATOR-%s%sX%s\n  %s%s%s\n\n' "$b" "$r" "$x" "$r" "$a" "$(pick "$@")" "$r"
}
say()  { printf '\033[1;38;5;214m==>\033[0m %s\n' "$(pick "$@")"; }
fail() { printf '\033[1;31m%s\033[0m %s\n' "$(pick STOP: ALTO:)" "$(pick "$@")" >&2; exit 1; }

MODE=install
case "${1:-}" in
  "") ;;
  --undo) MODE=undo ;;
  --remove) MODE=remove ;;
  -h|--help) sed -n '2,17p' "$0"; exit 0 ;;
  *) fail "Unknown option $1 (use --undo or --remove, or nothing to install)." \
  "Opción desconocida: $1 (use --undo o --remove, o nada para instalar)." ;;
esac

case "$MODE" in
  install) brand "Add-on setup" "Instalación del complemento";;
  undo) brand "Undo the last install" "Deshacer la última instalación";;
  remove) brand "Remove the add-on" "Quitar el complemento";;
esac
HERE="$(cd "$(dirname "$0")" && pwd)"
BACKUPS="${PROCURATOR_ADDON_BACKUPS:-/var/lib/procurator/addon-backups}"
[[ $EUID -eq 0 || -n "${PROCURATOR_INSTALL_X_TEST:-}" ]] || fail "Run as root (sudo)." \
  "Ejecútelo como root (sudo)."
[[ -f "$INSTANCE" ]] || fail "PROCURATOR is not installed on this box. Install it first (bin/install.sh in the procurator-core repository), then run this again." \
  "PROCURATOR no está instalado en este servidor. Instálelo primero (bin/install.sh, del repositorio procurator-core) y ejecute esto de nuevo."
get() { grep "^$1=" "$INSTANCE" | cut -d= -f2- || true; }
DEST="$(get INSTALL_DIR)"; DOMAIN="$(get DOMAIN)"; TZ_NAME="$(get TIMEZONE)"
[[ -n "$DEST" && -f "$DEST/integrations/web-plugin/package.json" ]] || fail "Cannot find the PROCURATOR install directory (INSTALL_DIR in $INSTANCE)." \
  "No se encuentra la carpeta de instalación de PROCURATOR (INSTALL_DIR en $INSTANCE)."

restart() {
  if [[ -n "${PROCURATOR_INSTALL_X_TEST:-}" ]]; then echo "  (test: the PROCURATOR installer would run here)"; return 0; fi
  local args=(--local)
  [[ -n "$DOMAIN" ]] && args+=(--domain "$DOMAIN")
  [[ -n "$TZ_NAME" ]] && args+=(--timezone "$TZ_NAME")
  bash "$DEST/bin/install.sh" "${args[@]}"
}

# The PROCURATOR installer declares an add-on's tools in the plugin's tool contracts (addons.py generate) and never takes a name
# out again. Once the X files are gone, X's names come out too, so --undo and --remove leave openclaw.plugin.json as the release
# has it (0.3.1: the install gate found it different after --undo). An X that is still installed (--undo of an update, 0.4.0) keeps
# its own names; a name the release itself declares is never taken out; the file is written in the generator's own format, in place.
forget_x_tools() {
  python3 - "$HERE" "$DEST" <<'PY'
import json, os, subprocess, sys
here, dest = sys.argv[1:3]
def x_tools(root):
    out = set()
    try:
        m = json.load(open(os.path.join(root, 'integrations/web/addons/x.json')))
    except (OSError, ValueError):
        return out
    for c in m.get('connectors') or []:
        try:
            out |= set(json.load(open(os.path.join(root, 'integrations/web/connectors', c)))['tools'])
        except (OSError, ValueError, KeyError, TypeError):
            pass
    return out
names = x_tools(here) - x_tools(dest)
try:
    shown = subprocess.run(['git', '-C', dest, 'show', 'HEAD:integrations/web-plugin/openclaw.plugin.json'], capture_output=True, text=True, check=True).stdout
    names -= set(json.loads(shown).get('contracts', {}).get('tools') or [])
except Exception:
    pass
path = os.path.join(dest, 'integrations/web-plugin/openclaw.plugin.json')
man = json.load(open(path, encoding='utf-8'))
tools = (man.get('contracts') or {}).get('tools')
if not isinstance(tools, list) or not names & set(tools):
    sys.exit(0)
gone = sorted(names & set(tools))
man['contracts']['tools'] = [t for t in tools if t not in names]
with open(path, 'w', encoding='utf-8') as f:
    f.write(json.dumps(man, indent=1, ensure_ascii=False) + '\n')
print('  %d PROCURATOR-X tool names out of the tool contracts (%s)' % (len(gone), ', '.join(gone)))
PY
}

# v0.4.0 (MA-03): PROCURATOR-X brings its own conversation and one per Master Run, sharing context with the owner's chat. On a
# PROCURATOR that has them (Core's features.py lists conversations and shared_recall as built), installing X switches both
# on; --remove, and --undo back to no X or to an X without conversations (0.3.x), switch them off again (the conversations stay
# stored). An older PROCURATOR: nothing to switch.
x_has_conversations() {
  python3 -c 'import json, sys; sys.exit(0 if json.load(open(sys.argv[1])).get("conversation_roles") else 1)' "$DEST/integrations/web/addons/x.json" 2>/dev/null
}
x_conversations() {
  local f="$DEST/integrations/web/features.py" want="$1" built
  [[ -f "$f" ]] || return 0
  built="$(python3 "$f" list 2>/dev/null || true)"
  grep -Eq '^conversations +(on|off) ' <<<"$built" && grep -Eq '^shared_recall +(on|off) ' <<<"$built" || return 0
  if [[ "$want" == on ]]; then
    python3 "$f" on conversations >/dev/null && python3 "$f" on shared_recall >/dev/null \
      && echo "  $(pick "conversations on: talk to PROCURATOR-X with /x in Telegram; it shares decisions with your chat" \
        "conversaciones activadas: hable con PROCURATOR-X con /x en Telegram; comparte las decisiones con su chat")" \
      || echo "  $(pick "(conversations could not be switched on: sudo procurator features on conversations, then on shared_recall)" \
        "(no se pudieron activar las conversaciones: sudo procurator features on conversations, y después on shared_recall)")"
  else
    # 0.4.0 (Dec 22): a switch that cannot be turned off must not stop --undo or --remove half way (set -e ended the script here,
    # after the files were gone and before the restart; the test met it as an ordinary user, where features.py asks for root).
    # features.py also refuses to turn a switch off while another one needs it (the progress email, the run controls), so whatever
    # is on goes off in the reverse of the order it lists them: what needs first, then what is needed.
    local off_ok=1 name
    for name in $(awk '$2 == "on" && $1 != "shared_recall" && $1 != "conversations" {print $1}' <<<"$built" | tac) shared_recall conversations; do
      python3 "$f" off "$name" >/dev/null 2>&1 || off_ok=0
    done
    if [[ $off_ok -eq 1 ]]; then
      echo "  $(pick "conversations off (what they stored stays on the server)" \
        "conversaciones desactivadas (lo que guardaron sigue en el servidor)")"
    else
      echo "  $(pick "(conversations could not be switched off: sudo procurator features off shared_recall, then off conversations; sudo procurator features lists any other that needs them)" \
        "(no se pudieron desactivar las conversaciones: sudo procurator features off shared_recall, y después off conversations; sudo procurator features muestra si otra las necesita)")"
    fi
  fi
}

if [[ "$MODE" == undo ]]; then
  last="$(ls -1d "$BACKUPS"/x-* 2>/dev/null | grep -v '\.undone$' | sort | tail -1 || true)"
  [[ -n "$last" && -f "$last/added.txt" ]] || fail "No PROCURATOR-X install to undo on this box ($BACKUPS)." \
  "No hay ninguna instalación de PROCURATOR-X que deshacer en este servidor ($BACKUPS)."
  say "Putting back what the install of $(basename "$last") changed" \
  "Deshaciendo lo que cambió la instalación $(basename "$last")"
  python3 - "$last" "$DEST" <<'PY'
import os, shutil, sys
saved, dest = sys.argv[1:3]
added = [l.strip() for l in open(os.path.join(saved, 'added.txt')) if l.strip()]
for f in added:                                     # files that install added: gone again
    p = os.path.join(dest, f)
    if os.path.isfile(p):
        os.remove(p)
n = 0
for root, _, files in os.walk(os.path.join(saved, 'files')):  # files that install replaced: as they were
    for name in files:
        src = os.path.join(root, name)
        rel = os.path.relpath(src, os.path.join(saved, 'files'))
        os.makedirs(os.path.dirname(os.path.join(dest, rel)), exist_ok=True)
        shutil.copy2(src, os.path.join(dest, rel)); n += 1
print('  %d removed, %d put back' % (len(added), n))
PY
  mv "$last" "$last.undone"
  forget_x_tools
  x_has_conversations || x_conversations off
  restart
  say "Undone. PROCURATOR runs as it did before that install." \
  "Deshecho. PROCURATOR funciona como antes de esa instalación."
  exit 0
fi

if [[ "$MODE" == remove ]]; then
  [[ -f "$DEST/integrations/web/addons/x.json" ]] || fail "PROCURATOR-X is not installed on this box." \
  "PROCURATOR-X no está instalado en este servidor."
  say "Taking PROCURATOR-X off this box" \
  "Quitando PROCURATOR-X de este servidor"
  python3 - "$DEST" <<'PY'
import json, os, sys
dest = sys.argv[1]
m = json.load(open(os.path.join(dest, 'integrations/web/addons/x.json')))
gone = 0
for f in m['files']:
    p = os.path.join(dest, f)
    if os.path.isfile(p):
        os.remove(p); gone += 1
print('  %d files removed' % gone)
PY
  forget_x_tools
  x_conversations off
  restart
  say "PROCURATOR-X is off this box. Builds you ran stay in their pull requests; builders on your machines can be uninstalled there." \
  "PROCURATOR-X ya no está en este servidor. Los builds que ejecutó siguen en sus pull requests; las máquinas de builds se desinstalan en cada computadora."
  exit 0
fi

[[ -f "$HERE/integrations/web/addons/x.json" ]] || fail "Run this from a checkout of the procurator-x repository." \
  "Ejecute esto desde una copia del repositorio procurator-x."
[[ -f "$DEST/integrations/web/addons.py" ]] || fail "This PROCURATOR has no add-on support. Upgrade it first." \
  "Este PROCURATOR no admite complementos. Actualícelo primero."
rc=0; answer="$(python3 "$DEST/integrations/web/addons.py" accepts "$HERE/integrations/web/addons/x.json" 2>&1)" || rc=$?
[[ $rc -ne 2 ]] || fail "This PROCURATOR is too old to check add-ons (its addons.py has no 'accepts'). Upgrade it first." \
  "Este PROCURATOR es demasiado antiguo para comprobar complementos (su addons.py no tiene 'accepts'). Actualícelo primero."
[[ $rc -eq 0 ]] || fail "$answer"
echo "  $answer"

STAMP="$(date -u +%Y%m%d-%H%M%S-%N)"   # two installs in one second keep two backups
SAVE="$BACKUPS/x-$STAMP"
say "Saving what this install replaces in $SAVE" \
  "Guardando lo que esta instalación reemplaza en $SAVE"
mkdir -p "$SAVE/files"; chmod 700 "$BACKUPS" "$SAVE" 2>/dev/null || true
python3 - "$HERE" "$DEST" "$SAVE" <<'PY'
import json, os, shutil, sys
here, dest, save = sys.argv[1:4]
m = json.load(open(os.path.join(here, 'integrations/web/addons/x.json')))
added, kept = [], 0
for f in m['files']:
    if not os.path.isfile(os.path.join(here, f)):
        sys.exit('missing in this checkout: ' + f)
    d = os.path.join(dest, f)
    if os.path.isfile(d):
        os.makedirs(os.path.dirname(os.path.join(save, 'files', f)), exist_ok=True)
        shutil.copy2(d, os.path.join(save, 'files', f)); kept += 1
    else:
        added.append(f)
open(os.path.join(save, 'added.txt'), 'w').write(''.join(f + '\n' for f in added))
print('  %d saved, %d new' % (kept, len(added)))
PY

say "Copying PROCURATOR-X into $DEST" \
  "Copiando PROCURATOR-X en $DEST"
python3 - "$HERE" "$DEST" <<'PY'
import json, os, shutil, sys
here, dest = sys.argv[1:3]
m = json.load(open(os.path.join(here, 'integrations/web/addons/x.json')))
for f in m['files']:
    os.makedirs(os.path.dirname(os.path.join(dest, f)), exist_ok=True)
    shutil.copy2(os.path.join(here, f), os.path.join(dest, f))
print('  %d files' % len(m['files']))
PY

say "Restarting PROCURATOR with the add-on (its installer, in place)" \
  "Reiniciando PROCURATOR con el complemento (con su propio instalador)"
x_conversations on
restart
say "PROCURATOR-X is installed. Next: set up a builder on your Mac or PC (README, 'Builders'). To go back: sudo bash install-x.sh --undo" \
  "PROCURATOR-X está instalado. Siguiente: configure una máquina de builds en su Mac o PC (README, 'Builders'). Para volver atrás: sudo bash install-x.sh --undo"
