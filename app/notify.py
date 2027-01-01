"""Notifications : ntfy, Pushover, Gotify, Telegram, Discord, WhatsApp (CallMeBot), Signal
(signal-cli-rest-api) et webhook.

Événements :
  monitor_down / monitor_up   changement d'état d'un moniteur   (option on_monitor)
  wol                         réveil envoyé par le watchdog, tentatives épuisées (option on_wol)
  new_device                  nouvel appareil sur le réseau     (option on_new_device)

Les événements liés à un moniteur ne partent que vers les canaux associés à ce moniteur
ou marqués « tous les moniteurs ».

Plages horaires : chaque canal peut n'envoyer qu'à certaines heures (grille de 7 jours × 48 demi-heures,
heure locale du serveur). Hors plage, l'événement n'est pas envoyé sur ce canal.
"""
import asyncio
import html
import json
import logging
import re
import time

import httpx

from . import i18n
from .db import db
from .netutil import encodable, mask_url

log = logging.getLogger(__name__)

PUSHOVER_URL = "https://api.pushover.net/1/messages.json"
TELEGRAM_URL = "https://api.telegram.org/bot{token}/sendMessage"
CALLMEBOT_URL = "https://api.callmebot.com/whatsapp.php"

# secrets : jamais renvoyés au navigateur (vides = conservés à l'enregistrement)
# required : secrets indispensables (canal désactivé s'il est importé sans eux)
# anchors : si l'un de ces champs change, les secrets enregistrés ne sont plus réutilisés
#           (ils ne doivent pas partir vers un autre serveur ou un autre compte)
TYPES = {
    "ntfy": {
        "label": "ntfy", "category": "push",
        "defaults": {"server": "https://ntfy.sh", "topic": "", "token": "", "username": "", "password": ""},
        "secrets": ("token", "password"), "required": (), "anchors": ("server", "username"),
    },
    "pushover": {
        "label": "Pushover", "category": "push",
        "defaults": {"user_key": "", "token": "", "device": "", "sound": "", "priority": "", "ttl": "", "title": ""},
        "secrets": ("token",), "required": ("token",), "anchors": (),
    },
    "gotify": {
        "label": "Gotify", "category": "push",
        "defaults": {"server": "", "token": ""},
        "secrets": ("token",), "required": ("token",), "anchors": ("server",),
    },
    "telegram": {
        "label": "Telegram", "category": "chat",
        "defaults": {"bot_token": "", "chat_id": "", "thread_id": ""},
        "secrets": ("bot_token",), "required": ("bot_token",), "anchors": (),
    },
    "discord": {
        "label": "Discord", "category": "chat",
        "defaults": {"webhook_url": "", "username": ""},
        "secrets": ("webhook_url",), "required": ("webhook_url",), "anchors": (),
    },
    "whatsapp": {
        "label": "WhatsApp", "category": "chat",
        "defaults": {"phone": "", "apikey": ""},
        "secrets": ("apikey",), "required": ("apikey",), "anchors": ("phone",),
    },
    "signal": {
        "label": "Signal", "category": "chat",
        "defaults": {"server": "", "number": "", "recipients": ""},
        "secrets": (), "required": (), "anchors": (),
    },
    "webhook": {
        "label": "Webhook", "category": "integration",
        "defaults": {"url": "", "header_name": "", "header_value": ""},
        "secrets": ("header_value",), "required": (), "anchors": ("url", "header_name"),
    },
}
# champs qui valent un secret sans en être un pour la saisie (on les montre dans le formulaire) : absents
# d'un export « sans secrets », repris de la configuration en place à l'import
# (connaître le sujet ntfy suffit pour lire les alertes ; l'adresse d'un webhook contient souvent son jeton)
EXPORT_HIDDEN = {"ntfy": ("topic",), "webhook": ("url",)}
CATEGORIES = {"push": "Applications de notification", "chat": "Messageries",
              "integration": "Intégrations"}

# priorité logique -> valeurs propres à chaque service
NTFY_PRIORITY = {"low": 2, "normal": 3, "high": 4, "urgent": 5}
PUSHOVER_PRIORITY = {"low": -1, "normal": 0, "high": 1, "urgent": 1}
# priorité choisie pour le canal (vide = automatique, selon l'alerte)
PUSHOVER_LEVELS = {"lowest": -2, "low": -1, "normal": 0, "high": 1, "emergency": 2}
PUSHOVER_REPEAT = {"retry": 60, "expire": 3600}      # urgence : chaque minute (Pushover s'arrête à 50 envois)
TTL_MAX = 365 * 86400
GOTIFY_PRIORITY = {"low": 2, "normal": 5, "high": 8, "urgent": 10}
NTFY_TAGS = {"monitor_down": ["red_circle"], "monitor_up": ["green_circle"], "wol": ["zap"],
             "new_device": ["new"], "test": ["white_check_mark"]}
