"""Sondes de services : bases de données (MariaDB / MySQL, SQL Server, MongoDB, PostgreSQL, Redis)
et autres services (MQTT, NTP, SMTP, IMAP, POP3).

Bases de données : sans identifiant, on vérifie la « poignée de main » propre au protocole (le bon
service répond, pas seulement un port ouvert) ; avec un identifiant, connexion authentifiée puis
requête (SELECT 1 par défaut, ou celle indiquée). Les pilotes sont chargés à la demande.
Chaque sonde renvoie (ok, latence_ms, message).
"""
import asyncio
import contextvars
import imaplib
import json
import poplib
import re
import smtplib
import socket
import functools
import ssl
import struct
import time
from concurrent.futures import ThreadPoolExecutor

# Pilotes bloquants (bases de données, smtplib…) : fils dédiés, pour qu'un serveur qui ne répond plus
# n'occupe pas les fils partagés du programme (connexion des utilisateurs, résolution de noms…).
_POOL_SIZE = 16
_POOL = ThreadPoolExecutor(max_workers=_POOL_SIZE, thread_name_prefix="sonde")
# une place est rendue quand le fil se termine vraiment (un pilote bloqué la garde) : une sonde ne
# démarre que si un fil est libre, et son délai ne court qu'à partir de là
_SLOTS = asyncio.Semaphore(_POOL_SIZE)

# --------------------------------------------------------------------------------- outils
def _ms(t0: float) -> float:
    return round((time.perf_counter() - t0) * 1000, 2)


@functools.cache                    # ~30 ms de CPU pour charger les certificats : une fois par mode
def _tls_context(verify: bool) -> ssl.SSLContext:
    # contexte partagé entre sondes et threads : il n'est jamais modifié après sa création
    ctx = ssl.create_default_context()
    if not verify:
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE
    return ctx


async def _exchange(host: str, port: int, payload: bytes | None, timeout: float, read: int = 4096,
                    tls: ssl.SSLContext | None = None, until=None) -> bytes:
    """Connexion TCP, envoi facultatif, première réponse. until(données) -> bool : continuer à lire
    jusqu'à ce que la réponse soit complète (une réponse peut arriver en plusieurs paquets)."""
    reader, writer = await asyncio.wait_for(asyncio.open_connection(host, port, ssl=tls), timeout)
    try:
        if payload:
            writer.write(payload)
            await writer.drain()
        deadline = time.monotonic() + timeout
        data = await asyncio.wait_for(reader.read(read), timeout)
        while until and data and not until(data) and len(data) < 65536:
            chunk = await asyncio.wait_for(reader.read(read), max(0.1, deadline - time.monotonic()))
            if not chunk:
                break
            data += chunk
        return data
    finally:
        writer.close()
        try:
            await asyncio.wait_for(writer.wait_closed(), 2)
        except Exception:
            pass


def _err(e: Exception) -> str:
    if isinstance(e, StillStuck):
        return "délai dépassé, la vérification précédente est toujours bloquée"
    if isinstance(e, (asyncio.TimeoutError, socket.timeout, TimeoutError)):
        return "délai dépassé"
    if isinstance(e, ConnectionRefusedError):
        return "connexion refusée"
    if "CERTIFICATE_VERIFY_FAILED" in str(e):
        return "certificat TLS invalide"
    # pilotes de bases de données : (code, "message") -> « message (code) »
    if len(e.args) >= 2 and isinstance(e.args[0], int) and isinstance(e.args[1], str):
        return f"{e.args[1]} ({e.args[0]})".splitlines()[0][:160]
    return (str(e) or type(e).__name__).splitlines()[0][:160]


class NoSlot(BaseException):
    """Plus aucun fil libre : ce serveur n'a pas été contacté, son état est inconnu. (BaseException : traverse
    le « except Exception » des sondes, qui en ferait une panne ; toujours rattrapée par run)"""


class StillStuck(Exception):
    """La vérification précédente de cette sonde occupe toujours son fil."""


