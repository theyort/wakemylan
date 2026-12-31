"""API REST de l'interface."""
import asyncio
import functools
import json
import ipaddress
from urllib.parse import urlsplit
import re
import secrets
import time
from datetime import date, datetime, timedelta
from typing import Literal

from fastapi import APIRouter, Query, Depends, HTTPException, Request, Response
from fastapi.responses import FileResponse
from starlette.background import BackgroundTask
from pydantic import BaseModel, Field, field_validator, model_validator

from . import __version__
from . import access
from . import backup, maintenance, notify
from .checks import DNS_TYPES, SECRET_CONFIG_KEYS, clean_config as clean_check_config
from . import httpauth
from .access import ROLES, Scope, get_scope, in_marks, redact, require_admin, require_operator
from . import i18n, mfa
from .auth import (COOKIE, check_password, client_ip, create_session, hash_password, login_guard, mfa_required_for,
                   require_user,
                   setup_required, token_hash, user_from_token)
from .config import DEFAULT_SETTINGS, SECRET_SETTINGS, URL_SETTINGS, normalize_setting
from .db import db
from .discovery import DEVICE_COLS, add_device_event, device_macs, device_row, discovery, omada_import_enabled, purge_random_macs, random_purge_candidates
from .events import hub
from .influx import influx
from .mqtt import TOPIC_RE, mqtt
from .offsite import TARGETS, CopyError, offsite, parse_smb, usb_volumes
from .logs import LEVELS, FACILITIES, audit, center as log_center
from .monitors import DEVICE_TYPES, MONITOR_TYPES, OMADA_TYPES, is_updates, runner
from .netutil import encodable, is_random_mac, list_interfaces, mask_url, normalize_mac, valid_http_url
from . import omada as omada_mod
from .omada import omada
from . import opnsense as opnsense_mod
from .opnsense import opnsense
from .wol import wake

STARTED = time.time()
HISTORY_POINTS = 1500          # points au plus renvoyés pour le graphique d'un moniteur
_status_cache: dict[str, tuple[float, bytes]] = {}  # page de statut publique : jeton -> (heure, JSON encodé)
_status_locks: dict[str, asyncio.Lock] = {}          # un seul calcul à la fois par page
_status_generation = 0
TIME_RE = re.compile(r"^([01]\d|2[0-3]):[0-5]\d$")
COLOR_RE = re.compile(r"^#[0-9a-fA-F]{6}$")

public = APIRouter(prefix="/api")
api = APIRouter(prefix="/api", dependencies=[Depends(require_user)])


# =========================================================================
# Authentification
# =========================================================================
class Credentials(BaseModel):
    username: str = Field(min_length=1, max_length=64)
    password: str = Field(min_length=1, max_length=256)


def _set_cookie(resp: Response, request: Request, token: str, max_age: int):
    resp.set_cookie(COOKIE, token, max_age=max_age, httponly=True, samesite="strict",
                    secure=_is_https(request))


def _is_https(request: Request) -> bool:
    """Connexion HTTPS côté navigateur : directe, via un proxy de confiance (X-Forwarded-Proto), ou
    par l'adresse publique https configurée (proxy distant dont les en-têtes ne sont pas suivis)."""
    if request.url.scheme == "https":
        return True
    try:
        public = urlsplit(db.setting("public_url") or "")
    except ValueError:                               # adresse mal écrite, enregistrée par une ancienne version
        return False
    host = (request.headers.get("x-forwarded-host") or request.headers.get("host") or "").split(",")[0].strip().lower()
    return public.scheme == "https" and bool(host) and public.netloc.lower() == host


@public.get("/auth/state")
async def auth_state(request: Request):
    user = await user_from_token(request.cookies.get(COOKIE))
    return {"setup_required": await setup_required(), "user": user, "version": __version__ if user else None,
            "public_url": db.setting("public_url") or None}


@public.post("/auth/setup")
async def auth_setup(body: Credentials, request: Request, response: Response):
    # installation déjà faite : refus immédiat, sans calculer le hachage (coûteux : une rafale de requêtes
    # occuperait les fils réservés aux mots de passe et retarderait les vraies connexions)
    if not await setup_required():
        raise HTTPException(403, "Le compte administrateur existe déjà")
    if len(body.password) < 8:
        raise HTTPException(400, "Le mot de passe doit faire au moins 8 caractères")
    counted = login_guard.attempt(client_ip(request))
    pw_hash = await hash_password(body.password)
    login_guard.undo(counted)
    async with _setup_lock:                          # deux créations simultanées : une seule passe
        if not await setup_required():
            raise HTTPException(403, "Le compte administrateur existe déjà")
        uid = await db.insert("users", {"username": body.username.strip(), "pw_hash": pw_hash,
                                        "role": "admin", "all_devices": 1, "created_at": time.time()})
    must_setup = mfa_required_for("admin")
    token, age = await create_session(uid, mfa_setup=must_setup)
    _set_cookie(response, request, token, age)
    audit.info("Compte administrateur initial « %s » créé depuis %s", body.username.strip(), client_ip(request))
    return {"ok": True, "mfa_setup_required": must_setup}


_setup_lock = asyncio.Lock()


@public.post("/auth/login")
async def auth_login(body: Credentials, request: Request, response: Response):
    ip = client_ip(request)
    counted = login_guard.attempt(ip, body.username)
    u = await db.one("SELECT id, pw_hash, role, totp_enabled FROM users WHERE username=?", (body.username.strip(),))
    if not await check_password(body.password, u["pw_hash"] if u else None) or not u:
        audit.warning("Échec de connexion pour « %s » depuis %s", body.username.strip()[:64], ip)
        raise HTTPException(401, "Identifiant ou mot de passe incorrect")
    if u["totp_enabled"]:
        # le mot de passe seul n'efface pas les échecs précédents : sinon, en se reconnectant sans cesse,
        # on pourrait essayer des codes MFA sans limite
        login_guard.undo(counted)
    else:
        login_guard.success(ip, body.username, counted)
    audit.info("Connexion de « %s » depuis %s%s", body.username.strip(), ip,
               " (code MFA demandé)" if u["totp_enabled"] else "")
    if u["totp_enabled"]:
        # mot de passe correct : on attend maintenant le code à 6 chiffres (ou un code de secours)
        return {"ok": False, "mfa_required": True, "challenge": mfa.new_challenge(u["id"])}
    must_setup = mfa_required_for(u["role"])
    # mot de passe changé pendant le calcul du hachage : l'ancien n'ouvre plus de session
    token, age = await create_session(u["id"], mfa_setup=must_setup, pw_hash=u["pw_hash"])
    if not token:
        raise HTTPException(401, "Identifiant ou mot de passe incorrect")
    _set_cookie(response, request, token, age)
    return {"ok": True, "mfa_setup_required": must_setup}


class MfaLogin(BaseModel):
    challenge: str = Field(max_length=100)
    code: str = Field(min_length=1, max_length=20)


@public.post("/auth/login/mfa")
async def auth_login_mfa(body: MfaLogin, request: Request, response: Response):
    ip = client_ip(request)
    login_guard.check(ip)
    ch = mfa.get_challenge(body.challenge)
    if not ch:
        raise HTTPException(401, "Délai dépassé ou trop d'essais : reconnectez-vous")
    # échecs comptés par compte (et pas seulement par connexion ou par adresse IP)
    login_guard.attempt_account("mfa", ch["user_id"])
    counted = login_guard.attempt(ip, mfa_user=ch["user_id"])
    ch["attempts"] += 1
    u = await db.one("SELECT id, username, totp_secret, totp_last_step, recovery_codes FROM users WHERE id=? AND totp_enabled=1",
                     (ch["user_id"],))
    if not u:
        mfa.drop_challenge(body.challenge)
        raise HTTPException(401, "Reconnectez-vous")
    step = mfa.verify_totp(u["totp_secret"], body.code, u["totp_last_step"])
    if step is not None and not await _consume_totp_step(u["id"], step):
        step = None                                  # même code envoyé deux fois en même temps : un seul passe
    if step is None:
        remaining = mfa.use_recovery_code(u["recovery_codes"], body.code)
        # écriture conditionnelle : un code de secours utilisé par deux requêtes simultanées n'ouvre qu'une session
        if remaining is not None and not (await db.execute(
                "UPDATE users SET recovery_codes=? WHERE id=? AND recovery_codes=?",
                (remaining, u["id"], u["recovery_codes"])))[1]:
            remaining = None
        if remaining is None:
            audit.warning("Code MFA incorrect (utilisateur %s) depuis %s", u["id"], ip)
            left = mfa.CHALLENGE_ATTEMPTS - ch["attempts"]
            raise HTTPException(401, f"Code incorrect ({left} essai(s) restant(s))" if left > 0
                                else "Code incorrect : reconnectez-vous")
        audit.warning("Code de secours MFA utilisé (utilisateur %s) depuis %s", u["id"], client_ip(request))
    mfa.drop_challenge(body.challenge)
    login_guard.success(ip, u["username"], counted, mfa_user=u["id"])
    login_guard.clear_account("mfa", u["id"])
    token, age = await create_session(u["id"])
    _set_cookie(response, request, token, age)
    return {"ok": True}


async def _consume_totp_step(user_id: int, step: int) -> bool:
    """Marque le pas TOTP comme utilisé, si personne ne l'a fait entre-temps (anti-rejeu sans fenêtre de
    concurrence : la vérification et l'écriture sont une seule requête)."""
    _, changed = await db.execute("UPDATE users SET totp_last_step=? WHERE id=? AND "
                                  "(totp_last_step IS NULL OR totp_last_step < ?)", (step, user_id, step))
    return bool(changed)


@public.post("/auth/logout")
async def auth_logout(request: Request, response: Response):
    token = request.cookies.get(COOKIE)
    if token:
        who = await user_from_token(token)
        await db.run("DELETE FROM sessions WHERE token=?", (token_hash(token),))
        await hub.drop_token(token)
        if who:
            audit.info("Déconnexion de « %s »", who["username"])
    response.delete_cookie(COOKIE)
    return {"ok": True}


class PasswordChange(BaseModel):
    current: str
    new: str = Field(min_length=8, max_length=256)


class LangIn(BaseModel):
    lang: str


@api.put("/auth/lang")
async def set_lang(body: LangIn, user=Depends(require_user)):
    if body.lang not in i18n.LANGS:
        raise HTTPException(400, "Langue non prise en charge")
    await db.run("UPDATE users SET lang=? WHERE id=?", (body.lang, user["id"]))
    return {"ok": True, "lang": body.lang}


@api.post("/auth/password")
async def change_password(body: PasswordChange, request: Request, user=Depends(require_user)):
    u = await db.one("SELECT pw_hash FROM users WHERE id=?", (user["id"],))
    login_guard.attempt_account("session", user["id"])
    if not await check_password(body.current, u["pw_hash"]):
        raise HTTPException(400, "Mot de passe actuel incorrect")
    login_guard.clear_account("session", user["id"])
    await db.run("UPDATE users SET pw_hash=? WHERE id=?", (await hash_password(body.new), user["id"]))
    # les autres sessions de ce compte (autres navigateurs, appareil perdu…) sont fermées
    await db.run("DELETE FROM sessions WHERE user_id=? AND token != ?", (user["id"], token_hash(request.cookies.get(COOKIE))))
    await hub.drop_user(user["id"], keep_token=request.cookies.get(COOKIE))
    audit.info("Mot de passe changé par « %s »", user["username"])
    return {"ok": True}


# =========================================================================
# Tableau de bord / système
# =========================================================================
def _where(scope: Scope, col: str, values) -> tuple[str, tuple]:
    """Clause SQL limitant une requête au périmètre de l'utilisateur."""
    if scope.all:
        return "1", ()
    values = tuple(values)
    return f"{col} IN ({in_marks(values)})", values


@api.get("/dashboard")
async def dashboard(scope: Scope = Depends(get_scope), user=Depends(require_user)):
    wd, pd = _where(scope, "id", scope.devices)
    d = await db.one(f"SELECT COUNT(*) AS total, SUM(online) AS online, SUM(known=0) AS new FROM devices WHERE {wd}", pd)
    wm, pm = _where(scope, "id", scope.monitors)
    m = await db.one("SELECT COUNT(*) AS total, SUM(status=1 AND enabled=1) AS up, SUM(status=0 AND enabled=1) AS down, "
                     f"SUM(status=2 AND enabled=1) AS pending, SUM(status=3 AND enabled=1) AS maintenance, "
                     f"SUM(status=4 AND enabled=1) AS partial, SUM(enabled=0) AS paused FROM monitors WHERE {wm}", pm)
    since = time.time() - 86400
    ww, pw = _where(scope, "mac", scope.macs)
    w = await db.one(f"SELECT COUNT(*) AS sent, SUM(result=1) AS woke FROM wol_log WHERE ts > ? AND {ww}", (since, *pw))
    we, pe = _where(scope, "e.device_id", scope.devices)
    events = await db.all(
        "SELECT e.id, e.device_id, e.ts, e.type, e.detail, COALESCE(d.name, d.hostname, d.ip, d.mac) AS label "
        f"FROM device_events e JOIN devices d ON d.id = e.device_id WHERE {we} ORDER BY e.ts DESC LIMIT 30", pe)
    nz = lambda r: {k: (v or 0) for k, v in r.items()}
    return {"devices": nz(d), "monitors": nz(m), "wol_24h": nz(w), "events": events,
            "scan": redact(scope, "scan", discovery.status()),
            "backup_alert": user["role"] == "admin" and offsite.alert()}


@api.get("/system", dependencies=[Depends(require_admin)])
async def system():
    return {"version": __version__, "uptime": time.time() - STARTED, "interfaces": list_interfaces(),
            "scan": discovery.status(), "ws_clients": len(hub.clients)}


# =========================================================================
# Appareils (découverte)
# =========================================================================
async def _memberships() -> dict[int, list[int]]:
    out: dict[int, list[int]] = {}
    for r in await db.all("SELECT device_id, group_id FROM machine_group_members"):
        out.setdefault(r["device_id"], []).append(r["group_id"])
    return out


async def _with_groups(d: dict) -> dict:
    d["groups"] = [r["group_id"] for r in await db.all(
        "SELECT group_id FROM machine_group_members WHERE device_id=?", (d["id"],))]
    return d


def _atomic(fn):
    """Écritures de la fonction en une seule transaction (tout ou rien, un seul enregistrement sur la
    carte SD) ; ses événements temps réel sont diffusés après la validation."""
    @functools.wraps(fn)
    async def wrapper(*args, **kwargs):
        async with hub.deferred(), db.transaction():
            return await fn(*args, **kwargs)
    return wrapper


async def _scoped_device(did: int, scope: Scope) -> dict:
    d = await device_row(did)
    if not d or not scope.device(did):
        raise HTTPException(404, "Appareil introuvable")
    return d


@api.get("/devices")
async def devices(scope: Scope = Depends(get_scope)):
    w, p = _where(scope, "id", scope.devices)
    rows = await db.all(f"SELECT {DEVICE_COLS} FROM devices WHERE {w} ORDER BY is_self DESC, online DESC, ip", p)
    mem = await _memberships()
    for r in rows:
        r["groups"] = mem.get(r["id"], [])
    return rows


@api.get("/devices/random-purge", dependencies=[Depends(require_admin)])
async def random_purge_preview(days: int = Query(30, ge=1, le=3650)):
    """Appareils à MAC aléatoire qui seraient supprimés (aperçu)."""
    rows = await random_purge_candidates(days)
    return {"days": days, "count": len(rows), "devices": rows[:200]}


class RandomPurgeIn(BaseModel):
    days: int = Field(30, ge=1, le=3650)


@api.post("/devices/random-purge", dependencies=[Depends(require_admin)])
async def random_purge(body: RandomPurgeIn, request: Request):
    n = await purge_random_macs(body.days, f"par « {getattr(request.state, 'username', '?')} »")
    audit.warning("%d appareil(s) à MAC aléatoire supprimé(s) par « %s »", n, getattr(request.state, "username", "?"))
    return {"deleted": n}


