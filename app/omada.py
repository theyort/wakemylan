"""État des appareils lu sur un contrôleur TP-Link Omada (Open API), sans rien leur envoyer :

- « clients » : appareils connectés au réseau. Utile pour les caméras et objets connectés qu'un ping ou une
  requête ARP réveillent (et vident leur batterie) ;
- « devices » : équipements TP-Link gérés par le contrôleur (bornes, switchs, routeurs), avec l'état qu'il leur donne.

Le contrôleur est réglé une fois dans les paramètres (application Open API en mode « Client » :
identifiant et secret). Tous les moniteurs partagent la même lecture de chaque liste, gardée quelques
secondes : un seul appel au contrôleur par cycle, quel que soit le nombre de moniteurs. Les équipements ne
sont lus que si un moniteur en a besoin : une application sans ce droit reste valable pour les clients.

Déroulé : /api/info (identifiant du contrôleur) -> jeton client_credentials -> site -> liste. Clients : v2 en
POST sur les contrôleurs 6.x, v1 en GET sur les 5.x ; la version qui répond est retenue.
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
CACHE_SECONDS = 15                  # lecture partagée par tous les moniteurs Omada
PAGE_SIZE = 1000
MAX_PAGES = 20
EMPTY_GRACE = 300                   # secondes pendant lesquelles une liste soudain vide n'est pas crue
WEAK_RSSI = -75                     # dBm : en dessous, « signal faible » dans le message
EMPTY_FROM = {"clients": 3, "devices": 2}      # nombre de connectés à partir duquel une liste soudain vide est suspecte
KINDS = ("gateway", "switch", "ap")
# état d'un équipement (status) ; précision (detailStatus) : ses dizaines donnent le même état
DISCONNECTED, CONNECTED, PENDING, MISSED, ISOLATED = range(5)
BUSY = {10: "configuration en cours", 11: "configuration en cours", 12: "mise à jour du micrologiciel en cours",
        13: "redémarrage en cours"}
MESH = (15, 17)                     # borne reliée par Wi-Fi à une autre borne


class OmadaError(Exception):
    code: int | None = None         # errorCode du contrôleur, s'il y en a un


def norm_mac(mac) -> str:
    return re.sub(r"[^0-9a-f]", "", str(mac or "").lower())


def config(overrides: dict | None = None) -> dict:
    cfg = {k: db.setting(k) for k in KEYS}
    if overrides:
        cfg.update({k: v for k, v in overrides.items() if k in KEYS and v is not None})
    cfg["omada_url"] = str(cfg["omada_url"] or "").strip().rstrip("/")
    return cfg


def _token_error(e: Exception) -> bool:
    """Jeton refusé ou expiré côté contrôleur (codes -44100 à -44199)."""
    return -44199 <= (getattr(e, "code", None) or 0) <= -44100


def _describe(r: httpx.Response, data) -> str:
    if isinstance(data, dict) and "errorCode" in data:
        return f"code {data.get('errorCode')} {data.get('msg') or ''}".strip()
    return f"HTTP {r.status_code}"


class OmadaClient:
    def __init__(self):
        self._lock = asyncio.Lock()
        self._clear()

    def reset(self):
        """Réglages modifiés : tout est redemandé à la prochaine lecture (une lecture en cours, elle, se
        termine avec son jeton)."""
        self._key, self._errors = None, {}

    def _clear(self):
        self._key = None                 # configuration à laquelle correspond le cache
        self._omadac_id = self._site_id = None
        self._token = None               # (valeur, expiration)
        self._api = None                 # version de la liste des clients : "v2" | "v1"
        self._data: dict[str, tuple[float, dict]] = {}      # liste -> (heure, lecture)
        self._errors: dict[str, tuple[float, str]] = {}     # liste -> (heure, message) : partagée CACHE_SECONDS
        self._online: dict[str, int] = {}                   # liste -> connectés à la dernière lecture non vide
        self._empty_since: dict[str, float | None] = {}
        self._ok_at = 0.0

    @property
    def last_error(self) -> str | None:
        """Erreur de l'intégration entière. Équipements illisibles alors que le contrôleur a répondu depuis à une
        autre lecture (droit manquant…) : signalé sur les moniteurs concernés seulement."""
        if "clients" in self._errors:
            return self._errors["clients"][1]
        at, error = self._errors.get("devices", (0.0, None))
        return error if at > self._ok_at else None

    async def clients(self, max_age: float = 0) -> dict[str, dict]:
        """Clients connus du contrôleur, par adresse MAC (12 chiffres hexadécimaux, en minuscules). max_age : âge
        accepté d'une lecture déjà faite (au moins CACHE_SECONDS)."""
        return await self._read("clients", max_age)

    async def devices(self, max_age: float = 0) -> dict[str, dict]:
        """Équipements gérés par le contrôleur (bornes, switchs, routeurs), par adresse MAC, connectés ou non."""
        return await self._read("devices", max_age)

    async def _read(self, part: str, max_age: float) -> dict[str, dict]:
        async with self._lock:
            cfg = config()                      # après l'attente : les réglages ont pu changer entre-temps
            key = tuple(cfg[k] for k in KEYS)
            if key != self._key:
                self._clear()
                self._key = key
            at, data = self._data.get(part, (0.0, None))
            if data is not None and time.monotonic() - at < max(CACHE_SECONDS, max_age):
                return data
            # contrôleur en panne : une seule tentative par période, pas une par moniteur (chacune pouvant
            # attendre le délai réseau complet)
            at, error = self._errors.get(part, (0.0, None))
            if error and time.monotonic() - at < CACHE_SECONDS:
                raise OmadaError(error)
            try:
                data = await self._fetch(cfg, part)
                self._check_empty(part, data)
            except OmadaError as e:
                self._failed(part, str(e))
                # tout est redemandé au prochain cycle ; équipements refusés (droit manquant) : jeton gardé, il sert
                # encore aux clients
                self._site_id = None
                if part == "clients" or _token_error(e):
                    self._token = None
                raise
            except httpx.HTTPError as e:
                error = f"contrôleur injoignable ({e.__class__.__name__})"
                for p in {part, *self._data, *self._errors}:       # l'autre liste ne serait pas plus lisible : pas de second délai
                    self._failed(p, error)
                raise OmadaError(error) from None
            except Exception as e:              # adresse mal écrite, réponse imprévue : état inconnu, pas une panne
                error = f"lecture impossible ({e.__class__.__name__})"
                self._failed(part, error)
                self._token = self._site_id = None
                raise OmadaError(error) from e
            self._ok_at = time.monotonic()
            self._data[part] = (self._ok_at, data)
            self._errors.pop(part, None)
            return data

    def _failed(self, part: str, error: str):
        self._data.pop(part, None)
        self._errors[part] = (time.monotonic(), error)

    def _check_empty(self, part: str, rows: dict[str, dict]):
        """Plus rien de connecté alors qu'il y en avait plusieurs à la lecture précédente : le contrôleur
        ou les bornes redémarrent. Pas cru avant EMPTY_GRACE secondes (sinon tout le monde serait absent)."""
        online = sum(1 for c in rows.values() if c["_online"])
        if online:
            self._online[part], self._empty_since[part] = online, None
        elif self._online.get(part, 0) >= EMPTY_FROM[part]:
            self._empty_since[part] = self._empty_since.get(part) or time.monotonic()
            if time.monotonic() - self._empty_since[part] < EMPTY_GRACE:
                raise OmadaError("plus aucun client connecté, contrôleur ou bornes en cours de redémarrage ?" if part == "clients"
                                 else "plus aucun équipement connecté, contrôleur en cours de redémarrage ?")

    async def _fetch(self, cfg: dict, part: str = "clients") -> dict[str, dict]:
        if not cfg["omada_url"] or not cfg["omada_client_id"] or not cfg["omada_client_secret"]:
            raise OmadaError("contrôleur Omada non configuré (Paramètres)")
        async with httpx.AsyncClient(base_url=cfg["omada_url"], verify=bool(cfg["omada_verify_tls"]),
                                     timeout=REQUEST_TIMEOUT, follow_redirects=False) as http:
            self._http = http
            try:
                return await self._fetch_with(cfg, part)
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

    async def _fetch_with(self, cfg: dict, part: str) -> dict[str, dict]:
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
                return await (self._list_devices() if part == "devices" else self._list_clients())
            except OmadaError as e:
                if attempt == 1 and _token_error(e):    # un nouveau jeton, une fois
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
                rows = await self._pages(f"/openapi/{version}/{self._omadac_id}/sites/{self._site_id}/clients",
                                         post=version == "v2")
            except OmadaError as e:
                if _token_error(e):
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

    async def _list_devices(self) -> dict[str, dict]:
        try:
            rows = await self._pages(f"/openapi/v1/{self._omadac_id}/sites/{self._site_id}/devices")
        except OmadaError as e:
            if _token_error(e):
                raise
            raise OmadaError(f"liste des équipements illisible, droit manquant pour l'application ? ({e})") from None
        out = {}
        for d in rows:
            mac = norm_mac(d.get("mac")) if isinstance(d, dict) else None
            if mac:
                d["_state"] = _device_state(d)
                d["_online"] = d["_state"] == CONNECTED
                out[mac] = d
        # un équipement hors ligne reste dans la liste : vide, elle ne dit rien de leur état
        if not out:
            raise OmadaError("aucun équipement sur ce site")
        return out

    async def _pages(self, base: str, post: bool = False) -> list[dict]:
        rows: list[dict] = []
        for page in range(1, MAX_PAGES + 1):
            if post:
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


