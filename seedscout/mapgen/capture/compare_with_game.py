"""Compare an in-game capture with one of our runs.

    python compare_with_game.py <game side> <out/run_dir> [--max 10] [--json report.json]

<game side> is one of
  * a capture directory written by collect.py (or its capture.json)           -- MapDump mod, format v3
  * a Lua.log with MapDump v3 blocks (the first complete session in it is used; prefer collect.py)
  * a Lua.log with FireTuner dump_map.lua v2 lines ("MAPDUMP|P|..."; old kit)
compare_capture.py is the same with a capture directory only.

Plots are compared by TYPE NAMES (game side: the GI index->type lines of the same dump; our side: the HD
GameInfo snapshot the run used), so index-order differences between databases do not count as divergence.

Stages are checked in map-script order and the FIRST stage with any difference is reported as the
divergence point (later stages are still listed with their mismatch counts; they are usually consequences):
  0 config      RANDOM_SEED / grid size / plot count (v3 also: map script file and map size type)
  1 landwater   water vs land per plot (GeneratePlotTypes / ApplyBaseTerrain)
  2 relief      flat / hills / mountain per plot (Plot types)
  3 terrain     terrain type name
  4 continents  continent type name (StampContinents)
  5 rivers      the three river edge flags + their flow directions (AddRivers)
  6 features    feature type name, natural wonders excluded (AddFeatures, volcanoes, ice, floodplains...)
  7 cliffs      the three cliff edge flags (AddCliffs)
  8 wonders     natural wonder feature names (NaturalWonderGenerator)
  9 resources   resource type name + count (ResourceGenerator + AssignStartingPlots resource balancing)
 10 areas       area partition equality (IDs may legitimately be renumbered; compared as a partition)
 11 players     per alive-list position: player ID + civilization type (setup input; a difference here means
                the run was made with a different --players than the game -> use the capture's players.json)
 12 start_plots per player ID: start plot index (major and minor)
 13 fertility   per plot StartPositioner.GetPlotFertility(i,-1) (only if the dump could call it; compared with
                our fertility_final = the same function at the end of our GenerateMap)
 14 goodies     goody-hut improvement per plot (AddGoodies)
Caveat: the game dump shows the turn-1 state after the whole GenerateMap and any post-generation engine passes;
v3 records how many cities/units existed at dump time (a city founded before the dump changes features).
"""
import argparse
import json
import os
import sys
from collections import defaultdict

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
sys.path.insert(0, HERE)

from mapdump_format import BLK_RE  # noqa: E402

STAGES = ["config", "landwater", "relief", "terrain", "continents", "rivers", "features", "cliffs", "wonders",
          "resources", "areas", "players", "start_plots", "fertility", "goodies"]


# --------------------------------------------------------------------------- game-side loaders
def parse_log_v2(path):
    cfg, gcfg, gi, plots, cols, other = {}, {}, defaultdict(dict), {}, None, defaultdict(list)
    with open(path, encoding="utf-8", errors="replace") as f:
        for line in f:
            k = line.find("MAPDUMP|")
            if k < 0:
                continue
            p = line[k:].rstrip("\r\n").split("|")[1:]
            if len(p) > 2 and p[1].isdigit() and BLK_RE.match(p[0]):
                continue                      # v3 line
            tag = p[0]
            if tag == "MAPCFG":
                cfg[p[1]] = p[3]
            elif tag == "GAMECFG":
                gcfg[p[1]] = p[3]
            elif tag == "GI":
                gi[p[1]][int(p[2])] = p[3]
            elif tag == "PLOTCOLS":
                cols = p[1:]
            elif tag == "P":
                plots[int(p[1])] = dict(zip(cols, p[1:]))
            else:
                other[tag].append(p[1:])
    return {"cfg": cfg, "gcfg": gcfg, "gi": gi, "plots": plots, "other": other, "extra": {}}


parse_log = parse_log_v2          # old name, kept for callers


def _s(v):
    return "nil" if v is None else ("1" if v is True else ("0" if v is False else str(v)))


