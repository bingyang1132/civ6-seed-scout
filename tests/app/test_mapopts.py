"""Advanced-setup map options: parsing (mapgen/mapopts.py), the per-script catalog read from configuration data,
request validation, command-line formatting, share codes / export files (backward compatibility), capture glue."""
import base64
import json
import os
import re
import sqlite3
import sys
import tempfile
import unittest

APP = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), "seedscout", "mapgen", "app")
ENGINE = os.path.dirname(APP)
sys.path.insert(0, APP)
sys.path.insert(0, ENGINE)
import engine  # noqa: E402
import favorites as fav  # noqa: E402
import mapopts  # noqa: E402
import validate  # noqa: E402

PCOLS = ("Key1", "Key2", "ParameterId", "Name", "Domain", "DefaultValue", "ConfigurationGroup", "ConfigurationId",
         "GroupId", "Visible", "SupportsSinglePlayer", "SortIndex")


TAG = {"StartPosition": "START_POSITION", "Resources": "RESOURCES", "WorldAge": "WORLD_AGE", "SeaLevel": "SEA_LEVEL"}


def row(key2, pid, cid, dom, default, sort, sp=1, key1="Map"):
    return (key1 if key2 else None, key2, pid, "LOC_MAP_%s_NAME" % TAG.get(dom, dom.upper()), dom, default, "Map", cid,
            "MapOptions", 1, sp, sort)


def make_config_db(path):
    db = sqlite3.connect(path)
    db.execute("create table Parameters (%s)" % ",".join(PCOLS))
    db.execute("create table DomainValues (Key1, Key2, Domain, Value, Name, SortIndex)")
    db.execute("create table ParameterDependencies (ParameterId, ConfigurationGroup, ConfigurationId, Operator, ConfigurationValue)")
    rows = [row(None, "StartPosition", "start", "StartPosition", 2, 240),
            row(None, "StartPosition", "start", "StartPosition", 1, 240, sp=0),           # multiplayer row: ignored
            row(None, "Resources", "resources", "Resources", 2, 230),
            row(None, "MapSize", "MAP_SIZE", "StandardMapSizes", "MAPSIZE_SMALL", 220),   # not an option
            row("Continents.lua", "WorldAge", "world_age", "WorldAge", 2, 230),
            row("Continents.lua", "SeaLevel", "sea_level", "SeaLevel", 2, 260),
            row("Shuffle.lua", "WorldAge", "world_age", "WorldAge", 2, 230)]
    db.executemany("insert into Parameters values (%s)" % ",".join("?" * len(PCOLS)), rows)
    dv = []
    for dom, names in (("WorldAge", ("NEW", "STANDARD", "OLD", "RANDOM")), ("SeaLevel", ("LOW", "STANDARD", "HIGH", "RANDOM")),
                       ("Resources", ("SPARSE", "STANDARD", "ABUNDANT", "RANDOM")),
                       ("StartPosition", ("BALANCED", "STANDARD", "LEGENDARY"))):
        pre = {"WorldAge": "WORLD_AGE", "SeaLevel": "SEA_LEVEL", "Resources": "RESOURCES", "StartPosition": "START_POSITION"}[dom]
        for i, n in enumerate(names, 1):
            dv.append((None, None, dom, i, "LOC_MAP_%s_%s_NAME" % (pre, n), i * 10))
    db.executemany("insert into DomainValues values (?,?,?,?,?,?)", dv)
    db.execute("insert into ParameterDependencies values ('WorldAge','Map','MAP_SCRIPT','NotEquals','Shuffle.lua')")
    db.commit()
    db.close()


class ParseTest(unittest.TestCase):
    def test_parse_and_format(self):
        self.assertEqual(mapopts.parse_map_options(None), {})
        self.assertEqual(mapopts.parse_map_options(""), {})
        self.assertEqual(mapopts.parse_map_options("sea_level=3, resources=1"), {"sea_level": 3, "resources": 1})
        self.assertEqual(mapopts.parse_map_options({"start": "3"}), {"start": 3})
        self.assertEqual(mapopts.format_map_options({"start": 3, "sea_level": 1}), "sea_level=1,start=3")
        for bad in ("sea_level", "sea level=3", "x=1.5", "x=abc", "x=1000", "a=1,a=2", "1x=2", {"x": True}, {"x": 1.0},
                    ",".join("k%d=1" % i for i in range(17))):
            with self.assertRaises(mapopts.OptionError, msg=bad):
                mapopts.parse_map_options(bad)

    def test_engine_arg(self):
        self.assertEqual(engine.map_options_arg({"start": 1, "resources": 3}), "resources=3,start=1")
        for bad in ({"a b": 1}, {"x": "1"}, {"x": True}, {"x": 5000}, {"x;calc": 1}):
            with self.assertRaises(engine.EngineError):
                engine.map_options_arg(bad)


class CatalogTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        d = self.tmp.name
        self.cdb = os.path.join(d, "DebugConfiguration.sqlite")
        make_config_db(self.cdb)
        self.hid = os.path.join(d, "HID")
        os.makedirs(os.path.join(self.hid, "Configs"))
        with open(os.path.join(self.hid, "Configs", "MapScripts.xml"), "w", encoding="utf-8") as f:
            f.write('<GameInfo><Parameters>'
                    '<Row Key1="Map" Key2="Rivers.lua" ParameterId="SeaLevel" Name="LOC_MAP_SEA_LEVEL_NAME" Domain="SeaLevel" '
                    'DefaultValue="2" ConfigurationGroup="Map" ConfigurationId="sea_level" GroupId="MapOptions" SortIndex="260"/>'
                    '<Row Key1="Map" Key2="Rivers.lua" ParameterId="Resources" Name="LOC_MAP_RESOURCES_NAME" Domain="Resources" '
                    'DefaultValue="3" ConfigurationGroup="Map" ConfigurationId="resources" GroupId="MapOptions" SortIndex="270"/>'
                    '</Parameters></GameInfo>')
        self.game = os.path.join(d, "game")        # a DLC pack's config XML adds rows for its own script
        os.makedirs(os.path.join(self.game, "DLC", "PackA", "Config"))
        with open(os.path.join(self.game, "DLC", "PackA", "Config", "PackA_StandardMaps.xml"), "w", encoding="utf-8") as f:
            f.write('<GameInfo><Parameters><Row Key1="Map" Key2="PackMap.lua" ParameterId="WorldAge" Name="LOC_MAP_WORLD_AGE_NAME" '
                    'Domain="WorldAge" DefaultValue="2" ConfigurationGroup="Map" ConfigurationId="world_age" GroupId="MapOptions" '
                    'SortIndex="230"/></Parameters></GameInfo>')

    def tearDown(self):
        self.tmp.cleanup()

    def ids(self, script, profile="hid"):
        return {o["id"]: o for o in mapopts.options_for(script, self.cdb, self.game, self.hid, profile)}

    def test_per_script(self):
        o = self.ids("XP2:Continents.lua")
        self.assertEqual(list(o), ["world_age", "sea_level", "resources", "start"])     # STANDARD_KEYS order
        self.assertEqual(o["start"]["default"], 2)                                        # single-player row
        self.assertEqual([v["zh"] for v in o["sea_level"]["values"]], ["低", "标准", "高", "随机"])
        self.assertEqual([v["random"] for v in o["sea_level"]["values"]], [False, False, False, True])
        self.assertEqual([v["value"] for v in o["start"]["values"]], [1, 2, 3])
        self.assertNotIn("MAP_SIZE", o)
        # ParameterDependencies MAP_SCRIPT NotEquals: the world-age row of Shuffle.lua is not offered
        self.assertEqual(list(self.ids("XP2:Shuffle.lua")), ["resources", "start"])
        # DLC config XML rows
        self.assertEqual(list(self.ids("XP2:PackMap.lua", "vanilla")), ["world_age", "resources", "start"])
        # HID MapScripts.xml rows (last row per parameter wins) only in the HID profile
        r = self.ids("MOD:Rivers.lua")
        self.assertEqual(list(r), ["sea_level", "resources", "start"])
        self.assertEqual(r["resources"]["default"], 3)
        self.assertEqual(list(self.ids("XP2:Rivers.lua", "vanilla")), ["resources", "start"])

    def test_options_not_offered_are_nil(self):
        """The engine gives the script no value for an option its setup screen does not have (Shuffle: world age)."""
        import session
        from unittest import mock
        with mock.patch.object(session, "_config_db", lambda: self.cdb), \
                mock.patch.object(session, "_mod_maps", lambda: os.path.join(self.hid, "Maps")), \
                mock.patch.object(session.env, "current", lambda: {"game_dir": self.game}):
            self.assertEqual(session.offered_options("MOD", "Shuffle.lua"), {"resources", "start"})
            self.assertEqual(session.offered_options("MOD", "Rivers.lua"), {"sea_level", "resources", "start"})
            self.assertEqual(session.offered_options("XP2", "Rivers.lua"), {"resources", "start"})

    def test_validate_and_describe(self):
        opts = mapopts.options_for("XP2:Continents.lua", self.cdb, self.game, self.hid, "hid")
        self.assertEqual(mapopts.validate(None, opts), {})
        self.assertEqual(mapopts.validate({"sea_level": 2, "resources": "3", "start": 1}, opts), {"resources": 3, "start": 1})
        for bad in ({"temperature": 1}, {"sea_level": 5}, {"sea_level": "x"}, {"sea_level": True}, "x", [1]):
            with self.assertRaises(mapopts.OptionError, msg=bad):
                mapopts.validate(bad, opts)
        self.assertEqual(mapopts.describe({"start": 3, "sea_level": 3}, opts), "海平面：高；启动位置：传奇")
        self.assertEqual(mapopts.describe({}), "")
        # without a catalog (report of a stored map): the standard names
        self.assertEqual(mapopts.describe({"resources": 3, "world_age": 4}), "世界纪元：随机；资源：丰富")
        self.assertEqual(mapopts.describe({"custom_x": 7}), "custom_x：7")


