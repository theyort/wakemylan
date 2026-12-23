"""Installation : python tests/test_deploy.py

Lance les vrais scripts de deploy/ dans un dossier temporaire : sudo, systemctl, curl… sont remplacés par des
commandes factices et les chemins du système (/etc/systemd, /mnt) sont redirigés. Rien n'est installé."""
import http.server
import os
import re
import sqlite3
import subprocess
import sys
import tempfile
import threading
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
failures = []


def check(label, ok, detail=""):
    print("  ok    " if ok else "  ÉCHEC ", label, "" if ok else detail)
    if not ok:
        failures.append(label)


class Box:
    """Installation isolée : copie des scripts, commandes factices en tête du PATH, journal des appels."""
    def __init__(self, tmp: Path):
        self.dir, self.bin, self.etc = tmp / "wakemylan", tmp / "bin", tmp / "etc"
        for d in (self.dir / "deploy", self.dir / "tools", self.dir / ".venv/bin", self.bin, self.etc, tmp / "mnt"):
            d.mkdir(parents=True)
        self.tmp, self.log = tmp, tmp / "appels.txt"
        self.unit = self.etc / "wakemylan.service"
        for f in ("deploy/install.sh", "deploy/cle-usb.sh", "deploy/wakemylan.service", "tools/migrate-to-wakemylan.sh"):
            text = (ROOT / f).read_text().replace("/etc/systemd/system", str(self.etc)).replace("/mnt/wakemylan", f"{tmp}/mnt/wakemylan")
            assert f.endswith(".service") or "/etc/systemd" not in text
            (self.dir / f).write_text(text)
        # seul « python - <fichiers> » (copie de la base) est réellement exécuté ; pip ne l'est pas
        self.stub(self.dir / ".venv/bin/python", f'[ "$1" = - ] && exec {sys.executable} "$@"; exit 0')
        self.stub("sudo", 'exec "$@"')
        self.stub("sleep", "exit 0")
        self.stub("hostname", 'case "${1:-}" in -I) echo "192.0.2.7 " ;; *) echo essai ;; esac')

    def stub(self, name, body):
        p = name if isinstance(name, Path) else self.bin / name
        p.write_text(f'#!/bin/bash\necho "{p.name} $*" >> "{self.log}"\n{body}\n')
        p.chmod(0o755)

    def service(self, env="", answers="http://127.0.0.1:8088", active=True):
        """systemctl : réglages du service ; curl : l'interface ne répond qu'à l'adresse indiquée."""
        self.stub("systemctl", f"""case "$1" in
  show) [ -f "{self.unit}" ] || exit 0; case "$*" in *Environment*) echo '{env}' ;; *User*) id -un ;; esac ;;
  is-active) exit {0 if active else 3} ;;
esac""")
        self.stub("curl", f'for a; do last=$a; done; case "$*" in *oui.csv*) while [ $# -gt 0 ]; do [ "$1" = -o ] && echo x > "$2"; shift; done; exit 0 ;; esac\n'
                          f'[ "$last" = "{answers}/api/auth/state" ]')

    def database(self, path: Path):
        path.mkdir(parents=True, exist_ok=True)
        c = sqlite3.connect(path / "wakemylan.db")
        c.execute("CREATE TABLE essai(x)")
        c.execute("INSERT INTO essai VALUES(42)")
        c.commit()
        c.close()

    def run(self, script="deploy/install.sh", *args):
        self.log.write_text("")
        env = {"PATH": f"{self.bin}:{os.environ['PATH']}", "HOME": str(self.tmp), "LANG": "C.UTF-8"}
        r = subprocess.run(["bash", str(self.dir / script), *args], capture_output=True, text=True, env=env, timeout=60, stdin=subprocess.DEVNULL)
        return r.returncode, r.stdout + r.stderr


def copies(folder: Path):
    out = []
    for f in sorted(folder.glob("backups/avant-maj-*.db")):
        c = sqlite3.connect(f)
        out.append(c.execute("SELECT x FROM essai").fetchone()[0])
        c.close()
    return out


