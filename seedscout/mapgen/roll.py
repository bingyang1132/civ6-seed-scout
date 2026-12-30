"""Bulk map roller: many (map seed, game seed) games -> mapgen (lite) -> scout filter -> ranked results.

    python mapgen\\roll.py --script Rivers.lua --size huge --human LEADER_TRAJAN --count 200 --workers 8
    python mapgen\\roll.py --script Great_Steppe.lua --size huge --human LEADER_TRAJAN --map-seeds 777 \\
                           --game-seeds random:100 --filter mapgen\\scout\\filter_example.json
    python mapgen\\roll.py --out mapgen\\out\\roll --rank-only --report-top 5

Per game: setup/resolve_players.resolve (game seed + human leader + counts -> real players; games whose HUMAN
is an ocean-start leader (Leaders_XP2.OceanStart, i.e. LEADER_KUPE) are recorded as generated like any other game,
as an AI and as the human)
then one worker subprocess runs session.Session (one Havok state per process, see run_all.py) and the scout
analysis in-process (scout/analyze.py + scout/filters.py, no files needed), and returns one row. Rows are
appended to <out>/results.jsonl (resumable: games already there are skipped; --retry-errors re-runs errors).
Maps that pass the filter keep a small directory <out>/maps/<name>/ (grid.npz, startpos.npz, meta.json,
map.scoutmap.json); failing maps write nothing unless --keep-all. At the end: ranked table, results.csv,
throughput; --report-top N writes scout HTML reports for the best N passing maps.

Seeds: both are 32-bit (signed or unsigned accepted, shown signed like Advanced Setup). Seed lists:
"5,7,9", "100..199", "random:50"; both lists given -> every combination; only game seeds -> map = game+1
(what the game's own random setup does); only map seeds -> game = map-1; neither -> --count random games;
--pairs "M:G,M:G" or --pairs @file (one "map game" pair per line) -> exactly these pairs.
--require-keys (the app passes it when key city states are picked): every game contains all --key city states.
Random seeds (random:N, --count) are drawn until N such seeds are found, checked before anything is generated with
setup/keycs.py (a few microseconds per seed; same rng -> same seeds, so a resumed run finds the same ones; the scan
stops after keycs.scan_cap seeds in a row without a hit); given seeds lacking a key become "skipped" rows naming the
missing city states. Counts in <out>/key_scan.json and the last log line.
User documentation: docs/usage.md and docs/filters.md of the repository.

Data: the gameplay / configuration DBs, game / Mods / Workshop dirs come from env.py (flags --gameplay-db,
--config-db, --game-dir, ... > env AUTOCIV_* > the app's config.json > auto-detection). When the DBs are the
game's live cache they are first copied into <app home>/db_snapshots/<hash>/ (env.snapshot_dbs; --no-snapshot
to skip), so a game started during the batch cannot change them; the workers get the resolved paths through
AUTOCIV_* environment variables. <out>/roll_env.json records the DBs, their fingerprint and the LEADER_VALUES
source; every result row carries the DB fingerprint ("db").
"""
import argparse
import csv
import inspect
import json
import os
import queue
import random
import sqlite3
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)
import playersetup  # noqa: E402

SCOUT = os.path.join(HERE, "scout")
SETUP = os.path.join(HERE, "setup")
DEFAULT_OUT = os.path.join(HERE, "out", "roll")
DEFAULT_FILTER = os.path.join(SCOUT, "filter_example.json")
SIZES = {"duel": "MAPSIZE_DUEL", "tiny": "MAPSIZE_TINY", "small": "MAPSIZE_SMALL", "standard": "MAPSIZE_STANDARD",
         "std": "MAPSIZE_STANDARD", "large": "MAPSIZE_LARGE", "huge": "MAPSIZE_HUGE"}
MASK = 0xFFFFFFFF
PLAYER_KEYS = ("exclude_city_states", "ai_leaders", "leader_pools")       # playersetup.py; in jobs and rows only when not empty


def s32(v):
    v = int(v) & MASK
    return v - (1 << 32) if v >= 1 << 31 else v


def iter_seeds(spec, rng, gate=None, stats=None, derive_game=lambda v: v):
    """Seed list spec -> (seed, checked) items, lazily. "random:N" parts draw from rng; with gate (a
    setup/keycs.KeyFilter) they keep drawing until N seeds whose game seed (derive_game(seed)) contains every key
    city state were found (checked = True; keycs.scan: deterministic, capped). Seeds given explicitly are yielded
    unchecked (checked = False: the caller records the ones lacking a key as skipped)."""
    if spec is None:
        return
    for part in str(spec).split(","):
        part = part.strip()
        if not part:
            continue
        if part.startswith("random:"):
            n = int(part[7:])
            draw = lambda: s32(rng.getrandbits(32))  # noqa: E731
            if gate is None:
                for _ in range(n):
                    yield draw(), False
            else:
                if SETUP not in sys.path:
                    sys.path.insert(0, SETUP)
                import keycs
                for v in keycs.scan(draw, gate, n, stats if stats is not None else {}, derive_game):
                    yield v, True
        elif ".." in part:
            a, b = part.split("..", 1)
            for v in range(int(a, 0), int(b, 0) + 1):
                yield s32(v), False
        else:
            yield s32(int(part, 0)), False


def parse_seeds(spec, rng):
    if spec is None:
        return None
    return [v for v, _ in iter_seeds(spec, rng)]