# sonde en cours (serveur et configuration), et celles dont le fil reste occupé après le délai : un serveur
# qui garde la connexion ouverte sans jamais finir prend un fil, et non un de plus à chaque vérification
_PROBE: contextvars.ContextVar = contextvars.ContextVar("sonde", default=None)
_STUCK: set = set()


async def _thread(fn, timeout: float):
    key = _PROBE.get()
    if key in _STUCK:
        raise StillStuck
    try:
        await asyncio.wait_for(_SLOTS.acquire(), timeout)
    except asyncio.TimeoutError:
        raise NoSlot from None
    fut = asyncio.get_running_loop().run_in_executor(_POOL, fn)

    def done(_f):
        _SLOTS.release()
        _STUCK.discard(key)
    fut.add_done_callback(done)
    try:
        return await asyncio.wait_for(asyncio.shield(fut), timeout + 2)
    except asyncio.TimeoutError:
        if key is not None and not fut.done():
            _STUCK.add(key)
        raise


# ================================================================================ bases de données
async def mysql(host, cfg, timeout):
    port = int(cfg["port"])
    t0 = time.perf_counter()
    if cfg["username"]:
        def run():
            import pymysql
            conn = pymysql.connect(host=host, port=port, user=cfg["username"], password=cfg["password"] or "",
                                   database=cfg["database"] or None, connect_timeout=timeout, read_timeout=timeout,
                                   ssl=_tls_context(cfg["verify_tls"]) if cfg["tls"] else None)
            try:
                with conn.cursor() as cur:
                    cur.execute(cfg["query"] or "SELECT 1")
                    cur.fetchall()
                return conn.get_server_info()
            finally:
                conn.close()
        try:
            version = await _thread(run, timeout)
            return True, _ms(t0), f"Connecté, requête exécutée (serveur {version})"
        except Exception as e:
            return False, None, f"MariaDB / MySQL : {_err(e)}"
    try:
        data = await _exchange(host, port, None, timeout)
    except Exception as e:
        return False, None, f"MariaDB / MySQL : {_err(e)}"
    latency = _ms(t0)
    if len(data) > 5 and data[4] == 10:              # paquet d'accueil, protocole 10
        version = data[5:data.index(b"\0", 5)].decode(errors="replace")
        return True, latency, f"Serveur {version} répond"
    if len(data) > 7 and data[4] == 0xFF:            # paquet d'erreur : le serveur répond mais refuse cet hôte
        msg = data[13:].decode(errors="replace") if data[7:8] == b"#" else data[7:].decode(errors="replace")
        return True, latency, f"Le serveur répond mais refuse cette machine : {msg[:100]}"
    return False, latency, "Réponse inattendue : ce n'est pas un serveur MariaDB / MySQL"


async def mssql(host, cfg, timeout):
    port = int(cfg["port"])
    t0 = time.perf_counter()
    if cfg["username"]:
        def run():
            import pytds
            with pytds.connect(server=host, port=port, user=cfg["username"], password=cfg["password"] or "",
                               database=cfg["database"] or None, timeout=timeout, login_timeout=timeout,
                               autocommit=True) as conn:
                with conn.cursor() as cur:
                    cur.execute(cfg["query"] or "SELECT 1")
                    cur.fetchall()
        try:
            await _thread(run, timeout)
            return True, _ms(t0), "Connecté, requête exécutée"
        except Exception as e:
            return False, None, f"SQL Server : {_err(e)}"
    # pré-connexion TDS : options VERSION et ENCRYPTION
    payload = bytes([0x00, 0, 11, 0, 6, 0x01, 0, 17, 0, 1, 0xFF]) + bytes(6) + bytes([0x02])
    packet = struct.pack(">BBHHBB", 0x12, 0x01, 8 + len(payload), 0, 1, 0) + payload
    try:
        data = await _exchange(host, port, packet, timeout)
    except Exception as e:
        return False, None, f"SQL Server : {_err(e)}"
    latency = _ms(t0)
    if len(data) < 8 or data[0] != 0x04:
        return False, latency, "Réponse inattendue : ce n'est pas un serveur SQL Server"
    body, i = data[8:], 0
    while i < len(body) and body[i] != 0xFF:
        token, off, ln = body[i], *struct.unpack(">HH", body[i + 1:i + 5])
        if token == 0x00 and ln >= 4 and off + 4 <= len(body):
            major, minor, build = body[off], body[off + 1], struct.unpack(">H", body[off + 2:off + 4])[0]
            return True, latency, f"Serveur SQL Server {major}.{minor}.{build} répond"
        i += 5
    return True, latency, "Serveur SQL Server répond"