def install_tests(tmp):
    print("Installation du service")
    b = Box(tmp / "a")
    b.service()
    code, out = b.run()
    unit = b.unit.read_text() if b.unit.exists() else ""
    group = subprocess.run(["id", "-gn"], capture_output=True, text=True).stdout.strip()
    check("première installation", code == 0 and "✓ WakeMyLAN : http://192.0.2.7:8088" in out, out)
    check("groupe du compte dans le service, aucun repère oublié", f"\nGroup={group}\n" in unit and not re.search(r"@[A-Z]+@", unit), unit[:300])
    check("pas d'alerte sur la copie de la base", "Aucune base" not in out)
    b.database(b.dir / "data")
    code, out = b.run()
    check("mise à jour : base copiée avant", code == 0 and copies(b.dir / "data") == [42], out)

    print("Port, adresse et dossier changés par « systemctl edit »")
    b.service("WAKEMYLAN_DATA_DIR=/x WAKEMYLAN_PORT=8088 WAKEMYLAN_PORT=8090", "http://127.0.0.1:8090")
    data = b.tmp / "mes donnees"
    b.database(data)
    b.service(f'"WAKEMYLAN_DATA_DIR={data}" WAKEMYLAN_PORT=8088 WAKEMYLAN_PORT=8090', "http://127.0.0.1:8090")
    b.unit.write_text("ancienne unité")
    code, out = b.run()
    check("port changé : mise à jour réussie, nouvelle unité gardée", code == 0 and "[Service]" in b.unit.read_text()
          and not Path(f"{b.unit}.bak").exists() and "http://192.0.2.7:8090" in out, out)
    check("base copiée dans le dossier choisi, et protégée", copies(data) == [42] and data.stat().st_mode & 0o777 == 0o700, copies(data))
    b.service("WAKEMYLAN_HOST=192.0.2.5", "http://192.0.2.5:8088")
    code, out = b.run()
    check("adresse d'écoute précise", code == 0 and "✓ WakeMyLAN : http://192.0.2.5:8088" in out, out)
    b.service("WAKEMYLAN_HOST=2001:db8::5", "http://[2001:db8::5]:8088")
    check("adresse IPv6", b.run()[0] == 0)
    b.service(f"WAKEMYLAN_DATA_DIR={b.tmp}/vide")
    code, out = b.run()
    check("aucune base trouvée pendant une mise à jour : signalé", code == 0 and "Aucune base trouvée" in out, out)

    print("Nouvelle version qui ne démarre pas")
    b.service("WAKEMYLAN_PORT=8090", "http://127.0.0.1:8088", active=False)       # un autre programme répond sur 8088
    b.unit.write_text("ancienne unité")
    code, out = b.run()
    check("ancienne unité remise, échec annoncé", code == 1 and b.unit.read_text() == "ancienne unité" and "8090" in out, out)

    print("Migration depuis wol-watchdog")
    b.service("WAKEMYLAN_PORT=8090", "http://127.0.0.1:8090")
    code, out = b.run("tools/migrate-to-wakemylan.sh", "--dry-run")
    check("déjà migré : rien n'est fait", code == 0 and "Déjà migré" in out, out)
    old = b.dir.rename(b.tmp / "wol-watchdog")
    b.dir = old
    code, out = b.run("tools/migrate-to-wakemylan.sh", "--dry-run")
    check("simulation : rien n'est déplacé, bonne adresse", code == 0 and old.is_dir() and "curl http://127.0.0.1:8090/" in out, out)


def usb_tests(tmp):
    print("Clé USB")
    b = Box(tmp / "u")
    b.service()
    dev, mount = "/dev/faux1", b.tmp / "mnt/wakemylan"
    b.stub("id", 'case "$*" in -u) echo 0 ;; -u*|-g*) echo 1234 ;; *) echo essai ;; esac')
    b.stub("lsblk", f'case "$*" in *TRAN*) echo "/dev/faux usb" ;; *) echo {dev} ;; esac')
    b.stub("blkid", 'case "$*" in *TYPE*) echo ext4 ;; *) echo 1234-ABCD ;; esac')
    b.stub("systemd-escape", "echo dev-faux.device")
    b.stub("install", "exit 0")

    def mounted(target):
        b.stub("findmnt", f'case "$*" in *"-S {dev}"*) printf "%s\\n" {target!r} ;; esac')
    mounted("/media/pi/USB DISK $(touch piege)")
    code, out = b.run("deploy/cle-usb.sh")
    check("clé déjà montée : commande de démontage sûre", code == 1 and f"(sudo umount {dev})" in out and "\\x20" not in out, out)
    mounted("")
    mount.mkdir(parents=True)
    code, out = b.run("deploy/cle-usb.sh")
    calls = b.log.read_text()
    check("dossier réservé créé sur la clé", code == 0 and f"install -d -m 700 -o 1234 -g 1234 {mount}/wakemylan-essai" in calls, out + calls)
    target = b.tmp / "systeme"
    target.mkdir()
    (mount / "wakemylan-essai").symlink_to(target)
    code, out = b.run("deploy/cle-usb.sh")
    check("lien symbolique posé sur la clé : refusé", code == 1 and "n'est pas un dossier" in out and "install" not in b.log.read_text().split(), out)


