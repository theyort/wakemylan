"""Services, passerelles, pairs WireGuard et mises à jour OPNsense, contre un faux pare-feu local : python tests/test_opnsense.py

Instance isolée (dossier temporaire, port local) ; aucune donnée réelle n'est utilisée."""
import base64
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


# ------------------------------------------------------------------ faux pare-feu OPNsense
class Fake:
    key, secret = "la-cle", "le-secret"
    gateways_allowed = peers_allowed = info_allowed = True
    updates = "Click to view pending updates."
    peers = [
        {"type": "interface", "if": "wg0", "ifname": "Maison", "name": "Maison", "status": "up"},
        {"type": "peer", "if": "wg0", "ifname": "Maison", "name": "bureau", "public-key": "AAA=", "latest-handshake-age": 45,
         "endpoint": "203.0.113.7:51820", "peer-status": "online"},
        {"type": "peer", "if": "wg0", "ifname": "Maison", "name": "telephone", "public-key": "BBB=", "latest-handshake-age": 7200,
         "endpoint": "203.0.113.8:51820", "peer-status": "stale"},
    ]
    calls: list = []
    services = {
        "unbound": {"id": "unbound", "name": "unbound", "description": "Unbound DNS", "running": 1, "locked": 0},
        "kea-dhcp4": {"id": "kea-dhcp4", "name": "kea-dhcp4", "description": "Kea DHCPv4", "running": 1, "locked": 0},
        "wireguard": {"id": "wireguard", "name": "wireguard", "description": "WireGuard", "running": 0, "locked": 0},
    }
    gateways = [
        {"name": "WAN_DHCP", "address": "198.51.100.1", "status": "none", "status_translated": "Online",
         "loss": "0.0 %", "delay": "5.2 ms", "stddev": "0.3 ms", "monitor": "198.51.100.1"},
        {"name": "WAN_4G", "address": "~", "status": "down", "status_translated": "Offline",
         "loss": "100.0 %", "delay": "~", "stddev": "~", "monitor": "~"},
    ]


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _send(self, code, body):
        data = json.dumps(body).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        Fake.calls.append(self.path)
        want = "Basic " + base64.b64encode(f"{Fake.key}:{Fake.secret}".encode()).decode()
        if self.headers.get("Authorization") != want:
            return self._send(401, {"status": 401, "message": "Authentication Failed"})
        if self.path.startswith("/api/core/service/search"):
            rows = list(Fake.services.values())
            return self._send(200, {"total": len(rows), "rowCount": len(rows), "current": 1, "rows": rows})
        if self.path == "/api/routes/gateway/status":
            if not Fake.gateways_allowed:
                return self._send(403, {"status": 403, "message": "Forbidden"})
            return self._send(200, {"items": Fake.gateways, "status": "ok"})
        if self.path == "/api/wireguard/service/show":
            if not Fake.peers_allowed:
                return self._send(403, {"status": 403, "message": "Forbidden"})
            return self._send(200, {"total": len(Fake.peers), "rows": Fake.peers})
        if self.path == "/api/diagnostics/system/system_information":
            if not Fake.info_allowed:
                return self._send(403, {"status": 403, "message": "Forbidden"})
            return self._send(200, {"name": "fw.example", "versions": ["OPNsense 26.7.10-amd64", "FreeBSD 14.3"],
                                    "updates": Fake.updates})
        if "systemInformation" in self.path:
            return self._send(403, {"status": 403, "message": "Forbidden"})
        return self._send(404, {"errorMessage": "Endpoint not found"})


FW_PORT = free_port()
threading.Thread(target=ThreadingHTTPServer(("127.0.0.1", FW_PORT), Handler).serve_forever, daemon=True).start()
FW = f"http://127.0.0.1:{FW_PORT}"


# ------------------------------------------------------------------ instance WakeMyLAN
def sql(query, *params):
    c = sqlite3.connect(DATA / "wakemylan.db", timeout=10)
    try:
        return c.execute(query, params).fetchall()
    finally:
        c.close()


