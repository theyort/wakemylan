"""Authentification des sondes HTTP(S) : de base, jeton Bearer, OAuth2 (client credentials), NTLM et mTLS."""
import asyncio
import base64
import json
import os
import re
import ssl
import time
from functools import lru_cache
from urllib.parse import quote_plus

import httpx
import spnego

from .netutil import mask_url

# réglages utilisés par chaque méthode ; les autres sont effacés à l'enregistrement
FIELDS = {
    "none": (),
    "basic": ("username", "password"),
    "bearer": ("password",),                                     # password : le jeton
    "oauth2": ("token_url", "username", "password", "token_auth", "scope", "audience"),    # identifiant et secret du client
    "ntlm": ("username", "password", "domain"),
    "mtls": ("tls_cert", "tls_key", "tls_ca"),
}
DEFAULTS = {"auth": "none", "username": "", "password": "", "domain": "", "token_url": "", "token_auth": "header",
            "scope": "", "audience": "", "tls_cert": "", "tls_key": "", "tls_ca": ""}
MAX_LENGTH = {"password": 4000, "tls_cert": 30_000, "tls_key": 30_000, "tls_ca": 30_000}
MAX_ANSWER = 200_000          # octets lus au plus dans une réponse intermédiaire (jeton OAuth2, échange NTLM)
MAX_TOKEN_AGE = 3600


class Refused(Exception):
    """Authentification impossible ou redirection non suivie (message destiné à l'utilisateur)."""


# --------------------------------------------------------------------------------------- réglages
def clean(cfg: dict):
    """Valide les réglages d'authentification de la sonde. Lève ValueError en cas d'erreur."""
    mode = cfg["auth"] = str(cfg["auth"] or "none")
    if mode not in FIELDS:
        raise ValueError("Méthode d'authentification inconnue")
    for k, default in DEFAULTS.items():
        if k == "auth":
            continue
        cfg[k] = str(cfg[k] or default) if k in FIELDS[mode] else default
        if k != "password" or mode in ("bearer", "oauth2"):
            cfg[k] = cfg[k].strip()
        if len(cfg[k]) > MAX_LENGTH.get(k, 500):
            raise ValueError("Authentification : une des valeurs est trop longue")
        if not k.startswith("tls_") and not cfg[k].isprintable():
            raise ValueError("Caractères invalides dans l'authentification")
    if mode in ("basic", "ntlm", "oauth2") and not cfg["username"]:
        raise ValueError("Indiquez l'identifiant du client OAuth2" if mode == "oauth2" else "Indiquez le nom d'utilisateur")
    if mode == "basic" and ":" in cfg["username"]:
        raise ValueError("Le nom d'utilisateur ne peut pas contenir « : »")
    if mode == "bearer":
        if cfg["password"].lower().startswith("bearer "):                    # collé avec son préfixe
            cfg["password"] = cfg["password"][7:].strip()
        # (un caractère refusé par HTTP ferait échouer la requête, avec le jeton écrit dans le message d'erreur)
        if not _is_token(cfg["password"]):
            raise ValueError("Jeton invalide : lettres sans accent, chiffres et signes, sans espace")
    if mode == "oauth2":
        if cfg["token_auth"] not in ("header", "body"):
            raise ValueError("Envoi du secret OAuth2 inconnu")
        try:
            url = httpx.URL(cfg["token_url"])
        except httpx.InvalidURL:
            url = httpx.URL("")
        if url.scheme not in ("http", "https") or not url.host:
            raise ValueError("L'URL du jeton OAuth2 doit commencer par http:// ou https://")
        if url.userinfo or mask_url(cfg["token_url"]) != cfg["token_url"]:
            raise ValueError("L'URL du jeton OAuth2 ne doit contenir ni mot de passe ni jeton")
    if mode == "mtls":
        if "PRIVATE KEY" in cfg["tls_cert"] + cfg["tls_ca"]:                 # ces champs sont renvoyés au navigateur
            raise ValueError("Le certificat ne doit pas contenir la clé privée : collez-la dans son propre champ")
        if "-----BEGIN CERTIFICATE-----" not in cfg["tls_cert"]:
            raise ValueError("Collez le certificat client au format PEM (-----BEGIN CERTIFICATE-----)")
        if cfg["tls_ca"] and "-----BEGIN CERTIFICATE-----" not in cfg["tls_ca"]:
            raise ValueError("Collez le certificat de l'autorité au format PEM (-----BEGIN CERTIFICATE-----)")
        if "ENCRYPTED" in cfg["tls_key"]:
            raise ValueError("La clé privée est protégée par une phrase secrète : enregistrez-la sans (openssl pkey -in cle.pem)")
        if cfg["tls_key"] and "PRIVATE KEY-----" not in cfg["tls_key"]:
            raise ValueError("Collez la clé privée au format PEM (-----BEGIN PRIVATE KEY-----)")


