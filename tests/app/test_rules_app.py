"""Rule builder back end: UI catalogue in sync with filters.KINDS, version-2 form validation, templates, SR1 rule
codes and the static feasibility hints."""
import base64
import json
import os
import sys
import unittest
import zlib

APP = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), "seedscout", "mapgen", "app")
sys.path.insert(0, APP)
SCOUT = os.path.join(os.path.dirname(APP), "scout")
sys.path.insert(0, SCOUT)
import filterspec as FS  # noqa: E402
import filters  # noqa: E402

LISTS = {"resources": ["RESOURCE_IRON", "RESOURCE_STONE", "RESOURCE_HORSES", "RESOURCE_MARBLE"],
         "features": ["FEATURE_FOREST"], "terrains": ["TERRAIN_GRASS"], "natural_wonders": ["FEATURE_EVEREST"] * 1,
         "city_states": ["CIVILIZATION_KABUL", "CIVILIZATION_GENEVA"],
         "industry_categories": ["CONSTRUCTION", "METALLURGY"]}
CS = set(LISTS["city_states"])


def form(*rules, keys=()):
    return {"version": 2, "rules": list(rules), "key_city_states": list(keys)}


def r(kind, rr=5, fn="count", cmp=">=", value=1, **sel):
    return {"sel": dict(kind=kind, **sel), "region": {"r": rr}, "agg": {"fn": fn}, "cmp": cmp, "value": value}


class CatalogTest(unittest.TestCase):
    def test_catalog_matches_engine(self):
        cat = FS.ui_catalog()
        self.assertEqual(set(cat["kinds"]), set(filters.KINDS))
        for k, K in filters.KINDS.items():
            ui = cat["kinds"][k]
            self.assertEqual(set(ui["facets"]), set(K["facets"]), k)
            self.assertEqual(ui["aggs"], list(K["aggs"]), k)
            self.assertTrue(ui.get("label") and ui.get("help") and ui.get("group"), k)
            for fk, d in ui["facets"].items():
                if d["type"] == "list":
                    self.assertIn(d["source"], FS.LIST_SOURCES)
        self.assertEqual(set(cat["aggs"]), set(filters.AGGS))
        self.assertEqual(set(cat["cmps"]), set(filters.CMPS))
        self.assertEqual(set(cat["reach"]), set(filters.REACH))
        self.assertEqual(set(cat["modes"]), set(filters.MODES))
        self.assertEqual(set(cat["soft"]), set(filters.SOFT_FNS))
        self.assertEqual(set(cat["yields"]), set(filters.YIELD_KEYS))

    def test_templates_and_presets_are_valid(self):
        keys = set()
        for t in FS.TEMPLATES:
            self.assertNotIn(t["key"], keys)
            keys.add(t["key"])
            FS.build_spec(form(*t["rules"], keys=["CIVILIZATION_KABUL"]), CS, LISTS)
            if t.get("requires"):
                self.assertIn(t["requires"], FS.LIST_SOURCES)
            if t.get("requires_type"):
                self.assertIn(t["requires_type"][0], FS.LIST_SOURCES)
        for b in FS.builtin_presets():
            sp = FS.build_spec(b["filter"], CS, LISTS)
            self.assertTrue(sp["rules"])
        ind = FS.build_spec(form(FS.INDUSTRY_RULE), CS, LISTS)["rules"][0]
        self.assertEqual(ind["sel"]["not_classes"], ["strategic"])
        self.assertEqual((ind["agg"]["fn"], ind["agg"]["copies"], ind["region"]["r"]), ("distinct_min", 2, 7))
        stone = [t for t in FS.TEMPLATES if t["key"] == "stone"][0]
        self.assertEqual(stone["rules"][0]["sel"]["types"], ["RESOURCE_STONE"])


