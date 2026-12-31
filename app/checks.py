"""Vérifications HTTP(S), port TCP et DNS (étape 2)."""
import asyncio
import codecs
import ipaddress
import re
import ssl
import time
import zlib

import dns.asyncresolver
import dns.exception
import dns.resolver
import dns.reversename
import httpx

from . import httpauth
from .httpauth import Refused
from .netutil import encodable

DNS_TYPES = ("A", "AAAA", "CNAME", "MX", "TXT", "NS", "PTR", "SRV", "SOA")
STATUS_RE = re.compile(r"^\s*\d{3}(\s*-\s*\d{3})?(\s*,\s*\d{3}(\s*-\s*\d{3})?)*\s*$")
USER_AGENT = "WakeMyLAN/1.0 (moniteur HTTP)"
MAX_BODY = 1_000_000          # octets lus au plus pour chercher le mot-clé (protège la mémoire du Pi)
MAX_REDIRECTS = 20
# jeux de caractères acceptés pour lire une page (le serveur annonce le sien) : certains codecs de Python
# (punycode, idna, hex…) ne sont pas des jeux de caractères, et sont très lents ou échouent
CHARSETS = {codecs.lookup(c).name for c in (
    "utf-8", "ascii", "utf-16", "utf-16-le", "utf-16-be", *(f"iso8859-{n}" for n in range(1, 17) if n != 12),
    *(f"cp125{n}" for n in range(9)), "koi8-r", "koi8-u", "gb2312", "gbk", "gb18030", "big5", "euc_jp", "shift_jis",
    "iso2022_jp", "euc_kr")}

# Valeurs par défaut de la configuration propre à chaque type (colonne monitors.config).
CONFIG_DEFAULTS = {
    "http": {"method": "GET", "expected_status": "200-399", "keyword": "", "keyword_absent": False,
             "verify_tls": True, "follow_redirects": True, **httpauth.DEFAULTS},
    "tcp": {"port": 22},
    "dns": {"server": "", "rtype": "A", "expected": ""},
    # groupe (service) — seuils sur les membres FACULTATIFS en ligne (None = tous) :
    #   up_min      : en ligne si au moins up_min facultatifs répondent
    #   down_below  : en défaut si moins de down_below facultatifs répondent (0 = jamais à cause d'eux)
    #   entre les deux : partiel. Un membre obligatoire hors ligne met toujours le groupe en défaut.
    "group": {"up_min": None, "down_below": 1},
    # pair WireGuard d'un pare-feu OPNsense : minutes sans échange avant de le dire déconnecté
    "opnsense": {"max_age": 5},
    # bases de données : sans identifiant, poignée de main du protocole ; avec, connexion + requête
    "mysql": {"port": 3306, "username": "", "password": "", "database": "", "query": "", "tls": False, "verify_tls": True},
    "mssql": {"port": 1433, "username": "", "password": "", "database": "", "query": ""},
    "mongodb": {"port": 27017, "username": "", "password": "", "database": "admin", "tls": False, "verify_tls": True},
    "postgres": {"port": 5432, "username": "", "password": "", "database": "postgres", "query": "", "tls": False, "verify_tls": True},
    "redis": {"port": 6379, "username": "", "password": "", "tls": False, "verify_tls": True},
    # autres services
    # sujet vide : connexion au broker seulement ; sinon le premier message reçu est contrôlé selon « check »
    "mqtt": {"port": 1883, "username": "", "password": "", "tls": False, "verify_tls": True, "topic": "",
             "check": "keyword", "keyword": "", "keyword_absent": False, "json_path": "", "expected": ""},
    "ntp": {"port": 123, "max_offset_ms": 1000},
    "smtp": {"port": 25, "security": "none", "username": "", "password": "", "verify_tls": True},
    "imap": {"port": 143, "security": "none", "username": "", "password": "", "verify_tls": True},
    "pop": {"port": 110, "security": "none", "username": "", "password": "", "verify_tls": True},
}
SERVICE_TYPES = ("mysql", "mssql", "mongodb", "postgres", "redis", "mqtt", "ntp", "smtp", "imap", "pop")
MQTT_CHECKS = ("keyword", "json", "any")
DB_TLS_TYPES = ("mysql", "mongodb", "postgres", "redis")
SECRET_CONFIG_KEYS = ("password", "tls_key")        # jamais renvoyés au navigateur


