"""TerrainBuilder.StampContinents() for the offline map: assigns a continent type to every land plot.

Algorithm
---------
1. contList = [Continents.Index for every row in table order], then shuffled IN PLACE with the map RNG:
       for i in 0..n-1:  j = i + rng.get((u16)(n - i), NULL);  if j != i: swap(contList[i], contList[j])
   n = 43 in the vanilla DB -> exactly 43 draws with max 43, 42, ..., 1 on EVERY call, regardless of the map.
   This is the only RNG use of the whole algorithm.
2. numCont = max(1, Maps[mapSize].Continents)
   land    = Map.GetLandPlotCount()                    (number of non-water plots)
   minSize = (land / numCont) / 3                      (C int division)
   if #{land areas with nPlots >= minSize} == 0:
       t = numCont-th largest land-area size           (-1 if numCont > #areas or > #land areas)
       if t == -1 or #{land areas >= t} < numCont: NOTHING is stamped (RNG already consumed)
       minSize = t
3. core(numCont, minSize, contList):
   a. entries = [(areaId, count=1, size)] for land areas with size > minSize (strict), in area-container order
      (world.area_order). Sorted with a stable sort by float(size)/count descending (float32 division).
      If entries is empty: the largest land area (first with the max size) is used, but if its id is 0
      ("No land areas exist!") nothing else is stamped.
      Quirk: in that fallback the area gets numCont+1 continents.
   b. while len(entries) < numCont (one step per missing continent): entries[0].count += 1, then bubble
      entries[0] down: for i=1..: if ratio(e[i-1]) > ratio(e[i]) stop else swap (ties move down).
      if len(entries) > numCont: drop the last (smallest) ones.
   c. for each entry: split(areaId, count), creating "regions"; region k (global creation order) gets continent
      type contList[k].
   d. leftover land areas (not water, not mountains, not canyons, nPlots != 0, not in entries) get the continent
      of the region whose BFS-Voronoi cell contains their centroid, applied to their land plots that still have
      continent -1.
   e. every remaining plot with continent -1 that is land or a lake gets the continent of the nearest
      continent plot (multi-source BFS over the whole grid).

split(areaId, count), n = min(count, 253):
   n == 1 -> single(): passable (not impassable terrain/feature) land plots of the area = one region.
   n >= 2 -> grid1 = area plots + "holes" (land plots of other areas with >= 5 of 6 neighbours in the area).
   If empty -> single().  If not one connected component -> single().
   Seeds: repeat until n seeds: multi-source BFS from all coast cells (area cells with an in-grid non-area
   neighbour, row-major order) plus the seeds found so far; the LAST cell dequeued becomes the next seed
   (farthest point). A repeated seed aborts the search.
   Then multi-source BFS from the seeds (seed k = label k) labels the area (Voronoi by BFS order) and each
   label becomes one region.

Grid / BFS conventions: byte grid W*H, index x + W*y; free=0xfe; wraps in x only when the map wraps in x, never
in y; cube coords (q = x - (y>>1), r = y, s = -q-r) are kept UNWRAPPED in the BFS queue. BFS neighbour order,
as (dq, dr):
    (0,+1) NE, (-1,0) W, (+1,-1) SE, (0,-1) SW, (+1,0) E, (-1,+1) NW.
A cell is claimed by the first queue element that reaches it (label copied from the dequeued cell).

Needs from the area module (world.areas / world.area / world.area_order): see _area_* helpers below.
"""
import numpy as np

from world import NO_CONTINENT

FREE = 0xFE
AREA = 0xFF
MAX_REGIONS_PER_AREA = 0xFD
LAKE_MAX_AREA_SIZE_DEFAULT = 9       # GlobalParameters LAKE_MAX_AREA_SIZE

# BFS neighbour table, .data: (dq, dr)
DIRS_BFS = ((0, 1), (-1, 0), (1, -1), (0, -1), (1, 0), (-1, 1))
# hole-fill neighbour table, .data (used, popcount only -> order irrelevant)
DIRS_HOLE = ((0, 1), (-1, 1), (-1, 0), (0, -1), (1, -1), (1, 0))


def _cdiv(a, b):
    """C/x64 idiv: truncation toward zero."""
    q = abs(a) // abs(b)
    return q if (a >= 0) == (b >= 0) else -q


