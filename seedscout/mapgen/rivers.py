"""River manager (river IDs) and TerrainBuilder.GenerateFloodplains for the offline map.

"exact" = matches the game's behaviour as far as it was checked; "inferred" = conclusion with the reason given.
Anything not pinned down raises NotImplementedError instead of guessing. No RNG is used anywhere in this module.

Model
  * Every river is a list of edges (A, B) in creation order; A = the plot the Lua setter was called on, B its
    raw neighbour in the edge direction (dir 3 for SetNEOfRiver, 2 for SetNWOfRiver, 1 for SetWOfRiver).
    The raw neighbour is NOT range-checked: off-map neighbours give indices < 0, >= W*H, or (no wrap X) an index
    aliasing the last / first plot of the adjacent row; such values are stored as-is (see raw_adjacent()).
  * River.plots: the edges walked in order, A then B appended when not already present.
  * Per plot: the IDs of the rivers through it and of the rivers whose floodplain contains it (both lists are
    created lazily with the first river ID ever passed; before that, or off the grid, reads are empty and
    writes are skipped).
  * Setting a river edge with an ID creates the river if needed (also for an ID below the next free one) and
    appends the edge unless it is already contained; clearing an edge removes it from the first river that
    contains it. Rivers are never merged, split or deleted.

GenerateFloodplains(bRiversStartInland, iMin, iMax): for every river in creation order, the FIRST maximal run of
consecutive floodable plots along its plot list (reversed when bRiversStartInland) with length >= iMin,
truncated to iMax, becomes floodplain; the floodplain feature of a plot is the first floodplain feature in
Features order that is already on the plot or that CanHaveFeature allows.

Integration:
  * rivers.set_river(world, i, which, value, flow, river_id) replaces setters.set_river (river_id=None <=> the
    Lua call had fewer than 4 arguments); it runs setters.set_river for the flag/flow/mask/area part and then
    rivers.on_set_river() for the manager.
  * rivers.generate_floodplains(world, rng_map, rng_game, bRiversStartInland, iMin, iMax) where the Lua script
    calls TerrainBuilder.GenerateFloodplains (the rng arguments are accepted and ignored).
  * river state is read from rivers.manager(world) (RiverManager).
"""
import sys
import os

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import areas as _areas          # noqa: E402
import setters as _setters      # noqa: E402

DX = (0, 1, 1, 0, -1, -1)
DY = (1, 0, -1, -1, 0, 1)
EDGE_DIR = {"NE": 3, "NW": 2, "W": 1}
HASH_CITY_CENTER = 0x8a32007d   # Types.Hash("DISTRICT_CITY_CENTER")


def _floor_half(v):
    return v >> 1               # sar / (dec, cdq, sub, sar) sequences in the DLL == floor(v/2)


def _c_rem(a, b):
    """C/x64 idiv remainder (sign of the dividend)."""
    r = abs(a) % abs(b)
    return -r if a < 0 else r


def raw_adjacent(world, i, d):
    """neighbour index WITHOUT range check. exact (read).
    d == -1 -> i.  x = i % W, y = i / W (idiv); ax = x - floor(y/2) + DX[d]; ny = y + DY[d];
    nx = ax + floor(ny/2); wrap X: nx < 0 -> W + nx%W (C remainder), nx >= W -> nx%W; same for y
    with H if wrap Y; return ny*W + nx (may be negative, >= W*H, or alias another row)."""
    if d == -1:
        return i
    W, H = world.W, world.H
    y = int(i / W) if i >= 0 else -int(-i / W)       # truncating division (i >= 0 in practice)
    x = i - y * W
    ny = y + DY[d]
    nx = x - _floor_half(y) + DX[d] + _floor_half(ny)
    if world.wrap_x:
        if nx < 0:
            nx = W + _c_rem(nx, W)
        elif nx >= W:
            nx = _c_rem(nx, W)
    if world.wrap_y:
        if ny < 0:
            ny = H + _c_rem(ny, H)
        elif ny >= H:
            ny = _c_rem(ny, H)
    return ny * W + nx


