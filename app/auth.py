"""Authentification : comptes utilisateurs (avec rôle), sessions par cookie."""
import asyncio
import base64
import hashlib
import hmac
import secrets
import time
from collections import defaultdict, deque
from concurrent.futures import ThreadPoolExecutor

from fastapi import HTTPException, Request

from .db import db

COOKIE = "wolw_session"


def _hash_sync(pw: str) -> str:
    salt = secrets.token_bytes(16)
    h = hashlib.scrypt(pw.encode(), salt=salt, n=2**14, r=8, p=1)
    return "scrypt$" + base64.b64encode(salt).decode() + "$" + base64.b64encode(h).decode()


def _check_sync(pw: str, stored: str) -> bool:
    try:
        _, salt, h = stored.split("$")
        calc = hashlib.scrypt(pw.encode(), salt=base64.b64decode(salt), n=2**14, r=8, p=1)
        return hmac.compare_digest(calc, base64.b64decode(h))
    except Exception:
        return False


# scrypt est volontairement coûteux (~0,1 s et 16 Mo sur un Pi) : calculé hors de la boucle asynchrone
# pour ne pas figer les moniteurs et le temps réel pendant une connexion, dans des fils réservés
# (jamais bloqués par une sonde lente) et limités à 2 (mémoire bornée en cas de rafale de tentatives).
_POOL = ThreadPoolExecutor(max_workers=2, thread_name_prefix="scrypt")


async def hash_password(pw: str) -> str:
    return await asyncio.get_running_loop().run_in_executor(_POOL, _hash_sync, pw)


async def check_password(pw: str, stored: str | None) -> bool:
    # identifiant inconnu : on calcule quand même un hachage, pour un temps de réponse identique
    return await asyncio.get_running_loop().run_in_executor(_POOL, _check_sync, pw, stored or _DUMMY_HASH)


_DUMMY_HASH = _hash_sync(secrets.token_urlsafe(16))


class LoginGuard:
    """Anti force brute : au-delà de MAX_FAILS échecs en WINDOW secondes pour une même adresse IP
    (ou un même identifiant), nouvelles tentatives refusées pendant LOCK secondes."""
    MAX_FAILS, WINDOW, LOCK = 5, 900, 300
    LOCK_MFA = 900                  # code MFA : le mot de passe est déjà connu de celui qui essaie

    def __init__(self):
        self.fails: dict[str, deque] = defaultdict(deque)
        self.locked: dict[str, float] = {}
        # (IP, identifiant) déjà connectés avec succès : le blocage d'un identifiant (attaque depuis
        # d'autres adresses) ne les empêche pas de se connecter avec le bon mot de passe
        self.trusted: dict[tuple, float] = {}
        self._pruned = 0.0

    def _keys(self, ip: str, username: str | None, mfa_user: int | None = None) -> list[str]:
        """Compteurs d'un essai : adresse IP, identifiant, et le couple des deux (ou le compte qui saisit son
        code MFA depuis cette adresse)."""
        keys = [f"ip:{ip}"]
        if username:
            name = username.strip().lower()
            keys += [f"user:{name}", f"pair:{ip}|{name}"]
        if mfa_user is not None:
            keys.append(f"pairmfa:{ip}|{mfa_user}")
        return keys

    def check(self, ip: str, username: str | None = None, mfa_user: int | None = None):
        keys = self._keys(ip, username, mfa_user)
        if username and self.trusted.get((ip, username.strip().lower()), 0) > time.time() - 90 * 86400:
            # le blocage de l'identifiant (essais venus d'ailleurs) ne s'applique pas ; celui de ce couple, si
            keys = [k for k in keys if not k.startswith("user:")]
        self._check(keys)

    def _check(self, keys: list[str]):
        now = time.time()
        for k in keys:
            until = self.locked.get(k, 0)
            if until > now:
                raise HTTPException(429, f"Trop de tentatives : réessayez dans {int(until - now) + 1} s")

    def attempt(self, ip: str, username: str | None = None, mfa_user: int | None = None) -> list:
        """Vérifie les blocages puis compte l'essai comme un échec AVANT la vérification du mot de passe
        ou du code : des essais simultanés ne peuvent pas tous passer avant le premier échec. Essai
        réussi : success() (connexion complète) ou undo() (étape intermédiaire)."""
        self.check(ip, username, mfa_user)
        return self._count(self._keys(ip, username, mfa_user))

    def attempt_account(self, kind: str, user_id: int) -> list:
        """Essais comptés par compte, quelle que soit l'adresse : code MFA à la connexion (« mfa »),
        mot de passe ou code redemandé dans une session ouverte (« session »)."""
        keys = [f"{kind}:{user_id}"]
        self._check(keys)
        return self._count(keys)

    def _count(self, keys: list[str]) -> list:
        now = time.time()
        done = []
        for k in keys:
            q = self.fails[k]
            while q and q[0] < now - self.WINDOW:
                q.popleft()
            before = list(q)
            q.append(now)
            if len(q) >= self.MAX_FAILS:
                self.locked[k] = now + (self.LOCK_MFA if k.startswith("mfa:") else self.LOCK)
                q.clear()
                done.append((k, now, before))
            else:
                done.append((k, now, None))
        self._limit(now)
        return done

    def undo(self, counted: list):
        """L'essai était bon : il ne compte plus. Les échecs précédents, eux, restent comptés."""
        for k, ts, before in counted:
            if before is not None:                       # cet essai avait déclenché le blocage
                if self.locked.get(k) == ts + self.LOCK:
                    del self.locked[k]
                    self.fails[k] = deque(before + list(self.fails.get(k, ())))
            elif ts in self.fails.get(k, ()):
                self.fails[k].remove(ts)

    def _limit(self, now: float):
        # au plus un nettoyage par minute : le relancer à chaque échec coûterait O(n²) en cas de rafale
        if (len(self.fails) > 10000 or len(self.locked) > 10000) and now - self._pruned > 60:
            self._pruned = now
            self._prune(now)

    def _prune(self, now: float):
        """Garde-fou mémoire : on oublie seulement les échecs trop anciens et les blocages expirés
        (tout effacer permettrait à une attaque répartie de lever les blocages en cours)."""
        for k in [k for k, q in self.fails.items() if not q or q[-1] < now - self.WINDOW]:
            del self.fails[k]
        for k in [k for k, until in self.locked.items() if until <= now]:
            del self.locked[k]
        if len(self.fails) > 50000:                      # attaque massive : on garde les plus récents
            for k in sorted(self.fails, key=lambda k: self.fails[k][-1])[:len(self.fails) - 50000]:
                del self.fails[k]

    def clear_account(self, kind: str, user_id: int):
        self.fails.pop(f"{kind}:{user_id}", None)
        self.locked.pop(f"{kind}:{user_id}", None)

    def success(self, ip: str, username: str, counted: list, mfa_user: int | None = None):
        """Connexion complète : cet essai (counted) et les échecs précédents de ce compte depuis cette adresse
        sont oubliés. Ceux des autres comptes restent comptés pour l'adresse : sinon, une connexion à son
        propre compte entre deux séries d'essais permettrait de chercher sans limite le mot de passe d'un autre."""
        self.undo(counted)
        if len(self.trusted) > 5000:
            self.trusted.clear()
        self.trusted[(ip, username.strip().lower())] = time.time()
        for k in self._keys(ip, username, mfa_user)[1:]:
            mine = self.fails.pop(k, ())
            self.locked.pop(k, None)
            if k.startswith("pair") and (q := self.fails.get(f"ip:{ip}")):
                for ts in mine:                          # même essai, même heure dans chaque compteur
                    if ts in q:
                        q.remove(ts)


