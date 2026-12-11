"""TerrainBuilder setters and Plot getters of the offline map.

"exact" = matches the game's behaviour as far as it was checked; "inferred" = semantic conclusion with the reason
given; APPROX = known deviation. Anything that cannot be pinned down raises NotImplementedError.

Edge meaning: the "X of river/cliff" flag on plot P is the edge between P and its neighbour in direction:
  NE-of -> SW neighbour (dir 3)   W-of -> E neighbour (dir 1)   NW-of -> SE neighbour (dir 2)
World mapping: river_ne/river_w/river_nw, river_ne_flow/river_w_flow/river_nw_flow, cliff_ne/cliff_w/cliff_nw.

Lazily created World attributes (world.py is not edited):
  world.river_mask (u8[n])  river crossing mask (bit d = river on the edge towards direction d)
  world.cliff_mask (u8[n])  cliff crossing mask
  world.impassable (bool[n]) cached impassable flag
  world.land_plot_count, world.num_natural_wonders
  world.feature_layouts     {plot: tuple(plots)} multi-plot feature layouts; only honoured, never created here
                            (SetMultiPlotFeatureType is not implemented)
  world.rivers              {river_id: [(plotA, plotB), ...]}, world.river_next_id  (simple river model, APPROX;
                            rivers.py has the exact one)
Lazy initialisation recomputes these caches from the current state, which equals the game's value when every
earlier change went through these setters - inferred.

Global assumption: the game option WORLD_BUILDER is false. With it true the river/cliff clean-up and the resource
re-validation of SetTerrainType are skipped.

Gameplay-only side effects that are NOT modelled: UI events, appeal, game signals, national parks, units/cities on
the plot, map/area resource tallies, volcano/disaster registration.
"""
import zlib

import numpy as np

import areas as _areas

APPROX = True   # module-level: river-ID bookkeeping and two CanHaveResource conditions are approximations

TERRAIN_COAST = 15
FALLBACK_TERRAIN_HASH = 0x83e7c630   # Types.Hash("TERRAIN_GRASS")
DIR_OF_FLAG = {"NE": 3, "W": 1, "NW": 2}       # neighbour direction of the edge owned by the flag
VALID_FLOW = {"NE": (-1, 2, 5), "NW": (-1, 1, 4), "W": (-1, 0, 3)}


# ====================================================================== helpers
def lua_truthy(v):
    """Lua toboolean as done by the glues (type nil -> false, boolean -> value, anything else ->
    true, so the number 0 is TRUE). exact (read)."""
    return not (v is None or v is False)


def _type_hash(s):
    v = (~zlib.crc32(s.encode("utf-8"))) & 0xFFFFFFFF
    return v - (1 << 32) if v >= 1 << 31 else v


def _rows(world, table):
    return world.gameinfo.rows(table)


def _row_hash(row, keycol):
    h = row.get("Hash")
    return int(h) if h is not None else _type_hash(row[keycol])


def _lookup(world, table, keycol, v):
    """v (as u32) < rowcount -> row by index, else binary search on the row type hash. exact (read)."""
    rows = _rows(world, table)
    u = int(v) & 0xFFFFFFFF
    if u < len(rows):
        return rows[u]
    for r in rows:
        if _row_hash(r, keycol) & 0xFFFFFFFF == u:
            return r
    return None


def _terrain_row(world, t):
    rows = _rows(world, "Terrains")
    return rows[t] if 0 <= t < len(rows) else None


def _feature_row(world, f):
    rows = _rows(world, "Features")
    return rows[f] if 0 <= f < len(rows) else None


def _int8(v):
    return ((int(v) + 128) & 0xFF) - 128


def _is_water(world, i):
    """(terrain 15/16 hard-coded, else Water bit; -1 -> False)."""
    return _areas.plot_is_water(world, i)


