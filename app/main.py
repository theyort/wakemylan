"""Point d'entrée : application FastAPI, tâches de fond, WebSocket et fichiers statiques."""
import asyncio
import logging
import os
import re
import sys
import time
from contextlib import asynccontextmanager

import uvicorn
from urllib.parse import urlsplit

from fastapi import FastAPI, Request, WebSocket, WebSocketDisconnect
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from starlette.middleware.gzip import GZipMiddleware

from . import __version__, backup
from .api import _is_https, api, public
from .auth import COOKIE, user_from_token
from .config import HOST, PORT, STATIC_DIR, TRUSTED_PROXIES
from .db import db
from .discovery import discovery
from .events import hub
from .influx import influx
from .monitors import runner
from .mqtt import mqtt
from .offsite import offsite
from . import logs

# base, sauvegardes et secrets lisibles par le seul compte du service (y compris sous Docker, où
# l'UMask de l'unité systemd ne s'applique pas)
os.umask(0o077)

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
# chaque requête sortante serait journalisée avec son adresse complète, qui peut contenir un secret
# (jeton d'un bot Telegram, adresse d'un webhook Discord…)
logging.getLogger("httpx").setLevel(logging.WARNING)
logs.install()
log = logging.getLogger("wakemylan")


async def housekeeping():
    while True:
        # deux étapes indépendantes : l'échec de l'une ne doit pas empêcher l'autre
        try:
            await db.purge_old()
        except Exception:
            log.exception("Purge de l'historique impossible")
        try:
            if await backup.daily_backup():
                offsite.kick()
        except Exception:
            log.exception("Sauvegarde quotidienne impossible")
        if db.setting("random_mac_auto_purge"):
            try:
                from .discovery import purge_random_macs
                await purge_random_macs(int(db.setting("random_mac_purge_days")), "suppression automatique")
            except Exception:
                log.exception("Suppression des vieux appareils à MAC aléatoire impossible")
        await asyncio.sleep(3600)


@asynccontextmanager
async def lifespan(app: FastAPI):
    await db.connect()
    await logs.center.start()
    await discovery.start()
    await runner.start()
    await influx.start()
    await mqtt.start()
    await offsite.start()
    hk = asyncio.create_task(housekeeping())
    log.info("WakeMyLAN %s démarré sur http://%s:%s", __version__, HOST, PORT)
    yield
    hk.cancel()
    await asyncio.gather(hk, return_exceptions=True)
    await offsite.stop()
    await mqtt.stop()
    await runner.stop()
    await influx.stop()
    await discovery.stop()
    # notifications en cours d'envoi : quelques secondes pour finir, avant la fermeture de la base
    from .notify import _tasks as notify_tasks
    if notify_tasks:
        await asyncio.wait(set(notify_tasks), timeout=5)
        for t in set(notify_tasks):
            t.cancel()
        await asyncio.gather(*notify_tasks, return_exceptions=True)
    await logs.center.stop()
    await db.close()


app = FastAPI(title="WakeMyLAN", version=__version__, lifespan=lifespan, docs_url=None, redoc_url=None,
              openapi_url=None)

# Aucun script écrit dans les pages ('unsafe-inline' interdit) ni ressource externe. Vue compile les
# modèles dans le navigateur (pas d'étape de construction, modèles traduits au démarrage) : 'unsafe-eval'
# reste nécessaire pour cela.
# connect-src : le WebSocket vers le serveur de la page seulement (et non vers n'importe quel hôte).
CSP = ("default-src 'self'; script-src 'self' 'unsafe-eval'; style-src 'self' 'unsafe-inline'; "
       "img-src 'self' data:; connect-src 'self'{ws}; object-src 'none'; base-uri 'none'; "
       "frame-ancestors 'none'; form-action 'self'")
_HOST_RE = re.compile(r"[A-Za-z0-9.\-]+(:[0-9]{1,5})?|\[[0-9A-Fa-f:.]+\](:[0-9]{1,5})?")


def csp_for(request) -> str:
    """'self' ne couvre pas ws:// et wss:// dans tous les navigateurs (anciens Safari) : on ajoute
    explicitement l'hôte de la page, et lui seul."""
    host = (request.headers.get("host") or "").strip()
    ws = f" ws://{host} wss://{host}" if _HOST_RE.fullmatch(host) else ""
    return CSP.format(ws=ws)
UNSAFE_METHODS = {"POST", "PUT", "PATCH", "DELETE"}


def same_origin(origin: str | None, *hosts: str | None) -> bool:
    """Requête émise par une page de l'application elle-même (et non par un autre site).
    hosts : en-tête Host, et X-Forwarded-Host derrière un reverse proxy."""
    if not origin:
        return True                      # outils en ligne de commande, anciens navigateurs
    try:
        netloc = urlsplit(origin).netloc.lower()
    except ValueError:                   # « http://[ »
        return False
    return any(h and netloc == h.split(",")[0].strip().lower() for h in hosts)


