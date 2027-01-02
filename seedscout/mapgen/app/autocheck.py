"""自动抽检: is a map of this roller the map of the game? Checked with the player's own games, without a click or a mod.

A save of the first turn holds the whole map and the setup it came from (savemap.py). When there is such a save that was
not checked yet with the scripts and data in use, the same map is generated again (session.py --lite, the code and the
data of a batch) with the players of that game, and compared plot by plot. Apart from that the players themselves are
drawn again from the game seed and the setup, as a batch does, and compared with the game's.

When: a batch is started, the page is opened or comes to the front again, 重新检测. One check at a time, one process at a
time, below normal priority; nothing of it can delay or fail a batch (kick() only starts a thread, which catches all).
A game that cannot be compared (another HD version or mod set than the data in use, options this tool does not know) is
"incomparable" with the reason, never "different".

<HOME>/autocheck/results.json   {key: verdict}, newest last; key = file name, time and size of the save + map fingerprint +
                                module setting + REV (the game moves AutoSave_0001 into auto\\prev: same key, not checked again)
<HOME>/autocheck/work/          the last generated map
"""
import json
import os
import re
import shutil
import subprocess
import threading
import time

import detect
import engine as engine_mod
import gamecfg
import gamemodes
import lastgame
import litemap
import mapfp
import playersetup
import savemap
from paths import engine_env

BELOW_NORMAL = getattr(subprocess, "BELOW_NORMAL_PRIORITY_CLASS", 0)
MAX_FILES = 80          # newest saves looked at
MAX_GAMES = 8           # first-turn games tried until one can be compared
REV = 2             # raise it when earlier verdicts may be wrong: they are checked again (2: wrong leader names, 0.5.3)
KEEP = 60               # verdicts kept
TIMEOUT = 1800
HUTS_TAKEN = 3          # a save made by hand during turn 1: a unit may already have entered this many villages
RX_LATER = re.compile(r"^autosave_0*([2-9]|[1-9]\d+)\.civ6save$", re.I)
GROUPS = (("terrain", "地形", ("terrain",)), ("feature", "地貌", ("feature",)),
          ("resource", "资源", ("resource", "resource_count")), ("river", "河流", ("river_w", "river_nw", "river_ne")),
          ("cliff", "悬崖", ("cliff_w", "cliff_nw", "cliff_ne")), ("continent", "大陆划分", ("continent",)),
          ("improvement", "部落村庄", ("improvement",)), ("start", "出生点", ("start",)))
NEVER = "还没有比对过。用刷出的种子开一局，到第 1 回合再回来，会自动比对。"
AGAIN = "请开一局新游戏（到第 1 回合即可），刷图器会自动同步数据。"


class Skip(Exception):
    """This game cannot be compared; the text says why."""


class Stale(Skip):
    """No game was started since the map mod was updated; the text is the whole reminder of mapfp.stale_notice."""


def _some(names, n=4):
    return "、".join(names[:n]) + (" 等 %d 个" % len(names) if len(names) > n else "")


# ------------------------------------------------------------------ saves
_HEADS = {}                             # path -> ((mtime, size), head | SaveError)


def _head(path, st):
    k = (st.st_mtime_ns, st.st_size)
    if path not in _HEADS or _HEADS[path][0] != k:
        try:
            v = savemap.read_head(path)
        except savemap.SaveError as e:
            v = e
        if len(_HEADS) > 4 * MAX_FILES:
            _HEADS.clear()
        _HEADS[path] = (k, v)
    return _HEADS[path][1]


def _automatic(path):
    return os.path.basename(path).lower().startswith("autosave")


def first_turn_saves(root):
    """First-turn saves of single-player games below the Saves folder: [(path, stat, head)], newest game first; of one
    game the automatic save first (made before the player could do anything), then the older one."""
    found = []
    for d, dirs, names in os.walk(os.path.join(root, "Single")) if root else ():
        rel = os.path.relpath(d, root)
        dirs[:] = [x for x in dirs if rel.count(os.sep) < 6 and gamecfg._inside(os.path.join(d, x), root)]
        for n in names:
            p = os.path.join(d, n)
            if n.lower().endswith(".civ6save") and not RX_LATER.match(n) and gamecfg._inside(p, root):
                try:
                    found.append((p, os.stat(p)))
                except OSError:
                    pass
    found.sort(key=lambda x: -x[1].st_mtime)
    games = {}
    for p, st in found[:MAX_FILES]:
        h = _head(p, st)
        if isinstance(h, savemap.SaveError) or h["turn"] != 1:
            continue
        g = h["game"]
        k = (g["script"], g["size"], g["game_seed"], g["map_seed"])
        if k not in games and len(games) >= MAX_GAMES:
            break
        games.setdefault(k, []).append((p, st, h))
    return [x for v in games.values() for x in sorted(v, key=lambda x: (not _automatic(x[0]), x[1].st_mtime))]


