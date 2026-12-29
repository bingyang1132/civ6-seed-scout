"""One offline map-generation run: Havok VM + offline World + native fractals + logged RNGs.

    python session.py --script XP2:Continents.lua --size MAPSIZE_STANDARD --seed 12345 --game-seed 777 --out out\\name

Run it in a subprocess per map (run_all.py does): FixedArena reserves a fixed address range, and a
native crash then cannot take the caller down.
"""
import argparse
import ctypes
import json
import os
import re
import sys
import time
import traceback

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(os.path.dirname(HERE), "luahost"))     # luahost/ is a sibling of mapgen/

import hks  # noqa: E402
import areas  # noqa: E402
import setters  # noqa: E402
import stamp_continents as stamp  # noqa: E402
import natives_misc  # noqa: E402
import features  # noqa: E402
import rivers  # noqa: E402

# rivers.py carries its own (partial) CanHaveFeature port; use the complete one from features.py.
# The floodplain test calls the core with IgnoreExisting off and direction -1.
rivers.can_have_feature = lambda w, i, f, multi_flag=1: features._can_have(w, i, f, -1, bool(multi_flag), False)
from gameinfo import GameInfoDB  # noqa: E402
from rng import RngSet, lua_to_int32  # noqa: E402
from world import World  # noqa: E402
import env  # noqa: E402

# Locations come from env.py (CLI flags > AUTOCIV_* env vars > the app's config.json > auto-detection).


def _mod_maps():
    return env.current().hid_maps_dir()           # <HID mod>\Maps


def _xp2_maps():
    return env.current().game_path("DLC", "Expansion2", "Maps")


def _base_maps():
    return env.current().game_path("Base", "Assets", "Maps")


def _config_db():
    return env.current().require("config_db")


def __getattr__(name):            # old module constants, now resolved at use time
    f = {"GAME": lambda: env.current().require("game_dir"), "MOD": _mod_maps, "XP2": _xp2_maps, "BASE": _base_maps,
         "CONFIG_DB": _config_db,
         "MOD_MAPSCRIPTS_XML": lambda: os.path.join(os.path.dirname(_mod_maps()), "Configs", "MapScripts.xml")}
    if name in f:
        return f[name]()
    raise AttributeError(name)


# Map options: defaults = Parameters.DefaultValue in DebugConfiguration.sqlite (world_age 2, temperature 2,
# rainfall 2, sea_level 2, start 2, resources 2).
DEFAULT_MAP_CFG = {"world_age": 2, "temperature": 2, "rainfall": 2, "sea_level": 2, "start": 2, "resources": 2}
DEFAULT_GAME_CFG = {"GAME_NO_GOODY_HUTS": False, "GAME_NO_BARBARIANS": False}


def resolve_map_cfg_defaults(which, script_file):
    """Single-player default of every Map-group parameter as the front end would write it.

    The front end (Base/Assets/UI/Scripts/SetupParameters.lua) runs the queries "Parameters" (Key1/Key2 NULL)
    and "MapParameters" (Key1='Map' AND Key2=<map file>) of Base/Assets/Configuration/Data/SetupParameters.xml
    and keeps the last relevant row per ParameterId. Map-specific rows: the mod's Configs/MapScripts.xml for MOD
    scripts it lists, else the DebugConfiguration rows (base scripts / mod scripts that reuse base file names).
    Returns {ConfigurationId: (value, source)}."""
    out = {}
    db = env.connect_ro(_config_db())
    for cid, v in db.execute("SELECT ConfigurationId, DefaultValue FROM Parameters WHERE Key1 IS NULL AND Key2 IS NULL"
                             " AND ConfigurationGroup='Map' AND SupportsSinglePlayer=1"):
        out[cid] = (v, "DebugConfiguration generic row (SupportsSinglePlayer)")
    rows = []
    xml_path = os.path.join(os.path.dirname(_mod_maps()), "Configs", "MapScripts.xml") if which == "MOD" else None
    if xml_path and os.path.isfile(xml_path):
        import xml.etree.ElementTree as ET
        for r in ET.parse(xml_path).getroot().iter("Row"):
            a = r.attrib
            if a.get("Key1") == "Map" and a.get("Key2") == script_file and a.get("ConfigurationGroup") == "Map":
                rows.append((a["ConfigurationId"], int(a["DefaultValue"]), "mod Configs/MapScripts.xml"))
    if not rows:
        rows = [(cid, v, "DebugConfiguration map row Key2=" + script_file) for cid, v in db.execute(
            "SELECT ConfigurationId, DefaultValue FROM Parameters WHERE Key1='Map' AND Key2=?", (script_file,))]
    db.close()
    for cid, v, src in rows:
        out[cid] = (v, src)
    return out


def offered_options(which, script_file):
    """ConfigurationIds of the Advanced Setup options the setup screen has for the script. It writes no value for any
    other one and wipes a left-over one (SetupParameters.lua, Config_ClearParameterValues), so a script that reads it
    gets nil: HD's Seven_Seas.lua sea_level, the kelp of HD's OceanUtilities.lua rainfall on Shuffle."""
    import mapopts
    hid = os.path.dirname(_mod_maps()) if which == "MOD" else None
    return {o["id"] for o in mapopts.options_for(script_file, _config_db(), env.current().get("game_dir"), hid,
                                                 "hid" if hid else "vanilla")}


FAST_TRAMPOLINE = os.environ.get("MAPGEN_SLOW_TRAMPOLINE") != "1"


