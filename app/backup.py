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
import shutil
import sqlite3
import time
from pathlib import Path

from . import __version__
from .config import DATA_DIR, DB_PATH, DEFAULT_SETTINGS, SECRET_SETTINGS, URL_SETTINGS, normalize_setting
from .db import db
from .netutil import MASK, mask_url, valid_http_url
from .notify import EXPORT_HIDDEN, TYPES as NOTIFIER_TYPES, clean_config as clean_notifier_config, clean_schedule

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
    alt_macs: dict[int, list[str]] = {}
    for r in await db.all("SELECT device_id, mac FROM device_macs ORDER BY mac"):
        alt_macs.setdefault(r["device_id"], []).append(r["mac"])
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
    if not include_secrets:                      # mot de passe écrit dans une adresse (https://compte:secret@hote)
        settings.update({k: mask_url(settings[k]) for k in URL_SETTINGS})

    def monitor_target(m):
        return m["target"] if include_secrets else mask_url(m["target"])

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
            for k in (*NOTIFIER_TYPES[n["type"]]["secrets"], *EXPORT_HIDDEN.get(n["type"], ())):
                cfg[k] = ""
            if cfg.get("server"):
                cfg["server"] = mask_url(cfg["server"])
        return cfg

    return {
        "format": FORMAT, "app": "wakemylan", "version": __version__, "exported_at": time.time(),
        "includes_secrets": include_secrets,
        "settings": settings,
        "devices": [{"mac": d["mac"], **{k: d[k] for k in DEVICE_FIELDS}, "parent_mac": d["parent_mac"],
                     **({"macs": alt_macs[d["id"]]} if d["id"] in alt_macs else {})}
                    for d in devices if any(d[k] for k in DEVICE_FIELDS) or d["parent_mac"] or d["id"] in alt_macs],
        "groups": [{"name": g["name"], "color": g["color"], "description": g["description"],
                    "members": sorted(mac_of[m["device_id"]] for m in members if m["group_id"] == g["id"])}
                   for g in groups],
        "notifiers": [{"name": n["name"], "type": n["type"], "config": notifier_cfg(n),
                       **{k: n[k] for k in NOTIFIER_FLAGS},
                       "schedule": json.loads(n["schedule"]) if n["schedule"] else None} for n in notifiers],
        "monitors": [{"name": m["name"], **{k: m[k] for k in MONITOR_FIELDS}, "target": monitor_target(m),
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


_MAX_TS = 4102444800                     # 1er janvier 2100


def _validate(data: dict) -> dict:
    """Vérifie toute la sauvegarde AVANT d'écrire quoi que ce soit. Retourne les moniteurs nettoyés
    (par nom). Lève ImportError_ avec un message clair au premier élément invalide."""
    from pydantic import ValidationError
    from .api import MaintenanceIn, MonitorIn  # import local : api importe ce module
    from .maintenance import parse_days
    from .netutil import normalize_mac

    def lst(key):
        v = data.get(key) or []
        if not isinstance(v, list) or not all(isinstance(x, dict) for x in v):
            raise ImportError_(f"Sauvegarde invalide : « {key} » doit être une liste d'objets")
        return v

    st = data.get("settings") or {}
    if not isinstance(st, dict):
        raise ImportError_("Sauvegarde invalide : « settings »")
    for k, v in st.items():
        if k in DEFAULT_SETTINGS and k not in SECRET_SETTINGS:
            try:
                normalize_setting(k, v)
            except (TypeError, ValueError, OverflowError):
                raise ImportError_(f"Paramètre « {k} » invalide : {v!r}")
            if k in URL_SETTINGS and str(v or "").strip() and not valid_http_url(str(v).strip()):
                raise ImportError_(f"Paramètre « {k} » invalide : {v!r}")
    for d in lst("devices"):
        if d.get("mac"):
            try:
                normalize_mac(str(d["mac"]))
            except Exception:
                raise ImportError_(f"Appareil : adresse MAC invalide ({d['mac']!r})")
        if not isinstance(d.get("macs") or [], list):
            raise ImportError_(f"Appareil {d.get('mac')} : MAC secondaires invalides")
        for m in d.get("macs") or []:
            try:
                normalize_mac(str(m))
            except Exception:
                raise ImportError_(f"Appareil {d.get('mac')} : adresse MAC secondaire invalide ({m!r})")
    for g in lst("groups"):
        if not isinstance(g.get("members") or [], list):
            raise ImportError_(f"Groupe « {g.get('name')} » : membres invalides")
    lst("notifiers")
    monitors = {}
    for m in lst("monitors"):
        name = m.get("name")
        if not name:
            continue
        if not m.get("target") and not m.get("device_mac") and m.get("type") not in ("group", "push"):
            continue                               # ignoré à l'import (aucune cible)
        fields = {k: m[k] for k in MONITOR_FIELDS if m.get(k) is not None}
        try:
            mi = MonitorIn(name=str(name), config=m.get("config") or {}, group_required=bool(m.get("group_required", True)),
                           device_id=1 if m.get("device_mac") else None, **fields)
        except (ValidationError, TypeError, ValueError) as e:
            msg = e.errors()[0]["msg"] if isinstance(e, ValidationError) else str(e)
            raise ImportError_(f"Moniteur « {name} » invalide : {msg}")
        monitors[str(name).lower()] = mi
    maints = {}
    for mt in lst("maintenances"):
        title = mt.get("title")
        if not title:
            continue
        # mêmes règles que la saisie : une plage illisible arrêterait la surveillance des moniteurs visés
        try:
            mi = MaintenanceIn(title=str(title), description=mt.get("description"),
                               active=bool(mt.get("active", True)), kind=mt.get("kind") or "once",
                               start_ts=mt.get("start_ts"), end_ts=mt.get("end_ts"),
                               weekdays=sorted(parse_days(mt.get("weekdays"))), start_time=mt.get("start_time"),
                               end_time=mt.get("end_time"), all_monitors=bool(mt.get("all_monitors")),
                               monitors=[0])           # moniteurs (par nom) : rattachés à l'import
        except (ValidationError, TypeError, ValueError) as e:
            msg = e.errors()[0]["msg"] if isinstance(e, ValidationError) else str(e)
            raise ImportError_(f"Maintenance « {title} » invalide : {msg}")
        maints[str(title).lower()] = mi
    for p in lst("status_pages"):
        if not isinstance(p.get("monitors") or [], list):
            raise ImportError_(f"Page de statut « {p.get('title')} » invalide")
    return {"monitors": monitors, "maintenances": maints}


from .netutil import normalize_mac  # noqa: E402


async def import_config(data: dict) -> dict:
    """Fusionne une sauvegarde, en une seule transaction : en cas d'erreur, rien n'est modifié.
    Retourne le nombre d'éléments créés / mis à jour par catégorie."""
    # "nexora" (0.8.0) et "wol-watchdog" (0.7.0 et antérieures) : sauvegardes faites sous les anciens noms
    if not isinstance(data, dict) or data.get("app") not in ("wakemylan", "nexora", "wol-watchdog") or data.get("format") != FORMAT:
        raise ImportError_("Ce fichier n'est pas une sauvegarde WakeMyLAN compatible")
    checked = _validate(data)
    try:
        async with db.transaction():
            return await _import(data, checked)
    except BaseException:
        await db._load_settings()                  # paramètres annulés avec le reste
        raise


_SECRET_ANCHORS = (
    (("backup_smb_password",), ("backup_smb_path", "backup_smb_username")),
    (("omada_client_secret",), ("omada_url", "omada_client_id")),
    (("opnsense_secret",), ("opnsense_url", "opnsense_key")),
    (("influx_token", "influx_password"), ("influx_url", "influx_username")),
    (("mqtt_password",), ("mqtt_host", "mqtt_port", "mqtt_username")),
)


async def _import(data: dict, checked: dict) -> dict:
    stats = {}

    def count(cat, created):
        c = stats.setdefault(cat, {"créés": 0, "mis à jour": 0})
        c["créés" if created else "mis à jour"] += 1

    # paramètres (les secrets vides ne remplacent pas ceux en place)
    settings = {k: v for k, v in (data.get("settings") or {}).items()
                if k in DEFAULT_SETTINGS and not (k in SECRET_SETTINGS and not v)}
    # adresse masquée par un export sans secrets : celle en place est gardée si c'est la même une fois masquée
    for k in URL_SETTINGS:
        if MASK in str(settings.get(k) or "") and mask_url(db.setting(k)) == settings[k]:
            settings[k] = db.setting(k)
    # un secret en place ne suit pas un changement de serveur apporté par le fichier : il est effacé (à
    # ressaisir) plutôt qu'envoyé à une adresse qu'on n'a pas choisie. Chacun à part : un mot de passe fourni
    # par le fichier n'autorise pas l'envoi du jeton en place
    for secrets_, anchors in _SECRET_ANCHORS:
        kept = [k for k in secrets_ if db.setting(k) and k not in settings]
        if kept and any(k in settings and str(settings[k]).strip() != str(db.setting(k) or "").strip() for k in anchors):
            settings.update({k: "" for k in kept})
            log.warning("Import : %s changé, %s à ressaisir", "/".join(anchors), "/".join(kept))
    if settings:
        await db.save_settings(settings)
        stats["paramètres"] = {"mis à jour": len(settings)}

    # appareils (par MAC). Un appareil absent est créé hors ligne : il sera complété par la découverte.
    # une MAC secondaire (appareils fusionnés) désigne l'appareil qui la porte
    dev_id = {d["mac"]: d["id"] for d in await db.all("SELECT id, mac FROM devices UNION ALL "
                                                      "SELECT device_id, mac FROM device_macs")}
    for d in data.get("devices") or []:
        mac = (d.get("mac") or "").lower()
        if not mac:
            continue
        mac = normalize_mac(mac)
        values = {k: d[k] for k in DEVICE_FIELDS if k in d}
        for k in ("known", "favorite"):
            if k in values:
                values[k] = int(bool(values[k]))
        if mac in dev_id:
            await db.update("devices", dev_id[mac], values)
            count("appareils", False)
        else:
            dev_id[mac] = await db.insert("devices", {"mac": mac, **values, "online": 0, "first_seen": time.time(),
                                                      "source": "import"})
            count("appareils", True)
    # MAC secondaires : ajoutées si elles ne désignent pas déjà un appareil (qu'on ne fusionne pas d'office)
    for d in data.get("devices") or []:
        mac = normalize_mac(str(d.get("mac") or "")) if d.get("mac") else ""
        for alt in d.get("macs") or []:
            alt = normalize_mac(str(alt))
            if mac in dev_id and alt not in dev_id:
                await db.run("INSERT INTO device_macs(mac, device_id) VALUES(?, ?)", (alt, dev_id[mac]))
                dev_id[alt] = dev_id[mac]
    for d in data.get("devices") or []:
        mac, parent = (d.get("mac") or "").lower(), (d.get("parent_mac") or "").lower()
        mac = normalize_mac(mac) if mac else mac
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
            if isinstance(mac, str) and mac.lower() in dev_id:
                await db.run("INSERT OR IGNORE INTO machine_group_members(group_id, device_id) VALUES(?, ?)",
                             (gid, dev_id[mac.lower()]))

    # canaux de notification (par nom + type)
    existing = {(n["name"].lower(), n["type"]): n for n in await db.all("SELECT * FROM notifiers")}
    notif_id = {}
    for n in data.get("notifiers") or []:
        if n.get("type") not in NOTIFIER_TYPES or not n.get("name"):
            continue
        spec = NOTIFIER_TYPES[n["type"]]
        raw = n.get("config") if isinstance(n.get("config"), dict) else {}
        cfg = {k: str(raw.get(k) or "").strip() for k in spec["defaults"]}
        old = existing.get((n["name"].lower(), n["type"]))
        if old:
            # champs retirés d'un export sans secrets (sujet ntfy, adresse du webhook) : ceux en place
            prev = json.loads(old["config"] or "{}")
            for k in EXPORT_HIDDEN.get(n["type"], ()):
                cfg[k] = cfg[k] or str(prev.get(k, ""))
            if MASK in cfg.get("server", "") and mask_url(prev.get("server")) == cfg["server"]:
                cfg["server"] = prev["server"]
            # secrets en place repris seulement si la destination (serveur, compte, adresse) est la même
            if all(cfg[k] == str(prev.get(k, "")) for k in spec["anchors"]):
                for k in spec["secrets"]:
                    cfg[k] = cfg[k] or prev.get(k, "")
        error = None
        try:
            cfg = clean_notifier_config(n["type"], cfg)          # mêmes règles qu'à la saisie
        except ValueError as e:
            error = str(e)
        values = {"config": json.dumps(cfg), **{k: int(bool(n.get(k))) for k in NOTIFIER_FLAGS}}
        try:
            values["schedule"] = clean_schedule(n.get("schedule"))
        except ValueError:
            values["schedule"] = None          # plage illisible : 24 h/24 plutôt que plus aucune alerte
        missing = [k for k in spec["required"] if not cfg.get(k)] or MASK in cfg.get("server", "")
        if missing:
            values["enabled"] = 0
            values["last_error"] = "Importé sans son jeton : ressaisissez-le puis réactivez le canal"
        elif error:
            values["enabled"] = 0
            values["last_error"] = f"Importé avec une configuration invalide : {error}"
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
        mi = checked["monitors"].get(str(m.get("name") or "").lower())
        if not mi:
            continue
        # valeurs vérifiées et nettoyées ; un champ absent garde sa valeur (ou la valeur par défaut)
        values = {k: getattr(mi, k) for k in MONITOR_FIELDS
                  if m.get(k) is not None or k in ("target", "wol_mac", "wol_window_start", "wol_window_end")}
        for k in ("enabled", "wol_enabled"):
            if k in values:
                values[k] = int(values[k])
        if MASK in (values.get("target") or "") and m["name"].lower() in mon_id:
            # export sans secrets : adresse masquée (https://compte:•••@…) ; celle en place est gardée si
            # c'est bien la même une fois masquée
            prev = await db.one("SELECT target FROM monitors WHERE id=?", (mon_id[m["name"].lower()],))
            if prev and mask_url(prev["target"]) == values["target"]:
                values["target"] = prev["target"]
        cfg = dict(mi.config)
        if m["name"].lower() in mon_id and not cfg.get("password"):
            # export sans secrets : le mot de passe déjà enregistré est conservé, mais seulement si la sonde
            # vise toujours le même serveur avec le même compte (sinon il partirait vers une autre machine)
            prev = await db.one("SELECT type, target, device_id, config FROM monitors WHERE id=?",
                                (mon_id[m["name"].lower()],))
            pc = json.loads(prev["config"] or "{}") if prev else {}
            same = (prev and prev["type"] == mi.type and (prev["target"] or None) == (mi.target or None)
                    and prev["device_id"] == dev_id.get((m.get("device_mac") or "").lower())
                    and pc.get("port") == cfg.get("port") and pc.get("username") == cfg.get("username"))
            if same and pc.get("password"):
                cfg["password"] = pc["password"]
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
            if isinstance(name, str) and name in notif_id:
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
        mi = checked["maintenances"].get(str(mt.get("title") or "").lower())
        if not mi:
            continue
        values = {"description": mi.description, "active": int(mi.active), "kind": mi.kind, "start_ts": mi.start_ts,
                  "end_ts": mi.end_ts, "weekdays": ",".join(str(d) for d in mi.weekdays) or None,
                  "start_time": mi.start_time, "end_time": mi.end_time, "all_monitors": int(mi.all_monitors)}
        if mt["title"].lower() in mt_id:
            xid = mt_id[mt["title"].lower()]
            await db.update("maintenances", xid, values)
            count("maintenances", False)
        else:
            xid = await db.insert("maintenances", {"title": mt["title"], **values, "created_at": time.time()})
            count("maintenances", True)
        await db.run("DELETE FROM maintenance_monitors WHERE maintenance_id=?", (xid,))
        for name in mt.get("monitors") or []:
            if isinstance(name, str) and name.lower() in mon_id:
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
            if isinstance(m, dict) and str(m.get("name") or "").lower() in mon_id:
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
    tmp.unlink(missing_ok=True)                      # reste d'une copie interrompue : on repart de zéro
    # place libre : au moins deux fois la taille de la base (sinon la carte SD serait remplie et la
    # base principale ne pourrait plus écrire)
    need = 2 * sum(p.stat().st_size for p in (DB_PATH, DB_PATH.with_name(DB_PATH.name + "-wal")) if p.exists())
    if shutil.disk_usage(dest.parent).free < need:
        raise OSError(f"Espace disque insuffisant pour copier la base ({need // 1048576} Mo nécessaires)")
    src = sqlite3.connect(f"file:{DB_PATH}?mode=ro", uri=True)
    try:
        dst = sqlite3.connect(tmp)
        try:
            src.backup(dst)
        finally:
            dst.close()
        tmp.replace(dest)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise
    finally:
        src.close()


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


async def daily_backup() -> bool:
    """Une copie par jour, en gardant les `backup_keep` plus récentes. Vrai si une copie vient d'être faite."""
    keep = int(db.setting("backup_keep"))
    if keep <= 0:
        return False
    created = False
    dest = BACKUP_DIR / f"wakemylan-{time.strftime('%Y-%m-%d')}.db"
    if not dest.exists():
        await snapshot_to(dest)
        created = True
        log.info("Sauvegarde quotidienne : %s", dest.name)
    for old in _daily_files()[keep:]:
        old.unlink(missing_ok=True)
    # copies temporaires abandonnées (arrêt brutal pendant une copie, ancien téléchargement)
    for stale in [*BACKUP_DIR.glob("*.tmp"), *BACKUP_DIR.glob("download*.db")]:
        if time.time() - stale.stat().st_mtime > 3600:
            stale.unlink(missing_ok=True)
    return created
