"""Intégration Home Assistant par MQTT (auto-découverte).

Home Assistant crée automatiquement :
  - l'appareil « WakeMyLAN » : appareils en ligne, appareils non reconnus, moniteurs hors ligne,
    bouton « Scanner le réseau » ;
  - un appareil par moniteur : connectivité, état (en ligne / partiel / en défaut…), temps de
    réponse, bouton « Réveiller » si une adresse MAC est configurée ;
  - un appareil par machine exposée (favoris par défaut) : présence (device_tracker et capteur
    « Présent »), adresse IP, adresse MAC, fabricant, dernière et première connexion, « Nouveau »
    (non reconnu), bouton « Réveiller ». La MAC est déclarée : HA fusionne avec ses appareils connus
    ayant la même MAC.

Sujets (préfixe configurable, « wakemylan » par défaut) :
  wakemylan/status                       online / offline (message de dernière volonté, conservé)
  wakemylan/monitor/<id>/state           JSON {status, online, latency_ms, message, …}
  wakemylan/device/<mac>/presence        home / not_home      (+ …/attributes en JSON)
  wakemylan/device/<mac>/state           JSON {home, ip, mac, vendor, hostname, new, first_seen, last_connected, …}
  wakemylan/network/state                JSON des compteurs
  wakemylan/monitor/<id>/wake, wakemylan/device/<mac>/wake, wakemylan/scan   commandes (bouton)
Les configurations de découverte sont publiées sous <discovery>/<composant>/wakemylan/<objet>/config.
"""
import asyncio
import json
import logging
import re
import socket
import ssl
import time
from datetime import datetime, timezone

import aiomqtt

from . import __version__, i18n
from .db import db

log = logging.getLogger(__name__)

NODE = "wakemylan"
STATUS_NAMES = {0: "down", 1: "up", 2: "pending", 3: "maintenance", 4: "partial", -1: "unknown"}
SETTING_KEYS = ("mqtt_enabled", "mqtt_host", "mqtt_port", "mqtt_username", "mqtt_password", "mqtt_tls",
                "mqtt_tls_insecure", "mqtt_base_topic", "mqtt_discovery_prefix", "mqtt_devices")
TOPIC_RE = re.compile(r"[A-Za-z0-9_\-/]{1,64}")


def mac_id(mac: str) -> str:
    return mac.replace(":", "").lower()


def iso(ts: float | None) -> str | None:
    """Horodatage pour un capteur Home Assistant de classe « timestamp » (ISO 8601 avec fuseau)."""
    return datetime.fromtimestamp(ts, timezone.utc).isoformat(timespec="seconds") if ts else None


