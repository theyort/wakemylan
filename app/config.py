"""Configuration statique (chemins, port) et paramètres modifiables par défaut."""
import os
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent
def _env(name: str, default):
    """Variables WAKEMYLAN_* (les anciennes WOLW_* restent acceptées)."""
    return os.environ.get(f"WAKEMYLAN_{name}", os.environ.get(f"WOLW_{name}", default))


DATA_DIR = Path(_env("DATA_DIR", BASE_DIR.parent / "data"))
DB_PATH = DATA_DIR / "wakemylan.db"
LEGACY_DB_PATH = DATA_DIR / "wol-watchdog.db"        # nom avant la 0.8.2, renommé au démarrage
OUI_PATH = DATA_DIR / "oui.csv"
OUI_FALLBACK = BASE_DIR.parent / "share" / "oui.csv"   # copie livrée dans l'image Docker
STATIC_DIR = BASE_DIR / "static"

HOST = _env("HOST", "0.0.0.0")
PORT = int(_env("PORT", "8088"))
# reverse proxys dont on accepte les en-têtes X-Forwarded-* (liste d'IP séparées par des virgules)
TRUSTED_PROXIES = _env("TRUSTED_PROXIES", "127.0.0.1")

# Paramètres éditables depuis l'interface (table `settings`).
DEFAULT_SETTINGS = {
    "interface": "",              # vide = interface de la route par défaut
    "scan_interval": 120,         # secondes entre deux scans ARP actifs
    "offline_after": 360,         # secondes sans être vu avant de passer hors ligne
    "passive_listen": True,       # écoute passive du trafic ARP
    "resolve_hostnames": True,
    "heartbeat_retention_days": 30,
    "event_retention_days": 180,
    "session_days": 30,
    "random_mac_auto_purge": False,   # suppression automatique des vieux appareils à MAC aléatoire
    "random_mac_purge_days": 30,      # … hors ligne depuis plus de N jours
    "notify_lang": "fr",          # langue des notifications ntfy / Pushover et des entités Home Assistant
    # Syslog / SIEM
    "syslog_enabled": False,
    "syslog_host": "",
    "syslog_port": 514,
    "syslog_protocol": "udp",     # udp | tcp | tls
    "syslog_format": "rfc5424",   # rfc5424 | rfc3164 | json
    "syslog_facility": "local0",
    "syslog_level": "INFO",       # niveau minimal envoyé
    "syslog_http": False,         # envoyer aussi une ligne par requête HTTP
    "syslog_tls_insecure": False,
    # Home Assistant (MQTT, auto-découverte)
    "mqtt_enabled": False,
    "mqtt_host": "",
    "mqtt_port": 1883,
    "mqtt_username": "",
    "mqtt_password": "",
    "mqtt_tls": False,
    "mqtt_tls_insecure": False,   # accepter un certificat auto-signé
    "mqtt_base_topic": "wakemylan",
    "mqtt_discovery_prefix": "homeassistant",
    "mqtt_devices": "favorites",  # machines exposées : none | favorites | known | all          # langue des notifications ntfy / Pushover
    "mfa_required_roles": "admin,operator",     # rôles qui doivent utiliser la MFA ("" = aucun)
    "backup_keep": 7,             # copies quotidiennes de la base gardées (0 = désactivé)
    # copie des sauvegardes hors de la carte SD (voir offsite.py)
    "backup_copy_mode": "",       # "" = désactivée | smb = partage réseau | usb = clé USB
    "backup_copy_keep": 30,       # copies gardées à cet emplacement
    "backup_smb_path": "",        # //serveur/partage/dossier
    "backup_smb_username": "",
    "backup_smb_password": "",
    "backup_usb_path": "",        # point de montage de la clé
    "public_url": "",             # adresse de l'interface, pour les liens des notifications
    # export InfluxDB
    "influx_enabled": False,
    "influx_version": "2",        # "1" = InfluxDB 1.x ; "2" = InfluxDB 2.x / 3.x (API /api/v2/write)
    "influx_url": "",             # ex. http://192.168.1.10:8086
    "influx_org": "",
    "influx_bucket": "",          # bucket (2.x/3.x) ou base de données (1.x)
    "influx_token": "",
    "influx_username": "",        # 1.x
    "influx_password": "",        # 1.x
    "influx_prefix": "wolw",      # préfixe des mesures : wolw_monitor, wolw_device…
    "influx_interval": 60,        # secondes entre deux instantanés appareils / groupes / réseau
    "influx_verify_tls": True,
    # contrôleur TP-Link Omada (moniteurs « Présence Wi-Fi » et « Équipement Omada ») : application Open API en mode « Client »
    "omada_url": "",              # ex. https://192.168.1.2:8043
    "omada_client_id": "",
    "omada_client_secret": "",
    "omada_site": "",             # nom du site ; vide = premier site
    "omada_verify_tls": False,    # contrôleur avec certificat auto-signé le plus souvent
    "omada_import": True,         # clients connectés au contrôleur ajoutés à l'inventaire Réseau
    # pare-feu OPNsense (moniteurs « Service OPNsense ») : clé d'API d'un utilisateur en lecture seule
    "opnsense_url": "",           # ex. https://192.168.1.1
    "opnsense_key": "",
    "opnsense_secret": "",
    "opnsense_verify_tls": False, # certificat auto-signé le plus souvent
}

# bornes des paramètres numériques (valeurs hors bornes refusées, y compris à l'import d'une sauvegarde)
SETTING_RANGES = {
    "scan_interval": (30, 86400), "offline_after": (60, 30 * 86400),
    "heartbeat_retention_days": (1, 3650), "event_retention_days": (1, 3650), "session_days": (1, 365), "random_mac_purge_days": (1, 3650),
    "syslog_port": (1, 65535), "mqtt_port": (1, 65535), "backup_keep": (0, 365), "backup_copy_keep": (1, 365), "influx_interval": (10, 86400),
}


def normalize_setting(key: str, value):
    """Convertit et vérifie un paramètre selon le type de sa valeur par défaut. Lève ValueError."""
    default = DEFAULT_SETTINGS[key]
    if isinstance(default, bool):
        if isinstance(value, str):
            return value.strip().lower() in ("1", "true", "yes", "on", "oui")
        return bool(value)
    if isinstance(default, int):
        if isinstance(value, bool) or (isinstance(value, float) and not value.is_integer()):
            raise ValueError(key)
        value = int(value)
        lo, hi = SETTING_RANGES.get(key, (0, 10**9))
        if not lo <= value <= hi:
            raise ValueError(f"{key} : valeur attendue entre {lo} et {hi}")
        return value
    value = str(value if value is not None else "")[:2000]
    try:
        value.encode("utf-8")
    except UnicodeEncodeError:                   # moitié de caractère (« \ud800 » dans un JSON)
        raise ValueError(key) from None
    return value


# adresses de serveurs : vérifiées à la saisie et à l'import, mot de passe masqué dans un export sans secrets
URL_SETTINGS = ("public_url", "omada_url", "opnsense_url", "influx_url")

# paramètres jamais renvoyés au navigateur
SECRET_SETTINGS = ("influx_token", "influx_password", "mqtt_password", "backup_smb_password", "omada_client_secret",
                   "opnsense_secret")