def _ensure(world):
    if world.__dict__.get("_ensured"):     # every attribute below exists and is never deleted (speed-up)
        return
    n = world.n
    if not hasattr(world, "impassable"):
        world.impassable = np.array([_areas.plot_is_impassable(world, i) for i in range(n)], bool)
    if not hasattr(world, "river_mask"):
        world.river_mask = np.zeros(n, np.uint8)
        for i in range(n):
            _recalc_river_mask(world, i)
    if not hasattr(world, "cliff_mask"):
        world.cliff_mask = np.zeros(n, np.uint8)
        for i in range(n):
            _recalc_cliff_mask(world, i)
    if not hasattr(world, "land_plot_count"):
        world.land_plot_count = int(sum(1 for i in range(n) if world.terrain[i] >= 0 and not _is_water(world, i)))
    if not hasattr(world, "num_natural_wonders"):
        lay = getattr(world, "feature_layouts", {})
        seen = set()
        c = 0
        for i in range(n):
            if is_natural_wonder(world, i):
                key = tuple(sorted(lay[i])) if i in lay else (i,)
                if key not in seen:
                    seen.add(key)
                    c += 1
        world.num_natural_wonders = c
    if not hasattr(world, "rivers"):
        world.rivers = {}
        world.river_next_id = 0
    world._ensured = True


def touch_feature(world):
    """Bump the feature-array version (every write to world.feature goes through a call site that calls this);
    features.py caches per-feature plot lists against it (output-identical speed-up)."""
    world.feature_ver = world.__dict__.get("feature_ver", 0) + 1


def _area_add(world, i, attr, delta):
    aid = int(world.area[i])
    ar = getattr(world, "areas", {}).get(aid) if aid != -1 else None
    if ar is not None:
        setattr(ar, attr, getattr(ar, attr, 0) + delta)


# ====================================================================== crossing masks
def _recalc_river_mask(world, i):
    """(CvPlot river-crossing update). exact (read). For d = 0..5, nb = getPlot(dir d):
      nb exists and (nb water or self water) -> bit d = 0;
      else bit d = NE: nb.NE-of-river | E: self.W-of | SE: self.NW-of | SW: self.NE-of | W: nb.W-of | NW: nb.NW-of
      (neighbour-owned cases are 0 when nb is NULL; with nb NULL self-water is NOT checked).
    Each flipped bit does +-1, so the count is always popcount(mask)."""
    m = int(world.river_mask[i])
    for d in range(6):
        nb = world.adjacent(i, d)
        if nb != -1 and (_is_water(world, nb) or _is_water(world, i)):
            v = False
        elif d == 0:
            v = nb != -1 and bool(world.river_ne[nb])
        elif d == 1:
            v = bool(world.river_w[i])
        elif d == 2:
            v = bool(world.river_nw[i])
        elif d == 3:
            v = bool(world.river_ne[i])
        elif d == 4:
            v = nb != -1 and bool(world.river_w[nb])
        else:
            v = nb != -1 and bool(world.river_nw[nb])
        m = (m | (1 << d)) if v else (m & ~(1 << d))
    world.river_mask[i] = m


def _recalc_cliff_mask(world, i):
    """(CvPlot cliff-crossing update). exact (read). For d = 0..5: nb NULL -> bit unchanged
    isWater(nb) == isWater(self) -> bit 0; else bit = NE: nb.NE-of-cliff | E: self.W-of | SE: self.NW-of |
    SW: self.NE-of | W: nb.W-of | NW: nb.NW-of.  (Stored in; no Lua getter found for it.)"""
    m = int(world.cliff_mask[i])
    for d in range(6):
        nb = world.adjacent(i, d)
        if nb == -1:
            continue
        if _is_water(world, nb) == _is_water(world, i):
            v = False
        else:
            v = bool((world.cliff_ne[nb], world.cliff_w[i], world.cliff_nw[i],
                      world.cliff_ne[i], world.cliff_w[nb], world.cliff_nw[nb])[d])
        m = (m | (1 << d)) if v else (m & ~(1 << d))
    world.cliff_mask[i] = m


def _recalc_river_around(world, i):
    _recalc_river_mask(world, i)
    for d in range(6):
        nb = world.adjacent(i, d)
        if nb != -1:
            _recalc_river_mask(world, nb)


def _recalc_cliff_around(world, i):
    _recalc_cliff_mask(world, i)
    for d in range(6):
        nb = world.adjacent(i, d)
        if nb != -1:
            _recalc_cliff_mask(world, nb)


# ====================================================================== impassable / resources / improvements
def _set_resource_none(world, i):
    """ResourceBuilder.SetResourceType(plot, -1, 0) =: = -1, count = 0.
    exact (read) for the plot fields; map/area resource tallies not modelled."""
    world.resource[i] = -1
    world.resource_count[i] = 0


