"""Engine adapter: the only place that starts generator / analysis processes. The UI talks to this interface:

    eng.start_run(spec)          -> run_id          (spec validated by server.validate_run_spec)
    eng.poll(run_id, since=0)    -> {"run": {...}, "progress": {...}, "rows": [rows with index >= since]}
    eng.stop(run_id)             -> stop a running batch (kills the running subprocesses)
    eng.resume(run_id)           -> continue an interrupted / stopped batch (skips pairs already done)
    eng.list_runs()              -> past runs (persisted under runs_dir)
    eng.render_report(run_id, tag) -> path of scout_report.html for one map (generated on demand)

Implementations
  LocalEngine  (fallback, working): per map, one subprocess chain
      resolve_players.py  -> real players for the game seed (ocean-start leaders such as Kupe are generated
                             normally, as an AI and as the human)
      session.py --lite   -> the map
      app/scout_job.py    -> scout analysis + filter
  RollEngine   (mapgen/roll.py backed): see RollEngine docstring; selected by get_engine() only if roll.py exists
               and exposes the needed API, otherwise LocalEngine is used.

All commands are fixed argument lists built here from validated values (ints, known size / script / leader
names, paths from the saved configuration); nothing from a request is passed to a shell.

Data and locations: at start_run the gameplay + configuration DBs are copied into <HOME>/db_snapshots/<hash>/
(mapgen/env.snapshot_dbs) and the run uses the copies (recorded in run.json spec.paths, so a resume uses the same
data even if a game was started in between); the other locations (game / Mods / Workshop / user dir) are resolved
once with mapgen/env.py and handed to every subprocess as AUTOCIV_* environment variables; the LEADER_VALUES list
is resolved once (setup/leader_values.auto) into <run>/leader_values.json.

Run directory  <runs_dir>/<run_id>/
    run.json        the spec + seed pairs + engine + created time
    filter.json     the filters.py spec
    mod_list.json   enabled mod ids (for session.py --mod-list, any post-mods mode), when known
    rows.jsonl      one JSON row per finished map (append-only; resumable)
    state.json      {"status": running|stopped|done|interrupted|failed, ...}
    maps/<tag>/     players.json + session.py --lite output (grid.npz, startpos.npz, meta.json) + row.json
    reports/<tag>/  scout_report.html (on demand)
    logs/<tag>.log  stdout/stderr of the subprocesses of that map
"""
import json
import os
import random
import re
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor

import paths
from paths import engine_env
import playersetup  # noqa: E402  (mapgen/playersetup.py; paths put mapgen/ on sys.path)
import procerr  # noqa: E402  (mapgen/procerr.py)

CREATE_NO_WINDOW = 0x08000000 if sys.platform == "win32" else 0
RUN_ID_RX = re.compile(r"^\d{8}-\d{6}-[0-9a-f]{4}$")
TAG_RX = re.compile(r"^m-?\d+_g-?\d+$")


def _renderer_version(engine_dir):
    """RENDERER of scout/hexgeo.py as a string ("" when unreadable)."""
    try:
        with open(os.path.join(engine_dir, "scout", "hexgeo.py"), encoding="utf-8") as f:
            m = re.search(r"^RENDERER = (\d+)", f.read(), re.M)
        return m.group(1) if m else ""
    except OSError:
        return ""


def _report_version(html):
    """Renderer version written into a cached report ("" for reports made before versions were recorded)."""
    try:
        with open(html, encoding="utf-8", errors="replace") as f:
            m = re.search(r'name="scout-renderer" content="(\d+)"', f.read(1000))
        return m.group(1) if m else ""
    except OSError:
        return ""


def map_fp_of(run_meta, ran):
    """(map fingerprint, remark) of one map of a run: the components recorded in run.json when the batch started
    (server.build_run_spec) + the post-pass entries that ran for this map. ("", "") for older runs."""
    comp = ((run_meta or {}).get("spec") or {}).get("map_fp")
    if not isinstance(comp, dict) or not isinstance(ran, list):
        return "", ""
    import mapfp
    return mapfp.combine(comp, [k for k in ran if isinstance(k, str)]) or "", mapfp.report_note(comp)


def tag_of(m, g):
    return "m%d_g%d" % (m, g)


def make_seed_pairs(seeds, rnd=None):
    """seeds = {"mode": "random", "count"} | {"mode": "fixed_map", "map_seed", "count"} | {"mode": "list", "pairs"}"""
    rnd = rnd or random.SystemRandom()
    mode = seeds["mode"]
    if mode == "random":
        return [(rnd.randint(1, 2 ** 31 - 1), rnd.randint(1, 2 ** 31 - 1)) for _ in range(seeds["count"])]
    if mode == "fixed_map":
        return [(seeds["map_seed"], rnd.randint(1, 2 ** 31 - 1)) for _ in range(seeds["count"])]
    if mode == "list":
        out, seen = [], set()
        for m, g in seeds["pairs"]:
            if (m, g) not in seen:
                seen.add((m, g))
                out.append((m, g))
        return out
    raise ValueError(mode)


def map_options_arg(opts):
    """{"sea_level": 3} -> "sea_level=3" for session.py / roll.py --map-options. The spec's options were checked by
    server.build_run_spec (mapopts.validate); this re-checks the shape so nothing else reaches a command line."""
    out = []
    for k in sorted(opts):
        v = opts[k]
        if not re.match(r"^[A-Za-z_][A-Za-z0-9_]{0,39}$", str(k)) or isinstance(v, bool) or not isinstance(v, int) \
                or not -999 <= v <= 999:
            raise EngineError("高级设置格式错误")
        out.append("%s=%d" % (k, v))
    return ",".join(out)


