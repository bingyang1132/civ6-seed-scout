"""Rule evaluator (filters.py version 2) unit tests on a small synthetic world table."""
import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
SCOUT = os.path.join(os.path.dirname(os.path.dirname(HERE)), "seedscout", "mapgen", "scout")
sys.path.insert(0, SCOUT)

import analyze as A  # noqa: E402
import filters as F  # noqa: E402

L, W, R, FR, HI, MT = A.F_LAND, A.F_WALK, A.F_RIVER, A.F_FRESH, A.F_HILLS, A.F_MOUNTAIN
LM, CO, FO = A.F_LANDMASS, A.F_CONTINENT, A.F_FOREIGN
HOME = L | W | LM | CO


def plot(d, terrain="TERRAIN_GRASS", feature="", resource="", flags=HOME, food=2, prod=1):
    return [d, terrain, feature, resource, flags, food, prod, 0, 0, 0, 0]


def world():
    """Start at distance 0. Iron x2 (ring 2, 3), horses x1 (ring 4, overseas), stone x1 (ring 3, hidden=False),
    niter x2 (strategic, metallurgy, ring 5), marble x2 (luxury, construction, ring 6), sea at 4, foreign land at 7."""
    plots = [
        plot(0, flags=HOME | R | FR),
        plot(1, flags=HOME | FR, feature="FEATURE_FOREST"),
        plot(2, resource="RESOURCE_IRON", flags=HOME | HI, prod=3),
        plot(3, resource="RESOURCE_IRON", flags=HOME),
        plot(3, resource="RESOURCE_STONE", flags=HOME),
        plot(4, terrain="TERRAIN_COAST", flags=A.F_SEA, food=1, prod=0),
        plot(4, resource="RESOURCE_HORSES", flags=L | FO),          # land, not same landmass, foreign
        plot(5, resource="RESOURCE_NITER", flags=HOME),
        plot(5, resource="RESOURCE_NITER", flags=HOME),
        plot(5, terrain="TERRAIN_GRASS_MOUNTAIN", flags=L | MT | LM | CO),
        plot(6, resource="RESOURCE_MARBLE", flags=HOME),
        plot(6, resource="RESOURCE_MARBLE", flags=HOME),
        plot(7, flags=L | FO),
    ]
    res = {"RESOURCE_IRON": {"class": "bonus", "usages": ["METALLURGY"], "hidden": False},
           "RESOURCE_STONE": {"class": "bonus", "usages": ["CONSTRUCTION"], "hidden": False},
           "RESOURCE_HORSES": {"class": "bonus", "usages": [], "hidden": False},
           "RESOURCE_NITER": {"class": "strategic", "usages": ["METALLURGY"], "hidden": True},
           "RESOURCE_MARBLE": {"class": "luxury", "usages": ["CONSTRUCTION"], "hidden": False}}
    ents = {"cs": [[4, "CIVILIZATION_KABUL", "MILITARISTIC", HOME], [12, "CIVILIZATION_GENEVA", "SCIENTIFIC", L | FO]],
            "major": [[9, "CIVILIZATION_ROME", "", HOME]],
            "wonder": [[8, "FEATURE_EVEREST", "", HOME | W]],
            "goody": [[2, "IMPROVEMENT_GOODY_HUT", "", HOME], [11, "IMPROVEMENT_GOODY_HUT", "", HOME]]}
    return {"v": 1, "radius": 15, "plots": plots, "res": res, "ents": ents,
            "nearest": {"sea": 4, "ocean": 20, "lake": None, "salt": 4, "river": 0, "foreign": 4},
            "start": {"walk_region": 120, "landmass": 300}, "usages": True}


def rule(kind, r=7, fn="count", cmp=">=", value=1, frm=0, reach="any", mode="hard", **sel):
    agg = {"fn": fn}
    if "copies" in sel:
        agg["copies"] = sel.pop("copies")
    if "yld" in sel:
        agg["yield"] = sel.pop("yld")
    x = {"sel": dict(kind=kind, **sel), "region": {"r": r, "from": frm, "reach": reach}, "agg": agg,
         "cmp": cmp, "value": value, "mode": mode}
    for k in ("weight", "soft", "value2", "id"):
        if k in sel:
            x[k] = sel.pop(k)
    x["sel"] = dict(kind=kind, **sel)
    return x


def spec(*rules):
    return F.upgrade({"version": 2, "rules": list(rules)})


def ev(*rules, keys=()):
    return F.evaluate_world(world(), spec(*rules), keys)


def val(r, keys=()):
    return F.eval_rule(world(), F.clean_rules([r])[0], keys)