def clean_config(mtype: str, cfg: dict | None) -> dict:
    """Valide et normalise la configuration d'un moniteur. Lève ValueError en cas d'erreur."""
    cfg = _clean_config(mtype, cfg)
    if not all(encodable(v) for v in cfg.values()):
        raise ValueError("Caractères invalides dans la configuration")
    return cfg


def _clean_mqtt(cfg: dict):
    for k in ("topic", "keyword", "json_path", "expected"):
        cfg[k] = "" if cfg[k] is None else str(cfg[k])
        if k != "keyword":
            cfg[k] = cfg[k].strip()
        if len(cfg[k]) > 500:
            raise ValueError("Sujet, mot-clé et valeur : 500 caractères au plus")
    cfg["keyword_absent"] = bool(cfg["keyword_absent"])
    if cfg["check"] not in MQTT_CHECKS:
        raise ValueError("Type de vérification MQTT inconnu")
    if not cfg["topic"]:                                  # connexion seule : un résultat attendu serait ignoré en silence
        if cfg["keyword"] if cfg["check"] == "keyword" else cfg["check"] == "json" and (cfg["json_path"] or cfg["expected"]):
            raise ValueError("Indiquez le sujet MQTT à lire, ou effacez le résultat attendu")
        return
    if "+" in cfg["topic"] or "#" in cfg["topic"]:        # plusieurs sujets : le premier message lu serait au hasard
        raise ValueError("Indiquez un seul sujet MQTT, sans + ni #")
    if cfg["check"] == "keyword" and not cfg["keyword"].strip():
        raise ValueError("Indiquez le mot-clé attendu dans le message MQTT")
    if cfg["check"] == "json" and not (cfg["json_path"] and cfg["expected"]):
        raise ValueError("Indiquez le champ JSON à lire et sa valeur attendue")


