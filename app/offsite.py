"""Copie des sauvegardes quotidiennes hors de la carte SD : partage réseau (SMB) ou clé USB.

La base est déjà sauvegardée chaque jour dans data/backups ; ce module recopie ces fichiers ailleurs, car
une carte en panne emporterait aussi les sauvegardes. Les copies manquées (NAS éteint, clé retirée) sont
rattrapées au passage suivant (toutes les heures).

  - Partage réseau : client SMB 2/3 intégré, sans montage ni droits root (donc aussi sous Docker).
  - Clé USB : elle doit être montée par le système (deploy/cle-usb.sh). Rien n'est jamais écrit si la
    clé est absente : sinon la copie remplirait la carte SD, dans le point de montage vide.

Chaque installation écrit dans son propre dossier « wakemylan-<nom de la machine> », et seuls les fichiers
« wakemylan-AAAA-MM-JJ.db » de ce dossier sont remplacés ou supprimés.
"""
import asyncio
import errno
import json
import logging
import os
import re
import shutil
import socket
import stat
import threading
import time
from pathlib import Path

from .config import DATA_DIR
from .db import db

log = logging.getLogger(__name__)

STATE_PATH = DATA_DIR / "backup-copy.json"
SETTING_KEYS = ("backup_copy_mode", "backup_copy_keep", "backup_smb_path", "backup_smb_username",
                "backup_smb_password", "backup_usb_path")
DAILY_RE = re.compile(r"wakemylan-\d{4}-\d\d-\d\d\.db")
FOLDER = "wakemylan-" + (re.sub(r"[^A-Za-z0-9_-]", "-", socket.gethostname().split(".")[0])[:40] or "serveur")
PART = ".wakemylan-copie.part"           # fichier en cours d'écriture, renommé une fois complet
CHUNK = 1 << 20
PERIOD = 3600                            # rattrapage des copies manquées
RUN_TIMEOUT = 1800
TEST_TIMEOUT = 40
ALERT_AFTER = 3 * 86400                  # alerte du tableau de bord : aucune copie réussie depuis ce délai


class CopyError(Exception):
    """Erreur expliquée à l'utilisateur."""


# --------------------------------------------------------------------------------------- partage réseau
def parse_smb(text: str) -> tuple[str, int, str, list[str]]:
    r"""« //nas/partage/dossier », « \\nas\partage » ou « smb://nas:445/partage » -> hôte, port, partage, dossiers."""
    raw = (text or "").strip().replace("\\", "/")
    raw = re.sub(r"^smb:", "", raw, flags=re.I)
    parts = [p for p in raw.split("/") if p]
    if len(parts) < 2:
        raise CopyError("Partage réseau attendu sous la forme //serveur/partage/dossier")
    m = re.fullmatch(r"([A-Za-z0-9][A-Za-z0-9._-]{0,252})(?::(\d{1,5}))?", parts[0])
    port = int(m.group(2) or 445) if m else 0
    if not m or not 1 <= port <= 65535:
        raise CopyError("Nom ou adresse du serveur de partage invalide")
    if any(p in (".", "..") or re.search(r'[<>:"|?*\x00-\x1f]', p) for p in parts[1:]):
        raise CopyError("Nom de partage ou de dossier invalide")
    return m.group(1), port, parts[1], parts[2:]


NT_ERRORS = {
    0xC000006D: "Nom d'utilisateur ou mot de passe refusé par le serveur de partage",
    0xC000006E: "Compte refusé par le serveur de partage (restriction de connexion)",
    0xC0000072: "Compte désactivé sur le serveur de partage",
    0xC0000234: "Compte verrouillé sur le serveur de partage",
    0xC0000071: "Mot de passe expiré sur le serveur de partage",
    0xC00000CC: "Partage introuvable sur le serveur",
    0xC0000225: "Partage introuvable sur le serveur",
    0xC0000022: "Accès refusé : ce compte n'a pas le droit d'écrire dans ce dossier",
    0xC00000A2: "Accès refusé : ce compte n'a pas le droit d'écrire dans ce dossier",
    0xC000007F: "Plus de place sur le partage réseau",
}


def _nt_status(e: BaseException) -> int | None:
    code = getattr(e, "ntstatus", None)
    if code is None:
        m = re.search(r"0x(c[0-9a-f]{7})", str(e), re.I)
        code = int(m.group(1), 16) if m else None
    return code