# ============================================================================== model
class River:
    """XP2 River object. exact (read) for the fields modelled."""

    def __init__(self, rid):
        self.type = -1
        self.id = int(rid)
        self.plots = []
        self.floodplain_plots = []
        self.edges = []

    def rebuild_plots(self):
        """(internal helper)"""
        out = []
        for a, b in self.edges:
            if a not in out:
                out.append(a)
            if b not in out:
                out.append(b)
        self.plots = out

    def has_edge(self, a, b):
        return any((e0 == a and e1 == b) or (e0 == b and e1 == a) for e0, e1 in self.edges)

    def __repr__(self):
        return f"River(id={self.id}, edges={self.edges}, plots={self.plots}, fp={self.floodplain_plots})"


class RiverManager:
    """XP2 river manager state (see module docstring for offsets)."""

    def __init__(self, world):
        self.world = world
        self.rivers = []
        self.next_river_id = 0           # initial 0 inferred (ctor not fully read; only feeds an assert)
        self.size = 0
        self.plot_rivers = {}            # sparse: plot -> [river id]
        self.plot_floodplain_rivers = {} # sparse: plot -> [river id]

    # -------------------------------------------------------------- helpers
    def _lazy_init(self):
        """if size == 0: size = numPlots, both sparse containers emptied. exact (read)."""
        if self.size == 0:
            self.size = self.world.n
            self.plot_rivers = {}
            self.plot_floodplain_rivers = {}

    def _inside(self, p):
        return 0 <= p < self.size

    def rivers_of_plot(self, p):
        """list (empty when no entry / out of range)."""
        return self.plot_rivers.get(p, []) if self._inside(p) else []

    def floodplain_rivers_of_plot(self, p):
        return self.plot_floodplain_rivers.get(p, []) if self._inside(p) else []

    def find(self, rid):
        """Linear search for r.id == rid. exact."""
        for r in self.rivers:
            if r.id == rid:
                return r
        return None

    def _contains(self, r, a, b):
        """(with = r.id in plot_rivers[plot]). exact (read)."""
        return (r.id in self.rivers_of_plot(a) and r.id in self.rivers_of_plot(b) and r.has_edge(a, b))

    # -------------------------------------------------------------- native operations
    def get_or_create(self, rid):
        """(internal helper)"""
        self._lazy_init()
        rid = int(rid)
        r = self.find(rid)
        if r is not None:
            return r
        if rid >= self.next_river_id:
            self.next_river_id = rid + 1
        r = River(rid)
        self.rivers.append(r)
        return r

    def add_edge(self, a, d, rid):
        """(internal helper)"""
        r = self.find(rid)
        if r is None:
            return
        b = raw_adjacent(self.world, a, d)
        if self._contains(r, a, b):
            return
        r.edges.append((a, b))       # insert at index len(edges) == append
        r.rebuild_plots()
        for p in (a, b):
            if self._inside(p):
                lst = self.plot_rivers.setdefault(p, [])
                if rid not in lst:
                    lst.append(rid)

    def find_river_for_edge(self, a, d):
        """(internal helper)"""
        for rid in list(self.rivers_of_plot(a)):
            r = self.find(rid)
            if r is None:
                continue
            b = raw_adjacent(self.world, a, d)
            if self._contains(r, a, b):
                return rid
        return -1

    def remove_edge(self, a, d, rid):
        """(internal helper)"""
        r = self.find(rid)
        if r is None:
            return
        b = raw_adjacent(self.world, a, d)
        for k, (e0, e1) in enumerate(r.edges):
            if (e0 == a and e1 == b) or (e0 == b and e1 == a):
                del r.edges[k]
                break
        else:
            return
        r.rebuild_plots()
        for p in (a, b):
            if p in r.plots or not self._inside(p) or p not in self.plot_rivers:
                continue
            lst = self.plot_rivers[p]
            if rid in lst:
                lst.remove(rid)

    # -------------------------------------------------------------- convenience views (not native API)
    def river_ids(self):
        return [r.id for r in self.rivers]


def manager(world):
    """The (lazily attached) XP2 river manager of a World."""
    rm = getattr(world, "river_manager", None)
    if rm is None:
        rm = RiverManager(world)
        world.river_manager = rm
    return rm


