#!/usr/bin/env bash
# Installe (ou met à jour) WakeMyLAN en service systemd « wakemylan ».
# Retire l'ancien service « wol-watchdog » s'il existe encore.
set -euo pipefail

DIR="$(cd "$(dirname "$0")/.." && pwd -P)"
USER_NAME="$(id -un)"
GROUP_NAME="$(id -gn "$USER_NAME")"
UNIT=/etc/systemd/system/wakemylan.service
LEGACY_UNIT=/etc/systemd/system/wol-watchdog.service

# réglage effectif du service : celui du fichier complémentaire (systemctl edit), sinon la valeur par défaut
setting() {
  local v
  v=$(systemctl show -p Environment --value wakemylan 2>/dev/null | xargs -r -n1 printf '%s\n' 2>/dev/null | sed -n "s|^$1=||p" | tail -n 1) || true
  printf '%s' "${v:-$2}"
}
# adresse où l'interface répond depuis cette machine
local_url() {
  local host; host=$(setting WAKEMYLAN_HOST 0.0.0.0)
  case "$host" in 0.0.0.0|::) host=127.0.0.1 ;; *:*) host="[$host]" ;; esac
  printf 'http://%s:%s' "$host" "$(setting WAKEMYLAN_PORT 8088)"
}
DATA="$(setting WAKEMYLAN_DATA_DIR "$DIR/data")"
case "$DATA" in /*) ;; *) DATA="$DIR/$DATA" ;; esac

# compte utilisateur obligatoire : en root, l'environnement Python appartiendrait à root et le service
# pourrait tourner en root
if [ "$(id -u)" = 0 ]; then
  echo "Lancez ce script avec votre compte utilisateur, sans sudo :  bash $DIR/deploy/install.sh" >&2
  echo "Il demandera lui-même le mot de passe sudo quand il en a besoin." >&2
  exit 1
fi
missing=()
for c in curl:curl ip:iproute2 sudo:sudo; do command -v "${c%%:*}" >/dev/null || missing+=("${c#*:}"); done
python3 -c 'import venv, ensurepip' 2>/dev/null || missing+=(python3 python3-venv)
if [ ${#missing[@]} -gt 0 ]; then
  echo "Paquets manquants. Installez-les, puis relancez :  sudo apt install -y ${missing[*]}" >&2
  exit 1
fi
if ! python3 -c 'import sys; sys.exit(sys.version_info < (3, 11))'; then
  echo "Python 3.11 ou plus récent est nécessaire (version trouvée : $(python3 -V))." >&2; exit 1
fi
if [ -n "$(find "$DIR/.venv" "$DATA" ! -user "$USER_NAME" -print -quit 2>/dev/null)" ]; then
  echo "Des fichiers appartiennent à un autre compte (installation précédente avec sudo ?). Corrigez, puis relancez :" >&2
  echo "  sudo chown -R $USER_NAME:$GROUP_NAME $DIR$([ "$DATA" = "$DIR/data" ] || echo " $DATA")" >&2
  exit 1
fi

echo "→ Environnement Python"
[ -x "$DIR/.venv/bin/python" ] || python3 -m venv "$DIR/.venv"
# versions exactes et testées (constraints.txt) : une mise à jour ne tire jamais une version inconnue
"$DIR/.venv/bin/python" -m pip install -q -r "$DIR/requirements.txt" -c "$DIR/constraints.txt"

echo "→ Base des fabricants (OUI IEEE)"
mkdir -p "$DATA"
if [ ! -s "$DATA/oui.csv" ] || [ -n "$(find "$DATA/oui.csv" -mtime +30)" ]; then
  curl -sSfL -o "$DATA/oui.csv.tmp" https://standards-oui.ieee.org/oui/oui.csv \
    && mv "$DATA/oui.csv.tmp" "$DATA/oui.csv" || echo "  (téléchargement impossible, on garde l'ancienne base)"
fi
chown -R "$USER_NAME:$GROUP_NAME" "$DATA"
chmod 700 "$DATA"                                        # mots de passe hachés, secrets MFA, jetons
find "$DATA" -maxdepth 2 -type f -name "*.db*" -exec chmod 600 {} +

# copie de la base avant la mise à jour (les migrations de la nouvelle version sont irréversibles)
if [ -s "$DATA/wakemylan.db" ]; then
  echo "→ Copie de la base avant mise à jour"
  mkdir -p "$DATA/backups"
  "$DIR/.venv/bin/python" - "$DATA/wakemylan.db" "$DATA/backups/avant-maj-$(date +%Y%m%d-%H%M%S).db" <<'PY' \
    || echo "  (copie impossible, mise à jour poursuivie)"
import sqlite3, sys
src = sqlite3.connect(f"file:{sys.argv[1]}?mode=ro", uri=True); dst = sqlite3.connect(sys.argv[2])
src.backup(dst); dst.close(); src.close()
PY
  # on garde les 3 dernières copies « avant mise à jour »
  ls -1t "$DATA"/backups/avant-maj-*.db 2>/dev/null | tail -n +4 | xargs -r -d '\n' rm -f
  chown -R "$USER_NAME:$GROUP_NAME" "$DATA/backups"; chmod 600 "$DATA"/backups/*.db 2>/dev/null || true
elif [ -f "$UNIT" ]; then
  echo "⚠ Aucune base trouvée dans $DATA : pas de copie avant cette mise à jour." >&2
fi

echo "→ Service systemd wakemylan"
# l'unité en place est gardée : si la nouvelle ne démarre pas, on la remet automatiquement
[ -f "$UNIT" ] && sudo cp "$UNIT" "$UNIT.bak"
sed -e "s|@DIR@|$DIR|g" -e "s|@USER@|$USER_NAME|g" -e "s|@GROUP@|$GROUP_NAME|g" "$DIR/deploy/wakemylan.service" | sudo tee "$UNIT" >/dev/null
sudo systemctl daemon-reload
# l'ancien service occupe le port : on l'arrête, mais on ne le retire qu'une fois le nouveau démarré
[ -f "$LEGACY_UNIT" ] && sudo systemctl stop wol-watchdog || true
sudo systemctl enable wakemylan
sudo systemctl restart wakemylan
# démarrage vérifié par l'interface elle-même (migrations comprises), jusqu'à 60 s
ok=0
URL=$(local_url)
for _ in $(seq 1 30); do
  sleep 2
  if curl -fsS -o /dev/null --max-time 3 "$URL/api/auth/state" 2>/dev/null; then ok=1; break; fi
  systemctl is-active --quiet wakemylan || break
done
if [ "$ok" != 1 ]; then
  echo "⚠ Le service wakemylan ne répond pas sur $URL avec la nouvelle configuration : journalctl -u wakemylan -n 50" >&2
  if [ -f "$UNIT.bak" ]; then
    echo "  → retour à la configuration précédente" >&2
    sudo mv "$UNIT.bak" "$UNIT"
    sudo systemctl daemon-reload
    sudo systemctl restart wakemylan
  fi
  echo "  Une copie de la base d'avant la mise à jour se trouve dans $DATA/backups/avant-maj-*.db" >&2
  exit 1
fi
sudo rm -f "$UNIT.bak"

if [ -f "$LEGACY_UNIT" ]; then
  echo "→ Retrait de l'ancien service wol-watchdog"
  sudo systemctl disable wol-watchdog || true
  sudo rm -f "$LEGACY_UNIT"
  sudo systemctl daemon-reload
fi

# écoute sur toutes les adresses : on affiche celle du réseau local
case "$URL" in http://127.0.0.1:*) URL="http://$(hostname -I | awk '{print $1}'):${URL##*:}" ;; esac
echo "✓ WakeMyLAN : $URL"
