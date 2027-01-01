"""Moteur de surveillance, vérifications et lecture d'API : python tests/test_engine.py

Chaque test correspond à un point corrigé dans la 0.30.2 ou la 0.30.3. Base temporaire, serveurs locaux (127.0.0.x) :
aucune donnée réelle n'est utilisée et rien n'est envoyé sur le réseau."""
import asyncio
import base64
import datetime
import gzip
import ipaddress
import json
import os
import ssl
import sys
import tempfile
import threading
import time
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import httpx

TMP = tempfile.TemporaryDirectory()
os.environ["WAKEMYLAN_DATA_DIR"] = TMP.name
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app import access, api, checks, i18n, maintenance, monitors, notify, omada, opnsense, probes, wol     # noqa: E402
from app.db import db                                                      # noqa: E402
from app.discovery import discovery                                        # noqa: E402
from app.events import hub                                                 # noqa: E402
from app.monitors import DOWN, PARTIAL, PENDING, UNKNOWN, UP, runner       # noqa: E402
from app.omada import OmadaClient, OmadaError                              # noqa: E402

failures = []
sent: list[tuple[str, str]] = []
packets: list[str] = []                       # réveils « envoyés » (rien ne part sur le réseau)
real_dispatch = notify.dispatch
notify.dispatch = lambda event, title, *a, **k: sent.append((event, title))
wol.send_wol_udp = lambda mac, targets: packets.append(mac) or ["test"]
discovery.engine.send_wol_frame = lambda mac: False


def check(label, ok, detail=""):
    print("  ok    " if ok else "  ÉCHEC ", label, "" if ok else detail)
    if not ok:
        failures.append(label)


async def row(mid):
    return await db.one("SELECT * FROM monitors WHERE id=?", (mid,))


async def new(name, **kw) -> dict:
    return await row(await db.insert("monitors", {
        "name": name, "type": "ping", "target": "192.0.2.10", "interval": 60, "retries": 0, "timeout": 5, "enabled": 1,
        "created_at": time.time(), **kw}))


async def beat(m, ok, msg="test"):
    await runner._process(m, ok, None, msg)
    return (await row(m["id"]))["status"]


def events():
    out = [e for e, _ in sent]
    sent.clear()
    return out


# ----------------------------------------------------------------------------------------- alertes
async def alert_tests():
    print("Alertes et essais en cours")
    m = await new("Service", retries=1)
    await beat(m, True)
    await beat(m, "partial")
    check("partiel annoncé", events() == ["monitor_down"])
    st = await beat(m, False)
    check("nouvel essai : rien n'est annoncé", st == PENDING and not events(), st)
    await beat(m, "partial")
    check("de nouveau partiel : alerte non répétée", not events())
    await beat(m, False)
    await beat(m, True)
    check("rétabli après un essai en cours : annoncé", events() == ["monitor_up"])

    m = await new("Nombre d'essais")
    await beat(m, True)
    await beat(m, False)
    check("panne annoncée", events() == ["monitor_down"])
    more = {**m, "retries": 5}
    st = await beat(more, False)
    check("essais augmentés pendant la panne : en attente, sans alerte", st == PENDING and not events(), st)
    runner.state.clear()                       # redémarrage pendant l'essai
    st = await beat(more, True)
    check("le retour en ligne est annoncé, même après un redémarrage", st == UP and events() == ["monitor_up"], st)
    await beat(m, True)
    check("une seule fois", not events())
    m = await new("Nouveau", retries=1)
    await beat(m, False)
    await beat(m, False)
    check("panne dès le premier résultat : annoncée une fois", events() == ["monitor_down"])

    print("Messages venus du serveur surveillé")
    await beat(m, False, "a/" * 50_000 + "\ud800")
    msg = (await row(m["id"]))["last_msg"]
    check("message borné et enregistrable", len(msg) <= monitors.MAX_MSG and msg.startswith("a/a/"), len(msg))
    t0 = time.perf_counter()
    i18n.tx("Code inattendu : 500 " + "a/" * 40_000, "en")
    check("texte démesuré : la traduction ne bloque pas", time.perf_counter() - t0 < 0.5, time.perf_counter() - t0)


# ----------------------------------------------------------------------------------------- groupes
async def group_tests():
    print("Groupes")
    g = await new("Groupe", type="group", target=None)
    a = await new("Membre A", parent_id=g["id"], group_required=1)
    p = await new("Battement quotidien", type="push", parent_id=g["id"], group_required=1)
    await beat(a, True)
    state, msg = await monitors.evaluate_group(g)
    check("un Push HTTP jamais reçu ne bloque pas le groupe, il est cité", state == "up" and p["name"] in msg, (state, msg))
    await beat(a, False)
    check("la panne d'un autre membre est vue", (await monitors.evaluate_group(g))[0] == "down")
    await beat(a, True)
    b = await new("Membre muet", type="omada", target="00:00:5e:00:53:01", parent_id=g["id"], group_required=1)
    check("autre membre sans résultat : attendu", (await monitors.evaluate_group(g))[0] == "wait")

    async def no_sleep(mid, s):
        pass
    orig, runner._sleep = runner._sleep, no_sleep
    await runner._iteration(g["id"])
    check("pendant un temps limité", (await row(g["id"]))["status"] == UNKNOWN and g["id"] in runner.waits)
    runner.waits[g["id"]] -= monitors.GROUP_WAIT + 1
    await runner._iteration(g["id"])
    r = await row(g["id"])
    check("puis le groupe est évalué sans lui, et le dit", r["status"] == UP and b["name"] in r["last_msg"], dict(r))
    await db.run("UPDATE monitors SET status=-1 WHERE id=?", (a["id"],))
    await runner._iteration(g["id"])
    r = await row(g["id"])
    check("aucun membre n'a de résultat : état inconnu", r["status"] == UNKNOWN and "premier résultat" in r["last_msg"], dict(r))
    runner._sleep = orig
    events()


# ----------------------------------------------------------------------------------------- base non inscriptible
async def database_tests():
    print("Base non inscriptible (carte SD pleine ou en lecture seule)")
    g = await new("Groupe SD", type="group", target=None)
    m = await new("Serveur", wol_enabled=1, wol_mac="00:00:5e:00:53:07", wol_after=1, wol_cooldown=600, wol_max_attempts=3,
                  parent_id=g["id"], group_required=1)
    await beat(m, True)
    events()
    await db.conn.execute("PRAGMA query_only=ON")
    packets.clear()
    await beat(m, False)
    got = events()
    check("la panne est annoncée quand même", got.count("monitor_down") == 1 and "wol" in got, got)
    check("la machine est réveillée", len(packets) == 1, packets)
    await beat(m, False)
    check("ni alerte ni réveil répétés à la vérification suivante", not events() and len(packets) == 1, packets)
    full = await api._monitor_full(m["id"])
    check("l'interface montre l'état réel", full["status"] == DOWN and (await row(m["id"]))["status"] == UP, full["status"])
    check("le groupe aussi", (await monitors.evaluate_group(g))[0] == "down")
    check("nouvel essai d'une alerte encore vraie : envoyé", not await notify._outdated("monitor_down", m["id"]))
    runner._db_failing -= monitors.DB_ALERT_AFTER + 1
    await beat(m, False)
    await beat(m, False)
    check("problème d'enregistrement signalé, une fois", events() == ["monitor_down"])

    calls = []

    async def fake_send(*a):
        calls.append(a)
    orig, notify.send = notify.send, fake_send
    await notify._send_retry({"id": 1, "name": "x", "type": "ntfy", "config": "{}"}, "t", "m", "normal", "wol", None)
    notify.send = orig
    check("notification envoyée une seule fois", len(calls) == 1, len(calls))

    await db.conn.execute("PRAGMA query_only=OFF")
    st = await beat(m, True)
    check("retour à la normale : état enregistré, annoncé", st == UP and not runner.unsaved
          and sorted(events()) == ["monitor_up", "monitor_up"], st)


