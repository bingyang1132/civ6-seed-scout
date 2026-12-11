"""TerrainBuilder feature functions (CanHaveFeature, SetFeatureType, AddFeatures helpers, multi-plot natural
wonders, ice, coastal lowlands), re-implemented for the offline map.

Nothing here draws from any random number generator.

Lua-side conventions (all functions are registered under TerrainBuilder):
  * a Lua plot object is an int plot index here (a nil/invalid plot is -1 / None);
  * feature/terrain/lowland types are GameInfo row indices (some paths also accept the type hash, noted);
  * a Lua option table is a Python dict, a Lua boolean a bool, a missing argument = leave the parameter out;
    Lua nil = None.
Columns NotCliff, NotNearFeature, Adjacent, NoResource, Forest are not used by CanHaveFeature.

World-side state used/added (world.py is not edited):
  world.is_world_builder_map  bool, default False (always False for a Lua map script)
  world.city_center_plots     optional set of plot indices holding DISTRICT_CITY_CENTER; default none
  world.feature_layouts / world.feature_layout_id / world._next_layout_id   multi-plot layouts
  world.ice_list, world.plot_flags_4d                                       AddIce
  world.coastal_lowland (exists), world.coastal_lowland_records             AddCoastalLowland
"""
import math

import numpy as np

import areas as _a
import setters as _s
from gameinfo import type_hash as _type_hash

TERRAIN_COAST = 15
_ABSENT = object()


# ====================================================================== DB helpers
def _rows(world, t):
    return world.gameinfo.rows(t)


def _feature_row(world, f):
    """CanHaveFeature-style lookup: u32(f) < rowcount -> row, else None (no hash fallback). exact (read)."""
    rows = _rows(world, "Features")
    u = int(f) & 0xFFFFFFFF
    return rows[u] if u < len(rows) else None


def _links(world):
    """Per-feature index lists built like the (inner joins, so unknown types drop out)."""
    cache = getattr(world, "_feature_links", None)
    if cache is not None and cache[0] is world.gameinfo:
        return cache[1]
    frows = _rows(world, "Features")
    fidx = {r["FeatureType"]: r["Index"] for r in frows}
    tidx = {r["TerrainType"]: r["Index"] for r in _rows(world, "Terrains")}
    out = {r["Index"]: {"adj_f": [], "adj_t": [], "not_adj_t": [], "not_near": [], "valid_t": []} for r in frows}

    def fill(table, key, col, idx):
        try:
            rows = _rows(world, table)
        except KeyError:
            return
        for r in rows:
            f = fidx.get(r.get("FeatureType"))
            v = idx.get(r.get(col))
            if f is not None and v is not None:
                out[f][key].append(v)
        for f in out:
            out[f][key].sort()          # ORDER BY T1.rowid ASC

    fill("Feature_AdjacentFeatures", "adj_f", "FeatureTypeAdjacent", fidx)
    fill("Feature_AdjacentTerrains", "adj_t", "TerrainType", tidx)
    fill("Feature_NotAdjacentTerrains", "not_adj_t", "TerrainType", tidx)
    fill("Feature_NotNearFeatures", "not_near", "FeatureTypeAvoid", fidx)
    fill("Feature_ValidTerrains", "valid_t", "TerrainType", tidx)
    world._feature_links = (world.gameinfo, out)
    return out


def _gp(world, name, default):
    try:
        v = world.gameinfo.global_param(name, None)
    except Exception:
        v = None
    return default if v is None else v


def avoid_feature_radius(world):
    """Search radius of the Feature_NotNearFeatures test, (fixed point. exact
    (read): m = AVOID_FEATURE_MAX_MULTIPLIER (float, default 0.004f)
    cap = AVOID_FEATURE_MAX_THRESHOLD (int, default 24)
    fx = (int(floorf(m)) << 8) | (u8)int((m - floorf(m)) * 256.0f); p = (W*H) << 8
    r = int32((fx * p) >> 8) >> 8; radius = min(r, cap).  (0.004 -> fx = 1 -> r = W*H/256.)"""
    m = np.float32(float(_gp(world, "AVOID_FEATURE_MAX_MULTIPLIER", 0.004)))
    cap = int(float(_gp(world, "AVOID_FEATURE_MAX_THRESHOLD", 24)))
    fl = np.float32(math.floor(float(m)))
    frac = int(np.float32(np.float32(m - fl) * np.float32(256.0)))
    fx = ((int(fl) << 8) | (frac & 0xFF))
    fx = ((fx + (1 << 31)) & 0xFFFFFFFF) - (1 << 31)
    p = ((world.n << 8) + (1 << 31)) & 0xFFFFFFFF
    p -= 1 << 31
    r64 = (fx * p) >> 8
    r32 = ((r64 & 0xFFFFFFFF) ^ 0x80000000) - 0x80000000
    return min(r32 >> 8, cap)


