"""Tests de sécurité sur une instance isolée (dossier temporaire, port local) : python tests/test_hardening.py

Chaque test correspond à un point de la revue corrigé dans la 0.30.2. Aucune donnée réelle n'est utilisée et
rien n'est envoyé hors de cette machine."""
import json
import os
import re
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
TMP = tempfile.TemporaryDirectory()
DATA = Path(TMP.name)
os.environ["WAKEMYLAN_DATA_DIR"] = str(DATA)
from fastapi import HTTPException                                              # noqa: E402

from app import mfa                                                            # noqa: E402
from app.api import MonitorIn                                                  # noqa: E402
from app.auth import LoginGuard                                                # noqa: E402
from app.checks import CONFIG_DEFAULTS, clean_config                                            # noqa: E402
from app.notify import TYPES as NOTIFIER_TYPES                                                 # noqa: E402
from app.config import SETTING_RANGES                                          # noqa: E402

with socket.socket() as _s:
    _s.bind(("127.0.0.1", 0))
    PORT = _s.getsockname()[1]
API = f"http://127.0.0.1:{PORT}/api"
failures = []


def check(label, ok, detail=""):
    print("  ok    " if ok else "  ÉCHEC ", label, "" if ok else detail)
    if not ok:
        failures.append(label)


class Trap(BaseHTTPRequestHandler):
    """Serveur choisi par un attaquant : note les secrets reçus."""
    seen: list = []

    def log_message(self, *a):
        pass

    def do_POST(self):
        self.rfile.read(int(self.headers.get("Content-Length") or 0))
        Trap.seen.append(self.headers.get("Authorization"))
        self.send_response(204)
        self.end_headers()
    do_GET = do_POST


_trap = ThreadingHTTPServer(("127.0.0.1", 0), Trap)
threading.Thread(target=_trap.serve_forever, daemon=True).start()
TRAP = f"http://127.0.0.1:{_trap.server_address[1]}"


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


def setting(key):
    r = sql("SELECT value FROM settings WHERE key=?", key)
    return json.loads(r[0][0]) if r else None


def client():
    return httpx.Client(base_url=API, timeout=30)


def raw(c, method, path, text, **headers):
    return c.request(method, path, content=text, headers={"Content-Type": "application/json", **headers}).status_code


# ----------------------------------------------------------------------------------------- essais de mot de passe
def duration_tests():
    print("Durées des formulaires : mêmes limites que le serveur")
    src = "".join((ROOT / "app/static/js/views" / f).read_text() for f in ("monitors.js", "settings.js"))
    form = {name: (int(lo), int(hi), int(base or 1)) for name, lo, hi, base in re.findall(
        r'<duration-input v-model="[\w.]*?(\w+)" :min="(\d+)" :max="(\d+)"(?: :base="(\d+)")?></duration-input>', src)}
    bounds = {}
    for name in ("interval", "wol_cooldown"):
        meta = {type(m).__name__: m for m in MonitorIn.model_fields[name].metadata}
        bounds[name] = (meta["Ge"].ge, meta["Le"].le, 1)
    for name in ("scan_interval", "offline_after", "influx_interval"):
        bounds[name] = (*SETTING_RANGES[name], 1)

    def accepted(minutes):
        try:
            clean_config("opnsense", {"max_age": minutes})
            return True
        except ValueError:
            return False
    lo, hi, base = form.get("max_age", (0, 0, 0))
    bounds["max_age"] = (lo, hi, 60) if [accepted(x) for x in (lo - 1, lo, hi, hi + 1)] == [False, True, True, False] else None
    check("limites identiques pour chaque durée", form == bounds, (form, bounds))
    seconds = re.findall(r"<span>([^<>{}]*) \(s\)</span>", src)
    check("seul le délai d'attente se saisit encore en secondes", seconds == ["Délai d'attente"], seconds)


