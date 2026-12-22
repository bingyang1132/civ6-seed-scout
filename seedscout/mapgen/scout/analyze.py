"""Scouting analysis of one map for one human player slot.

Rules used (stated so the numbers can be checked):
  * distance = hex distance with X wrap (hexgeo.Grid.distance), the same metric the game shows as "rings".
  * water class of a water plot: TERRAIN_OCEAN -> "ocean"; other water plots belong to a 6-connected water
    component; a component of <= LAKE_MAX_AREA_SIZE (GlobalParameters, 9) plots is a "lake" (= Plot:IsLake);
    remaining TERRAIN_COAST plots are "sea" (shallow sea / coast).
  * landmass = 6-connected component of non-water plots (mountains included).
  * land-reachable = 6-connected component of plots that are land, not mountain, not impassable terrain/feature
    (ice, impassable natural wonders). Embarking, tunnels, roads and city-state borders are ignored. A city
    state is "reachable by land" iff both start plots are in the same such component.
  * continent = Plot:GetContinentType as stored per plot. A "foreign continent" plot is a LAND plot whose
    continent type is set and differs from the start plot's (what continent-based bonuses count).
  * coastal start = start plot adjacent to a sea/ocean plot (not lake); lakeside = adjacent to a lake plot;
    river start = any of the 6 edges has a river; fresh water = river edge, or a lake plot or an
    AddsFreshWater feature (oasis) within 1 (Plot:IsFreshWater, mountains/water excluded).
  * resources "visible at start": Resources.PrereqTech and PrereqCivic both NULL; others are listed with the
    reveal tech/civic and flagged hidden (they are not dropped).
  * HID resource usages (资源用途 = 行业/公司 categories, see industry.py): every resource plot within INDUSTRY_RADIUS
    whose resource has a USAGE classification is listed (hidden ones included and flagged, with the reveal
    tech/civic) and grouped per usage; a resource with two usages appears under both. Absent when the DB has no
    HID tables (out["industry"]["available"] = False).
  * yields: rules.Rules.plot_yields (terrain + feature + resource + adjacent-feature rows, natural wonder
    replaces terrain, impassable 0). Approximate for HID: no modifiers (traits, HID modifier-based yields),
    hidden resources excluded from the "visible" figures.
"""
from collections import deque

from hexgeo import Grid, DIR_NAMES
from industry import Usages
from l10n import Names
from rules import Rules, YIELDS, CS_CATEGORY_ZH

PREVIEW_RADIUS = 9
INDUSTRY_RADIUS = 12     # resource-usage list radius (the filter's "within N rings" is capped at this)


