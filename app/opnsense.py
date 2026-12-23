"""Services, passerelles, pairs WireGuard et mises à jour d'un pare-feu OPNsense, lus par son API (lecture seule).

Le pare-feu est réglé une fois dans les paramètres : adresse, clé et secret d'API (System → Access →
Users → API keys). Tous les moniteurs « OPNsense » partagent la même lecture, gardée quelques secondes :
un seul appel au pare-feu par cycle, quel que soit le nombre de moniteurs.

Cible d'un moniteur :
- « unbound », « kea-dhcp4 »… : identifiant d'un service (liste de Status → Services, /api/core/service/search) ;
- « gw:WAN_DHCP » : passerelle (System → Gateways, /api/routes/gateway/status), avec latence et pertes ;
- « wg:Maison/telephone » : pair d'une instance WireGuard (VPN → WireGuard → Status, /api/wireguard/service/show) ;
- « fw:updates » : mises à jour d'OPNsense, d'après le tableau de bord (/api/diagnostics/system/system_information).
  L'API du menu Firmware en dit plus, mais son droit permet aussi d'installer, de redémarrer et d'éteindre : jamais
  demandé ici. Le pare-feu cherche lui-même les nouvelles versions chaque nuit ; cette lecture ne lance rien.

Pairs et mises à jour ne sont lus que si un moniteur en a besoin : une clé sans ces droits reste valable.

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
UPDATES_CACHE = 600          # les mises à jour changent au plus une fois par jour
DENIED_CACHE = 60            # droit manquant : relu assez vite une fois le droit ajouté sur le pare-feu
GW_PREFIX = "gw:"
WG_PREFIX = "wg:"
UPDATES = "fw:updates"
WG_MAX_AGE = 5               # minutes sans échange avant de dire un pair déconnecté (même règle qu'OPNsense)
# même page, écrite autrement avant OPNsense 25.7 ; le droit « Lobby: Dashboard » ne couvre que l'une des deux
INFO_PATHS = ("/api/diagnostics/system/system_information", "/api/diagnostics/system/systemInformation")
RIGHTS = {"gateways": "System: Gateways", "wg": "VPN: WireGuard: Status", "updates": "Lobby: Dashboard"}
# seule indication donnée par le tableau de bord : une phrase, dans la langue du pare-feu
UPDATES_PENDING = {x.lower() for x in (
    "Click to view pending updates.", "Cliquer pour voir les mises à jour en attente.",
    "Hier klicken, um ausstehende Aktualisierungen anzuzeigen.", "Fare clic per visualizzare gli aggiornamenti in sospeso.",
    "Kliknij by zobaczyć aktualizacje oczekujące.", "Kliknutím zobrazíte čekající aktualizace.",
    "Κάντε κλικ για να δείτε τις εκκρεμείς ενημερώσεις.", "Bekleyen güncellemeleri görmek için tıklayın.",
    "Nhấp để xem các bản cập nhật đang chờ xử lý.", "Натисніть, щоб переглянути очікувані оновлення.",
    "برای مشاهده به\u200cروزرسانی\u200cهای در انتظار کلیک کنید.", "點選以查看待處理的更新。", "单击查看待处理的更新。",
    "보류 중인 업데이트를 보려면 클릭하세요.")}
UPDATES_NONE = {x.lower() for x in (
    "Click to check for updates.", "Cliquer pour vérifier les mises à jour.", "Klicke, um nach Aktualisierungen zu suchen.",
    "Clic para comprobar actualizaciones.", "Fare clic per verificare gli aggiornamenti.", "Sprawdź aktualizacje.",
    "Kliknutím vyhledáte aktualizace.", "Κάντε κλικ για να ελέγξετε για ενημερώσεις.",
    "Güncellemeleri kontrol etmek için tıklayın.", "Nhấn để kiểm tra cập nhật.", "Klikk for å se etter oppdateringer.",
    "Натисніть, щоб перевірити наявність оновлень.", "Нажмите, чтобы проверить наличие обновлений.",
    "Clique para verificar as atualizações.", "Clique para verificar por atualizações.",
    "برای بررسی به\u200cروزرسانی\u200cها کلیک کنید.", "點選此處檢查更新。", "点击检查更新。", "업데이트를 확인하려면 클릭하세요.",
    "クリックで更新を確認します。")}
# états des passerelles (dpinger) : « none » = en ligne ; pertes ou latence élevées : en ligne mais signalé
GW_DOWN = ("down", "force_down")


class OPNsenseError(Exception):
    def __init__(self, message: str, status: int | None = None):
        super().__init__(message)
        self.status = status     # code HTTP renvoyé par le pare-feu, s'il y en a un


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


def _cache_seconds(part: str, data: dict, max_age: float) -> float:
    if data.get("denied"):
        return DENIED_CACHE
    return UPDATES_CACHE if part == "updates" else max(CACHE_SECONDS, max_age)


class OPNsenseClient:
    """Dernière lecture de chaque partie de l'API (« core » : services et passerelles, « wg », « updates »)."""
    def __init__(self):
        self._locks = {part: asyncio.Lock() for part in ("core", "wg", "updates")}
        self.last_ok: float | None = None
        self.reset()

    def reset(self):
        self._key = None
        self._data: dict[str, tuple[float, dict]] = {}              # partie -> (heure, lecture)
        self._errors: dict[str, tuple[float, str, int | None]] = {}    # partie -> (heure, message, code HTTP)
        self._info_path = INFO_PATHS[0]
        self._ok_at = 0.0

    @property
    def last_error(self) -> str | None:
        """Erreur de l'intégration entière. Pairs ou mises à jour illisibles alors que le pare-feu répond (ou a répondu
        depuis à une autre lecture) : signalé sur les moniteurs concernés seulement."""
        for part in ("core", "wg", "updates"):
            at, error, status = self._errors.get(part, (0.0, None, None))
            if error and (part == "core" or status in (None, 401) and at > self._ok_at):
                return error
        return None

    async def state(self, part: str = "core", max_age: float = 0) -> dict:
        """Lecture partagée entre les moniteurs. max_age : âge accepté d'une lecture déjà faite (voir _cache_seconds)."""
        async with self._locks[part]:
            cfg = config()
            key = tuple(cfg[k] for k in KEYS)
            if key != self._key:
                self.reset()
                self._key = key
            now = time.monotonic()
            at, data = self._data.get(part, (0.0, None))
            if data is not None and now - at < _cache_seconds(part, data, max_age):
                return data
            at, error, status = self._errors.get(part, (0.0, None, None))
            if error and now - at < CACHE_SECONDS:
                raise OPNsenseError(error, status)
            try:
                data = await fetch(cfg, part, self._info_path)
            except OPNsenseError as e:
                if key == self._key:                 # réglages changés pendant la lecture : résultat périmé
                    self._data.pop(part, None)
                    self._errors[part] = (time.monotonic(), str(e), e.status)
                raise
            if key == self._key:
                self._data[part] = (time.monotonic(), data)
                self._errors.pop(part, None)
                self._info_path = data.get("path") or self._info_path
                self.last_ok, self._ok_at = time.time(), time.monotonic()
            return data