def _update_impassable(world, i):
    """exact (read). terrain == -1 or not in table -> nothing. flag = Terrain.Impassable OR
    Feature.Impassable (feature looked up by index; -1/out of table -> terrain only). If the flag changes it is
    stored; if it became TRUE: SetResourceType(-1, 0), RouteBuilder.SetRouteType(-1) (
    only applied if world has a 'route' array), ImprovementBuilder.SetImprovementType(-1) if improvement != -1
    Ignored: national park removal, units/cities on the plot, events."""
    t = int(world.terrain[i])
    tr = _terrain_row(world, t)
    if tr is None:
        return
    flag = bool(tr["Impassable"])
    fr = _feature_row(world, int(world.feature[i]))
    if fr is not None and fr.get("Impassable"):
        flag = True
    if bool(world.impassable[i]) == flag:
        return
    world.impassable[i] = flag
    if flag:
        _set_resource_none(world, i)
        if hasattr(world, "route"):
            world.route[i] = -1
        if int(world.improvement[i]) != -1:
            world.improvement[i] = -1


def can_have_resource(world, i, r, ignore_existing):
    """ResourceBuilder.CanHaveResource. exact (read) except where noted.
      r == -1 -> True; plot has a resource and not ignore_existing -> False;
      [APPROX] (a district/city object of type hash 0x8a32007d on the plot) -> assumed absent (no
               districts exist during map generation);
      [APPROX] -> assumed clear (no writer found by pattern search)
      r not a valid index -> False;
      Resources bools (alphabetical: 0 AdjacentToLand, 2 LakeEligible, 3 NoRiver, 4 RequiresRiver):
        NoRiver and crossing count > 0 -> False; not LakeEligible and Plot.IsLake -> False;
        RequiresRiver and crossing count <= 0 -> False; AdjacentToLand and not IsAdjacentToLand -> False;
      any of the 6 neighbours has a feature with NoResource (Feature bool bit 11) -> False;
      plot has a feature -> True iff (ResourceType, FeatureType) in Resource_ValidFeatures;
      else True iff (ResourceType, TerrainType) in Resource_ValidTerrains."""
    _ensure(world)
    r = int(r)
    if r == -1:
        return True
    if int(world.resource[i]) != -1 and not ignore_existing:
        return False
    rows = _rows(world, "Resources")
    if not 0 <= r < len(rows):
        return False
    rr = rows[r]
    cnt = bin(int(world.river_mask[i])).count("1")
    if rr.get("NoRiver") and cnt > 0:
        return False
    if not rr.get("LakeEligible") and _areas.is_lake(world, i):
        return False
    if rr.get("RequiresRiver") and cnt <= 0:
        return False
    if rr.get("AdjacentToLand") and not _areas.is_adjacent_to_land(world, i):
        return False
    for d in range(6):
        nb = world.adjacent(i, d)
        if nb != -1:
            fr = _feature_row(world, int(world.feature[nb]))
            if fr is not None and fr.get("NoResource"):
                return False
    rtype = rr["ResourceType"]
    vf, vt = _valid_sets(world)
    f = int(world.feature[i])
    if f != -1:
        fr = _feature_row(world, f)
        ft = fr["FeatureType"] if fr else None
        return (rtype, ft) in vf
    tr = _terrain_row(world, int(world.terrain[i]))
    tt = tr["TerrainType"] if tr else None
    return (rtype, tt) in vt


def _valid_sets(world):
    """Memo of Resource_ValidFeatures / Resource_ValidTerrains as pair sets (same semantics as the scans)."""
    c = getattr(world, "_res_valid_cache", None)
    if c is None:
        c = ({(x["ResourceType"], x["FeatureType"]) for x in _rows(world, "Resource_ValidFeatures")},
             {(x["ResourceType"], x["TerrainType"]) for x in _rows(world, "Resource_ValidTerrains")})
        world._res_valid_cache = c
    return c


