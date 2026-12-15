"""Vérifications HTTP(S), port TCP et DNS (étape 2)."""
import asyncio
import ipaddress
import re
import time

import dns.asyncresolver
import dns.exception
import dns.resolver
import dns.reversename
import httpx

DNS_TYPES = ("A", "AAAA", "CNAME", "MX", "TXT", "NS", "PTR", "SRV", "SOA")
STATUS_RE = re.compile(r"^\s*\d{3}(\s*-\s*\d{3})?(\s*,\s*\d{3}(\s*-\s*\d{3})?)*\s*$")
USER_AGENT = "WakeMyLAN/1.0 (moniteur HTTP)"
MAX_BODY = 1_000_000          # octets lus au plus pour chercher le mot-clé (protège la mémoire du Pi)

# Valeurs par défaut de la configuration propre à chaque type (colonne monitors.config).
CONFIG_DEFAULTS = {
    "http": {"method": "GET", "expected_status": "200-399", "keyword": "", "keyword_absent": False,
             "verify_tls": True, "follow_redirects": True},
    "tcp": {"port": 22},
    "dns": {"server": "", "rtype": "A", "expected": ""},
    # groupe (service) — seuils sur les membres FACULTATIFS en ligne (None = tous) :
    #   up_min      : en ligne si au moins up_min facultatifs répondent
    #   down_below  : en défaut si moins de down_below facultatifs répondent (0 = jamais à cause d'eux)
    #   entre les deux : partiel. Un membre obligatoire hors ligne met toujours le groupe en défaut.
    "group": {"up_min": None, "down_below": 1},
    # bases de données : sans identifiant, poignée de main du protocole ; avec, connexion + requête
    "mysql": {"port": 3306, "username": "", "password": "", "database": "", "query": "", "tls": False, "verify_tls": True},
    "mssql": {"port": 1433, "username": "", "password": "", "database": "", "query": ""},
    "mongodb": {"port": 27017, "username": "", "password": "", "database": "admin", "tls": False, "verify_tls": True},
    "postgres": {"port": 5432, "username": "", "password": "", "database": "postgres", "query": "", "tls": False, "verify_tls": True},
    "redis": {"port": 6379, "username": "", "password": "", "tls": False, "verify_tls": True},
    # autres services
    "mqtt": {"port": 1883, "username": "", "password": "", "tls": False, "verify_tls": True},
    "ntp": {"port": 123, "max_offset_ms": 1000},
    "smtp": {"port": 25, "security": "none", "username": "", "password": "", "verify_tls": True},
    "imap": {"port": 143, "security": "none", "username": "", "password": "", "verify_tls": True},
    "pop": {"port": 110, "security": "none", "username": "", "password": "", "verify_tls": True},
}
SERVICE_TYPES = ("mysql", "mssql", "mongodb", "postgres", "redis", "mqtt", "ntp", "smtp", "imap", "pop")
DB_TLS_TYPES = ("mysql", "mongodb", "postgres", "redis")
SECRET_CONFIG_KEYS = ("password",)        # jamais renvoyés au navigateur


def clean_config(mtype: str, cfg: dict | None) -> dict:
    """Valide et normalise la configuration d'un moniteur. Lève ValueError en cas d'erreur."""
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


async def check_http(url: str, cfg: dict, timeout: float):
    start = time.perf_counter()
    try:
        async with httpx.AsyncClient(verify=_verify(cfg["verify_tls"]), follow_redirects=cfg["follow_redirects"],
                                     timeout=timeout, headers={"User-Agent": USER_AGENT}) as c:
            async with c.stream(cfg["method"], url) as r:
                body = ""
                if cfg["keyword"] and cfg["method"] != "HEAD":
                    chunks, size = [], 0
                    async for chunk in r.aiter_bytes():
                        chunks.append(chunk)
                        size += len(chunk)
                        if size >= MAX_BODY:
                            break
                    body = b"".join(chunks)[:MAX_BODY].decode(r.encoding or "utf-8", errors="replace")
    except httpx.TimeoutException:
        return False, None, f"Délai dépassé ({timeout:g} s)"
    except httpx.ConnectError as e:
        msg = str(e) or "connexion refusée"
        if "CERTIFICATE_VERIFY_FAILED" in msg:
            return False, None, "Certificat TLS invalide"
        return False, None, f"Connexion impossible : {msg}"
    except httpx.HTTPError as e:
        return False, None, f"Erreur HTTP : {e}"
    latency = round((time.perf_counter() - start) * 1000, 2)
    label = f"{r.status_code} {r.reason_phrase}".strip()
    if not _status_ok(r.status_code, cfg["expected_status"]):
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

