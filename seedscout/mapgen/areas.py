"""Areas, landmasses and continent queries of the offline map (re-implementation of the game's map rules).

Areas are the connected groups of plots the game builds after terrain generation (water areas, land areas, lakes
up to LAKE_MAX_AREA_SIZE plots); landmasses group land plots across mountains. The map scripts query them through
Map / Area / Plot functions (GetArea, GetAreaSize, IsLake, GetNumContinents, ...).

World-side state this module adds at runtime (world.py is not edited):
  world.area (np.int32, already exists)   world.areas {id: Area}   world.area_order [ids, container order]
  world.landmass (np.int32, internal landmass index or -1 = NULL), world.landmasses [Landmass]
  world._area_ctr  (recycled-ID container emulation state)
"""
import numpy as np

from world import NO_AREA, World  # noqa: F401  (World used in the self test)

LAKE_MAX_AREA_SIZE_DEFAULT = 9
OCEAN_MIN_WATER_SIZE_DEFAULT = 10
MOUNTAIN_INDEX_MASK = 0x4924        # terrain indices 2,5,8,11,14, hard-coded


# ====================================================================== terrain / feature predicates
def _rows(world, table):
    gi = world.gameinfo
    try:
        return gi.rows(table)
    except Exception:
        return None


def _global_param(world, name, default):
    # memoised per world (GlobalParameters rows never change during a run; output-identical speed-up)
    cache = world.__dict__.setdefault("_gp_cache", {})
    key = (name, default)
    if key in cache:
        return cache[key]
    v = default
    rows = _rows(world, "GlobalParameters")
    if rows:
        for r in rows:
            if r.get("Name") == name:
                v = int(r["Value"])
                break
    cache[key] = v
    return v


def lake_max_area_size(world):
    """LAKE_MAX_AREA_SIZE (DB value, default 9). exact (read)."""
    return _global_param(world, "LAKE_MAX_AREA_SIZE", LAKE_MAX_AREA_SIZE_DEFAULT)


def ocean_min_water_size(world):
    """OCEAN_MIN_WATER_SIZE (DB value, default 10). exact (read)."""
    return _global_param(world, "OCEAN_MIN_WATER_SIZE", OCEAN_MIN_WATER_SIZE_DEFAULT)


def plot_is_water(world, i):
    """exact (read): terrain-15 <= 1 (COAST/OCEAN hard-coded) -> True, else the
    TerrainInfo Water bit; terrain -1 / out of table -> False."""
    t = int(world.terrain[i])
    if t in (15, 16):
        return True
    return world.is_water(i)


def plot_is_mountain_idx(world, i):
    """Hard-coded mountain test.
    exact (read). Note: index based, not the DB Mountain column."""
    t = int(world.terrain[i])
    return 0 <= t <= 14 and bool((MOUNTAIN_INDEX_MASK >> t) & 1)


def plot_is_hills(world, i):
    """(= Hills, bits are the bool columns in alphabetical order). exact (read)."""
    return world.terrain_flag(i, "hills")


def _feature_flag(world, i, col):
    f = int(world.feature[i])
    if f < 0:
        return False
    rows = _rows(world, "Features")
    if rows is None:
        raise NotImplementedError(f"plot {i} has feature {f} but gameinfo has no Features table (need column {col})")
    return bool(rows[f].get(col, 0))


def plot_is_impassable(world, i):
    """Plot (Plot.IsImpassable reads).
    Maintained when terrain/feature change: bit = TerrainInfo.Impassable OR
    FeatureInfo.Impassable; not updated while terrain == -1.
    exact (read) for the formula; inferred that the cached flag is always in sync with current terrain/feature."""
    t = int(world.terrain[i])
    if t < 0:
        return False
    return world.terrain_flag(i, "impassable") or _feature_flag(world, i, "Impassable")