async def _ids_by_mac() -> dict[str, int]:
    """Appareil de l'inventaire pour chaque adresse MAC connue (écrite comme dans les listes Omada)."""
    return {omada_mod.norm_mac(r["mac"]): r["id"] for r in await db.all(
        "SELECT id, mac FROM devices UNION ALL SELECT device_id, mac FROM device_macs")}


@api.get("/devices/links")
async def device_links(scope: Scope = Depends(get_scope)):
    """Carte vivante : à quoi chaque appareil est relié selon le contrôleur Omada (borne Wi-Fi et signal,
    ou switch pour un client filaire). Lecture partagée avec les moniteurs Omada, rien n'est enregistré."""
    if not omada_import_enabled():
        return {"enabled": False, "links": [], "aps": []}
    try:
        clients = await omada.clients()
    except omada_mod.OmadaError as e:
        return {"enabled": True, "error": str(e), "links": [], "aps": []}
    ids = await _ids_by_mac()
    links, aps, hidden = [], {}, {}
    for mac, c in clients.items():
        did = ids.get(mac)
        if not c.get("_online") or did is None or not scope.device(did):
            continue
        wireless = c.get("wireless", True) is not False
        up_mac = omada_mod.norm_mac(c.get("apMac") if wireless else (c.get("switchMac") or c.get("gatewayMac")))
        up_name = (c.get("apName") if wireless else (c.get("switchName") or c.get("gatewayName"))) or None
        rssi = c.get("rssi") if isinstance(c.get("rssi"), (int, float)) else None
        up_id = ids.get(up_mac) if up_mac else None
        if up_mac and not scope.all and (up_id is None or not scope.device(up_id)):
            # borne ou switch hors du périmètre : le lien reste visible, sans dire à quoi (ni MAC, ni nom)
            up_id, up_name = None, None
            up_mac = hidden.setdefault(up_mac, f"hors-perimetre-{len(hidden) + 1}")
        if up_mac and up_id is None:
            aps.setdefault(up_mac, {"key": up_mac, "name": up_name, "wireless": wireless})
        links.append({"id": did, "wireless": wireless, "up_id": up_id, "up_key": up_mac or None, "up_name": up_name,
                      **({"up_hidden": True} if up_mac in hidden.values() else {}),
                      "ssid": c.get("ssid") if wireless else None, "rssi": rssi if wireless else None,
                      "port": c.get("port") if not wireless else None})
    return {"enabled": True, "links": links, "aps": list(aps.values())}


@api.get("/devices/{did}")
async def device(did: int, scope: Scope = Depends(get_scope)):
    d = await _with_groups(await _scoped_device(did, scope))
    d["events"] = await db.all("SELECT id, ts, type, detail FROM device_events WHERE device_id=? "
                               "ORDER BY ts DESC LIMIT 200", (did,))
    d["monitors"] = await db.all("SELECT id, name, type, status, enabled, wol_enabled FROM monitors "
                                 "WHERE device_id=?", (did,))
    macs = [m.lower() for m in await device_macs(did)]
    d["wol_log"] = await db.all(f"SELECT * FROM wol_log WHERE lower(mac) IN ({in_marks(macs)}) ORDER BY ts DESC LIMIT 50",
                                tuple(macs))
    d["ips"] = await db.all("SELECT ip, first_seen, last_seen FROM device_ips WHERE device_id=? "
                            "ORDER BY ip = ? DESC, last_seen DESC", (did, d["ip"]))
    d["macs"] = await db.all("SELECT mac, first_seen, last_seen FROM device_macs WHERE device_id=? "
                             "ORDER BY last_seen DESC", (did,))
    d["merge_hints"] = await _merge_hints(d, scope)
    return d


def _host(name) -> str:
    return (name or "").split(".")[0].strip().lower()


async def _merge_hints(d: dict, scope: Scope) -> list[dict]:
    """Appareils probablement identiques à celui-ci : même adresse IP vue ET même nom d'hôte (bond Wi-Fi +
    câble, Pi passé du Wi-Fi au câble). L'IP seule ne suffit pas : le DHCP la redonne à d'autres machines."""
    host = _host(d.get("hostname"))
    if not host:
        return []
    rows = await db.all(
        "SELECT DISTINCT o.id, o.mac, o.ip, o.name, o.hostname, o.online, o.last_seen FROM device_ips a "
        "JOIN device_ips b ON b.ip = a.ip AND b.device_id <> a.device_id JOIN devices o ON o.id = b.device_id "
        "WHERE a.device_id=?", (d["id"],))
    return [r for r in rows if _host(r["hostname"]) == host and scope.device(r["id"])]


class MergeIn(BaseModel):
    other: int


@api.post("/devices/{did}/merge")
async def merge_device(did: int, body: MergeIn, user=Depends(require_operator), scope: Scope = Depends(get_scope)):
    """Fusionne l'appareil « other » dans celui-ci : sa MAC devient une MAC secondaire, son historique, ses
    adresses IP, ses moniteurs et ses groupes sont repris, puis sa fiche est supprimée."""
    if body.other == did:
        raise HTTPException(400, "Choisissez un autre appareil")
    a = await _scoped_device(did, scope)
    b = await _scoped_device(body.other, scope)
    # l'appareil fusionné prend l'adresse IP du plus récemment vu : une sonde avec un mot de passe enregistré
    # l'enverrait à une machine que son auteur n'a pas choisie (même règle que pour un changement de cible)
    if user["role"] != "admin":
        for r in await db.all("SELECT config FROM monitors WHERE device_id IN (?, ?)", (did, body.other)):
            if any(json.loads(r["config"] or "{}").get(k) for k in SECRET_CONFIG_KEYS):
                raise HTTPException(403, "Un moniteur de ces appareils utilise un mot de passe enregistré : "
                                         "seul un administrateur peut les fusionner")
        # les groupes de machines décident de qui voit quoi : réservés aux administrateurs, ici aussi
        if await db.one("SELECT 1 FROM machine_group_members WHERE device_id=? AND group_id NOT IN "
                        "(SELECT group_id FROM machine_group_members WHERE device_id=?)", (body.other, did)):
            raise HTTPException(403, "Ces appareils ne sont pas dans les mêmes groupes de machines : "
                                     "seul un administrateur peut les fusionner")
    moved = await _merge(a, b)
    await _groups_changed()                           # membres et périmètres modifiés : relus par les pages ouvertes
    audit.info("Appareils fusionnés par « %s » : %s ajoutée à %s", user["username"], b["mac"], a["mac"])
    for mid in moved:
        await hub.publish("monitor", await _monitor_full(mid))
    return await _with_groups(await device_row(did))


@_atomic
async def _merge(a: dict, b: dict) -> list[int]:
    did, oid, now = a["id"], b["id"], time.time()
    await db.run("UPDATE device_macs SET device_id=? WHERE device_id=?", (did, oid))
    await db.run("INSERT OR REPLACE INTO device_macs(mac, device_id, first_seen, last_seen) VALUES(?,?,?,?)",
                 (b["mac"], did, b["first_seen"], b["last_seen"]))
    await db.run("INSERT INTO device_ips(device_id, ip, first_seen, last_seen) "
                 "SELECT ?, ip, first_seen, last_seen FROM device_ips WHERE device_id=? "
                 "ON CONFLICT(device_id, ip) DO UPDATE SET first_seen = min(first_seen, excluded.first_seen), "
                 "last_seen = max(last_seen, excluded.last_seen)", (did, oid))
    await db.run("UPDATE device_events SET device_id=? WHERE device_id=?", (did, oid))
    moved = [r["id"] for r in await db.all("SELECT id FROM monitors WHERE device_id=?", (oid,))]
    await db.run("UPDATE monitors SET device_id=? WHERE device_id=?", (did, oid))
    await db.run("INSERT OR IGNORE INTO machine_group_members(group_id, device_id) "
                 "SELECT group_id, ? FROM machine_group_members WHERE device_id=?", (did, oid))
    await db.run("UPDATE devices SET parent_id=? WHERE parent_id=? AND id<>?", (did, oid, did))
    newer = (b["last_seen"] or 0) > (a["last_seen"] or 0)
    parent = None                                     # celui de la fiche gardée, sinon celui de l'autre, sans boucle
    for p in (a["parent_id"], b["parent_id"]):
        if p not in (None, oid) and did not in await _ancestors(p):
            parent = p
            break
    pos = {k: v[k] for x, y in POSITION_COLS.values() for v in (a if a[x] is not None else b,) for k in (x, y)}
    notes = a["notes"] or b["notes"]
    if a["notes"] and b["notes"] and a["notes"].strip() != b["notes"].strip():
        notes = (a["notes"].rstrip() + "\n" + b["notes"])[:backup.MAX_NOTES]
    await db.update("devices", did, {
        **pos,
        "name": a["name"] or b["name"], "notes": notes, "icon": a["icon"] or b["icon"], "port": a["port"] or b["port"],
        "hostname": a["hostname"] or b["hostname"], "vendor": a["vendor"] or b["vendor"], "parent_id": parent,
        "known": int(a["known"] or b["known"]), "favorite": int(a["favorite"] or b["favorite"]),
        "is_self": int(a["is_self"] or b["is_self"]), "online": int(a["online"] or b["online"]),
        "first_seen": min(x for x in (a["first_seen"], b["first_seen"], now) if x),
        "last_seen": max(a["last_seen"] or 0, b["last_seen"] or 0) or None,
        "ip": (b["ip"] if newer and b["ip"] else a["ip"] or b["ip"]),
        "omada_seen": max(a["omada_seen"] or 0, b["omada_seen"] or 0) or None,
    })
    await db.run("DELETE FROM devices WHERE id=?", (oid,))
    await add_device_event(did, "merged", f'{b["mac"]} ({b["name"] or b["hostname"] or b["ip"] or "?"})')
    await hub.publish("device_deleted", {"id": oid})
    await hub.publish("device", await _with_groups(await device_row(did)))
    return moved


def _mac_or_none(mac: str) -> str | None:
    try:
        return normalize_mac(mac)
    except ValueError:
        return None


class MacIn(BaseModel):
    mac: str = Field(min_length=11, max_length=17)


@api.post("/devices/{did}/primary-mac")
async def set_primary_mac(did: int, body: MacIn, user=Depends(require_operator), scope: Scope = Depends(get_scope)):
    """Échange la MAC principale (celle du Wake-on-LAN) avec une MAC secondaire de l'appareil."""
    d = await _scoped_device(did, scope)
    mac = _mac_or_none(body.mac)
    if not mac or not await db.one("SELECT 1 FROM device_macs WHERE mac=? AND device_id=?", (mac, did)):
        raise HTTPException(404, "Adresse MAC introuvable pour cet appareil")
    await _swap_primary(d, mac)
    audit.info("MAC principale de %s changée par « %s » : %s", d["mac"], user["username"], mac)
    return await _with_groups(await device_row(did))


@_atomic
async def _swap_primary(d: dict, mac: str):
    old = d["mac"]
    await db.run("DELETE FROM device_macs WHERE mac=?", (mac,))
    await db.update("devices", d["id"], {"mac": mac, "random_mac": int(is_random_mac(mac))})
    await db.run("INSERT INTO device_macs(mac, device_id, first_seen, last_seen) VALUES(?,?,?,?)",
                 (old, d["id"], d["first_seen"], d["last_seen"]))
    # le watchdog WoL des moniteurs de l'appareil suit la nouvelle MAC principale
    await db.run("UPDATE monitors SET wol_mac=? WHERE device_id=? AND lower(wol_mac)=lower(?)", (mac, d["id"], old))
    await add_device_event(d["id"], "mac_primary", f"{old} → {mac}")
    await hub.publish("device", await _with_groups(await device_row(d["id"])))


@api.delete("/devices/{did}/macs/{mac}")
async def detach_mac(did: int, mac: str, user=Depends(require_operator), scope: Scope = Depends(get_scope)):
    """Retire une MAC secondaire : vue de nouveau sur le réseau, elle redeviendra un appareil à part."""
    await _scoped_device(did, scope)
    mac = _mac_or_none(mac) or ""
    _, n = await db.execute("DELETE FROM device_macs WHERE mac=? AND device_id=?", (mac, did))
    if not n:
        raise HTTPException(404, "Adresse MAC introuvable pour cet appareil")
    access.invalidate()
    await add_device_event(did, "mac_removed", mac)
    audit.info("MAC %s retirée de l'appareil %s par « %s »", mac, did, user["username"])
    row = await _with_groups(await device_row(did))
    await hub.publish("device", row)
    return row


DEVICE_TYPES_ICONS = ("router", "switch", "ap", "server", "nas", "pc", "laptop", "phone", "tablet", "tv", "media",
                      "printer", "camera", "iot", "console", "other")


class DevicePatch(BaseModel):
    name: str | None = Field(None, max_length=100)
    notes: str | None = Field(None, max_length=backup.MAX_NOTES)
    icon: str | None = Field(None, max_length=32)    # type d'appareil (schéma réseau) ; vide = deviné
    map_x: float | None = Field(None, ge=-100000, le=100000)
    map_y: float | None = Field(None, ge=-100000, le=100000)
    live_x: float | None = Field(None, ge=-100000, le=100000)     # vue vivante : position épinglée
    live_y: float | None = Field(None, ge=-100000, le=100000)

    @field_validator("icon")
    @classmethod
    def _icon(cls, v):
        if v and v not in DEVICE_TYPES_ICONS:
            raise ValueError("Type d'appareil inconnu")
        return v or None
    known: bool | None = None
    favorite: bool | None = None
    groups: list[int] | None = None          # réservé aux administrateurs
    parent_id: int | None = None             # topologie : appareil auquel celui-ci est branché
    port: str | None = Field(None, max_length=40)


@api.patch("/devices/{did}")
async def patch_device(did: int, body: DevicePatch, user=Depends(require_operator),
                       scope: Scope = Depends(get_scope)):
    await _scoped_device(did, scope)
    data = body.model_dump(exclude_unset=True)
    groups = data.pop("groups", None)
    if groups is not None:
        if user["role"] != "admin":
            raise HTTPException(403, "Seul un administrateur peut changer les groupes d'une machine")
        await _set_device_groups(did, groups)
    for k in ("known", "favorite"):
        if k in data:
            data[k] = int(data[k])
    if "parent_id" in data:
        data["parent_id"] = await _check_parent(did, data["parent_id"], scope)
    if "port" in data:
        data["port"] = (data["port"] or "").strip() or None
    await db.update("devices", did, data)
    row = await _with_groups(await device_row(did))
    await hub.publish("device", row)
    return row


async def _check_parent(did: int, parent_id: int | None, scope: Scope) -> int | None:
    """Refuse un parent inexistant ou qui créerait une boucle dans la topologie."""
    if not parent_id:
        return None
    if not scope.device(parent_id) and parent_id != (await db.one("SELECT parent_id FROM devices WHERE id=?", (did,)))["parent_id"]:
        raise HTTPException(400, "Appareil parent introuvable")      # hors du périmètre : même réponse qu'un inconnu
    if not await db.one("SELECT 1 FROM devices WHERE id=?", (parent_id,)):
        raise HTTPException(400, "Appareil parent introuvable")
    if did in await _ancestors(parent_id):
        raise HTTPException(400, "Ce choix créerait une boucle dans la topologie du réseau")
    return parent_id


async def _ancestors(did: int | None) -> set[int]:
    """L'appareil et tout ce qui est au-dessus de lui dans la topologie."""
    out: set[int] = set()
    while did and did not in out:
        out.add(did)
        did = (await db.one("SELECT parent_id FROM devices WHERE id=?", (did,)) or {}).get("parent_id")
    return out


@_atomic
async def _set_device_groups(did: int, groups: list[int]):
    valid = {r["id"] for r in await db.all("SELECT id FROM machine_groups")}
    await db.run("DELETE FROM machine_group_members WHERE device_id=?", (did,))
    for gid in set(groups) & valid:
        await db.run("INSERT INTO machine_group_members(group_id, device_id) VALUES(?, ?)", (gid, did))
    access.invalidate()
    await hub.publish("groups_reload", {})


@api.delete("/devices/{did}", dependencies=[Depends(require_operator)])
async def delete_device(did: int, scope: Scope = Depends(get_scope)):
    await _scoped_device(did, scope)
    await db.run("DELETE FROM devices WHERE id=?", (did,))
    access.invalidate()
    await hub.publish("device_deleted", {"id": did})
    return {"ok": True}