DISCORD_COLORS = {"monitor_down": 0xDC2626, "monitor_up": 0x16A34A, "wol": 0xCA8A04,
                  "new_device": 0x2563EB, "test": 0x16A34A}


class NotifyError(Exception):
    pass


_HTTP_URL = re.compile(r"^https?://[^\s/]+")
_PHONE = re.compile(r"^\+?[0-9]{8,15}$")


def _need_url(value: str, error: str) -> str:
    value = value.rstrip("/")
    if not _HTTP_URL.match(value):
        raise ValueError(error)
    return value


def clean_config(ntype: str, cfg: dict, previous: dict | None = None) -> dict:
    """Valide la configuration. Un secret laissé vide conserve la valeur enregistrée, sauf si la
    destination (serveur, compte, numéro…) a changé : il faut alors le ressaisir."""
    spec = TYPES.get(ntype)
    if not spec:
        raise ValueError("Type de notification inconnu")
    out = {k: str((cfg or {}).get(k) or "").strip() for k in spec["defaults"]}
    if not all(encodable(v) for v in out.values()):
        raise ValueError("Caractères invalides dans la configuration")

    if ntype == "ntfy":
        out["server"] = _need_url(out["server"] or "https://ntfy.sh", "L'adresse du serveur ntfy doit commencer par http:// ou https://")
        if not out["topic"] or "/" in out["topic"]:
            raise ValueError("Indiquez un sujet (topic) ntfy, sans « / »")
    elif ntype == "pushover":
        if len(out["user_key"]) != 30:
            raise ValueError("La clé utilisateur et le jeton d'application Pushover font 30 caractères")
        if out["priority"] and out["priority"] not in PUSHOVER_LEVELS:
            raise ValueError("Priorité Pushover inconnue")
        if out["ttl"] and not (re.fullmatch(r"[0-9]{1,8}", out["ttl"]) and 1 <= int(out["ttl"]) <= TTL_MAX):
            raise ValueError("Durée de vie Pushover (TTL) invalide : de 1 seconde à 365 jours")
        if len(out["title"]) > 250:
            raise ValueError("Le titre Pushover fait 250 caractères au plus")
    elif ntype == "gotify":
        out["server"] = _need_url(out["server"], "L'adresse du serveur Gotify doit commencer par http:// ou https://")
    elif ntype == "telegram":
        if not re.fullmatch(r"-?[0-9]+|@[A-Za-z0-9_]{5,}", out["chat_id"]):
            raise ValueError("Identifiant de discussion Telegram invalide (nombre, ou @nom_du_canal)")
        if out["thread_id"] and not out["thread_id"].isdigit():
            raise ValueError("Le sujet Telegram (thread) est un nombre")
    elif ntype == "whatsapp":
        out["phone"] = out["phone"].replace(" ", "")
        if not _PHONE.match(out["phone"]):
            raise ValueError("Numéro WhatsApp invalide : format international, ex. +33612345678")
    elif ntype == "signal":
        out["server"] = _need_url(out["server"], "L'adresse du serveur signal-cli-rest-api doit commencer par http:// ou https://")
        out["number"] = out["number"].replace(" ", "")
        if not _PHONE.match(out["number"]):
            raise ValueError("Numéro Signal d'envoi invalide : format international, ex. +33612345678")
        rcpt = [r.strip().replace(" ", "") if not r.strip().startswith("group.") else r.strip()
                for r in re.split(r"[,;\n]", out["recipients"]) if r.strip()]
        if not rcpt or not all(_PHONE.match(r) or r.startswith("group.") for r in rcpt):
            raise ValueError("Destinataires Signal : numéros au format international ou groupes (group.…), "
                             "séparés par des virgules")
        out["recipients"] = ", ".join(rcpt)
    elif ntype == "webhook":
        out["url"] = _need_url(out["url"], "L'adresse du webhook doit commencer par http:// ou https://")
        if out["header_name"] and not re.fullmatch(r"[A-Za-z0-9-]{1,64}", out["header_name"]):
            raise ValueError("Nom d'en-tête HTTP invalide (lettres, chiffres et tirets)")

    # secrets laissés vides : repris de la configuration enregistrée si la destination n'a pas changé
    if previous:
        moved = any(out[k] != str(previous.get(k, "")) for k in spec["anchors"])
        for k in spec["secrets"]:
            if not out[k] and previous.get(k):
                if moved:
                    raise ValueError("La destination a changé (serveur, compte, numéro ou adresse) : "
                                     "ressaisissez le jeton ou le mot de passe")
                out[k] = previous[k]

    # secrets indispensables (contrôlés après reprise des valeurs enregistrées)
    if ntype == "pushover" and len(out["token"]) != 30:
        raise ValueError("La clé utilisateur et le jeton d'application Pushover font 30 caractères")
    if ntype == "gotify" and not out["token"]:
        raise ValueError("Indiquez le jeton de l'application Gotify")
    if ntype == "telegram" and not re.fullmatch(r"[0-9]+:[A-Za-z0-9_-]{30,}", out["bot_token"]):
        raise ValueError("Jeton du bot Telegram invalide (fourni par @BotFather, ex. 123456:ABC…)")
    if ntype == "discord" and not re.fullmatch(
            r"https://(?:(?:ptb|canary)\.)?discord(?:app)?\.com/api/webhooks/[0-9]+/[A-Za-z0-9_-]+", out["webhook_url"]):
        raise ValueError("Adresse de webhook Discord invalide (https://discord.com/api/webhooks/…)")
    if ntype == "whatsapp" and not re.fullmatch(r"[A-Za-z0-9]{4,64}", out["apikey"]):
        raise ValueError("Indiquez la clé API reçue de CallMeBot")
    if ntype == "webhook" and out["header_value"] and not out["header_name"]:
        raise ValueError("Indiquez le nom de l'en-tête HTTP (ex. Authorization)")
    return out