def _has_body(request: Request) -> bool:
    if request.headers.get("transfer-encoding"):
        return True
    try:
        return int(request.headers.get("content-length") or 0) > 0
    except ValueError:
        return True


MAX_BODY = 1 << 20                       # 1 Mo pour une requête d'API ordinaire
MAX_BODY_IMPORT = 32 << 20               # 32 Mo pour l'import d'une sauvegarde de configuration
MAX_BODY_AUTH = 64 << 10                 # 64 Ko pour la connexion, ouverte à tous
PUBLIC_WRITES = ("/api/auth/", "/api/push/")        # écritures possibles sans session


@app.exception_handler(OverflowError)
async def _overflow(request: Request, exc: OverflowError):
    # identifiant ou nombre démesuré (ex. /api/devices/99999999999999999999) : erreur du client
    return JSONResponse({"detail": "Valeur numérique hors limites"}, status_code=400)


@app.exception_handler(UnicodeEncodeError)
async def _unicode(request: Request, exc: UnicodeEncodeError):
    # moitié de caractère dans un JSON (« \ud800 ») : ni enregistrable, ni affichable
    return JSONResponse({"detail": "Caractères invalides dans la requête"}, status_code=400)


@app.exception_handler(RequestValidationError)
async def _invalid(request: Request, exc: RequestValidationError):
    # sans répéter la valeur reçue : elle peut être un secret, ou impossible à renvoyer (NaN, moitié de caractère)
    clean = lambda v: v if isinstance(v, int) else str(v).encode("utf-8", "replace").decode()
    return JSONResponse({"detail": [{"type": e["type"], "loc": [clean(x) for x in e["loc"]], "msg": clean(e["msg"])}
                                    for e in exc.errors()]}, status_code=422)


@app.middleware("http")
async def security(request: Request, call_next):
    # taille des requêtes bornée : un corps énorme saturerait la mémoire du Pi. Le corps est lu et décodé
    # avant les contrôles d'accès des routes : la session est donc vérifiée dès ici
    user = None
    if request.method in UNSAFE_METHODS and request.url.path.startswith("/api/"):
        if not request.url.path.startswith(PUBLIC_WRITES):
            user = await user_from_token(request.cookies.get(COOKIE))
        limit = MAX_BODY_AUTH if request.url.path.startswith("/api/auth/") else MAX_BODY
        if request.url.path == "/api/backup/import" and user and user["role"] == "admin" and not user["mfa_setup"]:
            limit = MAX_BODY_IMPORT
        length = request.headers.get("content-length")
        if length is None and request.headers.get("transfer-encoding"):
            return JSONResponse({"detail": "Longueur de la requête requise"}, status_code=411)
        try:
            if length is not None and int(length) > limit:
                return JSONResponse({"detail": "Requête trop volumineuse"}, status_code=413)
        except ValueError:
            return JSONResponse({"detail": "Longueur de la requête invalide"}, status_code=400)
    # anti-CSRF : une écriture sur l'API doit venir d'une page servie par l'application
    if request.method in UNSAFE_METHODS and request.url.path.startswith("/api/") \
            and not same_origin(request.headers.get("origin"), request.headers.get("host"),
                                request.headers.get("x-forwarded-host")):
        return JSONResponse({"detail": "Origine de la requête refusée"}, status_code=403)
    if request.method in UNSAFE_METHODS and request.url.path.startswith("/api/") and not user \
            and not request.url.path.startswith(PUBLIC_WRITES):
        return JSONResponse({"detail": "Authentification requise"}, status_code=401)
    # écritures sur l'API : corps JSON uniquement (le lien Push HTTP accepte tout, il ignore le corps)
    if request.method in UNSAFE_METHODS and request.url.path.startswith("/api/") \
            and not request.url.path.startswith("/api/push/") and _has_body(request) \
            and request.headers.get("content-type", "").split(";")[0].strip().lower() != "application/json":
        return JSONResponse({"detail": "Type de contenu attendu : application/json"}, status_code=415)
    resp = await call_next(request)
    h = resp.headers
    h["X-Content-Type-Options"] = "nosniff"
    h["X-Frame-Options"] = "DENY"
    h["Referrer-Policy"] = "no-referrer"
    h["Permissions-Policy"] = "camera=(), microphone=(), geolocation=()"
    h.setdefault("Content-Security-Policy", csp_for(request))
    if _is_https(request):                         # le navigateur ne revient plus en HTTP clair sur ce nom
        h.setdefault("Strict-Transport-Security", "max-age=15552000")
    path = request.url.path
    if path.startswith("/api/"):
        h.setdefault("Cache-Control", "no-store")
    elif path.startswith("/static/vendor/"):
        h["Cache-Control"] = "public, max-age=604800"       # bibliothèques tierces : cache long
    elif path.startswith("/static/"):
        h["Cache-Control"] = "no-cache"                     # notre code : toujours revalidé
    return resp


