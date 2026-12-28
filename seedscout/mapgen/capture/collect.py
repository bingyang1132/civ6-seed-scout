"""Collect MapDump (v3) captures from Civ VI's Lua.log.

    python mapgen\\capture\\collect.py [Lua.log] [--out DIR] [--force] [--quiet]

Default log: %LOCALAPPDATA%\\Firaxis Games\\Sid Meier's Civilization VI\\Logs\\Lua.log (the game rewrites it at every
launch: run this before relaunching the game).  Default output: mapgen\\capture\\captures\\.

Every block (gameplay "G...", UI "U..." and load digest "L...") is checked (sequence numbers, END line count, Adler-32 checksum).
Complete blocks are grouped by session id (map seed + game seed) and written to
    captures\\<script>_<size>_m<mapseed>_g<gameseed>[_gm-<modes>]\\
        raw.log         the physical MAPDUMP lines of the chosen blocks
        capture.json    parsed data (gameplay block: map, players, config; ui block: mods, version, parameters)
        players.json    input for  session.py --players
        session_cmd.txt the matching session.py command line
        summary.txt     human-readable summary
        <name>.scoutmap.json  map in the scout tool's format (mapgen/scout/mapsource.py)
        logs\\          (only when reading the live Lua.log) GameCoreAppConfig.log, RandCalls.csv, GameCore.log,
                        net_message_debug.log, Modding.log, Lua.log, and for the newest session the turn-1 autosave
The "_gm-<modes>" suffix (e.g. "_gm-apoc") is added only for a vanilla game (HD not enabled) with game modes on, so
games with the same seeds but different modes get their own folders; meta.game_modes lists the map-affecting modes
(mapgen/gamemodes.py keys; session_cmd.txt passes them as --game-modes), meta.game_modes_all every enabled mode.
meta.load_vs_dump in capture.json: what changed between the load-time digest and the main gameplay dump.
A session that is already collected (same block ids, or a complete earlier load of the same game) is skipped.
Exit code: 0 if at least one complete session was found or everything was already collected, 1 otherwise.
"""
import argparse
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import mapdump_format as F  # noqa: E402

DEFAULT_LOG = os.path.join(os.environ.get("LOCALAPPDATA", ""), "Firaxis Games", "Sid Meier's Civilization VI", "Logs",
                           "Lua.log")
DEFAULT_OUT = os.path.join(HERE, "captures")
def _documents():
    try:
        import ctypes
        buf = ctypes.create_unicode_buffer(260)
        if ctypes.windll.shell32.SHGetFolderPathW(None, 5, None, 0, buf) == 0:      # CSIDL_PERSONAL
            return buf.value
    except (AttributeError, OSError):
        pass
    return os.path.join(os.path.expanduser("~"), "Documents")


HD_MAPS = os.path.join(_documents(), "My Games", "Sid Meier's Civilization VI", "Mods", "Civ6HarmonyInDiversity",
                       "Maps")


def plots_to_columns(cols, rows):
    out = {c: [] for c in cols}
    for r in rows:
        for c, v in zip(cols, r):
            out[c].append(F.conv(v))
    return out


def kv(block, name):
    if block is None:
        return None
    e = block["kv"].get(name)
    return e["value"] if e else None


def build_players(g):
    """session.py --players spec from the gameplay block (alive-list order)."""
    maj = sorted(g["players_alive"]["MAJOR"], key=lambda r: r["pos"])
    mnr = sorted(g["players_alive"]["MINOR"], key=lambda r: r["pos"])
    ever = kv(g, "LIST.WasEverAliveIDs")
    ever_ids = []
    if isinstance(ever, str) and ever.startswith("["):
        ever_ids = [F.ival(x) for x in ever.strip("[]").split(",") if x]
    barb = 63 in ever_ids or any(s.get("barbarian") == 1 and s.get("everAlive") == 1 for s in g["slots"])
    return {
        "majors": [{"civ": r["civ"], "leader": r["leader"]} for r in maj],
        "minors": [{"civ": r["civ"], "leader": r["leader"]} for r in mnr],
        "ids": {"majors": [r["id"] for r in maj], "minors": [r["id"] for r in mnr]},
        "barbarians": bool(barb),
    }