# ---------------------------------------------------------------------------------------------- inputs
def _area_size(a):
    """Area+4 = number of plots."""
    for k in ("num_plots", "nplots", "plot_count", "size", "num_tiles"):
        v = getattr(a, k, None)
        if v is not None:
            return int(v)
    raise AttributeError("StampContinents: Area object has no plot-count attribute "
                         "(expected num_plots, Area+4)")


def _area_water(a):
    """(internal helper)"""
    return bool(getattr(a, "water"))


def _area_mountains(a):
    """Lua Area:IsMountains()."""
    return bool(getattr(a, "mountains", getattr(a, "is_mountains", False)))


def _area_canyons(a):
    """Lua Area:IsCanyons()."""
    return bool(getattr(a, "canyons", getattr(a, "is_canyons", False)))


def _areas_in_order(world):
    return [world.areas[i] for i in world.area_order]


def _land_plot_count(world):
    """Map (Lua Map.GetLandPlotCount). inferred: non-water plots."""
    return int((~world.water_mask()).sum())


def _num_continents(world, map_size, num_continents):
    """Maps.Continents, clamped to >= 1."""
    if num_continents is None:
        if map_size is None:
            map_size = getattr(world, "map_size", None)
        if map_size is None:
            raise ValueError("StampContinents: need map_size (MapSizeType or Maps index) or num_continents")
        rows = world.gameinfo.rows("Maps")
        if isinstance(map_size, str):
            row = next(r for r in rows if r["MapSizeType"] == map_size)
        else:
            row = rows[int(map_size)]
        num_continents = int(row["Continents"])
    return max(1, int(num_continents))


def _lake_max(world):
    gi = world.gameinfo
    try:
        for r in gi.rows("GlobalParameters"):
            if r["Name"] == "LAKE_MAX_AREA_SIZE":
                return int(r["Value"])
    except Exception:
        pass
    return LAKE_MAX_AREA_SIZE_DEFAULT


