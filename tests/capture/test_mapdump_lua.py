"""Offline test of the MapDump mod: runs MapDump/MapDump.lua (+ MapDump_UI.lua) with stubbed game APIs
(tests/stubs.lua, world taken from one of our session.py runs), writes the printed lines as a fake Lua.log,
then runs collect.py and compare_capture.py on it.

    python tests\\capture\\test_mapdump_lua.py [--run out\\mod_continents_std_s12345] [--vm lua51,lua54,hks]

VMs: lupa lua51 / lua54 (in-process) and hks = the game's own Havok Script VM via <repo>\\luahost (run in a
child process per scenario; skipped if the DLL wrapper cannot be imported).
Scenarios:
  normal      load digest at script load, gameplay dump at LoadGameViewStateDone after NewGameInitialized
              ("ngi+loadgameviewstatedone"), UI dump at LoadScreenClose; identical to the run -> stage "none"
  wetlands    a fake BD - Wetlands NewGameInitialized handler (3 floodplains -> swamp) registered before
              MapDump / wetlands_late: after MapDump's handler -> the dump shows the change either way
  nongi       NewGameInitialized never fires (reloaded save) -> gameplay dump "loadgameviewstatedone"
  deferred    start plots not ready at load / LoadGameViewStateDone -> gameplay dump at LoadScreenClose
  uionly      gameplay script never ran -> the UI block carries the map (fallback); fertility not compared
  laterturn   turn != start turn -> no block at all
  perturb     terrain of plot 2000 changed in the stub world -> first diverging stage "relief"
plus a log that interleaves the gameplay and UI blocks, contains noise lines and a second, corrupted copy of a
block -> collect.py keeps the complete blocks and reports the corrupt one.
"""
import argparse
import json
import os
import random
import subprocess
import sys
import tempfile
import time

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
SEEDSCOUT = os.path.join(os.path.dirname(os.path.dirname(HERE)), "seedscout")
LUAHOST = os.path.join(SEEDSCOUT, "luahost")
CAP = os.path.join(SEEDSCOUT, "mapgen", "capture")
MAPGEN = os.path.dirname(CAP)
sys.path.insert(0, MAPGEN)
sys.path.insert(0, CAP)
MOD = os.path.join(CAP, "MapDump")

DRIVER = r"""
local stubs_src, dump_src, ui_src, data, scenario = ...
local loadstr = loadstring or load
local function run(src, name) local f = assert(loadstr(src, name)); return f() end
run(stubs_src, "@stubs.lua")
STUB_Load(data)
STUB_FILES = { MapDump = dump_src }
include = function(name) return run(STUB_FILES[name], "@" .. name .. ".lua") end
if scenario == "laterturn" then STUB.W.s.turn = STUB.W.s.startturn + 4 end
if scenario == "deferred" then STUB.startPlotsHidden = true end
-- game order: gameplay scripts load in registration order (a Wetlands-like script before MapDump, which is
-- registered last) -> engine fires LuaEvents.NewGameInitialized (new game only) -> UI contexts load ->
-- Events.LoadGameViewStateDone -> Events.LoadScreenClose
if scenario ~= "uionly" then
  STUB_GameplayContext()
  if scenario == "wetlands" then STUB_AddFakeWetlands(3) end
  run(dump_src, "@MapDump.lua")
  -- handler order between scripts is not known in the game: here the fake Wetlands handler runs AFTER MapDump's
  if scenario == "wetlands_late" then STUB_AddFakeWetlands(3) end
end
STUB.ctxName = "Wetlands_FeatureGenerator"
if scenario ~= "nongi" then STUB_FireLuaEvent("NewGameInitialized") end
STUB_UIContext()
run(ui_src, "@MapDump_UI.lua")
STUB.ctxName = "MapDump"
STUB_FireEvent("LoadGameViewStateDone")
STUB.startPlotsHidden = false
-- LoadScreenClose: handlers in registration order (gameplay first)
STUB_FireEvent("LoadScreenClose")
return table.concat(STUB.printed, "\n")
"""


