<p align="center"><img src="docs/logo.png" alt="WakeMyLAN" width="280"></p>

# WakeMyLAN

[English](README.md) · **Français**

Surveillance du réseau local, découverte des appareils en temps réel et réveil automatique
(Wake-on-LAN) des machines qui ne répondent plus — avec une interface web complète.
Pensé pour tourner sur un Raspberry Pi, mais pas que.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/screenshots/dashboard-dark.png">
  <img src="docs/screenshots/dashboard.png" alt="Tableau de bord de WakeMyLAN">
</picture>

| Wake-on-LAN | Watchdog Wake-on-LAN |
|---|---|
| ![Page Wake-on-LAN : machines réveillées par les moniteurs, journal des réveils et leur résultat, réveil rapide des favoris hors ligne, réveil manuel](docs/screenshots/wake-on-lan.png) | ![Réglages d'un moniteur : réveil automatique après N échecs, délai, tentatives maximales et plage horaire](docs/screenshots/wol-watchdog.png) |

*Interface en anglais, réseau fictif. Autres captures : [README en anglais](README.md#screenshots).*

## Fonctionnalités

- **Découverte du réseau** (façon NetAlertX) : scan ARP actif et écoute passive, fabricant,
  nom d'hôte, MAC aléatoires, plusieurs IP par machine, historique, alerte « nouvel appareil ».
- **Moniteurs** (façon Uptime Kuma) : ping, présence ARP, port TCP, HTTP(S) (codes, mot-clé, TLS,
  authentification de base, Bearer, OAuth2, NTLM ou mTLS), DNS, Push HTTP (battement envoyé par la
  machine) ; bases de données MariaDB / MySQL, PostgreSQL, SQL Server, MongoDB, Redis ; services SMTP, IMAP, POP3, MQTT (broker, ou message reçu sur
  un sujet), NTP ; disponibilité 24 h / 7 j / 30 j, graphiques.
- **Présence Wi-Fi sans réveiller l'appareil** : la présence des caméras et objets sur batterie est lue sur un
  contrôleur **TP-Link Omada** (Open API), sans leur envoyer le moindre paquet. Les clients du contrôleur
  apparaissent aussi dans la page Réseau, y compris ceux d'autres VLAN, avec pour chaque appareil le procédé qui
  l'a découvert (scan ARP, écoute passive, Omada).
- **Équipements TP-Link Omada** : état des bornes, switchs et routeurs lu sur le même contrôleur, sans ping, avec
  l'utilisation du processeur et de la mémoire.
- **Pare-feu OPNsense** : services (Unbound, Kea, NTP, Suricata…), passerelles (état, latence, pertes), pairs
  WireGuard (dernier échange) et mises à jour disponibles, lus par l'API du pare-feu avec une clé limitée aux
  droits indiqués dans les paramètres.
- **Page Réseau** : bandeau de synthèse aux compteurs cliquables, affichage en cartes ou en tableau,
  appareils regroupés par sous-réseau, groupe, borne Wi-Fi ou switch, type, fabricant ou découverte.
- **Groupes (services)** : membres obligatoires ou facultatifs, seuils, états *en ligne / partiel /
  en défaut* — par exemple « Internet » = 5 sites web, en défaut seulement si aucun ne répond.
- **Watchdog Wake-on-LAN** : réveil après N échecs, délai, tentatives, plage horaire, vérification.
- **Maintenances planifiées**, **pages de statut publiques** (lien secret), **carte du réseau** : vue vivante
  (disposition automatique, états en direct, liens Wi-Fi et signal lus sur Omada, zones par sous-réseau ou par
  groupe, mini-carte, recherche) et topologie par glisser-déposer.
- **Notifications** : ntfy, Pushover, Gotify, Telegram, Discord, WhatsApp (CallMeBot), Signal
  (signal-cli-rest-api) et webhook, chacun avec ses plages horaires (semaine de travail, week-end, heures de
  bureau ou grille à la demi-heure) ; **Home Assistant** par MQTT (auto-découverte) ; export
  **InfluxDB**.
- **Comptes et rôles** (administrateur, opérateur, lecteur), périmètre par groupes de machines,
  **vérification en deux étapes** (TOTP), interface en **5 langues** (fr, en, de, it, es).
- **Sauvegarde** : export / import de la configuration, copie quotidienne de la base.

## Pré-requis

| | Minimum | Recommandé |
|---|---|---|
| **Processeur** | 1 vCPU, 64 bits (ARM64 ou x86-64) | 2 vCPU |
| **Mémoire vive** | 256 Mo disponibles pour WakeMyLAN | 512 Mo |
| **Disque** | 500 Mo (application + données) | 1 Go |

- **Système** : Linux. Docker (images amd64 et arm64) ou Debian / Raspberry Pi OS avec Python ≥ 3.11
  pour le service systemd (qui fonctionne aussi en 32 bits). Docker Desktop pour Windows ou macOS ne
  convient pas : son réseau isolé empêche la découverte ARP et le Wake-on-LAN.
- **Réseau** : la machine doit être branchée sur le réseau local à surveiller (même sous-réseau ;
  une connexion filaire est préférable pour le Wake-on-LAN).
- **Repères mesurés** sur un Raspberry Pi 4 avec 58 appareils et 12 moniteurs : environ 105 Mo de
  mémoire, moins de 1 % d'un cœur en moyenne et des pics vers 10 % pendant les scans. Un Raspberry Pi 3,
  un Pi Zero 2 W ou la plus petite machine virtuelle suffisent pour un réseau domestique.
- Données sur ce même Pi, avec la conservation par défaut (30 jours de mesures) : base d'environ
  11 Mo, plus les sauvegardes quotidiennes (environ 40 Mo). Les durées de conservation se règlent
  dans les paramètres.

## Installation

### Docker (recommandé)

```bash
mkdir wakemylan && cd wakemylan
curl -O https://raw.githubusercontent.com/theyort/wakemylan/main/docker-compose.yml
mkdir data && sudo chown 1000:1000 data       # dossier des données, à l'utilisateur du conteneur
docker compose up -d
```

Ouvrez `http://<adresse du serveur>:8088` et créez le compte administrateur.

Le conteneur tourne en **réseau hôte** (indispensable pour l'ARP et le Wake-on-LAN) avec la seule
capacité `NET_RAW`, sous un **utilisateur dédié (uid/gid 1000), jamais en root**. Les données sont dans
`./data` (à sauvegarder), qui doit appartenir à cet utilisateur.

**Mise à jour** : `docker compose pull && docker compose up -d`. Pour rester sur une version, remplacez `latest`
par son numéro dans `docker-compose.yml` (`0.27.0`, ou `0.27` pour ne recevoir que ses correctifs). Pour pouvoir
revenir en arrière, copiez d'abord le dossier des données, WakeMyLAN arrêté :
`docker compose stop && sudo cp -a data data-avant-maj`.

> **Mise à jour depuis la 0.14.2 ou avant** (le conteneur tournait alors en root) : avant
> `docker compose up -d`, rendez le dossier des données à l'utilisateur du conteneur :
> `sudo chown -R 1000:1000 data`. Sinon, WakeMyLAN s'arrête au démarrage avec ce même conseil.

### Service systemd (sans Docker)

Debian 12 ou plus récent, ou Raspberry Pi OS équivalent (Python ≥ 3.11).

> **À faire avec votre compte utilisateur habituel, pas en root** : ni session root, ni `sudo` devant
> `install.sh`. Ce compte fera tourner le service et doit pouvoir utiliser `sudo`, que le script appelle
> lui-même (en demandant le mot de passe) pour les seules étapes qui l'exigent.

**1. Prérequis** (paquets du système) :

```bash
sudo apt update
sudo apt install -y git curl ca-certificates python3 python3-venv iproute2
python3 --version        # 3.11 ou plus récent
```

**2. Installation**, dans votre dossier personnel :

```bash
git clone https://github.com/theyort/wakemylan.git ~/wakemylan
bash ~/wakemylan/deploy/install.sh
```

Le script crée l'environnement Python, télécharge la base des fabricants et installe le service
`wakemylan` (durci, sans root, avec la seule capacité `CAP_NET_RAW`). Ouvrez ensuite
`http://<adresse du serveur>:8088` et créez le compte administrateur.

**3. Vérification** :

```bash
systemctl status wakemylan
journalctl -u wakemylan -n 50
```

**Mise à jour**, avec le même compte. Vers la dernière version publiée (conseillé) :

```bash
cd ~/wakemylan && git fetch --tags && git checkout "$(git tag -l 'v*' --sort=-v:refname | head -1)" && bash deploy/install.sh
```

Ou en suivant la branche `main`, elle aussi mise à jour à chaque version : `cd ~/wakemylan && git checkout main && git pull && bash deploy/install.sh`.
Le script copie d'abord la base dans `data/backups/avant-maj-<date>.db` (les trois dernières sont gardées), pour pouvoir
revenir en arrière : une version plus ancienne refuse d'ouvrir une base déjà migrée par une plus récente, et le dit. Pour
faire une copie vous-même, arrêtez d'abord le service : pendant qu'il tourne, `data/wakemylan.db` seul ne contient pas les
derniers changements.

**Réglages du service** (port, dossier des données, variables d'environnement) : `install.sh` réécrit
`/etc/systemd/system/wakemylan.service` à chaque mise à jour, ne modifiez donc pas ce fichier. Placez vos
changements dans un fichier complémentaire, qui est conservé :

```bash
sudo systemctl edit wakemylan
```

```ini
[Service]
Environment=WAKEMYLAN_PORT=8090
Environment=WAKEMYLAN_TRUSTED_PROXIES=127.0.0.1,192.0.2.10
```

puis `sudo systemctl restart wakemylan`. Pour déplacer le dossier des données, autorisez aussi le service à y écrire (il
doit appartenir au compte du service) :

```ini
[Service]
Environment=WAKEMYLAN_DATA_DIR=/srv/wakemylan
ReadWritePaths=/srv/wakemylan
```

<details>
<summary>Seul le compte root existe, ou <code>sudo</code> n'est pas installé</summary>

En root, créez un utilisateur autorisé à utiliser `sudo`, puis reconnectez-vous avec ce compte avant de
reprendre à l'étape 1 :

```bash
apt update && apt install -y sudo
adduser wakemylan
usermod -aG sudo wakemylan
```

</details>

<details>
<summary>WakeMyLAN a déjà été installé avec <code>sudo</code></summary>

Rendez le dossier à votre compte, puis relancez l'installation sans `sudo` :

```bash
sudo chown -R "$(id -un):$(id -gn)" ~/wakemylan
bash ~/wakemylan/deploy/install.sh
```

</details>

## Home Assistant

1. Dans Home Assistant, l'intégration **MQTT** doit être configurée (par exemple avec l'add-on
   Mosquitto).
2. Dans WakeMyLAN : **Paramètres → Intégrations → Home Assistant (MQTT)**, renseignez le même broker et activez.
3. L'appareil **WakeMyLAN** apparaît automatiquement, avec :
   - un appareil par moniteur : connectivité, état (en ligne / partiel / en défaut…), temps de
     réponse, bouton « Réveiller » ;
   - les machines exposées (favoris par défaut) : présence (`device_tracker` et capteur
     « Présent »), adresse IP, adresse MAC, fabricant, dernière connexion (dernière arrivée sur le
     réseau), première connexion, « Nouveau » (appareil pas encore reconnu) et bouton « Réveiller » ;
   - les compteurs du réseau et un bouton « Scanner le réseau ».

## Copie des sauvegardes hors de la carte SD

La base est sauvegardée chaque jour dans `data/backups/`, donc sur la même carte. Dans **Paramètres →
Sauvegarde → Copie automatique hors de la carte SD**, choisissez où recopier ces sauvegardes :

- **Partage réseau** (NAS, Windows, Samba ; SMB 2 ou 3) : indiquez `//serveur/partage/dossier`, un
  utilisateur et son mot de passe. Rien à installer ni à monter, y compris avec Docker.
- **Clé USB** (exFAT, FAT32, NTFS ou ext4, jamais formatée par WakeMyLAN) : branchez-la, puis lancez une
  seule fois `sudo bash deploy/cle-usb.sh`. Elle est montée sur `/mnt/wakemylan` à chaque branchement.
  Avec Docker, copiez ce script sur l'hôte et activez la ligne `/mnt:/mnt:rslave` de
  `docker-compose.yml`. Avant de retirer la clé : `sudo umount /mnt/wakemylan`.

Chaque installation écrit dans son dossier `wakemylan-<nom de la machine>` : plusieurs peuvent partager le
même emplacement. Les copies manquées sont rattrapées toutes les heures, et le tableau de bord prévient
l'administrateur après trois jours d'échec. **Ces copies contiennent toute la base, secrets compris** :
réservez l'accès à cet emplacement.

**Restaurer** : arrêtez WakeMyLAN, remplacez `data/wakemylan.db` par la copie choisie (renommée), supprimez
`data/wakemylan.db-wal` et `data/wakemylan.db-shm` s'ils existent, redonnez le fichier au compte du service
(`chown`), puis redémarrez.

## Configuration

Tout se règle dans l'interface. Variables d'environnement (facultatives) :

| Variable | Défaut | Rôle |
|---|---|---|
| `WAKEMYLAN_DATA_DIR` | `./data` | Dossier des données |
| `WAKEMYLAN_PORT` | `8088` | Port de l'interface |
| `WAKEMYLAN_HOST` | `0.0.0.0` | Adresse d'écoute |
| `WAKEMYLAN_TRUSTED_PROXIES` | `127.0.0.1` | IP des reverse proxys dont les en-têtes `X-Forwarded-*` sont suivis (séparées par des virgules) |

Exposé sur Internet, placez WakeMyLAN derrière un reverse proxy **HTTPS**, renseignez l'**adresse
publique** (`https://…`) dans les paramètres et imposez la **MFA** aux administrateurs et opérateurs
(Paramètres › Sécurité). Le cookie de session est alors marqué `Secure` ; il est toujours `HttpOnly`
et `SameSite=Strict`. Le proxy doit transmettre l'en-tête `Host` (ou `X-Forwarded-Host`), sinon toute
modification est refusée, ainsi que les connexions WebSocket (`/ws`).

## Sécurité

Conseils de déploiement et signalement d'une faille (en privé, pas dans une *issue* publique) :
[SECURITY.md](SECURITY.md).

## Développement

- Backend : Python (FastAPI, asyncio, SQLite) — `app/`.
- Interface : Vue 3 sans étape de compilation — `app/static/`.
- Traductions : `tools/i18n/translations.tsv`, puis
  `python tools/i18n_extract.py && python tools/i18n_build.py -v`.
- Tests (instances isolées, aucune donnée réelle) : `sh tests/run_all.sh .venv/bin/python` — logique des
  moniteurs, fiabilité du moteur, comptes et droits, export/import, sécurité, Omada, OPNsense, installation. Ils sont aussi lancés sur GitHub avant chaque publication de l'image.
- Historique des versions : [CHANGELOG.md](CHANGELOG.md).

### Dépendances

`requirements.in` liste les bibliothèques utilisées ; `requirements.txt` fige la version exacte de
chacune et de leurs dépendances. L'installation (`deploy/install.sh`) et l'image Docker n'installent
que ces versions testées. Pour passer à des versions plus récentes :

```bash
.venv/bin/pip install -U -r requirements.in      # dans un environnement de test
# … tester l'application …
.venv/bin/python tools/freeze_deps.py            # régénère requirements.txt
```

## Licence

© 2026 theyort — [PolyForm Noncommercial 1.0.0](LICENSE).

Vous pouvez utiliser, modifier et redistribuer WakeMyLAN, et vous en servir comme base pour un autre projet,
à des **fins non commerciales** : usage personnel, associations, enseignement, recherche, services publics.
Les versions redistribuées doivent inclure la licence et la ligne `Required Notice` du fichier `LICENSE`.
Tout **usage commercial** (vente, intégration dans un produit ou un service payant, usage en entreprise)
nécessite l'accord de l'auteur.

Composants tiers et leurs licences : [THIRD-PARTY-NOTICES.md](THIRD-PARTY-NOTICES.md).