# ====================================================================== 1. SetTerrainType
def set_terrain_type(world, i, t):
    """TerrainBuilder.SetTerrainType(plot | x,y, t): (plot, t = luaL_checkinteger)
    Returns True if the core reported a change. exact (read) unless noted.

      * plot NULL or t == current terrain (raw value, before conversion) -> no-op, False.
      * t != -1: idx = (u32 t < rowcount -> t; t > 0x7ff -> row by type hash; else -1).
        Invalid -> fallback row TERRAIN_GRASS (hash 0x83e7c630; if missing the first row) and, ONLY in this
        fallback, idx == current terrain -> no-op False.  t == -1 is stored as -1 (no row).
      * newWater = Terrains.Water of the new row (False for -1); oldWater.
      * old land (!= -1, not water) -> new water:  land_plot_count -= 1, then
          - if river crossing count > 0: clear self NE-of-river (if SW nb exists), NW-of (if SE nb)
            W-of (if E nb), NE nb's NE-of, NW nb's NW-of, W nb's W-of; recompute river masks on self
            and its 6 neighbours (terrain still the OLD one at this point); self's area river_edge_count +=
            -(number of flags cleared).  Flow bytes and river-manager IDs are NOT touched.
          - cliffs: clear self NE-of-cliff (if SW nb), NW-of (if SE nb), W-of (if E nb), NE nb's NE-of, NW nb's
            NW-of, W nb's W-of; if any was cleared recompute cliff masks on self + 6 neighbours.
      * old water or -1 -> new NOT water (land or -1): land_plot_count += 1; then, unless old == -1, the same
        cliff clearing as above (no river clearing).  (So water -> -1 also counts +1 and clears cliffs.)
      * every other combination (land->land, water->water, land->-1, -1->water): no extra effect.
      * store terrain; impassable update (may clear resource/route/improvement, see _update_impassable)
      * resource != -1 and not WORLD_BUILDER: if not CanHaveResource(plot, res, True) -> SetResourceType(-1, 0).
    Nothing random; the only "validation" is the invalid-index fallback.  Features, continent, area/landmass
    pointers, improvements (except via impassable), and neighbours' terrain are NOT changed.
    Ignored (gameplay): event 0x13ae3a55 + appeal update (only if not loading)
    river/cliff removal events 0x932ee748 / 0xbad6985f, the debug asserts on cliff neighbours."""
    _ensure(world)
    t = int(t)
    old = int(world.terrain[i])
    if t == old:
        return False
    if t != -1:
        rows = _rows(world, "Terrains")
        u = t & 0xFFFFFFFF
        idx = -1
        if u < len(rows):
            idx = u
        elif u > 0x7FF:
            r = _lookup(world, "Terrains", "TerrainType", t)
            idx = int(r["Index"]) if r is not None else -1
        if idx == -1:
            r = _lookup(world, "Terrains", "TerrainType", FALLBACK_TERRAIN_HASH)
            if r is None and rows:
                r = rows[0]
            idx = int(r["Index"]) if r is not None else -1
            if old == idx:
                return False
        new_row = _terrain_row(world, idx)
    else:
        idx, new_row = -1, None
    new_water = bool(new_row["Water"]) if new_row is not None else False
    old_water = _is_water(world, i)

    def nbs():
        return {d: world.adjacent(i, d) for d in range(6)}

    def clear_cliffs(nb):
        hit = False
        for flag_arr, own_dir, nb_dir in ((world.cliff_ne, 3, 0), (world.cliff_nw, 2, 5), (world.cliff_w, 1, 4)):
            if flag_arr[i] and nb[own_dir] != -1:
                flag_arr[i] = False
                hit = True
        for flag_arr, nb_dir in ((world.cliff_ne, 0), (world.cliff_nw, 5), (world.cliff_w, 4)):
            p = nb[nb_dir]
            if p != -1 and flag_arr[p]:
                flag_arr[p] = False
                hit = True
        if hit:
            _recalc_cliff_around(world, i)

    if old != -1 and not old_water:
        if new_water:
            world.land_plot_count -= 1
            nb = nbs()
            if int(world.river_mask[i]) != 0:
                cleared = 0
                for flag_arr, own_dir in ((world.river_ne, 3), (world.river_nw, 2), (world.river_w, 1)):
                    if flag_arr[i] and nb[own_dir] != -1:
                        flag_arr[i] = False
                        cleared += 1
                for flag_arr, nb_dir in ((world.river_ne, 0), (world.river_nw, 5), (world.river_w, 4)):
                    p = nb[nb_dir]
                    if p != -1 and flag_arr[p]:
                        flag_arr[p] = False
                        cleared += 1
                _recalc_river_around(world, i)
                _area_add(world, i, "river_edge_count", -cleared)
            clear_cliffs(nb)
    elif not new_water:
        world.land_plot_count += 1
        if old != -1:
            clear_cliffs(nbs())
    world.terrain[i] = idx
    _update_impassable(world, i)
    res = int(world.resource[i])
    if res > -1 and not can_have_resource(world, i, res, True):
        _set_resource_none(world, i)
    return True