class SmbTarget:
    part = PART

    def __init__(self, cfg: dict):
        self.host, self.port, self.share, self.dirs = parse_smb(cfg["backup_smb_path"])
        if not cfg["backup_smb_username"]:
            raise CopyError("Renseignez le nom d'utilisateur du partage réseau")
        self.user, self.password = cfg["backup_smb_username"], cfg["backup_smb_password"]
        self.connections: dict = {}
        self.aborted = False

    @property
    def label(self) -> str:
        return "//" + "/".join([self.host, self.share, *self.dirs, FOLDER])

    def _path(self, *names: str) -> str:
        return "\\\\" + "\\".join([self.host, self.share, *self.dirs, FOLDER, *names])

    def _call(self, fn: str, *args, **kw):
        # chargé à la première utilisation : la mémoire n'est occupée que si cette fonction sert
        logging.getLogger("smbprotocol").setLevel(logging.ERROR)
        logging.getLogger("smbclient").setLevel(logging.ERROR)
        import smbclient
        if self.aborted:
            raise CopyError("Copie interrompue")
        return getattr(smbclient, fn)(*args, username=self.user, password=self.password, port=self.port,
                                      connection_cache=self.connections, connection_timeout=15, **kw)

    def explain(self, e: BaseException) -> str:
        text = NT_ERRORS.get(_nt_status(e))
        if text:
            return text
        if isinstance(e, ValueError) and "Failed to connect" in str(e):
            return f"Serveur de partage injoignable : {self.host} (port {self.port})"
        return f"Erreur du partage réseau : {str(e)[:200] or type(e).__name__}"

    def __enter__(self):
        try:
            # partage vérifié d'abord, puis un dossier à la fois : smbclient.makedirs tourne sans fin quand
            # le partage lui-même n'existe pas
            base = f"\\\\{self.host}\\{self.share}"
            self._call("stat", base)
            for d in [*self.dirs, FOLDER]:
                base += "\\" + d
                try:
                    self._call("mkdir", base)
                except OSError as e:
                    if e.errno != errno.EEXIST and not self._is_dir(base):      # parent en lecture seule
                        raise
        except BaseException:
            self.__exit__()
            raise
        return self

    def _is_dir(self, path: str) -> bool:
        try:
            return stat.S_ISDIR(self._call("stat", path).st_mode)
        except OSError:
            return False

    def __exit__(self, *exc):
        for c in list(self.connections.values()):
            try:
                c.disconnect(timeout=10)
            except Exception:                       # connexion déjà perdue
                try:
                    c.transport.close()
                except Exception:
                    pass

    def abort(self):
        """Débloque un échange sans réponse (serveur arrêté en cours de copie). La prise est coupée
        directement : transport.close() attendrait la fin de l'envoi bloqué."""
        self.aborted = True
        for c in list(self.connections.values()):
            try:
                c.transport._sock.shutdown(socket.SHUT_RDWR)
            except Exception:
                pass

    def list(self) -> dict[str, int]:
        return {e.name: e.smb_info.end_of_file for e in self._call("scandir", self._path())
                if DAILY_RE.fullmatch(e.name)}

    def write(self, name: str, chunks):
        size = 0
        with self._call("open_file", self._path(self.part), mode="wb") as f:
            for c in chunks:
                f.write(c)
                size += len(c)
        if self._call("stat", self._path(self.part)).st_size != size:
            raise CopyError("Copie incomplète sur le partage réseau")
        self._call("replace", self._path(self.part), self._path(name))

    def delete(self, name: str):
        self._call("remove", self._path(name))


# --------------------------------------------------------------------------------------- clé USB
def _disk(dev: str) -> str | None:
    """Disque (chemin /sys) portant le périphérique « majeur:mineur »."""
    p = Path(os.path.realpath(f"/sys/dev/block/{dev}"))
    if not p.exists():
        return None
    return str(p.parent if (p / "partition").exists() else p)


def _mounts() -> list[dict]:
    out = []
    for line in Path("/proc/self/mountinfo").read_text(errors="surrogateescape").splitlines():
        left, _, right = line.partition(" - ")
        f, r = left.split(" "), right.split(" ")
        path = re.sub(r"\\([0-7]{3})", lambda m: chr(int(m.group(1), 8)), f[4])
        out.append({"dev": f[2], "path": path, "ro": "ro" in f[5].split(","), "fstype": r[0]})
    return out