def from_capture(cap):
    """capture.json (collect.py) -> the structures the stage code uses."""
    g = cap["gameplay"]
    cfg, gcfg = {}, {}
    for k, e in g["kv"].items():
        if k.startswith("MAPCFG."):
            cfg[k[7:]] = _s(e["value"])
        elif k.startswith("GAMECFG."):
            gcfg[k[8:]] = _s(e["value"])
    gi = {t: {int(i): n for i, n in rows.items()} for t, rows in g["gameinfo"].items()}
    P = g["plots_by_column"]
    cols = list(P.keys())
    n = len(P["i"])
    plots = {}
    for k in range(n):
        plots[int(P["i"][k])] = {c: _s(P[c][k]) for c in cols}
    other = defaultdict(list)
    gr = g.get("grid") or {}
    other["GRID"].append([_s(gr.get("width")), _s(gr.get("height")), _s(gr.get("map_size_index")),
                          _s(gr.get("plot_count"))])
    for kind in ("MAJOR", "MINOR"):
        for r in sorted(g["players_alive"][kind], key=lambda r: r["pos"]):
            other["PLAYER"].append([kind, _s(r["pos"]), _s(r["id"]), _s(r["civ"]), _s(r["leader"]),
                                    _s(r["start_plot"])])
    other["FERT_AVAILABLE"].append(["1" if g.get("fert_available") else "0"])
    m = cap["meta"]
    cities = sum(s.get("cities") or 0 for s in g["slots"] if isinstance(s.get("cities"), int))
    extra = {"script": m.get("script"), "map_size_type": m.get("map_size_type"), "game_seed": m.get("game_seed"),
             "cities_at_dump": cities, "when": m.get("when"), "turn": m.get("turn"), "sid": m.get("sid")}
    return {"cfg": cfg, "gcfg": gcfg, "gi": gi, "plots": plots, "other": other, "extra": extra}


def load_game_side(path):
    if os.path.isdir(path):
        path = os.path.join(path, "capture.json")
    if path.lower().endswith(".json"):
        return from_capture(json.load(open(path, encoding="utf-8")))
    import mapdump_format as F
    import collect as C
    blocks = F.read_blocks(path)
    if blocks:
        import tempfile
        with tempfile.TemporaryDirectory() as td:
            report, n_ok = C.collect(path, td, force=True, quiet=True)
            if report["written"]:
                if len(report["written"]) > 1:
                    print(f"note: {len(report['written'])} sessions in the log; using {report['written'][0]}")
                return from_capture(json.load(open(os.path.join(report["written"][0], "capture.json"),
                                                   encoding="utf-8")))
    return parse_log_v2(path)


_GI = None


def _gameinfo(meta):
    """Names of the run's own indexes: the database it was made with (if still there), with the run's game modes put in
    (secret_societies adds RESOURCE_LEY_LINE, which a database of a game without the mode does not have)."""
    global _GI
    if _GI is None:
        from gameinfo import GameInfoDB
        db = meta.get("database")
        _GI = GameInfoDB(cache=db) if db and os.path.isfile(db) else GameInfoDB()
        if "game_modes" in meta:
            import env
            import gamemodes
            gamemodes.apply(_GI, meta["game_modes"], meta.get("data_profile"), env.current().get("game_dir"))
    return _GI


def ival(s):
    try:
        return int(float(s))
    except (TypeError, ValueError):
        return None


