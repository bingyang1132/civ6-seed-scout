"""mapfp.py: map fingerprint (scripts + data), its states, unknown HID gameplay scripts, storage and comparison."""
import base64
import json
import os
import sqlite3
import sys
import tempfile
import time
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
for _p in (os.path.dirname(HERE), os.path.join(HERE, "..", "..", "seedscout", "mapgen", "app")):
    if os.path.isfile(os.path.join(_p, "mapfp.py")):
        sys.path.insert(0, os.path.abspath(_p))
        break

import paths  # noqa: E402,F401
import detect  # noqa: E402
import engine as engine_mod  # noqa: E402
import favorites as fav  # noqa: E402
import mapfp  # noqa: E402

SUK = {"key": "suk_oceans", "guid": "4922ba47-61e1-4b15-9281-db996b14522d", "workshop_id": "2542898147",
       "scripts": ["Lua/Suk_OceansMapGen.lua"], "includes": ["Lua"],
       "hid_before": ["ModSupport/SukOceans/HD_SkipSukMapGen.lua"]}
SUK_OLD = {k: v for k, v in SUK.items() if k != "hid_before"}
SKIP = """-- Suk_Kelp_Spawned in a comment
local FLAG = "Suk_Kelp_Spawned";
local function done() return Game:GetProperty(FLAG) end
if not done() then Game:SetProperty(FLAG, true); end
"""
# sets map content only inside a handler of an event of a running game
LATER = """include("Common")
function OnCityBuilt(a) if a then for i = 1, 3 do ResourceBuilder.SetResourceType(a, i, 1) end end end
GameEvents.CityBuilt.Add(OnCityBuilt)
Events.TurnBegin.Add(function() TerrainBuilder.SetFeatureType(1, 2) end)
Init()
"""


def write(p, text, t=None):
    os.makedirs(os.path.dirname(p), exist_ok=True)
    with open(p, "wb") as f:
        f.write(text if isinstance(text, bytes) else text.encode("utf-8"))
    if t:
        os.utime(p, (t, t))


def make_db(p, extra=()):
    os.makedirs(os.path.dirname(p), exist_ok=True)
    con = sqlite3.connect(p)
    con.executescript("""create table Features (FeatureType text primary key, Name text, Lake boolean, Tiles int);
        create table Feature_ValidTerrains (FeatureType text, TerrainType text);
        create table GlobalParameters (Name text primary key, Value text);
        insert into Features values ('FEATURE_A', 'LOC_A', 0, 1), ('FEATURE_B', 'LOC_B', 0, 1);
        insert into Feature_ValidTerrains values ('FEATURE_A', 'T1'), ('FEATURE_B', 'T2');
        insert into GlobalParameters values ('LAKE_PLOT_RANDOM', '25'), ('COMBAT_X', '1');""")
    for q in extra:
        con.execute(q)
    con.commit()
    con.close()
    return p