def game_modes_arg(modes):
    """["apocalypse", "secret_societies"] -> "apocalypse,secret_societies" for session.py / roll.py --game-modes. The
    spec's modes were checked by server.build_run_spec (gamemodes.parse / problems); re-checked here (shape only)."""
    out = []
    for k in modes or []:
        if not isinstance(k, str) or not re.match(r"^[a-z][a-z_]{0,39}$", k) or k in out:
            raise EngineError("游戏模式格式错误")
        out.append(k)
    return ",".join(out)


def player_args(spec, resolver=False):
    """Command-line arguments of the excluded city states, the fixed leaders of the other civilizations and the leader pools
    ([] = none) for roll.py, or for setup/resolve_players.py (resolver)."""
    try:
        ex = playersetup.clean_excluded(spec.get("exclude_city_states"))
        ai = playersetup.clean_ai_leaders(spec.get("ai_leaders"))
        pools = playersetup.clean_pools(spec.get("leader_pools"), spec.get("human"), ai)
    except playersetup.SetupError as e:
        raise EngineError(str(e))
    out = ["--exclude-city-states", ",".join(ex)] if ex else []
    if any(pools):
        out.append("--leader-pools=" + "|".join(",".join(t) for t in pools))
    if resolver:
        return out + [x for k, l in enumerate(ai, 1) if l for x in ("--fixed", "%d=%s" % (k, l))]
    return out + (["--ai-leaders=" + ",".join(ai)] if ai else [])


def keycs_module():
    """mapgen/setup/keycs.py (key city states: fast presence check, scan, estimates)."""
    d = os.path.join(os.path.dirname(paths.APP_DIR), "setup")
    if d not in sys.path:
        sys.path.append(d)
    import keycs
    return keycs


def run_city_states(gameplay_db):
    """City-state civs of a gameplay DB in definition (rowid) order, as the game draws them."""
    import sqlite3
    con = engine_env.connect_ro(gameplay_db)
    try:
        return [r[0] for r in con.execute("select CivilizationType from Civilizations where "
                                          "StartingCivilizationLevelType='CIVILIZATION_LEVEL_CITY_STATE' order by rowid")]
    except sqlite3.Error as e:
        raise EngineError("读取城邦列表失败：%s" % e)
    finally:
        con.close()


def required_keys(spec):
    """Key city states every map of the run must contain ([] = none: no key city state picked, runs made before
    this check, favourites regenerated as they were)."""
    if not spec.get("require_keys"):
        return []
    return list((spec.get("filter") or {}).get("key_city_states") or [])


def key_filter(spec):
    keys = required_keys(spec)
    if not keys:
        return None
    kc = keycs_module()
    return kc.KeyFilter(keys, run_city_states(spec["paths"]["gameplay_db"]), spec["majors"],
                        playersetup.n_fixed(spec.get("human"), spec.get("ai_leaders")), spec["city_states"],
                        excluded=spec.get("exclude_city_states") or ())


def read_key_scan(d):
    """<run>/key_scan.json (written by roll.py or LocalEngine) or None."""
    return _read_json(os.path.join(d, "key_scan.json"))


def _read_jsonl(path):
    rows = []
    try:
        with open(path, encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if line:
                    try:
                        rows.append(json.loads(line))
                    except ValueError:
                        pass
    except OSError:
        pass
    return rows


def _write_json(path, obj):
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False, indent=1)
    os.replace(tmp, path)


def _read_json(path, default=None):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return default


class EngineError(Exception):
    pass


def log_tail(path, lines=60, chars=6000):
    """Last lines of a text log ('' when missing)."""
    try:
        with open(path, "rb") as f:
            f.seek(0, os.SEEK_END)
            n = f.tell()
            f.seek(max(0, n - chars * 4))
            t = f.read().decode("utf-8", "replace")
    except OSError:
        return ""
    t = "\n".join(t.splitlines()[-lines:])
    return t[-chars:]


def decorate_rows(rows):
    """Error rows get a never-empty "error" and a one-line "error_head" (procerr.headline)."""
    for r in rows:
        if r.get("status") == "error":
            if not str(r.get("error") or "").strip():
                r["error"] = "（这一行没有记录错误信息）"
            r["error_head"] = procerr.headline(r["error"])
    return rows


def latest_per_tag(rows):
    """One row per map: a map generated again (errors retried on resume) keeps its first position, last content."""
    pos, out = {}, []
    for r in rows:
        t = r.get("tag")
        if t is not None and t in pos:
            out[pos[t]] = r
        else:
            if t is not None:
                pos[t] = len(out)
            out.append(r)
    return out


def all_errors(st, rows):
    """A finished run in which every generated map errored (no pass / fail row): shown as failed."""
    return st == "done" and any(r.get("status") == "error" for r in rows) and \
        not any(r.get("status") in ("pass", "fail") for r in rows)


def derive_status(st, rows):
    return "failed" if all_errors(st, rows) else st


def error_summary(rows, max_groups=6, max_tags=5):
    """Errors of a run grouped by headline, most common first (ties: first seen first), plus the latest one.
    -> None when there is no error row."""
    errs = [r for r in rows if r.get("status") == "error"]
    if not errs:
        return None
    groups = {}
    for r in errs:
        h = r.get("error_head") or procerr.headline(r.get("error"))
        g = groups.get(h)
        if g is None:
            g = groups[h] = {"head": h, "count": 0, "text": str(r.get("error") or ""), "tags": []}
        g["count"] += 1
        if len(g["tags"]) < max_tags:
            g["tags"].append(r.get("tag"))
    gl = sorted(groups.values(), key=lambda g: -g["count"])
    last = errs[-1]
    return {"n": len(errs), "kinds": len(gl), "groups": gl[:max_groups],
            "latest": {"tag": last.get("tag"), "head": last.get("error_head") or procerr.headline(last.get("error")),
                       "text": str(last.get("error") or "")}}


