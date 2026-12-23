#!/usr/bin/env bash
# Prépare une clé USB pour la copie des sauvegardes de WakeMyLAN (à lancer une seule fois, avec sudo).
#   sudo bash cle-usb.sh               clé détectée automatiquement
#   sudo bash cle-usb.sh /dev/sda1     partition précise (plusieurs clés branchées)
# La clé n'est ni formatée ni effacée. Elle sera montée sur /mnt/wakemylan à chaque branchement et à
# chaque démarrage ; le démarrage n'attend jamais la clé si elle est absente.
set -euo pipefail

WHERE=/mnt/wakemylan
UNIT=/etc/systemd/system/mnt-wakemylan.mount

[ "$(id -u)" = 0 ] || { echo "À lancer avec sudo : sudo bash $0" >&2; exit 1; }

# disques portant le système : jamais proposés (Pi démarré sur un SSD USB)
system_disks=""
for m in / /boot /boot/firmware /usr /var /home; do
  src=$(findmnt -nvo SOURCE "$m" 2>/dev/null || true)
  [ -b "$src" ] && system_disks+=" $(lsblk -srnpo NAME,TYPE "$src" | awk '$2=="disk"{print $1}')"
done

candidates=()
while read -r disk tran; do
  [ "$tran" = usb ] || continue
  case " $(echo $system_disks) " in *" $disk "*) continue ;; esac
  while read -r part; do
    [ -n "$(blkid -o value -s UUID "$part" 2>/dev/null)" ] && candidates+=("$part")
  done < <(lsblk -rnpo NAME "$disk")
done < <(lsblk -drnpo NAME,TRAN)

if [ $# -ge 1 ]; then
  DEV="$1"
  case " ${candidates[*]:-} " in *" $DEV "*) ;; *) echo "$DEV n'est pas une partition de clé USB utilisable." >&2; exit 1 ;; esac
elif [ ${#candidates[@]} = 0 ]; then
  echo "Aucune clé USB formatée n'a été trouvée. Branchez-la, ou formatez-la d'abord (exFAT, FAT32 ou ext4)." >&2; exit 1
elif [ ${#candidates[@]} -gt 1 ]; then
  echo "Plusieurs partitions USB trouvées : relancez avec celle à utiliser." >&2
  lsblk -o NAME,SIZE,FSTYPE,LABEL,MOUNTPOINT "${candidates[@]}" >&2; exit 1
else
  DEV="${candidates[0]}"
fi

FS=$(blkid -o value -s TYPE "$DEV"); ID=$(blkid -o value -s UUID "$DEV")
current=$(findmnt -nvo TARGET -S "$DEV" | head -1 || true)
if [ -n "$current" ] && [ "$current" != "$WHERE" ]; then
  echo "La clé est déjà montée sur $current : démontez-la d'abord (sudo umount $DEV), puis relancez." >&2; exit 1
fi

# compte qui fait tourner WakeMyLAN : celui du service, sinon 1000 (image Docker)
owner=$(systemctl show -p User --value wakemylan 2>/dev/null || true)
OWNER_UID=$(id -u "${owner:-1000}" 2>/dev/null || echo 1000)
OWNER_GID=$(id -g "${owner:-1000}" 2>/dev/null || echo 1000)

case "$FS" in
  vfat|exfat) TYPE=$FS;  OPTS="uid=$OWNER_UID,gid=$OWNER_GID,umask=0077" ;;
  ntfs)       TYPE=ntfs3; OPTS="uid=$OWNER_UID,gid=$OWNER_GID,umask=0077" ;;
  ext2|ext3|ext4|btrfs|xfs|f2fs) TYPE=$FS; OPTS="" ;;
  *) echo "Format « $FS » non pris en charge : utilisez exFAT, FAT32 ou ext4." >&2; exit 1 ;;
esac

if [ -f "$UNIT" ]; then                                  # autre clé préparée auparavant
  systemctl disable --now mnt-wakemylan.mount 2>/dev/null || true
fi
mkdir -p "$WHERE"
DEVICE_UNIT=$(systemd-escape -p --suffix=device "/dev/disk/by-uuid/$ID")
cat > "$UNIT" <<UNITFILE
[Unit]
Description=Clé USB des sauvegardes WakeMyLAN

[Mount]
What=/dev/disk/by-uuid/$ID
Where=$WHERE
Type=$TYPE
Options=noatime,nosuid,nodev,noexec${OPTS:+,$OPTS}

[Install]
WantedBy=$DEVICE_UNIT
UNITFILE
systemctl daemon-reload
systemctl enable mnt-wakemylan.mount
systemctl start mnt-wakemylan.mount

if [ -z "$OPTS" ]; then                                  # format Linux : dossier réservé à WakeMyLAN
  name=$(hostname -s | sed 's/[^A-Za-z0-9_-]/-/g' | cut -c1-40)
  dir="$WHERE/wakemylan-$name"
  # un lien posé sur la clé ferait changer le propriétaire et les droits d'un dossier du système
  if [ -L "$dir" ] || { [ -e "$dir" ] && [ ! -d "$dir" ]; }; then
    echo "Abandon : $dir existe déjà sur la clé et n'est pas un dossier. Supprimez-le, puis relancez." >&2; exit 1
  fi
  install -d -m 700 -o "$OWNER_UID" -g "$OWNER_GID" "$dir"
fi

echo "✓ Clé $DEV ($FS) montée sur $WHERE"
echo "  Dans WakeMyLAN : Paramètres → Sauvegarde → Clé USB, choisissez $WHERE, puis « Tester l'écriture »."
echo "  Pour la retirer proprement : sudo umount $WHERE"
