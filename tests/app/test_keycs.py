"""Key city states (关键城邦) are guaranteed: setup/keycs.py (fast presence check == full resolution, hit rate, scan
with cap, refusals), roll.py (seed scan: deterministic, count reached, cap; given seeds lacking a key -> skipped rows),
the built-in engine's scan and the rule hints. No game data needed: a small fake gameplay database."""
import argparse
import json
import os
import random
import sqlite3
import sys
import tempfile
import unittest

APP = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), "seedscout", "mapgen", "app")
sys.path.insert(0, APP)
import engine  # noqa: E402
import filterspec as FS  # noqa: E402
import roll  # noqa: E402  (mapgen/roll.py, on sys.path through paths.py)

sys.path.insert(0, os.path.join(os.path.dirname(roll.__file__), "setup"))
import keycs  # noqa: E402
import resolve_players as RP  # noqa: E402

CS = ["CIVILIZATION_CS_%02d" % i for i in range(40)]


class FakeData:
    """The fields of resolve_players.Data that resolve() uses."""

    def __init__(self, n_majors=30, city_states=CS):
        self.civs_of_leader = {"LEADER_%02d" % i: ["CIVILIZATION_%02d" % i] for i in range(n_majors)}
        self.leader_of_civ = {c[0]: l for l, c in self.civs_of_leader.items()}
        self.dup_leaders, self.dup_civs = {}, {}
        self.city_states = list(city_states)
        self.all_majors = [(c[0], l) for l, c in self.civs_of_leader.items()]


DATA = FakeData()
LV = [l for _c, l in DATA.all_majors]


def full_minors(seed, nmaj, human, ncs, excluded=()):
    majors = [{"leader": None} for _ in range(nmaj)]
    majors[0] = {"leader": human, "human": True}
    return [m["civ"] for m in RP.resolve(seed, majors, ncs, DATA, LV, excluded=list(excluded))["minors"]]


def args(**kw):
    d = dict(pairs=None, map_seeds=None, game_seeds=None, count=10)
    d.update(kw)
    return argparse.Namespace(**d)


class FastCheckTest(unittest.TestCase):
    def test_fast_equals_full_resolve(self):
        rnd = random.Random(7)
        configs = [(8, None, 12, ()), (8, "LEADER_03", 12, ()), (12, None, 24, CS[5:8]), (2, None, 4, ()),
                   (24, None, 40, ()), (6, "LEADER_01", 0, ()), (4, None, 99, ())]
        for nmaj, human, ncs, excl in configs:
            kf = keycs.KeyFilter([], DATA.city_states, nmaj, human is not None, ncs, excluded=excl)
            for _ in range(400):
                g = rnd.getrandbits(32)
                self.assertEqual(kf.draw.minors(g), full_minors(g, nmaj, human, ncs, excl), (nmaj, human, ncs, g))
        # free player slots limit the city states: 24 majors -> 62 - 24 = 38 < 40
        self.assertEqual(keycs.KeyFilter([], CS, 24, False, 40).take, 38)

    def test_missing_and_hit_rate(self):
        keys = CS[:2]
        kf = keycs.KeyFilter(keys, CS, 8, False, 12)
        hits = 0
        for g in range(6000):
            miss = kf.missing(g)
            have = set(full_minors(g, 8, None, 12))
            self.assertEqual(miss, [k for k in keys if k not in have])
            self.assertEqual(kf.ok(g), not miss)
            hits += not miss
        p = 12 * 11 / (40 * 39)
        self.assertAlmostEqual(kf.p, p)
        self.assertLess(abs(hits / 6000 - p), 0.02)
        self.assertEqual(keycs.hit_rate(40, 12, 0), 1.0)
        self.assertEqual(keycs.hit_rate(40, 3, 4), 0.0)