def planned_count(a):
    """Number of games the seed options ask for (random:N counted as N)."""
    def n(spec):
        if spec is None:
            return None
        t = 0
        for part in str(spec).split(","):
            part = part.strip()
            if part.startswith("random:"):
                t += int(part[7:])
            elif ".." in part:
                x, y = part.split("..", 1)
                t += max(0, int(y, 0) - int(x, 0) + 1)
            elif part:
                t += 1
        return t
    if getattr(a, "pairs", None):
        return None
    nm, ng = n(a.map_seeds), n(a.game_seeds)
    if nm is not None and ng is not None:
        return nm * ng
    return ng if ng is not None else nm if nm is not None else a.count


def script_spec(s):
    if not s.lower().endswith(".lua"):
        s += ".lua"
    return s if ":" in s else "MOD:" + s


def size_type(s):
    return SIZES.get(s.lower(), s.upper() if s.upper().startswith("MAPSIZE_") else s)


def game_key(script, size, human, m, g, map_options=None, game_modes=None, excluded=None, ai_leaders=None,
             leader_pools=None):
    k = f"{script}|{size}|{human or 'RANDOM'}|{int(m) & MASK}|{int(g) & MASK}"
    if map_options:          # non-default advanced-setup options only: keys of default runs are unchanged
        import mapopts
        k += "|" + mapopts.format_map_options(map_options)
    if game_modes:           # map-affecting game modes (gamemodes.py) only when some are on
        k += "|modes=" + ",".join(game_modes)
    return k + playersetup.key_suffix(excluded, ai_leaders, leader_pools)       # "" when all are empty


def map_name(script, size, m, g):
    base = script.split(":", 1)[1].rsplit(".", 1)[0]
    return f"{base}_{size.replace('MAPSIZE_', '').lower()}_m{s32(m)}_g{s32(g)}"


# ============================================================================================ worker
def build_mapdata(s, outdir):
    """scout MapData straight from a finished Session (same fields as mapsource.load_session_dir reads from
    plots.json / grid.npz / meta.json of a full save)."""
    sys.path.insert(0, SCOUT)
    import mapsource
    w, gi, st = s.world, s.gi, s.setup
    nm = gi.name_of
    n = w.n
    kw = {"terrain": [nm("Terrains", int(v)) for v in w.terrain],
          "feature": [nm("Features", int(v)) for v in w.feature],
          "resource": [nm("Resources", int(v)) for v in w.resource],
          "continent": [nm("Continents", int(v)) for v in w.continent],
          "improvement": [nm("Improvements", int(v)) for v in w.improvement],
          "resource_count": [int(v) for v in w.resource_count]}
    for k in mapsource.EDGE_KEYS:
        kw[k] = [bool(v) for v in getattr(w, k)]
    pl = {str(k): v for k, v in sorted(st.by_id.items())}
    sp = {int(pid): i for pid, i in st.start_plot.items()}
    players = []
    for pid in sorted(set(int(k) for k in pl) | set(sp)):
        a = pl.get(str(pid)) or {}
        players.append({"player": pid, "civ": a.get("civ"), "leader": a.get("leader"), "major": bool(a.get("major")),
                        "plot": int(sp.get(pid, -1))})
    info = {"map_seed": s.map_seed, "game_seed": s.game_seed, "script": s.script_spec,
            "map_size_index": s.map_size_index, "ruleset": gi.ruleset, "database": gi.path, "source": outdir,
            "kind": "session", "map_cfg": s.map_cfg, "map_size": None}
    assert len(kw["terrain"]) == n
    return mapsource.MapData(w.W, w.H, wrap_x=w.wrap_x, info=info, players=players, **kw)


def work(job):
    """Runs in a fresh process (python roll.py _worker < job.json). Returns the result row."""
    t0 = time.time()
    sys.path.insert(0, HERE)
    sys.path.insert(0, SCOUT)
    row = {k: job[k] for k in ("key", "script", "size", "human", "map_seed", "game_seed", "name")}
    if job.get("map_options"):
        row["map_options"] = dict(job["map_options"])
    if job.get("game_modes"):
        row["game_modes"] = list(job["game_modes"])
    row.update({k: list(job[k]) for k in PLAYER_KEYS if job.get(k)})
    import session
    import analyze as A
    import filters
    kwargs = dict(players=job["players"], city_state_defaults="hid")
    if "post_mods" in inspect.signature(session.Session.__init__).parameters:
        kwargs["post_mods"] = job.get("post_mods", "auto")
    if job.get("mod_list"):
        kwargs["mod_list"] = job["mod_list"]
    if job.get("map_options"):
        kwargs["map_cfg"] = dict(job["map_options"])
    if job.get("game_modes"):
        kwargs["game_modes"] = list(job["game_modes"])
    s = session.Session(job["script"], job["size"], job["map_seed"], job["game_seed"], **kwargs)
    res = s.run()
    t1 = time.time()
    row["mapgen_s"] = round(t1 - t0, 2)
    row["call_path"] = getattr(s, "call_path", None)
    # effective post-mapgen scripts: the keys that actually ran (same shape as the app's local engine rows)
    dec = getattr(getattr(s, "postpass", None), "decisions", None)
    if isinstance(dec, list):
        row["postpass"] = [e.get("key") for e in dec if isinstance(e, dict) and e.get("run")]
    row["post_mods"] = job.get("post_mods", "auto")
    if res.get("error"):
        # total_s / peak_mb as for a finished map (the run table showed a script error as "0 s")
        row.update(status="error", error=str(res["error"])[-2000:], stage=res.get("stage"),
                   total_s=round(time.time() - t0, 2), peak_mb=_peak_mb())
        return row
    outdir = os.path.join(job["out"], "maps", job["name"])
    md = build_mapdata(s, outdir)
    ctx = A.Context(md)
    spec = job["spec"]
    a = A.analyze(ctx, job.get("player", 0), job["keys"])
    ev = filters.evaluate(a, spec)
    t2 = time.time()
    m = ev["metrics"]
    row.update(status="pass" if ev["pass"] else "fail", score=ev["score"], fails=ev["fails"], metrics=m,
               civ=a["start"]["civ"], civ_zh=a["start"]["civ_zh"], leader=a["start"].get("leader"),
               leader_zh=a["start"].get("leader_zh"), db=job.get("db"),
               majors=[p["leader"] for p in job["players"]["majors"]],
               minors=[p["civ"] for p in job["players"]["minors"]], analyze_s=round(t2 - t1, 2))
    row.update(rules=ev.get("rules"), probe=ev.get("probe"))   # per-rule results + stored rule table (app 试算)
    if ev["pass"] or job.get("keep_all"):
        import mapsource
        s.save(outdir, res, lite=True)
        mapsource.export_json(md, os.path.join(outdir, "map.scoutmap.json"))
        row["dir"] = outdir
    row["total_s"] = round(time.time() - t0, 2)
    row["peak_mb"] = _peak_mb()
    return row