def build_data(run, perturb=-1):
    from gameinfo import GameInfoDB
    meta = json.load(open(os.path.join(run, "meta.json"), encoding="utf-8"))
    g = np.load(os.path.join(run, "grid.npz"))
    try:
        fert = np.load(os.path.join(run, "startpos.npz"))["fertility_final"]
    except FileNotFoundError:
        fert = None
    gi = GameInfoDB()
    W, H = meta["width"], meta["height"]
    ph = meta["phase2"]
    starts = {s["player"]: s["plot"] for s in ph["start_plots"]}
    sb = set(starts.values())
    L = ["#SCALAR", f"W\t{W}", f"H\t{H}", f"mapsize\t{meta['map_size_index']}", "turn\t1", "startturn\t1",
         "gameRngNow\t-123456789"]
    diff_hash = next((r["Hash"] for r in gi.rows("Difficulties") if r["DifficultyType"] == "DIFFICULTY_PRINCE"), 0)
    L.append(f"handicapHash\t{diff_hash}")
    L.append("#PLOTS")
    for i in range(W * H):
        t = int(g["terrain"][i])
        if i == perturb:
            t = (t + 1) % 17
        L.append(" ".join(str(x) for x in (
            t, int(g["feature"][i]), int(g["resource"][i]), int(g["resource_count"][i]), int(g["improvement"][i]),
            int(g["continent"][i]), int(g["area"][i]), int(g["river_w"][i]), int(g["river_nw"][i]),
            int(g["river_ne"][i]), int(g["river_w_flow"][i]), int(g["river_nw_flow"][i]),
            int(g["river_ne_flow"][i]), int(g["cliff_w"][i]), int(g["cliff_nw"][i]), int(g["cliff_ne"][i]),
            int(i in sb), int(fert[i]) if fert is not None else -1)))
    L.append("#GI")
    spec = {"Terrains": ("TerrainType", ["Hills", "Mountain", "Water"]), "Features": ("FeatureType", ["NaturalWonder"]),
            "Resources": ("ResourceType", []), "Continents": ("ContinentType", []), "Maps": ("MapSizeType", []),
            "Improvements": ("ImprovementType", ["Goody"]), "GameSpeeds": ("GameSpeedType", []),
            "Eras": ("EraType", []), "Difficulties": ("DifficultyType", []),
            "Civilizations": ("CivilizationType", []), "Leaders": ("LeaderType", []),
            "CivilizationLevels": ("CivilizationLevelType", [])}
    for t, (col, extra) in spec.items():
        for r in gi.rows(t):
            ex = ";".join(f"{k}={'true' if r.get(k) else 'false'}" for k in extra)
            L.append(f"{t}\t{r['Index']}\t{r[col]}\t{r.get('Hash', 'nil')}\t{ex}")
    for r in gi.rows("TypeProperties"):
        if r.get("Name") == "CityStateCategory":
            L.append(f"TypeProperties\t{r['Index']}\t{r['Type']}\tnil\tName=CityStateCategory;Value={r['Value']}")
    L.append("#PLAYERS")
    st = ph["players"]
    for kind, key in (("MAJOR", "major_ids"), ("MINOR", "minor_ids")):
        for pid in st[key]:
            p = st["players"][str(pid)]
            L.append(f"{pid}\t{kind}\t{p['civ']}\t{p['leader']}\t{starts.get(pid, -1)}")
    if st.get("barbarians"):
        L.append("63\tBARB\tCIVILIZATION_BARBARIAN\tLEADER_BARBARIAN\t-1")
    L.append("#CFG")
    script = os.path.basename(meta["script"].split(":")[-1])
    size_hash = next(r["Hash"] for r in gi.rows("Maps") if r["Index"] == meta["map_size_index"])
    speed_hash = next(r["Hash"] for r in gi.rows("GameSpeeds") if r["GameSpeedType"] == "GAMESPEED_STANDARD")
    era_hash = next(r["Hash"] for r in gi.rows("Eras") if r["EraType"] == "ERA_ANCIENT")
    for k, v in (meta.get("map_cfg") or {}).items():
        L.append(f"Map\t{k}\tnumber\t{v}")
    L += [f"Map\tRANDOM_SEED\tnumber\t{meta['map_seed']}", f"Map\tMAP_SCRIPT\tstring\t{script}",
          f"Map\tMAP_SIZE\tnumber\t{size_hash}", "Map\tMAP_WRAP_ON\tboolean\ttrue",
          f"Game\tGAME_SYNC_RANDOM_SEED\tnumber\t{meta['game_seed']}", "Game\tRULESET\tstring\tRULESET_EXPANSION_2",
          f"Game\tGAME_SPEED_TYPE\tnumber\t{speed_hash}", f"Game\tGAME_START_ERA\tnumber\t{era_hash}",
          f"Game\tGAME_HANDICAP\tnumber\t{diff_hash}", f"Game\tCITY_STATE_COUNT\tnumber\t{len(st['minor_ids'])}",
          "Game\tGAME_NO_BARBARIANS\tboolean\tfalse", "Game\tGAME_NO_GOODY_HUTS\tboolean\tfalse",
          "Game\tNO_DUPLICATE_LEADERS\tboolean\ttrue"]
    return "\n".join(L) + "\n", meta


