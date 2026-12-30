"""Excluded city states and leaders of the other civilizations (mapgen/playersetup.py) on their way through the tool:
keys, seed scan, command lines, server checks, share codes / export files, hints. Both empty = exactly as before."""
import argparse
import base64
import json
import os
import random
import sqlite3
import sys
import tempfile
import unittest
import zlib

APP = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), "seedscout", "mapgen", "app")
sys.path.insert(0, APP)
import engine  # noqa: E402
import favorites as fav  # noqa: E402
import filterspec as FS  # noqa: E402
import gamedata  # noqa: E402
import playersetup as PS  # noqa: E402  (mapgen/playersetup.py, on sys.path through paths.py)
import roll  # noqa: E402
import server  # noqa: E402

sys.path.insert(0, os.path.join(os.path.dirname(roll.__file__), "setup"))
import keycs  # noqa: E402
import resolve_players as RP  # noqa: E402

CS = ["CIVILIZATION_CS_%02d" % i for i in range(20)]
NEW = ("exclude_city_states", "ai_leaders", "leader_pools")


class FakeData:
    """The fields of resolve_players.Data that resolve() uses."""
    civs_of_leader = {"LEADER_%02d" % i: ["CIVILIZATION_%02d" % i] for i in range(15)}
    leader_of_civ = {c[0]: l for l, c in civs_of_leader.items()}
    dup_leaders, dup_civs = {}, {}
    city_states = CS
    all_majors = [(c[0], l) for l, c in civs_of_leader.items()]


LV = [l for _c, l in FakeData.all_majors]


class CleanTest(unittest.TestCase):
    def test_forms(self):
        for empty in (None, "", [], ["", None, "RANDOM"]):
            self.assertEqual(PS.clean_ai_leaders(empty), [])
        self.assertEqual(PS.clean_ai_leaders(",LEADER_A,,"), ["", "LEADER_A"])
        self.assertEqual(PS.clean_excluded([CS[3], CS[1], CS[3]]), [CS[1], CS[3]])
        for bad in ({"a": 1}, [1], ["LEADER_A"], ["CIVILIZATION_A,B"], 5):
            self.assertRaises(PS.SetupError, PS.clean_excluded, bad)
        for bad in ({"a": 1}, [1], ["CIVILIZATION_A"], ["LEADER_A b"], ["LEADER_A"] * 24):
            self.assertRaises(PS.SetupError, PS.clean_ai_leaders, bad)

    def test_majors(self):
        m = PS.majors("LEADER_A", ["", "LEADER_B"], 4)
        self.assertEqual([x["leader"] for x in m], ["LEADER_A", None, "LEADER_B", None])
        self.assertEqual(PS.n_fixed("LEADER_A", ["", "LEADER_B"]), 2)
        with self.assertRaises(PS.SetupError) as e:
            PS.majors(None, ["", "", "LEADER_B"], 3)
        self.assertIn("4 号位", str(e.exception))

    def test_conflicts(self):
        g = {"LEADER_TR1": ("LEADER_TR1", "CIVILIZATION_AMERICA"), "LEADER_TR2": ("LEADER_TR1", "CIVILIZATION_AMERICA"),
             "LEADER_TRAJAN": ("LEADER_TRAJAN", "CIVILIZATION_ROME"), "LEADER_CAESAR": ("LEADER_CAESAR", "CIVILIZATION_ROME")}
        self.assertEqual(PS.conflicts("LEADER_TRAJAN", ["", "LEADER_TR1"], g), [])
        for human, ai, w in ((None, ["LEADER_TR1", "LEADER_TR1"], "领袖重复：2 号位和3 号位"),
                             ("LEADER_TR1", ["LEADER_TR2"], "同一位领袖"),
                             ("LEADER_TRAJAN", ["", "LEADER_CAESAR"], "文明重复：你的LEADER_TRAJAN和3 号位")):
            t = PS.conflicts(human, ai, g)
            self.assertEqual(len(t), 1)
            self.assertIn(w, t[0])

    def test_text(self):
        self.assertEqual(PS.text([], []), "")
        t = PS.text([CS[0]], ["", "LEADER_A"], lambda c: "甲城", lambda l: "乙")
        self.assertIn("排除的城邦（1 个）：甲城", t)
        self.assertIn("3 号位 乙", t)