# ====================================================================== geometry helpers
def _square(world, i, r):
    """Axial square |dx|,|dy| <= r around plot i, as the DLL loops do:
    ny = y+dy; nx = x - floor(y/2) + dx + floor(ny/2). Yields plot indices (no NULLs). exact (read)."""
    # inlined World.plot_index (same wrap/bounds rules; output-identical speed-up)
    W, H, wx, wy = world.W, world.H, world.wrap_x, world.wrap_y
    x, y = i % W, i // W
    for dy in range(-r, r + 1):
        ny = y + dy
        if wy:
            ny2 = ny % H
        elif not 0 <= ny < H:
            continue
        else:
            ny2 = ny
        base = x - (y >> 1) + (ny >> 1)
        for dx in range(-r, r + 1):
            nx = base + dx
            if wx:
                nx %= W
            elif not 0 <= nx < W:
                continue
            yield ny2 * W + nx


def _in_square(world, i, r, p):
    """p is yielded by _square(world, i, r) (same arithmetic, closed form). exact w.r.t. _square: rows
    |py - y| <= r (no y wrap; callers fall back to _square when wrap_y), columns nx = base + dx, dx in [-r, r],
    taken mod W with x wrap -> ((px - base + r) mod W) <= 2r (covers every residue when 2r+1 >= W, as the
    loop does)."""
    W = world.W
    x, y = i % W, i // W
    px, py = p % W, p // W
    if not -r <= py - y <= r:
        return False
    d = px - (x - (y >> 1) + (py >> 1)) + r
    if world.wrap_x:
        return d % W <= 2 * r
    return 0 <= d <= 2 * r


def _plots_with_feature(world, f):
    """Ascending plot indices carrying feature index f, cached per feature version (setters.touch_feature)."""
    c = world.__dict__.get("_featpos_cache")
    ver = world.__dict__.get("feature_ver", 0)
    if c is None or c[0] != ver or world.__dict__.get("_featpos_arr") is not world.feature:
        c = world._featpos_cache = (ver, {})
        world._featpos_arr = world.feature
    d = c[1]
    if f not in d:
        d[f] = np.nonzero(world.feature == f)[0].tolist()
    return d[f]


def _nw_plots(world):
    """Ascending plot indices whose feature is a NaturalWonder (setters.is_natural_wonder), same cache."""
    _s.is_natural_wonder(world, 0)         # builds world._nw_feature_flags
    flags = world._nw_feature_flags
    out = []
    for f, isnw in enumerate(flags):
        if isnw:
            out.extend(_plots_with_feature(world, f))
    return out


def _dist(world, a, b):
    return _a.plot_distance_idx(world, a, b)


def _river_cnt(world, i):
    return bin(int(world.river_mask[i])).count("1")   # (= popcount, see setters.py)


def _wb(world):
    return bool(getattr(world, "is_world_builder_map", False))


# ====================================================================== CanHaveFeature
def _parse_opts(f, extra, default_check_multi):
    """Option parsing of the CanHaveFeature / GetFeaturePlacementPlotList glues. exact (read).
    Returns (f, direction, check_multi, ignore_existing)."""
    direction, check, ignore = -1, True, False
    arg3 = extra[0] if extra else _ABSENT
    if isinstance(arg3, dict):                              # (only if nargs >= 3 and arg3 is a table)
        def truthy(k):
            return _s.lua_truthy(arg3[k])
        if arg3.get("IgnoreExisting") is not None:
            ignore = truthy("IgnoreExisting")
        if arg3.get("CheckMultiTiled") is not None:
            check = truthy("CheckMultiTiled")
        if arg3.get("DontCheckMultiTiled") is not None:
            check = not truthy("DontCheckMultiTiled")
        if arg3.get("Direction") is not None:
            direction = int(arg3["Direction"])
        fv = arg3.get("Feature")
        if fv is not None:                                   # number, or string -> type hash (inferred
            f = _type_hash(fv) if isinstance(fv, str) else int(fv)   # to be the usual CRC type hash)
        return f, direction, check, ignore
    if default_check_multi is None:                         # GetFeaturePlacementPlotList: no boolean form
        return f, direction, True, False
    # absent/nil -> true; else lua_toboolean; CheckMultiTiled = NOT that
    b = True if (arg3 is _ABSENT or arg3 is None) else _s.lua_truthy(arg3)
    return f, direction, not b, False


