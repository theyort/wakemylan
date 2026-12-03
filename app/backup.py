"""Sauvegarde : export / import de la configuration (JSON) et copie quotidienne de la base SQLite.

L'export est indépendant des identifiants internes : les appareils sont identifiés par leur MAC,
les groupes / moniteurs / canaux / maintenances / pages de statut par leur nom. L'import fusionne
(met à jour l'existant, crée le reste) et ne supprime jamais rien. Les comptes utilisateurs ne sont
pas exportés (mots de passe).
"""
import asyncio
import json
import logging
import secrets
import sqlite3
import time
from pathlib import Path

from . import __version__
from .config import DATA_DIR, DB_PATH, DEFAULT_SETTINGS, SECRET_SETTINGS
from .db import db
from .notify import TYPES as NOTIFIER_TYPES

log = logging.getLogger(__name__)

BACKUP_DIR = DATA_DIR / "backups"
FORMAT = 1

DEVICE_FIELDS = ("name", "notes", "icon", "known", "favorite", "port", "map_x", "map_y")
MONITOR_FIELDS = ("type", "target", "interval", "retries", "timeout", "enabled", "wol_enabled", "wol_mac",
                  "wol_after", "wol_cooldown", "wol_max_attempts", "wol_window_start", "wol_window_end")
NOTIFIER_FLAGS = ("enabled", "all_monitors", "on_monitor", "on_wol", "on_new_device")
MAINT_FIELDS = ("description", "active", "kind", "start_ts", "end_ts", "weekdays", "start_time", "end_time",
                "all_monitors")


# --------------------------------------------------------------------------------------- export
async def export_config(include_secrets: bool = False) -> dict:
    devices = await db.all("SELECT d.*, p.mac AS parent_mac FROM devices d LEFT JOIN devices p ON p.id = d.parent_id")
    mac_of = {d["id"]: d["mac"] for d in devices}
    groups = await db.all("SELECT * FROM machine_groups ORDER BY name")
    members = await db.all("SELECT group_id, device_id FROM machine_group_members")
    monitors = await db.all("SELECT * FROM monitors ORDER BY name")
    notifiers = await db.all("SELECT * FROM notifiers ORDER BY name")
    notif_name = {n["id"]: n["name"] for n in notifiers}
    mon_name = {m["id"]: m["name"] for m in monitors}
    mon_links = await db.all("SELECT monitor_id, notifier_id FROM monitor_notifiers")
    maints = await db.all("SELECT * FROM maintenances ORDER BY title")
    maint_links = await db.all("SELECT maintenance_id, monitor_id FROM maintenance_monitors")
    pages = await db.all("SELECT * FROM status_pages ORDER BY title")
    page_links = await db.all("SELECT * FROM status_page_monitors ORDER BY position")

    settings = {k: v for k, v in db.settings.items() if include_secrets or k not in SECRET_SETTINGS}

    def monitor_cfg(m):
        cfg = json.loads(m["config"] or "{}")
        if not include_secrets:
            for k in ("password",):
                if k in cfg:
                    cfg[k] = ""
        return cfg

    def notifier_cfg(n):
        cfg = json.loads(n["config"] or "{}")
        if not include_secrets:
            for k in NOTIFIER_TYPES[n["type"]]["secrets"]:
                cfg[k] = ""
        return cfg

    return {
        "format": FORMAT, "app": "wakemylan", "version": __version__, "exported_at": time.time(),
        "includes_secrets": include_secrets,
        "settings": settings,
        "devices": [{"mac": d["mac"], **{k: d[k] for k in DEVICE_FIELDS}, "parent_mac": d["parent_mac"]}
                    for d in devices if any(d[k] for k in DEVICE_FIELDS) or d["parent_mac"]],
        "groups": [{"name": g["name"], "color": g["color"], "description": g["description"],
                    "members": sorted(mac_of[m["device_id"]] for m in members if m["group_id"] == g["id"])}
                   for g in groups],
        "notifiers": [{"name": n["name"], "type": n["type"], "config": notifier_cfg(n),
                       **{k: n[k] for k in NOTIFIER_FLAGS}} for n in notifiers],
        "monitors": [{"name": m["name"], **{k: m[k] for k in MONITOR_FIELDS},
                      "config": monitor_cfg(m),
                      "device_mac": mac_of.get(m["device_id"]),
                      "group": mon_name.get(m["parent_id"]),
                      "group_required": bool(m["group_required"]),
                      "notifiers": [notif_name[l["notifier_id"]] for l in mon_links if l["monitor_id"] == m["id"]]}
                     for m in monitors],
        "maintenances": [{"title": mt["title"], **{k: mt[k] for k in MAINT_FIELDS},
                          "monitors": [mon_name[l["monitor_id"]] for l in maint_links if l["maintenance_id"] == mt["id"]]}
                         for mt in maints],
        "status_pages": [{"title": p["title"], "description": p["description"], "show_latency": p["show_latency"],
                          "enabled": p["enabled"], "period_days": p["period_days"], "page_width": p["page_width"],
                          "monitors": [{"name": mon_name[l["monitor_id"]], "label": l["label"], "w": l["w"],
                                        "h": l["h"], "show_chart": l["show_chart"]}
                                       for l in page_links if l["page_id"] == p["id"]]} for p in pages],
    }