# ====================================================================== 2. SetFeatureType
def _remove_feature(world, i, depth):
    """feature -1 or not in table -> nothing.  If the plot belongs to a multi-plot layout and depth
      == 0: remove the feature from EVERY layout plot k (0-based) with depth k+1, free the layout, return.
      Else: feature = -1, layout index = 0; if depth <= 1 and the old feature is a NaturalWonder:
      num_natural_wonders -= 1 and area NW count -= 1 (stored as Area.natural_wonder_count)
      improvement != -1 and its Improvement_ValidFeatures contains the old feature -> improvement = -1;
      impassable update.  Ignored: plot property 0x4344acef removal, event 0xda20b653, appeal."""
    f = int(world.feature[i])
    fr = _feature_row(world, f)
    if f == -1 or fr is None:
        return
    lay = getattr(world, "feature_layouts", None)
    if lay and i in lay and depth == 0:
        plots = lay[i]
        for k, p in enumerate(plots):
            _remove_feature(world, p, k + 1)
        for p in plots:
            lay.pop(p, None)
        return
    world.feature[i] = -1
    touch_feature(world)
    if lay:
        lay.pop(i, None)
    if depth <= 1 and fr.get("NaturalWonder"):
        world.num_natural_wonders -= 1
        _area_add(world, i, "natural_wonder_count", -1)
    imp = int(world.improvement[i])
    if imp != -1:
        try:
            irows = _rows(world, "Improvements")
            ivf = _rows(world, "Improvement_ValidFeatures")
        except Exception as e:
            raise NotImplementedError(f"plot {i}: removing feature {f} under improvement {imp} needs Improvements/"
                                      f"Improvement_ValidFeatures: {e}")
        it = irows[imp]["ImprovementType"]
        if any(x["ImprovementType"] == it and x["FeatureType"] == fr["FeatureType"] for x in ivf):
            world.improvement[i] = -1
    _update_impassable(world, i)


def set_feature_type(world, i, f):
    """TerrainBuilder.SetFeatureType(plot, f) -> bool: (plot object only, f =
    luaL_checkinteger(2)). exact (read) unless noted.
      * f != -1: row = (index if u32 f < rowcount, else type hash); not found -> return
        False, nothing changed.  f = row index.
          Tiles (inferred to be the Tiles column) > 1 -> multi-plot path
          (layout search): NotImplementedError.
          Tiles == 1 and Lake (alphabetical bool order, anchors Impassable=6
          NaturalWonder=8) -> SetTerrainType(plot, 15 = TERRAIN_COAST) first, with all its side effects.
      * old == f -> return True (no further effect).
      * old != -1 -> _remove_feature(plot, 0) (may cascade over a whole multi-plot layout, see there).
      * feature = f; if f != -1 and NaturalWonder: num_natural_wonders += 1, area NW count += 1.
      * impassable update (newly impassable clears resource/route/improvement).
      * return True.
    NO CanHaveFeature check, no resource clearing (other than via impassable), no river/cliff changes.
    f == -1 simply removes the feature (True).
    Ignored: XP2 manager (volcano/natural-wonder registration), plot property 0x4344acef, signals
    (added / removed), events 0xb39c906a/0xf7807ff9/0x878cd252, appeal."""
    _ensure(world)
    f = int(f)
    row = None
    if f != -1:
        row = _lookup(world, "Features", "FeatureType", f)
        if row is None:
            return False
        f = int(row["Index"])
        tiles = int(row.get("Tiles", 1) if row.get("Tiles") is not None else 1)
        if tiles > 1:
            raise NotImplementedError(
                f"SetFeatureType({i}, {row.get('FeatureType')}): Tiles={tiles} goes to the multi-plot path "
                "(multi-plot layout search), not implemented")
        if tiles == 1 and row.get("Lake"):
            set_terrain_type(world, i, TERRAIN_COAST)
    old = int(world.feature[i])
    if old == f:
        return True
    if old != -1:
        _remove_feature(world, i, 0)
    world.feature[i] = f
    touch_feature(world)
    if f != -1 and row.get("NaturalWonder"):
        world.num_natural_wonders += 1
        _area_add(world, i, "natural_wonder_count", 1)
    _update_impassable(world, i)
    return True