def _clean_config(mtype: str, cfg: dict | None) -> dict:
    base = CONFIG_DEFAULTS.get(mtype)
    if base is None:
        return {}
    if mtype == "group" and cfg and "rule" in cfg and "up_min" not in cfg:     # ancien format (0.4.0)
        n = None if cfg.get("rule") == "all" else cfg.get("min_up", 1)
        cfg = {"up_min": n, "down_below": n}
    if mtype in DB_TLS_TYPES and cfg and cfg.get("tls") and "verify_tls" not in cfg:
        # configuration d'avant la 0.17.1 (sauvegarde importée) : même comportement qu'à l'époque
        cfg = {**cfg, "verify_tls": mtype == "mongodb" and bool(cfg.get("username"))}
    cfg = {**base, **{k: v for k, v in (cfg or {}).items() if k in base}}
    if mtype in SERVICE_TYPES:
        try:
            cfg["port"] = int(cfg["port"])
        except (TypeError, ValueError):
            raise ValueError("Port invalide")
        if not 1 <= cfg["port"] <= 65535:
            raise ValueError("Le port doit être entre 1 et 65535")
        for k in ("username", "password", "database", "query"):
            if k in cfg:
                cfg[k] = str(cfg[k] or "")[:500]
                if k != "password":
                    cfg[k] = cfg[k].strip()
        for k in ("tls", "verify_tls"):
            if k in cfg:
                cfg[k] = bool(cfg[k])
        if "security" in cfg and cfg["security"] not in ("none", "starttls", "ssl"):
            raise ValueError("Sécurité attendue : aucune, STARTTLS ou SSL/TLS")
        if "max_offset_ms" in cfg:
            try:
                cfg["max_offset_ms"] = max(0, int(cfg["max_offset_ms"] or 0))
            except (TypeError, ValueError):
                raise ValueError("Décalage maximal invalide")
        if mtype == "mqtt":
            _clean_mqtt(cfg)
        return cfg
    if mtype == "http":
        cfg["method"] = str(cfg["method"]).upper()
        if cfg["method"] not in ("GET", "HEAD", "POST"):
            raise ValueError("Méthode HTTP non prise en charge")
        cfg["expected_status"] = str(cfg["expected_status"] or "200-399").strip()
        if not STATUS_RE.match(cfg["expected_status"]):
            raise ValueError("Codes HTTP attendus : ex. 200-299 ou 200,301,302")
        cfg["keyword"] = str(cfg["keyword"] or "")[:500]
        for k in ("keyword_absent", "verify_tls", "follow_redirects"):
            cfg[k] = bool(cfg[k])
        httpauth.clean(cfg)
    elif mtype == "opnsense":
        try:
            cfg["max_age"] = int(cfg["max_age"])
        except (TypeError, ValueError):
            raise ValueError("Délai sans échange invalide")
        # (un tunnel actif échange ses clés toutes les 2 minutes environ)
        if not 3 <= cfg["max_age"] <= 10080:
            raise ValueError("Le délai sans échange doit être entre 3 et 10080 minutes")
    elif mtype == "tcp":
        try:
            cfg["port"] = int(cfg["port"])
        except (TypeError, ValueError):
            raise ValueError("Port TCP invalide")
        if not 1 <= cfg["port"] <= 65535:
            raise ValueError("Le port TCP doit être entre 1 et 65535")
    elif mtype == "group":
        for k in ("up_min", "down_below"):
            if cfg[k] in (None, "", "all"):
                cfg[k] = None
                continue
            try:
                cfg[k] = int(cfg[k])
            except (TypeError, ValueError):
                raise ValueError("Seuil de membres invalide")
            if not 0 <= cfg[k] <= 1000:
                raise ValueError("Les seuils de membres doivent être entre 0 et 1000")
        if cfg["up_min"] is not None and cfg["down_below"] is not None and cfg["down_below"] > cfg["up_min"]:
            raise ValueError("Le seuil « en défaut » ne peut pas dépasser le seuil « en ligne »")
    elif mtype == "dns":
        cfg["rtype"] = str(cfg["rtype"]).upper()
        if cfg["rtype"] not in DNS_TYPES:
            raise ValueError("Type d'enregistrement DNS non pris en charge")
        cfg["server"] = str(cfg["server"] or "").strip()
        if cfg["server"]:
            try:
                ipaddress.ip_address(cfg["server"])
            except ValueError:
                raise ValueError("Le serveur DNS doit être une adresse IP")
        cfg["expected"] = str(cfg["expected"] or "").strip()[:255]
    return cfg


def _status_ok(code: int, spec: str) -> bool:
    for part in spec.split(","):
        part = part.strip()
        if "-" in part:
            lo, hi = (int(x) for x in part.split("-"))
            if lo <= code <= hi:
                return True
        elif part and int(part) == code:
            return True
    return False


_VERIFY_CTX = None


def _verify(flag: bool):
    """Contexte TLS vérifiant les certificats, créé une seule fois : le construire à chaque vérification
    coûte ~40 ms de CPU et bloque la boucle (ce qui fausserait aussi les temps de réponse mesurés)."""
    global _VERIFY_CTX
    if not flag:
        return False
    if _VERIFY_CTX is None:
        _VERIFY_CTX = httpx.create_ssl_context()
    return _VERIFY_CTX


def _is_public(ip) -> bool | None:
    try:
        ip = ipaddress.ip_address(str(ip).split("%")[0])
        return (getattr(ip, "ipv4_mapped", None) or ip).is_global
    except ValueError:
        return None