class _Ctx:
    """The Region_Builder working object: map + 3 byte grids + a W*H cube queue."""

    def __init__(self, world):
        self.w = world
        self.W, self.H = world.W, world.H
        self.wrap = bool(world.wrap_x)          # copied into each grid
        n = world.n
        self.area = [int(a) for a in world.area]
        water = world.water_mask()
        self.water = [bool(v) for v in water]
        self.impassable = [self._impassable(i) for i in range(n)]
        lake_max = _lake_max(world)
        self.lake = [False] * n
        lm = getattr(world, "landmass", None)
        for i in range(n):
            if self.water[i]:
                # the Landmass ("m_pkLandmass" assert; groups by water-ness only), so use it
                # when available (integration fix); fall back to the plot's area otherwise.
                if lm is not None and int(lm[i]) >= 0:
                    L = world.landmasses[int(lm[i])]
                    self.lake[i] = bool(L.water) and L.num_plots <= lake_max
                else:
                    a = world.areas.get(self.area[i])
                    self.lake[i] = a is not None and _area_water(a) and _area_size(a) <= lake_max

    def _impassable(self, i):
        """maintained: Terrains.Impassable or
        Features.Impassable.  Assumed up to date (exact semantics, read)."""
        w = self.w
        if w.terrain_flag(i, "impassable"):
            return True
        f = int(w.feature[i])
        if f >= 0:
            try:
                return bool(w.gameinfo.rows("Features")[f]["Impassable"])
            except Exception:
                return False
        return False

    # grid geometry ------------------------------------------------------------------------------
    def cell(self, q, r):
        """cube (q, r) -> grid index or -1 (x wraps if the map wraps in x; y never wraps)."""
        if r < 0 or r >= self.H:
            return -1
        x = q + (r >> 1)
        if self.wrap:
            x %= self.W
        elif x < 0 or x >= self.W:
            return -1
        return r * self.W + x

    def cube_of(self, idx):
        x, y = idx % self.W, idx // self.W
        return (x - (y >> 1), y)

    # map access ---------------------------------------------------------------------------------
    def set_continent(self, i, cont):
        """water plots that are not lakes get -1, everything else gets cont
        (the continent bounding-box bookkeeping is not modelled)."""
        if self.water[i] and not self.lake[i]:
            self.w.continent[i] = NO_CONTINENT
        else:
            self.w.continent[i] = cont

    # helpers ------------------------------------------------------------------------------------
    def bfs(self, grid, queue, val):
        """multi-source BFS. queue = list of unwrapped cubes (already labelled).
        Cells == val are claimed with the label of the dequeued cell. Returns the full queue."""
        head = 0
        cell = self.cell
        while head < len(queue):
            q, r = queue[head]
            head += 1
            lab = grid[cell(q, r)]
            for dq, dr in DIRS_BFS:
                nq, nr = q + dq, r + dr
                ni = cell(nq, nr)
                if ni >= 0 and grid[ni] == val:
                    grid[ni] = lab
                    queue.append((nq, nr))
        return queue

    def boundary_seeds(self, grid, queue, match, label):
        """row-major scan; every cell == match with an in-grid FREE neighbour is appended
        (canonical cube) and set to label."""
        W, H, cell = self.W, self.H, self.cell
        for y in range(H):
            for x in range(W):
                idx = y * W + x
                if grid[idx] != match:
                    continue
                q = x - (y >> 1)
                for dq, dr in DIRS_BFS:
                    ni = cell(q + dq, y + dr)
                    if ni >= 0 and grid[ni] == FREE:
                        queue.append((q, y))
                        grid[idx] = label
                        break
        return queue

    def first_cell(self, grid, val):
        """first cell (row-major) == val -> canonical cube, or None."""
        try:
            return self.cube_of(grid.index(val))
        except ValueError:
            return None

    def mark_area_passable(self, grid, area_id, val):
        """land, passable plots of the area. Returns count."""
        n = 0
        for i in range(self.w.n):
            if self.area[i] == area_id and not self.water[i] and not self.impassable[i]:
                grid[i] = val
                n += 1
        return n

    def mark_area_with_holes(self, grid, area_id, val):
        """all plots of the area, plus land plots of other areas with >= 5 of their 6
        in-grid neighbours in the area (bitmask popcount > 4). Returns count."""
        n = 0
        area, cell = self.area, self.cell
        for i in range(self.w.n):
            if area[i] == area_id:
                grid[i] = val
                n += 1
            elif not self.water[i]:
                q, r = self.cube_of(i)
                cnt = 0
                for dq, dr in DIRS_HOLE:
                    ni = cell(q + dq, r + dr)
                    if ni >= 0 and area[ni] == area_id:
                        cnt += 1
                if cnt > 4:
                    grid[i] = val
                    n += 1
        return n

    def emit_region(self, outvec, cont_list, grid, label):
        """continent type contList[len(outvec)] for every plot whose cell == label
        appends (cx, cy, n, cont) to outvec."""
        k = len(outvec)
        if k >= len(cont_list):
            raise NotImplementedError("StampContinents: more regions than Continents rows "
                                      "(native asserts and reads out of range)")
        cont = cont_list[k]
        sx = sy = n = 0
        W = self.W
        for idx in range(self.w.n):          # y outer, x inner == index order
            if grid[idx] == label:
                sx += idx % W
                sy += idx // W
                n += 1
                self.set_continent(idx, cont)
        if n == 0:
            raise NotImplementedError("StampContinents: empty region -> native integer division by zero")
        outvec.append((_cdiv(sx, n), _cdiv(sy, n), n, cont))

    def single(self, outvec, cont_list, area_id):
        """(internal helper)"""
        g = [FREE] * self.w.n
        if self.mark_area_passable(g, area_id, 0):
            self.emit_region(outvec, cont_list, g, 0)


