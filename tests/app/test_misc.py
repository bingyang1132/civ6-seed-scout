"""Seed pairs, capture command parsing, lite loader equivalence, server request guards."""
import json
import os
import random
import sys
import tempfile
import threading
import unittest
import urllib.request

APP = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), "seedscout", "mapgen", "app")
ENGINE = os.path.dirname(APP)
sys.path.insert(0, APP)
import engine  # noqa: E402
import validate  # noqa: E402


class SeedTest(unittest.TestCase):
    def test_modes(self):
        rnd = random.Random(1)
        p = engine.make_seed_pairs({"mode": "random", "count": 5}, rnd)
        self.assertEqual(len(p), 5)
        p = engine.make_seed_pairs({"mode": "fixed_map", "map_seed": 777, "count": 3}, rnd)
        self.assertTrue(all(m == 777 for m, g in p))
        p = engine.make_seed_pairs({"mode": "list", "pairs": [[1, 2], [1, 2], [-3, 4]]})
        self.assertEqual(p, [(1, 2), (-3, 4)])
        self.assertEqual(engine.tag_of(-3, 4), "m-3_g4")
        self.assertTrue(engine.TAG_RX.match("m-3_g4"))
        self.assertFalse(engine.TAG_RX.match("..\\x"))

    def test_pair_list_order(self):
        import server
        f = server.parse_pairs
        self.assertEqual(f("-883295541 -883295540\n12345，777 # x\n5 / 9", True),
                         [[-883295540, -883295541], [777, 12345], [9, 5]])
        self.assertEqual(f("-883295540 -883295541", True), [[-883295540, -883295541]])     # copied from an old version
        self.assertEqual(f("777 12345\n1 2", False), [[777, 12345], [1, 2]])               # old saved requests
        for bad in ("", "1", "1 2 3", "a b", "99999999999 1"):
            self.assertRaises(ValueError, f, bad, True)


class SessionCmdTest(unittest.TestCase):
    def test_parse(self):
        with tempfile.TemporaryDirectory() as d:
            with open(os.path.join(d, "players.json"), "w") as f:
                f.write("{}")
            txt = ('python session.py --script MOD:Rivers.lua --size MAPSIZE_SMALL --seed -956559279 --game-seed -1 '
                   '--players C:\\elsewhere\\players.json --out out\\cap_x --evil "& calc"')
            args, info = validate.parse_session_cmd(txt, d)
            self.assertEqual(info["script"], "MOD:Rivers.lua")
            self.assertEqual(args[args.index("--players") + 1], os.path.join(d, "players.json"))
            self.assertNotIn("--out", args)
            self.assertNotIn("--evil", args)
            with self.assertRaises(ValueError):
                validate.parse_session_cmd("python session.py --script MOD:a.lua&calc --size MAPSIZE_SMALL "
                                           "--seed 1 --game-seed 2", d)
            with self.assertRaises(ValueError):
                validate.parse_session_cmd("python session.py --size MAPSIZE_SMALL --seed 1 --game-seed 2", d)


class LiteMapTest(unittest.TestCase):
    FULL = os.path.join(ENGINE, "out", "pp_Rivers_small_m-956559279_g-956559280")

    @unittest.skipUnless(os.path.isfile(os.path.join(FULL, "plots.json")), "full session output not present")
    def test_same_as_full_loader(self):
        sys.path.insert(0, os.path.join(ENGINE, "scout"))
        import litemap
        import mapsource
        a = mapsource.load_session_dir(self.FULL)
        b = litemap.load_lite_dir(self.FULL, mapsource=mapsource)
        for k in ("terrain", "feature", "resource", "resource_count", "continent", "improvement") + litemap.EDGE_KEYS:
            self.assertEqual(getattr(a, k), getattr(b, k), k)
        self.assertEqual(a.players, b.players)


class ServerGuardTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        os.environ["AUTOCIV_ROLLER_HOME"] = cls.tmp.name
        import server
        cls.httpd = server.make_server(0)
        cls.port = cls.httpd.server_address[1]
        threading.Thread(target=cls.httpd.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()
        cls.httpd.server_close()
        cls.tmp.cleanup()

    def req(self, path, body=None, headers=None):
        h = {"Content-Type": "application/json"} if body is not None else {}
        h.update(headers or {})
        r = urllib.request.Request("http://127.0.0.1:%d%s" % (self.port, path),
                                   data=None if body is None else json.dumps(body).encode(), headers=h)
        try:
            with urllib.request.urlopen(r, timeout=60) as resp:
                return resp.status, resp.read()
        except urllib.error.HTTPError as e:
            return e.code, e.read()

    def test_bound_to_loopback(self):
        self.assertEqual(self.httpd.server_address[0], "127.0.0.1")

    def test_host_header(self):
        self.assertEqual(self.req("/api/runs", headers={"Host": "evil.example:%d" % self.port})[0], 403)
        self.assertEqual(self.req("/api/runs")[0], 200)

    def test_cross_origin_post(self):
        code, _ = self.req("/api/config/workers", {"workers": 1}, {"Origin": "http://evil.example"})
        self.assertEqual(code, 403)

    def test_static_traversal(self):
        self.assertEqual(self.req("/static/..%2f..%2fserver.py")[0], 404)
        self.assertEqual(self.req("/static/../server.py")[0], 404)

    def test_bad_ids(self):
        self.assertEqual(self.req("/api/runs/..%5c..%5cx")[0], 400)
        code, body = self.req("/api/runs/notanid/stop", {})
        self.assertEqual(code, 200)          # stop of an unknown run is a no-op
        code, body = self.req("/api/runs/notanid/resume", {})
        self.assertEqual(code, 400)
        code, _ = self.req("/report/notanid/m1_g2/scout_report.html")
        self.assertEqual(code, 400)
        code, _ = self.req("/api/captures/..%5cx/validate", {})
        self.assertEqual(code, 400)

    def test_bad_path_rejected(self):
        code, body = self.req("/api/config/paths", {"paths": {"game_dir": "relative"}})
        self.assertEqual(code, 400)
        code, body = self.req("/api/config/paths", {"paths": {"rm -rf": "C:\\x"}})
        self.assertEqual(code, 400)


if __name__ == "__main__":
    unittest.main()