def prepare_data(spec, run_dir):
    """Freeze the data of a new run: snapshot the DBs, resolve every location once, resolve LEADER_VALUES once.
    Updates spec["paths"] in place (gameplay_db / config_db -> the snapshot copies, "locations" = all fields,
    "snapshot", "leader_values")."""
    P = spec["paths"]
    e = engine_env.Env(explicit={k: P.get(k) for k in ("gameplay_db", "config_db") if P.get(k)})
    try:
        snap_root = os.path.join(paths.home_dir(), "db_snapshots")
        g = e.require("gameplay_db")
        if paths.is_within(g, snap_root):
            snap = {"gameplay_db": g, "config_db": e.require("config_db"), "dir": os.path.dirname(g)}
        else:
            snap = engine_env.snapshot_dbs(e, root=snap_root)
    except engine_env.EnvError as ex:
        raise EngineError(str(ex))
    P["gameplay_db"], P["config_db"], P["snapshot"] = snap["gameplay_db"], snap["config_db"], snap["dir"]
    locs = engine_env.Env(explicit={"gameplay_db": snap["gameplay_db"], "config_db": snap["config_db"]}).values()
    P["locations"] = locs
    lv_path = os.path.join(run_dir, "leader_values.json")
    try:
        lvmod = _leader_values_module(P["engine_dir"])
        lv, info = lvmod.auto(snap["gameplay_db"], e=engine_env.Env(explicit=locs))
        _write_json(lv_path, {"source": {k: v for k, v in info.items() if k != "tried"}, "leaders": lv})
        P["leader_values"] = lv_path
        P["leader_values_source"] = info.get("source")
    except Exception as ex:  # noqa: BLE001  (resolve_players then resolves it per game itself)
        P["leader_values_error"] = "%s: %s" % (type(ex).__name__, ex)
    return spec


