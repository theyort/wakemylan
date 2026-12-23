"""Export, import et rotation des sauvegardes, fusion d'appareils : python tests/test_backup.py

Chaque test correspond à un point corrigé dans la 0.30.3. Base temporaire : aucune donnée réelle n'est utilisée
et rien n'est envoyé sur le réseau."""
import asyncio
import json
import os
import shutil
import sys
import tempfile
import time
from pathlib import Path
from types import SimpleNamespace

TMP = tempfile.TemporaryDirectory()
os.environ["WAKEMYLAN_DATA_DIR"] = TMP.name
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from fastapi import HTTPException                                          # noqa: E402

from app import access, api, backup, maintenance, monitors, offsite        # noqa: E402
from app.db import db                                                      # noqa: E402
from app.events import hub                                                 # noqa: E402
from app.netutil import oui                                                # noqa: E402

failures = []
published: list[tuple[str, dict]] = []
monitors.runner.reload = lambda *a, **k: None          # aucune surveillance réelle
ADMIN = {"id": 1, "username": "admin", "role": "admin"}
OPERATOR = {"id": 2, "username": "op", "role": "operator"}
MAC = "00:00:5e:00:53:{:02x}".format


async def spy(kind, data, *a):
    published.append((kind, data))
hub.publish = spy


def check(label, ok, detail=""):
    print("  ok    " if ok else "  ÉCHEC ", label, "" if ok else detail)
    if not ok:
        failures.append(label)


async def refused(label, coro, *words):
    try:
        await coro
    except (backup.ImportError_, HTTPException) as e:
        text = str(getattr(e, "detail", e))
        check(label, all(w in text for w in words), text)
    else:
        check(label, False, "accepté")


async def wipe():
    """Nouvelle installation : base vide."""
    for (t,) in [tuple(r.values()) for r in await db.all(
            "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'")]:
        await db.run(f"DELETE FROM {t}")
    await db._load_settings()
    maintenance.invalidate()
    access.invalidate()


async def device(n, **kw) -> int:
    return await db.insert("devices", {"mac": MAC(n), "first_seen": time.time(), **kw})


async def monitor(name, **kw) -> int:
    return await db.insert("monitors", {"name": name, "type": "ping", "created_at": time.time(), **kw})


async def dev(n) -> dict:
    return await db.one("SELECT * FROM devices WHERE mac=?", (MAC(n),))


async def export(with_secrets=False) -> dict:
    """Le fichier tel qu'il est téléchargé puis relu."""
    return json.loads(json.dumps(await backup.export_config(with_secrets), ensure_ascii=False))