def install_fast_trampoline(state):
    """Replace HksState._push_pyfunc on this instance by a trampoline with the same observable behaviour
    (same Lua API calls in the same order for every value it handles, so the same allocations in the
    FixedArena) but without the generic per-value dispatch: scalar arguments are read with lua_type +
    lua_tonumber / lua_toboolean directly, scalar results are pushed directly; tables, strings and any other
    value go through the original to_py / push. luaL_checkstack(4) before each scalar push is skipped: a C
    function always has LUA_MINSTACK (20) free slots and settop(0) runs first, so it never grows the stack for
    <= 19 scalar results (more results fall back to the original push). Output-identity verified by hashes"""
    a = state.a
    gettop, settop, ltype = a["lua_gettop"], a["lua_settop"], a["lua_type"]
    tonumber, toboolean = a["lua_tonumber"], a["lua_toboolean"]
    pushnil, pushnumber, pushbool = a["lua_pushnil"], a["lua_pushnumber"], a["PushBoolean"]
    so = hks._StackObj()
    so_ref = ctypes.byref(so)
    to_py, push = state.to_py, state.push
    TNIL, TBOOL, TNUM = hks.TNIL, hks.TBOOLEAN, hks.TNUMBER
    ERR = hks._ERR

    def _push_pyfunc(fn, name):
        def tramp(L):
            try:
                n = gettop(L)
                args = []
                for i in range(1, n + 1):
                    t = ltype(L, i)
                    if t == TNUM:
                        args.append(tonumber(L, i))
                    elif t == TNIL or t == -1:
                        args.append(None)
                    elif t == TBOOL:
                        args.append(bool(toboolean(L, i)))
                    else:
                        args.append(to_py(i))
                res = fn(*args)
                if res is None:
                    res = ()
                elif not isinstance(res, tuple):
                    res = (res,)
                settop(L, 0)
                pushbool(L, so_ref, True)
                if len(res) > 19:
                    for x in res:
                        push(x)
                    return len(res) + 1
                for x in res:
                    tx = type(x)
                    if tx is int or tx is float:
                        pushnumber(L, float(x))
                    elif x is None:
                        pushnil(L)
                    elif tx is bool:
                        pushbool(L, so_ref, x)
                    else:
                        push(x)
                return len(res) + 1
            except BaseException as e:   # noqa: BLE001
                settop(L, 0)
                push(ERR)
                push(f"{type(e).__name__}: {e}")
                return 2
        cb = hks.lua_CFunction(tramp)
        state._cbs.append(cb)
        base = gettop(state.L)
        state.load(hks._WRAP, "=pywrap")
        a["PushCClosure"](state.L, ctypes.byref(hks._StackObj()), cb, 0)
        state.push(name)
        r = a["lua_pcall"](state.L, 2, 1, 0)
        if r != 0:
            msg = state.to_py(-1)
            settop(state.L, base)
            raise hks.LuaError(f"wrap failed: {msg}")
    state._push_pyfunc = _push_pyfunc


def include_dirs(which):
    XP2, BASE = _xp2_maps(), _base_maps()
    xp2 = [XP2, os.path.join(XP2, "Utility"), BASE, os.path.join(BASE, "Utility")]
    if which == "MOD":
        MOD = _mod_maps()
        return [MOD, os.path.join(MOD, "Utility")] + xp2
    return xp2


def dlc_script_dirs():
    """<game>\\DLC\\<pack>\\Maps of every installed DLC pack except Expansion2 (searched by name, alphabetical).
    In a Gathering Storm game the packs import their own map scripts for the Expansion2 ruleset into the VFS:
    Archipelago_XP2.lua (Expansion1, criteria Expansion1_Expansion2), Highlands_XP2.lua (Byzantium_Gaul),
    Wetlands_XP2.lua (Portugal). Only the script itself comes from there: no pack imports Maps/Utility files for
    the Expansion2 ruleset (Expansion1's Utility copies are criteria Expansion1 only), so includes still resolve
    against include_dirs("XP2")."""
    root = env.current().game_path("DLC")
    try:
        packs = sorted(os.listdir(root), key=str.lower)
    except OSError:
        return []
    return [os.path.join(root, p, "Maps") for p in packs
            if p.lower() != "expansion2" and "scenario" not in p.lower() and os.path.isdir(os.path.join(root, p, "Maps"))]


def find_script(which, name, dirs=None):
    """Path of a map script spec <which>:<name>. MOD / XP2 / BASE: first hit in include_dirs(which); an XP2 or MOD
    script that none of those folders has is then looked up in the other DLC packs (dlc_script_dirs). MOD = a game
    with Harmony in Diversity: HID's Maps/*.lua replace the game's scripts of the same name, and the game's own
    scripts HID does not replace (Fractal, InlandSea, Island_Plates, Shuffle, Tilted_Axis, ...) run from the
    Expansion2 / Base / DLC folders with HID's Maps/Utility includes (its ImportFiles "DL_MapGeneration", criteria
    Expansion2). Raises FileNotFoundError."""
    for d in dirs or include_dirs(which):
        if os.path.isfile(os.path.join(d, name)):
            return os.path.join(d, name)
    if which in ("XP2", "MOD") and os.path.basename(name) == name:
        for d in dlc_script_dirs():
            if os.path.isfile(os.path.join(d, name)):
                return os.path.join(d, name)
    raise FileNotFoundError("map script %s:%s not found" % (which, name))


def script_wrap_x(path):
    """East-west wrap a map script asks for: WrapX of its GetMapInitData (InlandSea.lua and Tilted_Axis.lua: false);
    the core's default, true, for scripts without that function. Read from the text because the world is built before
    the script runs; Session.run() checks it against the function's real result.."""
    with open(path, encoding="utf-8-sig", errors="replace") as f:
        src = re.sub(r"--[^\n]*", "", f.read())
    m = re.search(r"\bfunction\s+GetMapInitData\b(.*?)(?=^function\b|\Z)", src, re.S | re.M)
    w = re.search(r"\bWrapX\s*=\s*(true|false)\b", m.group(1)) if m else None
    return w is None or w.group(1) == "true"