def _leader_values_module(engine_dir):
    import importlib.util
    import sys as _sys
    for p in (engine_dir, os.path.join(engine_dir, "setup")):
        if p not in _sys.path:
            _sys.path.append(p)
    spec = importlib.util.spec_from_file_location("_autociv_leader_values", os.path.join(engine_dir, "setup", "leader_values.py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def child_environ(spec):
    """Environment for every subprocess of a run: the run's frozen locations as AUTOCIV_* variables.
    PYTHONFAULTHANDLER: a native crash writes the Python stack to stderr, which ends up in the row's error text."""
    e = dict(os.environ, PYTHONIOENCODING="utf-8", PYTHONFAULTHANDLER="1")
    for k, v in ((spec.get("paths") or {}).get("locations") or {}).items():
        if v and k in engine_env.ENV_VARS:
            e[engine_env.ENV_VARS[k]] = v
    return e


class _Run:
    def __init__(self, run_id, d, spec, pairs):
        self.id, self.dir, self.spec, self.pairs = run_id, d, spec, pairs
        self.stop_flag = threading.Event()
        self.procs = set()
        self.lock = threading.Lock()
        self.t_start = time.time()
        self.done_this_session = 0
        self.thread = None


class LocalEngine:
    name = "local"
    title = "内置引擎（逐张图调用 resolve_players → session.py --lite → scout）"

    def __init__(self, runs_dir):
        self.runs_dir = runs_dir
        os.makedirs(runs_dir, exist_ok=True)
        self.active = {}
        self._lock = threading.Lock()

    # ------------------------------------------------------------------ public API
    def start_run(self, spec):
        run_id = time.strftime("%Y%m%d-%H%M%S") + "-%04x" % random.getrandbits(16)
        d = os.path.join(self.runs_dir, run_id)
        os.makedirs(os.path.join(d, "maps"))
        os.makedirs(os.path.join(d, "logs"))
        prepare_data(spec, d)
        sd = spec["seeds"]
        scan = None
        kf = key_filter(spec)
        if kf is not None:
            bad = kf.problems((spec.get("key_names") or {}).get)
            if bad:
                raise EngineError("关键城邦无法凑齐：" + "；".join(bad))
        if kf is not None and sd["mode"] in ("random", "fixed_map"):
            # random seeds are drawn (in the run thread) until `count` of them contain every key city state; the
            # draw is seeded, so a resume finds the same pairs
            scan = {"rng_seed": random.SystemRandom().randint(1, 2 ** 31 - 1)}
            pairs = [None] * sd["count"]
        else:
            pairs = make_seed_pairs(sd)
        meta = {"id": run_id, "engine": self.name, "created": time.strftime("%Y-%m-%d %H:%M:%S"), "spec": spec,
                "pairs": pairs}
        if scan:
            meta["key_scan"] = scan
        _write_json(os.path.join(d, "run.json"), meta)
        _write_json(os.path.join(d, "filter.json"), spec["filter"])
        if spec.get("mod_list") is not None:
            _write_json(os.path.join(d, "mod_list.json"), spec["mod_list"])
        self._launch(run_id, d, spec, pairs, scan)
        return run_id

    def resume(self, run_id):
        d = self._dir(run_id)
        with self._lock:
            if run_id in self.active and self.active[run_id].thread.is_alive():
                raise EngineError("该批次正在运行")
        meta = _read_json(os.path.join(d, "run.json"))
        if not meta:
            raise EngineError("run.json 缺失")
        scan = meta.get("key_scan")
        self._launch(run_id, d, meta["spec"], [] if scan else [tuple(p) for p in meta["pairs"]], scan)

    def stop(self, run_id):
        r = self.active.get(run_id)
        if not r:
            return False
        r.stop_flag.set()
        with r.lock:
            for p in list(r.procs):
                try:
                    p.kill()
                except OSError:
                    pass
        return True

    def poll(self, run_id, since=0):
        d = self._dir(run_id)
        meta = _read_json(os.path.join(d, "run.json")) or {}
        rows = decorate_rows(self._rows(d))
        st = self._status(run_id, d)
        total = len(meta.get("pairs") or [])
        done = len(rows)
        prog = {"total": total, "done": done, "passed": sum(1 for r in rows if r.get("status") == "pass"),
                "skipped": sum(1 for r in rows if r.get("status") == "skipped"),
                "errors": sum(1 for r in rows if r.get("status") == "error"), "maps_per_min": None, "eta_s": None,
                "error_summary": error_summary(rows), "key_scan": read_key_scan(d)}
        r = self.active.get(run_id)
        if r and st == "running" and r.done_this_session:
            el = time.time() - r.t_start
            rate = r.done_this_session / el * 60 if el > 0 else None
            prog["maps_per_min"] = round(rate, 2) if rate else None
            if rate:
                prog["eta_s"] = int((total - done) / rate * 60)
        every = all_errors(st, rows)
        run = self._summary(run_id, meta, "failed" if every else st, prog)
        if every:
            g = prog["error_summary"]["groups"][0]
            run["failure"] = {"code": None, "all_errors": True, "text": g["text"],
                              "head": "批次失败：全部 %d 张都出错，%s（%d 张）：%s" % (
                                  prog["errors"], "最常见的原因" if prog["error_summary"]["kinds"] > 1 else "原因",
                                  g["count"], g["head"])}
        elif st == "failed":
            run["failure"] = self.failure(d)
        return {"run": run, "progress": prog, "rows": rows[since:], "row_count": done}

    def failure(self, d):
        """Why a whole run failed: {"head", "text", "code"} (never empty texts)."""
        s = _read_json(os.path.join(d, "state.json")) or {}
        err = str(s.get("error") or "").strip()
        return {"code": s.get("code"), "head": "批次失败：" + (procerr.headline(err) if err else "没有记录原因"),
                "text": err or "（state.json 里没有记录原因）"}

    def log_text(self, d, lines=60):
        """Log tail for diagnostics: the per-map log (logs/<tag>.log) of the first map that failed."""
        for r in self._rows(d):
            if r.get("status") == "error" and TAG_RX.match(r.get("tag") or ""):
                t = log_tail(os.path.join(d, "logs", r["tag"] + ".log"), lines)
                return ("logs/%s.log:\n%s" % (r["tag"], t)) if t else ""
        return ""

    def list_runs(self):
        out = []
        try:
            names = sorted(os.listdir(self.runs_dir), reverse=True)
        except OSError:
            return out
        for n in names:
            if not RUN_ID_RX.match(n):
                continue
            d = os.path.join(self.runs_dir, n)
            meta = _read_json(os.path.join(d, "run.json"))
            if not meta:
                continue
            rows = self._rows(d)
            prog = {"total": len(meta.get("pairs") or []), "done": len(rows),
                    "passed": sum(1 for r in rows if r.get("status") == "pass")}
            out.append(self._summary(n, meta, derive_status(self._status(n, d), rows), prog))
        return out

    def _rows(self, d):
        return latest_per_tag(_read_jsonl(os.path.join(d, "rows.jsonl")))

    def _map_dir(self, d, tag):
        return os.path.join(d, "maps", tag)

    def render_report(self, run_id, tag, python, engine_dir):
        d = self._dir(run_id)
        if not TAG_RX.match(tag or ""):
            raise EngineError("无效的地图标识")
        mdir = self._map_dir(d, tag)
        if not mdir or not os.path.isfile(os.path.join(mdir, "meta.json")):
            raise EngineError("这张图没有生成结果")
        out = os.path.join(d, "reports", tag)
        html = os.path.join(out, "scout_report.html")
        if os.path.isfile(html):
            # a cached report is reused unless another renderer version wrote it (app updated) or the renderer file is
            # newer (development tree)
            try:
                rend = os.path.getmtime(os.path.join(engine_dir, "scout", "report_html.py"))
            except OSError:
                rend = 0
            if os.path.getmtime(html) >= rend and _report_version(html) == _renderer_version(engine_dir):
                return html
        os.makedirs(out, exist_ok=True)
        cmd = [python, os.path.join(paths.APP_DIR, "scout_job.py"), "report", "--engine-dir", engine_dir,
               "--map", mdir, "--filter", os.path.join(d, "filter.json"), "--out", out]
        meta = _read_json(os.path.join(d, "run.json")) or {}
        ps = (meta.get("spec") or {}).get("players_text")
        if ps:
            cmd += ["--players-text", ps]
        fp = map_fp_of(meta,
                       ((_read_json(os.path.join(mdir, "meta.json")) or {}).get("postpass") or {}).get("ran"))
        if fp[0]:
            cmd += ["--map-fp", fp[0], "--map-fp-note", fp[1]]
        p = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=600,
                           creationflags=CREATE_NO_WINDOW)
        if p.returncode != 0 or not os.path.isfile(html):
            raise EngineError("生成报告失败：" + (p.stderr or p.stdout)[-1500:])
        return html

    # ------------------------------------------------------------------ internals
    def _dir(self, run_id):
        if not RUN_ID_RX.match(run_id or ""):
            raise EngineError("无效的批次编号")
        d = os.path.join(self.runs_dir, run_id)
        if not os.path.isdir(d):
            raise EngineError("批次不存在")
        return d

    def _status(self, run_id, d):
        st = (_read_json(os.path.join(d, "state.json")) or {}).get("status", "unknown")
        r = self.active.get(run_id)
        if st == "running" and not (r and r.thread and r.thread.is_alive()):
            st = "interrupted"   # server restarted while it was running
        return st

    def _summary(self, run_id, meta, st, prog):
        sp = meta.get("spec") or {}
        return {"id": run_id, "engine": meta.get("engine"), "created": meta.get("created"), "status": st,
                "script": sp.get("script"), "script_zh": sp.get("script_zh"), "size": sp.get("size"),
                "size_zh": sp.get("size_zh"), "post_mods": sp.get("post_mods"), "workers": sp.get("workers"),
                "human": sp.get("human"), "human_zh": sp.get("human_zh"), "filter_text": sp.get("filter_text"),
                "profile": sp.get("profile") or "hid", "experimental": bool(sp.get("experimental")),
                "map_options": sp.get("map_options") or {}, "map_options_text": sp.get("map_options_text") or "",
                "game_modes": sp.get("game_modes") or [], "game_modes_text": sp.get("game_modes_text") or "",
                "players_text": sp.get("players_text") or "",
                "progress": prog}

    def _set_state(self, d, status, **kw):
        s = {"status": status, "time": time.strftime("%Y-%m-%d %H:%M:%S")}
        s.update(kw)
        _write_json(os.path.join(d, "state.json"), s)

    def _launch(self, run_id, d, spec, pairs, scan=None):
        # maps that errored are generated again (a resume retries them; the new row replaces the old one)
        done = {r.get("tag") for r in self._rows(d) if r.get("status") != "error"}
        if scan:            # random seeds containing every key city state, found lazily in the run thread
            todo = ((m, g) for m, g in self._scan_pairs(d, spec, scan) if tag_of(m, g) not in done)
        else:
            todo = [(m, g) for m, g in pairs if tag_of(m, g) not in done]
        r = _Run(run_id, d, spec, pairs)
        self._set_state(d, "running")
        r.thread = threading.Thread(target=self._drive, args=(r, todo), daemon=True, name="run-" + run_id)
        with self._lock:
            self.active[run_id] = r
        r.thread.start()

    @staticmethod
    def _scan_pairs(d, spec, scan):
        """(map seed, game seed) pairs of a random / fixed-map run whose game contains every key city state:
        drawn from random.Random(scan["rng_seed"]) like make_seed_pairs draws them (same rng -> same pairs on
        resume); counts in <run>/key_scan.json."""
        kf = key_filter(spec)
        kc = keycs_module()
        rnd = random.Random(scan["rng_seed"])
        sd = spec["seeds"]
        if sd["mode"] == "fixed_map":
            draw = lambda: (sd["map_seed"], rnd.randint(1, 2 ** 31 - 1))  # noqa: E731
        else:
            draw = lambda: (rnd.randint(1, 2 ** 31 - 1), rnd.randint(1, 2 ** 31 - 1))  # noqa: E731
        log = kc.ScanLog(os.path.join(d, "key_scan.json"), kf, sd["count"])
        try:
            for m, g in kc.scan(draw, kf, sd["count"], log.stats, derive_game=lambda v: v[1]):
                log.note_pair(True)
                log.write()
                yield m, g
        finally:
            log.write(final=True)

    def _drive(self, r, todo):
        try:
            with ThreadPoolExecutor(max_workers=max(1, int(r.spec.get("workers") or 1))) as ex:
                futs = []
                for m, g in todo:      # a generator when the seeds are being found (key city states)
                    if r.stop_flag.is_set():
                        break
                    futs.append(ex.submit(self._one, r, m, g))
                for f in futs:
                    try:
                        f.result()
                    except Exception:  # noqa: BLE001  (already recorded as an error row)
                        pass
            self._set_state(r.dir, "stopped" if r.stop_flag.is_set() else "done")
        except Exception as e:  # noqa: BLE001
            self._set_state(r.dir, "failed", error=str(e))

    def _run_cmd(self, r, cmd, log, timeout):
        log.write("$ " + subprocess.list2cmdline(cmd) + "\n")
        log.flush()
        p = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, encoding="utf-8",
                             errors="replace", creationflags=CREATE_NO_WINDOW, cwd=r.spec["paths"]["engine_dir"],
                             env=child_environ(r.spec))
        with r.lock:
            r.procs.add(p)
        timed_out = False
        try:
            out, _ = p.communicate(timeout=timeout)
        except subprocess.TimeoutExpired:
            p.kill()
            out, _ = p.communicate()
            timed_out = True
        finally:
            with r.lock:
                r.procs.discard(p)
        # session.py prints one huge JSON line; keep the log small
        log.write((out or "")[-4000:] + ("\n[timeout]" if timed_out else "") + "\n[exit %s]\n" % p.returncode)
        log.flush()
        return p.returncode, out or "", timed_out

    @staticmethod
    def _step_error(step, rc, out, timed_out, timeout):
        """EngineError for a subprocess step that gave no result: exit code explained, output tail, never empty
        (stderr is merged into stdout here)."""
        if timed_out:
            return EngineError(procerr.timeout_text(timeout, out, "", who=step + " "))
        return EngineError(procerr.failure_text(rc, out, "", who=step + " "))

    def _one(self, r, m, g):
        if r.stop_flag.is_set():
            return
        sp, P = r.spec, r.spec["paths"]
        py, eng = P["python"], P["engine_dir"]
        tag = tag_of(m, g)
        mdir = os.path.join(r.dir, "maps", tag)
        os.makedirs(mdir, exist_ok=True)
        t0 = time.time()
        row = {"tag": tag, "map_seed": m, "game_seed": g}
        with open(os.path.join(r.dir, "logs", tag + ".log"), "w", encoding="utf-8") as log:
            try:
                players = os.path.join(mdir, "players.json")
                cmd = [py, os.path.join(eng, "setup", "resolve_players.py"), "--game-seed", str(g), "--map-seed", str(m),
                       "--size", sp["size"], "--majors", str(sp["majors"]), "--city-states", str(sp["city_states"]),
                       "-o", players]
                if sp.get("human"):
                    cmd += ["--human", sp["human"]]
                cmd += player_args(sp, resolver=True)
                if P.get("gameplay_db"):
                    cmd += ["--db", P["gameplay_db"]]
                if P.get("config_db"):
                    cmd += ["--config-db", P["config_db"]]
                if P.get("leader_values"):
                    cmd += ["--leader-values", P["leader_values"]]
                rc, out, to = self._run_cmd(r, cmd, log, 120)
                if r.stop_flag.is_set():
                    return
                if rc != 0 or not os.path.isfile(players):
                    raise self._step_error("resolve_players", rc, out, to, 120)
                pj = _read_json(players) or {}
                keys = required_keys(sp)
                if keys:
                    have = {x.get("civ") for x in pj.get("minors") or []}
                    miss = [k for k in keys if k not in have]
                    if miss:            # a given seed pair whose game lacks a key city state: not generated
                        zh = sp.get("key_names") or {}
                        row.update(status="skipped", reason="缺少关键城邦：" + "、".join(zh.get(k, k) for k in miss),
                                   missing_key_city_states=miss)
                        return
                ocean = set(sp.get("ocean_start_leaders") or [])
                row["human_leader"] = (pj.get("majors") or [{}])[0].get("leader")
                # ocean-start leaders (Kupe) are generated like everyone else, as an AI and as the human
                if row["human_leader"] in ocean:
                    row["ocean_start_human"] = True
                cmd = [py, os.path.join(eng, "session.py"), "--script", sp["script"], "--size", sp["size"],
                       "--seed", str(m), "--game-seed", str(g), "--players", players, "--lite", "--out", mdir,
                       "--post-mods", sp.get("post_mods") or "auto"]
                if sp.get("mod_list") is not None:     # every post-mods mode (postpass.py: HID enabled or not)
                    cmd += ["--mod-list", os.path.join(r.dir, "mod_list.json")]
                if sp.get("map_options"):              # non-default advanced-setup options (validated ints)
                    cmd += ["--map-options", map_options_arg(sp["map_options"])]
                if sp.get("game_modes"):               # map-affecting game modes (vanilla profile; validated keys)
                    cmd += ["--game-modes", game_modes_arg(sp["game_modes"])]
                rc, out, to = self._run_cmd(r, cmd, log, 1800)
                if r.stop_flag.is_set():
                    return
                meta = _read_json(os.path.join(mdir, "meta.json"))
                if rc != 0 or not meta:
                    raise self._step_error("session.py", rc, out, to, 1800)
                res = meta.get("result") or {}
                if res.get("error"):
                    raise EngineError("地图生成出错：" + procerr.headline(res["error"]) + "\n" + str(res["error"])[-2000:])
                rowp = os.path.join(mdir, "row.json")
                cmd = [py, os.path.join(paths.APP_DIR, "scout_job.py"), "evaluate", "--engine-dir", eng,
                       "--map", mdir, "--filter", os.path.join(r.dir, "filter.json"), "--out", rowp]
                rc, out, to = self._run_cmd(r, cmd, log, 600)
                if r.stop_flag.is_set():
                    return
                ev = _read_json(rowp)
                if rc != 0 or not ev:
                    raise self._step_error("scout 分析", rc, out, to, 600)
                row.update(ev)
                row["status"] = "pass" if ev.get("pass") else "fail"
                row["gen_seconds"] = res.get("seconds")
                pp = meta.get("postpass") if isinstance(meta.get("postpass"), dict) else {}
                row["postpass"] = [e.get("key") for e in pp.get("decisions") or [] if isinstance(e, dict) and e.get("run")]
            except Exception as e:  # noqa: BLE001
                if r.stop_flag.is_set():
                    return
                if isinstance(e, EngineError):
                    row.update(status="error", error=str(e) or "EngineError（没有错误信息）")
                else:
                    import traceback
                    row.update(status="error", error="%s: %s\n%s" % (type(e).__name__, e, traceback.format_exc()[-1500:]))
            finally:
                if r.stop_flag.is_set() and "status" not in row:
                    return
                if "status" in row:
                    row["seconds"] = round(time.time() - t0, 1)
                    with r.lock:
                        with open(os.path.join(r.dir, "rows.jsonl"), "a", encoding="utf-8") as f:
                            f.write(json.dumps(row, ensure_ascii=False) + "\n")
                        r.done_this_session += 1