# ------------------------------------------------------------------------------------------ aller-retour
async def round_trip_tests():
    for with_secrets in (False, True):
        print("Export puis import dans une installation vide", "(avec secrets)" if with_secrets else "(sans secrets)")
        await wipe()
        switch = await device(1)                                        # ni nom ni réglage : cité seulement
        await device(2, name="Borne", parent_id=switch)
        plain = await device(3)
        g = await db.insert("machine_groups", {"name": "Serveurs", "created_at": 1})
        await db.run("INSERT INTO machine_group_members(group_id, device_id) VALUES(?, ?)", (g, plain))
        ids = [await monitor("Disque", device_id=plain, interval=60), await monitor("Disque", target="192.0.2.8", interval=120),
               await monitor("disque", target="192.0.2.9", interval=180)]
        nas = await monitor("Service", type="group")
        await db.run("UPDATE monitors SET parent_id=? WHERE id=?", (nas, ids[1]))
        await monitor("Tâche", type="push", push_token="jeton-de-la-tache-planifiee")
        mt = await db.insert("maintenances", {"title": "Nuit", "kind": "daily", "start_time": "01:00", "end_time": "02:00", "created_at": 1})
        await db.run("INSERT INTO maintenance_monitors(maintenance_id, monitor_id) VALUES(?, ?)", (mt, ids[2]))
        await db.insert("maintenances", {"title": "Nuit", "kind": "daily", "start_time": "03:00", "end_time": "04:00", "all_monitors": 1, "created_at": 1})
        page = await db.insert("status_pages", {"title": "Maison", "token": "t" * 20, "created_at": 1})
        for pos, mid in enumerate(ids):
            await db.run("INSERT INTO status_page_monitors(page_id, monitor_id, position) VALUES(?,?,?)", (page, mid, pos))
        for name, topic in (("Téléphone", "a"), ("Téléphone", "b")):
            n = await db.insert("notifiers", {"name": name, "type": "ntfy", "enabled": 0, "all_monitors": 0, "created_at": 1,
                                              "config": json.dumps({"server": "http://127.0.0.1:1", "topic": topic, "token": ""})})
            await db.run("INSERT INTO monitor_notifiers(monitor_id, notifier_id) VALUES(?, ?)", (ids[0 if topic == "a" else 1], n))
        data = await export(with_secrets)
        check("appareils cités sans nom : exportés", {d["mac"] for d in data["devices"]} == {MAC(1), MAC(2), MAC(3)}, data["devices"])
        check("lien Push : seulement avec les secrets", ("jeton-de-la-tache" in json.dumps(data)) == with_secrets)
        await wipe()
        stats = await backup.import_config(data)
        mons = await db.all("SELECT m.*, d.mac FROM monitors m LEFT JOIN devices d ON d.id=m.device_id ORDER BY interval, m.id")
        disks = [m for m in mons if m["name"].lower() == "disque"]
        check("trois moniteurs du même nom : tous présents, avec leurs réglages",
              [(m["name"], m["mac"], m["target"], m["interval"]) for m in disks] ==
              [("Disque", MAC(3), None, 60), ("Disque", None, "192.0.2.8", 120), ("disque", None, "192.0.2.9", 180)], disks)
        by_id = {m["id"]: m for m in mons}
        check("le bon des trois est dans le groupe", [by_id.get(m["parent_id"], {}).get("name") for m in disks] == [None, "Service", None])
        rows = await db.all("SELECT m.interval FROM maintenance_monitors x JOIN monitors m ON m.id=x.monitor_id")
        check("… et dans la maintenance", [r["interval"] for r in rows] == [180], rows)
        check("maintenances du même titre : toutes deux présentes",
              len(await db.all("SELECT 1 FROM maintenances WHERE title='Nuit'")) == 2)
        rows = await db.all("SELECT m.interval FROM status_page_monitors p JOIN monitors m ON m.id=p.monitor_id ORDER BY position")
        check("page de statut complète, dans l'ordre", [r["interval"] for r in rows] == [60, 120, 180], rows)
        rows = await db.all("SELECT m.interval, n.config FROM monitor_notifiers x JOIN monitors m ON m.id=x.monitor_id "
                            "JOIN notifiers n ON n.id=x.notifier_id ORDER BY m.interval")
        check("canaux du même nom : chaque moniteur garde le sien", len({r["config"] for r in rows}) == (2 if with_secrets else 1)
              and len(rows) == 2 and len(await db.all("SELECT 1 FROM notifiers")) == 2, rows)
        d2, d1 = await dev(2), await dev(1)
        check("branchement conservé", d2["parent_id"] == d1["id"])
        members = await db.all("SELECT d.mac FROM machine_group_members m JOIN devices d ON d.id=m.device_id")
        check("membre du groupe conservé", [m["mac"] for m in members] == [MAC(3)], members)
        token = next(m["push_token"] for m in mons if m["type"] == "push")
        check("lien Push : le même" if with_secrets else "lien Push : un nouveau est créé",
              (token == "jeton-de-la-tache-planifiee") if with_secrets else token and len(token) >= 24, token)
        check("comptes rendus", stats["moniteurs"] == {"créés": 5, "mis à jour": 0}, stats)

        await db.run("UPDATE monitors SET push_token='celui-en-place-aujourd-hui' WHERE type='push'")
        stats = await backup.import_config(await export(with_secrets) if with_secrets else data)
        after = await db.all("SELECT * FROM monitors ORDER BY interval, id")
        check("réimporté : rien n'est créé en double, chacun se retrouve",
              stats["moniteurs"] == {"créés": 0, "mis à jour": 5}
              and [(m["id"], m["interval"], m["target"]) for m in after] == [(m["id"], m["interval"], m["target"]) for m in mons], stats)
        check("lien Push en place gardé", [m["push_token"] for m in after if m["type"] == "push"] == ["celui-en-place-aujourd-hui"])

    print("Fichier d'une version précédente (appareils cités mais absents)")
    await wipe()
    old = {"format": 1, "app": "wakemylan", "devices": [{"mac": MAC(2), "name": "Borne", "parent_mac": MAC(1)}],
           "groups": [{"name": "Serveurs", "members": [MAC(4).upper()]}],
           "monitors": [{"name": "Imprimante", "type": "tcp", "device_mac": MAC(3), "config": {"port": 9100}},
                        {"name": "Sans cible", "type": "ping"}]}
    stats = await backup.import_config(old)
    m = await db.one("SELECT d.mac FROM monitors m JOIN devices d ON d.id=m.device_id WHERE m.name='Imprimante'")
    check("moniteur, membre et branchement repris", m and m["mac"] == MAC(3) and (await dev(2))["parent_id"] == (await dev(1))["id"]
          and len(await db.all("SELECT 1 FROM machine_group_members")) == 1)
    check("moniteur sans cible : compté comme ignoré", stats["moniteurs"].get("ignorés") == 1, stats)

    print("Boucle entre groupes dans le fichier")
    await wipe()
    await backup.import_config({"format": 1, "app": "wakemylan", "monitors": [
        {"name": "A", "type": "group", "group": "B"}, {"name": "B", "type": "group", "group": "A"},
        {"name": "C", "type": "ping", "target": "192.0.2.1", "group": "C"}]})
    p = {m["name"]: m["parent_id"] for m in await db.all("SELECT name, parent_id FROM monitors")}
    check("un seul des deux liens est gardé, un simple moniteur n'est pas un groupe",
          (p["A"] is None) != (p["B"] is None) and p["C"] is None, p)