class Context:
    """MapData + rules + precomputed components. Build once per map, reuse for several players."""

    def __init__(self, md, rules=None):
        self.md = md
        self.rules = rules or Rules.load(md.info.get("database"))
        self.names = Names.get()
        self.g = Grid(md.W, md.H, md.wrap_x)
        R = self.rules
        n = md.n
        self.water = [R.is_water(t) for t in md.terrain]
        self.mountain = [R.is_mountain(t) for t in md.terrain]
        self.hills = [R.is_hills(t) for t in md.terrain]
        self.impass = [R.impassable(md.terrain[i], md.feature[i]) for i in range(n)]
        self.water_comp, wsize = self._components(lambda i: self.water[i])
        self.land_comp, self.land_size = self._components(lambda i: not self.water[i])
        self.walk_comp, self.walk_size = self._components(
            lambda i: not self.water[i] and not self.mountain[i] and not self.impass[i])
        self.wclass = [None] * n
        for i in range(n):
            if self.water[i]:
                if md.terrain[i] == "TERRAIN_OCEAN":
                    self.wclass[i] = "ocean"
                elif wsize[self.water_comp[i]] <= R.lake_max:
                    self.wclass[i] = "lake"
                else:
                    self.wclass[i] = "sea"
        self.start_of = {}
        for p in md.players:
            if p.get("plot", -1) is not None and p.get("plot", -1) >= 0:
                self.start_of[p["plot"]] = p
        if not md.info.get("map_size"):
            md.info["map_size"] = R.map_size(md.W, md.H)
        self.usages = Usages.load(R.db).names(self.names)

    def _components(self, pred):
        n = self.md.n
        comp = [-1] * n
        sizes = []
        adj = self.g.adj
        for s in range(n):
            if comp[s] != -1 or not pred(s):
                continue
            cid = len(sizes)
            comp[s] = cid
            dq = deque([s])
            cnt = 0
            while dq:
                i = dq.popleft()
                cnt += 1
                for j in adj[i]:
                    if j != -1 and comp[j] == -1 and pred(j):
                        comp[j] = cid
                        dq.append(j)
            sizes.append(cnt)
        return comp, sizes

    # ---------------------------------------------------------------- per plot helpers
    def river_edges(self, i):
        """Directions of plot i's edges with a river. An edge with water on either side does not count (the plot was
        turned into water after the river was made: the flag stays, the game's crossing mask drops it), so the number
        equals the game's Plot:GetRiverCrossingCount."""
        out = []
        if self.water[i]:
            return out
        for d in range(6):
            j = self.g.adj[i][d]
            if j != -1 and self.water[j]:
                continue
            o, a = self.g.edge_owner(i, d)
            if o != -1 and getattr(self.md, "river_" + a)[o]:
                out.append(d)
        return out

    def cliff_edges(self, i):
        out = []
        for d in range(6):
            o, a = self.g.edge_owner(i, d)
            if o != -1 and getattr(self.md, "cliff_" + a)[o]:
                out.append(d)
        return out

    def fresh_water(self, i):
        if self.water[i] or self.mountain[i] or self.impass[i]:
            return False
        if self.river_edges(i):
            return True
        for j in [i] + [a for a in self.g.adj[i] if a != -1]:
            if self.wclass[j] == "lake" or self.rules.f(self.md.feature[j], "AddsFreshWater"):
                return True
        return False

    def yields(self, i, include_hidden=False):
        md, R = self.md, self.rules
        res = md.resource[i]
        inc = bool(res) and (include_hidden or R.resource_reveal(res) is None)
        nf = [md.feature[j] for j in self.g.adj[i] if j != -1]
        return R.plot_yields(md.terrain[i], md.feature[i], res, nf, include_resource=inc)

    def plot_info(self, i, center=None):
        md, R, nm = self.md, self.rules, self.names
        x, y = self.g.xy(i)
        d = {"plot": i, "x": x, "y": y, "terrain": md.terrain[i], "terrain_zh": nm.zh(md.terrain[i])}
        if center is not None:
            d["dist"] = self.g.distance(center, i)
            d["dq"], d["dr"] = self.g.delta(center, i)
        if self.water[i]:
            d["water"] = self.wclass[i]
        if self.hills[i]:
            d["hills"] = True
        if self.mountain[i]:
            d["mountain"] = True
        f = md.feature[i]
        if f:
            d["feature"] = f
            d["feature_zh"] = nm.zh(f)
            if R.is_natural_wonder(f):
                d["natural_wonder"] = True
        r = md.resource[i]
        if r:
            d["resource"] = r
            d["resource_zh"] = nm.zh(r)
            d["resource_class"] = (R.resource_class(r) or "").replace("RESOURCECLASS_", "").lower()
            if md.resource_count[i] > 1:
                d["resource_count"] = md.resource_count[i]
            rev = R.resource_reveal(r)
            if rev:
                d["hidden"] = True
                d["reveal"] = rev[1]
                d["reveal_zh"] = nm.zh(rev[1])
        c = md.continent[i]
        if c and not self.water[i]:
            d["continent"] = c
            d["continent_zh"] = nm.zh(c)
        re_ = self.river_edges(i)
        if re_:
            d["river"] = [DIR_NAMES[k] for k in re_]
        ce = self.cliff_edges(i)
        if ce:
            d["cliff"] = [DIR_NAMES[k] for k in ce]
        imp = md.improvement[i]
        if imp:
            d["improvement"] = imp
            if "GOODY" in imp:
                d["goody"] = True
        if i in self.start_of:
            p = self.start_of[i]
            d["start"] = {"player": p["player"], "civ": p["civ"], "major": p["major"], "name_zh": nm.zh(p["civ"])}
        return d

    def nearest(self, center, pred, max_r=None):
        """(dist, plot) of the nearest plot satisfying pred (BFS over rings by true distance), or (None, -1)."""
        g = self.g
        lim = max_r if max_r is not None else (g.W // 2 + g.H)
        for r in range(0, lim + 1):
            hits = [p for p in g.ring(center, r) if pred(p)]
            if hits:
                return r, min(hits)
        return None, -1


def _player_row(ctx, center, p, key_set):
    md, R, nm, g = ctx.md, ctx.rules, ctx.names, ctx.g
    i = p.get("plot", -1)
    row = {"player": p["player"], "civ": p["civ"], "leader": p.get("leader"), "major": bool(p["major"]),
           "civ_zh": nm.zh(p["civ"]), "leader_zh": nm.zh(p.get("leader")) if p.get("leader") else ""}
    if p["major"] is False:
        cat = R.cs_category(p.get("leader"))
        row["category"] = cat
        row["category_zh"] = CS_CATEGORY_ZH.get(cat or "", cat or "")
        row["key"] = p["civ"] in key_set
    if i is None or i < 0:
        row["plot"] = -1
        return row
    x, y = g.xy(i)
    row.update({"plot": i, "x": x, "y": y, "dist": g.distance(center, i),
                "same_landmass": ctx.land_comp[i] != -1 and ctx.land_comp[i] == ctx.land_comp[center],
                "land_reachable": ctx.walk_comp[i] != -1 and ctx.walk_comp[i] == ctx.walk_comp[center],
                "continent": md.continent[i], "continent_zh": nm.zh(md.continent[i]) if md.continent[i] else "",
                "same_continent": md.continent[i] is not None and md.continent[i] == md.continent[center]})
    return row


def resolve_keys(keys, ctx):
    """Key city-states given as CivilizationType, short type (HAVANA / CSE_HAVANA) or Chinese/English name."""
    out = set()
    R, nm = ctx.rules, ctx.names
    cs = [c for c in R.civs if R.is_city_state(c)]
    for k in keys or []:
        k = k.strip()
        if not k:
            continue
        hit = [c for c in cs if c == k or c == "CIVILIZATION_" + k.upper() or nm.zh(c) == k
               or nm.en(c).lower() == k.lower()]
        if not hit:
            hit = [c for c in cs if c.endswith("_" + k.upper())]
        out.update(hit)
    return out


def analyze(ctx, player=None, key_city_states=(), radius=PREVIEW_RADIUS):
    md, R, nm, g = ctx.md, ctx.rules, ctx.names, ctx.g
    if player is None:
        player = md.human_player if md.human_player is not None else 0
    pl = {p["player"]: p for p in md.players}
    if player not in pl or pl[player].get("plot", -1) < 0:
        raise ValueError("player %s has no start plot (players: %s)" % (player, sorted(pl)))
    me = pl[player]
    c = me["plot"]
    key_set = resolve_keys(key_city_states, ctx)
    x, y = g.xy(c)
    out = {"map": {"W": md.W, "H": md.H, "map_seed": md.info.get("map_seed"), "game_seed": md.info.get("game_seed"),
                   "script": md.info.get("script"), "map_size": md.info.get("map_size"),
                   "map_size_zh": {"MAPSIZE_DUEL": "决斗", "MAPSIZE_TINY": "微小", "MAPSIZE_SMALL": "小",
                                   "MAPSIZE_STANDARD": "标准", "MAPSIZE_LARGE": "大",
                                   "MAPSIZE_HUGE": "巨大"}.get(md.info.get("map_size"), md.info.get("map_size")),
                   "source": md.info.get("source"), "kind": md.info.get("kind"), "database": R.db},
           "key_city_states": sorted(key_set)}
    start = ctx.plot_info(c, c)
    start.update({"player": player, "civ": me["civ"], "leader": me.get("leader"), "civ_zh": nm.zh(me["civ"]),
                  "leader_zh": nm.zh(me.get("leader")) if me.get("leader") else "",
                  "landmass_size": ctx.land_size[ctx.land_comp[c]] if ctx.land_comp[c] >= 0 else 0,
                  "walk_region_size": ctx.walk_size[ctx.walk_comp[c]] if ctx.walk_comp[c] >= 0 else 0})
    out["start"] = start

    # ---- water
    adjc = [a for a in g.adj[c] if a != -1]
    w = {"coastal": any(ctx.wclass[a] in ("sea", "ocean") for a in adjc),
         "lakeside": any(ctx.wclass[a] == "lake" for a in adjc),
         "river": bool(ctx.river_edges(c)), "fresh_water": ctx.fresh_water(c)}
    for cls in ("sea", "ocean", "lake"):
        d, p = ctx.nearest(c, lambda i, cls=cls: ctx.wclass[i] == cls)
        w["nearest_" + cls] = d
    d, _ = ctx.nearest(c, lambda i: ctx.wclass[i] in ("sea", "ocean"))
    w["nearest_saltwater"] = d
    d, _ = ctx.nearest(c, lambda i: bool(ctx.river_edges(i)) and not ctx.water[i])
    w["nearest_river"] = d
    out["water"] = w

    # ---- continents
    mycont = md.continent[c]
    cont = {"start": mycont, "start_zh": nm.zh(mycont) if mycont else ""}
    foreign = lambda i: (not ctx.water[i]) and md.continent[i] is not None and md.continent[i] != mycont
    d, p = ctx.nearest(c, foreign)
    cont["nearest_foreign"] = None if p < 0 else {"dist": d, "continent": md.continent[p],
                                                   "continent_zh": nm.zh(md.continent[p]),
                                                   "x": g.xy(p)[0], "y": g.xy(p)[1]}
    seen = {}
    for (i, dist, _dq, _dr) in g.within(c, radius):
        if not ctx.water[i] and md.continent[i]:
            cc = md.continent[i]
            e = seen.setdefault(cc, {"continent": cc, "continent_zh": nm.zh(cc), "min_dist": dist, "plots": 0})
            e["plots"] += 1
    cont["within_%d" % radius] = sorted(seen.values(), key=lambda e: e["min_dist"])
    out["continents"] = cont

    # ---- players
    rows = [_player_row(ctx, c, p, key_set) for p in md.players
            if p["player"] != player and p.get("civ") not in (None, "CIVILIZATION_BARBARIAN")]
    rows.sort(key=lambda r: (r.get("dist") is None, r.get("dist") or 0, r["player"]))
    out["city_states"] = [r for r in rows if not r["major"]]
    out["majors"] = [r for r in rows if r["major"]]
    ks = [r for r in out["city_states"] if r.get("key")]
    out["key_hits"] = ks
    out["absent_keys"] = sorted(k for k in key_set if k not in {r["civ"] for r in ks})

    # ---- preview plots + ring statistics
    prev = []
    stats = {}
    for (i, dist, dq, dr) in g.within(c, radius):
        info = ctx.plot_info(i)
        info["dist"], info["dq"], info["dr"] = dist, dq, dr
        yv = ctx.yields(i)
        info["yields"] = {k.replace("YIELD_", "").lower(): v for k, v in yv.items() if v}
        if info.get("hidden"):
            yh = ctx.yields(i, include_hidden=True)
            info["yields_with_hidden"] = {k.replace("YIELD_", "").lower(): v for k, v in yh.items() if v}
        prev.append(info)
    out["preview"] = prev
    for R_ in (1, 2, 3, 5, 9):
        if R_ > radius:
            continue
        sub = [p for p in prev if 1 <= p["dist"] <= R_]
        s = {"plots": len(sub)}
        for yk in YIELDS:
            k = yk.replace("YIELD_", "").lower()
            s[k] = sum(p["yields"].get(k, 0) for p in sub)
        s["land"] = sum(1 for p in sub if "water" not in p)
        s["hills"] = sum(1 for p in sub if p.get("hills"))
        s["mountains"] = sum(1 for p in sub if p.get("mountain"))
        s["woods"] = sum(1 for p in sub if p.get("feature") in ("FEATURE_FOREST",))
        s["rainforest"] = sum(1 for p in sub if p.get("feature") in ("FEATURE_JUNGLE",))
        s["marsh"] = sum(1 for p in sub if p.get("feature") in ("FEATURE_MARSH", "FEATURE_HD_SWAMP"))
        s["floodplains"] = sum(1 for p in sub if (p.get("feature") or "").startswith("FEATURE_FLOODPLAINS"))
        s["water"] = sum(1 for p in sub if "water" in p)
        for cls in ("luxury", "bonus", "strategic", "artifact"):
            s[cls] = sum(1 for p in sub if p.get("resource_class") == cls)
        s["hidden_resources"] = sum(1 for p in sub if p.get("hidden"))
        s["river_plots"] = sum(1 for p in sub if p.get("river") and "water" not in p)
        stats["r%d" % R_] = s
    out["rings"] = stats
    out["center_yields"] = prev[0]["yields"] if prev else {}
    out["natural_wonders"] = sorted(
        ({"feature": md.feature[i], "zh": nm.zh(md.feature[i]), "dist": g.distance(c, i), "x": g.xy(i)[0],
          "y": g.xy(i)[1]} for i in range(md.n) if md.feature[i] and R.is_natural_wonder(md.feature[i])),
        key=lambda e: e["dist"])
    # natural wonders span several plots: keep the nearest plot per wonder
    nwu = {}
    for e in out["natural_wonders"]:
        nwu.setdefault(e["feature"], e)
    out["natural_wonders"] = list(nwu.values())
    out["goody_huts"] = sorted(({"dist": g.distance(c, i), "x": g.xy(i)[0], "y": g.xy(i)[1]}
                                for i in range(md.n) if md.improvement[i] and "GOODY" in md.improvement[i]),
                               key=lambda e: e["dist"])
    out["luxuries_within_%d" % radius] = _res_list(prev, "luxury")
    out["strategics_within_%d" % radius] = _res_list(prev, "strategic")
    out["industry"] = industry_section(ctx, c)
    out["strategic_near"] = strategic_near(ctx, c)
    out["plot_counts"] = plot_counts(ctx, c)
    out["world"] = world_section(ctx, c, out)
    return out


# ---------------------------------------------------------------- rule-evaluation table ("world")
# 2: river / fresh-water flags on the right plots. Tables of version 1 (up to 0.4.4) have them on the wrong plots, so
# rules about rivers or fresh water cannot be re-evaluated on them (filters.river_data_ok).
WORLD_VERSION = 2
WORLD_RADIUS = 15        # plot-based rules (filters.py) look at most this far; also the stored probe's radius
# plot flag bits (world["plots"][k][4]); entity flag bits use the reach subset (WALK .. FOREIGN)
F_LAKE, F_SEA, F_OCEAN, F_RIVER, F_FRESH, F_HILLS, F_MOUNTAIN, F_IMPASS = 1, 2, 4, 8, 16, 32, 64, 128
F_WALK, F_LANDMASS, F_CONTINENT, F_FOREIGN, F_GOODY, F_LAND = 256, 512, 1024, 2048, 4096, 8192
WATER_BITS = {"lake": F_LAKE, "sea": F_SEA, "ocean": F_OCEAN}
YIELD_KEYS = tuple(y.replace("YIELD_", "").lower() for y in YIELDS)   # food production gold science culture faith


def _reach_flags(ctx, center, i):
    """WALK / LANDMASS / CONTINENT / FOREIGN bits of plot i relative to the start plot `center`."""
    md = ctx.md
    f = 0
    if ctx.water[i]:
        return f
    if ctx.walk_comp[i] != -1 and ctx.walk_comp[i] == ctx.walk_comp[center]:
        f |= F_WALK
    if ctx.land_comp[i] != -1 and ctx.land_comp[i] == ctx.land_comp[center]:
        f |= F_LANDMASS
    if md.continent[i] is not None:
        f |= F_CONTINENT if md.continent[i] == md.continent[center] else F_FOREIGN
    return f


def world_section(ctx, center, a, radius=WORLD_RADIUS):
    """Compact, self-contained table the rule evaluator (filters.py) works on; the same structure is stored
    per map (filters.encode_probe) so rules can be re-evaluated later without regenerating the map.
      plots:   [[dist, terrain, feature, resource, flags, food, production, gold, science, culture, faith], ...]
               every plot within `radius` rings (ring order); yields = approximate visible yields (ctx.yields);
               flags = F_* bits (water class, river edge, fresh water, hills, mountain, impassable, reach bits
               relative to the start, goody hut, land)
      res:     {resource: {"class": bonus|luxury|strategic|artifact, "usages": [HID usage keys], "hidden": bool}}
               for every resource type present in `plots`
      ents:    {"cs": [[dist, civ, category, flags]], "major": [[dist, civ, "", flags]],
                "wonder": [[dist, feature, "", flags]], "goody": [[dist, "", "", flags]]}   whole map
      nearest: global nearest distances {"sea", "ocean", "lake", "salt", "foreign", "river"} (None = none)
      start:   {"walk_region", "landmass"} sizes;  usages: whether the DB has HID usage data"""
    md, R, g = ctx.md, ctx.rules, ctx.g
    U = ctx.usages
    plots, res = [], {}
    for (i, dist, _dq, _dr) in g.within(center, radius):
        f = _reach_flags(ctx, center, i)
        if ctx.water[i]:
            f |= WATER_BITS.get(ctx.wclass[i], 0)
        else:
            f |= F_LAND
            if ctx.river_edges(i):
                f |= F_RIVER
            if ctx.fresh_water(i):
                f |= F_FRESH
        if ctx.hills[i]:
            f |= F_HILLS
        if ctx.mountain[i]:
            f |= F_MOUNTAIN
        if ctx.impass[i]:
            f |= F_IMPASS
        if md.improvement[i] and "GOODY" in md.improvement[i]:
            f |= F_GOODY
        r = md.resource[i]
        if r and r not in res:
            res[r] = {"class": (R.resource_class(r) or "").replace("RESOURCECLASS_", "").lower(),
                      "usages": list(U.res_cats.get(r) or []), "hidden": R.resource_reveal(r) is not None}
        y = ctx.yields(i)
        plots.append([dist, md.terrain[i], md.feature[i], r, f] + [int(y.get(k, 0)) for k in YIELDS])

    def ent(rows, kind):
        out = []
        for e in rows:
            p = e.get("plot")
            if p is None:
                p = e["y"] * md.W + e["x"] if "x" in e else -1
            if p is None or p < 0:
                continue
            typ = e.get("civ") if kind in ("cs", "major") else e.get("feature", "")
            f = _reach_flags(ctx, center, p)
            if kind == "wonder":   # wonder tiles are often impassable (or water): reachable = a neighbour is
                nb = 0
                for j in ctx.g.adj[p]:
                    if j != -1:
                        nb |= _reach_flags(ctx, center, j)
                f |= nb & (F_WALK | (0 if f else F_LANDMASS | F_CONTINENT | F_FOREIGN))
            out.append([e["dist"], typ or "", e.get("category") or "", f])
        return out

    w, c = a["water"], a["continents"]
    return {"v": WORLD_VERSION, "radius": radius, "plots": plots, "res": res,
            "ents": {"cs": ent(a["city_states"], "cs"), "major": ent(a["majors"], "major"),
                     "wonder": ent(a["natural_wonders"], "wonder"), "goody": ent(a["goody_huts"], "goody")},
            "nearest": {"sea": w["nearest_sea"], "ocean": w["nearest_ocean"], "lake": w["nearest_lake"],
                        "salt": w["nearest_saltwater"], "river": w["nearest_river"],
                        "foreign": c["nearest_foreign"]["dist"] if c["nearest_foreign"] else None},
            "start": {"walk_region": a["start"]["walk_region_size"], "landmass": a["start"]["landmass_size"]},
            "usages": bool(U.available)}


def plot_counts(ctx, center, radius=INDUSTRY_RADIUS):
    """Per-ring histograms (index = ring 0..radius) of
      fresh_water: land plots with fresh water by the game's rule (Context.fresh_water: a river on any edge, or a
                   lake plot / AddsFreshWater feature such as an oasis on or next to it; water, mountain and
                   impassable plots never count)
      mountain:    plots whose terrain is a mountain (Terrains.Mountain; a natural wonder counts only if its
                   terrain is a mountain terrain)"""
    fw = [0] * (radius + 1)
    mt = [0] * (radius + 1)
    for (i, dist, _dq, _dr) in ctx.g.within(center, radius):
        if ctx.mountain[i]:
            mt[dist] += 1
        elif ctx.fresh_water(i):
            fw[dist] += 1
    return {"radius": radius, "fresh_water": fw, "mountain": mt}


def count_within(a, kind, n):
    """Plots of `kind` ("fresh_water" / "mountain") in rings 1..n (the start plot itself is not counted)."""
    pc = a.get("plot_counts") or {}
    h = pc.get(kind) or []
    return sum(h[1:n + 1])


def strategic_near(ctx, center, radius=INDUSTRY_RADIUS):
    """Strategic-resource plots within `radius` (hidden ones included and flagged with the reveal tech)."""
    md, R, nm, g = ctx.md, ctx.rules, ctx.names, ctx.g
    out = []
    for (i, dist, _dq, _dr) in g.within(center, radius):
        r = md.resource[i]
        if r and R.resource_class(r) == "RESOURCECLASS_STRATEGIC":
            rev = R.resource_reveal(r)
            out.append({"resource": r, "zh": nm.zh(r), "dist": dist, "hidden": bool(rev),
                        "reveal_zh": nm.zh(rev[1]) if rev else ""})
    out.sort(key=lambda p: (p["dist"], p["resource"]))
    return out


def industry_section(ctx, center, radius=INDUSTRY_RADIUS):
    """Resources with an HID usage (行业 category) within `radius` rings of `center`.
    -> {"available", "radius", "plots": [{resource, zh, class, cats, dist, x, y, hidden, reveal_zh}],
        "categories": [{key, zh, plots, types, resources: [{resource, zh, class, count, min_dist, dists, hidden,
                        reveal_zh, improved_by_zh}]}]}  (categories with at least one resource, in HID sort order)"""
    U = ctx.usages
    out = {"available": bool(U.available), "radius": radius, "plots": [], "categories": []}
    if not U.available:
        return out
    md, R, nm, g = ctx.md, ctx.rules, ctx.names, ctx.g
    plots = []
    for (i, dist, _dq, _dr) in g.within(center, radius):
        r = md.resource[i]
        cats = U.res_cats.get(r) if r else None
        if not cats:
            continue
        x, y = g.xy(i)
        rev = R.resource_reveal(r)
        plots.append({"resource": r, "zh": nm.zh(r), "class": (R.resource_class(r) or "").replace("RESOURCECLASS_", "").lower(),
                      "cats": list(cats), "dist": dist, "x": x, "y": y, "hidden": bool(rev),
                      "reveal_zh": nm.zh(rev[1]) if rev else ""})
    plots.sort(key=lambda p: (p["dist"], p["y"], p["x"]))
    out["plots"] = plots
    for c in U.categories:
        mine = [p for p in plots if c["key"] in p["cats"]]
        if not mine:
            continue
        acc = {}
        for p in mine:
            e = acc.get(p["resource"])
            if e is None:
                e = acc[p["resource"]] = {"resource": p["resource"], "zh": p["zh"], "class": p["class"], "count": 0,
                                          "min_dist": p["dist"], "dists": [], "hidden": p["hidden"],
                                          "reveal_zh": p["reveal_zh"],
                                          "improved_by_zh": [nm.zh(t) for t in U.improvements.get(p["resource"], [])]}
            e["count"] += 1
            e["dists"].append(p["dist"])
            e["min_dist"] = min(e["min_dist"], p["dist"])
        res = sorted(acc.values(), key=lambda e: (e["min_dist"], e["resource"]))
        out["categories"].append({"key": c["key"], "zh": c["zh"], "plots": len(mine), "types": len(res),
                                  "resources": res})
    return out


def _res_list(prev, cls):
    acc = {}
    for p in prev:
        if p.get("resource_class") == cls:
            e = acc.setdefault(p["resource"], {"resource": p["resource"], "zh": p["resource_zh"], "count": 0,
                                               "min_dist": p["dist"], "hidden": bool(p.get("hidden")),
                                               "reveal_zh": p.get("reveal_zh", "")})
            e["count"] += 1
            e["min_dist"] = min(e["min_dist"], p["dist"])
    return sorted(acc.values(), key=lambda e: e["min_dist"])
