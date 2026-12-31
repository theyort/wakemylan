"""Sauvegarde : export / import de la configuration (JSON) et copie quotidienne de la base SQLite.

L'export est indépendant des identifiants internes : les appareils sont identifiés par leur MAC,
les groupes / moniteurs / canaux / maintenances / pages de statut par leur nom (« key » en plus quand
plusieurs portent le même). L'import fusionne (met à jour l'existant, crée le reste) et ne supprime jamais rien. Les comptes utilisateurs ne sont
pas exportés (mots de passe).
"""
import asyncio
import json
import logging
import math
import re
import secrets
import shutil
import sqlite3
import time
from pathlib import Path

from . import __version__
from . import httpauth
from .checks import SECRET_CONFIG_KEYS
from .config import DATA_DIR, DB_PATH, DEFAULT_SETTINGS, SECRET_SETTINGS, URL_SETTINGS, normalize_setting
from .db import db
from .netutil import MASK, encodable, is_random_mac, mask_url, normalize_mac, oui, valid_http_url
from .notify import EXPORT_HIDDEN, TYPES as NOTIFIER_TYPES, clean_config as clean_notifier_config, clean_schedule

log = logging.getLogger(__name__)

BACKUP_DIR = DATA_DIR / "backups"
FORMAT = 1

DEVICE_FIELDS = ("name", "notes", "icon", "known", "favorite", "port", "map_x", "map_y", "live_x", "live_y")
PUSH_TOKEN_RE = re.compile(r"[A-Za-z0-9_-]{16,64}")
MONITOR_FIELDS = ("type", "target", "interval", "retries", "timeout", "enabled", "wol_enabled", "wol_mac",
                  "wol_after", "wol_cooldown", "wol_max_attempts", "wol_window_start", "wol_window_end")
NOTIFIER_FLAGS = ("enabled", "all_monitors", "on_monitor", "on_wol", "on_new_device")
MAINT_FIELDS = ("description", "active", "kind", "start_ts", "end_ts", "weekdays", "start_time", "end_time",
                "all_monitors")


# --------------------------------------------------------------------------------------- export
def _refs(rows: list[dict], name: str = "name") -> dict[int, str]:
    """Référence unique de chaque élément dans le fichier : son nom, ou « nom (2) » si un autre le porte déjà."""
    names, seen, out = {r[name].lower() for r in rows}, set(), {}
    for r in rows:
        ref, n = r[name], 1
        while ref.lower() in seen or (n > 1 and ref.lower() in names):
            n += 1
            ref = f"{r[name]} ({n})"
        seen.add(ref.lower())
        out[r["id"]] = ref
    return out