class AggregateTest(unittest.TestCase):
    def test_count_distinct_nearest(self):
        self.assertEqual(val(rule("resource", r=7))["value"], 8)
        self.assertEqual(val(rule("resource", r=7, fn="distinct"))["value"], 5)
        self.assertEqual(val(rule("resource", r=7, fn="nearest", types=["RESOURCE_STONE"], cmp="<="))["value"], 3)
        self.assertEqual(val(rule("resource", r=3, frm=3))["value"], 2)            # ring 3 only
        self.assertEqual(val(rule("resource", r=15, types=["RESOURCE_GOLD"], fn="nearest", cmp="<="))["value"], None)

    def test_distinct_with_min_copies(self):
        r = rule("resource", r=7, fn="distinct_min", copies=2)
        self.assertEqual(val(r)["value"], 3)                       # iron, niter, marble (horses/stone single)
        r = rule("resource", r=7, fn="distinct_min", copies=2, usages=["CONSTRUCTION", "METALLURGY"],
                 not_classes=["strategic"])
        self.assertEqual(val(r)["value"], 2)                       # iron, marble; niter excluded as strategic
        r = rule("resource", r=5, fn="distinct_min", copies=2, usages=["CONSTRUCTION", "METALLURGY"],
                 not_classes=["strategic"])
        self.assertEqual(val(r)["value"], 1)                       # marble is at ring 6
        r = rule("resource", r=7, fn="distinct_min", copies=3)
        self.assertEqual(val(r)["value"], 0)

    def test_classes_and_hidden(self):
        self.assertEqual(val(rule("resource", r=7, classes=["strategic"]))["value"], 2)
        self.assertEqual(val(rule("resource", r=7, classes=["strategic"], hidden=False))["value"], 0)
        self.assertEqual(val(rule("resource", r=7, classes=["luxury", "bonus"]))["value"], 6)

    def test_sum_and_plot_yield(self):
        self.assertEqual(val(rule("plot", r=2, fn="sum", yld="production"))["value"], 1 + 1 + 3)
        self.assertEqual(val(rule("plot", r=3, yield_min={"production": 3}))["value"], 1)
        self.assertEqual(val(rule("plot", r=4, land="water"))["value"], 1)

    def test_terrain_water_river_fresh_foreign(self):
        self.assertEqual(val(rule("terrain", r=7, shapes=["mountain"]))["value"], 1)
        self.assertEqual(val(rule("terrain", r=7, shapes=["hills"]))["value"], 1)
        self.assertEqual(val(rule("water", r=9, fn="nearest", cmp="<=", value=9, classes=["sea", "ocean"]))["value"], 4)
        self.assertEqual(val(rule("river", r=0))["value"], 1)
        self.assertEqual(val(rule("fresh", r=1))["value"], 2)
        self.assertEqual(val(rule("foreign", r=7, fn="nearest", cmp="<="))["value"], 4)
        self.assertEqual(val(rule("feature", r=3, types=["FEATURE_FOREST"]))["value"], 1)

    def test_nearest_beyond_stored_radius_uses_whole_map_shortcut(self):
        r = rule("water", r=30, fn="nearest", cmp="<=", value=25, classes=["ocean"])
        self.assertEqual(val(r)["value"], 20)
        r = rule("resource", r=15, fn="nearest", cmp="<=")
        self.assertIsNone(val(r)["detail"])

    def test_entities(self):
        self.assertEqual(val(rule("wonder", r=8))["value"], 1)
        self.assertEqual(val(rule("wonder", r=7))["value"], 0)
        self.assertEqual(val(rule("city_state", r=15))["value"], 2)
        self.assertEqual(val(rule("city_state", r=15, categories=["SCIENTIFIC"]))["value"], 1)
        self.assertEqual(val(rule("city_state", r=15, key=True), keys={"CIVILIZATION_GENEVA"})["value"], 1)
        self.assertEqual(val(rule("city_state", r=15, key=True))["value"], 0)
        self.assertEqual(val(rule("major", r=20, fn="nearest", cmp="<="))["value"], 9)
        self.assertEqual(val(rule("goody", r=9))["value"], 1)
        self.assertEqual(val(rule("start", prop="walk_region", fn="value"))["value"], 120)

    def test_reach(self):
        self.assertEqual(val(rule("resource", r=7, types=["RESOURCE_HORSES"], reach="landmass"))["value"], 0)
        self.assertEqual(val(rule("resource", r=7, types=["RESOURCE_HORSES"], reach="overseas"))["value"], 1)
        self.assertEqual(val(rule("resource", r=7, types=["RESOURCE_IRON"], reach="land"))["value"], 2)
        self.assertEqual(val(rule("city_state", r=15, reach="land"))["value"], 1)

    def test_comparisons(self):
        self.assertTrue(val(rule("resource", r=7, cmp="=", value=8))["pass"])
        self.assertTrue(val(rule("resource", r=7, cmp="between", value=5, value2=8))["pass"])
        self.assertFalse(val(rule("resource", r=7, cmp="between", value=9, value2=12))["pass"])
        self.assertFalse(val(rule("resource", r=7, cmp="<=", value=7))["pass"])
        # nearest with nothing found = infinitely far: ">=" passes, "<=" fails
        self.assertTrue(val(rule("resource", r=15, types=["RESOURCE_GOLD"], fn="nearest", cmp=">=", value=5))["pass"])
        self.assertFalse(val(rule("resource", r=15, types=["RESOURCE_GOLD"], fn="nearest", cmp="<=", value=5))["pass"])

    def test_usages_unavailable_fails_with_reason(self):
        w = dict(world(), usages=False)
        r = F.clean_rules([rule("resource", r=7, usages=["CONSTRUCTION"])])[0]
        out = F.eval_rule(w, r)
        self.assertFalse(out["pass"])
        self.assertIn("用途", out["detail"])