def _is_token(text: str) -> bool:
    return all("!" <= c <= "~" for c in text)


def secret_key(cfg: dict) -> str | None:
    """Champ secret de cette configuration, quel que soit le type de sonde (None : elle n'en utilise pas)."""
    return {"none": None, "mtls": "tls_key"}.get(cfg.get("auth"), "password")


def destination(target: str | None, cfg: dict) -> tuple:
    """À qui et comment une sonde envoie son secret : si cela change, il est à ressaisir. Pour une adresse web, seuls
    comptent les serveurs, pas la page."""
    if "auth" not in cfg:
        return target or None, cfg.get("port"), cfg.get("username")
    return cfg["auth"], cfg.get("username"), cfg.get("domain"), *(_server(u) for u in (target, cfg.get("token_url")))


def _server(url: str | None):
    try:
        return origin(httpx.URL(url or ""))
    except httpx.InvalidURL:
        return url


# --------------------------------------------------------------------------------------- outils
def origin(url: httpx.URL) -> tuple:
    return url.scheme, url.host, url.port or {"http": 80, "https": 443}.get(url.scheme)


def same_server(a: httpx.URL, b: httpx.URL) -> bool:
    """Même serveur (protocole, nom et port), ou le même passé de http à https."""
    return origin(a) == origin(b) or (origin(a), origin(b)) == (("http", a.host, 80), ("https", a.host, 443))


def label(r: httpx.Response) -> str:
    return f"{r.status_code} {r.reason_phrase[:100]}".strip()


def _schemes(r: httpx.Response) -> set[str]:
    """Méthodes proposées par une réponse 401."""
    return {h.split(" ", 1)[0].strip(",").lower() for h in r.headers.get_list("www-authenticate")}


async def _read(r: httpx.Response) -> bytes:
    """Contenu d'une réponse intermédiaire, borné. Lu en entier, il laisse la connexion ouverte."""
    data = b""
    try:
        async for chunk in r.aiter_raw(65536):
            data += chunk
            if len(data) > MAX_ANSWER:
                raise Refused("Réponse du serveur trop longue pendant l'authentification")
    finally:
        await r.aclose()
    return data


def rejected(r: httpx.Response, mode: str) -> str:
    """Réponse 401 malgré l'authentification."""
    offered = _schemes(r)
    wanted = {"basic": {"basic"}, "ntlm": {"ntlm", "negotiate"}}.get(mode)
    if wanted and offered and not offered & wanted:
        return f"Le serveur n'accepte pas cette authentification : il demande {', '.join(sorted(offered))[:100]} ({label(r)})"
    if mode in ("basic", "ntlm"):
        return f"Nom d'utilisateur ou mot de passe refusé : {label(r)}"
    return f"Jeton refusé : {label(r)}" if mode in ("bearer", "oauth2") else f"Authentification refusée : {label(r)}"


# --------------------------------------------------------------------------------------- en-tête Authorization
def _basic(username: str, password: str) -> str:
    return "Basic " + base64.b64encode(f"{username}:{password}".encode()).decode()


async def headers(c: httpx.AsyncClient, cfg: dict, renew: bool = False) -> dict:
    """En-tête à joindre à la requête. renew : demander un nouveau jeton OAuth2, même si le précédent semble valable."""
    match cfg["auth"]:
        case "basic": return {"Authorization": _basic(cfg["username"], cfg["password"])}
        case "bearer": return {"Authorization": f"Bearer {cfg['password']}"}
        case "oauth2": return {"Authorization": f"Bearer {await _oauth_token(c, cfg, renew)}"}
    return {}


# --------------------------------------------------------------------------------------- OAuth2
_tokens: dict[tuple, tuple[str, float]] = {}                     # jetons encore valables, en mémoire seulement


async def _oauth_token(c: httpx.AsyncClient, cfg: dict, renew: bool) -> str:
    """Jeton d'accès (« client credentials »), gardé jusqu'à son expiration : pas une demande par vérification."""
    key = tuple(cfg[k] for k in (*FIELDS["oauth2"], "verify_tls"))
    now = time.monotonic()
    for k in [k for k, (_, until) in _tokens.items() if until <= now or renew and k == key]:
        del _tokens[k]
    if key in _tokens:
        return _tokens[key][0]
    data = {"grant_type": "client_credentials", **{k: cfg[k] for k in ("scope", "audience") if cfg[k]}}
    head = {"Accept": "application/json"}
    if cfg["token_auth"] == "header":
        head["Authorization"] = _basic(quote_plus(cfg["username"]), quote_plus(cfg["password"]))     # RFC 6749, § 2.3.1
    else:
        data.update(client_id=cfg["username"], client_secret=cfg["password"])
    r = await c.send(c.build_request("POST", cfg["token_url"], data=data, headers=head), stream=True)
    body = await _read(r)
    try:
        answer = json.loads(body)
    except ValueError:
        answer = None
    answer = answer if isinstance(answer, dict) else {}
    token = answer.get("access_token")
    if r.status_code != 200 or not isinstance(token, str) or not token or not _is_token(token):
        reason = answer.get("error")
        if isinstance(reason, str) and reason:                   # invalid_client, invalid_scope…
            raise Refused(f"Jeton OAuth2 non obtenu : {reason[:100]} ({label(r)})")
        raise Refused(f"Jeton OAuth2 non obtenu : réponse inattendue ({label(r)})")
    try:
        life = float(answer.get("expires_in") or 0)
    except (TypeError, ValueError):
        life = 0
    if life > 60:
        _tokens[key] = token, now + min(life - 30, MAX_TOKEN_AGE)
    return token