def plot_river_flags(world, i):
    """Own river edge flags (IsWOfRiver bit5, IsNWOfRiver bit6, IsNEOfRiver bit4
    ). world.river_w/nw/ne are taken to be exactly what TerrainBuilder.SetWOfRiver/SetNWOfRiver/
    SetNEOfRiver stored on this plot. exact (read)."""
    return bool(world.river_w[i]), bool(world.river_nw[i]), bool(world.river_ne[i])


def river_crossing_count(world, i):
    """(Plot.GetRiverCrossingCount), maintained.
    Per direction d (DirectionTypes 0 NE..5 NW):
      NE: neighbour.IsNEOfRiver  E: self.IsWOfRiver  SE: self.IsNWOfRiver  SW: self.IsNEOfRiver
      W: neighbour.IsWOfRiver    NW: neighbour.IsNWOfRiver
    The edge never counts if self or the (existing) neighbour is water; a missing neighbour only kills the
    neighbour-owned cases. exact (read) for the steady state; APPROX: the native value is an incrementally kept
    counter (updated when the edge flags are set), so if terrain turns to water after the river flags were set
    the native counter can be stale. We recompute it from current state."""
    if plot_is_water(world, i):
        return 0
    w, nw, ne = plot_river_flags(world, i)
    cnt = 0
    for d in range(6):
        n = world.adjacent(i, d)
        if n != -1 and plot_is_water(world, n):
            continue
        if d == 0:
            v = n != -1 and bool(world.river_ne[n])
        elif d == 1:
            v = w
        elif d == 2:
            v = nw
        elif d == 3:
            v = ne
        elif d == 4:
            v = n != -1 and bool(world.river_w[n])
        else:
            v = n != -1 and bool(world.river_nw[n])
        cnt += bool(v)
    return cnt


# ====================================================================== objects
class Area:
    """Native area object (layout in module docstring). Lua methods."""

    def __init__(self, aid, slot, water, mountains):
        self.id = aid
        self.slot = slot
        self.water = bool(water)
        self.mountains = bool(mountains)  # from the SEED plot's terrain index only
        self.canyons = False
        self.plot_count = 0
        self.coastal_plot_count = 0
        self.coastal_hill_mtn_count = 0
        self.river_edge_count = 0
        self.plots = []                   # convenience (flood order), not a native field

    # --- Lua surface
    def GetID(self):
        """(internal helper)"""
        return self.id

    def GetPlotCount(self):
        """Area.GetPlotCount: as a Lua number. exact (read)."""
        return self.plot_count

    def IsWater(self):
        """(internal helper)"""
        return self.water

    def IsMountains(self):
        """Area.IsMountains: (seed plot terrain index in {2,5,8,11,14}). exact (read)."""
        return self.mountains

    def IsCanyons(self):
        """Area.IsCanyons: always 0 because returns false. exact (read)."""
        return self.canyons

    def HasNoFlatCoast(self):
        """m_iCoastalPlotCount == m_iCoastalHillMtnCount (True also when there are no coastal plots). exact (read).
        NOTE the counts are taken during the area flood with IsCoastalLand(-1), which uses the landmass sizes of
        the PREVIOUS Recalculate (see recalculate())."""
        return self.coastal_plot_count == self.coastal_hill_mtn_count

    def GetRiverEdgeCount(self):
        """(W/NW/NE-of-river) is nonzero. exact (read)."""
        return self.river_edge_count

    def IsNone(self):
        return False

    def __repr__(self):
        return (f"Area(id={self.id:#x} slot={self.slot} water={self.water} mtn={self.mountains} "
                f"plots={self.plot_count} coast={self.coastal_plot_count}/{self.coastal_hill_mtn_count})")


class Landmass:
    """Native landmass (water body / land mass) object. init(id, water), add."""

    def __init__(self, idx, water):
        self.idx = idx
        self.water = bool(water)
        self.num_plots = 0

    def is_lake(self, world):
        """water and num_plots <= LAKE_MAX_AREA_SIZE. exact (read)."""
        return self.water and self.num_plots <= lake_max_area_size(world)