class BuildSpecTest(unittest.TestCase):
    def test_v2_round_trip(self):
        sp = FS.build_spec(form(r("resource", types=["RESOURCE_IRON"]), {"any": [r("wonder"), r("goody")]}), CS, LISTS)
        self.assertEqual(sp["version"], 2)
        self.assertEqual(len(sp["rules"]), 2)
        self.assertEqual(len(sp["rules"][1]["any"]), 2)
        # the built spec is itself a valid form (presets store it back)
        self.assertEqual(FS.build_spec(sp, CS, LISTS)["rules"], sp["rules"])

    def test_rejections(self):
        bad = [
            form(r("resource", types=["RESOURCE_UNOBTANIUM"])),     # not in DB
            form(r("resource", rr=16)),                             # > stored radius
            form(r("wonder", fn="sum")),
            dict(form(), extra=1),
            {"version": 3, "rules": []},
            form(keys=["CIVILIZATION_NOPE"]),
            form(r("city_state", key=True)),                       # key rule without key city states
            form(*[r("goody")] * 41),
            "not a dict",
        ]
        for f in bad:
            with self.assertRaises(FS.SpecError, msg=repr(f)[:80]):
                FS.build_spec(f, CS, LISTS)
        FS.build_spec(form(r("city_state", key=True), keys=["CIVILIZATION_KABUL"]), CS, LISTS)
        # a disabled key rule needs no keys
        off = dict(r("city_state", key=True), on=False)
        FS.build_spec(form(off), CS, LISTS)

    def test_repeated_picks_count_once(self):
        # a request page that could not re-render stored one click per pick: the saved request (last request /
        # preset) holds the same key city state and the same picked type many times
        many = ["CIVILIZATION_GENEVA"] * 40 + ["CIVILIZATION_KABUL", "CIVILIZATION_GENEVA"]
        f = form(r("city_state", types=["CIVILIZATION_KABUL"] * 5, key=True), keys=many)
        sp = FS.build_spec(f, CS, LISTS)               # 42 entries but 2 distinct: not over the limit of 30
        self.assertEqual(sp["key_city_states"], ["CIVILIZATION_GENEVA", "CIVILIZATION_KABUL"])
        self.assertEqual(sp["rules"][0]["sel"]["types"], ["CIVILIZATION_KABUL"])
        # stored forms are cleaned when served back to the page
        self.assertEqual(FS.upgrade_form(f)["key_city_states"], ["CIVILIZATION_GENEVA", "CIVILIZATION_KABUL"])
        # a share code made from such a form decodes clean
        back = FS.parse_rules_code(FS.rules_code(sp), CS, LISTS)
        self.assertEqual(back["key_city_states"], ["CIVILIZATION_GENEVA", "CIVILIZATION_KABUL"])
        with self.assertRaises(FS.SpecError):         # more than 30 distinct ones is still refused
            FS.build_spec(form(keys=["CIVILIZATION_X%d" % i for i in range(31)]))

    def test_usages_need_hid_data(self):
        lists = dict(LISTS, industry_categories=[])
        with self.assertRaises(FS.SpecError):
            FS.build_spec(form(FS.INDUSTRY_RULE), CS, lists)

    def test_describe(self):
        sp = FS.build_spec(form(FS.INDUSTRY_RULE, {"any": [r("wonder"), r("goody")]}), CS, LISTS)
        t = FS.rule_texts(sp, {"industry_categories": {"CONSTRUCTION": "建造", "METALLURGY": "冶金"}})
        self.assertIn("建造/冶金", t["r1"])
        self.assertTrue(t["r2"].startswith("任一："))
        self.assertIn("r3", t)


