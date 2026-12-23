"""Outils réseau bas niveau : interface, ARP brut (AF_PACKET), Wake-on-LAN, DNS inverse, OUI."""
import asyncio
from concurrent.futures import ThreadPoolExecutor
import csv
import ipaddress
import itertools
import json
import logging
import re
import socket
import struct
import subprocess
import time
from dataclasses import dataclass

from .config import OUI_FALLBACK, OUI_PATH

log = logging.getLogger(__name__)

ETH_P_ARP = 0x0806
ETH_P_WOL = 0x0842
BROADCAST_MAC = b"\xff" * 6
MAC_RE = re.compile(r"^([0-9a-f]{2}[:\-]?){5}[0-9a-f]{2}$", re.I)


# --------------------------------------------------------------------------
# MAC / interface
# --------------------------------------------------------------------------
def normalize_mac(mac: str) -> str:
    mac = (mac or "").strip()
    if not MAC_RE.match(mac):
        raise ValueError(f"Adresse MAC invalide : {mac!r}")
    hexs = re.sub(r"[^0-9a-fA-F]", "", mac).lower()
    return ":".join(hexs[i:i + 2] for i in range(0, 12, 2))


def mac_bytes(mac: str) -> bytes:
    return bytes.fromhex(normalize_mac(mac).replace(":", ""))


def mac_str(b: bytes) -> str:
    return ":".join(f"{x:02x}" for x in b)


def is_random_mac(mac: str) -> bool:
    """Bit « administré localement » : typique des MAC aléatoires des smartphones."""
    return bool(int(mac[:2], 16) & 0x02)


@dataclass
class IfaceInfo:
    name: str
    mac: str
    ip: str
    prefix: int
    network: ipaddress.IPv4Network
    broadcast: str
    gateway: str | None

    def as_dict(self):
        return {
            "name": self.name, "mac": self.mac, "ip": self.ip, "prefix": self.prefix,
            "network": str(self.network), "broadcast": self.broadcast, "gateway": self.gateway,
        }


def _ip_json(*args):
    out = subprocess.run(["ip", "-j", *args], capture_output=True, text=True, timeout=5)
    return json.loads(out.stdout or "[]")


def list_interfaces() -> list[dict]:
    res = []
    for link in _ip_json("-4", "addr"):
        if link.get("ifname") == "lo":
            continue
        addrs = [a for a in link.get("addr_info", []) if a.get("family") == "inet"]
        res.append({
            "name": link["ifname"],
            "up": "UP" in link.get("flags", []) and bool(addrs),
            "ip": f'{addrs[0]["local"]}/{addrs[0]["prefixlen"]}' if addrs else None,
        })
    return res


def default_interface() -> str | None:
    for r in _ip_json("route", "show", "default"):
        if r.get("dev"):
            return r["dev"]
    return None


def interface_info(name: str | None = None) -> IfaceInfo:
    name = name or default_interface()
    if not name:
        raise RuntimeError("Aucune interface réseau active trouvée")
    links = _ip_json("-4", "addr", "show", "dev", name)
    if not links or not links[0].get("addr_info"):
        raise RuntimeError(f"L'interface {name} n'a pas d'adresse IPv4")
    a = next(x for x in links[0]["addr_info"] if x.get("family") == "inet")
    with open(f"/sys/class/net/{name}/address") as f:
        mac = f.read().strip().lower()
    net = ipaddress.ip_network(f'{a["local"]}/{a["prefixlen"]}', strict=False)
    gw = None
    for r in _ip_json("route", "show", "default", "dev", name):
        gw = r.get("gateway") or gw
    return IfaceInfo(name, mac, a["local"], a["prefixlen"], net, a.get("broadcast") or str(net.broadcast_address), gw)


