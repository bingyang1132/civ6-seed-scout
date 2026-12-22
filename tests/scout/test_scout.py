"""scout unit tests.  Run from the repository root:
    python -m unittest discover -s tests\\scout -v
"""
import json
import os
import sys
import tempfile
import unittest
from collections import deque

HERE = os.path.dirname(os.path.abspath(__file__))
SCOUT = os.path.join(os.path.dirname(os.path.dirname(HERE)), "seedscout", "mapgen", "scout")
MAPGEN = os.path.dirname(SCOUT)
sys.path.insert(0, SCOUT)

import analyze as A  # noqa: E402
import filters  # noqa: E402
import l10n  # noqa: E402
import mapsource  # noqa: E402
from hexgeo import Grid, OPPOSITE, NE, E, SE, SW, W_, NW  # noqa: E402

REAL = os.path.join(MAPGEN, "out", "mod_continents_huge_s12345")


def bfs_dist(g, s):
    d = [-1] * g.n
    d[s] = 0
    q = deque([s])
    while q:
        i = q.popleft()
        for j in g.adj[i]:
            if j != -1 and d[j] == -1:
                d[j] = d[i] + 1
                q.append(j)
    return d


def synth(rows, players=None, wrap_x=False):
    """rows: list of strings, FIRST string = NORTHMOST row (y = H-1). Chars:
    g grass, h grass hills, M grass mountain, ~ ocean, - coast, I coast+ice, f grass+forest.
    Continent: upper-case letter after... (use cont map instead). Returns MapData."""
    H = len(rows)
    W = len(rows[0])
    n = W * H
    terr, feat = [None] * n, [None] * n
    for k, row in enumerate(rows):
        y = H - 1 - k
        for x, ch in enumerate(row):
            i = y * W + x
            terr[i] = {"g": "TERRAIN_GRASS", "h": "TERRAIN_GRASS_HILLS", "M": "TERRAIN_GRASS_MOUNTAIN",
                       "~": "TERRAIN_OCEAN", "-": "TERRAIN_COAST", "I": "TERRAIN_COAST",
                       "f": "TERRAIN_GRASS", "i": "TERRAIN_GRASS"}[ch]
            if ch == "I":
                feat[i] = "FEATURE_ICE"
            if ch == "f":
                feat[i] = "FEATURE_FOREST"
            if ch == "i":
                feat[i] = "FEATURE_ICE"
    cont = [None if t in ("TERRAIN_OCEAN", "TERRAIN_COAST") else ("CONTINENT_AFRICA" if (i % W) < W // 2 else
                                                                   "CONTINENT_ASIA") for i, t in enumerate(terr)]
    md = mapsource.MapData(W, H, wrap_x=wrap_x, terrain=terr, feature=feat, continent=cont,
                           players=players or [], info={"source": "synthetic", "kind": "test"})
    return md