def run_vm(vm, data, scenario):
    srcs = [open(os.path.join(HERE, "stubs.lua"), encoding="utf-8").read(),
            open(os.path.join(MOD, "MapDump.lua"), encoding="utf-8").read(),
            open(os.path.join(MOD, "MapDump_UI.lua"), encoding="utf-8").read()]
    if vm.startswith("lua"):
        import importlib
        lupa = importlib.import_module("lupa." + vm)
        L = lupa.LuaRuntime(unpack_returned_tuples=True, encoding="utf-8")
        out = L.execute(DRIVER, *srcs, data, scenario)
        return out.splitlines()
    # Havok: child process (one VM per process keeps the DLL state clean)
    with tempfile.TemporaryDirectory() as td:
        args = os.path.join(td, "args.json")
        res = os.path.join(td, "out.txt")
        json.dump({"srcs": srcs, "data": data, "scenario": scenario, "driver": DRIVER, "out": res},
                  open(args, "w", encoding="utf-8"))
        code = (f"import json,sys; sys.path.insert(0, {LUAHOST!r}); from hks import HksState\n"
                f"a = json.load(open(r'{args}', encoding='utf-8'))\n"
                "L = HksState()\n"
                "r = L.run(a['driver'], *a['srcs'], a['data'], a['scenario'], name='=driver')\n"
                "v = r[0]\n"
                "v = v.decode('utf-8') if isinstance(v, bytes) else v\n"
                "open(a['out'], 'w', encoding='utf-8').write(v)\n")
        p = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=600)
        if p.returncode != 0:
            raise RuntimeError("hks child failed: " + (p.stderr or p.stdout)[-2000:])
        return open(res, encoding="utf-8").read().splitlines()


def hks_available():
    p = subprocess.run([sys.executable, "-c", f"import sys; sys.path.insert(0, {LUAHOST!r}); "
                        "from hks import HksState; HksState().run('return 1')"], capture_output=True, text=True)
    return p.returncode == 0


class Check:
    def __init__(self):
        self.n = self.fail = 0

    def __call__(self, cond, msg):
        self.n += 1
        if not cond:
            self.fail += 1
        print(("  ok   " if cond else "  FAIL ") + msg)