# ====================================================================== 3. cliffs
_CLIFF = {"NE": ("cliff_ne", 3), "NW": ("cliff_nw", 2), "W": ("cliff_w", 1)}


def set_cliff(world, i, which, value):
    """TerrainBuilder.SetNEOfCliff / SetNWOfCliff / SetWOfCliff(plot, bool).
    (plot object, value = Lua truthiness of arg 2) -> impl
    (NE, edge to SW nb) / (NW, edge to SE nb) /
    (W, edge to E nb).  exact (read):
      flag == value -> nothing.  Else store the flag, recompute the cliff mask of the plot and of
      the edge neighbour.  No water/land checks, no other neighbours touched.
    Ignored: event 0x1ee4173a (added) / 0xbad6985f (removed)."""
    _ensure(world)
    attr, d = _CLIFF[which]
    v = lua_truthy(value)
    arr = getattr(world, attr)
    if bool(arr[i]) == v:
        return
    arr[i] = v
    _recalc_cliff_mask(world, i)
    nb = world.adjacent(i, d)
    if nb != -1:
        _recalc_cliff_mask(world, nb)


# ====================================================================== 4. rivers
_RIVER = {"NE": ("river_ne", "river_ne_flow", 0x8962c0, 0x2be20),
          "NW": ("river_nw", "river_nw_flow", 0x896540, 0x2bff0),
          "W": ("river_w", "river_w_flow", 0x896900, 0x2c220)}


def set_river(world, i, which, value, flow, river_id=None):
    """TerrainBuilder.SetNEOfRiver / SetNWOfRiver / SetWOfRiver(plot, bool, flowDir [, riverID]).
    plot object, value = Lua truthiness of arg 2
    flow = luaL_checkinteger(3) (required), riverID = luaL_checkinteger(4) read only if value and nargs >= 4.
    river_id=None means "argument absent".
    Flag (NW: bit6) / (W: bit5
      flag == value and flow == stored flow -> nothing.
      flag != value: store flag; recompute river masks on the plot and on ALL 6 neighbours
        plot's area river_edge_count += +1 (now set) / -1 (now clear); event (ignored).
      stored flow = flow (int8) in either case, even when value is False.  The valid set (NE {-1,2,5},
      NW {-1,1,4}, W {-1,0,3}) is only a non-fatal assert in the game; nothing is rejected.
      value and river_id given: river = get-or-create by id (appended to the river list, next id =
        max(next, id+1)); add edge (plot, neighbour in dir 3/2/1 for NE/NW/W).
      value False: id = (first river listed for the plot that contains this edge); if found remove
      The internals (edge order, duplicates, per-plot river lists, river split /
      merge) were not read; modelled as an ordered edge list per id with duplicate edges kept."""
    _ensure(world)
    attr, fattr, _impl, _glue = _RIVER[which]
    v = lua_truthy(value)
    flags = getattr(world, attr)
    flows = getattr(world, fattr)
    flow = int(flow)
    if bool(flags[i]) != v:
        flags[i] = v
        _recalc_river_around(world, i)
        _area_add(world, i, "river_edge_count", 1 if v else -1)
    flows[i] = _int8(flow)      # (the game skips everything only when flag AND flow are unchanged; same result)
    nb = world.adjacent(i, DIR_OF_FLAG[which])
    edge = (i, nb)
    if v:
        if river_id is not None:
            rid = int(river_id)
            if rid not in world.rivers:
                world.rivers[rid] = []
                world.river_next_id = max(world.river_next_id, rid + 1)
            world.rivers[rid].append(edge)
    else:
        for rid in sorted(world.rivers):   # APPROX: native order = per-plot river list order
            edges = world.rivers[rid]
            for k, e in enumerate(edges):
                if e == edge or e == (nb, i):
                    del edges[k]
                    return


# ====================================================================== Plot getters
def is_river(world, i):
    """Plot.IsRiver: > 0 = popcount(river mask) > 0. exact (read). The mask is the cached
    one (only updated by the setters that call), so it can be stale, e.g. after water -> land."""
    _ensure(world)
    return int(world.river_mask[i]) != 0