def derive(g):
    """natural wonders, goody huts, start plots from the plot table."""
    cols = g["plot_columns"]
    P = g["plots_by_column"]
    n = len(P.get("i", []))
    gi = g["gameinfo"]
    W = (g.get("grid") or {}).get("width") or 1
    out = {"natural_wonders": {}, "goody_huts": [], "start_plots": [], "plot_count": n}
    feat = gi.get("Features", {})
    imp = gi.get("Improvements", {})
    for k in range(n):
        i = P["i"][k]
        if "naturalWonder" in cols and P["naturalWonder"][k] == 1:
            name = feat.get(P["feature"][k], f"?{P['feature'][k]}")
            out["natural_wonders"].setdefault(name, []).append(i)
        iv = P["improvement"][k]
        if isinstance(iv, int) and iv >= 0 and "GOODY" in str(imp.get(iv, "")):
            out["goody_huts"].append({"plot": i, "x": i % W, "y": i // W, "improvement": imp.get(iv)})
    for s in g["slots"]:
        if isinstance(s.get("startPlot"), int) and s["startPlot"] >= 0:
            out["start_plots"].append({"player": s.get("id"), "civ": s.get("civ"), "leader": s.get("leader"),
                                       "major": s.get("major"), "plot": s["startPlot"], "x": s.get("startX"),
                                       "y": s.get("startY")})
    return out


def scoutmap(cap, players):
    """scout map JSON (mapgen/scout/mapsource.py docstring) from a capture."""
    g = cap["gameplay"]
    gi = g["gameinfo"]
    P = g["plots_by_column"]
    gr = g.get("grid") or {}
    W, H = gr.get("width"), gr.get("height")
    n = len(P.get("i", []))
    order = sorted(range(n), key=lambda k: P["i"][k])

    def names(col, table):
        t = gi.get(table, {})
        out = []
        for k in order:
            v = P[col][k]
            out.append(t.get(v, f"?{v}") if isinstance(v, int) and v >= 0 else None)
        return out

    def flags(col):
        return [int(P[col][k] == 1) for k in order]

    pl = []
    for s in g["slots"]:
        if s.get("alive") == 1 and isinstance(s.get("civ"), str) and s.get("civLevel") != "CIVILIZATION_LEVEL_TRIBE":
            sp = s.get("startPlot")
            pl.append({"player": s.get("id"), "civ": s.get("civ"), "leader": s.get("leader"),
                       "major": s.get("major") == 1, "plot": sp if isinstance(sp, int) else -1})
    m = cap["meta"]
    human = kv(g, "API.Game.GetLocalPlayer")
    d = {"W": W, "H": H, "wrap_x": bool(gr.get("wrap_x", 1)),
         "terrain": names("terrain", "Terrains"), "feature": names("feature", "Features"),
         "resource": names("resource", "Resources"),
         "resource_count": [P["rescount"][k] if isinstance(P["rescount"][k], int) and P["resource"][k] >= 0 else 0
                            for k in order],
         "continent": names("continent", "Continents"), "improvement": names("improvement", "Improvements"),
         "river_w": flags("wRiver"), "river_nw": flags("nwRiver"), "river_ne": flags("neRiver"),
         "cliff_w": flags("wCliff"), "cliff_nw": flags("nwCliff"), "cliff_ne": flags("neCliff"),
         "players": pl,
         "info": {"map_seed": m["map_seed"], "game_seed": m["game_seed"], "script": m["script"],
                  "map_size": m["map_size_type"], "ruleset": kv(g, "GAMECFG.RULESET"), "database": None,
                  "source": m.get("log"), "kind": "capture", "sid": m["sid"]}}
    if isinstance(human, int) and human >= 0:
        d["human_player"] = human
    return d


LOG_DIR = os.path.dirname(DEFAULT_LOG)
SIDE_LOGS = ["GameCoreAppConfig.log", "RandCalls.csv", "GameCore.log", "net_message_debug.log", "Modding.log"]
AUTOSAVE = os.path.join(_documents(), "My Games", "Sid Meier's Civilization VI", "Saves", "Single", "auto",
                        "AutoSave_0001.Civ6Save")


def copy_side_files(log, dst, latest):
    """copy the other logs of the same game launch (and, for the newest session in the log, the turn-1
    autosave) into dst\\logs.  Only when the Lua.log is the live one in the game's Logs folder."""
    import shutil
    src_dir = os.path.dirname(os.path.abspath(log))
    if os.path.normcase(src_dir) != os.path.normcase(os.path.abspath(LOG_DIR)):
        return []
    out = os.path.join(dst, "logs")
    os.makedirs(out, exist_ok=True)
    done = []
    for name in SIDE_LOGS + ["Lua.log"]:
        p = os.path.join(src_dir, name)
        if os.path.isfile(p):
            shutil.copy2(p, os.path.join(out, name))
            done.append(name)
    if latest and os.path.isfile(AUTOSAVE):
        shutil.copy2(AUTOSAVE, os.path.join(out, os.path.basename(AUTOSAVE)))
        done.append(os.path.basename(AUTOSAVE))
    with open(os.path.join(out, "README.txt"), "w", encoding="utf-8") as f:
        f.write("Copied by collect.py from the game's Logs folder. These logs cover the whole game launch (all games\n"
                "started in it). The autosave is copied only for the newest session in the Lua.log and is the\n"
                "turn-1 autosave of the LAST game started before collect.py ran.\n")
    return done


HID_GUID = "521b8777-0977-4859-a5ee-3e411a732e5c"


def hid_enabled(*blocks):
    """True / False when a dump block lists the game's mods (MapDump "enabled_mods" = GameConfiguration.GetEnabledMods,
    "{Id=<guid>,...}" items; "mods" = Modding.GetActiveMods, {'id': <guid>, ...}), None when no block has a list.
    HID in either list counts as enabled."""
    seen = False
    for b in blocks:
        for key in ("enabled_mods", "mods"):
            mods = (b or {}).get(key) or []
            if mods:
                seen = True
                if any(HID_GUID in str(m).lower() for m in mods):
                    return True
    return False if seen else None


def script_spec(script, hid_on=None):
    """session.py script spec of the game's MAP_SCRIPT: MOD:<file> when Harmony in Diversity was enabled in that
    game (hid_on True, or unknown = the old behaviour) and its Maps folder has the file; MOD:<file> as well when HID
    was enabled and the file is one of the game's own scripts (Fractal.lua, ...): HID's Maps/Utility files replace
    its includes in the game (session.find_script); else XP2:<file> (the game's own Gathering Storm script;
    session.find_script also looks in the other DLC packs' Maps folders)."""
    if not script:
        return None
    base = os.path.basename(str(script).replace("\\", "/"))
    if hid_on is False:
        return "XP2:" + base
    hd = HD_MAPS
    try:
        import env as _env
        hd = os.path.join(_env.current().hid_dir() or "", "Maps") if _env.current().hid_dir() else HD_MAPS
    except Exception:  # noqa: BLE001
        pass
    if os.path.exists(os.path.join(hd, base)) or hid_on is True:
        return "MOD:" + base
    return "XP2:" + base


def choose(cands):
    """prefer complete blocks; among those the one with the fewest cities (earliest state), then the first."""
    def cities(b):
        return sum((s.get("cities") or 0) for s in b["parsed"]["slots"] if isinstance(s.get("cities"), int))
    cands = [c for c in cands if c["status"] == "complete"]
    if not cands:
        return None
    return sorted(cands, key=lambda c: (cities(c), c["order"]))[0]


def _digest(parsed):
    """DIGEST / WATCH records of a block (MapDump mod version >= 2) -> dict or None."""
    o = (parsed or {}).get("other") or {}
    if not o.get("DIGEST"):
        return None
    d = o["DIGEST"][0]
    watch = {}
    for rec in o.get("WATCH") or []:
        for it in (rec[0] if rec else "").split(","):
            if it:
                i, f, rc = (int(x) for x in it.split("."))
                watch[i] = (f, rc)
    return {"plots": int(d[0]), "feature_adler": int(d[1]), "resource_adler": int(d[2]), "watched": int(d[3]),
            "watch": watch}


def load_vs_dump(load_blk, main_parsed):
    """What changed between the load-time digest and the main gameplay dump (NewGameInitialized handlers)."""
    a = _digest(load_blk["parsed"]) if load_blk else None
    b = _digest(main_parsed)
    if a is None:
        return {"available": False, "reason": "no complete loaddigest block (MapDump < v2, or map not ready at load)"}
    out = {"available": True, "load_block": load_blk["blk"], "watched_at_load": a["watched"]}
    if b is None:
        cols = main_parsed.get("plots_by_column") or {}
        f, rc = cols.get("feature"), cols.get("rescount")
        b = {"watch": {i: (f[i], rc[i]) for i in a["watch"]}} if f and rc else None
        out["main_digest"] = False
    else:
        out["main_digest"] = True
        out["feature_checksum_equal"] = a["feature_adler"] == b["feature_adler"]
        out["resource_checksum_equal"] = a["resource_adler"] == b["resource_adler"]
        out["watched_at_dump"] = b["watched"]
    if b is not None:
        ch = []
        for i in sorted(set(a["watch"]) | set(b["watch"])):
            x, y = a["watch"].get(i), b["watch"].get(i)
            if x != y:
                ch.append([i, list(x) if x else None, list(y) if y else None])
        out["watched_plots_changed"] = ch
    return out


def collect(log, out_dir, force=False, quiet=False, copy_logs=True, accept_corrupt=False):
    blocks = F.read_blocks(log)
    report = {"blocks": [], "sessions": [], "written": [], "skipped": []}
    infos = []
    for order, (blk, lines) in enumerate(blocks.items()):
        status, problems, records = F.validate(lines)
        if accept_corrupt and status == "corrupt":
            status = "complete"          # salvage: checksum / sequence problems are reported but accepted
        parsed = F.parse_block(records)
        h = parsed["header"] or {}
        info = {"blk": blk, "order": order, "status": status, "problems": problems, "lines": len(lines),
                "ctx": h.get("ctx"), "sid": h.get("sid"), "when": h.get("when"), "turn": h.get("turn"),
                "parsed": parsed, "raw": [t for _, t, _ in lines]}
        infos.append(info)
        report["blocks"].append({k: info[k] for k in ("blk", "status", "problems", "lines", "ctx", "sid", "when")})
        if not quiet:
            print(f"block {blk}: {info['ctx']} {info['sid']} {status} ({len(lines)} lines)"
                  + ("" if not problems else "  " + "; ".join(problems[:3])))
    by_sid = {}
    for info in infos:
        if info["sid"]:
            by_sid.setdefault(info["sid"], []).append(info)
    n_ok = 0
    for sid, cands in by_sid.items():
        g = choose([c for c in cands if c["ctx"] == "gameplay"])
        u = choose([c for c in cands if c["ctx"] == "ui"])
        ld = choose([c for c in cands if c["ctx"] == "loaddigest"])
        mapsrc = g
        if mapsrc is None and u is not None and u["parsed"]["plots"]:
            mapsrc = u                                     # UI fallback dump carries the map
        if mapsrc is None:
            report["skipped"].append({"sid": sid, "reason": "no complete block with map data"})
            if not quiet:
                print(f"session {sid}: no complete block with map data -> not collected")
            continue
        n_ok += 1
        gp = mapsrc["parsed"]
        gp["plots_by_column"] = plots_to_columns(gp["plot_columns"], gp["plots"])
        del gp["plots"]
        hdr = gp["header"]
        script = kv(gp, "MAPCFG.MAP_SCRIPT") or kv(u["parsed"] if u else None, "UICFG.MAP_SCRIPT")
        sname = os.path.splitext(os.path.basename(str(script or "unknown").replace("\\", "/")))[0]
        size = str((gp.get("grid") or {}).get("map_size_type") or "unknown").replace("MAPSIZE_", "").lower()
        name = f"{sname}_{size}_m{hdr['map_seed']}_g{hdr['game_seed']}"
        hid_on = hid_enabled(gp, u["parsed"] if u else None)
        gm_map, gm_all, gm_other = game_modes_of(gp, u["parsed"] if u else None)
        if not hid_on and gm_all:        # vanilla game with modes: own folder (same seeds, other modes = other map)
            name += "_gm-" + "-".join(GAME_MODE_SHORT[k] for k in gm_all)
        dst = os.path.join(out_dir, name)
        used = [b for b in (mapsrc, u, ld) if b is not None]
        used_ids = sorted({b["blk"] for b in used})
        cap_path = os.path.join(dst, "capture.json")
        if os.path.exists(cap_path) and not force:
            try:
                old = json.load(open(cap_path, encoding="utf-8"))
                old_ids = set(old["meta"]["blocks_used"])
                old_has_ui = old.get("ui") is not None
            except (OSError, ValueError, KeyError):
                old_ids, old_has_ui = set(), False
            if set(used_ids) <= old_ids or (old_ids and (old_has_ui or u is None)):
                report["skipped"].append({"sid": sid, "dir": dst, "reason": "already collected"})
                if not quiet:
                    print(f"session {sid}: already collected in {dst}")
                continue
        os.makedirs(dst, exist_ok=True)
        players = build_players(gp)
        players["source"] = f"{os.path.abspath(log) if isinstance(log, str) else 'lines'} blocks {used_ids}"
        derived = derive(gp)
        meta = {"sid": sid, "name": name, "map_seed": hdr["map_seed"], "game_seed": hdr["game_seed"],
                "script": script, "script_spec": script_spec(script, hid_on),
                "map_size_type": (gp.get("grid") or {}).get("map_size_type"), "grid": gp.get("grid"),
                "turn": hdr.get("turn"), "start_turn": hdr.get("start_turn"), "when": hdr.get("when"),
                "map_source_ctx": mapsrc["ctx"], "blocks_used": used_ids,
                "blocks_seen": [{k: c[k] for k in ("blk", "ctx", "status", "lines", "when")} for c in cands],
                "log": os.path.abspath(log) if isinstance(log, str) else None,
                "load_vs_dump": load_vs_dump(ld, gp)}
        cap = {"format": "v3", "meta": meta, "gameplay": gp, "ui": u["parsed"] if u else None, "derived": derived}
        with open(cap_path, "w", encoding="utf-8") as f:
            json.dump(cap, f, indent=None, separators=(",", ":"), default=str)
        with open(os.path.join(dst, "players.json"), "w", encoding="utf-8") as f:
            json.dump(players, f, indent=1)
        with open(os.path.join(dst, "raw.log"), "w", encoding="utf-8", newline="\n") as f:
            for b in used:
                f.write("\n".join(b["raw"]) + "\n")
        # advanced-setup map options the game used (MapDump MAPCFG.<id>); only non-default values are passed, so the
        # command of an all-default capture is unchanged
        mo = map_options_of(gp)
        meta["map_options"] = mo
        # game modes: only the map-affecting ones of a vanilla game go on the command line (HD supports none; its
        # own modes such as GAMEMODE_MILITARY are recorded in game_modes_other), so commands without them are unchanged
        meta["game_modes"] = gm_map if not hid_on else []
        meta["game_modes_all"] = gm_all
        meta["game_modes_other"] = gm_other
        cmd = (f"python session.py --script {meta['script_spec']} --size {meta['map_size_type']} "
               f"--seed {meta['map_seed']} --game-seed {meta['game_seed']} --players {os.path.join(dst, 'players.json')} "
               + (f"--map-options {format_map_options(mo)} " if mo else "")
               + (f"--game-modes {','.join(meta['game_modes'])} " if meta["game_modes"] else "") +
               f"--out out\\cap_{name}")
        with open(os.path.join(dst, "session_cmd.txt"), "w", encoding="utf-8") as f:
            f.write(cmd + "\n")
        with open(os.path.join(dst, "summary.txt"), "w", encoding="utf-8") as f:
            f.write(summary_text(cap, players))
        with open(os.path.join(dst, name + ".scoutmap.json"), "w", encoding="utf-8") as f:
            json.dump(scoutmap(cap, players), f, ensure_ascii=False)
        if copy_logs:
            latest = max(c["order"] for c in used) == max(i["order"] for i in infos)
            copied = copy_side_files(log, dst, latest) if isinstance(log, str) else []
            if copied and not quiet:
                print("   copied: " + ", ".join(copied))
        report["written"].append(dst)
        if not quiet:
            print(f"session {sid}: written {dst}")
            print("   " + cmd)
    report["sessions"] = list(by_sid)
    return report, n_ok


def _lvd_text(v):
    if not v or not v.get("available"):
        return "n/a" + (f" ({v.get('reason')})" if v else "")
    ch = v.get("watched_plots_changed")
    t = f"{len(ch) if ch is not None else '?'} floodplain/swamp plots changed"
    if v.get("main_digest"):
        t += (f", feature checksum {'equal' if v['feature_checksum_equal'] else 'DIFFERENT'}, resource checksum "
              f"{'equal' if v['resource_checksum_equal'] else 'DIFFERENT'}")
    return t


# MapConfiguration ids MapDump records (MAPCFG.<id>) that are advanced-setup map options, with the single-player
# default every script uses (mapgen/mapopts.py STANDARD_KEYS / STANDARD_DEFAULT; kept here so collect.py stays
# standalone)
MAP_OPTION_KEYS = ("world_age", "temperature", "rainfall", "sea_level", "resources", "start")
MAP_OPTION_DEFAULT = 2


def map_options_of(gp):
    """{id: value} of the captured map options that differ from the default (numbers only)."""
    out = {}
    for k in MAP_OPTION_KEYS:
        e = (gp.get("kv") or {}).get("MAPCFG." + k) or {}
        v = e.get("value")
        if isinstance(v, (int, float)) and not isinstance(v, bool) and float(v).is_integer() and int(v) != MAP_OPTION_DEFAULT:
            out[k] = int(v)
    return out


# Game modes (config id, mapgen/gamemodes.py key, changes the map, short folder tag), registry order; kept here so
# collect.py stays standalone (tests/test_gamemodes.py checks it against the registry)
GAME_MODES = (("GAMEMODE_APOCALYPSE", "apocalypse", True, "apoc"),
              ("GAMEMODE_SECRETSOCIETIES", "secret_societies", True, "ss"),
              ("GAMEMODE_MONOPOLIES", "monopolies", False, "mono"),
              ("GAMEMODE_HEROES", "heroes", False, "hero"),
              ("GAMEMODE_BARBARIAN_CLANS", "barbarian_clans", False, "clans"),
              ("GAMEMODE_DRAMATICAGES", "dramatic_ages", False, "ages"),
              ("GAMEMODE_TOWERDEFENSE", "zombies", False, "zomb"),
              ("GAMEMODE_TREE_RANDOMIZER", "tech_civic_shuffle", False, "shuf"))
GAME_MODE_SHORT = {k: t for _, k, _, t in GAME_MODES}


def game_modes_of(gp, ui):
    """-> (map-affecting mode keys, all known enabled mode keys, other enabled GAMEMODE_ ids), from the UI block's
    game parameters ("Game.GAMEMODE_X": true) or, without a UI block, the gameplay block's
    GAMECFG.GAMEMODES_ENABLED_NAMES (LOC_GAMEMODE_X_NAME keys)."""
    on = set()
    params = (ui or {}).get("params") or {}
    if any(str(k).startswith("Game.GAMEMODE_") for k in params):
        for k, e in params.items():
            if str(k).startswith("Game.GAMEMODE_") and isinstance(e, dict) and e.get("value") is True:
                on.add(str(k)[5:])
    else:
        e = (gp.get("kv") or {}).get("GAMECFG.GAMEMODES_ENABLED_NAMES") or {}
        try:
            names = json.loads(e["value"]) if isinstance(e.get("value"), str) else []
        except ValueError:
            names = []
        for d in names if isinstance(names, list) else []:
            for tag in (d if isinstance(d, dict) else {}):
                if str(tag).startswith("LOC_GAMEMODE_") and str(tag).endswith("_NAME"):
                    on.add(str(tag)[4:-5])
    known = [(cid, k, aff) for cid, k, aff, _ in GAME_MODES if cid in on]
    return ([k for _, k, aff in known if aff], [k for _, k, _ in known],
            sorted(on - {cid for cid, _, _ in known}))


def format_map_options(mo):
    return ",".join("%s=%d" % (k, mo[k]) for k in sorted(mo))


def summary_text(cap, players):
    m, g, u, d = cap["meta"], cap["gameplay"], cap["ui"], cap["derived"]
    L = [f"session {m['sid']}  script {m['script']}  size {m['map_size_type']}  grid {m['grid']}",
         f"map seed {m['map_seed']}  game seed {m['game_seed']}  turn {m['turn']} (start {m['start_turn']})  "
         f"dumped at {m['when']} from {m['map_source_ctx']}",
         f"blocks used {m['blocks_used']}  seen {[(b['blk'], b['ctx'], b['status']) for b in m['blocks_seen']]}",
         "map options (non-default): " + (format_map_options(m["map_options"]) if m.get("map_options") else "none"),
         "game modes: " + (", ".join(m.get("game_modes_all") or []) or "none")
         + (f" (map-affecting, passed to session.py: {', '.join(m['game_modes'])})" if m.get("game_modes") else "")
         + (f"; other: {', '.join(m['game_modes_other'])}" if m.get("game_modes_other") else ""),
         "load digest vs dump: " + _lvd_text(m.get("load_vs_dump")),
         f"majors {len(players['majors'])}  minors {len(players['minors'])}  barbarians {players['barbarians']}",
         f"fertility available: {g.get('fert_available')}   natural wonders: {len(d['natural_wonders'])}   "
         f"goody huts: {len(d['goody_huts'])}", "", "slots:"]
    for s in g["slots"]:
        if s.get("everAlive") == 1 or s.get("alive") == 1:
            L.append(f"  {s.get('id'):>2} {s.get('civ')} / {s.get('leader')} level={s.get('civLevel')} "
                     f"human={s.get('human')} team={s.get('team')} start=({s.get('startX')},{s.get('startY')}) "
                     f"cs={s.get('csCategory')}")
    L.append("")
    L.append("config:")
    for k, e in sorted(g["kv"].items()):
        L.append(f"  {k} = {e['value']!r}" + (f"  ({e['resolved']})" if e.get("resolved") else ""))
    if u:
        L.append("")
        L.append(f"version: {(u['kv'].get('UI.AppVersion') or {}).get('value')}")
        L.append("mods:")
        for mod in u["mods"]:
            L.append(f"  {mod['id']}  {mod['title']}")
    if g["errors"]:
        L.append("")
        L.append("errors reported by the dump:")
        for e in g["errors"]:
            L.append("  " + " | ".join(str(x) for x in e))
    return "\n".join(L) + "\n"


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("log", nargs="?", default=DEFAULT_LOG)
    ap.add_argument("--out", default=DEFAULT_OUT)
    ap.add_argument("--force", action="store_true", help="rewrite sessions that are already collected")
    ap.add_argument("--quiet", action="store_true")
    ap.add_argument("--accept-corrupt", action="store_true",
                    help="salvage blocks whose checksum / sequence check fails (problems are still printed)")
    ap.add_argument("--no-copy-logs", action="store_true",
                    help="do not copy GameCoreAppConfig.log, RandCalls.csv, ... and the turn-1 autosave")
    a = ap.parse_args()
    if not os.path.exists(a.log):
        sys.exit(f"log not found: {a.log}")
    report, n_ok = collect(a.log, a.out, a.force, a.quiet, not a.no_copy_logs, a.accept_corrupt)
    if not report["blocks"]:
        print("no MAPDUMP v3 blocks in", a.log, "(is the MapDump mod enabled? was a NEW game started?)")
        sys.exit(1)
    print(f"{len(report['blocks'])} blocks, {len(report['sessions'])} sessions, {len(report['written'])} written, "
          f"{len(report['skipped'])} skipped")
    sys.exit(0 if n_ok else 1)


if __name__ == "__main__":
    main()