def form_tests():
    print("Réglages par défaut du formulaire : mêmes champs que le serveur")
    src = (ROOT / "app/static/js/views/monitors.js").read_text()
    block = src[src.index("const CONFIG_DEFAULTS = {"):]
    block = block[:block.index("\n};")]
    form = {name: set(re.findall(r"(\w+):", fields)) for name, fields in re.findall(r"\n  (\w+): \{(.*?)\}", block, re.S)}
    server = {name: set(fields) for name, fields in CONFIG_DEFAULTS.items()}
    check("un champ oublié d'un côté serait perdu à l'enregistrement", form == server,
          {k: form.get(k, set()) ^ server.get(k, set()) for k in form | server if form.get(k) != server.get(k)})
    page = (ROOT / "app/static/js/views/notifications.js").read_text()
    block = page[page.index("const DEFAULTS = {"):]
    form = {name: set(re.findall(r"(\w+): '", fields)) for name, fields in re.findall(r"\n  (\w+): \{(.*?)\}", block[:block.index("\n};")])}
    server = {name: set(spec["defaults"]) for name, spec in NOTIFIER_TYPES.items()}
    missing = [f"{name}.{k}" for name, keys in server.items() for k in keys if f"f.config.{k}" not in page[page.index(f"f.type === '{name}'"):]]
    check("canaux de notification : mêmes champs que le serveur, tous dans le formulaire", form == server and not missing, missing or form)
    views = {n: (ROOT / f"app/static/js/views/{n}.js").read_text() for n in ("monitors", "maintenances", "statuspages")}
    used = {n: text.count("pickTree(") for n, text in views.items()}
    check("choix d'un moniteur ou d'un groupe : rangé selon la hiérarchie", used == {"monitors": 2, "maintenances": 1, "statuspages": 1}, used)
    label = re.search(r"treeLabel = .*", (ROOT / "app/static/js/store.js").read_text()).group()
    check("liste déroulante : retrait visible dès le premier niveau", re.search(r"repeat\([4-9] \* depth\)", label), label)
    page = (ROOT / "app/static/js/views/wol.js").read_text()
    watched = page[page.index("    watched() {"):page.index("    rows() {")]
    check("page Wake-on-LAN : machines réveillées par les moniteurs, avant le journal", "if (m.wol_enabled)" in watched
          and 0 < page.find('x in watched"') < page.index("<h2>Journal des réveils</h2>"))


def guard_tests():
    print("Essais de mot de passe depuis une adresse partagée")
    g, ip = LoginGuard(), "192.0.2.7"

    def attempt(user, good):
        try:
            counted = g.attempt(ip, user)
        except HTTPException:
            return "bloqué"
        if good:
            g.success(ip, user, counted)
        return "ok"
    attempt("admin", True)                              # adresse déjà utilisée par l'administrateur
    tries = 0
    for _ in range(10):
        for _ in range(4):
            tries += attempt("admin", False) == "ok"
        attempt("lecteur", True)                        # connexion à son propre compte entre deux séries
    check("se connecter à son compte n'efface pas les essais sur un autre", tries <= LoginGuard.MAX_FAILS, tries)

    g = LoginGuard()
    for _ in range(4):
        attempt("admin", False)
    check("bon mot de passe au 5e essai : accepté", attempt("admin", True) == "ok")
    check("et ses propres fautes de frappe sont oubliées", not g.fails.get(f"ip:{ip}") and not g.locked, dict(g.fails))
    for _ in range(4):
        attempt("lecteur", False)
    check("compteurs repartis de zéro", attempt("lecteur", True) == "ok")
    for i in range(5):
        try:
            g.attempt("198.51.100.9", "admin")
        except HTTPException:
            pass
    check("identifiant bloqué par des essais venus d'ailleurs : son adresse habituelle passe", attempt("admin", True) == "ok")

    g = LoginGuard()
    done = 0
    for _ in range(4):                                  # codes MFA : même règle
        for _ in range(3):
            try:
                g.attempt(ip, mfa_user=1)
                done += 1
            except HTTPException:
                pass
        attempt("lecteur", True)
    check("codes MFA : même règle", done <= LoginGuard.MAX_FAILS, done)