class RollEngine(LocalEngine):
    """mapgen/roll.py-backed engine: one `roll.py` process per run (it resolves players, skips games whose human
    is an ocean-start leader,
    runs session + scout in its own worker processes and appends to <run dir>/results.jsonl; resumable).

    Mapping of the app's seed modes: random N -> --count N --rng-seed R (roll uses the game's own convention
    map = game + 1); fixed map + N -> --map-seeds M --game-seeds random:N --rng-seed R; an explicit pair list ->
    --pairs @<run>/pairs.txt. Also passed: the snapshot DBs (--gameplay-db / --config-db, --no-snapshot: the app
    already made the snapshot), every other location (AUTOCIV_* environment), --mod-list <run>/mod_list.json
    (any post-mods mode with a known enabled-mod list), --key (an empty list = no key city-states), --leader-values
    <run>/leader_values.json. --keep-all keeps every map's lite dir so a report can be built on demand."""
    name = "roll"
    title = "roll.py 批量引擎"

    def start_run(self, spec):
        run_id = time.strftime("%Y%m%d-%H%M%S") + "-%04x" % random.getrandbits(16)
        d = os.path.join(self.runs_dir, run_id)
        os.makedirs(d)
        prepare_data(spec, d)
        P = spec["paths"]
        rng_seed = random.SystemRandom().randint(1, 2 ** 31 - 1)
        sd = spec["seeds"]
        cmd = [P["python"], os.path.join(P["engine_dir"], "roll.py"), "--script", spec["script"], "--size", spec["size"],
               "--majors", str(spec["majors"]), "--city-states", str(spec["city_states"]),
               "--workers", str(spec["workers"]), "--filter", os.path.join(d, "filter.json"), "--out", d,
               "--keep-all", "--post-mods", spec.get("post_mods") or "auto", "--rng-seed", str(rng_seed), "--top", "0"]
        if spec.get("human"):
            cmd += ["--human", spec["human"]]
        cmd += player_args(spec)
        pairs = None
        if sd["mode"] == "random":
            cmd += ["--count", str(sd["count"])]
        elif sd["mode"] == "fixed_map":
            cmd += ["--map-seeds", str(sd["map_seed"]), "--game-seeds", "random:%d" % sd["count"]]
        else:
            pairs = make_seed_pairs(sd)
            with open(os.path.join(d, "pairs.txt"), "w", encoding="utf-8") as f:
                f.write("".join("%d %d\n" % (m, g) for m, g in pairs))
            cmd += ["--pairs", "@" + os.path.join(d, "pairs.txt")]
        cmd += ["--key", ",".join(spec["filter"].get("key_city_states") or [])]
        if required_keys(spec):         # every map contains the key city states (seeds lacking one: not generated)
            cmd += ["--require-keys"]
        cmd += ["--gameplay-db", P["gameplay_db"], "--config-db", P["config_db"], "--no-snapshot"]
        if P.get("leader_values"):
            cmd += ["--leader-values", P["leader_values"]]
        if spec.get("mod_list") is not None:
            _write_json(os.path.join(d, "mod_list.json"), spec["mod_list"])
            cmd += ["--mod-list", os.path.join(d, "mod_list.json")]
        if spec.get("map_options"):
            cmd += ["--map-options", map_options_arg(spec["map_options"])]
        if spec.get("game_modes"):
            cmd += ["--game-modes", game_modes_arg(spec["game_modes"])]
        total = len(pairs) if pairs is not None else sd["count"]
        meta = {"id": run_id, "engine": self.name, "created": time.strftime("%Y-%m-%d %H:%M:%S"), "spec": spec,
                "pairs": pairs if pairs is not None else [None] * total, "cmd": cmd}
        _write_json(os.path.join(d, "run.json"), meta)
        _write_json(os.path.join(d, "filter.json"), spec["filter"])
        self._spawn(run_id, d, cmd, spec)
        return run_id

    def resume(self, run_id):
        d = self._dir(run_id)
        r = self.active.get(run_id)
        if r and r.thread.is_alive():
            raise EngineError("该批次正在运行")
        meta = _read_json(os.path.join(d, "run.json")) or {}
        if meta.get("engine") != self.name or not meta.get("cmd"):
            raise EngineError("这个批次不是 roll.py 引擎创建的")
        cmd = list(meta["cmd"])
        if "--retry-errors" not in cmd:          # a resume also generates the maps that errored again
            cmd.append("--retry-errors")
        self._spawn(run_id, d, cmd, meta.get("spec"))

    def _spawn(self, run_id, d, cmd, spec=None):
        r = _Run(run_id, d, spec, [])
        self._set_state(d, "running")
        log = open(os.path.join(d, "roll.log"), "a", encoding="utf-8")
        p = subprocess.Popen(cmd, stdout=log, stderr=subprocess.STDOUT, cwd=os.path.dirname(cmd[1]),
                             creationflags=CREATE_NO_WINDOW, env=child_environ(spec or {}))
        r.procs.add(p)
        start_rows = len(_read_jsonl(os.path.join(d, "results.jsonl")))

        def wait():
            rc = p.wait()
            log.close()
            if r.stop_flag.is_set() and getattr(r, "stop_rows", None) is not None:
                self._drop_stop_errors(d, r.stop_rows)
            st = "stopped" if r.stop_flag.is_set() else ("done" if rc == 0 else "failed")
            kw = {"code": rc}
            if st == "failed":
                kw["reason"] = "roll.py 意外退出，" + procerr.describe_exit(rc)[0]
            self._set_state(d, st, **kw)
        r.thread = threading.Thread(target=wait, daemon=True)
        r.rows_at_start = start_rows
        with self._lock:
            self.active[run_id] = r
        r.thread.start()

    def stop(self, run_id):
        r = self.active.get(run_id)
        if not r:
            return False
        # rows written from now on by the dying roll.py for its killed workers ("worker rc=1") are not results
        try:
            with open(os.path.join(r.dir, "results.jsonl"), encoding="utf-8") as f:
                r.stop_rows = sum(1 for ln in f if ln.strip())      # same count as _drop_stop_errors
        except OSError:
            r.stop_rows = 0
        r.stop_flag.set()
        for p in list(r.procs):
            if sys.platform == "win32":   # roll.py has worker children: kill the whole tree
                subprocess.run(["taskkill", "/T", "/F", "/PID", str(p.pid)], capture_output=True,
                               creationflags=CREATE_NO_WINDOW)
            else:
                p.kill()
        return True

    @staticmethod
    def _drop_stop_errors(d, n0):
        """After Stop: remove the error rows roll.py wrote after the first n0 rows (workers killed by the stop),
        so they are not shown as 出错 and are generated again on resume. roll.py has exited at this point."""
        p = os.path.join(d, "results.jsonl")
        try:
            with open(p, encoding="utf-8") as f:
                lines = [ln for ln in f.read().splitlines() if ln.strip()]
        except OSError:
            return 0
        keep, dropped = [], 0
        for k, ln in enumerate(lines):
            if k >= n0:
                try:
                    if json.loads(ln).get("status") == "error":
                        dropped += 1
                        continue
                except ValueError:
                    pass
            keep.append(ln)
        if dropped:
            try:
                with open(p + ".tmp", "w", encoding="utf-8") as f:
                    f.write("".join(ln + "\n" for ln in keep))
                os.replace(p + ".tmp", p)
            except OSError:
                return 0
        return dropped

    def poll(self, run_id, since=0):
        out = LocalEngine.poll(self, run_id, since)
        r = self.active.get(run_id)
        if r and out["run"]["status"] == "running":
            n = len(_read_jsonl(os.path.join(r.dir, "results.jsonl"))) - getattr(r, "rows_at_start", 0)
            el = time.time() - r.t_start
            if n > 0 and el > 0:
                rate = n / el * 60
                out["progress"]["maps_per_min"] = round(rate, 2)
                out["progress"]["eta_s"] = int((out["progress"]["total"] - out["progress"]["done"]) / rate * 60)
        return out

    def _rows(self, d):
        rows = []
        for x in _read_jsonl(os.path.join(d, "results.jsonl")):
            try:
                m, g = int(x["map_seed"]), int(x["game_seed"])
            except (KeyError, TypeError, ValueError):
                continue
            rows.append({"tag": tag_of(m, g), "map_seed": m, "game_seed": g, "status": x.get("status"),
                         "score": x.get("score"), "fails": x.get("fails") or [], "metrics": x.get("metrics") or {},
                         "civ_zh": x.get("civ_zh"), "leader_zh": x.get("leader_zh"), "human_leader": x.get("leader"),
                         "reason": x.get("skip_reason"), "error": x.get("error"),
                         "seconds": x.get("total_s"), "wall": x.get("wall_s"), "dir": x.get("dir"),
                         "rules": x.get("rules")})        # per-rule results (filters.evaluate); probes stay on disk
            if isinstance(x.get("postpass"), list):          # post-mapgen scripts that ran (roll.py rows)
                rows[-1]["postpass"] = x["postpass"]
        return latest_per_tag(rows)

    def failure(self, d):
        """roll.py itself died: exit code explained + the tail of roll.log (its stdout / stderr)."""
        s = _read_json(os.path.join(d, "state.json")) or {}
        rc, long_ = s.get("code"), ""
        if rc is None:
            head = "批次失败：roll.py 没有正常结束（没有记录退出码）"
        else:
            short, long_ = procerr.describe_exit(rc)
            head = "批次失败：roll.py 意外退出，%s" % short
        tail = log_tail(os.path.join(d, "roll.log"), 40)
        last = procerr.headline(tail) if "Traceback (most recent call last)" in tail else ""
        if last:
            head += "；" + last
        text = head + ("\n" + long_ if long_ else "") + "\n--- roll.log 最后 40 行 ---\n" + \
            (tail or "（roll.log 是空的：roll.py 没有输出任何内容就退出了）")
        return {"code": rc, "head": head, "text": text}

    def log_text(self, d, lines=60):
        return log_tail(os.path.join(d, "roll.log"), lines)

    def _map_dir(self, d, tag):
        for r in self._rows(d):
            if r["tag"] == tag and r.get("dir") and paths.is_within(r["dir"], d):
                return r["dir"]
        return None