async def export_config(include_secrets: bool = False) -> dict:
    devices = await db.all("SELECT d.*, p.mac AS parent_mac FROM devices d LEFT JOIN devices p ON p.id = d.parent_id")
    mac_of = {d["id"]: d["mac"] for d in devices}
    alt_macs: dict[int, list[str]] = {}
    for r in await db.all("SELECT device_id, mac FROM device_macs ORDER BY mac"):
        alt_macs.setdefault(r["device_id"], []).append(r["mac"])
    groups = await db.all("SELECT * FROM machine_groups ORDER BY name")
    members = await db.all("SELECT group_id, device_id FROM machine_group_members")
    monitors = await db.all("SELECT * FROM monitors ORDER BY name, id")
    notifiers = await db.all("SELECT * FROM notifiers ORDER BY name, id")
    notif_name, mon_name = _refs(notifiers), _refs(monitors)
    key = lambda refs, r: {"key": refs[r["id"]]} if refs[r["id"]] != r["name"] else {}
    mon_links = await db.all("SELECT monitor_id, notifier_id FROM monitor_notifiers")
    maints = await db.all("SELECT * FROM maintenances ORDER BY title, id")
    maint_links = await db.all("SELECT maintenance_id, monitor_id FROM maintenance_monitors")
    pages = await db.all("SELECT * FROM status_pages ORDER BY title, id")
    page_links = await db.all("SELECT * FROM status_page_monitors ORDER BY position")

    # appareils cités ailleurs (moniteur, groupe, branchement) : exportés même sans nom ni réglage, sinon
    # l'import ne pourrait pas y rattacher ce qui les cite
    used = ({m["device_id"] for m in monitors} | {m["device_id"] for m in members} | {d["parent_id"] for d in devices}
            | set(alt_macs))
    settings = {k: v for k, v in db.settings.items() if include_secrets or k not in SECRET_SETTINGS}
    if not include_secrets:                      # mot de passe écrit dans une adresse (https://compte:secret@hote)
        settings.update({k: mask_url(settings[k]) for k in URL_SETTINGS})

    def monitor_target(m):
        return m["target"] if include_secrets else mask_url(m["target"])

    def monitor_cfg(m):
        cfg = json.loads(m["config"] or "{}")
        if not include_secrets:
            for k in SECRET_CONFIG_KEYS:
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
                    for d in devices if d["id"] in used or d["parent_mac"] or any(d[k] for k in DEVICE_FIELDS)],
        "groups": [{"name": g["name"], "color": g["color"], "description": g["description"],
                    "members": sorted(mac_of[m["device_id"]] for m in members if m["group_id"] == g["id"])}
                   for g in groups],
        "notifiers": [{"name": n["name"], **key(notif_name, n), "type": n["type"], "config": notifier_cfg(n),
                       **{k: n[k] for k in NOTIFIER_FLAGS},
                       "schedule": json.loads(n["schedule"]) if n["schedule"] else None} for n in notifiers],
        "monitors": [{"name": m["name"], **key(mon_name, m), **{k: m[k] for k in MONITOR_FIELDS},
                      "target": monitor_target(m),
                      # lien Push HTTP : il permet d'envoyer de faux battements, comme un mot de passe
                      **({"push_token": m["push_token"]} if include_secrets and m["push_token"] else {}),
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


MAX_NOTES = 5000                         # notes d'un appareil (deux fiches fusionnées mettent les leurs bout à bout)
_TEXTS = {"name": 100, "notes": MAX_NOTES, "port": 40}


def _check_json(data):
    """Nombres et textes que la base et les réponses de l'API acceptent : ni infini (1e999), ni moitié de
    caractère. Un seul rendrait une page entière illisible pour tout le monde."""
    todo = [data]
    while todo:
        v = todo.pop()
        if isinstance(v, dict):
            todo += [*v.keys(), *v.values()]
        elif isinstance(v, list):
            todo += v
        elif isinstance(v, float) and not math.isfinite(v) or not encodable(v):
            raise ImportError_("Sauvegarde invalide : elle contient un nombre ou un texte illisible")


def _validate(data: dict) -> dict:
    """Vérifie toute la sauvegarde AVANT d'écrire quoi que ce soit, avec les règles de la saisie. Retourne les
    éléments nettoyés : ceux d'une liste gardent leur position (None : ignoré, incomplet). Lève ImportError_
    avec un message clair au premier élément invalide."""
    from fastapi import HTTPException
    from pydantic import ValidationError
    from .api import DEVICE_TYPES_ICONS, DevicePatch, GroupIn, MaintenanceIn, MonitorIn, check_values  # api importe ce module
    from .maintenance import parse_days

    _check_json(data)

    def lst(key):
        v = data.get(key) or []
        if not isinstance(v, list) or not all(isinstance(x, dict) for x in v):
            raise ImportError_(f"Sauvegarde invalide : « {key} » doit être une liste d'objets")
        field = "title" if key in ("maintenances", "status_pages") else "name"
        for x in v:
            for k in (field, "key", "description"):
                if x.get(k) is not None and not isinstance(x[k], str):
                    raise ImportError_(f"Sauvegarde invalide : « {key} » contient un nom ou une description illisible")
        return v

    def mac_of(value, message):
        try:
            return normalize_mac(value if isinstance(value, str) else "")
        except ValueError:
            raise ImportError_(f"{message} ({value!r})")

    def reason(e):
        return e.errors()[0]["msg"] if isinstance(e, ValidationError) else str(e)

    st = data.get("settings") or {}
    if not isinstance(st, dict):
        raise ImportError_("Sauvegarde invalide : « settings »")
    settings = {}
    for k, v in st.items():
        if k in DEFAULT_SETTINGS and k not in SECRET_SETTINGS:
            try:
                settings[k] = normalize_setting(k, v)
            except (TypeError, ValueError, OverflowError):
                raise ImportError_(f"Paramètre « {k} » invalide : {v!r}")
            if k in URL_SETTINGS and str(v or "").strip() and not valid_http_url(str(v).strip()):
                raise ImportError_(f"Paramètre « {k} » invalide : {v!r}")
    try:
        settings = check_values(settings)
    except HTTPException as e:
        raise ImportError_(str(e.detail))
    devices = []
    for d in lst("devices"):
        if not d.get("mac"):
            devices.append(None)
            continue
        mac = mac_of(d["mac"], "Appareil : adresse MAC invalide")
        if not isinstance(d.get("macs") or [], list):
            raise ImportError_(f"Appareil {mac} : MAC secondaires invalides")
        values = {k: d[k] for k in DEVICE_FIELDS if k in d}
        for k, size in _TEXTS.items():
            if isinstance(values.get(k), str):
                values[k] = values[k][:size] or None
        if values.get("icon") and values["icon"] not in DEVICE_TYPES_ICONS:
            del values["icon"]                        # type inconnu de cette version : inchangé
        try:
            values = DevicePatch(**values).model_dump(include=set(values))
        except (ValidationError, TypeError, ValueError) as e:
            raise ImportError_(f"Appareil {mac} invalide : {reason(e)}")
        values.update({k: int(bool(values[k])) for k in ("known", "favorite") if k in values})
        parent = d.get("parent_mac")
        devices.append({"mac": mac, "values": values,
                        "macs": [mac_of(m, f"Appareil {mac} : adresse MAC secondaire invalide") for m in d.get("macs") or []],
                        **({"parent": mac_of(parent, f"Appareil {mac} : adresse MAC invalide") if parent else None}
                           if "parent_mac" in d else {})})
    groups = []
    for g in lst("groups"):
        name = (g.get("name") or "").strip()
        if not isinstance(g.get("members") or [], list):
            raise ImportError_(f"Groupe « {name} » : membres invalides")
        try:
            gi = GroupIn(name=name[:60], color=g.get("color"), description=(g.get("description") or "")[:500] or None) if name else None
        except (ValidationError, TypeError, ValueError) as e:
            raise ImportError_(f"Groupe « {name} » invalide : {reason(e)}")
        groups.append(gi and {"name": gi.name, "values": {"color": gi.color, "description": gi.description},
                              "members": [mac_of(m, f"Groupe « {name} » : adresse MAC invalide") for m in g.get("members") or []]})
    lst("notifiers")
    monitors = []
    for m in lst("monitors"):
        name = m.get("name")
        if not name or (not m.get("target") and not m.get("device_mac") and m.get("type") not in ("group", "push")):
            monitors.append(None)                  # ignoré à l'import (aucune cible)
            continue
        if m.get("device_mac"):
            mac_of(m["device_mac"], f"Moniteur « {name} » : adresse MAC invalide")
        fields = {k: m[k] for k in MONITOR_FIELDS if m.get(k) is not None}
        try:
            mi = MonitorIn(name=str(name), config=m.get("config") or {}, group_required=bool(m.get("group_required", True)),
                           device_id=1 if m.get("device_mac") else None, **fields)
        except (ValidationError, TypeError, ValueError) as e:
            raise ImportError_(f"Moniteur « {name} » invalide : {reason(e)}")
        monitors.append(mi)
    maints = []
    for mt in lst("maintenances"):
        title = mt.get("title")
        if not title:
            maints.append(None)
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
            raise ImportError_(f"Maintenance « {title} » invalide : {reason(e)}")
        maints.append(mi)
    for p in lst("status_pages"):
        if not isinstance(p.get("monitors") or [], list):
            raise ImportError_(f"Page de statut « {p.get('title')} » invalide")
    return {"settings": settings, "devices": devices, "groups": groups, "monitors": monitors, "maintenances": maints}


def _assign(items: list, rows: list[dict], key, same) -> list[dict | None]:
    """Pour chaque élément du fichier, celui déjà en place qu'il met à jour (None : à créer). Plusieurs portent le
    même nom : celui aux mêmes réglages (same) d'abord, sinon le premier libre ; aucun ne sert deux fois."""
    free: dict = {}
    for r in rows:
        free.setdefault(key(r), []).append(r)
    found: list[dict | None] = [None] * len(items)
    for exact in (True, False):
        for i, x in enumerate(items):
            left = free.get(key(x), ()) if found[i] is None else ()
            row = next((r for r in left if not exact or same(x, r)), None)
            if row:
                free[key(x)].remove(row)
                found[i] = row
    return found


def _loops(parents: dict, child: int, parent: int | None) -> bool:
    """Vrai si rattacher `child` à `parent` créerait une boucle."""
    seen = set()
    while parent is not None and parent not in seen:
        if parent == child:
            return True
        seen.add(parent)
        parent = parents.get(parent)
    return False


def _name(x) -> str:
    """Nom comparable d'une ligne de la base ou d'un élément du fichier (seul, ou avec ses valeurs vérifiées)."""
    x = x[0] if isinstance(x, tuple) else x
    return (x["name"] if "name" in x else x["title"]).lower()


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

    def skip(cat):
        c = stats.setdefault(cat, {"créés": 0, "mis à jour": 0})
        c["ignorés"] = c.get("ignorés", 0) + 1

    # paramètres (les secrets vides ne remplacent pas ceux en place)
    settings = {**checked["settings"], **{k: v for k, v in (data.get("settings") or {}).items()
                                          if k in SECRET_SETTINGS and v}}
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
    main_mac = {d["id"]: d["mac"] for d in await db.all("SELECT id, mac FROM devices")}

    async def add_device(mac, values):
        dev_id[mac] = did = await db.insert("devices", {
            "mac": mac, "vendor": oui.lookup(mac), "random_mac": int(is_random_mac(mac)), **values, "online": 0,
            "first_seen": time.time(), "source": "import"})
        main_mac[did] = mac
        count("appareils", True)

    devices = [d for d in checked["devices"] if d]
    entries: dict[int, int] = {}                     # entrées du fichier désignant le même appareil en place
    for d in devices:
        if d["mac"] in dev_id:
            entries[dev_id[d["mac"]]] = entries.get(dev_id[d["mac"]], 0) + 1
    # fichier d'avant une fusion : ses anciennes fiches désignent toutes l'appareil fusionné. Celle de la MAC
    # principale passe d'abord, les autres complètent seulement les champs vides ; aucune n'en efface un
    second = lambda d: d["mac"] in dev_id and main_mac[dev_id[d["mac"]]] != d["mac"]
    devices.sort(key=second)
    for d in devices:
        if d["mac"] not in dev_id:
            await add_device(d["mac"], d["values"])
            continue
        did, values = dev_id[d["mac"]], d["values"]
        if second(d):
            row = await db.one("SELECT * FROM devices WHERE id=?", (did,))
            values = {k: v for k, v in values.items() if v and not row[k]}
        elif entries.get(did, 0) > 1:
            values = {k: v for k, v in values.items() if v}
        await db.update("devices", did, values)
        count("appareils", False)
    # MAC secondaires : ajoutées si elles ne désignent pas déjà un appareil (qu'on ne fusionne pas d'office)
    for d in devices:
        for alt in d["macs"]:
            if alt not in dev_id:
                await db.run("INSERT INTO device_macs(mac, device_id) VALUES(?, ?)", (alt, dev_id[d["mac"]]))
                dev_id[alt] = dev_id[d["mac"]]
    # appareils cités sans être décrits (fichier d'une ancienne version) : créés, pour ne perdre ni moniteur,
    # ni membre d'un groupe, ni branchement
    cited = [d.get("parent") for d in devices] + [m for g in checked["groups"] if g for m in g["members"]] + [
        normalize_mac(m["device_mac"]) for m, mi in zip(data.get("monitors") or [], checked["monitors"])
        if mi and mi.device_id and m.get("device_mac")]
    for mac in dict.fromkeys(m for m in cited if m):
        if mac not in dev_id:
            await add_device(mac, {})
    # branchements : ceux du fichier remplacent ceux en place, sauf s'ils créent une boucle
    parents = {d["id"]: d["parent_id"] for d in await db.all("SELECT id, parent_id FROM devices")}
    before = dict(parents)
    plugged = [(dev_id[d["mac"]], dev_id.get(d["parent"]), second(d)) for d in devices if "parent" in d]
    for did, _, extra in plugged:
        if not extra:
            parents[did] = None
    for did, parent, extra in plugged:
        if parent is None or extra and parents[did]:
            continue
        parents[did] = next((p for p in (parent, before[did]) if p and not _loops(parents, did, p)), None)
    for did, parent in parents.items():
        if parent != before[did]:
            await db.update("devices", did, {"parent_id": parent})

    # groupes (par nom) — on ajoute les membres, sans en retirer
    grp_id = {g["name"].lower(): g["id"] for g in await db.all("SELECT id, name FROM machine_groups")}
    for g in checked["groups"]:
        if not g:
            continue
        key, values = g["name"], g["values"]
        if key.lower() in grp_id:
            gid = grp_id[key.lower()]
            await db.update("machine_groups", gid, values)
            count("groupes", False)
        else:
            gid = grp_id[key.lower()] = await db.insert("machine_groups", {"name": key, **values,
                                                                           "created_at": time.time()})
            count("groupes", True)
        for mac in g["members"]:
            await db.run("INSERT OR IGNORE INTO machine_group_members(group_id, device_id) VALUES(?, ?)",
                         (gid, dev_id[mac]))

    # canaux de notification (par nom + type)
    ref = lambda x: (x.get("key") or x["name"]).lower()
    known = lambda n: isinstance(n.get("type"), str) and n["type"] in NOTIFIER_TYPES and n.get("name")
    channels = [n for n in data.get("notifiers") or [] if known(n)]
    for _ in range(len(data.get("notifiers") or []) - len(channels)):
        skip("canaux de notification")
    rows = await db.all("SELECT * FROM notifiers ORDER BY id")
    notif_id = {}
    # même nom et même type ; plusieurs : celui aux mêmes réglages non secrets
    olds = _assign(channels, rows, lambda n: (n["name"].lower(), n["type"]), lambda n, r: isinstance(n.get("config"), dict) and all(
        str(v or "") == str(n["config"].get(k) or "") for k, v in json.loads(r["config"] or "{}").items()
        if k not in NOTIFIER_TYPES[r["type"]]["secrets"] and n["config"].get(k)))
    for n, old in zip(channels, olds):
        spec = NOTIFIER_TYPES[n["type"]]
        raw = n.get("config") if isinstance(n.get("config"), dict) else {}
        cfg = {k: str(raw.get(k) or "").strip() for k in spec["defaults"]}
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
            notif_id.setdefault(ref(n), old["id"])
            count("canaux de notification", False)
        else:
            nid = await db.insert("notifiers", {"name": n["name"], "type": n["type"], **values, "created_at": time.time()})
            notif_id.setdefault(ref(n), nid)
            count("canaux de notification", True)
    for n in rows:
        notif_id.setdefault(n["name"].lower(), n["id"])

    # moniteurs (par nom)
    monitors = [(m, mi) for m, mi in zip(data.get("monitors") or [], checked["monitors"]) if mi]
    for _ in range(len(checked["monitors"]) - len(monitors)):
        skip("moniteurs")
    device_of = lambda m, mi: dev_id[normalize_mac(m["device_mac"])] if mi.device_id and m.get("device_mac") else None
    rows = await db.all("SELECT * FROM monitors ORDER BY id")
    olds = _assign(monitors, rows, _name, lambda x, r: (
        r["type"] == x[1].type and r["device_id"] == device_of(*x)
        and x[1].target in (r["target"] or None, mask_url(r["target"]))))
    mon_id, joined = {}, []
    for (m, mi), old in zip(monitors, olds):
        # valeurs vérifiées et nettoyées ; un champ absent garde sa valeur (ou la valeur par défaut)
        values = {k: getattr(mi, k) for k in MONITOR_FIELDS
                  if m.get(k) is not None or k in ("target", "wol_mac", "wol_window_start", "wol_window_end")}
        for k in ("enabled", "wol_enabled"):
            if k in values:
                values[k] = int(values[k])
        # export sans secrets : adresse masquée (https://compte:•••@…) ; celle en place est gardée si
        # c'est bien la même une fois masquée
        if old and MASK in (values.get("target") or "") and mask_url(old["target"]) == values["target"]:
            values["target"] = old["target"]
        cfg = dict(mi.config)
        values["device_id"] = device_of(m, mi)
        k = httpauth.secret_key(cfg)
        if old and k and not cfg.get(k):
            # export sans secrets : le mot de passe déjà enregistré est conservé, mais seulement si la sonde
            # vise toujours le même serveur avec le même compte (sinon il partirait vers une autre machine)
            pc = json.loads(old["config"] or "{}")
            same = (old["type"] == mi.type and (old["target"] or None) == (mi.target or None)
                    and old["device_id"] == values["device_id"]
                    and httpauth.destination(old["target"], pc) == httpauth.destination(mi.target, cfg))
            if same and pc.get(k):
                cfg[k] = pc[k]
        values["config"] = json.dumps(cfg)
        # lien Push HTTP : celui en place, sinon celui du fichier (export avec secrets), sinon un nouveau
        values["push_token"] = None
        if mi.type == "push":
            token = m.get("push_token") if isinstance(m.get("push_token"), str) else ""
            if not PUSH_TOKEN_RE.fullmatch(token) or await db.one("SELECT 1 FROM monitors WHERE push_token=?", (token,)):
                token = secrets.token_urlsafe(24)
            values["push_token"] = (old or {}).get("push_token") or token
        if old:
            mid = old["id"]
            await db.update("monitors", mid, {**values, "status": -1})
            count("moniteurs", False)
        else:
            mid = await db.insert("monitors", {"name": m["name"], **values, "created_at": time.time()})
            count("moniteurs", True)
        mon_id.setdefault(ref(m), mid)
        if "group" in m:
            joined.append((mid, str(m["group"] or "").lower(), int(mi.group_required)))
        await db.run("DELETE FROM monitor_notifiers WHERE monitor_id=?", (mid,))
        for name in m.get("notifiers") or []:
            if isinstance(name, str) and name.lower() in notif_id:
                await db.run("INSERT OR IGNORE INTO monitor_notifiers(monitor_id, notifier_id) VALUES(?, ?)",
                             (mid, notif_id[name.lower()]))
    for m in rows:
        mon_id.setdefault(m["name"].lower(), m["id"])

    # appartenance aux groupes (après création de tous les moniteurs) : le parent est bien un groupe, sans boucle
    rows = await db.all("SELECT id, type, parent_id FROM monitors")
    is_group, parents = {r["id"] for r in rows if r["type"] == "group"}, {r["id"]: r["parent_id"] for r in rows}
    parents.update({mid: None for mid, _, _ in joined})
    for mid, group, required in joined:
        parent = mon_id.get(group)
        if parent in is_group and not _loops(parents, mid, parent):
            parents[mid] = parent
        await db.update("monitors", mid, {"parent_id": parents[mid], "group_required": required})

    # maintenances (par titre)
    maints = [(mt, mi) for mt, mi in zip(data.get("maintenances") or [], checked["maintenances"]) if mi]
    olds = _assign(maints, await db.all("SELECT * FROM maintenances ORDER BY id"), _name, lambda x, r: all(
        r[k] == getattr(x[1], k) for k in ("kind", "start_ts", "end_ts", "start_time", "end_time")))
    for (mt, mi), old in zip(maints, olds):
        values = {"description": mi.description, "active": int(mi.active), "kind": mi.kind, "start_ts": mi.start_ts,
                  "end_ts": mi.end_ts, "weekdays": ",".join(str(d) for d in mi.weekdays) or None,
                  "start_time": mi.start_time, "end_time": mi.end_time, "all_monitors": int(mi.all_monitors)}
        if old:
            xid = old["id"]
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
    pages = [p for p in data.get("status_pages") or [] if p.get("title")]
    olds = _assign(pages, await db.all("SELECT * FROM status_pages ORDER BY id"), _name,
                   lambda p, r: (p.get("description") or None) == (r["description"] or None))
    for p, old in zip(pages, olds):
        values = {"description": p.get("description"), "show_latency": int(bool(p.get("show_latency", 1))),
                  "enabled": int(bool(p.get("enabled", 1))),
                  "period_days": p.get("period_days") if p.get("period_days") in (1, 7, 30, 90) else 90,
                  "page_width": p.get("page_width") if p.get("page_width") in ("normal", "wide", "full") else "normal"}
        if old:
            pid = old["id"]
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
                             (pid, mon_id[m["name"].lower()], str(m.get("label") or "")[:100] or None, pos, size("w", 3, 12, 12),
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
    # une copie datée du futur (horloge fausse un jour) compte comme la plus ancienne : elle ne doit pas
    # faire supprimer chaque nouvelle copie
    tomorrow = time.strftime("%Y-%m-%d", time.localtime(time.time() + 86400))
    return sorted(files, key=lambda p: (date(p) <= tomorrow, date(p)), reverse=True)


async def daily_backup() -> bool:
    """Une copie par jour, en gardant les `backup_keep` plus récentes. Vrai si une copie vient d'être faite."""
    keep = int(db.setting("backup_keep"))
    if keep <= 0:
        return False
    created = False
    dest = BACKUP_DIR / f"wakemylan-{time.strftime('%Y-%m-%d')}.db"
    # les copies en trop d'abord : elles libèrent de la place pour la nouvelle (la plus récente est toujours gardée)
    for old in _daily_files()[keep:]:
        old.unlink(missing_ok=True)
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