class RollTest(unittest.TestCase):
    def jobs(self, gate=None, **kw):
        G = dict(script="MOD:Rivers.lua", size="MAPSIZE_SMALL", human=None, map_options={}, nmaj=6, ncs=9, excl=[],
                 data=FakeData, lv=LV, ocean=set(), resolve=RP.resolve, db="t", job={})
        G.update(kw)
        a = argparse.Namespace(pairs=",".join("%d:%d" % (g + 1, g) for g in range(60)), map_seeds=None, game_seeds=None, count=1)
        return list(roll.iter_jobs(a, random.Random(1), G, {}, gate))

    def test_unused_changes_nothing(self):
        old = "MOD:Rivers.lua|MAPSIZE_SMALL|RANDOM|1|0"
        self.assertEqual(roll.game_key("MOD:Rivers.lua", "MAPSIZE_SMALL", None, 1, 0, {}, [], [], []), old)
        a, b = self.jobs(), self.jobs(ai_leaders=[])
        self.assertEqual(a, b)
        self.assertEqual(a[0]["key"], old)
        self.assertFalse(any(k in j for j in a for k in NEW))

    def test_used(self):
        ai = ["", "LEADER_07", "", "LEADER_02"]
        for j in self.jobs(excl=CS[:4], ai_leaders=ai, human="LEADER_05"):
            m = [x["leader"] for x in j["players"]["majors"]]
            self.assertEqual((m[0], m[2], m[4]), ("LEADER_05", "LEADER_07", "LEADER_02"))
            self.assertEqual(len(set(m)), 6)
            self.assertFalse(set(CS[:4]) & {x["civ"] for x in j["players"]["minors"]})
            self.assertTrue(j["key"].endswith("|excl=%s|ai=,LEADER_07,,LEADER_02" % ",".join(CS[:4])))
            self.assertEqual((j["exclude_city_states"], j["ai_leaders"]), (CS[:4], ai))

    def test_key_city_states(self):
        """The fast check draws the same city states as the full resolution when leaders are fixed."""
        ai = ["", "LEADER_07", "", "LEADER_02"]
        gate = keycs.KeyFilter(CS[6:8], CS, 6, PS.n_fixed("LEADER_05", ai), 9, excluded=CS[:4])
        out = self.jobs(gate, excl=CS[:4], ai_leaders=ai, human="LEADER_05")
        self.assertEqual({j.get("status") for j in out}, {None, "skipped"})     # no "error" = no disagreement
        for j, k in zip(out, self.jobs(excl=CS[:4], ai_leaders=ai, human="LEADER_05")):
            have = {x["civ"] for x in k["players"]["minors"]}
            self.assertEqual(j.get("missing_key_city_states") or [], [c for c in CS[6:8] if c not in have])

    def test_pools(self):
        """Pool slots draw only leaders left in their pool; the fast city-state check still agrees."""
        out = [LV[3:], LV[:9]]            # taken out: pool 1 = the first 3 leaders, pool 2 = the last 6
        ai = ["RANDOM_POOL1", "RANDOM_POOL2", "", "RANDOM_POOL2"]
        kw = dict(ai_leaders=ai, human="RANDOM_POOL1", leader_pools=out)
        for j in self.jobs(**kw):
            m = [x["leader"] for x in j["players"]["majors"]]
            self.assertTrue({m[0], m[1]} <= set(LV[:3]) and {m[2], m[4]} <= set(LV[9:]), m)
            self.assertEqual(len(set(m)), 6)
            self.assertEqual(j["leader_pools"], out)
            self.assertIn("|pools=" + ",".join(out[0]), j["key"])
        gate = keycs.KeyFilter(CS[6:8], CS, 6, PS.n_fixed("RANDOM_POOL1", ai), 9)
        self.assertEqual({j.get("status") for j in self.jobs(gate, **kw)}, {None, "skipped"})

    def test_few_left(self):
        for left in (3, 0):
            for j in self.jobs(excl=CS[left:]):
                self.assertEqual({x["civ"] for x in j["players"]["minors"]}, set(CS[:left]))