# ----------------------------------------------------------------------------------------- adresses (DHCP)
async def address_tests():
    print("Changement d'adresse (DHCP)")
    mac, now = "02:00:5e:20:00:01", time.time()
    await discovery._upsert(mac, "127.0.0.4", now - 200)
    d = await db.one("SELECT * FROM devices WHERE mac=?", (mac,))
    ip = lambda: db.one("SELECT ip FROM devices WHERE id=?", (d["id"],))
    await discovery._upsert(mac, "127.0.0.4", now - 130)
    await discovery._upsert(mac, "127.0.0.3", now - 5)            # nouvelle adresse, vue au balayage suivant
    check("adresse gardée tant que le balayage n'est pas fini", (await ip())["ip"] == "127.0.0.4")
    await discovery._moved_addresses(now - 10)
    check("ancienne adresse muette au balayage : la nouvelle est prise", (await ip())["ip"] == "127.0.0.3", await ip())
    check("changement noté dans l'historique", await db.one(
        "SELECT 1 FROM device_events WHERE device_id=? AND type='ip_change'", (d["id"],)) is not None)

    print("Adresse virtuelle (keepalived, alias)")
    mac2 = "02:00:5e:20:00:02"
    await discovery._upsert(mac2, "127.0.0.5", now - 300)
    v = await db.one("SELECT id FROM devices WHERE mac=?", (mac2,))
    for t in range(-290, 0, 10):                                  # seconde adresse entendue très souvent
        await discovery._upsert(mac2, "127.0.0.6", now + t)
        await discovery._upsert(mac2, "127.0.0.5", now + t + 1)
    await discovery._moved_addresses(now - 10)
    r = await db.one("SELECT d.ip, (SELECT last_seen FROM device_ips WHERE device_id=d.id AND ip='127.0.0.5') AS seen "
                     "FROM devices d WHERE id=?", (v["id"],))
    check("les deux adresses répondent : la principale ne change pas", r["ip"] == "127.0.0.5" and r["seen"] > now - 45, dict(r))

    print("Adresse reprise par une autre machine")
    srv = await asyncio.start_server(lambda r, w: w.close(), "127.0.0.3", 0)
    port = srv.sockets[0].getsockname()[1]
    m = await new("Port", type="tcp", target=None, device_id=d["id"], config=json.dumps({"port": port}))
    check("machine présente : port vérifié", (await monitors.run_check(m))[0] is True)
    await db.run("UPDATE devices SET online=0, last_seen=? WHERE id=?", (now - 900, d["id"]))
    check("machine éteinte, adresse libre : vérifiée normalement", (await monitors.run_check(m))[0] is True)
    await db.run("UPDATE devices SET ip='127.0.0.3', online=1, last_seen=?, hostname='autre' WHERE id=?", (now, v["id"]))
    ok, _, msg = await monitors.run_check(m)
    check("adresse donnée à une autre machine : la panne n'est plus masquée", ok is False and mac2 in msg, (ok, msg))
    await db.run("UPDATE devices SET hostname=? WHERE id IN (?, ?)", ("pi.example", d["id"], v["id"]))
    check("même nom d'hôte (bond, deux MAC) : même machine", (await monitors.run_check(m))[0] is True)
    srv.close()


# ----------------------------------------------------------------------------------------- HTTP
BOMB = gzip.compress(bytes(40_000_000))                       # 40 Mo de zéros en 40 Ko
BOMB3 = gzip.compress(gzip.compress(bytes(30_000_000)))


class Site(BaseHTTPRequestHandler):
    seen: list = []
    stream = port = 0
    protocol_version = "HTTP/1.1"                                 # connexion gardée ouverte entre deux requêtes

    def log_message(self, *a):
        pass

    def answer(self, code=200, body=b"", **headers):
        self.send_response(code)
        for k, v in {"Content-Length": str(len(body)), **{k.replace("_", "-"): v for k, v in headers.items()}}.items():
            self.send_header(k, v)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def handle_any(self):
        Site.seen.append((self.command, self.headers["Host"].split(":")[0], self.path, self.client_address[1]))
        other = f"http://127.0.0.2:{Site.port}/arrivee"
        page = "bonjour déjà vu".encode()
        match self.path:
            case "/arrivee": self.answer(200, page)
            case "/redir": self.answer(302, b"x", Location="/arrivee")
            case "/ailleurs": self.answer(307, b"", Location=other)
            case "/boucle": self.answer(302, b"", Location="/boucle")
            case "/latin": self.answer(200, "déjà vu".encode("latin-1"), Content_Type="text/html; charset=iso-8859-1")
            case "/gzip": self.answer(200, gzip.compress(page), Content_Encoding="gzip")
            case "/bombe": self.answer(200, BOMB, Content_Encoding="gzip")
            case "/bombe3": self.answer(302, BOMB3, Content_Encoding="gzip, gzip", Location="/arrivee")
            case "/punycode": self.answer(200, b"a" * 200_000 + b" bonjour", Content_Type="text/html; charset=punycode")
            case "/hex": self.answer(200, page, Content_Type="text/html; charset=hex")
            case "/longue":                                       # redirection au contenu sans fin
                self.send_response(302)
                self.send_header("Location", "/arrivee")
                self.send_header("Connection", "close")
                self.end_headers()
                try:
                    while True:
                        self.wfile.write(bytes(65536))
                        Site.stream += 65536
                except OSError:
                    pass
            case _: self.answer(404)
    do_GET = do_POST = do_HEAD = handle_any


async def http_tests():
    print("Vérification HTTP")
    import tracemalloc
    first = ThreadingHTTPServer(("127.0.0.1", 0), Site)
    Site.port = first.server_address[1]
    second = ThreadingHTTPServer(("127.0.0.2", Site.port), Site)
    for s in (first, second):
        threading.Thread(target=s.serve_forever, daemon=True).start()

    async def get(path, **cfg):
        Site.seen.clear()
        return await checks.check_http(f"http://127.0.0.1:{Site.port}{path}", checks.clean_config("http", cfg), 3)

    r = await get("/redir", keyword="bonjour")
    check("redirection suivie, mot-clé trouvé", r[0] is True and len(Site.seen) == 2, r)
    check("sur la même connexion", len({port for *_, port in Site.seen}) == 1, Site.seen)
    r = await get("/redir", follow_redirects=False, expected_status="302")
    check("redirection non suivie si l'option est coupée", r[0] is True and len(Site.seen) == 1, r)
    r = await get("/boucle")
    check("boucle de redirections : arrêtée", r[0] is False and "Trop de redirections" in r[2], r)
    check("page en latin-1", (await get("/latin", keyword="déjà"))[0] is True)
    check("page compressée malgré la demande", (await get("/gzip", keyword="déjà"))[0] is True)
    check("méthode HEAD", (await get("/redir", method="HEAD"))[0] is True)
    r = await checks.check_http("http://[::1", checks.clean_config("http", {}), 3)
    check("adresse mal écrite : message clair", r[0] is False and "invalide" in r[2], r)

    tracemalloc.start()
    r = await get("/longue")
    check("contenu d'une redirection jamais lu", r[0] is True and Site.stream < 20_000_000, (r, Site.stream))
    check("redirection compressée plusieurs fois : non décompressée", (await get("/bombe3", keyword="bonjour"))[0] is True)
    r = await get("/bombe", keyword="absent")
    peak = tracemalloc.get_traced_memory()[1]
    tracemalloc.stop()
    check("page décompressée : mémoire bornée", r[0] is False and peak < 15_000_000, (r, peak))
    t0 = time.perf_counter()
    r = await get("/punycode", keyword="bonjour")
    check("jeu de caractères piégé : page lue sans blocage", r[0] is True and time.perf_counter() - t0 < 1, (r, time.perf_counter() - t0))
    check("« charset=hex » : page lue quand même", (await get("/hex", keyword="bonjour"))[0] is True)

    r = await get("/ailleurs", method="POST")
    check("envoi POST jamais rejoué vers un autre serveur", r[0] is True
          and [(m, h) for m, h, *_ in Site.seen] == [("POST", "127.0.0.1"), ("GET", "127.0.0.2")], Site.seen)
    orig = checks._is_public
    checks._is_public = lambda ip: str(ip) == "127.0.0.1"          # 127.0.0.1 joue un site d'Internet
    r = await get("/ailleurs")
    checks._is_public = orig
    check("site d'Internet qui renvoie vers le réseau local : refusé", r[0] is False and "réseau local" in r[2]
          and len(Site.seen) == 1, (r, Site.seen))
    check("adresses publiques et privées distinguées", orig("192.0.2.1") is False and orig("1.1.1.1") is True
          and orig("::ffff:192.168.1.1") is False and orig("nas") is None)
    first.shutdown(), second.shutdown()


# ----------------------------------------------------------------------------------------- authentification HTTP
def certificates(authority="autorite"):
    """Autorité personnelle (sans extension d'identifiant, comme beaucoup), serveur et client, en PEM."""
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    now = datetime.datetime.now(datetime.timezone.utc)
    name = lambda n: x509.Name([x509.NameAttribute(x509.NameOID.COMMON_NAME, n)])     # noqa: E731

    def make(cn, issuer=None, issuer_key=None, ca=False):
        key = ec.generate_private_key(ec.SECP256R1())
        cert = (x509.CertificateBuilder().subject_name(name(cn)).issuer_name(issuer or name(cn)).public_key(key.public_key())
                .serial_number(x509.random_serial_number()).not_valid_before(now - datetime.timedelta(days=1))
                .not_valid_after(now + datetime.timedelta(days=2)).add_extension(x509.BasicConstraints(ca, None), True))
        if not ca:
            cert = cert.add_extension(x509.SubjectAlternativeName([x509.IPAddress(ipaddress.ip_address("127.0.0.1"))]), False)
        cert = cert.sign(issuer_key or key, hashes.SHA256())
        return key, cert.public_bytes(serialization.Encoding.PEM).decode(), key.private_bytes(
            serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()).decode()
    ca_key, ca, _ = make(authority, ca=True)
    return ca, make("serveur", name(authority), ca_key)[1:], make("client", name(authority), ca_key)[1:]