# --------------------------------------------------------------------------------------- import
class ImportError_(Exception):
    pass


async def import_config(data: dict) -> dict:
    """Fusionne une sauvegarde. Retourne le nombre d'éléments créés / mis à jour par catégorie."""
    # "nexora" (0.8.0) et "wol-watchdog" (0.7.0 et antérieures) : sauvegardes faites sous les anciens noms
    if not isinstance(data, dict) or data.get("app") not in ("wakemylan", "nexora", "wol-watchdog") or data.get("format") != FORMAT:
        raise ImportError_("Ce fichier n'est pas une sauvegarde WakeMyLAN compatible")
    stats = {}

    def count(cat, created):
        c = stats.setdefault(cat, {"créés": 0, "mis à jour": 0})
        c["créés" if created else "mis à jour"] += 1

    # paramètres (les secrets vides ne remplacent pas ceux en place)
    settings = {k: v for k, v in (data.get("settings") or {}).items()
                if k in DEFAULT_SETTINGS and not (k in SECRET_SETTINGS and not v)}
    if settings:
        await db.save_settings(settings)
        stats["paramètres"] = {"mis à jour": len(settings)}

    # appareils (par MAC). Un appareil absent est créé hors ligne : il sera complété par la découverte.
    dev_id = {d["mac"]: d["id"] for d in await db.all("SELECT id, mac FROM devices")}
    for d in data.get("devices") or []:
        mac = (d.get("mac") or "").lower()
        if not mac:
            continue
        values = {k: d[k] for k in DEVICE_FIELDS if k in d}
        for k in ("known", "favorite"):
            if k in values:
                values[k] = int(bool(values[k]))
        if mac in dev_id:
            await db.update("devices", dev_id[mac], values)
            count("appareils", False)
        else:
            dev_id[mac] = await db.insert("devices", {"mac": mac, **values, "online": 0, "first_seen": time.time()})
            count("appareils", True)
    for d in data.get("devices") or []:
        mac, parent = (d.get("mac") or "").lower(), (d.get("parent_mac") or "").lower()
        if mac in dev_id:
            await db.update("devices", dev_id[mac], {"parent_id": dev_id.get(parent)})

    # groupes (par nom) — on ajoute les membres, sans en retirer
    grp_id = {g["name"].lower(): g["id"] for g in await db.all("SELECT id, name FROM machine_groups")}
    for g in data.get("groups") or []:
        key = (g.get("name") or "").strip()
        if not key:
            continue
        values = {"color": g.get("color"), "description": g.get("description")}
        if key.lower() in grp_id:
            gid = grp_id[key.lower()]
            await db.update("machine_groups", gid, values)
            count("groupes", False)
        else:
            gid = grp_id[key.lower()] = await db.insert("machine_groups", {"name": key, **values,
                                                                           "created_at": time.time()})
            count("groupes", True)
        for mac in g.get("members") or []:
            if mac.lower() in dev_id:
                await db.run("INSERT OR IGNORE INTO machine_group_members(group_id, device_id) VALUES(?, ?)",
                             (gid, dev_id[mac.lower()]))

    # canaux de notification (par nom + type)
    existing = {(n["name"].lower(), n["type"]): n for n in await db.all("SELECT * FROM notifiers")}
    notif_id = {}
    for n in data.get("notifiers") or []:
        if n.get("type") not in NOTIFIER_TYPES or not n.get("name"):
            continue
        cfg = dict(n.get("config") or {})
        old = existing.get((n["name"].lower(), n["type"]))
        if old:
            prev = json.loads(old["config"] or "{}")
            for k in NOTIFIER_TYPES[n["type"]]["secrets"]:
                cfg[k] = cfg.get(k) or prev.get(k, "")
        values = {"config": json.dumps(cfg), **{k: int(bool(n.get(k))) for k in NOTIFIER_FLAGS}}
        missing = [k for k in NOTIFIER_TYPES[n["type"]]["secrets"] if k == "token" and not cfg.get(k)]
        if missing and n["type"] == "pushover":
            values["enabled"] = 0
            values["last_error"] = "Importé sans son jeton : ressaisissez-le puis réactivez le canal"
        if old:
            await db.update("notifiers", old["id"], values)
            notif_id[n["name"]] = old["id"]
            count("canaux de notification", False)
        else:
            notif_id[n["name"]] = await db.insert("notifiers", {"name": n["name"], "type": n["type"], **values,
                                                                "created_at": time.time()})
            count("canaux de notification", True)
    for n in await db.all("SELECT id, name FROM notifiers"):
        notif_id.setdefault(n["name"], n["id"])

    # moniteurs (par nom)
    mon_id = {m["name"].lower(): m["id"] for m in await db.all("SELECT id, name FROM monitors")}
    for m in data.get("monitors") or []:
        if not m.get("name"):
            continue
        # un champ absent garde sa valeur (ou la valeur par défaut de la base)
        values = {k: m[k] for k in MONITOR_FIELDS if m.get(k) is not None or k in ("target", "wol_mac",
                                                                                     "wol_window_start", "wol_window_end")}
        cfg = dict(m.get("config") or {})
        if m["name"].lower() in mon_id and not cfg.get("password"):
            # export sans secrets : le mot de passe déjà enregistré pour la sonde est conservé
            prev = await db.one("SELECT config FROM monitors WHERE id=?", (mon_id[m["name"].lower()],))
            old_pw = json.loads(prev["config"] or "{}").get("password") if prev else None
            if old_pw:
                cfg["password"] = old_pw
        values["config"] = json.dumps(cfg)
        values["device_id"] = dev_id.get((m.get("device_mac") or "").lower())
        if not values.get("target") and not values["device_id"] and m.get("type") not in ("group", "push"):
            continue
        if m["name"].lower() in mon_id:
            mid = mon_id[m["name"].lower()]
            await db.update("monitors", mid, {**values, "status": -1})
            count("moniteurs", False)
        else:
            mid = mon_id[m["name"].lower()] = await db.insert("monitors", {"name": m["name"], **values,
                                                                           "created_at": time.time()})
            count("moniteurs", True)
        await db.run("DELETE FROM monitor_notifiers WHERE monitor_id=?", (mid,))
        for name in m.get("notifiers") or []:
            if name in notif_id:
                await db.run("INSERT OR IGNORE INTO monitor_notifiers(monitor_id, notifier_id) VALUES(?, ?)",
                             (mid, notif_id[name]))

    # appartenance aux groupes (après création de tous les moniteurs)
    for m in data.get("monitors") or []:
        if m.get("name") and m["name"].lower() in mon_id and "group" in m:
            parent = mon_id.get((m.get("group") or "").lower())
            await db.update("monitors", mon_id[m["name"].lower()],
                            {"parent_id": parent, "group_required": int(m.get("group_required", True))})

    # maintenances (par titre)
    mt_id = {m["title"].lower(): m["id"] for m in await db.all("SELECT id, title FROM maintenances")}
    for mt in data.get("maintenances") or []:
        if not mt.get("title"):
            continue
        values = {k: mt[k] for k in MAINT_FIELDS if mt.get(k) is not None}
        if mt["title"].lower() in mt_id:
            xid = mt_id[mt["title"].lower()]
            await db.update("maintenances", xid, values)
            count("maintenances", False)
        else:
            xid = await db.insert("maintenances", {"title": mt["title"], **values, "created_at": time.time()})
            count("maintenances", True)
        await db.run("DELETE FROM maintenance_monitors WHERE maintenance_id=?", (xid,))
        for name in mt.get("monitors") or []:
            if name.lower() in mon_id:
                await db.run("INSERT OR IGNORE INTO maintenance_monitors(maintenance_id, monitor_id) VALUES(?, ?)",
                             (xid, mon_id[name.lower()]))

    # pages de statut (par titre) — une page importée reçoit un nouveau lien secret
    page_id = {p["title"].lower(): p["id"] for p in await db.all("SELECT id, title FROM status_pages")}
    for p in data.get("status_pages") or []:
        if not p.get("title"):
            continue
        values = {"description": p.get("description"), "show_latency": int(bool(p.get("show_latency", 1))),
                  "enabled": int(bool(p.get("enabled", 1))),
                  "period_days": p.get("period_days") if p.get("period_days") in (1, 7, 30, 90) else 90,
                  "page_width": p.get("page_width") if p.get("page_width") in ("normal", "wide", "full") else "normal"}
        if p["title"].lower() in page_id:
            pid = page_id[p["title"].lower()]
            await db.update("status_pages", pid, values)
            count("pages de statut", False)
        else:
            pid = await db.insert("status_pages", {"title": p["title"], **values, "created_at": time.time(),
                                                   "token": secrets.token_urlsafe(18)})
            count("pages de statut", True)
        await db.run("DELETE FROM status_page_monitors WHERE page_id=?", (pid,))
        for pos, m in enumerate(p.get("monitors") or []):
            if (m.get("name") or "").lower() in mon_id:
                size = lambda k, lo, hi, d: min(hi, max(lo, int(m.get(k) or d))) if str(m.get(k) or d).isdigit() else d
                await db.run("INSERT OR IGNORE INTO status_page_monitors(page_id, monitor_id, label, position, w, h, "
                             "show_chart) VALUES(?,?,?,?,?,?,?)",
                             (pid, mon_id[m["name"].lower()], m.get("label"), pos, size("w", 3, 12, 12),
                              size("h", 1, 8, 1), int(bool(m.get("show_chart")))))
    return stats


