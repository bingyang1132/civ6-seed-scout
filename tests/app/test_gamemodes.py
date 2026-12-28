"""Game modes that change the map (mapgen/gamemodes.py; vanilla profile only): registry, parsing, detection in a
gameplay DB, applying / removing a mode's rows on a DB copy, refusals (HD, missing DLC data), request validation,
command-line formatting, share codes / export files (backward compatibility), capture glue."""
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
import gamemodes  # noqa: E402
import server  # noqa: E402
import validate  # noqa: E402

APOC_XML = """<?xml version="1.0" encoding="utf-8"?>
<GameData>
  <Types><Row Type="CAPABILITY_MEGADISASTERS" Kind="KIND_CAPABILITY"/><Row Type="MODIFIER_X" Kind="KIND_MODIFIER"/></Types>
  <GameCapabilities><Row GameCapability="CAPABILITY_MEGADISASTERS"/></GameCapabilities>
  <Modifiers><Row ModifierId="X"/></Modifiers>
</GameData>"""
APOC_FEAT_XML = """<?xml version="1.0" encoding="utf-8"?>
<GameData>
  <Types><Row Type="FEATURE_COMET_LAKE" Kind="KIND_FEATURE"/></Types>
  <Features><Row FeatureType="FEATURE_COMET_LAKE" Name="LOC_FEATURE_COMET_LAKE_NAME" Impassable="false"/></Features>
</GameData>"""
SS_CAP_XML = """<?xml version="1.0" encoding="utf-8"?>
<GameData><GameCapabilities><Row GameCapability="CAPABILITY_SECRETSOCIETIES"/></GameCapabilities></GameData>"""
SS_XML = """<?xml version="1.0" encoding="utf-8"?>
<GameData>
  <Types><Row Type="RESOURCE_LEY_LINE" Kind="KIND_RESOURCE"/></Types>
  <Resources><Row ResourceType="RESOURCE_LEY_LINE" Name="LOC_RESOURCE_LEY_LINE_NAME" ResourceClassType="RESOURCECLASS_LEY_LINE" Frequency="10"/></Resources>
  <Resource_ValidTerrains><Row ResourceType="RESOURCE_LEY_LINE" TerrainType="TERRAIN_DESERT"/>
    <Row ResourceType="RESOURCE_LEY_LINE" TerrainType="TERRAIN_PLAINS"/></Resource_ValidTerrains>
  <GlobalParameters><Update><Where Name="MAX_GOVERNOR_APPOINTMENTS"/><Set Value="9"/></Update></GlobalParameters>
</GameData>"""


def make_game_dir(root, apocalypse=True, secret_societies=True):
    files = {}
    if apocalypse:
        files["DLC/GranColombia_Maya/Data/GranColombia_Maya_GameCapabilities.xml"] = APOC_XML
        files["DLC/GranColombia_Maya/Data/GranColombia_Maya_Features_MODE.xml"] = APOC_FEAT_XML
    if secret_societies:
        files["DLC/Ethiopia/Data/Ethiopia_GameCapabilities.xml"] = SS_CAP_XML
        files["DLC/Ethiopia/Data/Ethiopia_SecretSocieties_MODE.xml"] = SS_XML
    for rel, txt in files.items():
        p = os.path.join(root, *rel.split("/"))
        os.makedirs(os.path.dirname(p), exist_ok=True)
        with open(p, "w", encoding="utf-8") as f:
            f.write(txt)
    return root


def make_db(path, rows=()):
    db = sqlite3.connect(path)
    db.execute("create table Types (Type text primary key, Kind text, Hash int)")
    db.execute("create table GameCapabilities (GameCapability text primary key)")
    db.execute("create table Resources (ResourceType text primary key, Name text, ResourceClassType text, "
               "Frequency int default 0)")
    db.execute("create table Resource_ValidTerrains (ResourceType text, TerrainType text, primary key (ResourceType, TerrainType))")
    db.execute("create table Features (FeatureType text primary key, Name text, Impassable boolean default 0)")
    db.execute("insert into Types values ('RESOURCE_WHEAT', 'KIND_RESOURCE', 1)")
    db.execute("insert into Resources values ('RESOURCE_WHEAT', 'LOC_W', 'RESOURCECLASS_BONUS', 20)")
    for sql in rows:
        db.execute(sql)
    db.commit()
    return db