def _udev(dev: str) -> dict:
    try:
        text = Path(f"/run/udev/data/b{dev}").read_text(errors="replace")
    except OSError:
        return {}
    return dict(line[2:].split("=", 1) for line in text.splitlines() if line.startswith("E:") and "=" in line)


def usb_volumes() -> list[dict]:
    """Clés et disques USB : montés (utilisables) ou seulement branchés. Le disque du système et celui des
    données sont écartés : un Pi qui démarre sur un SSD USB ne doit pas se sauvegarder sur lui-même."""
    mounts = _mounts()
    st = os.stat(DATA_DIR).st_dev
    system = {_disk(f"{os.major(st)}:{os.minor(st)}")}
    system |= {_disk(m["dev"]) for m in mounts if m["path"] in ("/", "/usr", "/var", "/home")
               or m["path"].startswith("/boot")}
    system.discard(None)
    vols: dict[str, dict] = {}
    for m in mounts:
        disk = _disk(m["dev"])
        if not disk or "/usb" not in disk or disk in system or not os.path.isdir(m["path"]):
            continue
        old = vols.get(m["dev"])
        if old and len(old["path"]) <= len(m["path"]):
            continue
        sub = os.path.join(m["path"], FOLDER)
        try:
            usage = shutil.disk_usage(m["path"])
        except OSError:
            continue                                # clé arrachée : montage encore présent mais mort
        vols[m["dev"]] = {"dev": m["dev"], "path": m["path"], "label": _udev(m["dev"]).get("ID_FS_LABEL") or "",
                          "mounted": True, "size": usage.total, "free": usage.free, "writable": not m["ro"] and
                          os.access(sub if os.path.isdir(sub) else m["path"], os.W_OK | os.X_OK)}
    try:
        blocks = list(Path("/sys/class/block").iterdir())
    except OSError:
        blocks = []
    for b in blocks:
        try:
            dev = (b / "dev").read_text().strip()
            disk = _disk(dev)
            if dev in vols or not disk or "/usb" not in disk or disk in system:
                continue
            info = _udev(dev)
            if info.get("ID_FS_USAGE") == "filesystem":
                vols[dev] = {"dev": dev, "path": "", "label": info.get("ID_FS_LABEL") or b.name, "mounted": False,
                             "size": int((b / "size").read_text()) * 512, "free": 0, "writable": False}
        except (OSError, ValueError):
            continue
    return sorted(vols.values(), key=lambda v: (not v["mounted"], v["path"], v["label"]))


class UsbTarget:
    part = PART

    def __init__(self, cfg: dict):
        self.path = cfg["backup_usb_path"]
        if not self.path:
            raise CopyError("Choisissez la clé USB à utiliser")
        self.fd = self.root = None

    @property
    def label(self) -> str:
        return f"{self.path.rstrip('/')}/{FOLDER}"

    def explain(self, e: BaseException) -> str:
        code = getattr(e, "errno", None)
        if code == errno.ENOSPC:
            return "Plus de place sur la clé USB"
        if code in (errno.EPERM, errno.EACCES, errno.EROFS):
            return "Écriture refusée sur la clé USB : relancez le script cle-usb.sh (voir l'aide ci-dessous)"
        if code in (errno.ENOENT, errno.EIO, errno.ENXIO, errno.ENODEV, errno.ESTALE):
            return "Clé USB retirée ou illisible pendant la copie"
        return f"Erreur de la clé USB : {str(e)[:200] or type(e).__name__}"

    def __enter__(self):
        vol = next((v for v in usb_volumes() if v["mounted"] and v["path"] == self.path), None)
        if not vol:
            raise CopyError(f"Clé USB absente ou non montée : {self.path}")
        try:
            # tout passe par ce descripteur, vérifié : si la clé est retirée entre-temps, l'écriture échoue
            # au lieu d'atterrir sur la carte SD
            self.root = os.open(self.path, os.O_RDONLY | os.O_DIRECTORY)
            st = os.fstat(self.root).st_dev
            if f"{os.major(st)}:{os.minor(st)}" != vol["dev"]:
                raise CopyError(f"Clé USB absente ou non montée : {self.path}")
            try:
                os.mkdir(FOLDER, 0o700, dir_fd=self.root)
            except FileExistsError:
                pass
            self.fd = os.open(FOLDER, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=self.root)
        except BaseException:
            self.__exit__()
            raise
        return self

    def __exit__(self, *exc):
        for fd in (self.fd, self.root):
            if fd is not None:
                os.close(fd)
        self.fd = self.root = None

    def abort(self):
        pass

    def list(self) -> dict[str, int]:
        return {n: os.stat(n, dir_fd=self.fd, follow_symlinks=False).st_size
                for n in os.listdir(self.fd) if DAILY_RE.fullmatch(n)}

    def write(self, name: str, chunks):
        fd = os.open(self.part, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600, dir_fd=self.fd)
        with os.fdopen(fd, "wb") as f:
            for c in chunks:
                f.write(c)
            f.flush()
            os.fsync(f.fileno())                    # réellement écrit : la clé peut être retirée ensuite
        os.replace(self.part, name, src_dir_fd=self.fd, dst_dir_fd=self.fd)
        os.fsync(self.fd)

    def delete(self, name: str):
        os.unlink(name, dir_fd=self.fd)