@api.post("/devices/ack-all", dependencies=[Depends(require_operator)])
async def ack_all(scope: Scope = Depends(get_scope)):
    w, p = _where(scope, "id", scope.devices)
    await db.run(f"UPDATE devices SET known=1 WHERE known=0 AND {w}", p)
    await hub.publish("devices_reload", {})
    return {"ok": True}


class AckIn(BaseModel):
    ids: list[int] = Field(min_length=1, max_length=2000)


@api.post("/devices/ack", dependencies=[Depends(require_operator)])
async def ack_devices(body: AckIn, scope: Scope = Depends(get_scope)):
    """Marque comme connus les appareils choisis ; ceux hors du périmètre de l'utilisateur sont ignorés."""
    ids = sorted({i for i in body.ids if scope.device(i)})
    rows = await db.all(f"SELECT id FROM devices WHERE known=0 AND id IN ({','.join('?' * len(ids))})", ids) if ids else []
    if rows:
        ids = [r["id"] for r in rows]
        await db.run(f"UPDATE devices SET known=1 WHERE id IN ({','.join('?' * len(ids))})", ids)
        await hub.publish("devices_reload", {})
    return {"ok": True, "updated": len(rows)}


async def _wake(mac: str, trigger: str, monitor_id: int | None = None, broadcast: str | None = None) -> dict:
    """Réveil demandé depuis l'interface : une erreur si rien n'a pu partir."""
    r = await wake(mac, trigger, monitor_id, broadcast)
    if not r["via"] and not r["raw"]:
        raise HTTPException(503, "Réveil non envoyé : le serveur n'a aucune interface réseau disponible")
    return r


@api.post("/devices/{did}/wake", dependencies=[Depends(require_operator)])
async def wake_device(did: int, user=Depends(require_user), scope: Scope = Depends(get_scope)):
    d = await _scoped_device(did, scope)
    return await _wake(d["mac"], f"manuel ({user['username']})")


@api.post("/scan", dependencies=[Depends(require_operator)])
async def scan_now():
    discovery.trigger_scan()
    return discovery.status()


@api.post("/devices/resolve", dependencies=[Depends(require_admin)])
async def resolve_names():
    await discovery.resolve_all()
    return {"ok": True}


# =========================================================================
# Moniteurs
# =========================================================================
class MemberIn(BaseModel):
    id: int
    required: bool = True


class MonitorIn(BaseModel):
    name: str = Field(min_length=1, max_length=100)
    type: str = "ping"
    target: str | None = Field(None, max_length=500)
    device_id: int | None = None
    config: dict = Field(default_factory=dict)
    notifiers: list[int] = Field(default_factory=list)
    parent_id: int | None = None                 # groupe (service) dont ce moniteur fait partie
    members: list["MemberIn"] | None = None      # pour un groupe : ses moniteurs membres et leur importance
    group_required: bool = True                  # importance de ce moniteur dans son groupe
    clone_of: int | None = None                  # création par clonage : moniteur dont reprendre les secrets
    interval: int = Field(60, ge=10, le=86400)
    retries: int = Field(2, ge=0, le=20)
    timeout: float = Field(30, ge=0.2, le=120)
    enabled: bool = True
    wol_enabled: bool = False
    wol_mac: str | None = None
    wol_after: int = Field(3, ge=1, le=100)
    wol_cooldown: int = Field(600, ge=30, le=86400)
    wol_max_attempts: int = Field(3, ge=1, le=50)
    wol_window_start: str | None = None
    wol_window_end: str | None = None

    @field_validator("type")
    @classmethod
    def _type(cls, v):
        if v not in MONITOR_TYPES:
            raise ValueError("Type de moniteur inconnu")
        return v

    @field_validator("wol_mac")
    @classmethod
    def _mac(cls, v):
        return normalize_mac(v) if v else None

    @field_validator("wol_window_start", "wol_window_end")
    @classmethod
    def _time(cls, v):
        if not v:
            return None
        if not TIME_RE.match(v):
            raise ValueError("Heure attendue au format HH:MM")
        return v

    @field_validator("target")
    @classmethod
    def _target(cls, v):
        return v.strip() or None if v else None

    @model_validator(mode="after")
    def _check(self):
        if self.type not in DEVICE_TYPES:
            self.device_id = None
        if self.type == "http" and not (self.target or "").lower().startswith(("http://", "https://")):
            raise ValueError("L'URL doit commencer par http:// ou https://")
        self.config = clean_check_config(self.type, self.config)
        if self.type == "http" and self.config["auth"] != "none" and "@" in re.split(r"[/?#]", self.target.split("://", 1)[1])[0]:
            raise ValueError("L'URL contient déjà un identifiant : retirez-le, ou choisissez « Aucune » comme authentification")
        if self.type == "http" and self.config["auth"] == "mtls" and not self.target.lower().startswith("https://"):
            raise ValueError("Un certificat client (mTLS) demande une URL en https://")
        if self.type == "group":
            self.target, self.device_id, self.wol_enabled = None, None, False
            return self
        self.members = None
        if self.type == "push":                      # webhook : c'est la machine qui appelle
            self.target, self.device_id = None, None
            if self.wol_enabled and not self.wol_mac:
                raise ValueError("Une adresse MAC est nécessaire pour le Wake-on-LAN")
            return self
        if self.type == "opnsense":
            self.target = (self.target or "").strip()
            if not self.target:
                raise ValueError("Choisissez ce qu'il faut surveiller sur le pare-feu")
            if not self.target.startswith(opnsense_mod.WG_PREFIX):
                self.config = {}                     # délai sans échange : pairs WireGuard seulement
        if self.type in OMADA_TYPES and not self.device_id:
            try:
                self.target = normalize_mac(self.target or "")
            except ValueError:
                raise ValueError("Adresse MAC invalide (ex. 00:00:5e:00:53:01)")
        if not self.target and not self.device_id:
            raise ValueError("Indiquez une cible (IP / nom d'hôte) ou un appareil")
        if self.wol_enabled and not self.wol_mac:
            raise ValueError("Une adresse MAC est nécessaire pour le Wake-on-LAN")
        if bool(self.wol_window_start) != bool(self.wol_window_end):
            raise ValueError("La plage horaire WoL doit avoir un début et une fin")
        return self


def _monitor_data(body: MonitorIn) -> dict:
    data = body.model_dump(exclude={"notifiers", "members", "clone_of"})
    data["group_required"] = int(body.group_required)
    if "group_required" not in body.model_fields_set:
        data.pop("group_required")
    if "parent_id" not in body.model_fields_set:      # champ non envoyé : appartenance inchangée
        data.pop("parent_id")
    data["config"] = json.dumps(data["config"])
    for k in ("enabled", "wol_enabled"):
        data[k] = int(data[k])
    return data


async def _group_ancestors(gid: int | None) -> set[int]:
    out = set()
    while gid and gid not in out:
        out.add(gid)
        row = await db.one("SELECT parent_id FROM monitors WHERE id=?", (gid,))
        gid = row["parent_id"] if row else None
    return out


async def _check_group_links(mid: int | None, body: MonitorIn):
    """Le parent doit être un groupe ; pas de boucle (un groupe ne peut pas se contenir lui-même)."""
    if mid is not None and "parent_id" not in body.model_fields_set:   # champ absent : parent inchangé
        row = await db.one("SELECT parent_id FROM monitors WHERE id=?", (mid,))
        body.parent_id = row["parent_id"] if row else None
    if body.parent_id:
        parent = await db.one("SELECT type FROM monitors WHERE id=?", (body.parent_id,))
        if not parent or parent["type"] != "group":
            raise HTTPException(400, "Le moniteur parent doit être un groupe")
        if mid is not None and mid in await _group_ancestors(body.parent_id):
            raise HTTPException(400, "Un groupe ne peut pas faire partie de lui-même")
    if body.type == "group" and body.members:
        ancestors = (await _group_ancestors(body.parent_id)) | ({mid} if mid else set())
        if {x.id for x in body.members} & ancestors:
            raise HTTPException(400, "Un groupe ne peut pas contenir l'un de ses groupes parents")


@_atomic
async def _save_monitor_members(gid: int, members: list | None):
    if members is None:
        return
    old = {r["id"] for r in await db.all("SELECT id FROM monitors WHERE parent_id=?", (gid,))}
    valid = {r["id"] for r in await db.all("SELECT id FROM monitors WHERE id != ?", (gid,))}
    wanted = {x.id: x.required for x in members if x.id in valid}
    for x in old - set(wanted):
        await db.run("UPDATE monitors SET parent_id=NULL WHERE id=?", (x,))
    for x, required in wanted.items():
        await db.run("UPDATE monitors SET parent_id=?, group_required=? WHERE id=?", (gid, int(required), x))
    maintenance.invalidate()


@_atomic
async def _save_monitor_notifiers(mid: int, ids: list[int]):
    await db.run("DELETE FROM monitor_notifiers WHERE monitor_id=?", (mid,))
    valid = {r["id"] for r in await db.all("SELECT id FROM notifiers")}
    for nid in set(ids) & valid:
        await db.run("INSERT INTO monitor_notifiers(monitor_id, notifier_id) VALUES(?, ?)", (mid, nid))


async def _monitor_stats(mid: int | None = None) -> dict[int, dict]:
    """Disponibilité 24 h (mesures) et 7 / 30 jours (totaux journaliers, bien moins coûteux que de relire
    un mois de mesures), pour un moniteur ou pour tous en une seule passe."""
    now, one = time.time(), "" if mid is None else " AND monitor_id=?"
    p = () if mid is None else (mid,)
    out: dict[int, dict] = {}
    for r in await db.all(
            "SELECT monitor_id, AVG(CASE WHEN status IN (1,2,4) THEN 1.0 WHEN status=0 THEN 0.0 END) AS u, "
            f"AVG(latency) AS l FROM heartbeats WHERE ts > ?{one} GROUP BY monitor_id", (now - 86400, *p)):
        out.setdefault(r["monitor_id"], {}).update(uptime_24h=r["u"], avg_latency_24h=r["l"])
    for label, days in (("uptime_7d", 7), ("uptime_30d", 30)):
        for r in await db.all(
                "SELECT monitor_id, CASE WHEN SUM(up + down) > 0 THEN 1.0 * SUM(up) / SUM(up + down) END AS u "
                f"FROM monitor_daily WHERE day >= ?{one} GROUP BY monitor_id", (_last_days(days, now)[0], *p)):
            out.setdefault(r["monitor_id"], {})[label] = r["u"]
    for r in await db.all(f"SELECT id, interval FROM monitors WHERE type='push'{one.replace('monitor_id', 'id')}", p):
        if r["id"] in out:
            out[r["id"]]["uptime_24h"] = await _push_uptime(r["id"], now - 86400, r["interval"])
    return out


def _last_days(n: int, now: float) -> list[str]:
    """Les n derniers jours, aujourd'hui compris (AAAA-MM-JJ), du plus ancien au plus récent. Par le calendrier :
    en retirant n fois 24 h, un jour manquerait ou serait compté deux fois au changement d'heure."""
    today = date.fromtimestamp(now)
    return [(today - timedelta(days=i)).isoformat() for i in range(n - 1, -1, -1)]


async def _push_uptime(mid: int, since: float, interval: int) -> float | None:
    """Disponibilité d'un Push HTTP en temps, et non en nombre de battements : une machine qui en envoie un par
    minute avec un délai d'une heure ne compterait sinon qu'un échec pour soixante succès."""
    r = await db.one(
        "SELECT SUM(CASE WHEN status IN (1,2,4) THEN d END) AS up, SUM(CASE WHEN status IN (0,1,2,4) THEN d END) AS n FROM "
        "(SELECT status, min(COALESCE(LEAD(ts) OVER (ORDER BY ts), ?) - ts, ?) AS d FROM heartbeats "
        "WHERE monitor_id=? AND ts > ?)", (time.time(), max(10, interval) * 2.5 + 30, mid, since))
    return (r["up"] or 0) / r["n"] if r["n"] else None


_NO_STATS = {"uptime_24h": None, "avg_latency_24h": None, "uptime_7d": None, "uptime_30d": None}


async def _monitor_full(mid: int, stats: dict | None = None):
    m = await db.one("SELECT m.*, d.ip AS device_ip, COALESCE(d.name, d.hostname) AS device_name "
                     "FROM monitors m LEFT JOIN devices d ON d.id = m.device_id WHERE m.id=?", (mid,))
    if not m:
        return None
    if stats is None:
        stats = await _monitor_stats(mid)
    m.update({**_NO_STATS, **stats.get(mid, {})})
    beats = await db.all("SELECT ts, status, latency, msg FROM heartbeats WHERE monitor_id=? "
                         "ORDER BY ts DESC LIMIT 60", (mid,))
    m["beats"] = beats[::-1]
    try:
        m["config"] = json.loads(m.get("config") or "{}")
    except ValueError:
        m["config"] = {}
    # mots de passe des sondes (bases de données, messagerie…) : jamais renvoyés au navigateur
    for k in SECRET_CONFIG_KEYS:
        if k in m["config"]:
            m["config"][k + "_set"] = bool(m["config"][k])
            m["config"][k] = ""
    m["members"] = [{"id": r["id"], "required": bool(r["group_required"])} for r in await db.all(
        "SELECT id, group_required FROM monitors WHERE parent_id=? ORDER BY name COLLATE NOCASE", (mid,))] \
        if m["type"] == "group" else []
    m["notifiers"] = [r["notifier_id"] for r in await db.all(
        "SELECT notifier_id FROM monitor_notifiers WHERE monitor_id=?", (mid,))]
    m.update(runner.runtime(mid))
    m.update(runner.unsaved.get(mid, {}))             # état constaté que la base n'a pas pu enregistrer
    return m


@api.get("/monitors/meta")
async def monitor_meta():
    return {"types": MONITOR_TYPES, "device_types": DEVICE_TYPES, "dns_types": DNS_TYPES}


@api.get("/monitors/types")
async def monitor_types():
    return MONITOR_TYPES


def _check_monitor_scope(body: MonitorIn, scope: Scope, old: dict | None = None):
    """Un utilisateur limité à certains groupes ne surveille / réveille que ses machines. old : le moniteur
    modifié, dont la cible et le groupe, choisis par un compte sans restriction, sont conservés."""
    if scope.all:
        return
    if not body.device_id or not scope.device(body.device_id):
        raise HTTPException(403, "Vous ne pouvez surveiller que les machines de vos groupes")
    # la cible libre sert à la place d'un appareil sans adresse : elle ne peut pas viser une autre machine
    body.target = old["target"] if old and old["device_id"] == body.device_id else None
    if body.wol_mac and not scope.mac(body.wol_mac):
        raise HTTPException(403, "Cette adresse MAC n'appartient pas à une machine de vos groupes")
    if body.parent_id and not scope.monitor(body.parent_id):
        raise HTTPException(403, "Ce groupe de moniteurs ne fait pas partie de votre périmètre")


async def _scoped_monitor(mid: int, scope: Scope):
    if not scope.monitor(mid) or not await db.one("SELECT id FROM monitors WHERE id=?", (mid,)):
        raise HTTPException(404, "Moniteur introuvable")


@api.get("/monitors")
async def monitors(scope: Scope = Depends(get_scope), user=Depends(require_user)):
    w, p = _where(scope, "id", scope.monitors)
    ids = await db.all(f"SELECT id FROM monitors WHERE {w} ORDER BY name COLLATE NOCASE", p)
    stats = await _monitor_stats()                   # une passe pour tous (au lieu de 3 requêtes par moniteur)
    return [_hide_token(await _monitor_full(r["id"], stats), user, scope) for r in ids]


def _hide_token(m: dict, user, scope: Scope) -> dict:
    """Le jeton d'un webhook permet d'envoyer de faux battements : réservé aux opérateurs. De même pour
    un mot de passe ou un jeton écrit dans l'adresse d'une sonde HTTP (https://compte:secret@…, ?token=…)."""
    if m and ROLES.get(user["role"], 0) < ROLES["operator"]:
        m.pop("push_token", None)
        m["target"] = mask_url(m.get("target"))
    return redact(scope, "monitor", m)


