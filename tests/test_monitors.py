"""Logique des moniteurs (alertes, maintenances, réveils), sans serveur : python tests/test_monitors.py

Base temporaire ; aucune donnée réelle n'est utilisée et rien n'est envoyé sur le réseau."""
import asyncio
import os
import sys
import tempfile
import time
from datetime import datetime
from pathlib import Path

TMP = tempfile.TemporaryDirectory()
os.environ["WAKEMYLAN_DATA_DIR"] = TMP.name
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app import backup, maintenance, notify                              # noqa: E402
from app.db import db                                                      # noqa: E402
from app.monitors import DOWN, MAINTENANCE, UP, runner                     # noqa: E402

failures = []
sent: list[tuple[str, str]] = []


def check(label, ok, detail=""):
    print("  ok    " if ok else "  ÉCHEC ", label, "" if ok else detail)
    if not ok:
        failures.append(label)


def fake_dispatch(event, title, message, priority="normal", monitor_id=None, link=None):
    sent.append((event, title))


notify.dispatch = fake_dispatch


async def new_monitor(name, **kw) -> dict:
    mid = await db.insert("monitors", {"name": name, "type": "ping", "target": "192.0.2.10", "interval": 60,
                                       "retries": 0, "timeout": 5, "enabled": 1, "created_at": time.time(), **kw})
    return await db.one("SELECT * FROM monitors WHERE id=?", (mid,))


async def beat(m, ok, msg="test"):
    await runner._process(m, ok, 1.0 if ok else None, msg)
    return (await db.one("SELECT status, last_msg FROM monitors WHERE id=?", (m["id"],)))


async def merge_tests():
    """Une machine vue sous deux MAC (bond Wi-Fi + câble) : fusion, MAC secondaire, MAC principale, sauvegarde."""
    from app import access, api
    from app.discovery import device_row, discovery
    print("Appareils à plusieurs adresses MAC")
    now = time.time()
    m1, m2, m3 = "02:00:5e:10:00:01", "02:00:5e:10:00:02", "02:00:5e:10:00:03"
    a = await db.insert("devices", {"mac": m1, "ip": "192.0.2.50", "hostname": "pi-salon.example", "name": "Pi salon",
                                    "known": 1, "first_seen": now - 9000, "last_seen": now - 4000, "online": 0})
    b = await db.insert("devices", {"mac": m2, "ip": "192.0.2.50", "hostname": "pi-salon.example",
                                    "first_seen": now - 3000, "last_seen": now - 10, "online": 1})
    c = await db.insert("devices", {"mac": m3, "ip": "192.0.2.50", "hostname": "autre.example",
                                    "first_seen": now - 3000, "last_seen": now - 10, "online": 1})
    for did, seen in ((a, now - 4000), (b, now - 10), (c, now - 10)):
        await db.run("INSERT INTO device_ips VALUES(?,?,?,?)", (did, "192.0.2.50", seen - 100, seen))
    await db.run("INSERT INTO device_ips VALUES(?,?,?,?)", (b, "192.0.2.51", now - 500, now - 400))
    mon = await new_monitor("Pi salon ARP", type="arp", target=None, device_id=b)
    gid = await db.insert("machine_groups", {"name": "Pi", "created_at": now})
    await db.run("INSERT INTO machine_group_members VALUES(?,?)", (gid, b))
    await db.insert("device_events", {"device_id": b, "ts": now - 20, "type": "online"})

    hints = await api._merge_hints(dict(await device_row(a)), access.ALL)
    check("fusion proposée : même IP et même nom d'hôte, pas pour une autre machine à la même IP",
          [h["id"] for h in hints] == [b], hints)
    await api._merge(dict(await device_row(a)), dict(await device_row(b)))
    row = await device_row(a)
    check("l'autre fiche est supprimée, sa MAC devient secondaire",
          not await db.one("SELECT 1 FROM devices WHERE id=?", (b,)) and row["macs_alt"] == m2, dict(row))
    check("nom gardé, état et adresse les plus récents repris",
          row["name"] == "Pi salon" and row["online"] == 1 and row["known"] == 1 and row["first_seen"] == now - 9000, dict(row))
    ips = {r["ip"] for r in await db.all("SELECT ip FROM device_ips WHERE device_id=?", (a,))}
    check("adresses IP, moniteur, groupe et historique repris",
          ips == {"192.0.2.50", "192.0.2.51"}
          and (await db.one("SELECT device_id FROM monitors WHERE id=?", (mon["id"],)))["device_id"] == a
          and await db.one("SELECT 1 FROM machine_group_members WHERE group_id=? AND device_id=?", (gid, a))
          and await db.one("SELECT 1 FROM device_events WHERE device_id=? AND type='online'", (a,))
          and await db.one("SELECT 1 FROM device_events WHERE device_id=? AND type='merged'", (a,)), ips)

    n = (await db.one("SELECT COUNT(*) AS n FROM devices"))["n"]
    await db.run("UPDATE devices SET online=0, last_seen=? WHERE id=?", (now - 5000, a))
    await discovery._upsert(m2, "192.0.2.50", time.time())
    row = await device_row(a)
    check("MAC secondaire vue sur le réseau : l'appareil fusionné passe en ligne, aucune nouvelle fiche",
          (await db.one("SELECT COUNT(*) AS n FROM devices"))["n"] == n and row["online"] == 1, dict(row))

    await db.run("UPDATE monitors SET wol_mac=? WHERE id=?", (m1, mon["id"]))
    await api._swap_primary(dict(await device_row(a)), m2)
    row = await device_row(a)
    check("MAC principale échangée, le watchdog WoL suit",
          row["mac"] == m2 and row["macs_alt"] == m1
          and (await db.one("SELECT wol_mac FROM monitors WHERE id=?", (mon["id"],)))["wol_mac"] == m2, dict(row))

    cfg = await backup.export_config()
    exported = next((d for d in cfg["devices"] if d["mac"] == m2), {})
    check("sauvegarde : MAC secondaires exportées", exported.get("macs") == [m1], exported)
    await db.run("DELETE FROM device_macs WHERE mac=?", (m1,))
    await backup.import_config(cfg)
    check("sauvegarde : MAC secondaires restaurées",
          (await device_row(a))["macs_alt"] == m1, dict(await device_row(a)))

    await db.run("DELETE FROM device_macs WHERE mac=?", (m1,))
    await discovery._upsert(m1, "192.0.2.50", time.time())
    check("MAC détachée : revue sur le réseau, elle redevient un appareil à part",
          await db.one("SELECT 1 FROM devices WHERE mac=?", (m1,)) is not None)


