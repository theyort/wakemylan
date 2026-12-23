"""Rôles et périmètre d'accès des utilisateurs.

- admin     : tout, y compris utilisateurs, groupes et paramètres ; voit toujours toutes les machines.
- operator  : réveiller, gérer appareils et moniteurs, dans son périmètre.
- viewer    : consultation seule, dans son périmètre.

Le périmètre d'un utilisateur non administrateur est soit « toutes les machines » (all_devices=1),
soit l'ensemble des machines des groupes qui lui sont attribués.
"""
from dataclasses import dataclass, field

from fastapi import Depends, HTTPException

from .db import db

ROLES = {"viewer": 1, "operator": 2, "admin": 3}


@dataclass
class Scope:
    all: bool = True
    devices: set = field(default_factory=set)
    monitors: set = field(default_factory=set)
    macs: set = field(default_factory=set)
    groups: set = field(default_factory=set)

    def device(self, did) -> bool:
        return self.all or did in self.devices

    def monitor(self, mid) -> bool:
        return self.all or mid in self.monitors

    def mac(self, mac) -> bool:
        return self.all or (mac or "").lower() in self.macs

    def group(self, gid) -> bool:
        return self.all or gid in self.groups


ALL = Scope(all=True)
_cache: dict[int, Scope] = {}
_generation = 0


def invalidate():
    """À appeler après toute modification de groupes, d'utilisateurs ou de moniteurs."""
    global _generation
    _generation += 1
    _cache.clear()


async def scope_for(user_id: int) -> Scope:
    if user_id in _cache:
        return _cache[user_id]
    gen = _generation
    u = await db.one("SELECT role, all_devices FROM users WHERE id=?", (user_id,))
    if not u:
        sc = Scope(all=False)
    elif u["role"] == "admin" or u["all_devices"]:
        sc = ALL
    else:
        groups = {r["group_id"] for r in await db.all(
            "SELECT group_id FROM user_machine_groups WHERE user_id=?", (user_id,))}
        devs = await db.all(
            "SELECT DISTINCT d.id, d.mac FROM devices d JOIN machine_group_members g ON g.device_id = d.id "
            "JOIN user_machine_groups ug ON ug.group_id = g.group_id WHERE ug.user_id=?", (user_id,))
        ids = {d["id"] for d in devs}
        alt = await db.all(f"SELECT mac FROM device_macs WHERE device_id IN ({in_marks(ids)})", tuple(ids))
        mons = await db.all(f"SELECT id FROM monitors WHERE device_id IN ({in_marks(ids)})", tuple(ids))
        sc = Scope(all=False, devices=ids, monitors={m["id"] for m in mons},
                   macs={d["mac"].lower() for d in devs} | {r["mac"].lower() for r in alt}, groups=groups)
    # droits modifiés pendant le calcul (requêtes en attente) : résultat utilisé une fois, mais pas gardé —
    # sinon un périmètre retiré resterait en cache jusqu'à la modification suivante
    if gen == _generation:
        _cache[user_id] = sc
    return sc


def in_marks(values) -> str:
    """Marqueurs pour une clause IN (...) ; une liste vide donne NULL, qui ne correspond à rien."""
    return ",".join("?" for _ in values) or "NULL"


def visible(scope: Scope, kind: str, data) -> bool:
    """Un événement temps réel peut-il être envoyé à un client ayant ce périmètre ?"""
    if scope.all or not isinstance(data, dict):
        return True
    if kind == "device":
        return scope.device(data.get("id"))
    if kind == "device_event":
        return scope.device(data.get("device_id"))
    if kind in ("heartbeat", "wol_exhausted"):
        return scope.monitor(data.get("monitor_id"))
    if kind in ("monitor", "monitor_state"):              # (monitor_deleted : un simple numéro, comme device_deleted)
        return scope.monitor(data.get("id"))
    if kind == "wol":
        return scope.mac(data.get("mac"))
    return True


def redact(scope: Scope, kind: str, data):
    """Donnée visible par ce périmètre, sans les détails d'une machine qui n'en fait pas partie."""
    if scope.all or not isinstance(data, dict):
        return data
    if kind == "monitor" and data.get("wol_mac") and not scope.mac(data["wol_mac"]):
        return {**data, "wol_mac": None}                  # MAC d'une autre machine, choisie par un administrateur
    if kind == "scan":
        return {**data, "interface": None, "omada_error": None, "omada_clients": None}
    return data


# --- dépendances FastAPI -------------------------------------------------------
from .auth import require_user  # noqa: E402  (auth importe db, pas access)


async def get_scope(user=Depends(require_user)) -> Scope:
    return await scope_for(user["id"])


def require_role(minimum: str):
    async def dep(user=Depends(require_user)):
        if ROLES.get(user["role"], 0) < ROLES[minimum]:
            raise HTTPException(403, "Droits insuffisants pour cette action")
        return user
    return dep


require_operator = require_role("operator")
require_admin = require_role("admin")