class _RecycledIDContainer:
    """inner object at +8.
      clear: free list rebuilt as 0,1,2,... over all allocated blocks (8 entries/block)
             count=0, maxIndex=0, serial=0, used-list head/tail=NULL.
      alloc: slot = free head (grow by a block of 8 ascending slots if empty)
             insert into the used list in ascending slot order; serial += 0x10000; ID = serial | slot.
    So after a clear the k-th allocation (0-based) gets slot k and ID ((k+1) << 16) | k. exact (read)."""

    def __init__(self):
        self.serial = 0
        self.free = []       # free slots in free-list order
        self.nslots = 0
        self.used = {}       # slot -> Area

    def clear(self):
        self.free = list(range(self.nslots))
        self.serial = 0
        self.used = {}

    def alloc(self):
        if not self.free:
            self.free = list(range(self.nslots, self.nslots + 8))
            self.nslots += 8
        slot = self.free.pop(0)
        self.serial = (self.serial + 0x10000) & 0xFFFFFFFF
        aid = self.serial | slot
        if aid >= 0x80000000:
            aid -= 1 << 32
        return slot, aid

    def order(self):
        return [self.used[s] for s in sorted(self.used)]


# ====================================================================== flood fill
def _flood(world, seed, same):
    """Component of `seed` under the symmetric relation `same(a, b)`, 6 hex neighbours via world.adj (wrap per
    world.wrap_x / wrap_y). The native uses the generic A* pathfinder (GeneratePath(x, y, -1, -1, 0
    Membership is order independent; visit order is not observable in anything stored here. inferred (pathfinder
    neighbour generation itself not traced)."""
    out = [seed]
    seen = {seed}
    k = 0
    adj = world._adj_list
    while k < len(out):
        a = out[k]
        k += 1
        for b in adj[a]:
            if b != -1 and b not in seen and same(a, b):
                seen.add(b)
                out.append(b)
    return out


def _ensure_state(world):
    if not hasattr(world, "landmass"):
        world.landmass = np.full(world.n, -1, np.int32)
        world.landmasses = []
    if not hasattr(world, "_area_ctr"):
        world._area_ctr = _RecycledIDContainer()


def _assign_areas(world):
    """Shared body of Calculate and the main loop of Recalculate.
    For i = 0..numPlots-1: if plot.area == NULL:
      area = container.alloc(); init(id, isWater(plot)); mountains = terrain idx in 0x4924 mask
      canyons = false; plot.area = area; flood fill with
        valid: impassable bit equal AND isWater equal (parent NULL -> valid)
        visit (only for node event 3): plot.area = area; plotCount += 1
              if IsCoastalLand(plot, -1): coastal += 1; if hills or mountain idx: coastalHillMtn += 1
              if & 0x70: riverEdgeCount += 1; resource/natural-wonder tallies (not modelled).
    (Plots that already have an area only extend that area's rect: not modelled.) exact (read)."""
    ctr = world._area_ctr
    water = [plot_is_water(world, i) for i in range(world.n)]
    imp = [plot_is_impassable(world, i) for i in range(world.n)]

    def same(a, b):
        return imp[a] == imp[b] and water[a] == water[b]

    for i in range(world.n):
        if world.area[i] != NO_AREA:
            continue
        slot, aid = ctr.alloc()
        ar = Area(aid, slot, water[i], plot_is_mountain_idx(world, i))
        ctr.used[slot] = ar
        world.areas[aid] = ar
        for j in _flood(world, i, same):
            world.area[j] = aid
            ar.plots.append(j)
            ar.plot_count += 1
            if is_coastal_land(world, j, -1):
                ar.coastal_plot_count += 1
                if plot_is_hills(world, j) or plot_is_mountain_idx(world, j):
                    ar.coastal_hill_mtn_count += 1
            w, nw, ne = plot_river_flags(world, j)
            if w or nw or ne:
                ar.river_edge_count += 1
    world.area_order = [a.id for a in ctr.order()]