def _peak_mb():
    try:
        import ctypes
        from ctypes import wintypes

        class PMC(ctypes.Structure):
            _fields_ = [("cb", wintypes.DWORD), ("PageFaultCount", wintypes.DWORD)] + \
                       [(k, ctypes.c_size_t) for k in ("PeakWorkingSetSize", "WorkingSetSize", "QuotaPeakPagedPoolUsage",
                                                       "QuotaPagedPoolUsage", "QuotaPeakNonPagedPoolUsage",
                                                       "QuotaNonPagedPoolUsage", "PagefileUsage", "PeakPagefileUsage")]
        c = PMC()
        c.cb = ctypes.sizeof(c)
        k32 = ctypes.WinDLL("kernel32")
        k32.GetCurrentProcess.restype = wintypes.HANDLE
        k32.K32GetProcessMemoryInfo.argtypes = [wintypes.HANDLE, ctypes.POINTER(PMC), wintypes.DWORD]
        if not k32.K32GetProcessMemoryInfo(k32.GetCurrentProcess(), ctypes.byref(c), c.cb):
            return None
        return round(max(c.PeakWorkingSetSize, c.PeakPagefileUsage) / 2 ** 20)
    except Exception:  # noqa: BLE001
        return None


def _test_failure_hook():
    """AUTOCIV_TEST_FAIL_WORKER=crash|raise|silent|dllexit|hang: make every worker fail on purpose (tests of the
    error reporting only). Inert unless the variable is set."""
    mode = os.environ.get("AUTOCIV_TEST_FAIL_WORKER")
    if not mode:
        return
    if mode == "crash":                       # native access violation (faulthandler writes the Python stack)
        import ctypes
        if sys.platform == "win32":           # no Windows error-report dialog for this deliberate crash
            ctypes.windll.kernel32.SetErrorMode(0x0001 | 0x0002)
        ctypes.c_int.from_address(0).value   # plain NULL read (ctypes guards only foreign calls)
    elif mode == "hang":
        time.sleep(3600)
    elif mode == "raise":
        raise RuntimeError("AUTOCIV_TEST_FAIL_WORKER=raise: test exception")
    elif mode == "silent":                    # exit without any output
        os._exit(1)
    elif mode == "dllexit":                   # silent exit with the code of a missing DLL
        os._exit(-1073741515)


def worker_main():
    import faulthandler
    try:                                      # a native crash leaves the Python stack in stderr (run_job keeps it)
        faulthandler.enable(all_threads=True)
    except (RuntimeError, ValueError, OSError, AttributeError):
        pass
    job = json.loads(sys.stdin.read())
    try:
        _test_failure_hook()
        row = work(job)
    except Exception:  # noqa: BLE001
        import traceback
        row = {k: job.get(k) for k in ("key", "script", "size", "human", "map_seed", "game_seed", "name")}
        row.update(status="error", error="python: " + traceback.format_exc()[-2000:])
    sys.stdout.write("\nROLLRESULT " + json.dumps(row, ensure_ascii=False, default=str) + "\n")