@api.get("/monitors/{mid}")
async def monitor(mid: int, scope: Scope = Depends(get_scope), user=Depends(require_user)):
    await _scoped_monitor(mid, scope)
    m = _hide_token(await _monitor_full(mid), user, scope)
    m["wol_log"] = await db.all("SELECT * FROM wol_log WHERE monitor_id=? ORDER BY ts DESC LIMIT 50", (mid,))
    m.update(await _state_since(mid))
    return m


async def _state_since(mid: int) -> dict:
    """Début de l'état actuel, d'après les mesures conservées. En attente (nouvel essai) et partiel comptent
    comme en ligne (sauf mises à jour : « partiel » = mise à jour en attente). state_since_min : aucun autre état dans
    l'historique, l'état dure depuis au moins ce temps."""
    last = await db.one("SELECT status FROM heartbeats WHERE monitor_id=? ORDER BY ts DESC LIMIT 1", (mid,))
    if not last:
        return {"state_since": None, "state_since_min": False}
    alike = (1, 2) if is_updates(await db.one("SELECT type, target FROM monitors WHERE id=?", (mid,))) else (1, 2, 4)
    same = alike if last["status"] in alike else (last["status"],)
    other = await db.one(f"SELECT ts FROM heartbeats WHERE monitor_id=? AND status NOT IN ({in_marks(same)}) "
                         "ORDER BY ts DESC LIMIT 1", (mid, *same))
    first = await db.one("SELECT MIN(ts) AS ts FROM heartbeats WHERE monitor_id=? AND ts > ?",
                         (mid, other["ts"] if other else 0))
    return {"state_since": first["ts"], "state_since_min": other is None}


async def _keep_secrets(src_id: int, body: MonitorIn, user):
    """Mot de passe laissé vide : celui enregistré sur le moniteur `src_id` (le même, ou celui que l'on clone)
    est repris, mais seulement si la sonde vise toujours le même serveur (sinon il serait envoyé à une
    autre machine : à ressaisir)."""
    old = await db.one("SELECT type, config, target, device_id FROM monitors WHERE id=?", (src_id,))
    if not old or old["type"] != body.type:
        return
    prev = json.loads(old["config"] or "{}")
    same_target = (old["device_id"] == body.device_id
                   and httpauth.destination(old["target"], prev) == httpauth.destination(body.target, body.config))
    # opérateur : aucun réglage de la sonde ne change sans le mot de passe. Sinon il pourrait lancer ses
    # propres requêtes avec un compte qu'il ne connaît pas, ou couper le chiffrement pour l'intercepter
    try:
        before = clean_check_config(body.type, prev)
    except ValueError:
        before = prev
    same_config = all(before.get(k) == v for k, v in body.config.items() if k not in SECRET_CONFIG_KEYS)
    k = httpauth.secret_key(body.config)                 # (None : sonde HTTP sans authentification)
    if k in body.config and not body.config[k] and prev.get(k):
        if not same_target:
            raise HTTPException(400, "Le serveur ou l'authentification a changé : ressaisissez le mot de passe, le jeton ou la clé"
                                if body.type == "http" else "La cible de la sonde a changé : ressaisissez le mot de passe")
        if not same_config and user["role"] != "admin":
            raise HTTPException(400, "Les réglages de la sonde ont changé : ressaisissez le mot de passe")
        body.config[k] = prev[k]


async def _check_auth(body: MonitorIn):
    """Sonde HTTP avec authentification : le secret (saisi ou repris) est là, et le certificat client est utilisable."""
    if body.type != "http":
        return
    k = httpauth.secret_key(body.config)
    if k and not body.config[k]:
        raise HTTPException(400, "Collez la clé privée du certificat client" if k == "tls_key" else "Indiquez le mot de passe, le jeton ou le secret")
    if body.config["auth"] == "mtls":
        try:
            await httpauth.tls_context(body.config)
        except ValueError as e:
            raise HTTPException(400, str(e))


@api.post("/monitors", dependencies=[Depends(require_operator)])
async def create_monitor(body: MonitorIn, scope: Scope = Depends(get_scope), user=Depends(require_user)):
    _check_monitor_scope(body, scope)
    await _check_group_links(None, body)
    if body.clone_of is not None:
        # clonage : mêmes droits que pour lire le moniteur d'origine
        await _scoped_monitor(body.clone_of, scope)
        await _keep_secrets(body.clone_of, body, user)
    await _check_auth(body)
    data = _monitor_data(body)
    data["created_at"] = time.time()
    if body.type == "push":
        data["push_token"] = secrets.token_urlsafe(24)
    mid = await db.insert("monitors", data)
    await _save_monitor_notifiers(mid, body.notifiers)
    await _save_monitor_members(mid, body.members)
    maintenance.invalidate()                          # une maintenance sur un groupe couvre ses membres
    runner.poke(body.parent_id)
    access.invalidate()
    if body.enabled:
        runner.reload(mid)
    return await _monitor_full(mid)


@api.put("/monitors/{mid}", dependencies=[Depends(require_operator)])
async def update_monitor(mid: int, body: MonitorIn, scope: Scope = Depends(get_scope), user=Depends(require_user)):
    await _scoped_monitor(mid, scope)
    old = await db.one("SELECT parent_id, type, target, device_id, config, enabled FROM monitors WHERE id=?", (mid,))
    if not scope.all:                                 # groupe de moniteurs et importance : non proposés à un compte limité
        body.parent_id = None
        body.model_fields_set.difference_update(("parent_id", "group_required"))
    _check_monitor_scope(body, scope, old)
    await _check_group_links(mid, body)
    old_parent = old["parent_id"]
    await _keep_secrets(mid, body, user)
    await _check_auth(body)
    data = _monitor_data(body)
    # état remis à zéro seulement si la vérification elle-même change : un renommage ou un nouvel
    # intervalle ne doit ni renvoyer d'alerte, ni relancer une salve de réveils, ni perdre le « rétabli »
    reset = (not old["enabled"] or old["type"] != data["type"] or old["target"] != data["target"]
             or old["device_id"] != data["device_id"] or json.loads(old["config"] or "{}") != json.loads(data["config"]))
    if reset:
        data["status"] = -1
    if body.type == "push":
        if not (await db.one("SELECT push_token FROM monitors WHERE id=?", (mid,)))["push_token"]:
            data["push_token"] = secrets.token_urlsafe(24)
    else:
        data["push_token"] = None
    await db.update("monitors", mid, data)
    await _save_monitor_notifiers(mid, body.notifiers)
    await _save_monitor_members(mid, body.members)
    if body.type != "group":                          # ce n'est plus un groupe : on libère ses membres
        await db.run("UPDATE monitors SET parent_id=NULL WHERE parent_id=?", (mid,))
    maintenance.invalidate()
    runner.poke(old_parent)
    runner.poke(body.parent_id)
    access.invalidate()
    if body.enabled:
        runner.reload(mid, keep_state=not reset)
    else:
        runner.remove(mid)
    m = await _monitor_full(mid)
    await hub.publish("monitor", m)
    return m


@api.post("/monitors/{mid}/toggle", dependencies=[Depends(require_operator)])
async def toggle_monitor(mid: int, scope: Scope = Depends(get_scope)):
    await _scoped_monitor(mid, scope)
    m = await db.one("SELECT enabled FROM monitors WHERE id=?", (mid,))
    if not m:
        raise HTTPException(404, "Moniteur introuvable")
    enabled = 0 if m["enabled"] else 1
    await db.update("monitors", mid, {"enabled": enabled, "status": -1})
    runner.reload(mid) if enabled else runner.remove(mid)
    runner.poke((await db.one("SELECT parent_id FROM monitors WHERE id=?", (mid,)))["parent_id"])
    full = await _monitor_full(mid)
    await hub.publish("monitor", full)
    return full


@api.delete("/monitors/{mid}", dependencies=[Depends(require_operator)])
async def delete_monitor(mid: int, scope: Scope = Depends(get_scope)):
    await _scoped_monitor(mid, scope)
    runner.remove(mid)
    parent = await db.one("SELECT parent_id FROM monitors WHERE id=?", (mid,))
    await db.run("DELETE FROM monitors WHERE id=?", (mid,))
    maintenance.invalidate()                          # l'identifiant peut resservir à un autre moniteur
    runner.poke(parent and parent["parent_id"])
    access.invalidate()
    await hub.publish("monitor_deleted", {"id": mid})
    return {"ok": True}


@api.get("/monitors/{mid}/heartbeats")
async def heartbeats(mid: int, hours: float = 24, scope: Scope = Depends(get_scope)):
    await _scoped_monitor(mid, scope)
    hours = min(max(hours, 0.1), 24 * 90)
    since = time.time() - hours * 3600
    n = (await db.one("SELECT COUNT(*) AS n FROM heartbeats WHERE monitor_id=? AND ts > ?", (mid, since)))["n"]
    if n <= HISTORY_POINTS:
        return await db.all("SELECT ts, status, latency, msg FROM heartbeats WHERE monitor_id=? AND ts > ? ORDER BY ts",
                            (mid, since))
    # longue période : agrégation par tranche (au plus HISTORY_POINTS points) ; une tranche contenant
    # une panne est affichée en panne, la latence est la moyenne des vérifications réussies
    bucket = hours * 3600 / HISTORY_POINTS
    return await db.all(
        "SELECT MIN(ts) AS ts, CASE WHEN SUM(status=0) > 0 THEN 0 WHEN SUM(status=4) > 0 THEN 4 "
        "WHEN SUM(status=1) > 0 THEN 1 ELSE MAX(status) END AS status, "
        "AVG(CASE WHEN status=1 THEN latency END) AS latency, NULL AS msg "
        "FROM heartbeats WHERE monitor_id=? AND ts > ? GROUP BY CAST((ts - ?) / ? AS INTEGER) ORDER BY 1",
        (mid, since, since, bucket))


MAX_STATES = 1000              # périodes d'état renvoyées au plus, les plus récentes


@api.get("/monitors/{mid}/states")
async def monitor_states(mid: int, hours: float = 24, scope: Scope = Depends(get_scope)):
    """Périodes successives d'un même état, calculées sur chaque mesure : sur une longue période, l'historique
    ci-dessus est regroupé par tranches, qui ne donnent ni l'heure ni la durée exactes d'un arrêt.
    status null : pas de mesure. La dernière période (end null) dure tant que les mesures (last) se suivent."""
    await _scoped_monitor(mid, scope)
    m = await db.one("SELECT interval FROM monitors WHERE id=?", (mid,))
    since = time.time() - min(max(hours, 0.1), 24 * 90) * 3600
    limit = max(10, int(m["interval"])) * 2.5 + 30      # au-delà, l'état n'est plus prolongé (même règle que l'interface)
    ends = await db.one("SELECT MAX(CASE WHEN ts <= ? THEN ts END) AS before, MAX(ts) AS last FROM heartbeats "
                        "WHERE monitor_id=?", (since, mid))
    rows = await db.all(
        "SELECT ts, status, msg, prev_ts FROM (SELECT ts, status, msg, LAG(ts) OVER w AS prev_ts, "
        "LAG(status) OVER w AS prev_status FROM heartbeats WHERE monitor_id=? AND ts >= ? WINDOW w AS (ORDER BY ts)) "
        "WHERE prev_ts IS NULL OR status <> prev_status OR ts - prev_ts > ? ORDER BY ts DESC LIMIT ?",
        (mid, ends["before"] or since, 2 * limit, MAX_STATES + 1))
    more, periods = len(rows) > MAX_STATES, []
    for r in reversed(rows[:MAX_STATES]):
        if periods:
            periods[-1]["end"] = r["ts"]
            if r["ts"] - r["prev_ts"] > 2 * limit:      # moniteur en pause, service arrêté…
                periods[-1]["end"] = r["prev_ts"] + limit
                periods.append({"status": None, "start": r["prev_ts"] + limit, "end": r["ts"], "msg": None})
        periods.append({"status": r["status"], "start": r["ts"], "end": None, "msg": r["msg"]})
    periods = [{**p, "start": max(p["start"], since), "cut": p["start"] <= since}
               for p in periods if p["end"] is None or p["end"] > since]
    return {"periods": periods, "last": ends["last"], "limit": limit, "more": more}


GAP_POINTS = 600               # points au plus pour le graphique de régularité des battements