def _bson(doc: dict) -> bytes:
    out = b""
    for k, v in doc.items():
        key = k.encode() + b"\0"
        if isinstance(v, bool):
            out += b"\x08" + key + (b"\x01" if v else b"\x00")
        elif isinstance(v, int):
            out += b"\x10" + key + struct.pack("<i", v)
        else:
            s = str(v).encode() + b"\0"
            out += b"\x02" + key + struct.pack("<i", len(s)) + s
    return struct.pack("<i", len(out) + 5) + out + b"\0"


async def mongodb(host, cfg, timeout):
    port = int(cfg["port"])
    t0 = time.perf_counter()
    if cfg["username"]:
        def run():
            from pymongo import MongoClient
            client = MongoClient(host=host, port=port, username=cfg["username"], password=cfg["password"] or "",
                                 authSource=cfg["database"] or "admin", tls=bool(cfg["tls"]),
                                 **({"tlsAllowInvalidCertificates": not cfg["verify_tls"]} if cfg["tls"] else {}),
                                 serverSelectionTimeoutMS=int(timeout * 1000), connectTimeoutMS=int(timeout * 1000),
                                 socketTimeoutMS=int(timeout * 1000),
                                 directConnection=True)
            try:
                client.admin.command("ping")
                return client.server_info().get("version", "?")
            finally:
                client.close()
        try:
            version = await _thread(run, timeout)
            return True, _ms(t0), f"Connecté (MongoDB {version})"
        except Exception as e:
            return False, None, f"MongoDB : {_err(e)}"
    doc = _bson({"hello": 1, "$db": "admin"})
    msg = struct.pack("<iI", 0, 0) + b"\0" + doc                     # OP_MSG : drapeaux + section 0
    packet = struct.pack("<iiii", 16 + len(msg), 1, 0, 2013) + msg
    try:
        data = await _exchange(host, port, packet, timeout, tls=_tls_context(cfg["verify_tls"]) if cfg["tls"] else None)
    except Exception as e:
        return False, None, f"MongoDB : {_err(e)}"
    latency = _ms(t0)
    if len(data) >= 16 and struct.unpack("<i", data[12:16])[0] == 2013:
        return True, latency, "Serveur MongoDB répond"
    return False, latency, "Réponse inattendue : ce n'est pas un serveur MongoDB"


async def postgres(host, cfg, timeout):
    port = int(cfg["port"])
    t0 = time.perf_counter()
    if cfg["username"]:
        def run():
            import pg8000.native
            conn = pg8000.native.Connection(cfg["username"], host=host, port=port, password=cfg["password"] or None,
                                            database=cfg["database"] or "postgres", timeout=timeout,
                                            ssl_context=_tls_context(cfg["verify_tls"]) if cfg["tls"] else None)
            try:
                conn.run(cfg["query"] or "SELECT 1")
                return conn.parameter_statuses.get("server_version", "?")
            finally:
                conn.close()
        try:
            version = await _thread(run, timeout)
            return True, _ms(t0), f"Connecté, requête exécutée (PostgreSQL {version})"
        except Exception as e:
            return False, None, f"PostgreSQL : {_err(e)}"
    try:
        data = await _exchange(host, port, struct.pack(">ii", 8, 80877103), timeout, read=1)   # SSLRequest
    except Exception as e:
        return False, None, f"PostgreSQL : {_err(e)}"
    if data in (b"S", b"N"):
        return True, _ms(t0), "Serveur PostgreSQL répond" + (" — TLS disponible" if data == b"S" else "")
    return False, _ms(t0), "Réponse inattendue : ce n'est pas un serveur PostgreSQL"


