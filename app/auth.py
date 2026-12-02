"""Authentification : comptes utilisateurs (avec rôle), sessions par cookie."""
import asyncio
import base64
import hashlib
import hmac
import secrets
import time
from collections import defaultdict, deque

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


# scrypt est volontairement coûteux (~0,1 s sur un Pi) : calculé hors de la boucle asynchrone
# pour ne pas figer les moniteurs et le temps réel pendant une connexion.
async def hash_password(pw: str) -> str:
    return await asyncio.to_thread(_hash_sync, pw)


async def check_password(pw: str, stored: str | None) -> bool:
    # identifiant inconnu : on calcule quand même un hachage, pour un temps de réponse identique
    return await asyncio.to_thread(_check_sync, pw, stored or _DUMMY_HASH)


_DUMMY_HASH = _hash_sync(secrets.token_urlsafe(16))


class LoginGuard:
    """Anti force brute : au-delà de MAX_FAILS échecs en WINDOW secondes pour une même adresse IP
    (ou un même identifiant), nouvelles tentatives refusées pendant LOCK secondes."""
    MAX_FAILS, WINDOW, LOCK = 5, 900, 300

    def __init__(self):
        self.fails: dict[str, deque] = defaultdict(deque)
        self.locked: dict[str, float] = {}

    def _keys(self, ip: str, username: str | None):
        return [f"ip:{ip}"] + ([f"user:{username.strip().lower()}"] if username else [])

    def check(self, ip: str, username: str | None = None):
        now = time.time()
        for k in self._keys(ip, username):
            until = self.locked.get(k, 0)
            if until > now:
                raise HTTPException(429, f"Trop de tentatives : réessayez dans {int(until - now) + 1} s")

    def failure(self, ip: str, username: str | None = None):
        now = time.time()
        for k in self._keys(ip, username):
            q = self.fails[k]
            q.append(now)
            while q and q[0] < now - self.WINDOW:
                q.popleft()
            if len(q) >= self.MAX_FAILS:
                self.locked[k] = now + self.LOCK
                q.clear()
        if len(self.fails) > 10000:                      # garde-fou mémoire
            self.fails.clear()

    def success(self, ip: str, username: str | None = None):
        for k in self._keys(ip, username):
            self.fails.pop(k, None)
            self.locked.pop(k, None)


login_guard = LoginGuard()


def client_ip(request) -> str:
    return request.client.host if request.client else "?"


async def setup_required() -> bool:
    return (await db.one("SELECT COUNT(*) AS n FROM users"))["n"] == 0


async def create_session(user_id: int, mfa_setup: bool = False) -> tuple[str, int]:
    """mfa_setup : session limitée à la configuration de la MFA imposée (30 min)."""
    token = secrets.token_urlsafe(32)
    max_age = 1800 if mfa_setup else int(db.setting("session_days")) * 86400
    await db.insert("sessions", {"token": token, "user_id": user_id, "expires": time.time() + max_age,
                                 "mfa_setup": int(mfa_setup)})
    return token, max_age


def mfa_required_for(role: str) -> bool:
    roles = {r.strip() for r in (db.setting("mfa_required_roles") or "").split(",") if r.strip()}
    return role in roles


async def user_from_token(token: str | None):
    if not token:
        return None
    return await db.one(
        "SELECT u.id, u.username, u.role, u.all_devices, u.totp_enabled, u.lang, s.mfa_setup "
        "FROM sessions s JOIN users u ON u.id = s.user_id "
        "WHERE s.token=? AND s.expires > ?", (token, time.time()))


async def require_user(request: Request):
    user = await user_from_token(request.cookies.get(COOKIE))
    if not user:
        raise HTTPException(401, "Authentification requise")
    # MFA imposée mais pas encore configurée : seule la configuration est permise
    if user["mfa_setup"] and not request.url.path.startswith("/api/auth/mfa"):
        raise HTTPException(403, "Configurez d'abord l'authentification à deux facteurs")
    request.state.username = user["username"]        # pour le journal des requêtes
    return user
