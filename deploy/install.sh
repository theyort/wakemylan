#!/usr/bin/env bash
# Installe (ou met à jour) WakeMyLAN en service systemd « wakemylan ».
# Retire l'ancien service « wol-watchdog » s'il existe encore.
set -euo pipefail

DIR="$(cd "$(dirname "$0")/.." && pwd -P)"
USER_NAME="${SUDO_USER:-$(id -un)}"
UNIT=/etc/systemd/system/wakemylan.service
LEGACY_UNIT=/etc/systemd/system/wol-watchdog.service

echo "→ Environnement Python"
[ -x "$DIR/.venv/bin/python" ] || python3 -m venv "$DIR/.venv"
"$DIR/.venv/bin/python" -m pip install -q --upgrade -r "$DIR/requirements.txt"

echo "→ Base des fabricants (OUI IEEE)"
mkdir -p "$DIR/data"
if [ ! -s "$DIR/data/oui.csv" ] || [ -n "$(find "$DIR/data/oui.csv" -mtime +30)" ]; then
  curl -sSfL -o "$DIR/data/oui.csv.tmp" https://standards-oui.ieee.org/oui/oui.csv \
    && mv "$DIR/data/oui.csv.tmp" "$DIR/data/oui.csv" || echo "  (téléchargement impossible, on garde l'ancienne base)"
fi
chown -R "$USER_NAME:$USER_NAME" "$DIR/data"
chmod 700 "$DIR/data"                                    # mots de passe hachés, secrets MFA, jetons
find "$DIR/data" -maxdepth 2 -type f -name "*.db*" -exec chmod 600 {} +

echo "→ Service systemd wakemylan"
# l'unité en place est gardée : si la nouvelle ne démarre pas, on la remet automatiquement
[ -f "$UNIT" ] && sudo cp "$UNIT" "$UNIT.bak"
sed -e "s|@DIR@|$DIR|g" -e "s|@USER@|$USER_NAME|g" "$DIR/deploy/wakemylan.service" | sudo tee "$UNIT" >/dev/null
sudo systemctl daemon-reload
# l'ancien service occupe le port : on l'arrête, mais on ne le retire qu'une fois le nouveau démarré
[ -f "$LEGACY_UNIT" ] && sudo systemctl stop wol-watchdog || true
sudo systemctl enable wakemylan
sudo systemctl restart wakemylan
sleep 3
if ! systemctl is-active --quiet wakemylan; then
  echo "⚠ Le service wakemylan ne démarre pas avec la nouvelle configuration : journalctl -u wakemylan -n 50" >&2
  if [ -f "$UNIT.bak" ]; then
    echo "  → retour à la configuration précédente" >&2
    sudo mv "$UNIT.bak" "$UNIT"
    sudo systemctl daemon-reload
    sudo systemctl restart wakemylan
  fi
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