async def _get(http: httpx.AsyncClient, path: str) -> dict:
    try:
        r = await http.get(path)
    except httpx.HTTPError as e:
        raise OPNsenseError(f"pare-feu injoignable ({e.__class__.__name__})") from None
    if r.status_code in (401, 403):
        raise OPNsenseError(f"accès refusé (HTTP {r.status_code}) : vérifiez la clé, le secret et les droits de "
                            "l'utilisateur", r.status_code)
    if r.status_code != 200:
        raise OPNsenseError(f"HTTP {r.status_code} sur {path}", r.status_code)
    try:
        data = r.json()
    except ValueError:
        raise OPNsenseError(f"réponse illisible sur {path}") from None
    if not isinstance(data, dict):
        raise OPNsenseError(f"réponse inattendue sur {path}")
    return data


async def fetch(cfg: dict, part: str = "core", info_path: str = INFO_PATHS[0]) -> dict:
    """Une réponse imprévue (adresse mal écrite, contenu d'un autre type…) ne dit rien des services : toute
    erreur devient une OPNsenseError, donc un état inconnu et non une panne."""
    try:
        return await _fetch(cfg, part, info_path)
    except OPNsenseError:
        raise
    except Exception as e:
        raise OPNsenseError(f"lecture impossible ({e.__class__.__name__})") from e