class RegistryTest(unittest.TestCase):
    def test_registry(self):
        keys = [m["key"] for m in gamemodes.MODES]
        self.assertEqual(len(keys), len(set(keys)))
        self.assertEqual(len({m["config_id"] for m in gamemodes.MODES}), len(keys))
        self.assertEqual([m["key"] for m in gamemodes.map_modes("vanilla")], ["apocalypse", "secret_societies"])
        self.assertEqual(gamemodes.map_modes("hid"), [])                       # HD offers no game mode
        self.assertTrue(all(m["verified"] for m in gamemodes.map_modes("vanilla")))       # game of 2026-12-27
        self.assertEqual(gamemodes.label(gamemodes.get("apocalypse")), "天启模式（末日）")
        self.assertEqual(len(gamemodes.other_modes("vanilla")), 6)
        for m in gamemodes.MODES:
            self.assertTrue(gamemodes.KEY_RX.match(m["key"]))
            self.assertTrue(m["affects_map"] == bool(m["files"]), m["key"])

    def test_parse_and_describe(self):
        for empty in (None, "", "none", [], ()):
            self.assertEqual(gamemodes.parse(empty), [])
        self.assertEqual(gamemodes.parse("secret_societies,apocalypse"), ["apocalypse", "secret_societies"])
        self.assertEqual(gamemodes.parse(["secret_societies", "secret_societies"]), ["secret_societies"])
        self.assertEqual(gamemodes.parse(" apocalypse "), ["apocalypse"])
        for bad in ("apoc", "monopolies", "APOCALYPSE", "apocalypse;x", [1], ["../x"]):
            with self.assertRaises(gamemodes.ModeError, msg=bad):
                gamemodes.parse(bad)
        self.assertEqual(gamemodes.format_modes(["secret_societies", "apocalypse"]), "apocalypse,secret_societies")
        self.assertEqual(gamemodes.describe(["apocalypse", "secret_societies"]), "天启模式、秘密结社模式")
        self.assertEqual(gamemodes.describe([]), "")

    def test_from_config(self):
        params = {"Game.GAMEMODE_APOCALYPSE": {"type": "boolean", "value": True},
                  "Game.GAMEMODE_MONOPOLIES": {"value": True}, "Game.GAMEMODE_HEROES": {"value": False},
                  "Game.GAMEMODE_MILITARY": {"value": True}, "Game.Other": {"value": True}}
        self.assertEqual(gamemodes.from_config(params), (["apocalypse"], ["apocalypse", "monopolies"], ["GAMEMODE_MILITARY"]))
        self.assertEqual(gamemodes.from_config({}), ([], [], []))


class DatabaseTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.game = make_game_dir(os.path.join(self.tmp.name, "game"))
        self.nogame = os.path.join(self.tmp.name, "nogame")
        os.makedirs(self.nogame)

    def tearDown(self):
        self.tmp.cleanup()

    def test_detect(self):
        p = os.path.join(self.tmp.name, "g.sqlite")
        make_db(p, ["insert into Resources values ('RESOURCE_LEY_LINE', 'L', 'RESOURCECLASS_LEY_LINE', 10)",
                    "insert into GameCapabilities values ('CAPABILITY_HEROES')"]).close()
        d = gamemodes.detect(p)
        self.assertTrue(d["secret_societies"] and d["heroes"])
        self.assertFalse(d["apocalypse"])
        self.assertEqual(gamemodes.in_db(p), ["secret_societies"])
        self.assertEqual(gamemodes.detect(os.path.join(self.tmp.name, "missing.sqlite")), {})
        c = gamemodes.catalog("vanilla", p, self.game)
        self.assertEqual([o["key"] for o in c["offered"]], ["apocalypse", "secret_societies"])
        self.assertEqual(c["default"], ["secret_societies"])
        self.assertEqual(c["in_db"], ["secret_societies", "heroes"])
        self.assertEqual(gamemodes.catalog("hid", p, self.game)["offered"], [])
        # no DLC files: a mode the DB already holds stays available, the other one is not
        c = gamemodes.catalog("vanilla", p, self.nogame)
        self.assertEqual([(o["key"], o["available"]) for o in c["offered"]], [("apocalypse", False), ("secret_societies", True)])
        self.assertIn("大哥伦比亚与玛雅", c["offered"][0]["problem"])

    def test_apply_on_and_off(self):
        con = make_db(":memory:")
        before = list(con.execute("select * from Resources order by rowid"))
        rep = gamemodes.apply_con(con, ["apocalypse", "secret_societies"], "vanilla", self.game)
        self.assertEqual(rep["effective"], ["apocalypse", "secret_societies"])
        self.assertEqual(rep["changes"], {"apocalypse": "inserted 4 rows", "secret_societies": "inserted 5 rows"})
        # rows appended after the existing ones (Index = rowid order), Types hash as the game computes it
        res = list(con.execute("select ResourceType, Frequency from Resources order by rowid"))
        self.assertEqual(res, [("RESOURCE_WHEAT", 20), ("RESOURCE_LEY_LINE", 10)])
        h = con.execute("select Hash from Types where Type='RESOURCE_LEY_LINE'").fetchone()[0]
        self.assertEqual(h, gamemodes._type_hash("RESOURCE_LEY_LINE"))
        self.assertIsNone(con.execute("select 1 from Types where Type='MODIFIER_X'").fetchone())   # not a map kind
        self.assertEqual(con.execute("select Impassable from Features").fetchone()[0], 0)
        # again: nothing to do
        self.assertEqual(gamemodes.apply_con(con, ["apocalypse", "secret_societies"], "vanilla", self.game)["changes"], {})
        # off again: back to the original rows
        rep = gamemodes.apply_con(con, [], "vanilla", self.game)
        self.assertEqual(rep["effective"], [])
        self.assertEqual(list(con.execute("select * from Resources order by rowid")), before)
        self.assertEqual(con.execute("select count(*) from GameCapabilities").fetchone()[0], 0)
        self.assertEqual(con.execute("select count(*) from Types").fetchone()[0], 1)

    def test_off_without_dlc_files(self):
        con = make_db(":memory:", ["insert into Resources values ('RESOURCE_LEY_LINE', 'L', 'RESOURCECLASS_LEY_LINE', 10)",
                                   "insert into GameCapabilities values ('CAPABILITY_MEGADISASTERS')"])
        rep = gamemodes.apply_con(con, [], "vanilla", self.nogame)       # marker rows removed at least
        self.assertEqual(rep["effective"], [])
        self.assertEqual(sorted(rep["changes"]), ["apocalypse", "secret_societies"])

    def test_hd_profile(self):
        con = make_db(":memory:", ["insert into GameCapabilities values ('CAPABILITY_MEGADISASTERS')"])
        with self.assertRaises(gamemodes.ModeError) as cm:
            gamemodes.apply_con(con, ["apocalypse"], "hid", self.game)
        self.assertIn("和而不同模式不支持游戏模式", str(cm.exception))
        rep = gamemodes.apply_con(con, [], "hid", self.game)              # an HD cache with mode rows: neutralised
        self.assertEqual(rep["effective"], [])
        self.assertTrue(rep["notes"])
        self.assertNotIn("HID", " ".join(rep["notes"]))

    def test_problems(self):
        p = os.path.join(self.tmp.name, "g.sqlite")
        make_db(p).close()
        self.assertEqual(gamemodes.problems([], p, self.nogame, "hid"), [])
        self.assertEqual(gamemodes.problems(["apocalypse"], p, self.game, "vanilla"), [])
        self.assertIn("和而不同模式不支持", gamemodes.problems(["apocalypse"], p, self.game, "hid")[0])
        msg = gamemodes.problems(["secret_societies"], p, self.nogame, "vanilla")
        self.assertEqual(len(msg), 1)
        self.assertIn("埃塞俄比亚", msg[0])
        self.assertIn("开一局带秘密结社模式的原版风云变幻游戏", msg[0])
        with self.assertRaises(gamemodes.ModeError):
            gamemodes.apply_con(make_db(":memory:"), ["secret_societies"], "vanilla", self.nogame)

    def test_server_validation(self):
        p = os.path.join(self.tmp.name, "g.sqlite")
        make_db(p).close()

        class Stub:
            prof = "vanilla"

            def env(self):
                return {"fields": {"gameplay_db": {"value": p, "ok": True}, "game_dir": {"value": game}}}

            def profile(self):
                return self.prof
        game, s = self.game, Stub()
        check = server.App.validate_game_modes
        self.assertEqual(check(s, None), [])
        self.assertEqual(check(s, ["secret_societies", "apocalypse"]), ["apocalypse", "secret_societies"])
        for bad in ("x", ["monopolies"], {"a": 1}):
            with self.assertRaises(ValueError):
                check(s, bad)
        s.prof = "hid"
        self.assertEqual(check(s, []), [])
        with self.assertRaises(ValueError):
            check(s, ["apocalypse"])
        s.prof, game = "vanilla", self.nogame
        with self.assertRaises(ValueError) as cm:
            check(s, ["apocalypse"])
        self.assertIn("大哥伦比亚与玛雅", str(cm.exception))


