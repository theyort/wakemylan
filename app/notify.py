"""Notifications ntfy et Pushover (étape 2).

Événements :
  monitor_down / monitor_up   changement d'état d'un moniteur   (option on_monitor)
  wol                         réveil envoyé par le watchdog, tentatives épuisées (option on_wol)
  new_device                  nouvel appareil sur le réseau     (option on_new_device)

Les événements liés à un moniteur ne partent que vers les canaux associés à ce moniteur
ou marqués « tous les moniteurs ».
"""
import asyncio
import json
import logging
import time

import httpx

from . import i18n
from .db import db

log = logging.getLogger(__name__)

PUSHOVER_URL = "https://api.pushover.net/1/messages.json"

TYPES = {
    "ntfy": {
        "label": "ntfy",
        "defaults": {"server": "https://ntfy.sh", "topic": "", "token": "", "username": "", "password": ""},
        "secrets": ("token", "password"),
    },
    "pushover": {
        "label": "Pushover",
        "defaults": {"user_key": "", "token": "", "device": "", "sound": ""},
        "secrets": ("token",),
    },
}

# priorité logique -> valeurs propres à chaque service
NTFY_PRIORITY = {"low": 2, "normal": 3, "high": 4, "urgent": 5}
PUSHOVER_PRIORITY = {"low": -1, "normal": 0, "high": 1, "urgent": 1}
NTFY_TAGS = {"monitor_down": ["red_circle"], "monitor_up": ["green_circle"], "wol": ["zap"],
             "new_device": ["new"], "test": ["white_check_mark"]}


class NotifyError(Exception):
    pass


def clean_config(ntype: str, cfg: dict, previous: dict | None = None) -> dict:
    """Valide la configuration. Un secret laissé vide conserve la valeur enregistrée."""
    spec = TYPES.get(ntype)
    if not spec:
        raise ValueError("Type de notification inconnu")
    out = {k: str((cfg or {}).get(k) or "").strip() for k in spec["defaults"]}
    for k in spec["secrets"]:
        if not out[k] and previous:
            out[k] = previous.get(k, "")
    if ntype == "ntfy":
        out["server"] = (out["server"] or "https://ntfy.sh").rstrip("/")
        if not out["server"].startswith(("http://", "https://")):
            raise ValueError("L'adresse du serveur ntfy doit commencer par http:// ou https://")
        if not out["topic"] or "/" in out["topic"]:
            raise ValueError("Indiquez un sujet (topic) ntfy, sans « / »")
    else:
        if len(out["user_key"]) != 30 or len(out["token"]) != 30:
            raise ValueError("La clé utilisateur et le jeton d'application Pushover font 30 caractères")
    return out


def public_config(ntype: str, cfg: dict) -> dict:
    """Configuration renvoyée au navigateur : secrets masqués."""
    spec = TYPES[ntype]
    out = {k: ("" if k in spec["secrets"] else cfg.get(k, "")) for k in spec["defaults"]}
    out["secrets_set"] = {k: bool(cfg.get(k)) for k in spec["secrets"]}
    return out


async def send(ntype: str, cfg: dict, title: str, message: str, priority: str = "normal",
               event: str = "test", link: str | None = None):
    async with httpx.AsyncClient(timeout=10) as c:
        if ntype == "ntfy":
            payload = {"topic": cfg["topic"], "title": title, "message": message,
                       "priority": NTFY_PRIORITY.get(priority, 3), "tags": NTFY_TAGS.get(event, [])}
            if link:
                payload["click"] = link
            headers, auth = {}, None
            if cfg.get("token"):
                headers["Authorization"] = f"Bearer {cfg['token']}"
            elif cfg.get("username"):
                auth = (cfg["username"], cfg.get("password", ""))
            r = await c.post(cfg["server"] + "/", json=payload, headers=headers, auth=auth)
        else:
            data = {"token": cfg["token"], "user": cfg["user_key"], "title": title, "message": message,
                    "priority": PUSHOVER_PRIORITY.get(priority, 0)}
            if cfg.get("device"):
                data["device"] = cfg["device"]
            if cfg.get("sound"):
                data["sound"] = cfg["sound"]
            if link:
                data["url"], data["url_title"] = link, "Ouvrir WakeMyLAN"
            r = await c.post(PUSHOVER_URL, data=data)
    if r.status_code >= 300:
        detail = r.text[:200]
        try:
            j = r.json()
            detail = j.get("error") or ", ".join(j.get("errors", [])) or detail
        except ValueError:
            pass
        err = NotifyError(f"{r.status_code} : {detail}")
        err.status = r.status_code
        raise err


def link_for(path: str) -> str | None:
    base = (db.setting("public_url") or "").rstrip("/")
    return f"{base}/#{path}" if base else None


_tasks: set[asyncio.Task] = set()


def dispatch(event: str, title: str, message: str, priority: str = "normal",
             monitor_id: int | None = None, link: str | None = None):
    """Envoie en arrière-plan : n'attend jamais le réseau (n'interrompt pas les moniteurs)."""
    t = asyncio.create_task(_dispatch(event, title, message, priority, monitor_id, link))
    _tasks.add(t)
    t.add_done_callback(_tasks.discard)


async def _dispatch(event, title, message, priority, monitor_id, link):
    flag = {"monitor_down": "on_monitor", "monitor_up": "on_monitor", "wol": "on_wol",
            "new_device": "on_new_device"}[event]
    sql = f"SELECT * FROM notifiers WHERE enabled=1 AND {flag}=1"
    params: tuple = ()
    if monitor_id is not None:
        sql += (" AND (all_monitors=1 OR id IN "
                "(SELECT notifier_id FROM monitor_notifiers WHERE monitor_id=?))")
        params = (monitor_id,)
    try:
        targets = await db.all(sql, params)
    except Exception:
        log.exception("Lecture des canaux de notification impossible")
        return
    lang = db.setting("notify_lang") or "fr"
    title, message = i18n.tx(title, lang), i18n.tx(message, lang)
    # canaux en parallèle : un service lent ou en panne ne retarde pas les autres
    await asyncio.gather(*(_send_retry(n, title, message, priority, event, link) for n in targets),
                         return_exceptions=True)


RETRY_DELAYS = (30, 120, 600)          # nouvelles tentatives après une panne réseau (≈ 12 min en tout)


async def _send_retry(n, title, message, priority, event, link):
    """Envoi avec nouvelles tentatives : une coupure Internet de quelques minutes survient souvent en
    même temps que les pannes signalées. Une erreur 4xx (configuration refusée) n'est pas réessayée."""
    for attempt in range(len(RETRY_DELAYS) + 1):
        try:
            await send(n["type"], json.loads(n["config"]), title, message, priority, event, link)
            await db.run("UPDATE notifiers SET last_sent=?, last_error=NULL WHERE id=?", (time.time(), n["id"]))
            return
        except asyncio.CancelledError:
            raise
        except Exception as e:
            err = str(e) or e.__class__.__name__
            status = getattr(e, "status", None)
            final = attempt == len(RETRY_DELAYS) or (status is not None and 400 <= status < 500 and status != 429)
            log.warning("Notification « %s » (%s) échouée : %s%s", n["name"], n["type"], err,
                        "" if final else f" (nouvel essai dans {RETRY_DELAYS[attempt]} s)")
            try:
                await db.run("UPDATE notifiers SET last_error=? WHERE id=?",
                             (f"{time.strftime('%d/%m %H:%M')} — {err}", n["id"]))
            except Exception:
                pass
            if final:
                return
            await asyncio.sleep(RETRY_DELAYS[attempt])