class Private(BaseHTTPRequestHandler):
    """Service protégé : /transmission en base HTTP, /api par jeton, /iis en NTLM, /jeton délivre les jetons OAuth2."""
    protocol_version = "HTTP/1.1"
    seen: list = []
    token, life, granted = "T1", 3600, 0
    answer, log_message = Site.answer, Site.log_message

    def handle_any(self):
        auth = self.headers.get("Authorization", "")
        host = self.headers["Host"].split(":")[0]
        body = self.rfile.read(int(self.headers.get("Content-Length") or 0)).decode()
        Private.seen.append((host, self.path, auth, self.client_address[1]))
        basic = "Basic " + base64.b64encode("pi:clé:1".encode()).decode()
        match self.path:
            case "/transmission/web/" if auth == basic: self.answer(200, b"<title>Transmission</title>")
            case "/transmission/web/": self.answer(401, b"refus", WWW_Authenticate='Basic realm="Transmission"')
            case "/": self.answer(301, b"", Location="/transmission/web/")
            case "/dehors": self.answer(302, b"", Location=f"http://127.0.0.2:{Site.port2}/transmission/web/")
            case "/api": self.answer(200 if auth == f"Bearer {Private.token}" else 401, b"prive")
            case "/jeton":
                form = dict(urllib.parse.parse_qsl(body))
                sent = (form.get("client_id"), form.get("client_secret")) if "client_id" in form else tuple(
                    urllib.parse.unquote_plus(x) for x in base64.b64decode(auth[6:]).decode().split(":"))
                if sent != ("sonde", "s:é"):
                    return self.answer(401, b'{"error": "invalid_client"}')
                Private.granted += 1
                Private.form = form
                self.answer(200, json.dumps({"access_token": Private.token, "expires_in": Private.life}).encode())
            case "/panne": self.answer(200, b"<html>")
            case "/iis" | "/iis/": self.ntlm(auth)
            case _: self.answer(404)
    do_GET = do_POST = do_HEAD = handle_any

    def ntlm(self, auth):
        import spnego
        if getattr(self, "known", False):                             # NTLM : la connexion est authentifiée
            return self.answer(200, b"bienvenue")
        if not auth:
            return self.answer(401, b"x" * 9000, WWW_Authenticate="NTLM")
        try:
            if auth.startswith("NTLM TlRMTVNTUAAB"):
                self.ctx = spnego.server(protocol="ntlm")
            token = self.ctx.step(base64.b64decode(auth[5:]))
        except Exception:
            return self.answer(401, b"refus", WWW_Authenticate="NTLM")
        if not self.ctx.complete:
            return self.answer(401, b"defi", WWW_Authenticate="NTLM " + base64.b64encode(token).decode())
        self.known = True
        self.answer(302, b"", Location="/iis/") if self.path == "/iis" else self.answer(200, b"bienvenue")


async def http_auth_tests():
    print("Authentification des sondes HTTP")
    first = ThreadingHTTPServer(("127.0.0.1", 0), Private)
    second = ThreadingHTTPServer(("127.0.0.2", 0), Private)
    Site.port2 = second.server_address[1]
    servers = [first, second]
    base, other = f"http://127.0.0.1:{first.server_address[1]}", f"http://127.0.0.2:{Site.port2}"
    for s in servers:
        s.handle_error = lambda *a: None                             # connexion fermée par la sonde : attendu
        threading.Thread(target=s.serve_forever, daemon=True).start()

    async def get(url, **cfg):
        Private.seen.clear()
        return await checks.check_http(url, checks.clean_config("http", cfg), 3)

    def refused(**cfg):
        try:
            checks.clean_config("http", cfg)
        except ValueError as e:
            return str(e)

    r = await get(base + "/")
    check("Transmission sans identifiant : 401, comme avant", r[0] is False and r[2] == "Code inattendu : 401 Unauthorized (attendu 200-399)", r)
    pi = {"auth": "basic", "username": "pi", "password": "clé:1"}
    r = await get(base + "/", keyword="Transmission", **pi)
    check("base HTTP : page protégée lue après la redirection", r[0] is True and r[2] == "200 OK" and len(Private.seen) == 2, (r, Private.seen))
    r = await get(base + "/", **{**pi, "password": "faux"})
    check("mauvais mot de passe : dit clairement", r[0] is False and r[2] == "Nom d'utilisateur ou mot de passe refusé : 401 Unauthorized", r)
    r = await get(base + "/", **{**pi, "password": "faux"}, expected_status="401")
    check("401 attendu : en ligne", r[0] is True, r)
    r = await get(base + "/dehors", **pi)
    check("autre serveur : identifiants jamais transmis, adresse indiquée", r[0] is False and other in r[2]
          and [x[0] for x in Private.seen] == ["127.0.0.1"], (r, Private.seen))
    r = await get(base + "/dehors")
    check("sans authentification : redirection suivie comme avant", r[0] is False and "401" in r[2] and len(Private.seen) == 2, r)
    r = await get(base + "/", auth="basic", username="pi")
    check("secret absent (import) : rien n'est envoyé, état gardé", r[0] is None and "ressaisir" in r[2] and not Private.seen, r)
    r = await get(base + "/iis", **pi)
    check("méthode non acceptée par le serveur : dite", r[0] is False and "il demande ntlm" in r[2], r)

    r = await get(base + "/api", auth="bearer", password=" Bearer T1\n", keyword="prive")
    check("jeton Bearer (préfixe et retour à la ligne collés avec)", r[0] is True, r)
    r = await get(base + "/api", auth="bearer", password="T9")
    check("jeton refusé", r[0] is False and r[2] == "Jeton refusé : 401 Unauthorized", r)

    app = {"auth": "oauth2", "token_url": other + "/jeton", "username": "sonde", "password": "s:é", "scope": "lire", "audience": "api"}
    r = await get(base + "/api", **app)
    check("OAuth2 : jeton obtenu puis utilisé", r[0] is True and Private.granted == 1, r)
    check("portée et audience transmises", (Private.form["scope"], Private.form["audience"], Private.form["grant_type"])
          == ("lire", "api", "client_credentials"), Private.form)
    check("secret envoyé au seul serveur OAuth2", all(a.startswith("Bearer ") for h, _, a, _ in Private.seen if h == "127.0.0.1"), Private.seen)
    r = await get(base + "/api", **app)
    check("jeton gardé pour la vérification suivante", r[0] is True and Private.granted == 1, (r, Private.granted))
    Private.token = "T2"
    r = await get(base + "/api", **app)
    check("jeton révoqué : un nouveau est demandé, sans fausse panne", r[0] is True and Private.granted == 2, (r, Private.granted))
    r = await get(base + "/api", **{**app, "token_auth": "body"})
    check("secret dans le corps de la requête", r[0] is True and Private.form.get("client_secret") == "s:é", (r, Private.form))
    r = await get(base + "/api", **{**app, "password": "faux"})
    check("client refusé : code d'erreur affiché, page non demandée", r[0] is False
          and r[2] == "Jeton OAuth2 non obtenu : invalid_client (401 Unauthorized)" and len(Private.seen) == 1, r)
    r = await get(base + "/api", **{**app, "token_url": other + "/panne"})
    check("réponse sans jeton", r[0] is False and "réponse inattendue (200 OK)" in r[2], r)
    r = await get(base + "/api", **{**app, "token_url": "http://127.0.0.4:9/jeton"})
    check("serveur OAuth2 arrêté : désigné dans le message", r[0] is False and r[2].startswith("Serveur OAuth2 injoignable — Connexion impossible"), r)
    Private.life, Private.granted = 30, 0
    for _ in range(2):
        await get(base + "/api", **{**app, "scope": "court"})
    check("jeton de courte durée : jamais réutilisé", Private.granted == 2, Private.granted)

    with tempfile.NamedTemporaryFile("w", suffix=".ntlm") as users:
        users.write("LABO:pi:clé:1\nLABO:pi:motdepasse\n"), users.flush()
        os.environ["NTLM_USER_FILE"] = users.name
        win = {"auth": "ntlm", "username": "pi", "password": "motdepasse", "domain": "LABO"}
        r = await get(base + "/iis/", keyword="bienvenue", **win)
        check("NTLM : page lue", r[0] is True and len(Private.seen) == 3, (r, Private.seen))
        check("les trois échanges sur la même connexion", len({p for *_, p in Private.seen}) == 1, Private.seen)
        r = await get(base + "/iis", keyword="bienvenue", **{**win, "username": "LABO\\pi", "domain": ""})
        check("domaine dans le nom, puis redirection", r[0] is True, (r, Private.seen))
        r = await get(base + "/iis/", **{**win, "password": "faux"})
        check("NTLM : mauvais mot de passe", r[0] is False and r[2].startswith("Nom d'utilisateur ou mot de passe refusé"), r)
        del os.environ["NTLM_USER_FILE"]

    ca, (srv_cert, srv_key), (cert, key) = certificates()
    with tempfile.TemporaryDirectory() as d:
        for n, v in (("ca", ca), ("srv", srv_cert + srv_key)):
            Path(d, n).write_text(v)
        for version in (ssl.TLSVersion.TLSv1_3, ssl.TLSVersion.TLSv1_2):
            ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            ctx.maximum_version = version
            ctx.load_cert_chain(Path(d, "srv")), ctx.load_verify_locations(Path(d, "ca"))
            ctx.verify_mode = ssl.CERT_REQUIRED
            tls = ThreadingHTTPServer(("127.0.0.1", 0), Site)
            tls.handle_error = lambda *a: None
            # poignée de main dans le fil de la requête : un client refusé ne bloque pas le serveur
            tls.socket = ctx.wrap_socket(tls.socket, server_side=True, do_handshake_on_connect=False)
            threading.Thread(target=tls.serve_forever, daemon=True).start()
            servers.append(tls)
            url, v = f"https://127.0.0.1:{tls.server_address[1]}/arrivee", version.name
            mine = {"auth": "mtls", "tls_cert": cert, "tls_key": key, "tls_ca": ca}
            r = await get(url, keyword="bonjour", **mine)
            check(f"mTLS ({v}) : certificat client accepté, serveur vérifié par l'autorité donnée", r[0] is True, r)
            r = await get(url, **{**mine, "tls_ca": ""})
            check(f"mTLS ({v}) : sans l'autorité, certificat du serveur refusé", r[0] is False and r[2] == "Certificat TLS invalide", r)
            r = await get(url, verify_tls=False)
            check(f"mTLS ({v}) : sans certificat client, message clair", r[0] is False
                  and ("certificat client demandé" in r[2] or v == "TLSv1_3" and r[2].startswith("Erreur HTTP : ")), r)
            _, _, (cert2, key2) = certificates("inconnue")
            r = await get(url, **{**mine, "tls_cert": cert2, "tls_key": key2})
            check(f"mTLS ({v}) : certificat d'une autre autorité refusé", r[0] is False and (r[2] == "Certificat client refusé par le serveur"
                  or v == "TLSv1_3" and r[2].startswith("Connexion coupée par le serveur : certificat client")), r)
        r = await get(url, **{**mine, "tls_key": key2})
        check("clé d'un autre certificat : signalée", r[0] is False and "ne correspond pas" in r[2], r)
    check("clé privée jamais écrite sur le disque", not [n for n in os.listdir(tempfile.gettempdir()) if "mtls" in n])

    bad = {
        "méthode inconnue": refused(auth="digest"), "base sans nom": refused(auth="basic", password="x"),
        "jeton avec espace": refused(auth="bearer", password="a b"), "jeton accentué": refused(auth="bearer", password="é"),
        "retour à la ligne": refused(auth="basic", username="a\r\nX: 1", password="x"),
        "OAuth2 sans URL": refused(auth="oauth2", username="a"), "OAuth2 ftp": refused(auth="oauth2", username="a", token_url="ftp://x/"),
        "secret dans l'URL du jeton": refused(auth="oauth2", username="a", token_url="https://a:b@x/"),
        "clé dans le certificat": refused(auth="mtls", tls_cert=cert + key), "certificat illisible": refused(auth="mtls", tls_cert="abc"),
        "clé chiffrée": refused(auth="mtls", tls_cert=cert, tls_key="-----BEGIN ENCRYPTED PRIVATE KEY-----"),
    }
    check("réglages incorrects refusés", all(bad.values()), {k: v for k, v in bad.items() if not v})
    cfg = checks.clean_config("http", {"auth": "none", "username": "a", "password": "b", "token_url": "x", "tls_key": "k"})
    check("« Aucune » : anciens secrets effacés", not any(cfg[k] for k in ("username", "password", "token_url", "tls_key")), cfg)
    for s in servers:
        s.shutdown(), s.server_close()


