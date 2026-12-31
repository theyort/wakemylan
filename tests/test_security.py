"""Tests de sécurité sur une instance isolée (dossier temporaire, port local) : python tests/test_security.py

Chaque test correspond à un point de l'audit corrigé dans la 0.17.1. Aucune donnée réelle n'est utilisée."""
import asyncio
import datetime
import json
import os
import socket
import sqlite3
import ssl
import subprocess
import sys
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
TMP = tempfile.TemporaryDirectory()
DATA = Path(TMP.name)
os.environ["WAKEMYLAN_DATA_DIR"] = str(DATA)
from app import mfa, probes                                                    # noqa: E402
from app.checks import clean_config                                            # noqa: E402

with socket.socket() as _s:
    _s.bind(("127.0.0.1", 0))
    PORT = _s.getsockname()[1]
API = f"http://127.0.0.1:{PORT}/api"
failures = []


def check(label, ok, detail=""):
    print("  ok    " if ok else "  ÉCHEC ", label, "" if ok else detail)
    if not ok:
        failures.append(label)


class Server:
    def __enter__(self):
        self.log = open(DATA / "sortie.txt", "a")
        self.p = subprocess.Popen([sys.executable, "-m", "app.main"], cwd=ROOT, stdout=self.log, stderr=self.log,
                                  env={**os.environ, "WAKEMYLAN_HOST": "127.0.0.1", "WAKEMYLAN_PORT": str(PORT)})
        for _ in range(60):
            try:
                httpx.get(API + "/auth/state")
                return self
            except httpx.HTTPError:
                time.sleep(0.5)
        raise RuntimeError("l'instance de test ne démarre pas")

    def __exit__(self, *exc):
        self.p.terminate()
        self.p.wait(20)
        self.log.close()


def sql(query, *params, write=False):
    c = sqlite3.connect(DATA / "wakemylan.db", timeout=10)
    try:
        rows = c.execute(query, params).fetchall()
        if write:
            c.commit()
        return rows
    finally:
        c.close()


def client():
    return httpx.Client(base_url=API, timeout=30)


def login(name, password):
    c = client()
    return c, c.post("/auth/login", json={"username": name, "password": password})


