"""Services et passerelles d'un pare-feu OPNsense, lus par son API (lecture seule).

Le pare-feu est réglé une fois dans les paramètres : adresse, clé et secret d'API (System → Access →
Users → API keys). Tous les moniteurs « OPNsense » partagent la même lecture, gardée quelques secondes :
un seul appel au pare-feu par cycle, quel que soit le nombre de moniteurs.

Cible d'un moniteur :
- « unbound », « kea-dhcp4 »… : identifiant d'un service (liste de Status → Services, /api/core/service/search) ;
- « gw:WAN_DHCP » : passerelle (System → Gateways, /api/routes/gateway/status), avec latence et pertes.

Pare-feu injoignable : état inconnu, pas une panne (comme Omada), pour qu'un redémarrage du pare-feu
ne déclenche ni alertes ni réveils.
"""
import asyncio
import re
import time

import httpx

from .db import db

KEYS = ("opnsense_url", "opnsense_key", "opnsense_secret", "opnsense_verify_tls")
REQUEST_TIMEOUT = 15
CACHE_SECONDS = 15
GW_PREFIX = "gw:"
# états des passerelles (dpinger) : « none » = en ligne ; pertes ou latence élevées : en ligne mais signalé
GW_DOWN = ("down", "force_down")


class OPNsenseError(Exception):
    status = None                # code HTTP renvoyé par le pare-feu, s'il y en a un


def config(overrides: dict | None = None) -> dict:
    cfg = {k: db.setting(k) for k in KEYS}
    if overrides:
        cfg.update({k: v for k, v in overrides.items() if k in KEYS and v is not None})
    cfg["opnsense_url"] = str(cfg["opnsense_url"] or "").strip().rstrip("/")
    return cfg


def configured() -> bool:
    cfg = config()
    return bool(cfg["opnsense_url"] and cfg["opnsense_key"] and cfg["opnsense_secret"])


def _ms(value) -> float | None:
    """« 5.2 ms » -> 5.2"""
    m = re.search(r"[\d.]+", str(value or ""))
    try:
        return round(float(m.group()), 2) if m else None
    except ValueError:
        return None


def _running(row: dict) -> bool:
    v = row.get("running")
    return v is True or v == 1 or (isinstance(v, str) and v.strip().lower() in ("1", "true"))


class OPNsenseClient:
    def __init__(self):
        self._lock = asyncio.Lock()
        self._key = None
        self._data: dict | None = None
        self._at = 0.0
        self._failed_at = 0.0
        self.last_error: str | None = None
        self.last_ok: float | None = None

    def reset(self):
        self._key, self._data, self._at, self._failed_at, self.last_error = None, None, 0.0, 0.0, None

    async def state(self) -> dict:
        """{"services": {id: ligne}, "gateways": {nom: ligne}}, partagé pendant CACHE_SECONDS."""
        cfg = config()
        key = tuple(cfg[k] for k in KEYS)
        async with self._lock:
            if key != self._key:
                self.reset()
                self._key = key
            now = time.monotonic()
            if self._data is not None and now - self._at < CACHE_SECONDS:
                return self._data
            if self.last_error and now - self._failed_at < CACHE_SECONDS:
                raise OPNsenseError(self.last_error)
            try:
                self._data = await fetch(cfg)
            except OPNsenseError as e:
                self.last_error, self._failed_at, self._data = str(e), time.monotonic(), None
                raise
            self._at, self.last_error, self.last_ok = time.monotonic(), None, time.time()
            return self._data


async def _get(http: httpx.AsyncClient, path: str) -> dict:
    try:
        r = await http.get(path)
    except httpx.HTTPError as e:
        raise OPNsenseError(f"pare-feu injoignable ({e.__class__.__name__})") from None
    if r.status_code in (401, 403):
        err = OPNsenseError(f"accès refusé (HTTP {r.status_code}) : vérifiez la clé, le secret et les droits de l'utilisateur")
        err.status = r.status_code
        raise err
    if r.status_code != 200:
        raise OPNsenseError(f"HTTP {r.status_code} sur {path}")
    try:
        data = r.json()
    except ValueError:
        raise OPNsenseError(f"réponse illisible sur {path}") from None
    if not isinstance(data, dict):
        raise OPNsenseError(f"réponse inattendue sur {path}")
    return data


async def fetch(cfg: dict) -> dict:
    """Une réponse imprévue (adresse mal écrite, contenu d'un autre type…) ne dit rien des services : toute
    erreur devient une OPNsenseError, donc un état inconnu et non une panne."""
    try:
        return await _fetch(cfg)
    except OPNsenseError:
        raise
    except Exception as e:
        raise OPNsenseError(f"lecture impossible ({e.__class__.__name__})") from e