def docker_tests():
    print("Image Docker")
    command = re.search(r'HEALTHCHECK.*?CMD python -c "(.+?)" \|\| exit 1', (ROOT / "Dockerfile").read_text(), re.S).group(1)

    class H(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200 if self.path == "/api/auth/state" else 404)
            self.end_headers()

        def log_message(self, *a):
            pass
    srv = {h: http.server.ThreadingHTTPServer((h, 0), H) for h in ("127.0.0.1", "127.0.0.2")}
    for s in srv.values():
        threading.Thread(target=s.serve_forever, daemon=True).start()

    def health(host, listening):
        env = {**os.environ, "WAKEMYLAN_PORT": str(srv[listening].server_port)}
        env.pop("WAKEMYLAN_HOST", None)
        if host is not None:
            env["WAKEMYLAN_HOST"] = host
        return subprocess.run([sys.executable, "-c", command], env=env, capture_output=True).returncode == 0
    check("contrôle de santé : adresse par défaut", all(health(h, "127.0.0.1") for h in (None, "", "0.0.0.0")))
    check("contrôle de santé : adresse précise", health("127.0.0.2", "127.0.0.2"))
    check("contrôle de santé : interface muette détectée", not health("127.0.0.1", "127.0.0.2"))

    workflow = (ROOT / ".github/workflows/docker.yml")
    if workflow.exists():
        text = workflow.read_text()
        uses = re.findall(r"uses: *(\S+)", text)
        check("actions GitHub figées sur un commit", uses and all(re.search(r"@[0-9a-f]{40}$", u) for u in uses), uses)
        # première version majeure de chaque action qui n'utilise plus Node.js 20, abandonné par GitHub
        node24 = {"actions/checkout": 5, "actions/setup-python": 6, "docker/setup-buildx-action": 4,
                  "docker/setup-qemu-action": 4, "docker/login-action": 4, "docker/metadata-action": 6,
                  "docker/build-push-action": 7}
        found = re.findall(r"uses: *([^@\s]+)@[0-9a-f]{40}  # v(\d+)\.\d+\.\d+$", text, re.M)
        old = [f"{name} v{major}" for name, major in found if int(major) < node24.get(name, 10 ** 6)]
        check("actions GitHub sur Node.js 24, version en commentaire", len(found) == len(uses) and not old, old or uses)
        check("une seule version de chaque action", len({u.split("@")[0] for u in uses}) == len(set(uses)), uses)
        # sans ces réglages, l'e-mail de la personne qui envoie le code se retrouve dans des fichiers publics
        builds = re.findall(r"uses: docker/build-push-action@.*?(?=\n      - |\n  \w|\Z)", text, re.S)
        check("e-mail absent des fichiers publiés", all(x in text for x in (
            "BUILDX_METADATA_PROVENANCE: disabled", "DOCKER_BUILD_RECORD_UPLOAD: false", "DOCKER_BUILD_SUMMARY: false"))
            and len(builds) == 2 and all("provenance: false" in b for b in builds), builds)


def names(file):
    lines = [x.strip() for x in (ROOT / file).read_text().splitlines() if x.strip() and not x.startswith("#")]
    return {re.sub(r"[-_.]+", "-", re.split(r"[=<>; \[]", x)[0]).lower() for x in lines}


def dependency_tests():
    print("Bibliothèques Python")
    # GitHub (alertes Dependabot) ne lit que requirements.txt : chaque version doit y être exacte
    lines = [x for x in (ROOT / "requirements.txt").read_text().splitlines() if x.strip() and not x.startswith("#")]
    loose = [x for x in lines if not re.fullmatch(r"[A-Za-z0-9._-]+==[0-9][0-9A-Za-z.]*", x)]
    check("requirements.txt : versions exactes seulement", lines and not loose, loose)
    check("toutes les bibliothèques utilisées y figurent", not names("requirements.in") - names("requirements.txt"),
          names("requirements.in") - names("requirements.txt"))
    used = [f for f in ("Dockerfile", "deploy/install.sh", ".github/workflows/docker.yml", "tools/freeze_deps.py")
            if (ROOT / f).exists() and "constraints.txt" in (ROOT / f).read_text()]
    check("plus aucune référence à l'ancien fichier", not used and not (ROOT / "constraints.txt").exists(), used)


def notice_tests():
    print("Licences des composants")
    known = set(re.findall(r"^\| ([^|]+?) \|", (ROOT / "THIRD-PARTY-NOTICES.md").read_text(), re.M))
    known = {re.sub(r"[-_.]+", "-", k).lower() for k in known}
    pins = names("requirements.txt")
    check("toutes les bibliothèques installées sont citées", pins and not pins - known, pins - known)
    texts = (ROOT / "app/static/vendor/LICENSES.txt").read_text()
    files = [f.name for f in (ROOT / "app/static/vendor").glob("*.js")]
    check("texte de licence de chaque fichier de l'interface", files and all(n in texts for n in files)
          and texts.count("Permission is hereby granted") == 4, files)


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as t:
        if os.getuid() == 0:
            print("  (scripts d'installation non testés en root)")
        else:
            install_tests(Path(t))
            usb_tests(Path(t))
        docker_tests()
        dependency_tests()
        notice_tests()
    print(f"\n{len(failures)} échec(s)" if failures else "\nTous les tests passent")
    sys.exit(bool(failures))