# ============================================================================== setter hooks
def on_set_river(world, i, which, value, river_id=None):
    """River-manager tail of TerrainBuilder.SetNEOfRiver/SetNWOfRiver/SetWOfRiver (/
    ). exact (read).  Call AFTER setters.set_river(world, i, which, value, flow, None).
    river_id None means "Lua call had fewer than 4 arguments" (an explicit nil 4th argument would make
    luaL_checkinteger raise a Lua error in the game)."""
    rm = manager(world)
    d = EDGE_DIR[which]
    if _setters.lua_truthy(value):
        if river_id is None:
            return
        rid = int(river_id)
        if rm.get_or_create(rid) is not None:
            rm.add_edge(int(i), d, rid)
    else:
        rid = rm.find_river_for_edge(int(i), d)
        if rid != -1:
            rm.remove_edge(int(i), d, rid)


def set_river(world, i, which, value, flow, river_id=None):
    """Full TerrainBuilder.Set{NE,NW,W}OfRiver: exact flag/flow part from setters.set_river (called with
    river_id=None so its APPROX world.rivers bookkeeping is not used) + exact manager part."""
    _setters.set_river(world, i, which, value, flow, None)
    on_set_river(world, i, which, value, river_id)


set_river_id_edge = on_set_river     # alias requested by the task description


# ============================================================================== CanHaveFeature
def _child(world, table, feature_type, col):
    try:
        rows = world.gameinfo.rows(table)
    except Exception:
        return []
    return [r[col] for r in rows if r.get("FeatureType") == feature_type]


def _type_index(world, table, keycol, name):
    for r in world.gameinfo.rows(table):
        if r[keycol] == name:
            return int(r["Index"])
    return None


def _direction_to(world, i, j):
    """Direction computation inlined (IsRiverSide). exact (read)."""
    x, y = world.xy(i)
    jx, jy = world.xy(j)
    dx = (jx - _floor_half(jy)) - (x - _floor_half(y))
    if world.wrap_x:
        half = world.W >> 1
        if dx > half:
            dx -= world.W
        elif dx < -half:
            dx += world.W
    dy = jy - y
    if dy > 0:
        return 5 if dx < 0 else 0
    if dy == 0:
        if dx > 0:
            return 1
        if dx == 0:
            return -1
        return 4
    return 3 if dx <= 0 else 2


def is_river_side(world, i):
    """Plot.IsRiverSide: any existing neighbour whose direction bit is set in the river mask"""
    _setters._ensure(world)
    m = int(world.river_mask[i])
    for d in range(6):
        j = world.adjacent(i, d)
        if j == -1:
            continue
        dd = _direction_to(world, i, j)
        if dd != -1 and (m >> dd) & 1:
            return True
    return False


def _has_nw(world, j):
    """plot feature row NaturalWonder. exact (read)."""
    f = int(world.feature[j])
    rows = world.gameinfo.rows("Features")
    return 0 <= f < len(rows) and bool(rows[f].get("NaturalWonder"))


def _scan(world, i, r):
    """The (dx, dy) in [-r, r]^2 axial scan used."""
    x, y = world.xy(i)
    for dy in range(-r, r + 1):
        ny = y + dy
        for dx in range(-r, r + 1):
            j = world.plot_index(x - _floor_half(y) + dx + _floor_half(ny), ny)
            if j != -1:
                yield j


