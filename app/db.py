"""Accès SQLite (connexion unique asynchrone, mode WAL).

Toutes les écritures passent par un verrou : une transaction (import d'une sauvegarde…) n'est donc
jamais validée à moitié par l'écriture d'une autre tâche.
"""
import asyncio
import json
import logging
import re
import time
from contextlib import asynccontextmanager

import aiosqlite

from .config import DATA_DIR, DB_PATH, DEFAULT_SETTINGS, LEGACY_DB_PATH, SECRET_SETTINGS, normalize_setting

SCHEMA = """
CREATE TABLE IF NOT EXISTS settings(
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS users(
    id INTEGER PRIMARY KEY,
    username TEXT UNIQUE NOT NULL,
    pw_hash TEXT NOT NULL,
    created_at REAL
);
CREATE TABLE IF NOT EXISTS sessions(
    token TEXT PRIMARY KEY,
    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    expires REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS devices(
    id INTEGER PRIMARY KEY,
    mac TEXT UNIQUE NOT NULL,
    ip TEXT,
    hostname TEXT,
    vendor TEXT,
    name TEXT,
    notes TEXT,
    icon TEXT,
    known INTEGER NOT NULL DEFAULT 0,
    favorite INTEGER NOT NULL DEFAULT 0,
    random_mac INTEGER NOT NULL DEFAULT 0,
    is_self INTEGER NOT NULL DEFAULT 0,
    first_seen REAL,
    last_seen REAL,
    online INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS device_events(
    id INTEGER PRIMARY KEY,
    device_id INTEGER NOT NULL REFERENCES devices(id) ON DELETE CASCADE,
    ts REAL NOT NULL,
    type TEXT NOT NULL,
    detail TEXT
);
CREATE INDEX IF NOT EXISTS ix_devev_ts ON device_events(ts);
CREATE INDEX IF NOT EXISTS ix_devev_dev ON device_events(device_id, ts);
CREATE TABLE IF NOT EXISTS monitors(
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL,
    type TEXT NOT NULL DEFAULT 'ping',
    target TEXT,
    device_id INTEGER REFERENCES devices(id) ON DELETE SET NULL,
    interval INTEGER NOT NULL DEFAULT 60,
    retries INTEGER NOT NULL DEFAULT 2,
    timeout REAL NOT NULL DEFAULT 30,
    enabled INTEGER NOT NULL DEFAULT 1,
    config TEXT NOT NULL DEFAULT '{}',
    wol_enabled INTEGER NOT NULL DEFAULT 0,
    wol_mac TEXT,
    wol_after INTEGER NOT NULL DEFAULT 3,
    wol_cooldown INTEGER NOT NULL DEFAULT 600,
    wol_max_attempts INTEGER NOT NULL DEFAULT 3,
    wol_window_start TEXT,
    wol_window_end TEXT,
    status INTEGER NOT NULL DEFAULT -1,
    last_check REAL,
    last_latency REAL,
    last_msg TEXT,
    created_at REAL
);
CREATE TABLE IF NOT EXISTS heartbeats(
    id INTEGER PRIMARY KEY,
    monitor_id INTEGER NOT NULL REFERENCES monitors(id) ON DELETE CASCADE,
    ts REAL NOT NULL,
    status INTEGER NOT NULL,
    latency REAL,
    msg TEXT
);
-- index « couvrant » : disponibilité, état et temps de réponse lus sans revenir à la table (3 à 4 fois
-- plus rapide) ; il remplace l'ancien index (monitor_id, ts)
CREATE INDEX IF NOT EXISTS ix_hb_mon_ts_cov ON heartbeats(monitor_id, ts, status, latency);
DROP INDEX IF EXISTS ix_hb_mon_ts;
CREATE INDEX IF NOT EXISTS ix_hb_ts ON heartbeats(ts);
CREATE TABLE IF NOT EXISTS wol_log(
    id INTEGER PRIMARY KEY,
    monitor_id INTEGER REFERENCES monitors(id) ON DELETE SET NULL,
    mac TEXT NOT NULL,
    ts REAL NOT NULL,
    trigger TEXT NOT NULL,
    result INTEGER,
    woke_at REAL
);
CREATE INDEX IF NOT EXISTS ix_wol_ts ON wol_log(ts);
CREATE INDEX IF NOT EXISTS ix_wol_mon ON wol_log(monitor_id, result);
CREATE TABLE IF NOT EXISTS machine_groups(
    id INTEGER PRIMARY KEY,
    name TEXT UNIQUE NOT NULL COLLATE NOCASE,
    color TEXT,
    description TEXT,
    created_at REAL
);
CREATE TABLE IF NOT EXISTS machine_group_members(
    group_id INTEGER NOT NULL REFERENCES machine_groups(id) ON DELETE CASCADE,
    device_id INTEGER NOT NULL REFERENCES devices(id) ON DELETE CASCADE,
    PRIMARY KEY(group_id, device_id)
);
CREATE INDEX IF NOT EXISTS ix_mgm_dev ON machine_group_members(device_id);
-- adresses MAC secondaires d'un appareil (bond Wi-Fi + câble, carte remplacée…), fusionnées à la main ;
-- devices.mac reste l'adresse principale (celle du Wake-on-LAN)
CREATE TABLE IF NOT EXISTS device_macs(
    mac TEXT PRIMARY KEY,
    device_id INTEGER NOT NULL REFERENCES devices(id) ON DELETE CASCADE,
    first_seen REAL,
    last_seen REAL
);
CREATE INDEX IF NOT EXISTS ix_devmac_dev ON device_macs(device_id);
CREATE TABLE IF NOT EXISTS device_ips(
    device_id INTEGER NOT NULL REFERENCES devices(id) ON DELETE CASCADE,
    ip TEXT NOT NULL,
    first_seen REAL,
    last_seen REAL,
    PRIMARY KEY(device_id, ip)
);
CREATE TABLE IF NOT EXISTS notifiers(
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL,
    type TEXT NOT NULL,
    config TEXT NOT NULL DEFAULT '{}',
    enabled INTEGER NOT NULL DEFAULT 1,
    all_monitors INTEGER NOT NULL DEFAULT 1,
    on_monitor INTEGER NOT NULL DEFAULT 1,
    on_wol INTEGER NOT NULL DEFAULT 1,
    on_new_device INTEGER NOT NULL DEFAULT 0,
    last_sent REAL,
    last_error TEXT,
    created_at REAL
);
CREATE TABLE IF NOT EXISTS monitor_notifiers(
    monitor_id INTEGER NOT NULL REFERENCES monitors(id) ON DELETE CASCADE,
    notifier_id INTEGER NOT NULL REFERENCES notifiers(id) ON DELETE CASCADE,
    PRIMARY KEY(monitor_id, notifier_id)
);
CREATE TABLE IF NOT EXISTS maintenances(
    id INTEGER PRIMARY KEY,
    title TEXT NOT NULL,
    description TEXT,
    active INTEGER NOT NULL DEFAULT 1,
    kind TEXT NOT NULL DEFAULT 'once',      -- once | daily | weekly
    start_ts REAL,                           -- ponctuelle
    end_ts REAL,
    weekdays TEXT,                           -- hebdomadaire : "0,2,4" (0 = lundi)
    start_time TEXT,                         -- récurrente : HH:MM
    end_time TEXT,
    all_monitors INTEGER NOT NULL DEFAULT 0,
    created_at REAL
);
CREATE TABLE IF NOT EXISTS maintenance_monitors(
    maintenance_id INTEGER NOT NULL REFERENCES maintenances(id) ON DELETE CASCADE,
    monitor_id INTEGER NOT NULL REFERENCES monitors(id) ON DELETE CASCADE,
    PRIMARY KEY(maintenance_id, monitor_id)
);
CREATE TABLE IF NOT EXISTS monitor_daily(
    monitor_id INTEGER NOT NULL REFERENCES monitors(id) ON DELETE CASCADE,
    day TEXT NOT NULL,                       -- AAAA-MM-JJ (heure locale)
    up INTEGER NOT NULL DEFAULT 0,
    down INTEGER NOT NULL DEFAULT 0,
    maint INTEGER NOT NULL DEFAULT 0,
    lat_sum REAL NOT NULL DEFAULT 0,
    lat_n INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY(monitor_id, day)
);
CREATE TABLE IF NOT EXISTS status_pages(
    id INTEGER PRIMARY KEY,
    title TEXT NOT NULL,
    description TEXT,
    token TEXT UNIQUE NOT NULL,
    show_latency INTEGER NOT NULL DEFAULT 1,
    enabled INTEGER NOT NULL DEFAULT 1,
    created_at REAL
);
CREATE TABLE IF NOT EXISTS status_page_monitors(
    page_id INTEGER NOT NULL REFERENCES status_pages(id) ON DELETE CASCADE,
    monitor_id INTEGER NOT NULL REFERENCES monitors(id) ON DELETE CASCADE,
    label TEXT,
    position INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY(page_id, monitor_id)
);
CREATE TABLE IF NOT EXISTS user_machine_groups(
    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    group_id INTEGER NOT NULL REFERENCES machine_groups(id) ON DELETE CASCADE,
    PRIMARY KEY(user_id, group_id)
);
"""