def public_config(ntype: str, cfg: dict) -> dict:
    """Configuration renvoyée au navigateur : secrets masqués."""
    spec = TYPES[ntype]
    out = {k: ("" if k in spec["secrets"] else cfg.get(k, "")) for k in spec["defaults"]}
    out["secrets_set"] = {k: bool(cfg.get(k)) for k in spec["secrets"]}
    return out


def _error_detail(r: httpx.Response) -> str:
    detail = r.text[:200]
    try:
        j = r.json()
        if isinstance(j, dict):
            errors = j.get("errors")
            detail = (j.get("errorDescription") or j.get("description") or j.get("error")
                      or j.get("message") or (", ".join(map(str, errors)) if isinstance(errors, list) else "")
                      or detail)
    except ValueError:
        pass
    return str(detail)[:200]


async def send(ntype: str, cfg: dict, title: str, message: str, priority: str = "normal",
               event: str = "test", link: str | None = None):
    try:
        await _send(ntype, cfg, title, message, priority, event, link)
    except (NotifyError, httpx.HTTPError) as e:
        # message d'erreur affiché et journalisé : sans aucun secret (jeton dans une adresse, etc.)
        text = str(e) or e.__class__.__name__
        for k in TYPES.get(ntype, {}).get("secrets", ()):
            if cfg.get(k):
                text = text.replace(cfg[k], "•••")
        if cfg.get("server"):                    # adresse avec un mot de passe (https://compte:secret@hote)
            text = text.replace(cfg["server"], mask_url(cfg["server"]))
        if ntype == "telegram" and cfg.get("bot_token"):
            text = text.replace(cfg["bot_token"].split(":")[-1], "•••")
        if isinstance(e, NotifyError) and str(e) == text:
            raise
        err = NotifyError(text)
        err.status = getattr(e, "status", None)
        raise err from None