class ShareCodeOptionsTest(unittest.TestCase):
    SETUP = {"script": "MOD:Rivers.lua", "script_zh": "千河", "size": "MAPSIZE_SMALL", "size_zh": "小", "majors": 6,
             "city_states": 12, "human": "", "human_zh": "随机", "map_seed": 123456789, "game_seed": -42,
             "post_mods": "suk_oceans", "key_city_states": []}

    def item(self, **kw):
        return fav.clean_item({"note": "", "tags": [], "setup": dict(self.SETUP, **kw), "fingerprint": "882f492c55"})

    def test_default_code_unchanged(self):
        # an all-default map still gets exactly the SS1 code of version 0.3.0 (same keys, same order)
        d = {"s": "MOD:Rivers.lua", "z": "MAPSIZE_SMALL", "M": 6, "C": 12, "h": "", "m": 123456789, "g": -42,
             "p": "suk_oceans", "f": "882f492c55"}
        old = "SS1:" + base64.urlsafe_b64encode(json.dumps(d, separators=(",", ":")).encode()).decode().rstrip("=")
        self.assertEqual(fav.share_code(self.item()), old)
        self.assertEqual(fav.share_code(self.item(map_options={})), old)
        self.assertEqual(fav.parse_code(old)["setup"]["map_options"], {})        # old codes mean "defaults"

    def test_options_code(self):
        it = self.item(map_options={"sea_level": 3, "start": 1})
        code = fav.share_code(it)
        self.assertTrue(code.startswith("SS2:"))
        back = fav.parse_code(code)
        self.assertEqual(back["setup"]["map_options"], {"sea_level": 3, "start": 1})
        self.assertEqual(fav.dedupe_key(back["setup"]), fav.dedupe_key(it["setup"]))
        self.assertNotEqual(fav.dedupe_key(back["setup"]), fav.dedupe_key(self.item()["setup"]))

        def enc(prefix, d):
            return prefix + base64.urlsafe_b64encode(json.dumps(d).encode()).decode().rstrip("=")
        base = {"s": "MOD:Rivers.lua", "z": "MAPSIZE_SMALL", "M": 6, "C": 12, "h": "", "m": 1, "g": 2, "p": "none"}
        for bad in (enc("SS1:", dict(base, o={"sea_level": 3})),        # "o" only in SS2
                    enc("SS2:", base),                                   # SS2 without "o"
                    enc("SS2:", dict(base, o={"sea level": 3})), enc("SS2:", dict(base, o={"x": 1.5})),
                    enc("SS2:", dict(base, o={"x": 5000})), enc("SS2:", dict(base, o=[1])),
                    enc("SS2:", dict(base, o={"k%d" % i: 1 for i in range(17)})), enc("SS3:", dict(base, o={"x": 1}))):
            with self.assertRaises(fav.FavError, msg=bad[:60]):
                fav.parse_code(bad)

    def test_old_version_rejects_options_code(self):
        """What 0.3.0 (favorites.parse_code before options) does with a new code: the version check below is copied
        from it. SS1 codes pass, SS2 codes stop with an upgrade message (never a silent default-options map)."""
        def legacy_check(code):
            m = re.match(r"^SS(\d+):([A-Za-z0-9_\-]+)$", "".join(code.split()))
            if m.group(1) != "1":
                return "分享码版本 SS%s 不支持，请升级刷图器" % m.group(1)
            d = json.loads(base64.urlsafe_b64decode(m.group(2) + "=" * (-len(m.group(2)) % 4)))
            return "分享码内容错误" if set(d) - set("szMChmgpfkn") else "ok"
        self.assertEqual(legacy_check(fav.share_code(self.item())), "ok")
        self.assertEqual(legacy_check(fav.share_code(self.item(map_options={"resources": 3}))),
                         "分享码版本 SS2 不支持，请升级刷图器")

    def test_store_and_export(self):
        a, b = self.item(), self.item(map_options={"resources": 3})
        self.assertEqual(fav.export_doc([a], None)["version"], 1)           # readable by old versions
        doc = json.loads(json.dumps(fav.export_doc([a, b], None)))
        self.assertEqual(doc["version"], 2)                                  # old versions refuse it
        back = fav.parse_export(doc)
        self.assertEqual([x["setup"]["map_options"] for x in back], [{}, {"resources": 3}])
        merged, added, dup = fav.merge([a], back)
        self.assertEqual((len(added), dup), (1, 1))                          # options are part of the identity
        with self.assertRaises(fav.FavError):
            self.item(map_options={"x": 1.5})

    def test_item_from_run(self):
        meta = {"id": "20261211-010101-abcd", "spec": {"script": "MOD:Rivers.lua", "size": "MAPSIZE_SMALL", "majors": 6,
                "city_states": 12, "post_mods": "auto", "filter": {}, "map_options": {"sea_level": 3}}}
        it = fav.item_from_run(meta, {"tag": "m5_g6", "map_seed": 5, "game_seed": 6}, None)
        self.assertEqual(it["setup"]["map_options"], {"sea_level": 3})
        self.assertTrue(fav.share_code(it).startswith("SS2:"))