def _int(value) -> int | None:
    return int(value) if isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value) else None


def _device_state(d: dict) -> int | None:
    """État d'un équipement (DISCONNECTED… ISOLATED) ; None : valeur inconnue de cette version de WakeMyLAN."""
    status, detail = _int(d.get("status")), _int(d.get("detailStatus"))
    if status is not None and 0 <= status <= ISOLATED:
        return status
    # état absent, ou écrit comme la précision : 0 et 1 déconnecté, 10 à 17 connecté, 20 à 27 en attente…
    return next((v // 10 for v in (status, detail) if v is not None and (v in (0, 1) or 10 <= v < 50)), None)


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


def _percent(value) -> int | None:
    v = _int(value)
    return v if v is not None and 0 <= v <= 100 else None


def describe_device(d: dict | None) -> tuple[bool | str | None, str]:
    """(état, message) pour un équipement de la liste (None : MAC inconnue du contrôleur)."""
    if not d:
        return False, "Équipement inconnu du contrôleur Omada : retiré, ou sur un autre site"
    state, detail = d["_state"], _int(d.get("detailStatus"))
    if state == DISCONNECTED:
        return False, "Déconnecté du contrôleur"
    if state == MISSED:                 # plus de nouvelles depuis peu : le contrôleur le dira déconnecté si cela dure
        return False, "Ne répond plus au contrôleur"
    if state == ISOLATED:
        return False, "Isolé : l'équipement ne joint plus le réseau"
    if state == PENDING:                # allumé et vu sur le réseau, mais plus géré (réinitialisé, oublié…)
        return "partial", "Vu par le contrôleur, mais pas adopté"
    if state != CONNECTED:
        return None, f"État non reconnu, code {d.get('status')}"
    # morceaux séparés par « · » : traduits un par un dans l'interface
    parts = ["Connecté par Wi-Fi à une autre borne" if detail in MESH else "Connecté"]
    if detail in BUSY:
        parts.append(BUSY[detail])
    cpu, memory = _percent(d.get("cpuUtil")), _percent(d.get("memUtil"))
    if cpu is not None:
        parts.append(f"processeur {cpu} %")
    if memory is not None:
        parts.append(f"mémoire {memory} %")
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


async def check_device(macs: list[str], max_age: float = 0) -> tuple[bool | str | None, None, str]:
    """État d'un équipement (borne, switch, routeur) ; None = contrôleur indisponible, comme pour un client."""
    try:
        rows = await omada.devices(max_age)
    except OmadaError as e:
        return None, None, f"API Omada indisponible : {e}"
    ok, msg = describe_device(next((rows[k] for k in map(norm_mac, macs) if k in rows), None))
    return ok, None, msg


async def equipment() -> list[dict]:
    """Équipements proposés dans le formulaire des moniteurs."""
    out = []
    for key, d in (await omada.devices()).items():
        kind = str(d.get("type") or "").lower()
        out.append({"mac": ":".join(key[i:i + 2] for i in range(0, len(key), 2)), "name": str(d.get("name") or d.get("mac"))[:120],
                    "kind": kind if kind in KINDS else "other", "model": str(d.get("modelName") or d.get("model") or "")[:80],
                    "up": d["_state"] in (CONNECTED, PENDING)})          # en attente d'adoption : joignable
    return sorted(out, key=lambda x: x["name"].lower())


async def test(values: dict) -> dict:
    """Essai avec la configuration saisie (même non enregistrée), sans toucher au cache partagé."""
    probe, cfg = OmadaClient(), config(values)
    t0, devices = time.monotonic(), None
    try:
        clients = await probe._fetch(cfg)
        try:
            devices = await probe._fetch(cfg, "devices")
        except Exception as e:                   # facultatif : les clients suffisent à la présence Wi-Fi
            log.info("Équipements Omada non lus : %s", e)
    except httpx.HTTPError as e:
        raise OmadaError(f"contrôleur injoignable ({e.__class__.__name__})") from None
    except OmadaError:
        raise
    except Exception as e:
        raise OmadaError(f"lecture impossible ({e.__class__.__name__})") from e
    return {"ok": True, "clients": len(clients), "online": sum(1 for c in clients.values() if c["_online"]),
            "api": probe._api, "devices": None if devices is None else len(devices),
            "devices_online": sum(1 for d in (devices or {}).values() if d["_online"]),
            "ms": round((time.monotonic() - t0) * 1000)}