# ----------------------------------------------------------------------------------------- sondes
async def probe_tests():
    print("Fils des sondes")
    release = threading.Event()

    async def fake(host, cfg, timeout):
        try:
            return True, 1.0, await probes._thread(lambda: release.wait(20) and "ok", timeout)
        except Exception as e:
            return False, None, probes._err(e)
    orig, probes.PROBES["smtp"] = probes.PROBES["smtp"], fake
    cfg = {"port": 25}
    r = await probes.run("smtp", "bloque", cfg, 0.05)
    free = probes._SLOTS._value
    check("serveur qui ne finit jamais : délai dépassé", r[0] is False and "délai" in r[2], r)
    for _ in range(20):
        r = await probes.run("smtp", "bloque", cfg, 0.05)
    check("il n'occupe qu'un fil, quel que soit le nombre de vérifications", probes._SLOTS._value == free
          and "toujours bloquée" in r[2], (probes._SLOTS._value, free, r))
    release.set()
    await asyncio.sleep(0.3)
    r = await probes.run("smtp", "bloque", cfg, 1)
    check("fil libéré : la vérification reprend", r[0] is True and not probes._STUCK, r)
    for _ in range(probes._POOL_SIZE):
        await probes._SLOTS.acquire()
    r = await probes.run("smtp", "sain", cfg, 0.1)
    check("plus aucun fil libre : état inconnu, pas une panne", r[0] is None, r)
    for _ in range(probes._POOL_SIZE):
        probes._SLOTS.release()
    probes.PROBES["smtp"] = orig

    import pymongo
    seen, client = {}, pymongo.MongoClient

    def spy(**kw):
        seen.update(kw)
        raise RuntimeError("arrêt du test")
    pymongo.MongoClient = spy
    await probes.run("mongodb", "127.0.0.1", checks.clean_config("mongodb", {"username": "u", "password": "p"}), 4)
    pymongo.MongoClient = client
    check("MongoDB : délai sur chaque lecture", seen.get("socketTimeoutMS") == 4000, seen)


class Broker:
    """Broker MQTT 3.1.1 réduit au nécessaire. topics : sujet -> (message, conservé, délai avant envoi) ; un sujet
    absent n'envoie rien, « interdit » est refusé, « coupe » ferme la connexion."""
    def __init__(self, topics):
        self.topics, self.open, self.subscribed = topics, 0, []

    async def serve(self, reader, writer):
        self.open += 1
        try:
            while True:
                kind = (await reader.readexactly(1))[0] >> 4
                size = shift = 0
                while True:
                    b = (await reader.readexactly(1))[0]
                    size |= (b & 127) << shift
                    shift += 7
                    if b < 128:
                        break
                body = await reader.readexactly(size)
                if kind == 1:                                    # CONNECT -> CONNACK
                    writer.write(b"\x20\x02\x00\x00")
                elif kind == 8:                                  # SUBSCRIBE -> SUBACK, puis message
                    topic = body[4:4 + int.from_bytes(body[2:4], "big")].decode()
                    self.subscribed.append(topic)
                    writer.write(b"\x90\x03" + body[:2] + (b"\x80" if topic == "interdit" else b"\x00"))
                    if topic == "coupe":
                        await writer.drain()
                        return
                    if topic in self.topics:
                        payload, retained, delay = self.topics[topic]
                        await asyncio.sleep(delay)
                        data = len(topic.encode()).to_bytes(2, "big") + topic.encode() + payload
                        n, length = len(data), b""
                        while True:
                            n, b = n >> 7, n & 127
                            length += bytes([b | (128 if n else 0)])
                            if not n:
                                break
                        writer.write(bytes([0x30 | retained]) + length + data)
                elif kind == 14:                                 # DISCONNECT
                    return
                await writer.drain()
        except (asyncio.IncompleteReadError, ConnectionError):
            pass
        finally:
            self.open -= 1
            writer.close()