class HexGeometry(unittest.TestCase):
    def test_adjacency_matches_world_py(self):
        sys.path.insert(0, MAPGEN)
        try:
            import world
        except Exception as e:  # pragma: no cover
            self.skipTest("mapgen/world.py not importable: %s" % e)
        for (W, H, wrap) in ((10, 6, True), (7, 5, True), (6, 5, False)):
            w = world.World(W, H, wrap_x=wrap)
            g = Grid(W, H, wrap)
            self.assertEqual([list(r) for r in w.adj], g.adj, (W, H, wrap))

    def test_distance_equals_bfs_with_and_without_wrap(self):
        for (W, H, wrap) in ((10, 6, True), (12, 7, True), (7, 5, True), (6, 5, False), (9, 8, False)):
            g = Grid(W, H, wrap)
            for s in range(g.n):
                bd = bfs_dist(g, s)
                for t in range(g.n):
                    self.assertEqual(g.distance(s, t), bd[t], (W, H, wrap, g.xy(s), g.xy(t)))

    def test_wrap_shortcut(self):
        g = Grid(20, 10, True)
        self.assertEqual(g.distance(g.index(0, 4), g.index(19, 4)), 1)
        self.assertEqual(g.distance(g.index(1, 5), g.index(18, 5)), 3)
        g2 = Grid(20, 10, False)
        self.assertEqual(g2.distance(g2.index(0, 4), g2.index(19, 4)), 19)

    def test_rings(self):
        g = Grid(40, 30, True)
        c = g.index(20, 15)
        bd = bfs_dist(g, c)
        for r in range(0, 10):
            ring = g.ring(c, r)
            self.assertEqual(len(ring), 1 if r == 0 else 6 * r)
            self.assertEqual(len(set(ring)), len(ring))
            self.assertEqual(set(ring), {i for i in range(g.n) if bd[i] == r})
        w = g.within(c, 9)
        self.assertEqual(len(w), 1 + 3 * 9 * 10)
        # across the wrap seam and near the south edge (rows cut off)
        for (x, y) in ((0, 15), (39, 2), (1, 0)):
            c = g.index(x, y)
            bd = bfs_dist(g, c)
            for r in range(0, 8):
                self.assertEqual(set(g.ring(c, r)), {i for i in range(g.n) if bd[i] == r}, (x, y, r))
            self.assertEqual({p for p, _d, _q, _r in g.within(c, 6)}, {i for i in range(g.n) if 0 <= bd[i] <= 6})
            for p, d, dq, dr in g.within(c, 6):
                self.assertEqual(d, bd[p])
                self.assertEqual(g.offset(c, dq, dr), p)

    def test_neighbour_directions_are_geometric(self):
        g = Grid(10, 10, False)
        i = g.index(4, 4)  # even row
        self.assertEqual(g.xy(g.adj[i][E]), (5, 4))
        self.assertEqual(g.xy(g.adj[i][W_]), (3, 4))
        self.assertEqual(g.xy(g.adj[i][NE]), (4, 5))   # y north; even row -> NE keeps x
        self.assertEqual(g.xy(g.adj[i][NW]), (3, 5))
        self.assertEqual(g.xy(g.adj[i][SE]), (4, 3))
        self.assertEqual(g.xy(g.adj[i][SW]), (3, 3))
        j = g.index(4, 5)  # odd row is shifted east
        self.assertEqual(g.xy(g.adj[j][NE]), (5, 6))
        self.assertEqual(g.xy(g.adj[j][NW]), (4, 6))


class RiverEdges(unittest.TestCase):
    def test_png_edge_geometry_points_at_neighbour(self):
        import math
        import render_png
        from hexgeo import DX, DY
        for d in range(6):
            (x1, y1), (x2, y2) = render_png._edge(0.0, 0.0, 10.0, d)
            mx, my = (x1 + x2) / 2, (y1 + y2) / 2
            dq, dr = DX[d], DY[d]
            nx, ny = render_png.SQ3 * 10 * (dq + dr / 2.0), -1.5 * 10 * dr  # neighbour centre (north up)
            self.assertAlmostEqual(mx * 2, nx, places=6)
            self.assertAlmostEqual(my * 2, ny, places=6)

    def test_synthetic_edge_owners(self):
        md = synth(["ggggg"] * 5)
        n = md.n
        j = 2 * 5 + 2
        md.river_w = [False] * n
        md.river_w[j] = True
        ctx = A.Context(md)
        g = ctx.g
        # IsWOfRiver = the plot is west of the river, so the river is on its east edge
        self.assertEqual(ctx.river_edges(j), [E])
        self.assertEqual(ctx.river_edges(g.adj[j][E]), [W_])
        md.river_w[j] = False
        md.river_nw[j] = True
        self.assertEqual(ctx.river_edges(j), [SE])
        self.assertEqual(ctx.river_edges(g.adj[j][SE]), [NW])
        md.river_nw[j] = False
        md.river_ne[j] = True
        self.assertEqual(ctx.river_edges(j), [SW])
        self.assertEqual(ctx.river_edges(g.adj[j][SW]), [NE])
        # every other plot has no river edge
        self.assertEqual(sum(len(ctx.river_edges(i)) for i in range(n)), 2)

    @unittest.skipUnless(os.path.isdir(REAL), "real session output missing")
    def test_real_output_symmetric(self):
        md = mapsource.load(REAL)
        ctx = A.Context(md)
        g = ctx.g
        total = 0
        flags = 0
        for i in range(md.n):
            for d in ctx.river_edges(i):
                j = g.adj[i][d]
                self.assertNotEqual(j, -1)
                self.assertIn(OPPOSITE[d], ctx.river_edges(j))
                total += 1
            for k in ("river_w", "river_nw", "river_ne"):
                if getattr(md, k)[i]:
                    flags += 1
        self.assertGreater(flags, 100)
        self.assertEqual(total, 2 * flags)  # each flag = one edge seen from both plots (no off-map river edges)


CAPTURES = os.path.join(MAPGEN, "capture", "captures")


