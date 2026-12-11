"""C fast paths for the Havok host: arena allocator + Lua->Python trampoline in cext/_mgfast.

Both are optional and output-identical to the Python versions (luahost/hks.FixedArena and
session.install_fast_trampoline): same fixed arena base, same allocation rule, same Lua API calls per native
call in the same order. If the extension is not built (cext/build.bat) or MAPGEN_NO_CEXT=1 is set, the Python
paths are used.
"""
import ctypes
import os
import sys
import types

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "cext"))

import hks  # noqa: E402  (session.py puts luahost on sys.path first)

try:
    if os.environ.get("MAPGEN_NO_CEXT") == "1":
        raise ImportError("disabled by MAPGEN_NO_CEXT=1")
    import _mgfast  # noqa: E402
except ImportError as _e:   # noqa: F841
    _mgfast = None

ARENA_BASE, ARENA_SIZE = 0x0000_0100_0000_0000, 1 << 30     # = hks.FixedArena defaults


def available():
    return _mgfast is not None


def make_arena():
    """Arena object for hks.HksState(arena=...): C allocator if available, else hks.FixedArena()."""
    if _mgfast is None:
        return hks.FixedArena(ARENA_BASE, ARENA_SIZE)
    addr = _mgfast.arena_create(ARENA_BASE, ARENA_SIZE)
    return types.SimpleNamespace(fn=hks.lua_Alloc(addr), base=ARENA_BASE, size=ARENA_SIZE, c_arena=True)


def _addr(f):
    return ctypes.cast(f, ctypes.c_void_p).value


def install_trampoline(state, fallback):
    """Install the C trampoline on `state` (replaces state._push_pyfunc); `fallback(state)` installs the Python
    fast trampoline when the extension is missing. Returns 'c' or 'python'."""
    if _mgfast is None:
        fallback(state)
        return "python"
    a = state.a
    names = ("lua_gettop", "lua_settop", "lua_type", "lua_tonumber", "lua_toboolean", "lua_tolstring",
             "lua_pushnil", "lua_pushnumber", "PushBoolean", "luaL_checkstack", "PushLString")
    _mgfast.setup({k: _addr(a[k]) for k in names}, state.L, state.to_py, state.push, hks._ERR)

    def _push_pyfunc(fn, name):
        cb = hks.lua_CFunction(_mgfast.new_slot(fn))
        state._cbs.append(cb)
        base = a["lua_gettop"](state.L)
        state.load(hks._WRAP, "=pywrap")
        a["PushCClosure"](state.L, ctypes.byref(hks._StackObj()), cb, 0)
        state.push(name)
        r = a["lua_pcall"](state.L, 2, 1, 0)
        if r != 0:
            msg = state.to_py(-1)
            a["lua_settop"](state.L, base)
            raise hks.LuaError(f"wrap failed: {msg}")
    state._push_pyfunc = _push_pyfunc
    return "c"


def stats():
    return None if _mgfast is None else _mgfast.stats()


# ---------------------------------------------------------------------------------------------- fast natives
FAST_PLOT_METHODS = (
    "GetTerrainType", "GetFeatureType", "GetResourceType", "GetResourceCount", "GetImprovementType",
    "GetContinentType", "GetResourceTypeHash", "IsWater", "IsMountain", "IsHills", "IsImpassable",
    "IsNaturalWonder", "IsLake", "IsCoastalLand", "IsAdjacentToLand", "IsRiver", "IsRiverAdjacent",
    "GetRiverCrossingCount", "IsWOfRiver", "IsNWOfRiver", "IsNEOfRiver", "IsWOfCliff", "IsNWOfCliff",
    "IsNEOfCliff", "GetRiverEFlowDirection", "GetRiverSEFlowDirection", "GetRiverSWFlowDirection",
    "IsStartingPlot", "GetYield")