class CommandLineTest(unittest.TestCase):
    def test_engine_arg(self):
        self.assertEqual(engine.game_modes_arg(["apocalypse", "secret_societies"]), "apocalypse,secret_societies")
        self.assertEqual(engine.game_modes_arg([]), "")
        for bad in (["a b"], ["x", "x"], [1], ["A"]):
            with self.assertRaises(engine.EngineError):
                engine.game_modes_arg(bad)

    def test_session_cmd(self):
        with tempfile.TemporaryDirectory() as d:
            with open(os.path.join(d, "players.json"), "w") as f:
                f.write("{}")
            txt = ("python session.py --script XP2:Continents.lua --size MAPSIZE_SMALL --seed 777 --game-seed 12345 "
                   "--players x.json --game-modes apocalypse,secret_societies --out out\\cap_x")
            args, info = validate.parse_session_cmd(txt, d)
            self.assertEqual(args[args.index("--game-modes") + 1], "apocalypse,secret_societies")
            with self.assertRaises(ValueError):
                validate.parse_session_cmd(txt.replace("secret_societies", "secret&calc"), d)


class ShareCodeModesTest(unittest.TestCase):
    SETUP = {"script": "XP2:Continents.lua", "script_zh": "大陆", "size": "MAPSIZE_SMALL", "size_zh": "小",
             "majors": 6, "city_states": 12, "human": "", "human_zh": "随机", "map_seed": 777, "game_seed": 12345,
             "post_mods": "none", "key_city_states": []}

    def item(self, **kw):
        return fav.clean_item({"note": "", "tags": [], "setup": dict(self.SETUP, **kw), "fingerprint": "882f492c55"})

    @staticmethod
    def enc(prefix, d):
        return prefix + base64.urlsafe_b64encode(json.dumps(d).encode()).decode().rstrip("=")

    def test_no_modes_unchanged(self):
        d = {"s": "XP2:Continents.lua", "z": "MAPSIZE_SMALL", "M": 6, "C": 12, "h": "", "m": 777, "g": 12345,
             "p": "none", "f": "882f492c55"}
        old = "SS1:" + base64.urlsafe_b64encode(json.dumps(d, separators=(",", ":")).encode()).decode().rstrip("=")
        self.assertEqual(fav.share_code(self.item()), old)
        self.assertEqual(fav.share_code(self.item(game_modes=[])), old)
        self.assertEqual(fav.parse_code(old)["setup"]["game_modes"], [])             # old codes: no game modes
        ss2 = fav.share_code(self.item(map_options={"sea_level": 3}))
        self.assertTrue(ss2.startswith("SS2:"))
        self.assertEqual(fav.parse_code(ss2)["setup"]["game_modes"], [])

    def test_vanilla_script_id(self):
        # vanilla map scripts are "XP2:<file>" (gamedata._script_file): favourites and share codes must accept them
        self.assertEqual(self.item()["setup"]["script"], "XP2:Continents.lua")
        self.assertEqual(fav.parse_code(fav.share_code(self.item()))["setup"]["script"], "XP2:Continents.lua")
        for bad in ("xp2:Continents.lua", "2XP:Continents.lua", "XP2:../x.lua"):
            with self.assertRaises(fav.FavError, msg=bad):
                self.item(script=bad)

    def test_modes_code(self):
        it = self.item(game_modes=["secret_societies", "apocalypse"])
        self.assertEqual(it["setup"]["game_modes"], ["apocalypse", "secret_societies"])
        code = fav.share_code(it)
        self.assertTrue(code.startswith("SS3:"))
        back = fav.parse_code(code)
        self.assertEqual(back["setup"]["game_modes"], ["apocalypse", "secret_societies"])
        self.assertEqual(back["setup"]["map_options"], {})
        self.assertEqual(fav.dedupe_key(back["setup"]), fav.dedupe_key(it["setup"]))
        self.assertNotEqual(fav.dedupe_key(back["setup"]), fav.dedupe_key(self.item()["setup"]))
        both = fav.parse_code(fav.share_code(self.item(game_modes=["apocalypse"], map_options={"start": 1})))
        self.assertEqual((both["setup"]["game_modes"], both["setup"]["map_options"]), (["apocalypse"], {"start": 1}))
        base = {"s": "XP2:Continents.lua", "z": "MAPSIZE_SMALL", "M": 6, "C": 12, "h": "", "m": 1, "g": 2, "p": "none"}
        for bad in (self.enc("SS1:", dict(base, e=["apocalypse"])),          # "e" only in SS3
                    self.enc("SS2:", dict(base, o={"start": 1}, e=["apocalypse"])),
                    self.enc("SS3:", base), self.enc("SS3:", dict(base, e=[])), self.enc("SS3:", dict(base, e="apocalypse")),
                    self.enc("SS3:", dict(base, e=["Apocalypse"])), self.enc("SS3:", dict(base, e=[1])),
                    self.enc("SS3:", dict(base, e=["x%d" % i for i in range(9)])),
                    self.enc("SS3:", dict(base, e=["apocalypse"], o=[1])), self.enc("SS4:", dict(base, e=["apocalypse"]))):
            with self.assertRaises(fav.FavError, msg=bad[:60]):
                fav.parse_code(bad)

    def test_old_version_rejects_modes_code(self):
        """What versions before game modes do with a new code (version check copied from favorites.parse_code of
        0.3.x / options): SS3 stops with an upgrade message, so a map is never regenerated without its modes."""
        def legacy_check(code):
            m = re.match(r"^SS(\d+):([A-Za-z0-9_\-]+)$", "".join(code.split()))
            if m.group(1) not in ("1", "2"):
                return "分享码版本 SS%s 不支持，请升级刷图器" % m.group(1)
            return "ok"
        self.assertEqual(legacy_check(fav.share_code(self.item(game_modes=["apocalypse"]))),
                         "分享码版本 SS3 不支持，请升级刷图器")

    def test_export(self):
        a, b = self.item(), self.item(game_modes=["secret_societies"])
        self.assertEqual(fav.export_doc([a], None)["version"], 1)
        self.assertEqual(fav.export_doc([a, self.item(map_options={"start": 1})], None)["version"], 2)
        doc = json.loads(json.dumps(fav.export_doc([a, b], None)))
        self.assertEqual(doc["version"], 3)                                  # older versions refuse it
        back = fav.parse_export(doc)
        self.assertEqual([x["setup"]["game_modes"] for x in back], [[], ["secret_societies"]])
        merged, added, dup = fav.merge([a], back)
        self.assertEqual((len(added), dup), (1, 1))                          # modes are part of the identity
        old = fav.parse_export({"format": fav.FORMAT, "version": 1, "items": [{"setup": dict(self.SETUP)}]})
        self.assertEqual(old[0]["setup"]["game_modes"], [])
        with self.assertRaises(fav.FavError):
            self.item(game_modes="apocalypse")

    def test_item_from_run(self):
        meta = {"id": "20261217-010101-abcd", "spec": {"script": "XP2:Continents.lua", "size": "MAPSIZE_SMALL",
                "majors": 6, "city_states": 12, "post_mods": "none", "filter": {}, "game_modes": ["apocalypse"]}}
        it = fav.item_from_run(meta, {"tag": "m5_g6", "map_seed": 5, "game_seed": 6}, None)
        self.assertEqual(it["setup"]["game_modes"], ["apocalypse"])
        self.assertTrue(fav.share_code(it).startswith("SS3:"))