class ScanTest(unittest.TestCase):
    def test_deterministic_and_count(self):
        kf = keycs.KeyFilter(CS[:2], CS, 8, False, 12)

        def run(seed):
            rnd, st = random.Random(seed), {}
            return list(keycs.scan(lambda: rnd.getrandbits(32), kf, 25, st)), st
        a, sa = run(5)
        b, sb = run(5)
        self.assertEqual(a, b)
        self.assertEqual(sa, sb)
        self.assertEqual(len(a), 25)
        self.assertTrue(all(kf.ok(g) for g in a))
        self.assertEqual(sa["checked"], 25 + sa["pruned"])
        self.assertGreater(sa["pruned"], 25)              # ~10 % hit rate: many seeds dropped
        self.assertFalse(sa.get("capped"))

    def test_cap(self):
        kf = keycs.KeyFilter(CS[:6], CS, 8, False, 12)    # hit rate ~2.4e-4
        kf.cap = 50
        st = {}
        got = list(keycs.scan(random.Random(1).random, kf, 5, st, derive_game=lambda v: int(v * 2 ** 32)))
        self.assertLess(len(got), 5)
        self.assertTrue(st["capped"])
        self.assertGreaterEqual(keycs.scan_cap(kf.p), keycs.CAP_MIN)
        self.assertEqual(keycs.scan_cap(1e-12), keycs.CAP_MAX)
        self.assertGreaterEqual(keycs.scan_cap(1 / keycs.REFUSE_ATTEMPTS), 20 * keycs.REFUSE_ATTEMPTS)

    def test_problems(self):
        zh = {CS[0]: "城邦零"}.get
        self.assertEqual(keycs.KeyFilter(CS[:3], CS, 8, False, 12).problems(), [])
        p = keycs.KeyFilter(CS[:5], CS, 8, False, 4).problems()
        self.assertTrue(p and "每局只有 4 个城邦" in p[0], p)
        p = keycs.KeyFilter(CS[:5], CS, 58, False, 20).problems()          # 62 - 58 = 4 player slots left
        self.assertTrue(p and "玩家位置上限" in p[0], p)
        p = keycs.KeyFilter(["CIVILIZATION_NOPE"], CS, 8, False, 12).problems()
        self.assertTrue(p and "不在当前模组组合" in p[0], p)
        p = keycs.KeyFilter(CS[:2], CS, 8, False, 12, excluded=[CS[0]]).problems(lambda t: zh(t) or t)
        self.assertTrue(p and "城邦零" in p[0] and "排除" in p[0], p)
        p = keycs.KeyFilter(CS[:10], CS, 8, False, 12).problems()          # C(40,10)/C(12,10) seeds per hit
        self.assertTrue(p and "几乎凑不齐" in p[0], p)
        e = keycs.KeyFilter(CS[:3], CS, 8, False, 12).estimate()
        self.assertEqual((e["k"], e["take"], e["pool"]), (3, 12, 40))
        self.assertAlmostEqual(e["attempts"], 1 / e["p"])


