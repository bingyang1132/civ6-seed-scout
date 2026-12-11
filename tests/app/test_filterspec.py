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


class FilterSpecTest(unittest.TestCase):
    def test_fields_cover_scout_filters(self):
        with open(os.path.join(SCOUT, "filter_example.json"), encoding="utf-8") as f:
            ex = json.load(f)
        mine = {f["key"] for f in filterspec.FIELDS}
        self.assertEqual(mine, set(ex["require"]))
        import filters
        doc_keys = set(re.findall(r'^\s+"([a-z0-9_]+)"\s*:', filters.__doc__.split('"require"', 1)[1].split('"score"')[0], re.M))
        doc_keys |= set(re.findall(r'"([a-z0-9_]+)":', filters.__doc__.split('"require"', 1)[1].split('"score"')[0]))
        self.assertTrue(doc_keys <= mine, doc_keys - mine)
        self.assertEqual({s["key"] for s in filterspec.SCORE_FIELDS}, set(filters.DEFAULT_SCORE))
        for s in filterspec.SCORE_FIELDS:
            self.assertEqual(s["default"], filters.DEFAULT_SCORE[s["key"]])

    def test_build_empty(self):
        sp = filterspec.build_spec({})
        self.assertTrue(all(v is None for v in sp["require"].values()))
        self.assertEqual(sp["key_city_states"], [])

    def test_build_values(self):
        sp = filterspec.build_spec({"require": {"sea_within": "9", "coastal": "yes", "river": "no", "fresh_water": "",
                                                "min_ring3_production": 30, "key_cs_within": 15},
                                    "key_city_states": ["CIVILIZATION_CSE_HAVANA"], "score": {"key_cs": "50"}},
                                   valid_city_states={"CIVILIZATION_CSE_HAVANA"})
        r = sp["require"]
        self.assertEqual((r["sea_within"], r["coastal"], r["river"], r["fresh_water"]), (9, True, False, None))
        self.assertEqual(r["key_cs_within"], 15)
        self.assertEqual(r["key_cs_min_count"], 1)
        self.assertEqual(sp["score"]["key_cs"], 50.0)

    def test_key_cs_conditions_need_keys(self):
        sp = filterspec.build_spec({"require": {"key_cs_within": 15, "key_cs_land_reachable": True}})
        self.assertIsNone(sp["require"]["key_cs_within"])
        self.assertIsNone(sp["require"]["key_cs_land_reachable"])

    def test_rejects(self):
        for form in ({"require": {"sea_within": "x"}}, {"require": {"sea_within": 999}}, {"require": {"bogus": 1}},
                     {"require": {"coastal": "maybe"}}, {"key_city_states": "CIVILIZATION_A"},
                     {"score": {"key_cs": "abc"}}):
            with self.assertRaises(filterspec.SpecError, msg=form):
                filterspec.build_spec(form)
        with self.assertRaises(filterspec.SpecError):
            filterspec.build_spec({"key_city_states": ["CIVILIZATION_NOPE"]}, valid_city_states={"CIVILIZATION_A"})

    def test_spec_works_with_scout_filters(self):
        import filters
        sp = filterspec.build_spec({"require": {"sea_within": 9, "fresh_water": "yes", "min_ring3_production": 20}})
        m = {"key_cs": [], "key_cs_in_range": [], "nearest_key_cs": None, "foreign": 4, "sea": 12, "ocean": 15,
             "coastal": False, "river": True, "fresh_water": True, "r3_prod": 25, "r3_food": 40, "nearest_major": 10,
             "lux_types_r9": 3, "goody_r9": 2, "walk_region": 500}
        self.assertEqual(filters.check(m, sp), ["海>9"])
        m["sea"] = 5
        self.assertEqual(filters.check(m, sp), [])
        self.assertGreater(filters.score(m, sp), 0)

    def test_describe(self):
        sp = filterspec.build_spec({"require": {"sea_within": 9}})
        self.assertIn("9", filterspec.describe(sp))
        self.assertEqual(filterspec.describe(filterspec.build_spec({})), "无条件（全部通过）")

    VALID = {"industry_categories": {"CONSTRUCTION", "METALLURGY"}, "natural_wonders": {"FEATURE_EVEREST"},
             "strategic_resources": {"RESOURCE_HORSES", "RESOURCE_IRON"}}

    def test_hid_fields(self):
        sp = filterspec.build_spec({"require": {"industry_categories": ["CONSTRUCTION", "METALLURGY", "CONSTRUCTION"],
                                                "industry_min_types": "2", "required_wonders": ["FEATURE_EVEREST"],
                                                "strategic_min": {"RESOURCE_HORSES": "2", "RESOURCE_IRON": ""}}},
                                   valid_lists=self.VALID)
        r = sp["require"]
        self.assertEqual(r["industry_categories"], ["CONSTRUCTION", "METALLURGY"])
        self.assertEqual((r["industry_within"], r["industry_min_copies"], r["industry_min_types"]), (7, 2, 2))
        self.assertTrue(r["industry_count_hidden"])
        self.assertEqual(r["required_wonders"], ["FEATURE_EVEREST"])
        self.assertEqual(r["wonders_within"], 10)
        self.assertEqual(r["strategic_min"], {"RESOURCE_HORSES": 2})
        self.assertEqual(r["strategic_within"], 9)
        d = filterspec.describe(sp, list_names={"industry_categories": {"CONSTRUCTION": "建造", "METALLURGY": "冶金"}})
        self.assertIn("建造/冶金", d)
        # nothing chosen -> the whole group is off
        r = filterspec.build_spec({"require": {"industry_min_types": 3}}, valid_lists=self.VALID)["require"]
        self.assertTrue(all(r[k] is None for k in r if k.startswith("industry_")))

    def test_hid_fields_rejected(self):
        for req, vl in (({"industry_categories": ["NOPE"]}, self.VALID),
                        ({"industry_categories": ["CONSTRUCTION"]}, {}),           # non-HID database
                        ({"industry_categories": "CONSTRUCTION"}, self.VALID),
                        ({"strategic_min": {"RESOURCE_GOLD": 1}}, self.VALID),
                        ({"strategic_min": {"RESOURCE_IRON": 101}}, self.VALID),
                        ({"strategic_min": ["RESOURCE_IRON"]}, self.VALID),
                        ({"required_wonders": ["FEATURE_X"]}, self.VALID),
                        ({"industry_categories": ["CONSTRUCTION"], "industry_within": 13}, self.VALID)):
            with self.assertRaises(filterspec.SpecError, msg=req):
                filterspec.build_spec({"require": req}, valid_lists=vl)

    def test_count_bounds(self):
        r = filterspec.build_spec({"require": {"min_fresh_plots": "4", "max_mountains": "2"}})["require"]
        self.assertEqual((r["fresh_within"], r["min_fresh_plots"], r["max_fresh_plots"]), (5, 4, None))
        self.assertEqual((r["mountain_within"], r["max_mountains"]), (5, 2))
        with self.assertRaises(filterspec.SpecError):
            filterspec.build_spec({"require": {"min_mountains": 5, "max_mountains": 2}})
        with self.assertRaises(filterspec.SpecError):
            filterspec.build_spec({"require": {"min_fresh_plots": 1, "fresh_within": 13}})
        self.assertIn("淡水陆地格≥4", filterspec.describe(filterspec.build_spec({"require": {"min_fresh_plots": 4}})))

    def test_builtin_presets_valid(self):
        for p in filterspec.BUILTIN_PRESETS:
            sp = filterspec.build_spec(p["filter"], valid_lists=self.VALID)
            self.assertEqual(sp["require"]["industry_categories"], ["CONSTRUCTION", "METALLURGY"])
            self.assertEqual(sp["require"]["industry_within"], 7)

    def test_industry_filter_semantics(self):
        import filters
        plots = [{"resource": r, "cats": c, "dist": d, "hidden": h} for r, c, d, h in (
            ("RESOURCE_STONE", ["CONSTRUCTION"], 3, False), ("RESOURCE_STONE", ["CONSTRUCTION"], 7, False),
            ("RESOURCE_IRON", ["CONSTRUCTION", "METALLURGY"], 2, True), ("RESOURCE_IRON", ["CONSTRUCTION", "METALLURGY"], 5, True),
            ("RESOURCE_COPPER", ["METALLURGY", "MINTING"], 4, False), ("RESOURCE_COPPER", ["METALLURGY", "MINTING"], 8, False),
            ("RESOURCE_WHEAT", ["CROPS"], 1, False), ("RESOURCE_WHEAT", ["CROPS"], 1, False))]
        a = {"industry": {"available": True, "plots": plots}}
        req = filterspec.build_spec({"require": {"industry_categories": ["CONSTRUCTION", "METALLURGY"],
                                                 "industry_min_types": 2, "industry_min_each": 1}},
                                    valid_lists=self.VALID)["require"]
        m = filters.industry_metrics(a, req)
        self.assertEqual(m["q"], 2)                      # stone (2 within 7) + iron (2); copper has 1 within 7
        self.assertEqual(m["cats"], {"CONSTRUCTION": 2, "METALLURGY": 1})
        self.assertEqual(m["types"]["RESOURCE_COPPER"], 1)
        req["industry_count_hidden"] = False
        self.assertEqual(filters.industry_metrics(a, req)["cats"], {"CONSTRUCTION": 1, "METALLURGY": 0})
        req["industry_count_hidden"] = True
        req["industry_within"] = 8
        self.assertEqual(filters.industry_metrics(a, req)["q"], 3)


if __name__ == "__main__":
    unittest.main()