# --------------------------------------------------------------------------- comparison
def compare(game, run):
    """-> (stages list of (name, diffs), header dict)."""
    cfg, ggi, gp, other, extra = game["cfg"], game["gi"], game["plots"], game["other"], game["extra"]
    meta = json.load(open(os.path.join(run, "meta.json"), encoding="utf-8"))
    g = np.load(os.path.join(run, "grid.npz"))
    gi = _gameinfo(meta)
    W, H = meta["width"], meta["height"]
    n = W * H
    hdr = {"meta": meta, "W": W, "H": H, "notes": []}

    def oname(table, v):
        v = int(v)
        return None if v < 0 else gi.name_of(table, v)

    def gname(table, v):
        v = ival(v)
        if v is None or v < 0:
            return None
        return ggi[table].get(v, f"?{v}")

    gterr_by_name = {r["TerrainType"]: r for r in gi.rows("Terrains")}

    def relief(tname):
        r = gterr_by_name.get(tname)
        if r is None:
            return None
        return "W" if r["Water"] else ("M" if r["Mountain"] else ("H" if r["Hills"] else "F"))

    nw_names = {r["FeatureType"] for r in gi.rows("Features") if r.get("NaturalWonder")}
    stages = []

    def stage(name, ours, game_):
        diffs = [(i, ours[i], game_[i]) for i in range(n) if ours[i] != game_[i]]
        stages.append((name, diffs))

    # 0 config
    cdiff = []
    if ival(cfg.get("RANDOM_SEED")) is not None and ival(cfg["RANDOM_SEED"]) != meta["map_seed"]:
        cdiff.append(("RANDOM_SEED", meta["map_seed"], cfg["RANDOM_SEED"]))
    gw = other.get("GRID", [[None, None]])[0]
    if ival(gw[0]) != W or ival(gw[1]) != H:
        cdiff.append(("grid", f"{W}x{H}", f"{gw[0]}x{gw[1]}"))
    if len(gp) != n:
        cdiff.append(("plot count", n, len(gp)))
    # advanced-setup map options: the values the run used (meta map_cfg) must be the game's (MAPCFG.<id>)
    for k in ("world_age", "temperature", "rainfall", "sea_level", "resources", "start"):
        gv = ival(cfg.get(k)) if cfg.get(k) not in (None, "nil") else None
        ov = (meta.get("map_cfg") or {}).get(k)
        if gv is not None and ov is not None and int(ov) != gv:
            cdiff.append(("map option " + k, ov, gv))
    if extra.get("script"):
        ours_s = os.path.basename(str(meta.get("script", "")).split(":")[-1]).lower()
        game_s = os.path.basename(str(extra["script"]).replace("\\", "/")).lower()
        if ours_s != game_s:
            cdiff.append(("map script", meta.get("script"), extra["script"]))
    if extra.get("map_size_type"):
        try:
            ours_t = gi.name_of("Maps", meta["map_size_index"])
        except Exception:                                    # noqa: BLE001
            ours_t = None
        if ours_t and ours_t != extra["map_size_type"]:
            cdiff.append(("map size", ours_t, extra["map_size_type"]))
    if extra.get("game_seed") is not None and meta.get("game_seed") != extra["game_seed"]:
        hdr["notes"].append(f"game seed differs (ours {meta.get('game_seed')}, game {extra['game_seed']}); "
                            f"only matters if the script draws from the game RNG")
    if extra.get("cities_at_dump"):
        hdr["notes"].append(f"{extra['cities_at_dump']} cities existed when the game was dumped "
                            f"(founding a city removes some features)")
    stages.append(("config", cdiff))
    if cdiff and any(d[0] in ("grid", "plot count") for d in cdiff):
        hdr["fatal"] = cdiff
        return stages, hdr

    o_t = [oname("Terrains", g["terrain"][i]) for i in range(n)]
    g_t = [gname("Terrains", gp[i]["terrain"]) for i in range(n)]
    stage("landwater", [relief(x) == "W" for x in o_t], [relief(x) == "W" for x in g_t])
    stage("relief", [relief(x) for x in o_t], [relief(x) for x in g_t])
    stage("terrain", o_t, g_t)
    stage("continents", [oname("Continents", g["continent"][i]) for i in range(n)],
          [gname("Continents", gp[i]["continent"]) for i in range(n)])
    stage("rivers",
          [(bool(g["river_w"][i]), bool(g["river_nw"][i]), bool(g["river_ne"][i]),
            int(g["river_w_flow"][i]) if g["river_w"][i] else -1,
            int(g["river_nw_flow"][i]) if g["river_nw"][i] else -1,
            int(g["river_ne_flow"][i]) if g["river_ne"][i] else -1) for i in range(n)],
          [(ival(gp[i]["wRiver"]) == 1, ival(gp[i]["nwRiver"]) == 1, ival(gp[i]["neRiver"]) == 1,
            ival(gp[i]["eFlow"]) if ival(gp[i]["wRiver"]) == 1 else -1,
            ival(gp[i]["seFlow"]) if ival(gp[i]["nwRiver"]) == 1 else -1,
            ival(gp[i]["swFlow"]) if ival(gp[i]["neRiver"]) == 1 else -1) for i in range(n)])
    o_f = [oname("Features", g["feature"][i]) for i in range(n)]
    g_f = [gname("Features", gp[i]["feature"]) for i in range(n)]
    stage("features", [None if x in nw_names else x for x in o_f], [None if x in nw_names else x for x in g_f])
    stage("cliffs", [(bool(g["cliff_w"][i]), bool(g["cliff_nw"][i]), bool(g["cliff_ne"][i])) for i in range(n)],
          [(ival(gp[i]["wCliff"]) == 1, ival(gp[i]["nwCliff"]) == 1, ival(gp[i]["neCliff"]) == 1) for i in range(n)])
    stage("wonders", [x if x in nw_names else None for x in o_f], [x if x in nw_names else None for x in g_f])
    stage("resources", [(oname("Resources", g["resource"][i]), int(g["resource_count"][i]) if g["resource"][i] >= 0 else 0)
                        for i in range(n)],
          [(gname("Resources", gp[i]["resource"]), ival(gp[i]["rescount"]) if gname("Resources", gp[i]["resource"]) else 0)
           for i in range(n)])

    # areas as partitions: map each our-area to the set of game-areas it overlaps and vice versa
    oa = [int(g["area"][i]) for i in range(n)]
    ga = [ival(gp[i]["areaid"]) for i in range(n)]
    o2g, g2o = defaultdict(set), defaultdict(set)
    for i in range(n):
        o2g[oa[i]].add(ga[i])
        g2o[ga[i]].add(oa[i])
    adiff = [(i, oa[i], ga[i]) for i in range(n) if len(o2g[oa[i]]) > 1 or len(g2o[ga[i]]) > 1]
    stages.append(("areas", adiff))

    # 11 players / 12 start plots (PLAYER lines: kind, position, id, civ, leader, start plot)
    ph = meta.get("phase2") or {}
    ours_pl = {}
    for sp_ in ph.get("start_plots", []):
        ours_pl[sp_["player"]] = (sp_["civ"], sp_["plot"])
    setup = (ph.get("players") or {})
    o_lists = {"MAJOR": setup.get("major_ids", []), "MINOR": setup.get("minor_ids", [])}
    o_players = (setup.get("players") or {})
    pdiff, sdiff = [], []
    g_lists = {"MAJOR": [], "MINOR": []}
    for row in other.get("PLAYER", []):
        kind, pos, pid, civ, leader, splot = row[:6]
        g_lists[kind].append((ival(pid), civ, ival(splot)))
    if not (g_lists["MAJOR"] or g_lists["MINOR"]):
        pdiff.append(("no MAPDUMP PLAYER lines (dump v1?)", None, None))
    for kind in ("MAJOR", "MINOR"):
        gl, ol = g_lists[kind], o_lists[kind]
        for k in range(max(len(gl), len(ol))):
            g_ = gl[k] if k < len(gl) else (None, None, None)
            oid = ol[k] if k < len(ol) else None
            ociv = (o_players.get(str(oid)) or {}).get("civ") if oid is not None else None
            if (oid, ociv) != (g_[0], g_[1]):
                pdiff.append((f"{kind}[{k + 1}]", (oid, ociv), (g_[0], g_[1])))
            if g_[0] is not None:
                op = ours_pl.get(g_[0], (None, -1))[1]
                if op != g_[2]:
                    sdiff.append((f"{kind} player {g_[0]}", op,
                                  g_[2] if g_[2] is None or g_[2] < 0 else f"{g_[2]} (x={g_[2] % W}, y={g_[2] // W})"))
    stages.append(("players", pdiff))
    stages.append(("start_plots", sdiff))
    fav = other.get("FERT_AVAILABLE", [["0"]])[0][0]
    try:
        sp_npz = np.load(os.path.join(run, "startpos.npz"))
        o_fert = sp_npz["fertility_final"]
    except (FileNotFoundError, KeyError):
        o_fert = None
    if fav == "1" and o_fert is not None and "fert" in next(iter(gp.values())):
        stage("fertility", [int(o_fert[i]) if o_fert[i] >= 0 else None for i in range(n)],
              [ival(gp[i]["fert"]) if int(o_fert[i]) >= 0 else None for i in range(n)])
    else:
        stages.append(("fertility", [("not compared", f"FERT_AVAILABLE={fav}",
                                      "startpos.npz missing" if o_fert is None else "")]))
    goody = {r["ImprovementType"] for r in gi.rows("Improvements") if r.get("Goody")}
    o_imp = [oname("Improvements", g["improvement"][i]) for i in range(n)]
    g_imp = [gname("Improvements", gp[i]["improvement"]) for i in range(n)]
    stage("goodies", [x if x in goody else None for x in o_imp], [x if x in goody else None for x in g_imp])
    return stages, hdr


