"""Présence des appareils lue sur un contrôleur TP-Link Omada (Open API), sans envoyer aucun paquet à
l'appareil : utile pour les caméras et objets connectés qu'un ping ou une requête ARP réveillent
(et vident leur batterie).

Le contrôleur est réglé une fois dans les paramètres (application Open API en mode « Client » :
identifiant et secret). Tous les moniteurs « Présence Wi-Fi (Omada) » partagent la même lecture de la
liste des clients, gardée quelques secondes : un seul appel au contrôleur par cycle, quel que soit le
nombre de moniteurs.

Déroulé : /api/info (identifiant du contrôleur) -> jeton client_credentials -> site -> liste des
clients (v2 en POST sur les contrôleurs 6.x, v1 en GET sur les 5.x ; la version qui répond est retenue).
"""
import asyncio
import logging
import math
import re
import time

import httpx

from .db import db

log = logging.getLogger(__name__)

KEYS = ("omada_url", "omada_client_id", "omada_client_secret", "omada_site", "omada_verify_tls")
REQUEST_TIMEOUT = 15                # délai d’une requête au contrôleur (secondes)
CACHE_SECONDS = 15                  # liste des clients partagée par tous les moniteurs Omada
PAGE_SIZE = 1000
MAX_PAGES = 20
EMPTY_GRACE = 300                   # secondes pendant lesquelles une liste soudain vide n'est pas crue
WEAK_RSSI = -75                     # dBm : en dessous, « signal faible » dans le message


class OmadaError(Exception):
    pass


def norm_mac(mac) -> str:
    return re.sub(r"[^0-9a-f]", "", str(mac or "").lower())


def config(overrides: dict | None = None) -> dict:
    cfg = {k: db.setting(k) for k in KEYS}
    if overrides:
        cfg.update({k: v for k, v in overrides.items() if k in KEYS and v is not None})
    cfg["omada_url"] = str(cfg["omada_url"] or "").strip().rstrip("/")
    return cfg


def _describe(r: httpx.Response, data) -> str:
    if isinstance(data, dict) and "errorCode" in data:
        return f"code {data.get('errorCode')} {data.get('msg') or ''}".strip()
    return f"HTTP {r.status_code}"