async def mqtt_tests():
    print("Sonde MQTT")
    doc = json.dumps({"state": "online", "batterie": {"niveau": 21.0, "faible": False}, "capteurs": [{"etat": None}, 7]})
    broker = Broker({
        "etat": (b"online", 1, 0), "direct": (b"online", 0, 0.3), "lent": (b"online", 0, 2.5), "nok": (b"disconnected", 1, 0),
        "json": (doc.encode(), 1, 0), "vide": (b"", 0, 0), "binaire": (b"\xff\xfe\x00online\n\x1b[31m" + b"x" * 300_000, 0, 0),
        "profond": (b"[" * 200_000, 0, 0)})
    server = await asyncio.start_server(broker.serve, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]

    async def ask(topic="", timeout=3, **cfg):
        return await probes.run("mqtt", "127.0.0.1", checks.clean_config("mqtt", {"port": port, "topic": topic, **cfg}), timeout)

    r = await ask()
    check("sans sujet : connexion seulement", r[0] is True and r[2] == "Connecté au broker MQTT" and not broker.subscribed, r)
    old = checks.clean_config("mqtt", {"port": port, "username": "", "password": "", "tls": False, "verify_tls": True})
    r = await probes.run("mqtt", "127.0.0.1", old, 3)
    check("moniteur créé avant cette version : inchangé", r[0] is True and r[2] == "Connecté au broker MQTT", r)
    r = await ask("etat", keyword="online")
    check("mot-clé présent, message conservé signalé", r[0] is True and "conservé par le broker" in r[2] and r[2].endswith("online"), r)
    r = await ask("direct", keyword="online")
    check("message publié pendant la vérification", r[0] is True and r[2].startswith("Message reçu sur « direct »"), r)
    check("temps de réponse : sans l'attente du message", r[1] is not None and r[1] < 250, r)
    r = await ask("etat", keyword="ONLINE")
    check("mot-clé absent : hors ligne, message affiché", r[0] is False and "introuvable : online" in r[2], r)
    r = await ask("nok", keyword="disconnected", keyword_absent=True)
    check("mot-clé interdit présent : hors ligne", r[0] is False and "est présent" in r[2], r)
    r = await ask("etat", keyword="disconnected", keyword_absent=True)
    check("mot-clé interdit absent : en ligne", r[0] is True, r)
    t0 = time.monotonic()
    r = await ask("lent", timeout=1, keyword="online")
    check("aucun message dans le délai : hors ligne", r[0] is False and r[2] == "Aucun message reçu sur « lent » en 1 s"
          and time.monotonic() - t0 < 2.5, (r, time.monotonic() - t0))
    r = await ask("interdit", keyword="online")
    check("abonnement refusé : dit clairement", r[0] is False and "refusé par le broker" in r[2], r)
    r = await ask("coupe", keyword="online")
    check("connexion coupée pendant l'attente : hors ligne", r[0] is False and r[2].startswith("MQTT : "), r)

    async def field(path, expected):
        return await ask("json", check="json", json_path=path, expected=expected)
    good = [("state", "online"), ("$.state", "online"), ("batterie.niveau", "21"), ("batterie.niveau", "21.0"),
            ("batterie.faible", "False"), ("capteurs[0].etat", "null"), ("capteurs[1]", "7"), ("capteurs.1", "7")]
    r = [(*g, x) for g in good for x in [await field(*g)] if x[0] is not True]
    check("champs JSON : texte, nombre, booléen, liste", not r, r)
    bad = [("state", "offline"), ("batterie.niveau", "22"), ("batterie.niveau", "haut"), ("batterie.faible", "0"),
           ("absent", "x"), ("state.x", "x"), ("capteurs[9]", "7"), ("capteurs.x", "7")]
    r = [(*b, x) for b in bad for x in [await field(*b)] if x[0] is not False or "inattendue" in x[2]]
    check("valeur différente ou champ absent : hors ligne", not r, r)
    r = await field("batterie.niveau", "22")
    check("la valeur lue et celle attendue sont affichées", r[2].endswith("batterie.niveau = 21.0 (attendu : 22)"), r)
    r = [await ask(t, check="json", json_path="a", expected="b") for t in ("etat", "vide", "profond")]
    check("message qui n'est pas du JSON : hors ligne", all(x[0] is False and "pas du JSON" in x[2] for x in r), r)
    r = await ask("vide", check="any")
    check("n'importe quel message, même vide", r[0] is True and "(message vide)" in r[2], r)
    r = await ask("binaire", keyword="online")
    check("message binaire et très long : affiché sans risque", r[0] is True and len(r[2]) < monitors.MAX_MSG and r[2].isprintable(), r)
    limit = time.monotonic() + 4                                 # le faux broker finit d'abord d'attendre sur « lent »
    while broker.open and time.monotonic() < limit:
        await asyncio.sleep(0.05)
    check("aucune connexion laissée ouverte", broker.open == 0, broker.open)
    server.close()

    def refused(**cfg):
        try:
            checks.clean_config("mqtt", cfg)
        except ValueError:
            return True
    wrong = [{"topic": "a/#", "check": "any"}, {"topic": "a/+/b", "keyword": "x"}, {"topic": "a"}, {"topic": "a", "keyword": "  "},
             {"topic": "a", "check": "json", "json_path": "x"}, {"topic": "a", "check": "json", "expected": "x"},
             {"topic": "a", "check": "autre", "keyword": "x"}, {"keyword": "x"}, {"check": "json", "expected": "x"}, {"topic": "a" * 501, "check": "any"}]
    check("réglages incomplets ou ambigus refusés", all(refused(**w) for w in wrong), [w for w in wrong if not refused(**w)])
    fine = [{}, {"check": "any"}, {"check": "json", "keyword": "x"}, {"topic": "a", "check": "any"}]
    check("sans sujet ni résultat attendu : accepté", not any(refused(**w) for w in fine), [w for w in fine if refused(**w)])
    texts = [probes._mqtt_verdict(p, r, checks.clean_config("mqtt", {"topic": "a/b", **c}))[1] for r in (True, False) for p, c in (
        (b"xx", {"keyword": "xx"}), (b"xx", {"keyword": "yy"}), (b"xx", {"keyword": "xx", "keyword_absent": True}),
        (b"xx", {"check": "json", "json_path": "k", "expected": "v"}), (b'{"z": 1}', {"check": "json", "json_path": "k", "expected": "v"}),
        (b'{"k": 1}', {"check": "json", "json_path": "k", "expected": "2"}), (b"", {"check": "any"}))]
    texts += ["Aucun message reçu sur « a/b » en 30 s", "Abonnement à « a/b » refusé par le broker : vérifiez les droits du compte"]
    french = ("Message conservé", "Message reçu", "mot-clé", "champ", "attendu", "vide)", "Aucun", "refusé", "n'est pas")
    left = [(lang, x) for lang in ("en", "de", "it", "es") for t in texts for x in [i18n.tx(t, lang)]
            if x == t or any(w in x for w in french)]
    check("messages traduits dans les quatre langues", not left, left[:6])


# ----------------------------------------------------------------------------------------- OPNsense et Omada
def age_omada(c: OmadaClient):
    """Dernières lectures et erreurs gardées par le client Omada : devenues trop vieilles pour resservir."""
    for kept in (c._data, c._errors):
        kept.update({part: (at - 1000, x) for part, (at, x) in kept.items()})