# ---------------------------------------------------------------------------------------------- core
def _split_area(ctx, outvec, area_id, count, cont_list):
    """(internal helper)"""
    n_cont = min(count, MAX_REGIONS_PER_AREA)
    if n_cont == 0:
        return
    if n_cont == 1:
        ctx.single(outvec, cont_list, area_id)
        return
    N = ctx.w.n
    g1 = [FREE] * N
    ctx.mark_area_with_holes(g1, area_id, 0)
    pt = ctx.first_cell(g1, 0)
    if pt is None:                                        # "Area %d has no passable plots"
        ctx.single(outvec, cont_list, area_id)
        return
    g1[ctx.cell(*pt)] = AREA
    ctx.bfs(g1, [pt], 0)
    if ctx.first_cell(g1, 0) is not None:                 # "not a single connected region"
        ctx.single(outvec, cont_list, area_id)
        return

    seeds = []
    while True:
        g2 = list(g1)
        queue = ctx.boundary_seeds(g2, [], AREA, 0)
        for s in seeds:
            queue.append(s)
            g2[ctx.cell(*s)] = 0
        ctx.bfs(g2, queue, AREA)
        if not queue:
            raise NotImplementedError("StampContinents: area without coast and seeds (native reads "
                                      "queue[-1] out of range)")
        cand = queue[-1]
        if cand in seeds:                                 # "Error finding singular points"
            break
        seeds.append(cand)
        if len(seeds) >= n_cont:
            break
    seeds = seeds[:n_cont]

    g2 = list(g1)                                         # memcpy grid1 -> grid2
    queue = []
    for k, s in enumerate(seeds):
        queue.append(s)
        g2[ctx.cell(*s)] = k
    ctx.bfs(g2, queue, AREA)
    # cell counts + eastl::sort of the seed array: no effect on the output (dead), not ported
    for k in range(len(seeds)):
        ctx.emit_region(outvec, cont_list, g2, k)

    if not outvec:                                        # (outvec is global over all areas)
        g = [FREE] * N
        if ctx.mark_area_passable(g, area_id, 0):
            ctx.emit_region(outvec, cont_list, g, 0)


def _assign_leftover_areas(ctx, cleanup, outvec):
    """BFS-Voronoi of the existing regions over the whole grid; each leftover area takes the
    region of its centroid cell.  cleanup entries are dicts with keys id, cont, q, r."""
    w = ctx.w
    g = [FREE] * w.n
    for k, (_, _, _, cont) in enumerate(outvec):
        for i in range(w.n):
            if w.continent[i] == cont and not ctx.water[i] and not ctx.impassable[i]:
                g[i] = k
    queue = []
    for k in range(len(outvec)):
        ctx.boundary_seeds(g, queue, k, k)
    ctx.bfs(g, queue, FREE)
    for e in cleanup:
        e["cont"] = NO_CONTINENT
        ci = ctx.cell(e["q"], e["r"])
        if ci >= 0:
            lab = g[ci]
            if lab < len(outvec):
                e["cont"] = outvec[lab][3]


def _final_fill(ctx, cont_list):
    """label every plot whose continent is in contList with its index, BFS over
    the whole grid from the label boundaries (row-major), then every land/lake plot still at -1 gets
    contList[label]."""
    w = ctx.w
    g = [FREE] * w.n
    lim = min(len(cont_list), MAX_REGIONS_PER_AREA)
    for i in range(w.n):                                  # (no break: last match wins)
        c = int(w.continent[i])
        for k in range(lim):
            if c == cont_list[k]:
                g[i] = k
    queue = []
    W, H, cell = ctx.W, ctx.H, ctx.cell
    for y in range(H):
        for x in range(W):
            idx = y * W + x
            if g[idx] == FREE:
                continue
            q = x - (y >> 1)
            for dq, dr in DIRS_BFS:
                ni = cell(q + dq, y + dr)
                if ni >= 0 and g[ni] == FREE:
                    queue.append((q, y))                  # with label = own value (no-op)
                    break
    ctx.bfs(g, queue, FREE)
    for i in range(w.n):
        if ctx.water[i] and not ctx.lake[i]:
            continue
        if w.continent[i] != NO_CONTINENT:
            continue
        lab = g[i]
        if lab >= len(cont_list):
            raise NotImplementedError("StampContinents: plot unreachable from any continent (native reads "
                                      "contList out of range)")
        ctx.set_continent(i, cont_list[lab])


def _float_ratio(e):
    return np.float32(e[2]) / np.float32(e[1])