def _rebuild_landmasses(world):
    """Landmass rebuild, (tail-jumped from Recalculate with this = map[0x480]).
    Clears for all plots, clears the landmass container, then for
    i = 0..numPlots-1: if plot.landmass == NULL: new landmass (init with
    isWater), count 1, flood with valid (isWater equal only; impassable ignored) and visit
    (count += 1 for each newly claimed plot). exact (read). Landmass ids are not exposed to Lua here; we keep
    the creation index."""
    world.landmass[:] = -1
    world.landmasses = []
    water = [plot_is_water(world, i) for i in range(world.n)]
    for i in range(world.n):
        if world.landmass[i] != -1:
            continue
        lm = Landmass(len(world.landmasses), water[i])
        world.landmasses.append(lm)
        for j in _flood(world, i, lambda a, b: water[a] == water[b]):
            world.landmass[j] = lm.idx
            lm.num_plots += 1


# ====================================================================== AreaBuilder
def recalculate(world):
    """AreaBuilder.Recalculate: on
    1. plot.area = NULL for every plot.
    2. area container clear: IDs restart, slot k <-> k-th new area.
    3. _assign_areas: scan plots in index order (y*W+x); each unassigned plot seeds a new area flood-filled over
       plots with equal (isWater, isImpassable). Consequences: mountains (Impassable terrain) and impassable
       features (ice, most natural wonders) form their OWN areas, separate from surrounding land/water; lakes
       are separate water areas simply by not being connected. First id = 0x10000, then 0x20001, 0x30002 ...
    4. landmass rebuild -- AFTER the areas, so IsCoastalLand(-1) inside step 3 (coastal counts
       HasNoFlatCoast) sees the landmass sizes from the previous Recalculate; on the first call of a fresh map
       plot.landmass is NULL, every coastal count is 0 and HasNoFlatCoast() is True for every area.
    Sets world.area, world.areas, world.area_order (= used-list order = ascending slot = creation order).
    exact (read) except the pathfinder neighbour generation (see _flood: inferred) and the river/impassable
    caches (see river_crossing_count / plot_is_impassable)."""
    _ensure_state(world)
    world.area[:] = NO_AREA
    world._area_ctr.clear()
    world.areas = {}
    _assign_areas(world)
    _rebuild_landmasses(world)
    return world.area_order


def calculate(world):
    """Same per-plot loop as Recalculate but WITHOUT clearing plot areas or the container and WITHOUT the
    landmass rebuild: only plots with plot.area == NULL get (new) areas, IDs continue from the container's
    current serial/free list (existing areas keep their ids, even if terrain changed under them). exact (read)."""
    _ensure_state(world)
    _assign_areas(world)
    return world.area_order


# ====================================================================== Areas namespace
def find_biggest_area(world, water):
    """Arg is Lua-toboolean'ed: nil/none/false -> False, anything else (including the number
    0) -> True. We take Python None/False as False and everything else as True.
    Walks the used list from the head = ascending slot order:
        if area.water == bWater and area.plot_count > best: best = plot_count (strict >, initial best 0)
    -> first area of maximal size in creation order; None if no matching area has > 0 plots. exact (read)."""
    bw = not (water is None or water is False)
    best, bestn = None, 0
    for aid in world.area_order:
        a = world.areas[aid]
        if a.water == bw and a.plot_count > bestn:
            best, bestn = a, a.plot_count
    return best


def get_area(world, aid):
    """Areas.GetArea: id == -1 -> nil; else slot = id & 0xffff (NO serial check)
    and returns whatever lives in that slot. A missing Lua arg becomes 0 -> slot 0. exact (read)."""
    aid = int(aid)
    if aid == -1:
        return None
    slot = aid & 0xFFFF
    for a in world.areas.values():
        if a.slot == slot:
            return a
    return None


def get_count(world):
    """Areas.GetCount: (= inner count). exact (read)."""
    return len(world.area_order)


def get_land_count(world):
    """Areas.GetLandCount: number of areas with water byte == 0. exact (read)."""
    return sum(1 for aid in world.area_order if not world.areas[aid].water)