def _tables(world, gi, yields):
    """Row tables for the C natives, built from the same data the Python implementations read."""
    import struct
    import areas
    import setters
    flags = world._flags()
    trows, frows, rrows = gi.rows("Terrains"), gi.rows("Features"), gi.rows("Resources")
    nT, nF, nR = len(trows), len(frows), len(rrows)
    assert len(flags["water"]) == nT and len(flags["hills"]) == nT and len(flags["impassable"]) == nT
    b = lambda seq: bytes(1 if x else 0 for x in seq)
    i32 = lambda seq: struct.pack("<%di" % len(seq), *seq)
    ok_res = True
    vfs, vts = setters._valid_sets(world)
    if any(None in p for p in vfs) or any(None in p for p in vts):
        ok_res = False                  # (rtype, None) membership would matter: keep the Python path
    vf = bytearray(nR * nF)
    vt = bytearray(nR * nT)
    for r, rr in enumerate(rrows):
        for f, fr in enumerate(frows):
            vf[r * nF + f] = (rr["ResourceType"], fr["FeatureType"]) in vfs
        for t, tr in enumerate(trows):
            vt[r * nT + t] = (rr["ResourceType"], tr["TerrainType"]) in vts
    hashes = [int(r["Hash"]) for r in rrows]
    by_hash = {int(r["Hash"]) & 0xFFFFFFFF: r["Index"] for r in rrows}      # = session.res_by_hash
    if any(type(v) is not int for v in by_hash.values()):
        ok_res = False
    rh = sorted(by_hash.items())
    if any(not -2 ** 31 <= h < 2 ** 31 for h in hashes):
        raise ValueError("resource hash outside int32")
    ny = yields.ny
    MISSING = -2 ** 31
    ty, fy, ry, fadj = [MISSING] * (nT * ny), [0] * (nF * ny), [0] * (nR * ny), [0] * (nF * ny)
    yok = 1
    for src, dst, nrow in ((yields.terrain_y, ty, nT), (yields.feature_y, fy, nF), (yields.resource_y, ry, nR),
                           (yields.feature_adj, fadj, nF)):
        for (a, y), v in src.items():
            if type(v) is not int or not -10 ** 6 < v < 10 ** 6 or not 0 <= a < nrow or not 0 <= y < ny:
                yok = 0
                continue
            dst[a * ny + y] = v
    if yields.f_nw != [bool(r.get("NaturalWonder")) for r in frows] or len(yields.f_double) != nF:
        yok = 0
    # CanHaveFeature (features._can_have): per-feature flags/links exactly as that function reads them
    import features
    chf_ok = int(all(r.get("Index") == k for k, r in enumerate(frows)))
    links = features._links(world)
    ff = {"flags": [], "mx": [], "mn": [], "nwd": [], "tiles": []}
    fm_adj_t, fm_not_adj_t, fm_valid_t = bytearray(nF * nT), bytearray(nF * nT), bytearray(nF * nT)
    fm_adj_f = bytearray(nF * nF)
    nn_off, nn_list = [0], []
    for f, row in enumerate(frows):
        g = row.get
        lk = links[f]
        fl = ((1 if g("Coast") else 0) | (2 if g("NoCoast") else 0) | (4 if g("NoRiver") else 0) |
              (8 if g("RequiresRiver") else 0) | (16 if g("Lake") else 0) | (32 if g("NoAdjacentFeatures") else 0) |
              (64 if lk["adj_t"] else 0) | (128 if lk["adj_f"] else 0))
        ff["flags"].append(fl)
        ff["mx"].append(int(g("MaxDistanceLand", 0) or 0))
        ff["mn"].append(int(g("MinDistanceLand", 0) or 0))
        ff["nwd"].append(int(g("MinDistanceNW", 0) or 0))
        ff["tiles"].append(int(g("Tiles", 1) or 0))
        for key, mat, width in (("adj_t", fm_adj_t, nT), ("not_adj_t", fm_not_adj_t, nT), ("valid_t", fm_valid_t, nT),
                                ("adj_f", fm_adj_f, nF)):
            for v in lk[key]:
                if type(v) is not int or not 0 <= v < width:
                    chf_ok = 0
                else:
                    mat[f * width + v] = 1
        nn_list.extend(lk["not_near"])
        nn_off.append(len(nn_list))
    if any(type(v) is not int for v in nn_list):
        chf_ok = 0
    avoid_rad = int(features.avoid_feature_radius(world))
    return {
        "nT": nT, "nF": nF, "nR": nR, "nY": ny, "yields_ok": yok,
        "lake_max": int(areas.lake_max_area_size(world)), "ocean_min": int(areas.ocean_min_water_size(world)),
        "t_water": b(flags["water"]), "t_hills": b(flags["hills"]), "t_imp": b(flags["impassable"]),
        "f_imp": b(r.get("Impassable", 0) for r in frows), "f_nw": b(r.get("NaturalWonder") for r in frows),
        "f_nores": b(r.get("NoResource") for r in frows), "f_dbl": b(yields.f_double),
        "r_noriver": b(r.get("NoRiver") for r in rrows), "r_lake": b(r.get("LakeEligible") for r in rrows),
        "r_reqriver": b(r.get("RequiresRiver") for r in rrows), "r_adjland": b(r.get("AdjacentToLand") for r in rrows),
        "r_hash": i32(hashes), "nRH": len(rh), "rh_keys": struct.pack("<%dI" % len(rh), *[k for k, v in rh]),
        "rh_vals": i32([v for k, v in rh]), "vf": bytes(vf), "vt": bytes(vt),
        "chf_ok": chf_ok, "nNN": len(nn_list), "avoid_rad": avoid_rad, "H": world.H, "wrap_x": int(world.wrap_x),
        "wrap_y": int(world.wrap_y), "ff_flags": i32(ff["flags"]), "ff_mx": i32(ff["mx"]), "ff_mn": i32(ff["mn"]),
        "ff_nwd": i32(ff["nwd"]), "ff_tiles": i32(ff["tiles"]), "fm_adj_t": bytes(fm_adj_t),
        "fm_not_adj_t": bytes(fm_not_adj_t), "fm_valid_t": bytes(fm_valid_t), "fm_adj_f": bytes(fm_adj_f),
        "nn_off": i32(nn_off), "nn_list": i32(nn_list),
        "ty": i32(ty), "fy": i32(fy), "ry": i32(ry), "fadj": i32(fadj),
    }, ok_res


