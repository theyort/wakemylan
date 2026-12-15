# Composants tiers

WakeMyLAN utilise les bibliothèques suivantes, qui restent soumises à leur propre licence.

## Interface (fichiers inclus dans `app/static/vendor/`)

| Composant | Version | Licence | Site |
|---|---|---|---|
| Vue | 3.5.13 | MIT | https://vuejs.org |
| Vue Router | 4.5.0 | MIT | https://router.vuejs.org |
| Chart.js | 4.4.7 | MIT | https://www.chartjs.org |

## Serveur (installées par pip, versions exactes dans `constraints.txt`)

| Composant | Licence |
|---|---|
| FastAPI | MIT |
| Uvicorn | BSD-3-Clause |
| aiosqlite | MIT |
| HTTPX | BSD-3-Clause |
| dnspython | ISC |
| icmplib | LGPL-3.0 |
| segno | BSD-3-Clause |
| aiomqtt | BSD-3-Clause |
| PyMySQL | MIT |
| python-tds | MIT |
| PyMongo | Apache-2.0 |
| pg8000 | BSD-3-Clause |
| smbprotocol, pyspnego | MIT |
| cryptography | Apache-2.0 ou BSD-3-Clause |

## Données

Base des fabricants (OUI) : registre public de l'IEEE, https://standards-oui.ieee.org