class CodeTest(unittest.TestCase):
    def test_round_trip(self):
        sp = FS.build_spec(form(FS.INDUSTRY_RULE, r("city_state", key=True), {"any": [r("wonder"), r("goody")]},
                                keys=["CIVILIZATION_GENEVA"]), CS, LISTS)
        code = FS.rules_code(sp)
        self.assertTrue(code.startswith("SR1:"))
        self.assertLess(len(code), 1000)
        back = FS.parse_rules_code(code, CS, LISTS)
        self.assertEqual(back["rules"], sp["rules"])
        self.assertEqual(back["key_city_states"], ["CIVILIZATION_GENEVA"])
        # whitespace / line breaks from chat apps are ignored
        self.assertEqual(FS.parse_rules_code(code[:20] + "\n  " + code[20:], CS, LISTS)["rules"], sp["rules"])

    def test_malformed(self):
        good = FS.rules_code(FS.build_spec(form(r("goody")), CS, LISTS))

        def enc(obj, raw=None):
            b = raw if raw is not None else json.dumps(obj).encode()
            return "SR1:" + base64.urlsafe_b64encode(zlib.compress(b)).decode().rstrip("=")
        bad = [None, 12, "", "SS1:abc", "SR2:" + good[4:], "SR1:", "SR1:$$$", good[:-6], "SR1:" + "A" * 20001,
               enc([1, 2]), enc({"r": "x"}), enc({"r": [], "z": 1}), enc(None, raw=b"\xff\xfe"),
               enc({"r": [r("dragon")]}), enc({"r": [r("goody")], "k": ["CIVILIZATION_NOPE"]}),
               enc(None, raw=b" " * 300000)]
        for c in bad:
            with self.assertRaises(FS.SpecError, msg=repr(c)[:60]):
                FS.parse_rules_code(c, CS, LISTS)


class HintTest(unittest.TestCase):
    LISTS = {"map_sizes": {"MAPSIZE_SMALL": {"W": 74, "H": 46, "natural_wonders": 4},
                           "MAPSIZE_HUGE": {"W": 106, "H": 66, "natural_wonders": 7}},
             "natural_wonders": [{"key": "W%d" % i} for i in range(34)],
             "city_states": [{"key": "CS%d" % i, "cat": "SCIENTIFIC" if i % 2 else "TRADE"} for i in range(72)]}

    def hint(self, size, *rules, keys=()):
        sp = FS.build_spec(form(*rules, keys=keys), None, None)
        return FS.hints(sp, FS.hint_context(self.LISTS, size, 8, 12, keys)), sp

    def test_too_many_wonders_warned(self):
        h, sp = self.hint("MAPSIZE_SMALL", r("wonder", rr=5, value=2))
        x = h["rules"]["r1"]
        self.assertLess(x["p"], 0.05)
        self.assertTrue(any(lv in ("warn", "bad") for lv, _t in x["notes"]))
        self.assertTrue(any("NumNaturalWonders" in t for _lv, t in x["notes"]))
        self.assertAlmostEqual(h["joint"], x["p"])
        # one wonder within 10 rings is common enough
        h, _ = self.hint("MAPSIZE_SMALL", r("wonder", rr=10, value=1))
        self.assertGreater(h["rules"]["r1"]["p"], 0.2)

    def test_impossible(self):
        h, _ = self.hint("MAPSIZE_SMALL", r("wonder", rr=50, value=5))
        self.assertEqual(h["rules"]["r1"]["p"], 0.0)
        self.assertTrue(any(lv == "bad" for lv, _t in h["rules"]["r1"]["notes"]))
        h, _ = self.hint("MAPSIZE_SMALL", r("resource", rr=1, value=8))         # 7 plots within 1 ring
        self.assertEqual(h["rules"]["r1"]["p"], 0.0)

    def test_bigger_map_more_wonders(self):
        small, _ = self.hint("MAPSIZE_SMALL", r("wonder", rr=8, value=1))
        huge, _ = self.hint("MAPSIZE_HUGE", r("wonder", rr=8, value=1))
        self.assertTrue(0 < small["rules"]["r1"]["p"] < 1 and 0 < huge["rules"]["r1"]["p"] < 1)

    def test_joint_and_unknown(self):
        h, _ = self.hint("MAPSIZE_SMALL", r("wonder", rr=10), r("resource", rr=7),
                         dict(r("goody"), mode="soft", weight=2),
                         {"any": [r("wonder", rr=3), r("major", rr=10, fn="nearest", cmp="<=", value=10)]})
        self.assertEqual(h["unknown"], ["r2"])                    # resources have no estimate
        g = h["rules"]["r4"]["p"]
        self.assertTrue(0 < g <= 1)
        self.assertAlmostEqual(h["joint"], h["rules"]["r1"]["p"] * g)


if __name__ == "__main__":
    unittest.main()