async def _send(ntype, cfg, title, message, priority, event, link):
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
        elif ntype == "pushover":
            if cfg.get("title"):                     # titre choisi : l'automatique, qui nomme la machine, passe dans le message
                title, message = cfg["title"], f"{title}\n{message}"
            level = PUSHOVER_LEVELS.get(cfg.get("priority"), PUSHOVER_PRIORITY.get(priority, 0))
            if level == 2 and priority not in ("high", "urgent") and event != "test":
                level = PUSHOVER_PRIORITY.get(priority, 0)       # un retour en ligne n'a pas à être acquitté
            data = {"token": cfg["token"], "user": cfg["user_key"], "title": title, "message": message[:1024],
                    "priority": level}
            if level == 2:
                data.update(PUSHOVER_REPEAT)
            elif cfg.get("ttl"):                     # (ignorée par Pushover pour une urgence)
                data["ttl"] = int(cfg["ttl"])
            if cfg.get("device"):
                data["device"] = cfg["device"]
            if cfg.get("sound"):
                data["sound"] = cfg["sound"]
            if link:
                data["url"], data["url_title"] = link, "Ouvrir WakeMyLAN"
            r = await c.post(PUSHOVER_URL, data=data)
        elif ntype == "gotify":
            payload = {"title": title, "message": message, "priority": GOTIFY_PRIORITY.get(priority, 5)}
            if link:
                payload["extras"] = {"client::notification": {"click": {"url": link}}}
            r = await c.post(cfg["server"] + "/message", json=payload, headers={"X-Gotify-Key": cfg["token"]})
        elif ntype == "telegram":
            text = f"<b>{html.escape(title)}</b>\n{html.escape(message)}"
            if link:
                text += f'\n<a href="{html.escape(link)}">WakeMyLAN</a>'
            payload = {"chat_id": cfg["chat_id"], "text": text, "parse_mode": "HTML",
                       "disable_web_page_preview": True, "disable_notification": priority == "low"}
            if cfg.get("thread_id"):
                payload["message_thread_id"] = int(cfg["thread_id"])
            r = await c.post(TELEGRAM_URL.format(token=cfg["bot_token"]), json=payload)
        elif ntype == "discord":
            embed = {"title": _plain_discord(title)[:256], "description": _plain_discord(message)[:4000],
                     "color": DISCORD_COLORS.get(event, 0x64748B)}
            if link:
                embed["url"] = link
            payload = {"embeds": [embed], "allowed_mentions": {"parse": []}}
            if cfg.get("username"):
                payload["username"] = cfg["username"][:80]
            r = await c.post(cfg["webhook_url"], json=payload)
        elif ntype == "whatsapp":
            text = f"*{title}*\n{message}" + (f"\n{link}" if link else "")
            r = await c.get(CALLMEBOT_URL, params={"phone": cfg["phone"], "text": text, "apikey": cfg["apikey"]})
            # CallMeBot répond 200 même en cas d'erreur : le texte de la réponse fait foi
            body = r.text.lower()
            if r.status_code < 300 and not ("queued" in body or "sent" in body):
                err = NotifyError(re.sub(r"<[^>]+>", " ", r.text).strip()[:200] or "réponse inattendue de CallMeBot")
                err.status = 400 if ("apikey" in body or "invalid" in body) else None
                raise err
        elif ntype == "signal":
            text = f"{title}\n{message}" + (f"\n{link}" if link else "")
            r = await c.post(cfg["server"] + "/v2/send", json={
                "message": text, "number": cfg["number"],
                "recipients": [x.strip() for x in cfg["recipients"].split(",") if x.strip()]})
        elif ntype == "webhook":
            headers = {"User-Agent": "WakeMyLAN"}
            if cfg.get("header_name") and cfg.get("header_value"):
                headers[cfg["header_name"]] = cfg["header_value"]
            r = await c.post(cfg["url"], headers=headers, json={
                "app": "WakeMyLAN", "event": event, "title": title, "message": message, "priority": priority,
                "link": link, "ts": time.time(),
                # champ « text » : compris tel quel par Slack, Mattermost, Rocket.Chat… (& < > échappés, sinon
                # <adresse|mot> y deviendrait un lien)
                "text": html.escape(f"{title}\n{message}", quote=False)})
        else:
            raise NotifyError("type de canal inconnu")
    if r.status_code >= 300:
        err = NotifyError(f"{r.status_code} : {_error_detail(r)}")
        err.status = r.status_code
        raise err


# Plages horaires d'envoi ------------------------------------------------------
SLOTS = 48                                     # demi-heures par jour
SCHEDULE_PRESETS = ("always", "workweek", "weekend", "office", "offhours", "daytime", "custom")