def first_diverging(stages):
    for s, d in stages:
        if d and not (s == "fertility" and d and d[0][0] == "not compared"):
            return s
    return None


def report(game, run, maxn=10, out=print):
    stages, hdr = compare(game, run)
    meta, W = hdr["meta"], hdr["W"]
    first = first_diverging(stages)
    out(f"run: {run}  ({meta['script']}, {W}x{hdr['H']}, map seed {meta['map_seed']}, db {meta['database']})")
    out(f"game: RANDOM_SEED={game['cfg'].get('RANDOM_SEED')} GAME_SYNC_RANDOM_SEED={game['gcfg'].get('GAME_SYNC_RANDOM_SEED')}"
        + (f"  script={game['extra'].get('script')} size={game['extra'].get('map_size_type')}"
           if game["extra"] else ""))
    if hdr.get("fatal"):
        out(f"config mismatch, cannot compare plots: {hdr['fatal']}")
    for note in hdr["notes"]:
        out("note: " + note)
    out("FIRST DIVERGING STAGE: " + (first or "none (all compared stages identical)"))
    for s, d in stages:
        if s == "fertility" and d and d[0][0] == "not compared":
            out(f"  {s:11s} not compared ({d[0][1]} {d[0][2]})".rstrip())
            continue
        out(f"  {s:11s} {'OK' if not d else str(len(d)) + ' differences'}")
        for x in d[:maxn]:
            if isinstance(x[0], int):
                i = x[0]
                out(f"      plot {i} (x={i % W}, y={i // W}): ours={x[1]!r} game={x[2]!r}")
            else:
                out(f"      {x}")
    return first, {s: len(d) for s, d in stages}


def main(argv=None, require_capture=False):
    ap = argparse.ArgumentParser()
    ap.add_argument("game", help="capture dir / capture.json / Lua.log")
    ap.add_argument("run")
    ap.add_argument("--max", type=int, default=10)
    ap.add_argument("--json", help="write {first, counts} here")
    a = ap.parse_args(argv)
    if require_capture and not (os.path.isdir(a.game) or a.game.lower().endswith(".json")):
        sys.exit("compare_capture.py expects a capture directory written by collect.py")
    game = load_game_side(a.game)
    if not game["plots"]:
        sys.exit("no plot data found in " + a.game)
    first, counts = report(game, a.run, a.max)
    if a.json:
        with open(a.json, "w", encoding="utf-8") as f:
            json.dump({"first": first, "counts": counts, "game": a.game, "run": a.run}, f, indent=1)
    return first


if __name__ == "__main__":
    main()