# --------------------------------------------------------------------------
# Moteur ARP : écoute passive + émission de requêtes + sondes ciblées
# --------------------------------------------------------------------------
class ArpEngine:
    """Une socket AF_PACKET liée à l'interface : elle reçoit toutes les trames ARP
    (réponses à nos requêtes ET trafic ARP des autres machines) et sert à émettre."""

    def __init__(self, on_sighting):
        self.on_sighting = on_sighting          # callback(ip, mac, ts, passive: bool)
        self.sock: socket.socket | None = None
        self.iface: IfaceInfo | None = None
        self._probes: dict[str, list[asyncio.Future]] = {}
        self._loop: asyncio.AbstractEventLoop | None = None
        self.packets = 0
        self._mac_checked = 0.0
        self._mac_b: tuple[str, bytes] = ("", b"")     # (MAC, octets) déjà convertis

    def start(self, iface: IfaceInfo):
        self.stop()
        self.iface = iface
        self._loop = asyncio.get_running_loop()
        s = socket.socket(socket.AF_PACKET, socket.SOCK_RAW, socket.htons(ETH_P_ARP))
        s.bind((iface.name, ETH_P_ARP))
        s.setblocking(False)
        self.sock = s
        self._loop.add_reader(s.fileno(), self._on_readable)
        log.info("Écoute ARP sur %s (%s, %s)", iface.name, iface.ip, iface.network)

    def stop(self):
        if self.sock:
            try:
                self._loop.remove_reader(self.sock.fileno())
            except Exception:
                pass
            self.sock.close()
            self.sock = None

    @property
    def running(self):
        return self.sock is not None

    def _on_readable(self):
        while True:
            try:
                frame = self.sock.recv(128)
            except (BlockingIOError, InterruptedError):
                return
            except OSError as e:
                log.warning("Erreur lecture ARP : %s", e)
                return
            self._handle(frame)

    def _handle(self, frame: bytes):
        if len(frame) < 42:
            return
        htype, ptype, hlen, plen, oper = struct.unpack("!HHBBH", frame[14:22])
        if htype != 1 or ptype != 0x0800 or hlen != 6 or plen != 4:
            return
        sha, spa = frame[22:28], frame[28:32]
        mac = mac_str(sha)
        ip = socket.inet_ntoa(spa)
        if ip == "0.0.0.0" or mac == self.iface.mac or sha == BROADCAST_MAC or sha == b"\0" * 6:
            return
        if ipaddress.ip_address(ip) not in self.iface.network:
            return
        self.packets += 1
        now = time.time()
        for fut in self._probes.pop(ip, []):
            if not fut.done():
                fut.set_result((mac, now))
        self.on_sighting(ip, mac, now, oper == 1)

    def _my_mac(self) -> bytes:
        """Adresse MAC actuelle de l'interface (relue au plus une fois par seconde).

        Elle peut changer sans que l'IP change : agrégation de liens (bond « active-backup » avec
        fail_over_mac=active) qui bascule entre Ethernet et Wi-Fi, changement de carte… Émettre avec
        l'ancienne MAC empoisonnerait le cache ARP des autres machines (box comprise) : les réponses
        destinées au Pi partiraient vers une carte inactive et tous les moniteurs tomberaient."""
        now = time.monotonic()
        if now - self._mac_checked >= 1:
            self._mac_checked = now
            try:
                with open(f"/sys/class/net/{self.iface.name}/address") as f:
                    mac = f.read().strip().lower()
                if mac and mac != self.iface.mac:
                    log.warning("Adresse MAC de %s modifiée : %s -> %s", self.iface.name, self.iface.mac, mac)
                    self.iface.mac = mac
            except OSError:
                pass
        if self._mac_b[0] != self.iface.mac:        # conversion faite une fois par MAC, pas par paquet
            self._mac_b = (self.iface.mac, mac_bytes(self.iface.mac))
        return self._mac_b[1]

    def _request(self, target_ip: str) -> bytes:
        me = self._my_mac()
        eth = BROADCAST_MAC + me + struct.pack("!H", ETH_P_ARP)
        arp = struct.pack("!HHBBH", 1, 0x0800, 6, 4, 1) + me + socket.inet_aton(self.iface.ip) \
            + b"\0" * 6 + socket.inet_aton(target_ip)
        return eth + arp

    def send_request(self, ip: str):
        if self.sock:
            try:
                self.sock.send(self._request(ip))
            except OSError as e:
                log.debug("Envoi ARP vers %s impossible : %s", ip, e)

    async def sweep(self, passes: int = 2, delay: float = 0.004):
        """Envoie une requête ARP à toutes les adresses du sous-réseau."""
        if not self.sock:
            return 0
        me = self.iface.ip
        # garde-fou pour les très grands réseaux : 4094 adresses au plus, sans construire toute la liste
        hosts = [h for h in map(str, itertools.islice(self.iface.network.hosts(), 4095)) if h != me][:4094]
        for _ in range(passes):
            for i, ip in enumerate(hosts, 1):
                self.send_request(ip)
                if i % 4 == 0:                    # même débit moyen, 4 fois moins de réveils
                    await asyncio.sleep(delay * 4)
            await asyncio.sleep(1)
        return len(hosts)

    async def probe(self, ip: str, timeout: float = 2.0, tries: int = 3):
        """Sonde ARP ciblée : (mac, latence_ms) ou None. Fonctionne même si la machine bloque le ping."""
        if not self.sock:
            raise RuntimeError("Moteur ARP inactif")
        fut = self._loop.create_future()
        self._probes.setdefault(ip, []).append(fut)
        start = time.perf_counter()
        try:
            for i in range(tries):
                self.send_request(ip)
                try:
                    mac, _ = await asyncio.wait_for(asyncio.shield(fut), timeout / tries)
                    return mac, (time.perf_counter() - start) * 1000
                except asyncio.TimeoutError:
                    continue
            return None
        finally:
            lst = self._probes.get(ip)
            if lst and fut in lst:
                lst.remove(fut)
                if not lst:
                    self._probes.pop(ip, None)

    def send_wol_frame(self, mac: str):
        """Paquet magique en trame Ethernet brute (EtherType 0x0842)."""
        if not self.sock:
            return False
        me = self._my_mac()
        frame = BROADCAST_MAC + me + struct.pack("!H", ETH_P_WOL) + magic_packet(mac)
        try:
            self.sock.send(frame)
            return True
        except OSError as e:
            log.warning("Trame WoL brute impossible : %s", e)
            return False