class OmadaClient:
    def __init__(self):
        self._lock = asyncio.Lock()
        self._key = None                 # configuration à laquelle correspond le cache
        self._omadac_id = None
        self._token = None               # (valeur, expiration)
        self._site_id = None
        self._api = None                 # "v2" | "v1"
        self._clients: dict[str, dict] | None = None
        self._clients_at = 0.0
        self._failed_at = 0.0           # dernière erreur : partagée par tous les moniteurs pendant CACHE_SECONDS
        self.last_error: str | None = None

    def reset(self):
        """Réglages modifiés : tout est redemandé à la prochaine lecture (une lecture en cours, elle, se
        termine avec son jeton)."""
        self._key, self.last_error = None, None

    def _clear(self):
        self._online, self._empty_since = 0, None
        self._key = self._omadac_id = self._token = self._site_id = self._api = None
        self._clients, self._clients_at, self.last_error, self._failed_at = None, 0.0, None, 0.0

    async def clients(self, max_age: float = 0) -> dict[str, dict]:
        """Clients connus du contrôleur, par adresse MAC (12 chiffres hexadécimaux, en minuscules). max_age : âge
        accepté d'une lecture déjà faite (au moins CACHE_SECONDS)."""
        cfg = config()
        key = tuple(cfg[k] for k in KEYS)
        async with self._lock:
            if key != self._key:
                self._clear()
                self._key = key
            if self._clients is not None and time.monotonic() - self._clients_at < max(CACHE_SECONDS, max_age):
                return self._clients
            # contrôleur en panne : une seule tentative par période, pas une par moniteur (chacune pouvant
            # attendre le délai réseau complet)
            if self.last_error and time.monotonic() - self._failed_at < CACHE_SECONDS:
                raise OmadaError(self.last_error)
            try:
                clients = await self._fetch(cfg)
                self._check_empty(clients)
                self._clients = clients
            except OmadaError as e:
                self.last_error, self._failed_at = str(e), time.monotonic()
                self._token = self._site_id = self._clients = None      # tout est redemandé au prochain cycle
                raise
            except httpx.HTTPError as e:
                self.last_error, self._failed_at = f"contrôleur injoignable ({e.__class__.__name__})", time.monotonic()
                self._clients = None
                raise OmadaError(self.last_error) from None
            except Exception as e:              # adresse mal écrite, réponse imprévue : état inconnu, pas une panne
                self.last_error, self._failed_at = f"lecture impossible ({e.__class__.__name__})", time.monotonic()
                self._token = self._site_id = self._clients = None
                raise OmadaError(self.last_error) from e
            self._clients_at, self.last_error = time.monotonic(), None
            return self._clients

    def _check_empty(self, clients: dict[str, dict]):
        """Plus aucun client connecté alors qu'il y en avait plusieurs à la lecture précédente : le contrôleur
        ou les bornes redémarrent. Pas cru avant EMPTY_GRACE secondes (sinon tout le monde serait absent)."""
        online = sum(1 for c in clients.values() if c["_online"])
        if online:
            self._online, self._empty_since = online, None
        elif self._online >= 3:
            self._empty_since = self._empty_since or time.monotonic()
            if time.monotonic() - self._empty_since < EMPTY_GRACE:
                raise OmadaError("plus aucun client connecté, contrôleur ou bornes en cours de redémarrage ?")

    async def _fetch(self, cfg: dict) -> dict[str, dict]:
        if not cfg["omada_url"] or not cfg["omada_client_id"] or not cfg["omada_client_secret"]:
            raise OmadaError("contrôleur Omada non configuré (Paramètres)")
        async with httpx.AsyncClient(base_url=cfg["omada_url"], verify=bool(cfg["omada_verify_tls"]),
                                     timeout=REQUEST_TIMEOUT, follow_redirects=False) as http:
            self._http = http
            try:
                return await self._fetch_with(cfg)
            finally:
                self._http = None

    async def _call(self, method: str, path: str, body=None, auth=True) -> dict:
        headers = {"Content-Type": "application/json"}
        if auth:
            headers["Authorization"] = "AccessToken=" + self._token[0]
        r = await self._http.request(method, path, json=body, headers=headers)
        try:
            data = r.json()
        except ValueError:
            data = None
        if not isinstance(data, dict) or data.get("errorCode") != 0:
            err = OmadaError(_describe(r, data))
            err.code = data.get("errorCode") if isinstance(data, dict) else None
            raise err
        return data.get("result") or {}

    async def _fetch_with(self, cfg: dict) -> dict[str, dict]:
        if not self._omadac_id:
            try:
                res = await self._call("GET", "/api/info", auth=False)
            except OmadaError as e:
                raise OmadaError(f"identifiant du contrôleur introuvable ({e})") from None
            if not res.get("omadacId"):
                raise OmadaError("identifiant du contrôleur introuvable")
            self._omadac_id = res["omadacId"]
        for attempt in (1, 2):
            await self._ensure_token(cfg)
            try:
                if not self._site_id:
                    self._site_id = await self._find_site(cfg["omada_site"])
                return await self._list_clients()
            except OmadaError as e:
                # jeton refusé ou expiré côté contrôleur (codes -44100 à -44199) : un nouveau, une fois
                if attempt == 1 and -44199 <= (getattr(e, "code", 0) or 0) <= -44100:
                    self._token = None
                    continue
                raise
        raise OmadaError("jeton refusé")

    async def _ensure_token(self, cfg: dict):
        if self._token and self._token[1] > time.time():
            return
        try:
            res = await self._call("POST", "/openapi/authorize/token?grant_type=client_credentials",
                                   {"omadacId": self._omadac_id, "client_id": cfg["omada_client_id"],
                                    "client_secret": cfg["omada_client_secret"]}, auth=False)
        except OmadaError as e:
            raise OmadaError(f"jeton refusé, vérifiez l'identifiant et le secret ({e})") from None
        if not res.get("accessToken"):
            raise OmadaError("jeton refusé")
        self._token = (res["accessToken"], time.time() + max(60, int(res.get("expiresIn") or 7200) - 120))

    async def _find_site(self, name: str) -> str:
        try:
            res = await self._call("GET", f"/openapi/v1/{self._omadac_id}/sites?page=1&pageSize=100")
        except OmadaError as e:
            raise OmadaError(f"liste des sites illisible ({e})") from None
        sites = res.get("data") or []
        site = next((s for s in sites if s.get("name") == name), None) if name else (sites[0] if sites else None)
        if not site or not site.get("siteId"):
            raise OmadaError(f"site « {name or '(premier)'} » introuvable")
        return site["siteId"]

    async def _list_clients(self) -> dict[str, dict]:
        last = None
        for version in ([self._api] if self._api else ["v2", "v1"]):
            try:
                rows = await self._pages(version)
            except OmadaError as e:
                if -44199 <= (getattr(e, "code", 0) or 0) <= -44100:
                    raise                               # jeton : traité par l'appelant
                last = e
                continue
            self._api = version
            out = {}
            for c in rows:
                mac = norm_mac(c.get("mac")) if isinstance(c, dict) else None
                if mac:
                    # la v1 ne liste que les clients connectés ; la v2 liste aussi les absents (active: false)
                    c["_online"] = c.get("active") is True if version == "v2" else c.get("active") is not False
                    out[mac] = c
            return out
        self._api = None
        raise OmadaError(f"liste des clients illisible ({last})")

    async def _pages(self, version: str) -> list[dict]:
        rows: list[dict] = []
        base = f"/openapi/{version}/{self._omadac_id}/sites/{self._site_id}/clients"
        for page in range(1, MAX_PAGES + 1):
            if version == "v2":
                res = await self._call("POST", base, {"page": page, "pageSize": PAGE_SIZE})
            else:
                res = await self._call("GET", f"{base}?page={page}&pageSize={PAGE_SIZE}")
            batch = res.get("data") or []
            rows += batch
            try:
                total = int(res.get("totalRows"))
            except (TypeError, ValueError):             # total absent ou illisible : tant que les pages sont pleines
                total = len(rows) + (len(batch) >= PAGE_SIZE)
            if not batch or len(rows) >= total:
                break
        return rows


