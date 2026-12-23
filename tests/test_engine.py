"""Moteur de surveillance, vérifications et lecture d'API : python tests/test_engine.py

Chaque test correspond à un point corrigé dans la 0.30.2. Base temporaire, serveurs locaux (127.0.0.x) :
aucune donnée réelle n'est utilisée et rien n'est envoyé sur le réseau."""
import asyncio
import gzip
import json
import os
import sys
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

TMP = tempfile.TemporaryDirectory()
os.environ["WAKEMYLAN_DATA_DIR"] = TMP.name
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app import access, api, checks, i18n, maintenance, monitors, notify, opnsense, probes, wol     # noqa: E402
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
    stream = 0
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


# ----------------------------------------------------------------------------------------- OPNsense et Omada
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

    print("Réponses imprévues d'Omada")
    c, lists = OmadaClient(), []

    async def fake_fetch(cfg):
        a = lists.pop(0)
        if isinstance(a, Exception):
            raise a
        return {str(i): {"_online": i < a} for i in range(5)}
    c._fetch = fake_fetch

    async def read(a):
        lists.append(a)
        c._clients_at = c._failed_at = -1000.0
        try:
            return sum(x["_online"] for x in (await c.clients()).values())
        except OmadaError:
            return None
    got = [await read(4), await read(0), await read(0)]
    check("plus aucun client d'un coup : état inconnu", got == [4, None, None], got)
    c._empty_since -= 1000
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


async def main():
    await db.connect()
    for test in (alert_tests, group_tests, database_tests, address_tests, http_tests, probe_tests, firewall_tests, api_tests):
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
