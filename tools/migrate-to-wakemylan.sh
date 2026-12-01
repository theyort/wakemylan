#!/usr/bin/env bash
# Migration wol-watchdog -> WakeMyLAN :
#   ~/wol-watchdog  ->  ~/wakemylan   (un lien ~/wol-watchdog est laissé pour les anciens chemins)
#   service wol-watchdog  ->  wakemylan
#   data/wol-watchdog.db  ->  data/wakemylan.db   (fait par l'application au démarrage)
#
# Usage :  bash tools/migrate-to-wakemylan.sh --dry-run   (affiche seulement)
#          bash tools/migrate-to-wakemylan.sh             (exécute ; demande le mot de passe sudo)
set -euo pipefail

DRY=0
[ "${1:-}" = "--dry-run" ] && DRY=1
run() { echo "  \$ $*"; [ "$DRY" = 1 ] || "$@"; }

OLD="$(cd "$(dirname "$0")/.." && pwd -P)"
PARENT="$(dirname "$OLD")"
NEW="$PARENT/wakemylan"
LINK="$PARENT/wol-watchdog"

if [ "$(id -u)" = 0 ]; then
  echo "À lancer avec votre compte (pas en root) : le script appelle sudo lui-même." >&2; exit 1
fi
if [ "$OLD" = "$NEW" ]; then
  echo "Déjà migré : le projet est dans $NEW."
  echo "Pour (ré)installer le service : bash $NEW/deploy/install.sh"; exit 0
fi
if [ -e "$NEW" ]; then
  echo "Abandon : $NEW existe déjà." >&2; exit 1
fi

echo "WakeMyLAN — migration$([ "$DRY" = 1 ] && echo ' (simulation, rien n est modifié)')"
echo "  dossier : $OLD -> $NEW"
echo

[ "$DRY" = 1 ] || sudo -v                     # demande le mot de passe maintenant, une seule fois

echo "1. Arrêt de l'ancien service"
run sudo systemctl stop wol-watchdog

echo "2. Déplacement du dossier et lien de compatibilité"
run mv "$OLD" "$NEW"
run ln -s "$NEW" "$LINK"

rollback() {
  echo
  echo "⚠ L'installation a échoué : retour à l'ancien service." >&2
  sudo systemctl daemon-reload || true
  sudo systemctl start wol-watchdog || true    # il fonctionne toujours via le lien $LINK
  echo "  L'ancien service tourne de nouveau. Dossier : $NEW (lien $LINK)." >&2
  exit 1
}

echo "3. Installation du service wakemylan (retire l'ancien service)"
if [ "$DRY" = 1 ]; then
  echo "  \$ bash $NEW/deploy/install.sh"
else
  trap rollback ERR
  bash "$NEW/deploy/install.sh"
  trap - ERR
fi

echo "4. Mémoire de Claude Code pour le nouveau dossier"
SRC="$HOME/.claude/projects/$(echo "$OLD" | tr '/' '-')"
DST="$HOME/.claude/projects/$(echo "$NEW" | tr '/' '-')"
if [ -d "$SRC/memory" ]; then
  run mkdir -p "$DST"
  run cp -rn "$SRC/memory" "$DST/"
else
  echo "  (aucune mémoire à copier)"
fi

echo "5. Vérification"
if [ "$DRY" = 1 ]; then
  echo "  \$ curl http://127.0.0.1:8088/api/auth/state"
else
  for _ in $(seq 1 20); do
    if V=$(curl -fsS http://127.0.0.1:8088/api/auth/state 2>/dev/null); then
      echo "  ✓ WakeMyLAN répond : $V"
      systemctl is-active --quiet wakemylan && echo "  ✓ service wakemylan actif"
      [ -f "$NEW/data/wakemylan.db" ] && echo "  ✓ base renommée : data/wakemylan.db"
      echo
      echo "Terminé. Ouvrez désormais Claude Code dans $NEW."
      exit 0
    fi
    sleep 1
  done
  echo "  ⚠ Le service ne répond pas : journalctl -u wakemylan -n 50" >&2
  exit 1
fi