TARGETS = {"smb": SmbTarget, "usb": UsbTarget}


# --------------------------------------------------------------------------------------- copie
def _chunks(path: Path, stop: threading.Event):
    with path.open("rb") as f:
        while data := f.read(CHUNK):
            if stop.is_set():
                raise CopyError("Copie interrompue")
            yield data


def sync(target, files: list[Path], keep: int, stop: threading.Event) -> dict:
    """Copie les sauvegardes manquantes (les plus récentes d'abord), puis retire les plus anciennes."""
    local = {p.name: p for p in files if DAILY_RE.fullmatch(p.name)}
    with target:
        remote = target.list()
        # le nom porte la date ; datée du futur (horloge fausse un jour), une copie compte comme la plus ancienne
        tomorrow = time.strftime("wakemylan-%Y-%m-%d.db", time.localtime(time.time() + 86400))
        order = lambda n: (n <= tomorrow, n)
        wanted = sorted(set(remote) | set(local), key=order, reverse=True)[:keep]
        # copies en trop retirées d'abord : elles libèrent de la place. La plus récente reste jusqu'à la fin
        latest = max(remote, key=order, default=None)
        for name in set(remote) - set(wanted) - {latest}:
            target.delete(name)
        copied = []
        for name in wanted:
            if name not in local:
                continue
            try:
                if remote.get(name) == local[name].stat().st_size:
                    continue
                target.write(name, _chunks(local[name], stop))
            except FileNotFoundError:
                if local[name].exists():
                    raise
                continue                            # sauvegarde locale supprimée entre-temps
            copied.append(name)
        if latest and latest not in wanted:
            target.delete(latest)
        return {"copied": copied, "files": sorted(target.list(), reverse=True)}


def probe(target) -> None:
    """Essai : connexion, création du dossier, écriture et suppression d'un petit fichier."""
    name, target.part = "wakemylan-test.tmp", ".wakemylan-test.part"    # sans gêner une copie en cours
    with target:
        target.write(name, [b"WakeMyLAN"])
        target.delete(name)