def collect_and_compare(lines, run, td, tag):
    import collect
    import compare_with_game as C
    log = os.path.join(td, f"Lua_{tag}.log")
    with open(log, "w", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")
    caps = os.path.join(td, "captures_" + tag)
    rep, n_ok = collect.collect(log, caps, quiet=True)
    first = None
    if rep["written"]:
        import io
        from contextlib import redirect_stdout
        buf = io.StringIO()
        with redirect_stdout(buf):
            first, counts = C.report(C.load_game_side(rep["written"][0]), run, 3)
    return rep, n_ok, first, log, caps


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--run", default=os.path.join(MAPGEN, "out", "mod_continents_std_s12345"))
    ap.add_argument("--vm", default="lua51,lua54,hks")
    a = ap.parse_args()
    ck = Check()
    td = tempfile.mkdtemp(prefix="mapdump_luatest_")
    data, meta = build_data(a.run)
    data_p, _ = build_data(a.run, perturb=2000)
    vms = a.vm.split(",")
    if "hks" in vms and not hks_available():
        print("  skip hks: luahost Havok wrapper not importable")
        vms.remove("hks")
    import collect
    for vm in vms:
        print(f"== {vm}")
        t0 = time.time()
        lines = run_vm(vm, data, "normal")
        dt = time.time() - t0
        g = [ln for ln in lines if "MAPDUMP|G" in ln]
        u = [ln for ln in lines if "MAPDUMP|U" in ln]
        ck(len(g) > W_H(meta) and len(u) > 10, f"{vm} normal: gameplay block {len(g)} lines, ui block {len(u)} lines "
           f"({dt:.1f} s incl. VM start)")
        ck(max(len(ln) - ln.find("MAPDUMP|") for ln in lines if "MAPDUMP|" in ln) <= 400 + 40,
           f"{vm} normal: longest physical line <= MAX_LINE + header")
        rep, n_ok, first, log, caps = collect_and_compare(lines, a.run, td, vm + "_normal")
        ck(n_ok == 1 and all(b["status"] == "complete" for b in rep["blocks"]),
           f"{vm} normal: collect -> 1 session, blocks {[(b['ctx'], b['status']) for b in rep['blocks']]}")
        ck(first is None, f"{vm} normal: compare_capture first diverging stage = {first!r} (expected none)")
        cap = json.load(open(os.path.join(rep["written"][0], "capture.json"), encoding="utf-8"))
        gk = cap["gameplay"]["kv"]
        ck(gk["MAPCFG.RANDOM_SEED"]["value"] == meta["map_seed"] and gk["GAMECFG.GAME_SYNC_RANDOM_SEED"]["value"] ==
           meta["game_seed"], f"{vm} normal: seeds {gk['MAPCFG.RANDOM_SEED']['value']} / "
           f"{gk['GAMECFG.GAME_SYNC_RANDOM_SEED']['value']}")
        ck(gk["MAPCFG.MAP_SIZE"]["resolved"].startswith("Maps:MAPSIZE_") and
           gk["GAMECFG.GAME_HANDICAP"]["resolved"] == "Difficulties:DIFFICULTY_PRINCE",
           f"{vm} normal: hashed config resolved ({gk['MAPCFG.MAP_SIZE']['resolved']}, "
           f"{gk['GAMECFG.GAME_HANDICAP']['resolved']})")
        ck(gk["API.GameConfiguration.GetMaxTurns"]["value"].startswith("ERR:"),
           f"{vm} normal: missing API printed as ERR and the dump went on")
        ck(gk["RNG.Game.GetRandomSeed"]["value"] == -123456789, f"{vm} normal: current game RNG seed recorded")
        errs = cap["gameplay"]["errors"]
        ck(any(e[0] == "COL_ERR" and e[1] == "coastalLand" for e in errs)
           and set(cap["gameplay"]["plots_by_column"]["coastalLand"]) == {"ERR"}
           and not any("+|P|" in ln for ln in g),
           f"{vm} normal: failing plot column reported once (COL_ERR), plot lines stay short")
        slots = cap["gameplay"]["slots"]
        s63 = [s for s in slots if s["id"] == 63][0]
        s8 = [s for s in slots if s["id"] == 8][0]
        ck(len(slots) == 64 and s63["barbarian"] == 1 and s8["civLevel"] == "CIVILIZATION_LEVEL_CITY_STATE"
           and isinstance(s8["csCategory"], str) and s8["localPlayer"] == 0,
           f"{vm} normal: 64 slot rows, barbarian 63, city-state 8 category {s8['csCategory']}")
        ui = cap["ui"]
        ck(ui is not None and ui["kv"]["UI.AppVersion"]["value"] == "1.0.12.67 (stub)" and len(ui["mods"]) == 2
           and ui["mods"][0]["title"].startswith("和而不同 v2.2 ") and len(ui["mods"][0]["title"]) == 460,
           f"{vm} normal: ui block (version, 2 mods, chunked non-ASCII title)")
        ck(ui["params"].get("Game.CITY_STATE_COUNT", {}).get("value") == len(meta["phase2"]["players"]["minor_ids"])
           and "0" in ui["player_params"], f"{vm} normal: PARAM / PPARAM records ({len(ui['params'])} params)")
        pl = json.load(open(os.path.join(rep["written"][0], "players.json"), encoding="utf-8"))
        st = meta["phase2"]["players"]
        ck(pl["ids"] == {"majors": st["major_ids"], "minors": st["minor_ids"]} and pl["barbarians"] is True,
           f"{vm} normal: players.json ids / barbarians")
        sm_path = [p for p in os.listdir(rep["written"][0]) if p.endswith(".scoutmap.json")]
        ok_sm = False
        if sm_path:
            sys.path.insert(0, os.path.join(MAPGEN, "scout"))
            try:
                import mapsource
                md = mapsource.load_json(os.path.join(rep["written"][0], sm_path[0]))
                ok_sm = md.W * md.H == W_H(meta) and len(md.players) == len(st["major_ids"]) + len(st["minor_ids"])
            except Exception as e:                                  # noqa: BLE001
                print("     scoutmap load error:", e)
        ck(ok_sm, f"{vm} normal: scoutmap.json loads with scout/mapsource.load_json")
        rep2, _ = collect.collect(log, caps, quiet=True)
        ck([s["reason"] for s in rep2["skipped"]] == ["already collected"], f"{vm} normal: second collect skips")

        # trigger (MapDump v2): load digest at script load, main gameplay dump after NewGameInitialized
        blk_when = sorted((str(b["ctx"]), str(b["when"])) for b in rep["blocks"])
        ck(blk_when == [("gameplay", "ngi+loadgameviewstatedone"), ("loaddigest", "load"),
                        ("ui", "loadscreenclose")], f"{vm} normal: blocks (ctx, when) = {blk_when}")
        lvd = cap["meta"]["load_vs_dump"]
        ck(lvd["available"] and lvd["main_digest"] and lvd["feature_checksum_equal"] and lvd["resource_checksum_equal"]
           and lvd["watched_plots_changed"] == [] and lvd["watched_at_load"] > 0,
           f"{vm} normal: load digest == main dump ({lvd.get('watched_at_load')} floodplain/swamp plots watched)")
        ck(gk["TRIGGER.NewGameInitialized"]["value"] == 1 and gk["TRIGGER.MapReadyAtLoad"]["value"] is True
           and gk["TRIGGER.LoadDigest"]["value"] == "written" and gk["PLOTPROP.IsSwamp1"]["value"] == 0
           and gk["GI.FEATURE_JNR_SWAMP"]["value"] is None and isinstance(gk["GI.FEATURE_HD_SWAMP"]["value"], int),
           f"{vm} normal: TRIGGER / probe KV records")
        ck(not any("%" in ln for ln in lines), f"{vm} normal: no raw '%' in any printed line")

        for scen, nchg in (("wetlands", 3), ("wetlands_late", 3)):
            lines_w = run_vm(vm, data, scen)
            rep, n_ok, first, _, caps_w = collect_and_compare(lines_w, a.run, td, vm + "_" + scen)
            capw = json.load(open(os.path.join(rep["written"][0], "capture.json"), encoding="utf-8"))
            lvd = capw["meta"]["load_vs_dump"]
            ch = lvd.get("watched_plots_changed") or []
            ck(n_ok == 1 and capw["meta"]["when"] == "ngi+loadgameviewstatedone" and len(ch) == nchg
               and not lvd["feature_checksum_equal"] and lvd["resource_checksum_equal"]
               and capw["gameplay"]["kv"]["PLOTPROP.IsSwamp1"]["value"] == nchg and first is not None,
               f"{vm} {scen}: dump sees the NewGameInitialized change ({len(ch)} plots changed, e.g. "
               f"{ch[:1]}), first diverging stage vs run = {first!r}")

        lines_n = run_vm(vm, data, "nongi")
        rep, n_ok, first, _, _ = collect_and_compare(lines_n, a.run, td, vm + "_nongi")
        whens = sorted(str(b["when"]) for b in rep["blocks"] if b["ctx"] == "gameplay")
        ck(n_ok == 1 and first is None and whens == ["loadgameviewstatedone"],
           f"{vm} nongi (NewGameInitialized not fired, e.g. reloaded turn-1 save): when={whens} first={first!r}")

        lines_d = run_vm(vm, data, "deferred")
        rep, n_ok, first, _, _ = collect_and_compare(lines_d, a.run, td, vm + "_deferred")
        whens = sorted(str(b["when"]) for b in rep["blocks"])
        ck(n_ok == 1 and first is None and whens == ["loadscreenclose", "ngi+loadscreenclose"],
           f"{vm} deferred: when={whens} first={first!r}")

        lines_u = run_vm(vm, data, "uionly")
        rep, n_ok, first, _, _ = collect_and_compare(lines_u, a.run, td, vm + "_uionly")
        ck(n_ok == 1 and first is None and [b["ctx"] for b in rep["blocks"]] == ["ui"],
           f"{vm} uionly: UI fallback block carries the map, first={first!r}")

        lines_l = run_vm(vm, data, "laterturn")
        ck(not any("MAPDUMP|" in ln for ln in lines_l) and any("MAPDUMP-INFO|" in ln for ln in lines_l),
           f"{vm} laterturn: no dump, info line only")

        lines_p = run_vm(vm, data_p, "normal")
        rep, n_ok, first, _, _ = collect_and_compare(lines_p, a.run, td, vm + "_perturb")
        ck(first == "relief", f"{vm} perturb: first diverging stage = {first!r} (expected relief)")

        if vm == vms[0]:
            # interleaving + noise + a corrupted duplicate of the gameplay block
            rnd = random.Random(1)
            gl = [ln for ln in lines if "MAPDUMP|G" in ln]
            ul = [ln for ln in lines if "MAPDUMP|U" in ln]
            mixed, i, j = [], 0, 0
            while i < len(gl) or j < len(ul):
                if j >= len(ul) or (i < len(gl) and rnd.random() < 0.7):
                    mixed.append(gl[i]); i += 1
                else:
                    mixed.append(ul[j]); j += 1
                if rnd.random() < 0.01:
                    mixed.append("HD_Something: unrelated line | with pipes")
            blk = gl[0].split("|")[1]
            dup = [ln.replace("|" + blk + "|", "|" + blk[:-1] + "9|") for ln in gl]
            dup[500] = dup[500].replace("|0|", "|1|", 1) if "|0|" in dup[500] else dup[500] + "x"
            rep, n_ok, first, _, _ = collect_and_compare(mixed + dup, a.run, td, "interleaved")
            st_ = sorted(b["status"] for b in rep["blocks"])
            ck(n_ok == 1 and first is None and st_ == ["complete", "complete", "corrupt"],
               f"interleaved + noise + corrupt duplicate: statuses {st_}, first={first!r}")
    print(f"test_mapdump_lua: {ck.n - ck.fail}/{ck.n} passed  (files in {td})")
    sys.exit(1 if ck.fail else 0)


def W_H(meta):
    return meta["width"] * meta["height"]


if __name__ == "__main__":
    main()