def _core(world, num_cont, min_size, cont_list):
    """Returns numCont, or 0 when nothing was stamped."""
    areas = _areas_in_order(world)
    entries = []                                          # [id, count, size]
    best_id, best = 0, 0
    counted = 0
    for a in areas:
        if _area_water(a):
            continue
        sz = _area_size(a)
        if sz > best:
            best_id, best = int(a.id), sz
        if sz > min_size:
            entries.append([int(a.id), 1, sz])
            counted += 1
    if len(entries) > 28:
        raise NotImplementedError("StampContinents: >28 landmass entries -> eastl introsort path "
                                  "not ported")
    # eastl insertion sort (stable), comparator ratio(a) > ratio(b)
    for i in range(1, len(entries)):
        t = entries[i]
        rt = _float_ratio(t)
        j = i
        while j > 0 and rt > _float_ratio(entries[j - 1]):
            entries[j] = entries[j - 1]
            j -= 1
        entries[j] = t
    if not entries:
        if best_id == 0:                                  # "No land areas exist!"
            return 0
        entries.append([best_id, 1, best])
    if counted < num_cont:
        for _ in range(num_cont - counted):
            entries[0][1] += 1
            for i in range(1, len(entries)):
                if _float_ratio(entries[i - 1]) > _float_ratio(entries[i]):
                    break
                entries[i - 1], entries[i] = entries[i], entries[i - 1]
    elif counted > num_cont:
        del entries[len(entries) - (counted - num_cont):]
    if not entries:
        return 0

    ctx = _Ctx(world)
    outvec = []
    for aid, cnt, _ in entries:
        _split_area(ctx, outvec, aid, cnt, cont_list)

    entry_ids = {e[0] for e in entries}
    cleanup = []
    for a in areas:
        if _area_water(a) or _area_mountains(a) or _area_canyons(a) or _area_size(a) == 0:
            continue
        if int(a.id) in entry_ids:
            continue
        cleanup.append({"id": int(a.id), "cont": NO_CONTINENT, "q": 0, "r": 0, "n": 0})
    if cleanup:
        by_id = {}
        for e in cleanup:
            by_id.setdefault(e["id"], e)
        W = world.W
        for i in range(world.n):                          # plot index order, plots
            e = by_id.get(ctx.area[i])
            if e is not None:
                x, y = i % W, i // W
                e["q"] += x - (y >> 1)
                e["r"] += y
                e["n"] += 1
        for e in cleanup:
            n = _area_size(world.areas[e["id"]])
            assert n == e["n"], "area clean-up list: plot count mismatch"
            e["q"] = _cdiv(e["q"], n)
            e["r"] = _cdiv(e["r"], n)
        _assign_leftover_areas(ctx, cleanup, outvec)
        for i in range(world.n):
            if ctx.water[i] or world.continent[i] != NO_CONTINENT:
                continue
            e = by_id.get(ctx.area[i])
            if e is not None:
                ctx.set_continent(i, e["cont"])
    if cont_list:
        _final_fill(ctx, cont_list)
    return num_cont


def _shuffle_continents(world, rng):
    """(internal helper)"""
    rows = world.gameinfo.rows("Continents")
    lst = [int(r.get("Index", k)) if isinstance(r, dict) else k for k, r in enumerate(rows)]
    n = len(lst)
    for i in range(n):
        j = i + rng.get((n - i) & 0xFFFF, None)
        if j != i:
            lst[i], lst[j] = lst[j], lst[i]
    return lst


def stamp_continents(world, rng, map_size=None, num_continents=None):
    """TerrainBuilder.StampContinents(). Sets world.continent in place.

    map_size: MapSizeType string or Maps index (or world.map_size); or pass num_continents directly
    (= Maps.Continents of the map size). world.continent is NOT reset first (native does not either).
    Returns numCont (0 when the core bailed out, None when the size precheck asserted)."""
    num_cont = _num_continents(world, map_size, num_continents)
    cont_list = _shuffle_continents(world, rng)            # RNG first, unconditionally
    land = _land_plot_count(world)
    min_size = _cdiv(_cdiv(land, num_cont), 3)
    areas = _areas_in_order(world)
    land_sizes = [_area_size(a) for a in areas if not _area_water(a)]
    if sum(1 for s in land_sizes if s >= min_size) == 0:
        # numCont-th largest land area size (std::sort greater), -1 if not enough areas
        if num_cont > len(areas) or num_cont > len(land_sizes):
            return None                                   # "No large landmasses, and also not as many..."
        t = sorted(land_sizes, reverse=True)[num_cont - 1]
        if sum(1 for s in land_sizes if s >= t) < num_cont:
            return None
        min_size = t
    return _core(world, num_cont, min_size, cont_list)


