"""Journal de l'application : mémoire tournante consultable en temps réel dans l'interface
(requêtes HTTP + journaux applicatifs + audit) et envoi vers un serveur Syslog / SIEM.

Sources :
  http    une ligne par requête (méthode, chemin, code, durée, client, utilisateur)
  audit   actions sensibles : connexions, échecs, MFA, comptes, paramètres, réveils
  app     tout le reste (moniteurs, découverte, MQTT, InfluxDB…), d'après le nom du module

Envoi Syslog : UDP, TCP ou TLS ; formats RFC 5424, RFC 3164 ou JSON ; seuil de niveau ;
file d'attente bornée et envoi en tâche de fond (un serveur Syslog lent ou absent ne ralentit
jamais l'application).
"""
import asyncio
import itertools
import json
import logging
import os
import re
import socket
import ssl
import time
from collections import deque
from datetime import datetime, timezone

from .db import db

LEVELS = {"DEBUG": 10, "INFO": 20, "WARNING": 30, "ERROR": 40, "CRITICAL": 50}
FACILITIES = {"kern": 0, "user": 1, "daemon": 3, "auth": 4, "syslog": 5, "authpriv": 10,
              **{f"local{i}": 16 + i for i in range(8)}}
SEVERITY = {"DEBUG": 7, "INFO": 6, "WARNING": 4, "ERROR": 3, "CRITICAL": 2}
APP = "wakemylan"
HOST = socket.gethostname()
# jetons secrets dans les chemins : jamais écrits dans les journaux
SECRET_PATHS = re.compile(r"(/api/push/|/status/|/api/public/status/)[^/?#\s]+")

audit = logging.getLogger("wakemylan.audit")


# caractères de contrôle et d'affichage bidirectionnel : un texte reçu de l'extérieur (identifiant, adresse,
# réponse d'un serveur) ne doit pas pouvoir créer de fausses lignes dans les journaux
_CONTROL = re.compile("[\x00-\x08\x0a-\x1f\x7f-\x9f\u2028\u2029\u202a-\u202e\u2066-\u2069]")


def one_line(text) -> str:
    return _CONTROL.sub(lambda m: "\\n" if m[0] == "\n" else f"\\u{ord(m[0]):04x}", str(text))


class SafeFormatter(logging.Formatter):
    """Message sur une seule ligne ; la trace d'une erreur, ajoutée par Python ensuite, reste lisible."""
    def formatMessage(self, record):
        record.message = one_line(record.message)
        return super().formatMessage(record)


def mask(path: str) -> str:
    return SECRET_PATHS.sub(r"\1••••", path)


class MaskFilter(logging.Filter):
    """Sortie du service (journalctl, docker logs) : mêmes masques que dans l'interface pour les lignes d'uvicorn,
    qui contiennent l'adresse complète de chaque requête."""
    def filter(self, record):
        if isinstance(record.args, tuple):
            record.args = tuple(mask(a) if isinstance(a, str) else a for a in record.args)
        return True


_mask_filter = MaskFilter()