def save_time(st, h):
    """When the game wrote the save: its own note, or the file time (a copied file can have a later one)."""
    return min(h["saved"], st.st_mtime) if h["saved"] > 1e9 else st.st_mtime


# ------------------------------------------------------------------ comparison
def our_map(run, db):
    """Lite output of session.py in the form of savemap.read_map (type hashes)."""
    import numpy as np
    with open(os.path.join(run, "meta.json"), encoding="utf-8") as f:
        meta = json.load(f)
    out = {"w": int(meta["width"]), "h": int(meta["height"])}
    with np.load(os.path.join(run, "grid.npz")) as g:       # closed again: the folder is cleared for the next check
        for k, names in litemap.index_names(db).items():
            hashes = [gamecfg.key(n) for n in names]
            out[k] = [hashes[v] if 0 <= v < len(hashes) else savemap.NONE for v in g[k].tolist()]
        out["resource_count"] = [n if r != savemap.NONE else 0 for n, r in zip(g["resource_count"].tolist(), out["resource"])]
        for k in litemap.EDGE_KEYS:
            out[k] = [int(bool(v)) for v in g[k].tolist()]
    starts = {int(s["plot"]) for s in (meta.get("phase2") or {}).get("start_plots") or []}
    out["start"] = [int(i in starts) for i in range(out["w"] * out["h"])]
    return out