@app.middleware("http")
async def access_log(request: Request, call_next):
    """Une ligne de journal par requête (fichiers statiques exceptés). Déclaré en dernier, donc
    exécuté en premier : il voit aussi les requêtes refusées par le contrôle de sécurité."""
    path = request.url.path
    if path.startswith("/static/"):
        return await call_next(request)
    t0 = time.perf_counter()
    status = 500
    try:
        resp = await call_next(request)
        status = resp.status_code
        return resp
    finally:
        logs.center.http(request.method, path, status, (time.perf_counter() - t0) * 1000,
                         request.client.host if request.client else "?", getattr(request.state, "username", None))


app.include_router(public)
app.include_router(api)


@app.websocket("/ws")
async def websocket(ws: WebSocket):
    # une page d'un autre site ne doit pas pouvoir ouvrir le flux temps réel avec le cookie de l'utilisateur
    if not same_origin(ws.headers.get("origin"), ws.headers.get("host"), ws.headers.get("x-forwarded-host")):
        await ws.close(code=4403)
        return
    token = ws.cookies.get(COOKIE)
    user = await user_from_token(token)
    if not user or user["mfa_setup"]:
        await ws.close(code=4401)
        return
    await ws.accept()
    hub.add(ws, user["id"], user["role"], token)
    checked = time.monotonic()
    try:
        while True:
            # on ignore les messages entrants (keepalive toutes les 30 s), mais on revérifie la session
            # régulièrement : session expirée ou supprimée -> flux fermé ; rôle modifié -> appliqué
            try:
                await asyncio.wait_for(ws.receive_text(), 60)
            except (asyncio.TimeoutError, KeyError):         # (KeyError : message binaire, ignoré aussi)
                pass
            if time.monotonic() - checked >= 55:
                checked = time.monotonic()
                user = await user_from_token(token)
                if not user or user["mfa_setup"] or ws not in hub.clients:
                    await ws.close(code=4401)
                    break
                hub.roles[ws] = user["role"]
    except WebSocketDisconnect:
        pass
    finally:
        hub.remove(ws)


# fichiers statiques compressés (bibliothèques, code, traductions : ~5 fois moins à transférer) ;
# l'API n'est pas compressée (pas de mélange de secrets et de données reflétées dans une réponse gzip)
app.mount("/static", GZipMiddleware(StaticFiles(directory=STATIC_DIR), minimum_size=1024, compresslevel=6),
          name="static")


@app.get("/status/{token}")
async def status_page(token: str):
    return FileResponse(STATIC_DIR / "status.html", headers={"Cache-Control": "no-cache"})


@app.get("/")
async def index():
    return FileResponse(STATIC_DIR / "index.html", headers={"Cache-Control": "no-cache"})


def _check_data_dir():
    """Dossier de données inutilisable (droits) : message clair plutôt qu'une erreur SQLite obscure."""
    from .config import DATA_DIR
    try:
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        probe = DATA_DIR / f".write-test-{os.getpid()}"
        probe.write_bytes(b"")
        probe.unlink()
        for f in DATA_DIR.glob("wakemylan.db*"):
            if not os.access(f, os.R_OK | os.W_OK):
                raise PermissionError(f)
    except OSError as e:
        uid, gid = os.getuid(), os.getgid()
        sys.exit(f"Dossier de données inutilisable : {DATA_DIR} ({e}).\n"
                 f"WakeMyLAN tourne sous l'utilisateur {uid}:{gid}, qui doit pouvoir y écrire.\n"
                 f"Docker : depuis le dossier du docker-compose.yml, lancez  sudo chown -R {uid}:{gid} data")


def _check_schema():
    """Base plus récente que le programme (retour à une version précédente) : refus clair, sans y toucher."""
    from .config import DB_PATH
    from .db import SCHEMA_VERSION, schema_version_of
    found = schema_version_of(DB_PATH) if DB_PATH.exists() else 0
    if found > SCHEMA_VERSION:
        sys.exit(f"La base {DB_PATH} vient d'une version plus récente de WakeMyLAN (schéma {found}, "
                 f"cette version gère le schéma {SCHEMA_VERSION}).\n"
                 f"Réinstallez la version la plus récente, ou restaurez la copie de la base faite avant la mise à jour.")


def run():
    _check_data_dir()
    _check_schema()
    # en-têtes X-Forwarded-* (https, IP du client) acceptés seulement des proxys de confiance
    uvicorn.run(app, host=HOST, port=PORT, log_level="info", proxy_headers=True,
                forwarded_allow_ips=TRUSTED_PROXIES)


if __name__ == "__main__":
    run()