async def _fetch(cfg: dict, part: str, info_path: str) -> dict:
    if not cfg["opnsense_url"] or not cfg["opnsense_key"] or not cfg["opnsense_secret"]:
        raise OPNsenseError("pare-feu OPNsense non configuré (Paramètres → Intégrations)")
    async with httpx.AsyncClient(base_url=cfg["opnsense_url"], verify=bool(cfg["opnsense_verify_tls"]),
                                 auth=(cfg["opnsense_key"], cfg["opnsense_secret"]),
                                 timeout=REQUEST_TIMEOUT, follow_redirects=False) as http:
        if part == "wg":
            return await _fetch_peers(http)
        if part == "updates":
            return await _fetch_updates(http, info_path)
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


async def _fetch_peers(http: httpx.AsyncClient) -> dict:
    """{"peers": {cible: ligne}, "empty": aucun tunnel actif}"""
    try:
        rows = (await _get(http, "/api/wireguard/service/show")).get("rows")
    except OPNsenseError as e:
        if e.status == 403:
            return {"peers": {}, "empty": False, "denied": True}
        raise
    if not isinstance(rows, list):
        raise OPNsenseError("liste des pairs WireGuard illisible")
    found: dict[str, list] = {}
    for row in rows:
        if isinstance(row, dict) and row.get("type") == "peer":
            found.setdefault(f"{WG_PREFIX}{row.get('ifname') or row.get('if') or '?'}/{row.get('name') or ''}", []).append(row)
    peers = {}
    for target, same in found.items():
        for row in same:
            # sans nom, ou même nom deux fois dans l'instance : distingués par le début de leur clé publique
            unique = len(same) == 1 and not target.endswith("/")
            peers[target if unique else f"{target}#{str(row.get('public-key') or '')[:8]}"] = row
    return {"peers": peers, "empty": not rows, "denied": False}


async def _fetch_updates(http: httpx.AsyncClient, first: str) -> dict:
    """{"version": « OPNsense 26.7.11 », "pending": True | False | None (phrase inconnue)}"""
    denied = error = None
    for path in sorted(INFO_PATHS, key=lambda p: p != first):
        try:
            data = await _get(http, path)
        except OPNsenseError as e:
            if e.status not in (403, 404):
                raise
            denied, error = denied or e.status == 403, e
            continue
        versions, text = data.get("versions"), str(data.get("updates") or "").strip().lower()
        version = str(versions[0]) if isinstance(versions, list) and versions else ""
        # service interne du pare-feu muet : version vide, mais phrase « aucune mise à jour » quand même
        if not re.search(r"\d", version):
            raise OPNsenseError("version du pare-feu illisible")
        return {"version": re.sub(r"-(amd64|aarch64|arm64)$", "", version)[:60], "path": path, "denied": False,
                "pending": True if text in UPDATES_PENDING else False if text in UPDATES_NONE else None}
    if denied:
        return {"version": "", "pending": None, "denied": True}
    raise error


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


def peer_age(row: dict) -> float | None:
    """Secondes depuis le dernier échange de clés d'un pair ; None : aucun depuis le démarrage du tunnel."""
    try:
        if row.get("latest-handshake-age") is not None:          # calculé par le pare-feu (OPNsense 25.7 et suivants)
            return max(0.0, float(row["latest-handshake-age"]))
        last = float(row.get("latest-handshake") or 0)
    except (TypeError, ValueError):
        return None
    return max(0.0, time.time() - last) if last > 0 else None


def _ago(seconds: float) -> str:
    s = int(seconds)
    return (f"{s} s" if s < 90 else f"{s // 60} min" if s < 5400 else f"{s // 3600} h" if s < 172800
            else f"{s // 86400} j")


def describe_peer(target: str, data: dict, max_age: float = WG_MAX_AGE) -> tuple[bool, None, str]:
    if data["denied"]:
        return False, None, "Pairs WireGuard illisibles : droit « VPN: WireGuard: Status » manquant pour la clé d'API"
    row = data["peers"].get(target)
    if not row:
        return False, None, f"Pair {target[len(WG_PREFIX):]} introuvable sur le pare-feu"
    age = peer_age(row)
    if age is None:
        return False, None, "Aucun échange depuis le démarrage du tunnel"
    if age > max_age * 60:
        return False, None, f"Aucun échange depuis {_ago(age)}"
    return True, None, f"Dernier échange il y a {_ago(age)}"


