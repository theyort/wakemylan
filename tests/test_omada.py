"""Présence Wi-Fi par le contrôleur Omada, contre un faux contrôleur local : python tests/test_omada.py

Instance isolée (dossier temporaire, port local) ; aucune donnée réelle n'est utilisée."""
import json
import os
import socket
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from app import mfa                                                            # noqa: E402
TMP = tempfile.TemporaryDirectory()
DATA = Path(TMP.name)


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


PORT = free_port()
API = f"http://127.0.0.1:{PORT}/api"
failures = []


def check(label, ok, detail=""):
    print("  ok    " if ok else "  ÉCHEC ", label, "" if ok else detail)
    if not ok:
        failures.append(label)


# ------------------------------------------------------------------ faux contrôleur Omada
CAM1, CAM2, CAM3, WIRED = "00:00:5e:00:53:01", "00:00:5e:00:53:02", "00:00:5e:00:53:03", "00:00:5e:00:53:04"


class Fake:
    v2 = True                    # False : contrôleur 5.x (la v2 répond par une erreur)
    expire_next = False          # le prochain appel répond « jeton expiré »
    secret = "le-secret"
    calls: list = []
    tokens = 0
    clients = [
        {"mac": CAM1.upper().replace(":", "-"), "active": True, "wireless": True, "apName": "Borne jardin",
         "ssid": "Demo-WiFi", "rssi": -58},
        {"mac": CAM2.upper().replace(":", "-"), "active": True, "wireless": True, "apName": "Borne allée", "rssi": -81,
         "ip": "198.51.100.7", "hostName": "cam-allee", "vendor": "Unknown", "apMac": "00-00-5E-00-53-AA", "ssid": "Demo-WiFi"},
        {"mac": CAM3.upper().replace(":", "-"), "active": False, "wireless": True},
        {"mac": WIRED.upper().replace(":", "-"), "active": True, "wireless": False, "switchName": "Switch salon"},
    ] + [{"mac": f"02:00:00:00:{i // 256:02X}:{i % 256:02X}", "active": True, "wireless": True} for i in range(1500)]


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def reply(self, data):
        body = json.dumps(data).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def body(self):
        n = int(self.headers.get("Content-Length") or 0)
        return json.loads(self.rfile.read(n) or b"{}")

    def handle_any(self, method):
        path = self.path
        Fake.calls.append(f"{method} {path.split('?')[0]}")
        if path == "/api/info":
            return self.reply({"errorCode": 0, "result": {"omadacId": "CID"}})
        if path.startswith("/openapi/authorize/token"):
            b = self.body()
            if b.get("client_secret") != Fake.secret or b.get("omadacId") != "CID":
                return self.reply({"errorCode": -44106, "msg": "Invalid client credentials"})
            Fake.tokens += 1
            return self.reply({"errorCode": 0, "result": {"accessToken": f"T{Fake.tokens}", "expiresIn": 7200}})
        if self.headers.get("Authorization") != f"AccessToken=T{Fake.tokens}":
            return self.reply({"errorCode": -44112, "msg": "The access token is invalid"})
        if Fake.expire_next:
            Fake.expire_next = False
            return self.reply({"errorCode": -44113, "msg": "The access token has expired"})
        if path.startswith("/openapi/v1/CID/sites?"):
            return self.reply({"errorCode": 0, "result": {"data": [{"siteId": "S1", "name": "Default"},
                                                                   {"siteId": "S2", "name": "Garage"}]}})
        if "/sites/S1/clients" in path or "/sites/S2/clients" in path:
            if path.startswith("/openapi/v2/"):
                if not Fake.v2:
                    return self.reply({"errorCode": -1, "msg": "Not found"})
                page, size = self.body()["page"], 1000
                rows = Fake.clients
            else:
                q = dict(x.split("=") for x in path.split("?")[1].split("&"))
                page, size = int(q["page"]), int(q["pageSize"])
                rows = [c for c in Fake.clients if c["active"]]           # la v1 : clients connectés seulement
            data = rows[(page - 1) * size: page * size]
            return self.reply({"errorCode": 0, "result": {"totalRows": len(rows), "data": data}})
        self.reply({"errorCode": -1, "msg": "?"})

    def do_GET(self):
        self.handle_any("GET")

    def do_POST(self):
        self.handle_any("POST")