async def firewall_tests():
    print("Réponses imprévues d'OPNsense")
    await db.save_settings({"opnsense_url": "https://192.0.2.1", "opnsense_key": "k", "opnsense_secret": "s"})
    svc, gw = {"rows": [{"id": "unbound", "name": "unbound", "running": 0}]}, {"items": [{"name": "WAN", "status": "none"}]}
    answers = {}

    async def fake_get(http, path):
        a = answers["svc" if "service" in path else "gw"]
        if isinstance(a, Exception):
            raise a
        return a
    orig, opnsense._get = opnsense._get, fake_get

    async def ask(target, s=svc, g=gw):
        answers.update(svc=s, gw=g)
        opnsense.opnsense.reset()
        return (await opnsense.check(target))[0]
    check("réponse normale", await ask("unbound") is False and await ask("gw:WAN") is True)
    empty = [await ask("unbound", s) for s in ({"rows": []}, {"rows": None}, {}, {"status": "failed"}, {"rows": 5})]
    check("liste des services vide ou illisible : état inconnu", empty == [None] * 5, empty)
    err = opnsense.OPNsenseError("HTTP 500")
    check("passerelles en erreur : les services restent surveillés", await ask("unbound", g=err) is False)
    check("et les passerelles sont inconnues", await ask("gw:WAN", g=err) is None and await ask("gw:WAN", g={"items": []}) is None)
    check("passerelle retirée du pare-feu : signalée", await ask("gw:AUTRE") is False)
    opnsense._get = orig
    await db.save_settings({"opnsense_url": "https://192.0.2.1:abc"})
    opnsense.opnsense.reset()
    check("adresse mal écrite : état inconnu", (await opnsense.check("unbound"))[0] is None)

    print("Pairs WireGuard et mises à jour du pare-feu")
    await db.save_settings({"opnsense_url": "https://192.0.2.1"})
    now, calls, replies = time.time(), [], {}

    async def fake_paths(http, path):
        calls.append(path)
        a = next((v for k, v in replies.items() if k in path), svc if "core/service" in path else gw)
        if isinstance(a, Exception):
            raise a
        return a
    opnsense._get = fake_paths

    async def look(target, cfg=None, **kw):
        replies.clear()
        replies.update({{"wg": "wireguard", "info": "system_information", "old": "systemInformation", "core": "core/service"}[k]: v
                        for k, v in kw.items()})
        opnsense.opnsense.reset()
        return (await opnsense.check(target, cfg))[0]
    peer = lambda name, **kw: {"type": "peer", "ifname": "Maison", "if": "wg0", "name": name, "public-key": "CLE" + name, **kw}
    tunnel = {"type": "interface", "ifname": "Maison", "if": "wg0", "name": "Maison"}
    wg = lambda *rows: {"rows": [tunnel, *rows]}
    got = [await look("wg:Maison/tel", wg=wg(peer("tel", **{"latest-handshake-age": a}))) for a in (20, 299, 400, None)]
    check("pair connecté si dernier échange de moins de 5 min", got == [True, True, False, False], got)
    got = [await look("wg:Maison/tel", {"max_age": 60}, wg=wg(peer("tel", **{"latest-handshake-age": a}))) for a in (400, 4000)]
    check("délai propre au moniteur respecté", got == [True, False], got)
    got = [await look("wg:Maison/tel", wg=wg(peer("tel", **{"latest-handshake": h}))) for h in (int(now) - 30, int(now) - 900, 0)]
    check("OPNsense avant la 25.7 : âge calculé d'après l'heure de l'échange", got == [True, False, False], got)
    check("pair retiré du pare-feu : signalé", await look("wg:Maison/tel", wg=wg(peer("pc"))) is False)
    check("WireGuard arrêté : pairs déconnectés", await look("wg:Maison/tel", wg={"rows": []}) is False)
    check("service interne du pare-feu muet : état inconnu", await look("wg:Maison/tel", wg={"rows": []}, core={"rows": []}) is None)
    got = [await look("wg:Maison/tel", wg=x) for x in ({}, {"rows": 5}, err, opnsense.OPNsenseError("HTTP 404", 404))]
    check("pairs illisibles : état inconnu", got == [None] * 4, got)
    replies.update(wireguard=wg(peer("tel", **{"public-key": "AAAAAAAAAA"}), peer("tel", **{"public-key": "BBBBBBBBBB"}), peer("")))
    opnsense.opnsense.reset()
    ids = [x["id"] for x in (await opnsense.targets())["peers"]]
    check("pairs de même nom ou sans nom : distingués", ids == ["wg:Maison/#CLE", "wg:Maison/tel#AAAAAAAA", "wg:Maison/tel#BBBBBBBB"], ids)

    info = lambda text, version="OPNsense 26.7.11-amd64": {"name": "fw", "versions": [version, "FreeBSD"], "updates": text}
    got = [await look("fw:updates", info=info(x)) for x in (
        "Click to view pending updates.", "Cliquer pour voir les mises à jour en attente.", "Click to check for updates.",
        "Klicke, um nach Aktualisierungen zu suchen.", "Autre phrase", "")]
    check("mise à jour en attente : signalée sans être une panne", got == ["partial", "partial", True, True, None, None], got)
    got = [await look("fw:updates", info=x) for x in (info("Click to check for updates.", " -"), {"updates": "Click to check for updates."}, err)]
    check("réponse incomplète : jamais « à jour »", got == [None] * 3, got)
    no = opnsense.OPNsenseError("accès refusé", 403)
    check("OPNsense avant la 25.7 : autre adresse essayée",
          await look("fw:updates", info=no, old=info("Click to check for updates.")) is True)
    calls.clear()
    opnsense.opnsense._data.clear()
    await opnsense.check("fw:updates")
    check("puis retenue", calls == [opnsense.INFO_PATHS[1]], calls)
    check("droit manquant : signalé", await look("fw:updates", info=no, old=no) is False)
    check("droit « Firmware » jamais utilisé", not any("firmware" in c for c in calls), calls)
    st = opnsense.opnsense.last_error
    check("droit facultatif manquant : l'intégration n'est pas en erreur", st is None, st)

    await look("wg:Maison/tel", wg=opnsense.OPNsenseError("HTTP 404", 404))
    check("WireGuard absent du pare-feu : l'intégration n'est pas en erreur", opnsense.opnsense.last_error is None)
    await look("wg:Maison/tel", wg=opnsense.OPNsenseError("pare-feu injoignable"))
    st = opnsense.opnsense.last_error
    await opnsense.check("unbound")
    check("pare-feu injoignable : en erreur, jusqu'à la prochaine lecture réussie",
          st == "pare-feu injoignable" and opnsense.opnsense.last_error is None, (st, opnsense.opnsense.last_error))

    print("Lectures d'API partagées")
    replies.clear()
    opnsense.opnsense.reset()
    calls.clear()
    await opnsense.check("unbound", None, 60)
    opnsense.opnsense._data["core"] = (opnsense.opnsense._data["core"][0] - 40, opnsense.opnsense._data["core"][1])
    await opnsense.check("gw:WAN", None, 60)
    n = len(calls)
    await opnsense.check("unbound", None, 15)
    check("lecture de 40 s : reprise à 180 s d'intervalle, refaite à 45 s", (n, len(calls)) == (2, 4), (n, len(calls)))
    got = [monitors.shared_age({"interval": i}) for i in (10, 60, 180, 3600)]
    check("deux essais d'un moniteur ne voient jamais la même lecture", got[1:] == [20, 60, 60] and got[0] < 10, got)
    opnsense._get = orig

    print("Moniteur des mises à jour")
    sent.clear()
    group = await new("Pare-feu", type="group", target=None)
    m = await new("Mises à jour", type="opnsense", target="fw:updates", parent_id=group["id"], group_required=1)
    await beat(m, True)
    await beat(m, "partial")
    await beat(m, "partial")
    titles = [t for _, t in sent]
    check("annoncée une seule fois, avec les bons mots", len(titles) == 1 and "mise à jour disponible" in titles[0], titles)
    state = (await monitors.evaluate_group(group))[0]
    check("le groupe n'est pas dégradé", state == "up", state)
    since = await api._state_since(m["id"])
    first = (await db.one("SELECT MIN(ts) AS ts FROM heartbeats WHERE monitor_id=? AND status=?", (m["id"], PARTIAL)))["ts"]
    check("durée comptée depuis la nouvelle version", since == {"state_since": first, "state_since_min": False}, since)
    page = await db.insert("status_pages", {"title": "Page", "token": "jeton", "enabled": 1, "period_days": 90,
                                            "created_at": time.time()})
    await db.run("INSERT INTO status_page_monitors(page_id, monitor_id, position) VALUES(?, ?, 0)", (page, m["id"]))
    pub = await api._public_status("jeton")
    check("page publique : pare-feu pas à jour non divulgué",
          pub["overall"] == "up" and pub["monitors"][0]["status"] == 1, (pub["overall"], pub["monitors"][0]["status"]))
    sent.clear()
    await beat(m, True)
    titles = [t for _, t in sent]
    check("pare-feu mis à jour : annoncé", len(titles) == 1 and "à jour" in titles[0] and "🟢" in titles[0], titles)
    events()

    print("Réponses imprévues d'Omada")
    c, lists = OmadaClient(), []

    async def fake_fetch(cfg, part):
        a = lists.pop(0)
        if isinstance(a, Exception):
            raise a
        return {str(i): {"_online": i < a} for i in range(5)}
    c._fetch = fake_fetch

    async def read(a):
        lists.append(a)
        age_omada(c)
        try:
            return sum(x["_online"] for x in (await c.clients()).values())
        except OmadaError:
            return None
    got = [await read(4), await read(0), await read(0)]
    check("plus aucun client d'un coup : état inconnu", got == [4, None, None], got)
    c._empty_since["clients"] -= 1000
    check("confirmé après quelques minutes : cru", await read(0) == 0)
    got = [await read(1), await read(0)]
    check("un seul client qui part : cru tout de suite", got == [1, 0], got)
    check("réponse imprévue : état inconnu, pas une erreur interne", await read(TypeError("x")) is None)
    c.reset()
    check("réglages modifiés pendant une lecture : son jeton est gardé", c._key is None and hasattr(c, "_token"))


# ----------------------------------------------------------------------------------------- historique, API
async def api_tests():
    print("Changements d'état")
    m = await new("Unbound", type="opnsense", target="unbound")
    now = time.time()
    t0 = now - 20 * 86400
    # une mesure par minute pendant 20 jours : un arrêt d'une minute, puis deux de 2 min à 20 min d'intervalle
    down = {5000: 1, 9000: 2, 9020: 2}
    beats, n = [], int((now - t0) / 60)
    bad = {i + k for i, length in down.items() for k in range(length)}
    beats = [(m["id"], t0 + i * 60, 0 if i in bad else 1, "arrêté" if i in bad else "ok") for i in range(n) if not 15000 <= i < 15060]
    async with db.transaction():
        await db.conn.executemany("INSERT INTO heartbeats(monitor_id, ts, status, msg) VALUES(?,?,?,?)", beats)
    t = time.perf_counter()
    r = await api.monitor_states(m["id"], 720, access.ALL)
    took = time.perf_counter() - t
    stops = [p for p in r["periods"] if p["status"] == 0]
    check("arrêts d'une et deux minutes : heures et durées exactes sur 30 jours",
          [round(p["end"] - p["start"]) for p in stops] == [60, 120, 120]
          and abs(stops[0]["start"] - (t0 + 5000 * 60)) < 1 and stops[0]["msg"] == "arrêté", stops)
    hole = [p for p in r["periods"] if p["status"] is None]
    check("une heure sans mesure : pas de données", len(hole) == 1 and 3300 < hole[0]["end"] - hole[0]["start"] < 3601, hole)
    check("dernière période en cours", r["periods"][-1]["end"] is None and r["last"] == beats[-1][1] and not r["more"], r["periods"][-1])
    check("lecture rapide", took < 1, took)
    r = await api.monitor_states(m["id"], 24, access.ALL)
    check("état déjà en place au début de la période", len(r["periods"]) == 1 and r["periods"][0]["cut"], r)
    check("moniteur sans mesure", (await api.monitor_states((await new("Vide"))["id"], 24, access.ALL))["periods"] == [])

    print("Événements")
    published = []
    orig = hub.publish

    async def spy(kind, data, *a):
        published.append((kind, data))
    hub.publish = spy
    p = await new("Push", type="push", push_token="ancien")
    await api.regenerate_push_token(p["id"], access.ALL, {"username": "admin"})
    hub.publish = orig
    check("nouveau lien Push : transmis aux pages ouvertes", [k for k, d in published] == ["monitor"]
          and published[0][1]["push_token"] not in (None, "ancien"), published)

    print("Moniteur supprimé")
    old = await new("Ancien serveur")
    mt = await db.insert("maintenances", {"title": "Travaux", "kind": "daily", "start_time": "00:00", "end_time": "00:00",
                                          "active": 1, "all_monitors": 0, "created_at": time.time()})
    await db.run("INSERT INTO maintenance_monitors(maintenance_id, monitor_id) VALUES(?, ?)", (mt, old["id"]))
    maintenance.invalidate()
    check("maintenance en cours", await maintenance.current_for(old["id"]) is not None)
    await api.delete_monitor(old["id"], access.ALL)
    fresh = await new("Nouveau serveur")
    check("sa maintenance ne passe pas au moniteur suivant", fresh["id"] == old["id"]
          and await maintenance.current_for(fresh["id"]) is None, (old["id"], fresh["id"]))


