"""Comptes, périmètres, page de statut et Push HTTP : python tests/test_accounts.py

Chaque test correspond à un point corrigé dans la 0.30.3. L'application est appelée directement (pas de port
ouvert), sur une base temporaire : aucune donnée réelle n'est utilisée et rien n'est envoyé sur le réseau."""
import asyncio
import json
import logging
import os
import sys
import tempfile
import time
from pathlib import Path

TMP = tempfile.TemporaryDirectory()
os.environ["WAKEMYLAN_DATA_DIR"] = TMP.name
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import httpx                                                               # noqa: E402

from app import access, api, auth, maintenance, mfa, monitors, notify, wol  # noqa: E402
from app.auth import COOKIE                                                # noqa: E402
from app.db import db                                                      # noqa: E402
from app.discovery import discovery                                        # noqa: E402
from app.events import hub                                                 # noqa: E402
from app.main import app                                                   # noqa: E402

logging.disable(logging.CRITICAL)
failures = []
monitors.runner.reload = lambda *a, **k: None          # aucune surveillance réelle
notify.dispatch = lambda *a, **k: None
sending = {"ok": True}
wol.send_wol_udp = lambda mac, targets: ["essai"] if sending["ok"] else []
discovery.engine.send_wol_frame = lambda mac: False
PW = "motdepasse-1"
MAC = "00:00:5e:00:53:{:02x}".format


def check(label, ok, detail=""):
    print("  ok    " if ok else "  ÉCHEC ", label, "" if ok else detail)
    if not ok:
        failures.append(label)


def client() -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://essai.invalid/api", timeout=30)


async def login(name, password=PW) -> httpx.AsyncClient:
    c = client()
    r = await c.post("/auth/login", json={"username": name, "password": password})
    assert r.status_code == 200, r.text
    return c


async def user(name, role="admin", groups=None) -> int:
    uid = await db.insert("users", {"username": name, "role": role, "all_devices": int(groups is None), "created_at": 1,
                                    "pw_hash": await auth.hash_password(PW)})
    for g in groups or ():
        await db.run("INSERT INTO user_machine_groups(user_id, group_id) VALUES(?, ?)", (uid, g))
    return uid


class Browser:
    """Page ouverte : note les événements temps réel reçus."""
    def __init__(self, uid, role, token=None):
        self.got, self.closed = [], False
        hub.add(self, uid, role, token)

    async def send_text(self, text):
        self.got.append(json.loads(text))

    async def close(self, code=None):
        self.closed = True

    def last(self, kind):
        return next((e["data"] for e in reversed(self.got) if e["type"] == kind), None)


