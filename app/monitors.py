"""Moniteurs (façon Uptime Kuma) et watchdog Wake-on-LAN."""
import asyncio
import json
import logging
import random
import time
from datetime import datetime

from icmplib import async_ping

from . import maintenance, notify
from .checks import SERVICE_TYPES, check_dns, check_http, check_tcp, clean_config
from . import omada, opnsense, probes
from .db import db
from .discovery import device_macs, discovery
from .events import hub
from .influx import influx
from .wol import wake

log = logging.getLogger(__name__)

# Statuts (mêmes conventions qu'Uptime Kuma)
DOWN, UP, PENDING, MAINTENANCE, PARTIAL, UNKNOWN = 0, 1, 2, 3, 4, -1
MONITOR_TYPES = {
    "ping": "Ping (ICMP)",
    "arp": "Présence ARP (fonctionne même si le ping est bloqué)",
    "omada": "Présence Wi-Fi (contrôleur Omada, sans contacter l'appareil)",
    "opnsense": "Service ou passerelle OPNsense (API du pare-feu)",
    "http": "HTTP(S)",
    "tcp": "Port TCP",
    "dns": "Résolution DNS",
    "group": "Groupe (service)",
    "push": "Push HTTP",
    "mysql": "MariaDB / MySQL",
    "mssql": "SQL Server",
    "mongodb": "MongoDB",
    "postgres": "PostgreSQL",
    "redis": "Redis",
    "mqtt": "MQTT",
    "ntp": "NTP",
    "smtp": "SMTP",
    "imap": "IMAP",
    "pop": "POP3",
}
# types qui peuvent viser un appareil découvert (son IP courante)
DEVICE_TYPES = ("ping", "arp", "omada", "tcp", "mysql", "mssql", "mongodb", "postgres", "redis", "mqtt", "ntp",
                "smtp", "imap", "pop")


def in_window(start: str | None, end: str | None, now: datetime | None = None) -> bool:
    """Plage horaire HH:MM–HH:MM, éventuellement à cheval sur minuit. Vide (ou début = fin) = toujours."""
    if not start or not end or start == end:
        return True
    now = now or datetime.now()
    cur = now.hour * 60 + now.minute
    s = int(start[:2]) * 60 + int(start[3:5])
    e = int(end[:2]) * 60 + int(end[3:5])
    return s <= cur < e if s <= e else (cur >= s or cur < e)


async def resolve_target(m) -> str | None:
    if m["device_id"]:
        d = await db.one("SELECT ip FROM devices WHERE id=?", (m["device_id"],))
        if d and d["ip"]:
            return d["ip"]
    return m["target"]


async def evaluate_group(m) -> tuple[str, str]:
    """État d'un groupe d'après ses membres : ("up" | "partial" | "down" | "maint" | "empty" | "wait", message).

    - un membre OBLIGATOIRE hors ligne  -> défaut ; un obligatoire partiel -> au mieux partiel
    - membres FACULTATIFS en ligne : >= up_min -> en ligne ; < down_below -> défaut ; entre les deux -> partiel
    Membres en maintenance ou en pause : ignorés. En attente (nouvel essai) ou partiel = encore en ligne."""
    cfg = clean_config("group", json.loads(m["config"] or "{}"))
    rows = await db.all("SELECT name, type, status, enabled, group_required FROM monitors WHERE parent_id=?", (m["id"],))
    # un membre tout juste activé / modifié n'a pas encore d'état : on attend son premier résultat
    # (sauf un sous-groupe sans état : vide ou sans membre actif, il resterait ainsi indéfiniment)
    if any(r["enabled"] and r["status"] == UNKNOWN and r["type"] != "group" for r in rows):
        return "wait", "En attente du premier résultat d'un membre"
    active = [r for r in rows if r["enabled"] and r["status"] in (UP, DOWN, PENDING, PARTIAL)]
    in_maint = [r for r in rows if r["enabled"] and r["status"] == MAINTENANCE]
    if not active:
        if in_maint:
            return "maint", f"Tous les membres actifs sont en maintenance ({len(in_maint)})"
        return "empty", "Aucun membre actif dans ce groupe" if rows else "Groupe vide : ajoutez des moniteurs"
    is_up = lambda r: r["status"] in (UP, PENDING, PARTIAL)
    req = [r for r in active if r["group_required"]]
    opt = [r for r in active if not r["group_required"]]
    req_down = [r for r in req if not is_up(r)]
    opt_up = sum(1 for r in opt if is_up(r))
    n = len(opt)
    up_min = n if cfg["up_min"] is None else min(cfg["up_min"], n)
    down_below = n if cfg["down_below"] is None else min(cfg["down_below"], up_min)

    parts = []
    if req:
        parts.append(f"obligatoires {len(req) - len(req_down)}/{len(req)}")
    if opt:
        parts.append(f"facultatifs {opt_up}/{n}")
    msg = " · ".join(parts) + " en ligne"
    off = [r["name"] for r in active if not is_up(r)]
    if off:
        msg += " — hors ligne : " + ", ".join(off[:5]) + (" …" if len(off) > 5 else "")

    if req_down:
        return "down", msg
    if opt and opt_up < down_below:
        return "down", msg
    if (opt and opt_up < up_min) or any(r["status"] == PARTIAL for r in req):
        return "partial", msg
    return "up", msg