class SpecTest(unittest.TestCase):
    def test_or_group(self):
        g = {"any": [rule("wonder", r=3), rule("water", r=9, fn="nearest", cmp="<=", value=9)]}
        out = ev(g)
        self.assertTrue(out["pass"])
        g = {"any": [rule("wonder", r=3), rule("water", r=2, fn="nearest", cmp="<=", value=2)]}
        out = ev(g)
        self.assertFalse(out["pass"])
        self.assertTrue(out["fails"][0].startswith("任一条件都不满足"))
        # compact row: both members, then the group itself
        self.assertEqual([e[0] for e in out["rules"]], ["r2", "r3", "r1"])
        self.assertEqual([e[1] for e in out["rules"]], [0, 0, 0])

    def test_group_members_forced_hard_and_no_nesting(self):
        s = spec({"any": [rule("wonder", r=3, mode="soft", weight=5)]})
        self.assertEqual(s["rules"][0]["any"][0]["mode"], "hard")
        with self.assertRaises(F.RuleError):
            spec({"any": [{"any": [rule("wonder", r=3)]}]})

    def test_disabled_rules_skipped(self):
        r = rule("wonder", r=3)
        r["on"] = False
        out = ev(r)
        self.assertTrue(out["pass"])
        self.assertEqual(out["rules"], [])

    def test_soft_scoring(self):
        out = ev(rule("resource", r=7, mode="soft", weight=2.5, soft="per"),           # 8 resources x 2.5
                 rule("wonder", r=8, mode="soft", weight=10),                          # pass +10
                 rule("wonder", r=3, mode="soft", weight=10),                          # fail +0
                 rule("major", r=19, fn="nearest", cmp="<=", value=19, mode="soft", weight=20, soft="per"))
        self.assertTrue(out["pass"])                                                   # soft never rejects
        self.assertAlmostEqual(out["score"], 20 + 10 + 0 + 20 * (20 - 9) / 20, places=1)
        out = ev(rule("wonder", r=3), rule("resource", r=7, mode="soft", weight=1, soft="per"))
        self.assertFalse(out["pass"])
        self.assertEqual(out["score"], 8)

    def test_clean_rules_rejects(self):
        bad = [
            rule("resource", r=99),                                  # beyond stored radius
            rule("resource", r=5, frm=6),                            # from > r
            rule("resource", fn="sum"),                              # aggregate not allowed for kind
            rule("water", reach="land"),                             # reach not supported
            rule("resource", cmp="between", value=5, value2=2),
            rule("resource", cmp="!="),
            rule("resource", classes=["shiny"]),
            rule("resource", types=["iron"]),                        # type names are upper-case game types
            dict(rule("resource"), extra=1),
            {"sel": {"kind": "dragon"}},
            rule("resource", fn="distinct_min", copies=0),
        ]
        for b in bad:
            with self.assertRaises(F.RuleError, msg=repr(b)):
                F.clean_rules([b])
        with self.assertRaises(F.RuleError):
            F.clean_rules([rule("goody")] * (F.MAX_RULES + 1))
        with self.assertRaises(F.RuleError):
            F.clean_rules([rule("resource", types=["RESOURCE_NOPE"])], valid={"resources": {"RESOURCE_IRON"}})
        with self.assertRaises(F.RuleError):
            F.upgrade({"version": 3, "rules": []})

    def test_ids_unique(self):
        rs = F.clean_rules([dict(rule("goody"), id="a"), dict(rule("goody"), id="a"), rule("goody")])
        self.assertEqual(len({r["id"] for r in rs}), 3)