class EngineTest(unittest.TestCase):
    def test_arguments(self):
        self.assertEqual(engine.player_args({}), [])
        sp = {"exclude_city_states": CS[:2], "ai_leaders": ["", "LEADER_A"]}
        self.assertEqual(engine.player_args(sp), ["--exclude-city-states", ",".join(CS[:2]), "--ai-leaders=,LEADER_A"])
        self.assertEqual(engine.player_args(sp, True), ["--exclude-city-states", ",".join(CS[:2]), "--fixed", "2=LEADER_A"])
        sp = {"human": "RANDOM_POOL2", "ai_leaders": ["RANDOM_POOL1"], "leader_pools": [["LEADER_B", "LEADER_A"], []]}
        self.assertEqual(engine.player_args(sp), ["--leader-pools=LEADER_A,LEADER_B|", "--ai-leaders=RANDOM_POOL1"])
        self.assertEqual(engine.player_args(sp, True), ["--leader-pools=LEADER_A,LEADER_B|", "--fixed", "1=RANDOM_POOL1"])
        self.assertEqual(engine.player_args({"leader_pools": [["LEADER_A"], []]}), [])
        for bad in ({"human": "RANDOM_POOL1", "leader_pools": [["LEADER_A|x"], []]}, {"ai_leaders": ["LEADER_A&calc"]}, {"exclude_city_states": ["--x"]}):
            self.assertRaises(engine.EngineError, engine.player_args, bad)