def capture_names():
    return sorted(d for d in (os.listdir(CAPTURES) if os.path.isdir(CAPTURES) else [])
                  if os.path.isfile(os.path.join(CAPTURES, d, "raw.log"))
                  and os.path.isfile(os.path.join(CAPTURES, d, d + ".scoutmap.json")))


class RiversMatchTheGame(unittest.TestCase):
    @unittest.skipUnless(capture_names(), "no in-game captures")
    def test_river_count_equals_the_games(self):
        """Number of river edges of every plot = Plot:GetRiverCrossingCount recorded in real games."""
        sys.path.insert(0, os.path.join(MAPGEN, "capture"))
        import mapdump_format as F
        checked = 0
        for name in [n for n in capture_names() if "_small_" in n]:
            with self.subTest(capture=name):
                game = {}
                for lines in F.read_blocks(os.path.join(CAPTURES, name, "raw.log")).values():
                    p = F.parse_block(F.validate(lines)[2])
                    cols = p.get("plot_columns") or []
                    if p.get("plots") and "riverCross" in cols:
                        a, b = cols.index("i"), cols.index("riverCross")
                        game = {int(r[a]): int(r[b]) for r in p["plots"]}
                self.assertTrue(game)
                ctx = A.Context(mapsource.load(os.path.join(CAPTURES, name, name + ".scoutmap.json")))
                self.assertEqual([i for i, v in game.items() if len(ctx.river_edges(i)) != v], [])
                checked += 1
        self.assertGreater(checked, 0)


class RiverDrawing(unittest.TestCase):
    def test_edges_join_into_one_line(self):
        import render_png
        md = synth(["ggggg"] * 5)
        n, j = md.n, 2 * 5 + 2
        md.river_w, md.river_nw = [False] * n, [False] * n
        md.river_w[j] = md.river_nw[j] = True       # east and south-east edge: they share one corner
        ctx = A.Context(md)
        pos = {}
        for (i, _d, dq, dr) in ctx.g.within(j, 2):
            pos[i] = (34 * render_png.SQ3 * (dq + dr / 2.0), -1.5 * 34 * dr)
        paths = render_png._river_paths(ctx, pos, 200, 200, 34)
        self.assertEqual(sorted(len(p) for p in paths), [2, 2, 9])      # two ends and one bend


class OldTables(unittest.TestCase):
    def test_river_rules_need_a_current_table(self):
        spec = {"rules": [{"id": "a", "sel": {"kind": "fresh"}}]}
        self.assertFalse(filters.river_data_ok({"v": 1}, spec))
        self.assertTrue(filters.river_data_ok({"v": A.WORLD_VERSION}, spec))
        self.assertTrue(filters.river_data_ok({"v": 1}, {"rules": [{"id": "a", "sel": {"kind": "resource"}}]}))
        self.assertTrue(filters.river_data_ok({"v": 1}, {"rules": [dict(spec["rules"][0], on=False)]}))


