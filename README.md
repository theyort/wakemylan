<p align="center"><img src="docs/logo.png" alt="WakeMyLAN" width="280"></p>

# WakeMyLAN

**English** · [Français](README.fr.md)

Local network monitoring, real-time device discovery and automatic Wake-on-LAN for machines that stop
responding — all from a web interface. Designed for a Raspberry Pi, but not only.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/screenshots/dashboard-dark.png">
  <img src="docs/screenshots/dashboard.png" alt="WakeMyLAN dashboard: devices, monitors and network activity">
</picture>

## Features

- **Network discovery** (in the spirit of NetAlertX): active ARP scan and passive listening, vendor, host
  name, random MAC addresses, several IPs per machine, history, "new device" alert.
- **Monitors** (in the spirit of Uptime Kuma): ping, ARP presence, TCP port, HTTP(S) (status codes, keyword,
  TLS, basic, Bearer, OAuth2, NTLM or mTLS authentication), DNS, HTTP push (heartbeat sent by the
  machine); MariaDB / MySQL, PostgreSQL, SQL Server, MongoDB and Redis databases; SMTP, IMAP, POP3, MQTT
  (broker, or the message received on a topic) and NTP services; 24 h / 7 d / 30 d availability, charts.
- **Wi-Fi presence without waking the device**: the presence of cameras and battery-powered devices is read
  from a **TP-Link Omada** controller (Open API), without sending them a single packet. The controller's clients
  also show up on the Network page, including those on other VLANs, and each device shows how it was
  discovered (ARP scan, passive listening, Omada).
- **TP-Link Omada equipment**: status of access points, switches and routers read from the same controller, without
  pinging them, with CPU and memory usage.
- **OPNsense firewall**: services (Unbound, Kea, NTP, Suricata…), gateways (state, latency, loss), WireGuard
  peers (last handshake) and available updates, monitored through the firewall's API with an API key limited
  to the privileges listed in the settings.
- **Network page**: summary banner with clickable counters, card or table view, devices grouped by subnet,
  group, Wi-Fi access point or switch, type, vendor or discovery method.
- **Groups (services)**: required or optional members, thresholds, *online / partial / down* states. For
  example, "Internet" = 5 websites, down only if none of them responds.
- **Wake-on-LAN watchdog**: wake a machine after N failures, with cooldown, maximum attempts, time window and
  verification.
- **Scheduled maintenance**, **public status pages** (secret link), **network map**: live view (automatic
  layout, real-time states, Wi-Fi links and signal read from Omada, zones by subnet or group, minimap, search)
  and drag-and-drop topology.
- **Notifications**: ntfy, Pushover, Gotify, Telegram, Discord, WhatsApp (CallMeBot), Signal
  (signal-cli-rest-api) and webhook, each with its own sending hours (work week, weekend, office hours or a
  half-hour grid); **Home Assistant** over MQTT (auto-discovery); **InfluxDB** export.
- **Accounts and roles** (administrator, operator, viewer), access limited to groups of machines,
  **two-step verification** (TOTP), interface in **5 languages** (English, French, German, Italian, Spanish).
- **Backup**: configuration export / import, daily database copy, automatic copy to a network share or a USB
  drive.

## Screenshots

*Fictional network and devices.*

| Discovered devices | Network map |
|---|---|
| ![List of discovered devices](docs/screenshots/devices.png) | ![Network diagram](docs/screenshots/network-map.png) |
| **Wake-on-LAN** | **Wake-on-LAN watchdog** |
| ![Wake-on-LAN page: machines woken up by monitors, wake-up log with results, quick wake-up of offline favourites, manual wake-up](docs/screenshots/wake-on-lan.png) | ![Monitor settings: automatically wake the machine after N failures, with delay, maximum attempts and time window](docs/screenshots/wol-watchdog.png) |
| **Monitors** | **Public status page** |
| ![Monitor list with the edit panel](docs/screenshots/monitors.png) | ![Public status page](docs/screenshots/status-page.png) |
| **Live network map** | **Monitor history** |
| ![Live map: devices linked to their switch or access point, Wi-Fi signal, activity](docs/screenshots/live-map.png) | ![Monitor detail: availability and response time over 24 hours](docs/screenshots/monitor-detail.png) |

## Requirements

| | Minimum | Recommended |
|---|---|---|
| **CPU** | 1 vCPU, 64-bit (ARM64 or x86-64) | 2 vCPU |
| **Memory** | 256 MB available for WakeMyLAN | 512 MB |
| **Disk** | 500 MB (application + data) | 1 GB |

- **System**: Linux. Either Docker (amd64 and arm64 images), or Debian / Raspberry Pi OS with Python ≥ 3.11
  for the systemd service (which also works on 32-bit systems). Docker Desktop for Windows or macOS is not
  suitable: its isolated network prevents ARP discovery and Wake-on-LAN.