def can_have_feature(world, i, f, *extra):
    """TerrainBuilder.CanHaveFeature(plot, featureType [, arg3]) -> bool.
    (this, plot, {f, dir}, flags). exact (read).

    arg3 (Lua):
      * missing or nil      -> CheckMultiTiled = False   (yes: the 2-argument form does NOT test the layout)
      * boolean b           -> CheckMultiTiled = not b   (scripts pass `true` for single tiles of a wonder and
                               `false` for the anchor; any non-nil non-false value counts as true)
      * table {IgnoreExisting=, CheckMultiTiled=, DontCheckMultiTiled=, Direction=, Feature=}:
        defaults CheckMultiTiled=True, IgnoreExisting=False, Direction=-1; Feature overrides arg 2.
      IgnoreExisting is only settable through the table.
    """
    _s._ensure(world)
    f, direction, check, ignore = _parse_opts(int(f), extra, True)
    if i is None or i == -1:
        raise NotImplementedError("CanHaveFeature with a nil plot: the game dereferences it (native crash)")
    return _can_have(world, int(i), f, direction, check, ignore)


def _can_have(world, i, f, direction, check_multi, ignore_existing):
    """Order of tests (first failing test -> False), all exact (read):
      1. f == -1 -> True.
      2. plot has a feature and not IgnoreExisting -> False.
      3. a DISTRICT_CITY_CENTER on the plot (district hash 0x8a32007d) -> False.
      4. u32(f) >= Features rowcount -> False  (index only; a type hash fails here).
      5. if IsWorldBuilderMap and not FollowRulesInWB: skip to 15.
      6. river = crossing count > 0 (or: a set crossing-mask bit towards an existing
         neighbour - implied by the count); coastal = isCoastalLand(plot, -1) (OCEAN_MIN_WATER_SIZE).
         NoCoast and coastal -> F;  Coast and not coastal -> F;
         NoRiver and (river count > 0 or any neighbour with river count > 0) -> F
         RequiresRiver and not river -> F;  Plot.IsLake and not Lake -> F.
      7. NoAdjacentFeatures and any neighbour has a feature -> F.
      8. Lake and any neighbour IsLake -> F.
      9. MaxDistanceLand > 0: needs a non-water plot p in the axial square with
         plotDistance(plot, p) <= Max (the plot itself counts) -> else F.
     10. MinDistanceLand > 1: any non-water p with plotDistance < Min (plot itself included) -> F.
     11. MinDistanceNW > 0: any plot with a NaturalWonder feature within distance
         <= MinDistanceNW, the plot itself included -> F.
     12. Feature_AdjacentTerrains non-empty: some neighbour's terrain must be listed -> else F.
     13. Feature_AdjacentFeatures non-empty: some neighbour's feature must be listed -> else F.
     14. Feature_NotAdjacentTerrains: any neighbour terrain listed -> F.
     15. Tiles > 1 and CheckMultiTiled: layout search must succeed (see find_layout) -> else F.
     16. Feature_NotNearFeatures: for each avoided feature, a plot other than this one carrying it within
         avoid_feature_radius() -> F.
     17. terrain row missing (index out of table) -> True;  terrain in Feature_ValidTerrains -> True;
         Lake and Plot.IsLake -> True;  else False.
    'neighbour' = the 6 adjacent plots (NULLs skipped).  IsLake/coastal use the landmasses of the
    last AreaBuilder.Recalculate (areas.py)."""
    if f == -1:
        return True
    if int(world.feature[i]) != -1 and not ignore_existing:
        return False
    if i in getattr(world, "city_center_plots", ()):
        return False
    row = _feature_row(world, f)
    if row is None:
        return False
    f = int(row["Index"])
    lk = _links(world)[f]
    g = row.get
    nbs = [world.adjacent(i, d) for d in range(6)]
    if not (_wb(world) and not g("FollowRulesInWB")):
        river = _river_cnt(world, i) > 0
        coastal = _a.is_coastal_land(world, i, -1)
        if g("NoCoast") and coastal:
            return False
        if g("Coast") and not coastal:
            return False
        if g("NoRiver"):
            if _river_cnt(world, i) > 0:
                return False
            if any(p != -1 and _river_cnt(world, p) > 0 for p in nbs):
                return False
        if not river and g("RequiresRiver"):
            return False
        if _a.is_lake(world, i) and not g("Lake"):
            return False
        if g("NoAdjacentFeatures") and any(p != -1 and int(world.feature[p]) != -1 for p in nbs):
            return False
        if g("Lake") and any(p != -1 and _a.is_lake(world, p) for p in nbs):
            return False
        mx = int(g("MaxDistanceLand", 0) or 0)
        if mx > 0 and not any(not _a.plot_is_water(world, p) and _dist(world, i, p) <= mx
                              for p in _square(world, i, mx)):
            return False
        mn = int(g("MinDistanceLand", 0) or 0)
        if mn > 1 and any(not _a.plot_is_water(world, p) and _dist(world, i, p) < mn
                          for p in _square(world, i, mn)):
            return False
        nw = int(g("MinDistanceNW", 0) or 0)
        if nw > 0:
            if world.wrap_y:
                if any(_s.is_natural_wonder(world, p) and _dist(world, i, p) <= nw for p in _square(world, i, nw)):
                    return False
            elif any(_in_square(world, i, nw, p) and _dist(world, i, p) <= nw for p in _nw_plots(world)):
                return False
        if lk["adj_t"] and not any(p != -1 and int(world.terrain[p]) in lk["adj_t"] for p in nbs):
            return False
        if lk["adj_f"] and not any(p != -1 and int(world.feature[p]) in lk["adj_f"] for p in nbs):
            return False
        if lk["not_adj_t"] and any(p != -1 and int(world.terrain[p]) in lk["not_adj_t"] for p in nbs):
            return False
    if int(g("Tiles", 1) or 0) > 1 and check_multi:
        ok, _ = find_layout(world, i, f, direction, ignore_existing)
        if not ok:
            return False
    if lk["not_near"]:
        rad = avoid_feature_radius(world)
        for af in lk["not_near"]:
            if af == -1:
                continue
            if world.wrap_y:
                hit = any(p != i and int(world.feature[p]) == af and _dist(world, i, p) <= rad
                          for p in _square(world, i, rad))
            else:
                hit = any(p != i and _in_square(world, i, rad, p) and _dist(world, i, p) <= rad
                          for p in _plots_with_feature(world, af))
            if hit:
                return False
    t = int(world.terrain[i])
    if not 0 <= (t & 0xFFFFFFFF) < len(_rows(world, "Terrains")):
        return True
    if t in lk["valid_t"]:
        return True
    return bool(g("Lake")) and _a.is_lake(world, i)