class Reachability(unittest.TestCase):
    def test_mountain_ridge_and_water(self):
        # north at top. Left block and middle block split by a mountain column (same landmass, not walkable);
        # right block across a coast column (different landmass).
        rows = ["ggMgg-gg",
                "ggMgg-gg",
                "ggMgg-gg",
                "ggMgg-gg"]
        players = [{"player": 0, "civ": "CIVILIZATION_AMERICA", "leader": "LEADER_T", "major": True, "plot": 1 * 8 + 0},
                   {"player": 1, "civ": "CIVILIZATION_AKKAD", "leader": "LEADER_MINOR_CIV_AKKAD", "major": False,
                    "plot": 1 * 8 + 4},
                   {"player": 2, "civ": "CIVILIZATION_GENEVA", "leader": "LEADER_MINOR_CIV_GENEVA", "major": False,
                    "plot": 1 * 8 + 7},
                   {"player": 3, "civ": "CIVILIZATION_BRUSSELS", "leader": "LEADER_MINOR_CIV_BRUSSELS",
                    "major": False, "plot": 3 * 8 + 1}]
        md = synth(rows, players)
        ctx = A.Context(md)
        a = A.analyze(ctx, 0, ["阿卡德"])
        cs = {r["civ"]: r for r in a["city_states"]}
        self.assertTrue(cs["CIVILIZATION_AKKAD"]["same_landmass"])
        self.assertFalse(cs["CIVILIZATION_AKKAD"]["land_reachable"])
        self.assertTrue(cs["CIVILIZATION_AKKAD"]["key"])
        self.assertFalse(cs["CIVILIZATION_GENEVA"]["same_landmass"])
        self.assertFalse(cs["CIVILIZATION_GENEVA"]["land_reachable"])
        self.assertTrue(cs["CIVILIZATION_BRUSSELS"]["land_reachable"])
        self.assertEqual([r["civ"] for r in a["city_states"]],
                         sorted(cs, key=lambda c: (cs[c]["dist"], cs[c]["player"])))

    def test_ice_blocks_walking(self):
        rows = ["ggigg", "ggigg", "ggigg"]
        md = synth(rows)
        ctx = A.Context(md)
        self.assertEqual(ctx.land_comp[0], ctx.land_comp[4])
        self.assertNotEqual(ctx.walk_comp[0], ctx.walk_comp[4])

    def test_wrap_reachability(self):
        rows = ["g~~~~~~g", "g~~~~~~g"]
        self.assertTrue(A.Context(synth(rows, wrap_x=True)).land_comp[0] ==
                        A.Context(synth(rows, wrap_x=True)).land_comp[7])
        ctx = A.Context(synth(rows, wrap_x=False))
        self.assertNotEqual(ctx.land_comp[0], ctx.land_comp[7])

    def test_water_classes_and_coastal(self):
        rows = ["~~~~~~~~~~",
                "~--gggggg~",
                "~-gg--ggg~",
                "~-gggggg-~",
                "~~~~~~~~~~"]
        players = [{"player": 0, "civ": "CIVILIZATION_AMERICA", "leader": "L", "major": True, "plot": 2 * 10 + 3}]
        md = synth(rows, players)
        ctx = A.Context(md)
        lake = 2 * 10 + 4
        self.assertEqual(ctx.wclass[lake], "lake")
        self.assertEqual(ctx.wclass[1 * 10 + 8], "sea")
        self.assertEqual(ctx.wclass[0], "ocean")
        a = A.analyze(ctx, 0)
        self.assertTrue(a["water"]["lakeside"])
        self.assertTrue(a["water"]["fresh_water"])
        self.assertEqual(a["water"]["nearest_lake"], 1)
        self.assertGreaterEqual(a["water"]["nearest_sea"], 1)
        # foreign continent: synth() splits continents at x = W/2 = 5
        self.assertEqual(a["start"]["continent"], "CONTINENT_AFRICA")
        # nearest ASIA land: (5,1), (5,3), (6,2) are all 3 rings from (3,2)
        self.assertEqual(a["continents"]["nearest_foreign"]["dist"], 3)
        self.assertEqual(a["continents"]["nearest_foreign"]["continent"], "CONTINENT_ASIA")