async def _open(c: httpx.AsyncClient, cfg: dict, url: str, headers: dict) -> httpx.Response:
    """Envoie la requête et suit les redirections. httpx saurait les suivre, mais il lit (et décompresse) en
    entier le contenu de chacune, sans limite : ici elles sont refermées sans être lues."""
    req = c.build_request(cfg["method"], url, headers=headers)
    home = req.url
    for _ in range(MAX_REDIRECTS + 1):
        r = await (httpauth.send_ntlm(c, req, cfg) if cfg["auth"] == "ntlm" else c.send(req, stream=True))
        if not cfg["follow_redirects"] or r.next_request is None:
            return r
        stream = r.extensions.get("network_stream")
        peer = stream.get_extra_info("server_addr") if stream else None
        # petit contenu de taille annoncée : lu tel quel, pour garder la connexion ouverte (sinon la page suivante
        # en demande une nouvelle, et le temps de réponse mesuré augmente)
        length = r.headers.get("content-length", "")
        if length.isdecimal() and int(length) <= 65536:
            async for _chunk in r.aiter_raw():
                pass
        await r.aclose()
        nxt = r.next_request
        # identifiants : jamais transmis à un autre serveur. Continuer sans eux jugerait une page publique, ou la page de
        # connexion d'un portail : en ligne même quand le service visé ne l'est pas
        if cfg["auth"] != "none" and not httpauth.same_server(home, nxt.url):
            raise Refused(f"Redirigé vers {nxt.url.scheme}://{nxt.url.netloc.decode()[:200]} sans les identifiants : "
                          "indiquez cette adresse dans l'URL")
        if nxt.url.host != req.url.host:
            # un site d'Internet (piraté) ne doit pas faire envoyer des requêtes à une machine du réseau local
            if peer and _is_public(peer[0]):
                try:
                    found = await asyncio.get_running_loop().getaddrinfo(nxt.url.host, None)
                except OSError:
                    found = []                       # nom inconnu : la connexion échouera avec le bon message
                if any(_is_public(f[4][0]) is False for f in found):
                    raise Refused(f"Redirection refusée vers le réseau local ({nxt.url.host})")
            if nxt.method == "POST":                 # un envoi n'est jamais rejoué vers un autre serveur
                nxt = c.build_request("GET", nxt.url)
        req = nxt
    raise Refused("Trop de redirections")


async def _read_text(r: httpx.Response) -> str:
    """Début de la page (MAX_BODY au plus, après décompression) pour y chercher le mot-clé."""
    chunks, size = [], 0
    async for chunk in r.aiter_raw(65536):
        chunks.append(chunk)
        size += len(chunk)
        if size >= MAX_BODY:
            break
    data = b"".join(chunks)[:MAX_BODY]
    # page demandée sans compression ; un serveur qui compresse quand même : une seule couche, taille bornée
    if r.headers.get("content-encoding", "").strip().lower() in ("gzip", "x-gzip", "deflate"):
        for wbits in (47, -15):                      # en-tête gzip ou zlib détecté, sinon deflate sans en-tête
            try:
                data = zlib.decompressobj(wbits).decompress(data, MAX_BODY)
                break
            except zlib.error:
                pass
    try:
        charset = codecs.lookup(r.charset_encoding or "utf-8").name
    except (LookupError, ValueError):
        charset = "utf-8"
    return data.decode(charset if charset in CHARSETS else "utf-8", errors="replace")


def _failure(e: Exception, timeout: float, mode: str) -> str:
    """Message pour une requête qui n'a pas abouti."""
    if isinstance(e, httpx.TimeoutException):
        return f"Délai dépassé ({timeout:g} s)"
    msg, cause = str(e), e
    while not msg and (cause := cause.__cause__ or cause.__context__):      # httpx rend parfois une erreur sans texte
        msg = str(cause)
    if httpauth.CLIENT_CERT_ALERT.search(msg):
        return "Certificat client refusé par le serveur" if mode == "mtls" else \
            "Connexion TLS refusée par le serveur (certificat client demandé ?)"
    if "CERTIFICATE_VERIFY_FAILED" in msg:
        return "Certificat TLS invalide"
    if isinstance(e, httpx.ConnectError):
        return f"Connexion impossible : {msg or 'connexion refusée'}"
    if mode == "mtls" and isinstance(e, (httpx.NetworkError, httpx.RemoteProtocolError)):
        # TLS 1.3 : le refus arrive après la connexion, et se perd souvent derrière sa coupure
        return "Connexion coupée par le serveur : certificat client sans doute refusé"
    return f"Erreur HTTP : {msg or 'connexion interrompue'}"