# ====================================================================== Plot methods
def plot_area(world, i):
    """Plot.GetArea / Plot.GetAreaID (returns area+0 or -1 if NULL). exact (read)."""
    aid = int(world.area[i])
    return world.areas.get(aid) if aid != NO_AREA else None


def is_lake(world, i):
    """Plot.IsLake: landmass non-NULL and (water and
    numPlots <= LAKE_MAX_AREA_SIZE). Uses the landmasses of the last Recalculate. exact (read)."""
    _ensure_state(world)
    k = int(world.landmass[i])
    return k != -1 and world.landmasses[k].is_lake(world)


def is_coastal_land(world, i, min_water_size=0):
    """Lua Plot.IsCoastalLand passes the
    optional 2nd arg (missing -> 0). The area builder passes -1.
      water plot -> False; -1 -> OCEAN_MIN_WATER_SIZE; for d in 0..5 (getPlot slot 0x58 with the tables):
      neighbour exists, isWater, NOT impassable and (min <= 0 or (landmass != NULL and
      landmass.numPlots >= min)) -> True. exact (read)."""
    _ensure_state(world)
    if plot_is_water(world, i):
        return False
    m = int(min_water_size)
    if m == -1:
        m = ocean_min_water_size(world)
    for d in range(6):
        n = world.adjacent(i, d)
        if n == -1 or not plot_is_water(world, n) or plot_is_impassable(world, n):
            continue
        if m <= 0:
            return True
        k = int(world.landmass[n])
        if k != -1 and world.landmasses[k].num_plots >= m:
            return True
    return False


def is_adjacent_to_land(world, i):
    """Plot.IsAdjacentToLand: any of the 6 neighbours exists and is not water
    (a neighbour whose terrain index is outside the terrain table, e.g. -1, counts as land). exact (read)."""
    for d in range(6):
        n = world.adjacent(i, d)
        if n != -1 and not plot_is_water(world, n):
            return True
    return False


def plot_xy_with_range_check(world, x, y, dx, dy, rng):
    """plotXYWithRangeCheck(xy, dx, dy, range): (dx,dy) are AXIAL offsets.
    dist = |dx|+|dy| if dx^dy >= 0 else max(|dx|,|dy|); dist > range -> NULL; else
    ax = x - floor(y/2) + dx; ny = y + dy; getPlot(ax + floor(ny/2), ny) (wrap rules of the map). exact (read)."""
    dist = abs(dx) + abs(dy) if (dx ^ dy) >= 0 else max(abs(dx), abs(dy))
    if dist > rng:
        return -1
    ny = y + dy
    return world.plot_index(x - (y >> 1) + dx + (ny >> 1), ny)


def is_fresh_water(world, i):
    """water -> False; impassable -> False; mountain index mask -> False
      river crossing count > 0 -> True
      for dx in -1..1, for dy in -1..1: p = plotXYWithRangeCheck(dx, dy, 1) (7 plots incl. self):
          p.landmass non-NULL and is_lake -> True; p.feature has AddsFreshWater -> True.
    Inherits the APPROX of river_crossing_count (counter staleness)."""
    if plot_is_water(world, i) or plot_is_impassable(world, i) or plot_is_mountain_idx(world, i):
        return False
    if river_crossing_count(world, i) > 0:
        return True
    _ensure_state(world)
    x, y = world.xy(i)
    for dx in (-1, 0, 1):
        for dy in (-1, 0, 1):
            p = plot_xy_with_range_check(world, x, y, dx, dy, 1)
            if p == -1:
                continue
            k = int(world.landmass[p])
            if k != -1 and world.landmasses[k].is_lake(world):
                return True
            if _feature_flag(world, p, "AddsFreshWater"):
                return True
    return False


