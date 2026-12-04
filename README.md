<p align="center"><img src="docs/logo.png" alt="WakeMyLAN" width="280"></p>

# WakeMyLAN

Surveillance du réseau local, découverte des appareils en temps réel et réveil automatique
(Wake-on-LAN) des machines qui ne répondent plus — avec une interface web complète.
Pensé pour tourner sur un Raspberry Pi.

## Fonctionnalités

- **Découverte du réseau** (façon NetAlertX) : scan ARP actif et écoute passive, fabricant,
  nom d'hôte, MAC aléatoires, plusieurs IP par machine, historique, alerte « nouvel appareil ».
- **Moniteurs** (façon Uptime Kuma) : ping, présence ARP, port TCP, HTTP(S) (codes, mot-clé, TLS),
  DNS, Push HTTP (battement envoyé par la machine) ; bases de données MariaDB / MySQL, PostgreSQL,
  SQL Server, MongoDB, Redis ; services SMTP, IMAP, POP3, MQTT, NTP ; disponibilité 24 h / 7 j /
  30 j, graphiques.
- **Groupes (services)** : membres obligatoires ou facultatifs, seuils, états *en ligne / partiel /
  en défaut* — par exemple « Internet » = 5 sites web, en défaut seulement si aucun ne répond.
- **Watchdog Wake-on-LAN** : réveil après N échecs, délai, tentatives, plage horaire, vérification.
- **Maintenances planifiées**, **pages de statut publiques** (lien secret), **carte du réseau**
  (topologie par glisser-déposer).
- **Notifications** ntfy et Pushover ; **Home Assistant** par MQTT (auto-découverte) ; export
  **InfluxDB**.
- **Comptes et rôles** (administrateur, opérateur, lecteur), périmètre par groupes de machines,
  **vérification en deux étapes** (TOTP), interface en **5 langues** (fr, en, de, it, es).
- **Sauvegarde** : export / import de la configuration, copie quotidienne de la base.

## Installation

### Docker (recommandé)

```bash
mkdir wakemylan && cd wakemylan
curl -O https://raw.githubusercontent.com/theyort/wakemylan/main/docker-compose.yml   # ou copiez le fichier
# puis :
docker compose up -d
```

Ouvrez `http://<adresse du serveur>:8088` et créez le compte administrateur.

Le conteneur tourne en **réseau hôte** (indispensable pour l'ARP et le Wake-on-LAN) avec la seule
capacité `NET_RAW`. Les données sont dans `./data` (à sauvegarder).

> Dépôt privé : l'image `ghcr.io/theyort/wakemylan` est privée elle aussi. Avant le premier
> `docker compose pull`, connectez-vous : `docker login ghcr.io` avec votre nom GitHub et un jeton
> (*Personal access token*) ayant le droit `read:packages`.

### Service systemd (sans Docker)

Debian / Raspberry Pi OS avec Python ≥ 3.11 :

```bash
git clone https://github.com/theyort/wakemylan.git ~/wakemylan
bash ~/wakemylan/deploy/install.sh
```

Le script crée l'environnement Python, télécharge la base des fabricants et installe le service
`wakemylan` (durci, avec la seule capacité `CAP_NET_RAW`).

## Home Assistant

1. Dans Home Assistant, l'intégration **MQTT** doit être configurée (par exemple avec l'add-on
   Mosquitto).
2. Dans WakeMyLAN : **Paramètres → Home Assistant (MQTT)**, renseignez le même broker et activez.
3. L'appareil **WakeMyLAN** apparaît automatiquement, avec :
   - un appareil par moniteur : connectivité, état (en ligne / partiel / en défaut…), temps de
     réponse, bouton « Réveiller » ;
   - les machines exposées (favoris par défaut) : présence (`device_tracker`) et bouton
     « Réveiller » ;
   - les compteurs du réseau et un bouton « Scanner le réseau ».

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
et `SameSite=Strict`.

## Développement

- Backend : Python (FastAPI, asyncio, SQLite) — `app/`.
- Interface : Vue 3 sans étape de compilation — `app/static/`.
- Traductions : `tools/i18n/translations.tsv`, puis
  `python tools/i18n_extract.py && python tools/i18n_build.py -v`.
- Historique des versions : [CHANGELOG.md](CHANGELOG.md).

### Dépendances

`requirements.txt` liste les bibliothèques utilisées ; `constraints.txt` fige la version exacte de
chacune et de leurs dépendances. L'installation (`deploy/install.sh`) et l'image Docker n'installent
que ces versions testées. Pour passer à des versions plus récentes :

```bash
.venv/bin/pip install -U -r requirements.txt     # dans un environnement de test
# … tester l'application …
.venv/bin/python tools/freeze_deps.py            # régénère constraints.txt
```

## Licence

© 2026 theyort — [PolyForm Noncommercial 1.0.0](LICENSE).

Vous pouvez utiliser, modifier et redistribuer WakeMyLAN, et vous en servir comme base pour un autre projet,
à des **fins non commerciales** : usage personnel, associations, enseignement, recherche, services publics.
Les versions redistribuées doivent inclure la licence et la ligne `Required Notice` du fichier `LICENSE`.
Tout **usage commercial** (vente, intégration dans un produit ou un service payant, usage en entreprise)
nécessite l'accord de l'auteur.

Composants tiers et leurs licences : [THIRD-PARTY-NOTICES.md](THIRD-PARTY-NOTICES.md).