@unittest.skipUnless(os.path.isdir(REAL), "real session output missing")
class RealOutput(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.md = mapsource.load(REAL)
        cls.ctx = A.Context(cls.md)
        cls.a = A.analyze(cls.ctx, 0, ["CIVILIZATION_CSE_HAVANA", "CIVILIZATION_AKKAD"])
        with open(os.path.join(REAL, "meta.json"), encoding="utf-8") as f:
            cls.meta = json.load(f)

    def test_start_and_players(self):
        sp = {s["player"]: s for s in self.meta["phase2"]["start_plots"]}
        self.assertEqual((self.a["start"]["x"], self.a["start"]["y"]), (sp[0]["x"], sp[0]["y"]))
        n_cs = sum(1 for s in sp.values() if not s["major"])
        self.assertEqual(len(self.a["city_states"]), n_cs)
        self.assertEqual(len(self.a["majors"]), sum(1 for s in sp.values() if s["major"]) - 1)
        bd = bfs_dist(self.ctx.g, self.a["start"]["plot"])
        for r in self.a["city_states"] + self.a["majors"]:
            self.assertEqual(r["dist"], bd[r["plot"]])
        ds = [r["dist"] for r in self.a["city_states"]]
        self.assertEqual(ds, sorted(ds))

    def test_nearest_foreign_continent_brute_force(self):
        c = self.a["start"]["plot"]
        mc = self.md.continent[c]
        best = min(self.ctx.g.distance(c, i) for i in range(self.md.n)
                   if not self.ctx.water[i] and self.md.continent[i] and self.md.continent[i] != mc)
        self.assertEqual(self.a["continents"]["nearest_foreign"]["dist"], best)
        bs = min(self.ctx.g.distance(c, i) for i in range(self.md.n) if self.ctx.wclass[i] in ("sea", "ocean"))
        self.assertEqual(self.a["water"]["nearest_saltwater"], bs)

    def test_preview_complete_and_hidden_resources_kept(self):
        prev = self.a["preview"]
        self.assertEqual(len(prev), 1 + 3 * 9 * 10)
        res_in = sum(1 for p in prev if p.get("resource"))
        c = self.a["start"]["plot"]
        res_all = sum(1 for i in range(self.md.n) if self.md.resource[i] and self.ctx.g.distance(c, i) <= 9)
        self.assertEqual(res_in, res_all)
        for p in prev:
            if p.get("resource") in ("RESOURCE_IRON", "RESOURCE_HORSES", "RESOURCE_NITER"):
                self.assertTrue(p["hidden"])
                self.assertTrue(p["reveal"].startswith("TECH_"))

    def test_json_and_renderings(self):
        json.dumps(self.a, ensure_ascii=False)
        import render_png
        import report_html
        with tempfile.TemporaryDirectory() as d:
            p = report_html.write_report(self.ctx, self.a, d)
            self.assertTrue(os.path.getsize(p) > 100000)
            from PIL import Image
            with Image.open(os.path.join(d, "scout_rings.png")) as im:
                self.assertGreater(im.size[0], 1000)

    def test_scoutmap_json_roundtrip(self):
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "x.scoutmap.json")
            mapsource.export_json(self.md, p)
            md2 = mapsource.load(p)
            a2 = A.analyze(A.Context(md2), 0, ["CIVILIZATION_AKKAD", "CIVILIZATION_CSE_HAVANA"])
            for k in ("water", "continents", "rings", "key_hits"):
                self.assertEqual(a2[k], self.a[k], k)

    def test_filter(self):
        spec = {"score": dict(filters.DEFAULT_SCORE)}   # legacy (version 1) spec
        spec["require"] = {"key_cs_within": 20, "fresh_water": True, "sea_within": 9}
        ev = filters.evaluate(self.a, spec)
        self.assertTrue(ev["pass"], ev["fails"])
        spec["require"] = {"foreign_continent_within": 5, "coastal": True}
        ev = filters.evaluate(self.a, spec)
        self.assertFalse(ev["pass"])
        self.assertEqual(len(ev["fails"]), 2)


    def test_industry_section_brute_force(self):
        ind = self.a["industry"]
        if not ind["available"]:
            self.skipTest("database without HID usage tables")
        U, c = self.ctx.usages, self.a["start"]["plot"]
        want = sorted((self.ctx.g.distance(c, i), self.md.resource[i]) for i in range(self.md.n)
                      if self.md.resource[i] in U.res_cats and self.ctx.g.distance(c, i) <= ind["radius"])
        self.assertEqual(sorted((p["dist"], p["resource"]) for p in ind["plots"]), want)
        for cat in ind["categories"]:
            n = sum(1 for p in ind["plots"] if cat["key"] in p["cats"])
            self.assertEqual(cat["plots"], n)
            self.assertEqual(sum(e["count"] for e in cat["resources"]), n)
            self.assertEqual(cat["types"], len(cat["resources"]))
        zh = {x["key"]: x["zh"] for x in U.categories}
        self.assertEqual((zh["CONSTRUCTION"], zh["METALLURGY"]), ("建造", "冶金"))
        self.assertIn("METALLURGY", U.res_cats["RESOURCE_IRON"])
        self.assertIn("CONSTRUCTION", U.res_cats["RESOURCE_IRON"])

    def test_wonder_and_strategic_filters(self):
        spec = {"score": dict(filters.DEFAULT_SCORE)}   # legacy (version 1) spec
        nw = self.a["natural_wonders"]
        self.assertEqual(len({e["feature"] for e in nw}), len(nw))          # multi-tile wonders once
        near = nw[0]
        spec["require"] = {"wonders_within": near["dist"], "min_wonders": 1, "required_wonders": [near["feature"]]}
        self.assertEqual(filters.evaluate(self.a, spec)["fails"], [])
        spec["require"]["wonders_within"] = near["dist"] - 1
        self.assertEqual(len(filters.evaluate(self.a, spec)["fails"]), 2 if near["dist"] - 1 < near["dist"] else 0)
        c = self.a["start"]["plot"]
        n_horse = sum(1 for i in range(self.md.n) if self.md.resource[i] == "RESOURCE_HORSES"
                      and self.ctx.g.distance(c, i) <= 9)
        spec["require"] = {"strategic_within": 9, "strategic_min": {"RESOURCE_HORSES": n_horse}}
        ev = filters.evaluate(self.a, spec)
        self.assertEqual(ev["metrics"]["strat"]["counts"]["RESOURCE_HORSES"], n_horse)
        self.assertEqual(ev["fails"], [])
        spec["require"]["strategic_min"] = {"RESOURCE_HORSES": n_horse + 1}
        self.assertEqual(len(filters.evaluate(self.a, spec)["fails"]), 1)
        for p in self.a["strategic_near"]:
            if p["resource"] == "RESOURCE_IRON":
                self.assertTrue(p["hidden"] and p["reveal_zh"])

    def test_fresh_water_and_mountain_counts(self):
        c, g = self.a["start"]["plot"], self.ctx.g
        for n in (3, 5, 7):
            ring = [i for i in range(self.md.n) if 1 <= g.distance(c, i) <= n]
            fw = sum(1 for i in ring if self.ctx.fresh_water(i))
            mt = sum(1 for i in ring if self.md.terrain[i].endswith("_MOUNTAIN"))
            self.assertEqual(A.count_within(self.a, "fresh_water", n), fw)
            self.assertEqual(A.count_within(self.a, "mountain", n), mt)
        spec = {"score": dict(filters.DEFAULT_SCORE)}   # legacy (version 1) spec
        fw5 = A.count_within(self.a, "fresh_water", 5)
        spec["require"] = {"fresh_within": 5, "min_fresh_plots": fw5, "max_fresh_plots": fw5,
                           "mountain_within": 5, "max_mountains": A.count_within(self.a, "mountain", 5)}
        self.assertEqual(filters.evaluate(self.a, spec)["fails"], [])
        spec["require"]["max_fresh_plots"] = fw5 - 1
        spec["require"]["min_mountains"] = 999
        self.assertEqual(len(filters.evaluate(self.a, spec)["fails"]), 2)

    def test_industry_text_and_html(self):
        import report_html
        import textout
        spec = {"score": dict(filters.DEFAULT_SCORE)}   # legacy (version 1) spec
        spec["require"] = {"industry_categories": ["CONSTRUCTION", "METALLURGY"]}
        ev = filters.evaluate(self.a, spec)
        html = report_html._industry_html(self.a, ev)
        if self.a["industry"]["available"]:
            self.assertIn("建造", html)
            self.assertIn("★", html)
            self.assertTrue(any("行业资源" in ln for ln in textout.industry_lines(self.a)))
        # degrade: no HID data -> nothing rendered, the filter fails with a clear reason
        b = dict(self.a, industry={"available": False, "radius": 12, "plots": [], "categories": []},
                 world=dict(self.a["world"], usages=False))
        self.assertEqual(report_html._industry_html(b, ev), "")
        self.assertEqual(textout.industry_lines(b), [])
        self.assertIn("数据库没有和而不同资源用途数据", filters.evaluate(b, spec)["fails"])


