"""Map-script lists of the request form (gamedata.py): the HID profile lists HID's own maps plus the game's Gathering
Storm list (Fractal etc. run with HID's map utilities, spec MOD:<file>), with the game's Chinese names."""
import os
import sqlite3
import sys
import tempfile
import unittest

APP = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), "seedscout", "mapgen", "app")
ENGINE = os.path.dirname(APP)
sys.path.insert(0, APP)
sys.path.insert(0, ENGINE)
import gamedata  # noqa: E402
import mapopts  # noqa: E402


def _write(path, text=""):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        f.write(text)


class Fixture:
    """A fake HID folder, game folder, configuration DB and localization DB."""

    def __init__(self, root):
        self.hid = os.path.join(root, "HID")
        for f in ("Rivers.lua", "Great_Steppe.lua", "Tiny_Lakes.lua", "Continents.lua", "Splintered_Fractal.lua",
                  "Highlands_XP2.lua"):
            _write(os.path.join(self.hid, "Maps", f), "-- HID")
        _write(os.path.join(self.hid, "Maps", "Utility", "MapUtilities.lua"), "-- HID")
        _write(os.path.join(self.hid, "Configs", "MapScripts.xml"),
               '<GameInfo><Maps>'
               '<Row Domain="Maps:Expansion2Maps" File="Tiny_Lakes.lua" Name="LOC_MAP_TINY_LAKES_NAME" SortIndex="1"/>'
               '<Row Domain="Maps:Expansion2Maps" File="Rivers.lua" Name="LOC_MAP_RIVERS_NAME" SortIndex="1"/>'
               '<Row Domain="Maps:Expansion2Maps" File="Great_Steppe.lua" Name="LOC_MAP_GREAT_STEPPE_NAME" SortIndex="1"/>'
               '</Maps></GameInfo>')
        _write(os.path.join(self.hid, "Configs", "HD_Texts.sql"),
               'insert into LocalizedText (Language, Tag, Text) values\n'
               '("zh_Hans_CN", "LOC_MAP_TINY_LAKES_NAME", "星罗棋布"),\n'
               '("zh_Hans_CN", "LOC_MAP_RIVERS_NAME", "千河"),\n'
               '("zh_Hans_CN", "LOC_MAP_GREAT_STEPPE_NAME", "大草原"),\n'
               '("zh_Hans_CN", "LOC_MAP_HIGHLANDS_NAME", "高加索山地");\n')
        self.game = os.path.join(root, "game")
        for f in ("Continents.lua", "Fractal.lua", "Splintered_Fractal.lua", "Tilted_Axis.lua"):
            _write(os.path.join(self.game, "DLC", "Expansion2", "Maps", f), "-- XP2")
        for f in ("Continents.lua", "Fractal.lua"):
            _write(os.path.join(self.game, "Base", "Assets", "Maps", f), "-- base")
        _write(os.path.join(self.game, "DLC", "Byzantium_Gaul", "Maps", "Highlands_XP2.lua"), "-- pack")
        _write(os.path.join(self.game, "DLC", "Expansion2", "Data", "Expansion2_StandardMaps.xml"),
               '<GameInfo><Maps>'
               '<Row Domain="Maps:Expansion2Maps" File="Splintered_Fractal.lua" Name="LOC_MAP_SPLINTERED_FRACTAL_NAME" SortIndex="240"/>'
               '<Row Domain="Maps:Expansion2Maps" File="Tilted_Axis.lua" Name="LOC_MAP_TILTED_AXIS_NAME" SortIndex="250"/>'
               '</Maps></GameInfo>')
        _write(os.path.join(self.game, "DLC", "Byzantium_Gaul", "Data", "Byzantium_Gaul_Maps.xml"),
               '<GameInfo><Maps><Row Domain="Maps:Expansion2Maps" File="Highlands_XP2.lua" Name="LOC_MAP_HIGHLANDS_NAME" '
               'SortIndex="110"/></Maps></GameInfo>')
        _write(os.path.join(self.game, "DLC", "Expansion2", "Text", "Expansion2_ConfigText.xml"),
               '<GameData><LocalizedText>'
               '<Replace Tag="LOC_MAP_SPLINTERED_FRACTAL_NAME" Language="zh_Hans_CN"><Text>分裂碎片</Text></Replace>'
               '<Replace Tag="LOC_MAP_TILTED_AXIS_NAME" Language="zh_Hans_CN"><Text>倾斜轴线</Text></Replace>'
               '<Replace Tag="LOC_MAP_HIGHLANDS_NAME" Language="zh_Hans_CN"><Text>高地</Text></Replace>'
               '</LocalizedText></GameData>')
        self.cdb = os.path.join(root, "DebugConfiguration.sqlite")
        db = sqlite3.connect(self.cdb)
        db.execute("create table Maps (Domain, File, Name, SortIndex, WorldBuilderOnly, StaticMap)")
        db.executemany("insert into Maps values ('StandardMaps',?,?,?,0,0)", [
            ("Continents.lua", "LOC_MAP_CONTINENTS", 10), ("WorldBuilderMap.lua", "LOC_MAP_WORLDBUILDER_EMPTY", 15),
            ("Fractal.lua", "LOC_MAP_FRACTAL", 20), ("../../Assets/Maps/BalanceMaps/Mirror.lua", "LOC_MAP_MIRROR", 70)])
        db.execute("update Maps set WorldBuilderOnly=1 where File='WorldBuilderMap.lua'")
        db.commit()
        db.close()
        self.loc = os.path.join(root, "DebugLocalization.sqlite")
        db = sqlite3.connect(self.loc)
        db.execute("create table LocalizedText (Language, Tag, Text)")
        db.executemany("insert into LocalizedText values ('zh_Hans_CN',?,?)", [
            ("LOC_MAP_CONTINENTS", "大陆"), ("LOC_MAP_FRACTAL", "分形体"), ("LOC_MAP_MIRROR", "镜像")])
        db.commit()
        db.close()


class HidListTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.fx = Fixture(self.tmp.name)
        self.lst = gamedata.map_scripts(self.fx.hid, self.fx.loc, self.fx.game, self.fx.cdb)
        self.by = {e["file"]: e for e in self.lst}

    def tearDown(self):
        self.tmp.cleanup()

    def test_fractal_listed(self):
        e = self.by["Fractal.lua"]
        self.assertEqual(e["script"], "MOD:Fractal.lua")      # the game's script with HID's map utilities
        self.assertEqual(e["zh"], "分形体")                     # the setup screen's text (LOC_MAP_FRACTAL)
        self.assertTrue(e["supported"])
        self.assertEqual(e["group"], "game")
        self.assertFalse(e["hid_own"])
        self.assertFalse(e["hid_version"])

    def test_splintered_fractal_name(self):
        e = self.by["Splintered_Fractal.lua"]
        self.assertEqual(e["script"], "MOD:Splintered_Fractal.lua")
        self.assertEqual(e["zh"], "分裂碎片")
        self.assertTrue(e["hid_version"])
        self.assertNotEqual(self.by["Fractal.lua"]["zh"], e["zh"])
        # the same file has the same name in both profiles
        van = {v["file"]: v for v in gamedata.vanilla_map_scripts(self.fx.game, self.fx.cdb, self.fx.loc)}
        self.assertEqual(van["Splintered_Fractal.lua"]["zh"], "分裂碎片")
        self.assertEqual(van["Fractal.lua"]["zh"], "分形体")
        self.assertEqual(gamedata.XP2_ZH["Splintered_Fractal.lua"], gamedata.VANILLA_ZH["Splintered_Fractal.lua"])

    def test_hid_texts_rename_game_rows(self):
        self.assertEqual(self.by["Highlands_XP2.lua"]["zh"], "高加索山地")   # HD_Texts.sql overrides the DLC text
        self.assertEqual(self.by["Highlands_XP2.lua"]["script"], "MOD:Highlands_XP2.lua")

    def test_full_list_and_order(self):
        files = [e["file"] for e in self.lst]
        self.assertEqual(files[:2], ["Rivers.lua", "Great_Steppe.lua"])
        self.assertEqual(files, ["Rivers.lua", "Great_Steppe.lua", "Tiny_Lakes.lua",                     # HID's own
                                 "Continents.lua", "Fractal.lua", "Highlands_XP2.lua", "Splintered_Fractal.lua",
                                 "Tilted_Axis.lua",                                                    # setup-screen order
                                 "Mirror.lua"])                                                        # unsupported last
        self.assertEqual(len(files), len(set(files)))
        self.assertTrue(all(e["script"] == "MOD:" + e["file"] for e in self.lst))
        self.assertEqual([e["file"] for e in self.lst if not e["supported"]], ["Mirror.lua"])
        self.assertTrue(self.by["Mirror.lua"]["reason"])
        self.assertEqual({e["group"] for e in self.lst[:3]}, {"hid"})
        self.assertNotIn("WorldBuilderMap.lua", files)

    def test_without_game_dir_lists_hid_folder_only(self):
        lst = gamedata.map_scripts(self.fx.hid, self.fx.loc)
        self.assertEqual(sorted(e["file"] for e in lst), ["Continents.lua", "Great_Steppe.lua", "Highlands_XP2.lua",
                                                          "Rivers.lua", "Splintered_Fractal.lua", "Tiny_Lakes.lua"])
        self.assertEqual([e["file"] for e in lst][:2], ["Rivers.lua", "Great_Steppe.lua"])
        self.assertEqual({e["zh"] for e in lst if e["file"] == "Splintered_Fractal.lua"}, {"分裂碎片"})
        self.assertEqual(gamedata.map_scripts("", self.fx.loc, self.fx.game, self.fx.cdb), [])

    def test_map_options_for_new_entries(self):
        cdb = self.fx.cdb
        db = sqlite3.connect(cdb)
        db.execute("create table Parameters (Key1, Key2, ParameterId, Name, Domain, DefaultValue, ConfigurationGroup, "
                   "ConfigurationId, GroupId, Visible, SupportsSinglePlayer, SortIndex)")
        db.execute("create table DomainValues (Key1, Key2, Domain, Value, Name, SortIndex)")
        db.execute("create table ParameterDependencies (ParameterId, ConfigurationGroup, ConfigurationId, Operator, ConfigurationValue)")
        db.executemany("insert into Parameters values (?,?,?,?,?,?,?,?,?,?,?,?)", [
            (None, None, "Resources", "LOC_MAP_RESOURCES_NAME", "Resources", 2, "Map", "resources", "MapOptions", 1, 1, 270),
            ("Map", "Fractal.lua", "SeaLevel", "LOC_MAP_SEA_LEVEL_NAME", "SeaLevel", 2, "Map", "sea_level", "MapOptions", 1, 1, 260)])
        db.executemany("insert into DomainValues values (NULL,NULL,?,?,?,?)", [
            ("Resources", i, "LOC_MAP_RESOURCES_%s_NAME" % n, i) for i, n in enumerate(("SPARSE", "STANDARD", "ABUNDANT"), 1)] + [
            ("SeaLevel", i, "LOC_MAP_SEA_LEVEL_%s_NAME" % n, i) for i, n in enumerate(("LOW", "STANDARD", "HIGH"), 1)])
        db.commit()
        db.close()
        srcs = mapopts.load_sources(cdb, self.fx.game, self.fx.hid, "hid")
        ids = [o["id"] for o in mapopts.options_for(self.by["Fractal.lua"]["script"], sources=srcs)]
        self.assertEqual(ids, ["sea_level", "resources"])
        self.assertEqual([o["id"] for o in mapopts.options_for("MOD:Tilted_Axis.lua", sources=srcs)], ["resources"])