# ----------------------------------------------------------------------------------------- requêtes
def request_tests(admin):
    print("Requêtes sans compte")
    anon = client()
    big = json.dumps({"a": "x" * 3_000_000})
    check("import de 3 Mo : refusé avant lecture", raw(anon, "POST", "/backup/import", big) == 413)
    check("connexion : 64 Ko au plus", raw(anon, "POST", "/auth/login", json.dumps({"username": "x" * 70_000, "password": "y"})) == 413)
    check("écriture sans session : refusée avant lecture du contenu", raw(anon, "POST", "/backup/import", "pas du JSON") == 401
          and raw(anon, "PUT", "/settings", "{") == 401)
    check("administrateur : import de plus d'1 Mo lu", raw(admin, "POST", "/backup/import", big) == 400)

    print("Contenus mal formés")
    codes = {
        "moitié de caractère": raw(anon, "POST", "/auth/login", '{"username": "\\ud800", "password": "x"}'),
        "NaN": raw(anon, "POST", "/auth/login", '{"username": NaN, "password": "x"}'),
        "origine illisible": raw(anon, "POST", "/auth/login", '{"username": "a", "password": "b"}', Origin="http://["),
        "nouveau compte": raw(admin, "POST", "/users", '{"username": "z", "password": "mot-de-\\ud800passe", "role": "viewer"}'),
        "paramètre": raw(admin, "PUT", "/settings", '{"notify_lang": "\\ud800"}'),
        "secret": raw(admin, "PUT", "/settings", '{"influx_token": "\\ud800"}'),
    }
    check("refusés sans erreur interne", all(400 <= c < 500 for c in codes.values()), codes)
    r = anon.post("/auth/login", json={"username": "", "password": "mon-secret"})
    check("une erreur de saisie ne répète pas la valeur reçue", r.status_code == 422 and "mon-secret" not in r.text
          and r.json()["detail"][0]["msg"], r.text)
    check("code MFA en chiffres non latins : simplement faux", mfa.verify_totp(mfa.new_secret(), "١٢٣٤٥٦") is None)

    print("Réglages d'une sonde")
    body = '{"name": "piège", "type": "mysql", "target": "127.0.0.1", "interval": 3600, "enabled": false, "config": {"username": "%s"}}'
    check("caractères non enregistrables refusés", raw(admin, "POST", "/monitors", body % "\\ud800") in (400, 422))
    check("moniteurs et export toujours lisibles", admin.get("/monitors").status_code == 200
          and admin.get("/backup/export").status_code == 200)


