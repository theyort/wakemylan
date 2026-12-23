"""Découverte du réseau en temps réel (façon NetAlertX) : scan ARP actif + écoute passive."""
import asyncio
import logging
import socket
import time

from . import notify, omada
from .db import db
from .events import hub
from .netutil import ArpEngine, interface_info, is_random_mac, oui, reverse_dns

log = logging.getLogger(__name__)

DEVICE_COLS = ("id, mac, ip, hostname, vendor, name, notes, icon, known, favorite, random_mac, "
               "is_self, first_seen, last_seen, online, parent_id, port, map_x, map_y, live_x, live_y, source, omada_seen, "
               "(SELECT COUNT(*) FROM device_ips i WHERE i.device_id = devices.id) AS ip_count, "
               "(SELECT group_concat(m.mac, ' ') FROM device_macs m WHERE m.device_id = devices.id) AS macs_alt")


async def device_for_mac(mac):
    """Identifiant de l'appareil qui porte cette MAC, principale ou secondaire (None si inconnue)."""
    r = await db.one("SELECT id FROM devices WHERE mac=? UNION ALL SELECT device_id FROM device_macs WHERE mac=? LIMIT 1",
                     (mac, mac))
    return r["id"] if r else None


async def device_macs(device_id) -> list[str]:
    """Toutes les MAC d'un appareil, la principale d'abord."""
    d = await db.one("SELECT mac FROM devices WHERE id=?", (device_id,))
    if not d:
        return []
    return [d["mac"]] + [r["mac"] for r in await db.all(
        "SELECT mac FROM device_macs WHERE device_id=? ORDER BY last_seen DESC", (device_id,))]


async def device_row(device_id):
    return await db.one(f"SELECT {DEVICE_COLS} FROM devices WHERE id=?", (device_id,))


async def add_device_event(device_id, kind, detail=None):
    ts = time.time()
    eid = await db.insert("device_events", {"device_id": device_id, "ts": ts, "type": kind, "detail": detail})
    await hub.publish("device_event", {"id": eid, "device_id": device_id, "ts": ts, "type": kind, "detail": detail})


# Appareils à MAC aléatoire (téléphones, tablettes : nouvelle adresse par réseau ou périodiquement)
# qui peuvent être supprimés sans rien perdre : jamais reconnus, ni nommés, ni annotés, ni favoris,
# hors ligne depuis longtemps, et utilisés nulle part (moniteur, groupe, parent d'un autre appareil).
_RANDOM_PURGE_WHERE = """
    random_mac=1 AND known=0 AND favorite=0 AND is_self=0 AND online=0
    AND COALESCE(name, '')='' AND COALESCE(notes, '')='' AND COALESCE(last_seen, 0) < ?
    AND id NOT IN (SELECT device_id FROM monitors WHERE device_id IS NOT NULL)
    AND id NOT IN (SELECT device_id FROM machine_group_members)
    AND id NOT IN (SELECT parent_id FROM devices WHERE parent_id IS NOT NULL)"""


async def random_purge_candidates(days: int) -> list[dict]:
    return await db.all(f"SELECT id, mac, ip, hostname, vendor, last_seen FROM devices WHERE {_RANDOM_PURGE_WHERE} "
                        "ORDER BY last_seen", (time.time() - days * 86400,))


async def purge_random_macs(days: int, reason: str) -> int:
    """Supprime les vieux appareils à MAC aléatoire (voir _RANDOM_PURGE_WHERE). Retourne leur nombre."""
    ids = [r["id"] for r in await random_purge_candidates(days)]
    if not ids:
        return 0
    async with db.transaction():
        for i in range(0, len(ids), 500):
            chunk = ids[i:i + 500]
            await db.run(f"DELETE FROM devices WHERE id IN ({','.join('?' * len(chunk))})", tuple(chunk))
    log.info("%d appareil(s) à MAC aléatoire supprimé(s) (hors ligne depuis plus de %d jours, %s)", len(ids), days, reason)
    from . import access
    access.invalidate()
    await hub.publish("devices_reload", {})
    return len(ids)


