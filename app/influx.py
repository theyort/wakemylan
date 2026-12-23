"""Export des métriques vers InfluxDB (1.x, 2.x ou 3.x) au format line protocol.

Mesures écrites (préfixe configurable, « wolw » par défaut) :
  wolw_monitor   à chaque vérification d'un moniteur  tags: monitor, monitor_id, type, device
                                                     fields: status, up, latency_ms
  wolw_device    instantané périodique par machine    tags: mac, name, vendor, groups
                                                     fields: online, ip, last_seen
  wolw_group     instantané périodique par groupe     tags: group   fields: devices, online
  wolw_network   instantané périodique global         fields: devices_total, devices_online, devices_new,
                                                             monitors_up, monitors_down, monitors_pending, monitors_paused,
                                                             monitors_maintenance
  wolw_wol       à chaque paquet Wake-on-LAN          tags: mac, device, source   fields: count, trigger
Tous les points portent le tag host (nom de la machine qui fait tourner WakeMyLAN).
"""
import asyncio
import logging
import socket
import time
from collections import deque

import httpx

from .db import db
from .netutil import mask_url

log = logging.getLogger(__name__)

HOST = socket.gethostname()
MAX_BUFFER = 50_000          # points gardés en mémoire si InfluxDB est injoignable
BATCH = 5_000
FLUSH_EVERY = 10             # secondes


# --------------------------------------------------------------------- line protocol
def _flat(s) -> str:
    """Un retour à la ligne couperait la ligne du protocole : remplacé par une espace."""
    return str(s).replace("\r", " ").replace("\n", " ")


def _esc_key(s: str) -> str:
    return _flat(s).replace("\\", "\\\\").replace(",", "\\,").replace("=", "\\=").replace(" ", "\\ ")


def _esc_measurement(s: str) -> str:
    return _flat(s).replace("\\", "\\\\").replace(",", "\\,").replace(" ", "\\ ")


def _field(v) -> str:
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, int):
        return f"{v}i"
    if isinstance(v, float):
        return repr(v)
    return '"' + _flat(v).replace("\\", "\\\\").replace('"', '\\"') + '"'


def line(measurement: str, tags: dict, fields: dict, ts: float | None = None) -> str | None:
    fields = {k: v for k, v in fields.items() if v is not None}
    if not fields:
        return None
    tags = {"host": HOST, **{k: v for k, v in tags.items() if v not in (None, "")}}
    tag_s = "".join(f",{_esc_key(k)}={_esc_key(v)}" for k, v in sorted(tags.items()))
    field_s = ",".join(f"{_esc_key(k)}={_field(v)}" for k, v in fields.items())
    return f"{_esc_measurement(measurement)}{tag_s} {field_s} {int((ts or time.time()) * 1000)}"