async def _fetch(cfg: dict) -> dict:
    if not cfg["opnsense_url"] or not cfg["opnsense_key"] or not cfg["opnsense_secret"]:
        raise OPNsenseError("pare-feu OPNsense non configuré (Paramètres → Intégrations)")
    async with httpx.AsyncClient(base_url=cfg["opnsense_url"], verify=bool(cfg["opnsense_verify_tls"]),
                                 auth=(cfg["opnsense_key"], cfg["opnsense_secret"]),
                                 timeout=REQUEST_TIMEOUT, follow_redirects=False) as http:
        svc = await _get(http, "/api/core/service/search?rowCount=-1")
        services = {}
        rows = svc.get("rows")
        for row in rows if isinstance(rows, list) else []:
            if isinstance(row, dict) and row.get("id"):
                services[str(row["id"])] = row
        # un pare-feu en marche a toujours des services : liste vide = service interne en cours de
        # redémarrage (mise à jour…), et non tous les services arrêtés
        if not services:
            raise OPNsenseError("liste des services vide")
        # passerelles illisibles (droit manquant, erreur) : les services, eux, restent surveillés
        gateways, denied, error = {}, False, None
        try:
            items = (await _get(http, "/api/routes/gateway/status")).get("items")
            for row in items if isinstance(items, list) else []:
                if isinstance(row, dict) and row.get("name"):
                    gateways[str(row["name"])] = row
            if not gateways:
                error = "liste des passerelles vide"
        except OPNsenseError as e:
            denied, error = e.status == 403, str(e)
    return {"services": services, "gateways": gateways, "gateways_denied": denied, "gateways_error": error}


opnsense = OPNsenseClient()


def describe(target: str, data: dict) -> tuple[bool | None, float | None, str]:
    if target.startswith(GW_PREFIX):
        name = target[len(GW_PREFIX):]
        g = data["gateways"].get(name)
        if not g and data.get("gateways_denied"):
            return False, None, "Passerelles illisibles : droit « System: Gateways » manquant pour la clé d'API"
        if not g and data.get("gateways_error"):
            return None, None, f"API OPNsense indisponible : {data['gateways_error']}"
        if not g:
            return False, None, f"Passerelle {name} introuvable sur le pare-feu"
        status = str(g.get("status") or "").lower()
        delay, loss = _ms(g.get("delay")), g.get("loss")
        parts = [str(g.get("status_translated") or status or "?")]
        if delay is not None:
            parts.append(f"{delay} ms")
        if loss not in (None, "", "~"):
            parts.append(f"pertes {loss}")
        return status not in GW_DOWN, delay, " · ".join(parts)
    s = data["services"].get(target) or next(
        (r for r in data["services"].values() if r.get("name") == target), None)
    if not s:
        return False, None, f"Service {target} introuvable sur le pare-feu"
    label = s.get("description") or s.get("name") or target
    running = _running(s)
    return running, None, f"{label} : " + ("en cours d'exécution" if running else "arrêté")


async def check(target: str) -> tuple[bool | None, float | None, str]:
    """(True | False | None, latence, message) ; None = pare-feu indisponible (état inconnu)."""
    if not target:
        return False, None, "Aucun service choisi"
    try:
        data = await opnsense.state()
    except OPNsenseError as e:
        return None, None, f"API OPNsense indisponible : {e}"
    return describe(target, data)


async def targets() -> dict:
    """Services et passerelles proposés dans le formulaire des moniteurs."""
    data = await opnsense.state()
    services = sorted(({"id": k, "label": r.get("description") or r.get("name") or k,
                        "running": _running(r)}
                       for k, r in data["services"].items()), key=lambda x: x["label"].lower())
    gateways = sorted(({"id": GW_PREFIX + k, "label": r.get("descr") or k, "name": k,
                        "up": str(r.get("status") or "").lower() not in GW_DOWN}
                       for k, r in data["gateways"].items()), key=lambda x: x["name"].lower())
    return {"services": services, "gateways": gateways}


async def test(values: dict) -> dict:
    """Essai avec la configuration saisie (même non enregistrée), sans toucher au cache partagé."""
    t0 = time.monotonic()
    data = await fetch(config(values))
    s = data["services"].values()
    return {"ok": True, "services": len(s), "running": sum(1 for r in s if _running(r)),
            "gateways": len(data["gateways"]), "ms": round((time.monotonic() - t0) * 1000)}
