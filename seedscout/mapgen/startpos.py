"""StartPositioner functions, plot yields at map-generation time and the start-position map.

Labels used below:  [read] = follows the game's behaviour as checked;  [I] = inferred (assumption about state or
data that the behaviour itself does not settle);  [native] = compared against the game's own code run
in-process.
"""
import areas
from eastl_sort import quick_sort

MASK = 0xFFFFFFFF


def i32(v):
    v &= MASK
    return v - (1 << 32) if v & 0x80000000 else v


def cdiv(a, b):
    """C/C++ integer division (truncation toward zero)."""
    q = abs(a) // abs(b)
    return q if (a >= 0) == (b >= 0) else -q


def landmass_id(k):
    """Landmass object id (Landmass +0).  The landmass container is the same RecycledIDContainer code as the
    area container (byte-identical apart from offsets), cleared on every Recalculate, so the
    k-th landmass created gets ((k+1) << 16) | k.  [I-strong: equality-only uses are unaffected; the value is
    exposed to Lua only as StartInfo.LandmassID]"""
    if k < 0:
        return -1
    return i32(((k + 1) << 16) | k)


# ============================================================================ yields
class Yields:
    """as reached from map generation:
    Plot:GetYield(y) with 2 args -> GetYield(plot, y, player=-1, bIgnoreImprovement=1)
    (IsKindOf(0x49ec56a8) on a is false -> flag 1, observer not used), and
    StartPositioner fertility -> GetYield(plot, y, -1, 1).  [read]
      1. city attributes != -1 -> 0;  no cities/districts at map generation [I]
      2. impassable flag and owner == -1 -> 0                                   [read]
      3. terrain: FIRST Terrain_YieldChanges row with (terrain, yield): change * (2 if any of the 6 neighbours
         has a feature with DoubleAdjacentTerrainYield else 1)                  [read]
      4. feature: NaturalWonder -> value = 0; then + first Feature_YieldChanges match   [read]
      6. resource: GetVisibleResource(-1, r) = r -> + first Resource_YieldChanges
      7. bIgnoreImprovement=1 skips improvement / city / plot-yield-data terms               [read]
      8. each existing neighbour with a feature: + every Feature_AdjacentYields row of that feature with
         this yield (list; is Feature_AdjacentYields is [I])
         (neighbour district terms need a district: none at mapgen) [read]
      9. owner -1 -> no city; food yield: drought at plot -> none at mapgen [I]
    """

    def __init__(self, world, gi):
        self.w, self.gi = world, gi
        yrows = gi.rows("Yields")
        self.yidx = {r["YieldType"]: r["Index"] for r in yrows}
        self.ny = len(yrows)
        tidx = {r["TerrainType"]: r["Index"] for r in gi.rows("Terrains")}
        fidx = {r["FeatureType"]: r["Index"] for r in gi.rows("Features")}
        ridx = {r["ResourceType"]: r["Index"] for r in gi.rows("Resources")}
        self.terrain_y = {}
        for r in gi.rows("Terrain_YieldChanges"):
            self.terrain_y.setdefault((tidx[r["TerrainType"]], self.yidx[r["YieldType"]]), r["YieldChange"])
        self.feature_y = {}
        for r in gi.rows("Feature_YieldChanges"):
            self.feature_y.setdefault((fidx[r["FeatureType"]], self.yidx[r["YieldType"]]), r["YieldChange"])
        self.resource_y = {}
        for r in gi.rows("Resource_YieldChanges"):
            self.resource_y.setdefault((ridx[r["ResourceType"]], self.yidx[r["YieldType"]]), r["YieldChange"])
        self.feature_adj = {}
        for r in gi.rows("Feature_AdjacentYields"):
            k = (fidx[r["FeatureType"]], self.yidx[r["YieldType"]])
            self.feature_adj[k] = self.feature_adj.get(k, 0) + r["YieldChange"]
        frows = gi.rows("Features")
        self.f_double = [bool(r.get("DoubleAdjacentTerrainYield")) for r in frows]
        self.f_nw = [bool(r.get("NaturalWonder")) for r in frows]

    def get(self, i, y):
        w = self.w
        if areas.plot_is_impassable(w, i):
            return 0
        v = 0
        t = int(w.terrain[i])
        adj = w._adj_list[i]
        if t != -1:
            c = self.terrain_y.get((t, y))
            if c is not None:
                mult = 1
                for n in adj:
                    if n != -1:
                        f = int(w.feature[n])
                        if f != -1 and self.f_double[f]:
                            mult = 2
                v = c * mult
        f = int(w.feature[i])
        if f != -1:
            if self.f_nw[f]:
                v = 0
            v += self.feature_y.get((f, y), 0)
        r = int(w.resource[i])
        if r != -1:
            v += self.resource_y.get((r, y), 0)
        for n in adj:
            if n != -1:
                fn = int(w.feature[n])
                if fn != -1:
                    v += self.feature_adj.get((fn, y), 0)
        return v