# Colonnes ajoutées après la première version : (table, colonne, définition, requête de reprise)
MIGRATIONS = [
    # les comptes existants (créés avant les rôles) deviennent administrateurs
    ("users", "role", "TEXT NOT NULL DEFAULT 'viewer'", "UPDATE users SET role='admin'"),
    ("users", "all_devices", "INTEGER NOT NULL DEFAULT 1", None),
    # topologie : appareil auquel celui-ci est branché (box, switch, borne Wi-Fi)
    ("devices", "parent_id", "INTEGER REFERENCES devices(id) ON DELETE SET NULL", None),
    ("devices", "port", "TEXT", None),
    # groupe (service) auquel appartient un moniteur
    ("monitors", "parent_id", "INTEGER REFERENCES monitors(id) ON DELETE SET NULL", None),
    # importance dans son groupe : 1 = obligatoire, 0 = facultatif
    ("monitors", "group_required", "INTEGER NOT NULL DEFAULT 1", None),
    # authentification à deux facteurs (TOTP)
    ("users", "totp_secret", "TEXT", None),
    ("users", "totp_pending", "TEXT", None),
    ("users", "totp_enabled", "INTEGER NOT NULL DEFAULT 0", None),
    ("users", "totp_last_step", "INTEGER NOT NULL DEFAULT 0", None),
    ("users", "recovery_codes", "TEXT", None),
    # session ouverte uniquement pour configurer la MFA imposée
    ("sessions", "mfa_setup", "INTEGER NOT NULL DEFAULT 0", None),
    # langue de l'interface choisie par l'utilisateur (fr, en, de, it, es)
    ("users", "lang", "TEXT", None),
    # moniteur Webhook (battement de cœur) : jeton secret du lien et heure du dernier appel
    ("monitors", "push_token", "TEXT", None),
    # schéma réseau : position choisie à la souris (vide = disposition automatique)
    ("devices", "map_x", "REAL", None),
    ("devices", "map_y", "REAL", None),
    ("monitors", "last_push", "REAL", None),
    # pages de statut personnalisables : période d'observation, largeur, taille et graphique de chaque bloc
    ("status_pages", "period_days", "INTEGER NOT NULL DEFAULT 90", None),
    ("status_pages", "page_width", "TEXT NOT NULL DEFAULT 'normal'", None),
    ("status_page_monitors", "w", "INTEGER NOT NULL DEFAULT 12", None),
    ("status_page_monitors", "h", "INTEGER NOT NULL DEFAULT 1", None),
    ("status_page_monitors", "show_chart", "INTEGER NOT NULL DEFAULT 0", None),
    # Push HTTP : 1 = battement réellement reçu (et non échec constaté faute de battement)
    ("heartbeats", "received", "INTEGER", None),
    # canaux de notification : plages horaires d'envoi (JSON, vide = 24 h/24, 7 j/7)
    ("notifiers", "schedule", "TEXT", None),
    # appareils : procédé qui les a découverts (arp, passive, omada, self, import) et dernière vue par Omada
    ("devices", "source", "TEXT", "UPDATE devices SET source='self' WHERE is_self=1"),
    ("devices", "omada_seen", "REAL", None),
    # carte du réseau, vue vivante : positions épinglées à la souris (vide = placement automatique)
    ("devices", "live_x", "REAL", None),
    ("devices", "live_y", "REAL", None),
]