def _resp(*args: str) -> bytes:
    """Commande Redis au format RESP (tableau de chaînes binaires : mots de passe quelconques acceptés)."""
    out = b"*%d\r\n" % len(args)
    for a in args:
        b = a.encode()
        out += b"$%d\r\n%s\r\n" % (len(b), b)
    return out


async def redis(host, cfg, timeout):
    port = int(cfg["port"])
    t0 = time.perf_counter()
    payload = b""
    if cfg["password"]:
        payload += _resp("AUTH", *([cfg["username"]] if cfg["username"] else []), cfg["password"])
    payload += _resp("PING")
    try:
        # une réponse par commande envoyée (AUTH puis PING) ; une erreur peut arriver seule
        replies = payload.count(b"\r\n*") + 1
        data = await _exchange(host, port, payload, timeout, tls=_tls_context(cfg["verify_tls"]) if cfg["tls"] else None,
                               until=lambda d: d.count(b"\r\n") >= replies or d.startswith(b"-"))
    except Exception as e:
        return False, None, f"Redis : {_err(e)}"
    latency, text = _ms(t0), data.decode(errors="replace")
    if "+PONG" in text:
        return True, latency, "Redis répond (PONG)"
    if "NOAUTH" in text:
        return True, latency, "Redis répond (authentification requise)"
    if text.startswith("-"):
        return False, latency, f"Redis : {text[1:].splitlines()[0][:120]}"
    return False, latency, "Réponse inattendue : ce n'est pas un serveur Redis"


# ================================================================================ autres services
def _excerpt(text: str, size: int = 100) -> str:
    """Texte venu du broker, sur une ligne et raccourci, pour l'afficher dans un message."""
    text = " ".join("".join(c if c.isprintable() else " " for c in text[:size * 10]).split())
    return text if len(text) <= size else text[:size - 1] + "…"


def _json_field(data, path: str):
    """Champ d'un message JSON : « state », « batterie.niveau », « capteurs[0].etat ». LookupError s'il n'existe pas."""
    for key in re.findall(r"[^.\[\]]+", path.removeprefix("$")):
        try:
            data = data[int(key)] if isinstance(data, list) else data[key]
        except (TypeError, ValueError):               # pas une liste ni un objet, ou rang qui n'est pas un nombre
            raise LookupError(path) from None
    return data


def _json_equal(value, expected: str) -> bool:
    if isinstance(value, str):
        return value == expected
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        try:
            return float(expected) == value           # 21 et 21.0 : la même valeur
        except ValueError:
            return False
    return json.dumps(value, ensure_ascii=False) == (expected if isinstance(value, (list, dict)) else expected.lower())


def _mqtt_verdict(payload: bytes, retained: bool, cfg: dict) -> tuple[bool, str]:
    """Le message reçu est-il celui attendu ? Un message conservé par le broker (retain) est signalé : il ne prouve
    pas que l'appareil publie encore."""
    topic, text = _excerpt(cfg["topic"], 80), payload.decode(errors="replace")
    head = f"Message conservé par le broker sur « {topic} »" if retained else f"Message reçu sur « {topic} »"
    shown = _excerpt(text) or "(message vide)"
    if cfg["check"] == "keyword":
        word, found = _excerpt(cfg["keyword"], 60), cfg["keyword"] in text
        if found and cfg["keyword_absent"]:
            return False, f"{head} — le mot-clé « {word} » est présent : {shown}"
        if not found and not cfg["keyword_absent"]:
            return False, f"{head} — mot-clé « {word} » introuvable : {shown}"
    elif cfg["check"] == "json":
        path = _excerpt(cfg["json_path"], 60)
        try:
            data = json.loads(text)
        except (ValueError, RecursionError):
            return False, f"{head} — ce n'est pas du JSON : {shown}"
        try:
            value = _json_field(data, cfg["json_path"])
        except LookupError:
            return False, f"{head} — champ « {path} » absent : {shown}"
        got = _excerpt(value if isinstance(value, str) else json.dumps(value, ensure_ascii=False), 60)
        if not _json_equal(value, cfg["expected"]):
            return False, f"{head} — {path} = {got} (attendu : {_excerpt(cfg['expected'], 60)})"
        shown = f"{path} = {got}"
    return True, f"{head} — {shown}"


