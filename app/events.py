"""Diffusion temps réel vers les navigateurs connectés (WebSocket)."""
import asyncio
import json
import logging

log = logging.getLogger(__name__)


class EventHub:
    def __init__(self):
        self.clients: dict = {}          # websocket -> id utilisateur
        self.roles: dict = {}            # websocket -> rôle (journal réservé aux administrateurs)
        self.listeners: list = []        # coroutines internes appelées pour chaque événement (MQTT…)
        self._tasks: set = set()

    def add(self, ws, user_id: int, role: str = "viewer"):
        self.clients[ws] = user_id
        self.roles[ws] = role

    def remove(self, ws):
        self.clients.pop(ws, None)
        self.roles.pop(ws, None)

    async def publish(self, kind: str, data, user_id: int | None = None, roles: set | None = None):
        """Diffuse un événement aux clients autorisés à le voir (ou à un seul utilisateur)."""
        from .access import scope_for, visible
        for listener in (self.listeners if kind != "logs" else ()):   # en tâche de fond, sans le journal
            t = asyncio.create_task(listener(kind, data))
            self._tasks.add(t)
            t.add_done_callback(self._tasks.discard)
        if not self.clients:
            return
        msg = json.dumps({"type": kind, "data": data})
        targets = []
        for ws, uid in list(self.clients.items()):
            if user_id is not None and uid != user_id:
                continue
            if roles is not None and self.roles.get(ws) not in roles:
                continue
            try:
                if visible(await scope_for(uid), kind, data):
                    targets.append(ws)
            except Exception:
                log.exception("Périmètre de l'utilisateur %s illisible", uid)
        if not targets:
            return

        async def send(ws):
            try:
                await asyncio.wait_for(ws.send_text(msg), timeout=5)
            except Exception:
                self.clients.pop(ws, None)          # navigateur parti ou bloqué : déconnecté
        # envois en parallèle : un navigateur lent ne retarde ni les autres ni les moniteurs
        await asyncio.gather(*(send(ws) for ws in targets))

    async def drop_user(self, user_id: int):
        """Ferme les connexions temps réel d'un utilisateur supprimé."""
        for ws, uid in list(self.clients.items()):
            if uid == user_id:
                self.clients.pop(ws, None)
                try:
                    await ws.close(code=4401)
                except Exception:
                    pass


hub = EventHub()