class RollScanTest(unittest.TestCase):
    def G(self, **kw):
        g = dict(script="MOD:Rivers.lua", size="MAPSIZE_STANDARD", human=None, map_options={}, nmaj=8, ncs=12,
                 excl=[], data=DATA, lv=LV, ocean=set(), resolve=RP.resolve, db="testdb", job={"x": 1})
        g.update(kw)
        return g

    def test_without_keys_pairs_unchanged(self):
        """No key city states: the same pairs as before this feature (old make_pairs inlined)."""
        for a in (args(count=7), args(game_seeds="random:5,3,9..11"), args(map_seeds="random:4"),
                  args(map_seeds="5,random:2", game_seeds="random:3")):
            rnd = random.Random(42)
            ms, gs = roll.parse_seeds(a.map_seeds, rnd), roll.parse_seeds(a.game_seeds, rnd)
            if ms is not None and gs is not None:
                old = [(m, g) for m in ms for g in gs]
            elif gs is not None:
                old = [(roll.s32(g + 1), g) for g in gs]
            elif ms is not None:
                old = [(m, roll.s32(m - 1)) for m in ms]
            else:
                old = [(roll.s32(g + 1), g) for g in [roll.s32(rnd.getrandbits(32)) for _ in range(a.count)]]
            self.assertEqual(roll.make_pairs(a, random.Random(42)), old)

    def test_random_scan(self):
        kf = keycs.KeyFilter(CS[:2], CS, 8, False, 12)
        for a in (args(count=12), args(map_seeds="777", game_seeds="random:12"), args(map_seeds="random:12"),
                  args(game_seeds="random:12")):
            st1, st2 = {}, {}
            p1 = list(roll.iter_pairs(a, random.Random(9), kf, st1))
            p2 = list(roll.iter_pairs(a, random.Random(9), kf, st2))
            self.assertEqual(p1, p2)                       # same rng seed -> same seeds (resume)
            self.assertEqual(len(p1), 12)
            self.assertTrue(all(chk for _m, _g, chk in p1))
            for m, g, _ in p1:
                self.assertTrue(set(CS[:2]) <= set(full_minors(g, 8, None, 12)))
            self.assertGreater(st1["pruned"], 0)
            if a.map_seeds == "777":
                self.assertTrue(all(m == 777 for m, _g, _ in p1))
            else:
                self.assertTrue(all(m == roll.s32(g + 1) for m, g, _ in p1))

    def test_jobs_given_and_random(self):
        kf = keycs.KeyFilter(CS[:2], CS, 8, False, 12)
        pairs = ["%d:%d" % (g + 1, g) for g in range(40)]
        a = args(pairs=",".join(pairs))
        scan = keycs.ScanLog(os.path.join(tempfile.mkdtemp(), "key_scan.json"), kf, None)
        out = list(roll.iter_jobs(a, random.Random(1), self.G(), {}, kf, scan))
        self.assertEqual(len(out), 40)                     # given seeds: every pair gives a row or a job
        skipped = [r for r in out if r.get("status") == "skipped"]
        jobs = [r for r in out if "status" not in r]
        self.assertTrue(skipped and jobs)
        for r in skipped:
            self.assertTrue(r["skip_reason"].startswith("缺少关键城邦："), r["skip_reason"])
            self.assertEqual(r["missing_key_city_states"], kf.missing(r["game_seed"]))
            self.assertTrue(r["missing_key_city_states"])
        for j in jobs:
            self.assertTrue(set(CS[:2]) <= {x["civ"] for x in j["players"]["minors"]})
            self.assertEqual(j["x"], 1)
        d = scan.data(True)
        self.assertEqual((d["given"], d["given_skipped"], d["checked"], d["skipped"]), (40, len(skipped), 40, len(skipped)))
        self.assertIn("检查了 40 个种子，跳过 %d 个" % len(skipped), scan.summary())
        # resume: rows already done are neither generated nor skipped again
        done = {r["key"]: r for r in out[:10] if "status" in r}
        done.update({r["key"]: dict(status="pass") for r in out[:10] if "status" not in r})
        again = list(roll.iter_jobs(a, random.Random(1), self.G(), done, kf, None))
        self.assertEqual([r["key"] for r in again], [r["key"] for r in out[10:]])
        # random seeds: no skipped rows, only jobs
        scan = keycs.ScanLog(os.path.join(tempfile.mkdtemp(), "key_scan.json"), kf, 15)
        out = list(roll.iter_jobs(args(count=15), random.Random(3), self.G(), {}, kf, scan))
        self.assertEqual(len(out), 15)
        self.assertTrue(all("status" not in j for j in out))
        d = scan.data(True)
        self.assertEqual(d["found"], 15)
        self.assertEqual(d["checked"], 15 + d["skipped"])

    def test_cap_stops_short(self):
        kf = keycs.KeyFilter(CS[:6], CS, 8, False, 12)
        kf.cap = 30
        scan = keycs.ScanLog(os.path.join(tempfile.mkdtemp(), "key_scan.json"), kf, 5)
        out = list(roll.iter_jobs(args(count=5), random.Random(3), self.G(), {}, kf, scan))
        self.assertLess(len(out), 5)
        scan.write(final=True)
        with open(scan.path, encoding="utf-8") as f:
            d = json.load(f)
        self.assertTrue(d["capped"] and d["final"])
        self.assertIn("已停止寻找", scan.summary())

    def test_planned_count(self):
        self.assertEqual(roll.planned_count(args(count=9)), 9)
        self.assertEqual(roll.planned_count(args(map_seeds="5", game_seeds="random:4")), 4)
        self.assertEqual(roll.planned_count(args(game_seeds="1..3,random:2")), 5)
        self.assertIsNone(roll.planned_count(args(pairs="1:2")))