# ------------------------------------------------------------------------------------------ appareils
async def device_tests():
    print("Appareil importé : complet")
    await wipe()
    oui.table["00005E"] = "Fabricant d'essai"
    await backup.import_config({"format": 1, "app": "wakemylan", "devices": [
        {"mac": MAC(1), "name": "Pi", "live_x": 12.5, "live_y": -3}, {"mac": "02:00:5e:00:53:01", "name": "Téléphone"}]})
    d, r = await dev(1), await db.one("SELECT * FROM devices WHERE name='Téléphone'")
    check("fabricant, MAC aléatoire et position sur la vue vivante",
          (d["vendor"], d["random_mac"], d["live_x"], d["live_y"], r["random_mac"]) == ("Fabricant d'essai", 0, 12.5, -3, 1), d)
    from app.discovery import discovery
    await db.run("UPDATE devices SET vendor=NULL WHERE id=?", (d["id"],))
    await discovery._upsert(MAC(1), "192.0.2.1", time.time())
    check("fabricant vide : complété quand l'appareil est vu", (await dev(1))["vendor"] == "Fabricant d'essai")

    print("Import d'un fichier antérieur à une fusion")

    async def merged(first: dict, second: dict, plug=None) -> dict:
        await wipe()
        a, b = await device(1, **first), await device(2, **second)
        if plug:
            await plug(a, b)
        data = await export()
        await api.merge_device(a, api.MergeIn(other=b), ADMIN, access.ALL)
        before = await dev(1)
        await backup.import_config(data)
        after = await dev(1)
        return {k: (before[k], after[k]) for k in ("name", "notes", "icon", "known", "favorite", "parent_id", "port")}

    full = {"name": "Pi", "notes": "Sous l'escalier", "icon": "server", "known": 1, "favorite": 1, "port": "4"}
    for label, args in (("l'autre fiche était vide", (full, {"known": 1})), ("la fiche gardée était vide", ({"known": 1}, full))):
        r = await merged(*args)
        check(f"fiche fusionnée intacte ({label})", all(x == y for x, y in r.values()) and r["name"][1] == "Pi", r)
    r = await merged({"name": "Pi"}, {"name": "Pi câble"})
    check("un seul nom : celui de la fiche gardée", r["name"] == ("Pi", "Pi"), r)
    check("pas d'appareil recréé pour l'ancienne MAC", len(await db.all("SELECT 1 FROM devices")) == 1)

    async def behind(a, b):
        await db.run("UPDATE devices SET parent_id=? WHERE id=?", (a, b))
    r = await merged({"name": "Box"}, {"name": "Box Wi-Fi"}, behind)
    check("jamais branché sur lui-même", r["parent_id"] == (None, None), r)

    print("Boucle de branchements dans le fichier")
    await wipe()
    a = await device(1, name="A")
    await device(2, name="B", parent_id=a)
    await device(3, name="C")
    await backup.import_config({"format": 1, "app": "wakemylan", "devices": [
        {"mac": MAC(1), "name": "A", "parent_mac": MAC(3)}, {"mac": MAC(3), "name": "C", "parent_mac": MAC(2)}]})
    parents = {d["id"]: d["parent_id"] for d in await db.all("SELECT id, parent_id FROM devices")}
    check("aucune boucle", not any(backup._loops(parents, k, v) for k, v in parents.items()), parents)
    await backup.import_config({"format": 1, "app": "wakemylan", "devices": [
        {"mac": MAC(1), "name": "A", "parent_mac": MAC(2)}, {"mac": MAC(2), "name": "B", "parent_mac": None}]})
    check("branchement inversé par le fichier : appliqué", (await dev(1))["parent_id"] == (await dev(2))["id"]
          and (await dev(2))["parent_id"] is None)