class MqttBridge:
    def __init__(self):
        self.client: aiomqtt.Client | None = None
        self.connected = False
        self.last_error: str | None = None
        self.last_connected: float | None = None
        self.published: dict[str, str] = {}       # sujet de découverte -> configuration publiée
        self.existing: set[str] = set()           # configurations conservées trouvées sur le broker
        self.commands = 0
        self._last_cmd: dict[str, float] = {}     # anti-rafale des commandes reçues
        self._conn: tuple | None = None           # (broker, port, préfixe, base) de la connexion en cours
        self.states: set[str] = set()             # états conservés (retain) publiés ou trouvés sur le broker
        self._last_state: dict[str, str] = {}      # dernier état envoyé par sujet : rien n'est renvoyé à l'identique
        self._task: asyncio.Task | None = None
        self._dirty = asyncio.Event()             # la liste des entités a changé

    # ------------------------------------------------------------------ configuration
    @staticmethod
    def config(overrides: dict | None = None) -> dict:
        cfg = {k: db.setting(k) for k in SETTING_KEYS}
        if overrides:
            cfg.update({k: v for k, v in overrides.items() if k in SETTING_KEYS and v is not None})
        return cfg

    @property
    def enabled(self) -> bool:
        return bool(db.setting("mqtt_enabled") and db.setting("mqtt_host"))

    @property
    def base(self) -> str:
        return (db.setting("mqtt_base_topic") or NODE).strip("/")

    @property
    def prefix(self) -> str:
        return (db.setting("mqtt_discovery_prefix") or "homeassistant").strip("/")

    def identity(self, cfg: dict | None = None) -> tuple:
        """Ce qui situe nos entités : broker, port, préfixe de découverte et sujet de base."""
        cfg = cfg or self.config()
        return (cfg["mqtt_host"], int(cfg["mqtt_port"] or 1883), self.prefix, self.base)

    def status(self) -> dict:
        return {"enabled": self.enabled, "connected": self.connected, "last_error": self.last_error,
                "last_connected": self.last_connected, "entities": len(self.published), "commands": self.commands}

    @staticmethod
    def lang() -> str:
        return db.setting("notify_lang") or "fr"

    def t(self, text: str) -> str:
        return i18n.tx(text, self.lang())

    # ------------------------------------------------------------------ cycle de vie
    async def start(self):
        from .events import hub
        hub.listeners.append(self._on_event)
        self._task = asyncio.create_task(self._run(), name="mqtt")

    async def stop(self):
        if self._task:
            self._task.cancel()
            await asyncio.gather(self._task, return_exceptions=True)

    def reconfigured(self):
        """Paramètres modifiés : nouvelle connexion avec la nouvelle configuration."""
        old = self._task
        self.last_error = None

        async def restart():
            if old:
                old.cancel()                         # l'ancienne connexion dit au revoir avant de fermer
                await asyncio.gather(old, return_exceptions=True)
            self._task = asyncio.create_task(self._run(), name="mqtt")
        self._task = asyncio.create_task(restart(), name="mqtt-restart")

    @staticmethod
    def _client(cfg: dict, will: aiomqtt.Will | None = None, identifier: str | None = None) -> aiomqtt.Client:
        tls = None
        if cfg["mqtt_tls"]:
            tls = ssl.create_default_context()
            if cfg["mqtt_tls_insecure"]:
                tls.check_hostname = False
                tls.verify_mode = ssl.CERT_NONE
        return aiomqtt.Client(cfg["mqtt_host"], int(cfg["mqtt_port"] or 1883),
                              username=cfg["mqtt_username"] or None, password=cfg["mqtt_password"] or None,
                              identifier=identifier, will=will, tls_context=tls, timeout=10, keepalive=60)

    async def _run(self):
        backoff = 5
        while True:
            if not self.enabled:
                self.connected = False
                return
            cfg = self.config()
            ident_now = self.identity(cfg)
            avail = f"{self.base}/status"
            ident = f"wakemylan-{socket.gethostname()}"
            try:
                async with self._client(cfg, aiomqtt.Will(avail, "offline", qos=1, retain=True), ident) as client:
                    self.client, self.connected, self.last_error = client, True, None
                    self.last_connected = time.time()
                    backoff = 5
                    log.info("MQTT connecté à %s:%s", cfg["mqtt_host"], cfg["mqtt_port"])
                    await client.publish(avail, "online", qos=1, retain=True)
                    await client.subscribe(f"{self.prefix}/+/{NODE}/+/config")
                    await client.subscribe(f"{self.base}/+/+/wake")
                    await client.subscribe(f"{self.base}/scan")
                    # états conservés laissés par une exécution précédente : repérés pour pouvoir effacer
                    # ceux des appareils et moniteurs supprimés depuis
                    for pattern in ("device/+/presence", "device/+/attributes", "monitor/+/state"):
                        await client.subscribe(f"{self.base}/{pattern}")
                    self._conn = ident_now
                    self.published.clear()
                    self.existing.clear()
                    self.states.clear()
                    self._last_state.clear()
                    self._dirty.set()
                    worker = asyncio.create_task(self._worker(client))
                    try:
                        async for msg in client.messages:
                            await self._on_message(str(msg.topic), msg.payload, bool(getattr(msg, "retain", False)))
                    except asyncio.CancelledError:
                        worker.cancel()
                        # connexion encore ouverte : on prévient Home Assistant avant de fermer
                        await asyncio.shield(self._goodbye(client))
                        raise
                    finally:
                        worker.cancel()
            except asyncio.CancelledError:
                raise
            except aiomqtt.MqttError as e:
                self.last_error = f"{time.strftime('%d/%m %H:%M')} — {e}"
                log.warning("MQTT : %s (nouvel essai dans %d s)", e, backoff)
            except Exception as e:
                self.last_error = f"{time.strftime('%d/%m %H:%M')} — {e}"
                log.exception("MQTT : erreur inattendue")
            finally:
                self.client, self.connected = None, False
            await asyncio.sleep(backoff)
            backoff = min(backoff * 2, 300)

    async def _goodbye(self, c):
        """Fin de la connexion.
        - Arrêt du service : entités « indisponibles » dans Home Assistant (elles reviendront).
        - Intégration désactivée, ou broker / port / préfixe de découverte / sujet de base modifiés :
          tout ce que cette connexion a publié est effacé du broker (configurations des entités, états
          conservés, disponibilité). Home Assistant retire alors les anciennes entités, et la nouvelle
          connexion recrée les entités au nouvel emplacement, sans doublons."""
        conn = self._conn
        if not conn:
            return
        base = conn[3]
        try:
            if not self.enabled or conn != self.identity():
                for topic in set(self.published) | self.existing | self.states:
                    await c.publish(topic, b"", qos=1, retain=True)
                await c.publish(f"{base}/status", b"", qos=1, retain=True)
                log.info("MQTT : %d entité(s) retirée(s) de %s (%s)", len(set(self.published) | self.existing),
                         conn[2], "intégration désactivée" if not self.enabled else "configuration modifiée")
            else:
                await c.publish(f"{base}/status", "offline", qos=1, retain=True)
        except Exception as e:
            log.warning("MQTT : nettoyage incomplet à la déconnexion (%s)", e)
        finally:
            self.published.clear()
            self.existing.clear()
            self.states.clear()
            self._last_state.clear()
            self._conn = None

    async def _worker(self, client):
        """Synchronise les entités (au changement + toutes les 10 min) et les états (toutes les 60 s)."""
        await asyncio.sleep(2)                     # laisser arriver les configurations conservées
        last_sync = last_states = 0.0
        while True:
            try:
                await asyncio.wait_for(self._dirty.wait(), timeout=5)
            except asyncio.TimeoutError:
                pass
            now = time.monotonic()
            try:
                if self._dirty.is_set() or now - last_sync > 600:
                    if now - last_sync > 600:
                        # tout renvoyer de temps en temps : répare un état effacé à la main sur le broker
                        self._last_state.clear()
                    self._dirty.clear()
                    await self.sync_discovery(client)
                    last_sync = now
                    last_states = 0
                if now - last_states > 60:
                    await self.publish_all_states(client)
                    last_states = now
            except aiomqtt.MqttError as e:
                # accusé de réception en retard (broker chargé, Home Assistant qui redémarre…) : la
                # connexion reste ouverte ; on réessaie au tour suivant au lieu d'arrêter la synchronisation
                log.warning("MQTT : synchronisation interrompue (%s), nouvel essai", e)
                self._dirty.set()
                await asyncio.sleep(10)
            except Exception:
                log.exception("MQTT : synchronisation impossible")

    # ------------------------------------------------------------------ messages reçus
    async def _on_message(self, topic: str, payload, retain: bool = False):
        if topic.startswith(self.prefix + "/") and topic.endswith("/config"):
            if payload:
                self.existing.add(topic)
            else:
                self.existing.discard(topic)
            return
        if topic.startswith(self.base + "/") and topic.endswith(("/presence", "/attributes", "/state")):
            if retain and payload:
                self.states.add(topic)                 # état conservé d'une exécution précédente
            return
        from .discovery import discovery
        from .wol import wake
        parts = topic[len(self.base) + 1:].split("/")
        # commande = bouton « PRESS » de Home Assistant, jamais un message conservé par le broker
        # (il serait rejoué à chaque reconnexion et réveillerait la machine à chaque redémarrage)
        if retain or (bytes(payload) if isinstance(payload, (bytes, bytearray)) else str(payload or "").encode()).strip() != b"PRESS":
            return
        now = time.monotonic()
        if now - self._last_cmd.get(topic, 0) < 5:   # anti-rafale : une commande par sujet toutes les 5 s
            return
        self._last_cmd[topic] = now
        if len(self._last_cmd) > 1000:
            self._last_cmd.clear()
        try:
            if parts == ["scan"]:
                self.commands += 1
                discovery.trigger_scan()
            elif len(parts) == 3 and parts[2] == "wake" and parts[0] == "device":
                d = await db.one("SELECT mac, is_self, known, favorite FROM devices WHERE replace(mac, ':', '')=?",
                                 (parts[1].lower(),))
                if d and self._device_exposed(d):            # seulement les machines publiées dans HA
                    self.commands += 1
                    await wake(d["mac"], "Home Assistant")
            elif len(parts) == 3 and parts[2] == "wake" and parts[0] == "monitor" and parts[1].isdigit():
                m = await db.one("SELECT id, wol_mac FROM monitors WHERE id=?", (int(parts[1]),))
                if m and m["wol_mac"]:
                    self.commands += 1
                    await wake(m["wol_mac"], "Home Assistant", m["id"])
        except Exception:
            log.exception("MQTT : commande %s impossible", topic)

    # ------------------------------------------------------------------ événements internes
    async def _on_event(self, kind: str, data):
        """Appelé pour chaque événement temps réel de l'application."""
        c = self.client
        if not c or not self.connected:
            return
        try:
            if kind == "heartbeat":
                m = await self._monitor_row(data["monitor_id"])
                if m:
                    # moniteur pas encore publié (tout juste créé) : ses entités sont créées tout de suite
                    if self._cfg_topic("binary_sensor", f"mon_{m['id']}_online") not in self.published:
                        self._dirty.set()
                    await self._publish_monitor_state(c, m)
                await self._publish_network(c)
            elif kind == "device" and isinstance(data, dict) and data.get("mac"):
                exposed = self._device_exposed(data)
                if exposed:
                    await self._publish_device_state(c, data)
                # devenu favori (ou ne l'est plus) : la liste des entités change
                if exposed != (self._device_topic(data, "button", "wake") in self.published):
                    self._dirty.set()
                await self._publish_network(c)
            elif kind in ("monitor", "monitor_deleted", "device_deleted", "devices_reload", "groups_reload"):
                self._dirty.set()
        except aiomqtt.MqttError:
            pass
        except Exception:
            log.exception("MQTT : publication de %s impossible", kind)

    # ------------------------------------------------------------------ données
    @staticmethod
    async def _monitor_row(mid: int):
        return await db.one("SELECT id, name, type, status, enabled, last_latency, last_msg, last_check, wol_mac "
                            "FROM monitors WHERE id=?", (mid,))

    def _device_exposed(self, d: dict) -> bool:
        mode = db.setting("mqtt_devices") or "favorites"
        if d.get("is_self"):
            return False
        return mode == "all" or (mode == "known" and d.get("known")) or (mode == "favorites" and d.get("favorite"))

    async def _exposed_devices(self) -> list[dict]:
        rows = await db.all("SELECT id, mac, ip, hostname, vendor, name, known, favorite, is_self, online, "
                            "first_seen, last_seen FROM devices")
        return [d for d in rows if self._device_exposed(d)]

    @staticmethod
    def _label(d: dict) -> str:
        return d.get("name") or (d.get("hostname") or "").split(".")[0] or d.get("ip") or d["mac"]

    # ------------------------------------------------------------------ découverte
    def _hub_device(self) -> dict:
        dev = {"identifiers": [NODE], "name": "WakeMyLAN", "manufacturer": "WakeMyLAN",
               "model": self.t("Surveillance réseau et Wake-on-LAN"), "sw_version": __version__}
        url = (db.setting("public_url") or "").rstrip("/")
        if url:
            dev["configuration_url"] = url
        return dev

    def _cfg_topic(self, component: str, obj: str) -> str:
        return f"{self.prefix}/{component}/{NODE}/{obj}/config"

    def _device_topic(self, d: dict, component: str, suffix: str) -> str:
        return self._cfg_topic(component, f"dev_{mac_id(d['mac'])}_{suffix}")

    def _common(self, unique_id: str, device: dict) -> dict:
        return {"unique_id": unique_id, "object_id": unique_id, "device": device,
                "availability_topic": f"{self.base}/status", "has_entity_name": True}

    async def desired_configs(self) -> tuple[dict[str, dict], set[str]]:
        """Configurations des entités, et sujets d'état conservés qui doivent exister sur le broker."""
        out: dict[str, dict] = {}
        hub = self._hub_device()
        net = f"{self.base}/network/state"
        keep = {net}
        for key, name, icon in (("devices_online", "Appareils en ligne", "mdi:lan-connect"),
                                ("devices_new", "Appareils non reconnus", "mdi:help-network"),
                                ("monitors_down", "Moniteurs hors ligne", "mdi:alert-circle")):
            out[self._cfg_topic("sensor", key)] = {
                **self._common(f"{NODE}_{key}", hub), "name": self.t(name), "icon": icon, "state_topic": net,
                "value_template": "{{ value_json.%s }}" % key, "state_class": "measurement"}
        out[self._cfg_topic("button", "scan")] = {
            **self._common(f"{NODE}_scan", hub), "name": self.t("Scanner le réseau"), "icon": "mdi:radar",
            "command_topic": f"{self.base}/scan", "payload_press": "PRESS"}

        types = {"ping": "Ping", "arp": "ARP", "omada": "Omada", "omada_device": self.t("Équipement Omada"),
                 "opnsense": "OPNsense", "tcp": "TCP", "http": "HTTP(S)", "dns": "DNS", "group": self.t("Groupe (service)"), "push": "Push HTTP", "mysql": "MariaDB / MySQL",
                 "mssql": "SQL Server", "mongodb": "MongoDB", "postgres": "PostgreSQL", "redis": "Redis",
                 "mqtt": "MQTT", "ntp": "NTP", "smtp": "SMTP", "imap": "IMAP", "pop": "POP3"}
        for m in await db.all("SELECT id, name, type, wol_mac FROM monitors"):
            mid = m["id"]
            dev = {"identifiers": [f"{NODE}_mon_{mid}"], "name": m["name"], "manufacturer": "WakeMyLAN",
                   "model": self.t("Moniteur") + " " + types.get(m["type"], m["type"]), "via_device": NODE}
            state = f"{self.base}/monitor/{mid}/state"
            keep.add(state)
            out[self._cfg_topic("binary_sensor", f"mon_{mid}_online")] = {
                **self._common(f"{NODE}_mon_{mid}_online", dev), "name": None, "device_class": "connectivity",
                "state_topic": state, "value_template": "{{ 'ON' if value_json.online else 'OFF' }}",
                "json_attributes_topic": state}
            out[self._cfg_topic("sensor", f"mon_{mid}_status")] = {
                **self._common(f"{NODE}_mon_{mid}_status", dev), "name": self.t("État"), "device_class": "enum",
                "options": list(STATUS_NAMES.values()) + ["paused"], "state_topic": state,
                "value_template": "{{ value_json.status }}", "icon": "mdi:list-status"}
            if m["type"] != "group":
                out[self._cfg_topic("sensor", f"mon_{mid}_latency")] = {
                    **self._common(f"{NODE}_mon_{mid}_latency", dev), "name": self.t("Temps de réponse"),
                    "state_topic": state, "value_template": "{{ value_json.latency_ms }}",
                    "unit_of_measurement": "ms", "state_class": "measurement", "icon": "mdi:timer-outline",
                    "entity_category": "diagnostic"}
            if m["wol_mac"]:
                out[self._cfg_topic("button", f"mon_{mid}_wake")] = {
                    **self._common(f"{NODE}_mon_{mid}_wake", dev), "name": self.t("Réveiller"), "icon": "mdi:power",
                    "command_topic": f"{self.base}/monitor/{mid}/wake", "payload_press": "PRESS"}

        for d in await self._exposed_devices():
            mi = mac_id(d["mac"])
            dev = {"identifiers": [f"{NODE}_dev_{mi}"], "connections": [["mac", d["mac"]]], "name": self._label(d),
                   "manufacturer": d["vendor"] or None, "via_device": NODE}
            dev = {k: v for k, v in dev.items() if v is not None}
            base = f"{self.base}/device/{mi}"
            state = f"{base}/state"
            keep |= {f"{base}/presence", f"{base}/attributes", state}
            out[self._device_topic(d, "device_tracker", "presence")] = {
                **self._common(f"{NODE}_dev_{mi}_presence", dev), "name": None, "state_topic": f"{base}/presence",
                "payload_home": "home", "payload_not_home": "not_home", "source_type": "router",
                "json_attributes_topic": f"{base}/attributes"}
            # une entité par information, toutes lues dans le même état JSON
            out[self._device_topic(d, "binary_sensor", "home")] = {
                **self._common(f"{NODE}_dev_{mi}_home", dev), "name": self.t("Présent"), "device_class": "presence",
                "state_topic": state, "value_template": "{{ 'ON' if value_json.home else 'OFF' }}"}
            out[self._device_topic(d, "sensor", "ip")] = {
                **self._common(f"{NODE}_dev_{mi}_ip", dev), "name": self.t("Adresse IP"), "icon": "mdi:ip-network",
                "state_topic": state, "value_template": "{{ value_json.ip }}"}
            out[self._device_topic(d, "sensor", "mac")] = {
                **self._common(f"{NODE}_dev_{mi}_mac", dev), "name": self.t("Adresse MAC"), "icon": "mdi:ethernet",
                "state_topic": state, "value_template": "{{ value_json.mac }}"}
            out[self._device_topic(d, "sensor", "vendor")] = {
                **self._common(f"{NODE}_dev_{mi}_vendor", dev), "name": self.t("Fabricant"), "icon": "mdi:factory",
                "state_topic": state, "value_template": "{{ value_json.vendor }}"}
            out[self._device_topic(d, "sensor", "last_connected")] = {
                **self._common(f"{NODE}_dev_{mi}_last_connected", dev), "name": self.t("Dernière connexion"),
                "device_class": "timestamp", "icon": "mdi:lan-connect", "state_topic": state,
                "value_template": "{{ value_json.last_connected }}"}
            out[self._device_topic(d, "sensor", "first_seen")] = {
                **self._common(f"{NODE}_dev_{mi}_first_seen", dev), "name": self.t("Première connexion"),
                "device_class": "timestamp", "icon": "mdi:calendar-start", "state_topic": state,
                "value_template": "{{ value_json.first_seen }}"}
            out[self._device_topic(d, "binary_sensor", "new")] = {
                **self._common(f"{NODE}_dev_{mi}_new", dev), "name": self.t("Nouveau"), "icon": "mdi:new-box",
                "state_topic": state, "value_template": "{{ 'ON' if value_json.new else 'OFF' }}"}
            out[self._device_topic(d, "button", "wake")] = {
                **self._common(f"{NODE}_dev_{mi}_wake", dev), "name": self.t("Réveiller"), "icon": "mdi:power",
                "command_topic": f"{base}/wake", "payload_press": "PRESS"}
        return out, keep

    async def sync_discovery(self, client):
        desired, keep = await self.desired_configs()
        for topic, cfg in desired.items():
            payload = json.dumps(cfg, ensure_ascii=False, separators=(",", ":"))
            if self.published.get(topic) != payload:
                await client.publish(topic, payload, qos=1, retain=True)
                self.published[topic] = payload
        # entités disparues (moniteur supprimé, appareil retiré des favoris…) : retirées de Home Assistant
        for topic in (set(self.published) | self.existing) - set(desired):
            await client.publish(topic, b"", qos=1, retain=True)
            self.published.pop(topic, None)
            self.existing.discard(topic)
        # états conservés des moniteurs supprimés et des appareils qui ne sont plus publiés
        for topic in self.states - keep:
            await client.publish(topic, b"", qos=1, retain=True)
            self.states.discard(topic)
            self._last_state.pop(topic, None)

    async def _retain(self, client, topic: str, payload, qos: int = 0):
        """Publie un état conservé (sauf s'il est identique au dernier envoyé), en le notant pour
        pouvoir l'effacer plus tard."""
        if self._last_state.get(topic) == payload:
            return
        await client.publish(topic, payload, qos=qos, retain=True)
        self.states.add(topic)
        self._last_state[topic] = payload

    # ------------------------------------------------------------------ états
    async def publish_all_states(self, client):
        for m in await db.all("SELECT id, name, type, status, enabled, last_latency, last_msg, last_check, wol_mac "
                              "FROM monitors"):
            await self._publish_monitor_state(client, m)
        for d in await self._exposed_devices():
            await self._publish_device_state(client, d)
        await self._publish_network(client)

    async def _publish_monitor_state(self, client, m: dict):
        status = STATUS_NAMES.get(m["status"], "unknown") if m["enabled"] else "paused"
        payload = {"status": status, "online": bool(m["enabled"]) and m["status"] in (1, 2, 4),
                   "latency_ms": m["last_latency"], "message": self.t(m["last_msg"] or ""),
                   "last_check": m["last_check"]}
        await self._retain(client, f"{self.base}/monitor/{m['id']}/state", json.dumps(payload, ensure_ascii=False))

    async def _publish_device_state(self, client, d: dict):
        base = f"{self.base}/device/{mac_id(d['mac'])}"
        await self._retain(client, f"{base}/presence", "home" if d.get("online") else "not_home")
        attrs = {"ip": d.get("ip"), "mac": d["mac"], "host_name": d.get("hostname"), "vendor": d.get("vendor"),
                 "last_seen": d.get("last_seen")}
        await self._retain(client, f"{base}/attributes", json.dumps(attrs, ensure_ascii=False))
        # dernière connexion : dernière arrivée sur le réseau (passage en ligne), sinon première apparition
        last = await db.one("SELECT MAX(ts) AS ts FROM device_events WHERE device_id=? AND type IN ('online', 'new')",
                            (d["id"],)) if d.get("id") else None
        state = {"home": bool(d.get("online")), "ip": d.get("ip"), "mac": d["mac"], "vendor": d.get("vendor"),
                 "hostname": d.get("hostname"), "new": not d.get("known"), "first_seen": iso(d.get("first_seen")),
                 "last_connected": iso((last and last["ts"]) or d.get("first_seen")), "last_seen": iso(d.get("last_seen"))}
        await self._retain(client, f"{base}/state", json.dumps(state, ensure_ascii=False))

    async def _publish_network(self, client):
        d = await db.one("SELECT COALESCE(SUM(online), 0) AS online, COALESCE(SUM(known = 0), 0) AS new FROM devices")
        m = await db.one("SELECT COALESCE(SUM(status = 0 AND enabled = 1), 0) AS down FROM monitors")
        payload = {"devices_online": d["online"], "devices_new": d["new"], "monitors_down": m["down"]}
        await self._retain(client, f"{self.base}/network/state", json.dumps(payload))

    # ------------------------------------------------------------------ test depuis les paramètres
    async def test(self, overrides: dict) -> dict:
        cfg = self.config(overrides)
        if not cfg["mqtt_host"]:
            raise ValueError("Renseignez l'adresse du broker MQTT")
        t0 = time.monotonic()
        topic = f"{(cfg['mqtt_base_topic'] or NODE).strip('/')}/test"
        async with self._client(cfg, identifier=f"wakemylan-test-{int(time.time())}") as c:
            await c.publish(topic, "ok", qos=1)
        return {"ok": True, "ms": round((time.monotonic() - t0) * 1000)}


mqtt = MqttBridge()