# --------------------------------------------------------------------------
# Wake-on-LAN
# --------------------------------------------------------------------------
def magic_packet(mac: str) -> bytes:
    return b"\xff" * 6 + mac_bytes(mac) * 16


def send_wol_udp(mac: str, broadcasts: list[str], ports=(9, 7)) -> list[str]:
    pkt = magic_packet(mac)
    sent = []
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        s.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
        for addr in dict.fromkeys(broadcasts):
            for port in ports:
                try:
                    s.sendto(pkt, (addr, port))
                    sent.append(f"{addr}:{port}")
                except OSError as e:
                    log.warning("WoL UDP vers %s:%s impossible : %s", addr, port, e)
    return sent


# --------------------------------------------------------------------------
# Noms d'hôtes et fabricants
# --------------------------------------------------------------------------
def _rdns(ip: str) -> str | None:
    try:
        name = socket.gethostbyaddr(ip)[0]
        return None if name == ip else name
    except (socket.herror, socket.gaierror, OSError):
        return None


# résolution inverse bloquante (DNS injoignable : 10 à 20 s par requête) : 2 fils réservés, pour ne
# pas occuper les fils partagés du programme
_RDNS_POOL = ThreadPoolExecutor(max_workers=2, thread_name_prefix="rdns")


async def reverse_dns(ip: str, timeout: float = 3.0) -> str | None:
    loop = asyncio.get_running_loop()
    try:
        return await asyncio.wait_for(loop.run_in_executor(_RDNS_POOL, _rdns, ip), timeout)
    except asyncio.TimeoutError:
        return None


class OuiDb:
    def __init__(self):
        self.table: dict[str, str] = {}

    def load(self):
        path = OUI_PATH if OUI_PATH.exists() else OUI_FALLBACK
        if not path.exists():
            log.warning("Base OUI absente (%s) : fabricants inconnus", OUI_PATH)
            return
        table = {}
        with open(path, newline="", encoding="utf-8", errors="replace") as f:
            for row in csv.reader(f):
                if len(row) >= 3 and len(row[1]) == 6:
                    table[row[1].upper()] = row[2].strip()
        self.table = table
        log.info("Base OUI chargée : %d fabricants", len(table))

    def lookup(self, mac: str) -> str | None:
        if is_random_mac(mac):
            return None
        return self.table.get(mac.replace(":", "")[:6].upper())


oui = OuiDb()


# --------------------------------------------------------------------------
# Secrets dans une adresse
# --------------------------------------------------------------------------
MASK = "•••"
_SECRET_PARAM = re.compile(r"(?i)(token|key|pass|pwd|secret|auth|sig|signature|code|session|sid|jwt|bearer|credential)")


def encodable(value) -> bool:
    """Texte que la base et les réponses acceptent : un JSON peut contenir une moitié de caractère (\\ud800)."""
    if isinstance(value, str):
        try:
            value.encode("utf-8")
        except UnicodeEncodeError:
            return False
    return True


def valid_http_url(url: str) -> bool:
    """Adresse http(s) utilisable : un nom d'hôte, un port numérique s'il y en a un."""
    from urllib.parse import urlsplit
    try:
        u = urlsplit(url)
        return u.scheme in ("http", "https") and bool(u.hostname) and (u.port is None or u.port > 0)
    except ValueError:                           # « http://[::1 », « https://hote:abc »…
        return False


def mask_url(url: str | None) -> str | None:
    """Adresse affichable sans ses secrets : mot de passe (https://compte:•••@hote) et valeurs des
    paramètres sensibles (?token=•••). Une adresse sans secret est rendue telle quelle."""
    if not url or "://" not in url:
        return url
    from urllib.parse import parse_qsl, quote, urlsplit, urlunsplit
    try:
        u = urlsplit(url)
    except ValueError:
        return url
    netloc = u.netloc
    if "@" in netloc:
        user, host = netloc.rsplit("@", 1)
        netloc = (user.split(":", 1)[0] + ":" + MASK if ":" in user else MASK) + "@" + host
    query = u.query
    if query:
        pairs = parse_qsl(query, keep_blank_values=True)
        if any(_SECRET_PARAM.search(k) for k, _ in pairs):
            query = "&".join(f"{quote(k, safe='')}={MASK if _SECRET_PARAM.search(k) and v else quote(v, safe='')}"
                             for k, v in pairs)
    return urlunsplit((u.scheme, netloc, u.path, query, u.fragment)) if (netloc, query) != (u.netloc, u.query) else url