_IDENT = re.compile(r"[a-z_][a-z0-9_]{0,63}")


log = logging.getLogger(__name__)



# Version du schéma, enregistrée dans la base (PRAGMA user_version). À augmenter à chaque changement de
# schéma (nouvelle colonne, nouvelle table, reprise de données) : une version plus ancienne du programme
# refuse alors d'ouvrir la base, au lieu de l'utiliser à moitié (retour arrière après une mise à jour,
# copie d'une base plus récente).
SCHEMA_VERSION = 2                     # 2 : adresses MAC secondaires (device_macs)


class NewerDatabase(Exception):
    """Base créée ou migrée par une version plus récente de WakeMyLAN."""
    def __init__(self, found: int):
        super().__init__(found)
        self.found = found


def schema_version_of(path) -> int:
    """Version de schéma d'un fichier de base (0 : base d'avant la numérotation, ou absente)."""
    import sqlite3
    try:
        c = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
        try:
            return c.execute("PRAGMA user_version").fetchone()[0]
        finally:
            c.close()
    except sqlite3.Error:
        return 0

class Database:
    def __init__(self):
        self.conn: aiosqlite.Connection | None = None
        self._settings: dict = {}
        self.lock = asyncio.Lock()          # écritures sérialisées (voir transaction)
        self._tx_owner = None

    async def connect(self):
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        if not DB_PATH.exists() and LEGACY_DB_PATH.exists():
            # base créée avant le renommage : on la renomme avec ses fichiers WAL / SHM
            for suffix in ("", "-wal", "-shm"):
                old = LEGACY_DB_PATH.with_name(LEGACY_DB_PATH.name + suffix)
                if old.exists():
                    old.rename(DB_PATH.with_name(DB_PATH.name + suffix))
        self.conn = await aiosqlite.connect(DB_PATH)
        self.conn.row_factory = aiosqlite.Row
        await self.conn.execute("PRAGMA journal_mode=WAL")
        await self.conn.execute("PRAGMA foreign_keys=ON")
        await self.conn.execute("PRAGMA synchronous=NORMAL")
        # le fichier -wal est ramené à 32 Mo au plus après chaque point de contrôle (sinon il garde
        # la taille atteinte lors d'une grosse purge)
        await self.conn.execute("PRAGMA journal_size_limit=33554432")
        await self.conn.executescript(SCHEMA)
        # migrations et reprises de données en une seule transaction : un arrêt en cours de route
        # (coupure de courant…) ne laisse pas une colonne ajoutée sans sa reprise
        async with self.conn.execute("PRAGMA user_version") as cur:
            found = (await cur.fetchone())[0]
        if found > SCHEMA_VERSION:
            await self.conn.close()
            self.conn = None
            raise NewerDatabase(found)
        await self.conn.execute("BEGIN IMMEDIATE")
        for table, col, ddl, backfill in MIGRATIONS:
            async with self.conn.execute(f"PRAGMA table_info({table})") as cur:
                cols = {r[1] for r in await cur.fetchall()}
            if col not in cols:
                await self.conn.execute(f"ALTER TABLE {table} ADD COLUMN {col} {ddl}")
                if backfill:
                    await self.conn.execute(backfill)
        # agrégats journaliers (historique 90 jours de la page de statut), repris une seule fois
        async with self.conn.execute("SELECT EXISTS(SELECT 1 FROM monitor_daily) AS d, "
                                     "EXISTS(SELECT 1 FROM heartbeats) AS h") as cur:
            d, h = await cur.fetchone()
        if not d and h:
            await self.conn.execute(
                "INSERT INTO monitor_daily(monitor_id, day, up, down, maint, lat_sum, lat_n) "
                "SELECT monitor_id, date(ts, 'unixepoch', 'localtime'), SUM(status IN (1,2,4)), SUM(status=0), "
                "SUM(status=3), COALESCE(SUM(latency), 0), COUNT(latency) FROM heartbeats GROUP BY 1, 2")
        # chaque appareil connaît au moins son IP principale
        await self.conn.execute("INSERT OR IGNORE INTO device_ips(device_id, ip, first_seen, last_seen) "
                                "SELECT id, ip, first_seen, last_seen FROM devices WHERE ip IS NOT NULL")
        # sessions enregistrées en clair (avant la 0.17.1) : fermées, car des sauvegardes peuvent les contenir
        await self.conn.execute("DELETE FROM sessions WHERE token NOT LIKE 'h:%'")
        # sondes de bases de données créées avant la 0.17.1 : leur comportement est gardé (certificat non
        # vérifié, sauf MongoDB avec identifiant), et l'option apparaît telle quelle dans l'interface
        async with self.conn.execute("SELECT id, type, config FROM monitors "
                                     "WHERE type IN ('mysql', 'mongodb', 'postgres', 'redis')") as cur:
            probes = await cur.fetchall()
        for mid, mtype, text in probes:
            try:
                cfg = json.loads(text or "{}")
            except ValueError:
                continue
            if cfg.get("tls") and "verify_tls" not in cfg:
                cfg["verify_tls"] = mtype == "mongodb" and bool(cfg.get("username"))
                await self.conn.execute("UPDATE monitors SET config=? WHERE id=?", (json.dumps(cfg), mid))
        await self.conn.execute(f"PRAGMA user_version={SCHEMA_VERSION}")
        await self.conn.commit()
        await self._load_settings()

    async def close(self):
        if self.conn:
            await self.conn.close()
            self.conn = None

    # --- requêtes génériques -------------------------------------------
    async def all(self, sql, params=()):
        async with self.conn.execute(sql, params) as cur:
            return [dict(r) for r in await cur.fetchall()]

    async def one(self, sql, params=()):
        async with self.conn.execute(sql, params) as cur:
            r = await cur.fetchone()
            return dict(r) if r else None

    def _in_tx(self) -> bool:
        # la transaction appartient à la tâche qui l'a ouverte (pas aux tâches lancées pendant
        # celle-ci : leurs écritures attendent la fin de la transaction, sans y être mêlées)
        return self._tx_owner is not None and asyncio.current_task() is self._tx_owner

    async def run(self, sql, params=()):
        """Écriture validée immédiatement (ou à la fin de la transaction en cours). Retourne lastrowid."""
        return (await self.execute(sql, params))[0]

    async def execute(self, sql, params=()) -> tuple[int, int]:
        """Comme run, mais retourne (lastrowid, rowcount)."""
        if self._in_tx():
            cur = await self.conn.execute(sql, params)
            return cur.lastrowid, cur.rowcount
        async with self.lock:
            try:
                cur = await self.conn.execute(sql, params)
                await self.conn.commit()
            except BaseException:
                await self._rollback()
                raise
            return cur.lastrowid, cur.rowcount

    async def _rollback(self):
        try:
            await self.conn.rollback()
        except Exception:
            pass

    @asynccontextmanager
    async def transaction(self):
        """Bloc d'écritures atomique : tout est validé à la fin, ou rien en cas d'erreur."""
        if self._in_tx():
            yield
            return
        async with self.lock:
            self._tx_owner = asyncio.current_task()
            try:
                await self.conn.execute("BEGIN IMMEDIATE")
                yield
                await self.conn.commit()
            except BaseException:
                await self._rollback()
                raise
            finally:
                self._tx_owner = None

    @staticmethod
    def _check_names(*names):
        """Défense en profondeur : seuls des noms de table / colonne écrits dans le code sont admis."""
        for n in names:
            if not _IDENT.fullmatch(n):
                raise ValueError(f"Identifiant SQL refusé : {n!r}")

    async def insert(self, table, data: dict):
        self._check_names(table, *data)
        cols = ",".join(data)
        marks = ",".join("?" for _ in data)
        return await self.run(f"INSERT INTO {table}({cols}) VALUES({marks})", tuple(data.values()))

    async def update(self, table, row_id, data: dict):
        if not data:
            return
        self._check_names(table, *data)
        sets = ",".join(f"{k}=?" for k in data)
        await self.run(f"UPDATE {table} SET {sets} WHERE id=?", (*data.values(), row_id))

    # --- paramètres ------------------------------------------------------
    async def _load_settings(self):
        rows = await self.all("SELECT key, value FROM settings")
        stored = {r["key"]: json.loads(r["value"]) for r in rows}
        self._settings = dict(DEFAULT_SETTINGS)
        for k, v in stored.items():
            if k in DEFAULT_SETTINGS:
                try:                                   # valeur invalide en base : valeur par défaut
                    self._settings[k] = normalize_setting(k, v)
                except (TypeError, ValueError, OverflowError):
                    log.warning("Paramètre %s invalide en base (%r) : valeur par défaut utilisée", k, v)

    @property
    def settings(self) -> dict:
        return dict(self._settings)

    def setting(self, key):
        return self._settings.get(key, DEFAULT_SETTINGS.get(key))

    async def save_settings(self, values: dict):
        """Enregistre des paramètres (vérifiés : ValueError si l'un est invalide, rien n'est écrit).
        Le cache n'est mis à jour qu'après l'écriture effective en base."""
        clean = {k: (str(v or "") if k in SECRET_SETTINGS else normalize_setting(k, v))
                 for k, v in values.items() if k in DEFAULT_SETTINGS}
        async with self.transaction():
            for k, v in clean.items():
                await self.run(
                    "INSERT INTO settings(key, value) VALUES(?, ?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                    (k, json.dumps(v)))
        self._settings.update(clean)

    async def purge_old(self):
        """Supprime l'historique expiré, par lots de 5000 lignes : la base n'est jamais bloquée
        longtemps (une seule connexion pour toute l'application), même après une baisse de la durée
        de conservation. Puis le fichier -wal est ramené à sa taille normale."""
        now = time.time()
        hb = now - int(self.setting("heartbeat_retention_days")) * 86400
        ev = now - int(self.setting("event_retention_days")) * 86400
        total = 0
        for table, where, arg in (
                ("heartbeats", "ts < ?", hb), ("device_events", "ts < ?", ev), ("wol_log", "ts < ?", ev),
                ("device_ips", "last_seen < ? AND NOT EXISTS (SELECT 1 FROM devices d WHERE "
                               "d.id = device_ips.device_id AND d.ip IS device_ips.ip)", ev),
                ("sessions", "expires < ?", now)):
            while True:
                n = (await self.execute(f"DELETE FROM {table} WHERE rowid IN "
                                        f"(SELECT rowid FROM {table} WHERE {where} LIMIT 5000)", (arg,)))[1]
                total += max(n, 0)
                if n < 5000:
                    break
                await asyncio.sleep(0.05)               # laisse passer les autres requêtes
        if total > 20000:
            async with self.lock:
                await self.conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        return total


db = Database()