# ====================================================================== multi-plot layouts
_NEXT = (1, 2, 3, 4, 5, 0)
_PREV = (5, 0, 1, 2, 3, 4)


def _shape(world, a, tiles, d, custom):
    """Plots of a layout anchored at a in direction d, in push order (anchor excluded). exact (read).
      3 tiles: B = adj(a,d), C = adj(a,d+1)                 (triangle)
               PLACEMENT_ZHANGYE_DANXIA: B = adj(a,d), C = adj(B,d)   (line)
      4 tiles: B = adj(a,d), C = adj(a,d+1), D = adj(C,d)   (rhombus)
               PLACEMENT_RORAIMA: B = adj(a,d), C = adj(B,d), D = adj(a,d-1)
    Returns None when a plot is off the map (NULL)."""
    adj = world.adjacent
    if tiles == 2:
        seq = [("a", d)]
    elif tiles == 3:
        seq = [("a", d), (0, d)] if custom == "PLACEMENT_ZHANGYE_DANXIA" else [("a", d), ("a", _NEXT[d])]
    elif tiles == 4:
        seq = ([("a", d), (0, d), ("a", _PREV[d])] if custom == "PLACEMENT_RORAIMA"
               else [("a", d), ("a", _NEXT[d]), (1, d)])
    else:
        return None
    out = []
    for base, dd in seq:
        b = a if base == "a" else out[base]
        if b == -1:
            return None
        out.append(adj(b, dd))
    return out


def find_layout(world, i, f, direction=-1, ignore_existing=False):
    """Layout search (this, plot, {f, dir}, flags, outVec) -> (ok, plot list). exact (read).
      * out = []; row = Features[f] by index (a hash would crash natively -> NotImplementedError).
      * CanHaveFeature(anchor, f, CheckMultiTiled=False, IgnoreExisting=caller's) false -> (False, []).
      * out = [anchor].
      * CustomPlacement set, dir == -1 and IsWorldBuilderMap -> (the PLACEMENT_TORRES_DEL_PAINE /
        YOSEMITE / CLIFFS_DOVER / GIANTS_CAUSEWAY / PIOPIOTAHI / PAITITI shapes live only there): not reversed.
      * Tiles 2/3/4 -> shape tester (see _shape; only ZHANGYE_DANXIA (3) and RORAIMA (4) are special-cased outside
        world-builder maps; every other CustomPlacement uses the generic shape of its tile count); other Tiles
        (incl. >= 5, assert "iTiles < 5") -> (False, [anchor]).
      * dir != -1: only that direction; else d = 0..5, first success wins.  For one direction every shape plot
        must exist and pass CanHaveFeature(plot, f, dir -1, CheckMultiTiled=False, same IgnoreExisting), tested in
        push order; on success they are appended to out and the result is True; nothing is appended on failure.
      * The "Lake" branch is dead: returns False on every path.
    The anchor stays in out even when no direction fits (GetFeaturePlacementPlotList returns it like that)."""
    row = _feature_row(world, f)
    if row is None:
        raise NotImplementedError(f"layout search with feature {f}: the game indexes the Features table without "
                                  "a bounds check (NULL FeatureInfo -> native crash)")
    f = int(row["Index"])
    if direction not in (-1, 0, 1, 2, 3, 4, 5):
        raise NotImplementedError(f"direction {direction}: the game would read past the direction tables")
    if not _can_have(world, i, f, direction, False, ignore_existing):
        return False, []
    out = [i]
    custom = row.get("CustomPlacement")
    if custom and direction == -1 and _wb(world):
        raise NotImplementedError("world-builder map custom placement (PLACEMENT_* shapes) not implemented")
    tiles = int(row.get("Tiles", 1) or 0)
    if tiles not in (2, 3, 4):
        return False, out
    for d in ((direction,) if direction != -1 else range(6)):
        plots = _shape(world, i, tiles, d, custom)
        if plots is None:
            continue
        ok = True
        for p in plots:
            if p == -1 or not _can_have(world, p, f, -1, False, ignore_existing):
                ok = False
                break
        if ok:
            return True, out + plots
    return False, out


