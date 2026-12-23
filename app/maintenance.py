"""Maintenances planifiées : pendant une fenêtre active, les moniteurs concernés ne sont pas
vérifiés, n'alertent pas et le watchdog ne réveille pas la machine.

Types :
  once    du start_ts au end_ts
  daily   chaque jour de start_time à end_time (peut passer minuit)
  weekly  les jours de `weekdays` (0 = lundi), de start_time à end_time (le jour est celui du début)
Une fenêtre récurrente avec start_time == end_time dure toute la journée.
Une maintenance sur un groupe couvre aussi ses membres : sinon, une machine éteinte pour des travaux
déclencherait des alertes et serait rallumée par le watchdog.
"""
import logging
import time
from datetime import datetime, timedelta

from .db import db

log = logging.getLogger(__name__)

KINDS = ("once", "daily", "weekly")
DAY_NAMES = ("lundi", "mardi", "mercredi", "jeudi", "vendredi", "samedi", "dimanche")

_cache: list[dict] | None = None
_parents: dict[int, int] | None = None           # moniteur -> groupe dont il fait partie
_generation = 0


def invalidate():
    """À appeler après toute modification d'une maintenance, d'un moniteur ou d'un groupe de moniteurs."""
    global _cache, _parents, _generation
    _generation += 1
    _cache = _parents = None


async def with_groups(monitor_ids) -> set[int]:
    """Ces moniteurs et les groupes qui les contiennent, à tous les niveaux."""
    global _parents
    parents = _parents
    if parents is None:
        gen = _generation
        parents = {r["id"]: r["parent_id"] for r in await db.all(
            "SELECT id, parent_id FROM monitors WHERE parent_id IS NOT NULL")}
        if gen == _generation:
            _parents = parents
    out: set[int] = set()
    for mid in monitor_ids:
        while mid is not None and mid not in out:
            out.add(mid)
            mid = parents.get(mid)
    return out


async def _load() -> list[dict]:
    global _cache
    if _cache is not None:
        return _cache
    gen = _generation
    rows = await db.all("SELECT * FROM maintenances WHERE active=1")
    links = await db.all("SELECT maintenance_id, monitor_id FROM maintenance_monitors")
    for r in rows:
        r["monitor_ids"] = {l["monitor_id"] for l in links if l["maintenance_id"] == r["id"]}
        r["days"] = parse_days(r["weekdays"])
    if gen == _generation:                       # modifiée pendant la lecture : relue la prochaine fois
        _cache = rows
    return rows


def parse_days(value) -> set[int]:
    """Jours de la semaine (0 = lundi … 6), depuis la colonne ("0,2,4") ou une liste déjà décodée ;
    toute autre valeur est ignorée."""
    if isinstance(value, (list, tuple, set)):
        days = {int(x) for x in value if isinstance(x, int) or (isinstance(x, str) and x.strip().isdigit())}
    else:
        days = {int(x) for x in str(value or "").split(",") if x.strip().isdigit()}
    return {d for d in days if 0 <= d <= 6}


def _minutes(hhmm: str) -> int:
    """HH:MM en minutes ; ValueError si l'heure est illisible."""
    h, m = int(hhmm[:2]), int(hhmm[3:5])
    if len(hhmm) != 5 or hhmm[2] != ":" or not (0 <= h < 24 and 0 <= m < 60):
        raise ValueError(f"heure invalide : {hhmm!r}")
    return h * 60 + m


def window_active(mt: dict, now: datetime) -> bool:
    if mt["kind"] == "once":
        ts = now.timestamp()
        return bool(mt["start_ts"] and mt["end_ts"] and mt["start_ts"] <= ts < mt["end_ts"])
    if not mt["start_time"] or not mt["end_time"]:
        return False
    days = set(range(7)) if mt["kind"] == "daily" else mt["days"]
    s, e, cur = _minutes(mt["start_time"]), _minutes(mt["end_time"]), now.hour * 60 + now.minute
    today, yesterday = now.weekday(), (now.weekday() - 1) % 7
    if s == e:                                   # journée entière
        return today in days
    if s < e:
        return today in days and s <= cur < e
    # à cheval sur minuit
    return (today in days and cur >= s) or (yesterday in days and cur < e)


async def current_for(monitor_id: int, now: datetime | None = None) -> dict | None:
    now = now or datetime.now()
    maints = await _load()
    ids = await with_groups([monitor_id]) if any(mt["monitor_ids"] for mt in maints) else {monitor_id}
    for mt in maints:
        if (mt["all_monitors"] or ids & mt["monitor_ids"]) and is_active(mt, now):
            return mt
    return None


_bad: set[int] = set()


def is_active(mt: dict, now: datetime) -> bool:
    """Une maintenance illisible (base modifiée à la main, ancienne version) est ignorée et signalée une
    fois : elle ne doit jamais arrêter la surveillance des moniteurs."""
    try:
        return window_active(mt, now)
    except (ValueError, TypeError, IndexError):
        if mt["id"] not in _bad:
            _bad.add(mt["id"])
            log.warning("Maintenance « %s » ignorée : plage horaire illisible", mt.get("title"))
        return False


def next_window(mt: dict, now: datetime | None = None) -> tuple[float, float] | None:
    """Prochaine fenêtre (début, fin) en cours ou à venir dans les 8 jours, ou None."""
    now = now or datetime.now()
    if mt["kind"] == "once":
        if mt["end_ts"] and mt["end_ts"] > now.timestamp():
            return mt["start_ts"], mt["end_ts"]
        return None
    if not mt["start_time"] or not mt["end_time"]:
        return None
    days = set(range(7)) if mt["kind"] == "daily" else mt["days"]
    s, e = _minutes(mt["start_time"]), _minutes(mt["end_time"])
    if s == e:                                   # journée entière : de minuit à minuit, comme window_active
        s = e = 0
    length = (e - s) % 1440 or 1440
    base = now.replace(hour=0, minute=0, second=0, microsecond=0)
    for offset in range(-1, 8):
        day = base + timedelta(days=offset)
        if day.weekday() not in days:
            continue
        start = day + timedelta(minutes=s)
        end = start + timedelta(minutes=length)
        if end > now:
            return start.timestamp(), end.timestamp()
    return None


def describe(mt: dict) -> str:
    if mt["kind"] == "once":
        fmt = "%d/%m/%Y %H:%M"
        s = datetime.fromtimestamp(mt["start_ts"]).strftime(fmt) if mt["start_ts"] else "?"
        e = datetime.fromtimestamp(mt["end_ts"]).strftime(fmt) if mt["end_ts"] else "?"
        return f"du {s} au {e}"
    hours = "toute la journée" if mt["start_time"] == mt["end_time"] else f"de {mt['start_time']} à {mt['end_time']}"
    if mt["kind"] == "daily":
        return f"chaque jour · {hours}"
    days = sorted(parse_days(mt["weekdays"]))
    return f"chaque {', '.join(DAY_NAMES[d] for d in days)} · {hours}"


def is_over(mt: dict) -> bool:
    return mt["kind"] == "once" and bool(mt["end_ts"]) and mt["end_ts"] <= time.time()