# ---------------------------------------------------------------------------------------------- self-test
if __name__ == "__main__":
    import sqlite3

    import env
    DB = "file:%s?mode=ro" % env.current().require("gameplay_db")

    class StubGameInfo:
        def __init__(self):
            c = sqlite3.connect(DB, uri=True)
            c.row_factory = sqlite3.Row
            self._t = {}
            for t in ("Continents", "Maps"):
                self._t[t] = [dict(r) for r in c.execute(f"select * from {t} order by rowid")]
            self._t["Features"] = []
            terr = []
            for k in range(17):
                terr.append({"Index": k, "Water": int(k in (15, 16)), "Mountain": int(k in (2, 5, 8, 11, 14)),
                             "Hills": int(k in (1, 4, 7, 10, 13)), "Impassable": int(k in (2, 5, 8, 11, 14)),
                             "ShallowWater": int(k == 15)})
            self._t["Terrains"] = terr
            for k, r in enumerate(self._t["Continents"]):
                r["Index"] = k

        def rows(self, t):
            return self._t[t]

    class Rng:
        def __init__(self, seed):
            self.seed = seed & 0xFFFFFFFF
            self.log = []

        def get(self, mx, label):
            self.seed = (self.seed * 1103515245 + 12345) & 0xFFFFFFFF
            v = ((self.seed >> 16) * (mx & 0xFFFF)) >> 16
            self.log.append((mx, label, v))
            return v

    class Area:
        def __init__(self, aid, water):
            self.id, self.water, self.num_plots = aid, water, 0
            self.mountains = self.canyons = False

    from world import World

    def stub_areas(w):
        """TEST ONLY: flood fill land vs water in index order, ids 1, 2, 3, ... (not the engine's rules)."""
        aid = 0
        for s in range(w.n):
            if w.area[s] != -1:
                continue
            aid += 1
            wat = w.is_water(s)
            a = w.areas[aid] = Area(aid, wat)
            w.area_order.append(aid)
            st = [s]
            w.area[s] = aid
            while st:
                i = st.pop()
                a.num_plots += 1
                for d in range(6):
                    j = w.adjacent(i, d)
                    if j >= 0 and w.area[j] == -1 and w.is_water(j) == wat:
                        w.area[j] = aid
                        st.append(j)

    gi = StubGameInfo()
    W, H = 30, 18
    w = World(W, H, wrap_x=True, wrap_y=False, gameinfo=gi)
    w.terrain[:] = 16
    rs = np.random.RandomState(1)
    for cx, cy, rad in ((6, 9, 5), (19, 8, 6), (27, 15, 2), (12, 2, 1)):
        for i in range(w.n):
            x, y = i % W, i // W
            dx = min(abs(x - cx), W - abs(x - cx))
            if dx * dx + (y - cy) ** 2 <= rad * rad:
                w.terrain[i] = rs.choice([0, 3, 6, 1, 2])
    stub_areas(w)
    rng = Rng(12345)
    res = stamp_continents(w, rng, map_size="MAPSIZE_SMALL")   # Continents = 3
    print("numCont returned:", res, " RNG draws:", len(rng.log), "maxes:", [m for m, _, _ in rng.log][:5], "...")
    names = {k: r["ContinentType"][10:14] for k, r in enumerate(gi.rows("Continents"))}
    used = sorted({int(c) for c in w.continent if c >= 0})
    print("continents used:", [gi.rows("Continents")[c]["ContinentType"] for c in used])
    sym = {c: chr(ord("A") + k) for k, c in enumerate(used)}
    for y in range(H - 1, -1, -1):
        row = " " if y & 1 else ""
        for x in range(W):
            i = y * W + x
            c = int(w.continent[i])
            row += (sym[c] if c >= 0 else ("~" if w.is_water(i) else "?")) + " "
        print(row)
    land_unset = [i for i in range(w.n) if not w.is_water(i) and w.continent[i] < 0]
    print("land plots without continent:", len(land_unset))