def get_feature_placement_plot_list(world, i, f, *extra):
    """TerrainBuilder.GetFeaturePlacementPlotList(plot, featureType [, optionTable]) -> list of plot indices or
    None (Lua: a 1-based table, or NO return value when empty).
      Options only via a table (same keys as CanHaveFeature); a non-table arg 3 is ignored; defaults
      CheckMultiTiled=True (unused here), IgnoreExisting=False, Direction=-1.
      f == -1 -> None.  row = (index or type hash); not found -> None (assert).
      Tiles <= 1 -> [plot]  (NO validity check at all).
      Tiles > 1 -> find_layout(...)'s list: [] (anchor invalid) -> None, [anchor] (no direction fits),
      or the full layout.  The success flag itself is not returned to Lua."""
    _s._ensure(world)
    f, direction, _check, ignore = _parse_opts(int(f), extra, None)
    if f == -1:
        return None
    row = _s._lookup(world, "Features", "FeatureType", f)
    if row is None:
        return None
    if int(row.get("Tiles", 1) or 0) <= 1:
        return [int(i)]
    if (int(f) & 0xFFFFFFFF) >= len(_rows(world, "Features")):
        raise NotImplementedError("GetFeaturePlacementPlotList with a type hash for a multi-tile feature: the game "
                                  "re-indexes Features with the raw value (native crash)")
    _ok, out = find_layout(world, int(i), f, direction, ignore)
    return out or None


def get_adjacent_feature_count(world, i, f):
    """TerrainBuilder.GetAdjacentFeatureCount(plot, featureType) -> int. inline.
    exact (read): nil plot -> 0; count of the 6 neighbours (getPlot slot 0x58, NULLs skipped) whose feature is
    not -1 and == f (raw int compare: f = -1 always gives 0, a hash never matches)."""
    if i is None or i == -1:
        return 0
    f = int(f)
    c = 0
    for d in range(6):
        p = world.adjacent(int(i), d)
        if p != -1:
            v = int(world.feature[p])
            if v != -1 and v == f:
                c += 1
    return c


# ====================================================================== multi-plot setters
def _core_set_feature(world, i, f, multi):
    """for multi >= 1 (multi == 0 is setters.set_feature_type, except
    the Tiles > 1 branch which goes to set_feature_type_multi). exact (read):
      f != -1: row = (index or hash); missing -> False.  Tiles == 1 and Lake -> SetTerrainType(15).
      old == f -> True.  old != -1 -> remove.  store f.
      f != -1 and multi <= 1 and NaturalWonder -> map NW count +1, area NW count +1.  impassable update. True.
    Ignored (as in setters.py): XP2 manager, property 0x4344acef, signals/events/appeal."""
    row = None
    if f != -1:
        row = _s._lookup(world, "Features", "FeatureType", f)
        if row is None:
            return False
        f = int(row["Index"])
        if int(row.get("Tiles", 1) or 0) == 1 and row.get("Lake"):
            _s.set_terrain_type(world, i, TERRAIN_COAST)
    old = int(world.feature[i])
    if old == f:
        return True
    if old != -1:
        _s._remove_feature(world, i, 0)
    world.feature[i] = f
    _s.touch_feature(world)
    if f != -1 and multi <= 1 and row.get("NaturalWonder"):
        world.num_natural_wonders += 1
        _s._area_add(world, i, "natural_wonder_count", 1)
    _s._update_impassable(world, i)
    return True