async def mqtt(host, cfg, timeout):
    """Connexion au broker puis, si un sujet est indiqué, contrôle du premier message reçu. Le temps de réponse est
    celui du broker, sans l'attente du message : elle dépend de l'appareil qui publie."""
    import aiomqtt
    t0 = time.perf_counter()
    try:
        async with aiomqtt.Client(host, int(cfg["port"]), username=cfg["username"] or None,
                                  password=cfg["password"] or None, timeout=timeout,
                                  identifier=f"wakemylan-sonde-{int(time.time() * 1000)}",
                                  tls_context=_tls_context(cfg["verify_tls"]) if cfg["tls"] else None) as client:
            if cfg["topic"]:
                left = max(1, timeout - (time.perf_counter() - t0))
                codes = await client.subscribe(cfg["topic"], timeout=left)
                latency, topic = _ms(t0), _excerpt(cfg["topic"], 80)
                if any(c.is_failure for c in codes):
                    return False, latency, f"Abonnement à « {topic} » refusé par le broker : vérifiez les droits du compte"
                try:
                    msg = await asyncio.wait_for(anext(client.messages), timeout)
                except asyncio.TimeoutError:
                    return False, latency, f"Aucun message reçu sur « {topic} » en {timeout:g} s"
                ok, text = _mqtt_verdict(msg.payload, msg.retain, cfg)
                return ok, latency, text
        return True, _ms(t0), "Connecté au broker MQTT"
    except Exception as e:
        return False, None, f"MQTT : {_err(e)}"


NTP_EPOCH = 2208988800


async def ntp(host, cfg, timeout):
    loop = asyncio.get_running_loop()
    fut = loop.create_future()

    class Proto(asyncio.DatagramProtocol):
        def datagram_received(self, data, addr):
            if not fut.done():
                fut.set_result((data, time.time()))

    t0 = time.perf_counter()
    try:
        transport, _ = await asyncio.wait_for(
            loop.create_datagram_endpoint(Proto, remote_addr=(host, int(cfg["port"]))), timeout)
    except Exception as e:                            # nom inconnu, réseau injoignable…
        return False, None, f"NTP : {_err(e)}"
    try:
        sent = time.time()
        transport.sendto(b"\x23" + bytes(47))          # LI=0, version 4, mode client
        data, received = await asyncio.wait_for(fut, timeout)
    except asyncio.TimeoutError:
        return False, None, "NTP : pas de réponse"
    finally:
        transport.close()
    latency = _ms(t0)
    if len(data) < 48:
        return False, latency, "Réponse NTP invalide"
    stratum = data[1]
    if stratum == 0:
        return False, latency, "Le serveur NTP n'est pas synchronisé (strate 0)"
    tx = struct.unpack(">I", data[40:44])[0] - NTP_EPOCH + struct.unpack(">I", data[44:48])[0] / 2**32
    offset = (tx - (sent + received) / 2) * 1000
    msg = f"Strate {stratum}, décalage {offset:+.0f} ms"
    if cfg["max_offset_ms"] and abs(offset) > cfg["max_offset_ms"]:
        return False, latency, f"{msg} (au-delà de {cfg['max_offset_ms']} ms)"
    return True, latency, msg