def get_river_crossing_count(world, i):
    """Plot.GetRiverCrossingCount. exact (read)."""
    _ensure(world)
    return bin(int(world.river_mask[i])).count("1")


def is_ne_of_river(world, i):
    """Plot.IsNEOfRiver: (river on the SW edge). exact (read)."""
    return bool(world.river_ne[i])


def is_w_of_river(world, i):
    """Plot.IsWOfRiver: (river on the E edge). exact (read)."""
    return bool(world.river_w[i])


def is_nw_of_river(world, i):
    """Plot.IsNWOfRiver: (river on the SE edge). exact (read)."""
    return bool(world.river_nw[i])


def get_river_e_flow(world, i):
    """Plot.GetRiverEFlowDirection: (flow stored by SetWOfRiver). exact (read)."""
    return int(world.river_w_flow[i])


def get_river_se_flow(world, i):
    """Plot.GetRiverSEFlowDirection: (SetNWOfRiver). exact (read)."""
    return int(world.river_nw_flow[i])


def get_river_sw_flow(world, i):
    """Plot.GetRiverSWFlowDirection: (SetNEOfRiver). exact (read)."""
    return int(world.river_ne_flow[i])


def is_ne_of_cliff(world, i):
    """Plot.IsNEOfCliff: >= 0x80 (bit7). exact (read)."""
    return bool(world.cliff_ne[i])


def is_w_of_cliff(world, i):
    """(internal helper)"""
    return bool(world.cliff_w[i])


def is_nw_of_cliff(world, i):
    """(internal helper)"""
    return bool(world.cliff_nw[i])


def is_impassable(world, i):
    """Plot.IsImpassable: (see _update_impassable). exact (read)."""
    _ensure(world)
    return bool(world.impassable[i])


def is_hills(world, i):
    """Plot.IsHills: Terrains.Hills of the terrain row (-1 -> False). exact (read)."""
    return _areas.plot_is_hills(world, i)


def is_mountain(world, i):
    """Plot.IsMountain: terrain (u16) <= 14 and bit set in 0x4924 (indices 2,5,8,11,14)
    hard-coded, NOT the Mountain column. exact (read)."""
    return _areas.plot_is_mountain_idx(world, i)


def is_water(world, i):
    """Plot.IsWater: terrain 15/16 hard-coded, else Water bit. exact (read)."""
    return _is_water(world, i)


def is_natural_wonder(world, i):
    """Plot.IsNaturalWonder: feature row NaturalWonder
    feature -1 / out of table -> False. exact (read)."""
    nw = world.__dict__.get("_nw_feature_flags")
    if nw is None:     # memoised NaturalWonder flag per feature index (output-identical speed-up)
        rows = _rows(world, "Features")
        nw = world._nw_feature_flags = [bool(r.get("NaturalWonder")) for r in rows]
    f = int(world.feature[i])
    return 0 <= f < len(nw) and nw[f]


def is_lake(world, i):
    """Plot.IsLake (landmass of the last Recalculate). See areas.is_lake. exact (read)."""
    return _areas.is_lake(world, i)


# ====================================================================== self test
class _StubGameInfo:
    _T = ["GRASS", "PLAINS", "DESERT", "TUNDRA", "SNOW"]

    def rows(self, table):
        if table == "Terrains":
            out = []
            for k in range(15):
                kind = k % 3
                out.append({"Index": k, "TerrainType": f"TERRAIN_{self._T[k // 3]}" + ["", "_HILLS", "_MOUNTAIN"][kind],
                            "Water": 0, "Hills": int(kind == 1), "Mountain": int(kind == 2),
                            "Impassable": int(kind == 2), "ShallowWater": 0})
            out.append({"Index": 15, "TerrainType": "TERRAIN_COAST", "Water": 1, "Hills": 0, "Mountain": 0,
                        "Impassable": 0, "ShallowWater": 1})
            out.append({"Index": 16, "TerrainType": "TERRAIN_OCEAN", "Water": 1, "Hills": 0, "Mountain": 0,
                        "Impassable": 0, "ShallowWater": 0})
            return out
        if table == "Features":
            return [{"Index": 0, "FeatureType": "FEATURE_ICE", "Impassable": 1, "NaturalWonder": 0, "Tiles": 1},
                    {"Index": 1, "FeatureType": "FEATURE_FOREST", "Impassable": 0, "NaturalWonder": 0, "Tiles": 1},
                    {"Index": 2, "FeatureType": "FEATURE_CRATER_LAKE", "Impassable": 0, "NaturalWonder": 1,
                     "Lake": 1, "Tiles": 1},
                    {"Index": 3, "FeatureType": "FEATURE_EVEREST", "Impassable": 1, "NaturalWonder": 1, "Tiles": 3}]
        if table == "Resources":
            return [{"Index": 0, "ResourceType": "RESOURCE_DEER", "NoRiver": 0, "RequiresRiver": 0,
                     "LakeEligible": 0, "AdjacentToLand": 0}]
        if table == "Resource_ValidTerrains":
            return [{"ResourceType": "RESOURCE_DEER", "TerrainType": "TERRAIN_TUNDRA"}]
        if table == "Resource_ValidFeatures":
            return [{"ResourceType": "RESOURCE_DEER", "FeatureType": "FEATURE_FOREST"}]
        raise KeyError(table)