def compare_maps(game, ours, by_hand=False):
    """-> {"plots": n, "layers": [{"key", "zh", "n": plots that differ, "at": first ones as [x, y]}], "huts_taken": n}.
    Start positions: the plots of all players and city states together (not who gets which); n = those of the save that
    are not ours.
    by_hand: a save the player made; villages that are only missing in it (a few) were entered in turn 1."""
    n = game["w"] * game["h"]
    if (game["w"], game["h"]) != (ours["w"], ours["h"]):
        return {"plots": n, "huts_taken": 0, "layers": [{"key": "size", "zh": "地图大小", "n": n, "at": []}]}
    out, taken = [], 0
    for key, zh, cols in GROUPS:
        bad = [i for i in range(n) if any(game[c][i] != ours[c][i] for c in cols)]
        if key == "improvement" and by_hand and 0 < len(bad) <= HUTS_TAKEN and \
                all(game["improvement"][i] == savemap.NONE for i in bad):
            taken, bad = len(bad), []
        if key == "start":
            bad = [i for i in bad if game["start"][i]] or bad
        out.append({"key": key, "zh": zh, "n": len(bad), "at": [[i % game["w"], i // game["w"]] for i in bad[:5]]})
    return {"plots": n, "layers": out, "huts_taken": taken}


def compare_players(game, ours):
    """Slots whose player differs between a save and the output of resolve_players.py."""
    def table(p):
        return {i: (e["civ"], e["leader"] if k == "majors" else "") for k in ("majors", "minors")
                for i, e in zip(p["ids"][k], p[k])}
    a, b = table(game), table(ours)
    return [i for i in sorted(set(a) | set(b)) if a.get(i) != b.get(i)]


# ------------------------------------------------------------------ the check
class AutoCheck:
    def __init__(self, app):
        self.app = app
        self.dir = os.path.join(app.home, "autocheck")
        self.lock = threading.Lock()
        self.thread, self.again = None, False
        self.state = {"state": "idle"}

    # -------------------------------------------------------------- public
    def enabled(self):
        return self.app.cfg.get("auto_check") is not False

    def kick(self, force=False):
        """Look for something to check, in the background. Returns at once and never raises."""
        try:
            if not self.enabled():
                return
            with self.lock:
                if self.thread:
                    self.again = True           # a game may have been started since: look once more afterwards
                    return
                self.again = False
                self.thread = threading.Thread(target=self._work, args=(force,), daemon=True, name="autocheck")
                self.thread.start()
        except Exception:  # noqa: BLE001
            self.thread = None

    def status(self):
        busy = self.thread is not None
        if not self.enabled():
            return {"enabled": False, "busy": busy, "state": "off"}
        return dict(self.state, enabled=True, busy=busy)

    # -------------------------------------------------------------- thread
    def _work(self, force):
        while True:
            try:
                self.state = self._check(force)
            except Exception as e:  # noqa: BLE001  (a failed check is no reason to bother a batch)
                self.state = {"state": "error", "why": "检查时出错。", "detail": "%s: %s" % (type(e).__name__, e)}
            with self.lock:
                if not self.again or not self.enabled():
                    self.thread = None
                    return
                self.again, force = False, False

    def _check(self, force):
        saves = first_turn_saves(self.app.saves_dir())
        if not saves:
            return {"state": "never", "why": NEVER}
        env = self.app.env(refresh=saves[0][1].st_mtime > self.app._env_t)   # played since the last look: new data
        try:
            ctx = self._context(env)
        except Skip as e:
            return dict(self._describe(saves[0]), state="incomparable", why=str(e), stale=isinstance(e, Stale))
        first = None
        for s in saves:
            d = self._describe(s)
            key = "%s|%d|%d|%s|%s|%d" % (os.path.basename(s[0]), s[1].st_mtime_ns, s[1].st_size, ctx["fp"], ctx["post"], REV)
            old = {} if force else self._results()
            if key in old:
                return dict(d, **old[key])
            try:
                job = self._comparable(s, ctx)
                self.state = dict(d, state="running")
                v = self._run(s, job, ctx)
            except (Skip, savemap.SaveError) as e:
                first = first or dict(d, state="incomparable", why=str(e))
                continue
            if v["state"] != "error":           # an error is tried again next time
                self._remember(key, v)
            return dict(d, **v)
        return first

    # -------------------------------------------------------------- verdicts
    def _results(self):
        j = engine_mod._read_json(os.path.join(self.dir, "results.json"))
        return {k: v for k, v in j.items() if isinstance(v, dict) and v.get("state") in ("match", "different")} \
            if isinstance(j, dict) else {}

    def _remember(self, key, v):
        r = self._results()
        r.pop(key, None)
        r[key] = v
        os.makedirs(self.dir, exist_ok=True)
        engine_mod._write_json(os.path.join(self.dir, "results.json"), dict(list(r.items())[-KEEP:]))

    # -------------------------------------------------------------- what is compared
    def _describe(self, s):
        """What the page says about the game."""
        path, st, h = s
        meta, g = self.app.meta(), h["game"]
        size, t = gamecfg.find_size(g, meta), time.localtime(save_time(st, h))
        return {"game": {"file": os.path.basename(path), "time": "%d 月 %d 日 %02d:%02d" % (t.tm_mon, t.tm_mday, t.tm_hour, t.tm_min),
                         "map": gamecfg.map_label(g, gamecfg.find_script(g, meta)), "size": size["zh"] if size else "",
                         "game_seed": g["game_seed"], "map_seed": g["map_seed"]}}

    def _context(self, env):
        """What a batch would use now. Skip: nothing could be compared with it."""
        info, app = env["info"], self.app
        for k in ("engine_dir", "python_exe", "mods_dir"):
            if not env["fields"][k]["ok"]:
                raise Skip("环境未就绪：%s。" % env["fields"][k]["label"])
        try:
            app.require_game_build()
            app.require_profile_data()
        except ValueError as e:
            raise Skip(str(e))
        fp = info.get("map_fp") or {}
        if fp.get("state") == "stale":
            raise Stale(mapfp.stale_notice(fp.get("stale_who") or mapfp.UNNAMED)["text"])
        post = app.post_mods_setting(env)
        keys = fp.get("auto") or [] if post == "auto" else [] if post == "none" else post.split(",")
        return {"env": env, "info": info, "post": post, "fp": mapfp.combine(fp, keys) or "?", "fp_info": fp, "keys": keys,
                "hid": info.get("profile") == "hid", "dbs": {k: env["fields"][k]["value"] for k in ("gameplay_db", "config_db")},
                "manual": env["fields"]["gameplay_db"]["source"] == "manual"}

    def _comparable(self, s, ctx):
        """Arguments for generating the map of this save again. Skip when it could not become the same map anyway."""
        path, st, h = s
        g, meta, info = h["game"], self.app.meta(), ctx["info"]
        ids = {m["id"] for m in g["mods"]}
        if g["ruleset"] != gamecfg.RULESET:
            raise Skip("这一局的规则不是“风云变幻”。")
        if g["humans"] != 1 or h["players"] is None:
            raise Skip("这一局不是普通的单人游戏。")
        if (engine_env.HID_GUID in ids) != ctx["hid"]:
            raise Skip("这一局没有启用和而不同，现在的模组组合启用了。" if ctx["hid"] else "这一局启用了和而不同，现在的模组组合没有启用。")
        script, size = gamecfg.find_script(g, meta), gamecfg.find_size(g, meta)
        if not script or not size:
            raise Skip("刷图器不支持这一局的%s。" % ("地图尺寸" if script else "地图"))
        if h["era"] != "ERA_ANCIENT":
            raise Skip("这一局不是从远古时代开始的。")
        if g["no_huts"] or g["no_wonders"]:
            raise Skip("这一局%s，刷图器不支持这个设置。" % ("关闭了部落村庄" if g["no_huts"] else "排除了一些自然奇观"))
        opts = {}
        for o in script.get("options") or []:
            v = gamecfg._int(g["map_raw"].get(gamecfg.key(o["id"])))
            if v is not None and v != o["default"]:
                if not any(w["value"] == v for w in o["values"]):
                    raise Skip("这一局的高级设置“%s”用了刷图器不认识的值。" % o["zh"])
                opts[o["id"]] = v
        modes = [m["key"] for m in gamemodes.MODES if m["key"] in g["modes"] and m["affects_map"]]
        if modes and gamemodes.problems(modes, ctx["dbs"]["gameplay_db"], ctx["env"]["fields"]["game_dir"]["value"],
                                        info["profile"]):
            raise Skip("这一局开了%s，刷图器在现在的模式下不支持。" % gamemodes.describe(modes))
        self._same_mods(ids, {m["id"]: m["name"] for m in g["mods"]}, ctx)
        self._not_updated(save_time(st, h), ctx)
        return {"script": script["script"], "size": size["type"], "options": opts, "modes": modes, "mods": sorted(ids)}

    def _same_mods(self, ids, titles, ctx):
        """The mods that change data or the map must be those of the data in use and of the next batch."""
        f, info = ctx["env"]["fields"], ctx["info"]
        now = info.get("enabled_mod_ids")
        if now is not None:
            now = {x.lower() for x in now}
            d = [m["name"] for m in info.get("map_mods") or [] if m.get("guid")
                 and (m["guid"].lower() in ids) != (m["guid"].lower() in now)]
            if d:
                raise Skip("改地图的模组现在和这一局启用的不同：%s。" % _some(d))
        if ctx["manual"]:                       # data chosen by hand is trusted, as elsewhere
            return
        user, db = f["user_dir"]["value"], ctx["dbs"]["gameplay_db"]
        state = lastgame.group_state(os.path.join(user, "Mods.sqlite")) if user else None
        if not state or state["data"] is None:
            return
        ref = lastgame.read_record(os.path.dirname(db)) if f["gameplay_db"]["source"] == "saved" else \
            lastgame.game_of_db(os.path.join(user, "Logs", lastgame.LOG_NAME), db)
        if ref:
            ref = {lastgame._norm(m) for m in ref["mods"]}
        else:                                   # no record of the game behind the data: the mod manager's selection
            ref = state["on"] | (ids & detect.dlc_mod_ids(os.path.join(user, "Mods.sqlite")))
        # not counted: mods that change no data, or that are declared not to matter for a saved game
        part = state["on"] | state["off"]
        d = [i for i in ids ^ ref if (i in state["data"] and i in part) or i not in state["names"]]
        if d:
            def label(i):
                return titles.get(i) or state["names"].get(i) or i
            a, b = (sorted(label(i) for i in d if (i in ids) == x) for x in (True, False))
            raise Skip("刷图器正在用的数据和这一局的模组不同：%s。" % "；".join(
                t % _some(x) for t, x in (("这一局多了 %s", a), ("这一局没有 %s", b)) if x))

    def _not_updated(self, t, ctx):
        """Map files changed after the save: the new ones make another map."""
        f, info = ctx["env"]["fields"], ctx["info"]
        profile, hid_dir = info["profile"], info.get("hid_dir") if ctx["hid"] else ""
        reg = detect.load_postpass_registry(f["engine_dir"]["value"])["supported"]
        _comp, used = mapfp.local(profile, f["game_dir"]["value"], hid_dir, f["mods_dir"]["value"], f["workshop_dir"]["value"],
                                  ctx["dbs"]["gameplay_db"], reg)
        used = {k: p for k, p in used.items() if k.split("/", 1)[0] in ["maps"] + ctx["keys"]}
        new = mapfp.newer_files(used, hid_dir, profile, t)
        if new:
            raise Skip("%s在这一局之后更新过，新旧版本的图本来就可能不同。用现在的版本再开一局，到第 1 回合再回来，会重新比对。"
                       % mapfp.owners(new, used, hid_dir, reg))

    # -------------------------------------------------------------- generating
    @staticmethod
    def _child(cmd, env, cwd, log, timeout=TIMEOUT):
        p = subprocess.run(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                           encoding="utf-8", errors="replace", timeout=timeout, cwd=cwd, env=env,
                           creationflags=engine_mod.CREATE_NO_WINDOW | BELOW_NORMAL)
        log.append((p.stdout or "")[-3000:])
        return p.returncode

    def _run(self, s, job, ctx):
        path, _st, h = s
        game = savemap.read_map(savemap.load(path), h["end"])
        known = {gamecfg.key(n) for n in litemap.index_names(ctx["dbs"]["gameplay_db"])["terrain"]}
        if not known.issuperset(game["terrain"]):       # misread rather than different: no mod adds terrains to a map script
            raise savemap.SaveError(savemap.UNREADABLE)
        t0, log = time.time(), []
        work = os.path.join(self.dir, "work")
        shutil.rmtree(work, ignore_errors=True)
        os.makedirs(work, exist_ok=True)
        P = {"python": self.app.p("python_exe"), "engine_dir": self.app.p("engine_dir"), **ctx["dbs"]}
        env = engine_mod.child_environ(engine_mod.prepare_data({"paths": P}, work))
        eng, out = P["engine_dir"], os.path.join(work, "map")
        players, mods = os.path.join(work, "players.json"), os.path.join(work, "mod_list.json")
        engine_mod._write_json(players, h["players"])
        engine_mod._write_json(mods, job["mods"])
        cmd = [P["python"], os.path.join(eng, "session.py"), "--script", job["script"], "--size", job["size"],
               "--seed", str(h["game"]["map_seed"]), "--game-seed", str(h["game"]["game_seed"]), "--players", players,
               "--lite", "--out", out, "--post-mods", ctx["post"], "--mod-list", mods]
        if job["options"]:
            cmd += ["--map-options", engine_mod.map_options_arg(job["options"])]
        if job["modes"]:
            cmd += ["--game-modes", engine_mod.game_modes_arg(job["modes"])]
        rc = self._child(cmd, env, eng, log)
        meta = engine_mod._read_json(os.path.join(out, "meta.json")) or {}
        err = (meta.get("result") or {}).get("error")
        if rc != 0 or not meta or err:
            return {"state": "error", "why": "重新生成这一局的地图时出错。", "detail": str(err or log[-1])[-2000:]}
        v = compare_maps(game, our_map(out, P["gameplay_db"]), not _automatic(path))
        who = self._players(h, job, P, env, work, log)
        bad = {x["key"] for x in v["layers"] if x["n"]}
        v.update(players=None if who is None else len(who), seconds=round(time.time() - t0, 1), fp=ctx["fp"],
                 checked=time.strftime("%Y-%m-%d %H:%M"), state="different" if bad or who else "match")
        if v["state"] == "different":
            v["causes"] = self._causes(bad, who, s, ctx)
        return v

    def _players(self, h, job, P, env, work, log):
        """Slots whose player differs when the game's own setup is resolved as for a batch; None when that cannot be told."""
        x = h["setup"]
        if not x or x["humans"] != 1 or x["open"] or h["duplicates"] or not 2 <= x["majors"] <= 24 or x["city_states"] is None \
                or x["game_seed"] != h["game"]["game_seed"] or h["players"]["ids"]["majors"] != list(range(x["majors"])):
            return None
        try:
            ai = playersetup.clean_ai_leaders([l or "" for l in x["ai_leaders"]])
            spec = {"human": x["leader"], "ai_leaders": ai, "exclude_city_states": x["no_city_states"],
                    "leader_pools": playersetup.clean_pools(x["pools"], x["leader"], ai)}
            out = os.path.join(work, "resolved.json")
            cmd = [P["python"], os.path.join(P["engine_dir"], "setup", "resolve_players.py"), "--size", job["size"], "-o", out,
                   "--game-seed", str(x["game_seed"]), "--majors", str(x["majors"]), "--city-states", str(x["city_states"]),
                   "--db", P["gameplay_db"], "--config-db", P["config_db"]]
            cmd += ["--human", x["leader"]] if x["leader"] else []
            cmd += [] if h["players"]["barbarians"] else ["--no-barbarians"]
            cmd += ["--leader-values", P["leader_values"]] if P.get("leader_values") else []
            if self._child(cmd + engine_mod.player_args(spec, resolver=True), env, P["engine_dir"], log, 180) != 0:
                return None
            return compare_players(h["players"], engine_mod._read_json(out))
        except (playersetup.SetupError, engine_mod.EngineError, subprocess.TimeoutExpired, KeyError, TypeError):
            return None

    # -------------------------------------------------------------- why
    def _causes(self, bad, who, s, ctx):
        """Likely causes, the most telling first."""
        out, info, fp = [], ctx["info"], ctx["fp_info"]
        ids = {m["id"] for m in s[2]["game"]["mods"]}
        if fp.get("unregistered"):
            out.append("这份和而不同有刷图器还不认识的脚本，它在开局时会改地图：%s。请等刷图器更新。"
                       % _some([os.path.basename(x) for x in fp["unregistered"]]))
        on = [m for m in info.get("map_mods") or [] if (m.get("guid") or "").lower() in ids]
        un = [m["name"] for m in on if not m["supported"]]
        if un:
            out.append("这一局启用了会改地图、但刷图器不支持的模组：%s。" % _some(un))
        off = [m["name"] for m in on if m["supported"] and m["key"] not in ctx["keys"]]
        if ctx["post"] != "auto" and off:
            out.append("“设置 → 模组设置”没有选自动，关掉了这一局启用的 %s。" % _some(off))
        new = self._updated_between(s, ids, ctx)
        if new:
            out.append("这些模组在这一局和刷图器保存的数据之间更新过：%s。%s" % (_some(new), AGAIN))
        if ctx["manual"]:
            out.append("玩法数据库是在“设置 → 环境检测”手动指定的，可能不是这一局的数据。")
        if fp.get("state") == "unverified":
            out.append("这个版本的地图脚本还没有和游戏对比过，刷图器可能还没有跟上它的改动。")
        if bad & {"size", "terrain", "river", "cliff", "continent"}:
            out.append("地形、河流等基础部分就不同，通常是地图脚本的版本或开局设置和刷图器用的不一样。")
        elif bad:
            out.append("地形相同，只有%s不同，通常是刷图器手里的游戏数据和这一局不一样，例如开局前后更新过模组。%s"
                       % ("、".join(zh for k, zh, _c in GROUPS if k in bad), "" if new else AGAIN))
        if who:
            out.append("按同样的种子和设置抽出的领袖或城邦和这一局不同，通常是增加领袖或城邦的模组有变化。")
        out.append("如果重新开一局之后还是不一致，请点“复制详情”，把内容发给作者。")
        return out

    def _updated_between(self, s, ids, ctx):
        """Mods other than HD with data files that are newer than one of (this game, the data in use) but not than both."""
        env, info = ctx["env"], ctx["info"]
        f = env["fields"]
        try:
            user, g = f["user_dir"]["value"], f["gameplay_db"]
            saved = info.get("saved_hid") or info.get("saved_vanilla")
            t = time.mktime(time.strptime(saved["source_mtime"], "%Y-%m-%d %H:%M:%S")) if g["source"] == "saved" and saved \
                else os.path.getmtime(g["value"])
            lo, hi = sorted((t, save_time(s[1], s[2])))
            db = os.path.join(user, "Mods.sqlite")
            en, state = detect.enabled_mods(db), lastgame.group_state(db)
            out = []
            for m in (en or {}).get("mods") or []:
                p = os.path.dirname(m["path"] or "")
                if m["id"] in ids and m["id"] in (state["data"] or ()) and m["id"] != engine_env.HID_GUID and os.path.isabs(p) \
                        and any(lo + mapfp.STALE_SLACK < mapfp._file_time(x) < hi for x in _data_files(p)):
                    out.append(state["names"].get(m["id"]) or m["name"])
            return out
        except Exception:  # noqa: BLE001  (only a hint)
            return []


def _data_files(root, most=3000):
    for d, _dirs, names in os.walk(root):
        for n in names:
            if n.lower().endswith((".sql", ".xml", ".lua")):
                most -= 1
                if most < 0:
                    return
                yield os.path.join(d, n)