class ServerTest(unittest.TestCase):
    class Stub(server.App):
        def __init__(self):
            L = [("LEADER_TRAJAN", "图拉真", "ROME", "罗马"), ("LEADER_CAESAR", "恺撒", "ROME", "罗马"), ("LEADER_KUPE", "库佩", "MAORI", "毛利")]
            self.m = {"city_states": [{"civ": c, "zh": "城%d" % i} for i, c in enumerate(CS)], "lists": {"city_states": [{"key": c, "zh": "城%d" % i, "cat": "TRADE"} for i, c in enumerate(CS)]},
                      "leaders": [{"leader": l, "leader_zh": z, "civ": "CIVILIZATION_" + c, "civ_zh": cz, "leader_group": l,
                                   "civ_group": "CIVILIZATION_" + c} for l, z, c, cz in L],
                      "sizes": [{"type": "MAPSIZE_HUGE", "majors": 12, "city_states": 24}]}

        def meta(self):
            return self.m

    def test_player_setup(self):
        s = self.Stub()
        self.assertEqual(s.player_setup({}, 6), ([], []))
        self.assertEqual(s.player_setup({"exclude_city_states": [CS[1], CS[0]], "ai_leaders": ["", "LEADER_KUPE", ""]}, 6),
                         (CS[:2], ["", "LEADER_KUPE"]))
        for req, w in (({"exclude_city_states": ["CIVILIZATION_NO"]}, "不在当前的游戏数据里"), ({"exclude_city_states": 3}, "格式"),
                       ({"ai_leaders": ["", "LEADER_NO"]}, "3 号位 LEADER_NO"), ({"ai_leaders": [""] * 6 + ["LEADER_KUPE"]}, "只有 6 个文明"),
                       ({"human": "LEADER_TRAJAN", "ai_leaders": ["LEADER_CAESAR"]}, "文明重复：你的图拉真（罗马）和2 号位的恺撒（罗马）")):
            with self.assertRaises(ValueError) as e:
                s.player_setup(req, 6)
            self.assertIn(w, str(e.exception))
        with self.assertRaises(ValueError) as e:
            s.check_excluded_keys(CS[:2], [CS[1]])
        self.assertIn("城1既是关键城邦又被排除", str(e.exception))

    def test_leader_pools(self):
        s = self.Stub()
        self.assertEqual(s.player_setup({"human": "RANDOM_POOL1", "ai_leaders": ["RANDOM_POOL1", "LEADER_KUPE"]}, 6)[1],
                         ["RANDOM_POOL1", "LEADER_KUPE"])
        rome = ["LEADER_KUPE"]                              # taken out: two leaders of Rome stay
        self.assertEqual(s.few_leaders("RANDOM_POOL1", ["RANDOM_POOL1"], [rome, []]), [])
        self.assertIn("只有 2 位，不够 3 个位置", s.few_leaders("RANDOM_POOL1", ["RANDOM_POOL1"] * 2, [rome, []])[0])
        self.assertIn("只有 1 位", s.few_leaders("LEADER_TRAJAN", ["RANDOM_POOL2"] * 2, [[], rome])[0])
        self.assertIn("没有可用的领袖", s.few_leaders("LEADER_KUPE", ["RANDOM_POOL2"], [[], ["LEADER_TRAJAN", "LEADER_CAESAR"]])[0])
        self.assertEqual(s.few_leaders("LEADER_KUPE", ["RANDOM_POOL2"] * 5, [[], []]), [])
        t = s.players_text({"human": "RANDOM_POOL1", "leader_pools": [["LEADER_TRAJAN", "LEADER_CAESAR", "LEADER_GONE"], []]})
        self.assertIn("你的领袖：从“领袖池 1”里随机；领袖池 1：只有这 1 位：库佩（毛利）", t)
        c = s.check_rules({"size": "MAPSIZE_HUGE", "majors": 6, "city_states": 9, "filter": {"version": 2, "rules": [], "key_city_states": []},
                           "human": "RANDOM_POOL1", "ai_leaders": ["RANDOM_POOL1"] * 2, "leader_pools": [rome, []]})
        self.assertEqual((c["ok"], c["setup"]["problem"]), (True, ""))
        self.assertIn("不够 3 个位置", c["setup"]["note"])

    def test_notes(self):
        s = self.Stub()
        self.assertEqual(s.few_city_states([], 40), "")
        self.assertEqual(s.few_city_states(CS[:8], 12), "")
        self.assertIn("只剩 5 个城邦，不够 9 个", s.few_city_states(CS[5:], 9))
        self.assertIn("没有城邦", s.few_city_states(CS, 9))

    def test_check_rules(self):
        s = self.Stub()
        base = {"size": "MAPSIZE_HUGE", "majors": 6, "city_states": 9, "filter": {"version": 2, "rules": [], "key_city_states": [CS[0]]}}
        c = s.check_rules(base)
        self.assertEqual((c["ok"], c["setup"], c["key_cs"]["pool"]), (True, {"problem": "", "note": ""}, 20))
        c = s.check_rules(dict(base, exclude_city_states=CS[1:5]))
        self.assertEqual((c["key_cs"]["pool"], c["key_cs"]["problems"]), (16, []))
        c = s.check_rules(dict(base, exclude_city_states=CS[:5]))
        self.assertFalse(c["ok"])
        self.assertIn("又被排除", c["error"])
        c = s.check_rules(dict(base, ai_leaders=["LEADER_NO"]))
        self.assertIn("LEADER_NO", c["setup"]["problem"])


class LeaderGroupTest(unittest.TestCase):
    def test_transitive(self):
        con = sqlite3.connect(":memory:")
        con.execute("create table D (a, b)")
        con.executemany("insert into D values (?, ?)", [("C", "D"), ("B", "C"), ("A", "B"), ("X", "Y")])
        self.assertEqual(gamedata._same_groups(con, "select a, b from D"), dict(A="A", B="A", C="A", D="A", X="X", Y="X"))
        self.assertEqual(gamedata._same_groups(con, "select a, b from Missing"), {})