class CaptureGlueTest(unittest.TestCase):
    def test_session_cmd_with_options(self):
        with tempfile.TemporaryDirectory() as d:
            with open(os.path.join(d, "players.json"), "w") as f:
                f.write("{}")
            txt = ("python session.py --script MOD:Rivers.lua --size MAPSIZE_SMALL --seed 1 --game-seed 2 "
                   "--players x.json --map-options sea_level=3,start=1 --out out\\cap_x")
            args, info = validate.parse_session_cmd(txt, d)
            self.assertEqual(args[args.index("--map-options") + 1], "sea_level=3,start=1")
            with self.assertRaises(ValueError):
                validate.parse_session_cmd(txt.replace("sea_level=3", "sea_level=3&calc"), d)

    def test_collect_map_options(self):
        sys.path.insert(0, os.path.join(ENGINE, "capture"))
        import collect
        kv = {"MAPCFG.world_age": {"value": 2}, "MAPCFG.sea_level": {"value": 3}, "MAPCFG.start": {"value": 1},
              "MAPCFG.resources": {"value": None}, "MAPCFG.rainfall": {"value": True}}
        mo = collect.map_options_of({"kv": kv})
        self.assertEqual(mo, {"sea_level": 3, "start": 1})
        self.assertEqual(collect.format_map_options(mo), "sea_level=3,start=1")
        self.assertEqual(collect.MAP_OPTION_KEYS, mapopts.STANDARD_KEYS)
        self.assertEqual(collect.MAP_OPTION_DEFAULT, mapopts.STANDARD_DEFAULT)


if __name__ == "__main__":
    unittest.main()