def _world_setup(session):
    """None if the fast natives are off (no extension, MAPGEN_NO_FASTNATIVES=1), else ok_res."""
    if _mgfast is None or os.environ.get("MAPGEN_NO_FASTNATIVES") == "1":
        return None
    st = session.__dict__.get("_fastcall_ok_res")
    if st is None:
        w = session.world
        tables, st = _tables(w, session.gi, session.sp.yields)
        _mgfast.world_setup(w.__dict__, w.n, w.W, tables)
        session._fastcall_ok_res = st
    return st


SHADOW = os.environ.get("MAPGEN_FASTNATIVE_SHADOW") == "1"
shadow_counts = {}       # name -> [calls, mismatches, first mismatch]


def _outcome(f, a):
    try:
        r = f(*a)
        return (type(r).__name__, r)
    except Exception as e:  # noqa: BLE001
        return ("raise", type(e).__name__, str(e))


def _shadow(name, fast, slow):
    """Verification mode (MAPGEN_FASTNATIVE_SHADOW=1): every call evaluates the C native and the Python one on
    the live state, counts mismatches (value AND type), and returns the Python result (so the run itself is the
    Python run)."""
    e = shadow_counts.setdefault(name, [0, 0, None])

    def f(*a):
        o1 = _outcome(fast, a)
        o2 = _outcome(slow, a)
        e[0] += 1
        if o1 != o2:
            e[1] += 1
            if e[2] is None:
                e[2] = (a, o1, o2)
        return slow(*a)
    return f


def _wrap(name, fn):
    fo = _mgfast.fast_native(name, fn)
    return _shadow(name, fo, fn) if SHADOW else fo


def wrap_plot_methods(session, pm):
    """Replace the pure plot queries in `pm` (session.build_lua's plot-method dict; keys and order kept) by C
    FastNatives that fall back to the given Python functions."""
    if _world_setup(session) is None:
        return pm
    return {k: (_wrap(k, f) if k in FAST_PLOT_METHODS else f) for k, f in pm.items()}


def wrap_can_have_feature(session, fn):
    """TerrainBuilder.CanHaveFeature (session tb_CanHaveFeature lambda) as a C FastNative falling back to `fn`."""
    if _world_setup(session) is None:
        return fn
    return _wrap("tb_CanHaveFeature", fn)


def wrap_can_have_resource(session, fn):
    """ResourceBuilder.CanHaveResource (session rb_can_have) as a C FastNative falling back to `fn`."""
    if not _world_setup(session):
        return fn
    return _wrap("rb_CanHaveResource", fn)


if SHADOW:
    import atexit

    @atexit.register
    def _report():
        bad = sum(v[1] for v in shadow_counts.values())
        print("FASTNATIVE_SHADOW", "OK" if bad == 0 else f"{bad} MISMATCHES",
              {k: v[:2] for k, v in shadow_counts.items()}, file=sys.stderr)
        for k, v in shadow_counts.items():
            if v[2] is not None:
                print("  first mismatch", k, v[2], file=sys.stderr)