# ============================================================================ regions
class Region:
    """W-cut flags (set by ChopIntoTwoRegions; consumed by IsTooCloseToRegionEdge).  [read]"""
    __slots__ = ("lm", "plots", "cont", "fert", "div", "b0", "b1", "b2", "b3", "used", "f29", "f2a", "f2b",
                 "f2c", "uid")
    _next_uid = [0]

    def __init__(self):
        self.lm, self.plots, self.cont, self.fert, self.div = -1, 0, -1, 0, 0
        self.b0 = self.b1 = self.b2 = self.b3 = -1
        self.used = self.f29 = self.f2a = self.f2b = self.f2c = 0
        Region._next_uid[0] += 1
        self.uid = Region._next_uid[0]     # bookkeeping only (not native)

    def copy(self):
        r = Region.__new__(Region)
        for k in Region.__slots__:
            setattr(r, k, getattr(self, k))
        return r

    def as_dict(self):
        return {"continent": self.cont, "landmass_id": self.lm, "fertility": i32(self.fert), "divisions": self.div,
                "north_b0": self.b0, "south_b1": self.b1, "east_b2": self.b2, "west_b3": self.b3,
                "used": self.used, "cut_flags_N_S_E_W": [self.f29, self.f2a, self.f2b, self.f2c],
                "plot_count_field": self.plots}


def cmp_fert_desc(a, b):          # quick_sort comparator  [native]
    return a.fert > b.fert


def cmp_fert_per_div(a, b):       # quick_sort comparator  [native]
    return a.fert // ((a.div + 1) & MASK) > b.fert // ((b.div + 1) & MASK)


def cmp_info_fert_desc(a, b):     # quick_sort comparator  [native]
    return a[2] > b[2]


def cmp_ocean_dist_desc(a, b):    # quick_sort (pair<int plot, int dist>) comparator: signed +4 >  [native]
    return a[1] > b[1]


# subdivision table of SubdivideRegion: divisions -> (ways, divisions of each part)  [read]
_SUBDIV = {2: (2, 1), 3: (3, 1), 4: (2, 2), 5: (3, 2), 6: (3, 2), 7: (2, 4), 8: (2, 4), 9: (3, 3),
           10: (3, 4), 11: (3, 4), 12: (3, 4), 13: (2, 8), 14: (2, 8), 15: (2, 8), 16: (2, 8),
           17: (3, 6), 18: (3, 6), 19: (2, 10), 20: (2, 10), 21: (3, 8), 22: (3, 8), 23: (3, 8), 24: (3, 8)}