# --------------------------------------------------------------------- exporteur
class InfluxExporter:
    def __init__(self):
        self.buffer: deque[str] = deque(maxlen=MAX_BUFFER)
        self.tasks: list[asyncio.Task] = []
        self.sent = 0
        self.dropped = 0
        self.last_ok: float | None = None
        self.last_error: str | None = None
        self.last_error_at: float | None = None
        self._wake = asyncio.Event()
        self._http: httpx.AsyncClient | None = None     # client réutilisé par les envois périodiques
        self._http_verify: bool | None = None

    def _client(self, verify: bool) -> httpx.AsyncClient:
        # créer un client (contexte TLS, certificats) coûte ~40 ms de CPU sur un Pi : une fois, pas à chaque lot
        if self._http is None or self._http_verify != verify:
            self._drop_client()
            self._http, self._http_verify = httpx.AsyncClient(timeout=15, verify=verify), verify
        return self._http

    def _drop_client(self):
        if self._http is not None:
            old, self._http = self._http, None
            asyncio.get_running_loop().create_task(old.aclose())

    # --- configuration ---------------------------------------------------
    @staticmethod
    def config(overrides: dict | None = None) -> dict:
        keys = ("influx_enabled", "influx_version", "influx_url", "influx_org", "influx_bucket", "influx_token",
                "influx_username", "influx_password", "influx_prefix", "influx_interval", "influx_verify_tls")
        cfg = {k: db.setting(k) for k in keys}
        if overrides:
            cfg.update({k: v for k, v in overrides.items() if k in keys})
        return cfg

    @property
    def enabled(self) -> bool:
        return bool(db.setting("influx_enabled") and db.setting("influx_url") and db.setting("influx_bucket"))

    def m(self, name: str) -> str:
        return f"{db.setting('influx_prefix') or 'wolw'}_{name}"

    def status(self) -> dict:
        return {"enabled": self.enabled, "queued": len(self.buffer), "sent": self.sent, "dropped": self.dropped,
                "last_ok": self.last_ok, "last_error": self.last_error, "last_error_at": self.last_error_at}

    def reconfigured(self):
        if not self.enabled:
            self.buffer.clear()
        self._drop_client()                         # nouvelle adresse / options : nouvelles connexions
        self.last_error = None
        self._wake.set()

    # --- cycle de vie ------------------------------------------------------
    async def start(self):
        self.tasks = [asyncio.create_task(self._flush_loop(), name="influx-flush"),
                      asyncio.create_task(self._snapshot_loop(), name="influx-snapshot")]

    async def stop(self):
        for t in self.tasks:
            t.cancel()
        await asyncio.gather(*self.tasks, return_exceptions=True)
        if self.enabled and self.buffer:
            try:                                    # dernier envoi à l'arrêt du service
                await self._flush()
            except Exception:
                pass
        if self._http is not None:
            await self._http.aclose()
            self._http = None

    # --- points ------------------------------------------------------------
    def add(self, measurement: str, tags: dict, fields: dict, ts: float | None = None):
        if not self.enabled:
            return
        ln = line(self.m(measurement), tags, fields, ts)
        if ln:
            if len(self.buffer) == self.buffer.maxlen:
                self.dropped += 1
            self.buffer.append(ln)

    def monitor(self, m: dict, status: int, latency: float | None, ts: float, device: str | None = None):
        self.add("monitor", {"monitor": m["name"], "monitor_id": m["id"], "type": m["type"], "device": device},
                 {"status": int(status), "up": int(status == 1), "latency_ms": latency}, ts)

    def wol(self, mac: str, trigger: str, ts: float, device: str | None = None):
        source = trigger.split(" ")[0]          # manuel / watchdog / groupe
        self.add("wol", {"mac": mac, "device": device, "source": source}, {"count": 1, "trigger": trigger}, ts)

    async def snapshot_lines(self, prefix: str) -> list[str]:
        now = time.time()
        out = []
        groups = {g["id"]: g["name"] for g in await db.all("SELECT id, name FROM machine_groups")}
        members: dict[int, list[int]] = {}
        for r in await db.all("SELECT device_id, group_id FROM machine_group_members"):
            members.setdefault(r["device_id"], []).append(r["group_id"])
        gstat = {gid: [0, 0] for gid in groups}
        devs = await db.all("SELECT id, mac, ip, hostname, name, vendor, online, known, last_seen FROM devices")
        for d in devs:
            gids = members.get(d["id"], [])
            for gid in gids:
                gstat[gid][0] += 1
                gstat[gid][1] += d["online"]
            out.append(line(f"{prefix}_device",
                             {"mac": d["mac"], "name": d["name"] or (d["hostname"] or "").split(".")[0] or d["ip"],
                              "vendor": d["vendor"], "groups": ",".join(sorted(groups[g] for g in gids))},
                             {"online": int(d["online"]), "ip": d["ip"],
                              "last_seen": int(d["last_seen"]) if d["last_seen"] else None}, now))
        for gid, (total, online) in gstat.items():
            out.append(line(f"{prefix}_group", {"group": groups[gid]}, {"devices": total, "online": online}, now))
        mon = await db.one("SELECT SUM(status=1 AND enabled=1) AS up, SUM(status=0 AND enabled=1) AS down, "
                           "SUM(status=2 AND enabled=1) AS pending, SUM(status=3 AND enabled=1) AS maintenance, "
                           "SUM(status=4 AND enabled=1) AS partial, "
                           "SUM(enabled=0) AS paused FROM monitors")
        out.append(line(f"{prefix}_network", {}, {
            "devices_total": len(devs), "devices_online": sum(d["online"] for d in devs),
            "devices_new": sum(1 for d in devs if not d["known"]),
            "monitors_up": mon["up"] or 0, "monitors_down": mon["down"] or 0,
            "monitors_pending": mon["pending"] or 0, "monitors_paused": mon["paused"] or 0,
            "monitors_maintenance": mon["maintenance"] or 0, "monitors_partial": mon["partial"] or 0}, now))
        return [x for x in out if x]

    # --- envoi -----------------------------------------------------------------
    @staticmethod
    async def write(lines: list[str], cfg: dict, client: httpx.AsyncClient | None = None):
        """Envoie un lot ; lève une exception avec un message lisible en cas d'échec.
        Sans client fourni (bouton « Tester ») : client éphémère."""
        url = (cfg["influx_url"] or "").rstrip("/")
        if not url.startswith(("http://", "https://")):
            raise ValueError("L'URL doit commencer par http:// ou https://")
        if not cfg["influx_bucket"]:
            raise ValueError("Bucket (ou base de données) non renseigné")
        headers = {"Content-Type": "text/plain; charset=utf-8"}
        auth = None
        if str(cfg["influx_version"]) == "1":
            endpoint = f"{url}/write"
            params = {"db": cfg["influx_bucket"], "precision": "ms"}
            if cfg["influx_username"]:
                auth = (cfg["influx_username"], cfg["influx_password"] or "")
        else:
            endpoint = f"{url}/api/v2/write"
            params = {"bucket": cfg["influx_bucket"], "precision": "ms"}
            if cfg["influx_org"]:
                params["org"] = cfg["influx_org"]
            if cfg["influx_token"]:
                headers["Authorization"] = f"Token {cfg['influx_token']}"
        try:
            body = "\n".join(lines).encode()
            if client is None:
                async with httpx.AsyncClient(timeout=15, verify=bool(cfg["influx_verify_tls"])) as c:
                    r = await c.post(endpoint, params=params, headers=headers, auth=auth, content=body)
            else:
                r = await client.post(endpoint, params=params, headers=headers, auth=auth, content=body)
        except httpx.ConnectError as e:
            raise ConnectionError(f"Connexion impossible à {mask_url(url)} : {e}") from e
        except httpx.TimeoutException as e:
            raise ConnectionError(f"Délai dépassé en contactant {mask_url(url)}") from e
        if r.status_code >= 300:
            detail = r.text.strip()[:300]
            hint = {401: "authentification refusée (token / identifiants)",
                    403: "droits insuffisants pour écrire dans ce bucket",
                    404: "bucket, base ou organisation introuvable (ou mauvaise version d'InfluxDB)"}
            msg = f"HTTP {r.status_code}"
            if r.status_code in hint:
                msg += f" : {hint[r.status_code]}"
            raise RuntimeError(f"{msg} — {detail}" if detail else msg, r.status_code)

    async def _flush(self):
        cfg = self.config()
        while self.buffer:
            # lot retiré du tampon avant l'envoi : des points ajoutés pendant l'envoi (tampon plein)
            # ne peuvent plus être confondus avec lui ; remis en tête si l'envoi est à refaire
            batch = [self.buffer.popleft() for _ in range(min(BATCH, len(self.buffer)))]
            try:
                await self.write(batch, cfg, self._client(bool(cfg["influx_verify_tls"])))
            except BaseException as e:
                code = e.args[1] if isinstance(e, RuntimeError) and len(e.args) > 1 else 0
                if code in (400, 413, 422):     # données refusées : inutile de réessayer ce lot
                    self.dropped += len(batch)
                else:
                    room = self.buffer.maxlen - len(self.buffer)
                    keep = batch[-room:] if room > 0 else []
                    self.dropped += len(batch) - len(keep)
                    self.buffer.extendleft(reversed(keep))
                raise
            self.sent += len(batch)
            self.last_ok = time.time()
            self.last_error = None

    async def _flush_loop(self):
        delay = FLUSH_EVERY
        while True:
            try:
                await asyncio.wait_for(self._wake.wait(), timeout=delay)
            except asyncio.TimeoutError:
                pass
            self._wake.clear()
            if not self.enabled or not self.buffer:
                delay = FLUSH_EVERY
                continue
            try:
                await self._flush()
                delay = FLUSH_EVERY
            except asyncio.CancelledError:
                raise
            except Exception as e:
                msg = e.args[0] if e.args else str(e)
                if msg != self.last_error:
                    log.warning("Export InfluxDB : %s (%d points en attente)", msg, len(self.buffer))
                self.last_error, self.last_error_at = msg, time.time()
                delay = min(delay * 2, 300)      # nouvel essai de plus en plus espacé

    async def _snapshot_loop(self):
        await asyncio.sleep(15)                  # laisser le premier scan se terminer
        while True:
            try:
                if self.enabled:
                    self.buffer.extend(await self.snapshot_lines(db.setting("influx_prefix") or "wolw"))
            except asyncio.CancelledError:
                raise
            except Exception:
                log.exception("Instantané InfluxDB impossible")
            await asyncio.sleep(max(10, int(db.setting("influx_interval"))))


influx = InfluxExporter()