class FavouriteTest(unittest.TestCase):
    SETUP = {"script": "XP2:Continents.lua", "size": "MAPSIZE_SMALL", "majors": 6, "city_states": 9, "human": "",
             "map_seed": 777, "game_seed": 12345, "post_mods": "none", "key_city_states": []}

    def item(self, **kw):
        return fav.clean_item({"setup": dict(self.SETUP, **kw)})

    @staticmethod
    def enc(prefix, d):
        raw = json.dumps(d).encode()
        return prefix + base64.urlsafe_b64encode(zlib.compress(raw) if prefix == "SS5:" else raw).decode().rstrip("=")

    def test_unused_unchanged(self):
        d = {"s": "XP2:Continents.lua", "z": "MAPSIZE_SMALL", "M": 6, "C": 9, "h": "", "m": 777, "g": 12345, "p": "none"}
        old = "SS1:" + base64.urlsafe_b64encode(json.dumps(d, separators=(",", ":")).encode()).decode().rstrip("=")
        for it in (self.item(), self.item(exclude_city_states=[], ai_leaders=["", None])):
            self.assertEqual(fav.share_code(it), old)
            self.assertFalse(any(k in it["setup"] for k in NEW))
            self.assertEqual(fav.export_doc([it], None)["version"], 1)

    def test_code(self):
        plain = self.item()
        for kw in ({"exclude_city_states": [CS[2], CS[1]]}, {"ai_leaders": ["", "LEADER_KUPE"]},
                   {"exclude_city_states": CS, "ai_leaders": ["LEADER_KUPE"], "map_options": {"start": 1}, "game_modes": ["apocalypse"]}):
            it = self.item(**kw)
            code = fav.share_code(it)
            self.assertTrue(code.startswith("SS4:"))
            back = fav.parse_code(code)
            self.assertEqual({k: back["setup"].get(k) for k in NEW}, {k: it["setup"].get(k) for k in NEW})
            self.assertEqual(fav.dedupe_key(back["setup"]), fav.dedupe_key(it["setup"]))
            self.assertNotEqual(fav.dedupe_key(it["setup"]), fav.dedupe_key(plain["setup"]))
        many = self.item(exclude_city_states=["CIVILIZATION_CITY_STATE_WITH_A_LONG_NAME_%03d" % i for i in range(200)])
        self.assertEqual(len(fav.parse_code(fav.share_code(many))["setup"]["exclude_city_states"]), 200)
        base = {"s": "XP2:Continents.lua", "z": "MAPSIZE_SMALL", "M": 6, "C": 9, "h": "", "m": 1, "g": 2, "p": "none"}
        for prefix, extra in (("SS1:", {"x": CS[:1]}), ("SS3:", {"e": ["apocalypse"], "l": ["LEADER_A"]}), ("SS4:", {}),
                              ("SS4:", {"x": [], "l": []}), ("SS4:", {"x": CS[0]}), ("SS4:", {"x": ["LEADER_A"]}),
                              ("SS4:", {"l": ["LEADER_A x"]}), ("SS4:", {"l": [""] * 6 + ["LEADER_A"]}), ("SS4:", {"x": CS[:1], "o": [1]}),
                              ("SS4:", {"x": CS[:1], "e": "apocalypse"}), ("SS5:", {"x": CS[:1]}), ("SS5:", {"x": CS[:1], "r": [[], []]}), ("SS5:", {"h": "RANDOM_POOL1"}),
                              ("SS4:", {"l": ["RANDOM_POOL1"]}), ("SS1:", {"h": "RANDOM_POOL1"}), ("SS5:", {"h": "RANDOM_POOL1", "r": [["x"], []]}),
                              ("SS4:", {"l": ["LEADER_A"], "r": [[], []]}), ("SS6:", {})):
            with self.assertRaises(fav.FavError, msg=(prefix, extra)):
                fav.parse_code(self.enc(prefix, dict(base, **extra)))

    def test_pool_code(self):
        good = {"s": "XP2:Continents.lua", "z": "MAPSIZE_SMALL", "M": 6, "C": 9, "h": "RANDOM_POOL1", "m": 1, "g": 2, "p": "none", "r": [[], []]}
        self.assertEqual(fav.parse_code(self.enc("SS5:", good))["setup"]["human"], "RANDOM_POOL1")
        self.assertRaises(fav.FavError, fav.parse_code, self.enc("SS5:", dict(good, n="x" * 200000)))     # unpacks too large
        for kw in ({"human": "RANDOM_POOL2", "leader_pools": [["LEADER_A"], ["LEADER_B"]]}, {"ai_leaders": ["RANDOM_POOL1"]},
                   {"human": "LEADER_KUPE", "ai_leaders": ["", "RANDOM_POOL1"], "leader_pools": [["LEADER_%02d" % i for i in range(120)], []],
                    "exclude_city_states": CS[:2], "map_options": {"start": 1}}):
            it = self.item(**kw)
            code = fav.share_code(it)
            self.assertTrue(code.startswith("SS5:"))
            self.assertRaises(fav.FavError, fav.parse_code, code[:-8])
            back = fav.parse_code(code)["setup"]
            self.assertEqual({k: back.get(k) for k in NEW + ("human",)}, {k: it["setup"].get(k) for k in NEW + ("human",)})
            self.assertEqual(fav.dedupe_key(back), fav.dedupe_key(it["setup"]))
            doc = json.loads(json.dumps(fav.export_doc([it], None)))
            self.assertEqual((doc["version"], fav.parse_export(doc)[0]["setup"]), (5, it["setup"]))
        self.assertEqual(self.item(human="RANDOM_POOL2", leader_pools=[["LEADER_A"], ["LEADER_B"]])["setup"]["leader_pools"], [[], ["LEADER_B"]])
        sp = dict(self.SETUP, filter={}, human="RANDOM_POOL1", leader_pools=[["LEADER_A"], []])
        it = fav.item_from_run({"id": "x", "spec": sp}, {"tag": "m5_g6", "map_seed": 5, "game_seed": 6}, None)
        self.assertEqual(it["setup"]["leader_pools"], [["LEADER_A"], []])

    def test_export_and_run(self):
        a, b = self.item(), self.item(ai_leaders=["LEADER_KUPE"])
        doc = json.loads(json.dumps(fav.export_doc([a, b], None)))
        self.assertEqual(doc["version"], 4)
        merged, added, dup = fav.merge([a], fav.parse_export(doc))
        self.assertEqual((len(added), dup), (1, 1))
        with tempfile.TemporaryDirectory() as home:
            fav.save(home, merged)
            self.assertEqual(fav.load(home)[1]["setup"]["ai_leaders"], ["LEADER_KUPE"])
        sp = dict(self.SETUP, filter={}, exclude_city_states=CS[:2], ai_leaders=["", "LEADER_KUPE"])
        it = fav.item_from_run({"id": "x", "spec": sp}, {"tag": "m5_g6", "map_seed": 5, "game_seed": 6}, None)
        self.assertEqual((it["setup"]["exclude_city_states"], it["setup"]["ai_leaders"]), (CS[:2], ["", "LEADER_KUPE"]))


class HintTest(unittest.TestCase):
    LISTS = {"map_sizes": {"MAPSIZE_HUGE": {"W": 106, "H": 66, "natural_wonders": 7}}, "natural_wonders": [],
             "city_states": [{"key": c, "cat": "TRADE"} for c in CS]}

    def test_excluded(self):
        ctx = FS.hint_context(self.LISTS, "MAPSIZE_HUGE", 12, 24, [], CS[:15])
        self.assertEqual((ctx["city_states"], ctx["cs_pool"]), (5, 5))
        for types, p0 in ((CS[:1], True), (CS[14:16], False)):
            rule = {"sel": {"kind": "city_state", "types": types}, "region": {"r": 12}, "agg": {"fn": "count"}, "cmp": ">=", "value": 1}
            sp = FS.build_spec({"version": 2, "rules": [rule], "key_city_states": []}, None, None)
            h = FS.hints(sp, ctx)["rules"]["r1"]
            self.assertTrue(any("排除" in t for _lv, t in h["notes"]), h)
            self.assertEqual(h["p"] == 0, p0)


if __name__ == "__main__":
    unittest.main()