if __name__ == "__main__":
    from world import World
    W, H = 6, 6
    w = World(W, H, wrap_x=False, wrap_y=False, gameinfo=_StubGameInfo())
    for k in range(w.n):
        assert set_terrain_type(w, k, 0)
    assert w.land_plot_count == 36 and not set_terrain_type(w, 0, 0)
    c = 2 * W + 2                                   # (2,2)
    e, sw = w.adjacent(c, 1), w.adjacent(c, 3)
    set_river(w, c, "W", True, 0, river_id=0)       # river on E edge of c, flowing north
    set_river(w, c, "NE", True, 5, river_id=0)      # river on SW edge of c
    print("river: c", get_river_crossing_count(w, c), "e", get_river_crossing_count(w, e),
          "sw", get_river_crossing_count(w, sw), "rivers", w.rivers)
    assert is_river(w, c) and is_river(w, e) and get_river_crossing_count(w, c) == 2
    set_cliff(w, c, "NW", True)
    print("cliff mask c (land/land -> 0):", w.cliff_mask[c])
    assert w.cliff_mask[c] == 0
    set_terrain_type(w, e, 16)                      # E neighbour -> ocean: clears c's W-of-river (W nb of e)
    assert not w.river_w[c] and get_river_crossing_count(w, c) == 1 and get_river_crossing_count(w, e) == 0
    set_terrain_type(w, c, 15)                      # c becomes coast: clears its rivers and cliffs
    assert not (w.river_w[c] or w.river_ne[c] or w.cliff_nw[c]) and not is_river(w, c) and not is_river(w, sw)
    assert w.land_plot_count == 34
    print("after c->coast: flags cleared, flows kept:", w.river_w_flow[c], w.river_ne_flow[c],
          "rivers (manager untouched):", w.rivers)
    set_terrain_type(w, c, 2)                       # water -> mountain: land +1, impassable
    assert is_impassable(w, c) and is_mountain(w, c) and w.land_plot_count == 35
    t = 4 * W + 3
    set_terrain_type(w, t, 9)
    w.resource[t] = 0
    w.resource_count[t] = 1
    set_terrain_type(w, t, 12)                      # snow: deer invalid -> removed
    assert w.resource[t] == -1 and w.resource_count[t] == 0
    set_terrain_type(w, t, 9)
    w.resource[t] = 0
    set_feature_type(w, t, 1)                       # forest: kept (no validation in SetFeatureType)
    set_terrain_type(w, t, 3)                       # plains + forest: valid via Resource_ValidFeatures
    assert w.resource[t] == 0
    set_feature_type(w, t, 0)                       # ice -> impassable -> resource cleared
    assert is_impassable(w, t) and w.resource[t] == -1
    assert set_feature_type(w, t, -1) and not is_impassable(w, t)
    assert set_feature_type(w, t, 2) and is_water(w, t) and is_natural_wonder(w, t) and w.num_natural_wonders == 1
    set_feature_type(w, t, -1)
    assert w.num_natural_wonders == 0 and is_water(w, t)
    assert not set_feature_type(w, t, 99)
    try:
        set_feature_type(w, t, 3)
    except NotImplementedError as ex:
        print("multi-plot:", str(ex)[:80], "...")
    print("ok")