async def check_http(url: str, cfg: dict, timeout: float):
    mode = cfg["auth"]
    secret = httpauth.secret_key(cfg)
    if secret and not cfg[secret]:                   # configuration importée sans ses secrets : rien n'est envoyé
        return None, None, "Mot de passe, jeton ou clé à ressaisir dans le moniteur"
    try:
        verify = await httpauth.tls_context(cfg) if mode == "mtls" else _verify(cfg["verify_tls"])
    except ValueError as e:
        return False, None, f"Configuration invalide : {e}"
    start = time.perf_counter()
    try:
        async with httpx.AsyncClient(verify=verify, follow_redirects=False, timeout=timeout,
                                     headers={"User-Agent": USER_AGENT, "Accept-Encoding": "identity"}) as c:
            async def signed(renew=False):
                try:
                    return await httpauth.headers(c, cfg, renew)
                except (httpx.HTTPError, ssl.SSLError) as e:
                    raise Refused(f"Serveur OAuth2 injoignable — {_failure(e, timeout, mode)}")
            reused = mode == "oauth2" and httpauth.token_in_use(cfg)
            r = await _open(c, cfg, url, await signed())
            if r.status_code == 401 and reused:      # jeton gardé, révoqué entre-temps : un nouveau, une seule fois
                await r.aclose()
                r = await _open(c, cfg, url, await signed(renew=True))
            try:
                body = await _read_text(r) if cfg["keyword"] and cfg["method"] != "HEAD" else ""
            finally:
                await r.aclose()
    except Refused as e:
        return False, None, str(e)
    except httpx.InvalidURL as e:
        return False, None, f"Adresse invalide : {e}"
    except (httpx.HTTPError, ssl.SSLError) as e:     # (certificat client exigé en TLS 1.3 : ssl.SSLError à la lecture)
        return False, None, _failure(e, timeout, mode)
    latency = round((time.perf_counter() - start) * 1000, 2)
    label = httpauth.label(r)
    if not _status_ok(r.status_code, cfg["expected_status"]):
        if r.status_code == 401 and mode != "none":
            return False, latency, httpauth.rejected(r, mode)
        return False, latency, f"Code inattendu : {label} (attendu {cfg['expected_status']})"
    if cfg["keyword"]:
        found = cfg["keyword"] in body
        if found and cfg["keyword_absent"]:
            return False, latency, f"{label} — le mot-clé « {cfg['keyword']} » est présent"
        if not found and not cfg["keyword_absent"]:
            return False, latency, f"{label} — mot-clé « {cfg['keyword']} » introuvable"
    return True, latency, label


async def check_tcp(host: str, cfg: dict, timeout: float):
    start = time.perf_counter()
    try:
        _, writer = await asyncio.wait_for(asyncio.open_connection(host, cfg["port"]), timeout)
    except asyncio.TimeoutError:
        return False, None, f"Port {cfg['port']} : délai dépassé"
    except OSError as e:
        return False, None, f"Port {cfg['port']} fermé ({e.strerror or e})"
    latency = round((time.perf_counter() - start) * 1000, 2)
    writer.close()
    try:
        await asyncio.wait_for(writer.wait_closed(), 2)
    except Exception:
        pass
    return True, latency, f"Port {cfg['port']} ouvert"


async def check_dns(name: str, cfg: dict, timeout: float):
    if cfg["server"]:
        res = dns.asyncresolver.Resolver(configure=False)
        res.nameservers = [cfg["server"]]
    else:
        res = dns.asyncresolver.Resolver()
    qname = name
    if cfg["rtype"] == "PTR":
        try:
            qname = dns.reversename.from_address(name)
        except Exception:
            pass
    where = cfg["server"] or "résolveur système"
    start = time.perf_counter()
    try:
        ans = await res.resolve(qname, cfg["rtype"], lifetime=timeout)
    except dns.resolver.NXDOMAIN:
        return False, None, f"{name} n'existe pas ({where})"
    except dns.resolver.NoAnswer:
        return False, None, f"Aucun enregistrement {cfg['rtype']} pour {name}"
    except dns.exception.Timeout:
        return False, None, f"Le serveur DNS ne répond pas ({where})"
    except Exception as e:
        return False, None, f"Erreur DNS : {e}"
    latency = round((time.perf_counter() - start) * 1000, 2)
    values = [r.to_text().strip('"') for r in ans]
    shown = ", ".join(values[:4]) + (" …" if len(values) > 4 else "")
    if cfg["expected"] and not any(cfg["expected"].lower() in v.lower() for v in values):
        return False, latency, f"{cfg['rtype']} → {shown} (attendu : {cfg['expected']})"
    return True, latency, f"{cfg['rtype']} → {shown}"