@api.get("/monitors/{mid}/push-gaps")
async def push_gaps(mid: int, hours: float = 24, scope: Scope = Depends(get_scope)):
    """Push HTTP : délai écoulé entre deux battements reçus, comparé au délai maximal autorisé.
    Longue période : regroupement par tranche (délai le plus long de la tranche)."""
    await _scoped_monitor(mid, scope)
    m = await db.one("SELECT interval FROM monitors WHERE id=?", (mid,))
    hours = min(max(hours, 0.1), 24 * 90)
    since = time.time() - hours * 3600
    # battements reçus ; avant la 0.13.2 la colonne « received » n'existait pas : les échecs constatés
    # faute de battement se reconnaissent alors à leur message
    rows = await db.all(
        "SELECT ts, status FROM heartbeats WHERE monitor_id=? AND ts > ? AND (received=1 OR "
        "(received IS NULL AND status != 3 AND msg NOT LIKE 'Aucun battement%')) ORDER BY ts", (mid, since))
    prev = await db.one(
        "SELECT MAX(ts) AS ts FROM heartbeats WHERE monitor_id=? AND ts <= ? AND (received=1 OR "
        "(received IS NULL AND status != 3 AND msg NOT LIKE 'Aucun battement%'))", (mid, since))
    last = prev["ts"] if prev else None
    gaps = []
    for r in rows:
        if last is not None:
            gaps.append({"t": r["ts"], "gap": round(r["ts"] - last, 1), "ok": r["status"] == 1})
        last = r["ts"]
    if len(gaps) > GAP_POINTS:
        size = hours * 3600 / GAP_POINTS
        grouped: dict[int, dict] = {}
        for g in gaps:
            k = int((g["t"] - since) // size)
            cur = grouped.get(k)
            if not cur or g["gap"] > cur["gap"]:
                grouped[k] = {**g, "ok": g["ok"] and (cur["ok"] if cur else True)}
        gaps = [grouped[k] for k in sorted(grouped)]
    return {"deadline": max(10, int(m["interval"])), "received": len(rows), "gaps": gaps}


@api.post("/monitors/{mid}/wake", dependencies=[Depends(require_operator)])
async def wake_monitor(mid: int, user=Depends(require_user), scope: Scope = Depends(get_scope)):
    await _scoped_monitor(mid, scope)
    m = await db.one("SELECT wol_mac FROM monitors WHERE id=?", (mid,))
    if not m["wol_mac"] or not scope.mac(m["wol_mac"]):
        raise HTTPException(400, "Aucune adresse MAC configurée pour ce moniteur")
    return await _wake(m["wol_mac"], f"manuel ({user['username']})", mid)


# =========================================================================
# Wake-on-LAN manuel + journal
# =========================================================================
class WakeIn(BaseModel):
    mac: str
    broadcast: str | None = Field(None, max_length=15)

    @field_validator("mac")
    @classmethod
    def _mac(cls, v):
        return normalize_mac(v)

    @field_validator("broadcast")
    @classmethod
    def _broadcast(cls, v):
        # adresse IPv4 seulement (un nom d'hôte demanderait une résolution DNS), et du réseau local : le
        # paquet magique n'a rien à faire sur Internet
        if not v:
            return None
        try:
            ip = ipaddress.IPv4Address(v.strip())
        except ValueError:
            raise ValueError("Adresse de diffusion invalide (adresse IPv4 attendue, ex. 192.168.1.255)")
        if not (ip.is_private or ip == ipaddress.IPv4Address("255.255.255.255")) or ip.is_loopback:
            raise ValueError("Adresse de diffusion hors du réseau local")
        return str(ip)


@api.post("/wol", dependencies=[Depends(require_operator)])
async def wol_send(body: WakeIn, user=Depends(require_user), scope: Scope = Depends(get_scope)):
    if not scope.mac(body.mac):
        raise HTTPException(403, "Cette adresse MAC n'appartient pas à une machine de vos groupes")
    return await _wake(body.mac, f"manuel ({user['username']})", broadcast=body.broadcast or None)


@api.get("/wol/log")
async def wol_log(limit: int = Query(200, ge=1, le=1000), scope: Scope = Depends(get_scope)):
    w, p = _where(scope, "w.mac", scope.macs)
    rows = await db.all(
        "SELECT w.*, m.name AS monitor_name, COALESCE(d.name, d.hostname, d.ip) AS device_label, d.id AS device_id "
        "FROM wol_log w LEFT JOIN monitors m ON m.id = w.monitor_id "
        "LEFT JOIN devices d ON d.id = COALESCE((SELECT id FROM devices WHERE mac = w.mac), "
        "(SELECT device_id FROM device_macs WHERE mac = w.mac)) "
        f"WHERE {w} ORDER BY w.ts DESC LIMIT ?", (*p, min(limit, 1000)))
    for r in rows:
        if not scope.monitor(r["monitor_id"]):        # moniteur d'une autre machine, qui réveille celle-ci
            r["monitor_name"] = None
    return rows


# =========================================================================
# Paramètres
# =========================================================================
def _public_settings() -> dict:
    vals = db.settings
    for k in SECRET_SETTINGS:
        vals[k] = ""                                  # jamais renvoyé ; voir secrets_set
    return vals


@api.get("/settings", dependencies=[Depends(require_admin)])
async def get_settings():
    return {"values": _public_settings(), "defaults": DEFAULT_SETTINGS, "interfaces": list_interfaces(),
            "secrets_set": {k: bool(db.setting(k)) for k in SECRET_SETTINGS}, "influx": influx.status(),
            "mqtt": mqtt.status(), "syslog": log_center.syslog.status()}


def _origin(url) -> str:
    """Schéma et hôte d'une URL (http://hote:port) : un secret ne suit pas un changement de serveur."""
    url = str(url or "").strip()
    try:
        u = urlsplit(url)
    except ValueError:
        return url
    return f"{u.scheme.lower()}://{u.netloc.lower()}"


def _check_secret_anchor(clean: dict, secrets_: tuple, anchors: tuple, norm, message: str):
    """Un secret enregistré n'est jamais envoyé à un autre serveur que celui pour lequel il a été saisi
    (session d'administration détournée, fichier de configuration modifié) : si l'adresse change sans que
    le secret soit ressaisi, refus. Si l'un des deux seulement l'est (jeton ou mot de passe), l'autre est effacé."""
    missing = [k for k in secrets_ if db.setting(k) and k not in clean]
    if not missing or not any(clean.get(k) and norm(clean[k]) != norm(db.setting(k)) for k in anchors):
        return
    if not any(k in clean for k in secrets_):
        raise HTTPException(400, message)
    for k in missing:
        clean[k] = ""


def check_values(clean: dict) -> dict:
    """Valeurs déjà converties (normalize_setting) : mises en forme et refusées selon les mêmes règles à la
    saisie et à l'import d'une sauvegarde. Seuls les paramètres présents sont vérifiés."""
    if "backup_copy_mode" in clean and clean["backup_copy_mode"] not in ("", *TARGETS):
        raise HTTPException(400, "Emplacement de copie des sauvegardes invalide")
    for k in ("backup_smb_path", "backup_smb_username", "backup_usb_path", "omada_client_id", "omada_site", "opnsense_key"):
        if k in clean:
            clean[k] = clean[k].strip()
    for k, message in (("omada_url", "L'adresse du contrôleur Omada doit commencer par https:// ou http://"),
                       ("opnsense_url", "L'adresse du pare-feu OPNsense doit commencer par https:// ou http://"),
                       ("public_url", "L'adresse publique doit commencer par http:// ou https://")):
        if k in clean:
            clean[k] = clean[k].strip().rstrip("/")
            if clean[k] and not clean[k].startswith(("http://", "https://")):
                raise HTTPException(400, message)
    if clean.get("influx_version", "2") not in ("1", "2"):
        raise HTTPException(400, "Version d'InfluxDB invalide")
    url = clean.get("influx_url", "")
    if url and not url.startswith(("http://", "https://")):
        raise HTTPException(400, "L'URL InfluxDB doit commencer par http:// ou https://")
    for k in URL_SETTINGS:
        if clean.get(k) and not valid_http_url(clean[k]):
            raise HTTPException(400, "Adresse invalide : vérifiez le nom d'hôte et le port")
    if clean.get("influx_interval", 60) < 10:
        raise HTTPException(400, "L'intervalle d'export InfluxDB doit être d'au moins 10 s")
    if clean.get("influx_prefix") is not None and not re.fullmatch(r"[A-Za-z0-9_]{1,32}", clean["influx_prefix"]):
        raise HTTPException(400, "Préfixe InfluxDB : lettres, chiffres et _ uniquement (32 max.)")
    if clean.get("scan_interval", 60) < 30:
        raise HTTPException(400, "L'intervalle de scan doit être d'au moins 30 s")
    if clean.get("offline_after", 60) < 60:
        raise HTTPException(400, "Le délai hors ligne doit être d'au moins 60 s")
    if not 0 <= clean.get("backup_keep", 7) <= 365:
        raise HTTPException(400, "Le nombre de sauvegardes conservées doit être entre 0 et 365")
    if "notify_lang" in clean and clean["notify_lang"] not in i18n.LANGS:
        raise HTTPException(400, "Langue non prise en charge")
    for k in ("mqtt_base_topic", "mqtt_discovery_prefix"):
        if k in clean:
            clean[k] = clean[k].strip().strip("/")
            if not TOPIC_RE.fullmatch(clean[k]) or "+" in clean[k] or "#" in clean[k]:
                raise HTTPException(400, "Sujet MQTT invalide : lettres, chiffres, - _ et / uniquement")
    if clean.get("syslog_protocol", "udp") not in ("udp", "tcp", "tls"):
        raise HTTPException(400, "Protocole Syslog invalide")
    if clean.get("syslog_format", "rfc5424") not in ("rfc5424", "rfc3164", "json"):
        raise HTTPException(400, "Format Syslog invalide")
    if clean.get("syslog_facility", "local0") not in FACILITIES or clean.get("syslog_level", "INFO") not in LEVELS:
        raise HTTPException(400, "Catégorie ou niveau Syslog invalide")
    if not 1 <= clean.get("syslog_port", 514) <= 65535:
        raise HTTPException(400, "Le port Syslog doit être entre 1 et 65535")
    if clean.get("mqtt_devices", "favorites") not in ("none", "favorites", "known", "all"):
        raise HTTPException(400, "Valeur invalide pour mqtt_devices")
    if not 1 <= clean.get("mqtt_port", 1883) <= 65535:
        raise HTTPException(400, "Le port MQTT doit être entre 1 et 65535")
    if "mfa_required_roles" in clean:
        roles = [r.strip() for r in clean["mfa_required_roles"].split(",") if r.strip()]
        if any(r not in ROLES for r in roles):
            raise HTTPException(400, "Rôle inconnu dans la MFA obligatoire")
        clean["mfa_required_roles"] = ",".join(r for r in ROLES if r in roles)
    return clean


def _clean_settings(values: dict) -> dict:
    """Convertit les valeurs reçues ; un secret vide signifie « inchangé », null signifie « effacer »."""
    clean = {}
    for k, v in values.items():
        if k not in DEFAULT_SETTINGS:
            continue
        if k in SECRET_SETTINGS:
            if v is None:
                clean[k] = ""
            elif v != "":
                if not encodable(str(v)):
                    raise HTTPException(400, f"Valeur invalide pour {k}")
                clean[k] = str(v)
            continue
        try:
            v = normalize_setting(k, v)
        except (TypeError, ValueError, OverflowError) as e:
            raise HTTPException(400, f"Valeur invalide pour {k}" if str(e) == k else f"Valeur invalide : {e}")
        clean[k] = v
    check_values(clean)
    # le mot de passe enregistré n'est jamais envoyé à un autre serveur que celui pour lequel il a été saisi
    if clean.get("backup_smb_path") and db.setting("backup_smb_password") and "backup_smb_password" not in clean:
        def server(path):
            try:
                return parse_smb(path)[:2]
            except CopyError:
                return None
        if server(clean["backup_smb_path"]) != server(db.setting("backup_smb_path")):
            raise HTTPException(400, "Le serveur de partage a changé : saisissez de nouveau son mot de passe")
    _check_secret_anchor(clean, ("omada_client_secret",), ("omada_url",), _origin,
                         "Le contrôleur Omada a changé : saisissez de nouveau le secret de l'application")
    _check_secret_anchor(clean, ("opnsense_secret",), ("opnsense_url",), _origin,
                         "Le pare-feu OPNsense a changé : saisissez de nouveau le secret de la clé d'API")
    _check_secret_anchor(clean, ("influx_token", "influx_password"), ("influx_url",), _origin,
                         "L'adresse d'InfluxDB a changé : saisissez de nouveau son jeton ou son mot de passe")
    _check_secret_anchor(clean, ("mqtt_password",), ("mqtt_host", "mqtt_port"), str,
                         "Le serveur MQTT a changé : saisissez de nouveau son mot de passe")
    return clean


@api.put("/settings", dependencies=[Depends(require_admin)])
async def put_settings(values: dict, request: Request):
    clean = _clean_settings(values)
    if clean.get("backup_copy_mode"):
        try:
            offsite.target(offsite.config(clean))
        except CopyError as e:
            raise HTTPException(400, str(e))
        if clean.get("backup_keep", db.setting("backup_keep")) < 1:
            raise HTTPException(400, "La copie des sauvegardes demande au moins une sauvegarde quotidienne conservée")
    iface_changed = "interface" in clean and clean["interface"] != db.setting("interface")
    changed = {k for k, v in clean.items() if db.setting(k) != v}
    await db.save_settings(clean)
    if iface_changed:
        discovery.restart()
    influx.reconfigured()
    if any(k.startswith("mqtt_") or k in ("notify_lang", "public_url") for k in changed):
        mqtt.reconfigured()                          # reconnexion seulement si un réglage utile a changé
    if any(k.startswith(("backup_copy_", "backup_smb_", "backup_usb_")) for k in changed):
        offsite.kick(force=True)
    if "mfa_required_roles" in changed:
        await _close_without_mfa()
    if any(k.startswith("syslog_") for k in changed):
        log_center.syslog.reconfigured()
    if any(k.startswith("opnsense_") for k in changed):
        opnsense.reset()
    if any(k.startswith("omada_") for k in changed):
        omada.reset()
        discovery.trigger_omada()
    if changed:
        audit.info("Paramètres modifiés par « %s » : %s", getattr(request.state, "username", "?"), ", ".join(sorted(changed)))
    return _public_settings()


@api.post("/settings/influx/test", dependencies=[Depends(require_admin)])
async def influx_test(values: dict):
    """Envoie un instantané réel avec la configuration saisie (même non enregistrée)."""
    cfg = influx.config(_clean_settings(values))
    if not cfg["influx_url"]:
        raise HTTPException(400, "Renseignez l'URL d'InfluxDB")
    lines = await influx.snapshot_lines(cfg["influx_prefix"] or "wolw")
    t0 = time.time()
    try:
        await influx.write(lines, cfg)
    except Exception as e:
        raise HTTPException(400, e.args[0] if e.args else str(e))
    return {"ok": True, "points": len(lines), "ms": round((time.time() - t0) * 1000)}


@api.post("/settings/omada/test", dependencies=[Depends(require_admin)])
async def omada_test(values: dict):
    """Lecture d'essai de la liste des clients avec la configuration saisie (même non enregistrée)."""
    try:
        return await omada_mod.test(_clean_settings(values))
    except omada_mod.OmadaError as e:
        raise HTTPException(400, f"API Omada : {e}")


@api.get("/settings/omada/status", dependencies=[Depends(require_admin)])
async def omada_status():
    return {"configured": bool(db.setting("omada_url") and db.setting("omada_client_secret")),
            "last_error": omada.last_error}


@api.post("/settings/opnsense/test", dependencies=[Depends(require_admin)])
async def opnsense_test(values: dict):
    """Lecture d'essai des services avec la configuration saisie (même non enregistrée)."""
    try:
        return await opnsense_mod.test(_clean_settings(values))
    except opnsense_mod.OPNsenseError as e:
        raise HTTPException(400, f"API OPNsense : {e}")


@api.get("/settings/opnsense/status", dependencies=[Depends(require_admin)])
async def opnsense_status():
    return {"configured": opnsense_mod.configured(), "last_error": opnsense.last_error, "last_ok": opnsense.last_ok}


@api.get("/omada/devices", dependencies=[Depends(require_operator)])
async def omada_devices(scope: Scope = Depends(get_scope)):
    """Équipements gérés par le contrôleur, pour le formulaire des moniteurs ; device_id : sa fiche dans l'inventaire."""
    if not scope.all:
        raise HTTPException(403, "Réservé aux comptes qui voient tout le réseau")
    try:
        rows = await omada_mod.equipment()
    except omada_mod.OmadaError as e:
        raise HTTPException(400, f"API Omada : {e}")
    ids = await _ids_by_mac()
    return [{**r, "device_id": ids.get(omada_mod.norm_mac(r["mac"]))} for r in rows]


@api.get("/opnsense/targets", dependencies=[Depends(require_operator)])
async def opnsense_targets(scope: Scope = Depends(get_scope)):
    """Ce que l'on peut surveiller sur le pare-feu, pour le formulaire des moniteurs."""
    if not scope.all:
        raise HTTPException(403, "Réservé aux comptes qui voient tout le réseau")
    try:
        return await opnsense_mod.targets()
    except opnsense_mod.OPNsenseError as e:
        raise HTTPException(400, f"API OPNsense : {e}")


@api.post("/settings/mqtt/test", dependencies=[Depends(require_admin)])
async def mqtt_test(values: dict):
    """Connexion d'essai avec la configuration saisie (même non enregistrée)."""
    try:
        return await mqtt.test(_clean_settings(values))
    except Exception as e:
        raise HTTPException(400, f"Connexion MQTT impossible : {e}")


@api.get("/settings/mqtt/status", dependencies=[Depends(require_admin)])
async def mqtt_status():
    return mqtt.status()


@api.get("/settings/influx/status", dependencies=[Depends(require_admin)])
async def influx_status():
    return influx.status()


# =========================================================================
# Groupes de machines
# =========================================================================
class GroupIn(BaseModel):
    name: str = Field(min_length=1, max_length=60)
    color: str | None = None
    description: str | None = Field(None, max_length=500)
    device_ids: list[int] = []

    @field_validator("name")
    @classmethod
    def _name(cls, v):
        v = v.strip()
        if not v:
            raise ValueError("Le nom du groupe est obligatoire")
        return v

    @field_validator("color")
    @classmethod
    def _color(cls, v):
        if v and not COLOR_RE.match(v):
            raise ValueError("Couleur attendue au format #rrggbb")
        return v or None


async def _group_full(gid: int) -> dict | None:
    g = await db.one("SELECT * FROM machine_groups WHERE id=?", (gid,))
    if g:
        g["device_ids"] = [r["device_id"] for r in await db.all(
            "SELECT device_id FROM machine_group_members WHERE group_id=?", (gid,))]
        g["user_ids"] = [r["user_id"] for r in await db.all(
            "SELECT user_id FROM user_machine_groups WHERE group_id=?", (gid,))]
    return g


@_atomic
async def _save_group_members(gid: int, device_ids: list[int]):
    valid = {r["id"] for r in await db.all("SELECT id FROM devices")}
    await db.run("DELETE FROM machine_group_members WHERE group_id=?", (gid,))
    for did in set(device_ids) & valid:
        await db.run("INSERT INTO machine_group_members(group_id, device_id) VALUES(?, ?)", (gid, did))


async def _groups_changed():
    access.invalidate()
    await hub.publish("groups_reload", {})


@api.get("/groups")
async def groups(user=Depends(require_user), scope: Scope = Depends(get_scope)):
    w, p = _where(scope, "id", scope.groups)
    rows = await db.all(f"SELECT id FROM machine_groups WHERE {w} ORDER BY name COLLATE NOCASE", p)
    out = [await _group_full(r["id"]) for r in rows]
    if user["role"] != "admin":
        for g in out:
            g.pop("user_ids", None)
    return out


@api.post("/groups", dependencies=[Depends(require_admin)])
async def create_group(body: GroupIn):
    if await db.one("SELECT id FROM machine_groups WHERE name=?", (body.name,)):
        raise HTTPException(400, "Un groupe porte déjà ce nom")
    gid = await db.insert("machine_groups", {"name": body.name, "color": body.color,
                                             "description": body.description, "created_at": time.time()})
    await _save_group_members(gid, body.device_ids)
    await _groups_changed()
    return await _group_full(gid)


@api.put("/groups/{gid}", dependencies=[Depends(require_admin)])
async def update_group(gid: int, body: GroupIn):
    if not await db.one("SELECT id FROM machine_groups WHERE id=?", (gid,)):
        raise HTTPException(404, "Groupe introuvable")
    if await db.one("SELECT id FROM machine_groups WHERE name=? AND id<>?", (body.name, gid)):
        raise HTTPException(400, "Un groupe porte déjà ce nom")
    await db.update("machine_groups", gid, {"name": body.name, "color": body.color, "description": body.description})
    await _save_group_members(gid, body.device_ids)
    await _groups_changed()
    return await _group_full(gid)


@api.delete("/groups/{gid}", dependencies=[Depends(require_admin)])
async def delete_group(gid: int):
    await db.run("DELETE FROM machine_groups WHERE id=?", (gid,))
    await _groups_changed()
    return {"ok": True}


@api.post("/groups/{gid}/wake", dependencies=[Depends(require_operator)])
async def wake_group(gid: int, user=Depends(require_user), scope: Scope = Depends(get_scope)):
    g = await db.one("SELECT name FROM machine_groups WHERE id=?", (gid,))
    if not g or not scope.group(gid):
        raise HTTPException(404, "Groupe introuvable")
    devs = await db.all("SELECT d.id, d.mac FROM devices d JOIN machine_group_members m ON m.device_id = d.id "
                        "WHERE m.group_id=? AND d.is_self=0 AND d.online=0", (gid,))
    for d in devs:
        await _wake(d["mac"], f"groupe {g['name']} ({user['username']})")
    return {"sent": len(devs)}


# =========================================================================
# Utilisateurs (administrateurs uniquement)
# =========================================================================
class UserIn(BaseModel):
    username: str | None = Field(None, min_length=1, max_length=64)
    password: str | None = Field(None, max_length=256)
    role: str = "viewer"
    all_devices: bool = True
    group_ids: list[int] = []

    @field_validator("role")
    @classmethod
    def _role(cls, v):
        if v not in ROLES:
            raise ValueError("Rôle inconnu")
        return v

    @field_validator("username")
    @classmethod
    def _username(cls, v):
        return v.strip() if v else v

    @field_validator("password")
    @classmethod
    def _pw(cls, v):
        if v and len(v) < 8:
            raise ValueError("Le mot de passe doit faire au moins 8 caractères")
        return v or None


async def _user_full(uid: int) -> dict | None:
    u = await db.one("SELECT id, username, role, all_devices, created_at, totp_enabled FROM users WHERE id=?", (uid,))
    if u:
        u["group_ids"] = [r["group_id"] for r in await db.all(
            "SELECT group_id FROM user_machine_groups WHERE user_id=?", (uid,))]
        s = await db.one("SELECT COUNT(*) AS n FROM sessions WHERE user_id=? AND expires > ?", (uid, time.time()))
        u["sessions"] = s["n"]
    return u


@_atomic
async def _save_user_groups(uid: int, body: UserIn):
    valid = {r["id"] for r in await db.all("SELECT id FROM machine_groups")}
    await db.run("DELETE FROM user_machine_groups WHERE user_id=?", (uid,))
    for gid in set(body.group_ids) & valid:
        await db.run("INSERT INTO user_machine_groups(user_id, group_id) VALUES(?, ?)", (uid, gid))


async def _close_without_mfa():
    """Temps réel coupé tout de suite pour les comptes sans MFA dont le rôle l'impose désormais (l'API, elle,
    les limite déjà à la configuration de la MFA : voir user_from_token)."""
    for u in await db.all("SELECT id, role FROM users WHERE totp_enabled=0"):
        if mfa_required_for(u["role"]):
            await hub.drop_user(u["id"])


async def _last_admin(uid: int) -> bool:
    """Vrai si ce compte est le seul administrateur (à appeler dans la transaction qui le modifie)."""
    return bool(await db.one("SELECT 1 FROM users WHERE id=? AND role='admin' AND NOT EXISTS "
                             "(SELECT 1 FROM users WHERE role='admin' AND id<>?)", (uid, uid)))


@api.get("/users", dependencies=[Depends(require_admin)])
async def users():
    rows = await db.all("SELECT id FROM users ORDER BY username COLLATE NOCASE")
    return [await _user_full(r["id"]) for r in rows]


@api.post("/users", dependencies=[Depends(require_admin)])
async def create_user(body: UserIn, request: Request):
    if not body.username or not body.password:
        raise HTTPException(400, "Identifiant et mot de passe obligatoires")
    if await db.one("SELECT id FROM users WHERE username=?", (body.username,)):
        raise HTTPException(400, "Cet identifiant existe déjà")
    uid = await db.insert("users", {
        "username": body.username, "pw_hash": await hash_password(body.password), "role": body.role,
        "all_devices": int(body.all_devices or body.role == "admin"), "created_at": time.time()})
    await _save_user_groups(uid, body)
    access.invalidate()
    audit.info("Utilisateur « %s » créé (rôle %s) par « %s »", body.username, body.role, getattr(request.state, "username", "?"))
    return await _user_full(uid)


@api.put("/users/{uid}")
async def update_user(uid: int, body: UserIn, request: Request, me=Depends(require_admin)):
    if not await db.one("SELECT id FROM users WHERE id=?", (uid,)):
        raise HTTPException(404, "Utilisateur introuvable")
    data = {"role": body.role, "all_devices": int(body.all_devices or body.role == "admin")}
    if body.username and body.username != (await db.one("SELECT username FROM users WHERE id=?", (uid,)))["username"]:
        if await db.one("SELECT id FROM users WHERE username=? AND id<>?", (body.username, uid)):
            raise HTTPException(400, "Cet identifiant existe déjà")
        data["username"] = body.username
    if body.password:
        data["pw_hash"] = await hash_password(body.password)
    async with db.transaction():
        # vérifié et écrit d'un bloc : deux administrateurs qui se rétrogradent en même temps n'en laissent pas zéro
        if body.role != "admin" and await _last_admin(uid):
            raise HTTPException(400, "Impossible de retirer le rôle du dernier administrateur")
        await db.update("users", uid, data)
        await _save_user_groups(uid, body)
    if body.password:
        # mot de passe changé : les sessions ouvertes sont fermées (sauf celle qui sert à changer le sien)
        mine = request.cookies.get(COOKIE) if uid == me["id"] else None
        await db.run("DELETE FROM sessions WHERE user_id=? AND token IS NOT ?", (uid, token_hash(mine) if mine else None))
        await hub.drop_user(uid, keep_token=mine)
    hub.set_role(uid, body.role)
    access.invalidate()
    await hub.publish("auth_changed", {}, user_id=uid)
    await _close_without_mfa()
    audit.info("Utilisateur %s modifié (rôle %s%s) par « %s »", uid, body.role, ", mot de passe réinitialisé" if body.password else "", me["username"])
    return await _user_full(uid)


@api.delete("/users/{uid}")
async def delete_user(uid: int, me=Depends(require_admin)):
    if uid == me["id"]:
        raise HTTPException(400, "Vous ne pouvez pas supprimer votre propre compte")
    if not await db.one("SELECT 1 FROM users WHERE id=?", (uid,)):
        raise HTTPException(404, "Utilisateur introuvable")
    async with db.transaction():
        if await _last_admin(uid):
            raise HTTPException(400, "Impossible de supprimer le dernier administrateur")
        await db.run("DELETE FROM users WHERE id=?", (uid,))
    access.invalidate()
    await hub.drop_user(uid)
    audit.warning("Utilisateur %s supprimé par « %s »", uid, me["username"])
    return {"ok": True}


# =========================================================================
# Canaux de notification (ntfy, Pushover, Gotify, Telegram, Discord, WhatsApp, Signal, webhook)
# =========================================================================
class NotifierIn(BaseModel):
    name: str = Field(min_length=1, max_length=100)
    type: str
    config: dict = Field(default_factory=dict)
    enabled: bool = True
    all_monitors: bool = True
    on_monitor: bool = True
    on_wol: bool = True
    on_new_device: bool = False
    schedule: dict | None = None             # plages horaires d'envoi (None = 24 h/24, 7 j/7)


def _notifier_public(n: dict) -> dict:
    n = dict(n)
    n["config"] = notify.public_config(n["type"], json.loads(n["config"] or "{}"))
    n["schedule"] = json.loads(n["schedule"]) if n.get("schedule") else None
    n["monitors"] = n.get("monitors", [])
    return n


async def _notifier_body(body: NotifierIn, nid: int | None = None) -> dict:
    prev = None
    if nid is not None:
        row = await db.one("SELECT type, config FROM notifiers WHERE id=?", (nid,))
        if not row:
            raise HTTPException(404, "Canal de notification introuvable")
        if row["type"] == body.type:
            prev = json.loads(row["config"] or "{}")
    try:
        cfg = notify.clean_config(body.type, body.config, prev)
        schedule = notify.clean_schedule(body.schedule)
    except ValueError as e:
        raise HTTPException(400, str(e))
    data = body.model_dump()
    data["config"] = json.dumps(cfg)
    data["schedule"] = schedule
    for k in ("enabled", "all_monitors", "on_monitor", "on_wol", "on_new_device"):
        data[k] = int(data[k])
    return data


@api.get("/notifiers/types", dependencies=[Depends(require_operator)])
async def notifier_types():
    return {"categories": notify.CATEGORIES,
            "types": {k: {"label": v["label"], "category": v["category"], "defaults": v["defaults"]}
                      for k, v in notify.TYPES.items()}}


@api.get("/notifiers")
async def notifiers(user=Depends(require_operator)):
    if user["role"] != "admin":
        # un opérateur choisit seulement les canaux de ses moniteurs : ni configuration (sujet ntfy,
        # numéro, adresse de webhook…) ni liste des moniteurs reliés
        return await db.all("SELECT id, name, type, enabled, all_monitors, on_monitor FROM notifiers "
                            "ORDER BY name COLLATE NOCASE")
    rows = await db.all("SELECT * FROM notifiers ORDER BY name COLLATE NOCASE")
    links = await db.all("SELECT notifier_id, monitor_id FROM monitor_notifiers")
    for r in rows:
        r["monitors"] = [l["monitor_id"] for l in links if l["notifier_id"] == r["id"]]
    return [_notifier_public(r) for r in rows]


@api.post("/notifiers", dependencies=[Depends(require_admin)])
async def create_notifier(body: NotifierIn):
    data = await _notifier_body(body)
    data["created_at"] = time.time()
    nid = await db.insert("notifiers", data)
    return _notifier_public(await db.one("SELECT * FROM notifiers WHERE id=?", (nid,)))


@api.put("/notifiers/{nid}", dependencies=[Depends(require_admin)])
async def update_notifier(nid: int, body: NotifierIn):
    data = await _notifier_body(body, nid)
    await db.update("notifiers", nid, data)
    return _notifier_public(await db.one("SELECT * FROM notifiers WHERE id=?", (nid,)))


@api.delete("/notifiers/{nid}", dependencies=[Depends(require_admin)])
async def delete_notifier(nid: int):
    await db.run("DELETE FROM notifiers WHERE id=?", (nid,))
    return {"ok": True}


class NotifierTest(NotifierIn):
    id: int | None = None


@api.post("/notifiers/test", dependencies=[Depends(require_admin)])
async def test_notifier(body: NotifierTest):
    """Envoie un message de test avec la configuration du formulaire (enregistrée ou non)."""
    data = await _notifier_body(body, body.id)
    try:
        lang = db.setting("notify_lang") or "fr"
        await notify.send(body.type, json.loads(data["config"]), i18n.tx("✅ Test WakeMyLAN", lang),
                          i18n.tx(f"Le canal « {body.name} » fonctionne.", lang), "normal", "test", notify.link_for("/"))
    except Exception as e:
        raise HTTPException(502, f"Échec de l'envoi : {e or e.__class__.__name__}")
    if body.id:
        await db.run("UPDATE notifiers SET last_sent=?, last_error=NULL WHERE id=?", (time.time(), body.id))
    return {"ok": True}


# =========================================================================
# Maintenances planifiées
# =========================================================================
class MaintenanceIn(BaseModel):
    title: str = Field(min_length=1, max_length=100)
    description: str | None = Field(None, max_length=1000)
    active: bool = True
    kind: str = "once"
    start_ts: float | None = Field(None, ge=0, le=4102444800, allow_inf_nan=False)
    end_ts: float | None = Field(None, ge=0, le=4102444800, allow_inf_nan=False)
    weekdays: list[int] = Field(default_factory=list)
    start_time: str | None = None
    end_time: str | None = None
    all_monitors: bool = False
    monitors: list[int] = Field(default_factory=list)

    @model_validator(mode="after")
    def _check(self):
        if self.kind not in maintenance.KINDS:
            raise ValueError("Type de maintenance inconnu")
        if self.kind == "once":
            if not self.start_ts or not self.end_ts or self.end_ts <= self.start_ts:
                raise ValueError("Indiquez un début et une fin (la fin après le début)")
            self.start_time = self.end_time = None
            self.weekdays = []
        else:
            for t in (self.start_time, self.end_time):
                if not t or not TIME_RE.match(t):
                    raise ValueError("Heures de début et de fin attendues au format HH:MM")
            self.start_ts = self.end_ts = None
            if self.kind == "weekly":
                self.weekdays = sorted({d for d in self.weekdays if 0 <= d <= 6})
                if not self.weekdays:
                    raise ValueError("Choisissez au moins un jour de la semaine")
            else:
                self.weekdays = []
        if not self.all_monitors and not self.monitors:
            raise ValueError("Choisissez au moins un moniteur (ou « tous les moniteurs »)")
        return self


async def _maintenance_full(row: dict) -> dict:
    row = dict(row)
    row["monitors"] = [r["monitor_id"] for r in await db.all(
        "SELECT monitor_id FROM maintenance_monitors WHERE maintenance_id=?", (row["id"],))]
    row["weekdays"] = sorted(maintenance.parse_days(row["weekdays"]))
    mt = {**row, "days": set(row["weekdays"])}
    row["summary"] = maintenance.describe(row)
    row["active_now"] = bool(row["active"]) and maintenance.is_active(mt, datetime.now())
    try:
        nxt = maintenance.next_window(mt) if row["active"] else None
    except (ValueError, TypeError):                  # plage illisible : affichée, mais sans prochaine fenêtre
        nxt = None
    row["next_start"], row["next_end"] = nxt if nxt else (None, None)
    row["over"] = maintenance.is_over(row)
    return row


def _check_maintenance_scope(body: MaintenanceIn, scope: Scope):
    if scope.all:
        return
    if body.all_monitors:
        raise HTTPException(403, "Seul un compte sans restriction peut viser tous les moniteurs")
    if not set(body.monitors) <= scope.monitors:
        raise HTTPException(403, "Vous ne pouvez planifier que des maintenances sur vos moniteurs")


@_atomic
async def _save_maintenance(body: MaintenanceIn, mid: int | None) -> int:
    data = body.model_dump(exclude={"monitors"})
    data["weekdays"] = ",".join(str(d) for d in body.weekdays) or None
    data["active"], data["all_monitors"] = int(body.active), int(body.all_monitors)
    if mid is None:
        data["created_at"] = time.time()
        mid = await db.insert("maintenances", data)
    else:
        await db.update("maintenances", mid, data)
    await db.run("DELETE FROM maintenance_monitors WHERE maintenance_id=?", (mid,))
    valid = {r["id"] for r in await db.all("SELECT id FROM monitors")}
    for mon in set(body.monitors) & valid:
        await db.run("INSERT INTO maintenance_monitors(maintenance_id, monitor_id) VALUES(?, ?)", (mid, mon))
    maintenance.invalidate()
    return mid


async def _scoped_maintenance(mid: int, scope: Scope) -> dict:
    row = await db.one("SELECT * FROM maintenances WHERE id=?", (mid,))
    if not row:
        raise HTTPException(404, "Maintenance introuvable")
    if not scope.all:
        mons = {r["monitor_id"] for r in await db.all(
            "SELECT monitor_id FROM maintenance_monitors WHERE maintenance_id=?", (mid,))}
        if row["all_monitors"] or not mons or not mons <= scope.monitors:
            raise HTTPException(404, "Maintenance introuvable")
    return row


@api.get("/maintenances")
async def maintenances(scope: Scope = Depends(get_scope)):
    out = []
    for row in await db.all("SELECT * FROM maintenances ORDER BY active DESC, COALESCE(start_ts, 0) DESC, title"):
        full = await _maintenance_full(row)
        if scope.all or full["all_monitors"] or set(full["monitors"]) & scope.monitors:
            if not scope.all:                        # compte limité : ses moniteurs seulement, pas les autres
                full["monitors"] = [i for i in full["monitors"] if i in scope.monitors]
            out.append(full)
    return out


@api.post("/maintenances", dependencies=[Depends(require_operator)])
async def create_maintenance(body: MaintenanceIn, scope: Scope = Depends(get_scope)):
    _check_maintenance_scope(body, scope)
    mid = await _save_maintenance(body, None)
    return await _maintenance_full(await db.one("SELECT * FROM maintenances WHERE id=?", (mid,)))


@api.put("/maintenances/{mid}", dependencies=[Depends(require_operator)])
async def update_maintenance(mid: int, body: MaintenanceIn, scope: Scope = Depends(get_scope)):
    await _scoped_maintenance(mid, scope)
    _check_maintenance_scope(body, scope)
    await _save_maintenance(body, mid)
    return await _maintenance_full(await db.one("SELECT * FROM maintenances WHERE id=?", (mid,)))


@api.delete("/maintenances/{mid}", dependencies=[Depends(require_operator)])
async def delete_maintenance(mid: int, scope: Scope = Depends(get_scope)):
    await _scoped_maintenance(mid, scope)
    await db.run("DELETE FROM maintenances WHERE id=?", (mid,))
    maintenance.invalidate()
    return {"ok": True}


# =========================================================================
# Pages de statut (lien secret, sans connexion)
# =========================================================================
STATUS_PERIODS = (1, 7, 30, 90)              # jours d'observation proposés
PAGE_WIDTHS = ("normal", "wide", "full")
GRID_COLS, MAX_ROWS = 12, 8


class StatusPageMonitor(BaseModel):
    id: int
    label: str | None = Field(None, max_length=100)
    w: int = Field(GRID_COLS, ge=3, le=GRID_COLS)          # largeur en colonnes (grille de 12)
    h: int = Field(1, ge=1, le=MAX_ROWS)                    # hauteur en rangées
    show_chart: bool = False


class StatusPageIn(BaseModel):
    title: str = Field(min_length=1, max_length=100)
    description: str | None = Field(None, max_length=1000)
    show_latency: bool = True
    enabled: bool = True
    period_days: int = 90
    page_width: str = "normal"
    monitors: list[StatusPageMonitor] = Field(default_factory=list)

    @field_validator("period_days")
    @classmethod
    def _period(cls, v):
        if v not in STATUS_PERIODS:
            raise ValueError("Période d'observation attendue : 1, 7, 30 ou 90 jours")
        return v

    @field_validator("page_width")
    @classmethod
    def _width(cls, v):
        if v not in PAGE_WIDTHS:
            raise ValueError("Largeur de page inconnue")
        return v


async def _status_page_full(row: dict) -> dict:
    row = dict(row)
    row["monitors"] = [{**r, "show_chart": bool(r["show_chart"])} for r in await db.all(
        "SELECT monitor_id AS id, label, w, h, show_chart FROM status_page_monitors WHERE page_id=? ORDER BY position",
        (row["id"],))]
    row["path"] = f"/status/{row['token']}"
    return row


@_atomic
async def _save_status_page(body: StatusPageIn, pid: int | None) -> int:
    data = {"title": body.title, "description": body.description, "show_latency": int(body.show_latency),
            "enabled": int(body.enabled), "period_days": body.period_days, "page_width": body.page_width}
    if pid is None:
        data.update(token=secrets.token_urlsafe(18), created_at=time.time())
        pid = await db.insert("status_pages", data)
    else:
        await db.update("status_pages", pid, data)
    await db.run("DELETE FROM status_page_monitors WHERE page_id=?", (pid,))
    valid = {r["id"] for r in await db.all("SELECT id FROM monitors")}
    seen = set()
    for pos, m in enumerate(body.monitors):
        if m.id in valid and m.id not in seen:
            seen.add(m.id)
            await db.run("INSERT INTO status_page_monitors(page_id, monitor_id, label, position, w, h, show_chart) "
                         "VALUES(?,?,?,?,?,?,?)",
                         (pid, m.id, (m.label or "").strip() or None, pos, m.w, m.h, int(m.show_chart)))
    return pid


def _buckets(period: int, now: float) -> tuple[int, list[float]]:
    """Découpage de la période : 48 × 30 min (24 h), 56 × 3 h (7 j), puis un bloc par jour."""
    if period == 1:
        size, n = 1800, 48
    elif period == 7:
        size, n = 10800, 56
    else:
        return 86400, []                     # par jour : calculé depuis monitor_daily
    end = (int(now) // size + 1) * size      # dernier bloc = bloc en cours
    return size, [end - (n - i) * size for i in range(n)]


async def _status_block(mid: int, period: int, now: float) -> dict:
    """Historique d'un moniteur sur la période : blocs (disponibilité, maintenance, latence moyenne),
    disponibilité globale et disponibilité 24 h."""
    size, starts = _buckets(period, now)
    blocks, up_total, checks_total = [], 0, 0
    if starts:
        rows = {r["b"]: r for r in await db.all(
            "SELECT CAST((ts - ?) / ? AS INTEGER) AS b, SUM(status IN (1,2,4)) AS up, SUM(status = 0) AS down, "
            "SUM(status = 3) AS maint, AVG(latency) AS lat FROM heartbeats "
            "WHERE monitor_id=? AND ts >= ? GROUP BY b", (starts[0], size, mid, starts[0]))}
        for i, start in enumerate(starts):
            r = rows.get(i)
            checks = (r["up"] + r["down"]) if r else 0
            blocks.append({"t": start, "uptime": (r["up"] / checks) if checks else None,
                           "maint": bool(r and r["maint"]), "lat": round(r["lat"], 2) if r and r["lat"] is not None else None})
            if r:
                up_total, checks_total = up_total + r["up"], checks_total + checks
    else:
        days = _last_days(period, now)
        daily = {d["day"]: d for d in await db.all(
            "SELECT day, up, down, maint, lat_sum, lat_n FROM monitor_daily WHERE monitor_id=? AND day >= ?",
            (mid, days[0]))}
        for day in days:
            d = daily.get(day)
            checks = (d["up"] + d["down"]) if d else 0
            blocks.append({"day": day, "uptime": (d["up"] / checks) if checks else None, "maint": bool(d and d["maint"]),
                           "lat": round(d["lat_sum"] / d["lat_n"], 2) if d and d["lat_n"] else None})
            if d:
                up_total, checks_total = up_total + d["up"], checks_total + checks
    total = (up_total / checks_total) if checks_total else None
    m = await db.one("SELECT type, interval FROM monitors WHERE id=?", (mid,))
    if m and m["type"] == "push":
        u24 = await _push_uptime(mid, now - 86400, m["interval"])
        total = await _push_uptime(mid, starts[0], m["interval"]) if starts else total
    else:
        u24 = (await db.one("SELECT AVG(CASE WHEN status IN (1,2,4) THEN 1.0 WHEN status=0 THEN 0.0 END) AS u "
                            "FROM heartbeats WHERE monitor_id=? AND ts > ?", (mid, now - 86400)))["u"]
    return {"bucket": size, "blocks": blocks, "uptime": total, "uptime_24h": u24, "has_latency": any(b["lat"] is not None for b in blocks)}


@api.get("/status-pages/preview", dependencies=[Depends(require_admin)])
async def status_page_preview(period: int = 90, ids: str = ""):
    """Données d'aperçu pour l'éditeur (mêmes calculs que la page publique, avant enregistrement)."""
    if period not in STATUS_PERIODS:
        raise HTTPException(400, "Période inconnue")
    try:
        wanted = [int(x) for x in ids.split(",") if x.strip()][:200]
    except ValueError:
        raise HTTPException(400, "Liste de moniteurs invalide")
    now = time.time()
    return {str(mid): await _status_block(mid, period, now) for mid in wanted}


@api.get("/status-pages", dependencies=[Depends(require_admin)])
async def status_pages():
    return [await _status_page_full(r) for r in await db.all("SELECT * FROM status_pages ORDER BY title")]


def _status_changed():
    """À appeler APRÈS l'écriture : une visite pendant celle-ci remettrait l'ancienne page en cache, et un calcul
    commencé avant ne doit pas y ranger son résultat (génération)."""
    global _status_generation
    _status_generation += 1
    _status_cache.clear()


@api.post("/status-pages", dependencies=[Depends(require_admin)])
async def create_status_page(body: StatusPageIn):
    pid = await _save_status_page(body, None)
    _status_changed()
    return await _status_page_full(await db.one("SELECT * FROM status_pages WHERE id=?", (pid,)))


@api.put("/status-pages/{pid}", dependencies=[Depends(require_admin)])
async def update_status_page(pid: int, body: StatusPageIn):
    if not await db.one("SELECT id FROM status_pages WHERE id=?", (pid,)):
        raise HTTPException(404, "Page de statut introuvable")
    await _save_status_page(body, pid)
    _status_changed()
    return await _status_page_full(await db.one("SELECT * FROM status_pages WHERE id=?", (pid,)))


@api.post("/status-pages/{pid}/regenerate", dependencies=[Depends(require_admin)])
async def regenerate_status_page(pid: int):
    """Nouveau lien secret : l'ancien cesse immédiatement de fonctionner."""
    await db.run("UPDATE status_pages SET token=? WHERE id=?", (secrets.token_urlsafe(18), pid))
    _status_changed()
    row = await db.one("SELECT * FROM status_pages WHERE id=?", (pid,))
    if not row:
        raise HTTPException(404, "Page de statut introuvable")
    return await _status_page_full(row)


@api.delete("/status-pages/{pid}", dependencies=[Depends(require_admin)])
async def delete_status_page(pid: int):
    await db.run("DELETE FROM status_pages WHERE id=?", (pid,))
    _status_changed()
    return {"ok": True}


@public.get("/public/status/{token}")
async def public_status(token: str):
    """Page publique (sans compte) : réponse gardée 30 s, pour qu'un rafraîchissement en boucle
    ne puisse pas surcharger le Pi."""
    if len(token) > 64:
        raise HTTPException(404, "Page de statut introuvable")
    hit = _status_cache.get(token)
    if hit and time.time() - hit[0] < 30:
        return Response(hit[1], media_type="application/json")     # déjà encodé : rien à recalculer
    # lien inconnu : refusé avant de lui réserver un verrou (sinon la mémoire grossirait à chaque essai)
    if not await db.one("SELECT 1 FROM status_pages WHERE token=? AND enabled=1", (token,)):
        raise HTTPException(404, "Page de statut introuvable")
    lock = _status_locks.setdefault(token, asyncio.Lock())
    async with lock:                                # visites simultanées : un seul calcul
        hit = _status_cache.get(token)
        if hit and time.time() - hit[0] < 30:
            return Response(hit[1], media_type="application/json")
        gen = _status_generation
        data = await _public_status(token)          # lien inconnu : 404, jamais mis en cache
        body = json.dumps(data, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode()
        if len(_status_cache) > 100:
            _status_cache.clear()
            _status_locks.clear()
        if gen == _status_generation:
            _status_cache[token] = (time.time(), body)
    return Response(body, media_type="application/json")


async def _public_status(token: str):
    """Données de la page de statut publique. Ne divulgue ni IP, ni URL, ni message technique."""
    page = await db.one("SELECT * FROM status_pages WHERE token=? AND enabled=1", (token,))
    if not page:
        raise HTTPException(404, "Page de statut introuvable")
    now = time.time()
    period = page["period_days"] if page["period_days"] in STATUS_PERIODS else 90
    rows = await db.all(
        "SELECT p.monitor_id, p.label, p.w, p.h, p.show_chart, m.name, m.type, m.target, m.status, m.enabled, m.last_latency "
        "FROM status_page_monitors p JOIN monitors m ON m.id = p.monitor_id WHERE p.page_id=? ORDER BY p.position",
        (page["id"],))
    monitors = []
    for r in rows:
        block = await _status_block(r["monitor_id"], period, now)
        chart = bool(r["show_chart"]) and block["has_latency"]
        if not chart:                                  # latences détaillées seulement si le graphique est affiché
            for b in block["blocks"]:
                b.pop("lat", None)
        status = r["status"] if r["enabled"] else -1
        if is_updates(r) and status in (0, 4):       # pare-feu pas à jour : cela ne regarde pas les visiteurs
            status = 1 if status == 4 else -1
        monitors.append({
            "name": r["label"] or r["name"], "status": status,
            "latency": r["last_latency"] if page["show_latency"] and status == 1 else None,
            "w": r["w"], "h": r["h"], "chart": chart,
            "uptime": block["uptime"], "uptime_24h": block["uptime_24h"], "bucket": block["bucket"],
            "blocks": block["blocks"],
        })
    sts = [m["status"] for m in monitors if m["status"] != -1]
    overall = ("unknown" if not sts else "down" if all(s == 0 for s in sts) else
               "partial" if 0 in sts or 4 in sts else "maintenance" if 3 in sts else "pending" if 2 in sts else "up")
    ids = await maintenance.with_groups([r["monitor_id"] for r in rows])     # une maintenance sur un groupe les couvre
    maints = []
    for mt in await db.all("SELECT * FROM maintenances WHERE active=1"):
        full = await _maintenance_full(mt)
        if not (full["all_monitors"] or set(full["monitors"]) & ids):
            continue
        if full["next_start"] and full["next_start"] < now + 7 * 86400:
            maints.append({"title": full["title"], "description": full["description"], "summary": full["summary"],
                           "start": full["next_start"], "end": full["next_end"], "active": full["active_now"]})
    maints.sort(key=lambda x: x["start"])
    return {"title": page["title"], "description": page["description"], "show_latency": bool(page["show_latency"]),
            "period_days": period, "page_width": page["page_width"] or "normal",
            "updated": now, "overall": overall, "monitors": monitors, "maintenances": maints}


# =========================================================================
# Sauvegarde / export
# =========================================================================
@api.get("/backup/export", dependencies=[Depends(require_admin)])
async def backup_export(request: Request, with_secrets: bool = False):
    data = await backup.export_config(include_secrets=with_secrets)
    name = f"wakemylan-config-{time.strftime('%Y-%m-%d')}.json"
    audit.info("Configuration exportée%s par « %s »", " (avec secrets)" if with_secrets else "", getattr(request.state, "username", "?"))
    return Response(json.dumps(data, ensure_ascii=False, indent=2), media_type="application/json",
                    headers={"Content-Disposition": f'attachment; filename="{name}"'})


@api.post("/backup/import", dependencies=[Depends(require_admin)])
async def backup_import(data: dict, request: Request):
    try:
        stats = await backup.import_config(data)
    except backup.ImportError_ as e:
        raise HTTPException(400, str(e))
    maintenance.invalidate()
    access.invalidate()
    influx.reconfigured()
    mqtt.reconfigured()
    for m in await db.all("SELECT id, enabled FROM monitors"):
        runner.reload(m["id"]) if m["enabled"] else runner.remove(m["id"])
    await hub.publish("devices_reload", {})
    audit.warning("Configuration importée par « %s »", getattr(request.state, "username", "?"))
    return {"ok": True, "stats": stats}


@api.get("/backup/list", dependencies=[Depends(require_admin)])
async def backup_list():
    return {"backups": backup.list_backups(), "keep": db.setting("backup_keep")}


@api.get("/backup/copy", dependencies=[Depends(require_admin)])
async def backup_copy_status():
    """État de la copie hors de la carte SD, et clés USB détectées."""
    return {**offsite.status(), "volumes": await asyncio.to_thread(usb_volumes)}


@api.post("/backup/copy/test", dependencies=[Depends(require_admin)])
async def backup_copy_test(values: dict):
    """Essai d'écriture avec la configuration saisie (même non enregistrée)."""
    try:
        return await offsite.test(_clean_settings(values))
    except CopyError as e:
        raise HTTPException(400, str(e))


@api.post("/backup/copy/run", dependencies=[Depends(require_admin)])
async def backup_copy_run():
    if not db.setting("backup_copy_mode"):
        raise HTTPException(400, "Choisissez un emplacement : partage réseau ou clé USB")
    offsite.kick(force=True)
    return {"ok": True}


@api.get("/backup/database", dependencies=[Depends(require_admin)])
async def backup_database(request: Request):
    """Copie instantanée complète de la base (comptes compris)."""
    # nom unique (téléchargements simultanés possibles), fichier supprimé une fois envoyé : une copie
    # complète avec les secrets ne doit pas rester sur la carte SD
    dest = backup.BACKUP_DIR / f"download-{secrets.token_hex(8)}.db"
    try:
        await backup.snapshot_to(dest)
    except OSError as e:
        raise HTTPException(507, str(e))
    name = f"wakemylan-{time.strftime('%Y-%m-%d-%H%M')}.db"
    audit.warning("Base de données complète téléchargée par « %s »", getattr(request.state, "username", "?"))
    return FileResponse(dest, media_type="application/x-sqlite3", filename=name,
                        background=BackgroundTask(dest.unlink, missing_ok=True))


# =========================================================================
# Authentification à deux facteurs (TOTP)
# =========================================================================
class MfaCode(BaseModel):
    code: str = Field(min_length=1, max_length=20)


class MfaDisable(MfaCode):
    password: str = Field(min_length=1, max_length=256)


@api.get("/auth/mfa")
async def mfa_status(user=Depends(require_user)):
    u = await db.one("SELECT totp_enabled, recovery_codes FROM users WHERE id=?", (user["id"],))
    return {"enabled": bool(u["totp_enabled"]), "recovery_remaining": mfa.remaining_recovery(u["recovery_codes"]),
            "required": mfa_required_for(user["role"]), "setup_session": bool(user["mfa_setup"])}


@api.post("/auth/mfa/setup")
async def mfa_setup(user=Depends(require_user)):
    """Nouveau secret en attente de confirmation. MFA déjà active : il faut d'abord la désactiver
    (mot de passe + code), sinon une session volée suffirait à remplacer le téléphone de la victime."""
    if (await db.one("SELECT totp_enabled FROM users WHERE id=?", (user["id"],)))["totp_enabled"]:
        raise HTTPException(400, "La MFA est déjà active : désactivez-la d'abord pour changer de téléphone")
    secret = mfa.new_secret()
    await db.run("UPDATE users SET totp_pending=? WHERE id=?", (secret, user["id"]))
    uri = mfa.provisioning_uri(secret, user["username"])
    return {"secret": secret, "uri": uri, "qr_svg": mfa.qr_svg(uri)}


@api.post("/auth/mfa/enable")
async def mfa_enable(body: MfaCode, request: Request, response: Response, user=Depends(require_user)):
    u = await db.one("SELECT totp_pending, totp_enabled FROM users WHERE id=?", (user["id"],))
    if u["totp_enabled"]:
        raise HTTPException(400, "La MFA est déjà active")
    if not u["totp_pending"]:
        raise HTTPException(400, "Recommencez la configuration (aucun secret en attente)")
    step = mfa.verify_totp(u["totp_pending"], body.code)
    if step is None:
        raise HTTPException(400, "Code incorrect : vérifiez l'heure du téléphone et réessayez")
    codes, stored = mfa.new_recovery_codes()
    await db.run("UPDATE users SET totp_secret=totp_pending, totp_pending=NULL, totp_enabled=1, totp_last_step=?, "
                 "recovery_codes=? WHERE id=?", (step, stored, user["id"]))
    # les autres sessions de ce compte sont fermées ; la session courante devient complète
    token = request.cookies.get(COOKIE)
    await db.run("DELETE FROM sessions WHERE user_id=? AND token != ?", (user["id"], token_hash(token)))
    age = int(db.setting("session_days")) * 86400
    await db.run("UPDATE sessions SET mfa_setup=0, expires=? WHERE token=?", (time.time() + age, token_hash(token)))
    _set_cookie(response, request, token, age)       # celui de la configuration forcée ne durait que 30 minutes
    await hub.drop_user(user["id"], keep_token=token)
    audit.info("MFA activée par « %s »", user["username"])
    return {"ok": True, "recovery_codes": codes}


@api.post("/auth/mfa/recovery")
async def mfa_new_recovery(body: MfaCode, user=Depends(require_user)):
    u = await db.one("SELECT totp_enabled, totp_secret, totp_last_step FROM users WHERE id=?", (user["id"],))
    if not u["totp_enabled"]:
        raise HTTPException(400, "La MFA n'est pas activée")
    login_guard.attempt_account("session", user["id"])
    step = mfa.verify_totp(u["totp_secret"], body.code, u["totp_last_step"])
    if step is None:
        raise HTTPException(400, "Code incorrect")
    login_guard.clear_account("session", user["id"])
    codes, stored = mfa.new_recovery_codes()
    await db.run("UPDATE users SET recovery_codes=?, totp_last_step=? WHERE id=?", (stored, step, user["id"]))
    return {"ok": True, "recovery_codes": codes}


@api.post("/auth/mfa/disable")
async def mfa_disable(body: MfaDisable, user=Depends(require_user)):
    if mfa_required_for(user["role"]):
        raise HTTPException(403, "La MFA est obligatoire pour votre rôle : un administrateur peut la réinitialiser")
    u = await db.one("SELECT pw_hash, totp_secret, totp_last_step, recovery_codes FROM users WHERE id=?", (user["id"],))
    login_guard.attempt_account("session", user["id"])
    if not await check_password(body.password, u["pw_hash"]):
        raise HTTPException(400, "Mot de passe incorrect")
    if mfa.verify_totp(u["totp_secret"], body.code, u["totp_last_step"]) is None and \
            mfa.use_recovery_code(u["recovery_codes"], body.code) is None:
        raise HTTPException(400, "Code incorrect")
    login_guard.clear_account("session", user["id"])
    await db.run("UPDATE users SET totp_enabled=0, totp_secret=NULL, totp_pending=NULL, recovery_codes=NULL, "
                 "totp_last_step=0 WHERE id=?", (user["id"],))
    audit.warning("MFA désactivée par « %s »", user["username"])
    return {"ok": True}


@api.post("/users/{uid}/mfa/reset", dependencies=[Depends(require_admin)])
async def mfa_reset(uid: int, request: Request):
    """Téléphone perdu : désactive la MFA du compte et ferme ses sessions."""
    if not await db.one("SELECT id FROM users WHERE id=?", (uid,)):
        raise HTTPException(404, "Utilisateur introuvable")
    await db.run("UPDATE users SET totp_enabled=0, totp_secret=NULL, totp_pending=NULL, recovery_codes=NULL, "
                 "totp_last_step=0 WHERE id=?", (uid,))
    await db.run("DELETE FROM sessions WHERE user_id=?", (uid,))
    await hub.drop_user(uid)
    audit.warning("MFA de l'utilisateur %s réinitialisée par « %s »", uid, getattr(request.state, "username", "?"))
    return {"ok": True}


# =========================================================================
# Journal (temps réel) et Syslog
# =========================================================================
@api.get("/logs", dependencies=[Depends(require_admin)])
async def logs_list(after: int = 0, limit: int = 1000):
    """Dernières lignes du journal (les suivantes arrivent par le flux temps réel)."""
    return {"entries": log_center.since(after, min(max(limit, 1), log_center.MAX)), "max": log_center.MAX}


@api.post("/settings/syslog/test", dependencies=[Depends(require_admin)])
async def syslog_test(values: dict):
    try:
        return await log_center.syslog.test(_clean_settings(values))
    except Exception as e:
        raise HTTPException(400, f"Envoi Syslog impossible : {e or type(e).__name__}")


@api.get("/settings/syslog/status", dependencies=[Depends(require_admin)])
async def syslog_status():
    return log_center.syslog.status()


# =========================================================================
# Moniteur Push HTTP : battements envoyés par la machine surveillée
# =========================================================================
@api.post("/monitors/{mid}/push-token", dependencies=[Depends(require_operator)])
async def regenerate_push_token(mid: int, scope: Scope = Depends(get_scope), user=Depends(require_user)):
    """Nouveau lien : l'ancien cesse immédiatement de fonctionner."""
    await _scoped_monitor(mid, scope)
    await db.run("UPDATE monitors SET push_token=? WHERE id=? AND type='push'", (secrets.token_urlsafe(24), mid))
    audit.info("Lien Push HTTP du moniteur %s régénéré par « %s »", mid, user["username"])
    m = await _monitor_full(mid)
    await hub.publish("monitor", m)                   # les autres pages ouvertes n'affichent plus l'ancien lien
    return m


_last_push_call: dict[int, tuple[float, bool, float]] = {}     # moniteur -> (heure, résultat, heure du précédent)


@public.api_route("/push/{token}", methods=["GET", "POST"])
async def push(token: str, status: str = "up", msg: str | None = None, ping: float | None = None):
    """Battement de cœur : ?status=up|down, ?msg=texte, ?ping=millisecondes (tous facultatifs)."""
    if len(token) > 64:
        raise HTTPException(404, "Lien inconnu")
    m = await db.one("SELECT * FROM monitors WHERE push_token=? AND type='push'", (token,))
    if not m:
        raise HTTPException(404, "Lien inconnu")
    if not m["enabled"]:
        return {"ok": False, "detail": "Moniteur en pause"}
    now = time.time()
    ok = status.lower() not in ("down", "0", "false", "ko", "error")
    # au plus un battement toutes les 2 s, plus un de résultat différent : une tâche qui signale son départ puis
    # échoue aussitôt ne doit pas perdre son échec
    last, last_ok, before = _last_push_call.get(m["id"], (0, ok, 0))
    if now - last < 2 and (ok == last_ok or now - before < 2):
        raise HTTPException(429, "Trop de battements : un toutes les 2 secondes au maximum")
    _last_push_call[m["id"]] = (now, ok, last)
    text = (msg or "").strip()[:200] or ("Battement reçu" if ok else "Problème signalé par la machine")
    latency = round(ping, 2) if ping is not None and 0 <= ping < 3_600_000 else None
    await db.run("UPDATE monitors SET last_push=? WHERE id=?", (now, m["id"]))
    await runner.push_received(m, ok, latency, text)
    return {"ok": True}


class TopologyIn(BaseModel):
    ids: list[int] = Field(min_length=1, max_length=2000)
    parent_id: int | None = None             # vide : appareils détachés (non placés)


@api.post("/devices/topology", dependencies=[Depends(require_operator)])
async def set_topology(body: TopologyIn, scope: Scope = Depends(get_scope)):
    """Branche plusieurs appareils sur le même parent, en une fois : tout ou rien."""
    ids = list(dict.fromkeys(body.ids))
    for did in ids:
        await _scoped_device(did, scope)
    if body.parent_id is not None and body.parent_id in ids:
        raise HTTPException(400, "Un appareil ne peut pas être branché sur lui-même")
    async with db.transaction():
        for did in ids:
            # contrôle de boucle sur l'état en cours : un appareil sélectionné ne peut pas devenir
            # l'ancêtre de son propre parent (cas d'un switch et de ses appareils sélectionnés ensemble)
            parent = await _check_parent(did, body.parent_id, scope)
            await db.run("UPDATE devices SET parent_id=? WHERE id=?", (parent, did))
    rows = []
    for did in ids:
        row = await _with_groups(await device_row(did))
        await hub.publish("device", row)
        rows.append(row)
    return rows


class SwapIn(BaseModel):
    a: int
    b: int


@api.post("/devices/swap", dependencies=[Depends(require_operator)])
async def swap_devices(body: SwapIn, scope: Scope = Depends(get_scope)):
    """Permute deux appareils dans la topologie (remplacement d'une box, d'un switch…) : chacun prend
    le point de branchement, le port, la position sur le schéma et les appareils branchés de l'autre.
    C'est un simple échange d'étiquettes : il ne peut pas créer de boucle, même si l'un est branché
    derrière l'autre. Tout ou rien."""
    a, b = body.a, body.b
    if a == b:
        raise HTTPException(400, "Choisissez un autre appareil pour la permutation")
    for did in (a, b):
        await _scoped_device(did, scope)
    swap = {a: b, b: a}
    async with db.transaction():
        rows = {r["id"]: r for r in await db.all(
            "SELECT id, parent_id, port, map_x, map_y FROM devices WHERE id IN (?, ?)", (a, b))}
        kids = await db.all("SELECT id, parent_id FROM devices WHERE parent_id IN (?, ?) AND id NOT IN (?, ?)",
                            (a, b, a, b))
        # appareils rebranchés hors du périmètre d'un opérateur : refusé (il ne les voit pas)
        hidden = [k["id"] for k in kids if not scope.device(k["id"])]
        if hidden:
            raise HTTPException(403, "Des appareils branchés sur l'un des deux sont hors de votre périmètre")
        for me, other in ((a, b), (b, a)):
            o = rows[other]
            await db.run("UPDATE devices SET parent_id=?, port=?, map_x=?, map_y=? WHERE id=?",
                         (swap.get(o["parent_id"], o["parent_id"]), o["port"], o["map_x"], o["map_y"], me))
        for k in kids:
            await db.run("UPDATE devices SET parent_id=? WHERE id=?", (swap[k["parent_id"]], k["id"]))
    out = []
    for did in (a, b, *(k["id"] for k in kids)):
        row = await _with_groups(await device_row(did))
        await hub.publish("device", row)
        out.append(row)
    label = lambda r: r.get("name") or r.get("hostname") or r.get("ip") or r.get("mac")   # noqa: E731
    audit.info("Topologie : « %s » et « %s » permutés", label(out[0]), label(out[1]))
    return out


class PositionsIn(BaseModel):
    class Item(BaseModel):
        id: int
        x: float = Field(ge=-100000, le=100000)
        y: float = Field(ge=-100000, le=100000)
    items: list[Item] = Field(min_length=1, max_length=2000)
    layer: Literal["map", "live"] = "map"       # schéma ou vue vivante


# colonnes de position de chaque vue de la carte (noms fixes : jamais tirés de la requête)
POSITION_COLS = {"map": ("map_x", "map_y"), "live": ("live_x", "live_y")}


@api.post("/devices/positions", dependencies=[Depends(require_operator)])
async def set_positions(body: PositionsIn, scope: Scope = Depends(get_scope)):
    """Carte du réseau : positions de plusieurs appareils déplacés ensemble."""
    for it in body.items:
        await _scoped_device(it.id, scope)
    cx, cy = POSITION_COLS[body.layer]
    async with db.transaction():
        for it in body.items:
            await db.run(f"UPDATE devices SET {cx}=?, {cy}=? WHERE id=?", (it.x, it.y, it.id))
    for it in body.items:
        await hub.publish("device", await _with_groups(await device_row(it.id)))
    return {"ok": True}


@api.post("/devices/layout/reset", dependencies=[Depends(require_operator)])
async def reset_layout(scope: Scope = Depends(get_scope), layer: Literal["map", "live"] = "map"):
    """Carte du réseau : retour à la disposition automatique (schéma ou vue vivante)."""
    w, p = _where(scope, "id", scope.devices)
    cx, cy = POSITION_COLS[layer]
    await db.run(f"UPDATE devices SET {cx}=NULL, {cy}=NULL WHERE {w}", p)
    await hub.publish("devices_reload", {})
    return {"ok": True}