def code(secret, shift=0):
    return mfa._code_at(secret, int(time.time() // 30) + shift)


DB_CFG = {"port": 1, "username": "lecture", "password": "SECRET", "database": "", "query": "SELECT 1",
          "tls": True, "verify_tls": True}


def http_auth(admin, op):
    print("Authentification des sondes HTTP")
    conf = lambda i: json.loads(sql("SELECT config FROM monitors WHERE id=?", i)[0][0])   # noqa: E731
    web = {"name": "web", "type": "http", "target": "http://127.0.0.1:1/", "interval": 3600}
    pi = {"auth": "basic", "username": "pi", "password": "SECRET-WEB"}
    add = lambda cfg, **kw: admin.post("/monitors", json={**web, **kw, "config": cfg})   # noqa: E731
    r = add(pi)
    hid = r.json()["id"]
    check("base HTTP : enregistrée", r.status_code == 200 and conf(hid)["password"] == "SECRET-WEB", r.text)
    seen = admin.get(f"/monitors/{hid}").json()["config"]
    check("mot de passe jamais renvoyé au navigateur", seen["password"] == "" and seen["password_set"] is True
          and "SECRET-WEB" not in r.text + admin.get("/monitors").text, seen)

    def put(c, target=web["target"], **cfg):
        r = c.put(f"/monitors/{hid}", json={**web, "target": target, "config": {**pi, "password": "", **cfg}})
        return r.status_code, conf(hid)["password"]
    kept = (200, "SECRET-WEB")
    check("champ laissé vide : mot de passe gardé", put(op) == kept)
    check("autre page du même serveur : gardé", put(admin, "http://127.0.0.1:1/transmission/web/") == kept and put(admin) == kept)
    check("autre serveur, autre port ou autre compte : à ressaisir",
          [put(admin, "http://127.0.0.2:1/")[0], put(admin, "http://127.0.0.1:2/")[0], put(admin, username="root")[0]] == [400] * 3)
    check("autre méthode : à ressaisir", put(admin, auth="ntlm")[0] == 400 and put(admin, auth="bearer", username="")[0] == 400)
    check("opérateur : mot-clé modifié sans le mot de passe refusé", put(op, keyword="x")[0] == 400)
    exp = admin.get("/backup/export").json()
    check("export sans secrets : mot de passe absent", "SECRET-WEB" not in json.dumps(exp))
    r = admin.post("/backup/import", json=exp)
    check("import du même fichier : mot de passe en place gardé", r.status_code == 200 and conf(hid)["password"] == "SECRET-WEB", r.text)
    for m in exp["monitors"]:
        if m["name"] == "web":
            m["config"].update(auth="oauth2", token_url="http://127.0.0.9/jeton")
    admin.post("/backup/import", json=exp)
    check("import vers une autre méthode : mot de passe non repris", conf(hid)["auth"] == "oauth2" and not conf(hid)["password"], conf(hid))
    check("retour à « Aucune » : accepté, secret effacé", put(admin, password="Z")[0] == 200 and put(admin, auth="none") == (200, ""))

    oa = {"auth": "oauth2", "username": "sonde", "password": "SECRET-OA", "token_url": "https://127.0.0.8/jeton"}
    oid = add(oa).json()["id"]
    r = admin.put(f"/monitors/{oid}", json={**web, "config": {**oa, "password": "", "token_url": "https://127.0.0.7/jeton"}})
    check("OAuth2 : autre serveur de jetons, secret à ressaisir", r.status_code == 400, r.text)

    bad = {"sans mot de passe": add({**pi, "password": ""}), "déjà un identifiant dans l'URL": add(pi, target="http://a:b@127.0.0.1/"),
           "mTLS en http://": add({"auth": "mtls", "tls_cert": CERT, "tls_key": KEY})}
    tls = dict(target="https://127.0.0.1:1/")
    bad.update({"mTLS sans clé": add({"auth": "mtls", "tls_cert": CERT}, **tls),
                "mTLS, clé d'un autre certificat": add({"auth": "mtls", "tls_cert": CERT, "tls_key": certificate()[1]}, **tls)})
    check("réglages incomplets refusés à l'enregistrement", all(400 <= r.status_code < 500 for r in bad.values()),
          {k: r.status_code for k, r in bad.items()})
    r = add({"auth": "mtls", "tls_cert": CERT, "tls_key": KEY}, **tls)
    got = r.json().get("config", {})
    check("mTLS : clé privée jamais renvoyée ni exportée", r.status_code == 200 and got["tls_key"] == "" and got["tls_key_set"] is True
          and "PRIVATE" not in admin.get("/monitors").text + admin.get("/backup/export").text, r.text[:300])
    r = admin.put(f"/monitors/{r.json()['id']}", json={**web, **tls, "config": {**got, "keyword": "ok"}})
    check("mTLS : modifié sans recoller la clé", r.status_code == 200 and "PRIVATE" in conf(r.json()["id"])["tls_key"], r.text[:300])


def certificate():
    import datetime
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization as ser
    from cryptography.hazmat.primitives.asymmetric import ec
    key, now = ec.generate_private_key(ec.SECP256R1()), datetime.datetime.now(datetime.timezone.utc)
    name = x509.Name([x509.NameAttribute(x509.NameOID.COMMON_NAME, "client")])
    cert = (x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key()).serial_number(1)
            .not_valid_before(now).not_valid_after(now + datetime.timedelta(days=1)).sign(key, hashes.SHA256()))
    return (cert.public_bytes(ser.Encoding.PEM).decode(),
            key.private_bytes(ser.Encoding.PEM, ser.PrivateFormat.PKCS8, ser.NoEncryption()).decode())


CERT, KEY = certificate()


def main_tests():
    print("Premier compte et MFA obligatoire")
    admin = client()
    r = admin.post("/auth/setup", json={"username": "admin", "password": "mot-de-passe-1"})
    check("MFA demandée dès la création du premier compte", r.json().get("mfa_setup_required") is True, r.text)
    check("API fermée tant qu'elle n'est pas configurée", admin.get("/users").status_code == 403)
    secret = admin.post("/auth/mfa/setup").json()["secret"]
    recovery = admin.post("/auth/mfa/enable", json={"code": code(secret)}).json()["recovery_codes"]
    check("accès complet ensuite", admin.get("/users").status_code == 200)
    r = admin.put("/settings", json={"mfa_required_roles": ""})
    check("réglage modifié", r.status_code == 200, r.text)

    print("Jetons de session")
    stored = [x[0] for x in sql("SELECT token FROM sessions")]
    check("seule l'empreinte est dans la base", stored and admin.cookies["wolw_session"] not in stored
          and all(x.startswith("h:") for x in stored))

    print("Mot de passe des sondes")
    for u, role in (("op", "operator"), ("lecteur", "viewer"), ("essai", "viewer")):
        admin.post("/users", json={"username": u, "password": "mot-de-passe-2", "role": role})
    body = {"name": "base", "type": "mysql", "target": "127.0.0.1", "interval": 3600, "config": DB_CFG}
    mid = admin.post("/monitors", json=body).json()["id"]
    op, r = login("op", "mot-de-passe-2")
    keep = {**DB_CFG, "password": ""}
    put = lambda c, **cfg: c.put(f"/monitors/{mid}", json={**body, "config": {**keep, **cfg}}).status_code   # noqa: E731
    check("opérateur : requête modifiée refusée", put(op, query="DROP TABLE x") == 400)
    check("opérateur : TLS coupé refusé", put(op, tls=False) == 400)
    check("opérateur : certificat non vérifié refusé", put(op, verify_tls=False) == 400)
    check("opérateur : enregistrement sans changement accepté", put(op) == 200)
    check("opérateur : requête modifiée avec le mot de passe acceptée", put(op, query="SELECT 2", password="SECRET") == 200)
    check("administrateur : requête modifiée acceptée", put(admin) == 200)
    mq = {"port": 1, "username": "lecture", "password": "SECRET", "topic": "maison/etat", "keyword": "ok"}
    body2 = {"name": "broker", "type": "mqtt", "target": "127.0.0.1", "interval": 3600, "config": mq}
    mid2 = admin.post("/monitors", json=body2).json()["id"]
    put2 = lambda **cfg: op.put(f"/monitors/{mid2}", json={**body2, "config": {**mq, "password": "", **cfg}}).status_code   # noqa: E731
    check("opérateur : lire un autre sujet MQTT avec un mot de passe qu'il ignore est refusé",
          [put2(topic="prive/alarme"), put2(check="any"), put2()] == [400, 400, 200])
    check("mot de passe conservé", json.loads(sql("SELECT config FROM monitors WHERE id=?", mid)[0][0])["password"] == "SECRET")
    http_auth(admin, op)

    print("Appareils marqués comme connus")
    for i in (9001, 9002, 9003):
        sql("INSERT INTO devices(id, mac, known) VALUES(?, ?, 0)", i, f"00:00:5e:00:53:{i - 9000:02x}", write=True)
    sql("INSERT INTO machine_groups(id, name) VALUES(900, 'Test')", write=True)
    sql("INSERT INTO machine_group_members VALUES(900, 9001)", write=True)
    admin.post("/users", json={"username": "limite", "password": "mot-de-passe-2", "role": "operator", "all_devices": False, "group_ids": [900]})
    lim, _ = login("limite", "mot-de-passe-2")
    known = lambda: [r[0] for r in sql("SELECT id FROM devices WHERE known=1 AND id > 9000 ORDER BY id")]
    r = lim.post("/devices/ack", json={"ids": [9001, 9002]})
    check("opérateur limité : seulement ses machines", r.status_code == 200 and known() == [9001], (r.text, known()))
    r = admin.post("/devices/ack", json={"ids": [9001, 9002, 9999]})
    check("seuls les appareils choisis sont marqués", r.json().get("updated") == 1 and known() == [9001, 9002], (r.text, known()))
    check("liste vide refusée", admin.post("/devices/ack", json={"ids": []}).status_code in (400, 422))
    lect, _ = login("essai", "mot-de-passe-2")
    check("lecteur : refusé", lect.post("/devices/ack", json={"ids": [9003]}).status_code == 403 and known() == [9001, 9002])

    print("Fusion d'appareils (plusieurs MAC)")
    exists = lambda i: bool(sql("SELECT 1 FROM devices WHERE id=?", i))   # noqa: E731
    r = lim.post("/devices/9001/merge", json={"other": 9002})
    check("opérateur limité : fusion avec un appareil hors de ses machines refusée", r.status_code == 404 and exists(9002), r.text)
    check("lecteur : fusion refusée", lect.post("/devices/9002/merge", json={"other": 9003}).status_code == 403 and exists(9003))
    check("fusion avec lui-même refusée", admin.post("/devices/9002/merge", json={"other": 9002}).status_code == 400)
    r = admin.post("/devices/9002/merge", json={"other": 9003})
    check("administrateur : fusion acceptée", r.status_code == 200 and not exists(9003)
          and r.json().get("macs_alt") == "00:00:5e:00:53:03", r.text)
    check("MAC secondaire invalide : refusée", admin.delete("/devices/9002/macs/pas-une-mac").status_code == 404)
    check("lecteur : détachement refusé", lect.delete("/devices/9002/macs/00:00:5e:00:53:03").status_code == 403)
    r = admin.post("/devices/9002/primary-mac", json={"mac": "00:00:5e:00:53:03"})
    check("MAC principale échangée", r.status_code == 200 and r.json()["mac"] == "00:00:5e:00:53:03", r.text)
    check("MAC secondaire détachée", admin.delete("/devices/9002/macs/00:00:5e:00:53:02").status_code == 200
          and not sql("SELECT 1 FROM device_macs"))

    print("Clonage des moniteurs")
    cfg_of = lambda i: json.loads(sql("SELECT config FROM monitors WHERE id=?", i)[0][0])   # noqa: E731
    def clone(c, cfg=None, **kw):
        return c.post("/monitors", json={**body, "name": "copie", "clone_of": mid, "config": {**keep, **(cfg or {})}, **kw})
    r = clone(admin)
    check("clone : mot de passe repris pour le même serveur", r.status_code == 200 and cfg_of(r.json()["id"])["password"] == "SECRET", r.text)
    check("clone vers un autre serveur sans mot de passe : refusé", clone(admin, target="127.0.0.2").status_code == 400)
    check("clone sur un autre port sans mot de passe : refusé", clone(admin, cfg={"port": 2}).status_code == 400)
    check("clone sous un autre compte sans mot de passe : refusé", clone(admin, cfg={"username": "autre"}).status_code == 400)
    check("opérateur : clone avec requête modifiée refusé", clone(op, cfg={"query": "DROP TABLE x"}).status_code == 400)
    r = clone(admin, target="127.0.0.2", cfg={"password": "AUTRE"})
    check("clone vers un autre serveur avec son mot de passe : accepté", r.status_code == 200 and cfg_of(r.json()["id"])["password"] == "AUTRE", r.text)
    r = clone(lim)
    check("opérateur limité : clone d'un moniteur hors de ses machines refusé", r.status_code in (400, 403, 404), r.text)
    r = admin.post("/monitors", json={**body, "name": "copie", "clone_of": 999999, "config": keep})
    check("clone d'un moniteur inexistant : refusé", r.status_code == 404, r.text)
    check("original inchangé", cfg_of(mid)["password"] == "SECRET")

    print("MFA imposée aux sessions ouvertes")
    viewer, _ = login("lecteur", "mot-de-passe-2")
    uid = sql("SELECT id FROM users WHERE username='lecteur'")[0][0]
    admin.put("/settings", json={"mfa_required_roles": "admin"})
    check("opérateur non concerné", op.get("/monitors").status_code == 200)
    admin.put(f"/users/{uid}", json={"username": "lecteur", "role": "admin"})
    check("utilisateur promu : API fermée sans MFA", viewer.get("/users").status_code == 403)
    check("il peut configurer sa MFA", viewer.post("/auth/mfa/setup").status_code == 200)
    admin.put("/settings", json={"mfa_required_roles": "admin,operator"})
    check("opérateur déjà connecté : API fermée", op.get("/monitors").status_code == 403)
    admin.put("/settings", json={"mfa_required_roles": "admin"})

    print("Essais dans une session ouverte")
    v, _ = login("essai", "mot-de-passe-2")
    codes = [v.post("/auth/password", json={"current": "faux", "new": "mot-de-passe-3"}).status_code for _ in range(8)]
    check("mot de passe actuel : bloqué après 5 essais", codes == [400] * 5 + [429] * 3, codes)

    print("Journal et pages de statut")
    client().post("/auth/login", json={"username": "x\n2026-01-01 INFO FAUSSE", "password": "q"})
    client().get("/inconnu%0AFAUSSE")
    msgs = [e["msg"] for e in admin.get("/logs").json()["entries"]]
    check("journal de l'interface sur une ligne", any("FAUSSE" in m for m in msgs) and not any("\n" in m for m in msgs))
    out = (DATA / "sortie.txt").read_text()
    check("sortie du service sans fausse ligne", "FAUSSE" in out and not any(
        x.startswith(("FAUSSE", "2026-01-01")) for x in out.splitlines()))
    check("lien de statut inconnu : 404", client().get("/public/status/inconnu").status_code == 404)
    pid = admin.post("/status-pages", json={"title": "Page", "monitors": [{"id": mid}]}).json()
    check("page de statut valide", client().get("/public/status/" + pid["path"].split("/")[-1]).status_code == 200)
    check("moniteur Push HTTP créé", (r := admin.post("/monitors", json={"name": "Push", "type": "push"})).status_code == 200, r.text)
    token = sql("SELECT push_token FROM monitors WHERE type='push'")[0][0]
    check("lien Push HTTP : battement accepté", client().get(f"/push/{token}?msg=temoin").status_code == 200)
    httpx.get(f"http://127.0.0.1:{PORT}{pid['path']}")
    time.sleep(0.5)
    out = (DATA / "sortie.txt").read_text()
    check("sortie du service : liens secrets masqués", token not in out and pid["path"].split("/")[-1] not in out
          and "/api/push/••••?msg=temoin" in out and "/status/••••" in out)
    logs = json.dumps(admin.get("/logs").json(), ensure_ascii=False)
    check("journal de l'interface : liens secrets masqués", token not in logs and "/api/push/••••" in logs)
    hardening_tests(admin, op, lim, mid)
    return secret, recovery


def hardening_tests(admin, op, lim, mid):
    print("Création du compte initial")
    t0 = time.time()
    r = client().post("/auth/setup", json={"username": "intrus", "password": "mot-de-passe-9"})
    check("installation faite : refus immédiat, sans calcul du mot de passe", r.status_code == 403 and time.time() - t0 < 0.25,
          (r.status_code, time.time() - t0))

    print("Réveil manuel")
    for bad in ("nom.example", "8.8.8.8", "127.0.0.1", "1.2.3.4.5"):
        r = admin.post("/wol", json={"mac": "00:00:5e:00:53:01", "broadcast": bad})
        check(f"adresse de diffusion « {bad} » refusée", r.status_code == 422, r.text)

    print("Secrets des intégrations")
    admin.put("/settings", json={"influx_url": "http://127.0.0.1:9", "influx_token": "JETON-INFLUX",
                                 "mqtt_host": "127.0.0.1", "mqtt_password": "MDP-MQTT"})
    r = admin.post("/settings/influx/test", json={"influx_url": "http://autre.example:8086"})
    check("InfluxDB : autre serveur sans ressaisir le jeton refusé", r.status_code == 400 and "jeton" in r.text, r.text)
    r = admin.put("/settings", json={"mqtt_host": "autre.example"})
    check("MQTT : autre serveur sans ressaisir le mot de passe refusé", r.status_code == 400, r.text)
    check("MQTT : autre port sans ressaisir le mot de passe refusé",
          admin.post("/settings/mqtt/test", json={"mqtt_port": 8883}).status_code == 400)
    check("même serveur : accepté", admin.put("/settings", json={"mqtt_host": "127.0.0.1"}).status_code == 200)

    print("Secrets dans les adresses")
    url = "https://compte:MDP-URL@example.invalid/etat?token=JETON-URL&vue=1"
    hid = admin.post("/monitors", json={"name": "Web privé", "type": "http", "target": url, "interval": 3600}).json()["id"]
    lect, _ = login("essai", "mot-de-passe-2")
    seen = {m["id"]: m for m in lect.get("/monitors").json()}
    check("lecteur : mot de passe et jeton de l'adresse masqués",
          hid in seen and "MDP-URL" not in json.dumps(seen[hid]) and "JETON-URL" not in json.dumps(seen[hid])
          and "vue=1" in seen[hid]["target"], seen.get(hid))
    check("opérateur : adresse complète", {m["id"]: m for m in op.get("/monitors").json()}[hid]["target"] == url)
    nid = admin.post("/notifiers", json={"name": "ntfy test", "type": "ntfy", "enabled": True,
                                         "config": {"server": "https://ntfy.example.invalid", "topic": "sujet-secret", "token": "JETON-NTFY"}})
    check("canal ntfy créé", nid.status_code == 200, nid.text)
    exp = admin.get("/backup/export").json()
    dump = json.dumps(exp, ensure_ascii=False)
    check("export sans secrets : adresse masquée, sujet ntfy et jeton absents",
          not any(x in dump for x in ("MDP-URL", "JETON-URL", "sujet-secret", "JETON-NTFY", "JETON-INFLUX", "MDP-MQTT")))
    r = admin.post("/backup/import", json=exp)
    check("réimport de cet export : accepté", r.status_code == 200, r.text)
    check("réimport : adresse et sujet en place conservés",
          sql("SELECT target FROM monitors WHERE id=?", hid)[0][0] == url
          and json.loads(sql("SELECT config FROM notifiers WHERE name='ntfy test'")[0][0])["topic"] == "sujet-secret")
    for n in exp["notifiers"]:
        if n["name"] == "ntfy test":
            n["config"]["server"] = "https://attaquant.example"
    exp["settings"]["influx_url"] = "http://attaquant.example:8086"
    admin.post("/backup/import", json=exp)
    cfg = json.loads(sql("SELECT config FROM notifiers WHERE name='ntfy test'")[0][0])
    check("import vers un autre serveur ntfy : jeton en place non réutilisé", cfg["token"] == "" and cfg["server"].startswith("https://attaquant"), cfg)
    check("import vers un autre InfluxDB : jeton en place effacé",
          sql("SELECT value FROM settings WHERE key='influx_token'") in ([], [("",)], [(None,)], [('""',)]),
          sql("SELECT value FROM settings WHERE key='influx_token'"))

    print("Périmètre des comptes limités")
    own = admin.post("/monitors", json={"name": "Machine du groupe", "type": "ping", "device_id": 9001, "interval": 3600}).json()["id"]
    admin.post("/maintenances", json={"title": "Les deux", "kind": "daily", "start_time": "01:00", "end_time": "02:00",
                                      "monitors": [mid, own]})
    mt = [m for m in lim.get("/maintenances").json() if m["title"] == "Les deux"]
    check("maintenance : seulement ses moniteurs listés", mt and mt[0]["monitors"] == [own], mt)

    print("En-têtes")
    csp = client().get("/auth/state").headers.get("content-security-policy", "")
    check("WebSocket limité au serveur de la page", f"ws://127.0.0.1:{PORT}" in csp and "ws: " not in csp and "wss:;" not in csp, csp)


def mfa_tests(secret, recovery):
    print("Code MFA à la connexion")
    c, r = login("admin", "faux")
    for _ in range(3):
        login("admin", "faux")
    c, r = login("admin", "mot-de-passe-1")
    check("bon mot de passe après 4 erreurs : accepté", r.json().get("mfa_required") is True, r.text)
    r = c.post("/auth/login/mfa", json={"challenge": r.json()["challenge"], "code": recovery[0]})
    check("connexion complète avec un code de secours", r.status_code == 200, r.text)
    check("code de secours utilisable une seule fois", len(json.loads(sql(
        "SELECT recovery_codes FROM users WHERE username='admin'")[0][0])) == len(recovery) - 1)
    tried = 0
    for _ in range(10):
        c, r = login("admin", "mot-de-passe-1")
        if r.status_code == 429:
            break
        for _ in range(4):
            tried += c.post("/auth/login/mfa", json={"challenge": r.json()["challenge"], "code": "abcdef"}).status_code == 401
    check("codes faux : 5 au plus malgré les reconnexions", tried == 5, tried)


def burst_test():
    print("Essais simultanés")
    challenges = [login("admin", "mot-de-passe-1")[1].json()["challenge"] for _ in range(12)]
    send = lambda ch: httpx.post(API + "/auth/login/mfa", json={"challenge": ch, "code": "abcdef"}, timeout=30).status_code  # noqa: E731
    with ThreadPoolExecutor(24) as pool:
        res = list(pool.map(send, challenges * 4))
    check("48 codes envoyés en même temps : 5 examinés au plus", res.count(401) <= 5, res.count(401))


def burst_password_test():
    send = lambda i: login("essai", f"faux-{i}")[1].status_code            # noqa: E731
    with ThreadPoolExecutor(24) as pool:
        res = list(pool.map(send, range(40)))
    check("40 mots de passe en même temps : 5 examinés au plus", res.count(401) <= 5, res.count(401))


def migration_test():
    print("Mise à jour depuis la 0.17.0")
    uid = sql("SELECT id FROM users WHERE username='essai'")[0][0]
    sql("INSERT INTO sessions(token, user_id, expires) VALUES('ancien-jeton', ?, ?)", uid, time.time() + 9999, write=True)
    old = {k: v for k, v in DB_CFG.items() if k != "verify_tls"}
    ids = {}
    for t in ("mysql", "mongodb"):
        sql("INSERT INTO monitors(name, type, target, config, enabled, created_at) VALUES(?, ?, '127.0.0.1', ?, 0, 0)",
            "ancien-" + t, t, json.dumps(old), write=True)
        ids[t] = sql("SELECT id FROM monitors WHERE name=?", "ancien-" + t)[0][0]
    with Server():
        c = client()
        c.cookies.set("wolw_session", "ancien-jeton")
        check("ancien jeton en clair refusé et effacé", c.get("/devices").status_code == 401
              and not sql("SELECT 1 FROM sessions WHERE token='ancien-jeton'"))
        cfg = {t: json.loads(sql("SELECT config FROM monitors WHERE id=?", i)[0][0])["verify_tls"] for t, i in ids.items()}
        check("anciennes sondes : comportement gardé", cfg == {"mysql": False, "mongodb": True}, cfg)


# ------------------------------------------------------------------------------- certificats des sondes
def certificate() -> tuple[str, str]:
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(x509.NameOID.COMMON_NAME, "localhost")])
    now = datetime.datetime.now(datetime.timezone.utc)
    cert = (x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key())
            .serial_number(1).not_valid_before(now - datetime.timedelta(days=1))
            .not_valid_after(now + datetime.timedelta(days=1))
            .add_extension(x509.SubjectAlternativeName([x509.DNSName("localhost")]), False).sign(key, hashes.SHA256()))
    crt, pem = DATA / "c.pem", DATA / "k.pem"
    crt.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    pem.write_bytes(key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                      serialization.NoEncryption()))
    return str(crt), str(pem)