- **Network**: the machine must be connected to the local network you want to monitor (same subnet; a wired
  connection is preferable for Wake-on-LAN).
- **Measured** on a Raspberry Pi 4 with 58 devices and 12 monitors: about 105 MB of memory, less than 1% of a
  core on average, with peaks around 10% during scans. A Raspberry Pi 3, a Pi Zero 2 W or the smallest virtual
  machine is enough for a home network.
- On the same Pi, with the default retention (30 days of measurements), the database takes about 11 MB, plus
  about 40 MB of daily backups. Retention periods can be changed in the settings.

## Installation

### Docker (recommended)

```bash
mkdir wakemylan && cd wakemylan
curl -O https://raw.githubusercontent.com/theyort/wakemylan/main/docker-compose.yml
mkdir data && sudo chown 1000:1000 data       # data folder, owned by the container user
docker compose up -d
```

Before the last command, set your time zone in `docker-compose.yml` (`TZ`, `Europe/Paris` by default). Then
open `http://<server address>:8088` and create the administrator account.

The container uses the **host network** (required for ARP and Wake-on-LAN) with only the `NET_RAW` capability,
under a **dedicated user (uid/gid 1000), never as root**. The data is stored in `./data` (back it up), which
must belong to that user.

**Update**: `docker compose pull && docker compose up -d`. To stay on a version, replace `latest` with its
number in `docker-compose.yml` (`0.27.0`, or `0.27` to receive only its fixes). To be able to go back, first copy
the data folder with WakeMyLAN stopped: `docker compose stop && sudo cp -a data data-before-update`.

> **Updating from 0.14.2 or earlier** (the container then ran as root): before `docker compose up -d`, give
> the data folder to the container user with `sudo chown -R 1000:1000 data`. Otherwise WakeMyLAN stops at
> startup and shows the same advice.

### systemd service (without Docker)

Debian 12 or later, or the equivalent Raspberry Pi OS (Python ≥ 3.11).

> **Use your regular user account, not root**: no root session, and no `sudo` in front of `install.sh`. This
> account will run the service and must be allowed to use `sudo`, which the script calls by itself (asking for
> the password) only for the steps that need it. The script's messages are in French.

**1. Prerequisites** (system packages):

```bash
sudo apt update
sudo apt install -y git curl ca-certificates python3 python3-venv iproute2
python3 --version        # 3.11 or later
```

**2. Installation**, in your home folder:

```bash
git clone https://github.com/theyort/wakemylan.git ~/wakemylan
bash ~/wakemylan/deploy/install.sh
```

The script creates the Python environment, downloads the vendor database and installs the `wakemylan` service
(hardened, not root, with only the `CAP_NET_RAW` capability). Then open `http://<server address>:8088` and
create the administrator account.

**3. Check**:

```bash
systemctl status wakemylan
journalctl -u wakemylan -n 50
```

**Update**, with the same account. To the latest published version (recommended):

```bash
cd ~/wakemylan && git fetch --tags && git checkout "$(git tag -l 'v*' --sort=-v:refname | head -1)" && bash deploy/install.sh
```

Or follow the `main` branch, which is also updated at each release: `cd ~/wakemylan && git checkout main && git pull && bash deploy/install.sh`.
The script first copies the database to `data/backups/avant-maj-<date>.db` (the last three are kept), so that you can
go back: an older version refuses to open a database already migrated by a newer one, and says so. To make a copy
yourself, stop the service first: while it runs, `data/wakemylan.db` alone does not contain the latest changes.

**Service settings** (port, data folder, environment variables): `install.sh` rewrites
`/etc/systemd/system/wakemylan.service` at each update, so do not edit that file. Put your changes in an
override, which is kept:

```bash
sudo systemctl edit wakemylan
```

```ini
[Service]
Environment=WAKEMYLAN_PORT=8090
Environment=WAKEMYLAN_TRUSTED_PROXIES=127.0.0.1,192.0.2.10
```

then `sudo systemctl restart wakemylan`. To move the data folder, also allow the service to write to it (it must belong
to the service account):

```ini
[Service]
Environment=WAKEMYLAN_DATA_DIR=/srv/wakemylan
ReadWritePaths=/srv/wakemylan
```

<details>
<summary>Only the root account exists, or <code>sudo</code> is not installed</summary>

As root, create a user allowed to use `sudo`, then log in with that account before going back to step 1:

```bash
apt update && apt install -y sudo
adduser wakemylan
usermod -aG sudo wakemylan
```

</details>

<details>
<summary>WakeMyLAN was previously installed with <code>sudo</code></summary>

Give the folder back to your account, then run the installation again without `sudo`:

```bash
sudo chown -R "$(id -un):$(id -gn)" ~/wakemylan
bash ~/wakemylan/deploy/install.sh
```

</details>

## Home Assistant

1. In Home Assistant, the **MQTT** integration must be configured (for example with the Mosquitto add-on).
2. In WakeMyLAN, open **Settings → Integrations → Home Assistant (MQTT)**, enter the same broker and enable the integration.
3. The **WakeMyLAN** device appears automatically, with:
   - one device per monitor: connectivity, state (online / partial / down…), response time, wake button;
   - the exposed machines (favourites by default): presence (`device_tracker` and a presence sensor), IP
     address, MAC address, vendor, last connection (last arrival on the network), first connection, "new"
     (device not recognised yet) and a wake button;
   - network counters and a button to scan the network.

Entity names follow the notification language chosen in the settings (French by default).

## Copying backups off the SD card

The database is backed up every day in `data/backups/`, so on the same card. In **Settings → Backup →
Automatic copy off the SD card**, choose where these backups are copied:

- **Network share** (NAS, Windows, Samba; SMB 2 or 3): enter `//server/share/folder`, a user name and its
  password. Nothing to install or mount, even with Docker.
- **USB drive** (exFAT, FAT32, NTFS or ext4, never formatted by WakeMyLAN): plug it in, then run
  `sudo bash deploy/cle-usb.sh` once. It is then mounted on `/mnt/wakemylan` each time it is plugged in. With
  Docker, copy this script to the host and enable the `/mnt:/mnt:rslave` line in `docker-compose.yml`. Before
  removing the drive: `sudo umount /mnt/wakemylan`.

Each installation writes to its own `wakemylan-<machine name>` folder, so several can share the same location.
Missed copies are retried every hour, and the dashboard warns the administrator after three days of failure.
**These copies contain the whole database, including secrets**: restrict access to that location.

**Restore**: stop WakeMyLAN, replace `data/wakemylan.db` with the chosen copy (renamed), delete
`data/wakemylan.db-wal` and `data/wakemylan.db-shm` if they exist, give the file back to the service account
(`chown`), then start WakeMyLAN again.

## Configuration

Everything is configured in the interface. Optional environment variables:

| Variable | Default | Purpose |
|---|---|---|
| `WAKEMYLAN_DATA_DIR` | `./data` | Data folder |
| `WAKEMYLAN_PORT` | `8088` | Web interface port |
| `WAKEMYLAN_HOST` | `0.0.0.0` | Listening address |
| `WAKEMYLAN_TRUSTED_PROXIES` | `127.0.0.1` | IPs of the reverse proxies whose `X-Forwarded-*` headers are trusted (comma-separated) |

If you expose WakeMyLAN to the Internet, put it behind an **HTTPS** reverse proxy, set the **public address**
(`https://…`) in the settings and require **two-step verification** for administrators and operators (this is
the default). The session cookie is then marked `Secure`; it is always `HttpOnly` and `SameSite=Strict`. The proxy must
forward the `Host` header (or `X-Forwarded-Host`), otherwise every change is refused, and WebSocket connections (`/ws`).

## Security

Deployment advice and how to report a vulnerability (privately, not in a public issue):
[SECURITY.md](SECURITY.md).

## Development

- Backend: Python (FastAPI, asyncio, SQLite) — `app/`.
- Interface: Vue 3, no build step — `app/static/`.
- Translations: `tools/i18n/translations.tsv`, then
  `python tools/i18n_extract.py && python tools/i18n_build.py -v`.
- Tests (isolated instances, no real data): `sh tests/run_all.sh .venv/bin/python` — monitor logic,
  engine reliability, accounts and scopes, export/import, security, hardening, Omada, OPNsense, installer. They also run on GitHub before every image is published.
- Version history (in French): [CHANGELOG.md](CHANGELOG.md).

The code comments are in French. Issues are welcome in English or French.

### Dependencies

`requirements.in` lists the libraries used; `requirements.txt` pins the exact version of each one and of their
dependencies. The installer (`deploy/install.sh`) and the Docker image install only these tested versions. To
move to newer versions:

```bash
.venv/bin/pip install -U -r requirements.in      # in a test environment
# … test the application …
.venv/bin/python tools/freeze_deps.py            # regenerates requirements.txt
```

## Licence

© 2026 theyort — [PolyForm Noncommercial 1.0.0](LICENSE).

You may use, modify and redistribute WakeMyLAN, and use it as the basis for another project, for
**noncommercial purposes**: personal use, charities, education, research, public services. Redistributed
versions must include the licence and the `Required Notice` line of the `LICENSE` file. Any **commercial use**
(sale, integration into a paid product or service, use within a company) requires the author's permission.

Third-party components and their licences: [THIRD-PARTY-NOTICES.md](THIRD-PARTY-NOTICES.md).