# ============================================================================================ driver
def load_results(path):
    rows = {}
    if os.path.isfile(path):
        with open(path, encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if line:
                    r = json.loads(line)
                    rows[r["key"]] = r
    return rows


def ocean_start_leaders(db):
    import env
    c = env.connect_ro(db)
    try:
        return {r[0] for r in c.execute("select LeaderType from Leaders_XP2 where OceanStart = 1")}
    except sqlite3.Error:
        return {"LEADER_KUPE"}
    finally:
        c.close()


def parse_pairs(spec):
    """'M:G,M:G' or '@file' (lines 'M G' / 'M,G' / 'M:G'; '#' comments) -> [(m, g)] (s32, duplicates dropped)."""
    if spec.startswith("@"):
        with open(spec[1:], encoding="utf-8-sig") as f:
            items = [ln.split("#")[0] for ln in f]
    else:
        items = spec.split(",")
    out, seen = [], set()
    for it in items:
        parts = it.replace(":", " ").replace(",", " ").replace("\t", " ").split()
        if not parts:
            continue
        if len(parts) != 2:
            raise ValueError("bad seed pair %r (want 'map game')" % it)
        p = (s32(int(parts[0], 0)), s32(int(parts[1], 0)))
        if p not in seen:
            seen.add(p)
            out.append(p)
    return out


def iter_pairs(a, rng, gate=None, stats=None):
    """(map seed, game seed, checked) of the seed options, lazily (see iter_seeds; checked = the game seed was
    drawn at random and already contains every key city state of gate). The rng is used in the same order as
    always (map seed list first), so without gate the pairs are those of earlier versions."""
    if getattr(a, "pairs", None):
        for m, g in parse_pairs(a.pairs):
            yield m, g, False
        return
    if a.map_seeds is not None and a.game_seeds is not None:
        ms = parse_seeds(a.map_seeds, rng)
        gs = iter_seeds(a.game_seeds, rng, gate, stats)
        if len(ms) != 1:            # every combination: the game seed list is needed once per map seed
            gs = list(gs)
        for m in ms:
            for g, chk in gs:
                yield m, g, chk
        return
    if a.game_seeds is not None:
        for g, chk in iter_seeds(a.game_seeds, rng, gate, stats):
            yield s32(g + 1), g, chk
        return
    if a.map_seeds is not None:
        for m, chk in iter_seeds(a.map_seeds, rng, gate, stats, derive_game=lambda v: s32(v - 1)):
            yield m, s32(m - 1), chk
        return
    for g, chk in iter_seeds("random:%d" % a.count, rng, gate, stats):
        yield s32(g + 1), g, chk


def make_pairs(a, rng):
    return [(m, g) for m, g, _ in iter_pairs(a, rng)]


def iter_jobs(a, rng, G, done, gate=None, scan=None, counts=None, retry_errors=False):
    """Job dicts to generate and finished rows (dicts with "status": skipped / error) in seed order, lazily.
    G: script, size, human, map_options, game_modes, ai_leaders, leader_pools (optional), nmaj, ncs, excl, data, lv, ocean, resolve, db, job
    (fields copied into every job). gate / scan: keycs.KeyFilter / keycs.ScanLog when every game must contain the
    key city states.
    counts (list of 3, updated): pairs seen, already done."""
    counts = counts if counts is not None else [0, 0, 0]
    zh = _zh_names() if gate is not None else None
    keys = gate.keys if gate is not None else []
    script, size, human, map_options = G["script"], G["size"], G["human"], G["map_options"]
    game_modes = G.get("game_modes") or []
    excl, ai, pools = G.get("excl") or [], G.get("ai_leaders") or [], G.get("leader_pools") or []
    majors = playersetup.majors(human, ai, G["nmaj"], pools)
    seen = set()
    for m, g, checked in iter_pairs(a, rng, gate, scan.stats if scan else None):
        key = game_key(script, size, human, m, g, map_options, game_modes, excl, ai, pools)
        if key in seen:
            continue
        seen.add(key)
        counts[0] += 1
        miss = None
        if gate is not None:
            if scan:
                scan.note_pair(checked)
            if not checked:          # a seed the user gave: checked here, skipped below if a key is missing
                miss = gate.missing(g)
                if scan:
                    scan.note_given(miss)
        old = done.get(key)
        # rows skipped by the old rule (any ocean-start leader, reason "ocean-start leader ...") are redone:
        # AI ocean-start leaders are generated now
        redo_old_skip = old is not None and old.get("status") == "skipped" and \
            "ocean-start leader" in str(old.get("skip_reason", ""))
        if old is not None and not (retry_errors and old.get("status") == "error") and not redo_old_skip:
            counts[1] += 1
            continue
        base = {"key": key, "script": script, "size": size, "human": human, "map_seed": s32(m),
                "game_seed": s32(g), "name": map_name(script, size, m, g)}
        if map_options:
            base["map_options"] = dict(map_options)
        if game_modes:
            base["game_modes"] = list(game_modes)
        if excl:
            base["exclude_city_states"] = list(excl)
        if ai:
            base["ai_leaders"] = list(ai)
        if pools:
            base["leader_pools"] = [list(t) for t in pools]
        if miss:
            yield dict(base, status="skipped", db=G["db"], skip_reason="缺少关键城邦：" + "、".join(zh(k) for k in miss),
                       missing_key_city_states=miss)
            continue
        r = G["resolve"](g, majors, G["ncs"], G["data"], G["lv"], excluded=excl)
        pl = {"majors": r["majors"], "minors": r["minors"], "ids": r["ids"], "barbarians": r["barbarians"]}
        lost = [k for k in keys if k not in {x["civ"] for x in r["minors"]}]
        if lost:        # the fast check and the full resolution disagree: never expected
            yield dict(base, status="error", db=G["db"],
                       error="内部错误：关键城邦的快速检查与完整解析结果不一致（%s），请把诊断信息发给作者" % ",".join(lost))
            continue
        # ocean-start leaders (Leaders_XP2.OceanStart, i.e. LEADER_KUPE) are generated like everyone else, as an AI
        # and as the human (StartPositioner ocean natives ported; the row gets "ocean_start_human" so the app can
        # say that a start on water makes most start-based conditions meaningless)
        if r["majors"] and r["majors"][0]["leader"] in G["ocean"]:
            base["ocean_start_human"] = True
        yield dict(base, players=pl, **G["job"])


def _zh_names():
    """type -> Chinese name (scout's name table when it was built on this machine; else a readable type name)."""
    try:
        if SCOUT not in sys.path:
            sys.path.insert(0, SCOUT)
        import l10n
        return l10n.Names(l10n.CACHE).zh
    except Exception:  # noqa: BLE001
        return lambda t: t


def _procerr():
    try:
        import procerr
        return procerr
    except ImportError:                       # procerr.py missing next to roll.py: minimal texts
        return None


def _as_text(b):
    if b is None:
        return ""
    return b.decode("utf-8", "replace") if isinstance(b, bytes) else str(b)


def run_job(job, timeout):
    t0 = time.time()
    pe = _procerr()
    try:
        env = dict(job.get("_environ") or os.environ, PYTHONIOENCODING="utf-8")
        # mapgen uses no BLAS; OpenBLAS would commit ~0.5 GB of per-thread buffers per worker (PERF.md)
        for k in ("OPENBLAS_NUM_THREADS", "OMP_NUM_THREADS", "MKL_NUM_THREADS"):
            env.setdefault(k, "1")
        job = {k: v for k, v in job.items() if k != "_environ"}
        p = subprocess.run([sys.executable, os.path.abspath(__file__), "_worker"], input=json.dumps(job),
                           capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout,
                           cwd=HERE, env=env)
        out = p.stdout or ""
        k = out.rfind("ROLLRESULT ")
        err = None
        if k >= 0:
            try:
                return json.loads(out[k + len("ROLLRESULT "):].strip().splitlines()[0])
            except (ValueError, IndexError) as ex:
                err = "工作进程的结果无法解析（%s）\n%s" % (ex, out[k:][:1500])
        if err is None:
            err = pe.failure_text(p.returncode, out, p.stderr) if pe else \
                "worker rc=%s: %s" % (p.returncode, ((p.stderr or out)[-3000:] or "(no output)"))
    except subprocess.TimeoutExpired as ex:
        err = pe.timeout_text(timeout, _as_text(ex.stdout), _as_text(ex.stderr)) if pe else \
            f"timeout after {timeout} s"
    except Exception as ex:  # noqa: BLE001  (e.g. the worker cannot be started: one error row, the batch goes on)
        err = "无法启动工作进程：%s: %s" % (type(ex).__name__, ex)
    row = {k: job[k] for k in ("key", "script", "size", "human", "map_seed", "game_seed", "name")}
    if job.get("map_options"):
        row["map_options"] = dict(job["map_options"])
    if job.get("game_modes"):
        row["game_modes"] = list(job["game_modes"])
    row.update({k: list(job[k]) for k in PLAYER_KEYS if job.get(k)})
    row.update(status="error", error=err, total_s=round(time.time() - t0, 2), db=job.get("db"))
    return row


def table_rows(rows):
    """Rows in the shape scout/filters.format_table expects."""
    out = []
    for r in rows:
        if r.get("status") not in ("pass", "fail"):
            continue
        out.append({"pass": r["status"] == "pass", "score": r.get("score", -1), "map_seed": r["map_seed"],
                    "game_seed": r["game_seed"], "script": r["script"], "size": r["size"],
                    "civ_zh": r.get("civ_zh", ""), "metrics": r["metrics"], "fails": r.get("fails") or [],
                    "path": r.get("dir") or "(未保存)"})
    out.sort(key=lambda r: (not r["pass"], -r["score"]))
    return out


def write_csv(rows, path):
    with open(path, "w", newline="", encoding="utf-8-sig") as f:
        w = csv.writer(f)
        w.writerow(["status", "score", "map_seed", "game_seed", "map_seed_u32", "game_seed_u32", "script", "size",
                    "human", "civ", "key_cs", "foreign_continent", "sea", "fresh_water", "r3_prod", "r3_food",
                    "nearest_major", "fails", "majors", "minors", "dir", "seconds", "error"])
        for r in sorted(rows, key=lambda r: ({"pass": 0, "fail": 1}.get(r.get("status"), 2), -(r.get("score") or 0))):
            m = r.get("metrics") or {}
            w.writerow([r.get("status"), r.get("score"), r["map_seed"], r["game_seed"], int(r["map_seed"]) & MASK,
                        int(r["game_seed"]) & MASK, r["script"], r["size"], r.get("human"), r.get("civ_zh"),
                        ";".join("%s%s%s" % (z, d, "" if lr else "海") for z, d, lr in m.get("key_cs", [])),
                        m.get("foreign"), m.get("sea"), m.get("fresh_water"), m.get("r3_prod"), m.get("r3_food"),
                        m.get("nearest_major"), ";".join(r.get("fails") or []), " ".join(r.get("majors") or []),
                        " ".join(r.get("minors") or []), r.get("dir"), r.get("total_s"),
                        r.get("error") or r.get("skip_reason")])


def report_top(rows, n, spec, keys, player):
    sys.path.insert(0, SCOUT)
    import analyze as A
    import filters
    import gamemodes
    import mapsource
    import report_html
    best = [r for r in sorted(rows, key=lambda r: -(r.get("score") or 0))
            if r.get("status") == "pass" and r.get("dir") and os.path.isfile(os.path.join(r["dir"],
                                                                                         "map.scoutmap.json"))][:n]
    for r in best:
        md = mapsource.load_json(os.path.join(r["dir"], "map.scoutmap.json"))
        ctx = A.Context(md)
        a = A.analyze(ctx, player, keys)
        ev = filters.evaluate(a, spec)
        gm = list(r.get("game_modes") or [])
        zh = _zh_names()
        ps = playersetup.text(r.get("exclude_city_states"), r.get("ai_leaders"), zh, zh, pools=r.get("leader_pools"),
                              human=r.get("human"), leaders=_all_leaders() if r.get("leader_pools") else ())
        p = report_html.write_report(ctx, a, r["dir"], filter_result=ev,
                                     game_modes_text=gamemodes.describe(gm) if gm else "", players_text=ps)
        print(f"report: map {r['map_seed']} game {r['game_seed']} score {r.get('score')} -> {p}")


def _all_leaders():
    import env
    import resolve_players as RP
    return sorted({l for _civ, l in RP.Data(env.current().require("gameplay_db")).all_majors})


def _prepare_dbs(env, a):
    """Snapshot the live cache DBs (unless --no-snapshot or the DBs were given as other files) and point this
    process (and, through child_environ, the workers) at the copies. -> roll_env.json content."""
    e = env.current()
    g, c = e.require("gameplay_db"), e.require("config_db")
    live = os.path.join(e.get("user_dir"), "Cache") if e.get("user_dir") else None
    is_live = bool(live) and all(os.path.normcase(os.path.dirname(os.path.abspath(p))) == os.path.normcase(live)
                                 for p in (g, c))
    out = {"created": time.strftime("%Y-%m-%d %H:%M:%S"), "locations": e.describe()}
    if is_live and not a.no_snapshot:
        snap = env.snapshot_dbs(e)
        env.configure(gameplay_db=snap["gameplay_db"], config_db=snap["config_db"])
        out.update(snapshot=snap["dir"], sources=snap.get("sources"))
        print("database snapshot: %s" % snap["dir"], flush=True)
    e = env.current()
    out["gameplay_db"], out["config_db"] = env.db_info(e.get("gameplay_db")), env.db_info(e.get("config_db"))
    out["db"] = (out["gameplay_db"]["sha256"][:8] + out["config_db"]["sha256"][:8])
    return out


def _is_hd_db(gameplay_db):
    """True when the gameplay DB is HD's (any HD_ table), as session.Session decides its data profile."""
    import env
    c = env.connect_ro(gameplay_db)
    try:
        return c.execute("select 1 from sqlite_master where type='table' and name like 'HD\\_%' escape '\\' "
                         "limit 1").fetchone() is not None
    finally:
        c.close()


def _write_roll_env(out_dir, d):
    os.makedirs(out_dir, exist_ok=True)
    p = os.path.join(out_dir, "roll_env.json")
    hist = []
    try:
        with open(p, encoding="utf-8") as f:
            old = json.load(f)
        hist = old.get("history", []) + [{k: old.get(k) for k in ("created", "db", "snapshot")}]
        if old.get("db") and old["db"] != d["db"]:
            print("WARNING: databases differ from the earlier runs into %s (fingerprint %s, now %s): the mod set "
                  "changed; results of both are mixed in results.jsonl (column db)" % (out_dir, old["db"], d["db"]),
                  flush=True)
    except (OSError, ValueError):
        pass
    d["history"] = hist
    with open(p + ".tmp", "w", encoding="utf-8") as f:
        json.dump(d, f, indent=1, ensure_ascii=False, default=str)
    os.replace(p + ".tmp", p)


def main():
    if len(sys.argv) > 1 and sys.argv[1] == "_worker":
        return worker_main()
    for st_ in (sys.stdout, sys.stderr):
        try:
            st_.reconfigure(errors="replace")
        except (AttributeError, ValueError):
            pass
    import faulthandler
    try:
        faulthandler.enable(all_threads=True)
    except (RuntimeError, ValueError, OSError, AttributeError):
        pass
    if os.environ.get("AUTOCIV_TEST_FAIL_WORKER") == "driver":     # tests of the error reporting only
        raise RuntimeError("AUTOCIV_TEST_FAIL_WORKER=driver: test failure of roll.py itself")
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--script", default="Rivers.lua", help="Rivers.lua / Great_Steppe.lua / MOD:x.lua / XP2:x.lua")
    ap.add_argument("--size", default="huge", help="huge / standard / small / MAPSIZE_*")
    ap.add_argument("--human", default=None, help="human leader in slot 0 (e.g. LEADER_TRAJAN); default RANDOM")
    ap.add_argument("--majors", type=int, default=None, help="major players (default: map size default)")
    ap.add_argument("--city-states", type=int, default=None,
                    help="CITY_STATE_COUNT (default: HD_CityStatesDiversity default for the size, Huge 24)")
    ap.add_argument("--exclude-city-states", default="", help="comma list of CIVILIZATION_X that no game may contain")
    ap.add_argument("--leader-pools", default="", help="leaders taken out of 随机领袖池 1 and 2, \"A,B|C\"; a slot uses a "
                                                       "pool when its leader is RANDOM_POOL1 / RANDOM_POOL2")
    ap.add_argument("--ai-leaders", default="", help="leaders of the other civilizations by slot, comma list starting with "
                    'slot 1; empty = random, e.g. "LEADER_CYRUS,,LEADER_KUPE" = slots 1 and 3')
    ap.add_argument("--map-seeds", default=None, help='"1,2,3" / "100..199" / "random:50"')
    ap.add_argument("--game-seeds", default=None, help="same syntax")
    ap.add_argument("--pairs", default=None, help='explicit (map, game) pairs: "M:G,M:G" or @file ("M G" per line)')
    ap.add_argument("--count", type=int, default=10, help="random games when no seed list is given")
    ap.add_argument("--rng-seed", type=int, default=None, help="seed for random:N lists (default: time)")
    ap.add_argument("--workers", type=int, default=max(1, (os.cpu_count() or 2) // 2))
    ap.add_argument("--filter", default=DEFAULT_FILTER, help="scout filter spec (JSON); 'none' = keep all as pass")
    ap.add_argument("--player", type=int, default=None, help="player analysed (default: filter 'player' or 0)")
    ap.add_argument("--key", default=None,
                    help="key city-states, comma list; \"\" = none (default: filter / scout default)")
    ap.add_argument("--require-keys", action="store_true",
                    help="every game must contain all --key city-states: random seeds lacking one are drawn again "
                         "before any map is generated (setup/keycs.py), given seeds lacking one are recorded as skipped")
    ap.add_argument("--out", default=DEFAULT_OUT)
    ap.add_argument("--keep-all", action="store_true", help="also keep map dirs of games that fail the filter")
    ap.add_argument("--retry-errors", action="store_true")
    ap.add_argument("--timeout", type=int, default=900, help="seconds per game")
    ap.add_argument("--post-mods", default="auto", help="passed to session.py --post-mods when supported")
    ap.add_argument("--mod-list", default=None,
                    help="enabled mods for --post-mods auto (session.py --mod-list: JSON list of mod ids, "
                         "capture dir, Modding.log, comma list); default: mods on disk")
    ap.add_argument("--map-options", default=None,
                    help='advanced-setup map options passed to every map, e.g. "sea_level=3,resources=3" '
                         "(session.py --map-options; default: the game's defaults)")
    ap.add_argument("--game-modes", default=None,
                    help="map-affecting game modes for every map, e.g. \"apocalypse,secret_societies\" (session.py "
                         "--game-modes; vanilla profile only; default: none, whatever the cache DB's last game had)")
    ap.add_argument("--leader-values", default=None,
                    help="LEADER_VALUES source (default: setup/leader_values.auto: latest game log, else derived)")
    ap.add_argument("--no-snapshot", action="store_true",
                    help="use the live cache DBs directly instead of a snapshot copy in the app home")
    ap.add_argument("--top", type=int, default=20, help="rows in the final table")
    ap.add_argument("--report-top", type=int, default=0, help="HTML reports for the best N passing maps")
    ap.add_argument("--rank-only", action="store_true", help="no rolling: rank / report what is in --out")
    sys.path.insert(0, HERE)
    import env
    env.add_cli_args(ap)
    a = ap.parse_args()
    env.apply_cli_args(a)

    sys.path.insert(0, SCOUT)
    sys.path.insert(0, SETUP)
    import filters
    import resolve_players as RP
    import config_sources
    sys.path.insert(0, HERE)
    import players as PL

    import mapopts
    try:
        map_options = mapopts.parse_map_options(a.map_options)
    except mapopts.OptionError as e:
        ap.error(str(e))
    import gamemodes
    try:
        game_modes = gamemodes.parse(a.game_modes)
    except gamemodes.ModeError as e:
        ap.error(str(e))
    try:
        excl, ai_leaders = playersetup.clean_excluded(a.exclude_city_states), playersetup.clean_ai_leaders(a.ai_leaders)
    except playersetup.SetupError as e:
        ap.error(str(e))
    spec = filters.load_spec(None if a.filter in (None, "", "none") else a.filter)
    player = a.player if a.player is not None else spec.get("player", 0)
    if a.key is not None:
        keys = [k.strip() for k in a.key.split(",") if k.strip()]
    else:
        keys = spec.get("key_city_states") or json.load(open(os.path.join(SCOUT, "key_city_states.json"),
                                                             encoding="utf-8"))["key_city_states"]
    os.makedirs(a.out, exist_ok=True)
    res_path = os.path.join(a.out, "results.jsonl")
    done = load_results(res_path)
    t_start = time.time()
    n_new = {"pass": 0, "fail": 0, "skipped": 0, "error": 0}
    gen_seconds = []

    if not a.rank_only:
        script, size = script_spec(a.script), size_type(a.size)
        human = a.human if a.human and a.human.upper() != "RANDOM" else None
        db_env = _prepare_dbs(env, a)
        if game_modes:       # refuse before any work when a mode cannot be built here (no DLC data) or is not offered
            gdb = env.current().get("gameplay_db")
            prof = "hid" if _is_hd_db(gdb) else "vanilla"
            bad = gamemodes.problems(game_modes, gdb, env.current().get("game_dir"), prof)
            if bad:
                raise SystemExit("；".join(bad))
        db_env["game_modes"] = game_modes
        import leader_values
        data = RP.Data(RP.default_gameplay_db())
        lv, lv_info = leader_values.auto(RP.default_gameplay_db(), a.leader_values)
        db_env["leader_values"] = {k: v for k, v in lv_info.items() if k != "tried"}
        _write_roll_env(a.out, db_env)
        try:
            pools = playersetup.clean_pools(a.leader_pools, human, ai_leaders)
        except playersetup.SetupError as e:
            ap.error(str(e))
        for l in [human] + ai_leaders:
            if l and l not in playersetup.POOLS and l not in data.civs_of_leader:
                ap.error(f"unknown leader {l}")
        bad = [c for c in excl if c not in data.city_states]
        if bad:
            ap.error("unknown city states %s" % ",".join(bad))
        dmaj, dcs = RP._map_defaults(size, RP.default_config_db())
        nmaj = a.majors or dmaj
        ncs = a.city_states
        if ncs is None:
            ncs = PL._hid_default_city_states(size)
            ncs = dcs if ncs is None else ncs
        if len(ai_leaders) >= nmaj:
            ap.error("--ai-leaders: slot %d is beyond the %d civilizations" % (len(ai_leaders), nmaj))
        ocean = ocean_start_leaders(RP.default_gameplay_db())
        mod_list = os.path.abspath(a.mod_list) if a.mod_list and os.path.exists(a.mod_list) else a.mod_list
        environ = env.current().child_environ()
        rng = random.Random(a.rng_seed)
        gate, scan = None, None
        if a.require_keys and keys:
            # every game must contain all key city states (setup/keycs.py): random seeds lacking one are not
            # generated (drawn again), given seeds lacking one are recorded as skipped
            import keycs
            gate = keycs.KeyFilter(keys, data.city_states, nmaj, playersetup.n_fixed(human, ai_leaders), ncs, excluded=excl)
            bad = gate.problems(_zh_names())
            if bad:
                raise SystemExit("关键城邦无法凑齐：" + "；".join(bad))
            scan = keycs.ScanLog(os.path.join(a.out, "key_scan.json"), gate, planned_count(a))
            est = gate.estimate()
            print("key city states required: %s; %d of %d city states per game, hit rate %.3g, cap %d seeds in a "
                  "row without a hit" % (",".join(keys), est["take"], est["pool"], est["p"], gate.cap), flush=True)
        n_req = [0, 0, 0]          # pairs seen, already done, submitted
        G = dict(script=script, size=size, human=human, map_options=map_options, game_modes=game_modes, nmaj=nmaj,
                 ncs=ncs, excl=excl, ai_leaders=ai_leaders, leader_pools=pools,
                 data=data, lv=lv, ocean=ocean, resolve=RP.resolve, db=db_env["db"],
                 job=dict(spec=spec, keys=keys, player=player, out=os.path.abspath(a.out), keep_all=a.keep_all,
                          post_mods=a.post_mods, mod_list=mod_list, db=db_env["db"], map_options=map_options,
                          game_modes=game_modes, _environ=environ))

        def jobs_iter():
            return iter_jobs(a, rng, G, done, gate, scan, n_req, a.retry_errors)

        lock = threading.Lock()
        fout = open(res_path, "a", encoding="utf-8")

        last_t = [time.time()]
        planned = planned_count(a)

        def record(row):
            with lock:
                # wall clock since the previous finished row of this session: the sum over rows is the real
                # waiting time of the run, also across stop / resume (the app shows averages from it)
                now = time.time()
                row["wall_s"] = round(now - last_t[0], 2)
                last_t[0] = now
                fout.write(json.dumps(row, ensure_ascii=False, default=str) + "\n")
                fout.flush()
                done[row["key"]] = row
                n_new[row["status"]] = n_new.get(row["status"], 0) + 1
                if row["status"] in ("pass", "fail"):
                    gen_seconds.append(row.get("total_s") or 0)
                k = sum(n_new.values())
                msg = {"pass": "PASS", "fail": "----", "skipped": "SKIP", "error": "ERR "}[row["status"]]
                if row["status"] == "skipped":
                    extra = row.get("skip_reason") or ""
                elif row["status"] == "error":
                    pe = _procerr()
                    extra = pe.headline(row.get("error")) if pe else str(row.get("error") or "")[:120]
                else:
                    extra = f"score {row.get('score')} {';'.join(row.get('fails') or [])}"
                el = time.time() - t_start
                print(f"[{k}/{n_req[2]}] {msg} map {row['map_seed']} game {row['game_seed']} "
                      f"{extra}  ({row.get('total_s', 0)} s; {60 * (n_new['pass'] + n_new['fail']) / el:.1f} maps/min)",
                      flush=True)

        print(f"{planned if planned is not None else 'listed'} games requested, to generate on {a.workers} workers "
              f"(games already in {res_path} are not generated again); "
              f"{nmaj} majors + {ncs} city-states, human {human or 'RANDOM'}, filter {a.filter}"
              + (f", map options {mapopts.format_map_options(map_options)}" if map_options else "")
              + (f", game modes {','.join(game_modes)}" if game_modes else "")
              + (f", excluded city states {','.join(excl)}" if excl else "")
              + (f", leaders of slots 1.. {','.join(l or 'RANDOM' for l in ai_leaders)}" if ai_leaders else ""), flush=True)
        # jobs are submitted while the seeds are being found (the key city-state scan never holds back the
        # workers); finished rows are recorded by this thread as they arrive
        q = queue.Queue()
        failed = []

        def produce(ex):
            try:
                for j in jobs_iter():
                    n_req[2] += 1
                    if "status" in j:
                        q.put(("row", j))
                    else:
                        ex.submit(run_job, j, a.timeout).add_done_callback(lambda f: q.put(("fut", f)))
                    if scan:
                        scan.write()
            except BaseException as e:  # noqa: BLE001  (re-raised by the main thread once the workers are done)
                failed.append(e)
            finally:
                q.put(("end", None))

        with ThreadPoolExecutor(a.workers) as ex:
            th = threading.Thread(target=produce, args=(ex,), daemon=True, name="seeds")
            th.start()
            ended, got = False, 0
            while not ended or got < n_req[2]:
                kind, x = q.get()
                if kind == "end":
                    ended = True
                    continue
                got += 1
                record(x.result() if kind == "fut" else x)
        fout.close()
        print(f"{n_req[0]} games requested, {n_req[1]} already in {res_path}, {n_req[2]} new rows this run", flush=True)
        if scan:
            scan.write(final=True)
            print(scan.summary(), flush=True)
        if failed:
            raise failed[0]

    rows = list(load_results(res_path).values())
    tr = table_rows(rows)
    sys.stdout.write(filters.format_table(tr[:a.top] if a.top else tr, spec, show_all=True))
    write_csv(rows, os.path.join(a.out, "results.csv"))
    st = {}
    for r in rows:
        st[r.get("status")] = st.get(r.get("status"), 0) + 1
    print(f"results: {res_path} ({len(rows)} games: {st}); csv: {os.path.join(a.out, 'results.csv')}")
    if not a.rank_only:
        el = time.time() - t_start
        ng = n_new["pass"] + n_new["fail"]
        print(f"this run: {ng} maps generated+analysed ({n_new}) in {el:.0f} s on {a.workers} workers = "
              f"{60 * ng / el if el else 0:.2f} maps/min" +
              (f"; mean per map {sum(gen_seconds) / len(gen_seconds):.1f} s" if gen_seconds else ""))
    if a.report_top:
        report_top(rows, a.report_top, spec, keys, player)


if __name__ == "__main__":
    main()