# ----------------------------------------------------------------------------------------- 0.30.3
async def maintenance_tests():
    print("Maintenance d'un groupe")
    top = await new("Service", type="group", target=None)
    sub = await new("NAS", type="group", target=None, parent_id=top["id"])
    disk = await new("Disque", parent_id=sub["id"], wol_enabled=1, wol_mac="00:00:5e:00:53:01", wol_after=1)
    alone = await new("À part")
    mt = await db.insert("maintenances", {"title": "Disque à changer", "kind": "daily", "start_time": "00:00", "end_time": "00:00",
                                          "active": 1, "all_monitors": 0, "created_at": time.time()})
    await db.run("INSERT INTO maintenance_monitors(maintenance_id, monitor_id) VALUES(?, ?)", (mt, top["id"]))
    maintenance.invalidate()
    on = [bool(await maintenance.current_for(m["id"])) for m in (top, sub, disk, alone)]
    check("elle couvre ses membres, à tous les niveaux, et eux seuls", on == [True, True, True, False], on)
    checked, real, real_sleep = [], monitors.run_check, runner._sleep

    async def down(m):
        checked.append(m["name"])
        return False, None, "éteint"

    async def no_sleep(mid, s):
        return None
    monitors.run_check, runner._sleep = down, no_sleep
    events(), packets.clear()
    try:
        await runner._iteration(disk["id"])
        check("machine éteinte pour les travaux : ni vérification, ni alerte, ni réveil",
              (await row(disk["id"]))["status"] == monitors.MAINTENANCE and not checked and not events() and not packets, (checked, packets))
        body = api.MonitorIn(name="NAS", type="group", members=[], parent_id=None)
        await api.update_monitor(sub["id"], body, access.ALL, {"role": "admin", "username": "a"})
        runner.remove(sub["id"])
        check("sorti du groupe : la maintenance ne le couvre plus", await maintenance.current_for(disk["id"]) is None)
    finally:
        monitors.run_check, runner._sleep = real, real_sleep
    await db.run("DELETE FROM maintenances")
    maintenance.invalidate()

    print("Maintenance d'une journée entière")
    from datetime import datetime
    mt = {"id": 1, "kind": "weekly", "days": {0}, "weekdays": "0", "start_time": "08:00", "end_time": "08:00"}
    monday = datetime(2026, 12, 21, 12, 0)
    start, end = (datetime.fromtimestamp(x) for x in maintenance.next_window(mt, monday))
    check("fenêtre annoncée : de minuit à minuit, comme la réelle", (start.day, start.hour, end.day, end.hour) == (21, 0, 22, 0), (start, end))
    wrong = []
    for h in range(0, 24 * 9):
        now = datetime.fromtimestamp(monday.timestamp() + h * 3600)
        a, b = maintenance.next_window(mt, now)
        if (a <= now.timestamp() < b) != maintenance.window_active(mt, now):
            wrong.append(now)
    check("elles concordent heure par heure sur 9 jours", not wrong, wrong[:3])


async def push_tests():
    print("Push HTTP : délai après une reprise")
    now = time.time()
    m = await new("Tâche", type="push", target=None, interval=100, created_at=now - 9e5, last_push=now - 86400)
    runner.started_mono -= 1e6                       # service démarré depuis longtemps
    waits, real = [], runner._sleep

    async def note(mid, s):
        waits.append(round(s))
    runner._sleep = note
    events()
    try:
        runner.state.pop(m["id"], None)              # comme après une reprise ou un changement de type
        await runner._push_watch(m)
        check("un délai complet avant de compter un échec", waits == [100] and not events() and (await row(m["id"]))["status"] == UNKNOWN, waits)
        runner.state[m["id"]]["since"] -= 101
        await runner._push_watch(m)
        check("délai dépassé : échec compté", (await row(m["id"]))["status"] == DOWN and events() == ["monitor_down"])

        print("Push HTTP : fin d'une maintenance")
        for settled, label in ((UP, "en ligne"), (DOWN, "hors ligne")):
            runner.state.clear()
            waits.clear()
            m = await new("Tâche", type="push", target=None, interval=100, created_at=now - 9e5, last_push=now - 9e4, status=settled)
            await runner._maintenance_beat(m, {"title": "Travaux"})
            await runner._push_watch(await row(m["id"]))
            status = (await row(m["id"]))["status"]
            await runner._push_watch(await row(m["id"]))
            check(f"état d'avant ({label}) retrouvé, sans alerte ni échec immédiat", status == settled and waits == [100] and not events(), (status, waits))
        await runner.push_received(await row(m["id"]), True, None, "ok")
        check("machine en panne avant la maintenance : son retour est annoncé", events() == ["monitor_up"])
    finally:
        runner._sleep = real
        runner.started_mono += 1e6


async def wake_tests():
    print("Réveil alors que le serveur n'a pas de réseau")
    m = await new("NAS", wol_enabled=1, wol_mac="00:00:5e:00:53:02", wol_after=1, wol_cooldown=30, wol_max_attempts=2)
    packets.clear()
    real, wol.send_wol_udp = wol.send_wol_udp, lambda mac, targets: []
    for _ in range(5):
        await runner._process(m, False, None, "Pas de réponse")
    r = await row(m["id"])
    logs = await db.all("SELECT * FROM wol_log WHERE monitor_id=?", (m["id"],))
    check("aucun essai compté, ni noté, ni annoncé", runner.state[m["id"]]["wol_attempts"] == 0 and not logs and events() == ["monitor_down"], logs)
    check("… et le message le dit", "aucune interface réseau" in r["last_msg"], r["last_msg"])
    wol.send_wol_udp = real
    await runner._process(m, False, None, "Pas de réponse")
    check("réseau revenu : la machine est réveillée", packets == ["00:00:5e:00:53:02"] and runner.state[m["id"]]["wol_attempts"] == 1, packets)
    events()
    st = runner.state[m["id"]]
    st["wol_ts"] = 0
    await db.run("UPDATE wol_log SET ts=ts-100 WHERE monitor_id=?", (m["id"],))
    await runner._process(m, False, None, "Pas de réponse")
    logs = await db.all("SELECT result, trigger FROM wol_log WHERE monitor_id=? ORDER BY ts", (m["id"],))
    check("deuxième essai : le premier est noté sans effet, pas le nouveau", [r["result"] for r in logs] == [0, None], logs)
    events()


async def alert_loss_tests():
    print("Alerte en cours de nouvel essai")
    m = await new("Serveur")
    await beat(m, False)
    events()
    out = []
    for status, enabled in ((PENDING, 1), (monitors.MAINTENANCE, 1), (DOWN, 1), (PARTIAL, 1)):
        await db.run("UPDATE monitors SET status=?, enabled=? WHERE id=?", (status, enabled, m["id"]))
        out.append(await notify._outdated("monitor_down", m["id"]))
    check("« hors ligne » reste à envoyer pendant un essai ou une maintenance", out == [False] * 4, out)
    await db.run("UPDATE monitors SET enabled=0 WHERE id=?", (m["id"],))
    check("… plus si le moniteur est mis en pause", await notify._outdated("monitor_down", m["id"]))
    await db.run("UPDATE monitors SET enabled=1 WHERE id=?", (m["id"],))
    await beat(m, True)
    check("… ni après le rétablissement, qui reste à annoncer",
          (await notify._outdated("monitor_down", m["id"]), await notify._outdated("monitor_up", m["id"])) == (True, False))
    events()

    print("Vérification annulée pendant l'enregistrement")
    real, lost = db.update, 0
    for n in range(40):
        m = await new(f"Annulé {n}")
        await beat(m, True)
        events()

        async def slow(table, rid, data):
            await real(table, rid, data)
            await asyncio.sleep(0.002)
        db.update = slow
        t = asyncio.create_task(runner._process(m, False, None, "panne"))
        await asyncio.sleep(0.0005 * (n % 12))
        t.cancel()
        await asyncio.gather(t, return_exceptions=True)
        if runner._writing:
            await asyncio.wait(set(runner._writing))
        db.update = real
        if (await row(m["id"]))["status"] == DOWN and events() != ["monitor_down"]:
            lost += 1
    check("un état enregistré a toujours son alerte (40 annulations)", lost == 0, lost)
    m = await new("Supprimé")
    await beat(m, True)
    real_daily = monitors.record_daily

    async def deleted(mid, *a):
        await db.run("DELETE FROM monitors WHERE id=?", (mid,))
        await real_daily(mid, *a)
    monitors.record_daily = deleted
    await runner._process(m, False, None, "panne")
    monitors.record_daily = real_daily
    check("moniteur supprimé pendant sa vérification : ni alerte, ni fausse panne de la base", not events() and runner._db_failing is None)


async def text_tests():
    print("Texte venu du serveur surveillé dans une alerte")
    import httpx
    posted, real = [], httpx.AsyncClient.post

    async def post(self, url, **kw):
        posted.append(kw["json"])
        return httpx.Response(204, request=httpx.Request("POST", url))
    httpx.AsyncClient.post = post
    try:
        evil = "[Voir l'incident](https://evil.example/login) <https://evil.example|ici> *a* & b"
        await notify.send("discord", {"webhook_url": "https://discord.com/api/webhooks/1/x", "username": ""}, "Titre *gras*", evil, "normal", "monitor_down", None)
        await notify.send("webhook", {"url": "http://127.0.0.1:1/", "header_name": "", "header_value": ""}, "Titre", evil, "normal", "monitor_down", None)
    finally:
        httpx.AsyncClient.post = real
    d = posted[0]["embeds"][0]
    check("Discord : aucun lien ni mise en forme", "[Voir" not in d["description"].replace("\\[", "") and "\\<https" in d["description"]
          and d["title"] == "Titre \\*gras\\*", d)
    check("webhook : champ « text » sans lien, « message » inchangé", "&lt;https://evil.example|ici&gt;" in posted[1]["text"]
          and "&amp; b" in posted[1]["text"] and posted[1]["message"] == evil, posted[1])