class Tree(unittest.TestCase):
    """A small game + Mods + Workshop tree."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        mapfp._CACHE.clear()
        r = self.tmp.name
        self.game, self.mods, self.ws = (os.path.join(r, x) for x in ("game", "Mods", "ws"))
        self.hid = os.path.join(self.mods, "Civ6HarmonyInDiversity")
        self.db = make_db(os.path.join(r, "db", "g.sqlite"))
        write(os.path.join(self.game, "DLC", "Expansion2", "Maps", "Fractal.lua"), "x = 1\n")
        write(os.path.join(self.game, "DLC", "Expansion2", "Maps", "Utility", "MapEnums.Lua"), "e = 1\n")
        write(os.path.join(self.game, "Base", "Assets", "Maps", "Fractal.lua"), "old = 1\n")
        write(os.path.join(self.hid, "Maps", "Rivers.lua"), "-- 河\r\nx = 2\r\n")
        write(os.path.join(self.hid, "Maps", "Utility", "MapEnums.lua"), "e = 2\n")
        write(os.path.join(self.ws, "2542898147", "Lua", "Suk_OceansMapGen.lua"), 'include("Suk_Kelp")\n')
        write(os.path.join(self.ws, "2542898147", "Lua", "Suk_Kelp.lua"), "k = 1\n")
        write(os.path.join(self.ws, "2542898147", "Lua", "Suk_UI.lua"), "ui = 1\n")
        self.modinfo()

    def modinfo(self, scripts=(), data=()):
        write(os.path.join(self.hid, "DL.modinfo"), "<Mod id='x' version='2.2'><InGameActions><UpdateDatabase>%s"
              "</UpdateDatabase><AddGameplayScripts criteria='C'>%s</AddGameplayScripts></InGameActions></Mod>" % (
                  "".join("<File>%s</File>" % f for f in data), "".join("<File>%s</File>" % f for f in scripts)))

    def check(self, reg=(SUK,), db_time=None, enabled=None, kn=None, profile="hid"):
        return mapfp.check(profile, self.game, self.hid if profile == "hid" else "", self.mods, self.ws, self.db,
                           list(reg), enabled, db_time, kn)

    def known(self):
        c = self.check()
        return {"maps": {"hid": {c["maps"]: "x"}}, "post": {k: {v: "x"} for k, v in c["post"].items()}}


class ScriptsTest(Tree):
    def test_effective_files(self):
        self.assertEqual(sorted(mapfp.map_files("hid", self.game, self.hid)),
                         ["game/fractal.lua", "maps/rivers.lua", "maps/utility/mapenums.lua"])
        f = mapfp.map_files("vanilla", self.game, self.hid)
        self.assertEqual(sorted(f), ["game/fractal.lua", "game/mapenums.lua"])
        self.assertIn("Expansion2", f["game/fractal.lua"])
        # the mod's own includes count, its other files do not; HID's script only when this HID has it
        root = os.path.join(self.ws, "2542898147")
        self.assertEqual(sorted(mapfp.post_files(SUK, root, self.hid)), ["suk_kelp.lua", "suk_oceansmapgen.lua"])

    def test_line_ends_and_bom_do_not_matter(self):
        a = self.check()["id"]
        write(os.path.join(self.hid, "Maps", "Rivers.lua"), b"\xef\xbb\xbf" + "-- 河\nx = 2".encode("utf-8"))
        self.assertEqual(self.check()["id"], a)
        write(os.path.join(self.hid, "Maps", "Rivers.lua"), "-- 河\nx = 3\n")
        b = self.check()["id"]
        self.assertEqual(mapfp.compare(a, b), {"scripts": True, "data": False})

    def test_same_content_in_another_folder(self):
        a = self.check()
        os.rename(self.hid, os.path.join(self.ws, "3428416013"))
        self.hid = os.path.join(self.ws, "3428416013")
        self.assertEqual(self.check()["id"], a["id"])

    def test_only_the_scripts_that_ran_count(self):
        c = self.check()
        self.assertNotEqual(mapfp.combine(c, []), mapfp.combine(c, ["suk_oceans"]))
        self.assertEqual(c["id"], mapfp.combine(c, ["suk_oceans"]))
        self.assertEqual(self.check(enabled=set())["id"], mapfp.combine(c, []))
        self.assertIsNone(mapfp.combine({"maps": None, "data": "00000000"}, []))
        self.assertIsNone(mapfp.combine(None, []))


class DataTest(Tree):
    def digest(self, *extra):
        with tempfile.TemporaryDirectory() as d:
            return mapfp.data_digest(make_db(os.path.join(d, "g.sqlite"), extra))

    def test_only_map_data_counts(self):
        a = self.digest()
        self.assertRegex(a, "^[0-9a-f]{8}$")
        self.assertEqual(a, self.digest("update Features set Name = 'other'"))
        self.assertEqual(a, self.digest("update GlobalParameters set Value = 9 where Name = 'COMBAT_X'"))
        self.assertEqual(a, self.digest("create table Buildings (B text)"))
        # link tables: the order of rows is not a difference
        self.assertEqual(a, self.digest("delete from Feature_ValidTerrains where FeatureType = 'FEATURE_A'",
                                        "insert into Feature_ValidTerrains values ('FEATURE_A', 'T1')"))
        for q in ("update Features set Tiles = 2 where FeatureType = 'FEATURE_B'",
                  "update GlobalParameters set Value = 30 where Name = 'LAKE_PLOT_RANDOM'",
                  "insert into Feature_ValidTerrains values ('FEATURE_A', 'T9')"):
            self.assertNotEqual(a, self.digest(q), q)

    def test_unreadable(self):
        self.assertIsNone(mapfp.data_digest(os.path.join(self.tmp.name, "none.sqlite")))
        self.assertIsNone(mapfp.data_digest(None))

    def test_table_names_cover_the_map_scripts(self):
        """Every GameInfo table the installed map Lua names is in DATA (skipped without a game)."""
        import re
        e = mapfp.engine_env.Env()
        if not e.get("game_dir"):
            self.skipTest("no game on this machine")
        files = dict(mapfp.map_files("hid", e.get("game_dir"), e.hid_dir()))
        used = {t for p in files.values() for t in re.findall(r"\bGameInfo\s*\.\s*(\w+)", mapfp._read_code(p))}
        self.assertEqual(sorted(used - set(mapfp.TABLES)), [])


class StateTest(Tree):
    def test_verified_and_unverified(self):
        kn = self.known()
        c = self.check(kn=kn)
        self.assertEqual((c["state"], c["verified"], c["warnings"]), ("verified", True, []))
        c = self.check(kn={"maps": {}, "post": {}})
        self.assertEqual((c["state"], c["warnings"]), ("unverified", []))       # calm: no reminder
        self.assertTrue(c["text"].startswith("未验证"))
        # another build of a post-pass mod is not verified either, unless it does not take part
        write(os.path.join(self.ws, "2542898147", "Lua", "Suk_Kelp.lua"), "k = 2\n")
        self.assertEqual(self.check(kn=kn)["state"], "unverified")
        self.assertEqual(self.check(kn=kn, enabled=set())["state"], "verified")

    def test_other_data_is_still_verified(self):
        kn = self.known()
        make_db(os.path.join(self.tmp.name, "db2", "g.sqlite"), ["update Features set Tiles = 3"])
        a, self.db = self.check()["id"], os.path.join(self.tmp.name, "db2", "g.sqlite")
        c = self.check(kn=kn)
        self.assertEqual(c["state"], "verified")
        self.assertEqual(mapfp.compare(a, c["id"]), {"scripts": False, "data": True})

    def test_stale(self):
        kn, now = self.known(), time.time()
        self.assertEqual(self.check(kn=kn, db_time=now + 10)["state"], "verified")
        c = self.check(kn=kn, db_time=now - 7200)
        self.assertEqual((c["state"], c["verified"], len(c["warnings"])), ("stale", True, 1))
        self.assertIn("开一局", c["warnings"][0])
        self.assertIn("Rivers.lua", c["newer"])
        self.assertNotIn("Fractal.lua", c["newer"])         # the game's own files do not change with a mod
        self.assertEqual(self.check(kn=kn, db_time=None)["state"], "verified")     # DB set by hand

    def test_stale_data_files(self):
        self.modinfo(data=["a.sql", "b.sql"])
        write(os.path.join(self.hid, "a.sql"), "update Buildings set Cost = 1;")
        write(os.path.join(self.hid, "b.sql"), "UPDATE Features SET Tiles = 1;")
        self.assertEqual([os.path.basename(p) for p in mapfp.newer_files({}, self.hid, "hid", time.time() - 7200)], ["b.sql"])

    def test_no_scripts(self):
        c = mapfp.check("hid", "", "", self.mods, self.ws, self.db, [SUK], None, None)
        self.assertEqual((c["state"], c["id"], c["warnings"]), ("unknown", None, []))


class UnknownScriptTest(Tree):
    F = "ModSupport/SukOceans/HD_SkipSukMapGen.lua"

    def found(self, text, reg=(SUK_OLD,)):
        write(os.path.join(self.hid, self.F), text)
        self.modinfo(scripts=[self.F])
        return self.check(reg=reg)

    def test_flag_script(self):
        c = self.found(SKIP)
        self.assertEqual(c["unregistered"], [self.F])
        self.assertIn("HD_SkipSukMapGen.lua", c["warnings"][-1])
        c = self.found(SKIP, reg=(SUK,))                    # registered: silent, and part of the fingerprint
        self.assertEqual((c["unregistered"], c["warnings"]), ([], []))
        self.assertNotEqual(c["post"], self.check(reg=(SUK_OLD,))["post"])

    def test_map_changes_at_start_only(self):
        for text in (LATER, "-- TerrainBuilder.SetFeatureType(1, 2)\nprint('TerrainBuilder.SetFeatureType(1)')\n",
                     "function f() TerrainBuilder.SetTerrainType(1, 2) end\nEvents.UnitMoved.Add(f)\n",
                     "if a then b() elseif c then d() end\nrepeat x() until y\nlocal function g() ImprovementBuilder.SetImprovementType(1) end\n"):
            self.assertEqual(self.found(text)["unregistered"], [], text)
        for text in ("TerrainBuilder.SetFeatureType(1, 2)\n",
                     "local function a() ResourceBuilder.SetResourceType(1, 2, 1) end\nfunction b() a() end\nb()\n",
                     "function M.go() TerrainBuilder.SetTerrainType(1, 2) end\nLuaEvents.NewGameInitialized.Add(M.go)\n",
                     "LuaEvents.NewGameInitialized.Add(function() for i = 1, 2 do TerrainBuilder.SetFeatureType(i, 1) end end)\n"):
            self.assertEqual(self.found(text)["unregistered"], [self.F], text)

    def test_missing_files_and_modinfo(self):
        self.modinfo(scripts=["gone.lua"])
        self.assertEqual(self.check()["unregistered"], [])
        write(os.path.join(self.hid, "DL.modinfo"), "<broken")
        self.assertEqual(self.check()["unregistered"], [])

    def test_installed_hid_raises_no_alarm(self):
        e = mapfp.engine_env.Env()
        reg = detect.load_postpass_registry(paths.default_engine_dir())["supported"]
        if not e.hid_dir():
            self.skipTest("no HID on this machine")
        self.assertTrue(all(r.get("scripts") for r in reg), reg)
        self.assertEqual(mapfp.unregistered(e.hid_dir(), reg), [])


class StoreTest(unittest.TestCase):
    SETUP = {"script": "MOD:Rivers.lua", "size": "MAPSIZE_SMALL", "majors": 6, "city_states": 9, "human": "",
             "map_seed": 1, "game_seed": 2, "post_mods": "suk_oceans"}
    FP = "0bcd6ce5-1645a9df"

    def item(self, **kw):
        return fav.clean_item(dict({"note": "图", "tags": [], "setup": self.SETUP, "fingerprint": "882f492c55"}, **kw))

    def test_code_with_fingerprint(self):
        old, new = fav.share_code(self.item()), fav.share_code(self.item(map_fp=self.FP))
        self.assertIsNone(fav.parse_code(old)["map_fp"])
        it = fav.parse_code(new)
        self.assertEqual((it["map_fp"], it["fingerprint"]), (self.FP, "882f492c55"))
        self.assertTrue(new.startswith("SS1:"))
        # an older version: plain json.loads + the closed key list; it must see what the old code holds
        b = lambda c: json.loads(base64.urlsafe_b64decode(c[4:] + "=" * (-len(c[4:]) % 4)))   # noqa: E731
        self.assertEqual(b(new), b(old))
        # without a DB fingerprint there is nothing to put it next to
        self.assertIsNone(fav.parse_code(fav.share_code(self.item(map_fp=self.FP, fingerprint=None)))["map_fp"])

    def test_other_shapes_are_kept_but_not_compared(self):
        it = fav.parse_code(fav.share_code(self.item(map_fp="v2:abcdef")))
        self.assertEqual(it["map_fp"], "v2:abcdef")
        self.assertIsNone(mapfp.compare(it["map_fp"], self.FP))
        for bad in (5, "x" * 41, "<b>", ["a"]):
            self.assertIsNone(self.item(map_fp=bad)["map_fp"])

    def test_export_import(self):
        doc = json.loads(json.dumps(fav.export_doc([self.item(map_fp=self.FP), self.item()], "882f492c55")))
        self.assertEqual(doc["version"], 1)
        self.assertEqual([i["map_fp"] for i in fav.parse_export(doc)], [self.FP, None])
        for i in doc["items"]:
            i.pop("map_fp")             # a file written by an older version
        self.assertEqual([i["map_fp"] for i in fav.parse_export(doc)], [None, None])

    def test_difference_text(self):
        t = mapfp.difference_text
        self.assertEqual(t(None), "")
        self.assertEqual(t(mapfp.compare(self.FP, self.FP)), "")
        self.assertIn("地图脚本不同", t(mapfp.compare(self.FP, "00000000-1645a9df")))
        self.assertIn("游戏数据不同", t(mapfp.compare(self.FP, "0bcd6ce5-00000000")))
        self.assertIn("都不同", t(mapfp.compare(self.FP, "00000000-00000000")))

    def test_run_metadata(self):
        comp = {"profile": "hid", "maps": "e2f80085", "post": {"suk_oceans": "55aa509b"}, "data": "1645a9df",
                "state": "unverified"}
        fp, note = engine_mod.map_fp_of({"spec": {"map_fp": comp}}, ["suk_oceans"])
        self.assertEqual(fp, mapfp.combine(comp, ["suk_oceans"]))
        self.assertIn("还没有和游戏对比过", note)
        self.assertEqual(engine_mod.map_fp_of({"spec": {}}, ["suk_oceans"]), ("", ""))      # older run
        self.assertEqual(engine_mod.map_fp_of({"spec": {"map_fp": comp}}, None), ("", ""))


if __name__ == "__main__":
    unittest.main()