omada = OmadaClient()


def describe(c: dict | None) -> tuple[bool, str]:
    """(présent, message) pour un client de la liste (None : MAC inconnue du contrôleur)."""
    if not c:
        # la plupart des contrôleurs ne listent que les clients connectés : absent de la liste = déconnecté
        return False, "Non connecté au contrôleur Omada"
    if not c["_online"]:
        return False, "Absent du Wi-Fi" if c.get("wireless", True) else "Déconnecté"
    rssi = c.get("rssi") if isinstance(c.get("rssi"), (int, float)) and math.isfinite(c["rssi"]) else None
    if not c.get("wireless", True):
        where = c.get("switchName") or c.get("gatewayName")
        return True, "Connecté en filaire" + (f" à {where}" if where else "")
    # morceaux séparés par « · » : traduits un par un dans l'interface
    parts = [f"Associé à {c['apName']}" if c.get("apName") else "Associé"]
    if c.get("ssid"):
        parts.append(f"SSID {c['ssid']}")
    if rssi is not None:
        parts.append(f"{int(rssi)} dBm")
        if rssi < WEAK_RSSI:
            parts.append("signal faible")
    return True, " · ".join(parts)


async def check(mac: str, max_age: float = 0) -> tuple[bool | None, float | None, str]:
    """(True | False | None, latence, message) ; None = contrôleur indisponible : on ne sait rien de
    l'appareil, ce n'est pas une panne (sinon chaque redémarrage du contrôleur déclenche des alertes et du WoL)."""
    try:
        clients = await omada.clients(max_age)
    except OmadaError as e:
        return None, None, f"API Omada indisponible : {e}"
    ok, msg = describe(clients.get(norm_mac(mac)))
    return ok, None, msg


async def test(values: dict) -> dict:
    """Essai avec la configuration saisie (même non enregistrée), sans toucher au cache partagé."""
    probe = OmadaClient()
    t0 = time.monotonic()
    try:
        clients = await probe._fetch(config(values))
    except httpx.HTTPError as e:
        raise OmadaError(f"contrôleur injoignable ({e.__class__.__name__})") from None
    except OmadaError:
        raise
    except Exception as e:
        raise OmadaError(f"lecture impossible ({e.__class__.__name__})") from e
    return {"ok": True, "clients": len(clients), "online": sum(1 for c in clients.values() if c["_online"]),
            "api": probe._api, "ms": round((time.monotonic() - t0) * 1000)}