# ====================================================================== Map namespace
def find_second_continent(world, i, rng):
    """c = plot.continent; plot water or c == -1 -> False;
      for dx in -r..r, dy in -r..r: p = plotXYWithRangeCheck(dx, dy, r); p exists, not water and
      p.continent != c (a land plot with continent -1 also counts) -> True. Else False."""
    c = int(world.continent[i])
    if plot_is_water(world, i) or c == -1:
        return False
    x, y = world.xy(i)
    r = int(rng)
    for dx in range(-r, r + 1):
        for dy in range(-r, r + 1):
            p = plot_xy_with_range_check(world, x, y, dx, dy, r)
            if p != -1 and not plot_is_water(world, p) and int(world.continent[p]) != c:
                return True
    return False


def find_water(world, i, rng, fresh=False):
    """Map.FindWater(plot, range, bFresh).
    3rd arg Lua-toboolean'ed (nil/false -> False, else True). exact (read):
      not fresh: any plot within the axial range (plotXYWithRangeCheck) that isWater -> True.
      fresh: any plot in range with IsFreshWater(p) and NOT natural-wonder feature (
             ) -> True. (A fresh-water plot is never water itself.)"""
    bf = not (fresh is None or fresh is False)
    x, y = world.xy(i)
    r = int(rng)
    for dx in range(-r, r + 1):
        for dy in range(-r, r + 1):
            p = plot_xy_with_range_check(world, x, y, dx, dy, r)
            if p == -1:
                continue
            if bf:
                if is_fresh_water(world, p) and not _feature_flag(world, p, "NaturalWonder"):
                    return True
            elif plot_is_water(world, p):
                return True
    return False


def continents_in_use(world):
    """Map.GetContinentsInUse: for e = 0 .. numContinentDefinitions-1 (DB
    Continents count): if finds a continent object with id e in the map's
    continent vector -> append e. Result is ASCENDING continent type index.
    Continent objects are created get-or-create, called from SetContinentType whenever
    a plot is set to a type, and are not removed there.
    exact (read) for order; inferred for membership: we use world.continent_objects (a set another module may
    maintain to mirror get-or-create) if present, else the set of continent ids present on plots (differs only
    if a continent was created and later had all its plots overwritten without the map's list being reset)."""
    ids = getattr(world, "continent_objects", None)
    if ids is None:
        ids = set(int(c) for c in np.unique(world.continent) if c >= 0)
    rows = _rows(world, "Continents")
    lim = len(rows) if rows else (max(ids) + 1 if ids else 0)
    return [e for e in range(lim) if e in ids]


def continent_plots(world, cid):
    """Map.GetContinentPlots: for i = 0..numPlots-1:
    cid -> append i (plot INDEX, ascending). Missing arg -> 0. exact (read)."""
    c = int(cid)
    return [int(i) for i in np.nonzero(world.continent == c)[0]]


def plot_distance(world, x1, y1, x2, y2):
    """Map.GetPlotDistance (4 args x1,y1,x2,y2; or 2 args = plot indices, x = i % W
      dx = (x2 - floor(y2/2)) - (x1 - floor(y1/2)); dy = y2 - y1
      d(dx) = |dx|+|dy| if (dx >= 0) == (dy >= 0) else max(|dx|,|dy|)
      wrapX: result = min(d(dx), d(dx-W), d(dx+W)). wrapY is NOT considered.
    (Any other arg count asserts and returns W.)"""
    dx = (x2 - (y2 >> 1)) - (x1 - (y1 >> 1))
    dy = y2 - y1

    def d(a):
        return abs(a) + abs(dy) if (a >= 0) == (dy >= 0) else max(abs(a), abs(dy))

    r = d(dx)
    if world.wrap_x:
        r = min(r, d(dx - world.W), d(dx + world.W))
    return r