class CaptureGlueTest(unittest.TestCase):
    def test_collect_game_modes(self):
        sys.path.insert(0, os.path.join(ENGINE, "capture"))
        import collect
        self.assertEqual([(cid, k, aff) for cid, k, aff, _ in collect.GAME_MODES],
                         [(m["config_id"], m["key"], m["affects_map"]) for m in gamemodes.MODES])
        self.assertEqual(len(set(collect.GAME_MODE_SHORT.values())), len(gamemodes.MODES))
        ui = {"params": {"Game.GAMEMODE_SECRETSOCIETIES": {"value": True}, "Game.GAMEMODE_HEROES": {"value": True},
                         "Game.GAMEMODE_APOCALYPSE": {"value": False}, "Game.GAMEMODE_MILITARY": {"value": True}}}
        self.assertEqual(collect.game_modes_of({"kv": {}}, ui),
                         (["secret_societies"], ["secret_societies", "heroes"], ["GAMEMODE_MILITARY"]))
        names = json.dumps([{"LOC_GAMEMODE_APOCALYPSE_NAME": []}, {"LOC_GAMEMODE_TREE_RANDOMIZER_NAME": []}])
        gp = {"kv": {"GAMECFG.GAMEMODES_ENABLED_NAMES": {"type": "table", "value": names}}}
        self.assertEqual(collect.game_modes_of(gp, None), (["apocalypse"], ["apocalypse", "tech_civic_shuffle"], []))
        self.assertEqual(collect.game_modes_of({"kv": {"GAMECFG.GAMEMODES_ENABLED_NAMES": {"value": None}}}, None),
                         ([], [], []))


if __name__ == "__main__":
    unittest.main()