def _default_route_iface() -> str | None:
    """Interface de la route par défaut, lue dans /proc/net/route (aucun programme lancé)."""
    try:
        with open("/proc/net/route") as f:
            best = None
            for line in f.readlines()[1:]:
                parts = line.split()
                if len(parts) > 6 and parts[1] == "00000000" and int(parts[3], 16) & 2:   # destination 0, passerelle
                    metric = int(parts[6])
                    if best is None or metric < best[0]:
                        best = (metric, parts[0])
            return best[1] if best else None
    except (OSError, ValueError):
        return None


TOUCH_SECONDS = 30                      # intervalle minimal entre deux écritures de « vu à l'instant »


class Discovery:
    def __init__(self):
        self.engine = ArpEngine(self._on_sighting)
        self.iface = None
        self.pending: dict[tuple[str, str], tuple[float, bool]] = {}     # (mac, ip) -> (vu à, écoute passive)
        self.last_scan: float | None = None
        self.scanning = False
        self.error: str | None = None
        self._scan_now = asyncio.Event()
        self._omada_now = asyncio.Event()
        self.omada_sync: float | None = None    # dernière lecture réussie des clients Omada
        self.omada_error: str | None = None
        self.omada_clients = 0                  # clients connectés lors de la dernière lecture
        self._resolve_q: asyncio.Queue = asyncio.Queue()
        self._queued: set = set()
        self._tasks: list[asyncio.Task] = []
        self._new_batch: list[int] = []         # nouveaux appareils à notifier
        self._bootstrap = False                 # premier inventaire : pas de notification
        self._touched: dict[tuple, float] = {}  # (appareil, IP) -> dernière écriture de « vu à cette adresse »
        self._swept: float | None = None        # début d'un balayage complet dont les réponses restent à étudier

    # --- cycle de vie ------------------------------------------------------
    async def start(self):
        oui.load()
        self._bootstrap = (await db.one("SELECT COUNT(*) AS n FROM devices"))["n"] == 0
        self._tasks = [
            asyncio.create_task(self._scan_loop(), name="scan"),
            asyncio.create_task(self._flush_loop(), name="flush"),
            asyncio.create_task(self._resolver_loop(), name="resolver"),
            asyncio.create_task(self._iface_watch(), name="iface-watch"),
            asyncio.create_task(self._omada_loop(), name="omada-sync"),
        ]

    async def _iface_watch(self):
        """Suit l'interface réseau : bascule Ethernet <-> Wi-Fi, nouvelle IP, nouvelle MAC… Le moteur ARP
        est relancé sur la bonne interface en quelques secondes, sans attendre le prochain scan."""
        tick = 0
        while True:
            await asyncio.sleep(5)
            if not self.iface:
                continue
            # contrôle léger toutes les 5 s (lecture de la table de routage, sans lancer de programme) ;
            # contrôle complet (adresse IP…) seulement si la route par défaut change, ou chaque minute
            tick += 1
            if tick % 12 and (db.setting("interface") or _default_route_iface()) == self.iface.name:
                continue
            try:
                info = await asyncio.to_thread(interface_info, db.setting("interface") or None)
            except Exception:
                continue                       # aucune interface active pour l'instant (bascule en cours)
            if (info.name, info.ip, info.prefix) != (self.iface.name, self.iface.ip, self.iface.prefix):
                log.warning("Interface réseau modifiée : %s (%s) -> %s (%s)",
                            self.iface.name, self.iface.ip, info.name, info.ip)
                self.trigger_scan()

    async def stop(self):
        for t in self._tasks:
            t.cancel()
        await asyncio.gather(*self._tasks, return_exceptions=True)
        self.engine.stop()

    async def _ensure_engine(self):
        """(Re)démarre la socket ARP si besoin. Retourne True si opérationnelle."""
        wanted = db.setting("interface") or None
        try:
            info = await asyncio.to_thread(interface_info, wanted)     # commandes « ip » : hors boucle
        except Exception as e:
            self.error = str(e)
            self.engine.stop()
            return False
        if (not self.engine.running or self.iface is None
                or (info.name, info.mac, info.ip, info.prefix)
                != (self.iface.name, self.iface.mac, self.iface.ip, self.iface.prefix)):
            try:
                self.engine.start(info)
            except PermissionError:
                self.error = ("Permission refusée pour la socket ARP brute : "
                              "le service doit avoir la capacité CAP_NET_RAW")
                return False
            except OSError as e:
                self.error = f"Socket ARP impossible sur {info.name} : {e}"
                return False
            self.iface = info
        self.error = None
        return True

    def restart(self):
        self.engine.stop()
        self.iface = None
        self.trigger_scan()

    def trigger_scan(self):
        self._scan_now.set()
        self._omada_now.set()

    def trigger_omada(self):
        self._omada_now.set()

    def status(self):
        return {
            "interface": self.iface.as_dict() if self.iface else None,
            "listening": self.engine.running,
            "scanning": self.scanning,
            "last_scan": self.last_scan,
            "next_scan": (self.last_scan + int(db.setting("scan_interval"))) if self.last_scan else None,
            "arp_packets": self.engine.packets,
            "error": self.error,
            "omada_sync": self.omada_sync if omada_import_enabled() else None,
            "omada_error": self.omada_error if omada_import_enabled() else None,
            "omada_clients": self.omada_clients,
        }

    # --- réception ARP -----------------------------------------------------
    def _on_sighting(self, ip, mac, ts, passive):
        if passive and not db.setting("passive_listen"):
            return
        prev = self.pending.get((mac, ip))
        # une réponse au scan actif l'emporte : « passive » seulement si l'appareil n'a été qu'entendu
        self.pending[(mac, ip)] = (ts, passive and (prev is None or prev[1]))

    async def _flush_loop(self):
        tick = 0
        while True:
            await asyncio.sleep(2)
            try:
                items, self.pending = self.pending, {}
                if items:
                    # une seule écriture sur la carte SD pour tout le lot (au lieu de 2 à 5 par appareil vu)
                    # événements diffusés après l'écriture : la base n'attend jamais les navigateurs
                    async with hub.deferred(), db.transaction():
                        for (mac, ip), (ts, passive) in items.items():
                            await self._upsert(mac, ip, ts, source="passive" if passive else "arp")
                if self._swept:
                    since, self._swept = self._swept, None
                    async with hub.deferred(), db.transaction():
                        await self._moved_addresses(since)
                if self._new_batch:
                    batch, self._new_batch = self._new_batch, []
                    t = asyncio.create_task(self._notify_new(batch))
                    self._tasks.append(t)
                    t.add_done_callback(lambda t: t in self._tasks and self._tasks.remove(t))
                tick += 1
                if tick % 5 == 0:                       # toutes les ~10 s
                    async with hub.deferred(), db.transaction():
                        await self._touch_self()
                        await self._mark_offline()
            except asyncio.CancelledError:
                raise
            except Exception:
                log.exception("Erreur lors de la mise à jour des appareils")

    async def _upsert(self, mac, ip, ts, is_self=False, source="arp", extra=None):
        """Appareil vu (scan ARP, écoute passive, contrôleur Omada…). extra : colonnes à enregistrer en plus
        (nom d'hôte et fabricant donnés par Omada, à la création seulement ; heure de la vue Omada)."""
        dev = await db.one("SELECT id, ip, online, last_seen, vendor FROM devices WHERE mac=?", (mac,))
        if dev is None:
            # MAC secondaire d'un appareil fusionné (bond : l'interface active change de MAC)
            alias = await db.one("SELECT device_id, last_seen FROM device_macs WHERE mac=?", (mac,))
            if alias:
                if not 0 <= ts - (alias["last_seen"] or 0) < TOUCH_SECONDS:
                    await db.run("UPDATE device_macs SET last_seen=? WHERE mac=?", (ts, mac))
                dev = await db.one("SELECT id, ip, online, last_seen, vendor FROM devices WHERE id=?", (alias["device_id"],))
        extra = extra or {}
        # appareil en ligne, revu à la même adresse il y a moins de TOUCH_SECONDS : rien à écrire (l'écoute
        # passive l'entend plusieurs fois par minute ; chaque écriture use la carte SD du Pi). La précision
        # de last_seen reste bien inférieure au délai « hors ligne » (60 s au minimum).
        # (heure de l'adresse, pas de l'appareil : une seconde adresse entendue souvent ferait sinon passer
        # l'adresse principale pour muette)
        if (dev and dev["online"] and ip == dev["ip"] and "omada_seen" not in extra
                and 0 <= ts - self._touched.get((dev["id"], ip), 0) < TOUCH_SECONDS):
            return
        if dev is None:
            did = await db.insert("devices", {
                "mac": mac, "ip": ip, "vendor": oui.lookup(mac) or extra.get("vendor"),
                "random_mac": int(is_random_mac(mac)),
                "is_self": int(is_self), "known": int(is_self), "first_seen": ts, "last_seen": ts, "online": 1,
                "hostname": socket.gethostname() if is_self else extra.get("hostname"),
                "source": "self" if is_self else source, "omada_seen": extra.get("omada_seen"),
            })
            if ip:
                await self._touch_ip(did, ip, ts)
            log.info("Nouvel appareil : %s (%s)", mac, ip)
            if not is_self and not self._bootstrap:
                self._new_batch.append(did)
            await add_device_event(did, "new", ip)
            await hub.publish("device", await device_row(did))
            self._enqueue(did)
            return
        changes = {"last_seen": ts}
        if not dev["vendor"] and (vendor := oui.lookup(mac) or extra.get("vendor")):
            changes["vendor"] = vendor                  # appareil importé, ou base des fabricants absente à sa création
        if "omada_seen" in extra:
            changes["omada_seen"] = extra["omada_seen"]
        notify = False
        if not dev["online"]:
            changes["online"] = 1
            notify = True
            await add_device_event(dev["id"], "online", ip)
        new_ip = await self._touch_ip(dev["id"], ip, ts) if ip else False
        if ip and ip != dev["ip"]:
            # Une même MAC peut répondre sur plusieurs IP (IP virtuelle keepalived, macvlan, alias…).
            # On ne change d'IP principale que si l'ancienne n'est plus vue depuis le délai « hors ligne ».
            prev = await db.one("SELECT last_seen FROM device_ips WHERE device_id=? AND ip=?", (dev["id"], dev["ip"]))
            stale = not prev or (ts - (prev["last_seen"] or 0)) > int(db.setting("offline_after"))
            if not dev["ip"] or stale:
                changes["ip"] = ip
                notify = True
                await self._ip_changed(dev["id"], dev["ip"], ip)
            elif new_ip:
                notify = True
                await add_device_event(dev["id"], "ip_added", ip)
        await db.update("devices", dev["id"], changes)
        if notify:
            await hub.publish("device", await device_row(dev["id"]))

    async def _ip_changed(self, device_id, old, new):
        await add_device_event(device_id, "ip_change", f'{old or "?"} → {new}')
        self._enqueue(device_id)

    async def _moved_addresses(self, since: float):
        """Après un balayage complet commencé à `since` : un appareil qui y a répondu à une autre adresse, et
        plus à son adresse principale, en a changé (DHCP). Sans attendre le délai « hors ligne », pendant
        lequel ses moniteurs testeraient l'ancienne adresse. Une IP virtuelle ou un alias répond à chaque
        balayage en même temps que l'adresse principale : rien ne change."""
        rows = await db.all(
            "SELECT d.id, d.ip, n.ip AS new_ip FROM devices d "
            "JOIN device_ips n ON n.device_id = d.id AND n.ip <> d.ip AND n.last_seen >= ? "
            "LEFT JOIN device_ips o ON o.device_id = d.id AND o.ip = d.ip "
            "WHERE d.online=1 AND COALESCE(o.last_seen, 0) < ? ORDER BY n.last_seen", (since, since - TOUCH_SECONDS))
        for did, r in {r["id"]: r for r in rows}.items():
            await db.update("devices", did, {"ip": r["new_ip"]})
            await self._ip_changed(did, r["ip"], r["new_ip"])
            await hub.publish("device", await device_row(did))

    async def _notify_new(self, ids):
        await asyncio.sleep(8)                  # laisser le temps à la résolution du nom d'hôte
        rows = [r for r in [await device_row(i) for i in ids] if r]
        if not rows:
            return
        def line(d):
            name = d["name"] or (d["hostname"] or "").split(".")[0] or "appareil inconnu"
            vendor = d["vendor"] or ("MAC aléatoire" if d["random_mac"] else "fabricant inconnu")
            return f"{name} — {d['ip']} — {d['mac']} ({vendor})"
        title = ("🆕 Nouvel appareil sur le réseau" if len(rows) == 1
                 else f"🆕 {len(rows)} nouveaux appareils sur le réseau")
        link = notify.link_for(f"/devices/{rows[0]['id']}" if len(rows) == 1 else "/devices?filter=new")
        # Pushover limite un message à 1024 caractères
        body, shown = "", 0
        for d in rows:
            ln = line(d)
            if len(body) + len(ln) + 40 > 1000:
                break
            body, shown = body + ("\n" if body else "") + ln, shown + 1
        if shown < len(rows):
            body += f"\n… et {len(rows) - shown} autre(s)"
        notify.dispatch("new_device", title, body, "normal", None, link)

    async def _touch_ip(self, device_id, ip, ts) -> bool:
        """Enregistre l'IP vue pour cet appareil. Retourne True si elle est nouvelle."""
        self._touched[(device_id, ip)] = ts
        _, changed = await db.execute(
            "UPDATE device_ips SET last_seen=? WHERE device_id=? AND ip=?", (ts, device_id, ip))
        if changed:
            return False
        await db.run("INSERT INTO device_ips(device_id, ip, first_seen, last_seen) VALUES(?,?,?,?)",
                     (device_id, ip, ts, ts))
        return True

    async def _touch_self(self):
        if not self.iface:
            return
        mac = self.iface.mac
        await self._upsert(mac, self.iface.ip, time.time(), is_self=True)
        # MAC du Pi changée (bascule Ethernet / Wi-Fi) : une seule fiche « cet appareil », celle qui porte
        # la MAC actuelle (principale ou secondaire, si les deux fiches ont été fusionnées)
        did = await device_for_mac(mac)
        if did and await db.one("SELECT 1 FROM devices WHERE (is_self=1 AND id<>?) OR (id=? AND is_self=0)", (did, did)):
            await db.run("UPDATE devices SET is_self=0, online=0 WHERE is_self=1 AND id<>?", (did,))
            await db.run("UPDATE devices SET is_self=1, known=1, online=1 WHERE id=?", (did,))
            await hub.publish("devices_reload", {})

    async def _mark_offline(self):
        # jamais moins de deux intervalles de scan : entre deux balayages, tout le réseau passerait hors ligne
        limit = time.time() - max(int(db.setting("offline_after")), 2 * int(db.setting("scan_interval")))
        # moteur ARP arrêté (bascule d'interface, droits…) ou aucun balayage réussi depuis le délai :
        # ne pas voir un appareil ne prouve pas qu'il est parti (sinon tout le parc passerait hors ligne)
        if not self.engine.running or (self.last_scan or 0) < limit:
            return
        # contrôleur Omada injoignable : les appareils qu'il était seul à voir gardent leur dernier état
        keep = (" AND NOT (omada_seen IS NOT NULL AND omada_seen >= last_seen)"
                if omada_import_enabled() and (self.omada_sync or 0) < limit else "")
        rows = await db.all("SELECT id FROM devices WHERE online=1 AND is_self=0 AND last_seen < ?" + keep, (limit,))
        for r in rows:
            await db.update("devices", r["id"], {"online": 0})
            await add_device_event(r["id"], "offline")
            await hub.publish("device", await device_row(r["id"]))

    # --- scan actif ----------------------------------------------------------
    async def _scan_loop(self):
        await asyncio.sleep(1)
        while True:
            # remis à zéro AVANT le balayage : une demande reçue pendant celui-ci (changement
            # d'interface, commande MQTT…) déclenche bien un nouveau passage juste après
            self._scan_now.clear()
            try:
                if await self._ensure_engine():
                    self.scanning = True
                    await hub.publish("scan", self.status())
                    began = time.time()
                    n = await self.engine.sweep()
                    await asyncio.sleep(2)               # laisser arriver les dernières réponses
                    self.last_scan = time.time()
                    self._swept = began if n else None
                    if self._bootstrap:     # fin du premier inventaire (avec une marge pour les derniers paquets)
                        asyncio.get_running_loop().call_later(6, setattr, self, "_bootstrap", False)
                    log.debug("Scan ARP terminé : %d adresses sondées", n)
                else:
                    log.warning("Scan impossible : %s", self.error)
            except asyncio.CancelledError:
                raise
            except Exception as e:
                self.error = f"Erreur de scan : {e}"
                log.exception("Erreur de scan")
            finally:
                self.scanning = False
            await hub.publish("scan", self.status())
            delay = 30 if self.error else int(db.setting("scan_interval"))
            try:
                await asyncio.wait_for(self._scan_now.wait(), timeout=delay)
            except asyncio.TimeoutError:
                pass

    # --- clients du contrôleur Omada -----------------------------------------
    async def _omada_loop(self):
        """Ajoute à l'inventaire les clients connectés au contrôleur Omada (y compris ceux d'autres
        réseaux ou VLAN, que le scan ARP ne voit pas) et tient à jour leur présence. Aucune requête n'est
        envoyée aux appareils : la liste vient du contrôleur (lecture partagée avec les moniteurs Omada)."""
        await asyncio.sleep(5)
        while True:
            self._omada_now.clear()
            if omada_import_enabled():
                try:
                    await self.sync_omada()
                except asyncio.CancelledError:
                    raise
                except omada.OmadaError as e:
                    if self.omada_error != str(e):
                        log.warning("Clients Omada non lus : %s", e)
                        self.omada_error = str(e)
                        await hub.publish("scan", self.status())
                except Exception as e:
                    self.omada_error = f"Erreur : {e}"
                    log.exception("Lecture des clients Omada")
            else:
                self.omada_error = None
            delay = OMADA_SYNC_ERROR if self.omada_error else OMADA_SYNC
            try:
                await asyncio.wait_for(self._omada_now.wait(), timeout=delay)
            except asyncio.TimeoutError:
                pass

    async def sync_omada(self) -> int:
        clients = await omada.omada.clients()
        now = time.time()
        seen = 0
        async with hub.deferred(), db.transaction():
            for raw, c in clients.items():
                if not c.get("_online") or len(raw) != 12:
                    continue
                mac = ":".join(raw[i:i + 2] for i in range(0, 12, 2))
                ip = c.get("ip") if isinstance(c.get("ip"), str) and c.get("ip") else None
                await self._upsert(mac, ip, now, source="omada", extra={
                    "omada_seen": now, "hostname": omada_hostname(c),
                    "vendor": omada_vendor(c)})
                seen += 1
        self.omada_sync, self.omada_error = now, None
        self.omada_clients = seen
        await hub.publish("scan", self.status())
        return seen

    # --- résolution des noms -------------------------------------------------
    async def _resolver_loop(self):
        # au démarrage : tenter les appareils sans nom
        try:
            for r in await db.all("SELECT id FROM devices WHERE hostname IS NULL"):
                self._enqueue(r["id"])
        except Exception:
            log.exception("Préchargement de la résolution de noms impossible")
        while True:
            did = await self._resolve_q.get()
            self._queued.discard(did)
            if not db.setting("resolve_hostnames"):
                continue
            try:
                dev = await db.one("SELECT ip, hostname FROM devices WHERE id=?", (did,))
                if not dev or not dev["ip"]:
                    continue
                name = await reverse_dns(dev["ip"])
                if name and name != dev["hostname"]:
                    await db.update("devices", did, {"hostname": name})
                    await hub.publish("device", await device_row(did))
            except asyncio.CancelledError:
                raise
            except Exception:
                log.exception("Résolution de nom échouée")

    def _enqueue(self, did: int):
        """File de résolution sans doublon (un appareil n'y figure qu'une fois)."""
        if did not in self._queued:
            self._queued.add(did)
            self._resolve_q.put_nowait(did)

    async def resolve_all(self):
        for r in await db.all("SELECT id FROM devices"):
            self._enqueue(r["id"])


OMADA_SYNC = 60                 # secondes entre deux lectures des clients Omada pour l'inventaire
OMADA_SYNC_ERROR = 120          # contrôleur en erreur : nouvel essai plus espacé


def omada_import_enabled() -> bool:
    return bool(db.setting("omada_import") and db.setting("omada_url") and db.setting("omada_client_secret"))


def omada_vendor(c: dict) -> str | None:
    v = str(c.get("vendor") or "").strip()[:80]
    return v if v and v.lower() not in ("unknown", "--", "n/a") else None


def omada_hostname(c: dict) -> str | None:
    """Nom d'hôte annoncé par l'appareil, sinon nom donné dans le contrôleur (s'il n'est pas la MAC)."""
    for v in (c.get("hostName"), c.get("name")):
        v = str(v or "").strip()
        if v and omada.norm_mac(v) != omada.norm_mac(c.get("mac")) and v != "--":
            return v[:120]
    return None


discovery = Discovery()