def plot_distance_idx(world, i1, i2):
    """2-argument form of Map.GetPlotDistance (idiv by = W). exact (read)."""
    return plot_distance(world, i1 % world.W, i1 // world.W, i2 % world.W, i2 // world.W)


def get_map_size_semantics():
    """Map.GetMapSize: returns int.
    config value: row = (v < rowcount -> row by index, else binary search on =
    field: the Maps row INDEX. So Map.GetMapSize() returns the GameInfo.Maps Index (not the hash).
    exact (read) for the data flow; ' is Index' is inferred from the row layout."""
    return "GameInfo.Maps row Index (int), -1 if the configured map size was not found"


# ====================================================================== self test
class _StubGameInfo:
    _T = ["GRASS", "PLAINS", "DESERT", "TUNDRA", "SNOW"]

    def rows(self, table):
        if table == "Terrains":
            out = []
            for k in range(15):
                kind = k % 3  # 0 flat, 1 hills, 2 mountain
                out.append({"Index": k, "TerrainType": f"TERRAIN_{self._T[k // 3]}" + ["", "_HILLS", "_MOUNTAIN"][kind],
                            "Water": 0, "Hills": int(kind == 1), "Mountain": int(kind == 2),
                            "Impassable": int(kind == 2), "ShallowWater": 0})
            out.append({"Index": 15, "TerrainType": "TERRAIN_COAST", "Water": 1, "Hills": 0, "Mountain": 0,
                        "Impassable": 0, "ShallowWater": 1})
            out.append({"Index": 16, "TerrainType": "TERRAIN_OCEAN", "Water": 1, "Hills": 0, "Mountain": 0,
                        "Impassable": 0, "ShallowWater": 0})
            return out
        if table == "Features":
            return [{"Index": 0, "FeatureType": "FEATURE_ICE", "Impassable": 1, "AddsFreshWater": 0, "NaturalWonder": 0},
                    {"Index": 1, "FeatureType": "FEATURE_OASIS", "Impassable": 0, "AddsFreshWater": 1, "NaturalWonder": 0}]
        raise KeyError(table)


if __name__ == "__main__":
    W, H = 12, 8
    w = World(W, H, wrap_x=True, wrap_y=False, gameinfo=_StubGameInfo())
    pic = [  # row 0 at the bottom; '.' ocean, ',' coast, 'g' grass, 'h' grass hills, 'M' grass mountain, 'L' lake
        "............",
        "..gggg...gg.",
        "..gMMg...gh.",
        "..ggLg.....,",
        "..gggg....,,",
        "............",
        ".hh.....g...",
        "............",
    ]
    code = {".": 16, ",": 15, "g": 0, "h": 1, "M": 2, "L": 15}
    for y, row in enumerate(pic):
        for x, ch in enumerate(row):
            w.terrain[y * W + x] = code[ch]
    w.feature[0] = 0  # ice on ocean plot (0,0): impassable water -> own water area
    print("first Recalculate:", [hex(a) for a in recalculate(w)])
    print("second Recalculate (coastal counts now see landmasses):")
    recalculate(w)
    for aid in w.area_order:
        print("  ", w.areas[aid], "HasNoFlatCoast=", w.areas[aid].HasNoFlatCoast())
    for y in range(H - 1, -1, -1):
        print("  " + " " * (y & 1) + " ".join(f"{w.areas[int(w.area[y * W + x])].slot:x}" for x in range(W)))
    print("biggest land:", find_biggest_area(w, False), " biggest water:", find_biggest_area(w, True))
    print("land count", get_land_count(w), "count", get_count(w))
    lake = 3 * W + 4
    print("lake plot is_lake", is_lake(w, lake), " neighbour fresh", is_fresh_water(w, 3 * W + 3),
          " coastal(0)", is_coastal_land(w, 3 * W + 3), " coastal(-1)", is_coastal_land(w, 3 * W + 3, -1))
    print("dist (0,0)-(11,0) wrap:", plot_distance(w, 0, 0, 11, 0), " (2,1)-(5,4):", plot_distance(w, 2, 1, 5, 4))
    w.continent[[1 * W + 2, 1 * W + 3]] = 0
    w.continent[[1 * W + 9, 2 * W + 10]] = 2
    print("continents in use", continents_in_use(w), " plots of 2:", continent_plots(w, 2),
          " second continent near (3,1) r=6:", find_second_continent(w, 1 * W + 3, 6))
    print("find_water (3,2) r1:", find_water(w, 2 * W + 3, 1), " fresh r1:", find_water(w, 2 * W + 3, 1, True))
