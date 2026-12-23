"""Diffusion temps réel vers les navigateurs connectés (WebSocket)."""
import asyncio
import json
import logging
from contextlib import asynccontextmanager

log = logging.getLogger(__name__)


class EventHub:
    def __init__(self):
        self.clients: dict = {}          # websocket -> id utilisateur
        self.roles: dict = {}            # websocket -> rôle (journal réservé aux administrateurs)
        self.tokens: dict = {}           # websocket -> jeton de session (fermeture à la déconnexion)
        self.listeners: list = []        # coroutines internes appelées pour chaque événement (MQTT…)
        self._tasks: set = set()
        self._held: dict = {}            # tâche -> événements mis de côté (voir deferred)

    @asynccontextmanager
    async def deferred(self):
        """Événements de la tâche courante mis de côté, puis diffusés à la sortie du bloc (abandonnés en
        cas d'erreur). À placer autour d'une transaction : la base n'attend jamais un navigateur lent,
        et rien n'est annoncé qui serait ensuite annulé."""
        task = asyncio.current_task()
        if task in self._held:                   # déjà dans un bloc : il diffusera à sa sortie
            yield
            return
        self._held[task] = buf = []
        try:
            yield
        finally:
            self._held.pop(task, None)
        for kind, data, user_id, roles in buf:  # (pas atteint si le bloc a échoué)
            await self.publish(kind, data, user_id, roles)

    def add(self, ws, user_id: int, role: str = "viewer", token: str | None = None):
        self.clients[ws] = user_id
        self.roles[ws] = role
        self.tokens[ws] = token

    def remove(self, ws):
        self.clients.pop(ws, None)
        self.roles.pop(ws, None)
        self.tokens.pop(ws, None)

    def set_role(self, user_id: int, role: str):
        """Rôle modifié : appliqué immédiatement aux connexions ouvertes."""
        for ws, uid in list(self.clients.items()):
            if uid == user_id:
                self.roles[ws] = role

    async def publish(self, kind: str, data, user_id: int | None = None, roles: set | None = None):
        """Diffuse un événement aux clients autorisés à le voir (ou à un seul utilisateur)."""
        held = self._held.get(asyncio.current_task()) if self._held else None
        if held is not None:
            held.append((kind, data, user_id, roles))
            return
        from .access import redact, scope_for, visible
        for listener in (self.listeners if kind != "logs" else ()):   # en tâche de fond, sans le journal
            t = asyncio.create_task(listener(kind, data))
            self._tasks.add(t)
            t.add_done_callback(self._tasks.discard)
        if not self.clients:
            return
        # le jeton d'un moniteur Push permet d'envoyer des battements : jamais transmis à un lecteur
        # (ni un secret écrit dans l'adresse d'une sonde HTTP)
        for_viewer = data
        if kind == "monitor" and isinstance(data, dict) and (data.get("push_token") or "@" in str(data.get("target"))
                                                             or "?" in str(data.get("target"))):
            from .netutil import mask_url
            for_viewer = {**data, "push_token": None, "target": mask_url(data.get("target"))}
        texts: dict[int, str] = {}                  # encodé une seule fois par version de la donnée

        def encoded(value) -> str:
            if id(value) not in texts:
                texts[id(value)] = json.dumps({"type": kind, "data": value})
            return texts[id(value)]
        targets, kept = [], []
        for ws, uid in list(self.clients.items()):
            if user_id is not None and uid != user_id:
                continue
            if roles is not None and self.roles.get(ws) not in roles:
                continue
            try:
                scope = await scope_for(uid)
                if visible(scope, kind, data):
                    value = redact(scope, kind, for_viewer if self.roles.get(ws) == "viewer" else data)
                    kept.append(value)               # gardée en vie : son id() sert de clé
                    targets.append((ws, encoded(value)))
            except Exception:
                log.exception("Périmètre de l'utilisateur %s illisible", uid)
        if not targets:
            return

        async def send(ws, text):
            try:
                await asyncio.wait_for(ws.send_text(text), timeout=5)
            except Exception:
                self.remove(ws)                     # navigateur parti ou bloqué : déconnecté
        # envois en parallèle : un navigateur lent ne retarde ni les autres ni les moniteurs
        await asyncio.gather(*(send(ws, text) for ws, text in targets))

    async def _close(self, ws):
        self.remove(ws)
        try:
            await ws.close(code=4401)
        except Exception:
            pass

    async def drop_user(self, user_id: int, keep_token: str | None = None):
        """Ferme les connexions temps réel d'un utilisateur (supprimé, mot de passe changé…),
        sauf éventuellement celle de la session en cours."""
        for ws, uid in list(self.clients.items()):
            if uid == user_id and (keep_token is None or self.tokens.get(ws) != keep_token):
                await self._close(ws)

    async def drop_token(self, token: str):
        """Ferme les connexions temps réel d'une session (déconnexion)."""
        for ws, t in list(self.tokens.items()):
            if t == token:
                await self._close(ws)


hub = EventHub()