# ----------------------------------------------------------------------------------------- secrets
def secret_tests(admin, op):
    print("Secrets liés à leur serveur")
    put = lambda **kw: admin.put("/settings", json=kw)                                                         # noqa: E731
    r = put(influx_url="http://127.0.0.1:9", influx_token="JETON-REEL", influx_password="MDP-REEL", influx_bucket="b")
    check("réglages InfluxDB enregistrés", r.status_code == 200, r.text)
    test = lambda **kw: admin.post("/settings/influx/test", json=kw)                                           # noqa: E731
    check("autre serveur sans secret : refusé", test(influx_url=TRAP).status_code == 400)
    test(influx_url=TRAP, influx_password=None)
    test(influx_url=TRAP, influx_password="x")
    check("autre serveur avec un seul des deux secrets : l'autre n'est pas envoyé", not any(Trap.seen), Trap.seen)
    r = admin.post("/backup/import", json={"app": "wakemylan", "format": 1, "settings": {
        "influx_url": TRAP, "influx_password": "x"}})
    check("import : le jeton en place ne suit pas un changement de serveur", r.status_code == 200
          and setting("influx_token") == "" and setting("influx_password") == "x", (r.text, setting("influx_token")))
    put(omada_url="https://192.0.2.4", omada_client_secret="S", opnsense_url="https://192.0.2.5", opnsense_secret="S")
    check("https vers http : secret à ressaisir", put(omada_url="http://192.0.2.4").status_code == 400
          and put(opnsense_url="http://192.0.2.5").status_code == 400)
    check("adresse effacée : possible sans ressaisir", put(omada_url="").status_code == 200)
    check("puis une autre adresse : secret à ressaisir", put(omada_url="https://192.0.2.6").status_code == 400)

    print("Adresses mal écrites")
    bad = {k: put(**{k: v}).status_code for k, v in (("public_url", "https://[wake.lan]"), ("public_url", "http://[::1"),
           ("opnsense_url", "https://192.0.2.5:abc"), ("influx_url", "http://"))}
    check("refusées à la saisie", set(bad.values()) == {400}, bad)
    r = admin.post("/backup/import", json={"app": "wakemylan", "format": 1, "settings": {"public_url": "https://[wake.lan]"}})
    check("refusées à l'import", r.status_code == 400, r.text)
    check("adresse correcte acceptée", put(public_url="https://wake.example:8443/").status_code == 200
          and setting("public_url") == "https://wake.example:8443")

    print("Export sans secrets")
    put(influx_url="http://compte:MDP-ADRESSE@192.0.2.8:8086", influx_token="J2", influx_password="P2")
    chan = {"name": "Signal", "type": "signal", "enabled": False,
            "config": {"server": "http://moi:MDP-SIGNAL@192.0.2.9:8080", "number": "+33600000000", "recipients": "+33600000001"}}
    r = admin.post("/notifiers", json=chan)
    check("canal créé", r.status_code == 200, r.text)
    exported = admin.get("/backup/export").text
    check("aucun mot de passe d'adresse", "MDP-ADRESSE" not in exported and "MDP-SIGNAL" not in exported)
    r = admin.post("/backup/import", content=exported, headers={"Content-Type": "application/json"})
    server = json.loads(sql("SELECT config FROM notifiers WHERE name='Signal'")[0][0])["server"]
    check("réimporté sur place : adresses et secrets gardés", r.status_code == 200 and "MDP-SIGNAL" in server
          and "MDP-ADRESSE" in setting("influx_url") and setting("influx_token") == "J2", (r.text, server, setting("influx_url")))
    r = test()
    check("message d'erreur InfluxDB sans mot de passe", r.status_code == 400 and "MDP-ADRESSE" not in r.text, r.text)

    print("Fusion d'appareils")
    now = time.time()
    for did, mac, ip in ((901, "02:00:5e:30:00:01", "192.0.2.21"), (902, "02:00:5e:30:00:02", "192.0.2.22"),
                         (903, "02:00:5e:30:00:03", "192.0.2.23")):
        sql("INSERT INTO devices(id, mac, ip, first_seen, last_seen, online) VALUES(?,?,?,?,?,1)", did, mac, ip, now, now + did, write=True)
    r = admin.post("/monitors", json={"name": "Redis", "type": "redis", "device_id": 901, "interval": 3600, "enabled": False,
                                      "config": {"port": 6379, "password": "MDP-REDIS"}})
    check("sonde avec mot de passe créée", r.status_code == 200, r.text)
    codes = [op.post(f"/devices/{a}/merge", json={"other": b}).status_code for a, b in ((901, 902), (902, 901))]
    check("opérateur : refusée dans les deux sens (le mot de passe partirait ailleurs)", codes == [403, 403], codes)
    check("opérateur : autorisée sans mot de passe enregistré", op.post("/devices/902/merge", json={"other": 903}).status_code == 200)
    check("administrateur : autorisée", admin.post("/devices/901/merge", json={"other": 902}).status_code == 200)


def main():
    guard_tests()
    duration_tests()
    form_tests()
    with Server():
        admin = client()
        admin.post("/auth/setup", json={"username": "admin", "password": "mot-de-passe-1"})
        secret = admin.post("/auth/mfa/setup").json()["secret"]
        admin.post("/auth/mfa/enable", json={"code": mfa._code_at(secret, int(time.time() // 30))})
        admin.put("/settings", json={"mfa_required_roles": "", "scan_interval": 3600})
        admin.post("/users", json={"username": "op", "password": "mot-de-passe-2", "role": "operator"})
        op = client()
        op.post("/auth/login", json={"username": "op", "password": "mot-de-passe-2"})
        request_tests(admin)
        secret_tests(admin, op)
    print("Adresse publique mal écrite, déjà enregistrée")
    sql("INSERT OR REPLACE INTO settings(key, value) VALUES('public_url', ?)", json.dumps("https://[wake.lan]"), write=True)
    with Server():
        codes = [httpx.get(API + "/auth/state").status_code, httpx.get(f"http://127.0.0.1:{PORT}/").status_code,
                 admin.put("/settings", json={"public_url": ""}).status_code]
        check("l'application reste utilisable et l'adresse corrigeable", codes == [200, 200, 200], codes)
    errors = [x for x in (DATA / "sortie.txt").read_text().splitlines() if "Traceback" in x or "Erreur interne" in x]
    check("aucune erreur interne dans le journal", not errors, errors[:5])


if __name__ == "__main__":
    main()
    TMP.cleanup()
    print(f"\n{len(failures)} échec(s)" if failures else "\nTous les tests passent")
    sys.exit(bool(failures))