class OffsiteCopy:
    def __init__(self):
        self.state = {"last_ok": None, "last_try": None, "error": None, "target": None, "files": []}
        self.running = False
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._wake = asyncio.Event()
        self._task: asyncio.Task | None = None
        self._force = False

    # ---------------------------------------------------------------- configuration
    @staticmethod
    def config(overrides: dict | None = None) -> dict:
        cfg = {k: db.setting(k) for k in SETTING_KEYS}
        cfg.update({k: v for k, v in (overrides or {}).items() if k in SETTING_KEYS})
        return cfg

    @staticmethod
    def target(cfg: dict):
        cls = TARGETS.get(cfg["backup_copy_mode"])
        if not cls:
            raise CopyError("Choisissez un emplacement : partage réseau ou clé USB")
        return cls(cfg)

    def status(self) -> dict:
        mode = db.setting("backup_copy_mode")
        return {**self.state, "enabled": bool(mode), "running": self.running, "folder": FOLDER, "alert": self.alert()}

    def alert(self) -> bool:
        """Copie demandée mais en échec depuis plusieurs jours : à signaler."""
        s = self.state
        return bool(db.setting("backup_copy_mode") and s["error"]
                    and time.time() - (s["last_ok"] or s.get("since") or time.time()) > ALERT_AFTER)

    # ---------------------------------------------------------------- cycle de vie
    async def start(self):
        try:
            self.state.update(json.loads(STATE_PATH.read_text(encoding="utf-8")))
        except (OSError, ValueError):
            pass
        self._task = asyncio.create_task(self._loop(), name="offsite")

    async def stop(self):
        self._stop.set()
        if self._task:
            self._task.cancel()
            await asyncio.gather(self._task, return_exceptions=True)

    def kick(self, force: bool = False):
        """Lance un passage sans attendre (nouvelle sauvegarde, réglage modifié, bouton « Copier »)."""
        self._force = self._force or force
        self._wake.set()

    async def _loop(self):
        await asyncio.sleep(20)                     # démarrage : la sauvegarde du jour d'abord
        while True:
            self._wake.clear()
            force, self._force = self._force, False
            try:
                await self.run(force)
            except Exception:
                log.exception("Copie des sauvegardes impossible")
            try:
                await asyncio.wait_for(self._wake.wait(), PERIOD)
            except asyncio.TimeoutError:
                pass

    # ---------------------------------------------------------------- exécution
    async def _in_thread(self, fn, target, timeout: float):
        """Exécute fn dans un fil séparé qui n'empêche jamais l'arrêt du service (clé ou serveur bloqué)."""
        loop = asyncio.get_running_loop()
        fut = loop.create_future()

        def done(setter, value):
            if not fut.done():
                getattr(fut, setter)(value)

        def work():
            try:
                res = ("set_result", fn())
            except CopyError as e:
                res = ("set_exception", e)
            except Exception as e:
                res = ("set_exception", CopyError(target.explain(e)))
            try:
                loop.call_soon_threadsafe(done, *res)
            except RuntimeError:                    # service arrêté entre-temps
                pass

        t = threading.Thread(target=work, name="offsite", daemon=True)
        t.start()
        try:
            return t, await asyncio.wait_for(fut, timeout)
        except asyncio.TimeoutError:
            target.abort()
            self._thread = t
            raise CopyError("Délai dépassé : l'emplacement de copie ne répond plus") from None

    async def test(self, overrides: dict) -> dict:
        target = self.target(self.config(overrides))
        t0 = time.monotonic()
        await self._in_thread(lambda: probe(target), target, TEST_TIMEOUT)
        return {"ok": True, "target": target.label, "ms": round((time.monotonic() - t0) * 1000)}

    async def run(self, force: bool = False):
        from .backup import _daily_files
        cfg = self.config()
        if not cfg["backup_copy_mode"] or self.running:
            return
        files, keep = _daily_files(), int(cfg["backup_copy_keep"])
        now, before = time.time(), dict(self.state)
        self.running = True
        label = None
        try:
            if self._thread and self._thread.is_alive():
                raise CopyError("Délai dépassé : l'emplacement de copie ne répond plus")
            target = self.target(cfg)
            label = target.label
            if label != self.state["target"]:
                self.state.update(target=label, last_ok=None, files=[], since=now)
            # partage réseau déjà à jour : pas de connexion inutile (le NAS peut rester en veille)
            newest = [p.name for p in files if DAILY_RE.fullmatch(p.name)][:keep]
            if not force and cfg["backup_copy_mode"] == "smb" and not self.state["error"] \
                    and set(newest) <= set(self.state["files"]):
                return
            self._stop.clear()
            _, res = await self._in_thread(lambda: sync(target, files, keep, self._stop), target, RUN_TIMEOUT)
            self.state.update(last_ok=now, last_try=now, error=None, files=res["files"])
            if res["copied"]:
                log.info("Sauvegardes copiées vers %s : %s", label, ", ".join(res["copied"]))
        except CopyError as e:
            self.state.update(last_try=now, error=str(e))
            if before["error"] != str(e):           # une ligne par panne, pas une par heure
                log.warning("Copie des sauvegardes vers %s impossible : %s", label or "?", e)
        finally:
            self.running = False
            # l'état n'est réécrit sur la carte que s'il a vraiment changé
            if any(before.get(k) != self.state.get(k) for k in ("error", "target", "files")):
                self._save()

    def _save(self):
        try:
            tmp = STATE_PATH.with_suffix(".tmp")
            tmp.write_text(json.dumps(self.state), encoding="utf-8")
            tmp.replace(STATE_PATH)
        except OSError as e:
            log.warning("État de la copie des sauvegardes non enregistré : %s", e)


offsite = OffsiteCopy()