class LogCenter(logging.Handler):
    MAX = 3000

    def __init__(self):
        super().__init__(level=logging.INFO)
        self.entries: deque[dict] = deque(maxlen=self.MAX)
        self._ids = itertools.count(1)
        self._pending: list[dict] = []
        self._loop: asyncio.AbstractEventLoop | None = None
        self._tasks: list[asyncio.Task] = []
        self.syslog = SyslogForwarder()

    # ------------------------------------------------------------------ entrées
    @staticmethod
    def _source(name: str) -> str:
        if name.startswith("wakemylan.audit"):
            return "audit"
        return "app"

    def emit(self, record: logging.LogRecord):
        if record.name.startswith(("uvicorn.access", "aiosqlite", "httpx", "httpcore", "asyncio")):
            return                                   # remplacés par notre journal HTTP / trop bavards
        try:
            msg = record.getMessage()
            if record.exc_info and record.levelno >= logging.ERROR:
                msg += " — " + logging.Formatter().formatException(record.exc_info).splitlines()[-1]
            self.add({"ts": record.created, "level": record.levelname, "source": self._source(record.name),
                      "logger": record.name.removeprefix("app."), "msg": msg})
        except Exception:
            self.handleError(record)

    def http(self, method: str, path: str, status: int, ms: float, client: str, user: str | None):
        level = "ERROR" if status >= 500 else "WARNING" if status >= 400 else "INFO"
        path = mask(path)
        self.add({"ts": time.time(), "level": level, "source": "http", "logger": "http",
                  "msg": f"{method} {path} {status} {ms:.0f} ms",
                  "http": {"method": method, "path": path, "status": status, "ms": round(ms, 1),
                           "client": client, "user": user}})

    def add(self, entry: dict):
        entry["id"] = next(self._ids)
        entry["msg"] = one_line(entry["msg"])
        if entry.get("http"):
            entry["http"] = {k: one_line(v) if isinstance(v, str) else v for k, v in entry["http"].items()}
        self.entries.append(entry)
        self._pending.append(entry)
        self.syslog.offer(entry)

    def since(self, after: int = 0, limit: int = 1000) -> list[dict]:
        out = [e for e in self.entries if e["id"] > after]
        return out[-limit:]

    # ------------------------------------------------------------------ cycle de vie
    async def start(self):
        self._loop = asyncio.get_running_loop()
        self._tasks = [asyncio.create_task(self._publish_loop(), name="logs-publish"),
                       asyncio.create_task(self.syslog.run(), name="syslog")]

    async def stop(self):
        for t in self._tasks:
            t.cancel()
        await asyncio.gather(*self._tasks, return_exceptions=True)

    async def _publish_loop(self):
        """Toutes les 0,5 s : nouvelles lignes envoyées aux administrateurs connectés (une seule trame)."""
        from .events import hub
        while True:
            await asyncio.sleep(0.5)
            if not self._pending:
                continue
            batch, self._pending = self._pending, []
            try:
                await hub.publish("logs", batch, roles={"admin"})
            except Exception:
                pass                                 # jamais de journalisation ici (boucle infinie)