# ------------------------------------------------------------------------------------------ sessions
async def session_tests():
    print("Sessions et mots de passe")
    uid = await user("alice")
    await user("bob")
    a, stolen = await login("alice"), await login("alice")
    page = Browser(uid, "admin", stolen.cookies[COOKIE])
    mine = Browser(uid, "admin", a.cookies[COOKIE])
    r = await a.put(f"/users/{uid}", json={"username": "alice", "role": "admin", "password": "motdepasse-2"})
    check("mot de passe changé depuis la page Utilisateurs", r.status_code == 200, r.text)
    check("les autres sessions sont fermées, pas la sienne",
          ((await stolen.get("/users")).status_code, (await a.get("/users")).status_code) == (401, 200))
    check("… et leur flux temps réel aussi", page.closed and not mine.closed)

    # connexion avec l'ancien mot de passe, en cours pendant le changement
    real = api.check_password

    async def slow(*args):
        ok = await real(*args)
        if ok:
            await db.run("UPDATE users SET pw_hash='autre' WHERE id=?", (uid,))
        return ok
    api.check_password = slow
    r = await client().post("/auth/login", json={"username": "alice", "password": "motdepasse-2"})
    api.check_password = real
    n = (await db.one("SELECT COUNT(*) AS n FROM sessions WHERE user_id=?", (uid,)))["n"]
    check("ancien mot de passe, changé pendant la connexion : aucune session", r.status_code == 401 and COOKIE not in r.cookies and n == 1, (r.status_code, n))

    print("Dernier administrateur")
    left = []
    for _ in range(5):
        await db.run("UPDATE users SET role='admin'")
        ids = {r["username"]: r["id"] for r in await db.all("SELECT id, username FROM users")}
        await db.run("UPDATE users SET pw_hash=(SELECT pw_hash FROM users WHERE username='bob')")
        ca, cb = await login("alice"), await login("bob")
        rs = await asyncio.gather(ca.put(f"/users/{ids['bob']}", json={"role": "viewer"}),
                                  cb.put(f"/users/{ids['alice']}", json={"role": "viewer"}))
        left.append((await db.one("SELECT COUNT(*) AS n FROM users WHERE role='admin'"))["n"])
    check("deux rétrogradations simultanées : il en reste toujours un", min(left) >= 1, left)
    await db.run("UPDATE users SET role='admin'")
    ca, cb = await login("alice"), await login("bob")
    rs = await asyncio.gather(ca.delete(f"/users/{ids['bob']}"), cb.delete(f"/users/{ids['alice']}"))
    left = (await db.one("SELECT COUNT(*) AS n FROM users WHERE role='admin'"))["n"]
    check("deux suppressions simultanées : de même", left == 1 and [r.status_code for r in rs].count(200) == 1, [r.status_code for r in rs])

    print("MFA obligatoire")
    await db.save_settings({"mfa_required_roles": "operator"})
    uid = await user("carole", "operator")
    c = client()
    r = await c.post("/auth/login", json={"username": "carole", "password": PW})
    check("session de configuration : 30 minutes", "Max-Age=1800" in r.headers["set-cookie"], r.headers.get("set-cookie"))
    other = Browser(uid, "operator", "autre-session")
    secret = (await c.post("/auth/mfa/setup")).json()["secret"]
    r = await c.post("/auth/mfa/enable", json={"code": mfa._code_at(secret, int(time.time()) // 30)})
    days = int(db.setting("session_days")) * 86400
    check("après la configuration : durée normale", r.status_code == 200 and f"Max-Age={days}" in r.headers.get("set-cookie", ""),
          (r.status_code, r.headers.get("set-cookie"), r.text))
    check("… et la session reste ouverte", (await c.get("/monitors")).status_code == 200)
    check("… les autres pages du compte sont déconnectées du temps réel", other.closed)
    await db.save_settings({"mfa_required_roles": ""})


# ------------------------------------------------------------------------------------------ périmètres
async def scope_tests():
    print("Compte limité à un groupe de machines")
    g = await db.insert("machine_groups", {"name": "Bureau", "created_at": 1})
    now = time.time()
    dev = lambda n, **kw: db.insert("devices", {"mac": MAC(n), "first_seen": now, **kw})
    mine, noip, other = await dev(1, ip="192.0.2.1", name="PC"), await dev(2, name="Sans adresse"), await dev(9, ip="192.0.2.9", name="Coffre")
    for d in (mine, noip):
        await db.run("INSERT INTO machine_group_members(group_id, device_id) VALUES(?, ?)", (g, d))
    op_id, view_id = await user("limite", "operator", [g]), await user("lecteur", "viewer", [g])
    access.invalidate()
    op, view = await login("limite"), await login("lecteur")
    mon = lambda **kw: {"name": "M", "type": "tcp", "config": {"port": 22}, **kw}

    r = await op.post("/monitors", json=mon(device_id=noip, target="198.51.100.7"))
    row = await db.one("SELECT target, device_id FROM monitors ORDER BY id DESC LIMIT 1")
    check("appareil sans adresse : la cible libre n'est pas acceptée", r.status_code == 200 and row["target"] is None, row)
    r = await op.post("/monitors", json=mon(target="198.51.100.7"))
    check("cible libre seule : refusée", r.status_code == 403, r.text)

    svc = await db.insert("monitors", {"name": "Service", "type": "group", "created_at": now})
    m = await db.insert("monitors", {"name": "PC", "type": "tcp", "config": '{"port": 22}', "device_id": mine, "target": "secours.invalid",
                                     "parent_id": svc, "group_required": 1, "created_at": now, "wol_mac": MAC(9)})
    access.invalidate()
    r = await op.put(f"/monitors/{m}", json=mon(name="PC bureau", device_id=mine, parent_id=None, group_required=False))
    row = await db.one("SELECT * FROM monitors WHERE id=?", (m,))
    check("moniteur modifié : groupe, importance et cible choisis par l'administrateur conservés",
          (r.status_code, row["name"], row["parent_id"], row["group_required"], row["target"]) == (200, "PC bureau", svc, 1, "secours.invalid"), (r.text[:200], row))

    r = await op.patch(f"/devices/{mine}", json={"parent_id": other})
    r2 = await op.patch(f"/devices/{mine}", json={"parent_id": 987654})
    check("branché sur une machine hors périmètre : même réponse que pour une inconnue",
          (r.status_code, r.json()) == (400, r2.json()) and r2.status_code == 400, (r.text, r2.text))
    check("… par la carte aussi", (await op.post("/devices/topology", json={"ids": [mine], "parent_id": other})).status_code == 400)
    await db.run("UPDATE devices SET parent_id=? WHERE id=?", (other, mine))
    r = await op.patch(f"/devices/{mine}", json={"parent_id": other, "notes": "note"})
    check("… mais un branchement inchangé est accepté", r.status_code == 200, r.text)
    r = await op.patch(f"/devices/{noip}", json={"parent_id": mine})
    check("branché sur une de ses machines : accepté", r.status_code == 200, r.text)

    await db.run("UPDATE monitors SET wol_mac=? WHERE id=?", (MAC(9), m))
    secret = await db.insert("monitors", {"name": "Moniteur caché", "type": "ping", "device_id": other, "created_at": now})
    await db.insert("wol_log", {"monitor_id": secret, "mac": MAC(1), "ts": now, "trigger": "essai"})
    access.invalidate()
    for who, c in (("opérateur", op), ("lecteur", view)):
        texts = [(await c.get(u)).text for u in ("/monitors", f"/monitors/{m}", "/wol/log")]
        check(f"{who} limité : ni MAC ni moniteur d'une autre machine", MAC(9) not in texts[0] + texts[1] and "caché" not in texts[2], texts[2])
    page, full = Browser(view_id, "viewer"), Browser(1, "admin")
    all_id = await user("tout", "viewer")
    seen = Browser(all_id, "viewer")
    data = await api._monitor_full(m)
    await hub.publish("monitor", {**data, "push_token": "jeton", "target": "https://a:b@h/"})
    check("temps réel : MAC masquée au compte limité seulement", page.last("monitor")["wol_mac"] is None and seen.last("monitor")["wol_mac"] == MAC(9))
    check("temps réel : ni jeton ni mot de passe pour un lecteur", "jeton" not in json.dumps(page.got + seen.got) and "a:b@" not in json.dumps(page.got + seen.got))

    class Iface:
        def as_dict(self):
            return {"mac": MAC(5), "ip": "192.0.2.5", "gateway": "192.0.2.254"}
    discovery.iface = Iface()
    await hub.publish("scan", discovery.status())
    scan = (await view.get("/dashboard")).json()["scan"]
    check("réseau du serveur : masqué au compte limité", scan["interface"] is None and page.last("scan")["interface"] is None
          and seen.last("scan")["interface"]["ip"] == "192.0.2.5", scan)
    discovery.iface = None

    class Omada:
        async def clients(self):
            return {api.omada_mod.norm_mac(MAC(1)): {"_online": True, "wireless": True, "apMac": MAC(9).upper().replace(":", "-"), "apName": "Borne du coffre", "rssi": -50}}
    old, api.omada, enabled, api.omada_import_enabled = api.omada, Omada(), api.omada_import_enabled, lambda: True
    r = (await view.get("/devices/links")).json()
    api.omada, api.omada_import_enabled = old, enabled
    check("borne hors périmètre : ni nom ni MAC, mais le lien reste", "coffre" not in json.dumps(r) and "5e" not in json.dumps(r).lower()
          and r["links"][0]["up_key"] == r["aps"][0]["key"], r)

    page.got.clear()
    r = await op.delete(f"/monitors/{m}")
    check("moniteur supprimé : le compte limité est prévenu", r.status_code == 200 and page.last("monitor_deleted") == {"id": m}, page.got)

    print("Canaux de notification")
    await db.insert("notifiers", {"name": "Téléphone", "type": "ntfy", "config": '{"topic": "secret-topic"}', "all_monitors": 1, "on_monitor": 1, "created_at": 1})
    r = await op.get("/notifiers")
    check("opérateur : à quoi sert le canal, sans sa configuration", r.json()[0]["all_monitors"] == 1 and r.json()[0]["on_monitor"] == 1
          and "secret-topic" not in r.text, r.text)

    print("Réveil sans réseau")
    before = (await db.one("SELECT COUNT(*) AS n FROM wol_log"))["n"]
    sending["ok"] = False
    r = await op.post(f"/devices/{mine}/wake")
    after = (await db.one("SELECT COUNT(*) AS n FROM wol_log"))["n"]
    check("rien n'est parti : erreur claire, rien dans le journal", r.status_code == 503 and "réseau" in r.text and before == after, r.text)
    sending["ok"] = True
    check("réseau revenu : envoyé", (await op.post(f"/devices/{mine}/wake")).status_code == 200)


# ------------------------------------------------------------------------------------------ page de statut
async def status_tests():
    print("Page de statut")
    admin = await login((await db.one("SELECT username FROM users WHERE role='admin'"))["username"])
    svc = await db.insert("monitors", {"name": "Service NAS", "type": "group", "created_at": 1})
    nas = await db.insert("monitors", {"name": "NAS", "type": "ping", "target": "192.0.2.10", "parent_id": svc, "created_at": 1})
    page = (await admin.post("/status-pages", json={"title": "Maison", "monitors": [{"id": nas}]})).json()
    url = f"/public/status/{page['token']}"
    check("page publique", (await client().get(url)).status_code == 200)

    real, gate = api._public_status, asyncio.Event()

    async def slow(token):                             # calcul commencé avant le nouveau lien, fini après
        data = await real(token)
        await gate.wait()
        return data
    api._status_cache.clear()
    api._public_status = slow
    visit = asyncio.create_task(client().get(url))
    await asyncio.sleep(0.1)
    r = await admin.post(f"/status-pages/{page['id']}/regenerate")
    gate.set()
    await visit
    api._public_status = real
    check("nouveau lien : l'ancien ne répond plus, même avec une visite en cours",
          r.status_code == 200 and (await client().get(url)).status_code == 404)
    url = f"/public/status/{r.json()['token']}"

    mt = await db.insert("maintenances", {"title": "Changement de disque", "kind": "daily", "start_time": "00:00", "end_time": "00:00", "active": 1, "created_at": 1})
    await db.run("INSERT INTO maintenance_monitors(maintenance_id, monitor_id) VALUES(?, ?)", (mt, svc))
    maintenance.invalidate()
    data = (await client().get(url)).json()
    check("maintenance du groupe annoncée sur la page d'un membre", [x["title"] for x in data["maintenances"]] == ["Changement de disque"], data["maintenances"])
    await db.run("DELETE FROM maintenances")
    maintenance.invalidate()

    os.environ["TZ"] = "Europe/Paris"
    time.tzset()
    try:
        at = lambda s: time.mktime(time.strptime(s, "%Y-%m-%d %H:%M"))
        for label, now in (("printemps, 0 h 30", at("2026-04-10 00:30")), ("automne, 23 h 30", at("2026-11-10 23:30")), ("automne, midi", at("2026-11-10 12:00"))):
            days = api._last_days(90, now)
            check(f"90 jours distincts au changement d'heure ({label})", len(set(days)) == 90 and days[-1] == time.strftime("%Y-%m-%d", time.localtime(now)), len(set(days)))
    finally:
        del os.environ["TZ"]
        time.tzset()


# ------------------------------------------------------------------------------------------ Push HTTP
async def push_tests():
    print("Push HTTP")
    now = time.time()
    m = await db.insert("monitors", {"name": "Tâche", "type": "push", "push_token": "j" * 24, "interval": 3600, "retries": 0, "created_at": now - 86400 * 2})
    c = client()
    codes = [(await c.get(f"/push/{'j' * 24}", params={"status": s})).status_code for s in ("up", "down", "down", "up")]
    row = await db.one("SELECT status FROM monitors WHERE id=?", (m,))
    check("échec signalé juste après le départ : accepté, le reste limité", codes == [200, 200, 429, 429] and row["status"] == 0, (codes, row))

    # un battement par minute pendant 12 h, puis 12 h de silence (un échec par heure)
    await db.run("DELETE FROM heartbeats")
    await db.run("DELETE FROM monitor_daily")
    for k in range(720):
        await db.insert("heartbeats", {"monitor_id": m, "ts": now - 86000 + k * 60, "status": 1, "received": 1})
    for k in range(11):
        await db.insert("heartbeats", {"monitor_id": m, "ts": now - 86000 + 43200 + 3600 * (k + 1), "status": 0})
    u = (await api._monitor_stats(m))[m]["uptime_24h"]
    block = await api._status_block(m, 1, now)
    check("disponibilité sur 24 h : en temps, pas en nombre de battements", 0.45 < u < 0.6 and abs(block["uptime_24h"] - u) < 0.01
          and abs(block["uptime"] - u) < 0.05, (u, block["uptime"], block["uptime_24h"]))

    monitors.runner.state.clear()
    row = await db.one("SELECT * FROM monitors WHERE id=?", (m,))
    clock = {"t": time.mktime(time.strptime("2026-06-10 00:00:30", "%Y-%m-%d %H:%M:%S"))}

    class Clock:
        time = staticmethod(lambda: clock["t"])
        def __getattr__(self, k): return getattr(time, k)                 # noqa: E301,E704
    monitors.time = Clock()
    try:
        for k in range(24 * 60 - 1):
            if k < 720:
                await monitors.runner._process(row, True, 5.0, "ok", received=True)
            elif k % 60 == 59:
                await monitors.runner._process(row, False, None, "silence")
            clock["t"] += 60
    finally:
        monitors.time = time
    d = await db.one("SELECT * FROM monitor_daily WHERE monitor_id=? AND day='2026-06-10'", (m,))
    check("total du jour : un seul succès compté par délai", 0.45 < d["up"] / (d["up"] + d["down"]) < 0.6 and d["lat_n"] == 720, dict(d))


async def main():
    await db.connect()
    await db.save_settings({"mfa_required_roles": ""})
    for test in (session_tests, scope_tests, status_tests, push_tests):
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