class Usages(unittest.TestCase):
    def test_non_hid_database(self):
        import sqlite3
        import industry
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "x.sqlite")
            con = sqlite3.connect(p)
            con.execute("create table Resources (ResourceType text)")
            con.commit()
            con.close()
            u = industry.Usages(p)
            self.assertFalse(u.available)
            self.assertEqual(u.categories, [])
        self.assertFalse(industry.Usages(None).available)


class L10n(unittest.TestCase):
    def test_sql_parser(self):
        src = """-- c
        INSERT OR REPLACE INTO LocalizedText (Language, Tag, Text) VALUES
          ("zh_Hans_CN", "LOC_A", "甲'乙"), ('zh_Hans_CN', 'LOC_B', 'it''s'),
          ("zh_Hans_CN", "LOC_C", (SELECT x FROM y));
        insert or replace into EnglishText (Tag, Text) values ('LOC_D', "Dee");
        """
        rows = list(l10n.parse_sql(src))
        self.assertEqual(rows, [("zh_Hans_CN", "LOC_A", "甲'乙"), ("zh_Hans_CN", "LOC_B", "it's"),
                                ("en_US", "LOC_D", "Dee")])

    def test_cache_names(self):
        nm = l10n.Names.get()
        if not nm.types:
            self.skipTest("no l10n cache")
        self.assertEqual(nm.zh("CIVILIZATION_CSE_HAVANA"), "哈瓦那")
        self.assertEqual(nm.zh("CIVILIZATION_AKKAD"), "阿卡德")
        self.assertEqual(nm.zh("FEATURE_ICE"), "冰")


if __name__ == "__main__":
    unittest.main()