class Session:
    def __init__(self, script, size, map_seed, game_seed, ruleset="hd", map_cfg=None, game_cfg=None,
                 game_predraws=0, native_fractal=True, lenient=False, players=None, start_era="ERA_ANCIENT",
                 city_state_defaults="hid", post_mods="auto", mod_list=None, players_path=None, game_modes=None):
        self.lenient = lenient
        # post-mapgen gameplay scripts (postpass.py); players may point into a capture dir
        from postpass import PostPass
        self.postpass = PostPass(post_mods, mod_list, players_path)
        self.size_type = size
        self.players_spec = players
        self.start_era = start_era
        self.script_spec = script
        which, name = script.split(":", 1)
        self.dirs = include_dirs(which)
        self.script_path = find_script(which, name, self.dirs)
        self.gi = GameInfoDB(ruleset)
        # data profile of the gameplay DB (recorded in meta.json; the report marks "vanilla" maps as experimental):
        # "hid" = written by a game with Harmony in Diversity (HD_ tables), else "vanilla"
        self.data_profile = "hid" if any(t.startswith("HD_") for t in self.gi._tables) else "vanilla"
        # game modes (gamemodes.py): the in-memory DB is made to hold exactly the requested map-
        # affecting modes (default: none), whatever the cache DB's last game had; HD supports none
        import gamemodes
        self.game_modes_report = gamemodes.apply(self.gi, game_modes, self.data_profile,
                                                 env.current().get("game_dir"))
        self.game_modes = list(self.game_modes_report["effective"])
        maps = self.gi.rows("Maps")
        row = next(r for r in maps if r["MapSizeType"] == size)
        self.map_size_index = row["Index"]
        self.world = World(row["GridWidth"], row["GridHeight"], wrap_x=script_wrap_x(self.script_path), wrap_y=False, gameinfo=self.gi)
        self.world.map_size = self.map_size_index
        self.world.continent_objects = set()
        self.rng = RngSet(map_seed, game_seed, game_predraws)
        self.game_predraws = game_predraws
        self.map_seed, self.game_seed = map_seed, game_seed
        # defaults resolved from the configuration data; keys the data does not define keep DEFAULT_MAP_CFG
        # (source "session DEFAULT_MAP_CFG fallback") so earlier runs are unchanged
        resolved = resolve_map_cfg_defaults(which, name)
        self.map_cfg_source = {}
        base = {}
        offered = offered_options(which, name) if set(DEFAULT_MAP_CFG) - set(resolved) else None
        for k, v in DEFAULT_MAP_CFG.items():
            if k in resolved:
                base[k] = resolved[k][0]
                self.map_cfg_source[k] = resolved[k][1]
            elif offered is not None and k not in offered:
                self.map_cfg_source[k] = "not offered by the setup screen: no value (nil), as in the game"
            else:
                base[k] = v
                self.map_cfg_source[k] = "session DEFAULT_MAP_CFG fallback"
        for k, v in (map_cfg or {}).items():
            self.map_cfg_source[k] = "command line"
        self.map_cfg = dict(base, **(map_cfg or {}))
        # advanced-setup map options given explicitly (--map-options), recorded in meta.json
        self.map_options = dict(map_cfg or {})
        self.game_cfg = dict(DEFAULT_GAME_CFG, **(game_cfg or {}))
        self.cfg_reads = {}
        self.stubs = {}       # name -> [count, first_where]
        self.unimpl = {}
        self.approx = {}
        self.glue_notes = {}
        self.prints = []
        self.stage_marks = []
        self.fracs = {}
        self.frac_host = None
        # ---- phase 2: players, StartPositioner, improvements (see players.py / startpos.py / improvements.py)
        from players import Setup
        from startpos import StartPositioner
        from improvements import ImprovementBuilder
        self.setup = Setup(self.gi, size, players, city_state_defaults=city_state_defaults)
        self.world.start_bit = np.zeros(self.world.n, np.uint8)     # (not part of grid.npz)
        self.sp = StartPositioner(self.world, self.gi, start_era_type=start_era)
        self.ib = ImprovementBuilder(self.world, self.gi)
        self.pre_asp = None          # (snapshot, trace length) at the first PlayerManager call
        self.fertility_snapshots = {}
        if native_fractal:
            from nativefrac import NativeFractalHost
            self.frac_host = NativeFractalHost()

    # ------------------------------------------------------------ bookkeeping
    def _count(self, d, name, where):
        e = d.setdefault(name, [0, where])
        e[0] += 1

    def mark_approx(self, name):
        self._count(self.approx, name, self._lua_where())

    def _lua_where(self):
        try:
            return self.L.run("return _where(4)")[0]
        except Exception:  # noqa: BLE001
            return "?"

    def _plot_get_yield(self, i, y, rest):
        if rest:
            raise RuntimeError("Plot:GetYield with more than 1 argument: observer/player forms not ported")
        return self.sp.yields.get(i, lua_to_int32(y))

    def _fertility_array(self):
        """GetPlotFertility(plot, -1, false) for every plot (= the per-plot value the region division uses),
        -1 for plots with continent -1 (they are never evaluated by ComputeTileFertilityValues)."""
        w = self.world
        out = np.full(w.n, -1, np.int32)
        for i in range(w.n):
            if int(w.continent[i]) != -1:
                out[i] = self.sp.base_fertility(i)
        return out

    # ------------------------------------------------------------ registration
    def build_lua(self):
        if FAST_TRAMPOLINE:     # C arena + C trampoline when cext/_mgfast is built (fastcall.py)
            import fastcall
            self.L = L = hks.HksState(arena=fastcall.make_arena())
            self.call_path = fastcall.install_trampoline(L, install_fast_trampoline)
        else:
            self.L = L = hks.HksState(arena=hks.FixedArena())
            self.call_path = "slow"
        L.set_global("LENIENT", bool(self.lenient))
        w, gi = self.world, self.gi
        reg = lambda name, fn: L.register("_N." + name, fn)
        if FAST_TRAMPOLINE:     # more C FastNatives, C world kernels for areas.*, C RNG (fastcall.py, PERF.md)
            reg = fastcall.wrap_registrar(self, reg)
        reg("grid", lambda: (w.W, w.H, w.wrap_x, w.wrap_y))
        reg("print", lambda s: self.prints.append(s))
        reg("unimpl", lambda name, where: self._count(self.unimpl, name, where))
        reg("stub", lambda name, where: self._count(self.stubs, name, where))
        # exact-but-unusual glue paths taken (e.g. a nil plot argument resolved to plot 0): counted for review
        reg("note_glue", lambda name, where: self._count(self.glue_notes, name, where))
        reg("map_size", lambda: self.map_size_index)

        # ---- plot methods (exactness documented in setters.py / areas.py)
        I = int
        _res_hash = [r["Hash"] for r in gi.rows("Resources")]
        pm = {
            "GetTerrainType": lambda i: I(w.terrain[I(i)]),
            "GetFeatureType": lambda i: I(w.feature[I(i)]),
            "GetResourceType": lambda i: I(w.resource[I(i)]),
            "GetResourceCount": lambda i: I(w.resource_count[I(i)]),
            # resource -1 -> -1, else Resources row hash as signed int32
            "GetResourceTypeHash": lambda i: (lambda r: -1 if r == -1 else I(_res_hash[r]))(I(w.resource[I(i)])),
            "GetImprovementType": lambda i: I(w.improvement[I(i)]),
            "GetContinentType": lambda i: I(w.continent[I(i)]),
            "IsWater": lambda i: setters.is_water(w, I(i)),
            "IsMountain": lambda i: setters.is_mountain(w, I(i)),
            "IsHills": lambda i: setters.is_hills(w, I(i)),
            "IsImpassable": lambda i: setters.is_impassable(w, I(i)),
            "IsNaturalWonder": lambda i: setters.is_natural_wonder(w, I(i)),
            "IsLake": lambda i: areas.is_lake(w, I(i)),
            "IsCoastalLand": lambda i, m=0: areas.is_coastal_land(w, I(i), lua_to_int32(m)),
            "IsFreshWater": lambda i: areas.is_fresh_water(w, I(i)),
            "IsAdjacentToLand": lambda i: areas.is_adjacent_to_land(w, I(i)),
            "IsRiver": lambda i: setters.is_river(w, I(i)),
            # any of the 6 neighbours has river crossing count > 0
            "IsRiverAdjacent": lambda i: any((j := w.adjacent(I(i), d)) >= 0 and
                                             setters.get_river_crossing_count(w, j) > 0 for d in range(6)),
            "GetRiverCrossingCount": lambda i: setters.get_river_crossing_count(w, I(i)),
            "IsWOfRiver": lambda i: setters.is_w_of_river(w, I(i)),
            "IsNWOfRiver": lambda i: setters.is_nw_of_river(w, I(i)),
            "IsNEOfRiver": lambda i: setters.is_ne_of_river(w, I(i)),
            "IsWOfCliff": lambda i: setters.is_w_of_cliff(w, I(i)),
            "IsNWOfCliff": lambda i: setters.is_nw_of_cliff(w, I(i)),
            "IsNEOfCliff": lambda i: setters.is_ne_of_cliff(w, I(i)),
            "GetRiverEFlowDirection": lambda i: setters.get_river_e_flow(w, I(i)),
            "GetRiverSEFlowDirection": lambda i: setters.get_river_se_flow(w, I(i)),
            "GetRiverSWFlowDirection": lambda i: setters.get_river_sw_flow(w, I(i)),
            # 2 args -> GetYield(plot, y, -1, 1) (startpos.Yields); 3/4-arg forms
            # (observer flag / player) are not ported
            "GetYield": lambda i, y=None, *rest: self._plot_get_yield(I(i), y, rest),
            # (set by SetPlotStartPositionState)
            "IsStartingPlot": lambda i: bool(w.start_bit[I(i)]),
        }
        import fastcall
        pm = fastcall.wrap_plot_methods(self, pm)      # C fast paths, same results
        for k, f in pm.items():
            reg("plot_" + k, f)
        reg("plot_methods", lambda: list(pm))

        def plot_area_id(i):
            a = areas.plot_area(w, int(i))
            return None if a is None else a.id
        reg("plot_GetAreaID", plot_area_id)

        amethods = ["GetID", "GetPlotCount", "IsWater", "IsMountains", "IsCanyons", "HasNoFlatCoast",
                    "GetRiverEdgeCount"]
        reg("area_methods", lambda: amethods)

        def area_call(aid, m, *a):
            ar = w.areas.get(int(aid))
            if ar is None:
                raise RuntimeError(f"Area:{m} on stale/unknown area id {aid:#x}")
            return getattr(ar, m)()
        reg("area_call", area_call)

        # ---- Map
        def plot_distance(*a):
            if len(a) == 4:
                return areas.plot_distance(w, *[lua_to_int32(v) for v in a])
            if len(a) == 2:
                return areas.plot_distance_idx(w, lua_to_int32(a[0]), lua_to_int32(a[1]))
            return w.W
        reg("map_GetPlotDistance", plot_distance)
        reg("map_GetPlotXYWithRangeCheck", lambda x, y, dx, dy, r: areas.plot_xy_with_range_check(
            w, int(x), int(y), int(dx), int(dy), int(r)))
        reg("map_FindSecondContinent", lambda i, r: areas.find_second_continent(w, int(i), int(r)))
        reg("map_FindWater", lambda i, r, fresh=None: areas.find_water(w, int(i), int(r),
                                                                       setters.lua_truthy(fresh)))
        reg("map_GetContinentsInUse", lambda: list(areas.continents_in_use(w)))
        reg("map_GetContinentPlots", lambda c: list(areas.continent_plots(w, int(c))))
        reg("map_GetLandPlotCount", lambda: int((~w.water_mask()).sum()))

        # ---- areas
        def recalc():
            self.rng.push("AreaBuilder.Recalculate")
            areas.recalculate(w)
            self.rng.pop()
            self.stage_marks.append(("AreaBuilder.Recalculate", len(self.rng.trace), self._lua_where()))
        reg("areabuilder_Recalculate", recalc)
        reg("areabuilder_Calculate", lambda: areas.calculate(w))
        reg("areas_FindBiggestArea", lambda water: (lambda a: None if a is None else a.id)(
            areas.find_biggest_area(w, bool(water))))
        reg("areas_GetArea", lambda aid: (lambda a: None if a is None else a.id)(
            areas.get_area(w, lua_to_int32(aid))))
        reg("areas_GetCount", lambda: areas.get_count(w))
        reg("areas_GetLandCount", lambda: areas.get_land_count(w))

        # ---- TerrainBuilder
        def get_random_number(mx, label=None):
            if mx is None or label is None:
                raise TypeError("TerrainBuilder.GetRandomNumber: luaL_checkinteger(1)/luaL_checklstring(2) failed")
            if isinstance(label, float):        # Lua converts numbers to strings in checklstring
                label = "%.14g" % label
            return self.rng.map.get(lua_to_int32(mx), label)
        reg("tb_GetRandomNumber", get_random_number)
        reg("tb_GetFractalFlags", lambda: ({"FRAC_WRAP_X": True} if w.wrap_x else {}) |
            ({"FRAC_WRAP_Y": True} if w.wrap_y else {}))

        def set_terrain(i, t):
            setters.set_terrain_type(w, int(i), lua_to_int32(t))
        reg("tb_SetTerrainType", set_terrain)

        def set_feature(i, f):
            return features.set_feature_type(w, int(i), lua_to_int32(f))   # incl. multi-tile path
        reg("tb_SetFeatureType", set_feature)

        def stamp_cont():
            self.rng.push("TerrainBuilder.StampContinents")
            stamp.stamp_continents(w, self.rng.map, map_size=self.map_size_index)
            self.rng.pop()
            w.continent_objects |= set(int(c) for c in np.unique(w.continent) if c >= 0)
            self.stage_marks.append(("TerrainBuilder.StampContinents", len(self.rng.trace), self._lua_where()))
        reg("tb_StampContinents", stamp_cont)
        reg("tb_SetCliff", lambda i, which, v: setters.set_cliff(w, int(i), which, v))

        def set_river(i, which, v, flow, rid, nargs):
            # nargs = number of Lua args incl. the plot; river id only read when >= 4 (rivers.py)
            rivers.set_river(w, int(i), which, v, lua_to_int32(flow),
                             lua_to_int32(rid) if (int(nargs) >= 4 and setters.lua_truthy(v)) else None)
        reg("tb_SetRiver", set_river)

        def floodplains(*a):
            self.rng.push("TerrainBuilder.GenerateFloodplains")
            r = rivers.generate_floodplains(w, self.rng.map, self.rng.game, setters.lua_truthy(a[0] if a else None),
                                            lua_to_int32(a[1] if len(a) > 1 else None),
                                            lua_to_int32(a[2] if len(a) > 2 else None))
            self.rng.pop()
            return None
        reg("tb_GenerateFloodplains", floodplains)
        reg("tb_CanHaveFeature", fastcall.wrap_can_have_feature(
            self, lambda i, f, *extra: features.can_have_feature(w, int(i), lua_to_int32(f), *extra)))
        reg("tb_GetFeaturePlacementPlotList", lambda i, f, *extra: features.get_feature_placement_plot_list(
            w, int(i), lua_to_int32(f), *extra))
        reg("tb_SetMultiPlotFeatureType", lambda plots, f: features.set_multi_plot_feature(
            w, plots, lua_to_int32(f)))
        reg("tb_AddIce", lambda i, lvl: features.add_ice(w, lua_to_int32(i), lua_to_int32(lvl)))
        reg("tb_AddCoastalLowland", lambda i, t: features.add_coastal_lowland(w, lua_to_int32(i), lua_to_int32(t)))

        def inland_corner(i):
            self.rng.push("TerrainBuilder.GetInlandCorner")
            r = natives_misc.get_inland_corner(w, int(i), self.rng.map)
            self.rng.pop()
            return r
        reg("tb_GetInlandCorner", inland_corner)

        reg("tb_GetAdjacentFeatureCount", lambda i, f: features.get_adjacent_feature_count(w, int(i), lua_to_int32(f)))

        # ---- ResourceBuilder (in setters.py)
        res_rows = gi.rows("Resources")
        res_by_hash = {int(r["Hash"]) & 0xFFFFFFFF: r["Index"] for r in res_rows}

        def res_lookup(r):
            # u32(r) < rowcount -> row r; else binary search on the row type hash (u32 compare)
            u = r & 0xFFFFFFFF
            if u < len(res_rows):
                return u
            return res_by_hash.get(u)

        def rb_can_have(i, r):
            r = lua_to_int32(r)
            idx = res_lookup(r)
            if idx is None:
                # glue pushes nothing and returns 1 (Lua then sees the top of stack, i.e. arg 2)
                self._count(self.approx, "ResourceBuilder.CanHaveResource(unknown resource -> returns arg2)",
                            self._lua_where())
                return r
            return bool(setters.can_have_resource(w, int(i), idx, False))
        reg("rb_CanHaveResource", fastcall.wrap_can_have_resource(self, rb_can_have))

        def rb_set(i, r, count):
            i = int(i)
            r = lua_to_int32(r)
            u = r & 0xFFFFFFFF
            # u32 < rowcount -> itself; > 0x7ff -> hash lookup; else -1
            idx = u if u < len(res_rows) else (res_by_hash.get(u, -1) if u > 0x7FF else -1)
            if idx != -1:
                if count is None:
                    raise TypeError("ResourceBuilder.SetResourceType: luaL_checkinteger(3) failed")
                count = lua_to_int32(count)
            else:
                count = 0
            # same resource -> SetResourceCount (count forced 0 when resource -1)
            w.resource[i] = idx
            w.resource_count[i] = (count & 0xFFFF) if idx != -1 else 0
        reg("rb_SetResourceType", rb_set)

        # ---- Fractal (native)
        from nativefrac import flags_from_table

        def frac_create(n, *a, rifts_mode=False):
            a = list(a) + [None] * 8
            def num(k):   # absent -> 0, nil -> 0 (tonumber), else trunc
                return 0 if k >= n else lua_to_int32(a[k])
            if not rifts_mode:
                w_, h_, g_, fl = num(0), num(1), num(2), flags_from_table(a[3])
                xe = 0 if 4 >= n else (7 if a[4] is None else lua_to_int32(a[4]))
                ye = 0 if 5 >= n else (6 if a[5] is None else lua_to_int32(a[5]))
                rid = None
            else:
                w_, h_, g_, fl = num(0), num(1), num(2), flags_from_table(a[3])
                rid = a[4]
                xe = 0 if 5 >= n else (7 if a[5] is None else lua_to_int32(a[5]))
                ye = 0 if 6 >= n else (6 if a[6] is None else lua_to_int32(a[6]))
            if rid is not None and (xe if xe >= 0 else 7) < 5:
                raise RuntimeError("Fractal.CreateRifts with xexp < 5: native tectonicAction reads out of "
                                   "bounds (crash) - refusing")
            name = "Fractal.CreateRifts" if rifts_mode else "Fractal.Create"
            self.rng.push(name)
            f = self.frac_host.create(self.rng.map, w_, h_, g_, fl, self.fracs[int(rid)] if rid is not None else None,
                                      xe, ye)
            self.rng.pop()
            fid = len(self.fracs) + 1
            self.fracs[fid] = f
            return fid
        reg("frac_Create", lambda n, *a: frac_create(int(n), *a))
        reg("frac_CreateRifts", lambda n, *a: frac_create(int(n), *a, rifts_mode=True))
        reg("frac_Height", lambda fid, x, y: self.fracs[int(fid)].get_height(int(x), int(y)))
        reg("frac_HeightPct", lambda fid, p: self.fracs[int(fid)].height_from_percent(int(p)))

        def build_ridges(fid, num, flags, br, bf):
            self.rng.push("Fractal:BuildRidges")
            self.frac_host.build_ridges(self.rng.map, self.fracs[int(fid)], int(num), flags_from_table(flags),
                                        int(br), int(bf))
            self.rng.pop()
        reg("frac_BuildRidges", build_ridges)

        # ---- configuration / capability / game RNG
        def cfg(d, kind):
            def get(k):
                v = d.get(k)
                self.cfg_reads.setdefault(f"{kind}:{k}", v)
                return v
            return get
        reg("cfg_map", cfg(self.map_cfg, "map"))
        reg("cfg_game", cfg(self.game_cfg, "game"))
        # GameConfiguration.GetStartEra: hash of the start era type (capture: GAME_START_ERA = Types hash of
        # ERA_ANCIENT); only reached with map option start = 1 / 3 (AssignStartingPlots __AddResourcesBalanced /
        # __AddResourcesLegendary)
        from gameinfo import type_hash

        def start_era():
            self.cfg_reads.setdefault("game:GetStartEra", self.start_era)
            return type_hash(self.start_era)
        reg("cfg_start_era", start_era)
        reg("has_capability", lambda c: gi.has_capability(c))

        def game_rand(mx, label=None):
            m = lua_to_int32(mx)
            if m == 0:                         # Game.GetRandNum skips the draw for max 0
                return 0
            return self.rng.game.get(m, label)
        reg("game_GetRandNum", game_rand)

        # ---- PlayerManager / PlayerConfigurations / Players (players.py)
        st, sp, ib = self.setup, self.sp, self.ib

        def pre_asp_mark():
            if self.pre_asp is None:
                self.pre_asp = (w.snapshot(), len(self.rng.trace))
                self.stage_marks.append(("pre-AssignStartingPlots (first PlayerManager call)", len(self.rng.trace),
                                         self._lua_where()))

        def pm_reg(name, fn):
            def f(*a):
                pre_asp_mark()
                return fn(*a)
            reg("pm_" + name, f)
        pm_reg("GetAliveMajorIDs", lambda: list(st.major_ids))
        pm_reg("GetAliveMajorsCount", lambda: len(st.major_ids))
        pm_reg("GetAliveMinorIDs", lambda: list(st.minor_ids))
        pm_reg("GetAliveMinorsCount", lambda: len(st.minor_ids))
        pm_reg("GetWasEverAliveCount", lambda: st.was_ever_alive_count)

        def pcfg(pid):
            p = st.by_id.get(lua_to_int32(pid))
            return (None, None) if p is None else (p["civ"], p["leader"])
        reg("pcfg", pcfg)
        reg("player_exists", lambda pid: 0 <= lua_to_int32(pid) <= 63)
        reg("player_WasEverAlive", lambda pid: lua_to_int32(pid) in st.by_id)

        def set_starting_plot(pid, i):
            # compares with the player's CONFIGURATION start position
            # (initially invalid: assumption [I]); different
            pid, i = lua_to_int32(pid), int(i)
            cfg = sp.player_cfg_start.get(pid, -1)
            if cfg != i:
                sp.set_start_position(i, (1, pid))
            st.start_plot[pid] = i
            self.stage_marks.append((f"SetStartingPlot player {pid} plot {i}", len(self.rng.trace), self._lua_where()))
        reg("player_SetStartingPlot", set_starting_plot)
        reg("player_GetStartingPlot", lambda pid: st.start_plot.get(lua_to_int32(pid)))

        # ---- StartPositioner (startpos.py)
        def sp_div_major(n, a, b, largest=None):
            self.rng.push("StartPositioner.DivideMapIntoMajorRegions")
            sp.divide_map_into_major_regions(lua_to_int32(n), lua_to_int32(a), lua_to_int32(b),
                                             setters.lua_truthy(largest))
            self.rng.pop()
            self.fertility_snapshots["after_DivideMapIntoMajorRegions"] = self._fertility_array()
            self.regions_major = [r.as_dict() for r in sp.major]
            self.sp_diagnostics = sp.diagnostics()
            self.stage_marks.append(("StartPositioner.DivideMapIntoMajorRegions", len(self.rng.trace),
                                     self._lua_where()))
        reg("sp_DivideMapIntoMajorRegions", sp_div_major)

        def sp_div_minor(n):
            sp.divide_map_into_minor_regions(lua_to_int32(n))
            self.regions_minor = [r.as_dict() for r in sp.minor]
            self.stage_marks.append(("StartPositioner.DivideMapIntoMinorRegions", len(self.rng.trace),
                                     self._lua_where()))
        reg("sp_DivideMapIntoMinorRegions", sp_div_minor)
        reg("sp_GetNumMajorCivStarts", lambda: len(sp.major))
        reg("sp_GetNumMinorCivStarts", lambda: len(sp.minor))
        reg("sp_StartPlots", lambda major, k: sp.start_plots(bool(major), lua_to_int32(k)))
        reg("sp_StartInfo", lambda major, k: sp.start_info(bool(major), lua_to_int32(k)))
        reg("sp_MarkMajorRegionUsed", lambda k: sp.mark_major_region_used(lua_to_int32(k)))

        def sp_fert(idx, region, check):
            i = lua_to_int32(idx)
            if not 0 <= i < w.n:
                raise RuntimeError(f"StartPositioner.GetPlotFertility: plot index {i} -> NULL plot (native crash)")
            return sp.get_plot_fertility(i, lua_to_int32(region), bool(check))
        reg("sp_GetPlotFertility", sp_fert)
        reg("sp_GetTotalOceanStartCandidates", lambda water: sp.total_ocean_start_candidates(bool(water)))

        def sp_place_ocean(water, n, *majors):     # (args converted in prelude.lua)
            r = sp.place_ocean_start_civs(bool(water), lua_to_int32(n), [lua_to_int32(v) for v in majors])
            self.stage_marks.append(("StartPositioner.PlaceOceanStartCivs -> %d" % r, len(self.rng.trace),
                                     self._lua_where()))
            return r
        reg("sp_PlaceOceanStartCivs", sp_place_ocean)
        reg("sp_GetOceanStartTile", lambda k: sp.get_ocean_start_tile(lua_to_int32(k)))

        # ---- ImprovementBuilder (improvements.py)
        def ib_can_have(i, imp, team):
            if "AddGoodies (first ImprovementBuilder call)" not in [m[0] for m in self.stage_marks]:
                self.stage_marks.append(("AddGoodies (first ImprovementBuilder call)", len(self.rng.trace),
                                         self._lua_where()))
            return ib.can_have(int(i), lua_to_int32(imp), lua_to_int32(team))
        reg("ib_CanHaveImprovement", ib_can_have)
        reg("ib_SetImprovementType", lambda i, imp: ib.set_type(int(i), lua_to_int32(imp)))

        def gi_rows(name):
            if not gi.has_table(name):
                self._count(self.unimpl, f"GameInfo.{name} (table not in DB)", "?")
                return None
            rows = [{k: v for k, v in r.items()} for r in gi.rows(name)]
            pk = gi.primary_key(name)
            return rows, (pk[0] if len(pk) == 1 else None)
        reg("gi_rows", gi_rows)

        with open(os.path.join(HERE, "prelude.lua"), "rb") as f:
            L.run(f.read(), name="@prelude.lua")
        self.include_log = []
        hks.install_include(L, self.dirs, self.include_log)

    # ------------------------------------------------------------ run
    def run(self):
        t0, c0 = time.time(), time.process_time()
        self.build_lua()
        result = {"stage": "load", "error": None}
        try:
            self.L.run_file(self.script_path)
            # GetMapInitData, if defined, runs before the map-RNG reseed in the game. Its map size is the Maps row's.
            self.L.run(b"if GetMapInitData then local d = GetMapInitData(Map.GetMapSize()); "
                       b"if d and d.WrapX ~= nil and d.WrapX ~= Map.IsWrapX() then "
                       b"error('GetMapInitData: WrapX is not what script_wrap_x read') end end", name="@initdata")
            self.rng.map.seed = self.map_seed & 0xFFFFFFFF      # reseed right before GenerateMap
            del self.rng.trace[:]
            result["stage"] = "GenerateMap"
            self.L.call("GenerateMap")
            result["stage"] = "postpass"
            self.postpass.run(self)
            result["stage"] = "done"
        except hks.LuaError as e:
            result["error"] = str(e)
        except Exception as e:  # noqa: BLE001
            result["error"] = "python: " + traceback.format_exc()
        result["seconds"] = round(time.time() - t0, 2)
        result["cpu_seconds"] = round(time.process_time() - c0, 2)
        return result

    # ------------------------------------------------------------ outputs
    def save(self, outdir, result, lite=False):
        """lite=True (bulk rolling): write only grid.npz, startpos.npz and meta.json; skip rng_trace.tsv,
        rng_trace_preasp.tsv, grid_preasp.npz, plots.json, lua_print.log, map.txt, map.png."""
        os.makedirs(outdir, exist_ok=True)
        self.postpass.save_prepass(self, outdir, lite)
        w, gi = self.world, self.gi
        snap = w.snapshot()
        np.savez_compressed(os.path.join(outdir, "grid.npz"), **snap)
        tn = lambda t: gi.name_of("Terrains", int(t))
        fn = lambda f: gi.name_of("Features", int(f))
        # ---- phase 2 outputs (start plots, regions, fertility, goodies)
        st, sp = self.setup, self.sp
        start_of = {}
        starts = []
        for pid, i in sorted(st.start_plot.items()):
            p = st.by_id.get(pid, {})
            start_of.setdefault(i, []).append(pid)
            starts.append({"player": pid, "civ": p.get("civ"), "leader": p.get("leader"), "major": p.get("major"),
                           "plot": i, "x": i % w.W, "y": i // w.W,
                           "start_map_entry": list(sp.start_map.get(i, ())) or None})
        region_major = np.full(w.n, -1, np.int32)
        region_minor = np.full(w.n, -1, np.int32)
        for arr, lst in ((region_major, sp.major), (region_minor, sp.minor)):
            for k, r in enumerate(lst):
                for i in sp.start_plots(arr is region_major, k) or []:
                    if arr[i] == -1:
                        arr[i] = k
        goody_rows = [r["Index"] for r in gi.rows("Improvements") if r.get("Goody")]
        goodies = [{"plot": int(i), "x": int(i) % w.W, "y": int(i) // w.W,
                    "improvement": gi.name_of("Improvements", int(w.improvement[i]))}
                   for i in np.nonzero(np.isin(w.improvement, goody_rows))[0]]
        fert_final = self._fertility_array()
        extra = {"fertility_final": fert_final, "region_major": region_major, "region_minor": region_minor,
                 "start_bit": w.start_bit.copy()}
        for k, v in self.fertility_snapshots.items():
            extra["fertility_" + k] = v
        np.savez_compressed(os.path.join(outdir, "startpos.npz"), **extra)
        if self.pre_asp is not None and not lite:
            np.savez_compressed(os.path.join(outdir, "grid_preasp.npz"), **self.pre_asp[0])
            full = self.rng.trace[:]
            del self.rng.trace[self.pre_asp[1]:]
            self.rng.dump(os.path.join(outdir, "rng_trace_preasp.tsv"))
            self.rng.trace[:] = full
        plots = []
        for i in (range(0) if lite else range(w.n)):
            plots.append([i, tn(w.terrain[i]), fn(w.feature[i]), int(w.continent[i]),
                          gi.name_of("Continents", int(w.continent[i])), int(w.area[i]),
                          int(w.river_w[i]), int(w.river_nw[i]), int(w.river_ne[i]),
                          int(w.cliff_w[i]), int(w.cliff_nw[i]), int(w.cliff_ne[i]),
                          gi.name_of("Resources", int(w.resource[i])),
                          gi.name_of("Improvements", int(w.improvement[i])),
                          start_of.get(i, [None])[0], int(region_major[i]), int(region_minor[i]),
                          int(fert_final[i])])
        # draw counts per label after the pre-ASP point (map + game streams)
        draws_after = {}
        if self.pre_asp is not None:
            for s_, m, m16, lab, r, sd, cx in self.rng.trace[self.pre_asp[1]:]:
                k = f"{s_}|{lab}|{cx}"
                draws_after[k] = draws_after.get(k, 0) + 1
        phase2 = {
            "players": st.as_dict(), "start_era": self.start_era, "start_plots": starts, "goody_huts": goodies,
            "num_goody_huts": len(goodies),
            "major_regions_after_division": getattr(self, "regions_major", None),
            "minor_regions_after_division": getattr(self, "regions_minor", None),
            "major_regions_final": [r.as_dict() for r in sp.major],
            "minor_regions_final": [r.as_dict() for r in sp.minor],
            "start_map": {str(k): list(v) for k, v in sorted(sp.start_map.items())},
            "startpositioner_events": sp.events, "startpositioner_counts": sp.counts,
            "startpositioner_diagnostics_after_major_division": getattr(self, "sp_diagnostics", None),
            "improvement_builder_calls": self.ib.calls,
            "pre_asp_trace_len": None if self.pre_asp is None else self.pre_asp[1],
            "draws_after_pre_asp_by_stream_label_context": draws_after,
            "game_rng_predraws_assumed": self.game_predraws,
            "startpos_npz_arrays": sorted(extra),
        }
        meta = {
            "script": self.script_spec, "script_path": self.script_path, "width": w.W, "height": w.H,
            **({} if w.wrap_x else {"wrap_x": False}),      # absent = wraps, as every map before 0.5.0
            "map_size_index": self.map_size_index, "map_seed": self.map_seed, "game_seed": self.game_seed,
            "database": gi.path, "ruleset": gi.ruleset, "data_profile": self.data_profile,
            "databases": {"gameplay": env.db_info(gi.path), "configuration": env.db_info(_config_db())},
            "locations": env.current().describe(), "map_cfg": self.map_cfg, "map_cfg_source": self.map_cfg_source,
            "map_options": self.map_options,
            "game_modes": self.game_modes, "game_modes_report": self.game_modes_report,
            "game_cfg": self.game_cfg, "cfg_reads": self.cfg_reads,
            "lenient_mode": self.lenient, "result": result, "rng_draws": len(self.rng.trace),
            "map_rng_calls": self.rng.map.calls, "game_rng_calls": self.rng.game.calls,
            "stage_marks": self.stage_marks,
            "stubs": {k: {"count": v[0], "first": v[1]} for k, v in self.stubs.items()},
            "unimplemented": {k: {"count": v[0], "first": v[1]} for k, v in self.unimpl.items()},
            "approximations": {k: {"count": v[0], "first": v[1]} for k, v in self.approx.items()},
            "glue_notes": {k: {"count": v[0], "first": v[1]} for k, v in self.glue_notes.items()},
            "includes": self.include_log,
            "plot_columns": ["index", "terrain", "feature", "continent", "continent_type", "area",
                             "river_w", "river_nw", "river_ne", "cliff_w", "cliff_nw", "cliff_ne", "resource",
                             "improvement", "start_player", "major_region", "minor_region", "fertility_final"],
            "phase2": phase2,
            "lite_outputs": bool(lite),
            "postpass": self.postpass.report,
        }
        with open(os.path.join(outdir, "meta.json"), "w", encoding="utf-8") as f:
            json.dump(meta, f, indent=1, default=str)
        if lite:
            return
        with open(os.path.join(outdir, "plots.json"), "w", encoding="utf-8") as f:
            json.dump(plots, f)
        self.rng.dump(os.path.join(outdir, "rng_trace.tsv"))
        with open(os.path.join(outdir, "lua_print.log"), "w", encoding="utf-8") as f:
            f.write("\n".join(self.prints))
        import render
        mk_c, mk_rgb = {}, {}
        for g in goodies:
            mk_c[g["plot"]], mk_rgb[g["plot"]] = "*", (255, 140, 0)
        for s_ in starts:
            mk_c[s_["plot"]] = "M" if s_["major"] else "m"
            mk_rgb[s_["plot"]] = (230, 0, 0) if s_["major"] else (255, 255, 0)
        with open(os.path.join(outdir, "map.txt"), "w", encoding="utf-8") as f:
            f.write(render.ascii_map(w, gi, mk_c))
            if starts:
                f.write("\nstart plots:\n" + "\n".join(
                    f"  player {s_['player']:2d} {'major' if s_['major'] else 'minor'} {s_['civ']} x={s_['x']} "
                    f"y={s_['y']} plot={s_['plot']}" for s_ in starts) + "\n")
            f.write(f"goody huts: {len(goodies)}\n")
        try:
            render.png(w, gi, os.path.join(outdir, "map.png"), markers=mk_rgb)
        except Exception as e:  # noqa: BLE001
            meta["png_error"] = str(e)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--script", default="XP2:Continents.lua")
    ap.add_argument("--size", default="MAPSIZE_STANDARD")
    ap.add_argument("--seed", type=int, default=12345)
    ap.add_argument("--game-seed", type=int, default=777)
    ap.add_argument("--ruleset", default="hd")
    ap.add_argument("--out", required=True)
    ap.add_argument("--lenient", action="store_true")
    ap.add_argument("--players", default=None,
                    help="game setup JSON (file or inline), see players.py; default: placeholder list, counts from "
                         "map size")
    ap.add_argument("--start-era", default="ERA_ANCIENT")
    ap.add_argument("--city-state-defaults", default="hid", choices=["hid", "config_db"],
                    help="default city-state count when --players gives none: hid = HD_CityStatesDiversity "
                         "PostConfig.sql (Std 16, Huge 24); config_db = DebugConfiguration snapshot (Std 12, Huge 18)")
    ap.add_argument("--game-predraws", type=int, default=0,
                    help="game-RNG draws assumed to happen before map generation (unknown in reality)")
    ap.add_argument("--lite", action="store_true",
                    help="bulk rolling: write only grid.npz, startpos.npz, meta.json (no RNG trace, plots.json, PNG)")
    ap.add_argument("--post-mods", default="auto",
                    help="post-mapgen gameplay scripts (postpass.py): auto | none | key/GUID/Workshop id list")
    ap.add_argument("--map-options", default=None,
                    help="advanced-setup map options, MapConfiguration id=value list, e.g. "
                         "\"sea_level=3,resources=3\" (default: the game's defaults for the script; NOTES section 19)")
    ap.add_argument("--game-modes", default=None,
                    help="map-affecting game modes, comma list of gamemodes.py keys (apocalypse, secret_societies; "
                         "vanilla profile only); default: none, whatever the cache DB's last game had (NOTES section 22)")
    ap.add_argument("--mod-list", default=None,
                    help="enabled mods for --post-mods auto: capture dir, capture.json, Modding.log, JSON list "
                         "or comma list of ids (default: the capture dir of --players, else mods on disk)")
    env.add_cli_args(ap)
    a = ap.parse_args()
    env.apply_cli_args(a)
    from players import Setup
    import mapopts
    try:
        map_cfg = mapopts.parse_map_options(a.map_options) or None
    except mapopts.OptionError as e:
        ap.error(str(e))
    import gamemodes
    try:
        modes = gamemodes.parse(a.game_modes)
        s = Session(a.script, a.size, a.seed, a.game_seed, a.ruleset, map_cfg=map_cfg, lenient=a.lenient,
                    players=Setup.load(a.players), start_era=a.start_era, game_predraws=a.game_predraws,
                    city_state_defaults=a.city_state_defaults, post_mods=a.post_mods, mod_list=a.mod_list,
                    players_path=a.players, game_modes=modes)
    except gamemodes.ModeError as e:
        ap.error(str(e))
    res = s.run()
    t0 = time.time()
    s.save(a.out, res, lite=a.lite)
    print(json.dumps({"result": res, "save_seconds": round(time.time() - t0, 2), "draws": len(s.rng.trace), "stubs": s.stubs, "unimpl": s.unimpl,
                      "approx": s.approx}, default=str))


if __name__ == "__main__":
    main()