def wait(mid, cond, limit=25):
    for _ in range(limit * 4):
        r = sql("SELECT status, last_msg, (SELECT latency FROM heartbeats WHERE monitor_id=? ORDER BY ts DESC LIMIT 1) "
                "FROM monitors WHERE id=?", mid, mid)
        if r and cond(r[0]):
            return r[0]
        time.sleep(0.25)
    return r[0] if r else None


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

        print("Réglages")
        good = {"opnsense_url": FW + "/", "opnsense_key": Fake.key, "opnsense_secret": Fake.secret}
        r = a.post("/settings/opnsense/test", json={**good, "opnsense_secret": "faux"})
        check("test : secret faux refusé", r.status_code == 400 and "accès refusé" in r.text, r.text)
        r = a.post("/settings/opnsense/test", json=good)
        check("test : services et passerelles lus", r.status_code == 200 and r.json()["services"] == 3
              and r.json()["running"] == 2 and r.json()["gateways"] == 2, r.text)
        check("test : pairs et version lus, aucun droit manquant", r.json()["peers"] == 2 and r.json()["pending"] is True
              and r.json()["version"] == "OPNsense 26.7.10" and r.json()["missing"] == [], r.text)
        check("adresse sans http refusée", a.put("/settings", json={"opnsense_url": "pare-feu.lan"}).status_code == 400)
        check("réglages enregistrés", a.put("/settings", json=good).status_code == 200)
        s = a.get("/settings").json()
        check("secret jamais renvoyé, adresse normalisée", s["values"]["opnsense_secret"] == ""
              and s["secrets_set"]["opnsense_secret"] and s["values"]["opnsense_url"] == FW, s["values"].get("opnsense_url"))
        r = a.put("/settings", json={"opnsense_url": "http://autre.example"})
        check("autre pare-feu sans ressaisir le secret : refusé", r.status_code == 400, r.text)
        r = a.post("/settings/opnsense/test", json={"opnsense_url": "http://127.0.0.1:9"})
        check("test vers un autre pare-feu avec le secret enregistré : refusé", r.status_code == 400 and "secret" in r.text, r.text)
        check("export sans secrets : secret absent", Fake.secret not in json.dumps(a.get("/backup/export").json()))

        print("Liste pour le formulaire")
        r = a.get("/opnsense/targets").json()
        check("services listés avec leur état", [x["id"] for x in r["services"]] == ["kea-dhcp4", "unbound", "wireguard"]
              and not next(x for x in r["services"] if x["id"] == "wireguard")["running"], r)
        check("passerelles listées", [x["id"] for x in r["gateways"]] == ["gw:WAN_4G", "gw:WAN_DHCP"], r)

        check("pairs WireGuard listés avec leur état", [(x["id"], x["label"], x["up"]) for x in r["peers"]]
              == [("wg:Maison/bureau", "bureau", True), ("wg:Maison/telephone", "telephone", False)], r["peers"])
        check("mises à jour proposées", r["updates"] == {"id": "fw:updates", "version": "OPNsense 26.7.10", "pending": True}, r)

        print("Moniteurs")
        mk = lambda **kw: a.post("/monitors", json={"name": "Pare-feu", "type": "opnsense", "interval": 10,   # noqa: E731
                                                    "retries": 0, **kw})
        check("moniteur sans service refusé", mk(target=" ").status_code == 422)
        Fake.calls.clear()
        m_unb = mk(target="unbound").json()["id"]
        m_kea = mk(target="kea-dhcp4").json()["id"]
        m_wg = mk(target="wireguard").json()["id"]
        m_x = mk(target="suricata").json()["id"]
        m_gw = mk(target="gw:WAN_DHCP").json()["id"]
        m_4g = mk(target="gw:WAN_4G").json()["id"]
        st = wait(m_unb, lambda r: r[0] == 1)
        check("service en cours : en ligne", st[0] == 1 and "Unbound DNS" in st[1], st)
        check("Kea : en ligne", wait(m_kea, lambda r: r[0] == 1)[0] == 1)
        st = wait(m_wg, lambda r: r[0] == 0)
        check("service arrêté : hors ligne", st[0] == 0 and "arrêté" in st[1], st)
        st = wait(m_x, lambda r: r[0] == 0)
        check("service absent du pare-feu : hors ligne, message clair", st[0] == 0 and "introuvable" in st[1], st)
        st = wait(m_gw, lambda r: r[0] == 1 and r[2] is not None)
        check("passerelle en ligne : latence enregistrée", st[0] == 1 and st[2] == 5.2 and "pertes 0.0 %" in st[1], st)
        check("passerelle hors ligne : hors ligne", wait(m_4g, lambda r: r[0] == 0)[0] == 0)
        reads = [c for c in Fake.calls if c.startswith("/api/core/service/search")]
        check("une lecture partagée pour 6 moniteurs", len(reads) <= 3, reads)
        extra = [c for c in Fake.calls if "wireguard" in c or "diagnostics" in c]
        check("pairs et mises à jour : pas lus tant qu'aucun moniteur n'en a besoin", not extra, extra)
        r = mk(target="wg:Maison/bureau", config={"max_age": 1})
        check("pair : délai trop court refusé", r.status_code == 422 and "3 et 10080" in r.text, r.text)
        m_peer = mk(target="wg:Maison/bureau", config={"max_age": 10}).json()
        m_tel = mk(target="wg:Maison/telephone").json()["id"]
        m_upd = mk(target="fw:updates").json()
        check("délai enregistré pour un pair seulement", m_peer["config"] == {"max_age": 10} and m_upd["config"] == {},
              (m_peer["config"], m_upd["config"]))
        st = wait(m_peer["id"], lambda r: r[0] == 1)
        check("pair connecté : en ligne", st[0] == 1 and "il y a 45 s" in st[1], st)
        st = wait(m_tel, lambda r: r[0] == 0)
        check("pair sans échange depuis 2 h : hors ligne", st[0] == 0 and "depuis 2 h" in st[1], st)
        st = wait(m_upd["id"], lambda r: r[0] == 4)
        check("mise à jour en attente : signalée avec la version installée", st[0] == 4 and "Mise à jour disponible" in st[1]
              and "26.7.10" in st[1], st)
        check("adresse publique d'un pair absente des messages", "203.0.113" not in str(sql("SELECT msg FROM heartbeats")))
        m = a.get(f"/monitors/{m_unb}").json()
        check("moniteur sans appareil ni Wake-on-LAN imposé", m["device_id"] is None and m["target"] == "unbound", m)

        check("durée de l'état : jamais arrêté depuis le début de l'historique",
              m["state_since"] == m["beats"][0]["ts"] and m["state_since_min"] is True, m.get("state_since"))

        print("Droits limités")
        Fake.gateways_allowed = Fake.peers_allowed = Fake.info_allowed = False
        a.put("/settings", json={"opnsense_key": Fake.key})          # même réglage : rien ne change
        a.put("/settings", json={"opnsense_verify_tls": True})
        a.put("/settings", json={"opnsense_verify_tls": False})       # réglage modifié : lecture refaite
        st = wait(m_unb, lambda r: r[0] == 1 and "indisponible" not in (r[1] or ""))
        check("clé sans le droit Passerelles : services toujours lus", st[0] == 1, st)
        st = wait(m_gw, lambda r: "droit" in (r[1] or ""))
        check("… passerelle : droit manquant signalé", st[0] == 0 and "System: Gateways" in (st[1] or ""), st)
        st = wait(m_tel, lambda r: "droit" in (r[1] or ""))
        check("… pair : droit manquant signalé", st[0] == 0 and "VPN: WireGuard: Status" in (st[1] or ""), st)
        st = wait(m_upd["id"], lambda r: "droit" in (r[1] or ""))
        check("… mises à jour : droit manquant signalé", st[0] == 0 and "Lobby: Dashboard" in (st[1] or ""), st)
        r = a.get("/opnsense/targets").json()
        check("… formulaire : services proposés, droits à ajouter indiqués", len(r["services"]) == 3 and r["updates"] is None
              and r["missing"] == ["System: Gateways", "VPN: WireGuard: Status", "Lobby: Dashboard"], r)
        st = a.get("/settings/opnsense/status").json()
        check("… l'intégration n'est pas en erreur", st["last_error"] is None, st)
        Fake.gateways_allowed = Fake.peers_allowed = Fake.info_allowed = True
        Fake.updates = "Cliquer pour vérifier les mises à jour."
        a.put("/settings", json={"opnsense_verify_tls": True})
        a.put("/settings", json={"opnsense_verify_tls": False})
        st = wait(m_upd["id"], lambda r: r[0] == 1)
        check("pare-feu en français, mis à jour : à jour", st[0] == 1 and st[1].startswith("À jour"), st)
        check("rien d'autre que des lectures", not any("firmware" in c for c in Fake.calls))

        print("Pare-feu injoignable")
        a.put("/settings", json={"opnsense_url": "http://127.0.0.1:9", "opnsense_secret": Fake.secret})
        beats = sql("SELECT COUNT(*) FROM heartbeats WHERE monitor_id=?", m_unb)[0][0]
        st = wait(m_unb, lambda r: "indisponible" in (r[1] or ""))
        check("état gardé, message clair", st[0] == 1 and "API OPNsense indisponible" in st[1], st)
        time.sleep(12)
        check("aucune mesure enregistrée (disponibilité non faussée)",
              sql("SELECT COUNT(*) FROM heartbeats WHERE monitor_id=?", m_unb)[0][0] == beats)
        # historique ajouté avant les vraies mesures : arrêt, puis reprise coupée par un simple nouvel essai (2)
        t0 = sql("SELECT MIN(ts) FROM heartbeats WHERE monitor_id=?", m_unb)[0][0]
        with sqlite3.connect(DATA / "wakemylan.db", timeout=10) as c:
            c.executemany("INSERT INTO heartbeats(monitor_id, ts, status) VALUES(?,?,?)",
                          [(m_unb, t0 - ago, st) for ago, st in ((500, 1), (400, 0), (300, 1), (200, 2), (100, 1))])
        c.close()
        m = a.get(f"/monitors/{m_unb}").json()
        check("durée de l'état : depuis la reprise, un nouvel essai ne la remet pas à zéro",
              abs(m["state_since"] - (t0 - 300)) < 0.01 and m["state_since_min"] is False, (m["state_since"], t0))
        st = a.get("/settings/opnsense/status").json()
        check("état de l'intégration : erreur affichée", st["configured"] and st["last_error"], st)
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
