"""Authentification à deux facteurs : TOTP (RFC 6238) et codes de secours.

Compatible Google Authenticator, Aegis, 2FAS, FreeOTP, Bitwarden… (SHA-1, 6 chiffres, 30 s).
"""
import base64
import hashlib
import hmac
import io
import json
import secrets
import struct
import time
from urllib.parse import quote

import segno

ISSUER = "WakeMyLAN"
STEP = 30
DIGITS = 6
WINDOW = 1                  # tolérance d'un pas (± 30 s) pour les horloges décalées
RECOVERY_COUNT = 10
CHALLENGE_TTL = 300         # secondes pour saisir le code après le mot de passe
CHALLENGE_ATTEMPTS = 5


def new_secret() -> str:
    return base64.b32encode(secrets.token_bytes(20)).decode().rstrip("=")


def _code_at(secret: str, step: int) -> str:
    key = base64.b32decode(secret + "=" * (-len(secret) % 8), casefold=True)
    digest = hmac.new(key, struct.pack(">Q", step), hashlib.sha1).digest()
    off = digest[-1] & 0x0F
    value = struct.unpack(">I", digest[off:off + 4])[0] & 0x7FFFFFFF
    return str(value % 10 ** DIGITS).zfill(DIGITS)


def verify_totp(secret: str, code: str, last_step: int = 0, now: float | None = None) -> int | None:
    """Retourne le pas validé (à mémoriser contre le rejeu) ou None."""
    code = "".join(c for c in (code or "") if c in "0123456789")      # (isdigit accepte aussi « ٣ »)
    if len(code) != DIGITS or not secret:
        return None
    current = int((now or time.time()) // STEP)
    for step in range(current - WINDOW, current + WINDOW + 1):
        if step > last_step and hmac.compare_digest(_code_at(secret, step), code):
            return step
    return None


def provisioning_uri(secret: str, account: str) -> str:
    label = quote(f"{ISSUER}:{account}")
    return (f"otpauth://totp/{label}?secret={secret}&issuer={quote(ISSUER)}"
            f"&algorithm=SHA1&digits={DIGITS}&period={STEP}")


def qr_svg(uri: str) -> str:
    """QR code en SVG (couleurs explicites : lisible quel que soit le thème).

    Sans taille fixe (viewBox seule) : l'image s'adapte à son cadre au lieu d'être coupée quand le lien
    est long ; marge blanche de 4 modules, comme le recommande la norme QR pour les lecteurs."""
    buf = io.BytesIO()
    segno.make(uri, error="m").save(buf, kind="svg", scale=1, border=4, dark="#000000", light="#ffffff",
                                    xmldecl=False, svgns=True, omitsize=True)
    return buf.getvalue().decode()


# ------------------------------------------------------------------ codes de secours
def _hash_code(code: str) -> str:
    return hashlib.sha256(code.replace("-", "").strip().lower().encode()).hexdigest()


def new_recovery_codes() -> tuple[list[str], str]:
    """(codes en clair à montrer une seule fois, JSON des empreintes à stocker)."""
    alphabet = "abcdefghjkmnpqrstuvwxyz23456789"
    codes = ["".join(secrets.choice(alphabet) for _ in range(4)) + "-" +
             "".join(secrets.choice(alphabet) for _ in range(4)) for _ in range(RECOVERY_COUNT)]
    return codes, json.dumps([_hash_code(c) for c in codes])


def use_recovery_code(stored: str | None, code: str) -> str | None:
    """Si le code est valide : retourne le JSON mis à jour (code consommé). Sinon None."""
    try:
        hashes = json.loads(stored or "[]")
    except ValueError:
        return None
    h = _hash_code(code)
    for i, x in enumerate(hashes):
        if hmac.compare_digest(x, h):
            del hashes[i]
            return json.dumps(hashes)
    return None


def remaining_recovery(stored: str | None) -> int:
    try:
        return len(json.loads(stored or "[]"))
    except ValueError:
        return 0


# ------------------------------------------------------------------ défis de connexion
_challenges: dict[str, dict] = {}


def new_challenge(user_id: int) -> str:
    now = time.time()
    for k in [k for k, v in _challenges.items() if v["expires"] < now]:
        del _challenges[k]
    token = secrets.token_urlsafe(24)
    _challenges[token] = {"user_id": user_id, "expires": now + CHALLENGE_TTL, "attempts": 0}
    return token


def get_challenge(token: str) -> dict | None:
    ch = _challenges.get(token or "")
    if not ch or ch["expires"] < time.time() or ch["attempts"] >= CHALLENGE_ATTEMPTS:
        _challenges.pop(token or "", None)
        return None
    return ch


def drop_challenge(token: str):
    _challenges.pop(token, None)