async def smtp(host, cfg, timeout):
    t0 = time.perf_counter()

    def run():
        ctx = _tls_context(cfg["verify_tls"])
        cls = smtplib.SMTP_SSL if cfg["security"] == "ssl" else smtplib.SMTP
        kw = {"context": ctx} if cfg["security"] == "ssl" else {}
        with cls(host, int(cfg["port"]), timeout=timeout, **kw) as s:
            code, banner = s.ehlo()
            if cfg["security"] == "starttls":
                s.starttls(context=ctx)
                s.ehlo()
            if cfg["username"]:
                s.login(cfg["username"], cfg["password"] or "")
            return banner.decode(errors="replace").splitlines()[0][:80]
    try:
        banner = await _thread(run, timeout)
        return True, _ms(t0), f"SMTP répond ({banner})" + (" — authentifié" if cfg["username"] else "")
    except Exception as e:
        return False, None, f"SMTP : {_err(e)}"


async def imap(host, cfg, timeout):
    t0 = time.perf_counter()

    def run():
        ctx = _tls_context(cfg["verify_tls"])
        if cfg["security"] == "ssl":
            m = imaplib.IMAP4_SSL(host, int(cfg["port"]), ssl_context=ctx, timeout=timeout)
        else:
            m = imaplib.IMAP4(host, int(cfg["port"]), timeout=timeout)
            if cfg["security"] == "starttls":
                m.starttls(ssl_context=ctx)
        try:
            if cfg["username"]:
                m.login(cfg["username"], cfg["password"] or "")
            return m.welcome.decode(errors="replace")[:80]
        finally:
            try:
                m.logout()
            except Exception:
                pass
    try:
        welcome = await _thread(run, timeout)
        return True, _ms(t0), f"IMAP répond ({welcome})" + (" — authentifié" if cfg["username"] else "")
    except Exception as e:
        return False, None, f"IMAP : {_err(e)}"


async def pop(host, cfg, timeout):
    t0 = time.perf_counter()

    def run():
        ctx = _tls_context(cfg["verify_tls"])
        if cfg["security"] == "ssl":
            p = poplib.POP3_SSL(host, int(cfg["port"]), context=ctx, timeout=timeout)
        else:
            p = poplib.POP3(host, int(cfg["port"]), timeout=timeout)
            if cfg["security"] == "starttls":
                p.stls(context=ctx)
        try:
            if cfg["username"]:
                p.user(cfg["username"])
                p.pass_(cfg["password"] or "")
            return p.getwelcome().decode(errors="replace")[:80]
        finally:
            try:
                p.quit()
            except Exception:
                pass
    try:
        welcome = await _thread(run, timeout)
        return True, _ms(t0), f"POP3 répond ({welcome})" + (" — authentifié" if cfg["username"] else "")
    except Exception as e:
        return False, None, f"POP3 : {_err(e)}"


PROBES = {"mysql": mysql, "mssql": mssql, "mongodb": mongodb, "postgres": postgres, "redis": redis,
          "mqtt": mqtt, "ntp": ntp, "smtp": smtp, "imap": imap, "pop": pop}
LABELS = {"mysql": "MariaDB / MySQL", "mssql": "SQL Server", "mongodb": "MongoDB", "postgres": "PostgreSQL",
          "redis": "Redis", "mqtt": "MQTT", "ntp": "NTP", "smtp": "SMTP", "imap": "IMAP", "pop": "POP3"}


async def run(mtype: str, host: str, cfg: dict, timeout: float):
    """Exécute une sonde. Une réponse malformée (ou un cas imprévu) donne un message clair au lieu
    d'une « erreur interne »."""
    _PROBE.set((mtype, host, json.dumps(cfg, sort_keys=True, default=str)))
    try:
        return await PROBES[mtype](host, cfg, timeout)
    except asyncio.CancelledError:
        raise
    except NoSlot:
        return None, None, "Vérification impossible : trop de sondes bloquées en cours"
    except Exception as e:
        return False, None, f"{LABELS[mtype]} : réponse inattendue ({_err(e)})"