# --------------------------------------------------------------------------------------- base SQLite
def _snapshot(dest: Path):
    """Copie cohérente de la base (API de sauvegarde SQLite, sans bloquer le service)."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_suffix(".tmp")
    src = sqlite3.connect(f"file:{DB_PATH}?mode=ro", uri=True)
    dst = sqlite3.connect(tmp)
    try:
        src.backup(dst)
    finally:
        dst.close()
        src.close()
    tmp.replace(dest)


async def snapshot_to(dest: Path):
    await asyncio.get_running_loop().run_in_executor(None, _snapshot, dest)


def list_backups() -> list[dict]:
    if not BACKUP_DIR.exists():
        return []
    return [{"name": p.name, "size": p.stat().st_size, "mtime": p.stat().st_mtime}
            for p in _daily_files()]


def _daily_files() -> list[Path]:
    """Copies quotidiennes, les plus récentes d'abord (anciens noms nexora-* et wol-watchdog-* compris)."""
    prefixes = ("wakemylan-", "nexora-", "wol-watchdog-")
    files = [p for pre in prefixes for p in BACKUP_DIR.glob(pre + "*.db")]
    date = lambda p: next(p.stem[len(pre):] for pre in prefixes if p.stem.startswith(pre))
    return sorted(files, key=date, reverse=True)


async def daily_backup():
    """Une copie par jour, en gardant les `backup_keep` plus récentes."""
    keep = int(db.setting("backup_keep"))
    if keep <= 0:
        return
    dest = BACKUP_DIR / f"wakemylan-{time.strftime('%Y-%m-%d')}.db"
    if not dest.exists():
        await snapshot_to(dest)
        log.info("Sauvegarde quotidienne : %s", dest.name)
    for old in _daily_files()[keep:]:
        old.unlink(missing_ok=True)
