#!/usr/bin/env bash
# Installe (ou met à jour) WakeMyLAN en service systemd « wakemylan ».
# Retire l'ancien service « wol-watchdog » s'il existe encore.
set -euo pipefail

DIR="$(cd "$(dirname "$0")/.." && pwd -P)"
USER_NAME="${SUDO_USER:-$(id -un)}"
GROUP_NAME="$(id -gn "$USER_NAME")"
UNIT=/etc/systemd/system/wakemylan.service
LEGACY_UNIT=/etc/systemd/system/wol-watchdog.service

echo "→ Environnement Python"
[ -x "$DIR/.venv/bin/python" ] || python3 -m venv "$DIR/.venv"
# versions exactes et testées (constraints.txt) : une mise à jour ne tire jamais une version inconnue
"$DIR/.venv/bin/python" -m pip install -q -r "$DIR/requirements.txt" -c "$DIR/constraints.txt"

echo "→ Base des fabricants (OUI IEEE)"
mkdir -p "$DIR/data"
if [ ! -s "$DIR/data/oui.csv" ] || [ -n "$(find "$DIR/data/oui.csv" -mtime +30)" ]; then
  curl -sSfL -o "$DIR/data/oui.csv.tmp" https://standards-oui.ieee.org/oui/oui.csv \
    && mv "$DIR/data/oui.csv.tmp" "$DIR/data/oui.csv" || echo "  (téléchargement impossible, on garde l'ancienne base)"
fi
chown -R "$USER_NAME:$GROUP_NAME" "$DIR/data"
chmod 700 "$DIR/data"                                    # mots de passe hachés, secrets MFA, jetons
find "$DIR/data" -maxdepth 2 -type f -name "*.db*" -exec chmod 600 {} +

# copie de la base avant la mise à jour (les migrations de la nouvelle version sont irréversibles)
if [ -s "$DIR/data/wakemylan.db" ]; then
  echo "→ Copie de la base avant mise à jour"
  mkdir -p "$DIR/data/backups"
  "$DIR/.venv/bin/python" - "$DIR/data/wakemylan.db" "$DIR/data/backups/avant-maj-$(date +%Y%m%d-%H%M%S).db" <<'PY' \
    || echo "  (copie impossible, mise à jour poursuivie)"
import sqlite3, sys
src = sqlite3.connect(f"file:{sys.argv[1]}?mode=ro", uri=True); dst = sqlite3.connect(sys.argv[2])
src.backup(dst); dst.close(); src.close()
PY
  # on garde les 3 dernières copies « avant mise à jour »
  ls -1t "$DIR"/data/backups/avant-maj-*.db 2>/dev/null | tail -n +4 | xargs -r rm -f
  chown -R "$USER_NAME:$GROUP_NAME" "$DIR/data/backups"; chmod 600 "$DIR"/data/backups/*.db 2>/dev/null || true
fi

echo "→ Service systemd wakemylan"
# l'unité en place est gardée : si la nouvelle ne démarre pas, on la remet automatiquement
[ -f "$UNIT" ] && sudo cp "$UNIT" "$UNIT.bak"
sed -e "s|@DIR@|$DIR|g" -e "s|@USER@|$USER_NAME|g" "$DIR/deploy/wakemylan.service" | sudo tee "$UNIT" >/dev/null
sudo systemctl daemon-reload
# l'ancien service occupe le port : on l'arrête, mais on ne le retire qu'une fois le nouveau démarré
[ -f "$LEGACY_UNIT" ] && sudo systemctl stop wol-watchdog || true
sudo systemctl enable wakemylan
sudo systemctl restart wakemylan
# démarrage vérifié par l'interface elle-même (migrations comprises), jusqu'à 60 s
ok=0
for _ in $(seq 1 30); do
  sleep 2
  if curl -fsS -o /dev/null --max-time 3 http://127.0.0.1:8088/api/auth/state 2>/dev/null; then ok=1; break; fi
  systemctl is-active --quiet wakemylan || break
done
if [ "$ok" != 1 ]; then
  echo "⚠ Le service wakemylan ne démarre pas avec la nouvelle configuration : journalctl -u wakemylan -n 50" >&2
  if [ -f "$UNIT.bak" ]; then
    echo "  → retour à la configuration précédente" >&2
    sudo mv "$UNIT.bak" "$UNIT"
    sudo systemctl daemon-reload
    sudo systemctl restart wakemylan
  fi
  echo "  Une copie de la base d'avant la mise à jour se trouve dans data/backups/avant-maj-*.db" >&2
  exit 1
fi
sudo rm -f "$UNIT.bak"

if [ -f "$LEGACY_UNIT" ]; then
  echo "→ Retrait de l'ancien service wol-watchdog"
  sudo systemctl disable wol-watchdog || true
  sudo rm -f "$LEGACY_UNIT"
  sudo systemctl daemon-reload
fi

IP=$(hostname -I | awk '{print $1}')
echo "✓ WakeMyLAN : http://$IP:8088"