class LocalEngineScanTest(unittest.TestCase):
    def db(self):
        d = tempfile.mkdtemp()
        p = os.path.join(d, "DebugGameplay.sqlite")
        c = sqlite3.connect(p)
        c.execute("create table Civilizations (CivilizationType text, StartingCivilizationLevelType text)")
        c.executemany("insert into Civilizations values (?, ?)",
                      [(x, "CIVILIZATION_LEVEL_CITY_STATE") for x in CS] + [("CIVILIZATION_00", "CIVILIZATION_LEVEL_FULL_CIV")])
        c.commit()
        c.close()
        return d, p

    def test_required_keys(self):
        f = {"key_city_states": CS[:2]}
        self.assertEqual(engine.required_keys({"filter": f, "require_keys": True}), CS[:2])
        self.assertEqual(engine.required_keys({"filter": f}), [])               # runs made before the check
        self.assertEqual(engine.required_keys({"filter": f, "require_keys": False}), [])

    def test_scan_pairs(self):
        d, db = self.db()
        self.assertEqual(engine.run_city_states(db), CS)
        for mode in ("random", "fixed_map"):
            spec = {"filter": {"key_city_states": CS[:2]}, "require_keys": True, "majors": 8, "human": None,
                    "city_states": 12, "paths": {"gameplay_db": db},
                    "seeds": {"mode": mode, "count": 6, "map_seed": 1234}}
            a = list(engine.LocalEngine._scan_pairs(d, spec, {"rng_seed": 77}))
            b = list(engine.LocalEngine._scan_pairs(d, spec, {"rng_seed": 77}))
            self.assertEqual(a, b)
            self.assertEqual(len(a), 6)
            kf = engine.key_filter(spec)
            self.assertTrue(all(kf.ok(g) for _m, g in a))
            if mode == "fixed_map":
                self.assertTrue(all(m == 1234 for m, _g in a))
            ks = engine.read_key_scan(d)
            self.assertTrue(ks["final"])
            self.assertEqual(ks["found"], 6)


class HintTest(unittest.TestCase):
    LISTS = {"map_sizes": {"MAPSIZE_HUGE": {"W": 106, "H": 66, "natural_wonders": 7}},
             "natural_wonders": [], "city_states": [{"key": c, "cat": "TRADE"} for c in CS]}

    def test_key_city_states_certain(self):
        rule = {"sel": {"kind": "city_state", "key": True}, "region": {"r": 12}, "agg": {"fn": "count"}, "cmp": ">=",
                "value": 1}
        out = {}
        for keys in ([CS[0]], CS[:3]):
            sp = FS.build_spec({"version": 2, "rules": [rule], "key_city_states": keys}, None, None)
            h = FS.hints(sp, FS.hint_context(self.LISTS, "MAPSIZE_HUGE", 12, 24, keys))["rules"]["r1"]
            self.assertTrue(any("每张图都有" in t for _lv, t in h["notes"]), h)
            self.assertFalse(any("出现在本局的概率" in t for _lv, t in h["notes"]), h)
            out[len(keys)] = h["p"]
        self.assertGreater(out[3], out[1])                 # three certain city states: more likely one is near
        # a named non-key city state is still random
        rule2 = dict(rule, sel={"kind": "city_state", "types": [CS[5]]})
        sp = FS.build_spec({"version": 2, "rules": [rule2], "key_city_states": [CS[0]]}, None, None)
        h = FS.hints(sp, FS.hint_context(self.LISTS, "MAPSIZE_HUGE", 12, 24, [CS[0]]))["rules"]["r1"]
        self.assertTrue(any("非关键城邦出现在本局的概率" in t for _lv, t in h["notes"]), h)


if __name__ == "__main__":
    unittest.main()