async def merge_tests():
    print("Fusion d'appareils")
    for first, second in ((1, 2), (2, 1)):
        await wipe()
        router = await device(1, name="Box")
        ap = await device(3, name="Borne", parent_id=router)
        wifi = await device(2, name="Box Wi-Fi", parent_id=ap)
        ids = {1: router, 2: wifi}
        await api.merge_device(ids[first], api.MergeIn(other=ids[second]), ADMIN, access.ALL)
        parents = {d["id"]: d["parent_id"] for d in await db.all("SELECT id, parent_id FROM devices")}
        check(f"aucune boucle (fiche {first} gardée)", parents == {ids[first]: None, ap: ids[first]}, parents)
    await wipe()
    a, b = await device(1, name="Pi"), await device(2, map_x=10, map_y=20, live_x=1, live_y=2)
    g = await db.insert("machine_groups", {"name": "Serveurs", "created_at": 1})
    await db.run("INSERT INTO machine_group_members(group_id, device_id) VALUES(?, ?)", (g, b))
    await refused("opérateur : pas de groupe de machines modifié par une fusion",
                  api.merge_device(a, api.MergeIn(other=b), OPERATOR, access.ALL), "administrateur")
    published.clear()
    await api.merge_device(a, api.MergeIn(other=b), ADMIN, access.ALL)
    d = await dev(1)
    check("positions de l'autre fiche reprises", (d["map_x"], d["map_y"], d["live_x"], d["live_y"]) == (10, 20, 1, 2), d)
    check("groupes relus par les pages ouvertes", "groups_reload" in [k for k, _ in published], [k for k, _ in published])
    c = await device(4, name="Pi bis")
    r = await api.merge_device(a, api.MergeIn(other=c), OPERATOR, access.ALL)
    check("opérateur : fusion permise quand aucun groupe ne change", r["name"] == "Pi" and r["groups"] == [g], r)


# ------------------------------------------------------------------------------------------ fichier abîmé
async def validation_tests():
    print("Fichier abîmé ou modifié à la main")
    await wipe()
    await device(1, name="Avant")
    base = {"format": 1, "app": "wakemylan"}
    dv = lambda **kw: {**base, "devices": [{"mac": MAC(1), "name": "Après", **kw}]}
    st = lambda **kw: {**dv(), "settings": kw}
    await refused("position infinie", backup.import_config(json.loads(json.dumps(dv(map_x="X")).replace('"X"', "1e999"))), "illisible")
    await refused("NaN", backup.import_config(dv(map_x=float("nan"))), "illisible")
    await refused("moitié de caractère", backup.import_config(st(influx_org="\ud800")), "illisible")
    await refused("position hors limites", backup.import_config(dv(map_x=1e9)), MAC(1))
    await refused("nom qui n'est pas un texte", backup.import_config(dv(name={"a": 1})), "illisible")
    await refused("sujet MQTT avec joker", backup.import_config(st(mqtt_base_topic="a/#")), "MQTT")
    await refused("préfixe InfluxDB", backup.import_config(st(influx_prefix="x,y z")), "InfluxDB")
    await refused("adresse publique javascript:", backup.import_config(st(public_url="javascript:alert(1)")))
    await refused("rôle inconnu dans la MFA obligatoire", backup.import_config(st(mfa_required_roles="nobody")), "MFA")
    await refused("couleur de groupe", backup.import_config({**dv(), "groups": [{"name": "G", "color": "red;background:url(//x)"}]}), "Groupe")
    await refused("MAC d'un membre", backup.import_config({**dv(), "groups": [{"name": "G", "members": ["zz"]}]}), "MAC")
    check("rien n'a été modifié", (await dev(1))["name"] == "Avant" and db.setting("mfa_required_roles") == api.DEFAULT_SETTINGS["mfa_required_roles"])
    await backup.import_config(dv(icon="<b>", notes="n" * 9000))
    d = await dev(1)
    check("type d'appareil inconnu : laissé de côté ; notes trop longues : coupées", d["name"] == "Après" and d["icon"] is None
          and len(d["notes"]) == backup.MAX_NOTES)
    data = await export()
    await backup.import_config(data)
    check("l'export d'une installation se réimporte toujours", (await export())["devices"] == data["devices"])