login_guard = LoginGuard()


def token_hash(token: str | None) -> str:
    """Empreinte enregistrée dans la base à la place du jeton : une copie de la base (sauvegarde, carte SD)
    ne permet pas de reprendre une session ouverte. Le jeton est aléatoire (256 bits) : pas de sel utile."""
    return "h:" + hashlib.sha256((token or "").encode()).hexdigest()


def client_ip(request) -> str:
    return request.client.host if request.client else "?"


async def setup_required() -> bool:
    return (await db.one("SELECT COUNT(*) AS n FROM users"))["n"] == 0


async def create_session(user_id: int, mfa_setup: bool = False, pw_hash: str | None = None) -> tuple[str | None, int]:
    """mfa_setup : session limitée à la configuration de la MFA imposée (30 min). pw_hash : session ouverte
    seulement si le mot de passe du compte est encore celui-là (None sinon)."""
    token = secrets.token_urlsafe(32)
    max_age = 1800 if mfa_setup else int(db.setting("session_days")) * 86400
    _, created = await db.execute(
        "INSERT INTO sessions(token, user_id, expires, mfa_setup) SELECT ?, id, ?, ? FROM users "
        "WHERE id=? AND (? IS NULL OR pw_hash=?)",
        (token_hash(token), time.time() + max_age, int(mfa_setup), user_id, pw_hash, pw_hash))
    return (token if created else None), max_age


def mfa_required_for(role: str) -> bool:
    roles = {r.strip() for r in (db.setting("mfa_required_roles") or "").split(",") if r.strip()}
    return role in roles


async def user_from_token(token: str | None):
    if not token:
        return None
    u = await db.one(
        "SELECT u.id, u.username, u.role, u.all_devices, u.totp_enabled, u.lang, s.mfa_setup "
        "FROM sessions s JOIN users u ON u.id = s.user_id "
        "WHERE s.token=? AND s.expires > ?", (token_hash(token), time.time()))
    # MFA imposée au rôle actuel (réglage modifié, utilisateur promu…) : appliquée tout de suite aux
    # sessions déjà ouvertes, pas seulement à la prochaine connexion
    if u and not u["totp_enabled"] and mfa_required_for(u["role"]):
        u["mfa_setup"] = 1
    return u


async def require_user(request: Request):
    user = await user_from_token(request.cookies.get(COOKIE))
    if not user:
        raise HTTPException(401, "Authentification requise")
    # MFA imposée mais pas encore configurée : seule la configuration est permise
    if user["mfa_setup"] and not request.url.path.startswith("/api/auth/mfa"):
        raise HTTPException(403, "Configurez d'abord l'authentification à deux facteurs")
    request.state.username = user["username"]        # pour le journal des requêtes
    return user