def set_multi_plot_feature(world, plots, f):
    """TerrainBuilder.SetMultiPlotFeatureType(plotIndexTable, featureType) -> bool.
    arg 1 must be a table (else returns false, nothing done); its values are read
    with the table iterator (HavokScript next-order; for a plain sequence that is 1..n -
    inferred) as integers (plot INDICES, not plot objects); f = luaL_checkinteger(2); dir = -1.
      row = (index or hash); missing -> False, nothing changed.
      len(vec) != Tiles is only a non-fatal assert ("Incorrect number of tiles").
      for p in vec: remove p's feature (depth 0 - cascades over p's old layout)
                    f != -1 (raw) and Lake -> SetTerrainType(p, 15).
      new layout id (free-list pool: opaque here).
      for k, p in enumerate(vec, 1): ok &= (only k == 1 bumps the NW count)
                    layout.add(p); = layout id.
      XP2 manager - not modelled (volcano / NW bookkeeping).
      return ok (True for an empty list).
    No CanHaveFeature check, no RNG.  A plot index outside the map would be a NULL plot (native crash) ->
    NotImplementedError."""
    _s._ensure(world)
    if not isinstance(plots, (list, tuple)):
        return False
    plots = [int(p) for p in plots]
    if any(not 0 <= p < world.n for p in plots):
        raise NotImplementedError("SetMultiPlotFeatureType with an off-map index: getPlotByIndex returns NULL and "
                                  "the game dereferences it")
    f = int(f)
    row = _s._lookup(world, "Features", "FeatureType", f)
    if row is None:
        return False
    for p in plots:
        _s._remove_feature(world, p, 0)
        if f != -1 and row.get("Lake"):
            _s.set_terrain_type(world, p, TERRAIN_COAST)
    if not hasattr(world, "feature_layouts"):
        world.feature_layouts = {}
    if not hasattr(world, "feature_layout_id"):
        world.feature_layout_id = {}
    lid = getattr(world, "_next_layout_id", 0)
    world._next_layout_id = lid + 1
    ok = True
    for k, p in enumerate(plots, 1):
        ok = _core_set_feature(world, p, f, k) and ok
        world.feature_layout_id[p] = lid
    lay = tuple(plots)
    for p in plots:
        world.feature_layouts[p] = lay
    return ok


def set_feature_type(world, i, f):
    """TerrainBuilder.SetFeatureType(plot, f) including the multi-plot branch that setters.set_feature_type
    leaves unimplemented. Tiles > 1 (and multi == 0). exact (read):
      find_layout(plot, f, dir -1, CheckMultiTiled=1, IgnoreExisting=1) (flags word)
      success -> set_multi_plot_feature(layout plots, f) result; failure -> False, nothing changed.
    Everything else delegates to setters.set_feature_type."""
    _s._ensure(world)
    f = int(f)
    if f != -1:
        row = _s._lookup(world, "Features", "FeatureType", f)
        if row is not None and int(row.get("Tiles", 1) or 0) > 1:
            fi = int(row["Index"])
            ok, plots = find_layout(world, int(i), fi, -1, True)
            if not ok:
                return False
            return set_multi_plot_feature(world, plots, fi)
    return _s.set_feature_type(world, i, f)


# ====================================================================== XP2 climate helpers
def add_ice(world, plot_index, ice_level):
    """TerrainBuilder.AddIce(plotIndex, iceLevel) -> nothing. both args
    luaL_checkinteger (a plot INDEX, not a plot object). on the XP2 climate manager
      append (plotIndex, iceLevel) to the manager's ice vector (8-byte records, duplicates allowed, no checks);
      iceLevel != -1: plot = getPlotByIndex; if not NULL: |= 0x40.
    It does NOT place FEATURE_ICE (scripts call SetFeatureType themselves) and draws no random numbers.
    Modelled as world.ice_list (list of tuples) and world.plot_flags_4d (u8 per plot, bit 6).
    inferred: getPlotByIndex returns NULL outside 0..n-1."""
    if not hasattr(world, "ice_list"):
        world.ice_list = []
    if not hasattr(world, "plot_flags_4d"):
        world.plot_flags_4d = np.zeros(world.n, np.uint8)
    pi, lv = int(plot_index), int(ice_level)
    world.ice_list.append((pi, lv))
    if lv != -1 and 0 <= pi < world.n:
        world.plot_flags_4d[pi] |= 0x40