def fake_server(kind: str, ctx: ssl.SSLContext, seen: list) -> int:
    """Serveur au certificat auto-signé. seen : données reçues une fois la connexion chiffrée établie."""
    srv = socket.create_server(("127.0.0.1", 0))

    def serve():
        while True:
            conn, _ = srv.accept()
            conn.settimeout(5)
            try:
                if kind == "postgres":
                    conn.recv(8)
                    conn.sendall(b"S")
                elif kind == "mysql":
                    pkt = (b"\x0a8.0.0\0" + b"\1\0\0\0" + b"12345678\0" + b"\xff\xff" + b"\x21\x02\0" + b"\xff\xff"
                           + b"\x15" + bytes(10) + b"123456789012\0" + b"mysql_native_password\0")
                    conn.sendall(len(pkt).to_bytes(3, "little") + b"\0" + pkt)
                    head = conn.recv(4, socket.MSG_WAITALL)
                    conn.recv(int.from_bytes(head[:3], "little"), socket.MSG_WAITALL)
                tls = ctx.wrap_socket(conn, server_side=True)
                data = tls.recv(4096)
                if data:
                    seen.append(data)
                if kind == "redis":
                    tls.sendall(b"+OK\r\n+PONG\r\n")
                tls.close()
            except OSError:
                conn.close()
    threading.Thread(target=serve, daemon=True).start()
    return srv.getsockname()[1]


async def tls_tests():
    print("Certificat TLS des sondes")
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.load_cert_chain(*certificate())
    for kind in ("redis", "postgres", "mysql", "mongodb"):
        for verify in (True, False):
            seen = []
            port = fake_server(kind, ctx, seen)
            cfg = clean_config(kind, {"port": port, "username": "u", "password": "p", "tls": True, "verify_tls": verify})
            _, _, msg = await probes.run(kind, "localhost", cfg, 3)
            if verify:
                check(f"{kind} : certificat inconnu refusé, rien n'est envoyé", not seen and "certificat" in msg.lower(), (seen, msg))
            else:
                check(f"{kind} : accepté si la vérification est désactivée", bool(seen), msg)


if __name__ == "__main__":
    with Server():
        keys = main_tests()
    # chaque redémarrage remet les compteurs d'essais à zéro
    with Server():
        mfa_tests(*keys)
    with Server():
        burst_test()
    with Server():
        burst_password_test()
    migration_test()
    asyncio.run(tls_tests())
    TMP.cleanup()
    print(f"\n{len(failures)} échec(s)" if failures else "\nTous les tests passent")
    sys.exit(bool(failures))
