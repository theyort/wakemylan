# Composants tiers

WakeMyLAN utilise les bibliothèques suivantes, qui restent soumises à leur propre licence.

## Interface (fichiers inclus dans `app/static/vendor/`)

| Composant | Version | Licence | Site |
|---|---|---|---|
| Vue | 3.5.13 | MIT | https://vuejs.org |
| Vue Router | 4.5.0 | MIT | https://router.vuejs.org |
| Chart.js | 4.4.7 | MIT | https://www.chartjs.org |
| @kurkle/color (inclus dans Chart.js) | 0.3.2 | MIT | https://github.com/kurkle/color |

Textes complets de ces licences : `app/static/vendor/LICENSES.txt`.

## Serveur (installées par pip, versions exactes dans `requirements.txt`)

Bibliothèques utilisées et leurs dépendances. Le texte de chaque licence est installé avec la bibliothèque
(dossiers `*.dist-info`), y compris dans l'image Docker.

| Composant | Licence |
|---|---|
| aiomqtt | BSD-3-Clause |
| aiosqlite | MIT |
| annotated-doc | MIT |
| annotated-types | MIT |
| anyio | MIT |
| asn1crypto | MIT |
| certifi | MPL-2.0 |
| cffi | MIT-0 |
| click | BSD-3-Clause |
| cryptography | Apache-2.0 ou BSD-3-Clause |
| dnspython | ISC |
| fastapi | MIT |
| h11 | MIT |
| httpcore | BSD-3-Clause |
| httptools | MIT |
| httpx | BSD-3-Clause |
| icmplib | LGPL-3.0 |
| idna | BSD-3-Clause |
| opentelemetry-api | Apache-2.0 |
| paho-mqtt | EPL-2.0 ou BSD-3-Clause |
| pg8000 | BSD-3-Clause |
| pycparser | BSD-3-Clause |
| pydantic | MIT |
| pydantic_core | MIT |
| pymongo | Apache-2.0 |
| PyMySQL | MIT |
| pyspnego | MIT |
| python-dateutil | BSD-3-Clause |
| python-dotenv | BSD-3-Clause |
| python-tds | MIT |
| PyYAML | MIT |
| scramp | MIT-0 |
| segno | BSD-3-Clause |
| smbprotocol | MIT |
| starlette | BSD-3-Clause |
| typing-inspection | MIT |
| typing_extensions | PSF-2.0 |
| tzdata | Apache-2.0 |
| uvicorn | BSD-3-Clause |
| uvloop | MIT ou Apache-2.0 |
| watchfiles | MIT |
| websockets | BSD-3-Clause |

## Données

Base des fabricants (OUI) : registre public de l'IEEE, https://standards-oui.ieee.org