def group_result(state: str, msg: str):
    return (True if state == "up" else "partial" if state == "partial" else False), None, msg


async def run_check(m) -> tuple[bool, float | None, str]:
    """Vérification, bornée dans le temps quoi qu'il arrive (serveur HTTP qui envoie un octet à la
    fois, pilote bloqué…) : la boucle du moniteur n'est jamais figée."""
    if m["type"] == "group":
        return group_result(*await evaluate_group(m))
    limit = float(m["timeout"]) * 2 + 5
    if m["type"] == "omada":                     # une seule requête au contrôleur, partagée : son propre délai
        limit = max(limit, omada.REQUEST_TIMEOUT + 10)
    if m["type"] == "opnsense":                  # deux requêtes au pare-feu, partagées
        limit = max(limit, opnsense.REQUEST_TIMEOUT * 2 + 10)
    try:
        return await asyncio.wait_for(_run_check(m), limit)
    except asyncio.TimeoutError:
        if m["type"] == "omada":
            return None, None, "API Omada indisponible : pas de réponse du contrôleur"
        if m["type"] == "opnsense":
            return None, None, "API OPNsense indisponible : pas de réponse du pare-feu"
        return False, None, f"Délai dépassé ({int(limit)} s)"


async def _run_check(m) -> tuple[bool, float | None, str]:
    if m["type"] == "omada":                     # par l'adresse MAC : rien n'est envoyé à l'appareil
        macs = [m["target"]] if m["target"] else []
        if m["device_id"]:
            macs = await device_macs(m["device_id"])
        if not macs:
            return False, None, "Aucune adresse MAC"
        # appareil à plusieurs MAC (bond Wi-Fi + câble) : présent si le contrôleur voit l'une d'elles
        first = None
        for mac in macs:
            r = await omada.check(mac)
            if r[0]:
                return r
            first = first or r
        return first
    if m["type"] == "opnsense":                  # état lu sur le pare-feu, rien n'est envoyé au service
        return await opnsense.check(m["target"])
    target = await resolve_target(m)
    if not target:
        return False, None, "Aucune cible (appareil sans adresse IP)"
    timeout = float(m["timeout"])
    if m["type"] == "ping":
        try:
            h = await async_ping(target, count=1, timeout=timeout, privileged=False)
        except Exception as e:
            return False, None, f"Erreur ping : {e}"
        if h.is_alive:
            return True, round(h.avg_rtt, 2), f"Répond au ping ({h.address})"
        return False, None, f"Pas de réponse au ping ({target})"
    if m["type"] == "arp":
        if not discovery.engine.running:
            return None, None, "Moteur ARP inactif : état de l'appareil inconnu"
        r = await discovery.engine.probe(target, timeout=timeout)
        if r and m["device_id"]:
            # l'IP a pu être réattribuée par le DHCP à une autre machine : seule la bonne MAC compte
            macs = {x.lower() for x in await device_macs(m["device_id"])}
            if macs and r[0].lower() not in macs:
                return False, None, f"{target} répond, mais avec une autre machine ({r[0]})"
        if r:
            return True, round(r[1], 2), f"Présent sur le réseau ({r[0]})"
        return False, None, f"Aucune réponse ARP ({target})"
    if m["type"] in SERVICE_TYPES:
        try:
            cfg = clean_config(m["type"], json.loads(m["config"] or "{}"))
        except ValueError as e:
            return False, None, f"Configuration invalide : {e}"
        return await probes.run(m["type"], target, cfg, timeout)
    if m["type"] in ("http", "tcp", "dns"):
        try:
            cfg = clean_config(m["type"], json.loads(m["config"] or "{}"))
        except ValueError as e:
            return False, None, f"Configuration invalide : {e}"
        if m["type"] == "http":
            return await check_http(target, cfg, timeout)
        if m["type"] == "tcp":
            return await check_tcp(target, cfg, timeout)
        return await check_dns(target, cfg, timeout)
    return False, None, f"Type de moniteur inconnu : {m['type']}"