def can_have_feature(world, i, f, multi_flag=1):
    """as called (feature {f, -1}, flags word
    = multi_flag: low byte 'check multi-tile layout', high byte 0 = existing feature NOT ignored).
    exact (read) for the checks below, in native order; unreversed branches raise NotImplementedError.
      f == -1 -> True.  plot.feature != -1 -> False.
      plot has a DISTRICT_CITY_CENTER -> False   (no cities at map-gen time
          not modelled, assumed False)
      row = Features[f] (index < count, else False)
      world builder and not FollowRulesInWB -> skip to the multi-tile check  (WB assumed off
          same global assumption as setters.py; override with world.world_builder = True)
      river = crossing count > 0 or IsRiverSide
      NoCoast and coastal -> F;  Coast and not coastal -> F
      NoRiver and (crossing > 0 or IsRiverAdjacent) -> NotImplementedError (not needed here)
      not river and RequiresRiver -> F
      IsLake(plot) and not Lake -> F
      NoAdjacentFeatures and any existing neighbour has a feature -> F
      Lake and any neighbour IsLake -> F
      MaxDistanceLand > 0: need a non-water plot q in the scan with distance(plot, q) <= Max, else F
      MinDistanceLand > 1: a non-water plot q in the scan with distance < Min -> F
      MinDistanceNW > 0: a natural-wonder plot within distance <= MinDistanceNW -> F
      Feature_AdjacentTerrains non-empty: need a neighbour with such terrain, else F
      Feature_AdjacentFeatures non-empty: need a neighbour with such feature, else F
      Feature_NotAdjacentTerrains: any neighbour with such terrain -> F
      Tiles > 1 and multi_flag -> layout search: NotImplementedError
      Feature_NotNearFeatures entries (per entry): NotImplementedError when non-empty
      terrain row NULL (plot terrain out of range) -> True
      terrain in Feature_ValidTerrains -> True;  Lake and IsLake(plot) -> True;  else False.
    NoAdjacentFeatures=9, NoCoast=10, NoRiver=12, RequiresRiver=16, FollowRulesInWB=4)
    ValidTerrains (table names inferred from what each list is compared with)."""
    f = int(f)
    if f == -1:
        return True
    if int(world.feature[i]) != -1:
        return False
    rows = world.gameinfo.rows("Features")
    if not (0 <= f < len(rows)):
        return False
    row = rows[f]
    ftype = row["FeatureType"]
    skip_rules = bool(getattr(world, "world_builder", False)) and not row.get("FollowRulesInWB", True)
    if not skip_rules:
        crossing = _setters.get_river_crossing_count(world, i)
        river = crossing > 0 or is_river_side(world, i)
        coastal = _areas.is_coastal_land(world, i, -1)
        if row.get("NoCoast") and coastal:
            return False
        if row.get("Coast") and not coastal:
            return False
        if row.get("NoRiver"):
            if crossing > 0:
                return False
            raise NotImplementedError(f"CanHaveFeature({i}, {ftype}): NoRiver needs IsRiverAdjacent")
        if not river and row.get("RequiresRiver"):
            return False
        if _areas.is_lake(world, i) and not row.get("Lake"):
            return False
        nbs = [world.adjacent(i, d) for d in range(6)]
        if row.get("NoAdjacentFeatures") and any(j != -1 and int(world.feature[j]) != -1 for j in nbs):
            return False
        if row.get("Lake") and any(j != -1 and _areas.is_lake(world, j) for j in nbs):
            return False
        x, y = world.xy(i)
        r = int(row.get("MaxDistanceLand") or 0)
        if r > 0:
            if not any(not _areas.plot_is_water(world, j) and
                       _areas.plot_distance(world, x, y, *world.xy(j)) <= r for j in _scan(world, i, r)):
                return False
        r = int(row.get("MinDistanceLand") or 0)
        if r > 1:
            if any(not _areas.plot_is_water(world, j) and
                   _areas.plot_distance(world, x, y, *world.xy(j)) < r for j in _scan(world, i, r)):
                return False
        r = int(row.get("MinDistanceNW") if row.get("MinDistanceNW") is not None else -1)
        if r > 0:
            if any(_has_nw(world, j) and _areas.plot_distance(world, x, y, *world.xy(j)) <= r
                   for j in _scan(world, i, r)):
                return False
        tnames = [t["TerrainType"] for t in world.gameinfo.rows("Terrains")]
        fnames = [t["FeatureType"] for t in rows]

        def nb_terrain(j):
            t = int(world.terrain[j])
            return tnames[t] if 0 <= t < len(tnames) else None

        def nb_feature(j):
            g = int(world.feature[j])
            return fnames[g] if 0 <= g < len(fnames) else None

        adj_t = _child(world, "Feature_AdjacentTerrains", ftype, "TerrainType")
        if adj_t and not any(j != -1 and nb_terrain(j) in adj_t for j in nbs):
            return False
        adj_f = _child(world, "Feature_AdjacentFeatures", ftype, "FeatureTypeAdjacent")
        if adj_f and not any(j != -1 and nb_feature(j) in adj_f for j in nbs):
            return False
        not_t = _child(world, "Feature_NotAdjacentTerrains", ftype, "TerrainType")
        if not_t and any(j != -1 and nb_terrain(j) in not_t for j in nbs):
            return False
    tiles = int(row.get("Tiles") or 1)
    if tiles > 1 and (multi_flag & 0xFF):
        raise NotImplementedError(f"CanHaveFeature({i}, {ftype}): Tiles={tiles} -> multi-plot layout search")
    if _child(world, "Feature_NotNearFeatures", ftype, "FeatureTypeAvoid"):
        raise NotImplementedError(f"CanHaveFeature({i}, {ftype}): Feature_NotNearFeatures (not implemented)")
    t = int(world.terrain[i])
    trows = world.gameinfo.rows("Terrains")
    if not (0 <= t < len(trows)):
        return True
    if trows[t]["TerrainType"] in _child(world, "Feature_ValidTerrains", ftype, "TerrainType"):
        return True
    if row.get("Lake") and _areas.is_lake(world, i):
        return True
    return False


