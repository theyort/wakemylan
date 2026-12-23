"""Envoi des paquets Wake-on-LAN et journalisation."""
import logging
import sqlite3
import time

from .db import db
from .discovery import discovery
from .events import hub
from .influx import influx
from .netutil import normalize_mac, send_wol_udp

log = logging.getLogger(__name__)


async def wake(mac: str, trigger: str, monitor_id: int | None = None, broadcast: str | None = None) -> dict:
    """Envoie le paquet magique par tous les moyens disponibles :
    UDP (broadcast du sous-réseau + 255.255.255.255, ports 9 et 7) et trame Ethernet 0x0842."""
    mac = normalize_mac(mac)
    targets = []
    if broadcast:
        targets.append(broadcast)
    if discovery.iface:
        targets.append(discovery.iface.broadcast)
    targets.append("255.255.255.255")
    sent = send_wol_udp(mac, targets)
    raw = discovery.engine.send_wol_frame(mac)
    ts = time.time()
    if not sent and not raw:                # serveur sans réseau : rien n'est parti, rien à journaliser
        log.warning("Réveil de %s impossible (%s) : aucune interface réseau disponible", mac, trigger)
        return {"monitor_id": monitor_id, "mac": mac, "ts": ts, "trigger": trigger, "id": None, "via": [], "raw": False}
    entry = {"monitor_id": monitor_id, "mac": mac, "ts": ts, "trigger": trigger}
    log.info("WoL envoyé à %s (%s) via %s%s", mac, trigger, ", ".join(sent), " + trame brute" if raw else "")
    try:
        entry["id"] = await db.insert("wol_log", entry)
    except sqlite3.Error as e:              # base non inscriptible : le paquet est parti, l'appelant doit le savoir
        log.error("Réveil de %s non enregistré : %s", mac, e)
        return {**entry, "id": None, "via": sent, "raw": raw}
    await hub.publish("wol", {**entry, "result": None, "via": sent, "raw": raw})
    if influx.enabled:
        d = await db.one("SELECT COALESCE(name, hostname, ip) AS label FROM devices WHERE mac=?", (mac,))
        influx.wol(mac, trigger, ts, d["label"] if d else None)
    return {**entry, "via": sent, "raw": raw}
