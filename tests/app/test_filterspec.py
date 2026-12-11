import json
import os
import re
import sys
import unittest

APP = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), "seedscout", "mapgen", "app")
sys.path.insert(0, APP)
SCOUT = os.path.join(os.path.dirname(APP), "scout")
sys.path.insert(0, SCOUT)
import filterspec  # noqa: E402


class LegacyFormTest(unittest.TestCase):
    """Version-1 request forms (old presets, last requests, favourites) still load: legacy_spec() keeps the old form
    semantics and filters.convert_legacy() turns the result into rules."""

    def test_fields_cover_scout_legacy_keys(self):
        import filters
        mine = {f["key"] for f in filterspec.LEGACY_FIELDS}
        self.assertEqual(mine, set(filters.LEGACY_KEYS))
        doc_keys = set(re.findall(r'"([a-z0-9_]+)":', filters.__doc__.split('their keys:', 1)[1].split('"score": {weights')[0]))
        self.assertEqual(doc_keys - {"require"}, mine)
        self.assertEqual(set(filterspec.LEGACY_SCORE_KEYS), set(filters.DEFAULT_SCORE))

    def test_build_empty(self):
        sp = filterspec.legacy_spec({})
        self.assertTrue(all(v is None for k, v in sp["require"].items() if k not in ("fresh_within", "mountain_within",
                                                                                     "wonders_within", "strategic_within")))
        self.assertEqual(sp["key_city_states"], [])
        v2 = filterspec.build_spec({"require": {}, "score": {}})
        self.assertEqual(v2["version"], 2)
        self.assertTrue(v2["rules"] and all(r["mode"] == "soft" for r in v2["rules"]))   # default weights -> soft

    def test_build_values(self):
        sp = filterspec.legacy_spec({"require": {"sea_within": "9", "coastal": "yes", "river": "no", "fresh_water": "",
                                                 "min_ring3_production": 30, "key_cs_within": 15},
                                     "key_city_states": ["CIVILIZATION_CSE_HAVANA"], "score": {"key_cs": "50"}})
        r = sp["require"]
        self.assertEqual((r["sea_within"], r["coastal"], r["river"], r["fresh_water"]), (9, True, False, None))
        self.assertEqual((r["key_cs_within"], r["key_cs_min_count"]), (15, 1))
        self.assertEqual(sp["score"]["key_cs"], 50.0)
        v2 = filterspec.build_spec({"require": {"sea_within": "9", "coastal": "yes", "river": "no",
                                                "min_ring3_production": 30, "key_cs_within": 15},
                                    "key_city_states": ["CIVILIZATION_CSE_HAVANA"], "score": {"key_cs": "50"}},
                                   valid_city_states={"CIVILIZATION_CSE_HAVANA"})
        hard = [r for r in v2["rules"] if r["mode"] == "hard"]
        kinds = sorted(r["sel"]["kind"] for r in hard)
        self.assertEqual(kinds, ["city_state", "plot", "river", "water", "water"])
        cs = next(r for r in hard if r["sel"]["kind"] == "city_state")
        self.assertEqual((cs["region"]["r"], cs["value"], cs["sel"]["key"]), (15, 1, True))
        soft_cs = next(r for r in v2["rules"] if r["mode"] == "soft" and r["sel"]["kind"] == "city_state")
        self.assertEqual(soft_cs["weight"], 50.0)

    def test_key_cs_conditions_need_keys(self):
        sp = filterspec.legacy_spec({"require": {"key_cs_within": 15, "key_cs_land_reachable": True}})
        self.assertIsNone(sp["require"]["key_cs_within"])
        self.assertIsNone(sp["require"]["key_cs_land_reachable"])

    def test_rejects(self):
        for form in ({"require": {"sea_within": "x"}}, {"require": {"sea_within": 999}},
                     {"require": {"coastal": "maybe"}}, {"require": {"sea_within": 1}, "key_city_states": "CIVILIZATION_A"},
                     {"require": {}, "score": {"key_cs": "abc"}}):
            with self.assertRaises(filterspec.SpecError, msg=form):
                filterspec.build_spec(form)
        with self.assertRaises(filterspec.SpecError):
            filterspec.build_spec({"require": {}, "key_city_states": ["CIVILIZATION_NOPE"]},
                                  valid_city_states={"CIVILIZATION_A"})

    def test_upgrade_form_never_raises(self):
        u = filterspec.upgrade_form({"require": {"sea_within": "x"}})
        self.assertEqual((u["version"], u["rules"]), (2, []))
        self.assertIn("upgrade_error", u)
        u = filterspec.upgrade_form({"require": {"sea_within": 9}, "key_city_states": [], "score": {}})
        self.assertTrue(u["upgraded"])
        self.assertTrue(any(r["sel"]["kind"] == "water" and r["mode"] == "hard" for r in u["rules"]))
        self.assertEqual(filterspec.upgrade_form(None)["rules"], [])

    def test_describe(self):
        sp = filterspec.build_spec({"require": {"sea_within": 9}, "score": {k: 0 for k in filterspec.LEGACY_SCORE_KEYS}})
        self.assertIn("9", filterspec.describe(sp))
        self.assertEqual(filterspec.describe(filterspec.build_spec({"version": 2, "rules": []})), "无条件（全部通过）")

    VALID = {"industry_categories": {"CONSTRUCTION", "METALLURGY"}, "natural_wonders": {"FEATURE_EVEREST"},
             "strategic_resources": {"RESOURCE_HORSES", "RESOURCE_IRON"},
             "resources": {"RESOURCE_HORSES", "RESOURCE_IRON", "RESOURCE_STONE"}, "features": {"FEATURE_FOREST"},
             "terrains": {"TERRAIN_GRASS"}, "city_states": {"CIVILIZATION_AKKAD"}}

    def test_hid_fields(self):
        sp = filterspec.legacy_spec({"require": {"industry_categories": ["CONSTRUCTION", "METALLURGY", "CONSTRUCTION"],
                                                 "industry_min_types": "2", "required_wonders": ["FEATURE_EVEREST"],
                                                 "strategic_min": {"RESOURCE_HORSES": "2", "RESOURCE_IRON": ""}}},
                                    valid_lists=self.VALID)
        r = sp["require"]
        self.assertEqual(r["industry_categories"], ["CONSTRUCTION", "METALLURGY"])
        self.assertEqual((r["industry_within"], r["industry_min_copies"], r["industry_min_types"]), (7, 2, 2))
        self.assertTrue(r["industry_count_hidden"])
        self.assertEqual(r["strategic_min"], {"RESOURCE_HORSES": 2})
        v2 = filterspec.build_spec({"require": dict(r), "score": {}}, valid_lists=self.VALID)
        ind = [x for x in v2["rules"] if x["mode"] == "hard" and x["sel"]["kind"] == "resource" and x["sel"].get("usages")]
        self.assertEqual(len(ind), 1)
        self.assertEqual((ind[0]["agg"], ind[0]["value"], ind[0]["region"]["r"]), ({"fn": "distinct_min", "copies": 2}, 2, 7))
        self.assertNotIn("not_classes", ind[0]["sel"])          # old presets keep their meaning (strategic counted)
        d = filterspec.describe(v2, list_names={"industry_categories": {"CONSTRUCTION": "建造", "METALLURGY": "冶金"}})
        self.assertIn("建造/冶金", d)
        r = filterspec.legacy_spec({"require": {"industry_min_types": 3}}, valid_lists=self.VALID)["require"]
        self.assertTrue(all(r[k] is None for k in r if k.startswith("industry_")))

    def test_hid_fields_rejected(self):
        for req, vl in (({"industry_categories": ["NOPE"]}, self.VALID),
                        ({"industry_categories": "CONSTRUCTION"}, self.VALID),
                        ({"strategic_min": {"RESOURCE_GOLD": 1}}, self.VALID),
                        ({"strategic_min": {"RESOURCE_IRON": 101}}, self.VALID),
                        ({"strategic_min": ["RESOURCE_IRON"]}, self.VALID),
                        ({"required_wonders": ["FEATURE_X"]}, self.VALID),
                        ({"industry_categories": ["CONSTRUCTION"], "industry_within": 13}, self.VALID)):
            with self.assertRaises(filterspec.SpecError, msg=req):
                filterspec.build_spec({"require": req}, valid_lists=vl)
        with self.assertRaises(filterspec.SpecError):        # non-HID database: usages cannot be chosen
            filterspec.build_spec({"require": {"industry_categories": ["CONSTRUCTION"]}},
                                  valid_lists=dict(self.VALID, industry_categories=set()))

    def test_count_bounds(self):
        r = filterspec.legacy_spec({"require": {"min_fresh_plots": "4", "max_mountains": "2"}})["require"]
        self.assertEqual((r["fresh_within"], r["min_fresh_plots"], r["max_fresh_plots"]), (5, 4, None))
        self.assertEqual((r["mountain_within"], r["max_mountains"]), (5, 2))
        with self.assertRaises(filterspec.SpecError):
            filterspec.build_spec({"require": {"min_fresh_plots": 1, "fresh_within": 13}})
        v2 = filterspec.build_spec({"require": {"min_fresh_plots": 4}, "score": {k: 0 for k in filterspec.LEGACY_SCORE_KEYS}})
        self.assertIn("第1–5环 淡水陆地格 格数 ≥ 4", filterspec.describe(v2))

    def test_builtin_presets_valid(self):
        for p in filterspec.builtin_presets():
            sp = filterspec.build_spec(p["filter"], valid_lists=self.VALID)
            self.assertTrue(sp["rules"])
        ind = filterspec.build_spec(filterspec.builtin_presets()[0]["filter"], valid_lists=self.VALID)["rules"][0]
        self.assertEqual(ind["sel"]["usages"], ["CONSTRUCTION", "METALLURGY"])
        self.assertEqual(ind["sel"]["not_classes"], ["strategic"])      # the new default excludes strategic resources
        self.assertEqual((ind["region"]["r"], ind["agg"]["copies"]), (7, 2))

    def test_industry_legacy_metric(self):
        import filters
        plots = [{"resource": r, "cats": c, "dist": d, "hidden": h} for r, c, d, h in (
            ("RESOURCE_STONE", ["CONSTRUCTION"], 3, False), ("RESOURCE_STONE", ["CONSTRUCTION"], 7, False),
            ("RESOURCE_IRON", ["CONSTRUCTION", "METALLURGY"], 2, True), ("RESOURCE_IRON", ["CONSTRUCTION", "METALLURGY"], 5, True),
            ("RESOURCE_COPPER", ["METALLURGY", "MINTING"], 4, False), ("RESOURCE_COPPER", ["METALLURGY", "MINTING"], 8, False),
            ("RESOURCE_WHEAT", ["CROPS"], 1, False), ("RESOURCE_WHEAT", ["CROPS"], 1, False))]
        a = {"industry": {"available": True, "plots": plots}}
        req = filterspec.legacy_spec({"require": {"industry_categories": ["CONSTRUCTION", "METALLURGY"],
                                                  "industry_min_types": 2, "industry_min_each": 1}},
                                     valid_lists=self.VALID)["require"]
        m = filters.industry_metrics(a, req)
        self.assertEqual(m["q"], 2)
        self.assertEqual(m["cats"], {"CONSTRUCTION": 2, "METALLURGY": 1})
        req["industry_count_hidden"] = False
        self.assertEqual(filters.industry_metrics(a, req)["cats"], {"CONSTRUCTION": 1, "METALLURGY": 0})


if __name__ == "__main__":
    unittest.main()