class LegacyConversionTest(unittest.TestCase):
    def test_legacy_conditions_become_rules(self):
        legacy = {"require": {"foreign_continent_within": 5, "sea_within": 8, "industry_categories": ["METALLURGY"],
                              "industry_within": 7, "industry_min_types": 1, "min_wonders": 1, "wonders_within": 10},
                  "score": {"key_cs": 0, "foreign_continent_r5": 20}}
        self.assertTrue(F.is_legacy(legacy))
        s = F.upgrade(legacy)
        self.assertEqual(s["version"], 2)
        hard = [r for r in s["rules"] if r["mode"] == "hard"]
        kinds = sorted(r["sel"]["kind"] for r in hard)
        self.assertEqual(kinds, ["foreign", "resource", "water", "wonder"])
        soft = [r for r in s["rules"] if r["mode"] == "soft"]
        self.assertTrue(all(r["weight"] for r in soft))
        self.assertFalse(any(r["sel"]["kind"] == "city_state" for r in soft))       # weight 0 dropped
        out = F.evaluate_world(world(), s)
        self.assertTrue(out["pass"])                    # foreign 4<=5, sea 4<=8, iron x2, wonder at 8
        legacy["require"]["sea_within"] = 3
        self.assertFalse(F.evaluate_world(world(), F.upgrade(legacy))["pass"])

    def test_default_spec(self):
        s = F.load_spec(None)
        self.assertTrue(s["rules"])
        self.assertTrue(all(r["mode"] == "soft" for r in s["rules"]))


class ProbeStatsTest(unittest.TestCase):
    def test_probe_round_trip(self):
        w = world()
        code = F.encode_probe(w)
        self.assertTrue(code.startswith("WP1:"))
        self.assertEqual(F.decode_probe(code), w)

    def test_probe_rejects_malformed(self):
        import base64
        import json
        import zlib
        code = F.encode_probe(world())
        for bad in (None, "", "XX1:abc", code[:-10], "WP1:!!!!",
                    "WP1:" + base64.b64encode(zlib.compress(b'{"v":1}')).decode(),
                    "WP1:" + base64.b64encode(zlib.compress(json.dumps(dict(world(), plots=[[1, 2]])).encode())).decode()):
            with self.assertRaises(F.RuleError, msg=repr(bad)[:40]):
                F.decode_probe(bad)

    def test_rule_stats_bottleneck_and_joint(self):
        s = spec(dict(rule("wonder", r=3), id="a"), dict(rule("goody", r=9), id="b"),
                 dict(rule("resource", r=7, mode="soft", weight=1, soft="per"), id="c"))
        rows = [{"rules": [["a", 0, 0, 0], ["b", 1, 1, 0], ["c", 1, 8, 8]]},
                {"rules": [["a", 0, 0, 0], ["b", 0, 0, 0], ["c", 1, 3, 3]]},
                {"rules": [["a", 1, 2, 0], ["b", 1, 1, 0], ["c", 1, 5, 5]]},
                {"status": "skipped"}]
        st = F.rule_stats(s["rules"], rows)
        self.assertEqual((st["n"], st["passed"]), (3, 1))
        self.assertEqual(st["rules"]["a"]["only"], 1)        # only row 1 fails solely on a
        self.assertEqual(st["rules"]["b"]["only"], 0)
        self.assertEqual(st["rules"]["a"]["passed"], 1)
        self.assertEqual((st["rules"]["c"]["min"], st["rules"]["c"]["median"], st["rules"]["c"]["max"]), (3, 5, 8))

    def test_early_rules(self):
        s = {"version": 2, "rules": [
            dict(rule("wonder", r=5), id="w"),
            dict(rule("water", r=9, fn="nearest", cmp="<="), id="sea"),
            dict(rule("resource", r=7), id="res"),
            dict(rule("goody", r=9), id="hut"),
            dict(rule("city_state", r=9, reach="land"), id="csl"),
            dict(rule("feature", r=5, mode="soft", weight=1), id="soft"),
            {"id": "g", "any": [rule("foreign", r=5), rule("river", r=0)]},
            {"id": "g2", "any": [rule("foreign", r=5), rule("fresh", r=0)]}]}
        e = F.early_rules(s)
        self.assertEqual(e["early"], ["w", "sea", "g"])
        self.assertEqual(e["late"], ["res", "hut", "csl", "g2"])
        self.assertNotIn("soft", e["stages"])


class DescribeTest(unittest.TestCase):
    def test_sentences(self):
        r = F.clean_rules([rule("resource", r=7, fn="distinct_min", copies=2, usages=["CONSTRUCTION"],
                                not_classes=["strategic"])])[0]
        t = F.describe_rule(r)
        self.assertIn("7环内", t)
        self.assertIn("不含战略", t)
        self.assertIn("同种≥2", t)
        g = F.upgrade({"version": 2, "rules": [{"any": [rule("wonder", r=3), rule("goody", r=2)]}]})["rules"][0]
        self.assertTrue(F.describe_item(g).startswith("任一："))


if __name__ == "__main__":
    unittest.main()