class MonitorRunner:
    def __init__(self):
        self.tasks: dict[int, asyncio.Task] = {}
        self.state: dict[int, dict] = {}
        self.started = time.time()                   # référence tant qu'aucun battement n'est arrivé
        self.started_mono = time.monotonic()
        self.wake_events: dict[int, asyncio.Event] = {}
        self.locks: dict[int, asyncio.Lock] = {}

    async def _state(self, m) -> dict:
        """État en mémoire d'un moniteur, reconstitué depuis la base après un redémarrage ou une
        modification : un moniteur déjà hors ligne le reste (pas de nouvelle alerte), et le watchdog
        reprend ses tentatives WoL là où il en était (pas de nouvelle salve)."""
        mid = m["id"]
        if mid in self.state:
            return self.state[mid]
        st = {"fails": 0, "wol_attempts": 0, "exhausted": False}
        if m["status"] == DOWN:
            st["fails"] = int(m["retries"]) + 1
            r = await db.one(
                "SELECT COUNT(*) AS n FROM wol_log WHERE monitor_id=? AND trigger LIKE 'watchdog%' AND ts > "
                "COALESCE((SELECT MAX(ts) FROM heartbeats WHERE monitor_id=? AND status IN (1, 4)), 0)", (mid, mid))
            st["wol_attempts"] = r["n"] if r else 0
            st["exhausted"] = bool(m["wol_max_attempts"]) and st["wol_attempts"] >= int(m["wol_max_attempts"])
        return self.state.setdefault(mid, st)

    def poke(self, mid: int | None):
        """Réévalue tout de suite un moniteur (un groupe dont un membre vient de changer d'état)."""
        if mid and mid in self.wake_events:
            self.wake_events[mid].set()

    async def _sleep(self, mid: int, seconds: float):
        ev = self.wake_events.setdefault(mid, asyncio.Event())
        try:
            await asyncio.wait_for(ev.wait(), timeout=seconds)
        except asyncio.TimeoutError:
            pass
        ev.clear()

    async def start(self):
        # premières vérifications étalées : sinon tous les moniteurs (même intervalle) restent alignés et
        # vérifient à la même seconde, à chaque minute (pic de charge, temps de réponse faussés)
        for m in await db.all("SELECT id, interval FROM monitors WHERE enabled=1"):
            self.reload(m["id"], delay=0.5 + random.uniform(0, min(max(10, int(m["interval"])), 30)))

    async def stop(self):
        for t in self.tasks.values():
            t.cancel()
        await asyncio.gather(*self.tasks.values(), return_exceptions=True)
        self.tasks.clear()

    def reload(self, mid: int, keep_state: bool = False, delay: float = 0.5):
        """(Re)lance la boucle d'un moniteur après création / modification. keep_state : modification qui
        ne touche pas à la vérification (nom, intervalle, notifications…) — compteurs d'échecs et de
        tentatives WoL conservés, pas de nouvelle alerte ni de nouvelle salve de réveils."""
        t = self.tasks.pop(mid, None)
        if t:
            t.cancel()
        if not keep_state:
            self.state.pop(mid, None)
        self.tasks[mid] = asyncio.create_task(self._loop(mid, delay), name=f"monitor-{mid}")

    def remove(self, mid: int):
        t = self.tasks.pop(mid, None)
        if t:
            t.cancel()
        self.state.pop(mid, None)
        self.locks.pop(mid, None)
        self.wake_events.pop(mid, None)

    def runtime(self, mid: int) -> dict:
        st = self.state.get(mid, {})
        return {"fails": st.get("fails", 0), "wol_attempts": st.get("wol_attempts", 0)}

    async def _loop(self, mid: int, delay: float = 0.5):
        """Boucle d'un moniteur. Une erreur imprévue (base occupée, bogue…) ne doit jamais l'arrêter :
        elle est journalisée et la surveillance reprend après une courte pause."""
        await asyncio.sleep(delay)
        while True:
            try:
                if not await self._iteration(mid):
                    return
            except asyncio.CancelledError:
                raise
            except Exception:
                log.exception("Moniteur %s : erreur inattendue, nouvel essai dans 30 s", mid)
                await self._sleep(mid, 30)

    async def _iteration(self, mid: int) -> bool:
        """Un cycle de surveillance. Retourne False quand le moniteur est supprimé ou en pause."""
        m = await db.one("SELECT * FROM monitors WHERE id=?", (mid,))
        if not m or not m["enabled"]:
            self.tasks.pop(mid, None)
            return False
        mt = await maintenance.current_for(mid)
        if mt:
            # déjà en maintenance : un battement par intervalle, mais un contrôle chaque minute au plus
            # pour reprendre vite la surveillance à la fin (ou à la suppression) de la maintenance
            wait = max(10, int(m["interval"])) - (time.time() - (m["last_check"] or 0))
            if m["status"] == MAINTENANCE and wait > 1:
                await self._sleep(mid, min(60, wait))
                return True
            try:
                await self._maintenance_beat(m, mt)
            except asyncio.CancelledError:
                raise
            except Exception:
                log.exception("Moniteur %s : enregistrement de la maintenance impossible", mid)
            # au plus 60 s : la fin (ou la suppression) de la maintenance est vite prise en compte
            await self._sleep(mid, min(60, max(10, int(m["interval"]))))
            return True
        if m["type"] == "push":
            await self._push_watch(m)
            return True
        if m["type"] == "group":
            state, gmsg = await evaluate_group(m)
            if state == "wait":
                await self._sleep(mid, 5)
                return True
            if state in ("maint", "empty"):
                try:
                    if state == "maint":
                        await self._maintenance_beat(m, {"title": gmsg})
                    elif m["status"] != UNKNOWN or m["last_msg"] != gmsg:
                        await db.update("monitors", mid, {"status": UNKNOWN, "last_check": time.time(),
                                                          "last_latency": None, "last_msg": gmsg})
                        await hub.publish("monitor_state", {"id": mid, "status": UNKNOWN, "msg": gmsg})
                except asyncio.CancelledError:
                    raise
                except Exception:
                    log.exception("Groupe %s : mise à jour impossible", mid)
                await self._sleep(mid, max(10, int(m["interval"])))
                return True
        try:
            # groupe : on garde l'évaluation déjà faite (une seconde évaluation, juste après, pourrait
            # tomber sur un membre en cours de modification et produire une fausse panne)
            ok, latency, msg = group_result(state, gmsg) if m["type"] == "group" else await run_check(m)
        except asyncio.CancelledError:
            raise
        except Exception as e:
            log.exception("Moniteur %s : erreur", mid)
            ok, latency, msg = False, None, f"Erreur interne : {e}"
        try:
            await self._process(m, ok, latency, msg)
        except asyncio.CancelledError:
            raise
        except Exception:
            log.exception("Moniteur %s : traitement du résultat impossible", mid)
        await self._sleep(mid, max(10, int(m["interval"])))
        return True

    async def _process(self, m, ok, latency, msg, received=False):
        # un battement Push (requête HTTP) et la boucle du moniteur peuvent arriver en même temps :
        # traitement un par un, avec l'état le plus récent
        async with self.locks.setdefault(m["id"], asyncio.Lock()):
            cur = await db.one("SELECT status FROM monitors WHERE id=?", (m["id"],))
            if not cur:
                return
            await self._process_locked({**m, "status": cur["status"]}, ok, latency, msg, received)

    async def _process_locked(self, m, ok, latency, msg, received):
        mid = m["id"]
        now = time.time()
        prev = m["status"]
        if prev == MAINTENANCE:
            # fin de maintenance : on compare à l'état d'avant (sinon le retour en ligne d'une machine
            # tombée avant la maintenance n'est jamais annoncé, et une machine toujours hors ligne
            # déclenche une nouvelle alerte)
            r = await db.one("SELECT status FROM heartbeats WHERE monitor_id=? AND status IN (0, 1, 2, 4) "
                             "ORDER BY ts DESC LIMIT 1", (mid,))
            prev = r["status"] if r else UNKNOWN
        if ok is None:
            await self._unknown(m, prev, msg, now)
            return
        st = await self._state({**m, "status": prev})
        if prev == DOWN and not ok and not st["fails"]:
            st["fails"] = int(m["retries"])      # déjà hors ligne avant la maintenance : le reste, sans nouvelle alerte
        if ok == "partial":                      # groupe : service partiellement rendu
            status = PARTIAL
            st.update(fails=0, wol_attempts=0, exhausted=False)
        elif ok:
            status = UP
            # réveils en attente : réussis (y compris un réveil manuel d'une machine déjà allumée, qui sinon
            # serait compté « sans effet » à la panne suivante)
            pending = await db.all("SELECT id FROM wol_log WHERE monitor_id=? AND result IS NULL", (mid,))
            for p in pending:
                await db.run("UPDATE wol_log SET result=1, woke_at=? WHERE id=?", (now, p["id"]))
                await hub.publish("wol_result", {"id": p["id"], "result": 1, "woke_at": now})
            if pending and (st["fails"] or prev == DOWN):
                msg += " — réveillé par WoL"
            st.update(fails=0, wol_attempts=0, exhausted=False)
        else:
            # groupe : réévalué à chaque changement d'un membre ; un nouvel échec ne compte qu'une fois
            # par intervalle (sinon ses nouveaux essais s'épuisent en quelques secondes)
            interval = max(10, int(m["interval"]))
            if not (m["type"] == "group" and st["fails"] and now - st.get("fail_ts", 0) < interval * 0.9):
                st["fails"] += 1
                st["fail_ts"] = now
            status = PENDING if st["fails"] <= int(m["retries"]) else DOWN
            if m["wol_enabled"] and m["wol_mac"]:
                msg = await self._watchdog(m, st, now, msg)

        hb = {"monitor_id": mid, "ts": now, "status": status, "latency": latency, "msg": msg}
        async with db.transaction():                # mesure, total du jour et état : écrits ensemble
            await db.insert("heartbeats", {**hb, "received": 1} if received else hb)
            await record_daily(mid, now, status, latency)
            await db.update("monitors", mid, {"status": status, "last_check": now, "last_latency": latency,
                                              "last_msg": msg})
        if prev in (UP, DOWN) and status in (UP, DOWN) and prev != status:
            log.info("Moniteur « %s » : %s", m["name"], "EN LIGNE" if status == UP else "HORS LIGNE")
        await self._notify(m, prev, status, msg, now)
        await hub.publish("heartbeat", {**hb, "previous": prev, **self.runtime(mid)})
        if prev != status and m.get("parent_id"):
            self.poke(m["parent_id"])
        if influx.enabled:
            dev = await db.one("SELECT COALESCE(name, hostname, ip) AS label FROM devices WHERE id=?",
                               (m["device_id"],)) if m["device_id"] else None
            influx.monitor(m, status, latency, now, dev["label"] if dev else None)

    async def _unknown(self, m, prev, msg, now):
        """La source d'information est indisponible (contrôleur Omada injoignable, moteur ARP arrêté) :
        on ne sait rien de l'appareil. Aucun échec compté, aucune alerte, aucun réveil, pas de mesure
        enregistrée (la disponibilité n'est pas faussée) : l'état précédent est conservé, avec le message."""
        mid = m["id"]
        status = prev if prev in (UP, DOWN, PENDING, PARTIAL) else UNKNOWN
        if m["last_msg"] != msg:
            log.warning("Moniteur « %s » : %s", m["name"], msg)
        await db.update("monitors", mid, {"status": status, "last_check": now, "last_msg": msg})
        await hub.publish("monitor_state", {"id": mid, "status": status, "msg": msg})

    async def _push_watch(self, m):
        """Webhook : rien à interroger, on attend les battements. Sans battement pendant `interval`
        secondes, un échec est compté (puis un nouveau à chaque intervalle tant que rien n'arrive)."""
        mid, now, interval = m["id"], time.time(), max(10, int(m["interval"]))
        st = await self._state(m)
        # délai de grâce après le démarrage mesuré avec l'horloge monotone (l'heure du Pi peut faire
        # un bond à la synchronisation NTP qui suit le démarrage)
        if time.monotonic() - self.started_mono < interval:
            await self._sleep(mid, interval - (time.monotonic() - self.started_mono))
            return
        last = max(m["last_push"] or 0, m["created_at"] or 0)
        if st["fails"]:
            last = max(last, st.get("last_fail", 0))
        deadline = last + interval
        if now < deadline:
            await self._sleep(mid, deadline - now)    # un battement réveille la boucle (poke)
            return
        # un battement a pu arriver pendant l'attente : on relit avant de compter un échec
        fresh = await db.one("SELECT last_push FROM monitors WHERE id=?", (mid,))
        if fresh and (fresh["last_push"] or 0) > now - interval:
            return
        since = f"{int(now - m['last_push'])} s" if m["last_push"] else ""
        msg = f"Aucun battement depuis {since}" if since else "Aucun battement reçu"
        try:
            await self._process(m, False, None, msg)
        except asyncio.CancelledError:
            raise
        except Exception:
            log.exception("Webhook %s : traitement impossible", mid)
        st["last_fail"] = time.time()

    async def push_received(self, m: dict, ok: bool, latency: float | None, msg: str):
        """Battement reçu par le lien du moniteur : résultat enregistré tout de suite."""
        (await self._state(m)).pop("last_fail", None)
        if await maintenance.current_for(m["id"]):
            return
        await self._process(m, ok, latency, msg, received=True)
        self.poke(m["id"])                           # nouveau délai d'attente à partir de maintenant

    async def _maintenance_beat(self, m, mt):
        """Pendant une maintenance : pas de vérification, pas d'alerte, pas de WoL."""
        mid, now = m["id"], time.time()
        self.state[mid] = {"fails": 0, "wol_attempts": 0, "exhausted": False}
        msg = f"Maintenance : {mt['title']}"
        hb = {"monitor_id": mid, "ts": now, "status": MAINTENANCE, "latency": None, "msg": msg}
        async with db.transaction():
            await db.insert("heartbeats", hb)
            await record_daily(mid, now, MAINTENANCE, None)
            await db.update("monitors", mid, {"status": MAINTENANCE, "last_check": now, "last_latency": None,
                                              "last_msg": msg})
        if m["status"] != MAINTENANCE:
            log.info("Moniteur « %s » : début de maintenance (%s)", m["name"], mt["title"])
        await hub.publish("heartbeat", {**hb, "previous": m["status"], **self.runtime(mid)})
        if m["status"] != MAINTENANCE and m.get("parent_id"):
            self.poke(m["parent_id"])
        if influx.enabled:
            influx.monitor(m, MAINTENANCE, None, now, None)

    async def _notify(self, m, prev, status, msg, now):
        link = notify.link_for(f"/monitors/{m['id']}")
        if status == DOWN and prev != DOWN:
            notify.dispatch("monitor_down", f"🔴 {m['name']} est hors ligne", msg, "high", m["id"], link)
        elif status == PARTIAL and prev in (UP, PENDING):
            notify.dispatch("monitor_down", f"🟠 {m['name']} ne fonctionne que partiellement", msg, "normal", m["id"], link)
        elif status == PARTIAL and prev == DOWN:
            notify.dispatch("monitor_up", f"🟠 {m['name']} est partiellement rétabli", msg, "normal", m["id"], link)
        elif status == UP and prev == PARTIAL:
            notify.dispatch("monitor_up", f"🟢 {m['name']} est rétabli", msg, "normal", m["id"], link)
        elif status == UP and prev == DOWN:
            r = await db.one(
                "SELECT MIN(ts) AS since FROM heartbeats WHERE monitor_id=? AND status=0 AND ts > "
                "COALESCE((SELECT MAX(ts) FROM heartbeats WHERE monitor_id=? AND status=1 AND ts < ?), 0)",
                (m["id"], m["id"], now))
            down = f" — après {_duration(now - r['since'])} d'interruption" if r and r["since"] else ""
            notify.dispatch("monitor_up", f"🟢 {m['name']} est de nouveau en ligne", msg + down,
                            "normal", m["id"], link)

    async def _watchdog(self, m, st, now, msg):
        if st["fails"] < int(m["wol_after"]):
            return msg
        if not in_window(m["wol_window_start"], m["wol_window_end"]):
            return msg + " — WoL hors plage horaire"
        last = await db.one("SELECT id, ts FROM wol_log WHERE monitor_id=? ORDER BY ts DESC LIMIT 1", (m["id"],))
        if last and now - last["ts"] < int(m["wol_cooldown"]):
            return msg + f" — WoL envoyé il y a {int(now - last['ts'])} s, attente"
        if st["wol_attempts"] >= int(m["wol_max_attempts"]):
            if not st["exhausted"]:
                st["exhausted"] = True
                await db.run("UPDATE wol_log SET result=0 WHERE monitor_id=? AND result IS NULL", (m["id"],))
                await hub.publish("wol_exhausted", {"monitor_id": m["id"], "name": m["name"]})
                log.warning("Moniteur « %s » : %d tentatives WoL sans réveil", m["name"], st["wol_attempts"])
                notify.dispatch("wol", f"⚠ {m['name']} ne se réveille pas",
                                f"{st['wol_attempts']} paquet(s) Wake-on-LAN envoyé(s) à {m['wol_mac']} sans réponse.",
                                "high", m["id"], notify.link_for(f"/monitors/{m['id']}"))
            return msg + " — tentatives WoL épuisées"
        # la tentative précédente n'a pas suffi
        await db.run("UPDATE wol_log SET result=0 WHERE monitor_id=? AND result IS NULL", (m["id"],))
        st["wol_attempts"] += 1
        await wake(m["wol_mac"], f"watchdog (tentative {st['wol_attempts']}/{m['wol_max_attempts']})", m["id"])
        notify.dispatch("wol", f"⚡ Réveil de {m['name']}",
                        f"Wake-on-LAN envoyé à {m['wol_mac']} (tentative {st['wol_attempts']}/{m['wol_max_attempts']}).",
                        "normal", m["id"], notify.link_for(f"/monitors/{m['id']}"))
        return msg + f" — WoL envoyé (tentative {st['wol_attempts']}/{m['wol_max_attempts']})"


runner = MonitorRunner()


async def record_daily(mid: int, ts: float, status: int, latency: float | None):
    """Agrégat journalier (historique 90 jours de la page de statut, au-delà de la rétention des pulsations)."""
    day = time.strftime("%Y-%m-%d", time.localtime(ts))
    up, down, maint = int(status in (UP, PENDING, PARTIAL)), int(status == DOWN), int(status == MAINTENANCE)
    await db.run(
        "INSERT INTO monitor_daily(monitor_id, day, up, down, maint, lat_sum, lat_n) VALUES(?,?,?,?,?,?,?) "
        "ON CONFLICT(monitor_id, day) DO UPDATE SET up=up+excluded.up, down=down+excluded.down, "
        "maint=maint+excluded.maint, lat_sum=lat_sum+excluded.lat_sum, lat_n=lat_n+excluded.lat_n",
        (mid, day, up, down, maint, latency or 0, int(latency is not None)))


def _duration(s: float) -> str:
    s = int(s)
    if s < 120:
        return f"{s} s"
    if s < 7200:
        return f"{s // 60} min"
    return f"{s // 3600} h {s % 3600 // 60:02d}"