def describe_updates(data: dict) -> tuple[bool | str | None, None, str]:
    """Mise à jour en attente : « partial », le pare-feu fonctionne et ce n'est pas une panne."""
    if data["denied"]:
        return False, None, "Mises à jour illisibles : droit « Lobby: Dashboard » manquant pour la clé d'API"
    if data["pending"] is None:
        return None, None, "Mises à jour inconnues : réponse du pare-feu non reconnue"
    version = f" — version installée : {data['version']}"
    return ("partial", None, "Mise à jour disponible" + version) if data["pending"] else (True, None, "À jour" + version)


async def check(target: str, cfg: dict | None = None, max_age: float = 0) -> tuple[bool | str | None, float | None, str]:
    """(True | False | "partial" | None, latence, message) ; None = pare-feu indisponible (état inconnu)."""
    if not target:
        return False, None, "Aucun service choisi"
    try:
        if target == UPDATES:
            return describe_updates(await opnsense.state("updates"))
        if target.startswith(WG_PREFIX):
            data = await opnsense.state("wg", max_age)
            if data["empty"]:
                # plus aucun tunnel : WireGuard arrêté, ou service interne du pare-feu en cours de redémarrage ;
                # dans ce second cas la liste des services est illisible elle aussi, donc état inconnu
                await opnsense.state()
                return False, None, "WireGuard est arrêté sur le pare-feu"
            return describe_peer(target, data, (cfg or {}).get("max_age") or WG_MAX_AGE)
        data = await opnsense.state("core", max_age)
    except OPNsenseError as e:
        return None, None, f"API OPNsense indisponible : {e}"
    return describe(target, data)


def _missing(core: dict, wg: dict, updates: dict) -> list[str]:
    """Droits à ajouter à la clé d'API pour lire tout ce que WakeMyLAN sait surveiller."""
    denied = {"gateways": core["gateways_denied"], "wg": wg.get("denied"), "updates": updates.get("denied")}
    return [RIGHTS[k] for k, v in denied.items() if v]


async def _optional(read) -> dict:
    """Pairs ou mises à jour illisibles : le reste est proposé quand même."""
    try:
        return await read
    except OPNsenseError:
        return {}


async def targets() -> dict:
    """Services, passerelles, pairs WireGuard et mises à jour proposés dans le formulaire des moniteurs."""
    data = await opnsense.state()
    wg, updates = await asyncio.gather(_optional(opnsense.state("wg")), _optional(opnsense.state("updates")))
    services = sorted(({"id": k, "label": r.get("description") or r.get("name") or k,
                        "running": _running(r)}
                       for k, r in data["services"].items()), key=lambda x: x["label"].lower())
    gateways = sorted(({"id": GW_PREFIX + k, "label": r.get("descr") or k, "name": k,
                        "up": str(r.get("status") or "").lower() not in GW_DOWN}
                       for k, r in data["gateways"].items()), key=lambda x: x["name"].lower())
    peers = []
    for k, r in wg.get("peers", {}).items():
        age, (instance, _, name) = peer_age(r), k[len(WG_PREFIX):].partition("/")
        peers.append({"id": k, "label": name.lstrip("#"), "instance": instance,
                      "up": age is not None and age <= WG_MAX_AGE * 60})
    peers.sort(key=lambda x: (x["instance"].lower(), x["label"].lower()))
    known = updates and not updates["denied"]
    return {"services": services, "gateways": gateways, "peers": peers, "missing": _missing(data, wg, updates),
            "updates": {"id": UPDATES, "version": updates["version"], "pending": updates["pending"]} if known else None}


async def test(values: dict) -> dict:
    """Essai avec la configuration saisie (même non enregistrée), sans toucher au cache partagé."""
    t0, cfg = time.monotonic(), config(values)
    data = await fetch(cfg)
    wg, updates = await asyncio.gather(_optional(fetch(cfg, "wg")), _optional(fetch(cfg, "updates")))
    s = data["services"].values()
    return {"ok": True, "services": len(s), "running": sum(1 for r in s if _running(r)),
            "gateways": len(data["gateways"]), "peers": len(wg.get("peers", {})), "version": updates.get("version", ""),
            "pending": updates.get("pending"), "missing": _missing(data, wg, updates),
            "ms": round((time.monotonic() - t0) * 1000)}