def token_in_use(cfg: dict) -> bool:
    return tuple(cfg[k] for k in (*FIELDS["oauth2"], "verify_tls")) in _tokens


# --------------------------------------------------------------------------------------- NTLM
async def send_ntlm(c: httpx.AsyncClient, req: httpx.Request, cfg: dict) -> httpx.Response:
    """NTLM authentifie la connexion, pas la requête : demande, défi du serveur puis réponse passent par la même
    connexion, gardée ouverte parce que chaque réponse est lue en entier."""
    req.headers.pop("Authorization", None)                       # réponse déjà utilisée, recopiée par une redirection
    r = await c.send(req, stream=True)
    offered = _schemes(r)
    scheme = "NTLM" if "ntlm" in offered else "Negotiate" if "negotiate" in offered else None
    if r.status_code != 401 or not scheme:
        return r
    await _read(r)
    user = cfg["username"]
    if cfg["domain"] and "\\" not in user and "@" not in user:
        user = f"{cfg['domain']}\\{user}"
    try:
        ctx = spnego.client(user, cfg["password"], hostname=req.url.host, service="HTTP", protocol="ntlm")
        token = ctx.step()
    except Exception as e:
        raise Refused(f"NTLM impossible : {type(e).__name__}")
    req.headers["Authorization"] = f"{scheme} {base64.b64encode(token).decode()}"
    r = await c.send(req, stream=True)
    challenge = next((h.split(" ", 1)[1].strip() for h in r.headers.get_list("www-authenticate")
                      if h.lower().startswith(scheme.lower() + " ")), None)
    if r.status_code != 401 or not challenge:
        return r
    await _read(r)
    try:
        token = ctx.step(base64.b64decode(challenge))
    except Exception:                                            # défi mal formé : erreurs très diverses
        raise Refused("NTLM : réponse du serveur illisible")
    req.headers["Authorization"] = f"{scheme} {base64.b64encode(token or b'').decode()}"
    return await c.send(req, stream=True)


# --------------------------------------------------------------------------------------- mTLS
@lru_cache(maxsize=32)
def _tls_context(cert: str, key: str, ca: str, verify: bool) -> ssl.SSLContext:
    ctx = httpx.create_ssl_context(verify=verify)
    if ca:
        try:
            ctx.load_verify_locations(cadata=ca)
        except (ssl.SSLError, ValueError):
            raise ValueError("Certificat de l'autorité illisible")
        ctx.verify_flags &= ~ssl.VERIFY_X509_STRICT              # autorité personnelle : souvent sans toutes les extensions
    # Python ne lit la clé que dans un fichier : fichier en mémoire, jamais écrit sur le disque
    fd = os.memfd_create("wakemylan-mtls", os.MFD_CLOEXEC)
    try:
        os.write(fd, f"{cert}\n{key}\n".encode())
        ctx.load_cert_chain(f"/proc/self/fd/{fd}", password="")
    except ssl.SSLError as e:
        if "MISMATCH" in str(e):
            raise ValueError("La clé privée ne correspond pas au certificat client")
        raise ValueError("Certificat client ou clé privée illisible")
    finally:
        os.close(fd)
    return ctx


async def tls_context(cfg: dict) -> ssl.SSLContext:
    """Contexte présentant le certificat client. Lève ValueError s'il est inutilisable."""
    return await asyncio.to_thread(_tls_context, cfg["tls_cert"], cfg["tls_key"], cfg["tls_ca"], cfg["verify_tls"])


# refus du serveur pendant la connexion TLS, faute de certificat client accepté
CLIENT_CERT_ALERT = re.compile(r"ALERT[ _](BAD[ _]CERTIFICATE|CERTIFICATE|UNKNOWN[ _]CA|HANDSHAKE[ _]FAILURE|ACCESS[ _]DENIED|DECRYPT[ _]ERROR)", re.I)