def add_coastal_lowland(world, plot_index, lowland_type):
    """TerrainBuilder.AddCoastalLowland(plotIndex, lowlandType) -> nothing. both
    luaL_checkinteger (plot INDEX; type = CoastalLowlands index, or a hash > 0x7ff, anything else
    -1). on the XP2 terrain manager (record vector via
      type == -1: find the record with this plot; none -> return; else erase it (order preserving).
      record exists: same type -> nothing; else record.type = type.
      new: append a 0x20-byte record {type, plot, terrain (i16), river snapshot}: copies the plot's
        own flows, crossing count and mask, own W/NW/NE-of-river flags; then for
        the W, NW, NE neighbours: if the neighbour's W-of / NW-of / NE-of flag (the edge shared with this plot)
        is set: mask |= 0x10 / 0x20 / 0x01, count += 1, neighbour flow (E / SE / SW getter) stored; the three
        neighbour flags are stored (0 if the neighbour is NULL).
      Then a UI event (skipped while loading) - ignored.  No RNG, no terrain/feature change.
    Model: world.coastal_lowland[i] = type (-1 on erase) and world.coastal_lowland_records = ordered list of dicts.
    A plot index outside the map with a valid type would dereference NULL natively -> NotImplementedError."""
    _s._ensure(world)
    pi = int(plot_index)
    rows = _rows(world, "CoastalLowlands")
    u = int(lowland_type) & 0xFFFFFFFF
    if u < len(rows):
        t = u
    elif u > 0x7FF:
        r = _s._lookup(world, "CoastalLowlands", "CoastalLowlandType", lowland_type)
        t = int(r["Index"]) if r is not None else -1
    else:
        t = -1
    recs = world.__dict__.setdefault("coastal_lowland_records", [])
    k = next((j for j, r in enumerate(recs) if r["plot"] == pi), None)
    if t == -1:
        if k is not None:
            del recs[k]
            if 0 <= pi < world.n:
                world.coastal_lowland[pi] = -1
        return
    if k is not None:
        if recs[k]["type"] != t:
            recs[k]["type"] = t
            world.coastal_lowland[pi] = t
        return
    if not 0 <= pi < world.n:
        raise NotImplementedError("AddCoastalLowland on an off-map index: the game dereferences a NULL plot")
    mask, cnt = int(world.river_mask[pi]), _river_cnt(world, pi)
    nb_flow, nb_flag = [-1, -1, -1], [0, 0, 0]
    for slot, (d, flag_arr, flow_arr, bit) in enumerate((
            (4, world.river_w, world.river_w_flow, 0x10),       # W neighbour, its W-of (E edge)
            (5, world.river_nw, world.river_nw_flow, 0x20),     # NW neighbour, its NW-of (SE edge)
            (0, world.river_ne, world.river_ne_flow, 0x01))):   # NE neighbour, its NE-of (SW edge)
        p = world.adjacent(pi, d)
        if p != -1:
            nb_flag[slot] = int(bool(flag_arr[p]))
            if flag_arr[p]:
                mask |= bit
                cnt += 1
                nb_flow[slot] = int(flow_arr[p])
    recs.append({"type": t, "plot": pi, "terrain": int(world.terrain[pi]),
                 "own_flow": (int(world.river_w_flow[pi]), int(world.river_nw_flow[pi]), int(world.river_ne_flow[pi])),
                 "nb_flow": tuple(nb_flow), "crossing_count": cnt & 0xFF, "crossing_mask": mask & 0xFF,
                 "own_flags": (int(bool(world.river_w[pi])), int(bool(world.river_nw[pi])), int(bool(world.river_ne[pi]))),
                 "nb_flags": tuple(nb_flag)})
    world.coastal_lowland[pi] = t