async def main():
    await db.connect()

    print("Fin de maintenance")
    m = await new_monitor("PC bureau")
    await beat(m, True)
    await beat(m, False)
    check("panne annoncée", sent[-1][0] == "monitor_down", sent)
    # maintenance pendant la panne, puis retour en ligne à la fin
    await runner._maintenance_beat({**m, "status": DOWN}, {"title": "Nuit"})
    sent.clear()
    st = await beat({**m, "status": MAINTENANCE}, True)
    check("retour en ligne après la maintenance : « rétabli » envoyé",
          st["status"] == UP and [e for e, _ in sent] == ["monitor_up"], sent)
    # toujours hors ligne à la fin de la maintenance : pas de seconde alerte
    await beat(m, False)
    await runner._maintenance_beat({**m, "status": DOWN}, {"title": "Nuit"})
    sent.clear()
    st = await beat({**m, "status": MAINTENANCE}, False)
    check("toujours hors ligne après la maintenance : reste hors ligne, sans nouvelle alerte",
          st["status"] == DOWN and not sent, sent)

    print("Source indisponible")
    m2 = await new_monitor("Caméra", type="omada", target="00:00:5e:00:53:01")
    await beat(m2, True)
    n = (await db.one("SELECT COUNT(*) AS n FROM heartbeats WHERE monitor_id=?", (m2["id"],)))["n"]
    sent.clear()
    for _ in range(3):
        st = await beat(m2, None, "API Omada indisponible : test")
    n2 = (await db.one("SELECT COUNT(*) AS n FROM heartbeats WHERE monitor_id=?", (m2["id"],)))["n"]
    check("état gardé, message affiché", st["status"] == UP and "indisponible" in st["last_msg"], dict(st))
    check("ni alerte, ni mesure enregistrée", not sent and n2 == n, (sent, n, n2))

    print("Réveils manuels")
    m3 = await new_monitor("NAS", wol_enabled=1, wol_mac="00:00:5e:00:53:02")
    await beat(m3, True)
    wid = await db.insert("wol_log", {"monitor_id": m3["id"], "mac": "00:00:5e:00:53:02", "ts": time.time(),
                                      "trigger": "manuel (test)"})
    await beat(m3, True)
    r = await db.one("SELECT result FROM wol_log WHERE id=?", (wid,))
    check("réveil d'une machine déjà allumée : réussi, pas « sans effet » plus tard", r["result"] == 1, dict(r))

    print("Nouveaux essais des notifications")
    m4 = await new_monitor("Box")
    await beat(m4, False)
    check("alerte « hors ligne » encore vraie : réessayée", not await notify._outdated("monitor_down", m4["id"]))
    await beat(m4, True)
    check("machine revenue : l'ancien « hors ligne » n'est plus réessayé", await notify._outdated("monitor_down", m4["id"]))
    check("« rétabli » encore vrai : réessayé", not await notify._outdated("monitor_up", m4["id"]))
    check("autres événements : toujours réessayés", not await notify._outdated("wol", m4["id"]))

    print("Maintenances illisibles")
    bad = {"title": "Cassée", "kind": "daily", "start_time": "zz:zz", "end_time": "07:00", "all_monitors": 1}
    try:
        await backup.import_config({"app": "wakemylan", "format": backup.FORMAT, "maintenances": [bad]})
        check("import : maintenance illisible refusée", False, "importée")
    except backup.ImportError_ as e:
        check("import : maintenance illisible refusée", "Cassée" in str(e), str(e))
    check("rien n'est importé", not await db.one("SELECT 1 FROM maintenances WHERE title='Cassée'"))
    await db.insert("maintenances", {**bad, "weekdays": "9,x", "active": 1, "created_at": time.time()})
    maintenance.invalidate()
    try:
        cur = await maintenance.current_for(m["id"], datetime.now())
        check("déjà en base : ignorée, la surveillance continue", cur is None, cur)
    except Exception as e:
        check("déjà en base : ignorée, la surveillance continue", False, repr(e))
    check("jours de la semaine hors limites ignorés", maintenance.parse_days("1,9,x,6") == {1, 6})
    await db.run("DELETE FROM maintenances WHERE title='Cassée'")
    mt = await db.insert("maintenances", {"title": "Sauvegarde", "kind": "weekly", "weekdays": "0,6", "start_time": "23:00",
                                          "end_time": "02:00", "active": 1, "all_monitors": 0, "created_at": time.time()})
    await db.run("INSERT INTO maintenance_monitors(maintenance_id, monitor_id) VALUES(?, ?)", (mt, m["id"]))
    data = await backup.export_config(False)
    await db.run("UPDATE maintenances SET weekdays='2' WHERE id=?", (mt,))
    await backup.import_config(data)
    r = await db.one("SELECT weekdays, start_time FROM maintenances WHERE id=?", (mt,))
    linked = await db.one("SELECT 1 FROM maintenance_monitors WHERE maintenance_id=? AND monitor_id=?", (mt, m["id"]))
    check("export puis import d'une maintenance : jours, heures et moniteurs repris",
          dict(r) == {"weekdays": "0,6", "start_time": "23:00"} and linked, dict(r))

    print("Démarrage")
    for i in range(5):
        await new_monitor(f"Lot {i}", interval=60)
    loop_args = []
    orig = runner._loop

    async def spy(mid, delay=0.5):
        loop_args.append(delay)
    runner._loop = spy
    await runner.start()
    await asyncio.sleep(0)
    runner._loop = orig
    await runner.stop()
    check("premières vérifications étalées", len(set(round(d, 3) for d in loop_args)) > 1
          and all(0.5 <= d <= 30.5 for d in loop_args), loop_args)

    await merge_tests()
    await db.close()

    print("Version du schéma")
    import sqlite3
    import subprocess
    from app.db import SCHEMA_VERSION
    from app.config import DB_PATH
    c = sqlite3.connect(DB_PATH)
    check("base marquée avec la version du schéma", c.execute("PRAGMA user_version").fetchone()[0] == SCHEMA_VERSION)
    c.execute(f"PRAGMA user_version={SCHEMA_VERSION + 1}")
    c.commit()
    c.close()
    env = {**os.environ, "WAKEMYLAN_DATA_DIR": TMP.name, "WAKEMYLAN_HOST": "127.0.0.1", "WAKEMYLAN_PORT": "1"}
    r = subprocess.run([sys.executable, "-m", "app.main"], cwd=Path(__file__).resolve().parent.parent, env=env,
                       capture_output=True, text=True, timeout=60)
    c = sqlite3.connect(DB_PATH)
    untouched = c.execute("PRAGMA user_version").fetchone()[0] == SCHEMA_VERSION + 1
    c.close()
    check("base plus récente que le programme : refus clair, base intacte",
          r.returncode != 0 and "version plus récente" in r.stderr and untouched, (r.returncode, r.stderr[-300:]))


if __name__ == "__main__":
    asyncio.run(main())
    TMP.cleanup()
    print(f"\n{len(failures)} échec(s)" if failures else "\nTous les tests passent")
    sys.exit(bool(failures))