OMADA_PORT = free_port()
threading.Thread(target=ThreadingHTTPServer(("127.0.0.1", OMADA_PORT), Handler).serve_forever, daemon=True).start()
OMADA = f"http://127.0.0.1:{OMADA_PORT}"


# ------------------------------------------------------------------ instance WakeMyLAN
def sql(query, *params, write=False):
    c = sqlite3.connect(DATA / "wakemylan.db", timeout=10)
    try:
        rows = c.execute(query, params).fetchall()
        if write:
            c.commit()
        return rows
    finally:
        c.close()


def wait_status(mid, want, limit=20):
    for _ in range(limit * 4):
        r = sql("SELECT status, last_msg FROM monitors WHERE id=?", mid)
        if r and r[0][0] == want:
            return r[0]
        time.sleep(0.25)
    return sql("SELECT status, last_msg FROM monitors WHERE id=?", mid)[0]


def main():
    env = {**os.environ, "WAKEMYLAN_DATA_DIR": str(DATA), "WAKEMYLAN_HOST": "127.0.0.1", "WAKEMYLAN_PORT": str(PORT)}
    log = open(DATA / "sortie.txt", "w")
    p = subprocess.Popen([sys.executable, "-m", "app.main"], cwd=ROOT, stdout=log, stderr=log, env=env)
    try:
        for _ in range(60):
            try:
                httpx.get(API + "/auth/state")
                break
            except httpx.HTTPError:
                time.sleep(0.5)
        a = httpx.Client(base_url=API, timeout=30)
        a.post("/auth/setup", json={"username": "admin", "password": "mot-de-passe-1"})
        secret = a.post("/auth/mfa/setup").json()["secret"]
        a.post("/auth/mfa/enable", json={"code": mfa._code_at(secret, int(time.time() // 30))})

        # appareil déjà connu (vu par ARP) avant la configuration du contrôleur
        sql("INSERT INTO devices(id, mac, ip, known) VALUES(501, ?, '192.0.2.50', 1)", CAM1, write=True)

        print("Réglages")
        good = {"omada_url": OMADA, "omada_client_id": "id", "omada_client_secret": Fake.secret}
        r = a.post("/settings/omada/test", json={**good, "omada_client_secret": "faux"})
        check("test : secret faux refusé", r.status_code == 400 and "jeton refusé" in r.text, r.text)
        r = a.post("/settings/omada/test", json=good)
        check("test : clients lus sur toutes les pages", r.status_code == 200 and r.json()["clients"] == 1504
              and r.json()["online"] == 1503 and r.json()["api"] == "v2", r.text)
        check("adresse sans http refusée", a.put("/settings", json={"omada_url": "omada.lan"}).status_code == 400)
        check("réglages enregistrés", a.put("/settings", json=good).status_code == 200)
        s = a.get("/settings").json()
        check("secret jamais renvoyé", s["values"]["omada_client_secret"] == "" and s["secrets_set"]["omada_client_secret"])
        r = a.put("/settings", json={"omada_url": "http://autre.example:8043"})
        check("autre contrôleur sans ressaisir le secret : refusé", r.status_code == 400, r.text)
        r = a.post("/settings/omada/test", json={"omada_url": "http://127.0.0.1:9"})
        check("test vers un autre contrôleur avec le secret enregistré : refusé", r.status_code == 400 and "secret" in r.text, r.text)
        exp = a.get("/backup/export").json()
        check("export sans secrets : secret absent", "omada_client_secret" not in json.dumps(exp))

        print("Inventaire Réseau")
        for _ in range(60):
            scan = a.get("/dashboard").json()["scan"]
            if scan.get("omada_sync"):
                break
            time.sleep(0.5)
        check("clients du contrôleur lus pour la page Réseau", scan.get("omada_clients") == 1503 and not scan.get("omada_error"), scan)
        devs = {d["mac"]: d for d in a.get("/devices").json()}
        d2 = devs.get(CAM2) or {}
        check("client connecté ajouté, découvert par Omada", d2.get("source") == "omada" and d2.get("online") == 1
              and d2.get("omada_seen") and d2.get("ip") == "198.51.100.7", d2)
        check("nom d'hôte repris du contrôleur, fabricant « Unknown » ignoré",
              d2.get("hostname") == "cam-allee" and d2.get("vendor") != "Unknown", d2)
        check("client absent (active: false) non ajouté", CAM3 not in devs)
        check("client filaire ajouté", (devs.get(WIRED) or {}).get("source") == "omada")
        d1 = devs.get(CAM1) or {}
        check("appareil déjà connu : source d'origine gardée, vu par Omada", d1.get("id") == 501
              and d1.get("source") is None and d1.get("omada_seen"), d1)
        check("une seule fiche par MAC", sql("SELECT COUNT(*) FROM devices WHERE mac=?", CAM1)[0][0] == 1)
        r = a.get("/devices/links").json()
        l2 = next((x for x in r["links"] if x["id"] == d2.get("id")), {})
        check("carte vivante : lien Wi-Fi vers la borne avec le signal", r["enabled"] and l2.get("wireless")
              and l2.get("rssi") == -81 and l2.get("ssid") == "Demo-WiFi" and l2.get("up_key") == "00005e0053aa", l2)
        check("borne absente de l'inventaire : proposée comme équipement Omada",
              any(x["key"] == "00005e0053aa" and x["name"] == "Borne allée" for x in r["aps"]), r["aps"])
        r = a.post("/devices/positions", json={"layer": "live", "items": [{"id": 501, "x": 12.5, "y": -40}]})
        row = sql("SELECT live_x, live_y, map_x FROM devices WHERE id=501")[0]
        check("carte vivante : position épinglée à part du schéma", r.status_code == 200 and row == (12.5, -40.0, None), row)
        a.post("/devices/layout/reset?layer=live")
        check("carte vivante : disposition automatique rétablie", sql("SELECT live_x FROM devices WHERE id=501")[0][0] is None)
        check("couche de position inconnue refusée",
              a.post("/devices/positions", json={"layer": "autre", "items": [{"id": 501, "x": 1, "y": 1}]}).status_code == 422)
        a.put("/settings", json={"omada_import": False})
        check("import désactivé : plus de synchronisation affichée", not a.get("/dashboard").json()["scan"].get("omada_sync"))
        a.put("/settings", json={"omada_import": True})

        print("Moniteurs")
        mk = lambda **kw: a.post("/monitors", json={"name": "Cam", "type": "omada", "interval": 10, "retries": 0, **kw})
        Fake.calls.clear()
        m1 = mk(device_id=501).json()["id"]
        m2 = mk(target=CAM2.upper()).json()["id"]
        m3 = mk(target=CAM3).json()["id"]
        m4 = mk(target="00:00:5e:00:53:99").json()["id"]
        m5 = mk(target=WIRED).json()["id"]
        check("MAC invalide refusée", mk(target="pas-une-mac").status_code == 422)
        st = wait_status(m1, 1)
        check("appareil connecté : en ligne avec la borne et le signal", st[0] == 1 and "Borne jardin" in st[1]
              and "-58 dBm" in st[1] and "Demo-WiFi" in st[1], st)
        st = wait_status(m2, 1)
        check("MAC saisie à la main, signal faible signalé", st[0] == 1 and "signal faible" in st[1], st)
        check("client absent (v2 active: false) : hors ligne", wait_status(m3, 0)[0] == 0)
        st = wait_status(m4, 0)
        check("MAC absente de la liste : hors ligne", st[0] == 0 and "Non connecté" in st[1], st)
        st = wait_status(m5, 1)
        check("client filaire : en ligne", st[0] == 1 and "filaire" in st[1], st)
        lists = [c for c in Fake.calls if "/clients" in c]
        # 2 pages par lecture ; l'inventaire Réseau partage la même lecture (au plus une de plus)
        check("une seule lecture de la liste pour 5 moniteurs", len(lists) <= 2 * 3, lists)
        check("aucun paquet vers l'appareil (pas de ping, pas d'ARP)",
              not sql("SELECT 1 FROM heartbeats WHERE msg LIKE '%ping%' OR msg LIKE '%ARP%'"))

        # modification sans effet sur la vérification (renommage) : état gardé, pas de nouvelle alerte
        cur = a.get(f"/monitors/{m3}").json()
        body = {k: cur[k] for k in ("type", "target", "interval", "retries", "timeout", "device_id")}
        r = a.put(f"/monitors/{m3}", json={**body, "name": "Cam renommée"})
        check("renommage d'un moniteur hors ligne : état conservé",
              r.status_code == 200 and sql("SELECT status FROM monitors WHERE id=?", m3)[0][0] == 0, r.text)
        r = a.put(f"/monitors/{m3}", json={**body, "name": "Cam renommée", "target": CAM2})
        check("cible modifiée : état remis à zéro", r.status_code == 200 and r.json()["status"] in (-1, 1), r.text)
        a.put(f"/monitors/{m3}", json={**body, "name": "Cam"})
        wait_status(m3, 0)

        print("Reprise sur erreur")
        Fake.expire_next = True
        time.sleep(16)
        st = wait_status(m1, 1)
        tok = Fake.tokens
        check("jeton expiré : renouvelé sans échec", st[0] == 1 and tok >= 2, (st, tok))
        Fake.v2 = False
        a.put("/settings", json={"omada_site": "Garage"})       # réglage modifié : tout est relu
        v1 = lambda: any(c.startswith("GET /openapi/v1/CID/sites/S2/clients") for c in Fake.calls)
        for _ in range(120):                    # contrôleur indisponible entre-temps : l'état est seulement gardé
            if v1() and "indisponible" not in (sql("SELECT last_msg FROM monitors WHERE id=?", m1)[0][0] or ""):
                break
            time.sleep(0.25)
        st = sql("SELECT status, last_msg FROM monitors WHERE id=?", m1)[0]
        check("contrôleur 5.x : bascule sur l'API v1", st[0] == 1 and "indisponible" not in st[1] and v1(), (st, Fake.calls[-4:]))
        check("v1 : client absent hors ligne", wait_status(m3, 0)[0] == 0)
        a.put("/settings", json={"omada_url": "http://127.0.0.1:9", "omada_client_secret": Fake.secret})
        beats = sql("SELECT COUNT(*) FROM heartbeats WHERE monitor_id=?", m1)[0][0]
        st = None
        for _ in range(120):
            st = sql("SELECT status, last_msg FROM monitors WHERE id=?", m1)[0]
            if "indisponible" in (st[1] or ""):
                break
            time.sleep(0.25)
        # on ne sait plus rien des appareils : ni panne, ni alerte, ni réveil, ni mesure enregistrée
        check("contrôleur injoignable : état gardé, message clair", st[0] == 1 and "API Omada indisponible" in st[1], st)
        check("contrôleur injoignable : moniteur hors ligne le reste", wait_status(m4, 0)[0] == 0)
        time.sleep(12)
        check("contrôleur injoignable : aucune mesure enregistrée (disponibilité non faussée)",
              sql("SELECT COUNT(*) FROM heartbeats WHERE monitor_id=?", m1)[0][0] == beats)
        check("contrôleur injoignable : aucune alerte",
              not sql("SELECT 1 FROM heartbeats WHERE monitor_id=? AND status=0", m1))
        out = (DATA / "sortie.txt").read_text()
        check("secret absent de la sortie du service", Fake.secret not in out)
    finally:
        p.terminate()
        p.wait(20)
        log.close()


if __name__ == "__main__":
    main()
    TMP.cleanup()
    print(f"\n{len(failures)} échec(s)" if failures else "\nTous les tests passent")
    sys.exit(bool(failures))