def roll_available(engine_dir):
    """-> (bool, reason). roll.py must exist and expose the options RollEngine passes."""
    p = os.path.join(engine_dir or "", "roll.py")
    if not os.path.isfile(p):
        return False, "mapgen/roll.py 不存在"
    try:
        with open(p, encoding="utf-8") as f:
            src = f.read()
    except OSError as e:
        return False, str(e)
    need = ["--out", "--filter", "--workers", "--keep-all", "--rng-seed", "--map-seeds", "--game-seeds", "--count",
            "--majors", "--city-states", "--human", "--key", "--post-mods", "results.jsonl", "--pairs", "--mod-list",
            "--no-snapshot", "--leader-values", "env.add_cli_args", "--require-keys",
            "--ai-leaders", "--leader-pools"]
    miss = [n for n in need if n not in src]
    if miss:
        return False, "roll.py 缺少接口：" + ", ".join(miss)
    return True, "roll.py 可用"


class Engines:
    """Front object used by the server: new runs go to the chosen engine; every other call is routed by the
    engine recorded in the run's run.json, so runs of both engines can be listed and reopened side by side."""

    def __init__(self, runs_dir, engine_dir, choice="roll"):
        self.local = LocalEngine(runs_dir)
        self.roll = RollEngine(runs_dir)
        self.roll_ok, self.roll_status = roll_available(engine_dir)
        self.choice = "roll" if (choice == "roll" and self.roll_ok) else "local"
        cur = self.roll if self.choice == "roll" else self.local
        self.name, self.title = cur.name, cur.title

    def engine_for(self, run_id):
        """The engine object that owns a run (diagnostics)."""
        return self._for(run_id)

    def _for(self, run_id):
        d = self.local._dir(run_id)
        meta = _read_json(os.path.join(d, "run.json")) or {}
        return self.roll if meta.get("engine") == "roll" else self.local

    def start_run(self, spec):
        return (self.roll if self.choice == "roll" else self.local).start_run(spec)

    def poll(self, run_id, since=0):
        return self._for(run_id).poll(run_id, since)

    def stop(self, run_id):
        return self._for(run_id).stop(run_id) if RUN_ID_RX.match(run_id or "") else False

    def resume(self, run_id):
        return self._for(run_id).resume(run_id)

    def render_report(self, run_id, tag, python, engine_dir):
        return self._for(run_id).render_report(run_id, tag, python, engine_dir)

    def list_runs(self):
        out = []
        for r in self.local.list_runs():
            if r.get("engine") == "roll":
                d = os.path.join(self.local.runs_dir, r["id"])
                rows = self.roll._rows(d)
                r["progress"].update(done=len(rows), passed=sum(1 for x in rows if x.get("status") == "pass"))
                r["status"] = derive_status(self.roll._status(r["id"], d), rows)
            out.append(r)
        return out


def get_engine(runs_dir, engine_dir, choice="roll"):
    return Engines(runs_dir, engine_dir, choice)