# ====================================================================== Syslog / SIEM
class SyslogForwarder:
    QUEUE = 5000

    def __init__(self):
        self.queue: deque[dict] = deque(maxlen=self.QUEUE)
        self.sent = 0
        self.dropped = 0
        self.last_error: str | None = None
        self.last_ok: float | None = None
        self._event = asyncio.Event()
        self._conn = None                            # (reader, writer) TCP/TLS ou transport UDP
        self._conn_key = None

    @staticmethod
    def config(overrides: dict | None = None) -> dict:
        keys = ("syslog_enabled", "syslog_host", "syslog_port", "syslog_protocol", "syslog_format",
                "syslog_facility", "syslog_level", "syslog_http", "syslog_tls_insecure")
        cfg = {k: db.setting(k) for k in keys}
        if overrides:
            cfg.update({k: v for k, v in overrides.items() if k in keys and v is not None})
        return cfg

    def enabled(self) -> bool:
        try:
            return bool(db.setting("syslog_enabled") and db.setting("syslog_host"))
        except Exception:
            return False                             # base pas encore ouverte (démarrage)

    def status(self) -> dict:
        return {"enabled": self.enabled(), "sent": self.sent, "queued": len(self.queue), "dropped": self.dropped,
                "last_ok": self.last_ok, "last_error": self.last_error}

    def offer(self, entry: dict):
        if not self.enabled():
            return
        if LEVELS.get(entry["level"], 20) < LEVELS.get(db.setting("syslog_level") or "INFO", 20):
            return
        if entry["source"] == "http" and not db.setting("syslog_http"):
            return
        if len(self.queue) == self.queue.maxlen:
            self.dropped += 1
        self.queue.append(entry)
        self._event.set()

    def reconfigured(self):
        self._close()
        self.last_error = None
        if not self.enabled():
            self.queue.clear()
        self._event.set()

    # ------------------------------------------------------------------ formats
    @staticmethod
    def format(entry: dict, cfg: dict) -> bytes:
        fac = FACILITIES.get(cfg["syslog_facility"] or "local0", 16)
        pri = fac * 8 + SEVERITY.get(entry["level"], 6)
        ts = datetime.fromtimestamp(entry["ts"], timezone.utc)
        fmt = cfg["syslog_format"] or "rfc5424"
        h = entry.get("http") or {}
        if fmt == "json":
            data = {"timestamp": ts.isoformat(timespec="milliseconds"), "host": HOST, "app": APP,
                    "level": entry["level"], "source": entry["source"], "logger": entry["logger"],
                    "message": entry["msg"], **({"http": h} if h else {})}
            return f"<{pri}>{json.dumps(data, ensure_ascii=False)}".encode()
        if fmt == "rfc3164":
            local = datetime.fromtimestamp(entry["ts"])
            stamp = local.strftime("%b ") + f"{local.day:>2}" + local.strftime(" %H:%M:%S")
            return f"<{pri}>{stamp} {HOST} {APP}[{os.getpid()}]: [{entry['source']}] {entry['msg']}".encode()
        # RFC 5424, avec les détails en données structurées
        sd = {"source": entry["source"], "logger": entry["logger"], **{k: v for k, v in h.items() if v is not None}}
        esc = lambda v: str(v).replace("\\", "\\\\").replace('"', '\\"').replace("]", "\\]")
        sdata = "[wakemylan@32473 " + " ".join(f'{k}="{esc(v)}"' for k, v in sd.items()) + "]"
        msgid = entry["source"].upper()
        return (f"<{pri}>1 {ts.isoformat(timespec='milliseconds').replace('+00:00', 'Z')} {HOST} {APP} "
                f"{os.getpid()} {msgid} {sdata} ﻿{entry['msg']}").encode()

    # ------------------------------------------------------------------ envoi
    def _close(self):
        c, self._conn, self._conn_key = self._conn, None, None
        try:
            if c and c[0] == "udp":
                c[1].close()
            elif c:
                c[2].close()
        except Exception:
            pass

    async def _connect(self, cfg: dict):
        key = (cfg["syslog_host"], int(cfg["syslog_port"] or 514), cfg["syslog_protocol"], cfg["syslog_tls_insecure"])
        if self._conn and self._conn_key == key:
            return self._conn
        self._close()
        host, port, proto = key[0], key[1], key[2] or "udp"
        if proto == "udp":
            loop = asyncio.get_running_loop()
            transport, _ = await loop.create_datagram_endpoint(asyncio.DatagramProtocol, remote_addr=(host, port))
            self._conn = ("udp", transport)
        else:
            ctx = None
            if proto == "tls":
                ctx = ssl.create_default_context()
                if cfg["syslog_tls_insecure"]:
                    ctx.check_hostname = False
                    ctx.verify_mode = ssl.CERT_NONE
            reader, writer = await asyncio.wait_for(asyncio.open_connection(host, port, ssl=ctx), 10)
            self._conn = ("tcp", reader, writer)
        self._conn_key = key
        return self._conn

    async def send(self, payloads: list[bytes], cfg: dict):
        conn = await self._connect(cfg)
        if conn[0] == "udp":
            for p in payloads:
                conn[1].sendto(p[:8192])
        else:
            writer = conn[2]
            for p in payloads:
                # TCP : trame « longueur espace message » (RFC 6587) ; JSON / RFC 3164 : une ligne
                writer.write(f"{len(p)} ".encode() + p if (cfg["syslog_format"] or "rfc5424") == "rfc5424"
                             else p.replace(b"\n", b" ") + b"\n")
            await asyncio.wait_for(writer.drain(), 10)

    async def run(self):
        backoff = 2
        while True:
            await self._event.wait()
            self._event.clear()
            while self.queue and self.enabled():
                cfg = self.config()
                batch = [self.queue[i] for i in range(min(200, len(self.queue)))]
                try:
                    await self.send([self.format(e, cfg) for e in batch], cfg)
                except Exception as e:
                    self._close()
                    self.last_error = f"{time.strftime('%d/%m %H:%M')} — {e or type(e).__name__}"
                    await asyncio.sleep(backoff)
                    backoff = min(backoff * 2, 120)
                    continue
                for _ in batch:
                    self.queue.popleft()
                self.sent += len(batch)
                self.last_ok, self.last_error, backoff = time.time(), None, 2

    async def test(self, overrides: dict) -> dict:
        cfg = self.config(overrides)
        if not cfg["syslog_host"]:
            raise ValueError("Renseignez l'adresse du serveur Syslog")
        probe = SyslogForwarder()
        entry = {"ts": time.time(), "level": "INFO", "source": "audit", "logger": "test",
                 "msg": "Message de test WakeMyLAN"}
        try:
            await probe.send([self.format(entry, cfg)], cfg)
        finally:
            probe._close()
        return {"ok": True}


center = LogCenter()


def install():
    """Branche le journal sur la journalisation Python (à appeler une fois, au démarrage)."""
    root = logging.getLogger()
    for h in root.handlers:                          # sortie du service (journalctl, docker logs)
        if h is not center and h.formatter:
            h.setFormatter(SafeFormatter(h.formatter._fmt, h.formatter.datefmt))
    if center not in root.handlers:
        root.addHandler(center)
    for name in ("uvicorn.access", "uvicorn.error"):
        logging.getLogger(name).addFilter(_mask_filter)      # ajouté une seule fois, même si install() est rappelé