# ====================================================================== self test
if __name__ == "__main__":
    import sys
    import os
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    from gameinfo import GameInfoDB
    from world import World

    gi = GameInfoDB("hd")
    F = {r["FeatureType"]: r["Index"] for r in gi.rows("Features")}
    T = {r["TerrainType"][8:]: r["Index"] for r in gi.rows("Terrains")}
    W, H = 20, 14
    w = World(W, H, wrap_x=True, wrap_y=False, gameinfo=gi)
    for k in range(w.n):
        _s.set_terrain_type(w, k, T["OCEAN"])
    land = [y * W + x for y in range(3, 11) for x in range(4, 16)]
    for k in land:
        _s.set_terrain_type(w, k, T["GRASS"])
    for k in range(w.n):                       # coast ring
        if w.terrain[k] == T["OCEAN"] and any(p != -1 and p in land for p in w.adj[k]):
            _s.set_terrain_type(w, k, T["COAST"])
    _a.recalculate(w)
    c = 6 * W + 9
    print("avoid radius", avoid_feature_radius(w), "(W*H/256 capped at 24)")
    assert avoid_feature_radius(w) == min((W * H * 256 >> 8) >> 8, 24)
    assert can_have_feature(w, c, F["FEATURE_FOREST"])
    assert not can_have_feature(w, c, F["FEATURE_FLOODPLAINS"])          # RequiresRiver + desert only
    assert not can_have_feature(w, c, F["FEATURE_ICE"])                  # ice: coast/ocean only
    sea = 1 * W + 2
    assert can_have_feature(w, sea, F["FEATURE_ICE"])
    coast = next(k for k in range(w.n) if w.terrain[k] == T["COAST"])
    print("reef on coast", can_have_feature(w, coast, F["FEATURE_REEF"]))
    assert can_have_feature(w, coast, F["FEATURE_REEF"])                 # MaxDistanceLand 1 satisfied
    assert not can_have_feature(w, sea, F["FEATURE_REEF"])               # ocean terrain not valid
    # oasis: desert, NoRiver, NoCoast, NoAdjacentFeatures
    d0 = 7 * W + 10
    _s.set_terrain_type(w, d0, T["DESERT"])
    assert can_have_feature(w, d0, F["FEATURE_OASIS"])
    _s.set_feature_type(w, d0 + 1, F["FEATURE_FOREST"])
    assert not can_have_feature(w, d0, F["FEATURE_OASIS"])               # adjacent feature
    _s.set_feature_type(w, d0 + 1, -1)
    _s.set_river(w, d0 + 1, "W", True, 0)                                # river on the edge d0+1 | d0+2
    assert not can_have_feature(w, d0, F["FEATURE_OASIS"])               # neighbour has river
    assert can_have_feature(w, d0 + 1, F["FEATURE_FLOODPLAINS"]) is False   # grass (flood plains = desert)
    _s.set_terrain_type(w, d0 + 1, T["DESERT"])
    assert can_have_feature(w, d0 + 1, F["FEATURE_FLOODPLAINS"])
    # existing feature / IgnoreExisting
    _s.set_feature_type(w, c, F["FEATURE_FOREST"])
    assert not can_have_feature(w, c, F["FEATURE_FOREST"])
    assert can_have_feature(w, c, F["FEATURE_FOREST"], {"IgnoreExisting": True})
    _s.set_feature_type(w, c, -1)
    assert get_adjacent_feature_count(w, c, F["FEATURE_FOREST"]) == 0
    # multi-tile: Everest (3 tiles, mountains, NoCoast, AdjacentTerrains)
    mts = [5 * W + 8, 5 * W + 9, 6 * W + 8, 6 * W + 9, 4 * W + 8, 4 * W + 9]
    for k in mts:
        _s.set_terrain_type(w, k, T["GRASS_MOUNTAIN"])
    a = 5 * W + 8
    ev = F["FEATURE_EVEREST"]
    print("everest anchor (no multi check):", can_have_feature(w, a, ev), " with layout:",
          can_have_feature(w, a, ev, False), " plots:", get_feature_placement_plot_list(w, a, ev))
    lst = get_feature_placement_plot_list(w, a, ev)
    assert can_have_feature(w, a, ev, False) == (lst is not None and len(lst) == 3)
    if lst and len(lst) == 3:
        assert set_feature_type(w, a, ev)
        assert all(w.feature[p] == ev for p in lst) and w.num_natural_wonders == 1
        assert w.feature_layouts[lst[1]] == tuple(lst)
        _s.set_feature_type(w, lst[2], -1)                               # removal cascades over the layout
        assert all(w.feature[p] == -1 for p in lst) and w.num_natural_wonders == 0
        assert set_multi_plot_feature(w, lst, ev) and w.num_natural_wonders == 1
    assert get_feature_placement_plot_list(w, a, F["FEATURE_FOREST"]) == [a]   # Tiles 1: no check at all
    assert get_feature_placement_plot_list(w, a, -1) is None
    # Roraima / Zhangye shapes
    print("roraima d0:", _shape(w, c, 4, 0, "PLACEMENT_RORAIMA"), "generic4 d0:", _shape(w, c, 4, 0, None),
          "zhangye d1:", _shape(w, c, 3, 1, "PLACEMENT_ZHANGYE_DANXIA"))
    # AddIce / AddCoastalLowland
    add_ice(w, sea, -1)
    add_ice(w, sea + 1, 2)
    assert w.ice_list == [(sea, -1), (sea + 1, 2)] and w.plot_flags_4d[sea] == 0 and w.plot_flags_4d[sea + 1] == 0x40
    add_coastal_lowland(w, d0 + 2, 1)
    add_coastal_lowland(w, d0 + 2, 1)
    assert len(w.coastal_lowland_records) == 1 and w.coastal_lowland[d0 + 2] == 1
    print("lowland record:", w.coastal_lowland_records[0])
    add_coastal_lowland(w, d0 + 2, -1)
    assert not w.coastal_lowland_records and w.coastal_lowland[d0 + 2] == -1
    try:
        find_layout(w, a, ev, 9, True)      # (CanHaveFeature itself fails earlier: MinDistanceNW)
        raise AssertionError("expected NotImplementedError")
    except NotImplementedError as ex:
        print("NotImplemented as expected:", str(ex)[:70])
    # crater lake (Tiles 1, Lake): valid on plains away from lakes; SetFeatureType turns the plot into coast
    cl = 9 * W + 13
    _s.set_terrain_type(w, cl, T["PLAINS"])
    assert not can_have_feature(w, cl, F["FEATURE_CRATER_LAKE"])        # Everest within MinDistanceNW 8
    for p in list(w.feature_layouts.get(a, ())):
        _s.set_feature_type(w, p, -1)
    assert can_have_feature(w, cl, F["FEATURE_CRATER_LAKE"])
    assert set_feature_type(w, cl, F["FEATURE_CRATER_LAKE"]) and w.terrain[cl] == TERRAIN_COAST
    print("ok")
