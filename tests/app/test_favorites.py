import json
import os
import sys
import tempfile
import unittest

APP = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), "seedscout", "mapgen", "app")
sys.path.insert(0, APP)
import favorites as fav  # noqa: E402


def sample(**kw):
    setup = {"script": "MOD:Rivers.lua", "script_zh": "千河", "size": "MAPSIZE_SMALL", "size_zh": "小", "majors": 6,
             "city_states": 12, "human": "", "human_zh": "随机", "map_seed": 123456789, "game_seed": -42,
             "post_mods": "suk_oceans", "key_city_states": ["CIVILIZATION_CSE_HAVANA"]}
    setup.update(kw)
    return fav.clean_item({"note": "好图", "tags": ["建造", "沿海"], "setup": setup, "fingerprint": "882f492c55",
                           "result": {"civ_zh": "中国", "score": 99.5, "metrics": {"ind": {"q": 2}}},
                           "filter": {"require": {"industry_categories": ["CONSTRUCTION"]}}})


class ShareCodeTest(unittest.TestCase):
    def test_vanilla_script_ids(self):
        # vanilla map scripts are "XP2:<file>": favourites and share codes must accept them
        it = sample(script="XP2:Continents.lua")
        self.assertEqual(fav.parse_code(fav.share_code(it))["setup"]["script"], "XP2:Continents.lua")

    def test_roundtrip(self):
        it = sample()
        code = fav.share_code(it)
        self.assertTrue(code.startswith("SS1:"))
        self.assertNotIn("=", code)
        back = fav.parse_code(code)
        self.assertEqual(fav.dedupe_key(back["setup"]), fav.dedupe_key(it["setup"]))
        self.assertEqual(back["fingerprint"], "882f492c55")
        self.assertEqual(back["note"], "好图")
        self.assertEqual(back["setup"]["key_city_states"], ["CIVILIZATION_CSE_HAVANA"])
        # whitespace / line breaks from chat apps are tolerated
        self.assertEqual(fav.dedupe_key(fav.parse_code(" " + code[:20] + "\n" + code[20:] + " ")["setup"]),
                         fav.dedupe_key(it["setup"]))

    def test_rejects(self):
        good = fav.share_code(sample())
        bad = ["", "hello", "SS2:" + good[4:], "SS1:!!!", "SS1:" + "A" * 4000, good[:-6],
               "SS1:" + __import__("base64").urlsafe_b64encode(b'{"s":"x","evil":1}').decode()]
        for c in bad:
            with self.assertRaises(fav.FavError, msg=c[:40]):
                fav.parse_code(c)
        import base64

        def enc(d):
            return "SS1:" + base64.urlsafe_b64encode(json.dumps(d).encode()).decode().rstrip("=")
        base = {"s": "MOD:Rivers.lua", "z": "MAPSIZE_SMALL", "M": 6, "C": 12, "h": "", "m": 1, "g": 2, "p": "none"}
        self.assertEqual(fav.parse_code(enc(base))["setup"]["map_seed"], 1)
        for k, v in (("s", "..\\..\\x.lua"), ("s", "MOD:a.exe"), ("z", "MAPSIZE_X"), ("M", 99), ("C", -1),
                     ("m", 2 ** 31), ("g", "1; rm"), ("M", True), ("h", "LEADER_x y"), ("p", "auto;calc"),
                     ("f", "zz"), ("k", ["CIVILIZATION_A"] * 31), ("n", "x" * 3000)):
            d = dict(base)
            d[k] = v
            with self.assertRaises(fav.FavError, msg=(k, v)):
                fav.parse_code(enc(d))


class StoreTest(unittest.TestCase):
    def test_export_import_merge(self):
        with tempfile.TemporaryDirectory() as home:
            a, b = sample(), sample(map_seed=7)
            fav.save(home, [a, b])
            items = fav.load(home)
            self.assertEqual(len(items), 2)
            doc = json.loads(json.dumps(fav.export_doc(items, "882f492c55")))
            self.assertNotIn("origin", doc["items"][0])
            new = fav.parse_export(doc)
            merged, added, dup = fav.merge(items, new)
            self.assertEqual((len(added), dup, len(merged)), (0, 2, 2))
            merged, added, dup = fav.merge([a], new)
            self.assertEqual((len(added), dup), (1, 1))
            self.assertEqual(added[0]["setup"]["map_seed"], 7)
            self.assertNotEqual(added[0]["id"], b["id"])      # imported items get fresh local ids

    def test_import_validation(self):
        doc = fav.export_doc([sample()], None)
        for bad in ({"format": "x"}, dict(doc, version=3), dict(doc, items="x"), dict(doc, items=[{"setup": {}}]),
                    dict(doc, items=[dict(doc["items"][0], tags=["x" * 31])]),
                    dict(doc, items=[dict(doc["items"][0], note=123)]),
                    dict(doc, items=[dict(doc["items"][0], result={"a": [[[[[[[[[[[[1]]]]]]]]]]]]})])):
            with self.assertRaises(fav.FavError):
                fav.parse_export(bad)

    def test_item_from_run(self):
        meta = {"id": "20261211-010101-abcd", "spec": {"script": "MOD:Rivers.lua", "script_zh": "千河",
                "size": "MAPSIZE_SMALL", "size_zh": "小", "majors": 6, "city_states": 12, "human": None,
                "post_mods": "auto", "filter": {"key_city_states": []}, "request": {"filter": {"require": {}}}}}
        row = {"tag": "m5_g6", "map_seed": 5, "game_seed": 6, "status": "pass", "score": 1.0, "postpass": ["suk_oceans"],
               "metrics": {"sea": 3, "walk_region": 99}, "civ_zh": "中国"}
        it = fav.item_from_run(meta, row, "882f492c55")
        self.assertEqual(it["setup"]["post_mods"], "suk_oceans")     # resolved, not "auto"
        self.assertEqual(it["origin"], {"run_id": meta["id"], "tag": "m5_g6"})
        self.assertEqual(it["result"]["metrics"], {"sea": 3})
        row["postpass"] = []
        self.assertEqual(fav.item_from_run(meta, row, None)["setup"]["post_mods"], "none")


if __name__ == "__main__":
    unittest.main()
