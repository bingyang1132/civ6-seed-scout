"""gamecfg.py: the game's saved configurations. Every file here is built in the test; none comes from a real game."""
import base64
import json
import os
import shutil
import struct
import subprocess
import sys
import tempfile
import unittest

APP = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), "seedscout", "mapgen", "app")
sys.path.insert(0, APP)
import gamecfg as G  # noqa: E402
import server  # noqa: E402

K = G.key
u = lambda *v: struct.pack("<%dI" % len(v), *[x & 0xFFFFFFFF for x in v])  # noqa: E731


class Text16(str):
    pass


def value(v):
    if isinstance(v, bool):
        return u(1, 0x20000000, 4, v)
    if isinstance(v, int):
        return u(2, 0, 4, v)
    if v is None:
        return u(5, 0, 1, 0)
    if isinstance(v, Text16):
        b = v.encode("utf-16-le") + b"\0\0"
        return u(6, 0x21000000 | len(b) // 2, 2) + b
    if isinstance(v, str):
        b = v.encode("utf-8") + b"\0"
        return u(5, 0x21000000 | len(b), 1) + b
    if isinstance(v, bytes):
        return u(21, 0x80000000, 8) + v
    if isinstance(v, list):
        return u(9, 0x11000000, 0) + group(v)
    return u(9, 0x05000000, 0) + group(v)


def group(d):
    if isinstance(d, list):
        return u(len(d)) + b"".join(value(v) for v in d)
    return u(len(d)) + b"".join(u(K(k) if isinstance(k, str) else k) + value(v) for k, v in d.items())


def file_of(root, a=None):
    return b"CIV6" + u(1) + group(a or {"x": 1}) + u(16, 1) + group({"y": "z"}) + u(1) + group(root) + b"\0" * 640


def loc(tag, zh):
    return json.dumps({tag: [{"locale": "en_US", "text": "E"}, {"locale": "zh_Hans_CN", "text": zh}]})


def slot(i, status, leader=None):
    return {"PLAYER_ID": i, "SLOT_STATUS": status, "LEADER_TYPE_NAME": leader, "TEAM": -1,
            "CIVILIZATION_LEVEL_TYPE_NAME": "CIVILIZATION_LEVEL_FULL_CIV"}


def config(mapv=None, game=None, slots=None):
    m = {"MAP_SCRIPT": "Rivers.lua", "MAP_SIZE": K("MAPSIZE_HUGE"), "RANDOM_SEED": -593445347, "world_age": 2, "start": 1,
         "MAP_NAME": loc("LOC_X", "[COLOR:Red]千河[ENDCOLOR]"), "extra": b"12345678"}
    g = {"GAME_SYNC_RANDOM_SEED": -593445348, "RULESET": G.RULESET, "CITY_STATE_COUNT": 24, "GAMEMODE_HEROES": True}
    m.update(mapv or {})
    g.update(game or {})
    root = {G.K_MAP: m, G.K_GAME: g, 99: {}}
    for s in slots or [slot(0, 1, "LEADER_TRAJAN"), slot(1, 1), slot(2, 1), slot(3, 2)]:
        root[1000 + s["PLAYER_ID"]] = s
    return file_of({k: v for k, v in root.items()})


OPT = [{"id": "world_age", "zh": "世界纪元", "default": 2, "values": [{"value": v} for v in (1, 2, 3)]},
       {"id": "start", "zh": "启动位置", "default": 2, "values": [{"value": v} for v in (1, 2, 3)]}]


def meta(profile="hid"):
    hid = profile == "hid"
    return {"profile": profile, "profile_zh": "和而不同" if hid else "原版",
            "scripts": [{"file": "Rivers.lua", "script": "MOD:Rivers.lua", "zh": "千河", "options": OPT}] if hid else
                       [{"file": "Continents.lua", "script": "XP2:Continents.lua", "zh": "大陆", "options": OPT}],
            "scripts_unsupported": [{"file": "Mirror.lua", "zh": "镜像", "reason": "尺寸固定"}],
            "sizes": [{"type": "MAPSIZE_HUGE", "zh": "巨大", "majors": 12, "city_states": 24}],
            "leaders": [{"leader": l, "leader_zh": z, "civ_zh": c, "leader_group": l, "civ_group": c} for l, z, c in (
                ("LEADER_TRAJAN", "图拉真", "罗马"), ("LEADER_CAESAR", "恺撒", "罗马"), ("LEADER_KUPE", "库佩", "毛利"),
                ("LEADER_SHAKA", "恰卡", "祖鲁"))],
            "city_states": [{"civ": "CIVILIZATION_ZANZIBAR", "zh": "桑给巴尔"}],
            "game_modes": {"offered": [] if hid else [{"key": "apocalypse", "available": True, "problem": ""},
                                                      {"key": "secret_societies", "available": False, "problem": "缺 DLC"}]}}


def convert(profile="hid", **kw):
    return G.to_request(G.read(config(**kw)), meta(profile))


class ParseTest(unittest.TestCase):
    def test_hash(self):
        self.assertEqual(K("MAPSIZE_HUGE"), 370405108)

    def test_facts(self):
        x = G.read(config())
        self.assertEqual((x["script"], x["map_name"], x["majors"], x["city_states"]), ("Rivers.lua", "千河", 3, 24))
        self.assertEqual((x["leader"], x["ai_leaders"], x["humans"]), ("LEADER_TRAJAN", [None, None], 0))
        self.assertEqual((x["game_seed"], x["map_seed"], x["modes"]), (-593445348, -593445347, ["heroes"]))
        self.assertEqual(G.read(config({"MAP_SCRIPT": Text16("Maps/千河.lua")}))["script"], "千河.lua")

    def test_truncated_everywhere(self):
        d = config()
        end = len(d) - 640
        for n in range(0, end, 3):
            self.assertRaises(G.CfgError, G.parse, d[:n])
        G.parse(d[:end])

    def test_corrupted_never_crashes(self):
        import random
        d, rnd = config(game={"ENABLED_MODS": [{G.K_MOD_ID: "a", G.K_MOD_TITLE: "[1]"}, 5]}), random.Random(5)
        for _ in range(3000):
            b = bytearray(d)
            for _ in range(rnd.randint(1, 4)):
                b[rnd.randrange(8, len(b))] = rnd.randrange(256)
            try:
                x = G.read(bytes(b))
            except G.CfgError:
                continue
            for p in ("hid", "vanilla"):
                json.dumps(G.to_request(x, meta(p)))

    def test_limits(self):
        deep = {"a": 1}
        for _ in range(3000):
            deep = b"".join([u(1, 1, 9, 0x05000000, 0), group(deep) if isinstance(deep, dict) else deep])
        for bad in (b"", b"CIV6", b"PK\3\4" + b"\0" * 99, b"CIV6" + u(1, 0xFFFFFFFF), b"CIV6" + u(1) + deep,
                    b"CIV6" + u(1, 1, 7, 5, 0x21FFFFFF, 0xFFFFFFFF), b"CIV6" + u(1, 1, 7, 5, 0x33000000, 1, 0),
                    file_of({"nothing": 1}), file_of({G.K_MAP: 1, G.K_GAME: 2}), b"CIV6\1\0\0\0" + b"\0" * G.MAX_FILE):
            self.assertRaises(G.CfgError, G.parse, bad)

    def test_wrong_types(self):
        x = G.read(config({"MAP_SCRIPT": 5, "MAP_SIZE": "x", "MAP_NAME": "{", "RANDOM_SEED": None, "world_age": {"a": 1}},
                          {"RULESET": 3, "CITY_STATE_COUNT": "many", "ENABLED_MODS": 7, "EXCLUDE_CITY_STATES": 3}))
        r = G.to_request(x, meta())
        self.assertIsNone(r["seeds"])
        self.assertNotIn("script", r["request"])
        self.assertNotIn("size", r["request"])


class MappingTest(unittest.TestCase):
    def test_full(self):
        r = convert()
        self.assertEqual(r["request"], {"script": "MOD:Rivers.lua", "size": "MAPSIZE_HUGE", "majors": 3, "city_states": 24,
                                        "human": "LEADER_TRAJAN", "map_options": {"start": 1},
                                        "exclude_city_states": [], "ai_leaders": [], "leader_pools": []})        # empty: clears the page
        self.assertEqual(r["left"], [])
        self.assertEqual(r["seeds"], {"game": -593445348, "map": -593445347})

    def test_left_out(self):
        r = convert(mapv={"MAP_SIZE": 5, "start": 9},
                    game={"RULESET": "RULESET_STANDARD", "GAMEMODE_APOCALYPSE": True, "GAME_NO_GOODY_HUTS": True,
                          "EXCLUDE_CITY_STATES": {2: "CIVILIZATION_OTHER", 1: "CIVILIZATION_ZANZIBAR"},     # as the game writes it
                          "EXCLUDE_NATURAL_WONDERS": ["FEATURE_A"]},
                    slots=[slot(0, 3, "RANDOM_POOL1"), slot(1, 3), slot(2, 1, "LEADER_X"), slot(3, 0)])
        t = "\n".join(r["left"])
        for w in ("标准规则", "尺寸", "启动位置", "2 名真人玩家", "3 号位的 LEADER_X：不在", "1 个空位", "天启模式",
                  "1 个不在当前的游戏数据里（CIVILIZATION_OTHER）", "自然奇观（1 个）", "部落村庄"):
            self.assertIn(w, t)
        self.assertEqual((r["request"]["human"], r["request"]["majors"]), ("RANDOM_POOL1", 3))
        self.assertEqual(r["request"]["leader_pools"], [[], []])                  # a pool that was never edited
        self.assertEqual((r["request"]["exclude_city_states"], r["request"]["ai_leaders"]), (["CIVILIZATION_ZANZIBAR"], []))
        self.assertNotIn("game_modes", r["request"])

    def test_other_leaders(self):
        """By position among the civilizations; closed slots do not count."""
        r = convert(slots=[slot(0, 1), slot(1, 1), slot(2, 2, "LEADER_SHAKA"), slot(3, 1, "LEADER_KUPE"), slot(4, 1),
                           slot(5, 1, "LEADER_TRAJAN"), slot(6, 1)])
        self.assertEqual((r["request"]["majors"], r["request"]["human"]), (6, ""))
        self.assertEqual(r["request"]["ai_leaders"], ["", "LEADER_KUPE", "", "LEADER_TRAJAN"])
        self.assertEqual(r["left"], [])
        self.assertIn("其他文明的领袖 2 个", r["summary"])

    def test_leader_pools_and_duplicates(self):
        pool = dict(slot(1, 1), LEADER_RANDOM_POOL_ID=K("LEADER_RANDOM_POOL_1"))   # no name, the hash of the pool's name
        self.assertEqual((K("LEADER_RANDOM_POOL_1"), K("LEADER_RANDOM_POOL_2")), (0xAA26C9A0, 0x332F981A))
        self.assertEqual(G.read(config(slots=[slot(0, 1), dict(slot(1, 1), LEADER_RANDOM_POOL_ID=0)]))["ai_leaders"], [None])
        r = convert(game={"LEADER_POOL_1": {1: "LEADER_SHAKA", 2: "LEADER_ELSEWHERE"}, "LEADER_POOL_2": {1: "LEADER_KUPE", 2: "LEADER_SHAKA"}},
                    slots=[dict(slot(0, 3), LEADER_RANDOM_POOL_ID=K("LEADER_RANDOM_POOL_2")), pool, slot(2, 1, "LEADER_TRAJAN"), slot(3, 1, "LEADER_CAESAR"),
                           slot(4, 1, "LEADER_KUPE")])
        self.assertEqual(r["request"]["ai_leaders"], ["RANDOM_POOL1", "LEADER_TRAJAN", "", "LEADER_KUPE"])
        self.assertEqual((r["request"]["human"], r["request"]["leader_pools"]),
                         ("RANDOM_POOL2", [["LEADER_ELSEWHERE", "LEADER_SHAKA"], ["LEADER_KUPE", "LEADER_SHAKA"]]))
        self.assertIn("你的领袖从“领袖池 2”里随机", r["summary"])
        self.assertIn("领袖池 1（3 位领袖，用于 1 个位置）", r["summary"])
        self.assertIn("其他文明的领袖 2 个", r["summary"])
        self.assertEqual(len(r["left"]), 1)
        unused = convert(game={"LEADER_POOL_1": {1: "LEADER_SHAKA"}})
        self.assertEqual(unused["request"]["leader_pools"], [])
        for w in ("4 号位的领袖 恺撒 和前面的领袖或文明重复"):
            self.assertIn(w, "\n".join(r["left"]))

    def test_maps(self):
        for f, w in (("Mirror.lua", "尺寸固定"), ("Earth.Civ6Map", "固定地图"), ("Other.lua", "不在当前")):
            r = convert(mapv={"MAP_SCRIPT": f})
            self.assertIn(w, r["left"][0])
            self.assertNotIn("script", r["request"])
            self.assertNotIn("map_options", r["request"])
        self.assertEqual(convert("vanilla", mapv={"MAP_SCRIPT": "Continents.lua"})["request"]["script"], "XP2:Continents.lua")

    def test_leader(self):
        self.assertIn("LEADER_NOBODY", convert(slots=[slot(0, 1, "LEADER_NOBODY"), slot(1, 1)])["left"][0])
        for name in (None, "RANDOM"):
            r = convert(slots=[slot(0, 3, name), slot(1, 1)])
            self.assertEqual((r["request"]["human"], r["left"]), ("", []))

    def test_vanilla_modes(self):
        r = convert("vanilla", mapv={"MAP_SCRIPT": "Continents.lua"},
                    game={"GAMEMODE_APOCALYPSE": True, "GAMEMODE_SECRETSOCIETIES": True})
        self.assertEqual(r["request"]["game_modes"], ["apocalypse"])
        self.assertEqual(r["left"], ["秘密结社模式：缺 DLC"])
        self.assertEqual(convert("vanilla")["request"]["game_modes"], [])

    def test_mods(self):
        hid, suk = "521b8777-0977-4859-a5ee-3e411a732e5c", "4922ba47-61e1-4b15-9281-db996b14522d"
        reg = [{"guid": suk, "name": "Sukritact's Oceans"}]
        with tempfile.TemporaryDirectory() as ws:
            os.makedirs(os.path.join(ws, "123", "Maps"))
            open(os.path.join(ws, "123", "Maps", "a.lua"), "w").close()
            os.makedirs(os.path.join(ws, "124"))
            mods = [{G.K_MOD_ID: i, G.K_MOD_TITLE: loc("LOC_T", t), G.K_MOD_WORKSHOP: w} for i, t, w in (
                (hid.upper(), "x", "0"), ("a", "群岛", "123"), ("b", "地图 UI", "124"), ("c", "新地图", "125"),
                ("d", "地图钉", "126"), ("same", "s", "..\\.."))]
            x = G.read(config(game={"ENABLED_MODS": mods}))
            en = {"mods": [{"id": "same", "name": "", "path": ""}, {"id": suk, "name": "LOC_A", "path": ""},
                           {"id": "z", "name": "z", "path": ""}]}
            t = G.compare_mods(x, en, reg, hid, ws)
        self.assertEqual(t, ["配置里启用、现在没有启用：和而不同、新地图、群岛", "现在启用、配置里没有：Sukritact's Oceans",
                             "和而不同启用与否决定用哪套地图和数据，要刷那份配置的图，请先把模组换成一样的",
                             "另有 3 个模组不同，看起来不影响地图"])
        self.assertEqual(G.compare_mods(x, {"mods": [{"id": "same"}, {"id": hid}]}, reg, hid, "", {"a", "b", "c", "d"}), [])
        self.assertEqual(x["mods"][-1]["workshop"], "")
        self.assertEqual(G.compare_mods(x, None, reg, hid, ""), [])
        self.assertEqual(G.compare_mods(x, {"mods": [{"id": m["id"]} for m in x["mods"]]}, reg, hid, ""), [])


class DlcTest(unittest.TestCase):
    def test_dlc_ids(self):
        import sqlite3
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "Mods.sqlite")
            self.assertEqual(server.detect.dlc_mod_ids(p), set())
            con = sqlite3.connect(p)
            con.execute("create table Mods(ModRowId integer primary key, ScannedFileRowId, ModId)")
            con.execute("create table ScannedFiles(ScannedFileRowId integer primary key, Path)")
            con.executemany("insert into ScannedFiles values(?,?)", [(1, "../../../DLC/Babylon/B.modinfo"), (2, "D:/Mods/a/a.modinfo")])
            con.executemany("insert into Mods values(?,?,?)", [(1, 1, "ABC"), (2, 2, "DEF")])
            con.commit()
            con.close()
            self.assertEqual(server.detect.dlc_mod_ids(p), {"abc"})