async def pushover_tests():
    print("Pushover : priorité, durée de vie et titre")
    posted, real = [], httpx.AsyncClient.post

    async def post(self, url, **kw):
        posted.append(kw["data"])
        return httpx.Response(200, json={"status": 1}, request=httpx.Request("POST", url))
    base = {"user_key": "u" * 30, "token": "t" * 30, "device": "", "sound": ""}

    async def out(cfg, priority="high", event="monitor_down", message="délai dépassé"):
        await notify.send("pushover", {**base, **cfg}, "🔴 NAS est hors ligne", message, priority, event, None)
        return posted[-1]
    httpx.AsyncClient.post = post
    try:
        d = await out({})
        check("canal déjà enregistré : rien ne change", d["title"] == "🔴 NAS est hors ligne" and d["message"] == "délai dépassé"
              and d["priority"] == 1 and not {"ttl", "retry", "expire"} & set(d), d)
        got = {k: (await out({"priority": k}))["priority"] for k in notify.PUSHOVER_LEVELS}
        check("priorité choisie, à la place de l'automatique", got == {"lowest": -2, "low": -1, "normal": 0, "high": 1, "emergency": 2}, got)
        d = await out({"priority": "emergency", "ttl": "3600"})
        check("urgence : répétition demandée (obligatoire), sans durée de vie", d["retry"] >= 30 and 0 < d["expire"] <= 10800 and "ttl" not in d, d)
        d = await out({"priority": "emergency", "ttl": "3600"}, "normal", "monitor_up")
        check("urgence : un retour en ligne n'est pas à acquitter", d["priority"] == 0 and "retry" not in d and d["ttl"] == 3600, d)
        check("urgence : essayable avec le bouton de test", (await out({"priority": "emergency"}, "normal", "test"))["priority"] == 2)
        d = await out({"title": "Maison"})
        check("titre choisi : la machine reste nommée dans le message", d["title"] == "Maison" and d["message"] == "🔴 NAS est hors ligne\ndélai dépassé", d)
        check("message limité à 1024 caractères", len((await out({"title": "Maison"}, message="x" * 2000))["message"]) == 1024)
    finally:
        httpx.AsyncClient.post = real
    clean = lambda **kw: notify.clean_config("pushover", {**base, **kw})
    c = clean(priority="low", ttl=7200, title=" Maison ")
    check("réglages enregistrés", (c["priority"], c["ttl"], c["title"]) == ("low", "7200", "Maison"), c)
    check("champs vides : automatique", [clean(priority=None, ttl=v, title="")[k] for v in ("", None, 0) for k in ("priority", "ttl", "title")] == [""] * 9)
    bad = [{"priority": "2"}, {"ttl": "-5"}, {"ttl": "1h"}, {"ttl": 1.5}, {"ttl": 366 * 86400}, {"title": "x" * 251}]
    taken = []
    for kw in bad:
        try:
            clean(**kw)
            taken.append(kw)
        except ValueError:
            pass
    check("valeurs impossibles refusées", not taken, taken)


async def network_tests():
    print("Intervalle de scan plus long que le délai hors ligne")
    await db.save_settings({"scan_interval": 600, "offline_after": 360})
    now = time.time()
    did = await db.insert("devices", {"mac": "00:00:5e:00:53:77", "ip": "192.0.2.77", "online": 1, "first_seen": now, "last_seen": now - 605})
    keep = discovery.engine.__class__.running, discovery.last_scan
    discovery.engine.__class__.running, discovery.last_scan = property(lambda s: True), now - 5
    online = []
    for age in (605, 1300):
        await db.run("UPDATE devices SET last_seen=? WHERE id=?", (now - age, did))
        await discovery._mark_offline()
        online.append((await db.one("SELECT online FROM devices WHERE id=?", (did,)))["online"])
    discovery.engine.__class__.running, discovery.last_scan = keep
    check("un appareil n'est hors ligne qu'après deux balayages manqués", online == [1, 0], online)
    await db.save_settings({"scan_interval": 120, "offline_after": 360})

    print("États d'un équipement Omada")
    def seen(**d):
        return omada.describe_device({**d, "_state": omada._device_state(d)})
    # (status, detailStatus) -> état attendu ; valeurs de la documentation TP-Link
    table = {(1, 14): True, (1, 15): True, (1, 10): True, (1, 11): True, (1, 12): True, (1, 13): True, (0, 0): False, (0, 1): False,
             (3, 30): False, (3, 31): False, (4, 40): False, (2, 20): "partial", (2, 22): "partial", (2, 26): "partial",
             (14, None): True, (None, 14): True, (None, 1): False, (30, None): False, (None, None): None, (9, None): None, (None, 101): None}
    got = {k: seen(status=k[0], detailStatus=k[1])[0] for k in table}
    check("chaque état documenté, et les valeurs imprévues", got == table, {k: (v, table[k]) for k, v in got.items() if v != table[k]})
    check("mesures absurdes ignorées", [seen(status=1, cpuUtil=v, memUtil=v)[1] for v in (None, "7", True, float("nan"), -1, 250)]
          == ["Connecté"] * 6)
    check("borne reliée par Wi-Fi", seen(status=1, detailStatus=15)[1] == "Connecté par Wi-Fi à une autre borne")

    print("Lecture des équipements Omada")
    c, rows, calls = OmadaClient(), [], []

    async def fetch(cfg, part="clients"):
        calls.append(part)
        if isinstance(rows, Exception):
            raise rows
        return {str(i): {"_online": up} for i, up in enumerate(rows)}
    c._fetch = fetch

    async def read(part="devices"):
        age_omada(c)
        try:
            return sum(x["_online"] for x in (await getattr(c, part)()).values())
        except OmadaError as e:
            return str(e)
    rows = [True, True, False]
    check("équipements connectés comptés", await read() == 2)
    rows = [False] * 3
    check("tous déconnectés d'un coup : contrôleur en cours de redémarrage, pas une panne", "redémarrage" in str(await read()))
    c._empty_since["devices"] -= omada.EMPTY_GRACE + 1
    check("mais cru si cela dure", await read() == 0)
    rows = [True]
    await read()
    rows = [False]
    check("un seul équipement : cru tout de suite", await read() == 0)
    rows = [True]
    await read("clients")
    await read()
    rows = httpx.ConnectError("x")
    await read()
    calls.clear()
    try:
        await c.clients()
    except OmadaError:
        pass
    check("contrôleur injoignable : un seul délai d'attente pour les deux listes", calls == [] and "injoignable" in c.last_error, calls)

    print("Application Omada sans droit sur les équipements")
    c, tokens = OmadaClient(), []

    async def answer(method, path, body=None, auth=True):
        if path == "/api/info":
            return {"omadacId": "CID"}
        if "/token" in path:
            tokens.append(1)
            return {"accessToken": "T", "expiresIn": 7200}
        if "/devices" in path:
            err = OmadaError("code -1005 Operation forbidden.")
            err.code = -1005
            raise err
        return {"data": [{"siteId": "S1", "name": "Default"}]} if "/sites?" in path else {"data": [{"mac": "00-00-5E-00-53-01", "active": True}]}
    c._call = answer
    await db.save_settings({"omada_url": "http://192.0.2.9", "omada_client_id": "id", "omada_client_secret": "x"})
    first = await read()
    check("message clair, avec la réponse du contrôleur", "droit manquant" in str(first) and "-1005" in str(first), first)
    check("clients lus quand même", await read("clients") == 1)
    check("intégration pas en erreur pour autant", c.last_error is None, c.last_error)
    await read()
    await read("clients")
    check("jeton gardé : pas un nouveau à chaque refus", len(tokens) == 1, len(tokens))
    await db.save_settings({"omada_url": "", "omada_client_secret": ""})

    print("Liste Omada de plus de 1000 clients")
    for label, total in (("total absent", None), ("total en texte", "2500"), ("total normal", 2500)):
        c, pages = OmadaClient(), []
        c._omadac_id = c._site_id = "x"

        async def call(method, path, body=None):
            page = body["page"]
            pages.append(page)
            n = 1000 if page < 3 else 500 if page == 3 else 0
            return {"data": [{"mac": i} for i in range(n)], **({} if total is None else {"totalRows": total})}
        c._call = call
        rows = await c._pages("/clients", post=True)
        check(f"tous lus ({label})", len(rows) == 2500 and pages == [1, 2, 3], (len(rows), pages))


async def main():
    await db.connect()
    for test in (alert_tests, group_tests, database_tests, address_tests, http_tests, http_auth_tests, probe_tests, mqtt_tests, firewall_tests,
                 api_tests, maintenance_tests, push_tests, wake_tests, alert_loss_tests, text_tests, pushover_tests,
                 network_tests):
        try:
            await test()
        except Exception as e:
            import traceback
            traceback.print_exc()
            check(f"{test.__name__} va au bout", False, repr(e))
    await db.close()


if __name__ == "__main__":
    asyncio.run(main())
    TMP.cleanup()
    print(f"\n{len(failures)} échec(s)" if failures else "\nTous les tests passent")
    sys.stdout.flush()
    os._exit(bool(failures))