class StartPositioner:
    def __init__(self, world, gi, start_era_type="ERA_ANCIENT", events=None):
        self.w, self.gi = world, gi
        self.yields = Yields(world, gi)
        self.infos = []
        self.major = []
        self.minor = []
        self.num_majors = 0
        self.start_map = {}           # plot -> (type, player); iterate sorted (eastl::map<int>)
        self.ocean_starts = []        # vector<int> (PlaceOceanStartCivs appends, GetOceanStartTile reads)
        self.player_cfg_start = {}    # player -> plot (Configuration start position, SetPlayerStartPositionConfig)
        self.start_era_type = start_era_type
        self.events = events if events is not None else []
        self.counts = {}
        self._base_cache = None
        self._load_params()
        self.start_era_fallback_used = False

    # ------------------------------------------------------------------ statics [read]
    def _gp(self, name, default):
        v = self.gi.global_param(name, None)
        if v is None:
            return default
        return int(float(v))

    def _load_params(self):
        g = self._gp
        self.P_GOLD_EQ = g("GOLD_EQUIVALENT_OTHER_YIELDS", 2)
        self.P_BONUS = g("BONUS_RESOURCE_FERTILITY", 0)
        self.P_COAST = g("COAST_FERTILITY", 0)
        self.P_FRESH = g("FRESH_WATER_FERTILITY", 2)
        self.P_LUX = g("LUXURY_RESOURCE_FERTILITY", 5)
        self.P_MTN_ADJ = g("MOUNTAIN_ADJACENT_FERTILITY", 1)
        self.P_NW_ADJ = g("NATURAL_WONDER_ADJACENT_FERTILITY", 1)
        self.P_RIVER = g("RIVER_FERTILITY", 1)
        self.P_SNOW_ICE = g("SNOW_ICE_FERTILITY", 0)
        self.P_TUNDRA = g("TUNDRA_FERTILITY_MODIFIER", -5)
        self.P_STRAT = g("STRATEGIC_RESOURCE_FERTILITY", 0)
        self.P_STRAT_ERA_ADD = g("STRATEGIC_RESOURCE_FERTILITY_STARTING_ERA_ADDITIONAL", 5)
        self.P_STRAT_ERA_RANGE = g("STRATEGIC_RESOURCE_FERTILITY_STARTING_ERA_RANGE", 1)
        self.P_EXCL = g("START_DISTANCE_FERTILITY_EXCLUSION_ZONE", 6)
        self.P_MAJOR_DIST = g("START_DISTANCE_MAJOR_CIVILIZATION", 12)
        gi = self.gi
        tidx = {r["TerrainType"]: r["Index"] for r in gi.rows("Terrains")}
        fidx = {r["FeatureType"]: r["Index"] for r in gi.rows("Features")}
        # of the hard-coded hashes (hashes verified = type_hash of these names)
        self.ICE = fidx.get("FEATURE_ICE", -1)
        self.SNOW = {tidx.get(n, -2) for n in ("TERRAIN_SNOW", "TERRAIN_SNOW_HILLS", "TERRAIN_SNOW_MOUNTAIN")}
        self.TUNDRA = {tidx.get(n, -2) for n in ("TERRAIN_TUNDRA", "TERRAIN_TUNDRA_HILLS", "TERRAIN_TUNDRA_MOUNTAIN")}
        self.YIELD_GOLD = self.yields.yidx["YIELD_GOLD"]
        self.NY = self.yields.ny
        frows = gi.rows("Features")
        self.f_nw = [bool(r.get("NaturalWonder")) for r in frows]
        # resource class: BONUS a3fcd07b, LUXURY a9f06a65, STRATEGIC c163880a
        self.r_class = [r.get("ResourceClassType") for r in gi.rows("Resources")]
        chron = {r["EraType"]: r["ChronologyIndex"] for r in gi.rows("Eras")}
        tech_era = {r["TechnologyType"]: chron.get(r.get("EraType")) for r in gi.rows("Technologies")}
        civic_era = {r["CivicType"]: chron.get(r.get("EraType")) for r in gi.rows("Civics")}
        # Strategic: era = max(1, chronology(PrereqTech's era), chronology(PrereqCivic's era)).  Resource def
        # Which pointer is which is [I] (offsets read, meaning inferred from Resources columns).
        self.r_strat_era = []
        for r in gi.rows("Resources"):
            e = 1
            te = tech_era.get(r.get("PrereqTech"))
            if te is not None and te > e:
                e = te
            ce = civic_era.get(r.get("PrereqCivic"))
            if ce is not None and ce > e:
                e = ce
            self.r_strat_era.append(e)
        self.start_chron = chron.get(self.start_era_type)

    def reinitialize(self):
        """Initialize: numMajors=0, area infos/major/minor lists cleared, start map cleared
        (ocean start list) cleared, statics reloaded. start bits are NOT cleared.  [read]"""
        self.num_majors = 0
        self.infos = []
        self.major = []
        self.minor = []
        self.start_map = {}
        self.ocean_starts = []
        self._load_params()

    # ------------------------------------------------------------------ fertility core
    def _base_raw(self, i):
        """Shared body of GetPlotFertility and the inlined copy in ComputeRowFertility.
        Returns (final, None) for the early exits or (None, raw) where raw is the unclamped sum.  [read]"""
        w = self.w
        t = int(w.terrain[i])
        if t in self.SNOW:
            return (self.P_SNOW_ICE if self.P_SNOW_ICE > 0 else 0), None
        if 0 <= t < 15 and (0x4924 >> t) & 1:
            return 0, None
        v = 0
        if int(w.resource_count[i]) != 0:
            r = int(w.resource[i])
            cls = self.r_class[r] if 0 <= r < len(self.r_class) else None
            if cls == "RESOURCECLASS_BONUS":
                v = self.P_BONUS
            elif cls == "RESOURCECLASS_LUXURY":
                v = self.P_LUX
            elif cls == "RESOURCECLASS_STRATEGIC":
                v = self.P_STRAT
                e = self.r_strat_era[r]
                if self.start_chron is not None and \
                        self.start_chron - self.P_STRAT_ERA_RANGE <= e <= self.start_chron + self.P_STRAT_ERA_RANGE:
                    v += self.P_STRAT_ERA_ADD
            # other classes (artifact, ley line...): 0
        if t in self.TUNDRA:
            v += self.P_TUNDRA
        if areas.is_coastal_land(w, i, -1):
            v += self.P_COAST
        if areas.is_fresh_water(w, i):
            v += self.P_FRESH
        nw = False
        for n in w._adj_list[i]:
            if n == -1:
                continue
            fn = int(w.feature[n])
            if fn == self.ICE:
                return (self.P_SNOW_ICE if self.P_SNOW_ICE > 0 else 0), None
            if fn != -1 and self.f_nw[fn]:
                nw = True
            tn = int(w.terrain[n])
            if 0 <= tn < 15 and (0x4924 >> tn) & 1:
                v += self.P_MTN_ADJ
        if nw:
            v += self.P_NW_ADJ
        if areas.river_crossing_count(w, i) > 0:
            v += self.P_RIVER
        yg = self.yields.get
        for y in range(self.NY):
            yv = yg(i, y)
            if y != self.YIELD_GOLD:
                yv *= self.P_GOLD_EQ
            v += yv
        return None, v

    def base_fertility(self, i):
        """GetPlotFertility(plot, -1, false) == per-plot term of ComputeRowFertility. Clamped >= 0. [read]"""
        c = self._base_cache
        if c is not None:
            v = c.get(i)
            if v is not None:
                return v
        fin, raw = self._base_raw(i)
        v = fin if fin is not None else (raw if raw > 0 else 0)
        if c is not None:
            c[i] = v
        return v

    def _cache_on(self):
        self._base_cache = {}

    def _cache_off(self):
        self._base_cache = None

    # ------------------------------------------------------------------ penalties [read]
    def _region_ok(self, region):
        """bounds test used by the three helpers: region < 0 or region > count -> invalid (NOTE: region == count
        passes and reads one element past the vector end in the native; we raise instead)."""
        n = len(self.major)
        if region < 0 or region > n:
            return False
        if region == n:
            raise RuntimeError(f"StartPositioner region index {region} == count: native reads past the vector end")
        return True

    def too_close_to_region_edge(self, i, region, d):
        """IsTooCloseToRegionEdge (major region list only).  NOTE native bug kept: all four tests
        use the plot's Y (also for the east/west cuts)."""
        if not self._region_ok(region):
            return False
        r = self.major[region]
        y = i // self.w.W
        if r.f29 and not (y + d <= r.b0):
            return True
        if r.f2a and not (r.b1 <= y - d):
            return True
        if r.f2b and not (y + d <= r.b2):
            return True
        if r.f2c and not (r.b3 <= y - d):
            return True
        return False

    def region_edge_penalty(self, i, region):
        """(internal helper)"""
        if not self._region_ok(region):
            return 0
        r = self.major[region]
        midx = cdiv(r.b3 + r.b2, 2)
        midy = cdiv(r.b1 + r.b0, 2)
        if midy == r.b0 or midx == r.b2:
            return 100
        x, y = i % self.w.W, i // self.w.W
        return abs(cdiv((x - midx) * 10, r.b2 - midx)) + abs(cdiv((y - midy) * 10, r.b0 - midy))

    def too_close_penalty(self, i, region):
        """GetTooCloseFertilityPenalty: over the start map in ascending plot order; for an invalid
        region the radius is halved AGAIN for every node (native behaviour: `iVar3 = iVar3 / 2` inside the
        loop).  d == r+2 -> 25, r+1 -> 50, r -> 75, d < r -> return 100 immediately; result = max."""
        n = len(self.major)
        invalid = region < 0 or n < region
        r = self.P_EXCL
        best = 0
        W = self.w.W
        for p in sorted(self.start_map):
            d = areas.plot_distance(self.w, p % W, p // W, i % W, i // W)
            if invalid:
                r = cdiv(r, 2)
            pen = 0
            if d == r + 2:
                pen = 25
            elif d == r + 1:
                pen = 50
            elif d == r:
                pen = 75
            elif d < r:
                return 100
            if best < pen:
                best = pen
        return best

    def get_plot_fertility(self, i, region, check):
        """(internal helper)"""
        if self.too_close_to_region_edge(i, region, cdiv(self.P_MAJOR_DIST, 3)):
            return 0
        pen = 0
        if check:
            pen = self.region_edge_penalty(i, region) + self.too_close_penalty(i, region)
        fin, raw = self._base_raw(i)
        if fin is not None:
            return fin
        if pen > 0:
            raw = cdiv((100 - pen) * raw, 100)
        return raw if raw > 0 else 0

    # ------------------------------------------------------------------ area infos [read]
    def compute_tile_fertility_values(self):
        """ComputeTileFertilityValues: plots in index order with continent != -1:
        fert = GetPlotFertility(plot, -1, 0); (a continent-object copy is updated and discarded: no effect);
        AddAreaInfo; then quick_sort(area infos, fertility desc unsigned)."""
        w = self.w
        cont = w.continent
        lmk = w.landmass
        for i in range(w.n):
            c = int(cont[i])
            if c == -1:
                continue
            f = self.base_fertility(i)
            self._add_area_info(i, c, landmass_id(int(lmk[i])), f)
        quick_sort(self.infos, cmp_info_fert_desc)

    def _add_area_info(self, i, c, lm, f):
        """AddAreaInfo.  Native quirk kept: on update only the FIRST bound that grows is updated
        (early return): x<minX, else x>maxX, else y<minY, else y>maxY."""
        x, y = i % self.w.W, i // self.w.W
        for a in self.infos:
            if a[1] == lm and a[0] == c:
                a[3] += 1
                a[2] = (a[2] + f) & MASK
                if x < a[7]:
                    a[7] = x
                elif a[6] < x:
                    a[6] = x
                elif y < a[5]:
                    a[5] = y
                elif a[4] < y:
                    a[4] = y
                return
        self.infos.append([c, lm, f & MASK, 1, y, y, x, x])

    def find_largest_landmass(self):
        """FindLargestLandmass: landmass container used-list order (= creation order), first land
        landmass with strictly larger plot count; returns its id or -1."""
        best, bn = -1, 0
        for lm in getattr(self.w, "landmasses", []):
            if not lm.water and bn < lm.num_plots:
                best, bn = landmass_id(lm.idx), lm.num_plots
        return best

    def create_major_regions(self, min_major, min_minor, lm):
        """CreateMajorRegions (unsigned fertility compares)."""
        mmaj, mmin = min_major & MASK, min_minor & MASK
        for a in self.infos:
            if mmin <= a[2]:
                r = Region()
                r.plots = a[3]
                r.cont = a[0]
                r.lm = a[1]
                r.fert = a[2]
                r.b0, r.b1, r.b2, r.b3 = a[4], a[5], a[6], a[7]
                if (lm == -1 or lm == a[1]) and mmaj <= a[2]:
                    self.major.append(r)
                else:
                    self.minor.append(r)

    # ------------------------------------------------------------------ chopping [read]
    def compute_row_fertility(self, cont, lm, x0, x1, y0, y1):
        """ComputeRowFertility: y from max(0,y0) to min(y1, H-1), x from x0 to x1 (getPlot wraps x)
        sum of base fertility of plots with continent == cont and landmass id == lm."""
        w = self.w
        if y0 < 0:
            y0 = 0
        if w.H <= y1:
            y1 = w.H - 1
        s = 0
        cont_a, lm_a = w.continent, w.landmass
        for y in range(y0, y1 + 1):
            for x in range(x0, x1 + 1):
                i = w.plot_index(x, y)
                if i == -1:
                    continue
                if int(cont_a[i]) == cont and landmass_id(int(lm_a[i])) == lm:
                    s += self.base_fertility(i)
        self.counts["ComputeRowFertility"] = self.counts.get("ComputeRowFertility", 0) + 1
        return i32(s)

    def chop(self, taller, src, dst, pct):
        """(internal helper)"""
        dst.cont = src.cont
        dst.lm = src.lm
        target = ((src.fert * pct) & MASK) // 100
        tgt_s = i32(target)
        b0, b1, b2, b3 = src.b0, src.b1, src.b2, src.b3
        acc = 0
        if not taller:
            x = b3
            if target != 0:
                while True:
                    if b2 <= x:
                        break
                    acc = i32(acc + self.compute_row_fertility(src.cont, src.lm, x, x, b1, b0))
                    x += 1
                    if not acc < tgt_s:
                        break
            src.b0, src.b1, src.b2, src.b3 = b0, b1, x - 1, b3
            src.f2b = 1
            dst.b0, dst.b1, dst.b2, dst.b3 = b0, b1, b2, x
            dst.f2c = 1
        else:
            y = b1
            if target != 0:
                while True:
                    if b0 <= y:
                        break
                    acc = i32(acc + self.compute_row_fertility(src.cont, src.lm, b3, b2, y, y))
                    y += 1
                    if not acc < tgt_s:
                        break
            src.b0, src.b1, src.b2, src.b3 = y - 1, b1, b2, b3
            src.f29 = 1
            dst.b0, dst.b1, dst.b2, dst.b3 = b0, y, b2, b3
            dst.f2a = 1
        dst.fert = (src.fert - acc) & MASK
        src.fert = acc & MASK

    def subdivide(self, r, to_major):
        """SubdivideRegion (r is modified in place, as the native does with its argument)."""
        dv = r.div
        if dv < 2:
            (self.major if to_major else self.minor).append(r.copy())
            return
        taller = (r.b2 - r.b3) <= (r.b0 - r.b1)
        spec = _SUBDIV.get(dv)
        if spec is None:          # > 24 divisions: region dropped
            self.counts["SubdivideRegion dropped (>24 divisions)"] = \
                self.counts.get("SubdivideRegion dropped (>24 divisions)", 0) + 1
            return
        ways, k = spec
        if ways == 2:
            n1 = Region()
            self.chop(taller, r, n1, 50)
            r.div = k
            self.subdivide(r, to_major)
            n1.div = k
            self.subdivide(n1, to_major)
        else:
            n1, n2 = Region(), Region()
            self.chop(taller, r, n1, 33)
            self.chop(taller, n1, n2, 50)
            r.div = k
            self.subdivide(r, to_major)
            n1.div = k
            self.subdivide(n1, to_major)
            n2.div = k
            self.subdivide(n2, to_major)

    def _plan(self, lst, n):
        """planning loop of DivideMapIntoMajorRegions / DivideMapIntoMinorRegions:
        while list non-empty and sum(divisions) < n: quick_sort(fert/(div+1) desc); first.div += 1."""
        while lst:
            if n <= sum(r.div for r in lst):
                break
            quick_sort(lst, cmp_fert_per_div)
            lst[0].div += 1

    # ------------------------------------------------------------------ Lua-facing operations
    def divide_map_into_major_regions(self, n, min_major, min_minor, largest_only):
        """DivideMapIntoMajorRegions (3x luaL_checkinteger + toboolean)."""
        self.reinitialize()
        self._cache_on()
        try:
            self.compute_tile_fertility_values()
            lm = self.find_largest_landmass() if largest_only else -1
            self.create_major_regions(min_major, min_minor, lm)
            self.num_majors = n
            self._plan(self.major, n)
            copy = self.major
            self.major = []
            for r in copy:
                self.subdivide(r, True)
            quick_sort(self.major, cmp_fert_desc)
        finally:
            self._cache_off()
        self.events.append(("DivideMapIntoMajorRegions", n, min_major, min_minor, bool(largest_only),
                            len(self.major), len(self.minor)))

    def diagnostics(self):
        """Internal-consistency facts (no effect on the generation): for every area info, how many of its
        (continent, landmass) plots lie OUTSIDE the stored bounds (AddAreaInfo's early-return update), and for every
        major region whether its stored fertility equals the base-fertility sum of the matching plots inside its
        bounds (true for chop results whose parent was exact)."""
        w = self.w
        cont, lmk = w.continent, w.landmass
        out = {"area_infos": [], "regions_fert_equal_inbounds_sum": 0, "regions_total": len(self.major)}
        self._cache_on()
        try:
            for a in self.infos:
                outside = 0
                for i in range(w.n):
                    if int(cont[i]) == a[0] and landmass_id(int(lmk[i])) == a[1]:
                        x, y = i % w.W, i // w.W
                        if not (a[7] <= x <= a[6] and a[5] <= y <= a[4]):
                            outside += 1
                out["area_infos"].append({"continent": a[0], "landmass_id": a[1], "fertility": a[2], "plots": a[3],
                                          "bounds_N_S_E_W": [a[4], a[5], a[6], a[7]],
                                          "plots_outside_bounds": outside})
            for r in self.major:
                s = self.compute_row_fertility(r.cont, r.lm, r.b3, r.b2, r.b1, r.b0)
                out["regions_fert_equal_inbounds_sum"] += (s & MASK) == r.fert
        finally:
            self._cache_off()
        # bookkeeping only: take back the calls made just above. The key is absent when the map has no major
        # region at all (nothing was chopped, nothing summed): that case used to end in a KeyError.
        if self.major:
            self.counts["ComputeRowFertility"] -= len(self.major)
        return out

    def divide_map_into_minor_regions(self, n):
        """DivideMapIntoMinorRegions (luaL_checkinteger)."""
        for r in self.major:
            c = r.copy()
            c.div = 0
            c.used = 0
            self.minor.append(c)
        self.recompute_region_fertility()
        self._cache_on()
        try:
            self._plan(self.minor, n)
            copy = self.minor
            self.minor = []
            for r in copy:
                self.subdivide(r, False)
            quick_sort(self.minor, cmp_fert_desc)
        finally:
            self._cache_off()
        self.events.append(("DivideMapIntoMinorRegions", n, len(self.minor)))

    def recompute_region_fertility(self):
        """RecomputeRegionFertility: for every minor region, sum over plots (index order) with
        continent/landmass equal and inside [b3..b2] x [b1..b0] of GetPlotFertility(plot, -1, true)
        (true: too-close penalty against the start map, with the per-node radius halving for region -1)."""
        w = self.w
        W = w.W
        cont_a, lm_a = w.continent, w.landmass
        base = {}
        for r in self.minor:
            s = 0
            for y in range(max(r.b1, 0), min(r.b0, w.H - 1) + 1):
                for x in range(max(r.b3, 0), min(r.b2, W - 1) + 1):
                    i = y * W + x
                    if int(cont_a[i]) == r.cont and landmass_id(int(lm_a[i])) == r.lm:
                        v = base.get(i)
                        if v is None:
                            v = base[i] = self.get_plot_fertility(i, -1, True)
                        s += v
            r.fert = s & MASK

    def mark_major_region_used(self, k):
        if not 0 <= k < len(self.major):
            raise RuntimeError(f"MarkMajorRegionUsed({k}): native writes outside the region vector (no check)")
        self.major[k].used = 1

    def _lst(self, major):
        return self.major if major else self.minor

    def start_plots(self, major, k):
        """GetMajorCivStartPlots / GetMinorCivStartPlots: idx (uint)tonumber; count <= idx ->
        no return value; plot indices for y = b1..b0 (outer), x = b3..b2 (inner) whose continent and landmass id
        match the region."""
        lst = self._lst(major)
        if not k < len(lst):
            return None
        if k < 0:
            raise RuntimeError("Get*CivStartPlots with negative index: native indexes with (uint) -> out of range")
        r = lst[k]
        w = self.w
        out = []
        for y in range(r.b1, r.b0 + 1):
            for x in range(r.b3, r.b2 + 1):
                i = w.plot_index(x, y)
                if i == -1:
                    raise RuntimeError("Get*CivStartPlots: getPlot NULL (native dereferences it)")
                if int(w.continent[i]) == r.cont and landmass_id(int(w.landmass[i])) == r.lm:
                    out.append(i)
        return out

    def start_info(self, major, k):
        """(internal helper)"""
        lst = self._lst(major)
        if not k < len(lst):
            return None
        r = lst[k]
        return {"ContinentType": r.cont, "LandmassID": r.lm, "Fertility": i32(r.fert),
                "TotalPlots": (r.b2 - r.b3 + 1) * (r.b0 - r.b1 + 1), "WestEdge": r.b3, "EastEdge": r.b2,
                "NorthEdge": r.b0, "SouthEdge": r.b1}

    def total_ocean_start_candidates(self, water_map):
        """GetTotalOceanStartCandidates: k = 3 (static, never written) or max(1, k-1)
        for a water map; scan plots in index order, runs of consecutive plots with terrain index 16 (hard-coded)
        and no feature; count every plot after the first 2k of a run."""
        k = 3
        if water_map:
            k = max(1, k - 1)
        w = self.w
        cnt = run = 0
        for i in range(w.n):
            if int(w.terrain[i]) == 16 and int(w.feature[i]) == -1:
                run += 1
                if run > 2 * k:
                    cnt += 1
            else:
                run = 0
        return cnt

    # ------------------------------------------------------------------ ocean starts
    OCEAN_K = 3          # (static, never written: same constant as GetTotalOceanStartCandidates)
    OCEAN_TERRAIN = 16   # hard-coded terrain index compared at (TERRAIN_OCEAN in every DB seen)

    def _crem(self, a, b):
        return a - b * cdiv(a, b)

    def find_nearest_civ(self, c, majors, chosen):
        """FindNearestCiv: min(INT_MAX, GetPlotDistance(c, p) for p in majors, then chosen), with
        x = p % W, y = p / W in C semantics (glue-provided values are not range-checked).  [read; N via
        selftest_native ocean]"""
        W = self.w.W
        x1, y1 = self._crem(c, W), cdiv(c, W)
        best = 0x7FFFFFFF
        for lst in (majors, chosen):
            for p in lst:
                d = areas.plot_distance(self.w, x1, y1, self._crem(p, W), cdiv(p, W))
                if d < best:
                    best = d
        return best

    def place_ocean_start_civs(self, water_map, n, majors):
        """PlaceOceanStartCivs.  [read; N via selftest_native ocean]
        1. k = 3, water map: 1 if not (1 < 3-2) else 3-2 (= 1).  Candidates: plots in index order
           with terrain 16 and no feature; a run counter of consecutive such indices (rows wrap into each other);
           every plot after the first 2k of a run pushes (GetIndex - k).
        2. picked = []; if n > 0: repeat { if k < 0 break; for every candidate c: every (dx, dy) in [-k, k]^2
           (dx outer) with GetPlotFromDeltaWithRangeCheck(c, dx, dy, k) (areas.plot_xy_with_range_check)
           non-NULL must be terrain 16 with no feature -> picked.push(c);  k -= 1 } while len(picked) < n.
           picked is NOT cleared between k values: candidates passing at several k appear several times.
        3. result = []; loop: if len(picked) < n or len(result) >= n: append result, return len(result).
           Else pairs (c, FindNearestCiv(c, majors, result)) for every c in picked; eastl quick_sort by
           distance DESC (signed, cmp a.d > b.d at +4); result.push(first pair's plot).  picked is copied and
           re-pushed unchanged (no removal).  So: fewer picked than n -> 0 placed."""
        w = self.w
        K = self.OCEAN_K
        k = K
        if water_map:
            k = K - 2 if 1 < K - 2 else 1
        terr, feat = w.terrain, w.feature
        OT = self.OCEAN_TERRAIN
        cand = []
        run = 0
        for i in range(w.n):
            if int(terr[i]) == OT and int(feat[i]) == -1:
                run += 1
                if k * 2 < run:
                    cand.append(i - k)
            else:
                run = 0
        picked = []
        if n > 0:
            W = w.W
            while True:
                if k < 0:
                    break
                for c in cand:
                    x, y = c % W, c // W
                    ok = True
                    for dx in range(-k, k + 1):
                        if not ok:
                            break
                        for dy in range(-k, k + 1):
                            if not ok:
                                break
                            q = areas.plot_xy_with_range_check(w, x, y, dx, dy, k)
                            if q != -1 and (int(terr[q]) != OT or int(feat[q]) != -1):
                                ok = False
                    if ok:
                        picked.append(c)
                k -= 1
                if not len(picked) < n:
                    break
        result = []
        while True:
            if len(picked) < n or n <= len(result):
                self.ocean_starts.extend(result)
                self.events.append(("PlaceOceanStartCivs", bool(water_map), n, list(majors), len(cand),
                                    len(picked), list(result)))
                return len(result)
            pairs = [[c, self.find_nearest_civ(c, majors, result)] for c in picked]
            quick_sort(pairs, cmp_ocean_dist_desc)
            result.append(pairs[0][0])

    def get_ocean_start_tile(self, k):
        """GetOceanStartTile: luaL_checkinteger as uint, [k] with NO bounds check (we raise)."""
        if not 0 <= k < len(self.ocean_starts):
            raise RuntimeError(f"StartPositioner.GetOceanStartTile({k}): native reads outside the ocean-start "
                               f"vector (size {len(self.ocean_starts)})")
        return self.ocean_starts[k]

    # ------------------------------------------------------------------ start positions [read]
    def get_start_position(self, info):
        for p in sorted(self.start_map):
            if self.start_map[p] == info:
                return p
        return -1

    def clear_start_position(self, p):
        """(internal helper)"""
        v = self.start_map.pop(p, None)
        if v is None:
            return
        self.w.start_bit[p] = 0
        if v[0] == 1:
            self.player_cfg_start[v[1]] = -1

    def set_start_position(self, p, info):
        """SetStartPosition with info = (type, player)."""
        if info[0] == 0:
            self.clear_start_position(p)
            return
        if not (0 <= info[0] - 4 <= 1):
            old = self.get_start_position(info)
            if old == p:
                return
            if old != -1:
                self.clear_start_position(old)
        prev = self.start_map.get(p)
        if prev is not None and prev[0] == 1:
            self.player_cfg_start[prev[1]] = -1
        self.start_map[p] = tuple(info)
        self.w.start_bit[p] = 1
        if info[0] == 1:
            self.player_cfg_start[info[1]] = p