def clean_schedule(value) -> str | None:
    """Valide la plage horaire reçue du navigateur. None = 24 h/24, 7 j/7 (aucune restriction).
    Format : {"preset": nom du choix rapide, "grid": 7 chaînes (lundi → dimanche) de 48 « 0 » / « 1 »}."""
    if value in (None, "", {}):
        return None
    if not isinstance(value, dict):
        raise ValueError("Plage horaire invalide")
    preset = value.get("preset") or "custom"
    grid = value.get("grid")
    if not isinstance(preset, str) or not set(preset.split(",")) <= set(SCHEDULE_PRESETS):
        raise ValueError("Plage horaire invalide")
    if "always" in preset.split(","):
        return None
    if (not isinstance(grid, list) or len(grid) != 7
            or not all(isinstance(d, str) and len(d) == SLOTS and set(d) <= {"0", "1"} for d in grid)):
        raise ValueError("Plage horaire invalide")
    if all(d == "1" * SLOTS for d in grid):
        return None
    if all(d == "0" * SLOTS for d in grid):
        raise ValueError("Aucune plage horaire sélectionnée : le canal n'enverrait jamais rien")
    return json.dumps({"preset": preset, "grid": grid})


def in_schedule(schedule: str | None, ts: float | None = None) -> bool:
    """Le canal peut-il envoyer maintenant ? (heure locale du serveur, demi-heure en cours)"""
    if not schedule:
        return True
    try:
        grid = json.loads(schedule)["grid"]
        t = time.localtime(ts if ts is not None else time.time())
        return grid[t.tm_wday][t.tm_hour * 2 + t.tm_min // 30] == "1"
    except Exception:
        return True                            # plage illisible : mieux vaut prévenir que se taire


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
    now = time.time()
    skipped = [n["name"] for n in targets if not in_schedule(n.get("schedule"), now)]
    if skipped:
        log.info("Notification non envoyée hors plage horaire : %s", ", ".join(skipped))
        targets = [n for n in targets if in_schedule(n.get("schedule"), now)]
    lang = db.setting("notify_lang") or "fr"
    title, message = i18n.tx(title, lang), i18n.tx(message, lang)
    # canaux en parallèle : un service lent ou en panne ne retarde pas les autres
    await asyncio.gather(*(_send_retry(n, title, message, priority, event, link, monitor_id) for n in targets),
                         return_exceptions=True)


RETRY_DELAYS = (30, 120, 600)          # nouvelles tentatives après une panne réseau (≈ 12 min en tout)


# état établi qui rend une alerte périmée : 1 en ligne, 0 hors ligne
_OPPOSITE = {"monitor_down": 1, "monitor_up": 0}


async def _outdated(event, monitor_id) -> bool:
    """Un nouvel essai d'une alerte « hors ligne » ne doit pas arriver après le « rétabli » (et inversement).
    Une maintenance qui commence ou un essai en cours ne la rendent pas fausse : comme l'état établi ne change
    pas, aucune autre alerte ne partirait ensuite."""
    if event not in _OPPOSITE or monitor_id is None:
        return False
    try:
        row = await db.one("SELECT status, enabled FROM monitors WHERE id=?", (monitor_id,))
        from .monitors import runner                  # import local : monitors importe ce module
        settled = runner.state.get(monitor_id, {}).get("settled", row and row["status"])
    except Exception:
        return False
    return not row or not row["enabled"] or settled == _OPPOSITE[event]


def _plain_discord(text: str) -> str:
    """Texte affiché tel quel par Discord : il peut venir du serveur surveillé, dont [un mot](adresse) deviendrait
    un lien dans une alerte à laquelle on fait confiance."""
    return re.sub(r"([\\*_~|`\[\]<>])", r"\\\1", text)


async def _send_retry(n, title, message, priority, event, link, monitor_id=None):
    """Envoi avec nouvelles tentatives : une coupure Internet de quelques minutes survient souvent en
    même temps que les pannes signalées. Une erreur 4xx (configuration refusée) n'est pas réessayée."""
    for attempt in range(len(RETRY_DELAYS) + 1):
        if attempt and await _outdated(event, monitor_id):
            log.info("Notification « %s » abandonnée : l'état du moniteur a changé depuis", n["name"])
            return
        try:
            await send(n["type"], json.loads(n["config"]), title, message, priority, event, link)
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
            continue
        try:                                     # à part : l'alerte est partie, un échec ici ne la renvoie pas
            await db.run("UPDATE notifiers SET last_sent=?, last_error=NULL WHERE id=?", (time.time(), n["id"]))
        except Exception as e:
            log.warning("Notification « %s » envoyée, mais non enregistrée : %s", n["name"], e)
        return