class FilesTest(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.d, True)
        self.root = os.path.join(self.d, "Saves")
        for rel, data in (("Saves/Single/a.Civ6Cfg", config()), ("Saves/Multi/auto/prev/b.civ6cfg", config()),
                          ("Saves/Single/bad.Civ6Cfg", b"nope"), ("Saves/Single/s.Civ6Save", config()),
                          ("Saves/c.Civ6Cfg", config()), ("outside/secret.Civ6Cfg", config())):
            p = os.path.join(self.d, *rel.split("/"))
            os.makedirs(os.path.dirname(p), exist_ok=True)
            with open(p, "wb") as f:
                f.write(data)

    def test_list(self):
        self.assertEqual(G.saves_dir(os.path.join(self.d, "Mods")), self.root)
        self.assertEqual(G.saves_dir(""), "")
        items, more = G.list_configs(self.root, meta())
        by = {e["id"]: e for e in items}
        self.assertEqual((set(by), more), ({"Single/a.Civ6Cfg", "Multi/auto/prev/b.civ6cfg", "Single/bad.Civ6Cfg"}, 0))
        a = by["Single/a.Civ6Cfg"]
        self.assertEqual((a["name"], a["map"], a["size"], a["folder"], a["auto"]), ("a", "千河", "巨大", "单人", False))
        self.assertTrue(by["Multi/auto/prev/b.civ6cfg"]["auto"])
        self.assertTrue(by["Single/bad.Civ6Cfg"]["error"])
        self.assertEqual(G.list_configs("", meta()), ([], 0))

    def test_ids_stay_inside(self):
        self.assertEqual(G.read_listed(self.root, "Single/a.Civ6Cfg")["majors"], 3)
        for bad in ("../outside/secret.Civ6Cfg", "Single/../../outside/secret.Civ6Cfg", "c.Civ6Cfg", "Single\\a.Civ6Cfg",
                    os.path.join(self.d, "outside", "secret.Civ6Cfg"), "Single/s.Civ6Save", "", None, 5, ["x"], {}):
            self.assertRaises(G.CfgError, G.read_listed, self.root, bad)

    @unittest.skipUnless(os.name == "nt", "junctions")
    def test_junction_out_is_skipped(self):
        j = os.path.join(self.root, "Single", "link")
        r = subprocess.run(["cmd", "/c", "mklink", "/J", j, os.path.join(self.d, "outside")], capture_output=True)
        if r.returncode:
            self.skipTest("no junction")
        self.addCleanup(os.rmdir, j)
        self.assertFalse([i for i in G._files(self.root) if "secret" in i])

    def test_app_entry(self):
        class Fake(server.App):
            def __init__(self, d):
                self.d = d

            def env(self, refresh=False):
                v = {"mods_dir": os.path.join(self.d, "Mods"), "user_dir": "", "workshop_dir": ""}
                f = {k: {"value": x} for k, x in v.items()}
                f["gameplay_db"] = {"value": "", "ok": True, "source": self.source}
                return {"fields": f, "info": {"map_mods": [], "last_game": self.last}}

            def meta(self):
                return meta()
        a = Fake(self.d)
        a.source, a.last = "manual", None
        self.assertEqual(len(a.game_configs()["items"]), 3)
        r = a.import_config({"id": "Single/a.Civ6Cfg"})
        self.assertEqual(r, a.import_config({"data": base64.b64encode(config()).decode()}))
        self.assertEqual(r["mods"], [])
        for bad in ({}, {"id": "../x"}, {"data": "%%%"}, {"data": ""}, {"data": 5}):
            self.assertRaises(ValueError, a.import_config, bad)
        # a leader the data in use lacks: counted, and the mods missing from that data are named
        lost = {"data": base64.b64encode(config(slots=[slot(0, 1, "LEADER_X"), slot(1, 1, "LEADER_KUPE"), slot(2, 1, "LEADER_Y")])).decode()}
        r = a.import_config(lost)
        self.assertEqual((r["lost_leaders"], r["request"]["human"], r["request"]["ai_leaders"]), (2, "", ["LEADER_KUPE"]))
        self.assertTrue(r["left"][0].startswith("你的领袖 LEADER_X、3 号位的 LEADER_Y：不在"))
        a.last = {"status": "mismatch", "time": "T", "missing": ["MOD_M"], "missing_n": 1}
        self.assertIn("这份数据来自T的一局，缺少你启用的 MOD_M。", a.import_config(lost)["left"][0])
        # no game data of this mod set at all: refused, not imported with every leader random
        a.source = "live"
        with self.assertRaisesRegex(ValueError, "开一局"):
            a.import_config(lost)


if __name__ == "__main__":
    unittest.main()