class SpecTest(unittest.TestCase):
    def test_find_script_mod_falls_back_to_game_files(self):
        try:
            import session
        except Exception as e:  # noqa: BLE001  (engine natives not importable here)
            self.skipTest("session.py not importable: %s" % e)
        with tempfile.TemporaryDirectory() as root:
            fx = Fixture(root)
            hid_maps = os.path.join(fx.hid, "Maps")
            xp2 = os.path.join(fx.game, "DLC", "Expansion2", "Maps")
            base = os.path.join(fx.game, "Base", "Assets", "Maps")
            dirs = [hid_maps, os.path.join(hid_maps, "Utility"), xp2, os.path.join(xp2, "Utility"), base,
                    os.path.join(base, "Utility")]
            self.assertEqual(session.find_script("MOD", "Fractal.lua", dirs), os.path.join(xp2, "Fractal.lua"))
            self.assertEqual(session.find_script("MOD", "Continents.lua", dirs), os.path.join(hid_maps, "Continents.lua"))
            orig = session.dlc_script_dirs
            session.dlc_script_dirs = lambda: [os.path.join(fx.game, "DLC", "Byzantium_Gaul", "Maps")]
            try:
                self.assertEqual(session.find_script("MOD", "Highlands_XP2.lua", dirs[2:]),
                                 os.path.join(fx.game, "DLC", "Byzantium_Gaul", "Maps", "Highlands_XP2.lua"))
                with self.assertRaises(FileNotFoundError):
                    session.find_script("MOD", "Nothing.lua", dirs)
            finally:
                session.dlc_script_dirs = orig

    def test_collect_spec_of_game_script_with_hid(self):
        sys.path.insert(0, os.path.join(ENGINE, "capture"))
        import collect
        self.assertEqual(collect.script_spec("Fractal.lua", True), "MOD:Fractal.lua")
        self.assertEqual(collect.script_spec("Fractal.lua", False), "XP2:Fractal.lua")
        self.assertEqual(collect.script_spec("Rivers.lua", False), "XP2:Rivers.lua")


if __name__ == "__main__":
    unittest.main()