# ============================================================================== GenerateFloodplains
def _in_floodplain_table(world, frow):
    """!= NULL: u32 key < rowcount -> row by index, else hash search.
    exact (read) for the lookup; table identity Feature_Floodplains inferred (module docstring)."""
    try:
        t = world.gameinfo.rows("Feature_Floodplains")
    except Exception as e:
        raise NotImplementedError(f"gameinfo has no Feature_Floodplains table ({e})")
    key = int(frow["Hash"]) & 0xFFFFFFFF
    if key < len(t):
        return True
    return any(int(r["Hash"]) & 0xFFFFFFFF == key for r in t)


def floodplain_feature(world, p):
    """(internal helper)"""
    for row in world.gameinfo.rows("Features"):
        if not _in_floodplain_table(world, row):
            continue
        if not (0 <= p < world.n):
            continue
        fi = int(row["Index"])
        if int(world.feature[p]) == fi:
            return fi
        if can_have_feature(world, p, fi, 1):
            return fi
    return -1


def select_floodplain(world, river, inland, mn, mx):
    """(internal helper)"""
    seq = list(reversed(river.plots)) if inland else list(river.plots)
    run = []
    for p in seq:
        if floodplain_feature(world, p) != -1:
            run.append(p)
            if len(run) >= mx:
                return run
        else:
            if len(run) >= mn:
                return run
            run = []
    return run if len(run) >= mn else []


def generate_floodplains(world, rng_map=None, rng_game=None, *lua_args):
    """TerrainBuilder.GenerateFloodplains(bRiversStartInland, iMinFloodplainSize, iMaxFloodplainSize).
    exact (read) except where noted in the module docstring.
    Uses no RNG (rng_map / rng_game are ignored).  Returns the list of plots processed (== the native
    optional output vector, which the Lua glue passes as NULL)."""
    if len(lua_args) < 3:
        raise ValueError("GenerateFloodplains needs (bRiversStartInland, iMin, iMax): luaL_checkinteger(2/3) "
                         "would raise a Lua error for a missing size argument")
    inland = _setters.lua_truthy(lua_args[0])
    mn, mx = int(lua_args[1]), int(lua_args[2])
    rm = manager(world)
    out = []
    for r in list(rm.rivers):
        run = select_floodplain(world, r, inland, mn, mx)
        for p in run:
            f = floodplain_feature(world, p)
            if 0 <= p < world.n:
                _setters.set_feature_type(world, p, f)
            r.floodplain_plots.append(p)
            if rm._inside(p):
                rm.plot_floodplain_rivers.setdefault(p, []).append(r.id)
            out.append(p)
        # gameplay flood data, not modelled (no map effect, no RNG)
    return out