# ------------------------------------------------------------------------------------------ rotation
async def rotation_tests():
    print("Carte pleine : garder moins de copies libère de la place")
    await wipe()
    backup.BACKUP_DIR.mkdir(exist_ok=True)
    day = lambda n: time.strftime("%Y-%m-%d", time.localtime(time.time() - n * 86400))
    path = lambda n: backup.BACKUP_DIR / f"wakemylan-{day(n)}.db"
    for n in range(1, 31):
        path(n).write_bytes(b"x")
    real = shutil.disk_usage
    # place libre simulée : il en manque tant que plus de cinq copies sont présentes
    backup.shutil = SimpleNamespace(disk_usage=lambda p: SimpleNamespace(free=0 if len(list(backup.BACKUP_DIR.glob("*.db"))) > 5 else 10 ** 12))
    try:
        await db.save_settings({"backup_keep": 30})
        try:
            await backup.daily_backup()
            check("30 copies gardées : la place manque", False)
        except OSError:
            check("30 copies gardées : la place manque, aucune copie récente perdue", path(1).exists() and path(30).exists())
        await db.save_settings({"backup_keep": 3})
        check("3 copies gardées : la nouvelle passe", await backup.daily_backup() and path(0).exists())
        check("les plus récentes restent", sorted(p.name for p in backup.BACKUP_DIR.glob("*.db")) == sorted(path(n).name for n in (0, 1, 2)))
    finally:
        backup.shutil = shutil
        assert shutil.disk_usage is real
    print("Copie datée du futur (horloge fausse un jour)")
    for p in backup.BACKUP_DIR.glob("*.db"):
        p.unlink()
    path(-3650).write_bytes(b"x")
    await db.save_settings({"backup_keep": 1})
    made = [await backup.daily_backup(), await backup.daily_backup()]
    check("la copie du jour est gardée, et faite une seule fois", made == [True, False] and path(0).exists() and not path(-3650).exists(), made)

    print("Copie sur une clé USB ou un partage plein")

    class Full:
        """Emplacement qui ne contient que `room` copies."""
        def __init__(self, names, room):
            self.files, self.room, self.low = {n: 1 for n in names}, room, 99

        def __enter__(self):
            return self

        def __exit__(self, *a):
            pass

        def list(self):
            return dict(self.files)

        def write(self, name, chunks):
            if len(self.files) >= self.room:
                raise OSError("plein")
            self.files[name] = len(b"".join(chunks))

        def delete(self, name):
            del self.files[name]
            self.low = min(self.low, len(self.files))
    import threading
    stop = threading.Event()
    local = [path(0)]
    t = Full([path(n).name for n in range(1, 11)], 10)
    offsite.sync(t, local, 3, stop)
    check("les copies en trop partent d'abord", sorted(t.files) == sorted(path(n).name for n in (0, 1, 2)), t.files)
    t = Full([path(5).name, path(6).name], 1)
    try:
        offsite.sync(t, local, 1, stop)
        check("emplacement encore plein : erreur", False)
    except OSError:
        check("emplacement encore plein : la copie la plus récente reste", list(t.files) == [path(5).name], t.files)
    t = Full([path(-3650).name, path(1).name], 5)
    offsite.sync(t, local, 1, stop)
    check("copie datée du futur : retirée la première", list(t.files) == [path(0).name], t.files)


async def main():
    await db.connect()
    for test in (round_trip_tests, device_tests, merge_tests, validation_tests, rotation_tests):
        try:
            await test()
        except Exception as e:
            import traceback
            traceback.print_exc()
            check(f"{test.__name__} va au bout", False, repr(e))
    await db.close()


if __name__ == "__main__":
    asyncio.run(main())
    TMP.cleanup()
    print(f"\n{len(failures)} échec(s)" if failures else "\nTous les tests passent")
    sys.stdout.flush()
    os._exit(bool(failures))