# ============================================================================== self-test
if __name__ == "__main__":
    from world import World
    from gameinfo import GameInfoDB

    gi = GameInfoDB("hd")
    T = {r["TerrainType"]: int(r["Index"]) for r in gi.rows("Terrains")}
    F = {r["FeatureType"]: int(r["Index"]) for r in gi.rows("Features")}

    # ---- raw neighbour aliasing
    w = World(8, 6, wrap_x=False, wrap_y=False, gameinfo=gi)
    assert raw_adjacent(w, 0, 3) == -9                # (0,0) SW -> (x=-1, y=-1) -> -1*8 - 1
    assert raw_adjacent(w, 1 * 8 + 0, 4) == 7        # (0,1) W -> x=-1 -> aliases (7,0)
    assert raw_adjacent(World(8, 6, wrap_x=True, gameinfo=gi), 8, 4) == 15
    assert all(raw_adjacent(w, k, d) == w.adjacent(k, d) for k in range(w.n) for d in range(6)
               if w.adjacent(k, d) != -1)

    # ---- manager semantics
    for k in range(w.n):
        w.terrain[k] = T["TERRAIN_GRASS"]
    c = 2 * 8 + 3
    set_river(w, c, "W", True, 0, 5)                 # first id 5: created, next = 6
    set_river(w, c, "W", True, 0, 5)                 # duplicate edge -> ignored
    set_river(w, c, "NE", True, 5, 5)
    set_river(w, c, "NW", True, 1)                   # no id -> manager untouched
    rm = manager(w)
    r5 = rm.find(5)
    e, sw = w.adjacent(c, 1), w.adjacent(c, 3)
    assert r5.edges == [(c, e), (c, sw)] and r5.plots == [c, e, sw] and rm.next_river_id == 6
    assert rm.rivers_of_plot(c) == [5] and rm.rivers_of_plot(sw) == [5]
    set_river(w, e, "W", True, 0, 2)                 # id below next, not present -> created, next unchanged
    assert rm.river_ids() == [5, 2] and rm.next_river_id == 6
    set_river(w, c, "W", False, -1)                  # remove (c,e) from river 5
    assert r5.edges == [(c, sw)] and r5.plots == [c, sw] and rm.rivers_of_plot(e) == [2]
    set_river(w, c, "NW", False, -1)                 # not in any river -> nothing
    # off-map B (no wrap): (0,0) NE-of edge -> SW neighbour off map, duplicates accumulate
    set_river(w, 0, "NE", True, 2, 7)
    set_river(w, 0, "NE", True, 2, 7)
    assert len(rm.find(7).edges) == 2 and rm.find(7).edges[0][1] < 0
    print("manager OK:", rm.rivers)

    # ---- GenerateFloodplains on a straight river
    w = World(12, 8, wrap_x=False, wrap_y=False, gameinfo=gi)
    row_terr = ["TERRAIN_DESERT"] * 4 + ["TERRAIN_GRASS_HILLS"] + ["TERRAIN_PLAINS"] * 7
    for k in range(w.n):
        x, y = w.xy(k)
        w.terrain[k] = T[row_terr[x]] if y in (3, 4) else T["TERRAIN_GRASS"]
    y = 4
    for x in range(11):                              # W-of edges along row 4: edges (x,4)-(x+1,4)
        set_river(w, y * 12 + x, "W", True, 0, 0)
    r0 = manager(w).find(0)
    assert r0.plots == [y * 12 + x for x in range(12)]
    out = generate_floodplains(w, None, None, False, 4, 10)
    feats = [int(w.feature[y * 12 + x]) for x in range(12)]
    print("forward:", out, feats)
    assert out == [y * 12 + x for x in range(4)]
    assert feats[:4] == [F["FEATURE_FLOODPLAINS"]] * 4 and all(f == -1 for f in feats[4:])
    # second call, inland=True: reversed list -> plains run (x=11..5, 7 plots) truncated to max 6
    out2 = generate_floodplains(w, None, None, True, 4, 6)
    feats = [int(w.feature[y * 12 + x]) for x in range(12)]
    print("inland:", out2, feats)
    assert out2 == [y * 12 + x for x in range(11, 5, -1)]
    assert all(feats[x] == F["FEATURE_FLOODPLAINS_PLAINS"] for x in range(6, 12)) and feats[5] == -1
    assert r0.floodplain_plots == out + out2
    assert manager(w).floodplain_rivers_of_plot(y * 12 + 11) == [0]
    # min not reached -> nothing
    w2 = World(6, 4, wrap_x=False, gameinfo=gi)
    for k in range(w2.n):
        w2.terrain[k] = T["TERRAIN_TUNDRA"]
    w2.terrain[1 * 6 + 1] = T["TERRAIN_GRASS"]
    for x in range(5):
        set_river(w2, 1 * 6 + x, "W", True, 0, 3)
    assert generate_floodplains(w2, None, None, None, 2, 9) == []
    print("rivers.py self-test OK")
