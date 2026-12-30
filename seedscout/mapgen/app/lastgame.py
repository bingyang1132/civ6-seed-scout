"""Which mods the game's cache databases were built with, from the game's Modding.log (read-only).

The game rewrites Cache\\DebugGameplay.sqlite for every game it starts OR LOADS, with that game's mod set. A loaded
save (someone else's, or an old one of the player's) brings its own mod set, so maps rolled from that cache do not
match a new game started with the player's own mod group. The cache DBs hold no mod list; Modding.log does:

  Configuring game content
  Enabled Mods (in no particular order):  ...           (what was active before)
  Target Mods (in no particular order):                  (the mod set of the game being set up)
  <GUID> (<mod name>)                                    one line per mod
  ...
  Stage: Loading a save                                  (only for a loaded save; before Configure Content)
  Stage: Configure Content
  Game Mode: SINGLEPLAYER
  ...
  Saving a debug version of the gameplay database.       (the cache DB is written here)
  Stage: Initializing a new game | Stage: Unserializing Game State

The same "Saving a debug version" line also comes once at game start-up (the main-menu base DB, no Stage lines).
The last game's mod set = the Target Mods of the last "Configuring game content" block before the last DB save
that follows a "Stage: Configure Content". Log times are seconds since an arbitrary origin; they are mapped to wall
time with the log file's mtime (= the time of its last line), and the result is trusted only when the cache DB's
mtime matches the time of that save (so a log of another session never speaks for a DB it did not write).

Comparison with the mod manager (Mods.sqlite, the selected group): only mods that can change game data count
(an in-game UpdateDatabase / gameplay-script component) and only mods that declare they matter for saved games
(AffectsSavedGames=0 mods are skipped: a loaded save keeps or drops them regardless of the group). Only a LOADED save (or a game that is not single
player) is reported: a new single-player game is always set up from the selected group, and a later change of the
group is reported by the older-than-Mods.sqlite check. Prefer silence when anything is uncertain.
"""
import json
import os
import re
import sqlite3
import sys
import time

_ENGINE_PKG = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ENGINE_PKG not in sys.path:
    sys.path.append(_ENGINE_PKG)
import env as engine_env  # noqa: E402

LOG_NAME = "Modding.log"
SNAPSHOT_RECORD = "game_mods.json"     # written next to a DB snapshot (db_snapshots/<hash>/)
DB_SAVE = "Saving a debug version of the gameplay database."
# in-game component types that change the gameplay DB or the map scripts
DATA_COMPONENTS = ("UpdateDatabase", "AddGameplayScripts", "GameplayScripts")
# cache DB mtime minus the log's time of the DB save, seconds (observed: +0.1 s)
TIME_WINDOW = (-30.0, 120.0)
NAMES_SHOWN = 3

_LINE = re.compile(r"^\[(\d+(?:\.\d+)?)\]\s(.*)$")
_GUID = re.compile(r"^\{?([0-9A-Fa-f]{8}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{12})\}?\s\(.*\)\s*$")
_CACHE = {}


def _norm(mod_id):
    return (mod_id or "").strip().strip("{}").lower()


# ------------------------------------------------------------------ Modding.log
def parse_log(path):
    """-> {"game": {"mods": [ids], "loaded": bool, "mode": str, "save_ts": s} or None, "last_ts": s,
    "db_save_ts": s of the last DB save of any kind (None: none)} or None (missing / unreadable).
    game is None when the last DB save of the log is not a game's (start-up base DB) or no game was set up.
    Cached by (path, mtime, size)."""
    try:
        st = os.stat(path)
    except OSError:
        return None
    key = (os.path.normcase(os.path.abspath(path)), st.st_mtime_ns, st.st_size)
    if key in _CACHE:
        return _CACHE[key]
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            lines = f.read().splitlines()
    except OSError:
        return None
    target, section, mode, prev = None, None, "", ""
    stage, before_cc = None, None        # last Stage line; the Stage line before the pending "Configure Content"
    game, last_ts, db_save = None, None, None
    for raw in lines:
        m = _LINE.match(raw)
        if not m:
            continue
        t, s = float(m.group(1)), m.group(2)
        last_ts = t
        p, prev = prev, s
        if s == "Configuring game content":
            target, section = None, "cfg"
            continue
        if section and s.startswith("Enabled Mods ("):
            section = "enabled"
            continue
        if section and s.startswith("Target Mods ("):
            section, target = "target", []
            continue
        g = _GUID.match(s)
        if section in ("enabled", "target") and (g or s == "No active mods."):
            if g and section == "target":
                target.append(_norm(g.group(1)))
            continue
        if section in ("enabled", "target"):
            section = None
        if s.startswith("Stage: "):
            x = s[7:].strip()
            if x == "Configure Content":
                before_cc, mode = stage or "", ""
            stage = x
        elif s.startswith("Game Mode: ") and p == "Stage: Configure Content":
            mode = s[11:].strip()
        elif s == DB_SAVE:
            db_save = t
            if before_cc is not None and target is not None:
                game = {"mods": list(target), "loaded": before_cc == "Loading a save", "mode": mode, "save_ts": t}
            else:
                game = None          # start-up base DB (or a DB save we cannot attribute): no game
            before_cc, mode = None, ""
    out = {"game": game, "last_ts": last_ts, "db_save_ts": db_save, "log_mtime": st.st_mtime}
    _CACHE.clear()
    _CACHE[key] = out
    return out


def game_of_db(log_path, gameplay_db):
    """The game (parse_log's "game", plus "time": wall time of its DB save) that wrote this cache DB, or None
    when the log cannot vouch for it (no log, no game, or the DB's mtime does not match the log's DB save)."""
    p = parse_log(log_path) if log_path else None
    if not p or not p["game"] or p["last_ts"] is None:
        return None
    try:
        db_t = os.path.getmtime(gameplay_db)
    except (OSError, TypeError):
        return None
    save_t = p["log_mtime"] - (p["last_ts"] - p["game"]["save_ts"])
    if not (TIME_WINDOW[0] <= db_t - save_t <= TIME_WINDOW[1]):
        return None
    return dict(p["game"], time=time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(save_t)))


# ------------------------------------------------------------------ Mods.sqlite
def group_state(mods_sqlite):
    """Selected mod group of the mod manager -> {"group", "on": set, "off": set, "data": set or None,
    "names": {id: name}} (ids lower-case without braces; on = enabled, off = explicitly disabled, both only mods
    that are part of saved games (not AffectsSavedGames=0); data = mods with an in-game component that changes game data, None if Mods.sqlite cannot tell)
    or None (no Mods.sqlite / no selected group)."""
    if not mods_sqlite or not os.path.isfile(mods_sqlite):
        return None
    try:
        con = engine_env.connect_ro(mods_sqlite)
        try:
            g = con.execute("select ModGroupRowId, Name from ModGroups where Selected=1 order by SortIndex limit 1").fetchone()
            if not g:
                return None
            rows = con.execute(
                "select m.ModRowId, m.ModId, coalesce(i.Disabled,0), "
                "(select Value from ModProperties p where p.ModRowId=m.ModRowId and p.Name='AffectsSavedGames') "
                "from ModGroupItems i join Mods m on m.ModRowId=i.ModRowId where i.ModGroupRowId=?", (g[0],)).fetchall()
            tables = {r[0] for r in con.execute("select name from sqlite_master where type='table'")}
            data = None
            if "Components" in tables:
                q = ",".join("?" * len(DATA_COMPONENTS))
                data = {_norm(r[0]) for r in con.execute(
                    "select distinct m.ModId from Components c join Mods m on m.ModRowId=c.ModRowId "
                    "where c.ComponentType in (%s)" % q, DATA_COMPONENTS)}
            names = {}
            for mid, name, text in con.execute(
                    "select m.ModId, (select Value from ModProperties p where p.ModRowId=m.ModRowId and p.Name='Name'), "
                    "(select Text from LocalizedText t where t.ModRowId=m.ModRowId and t.Tag=(select Value from "
                    "ModProperties p where p.ModRowId=m.ModRowId and p.Name='Name') order by "
                    "case t.Locale when 'zh_Hans_CN' then 0 when 'en_US' then 1 else 2 end limit 1) from Mods m"
                    if "LocalizedText" in tables else
                    "select m.ModId, (select Value from ModProperties p where p.ModRowId=m.ModRowId and p.Name='Name'), "
                    "null from Mods m"):
                names[_norm(mid)] = clean_name(text or name) or _norm(mid)
        finally:
            con.close()
    except sqlite3.Error:
        return None
    on, off = set(), set()
    for _row, mid, disabled, affects in rows:
        # AffectsSavedGames=0: declared not to matter for a game; a loaded save keeps or drops them freely
        if str(affects if affects is not None else "1").strip().lower() in ("0", "false"):
            continue
        (off if disabled else on).add(_norm(mid))
    return {"group": g[1], "on": on, "off": off - on, "data": data, "names": names}


def clean_name(s):
    """Mod name without the game's markup ([COLOR:..], [ENDCOLOR], [ICON_..])."""
    return re.sub(r"\s+", " ", re.sub(r"\[[^\]]*\]", "", s or "")).strip()


# ------------------------------------------------------------------ comparison
def compare(game_mods, state):
    """-> {"missing": [ids], "extra": [ids]}: data-changing mods of the selected group absent from the game, and
    data-changing mods in the game that the selected group disables."""
    gm = {_norm(m) for m in game_mods or []}
    data = state.get("data")
    keep = (lambda i: i in data) if data is not None else (lambda i: True)
    return {"missing": sorted(i for i in state["on"] - gm if keep(i)),
            "extra": sorted(i for i in gm & state["off"] if keep(i))}


def check(game, mods_sqlite, source):
    """game: game_of_db() / a snapshot record (or None). -> {"status", "source", "group", "loaded", "mode", "time",
    "game_mod_count", "missing": [names], "extra": [names], "missing_n", "extra_n"}.
    status: "unknown" (no reliable record), "match", "new_game" (a new single-player game: not compared, see the
    module doc), "mismatch" (a loaded save / non-single-player game whose data-changing mods differ)."""
    out = {"status": "unknown", "source": source, "group": None, "loaded": None, "mode": None, "time": None,
           "game_mod_count": None, "missing": [], "extra": [], "missing_n": 0, "extra_n": 0}
    if not game:
        return out
    st = group_state(mods_sqlite)
    out.update(loaded=bool(game.get("loaded")), mode=game.get("mode") or "", time=game.get("time"),
               game_mod_count=len(game.get("mods") or []))
    if st is None:
        return out
    out["group"] = st["group"]
    foreign_possible = out["loaded"] or (out["mode"] not in ("", "SINGLEPLAYER"))
    if not foreign_possible:
        out["status"] = "new_game"
        return out
    d = compare(game.get("mods"), st)
    out["missing_n"], out["extra_n"] = len(d["missing"]), len(d["extra"])
    out["missing"] = [st["names"].get(i, i) for i in d["missing"]]
    out["extra"] = [st["names"].get(i, i) for i in d["extra"]]
    out["status"] = "mismatch" if d["missing"] or d["extra"] else "match"
    return out


def _few(names, n):
    return "、".join(names[:NAMES_SHOWN]) + ("等 %d 个模组" % n if n > NAMES_SHOWN else "")


def message(res):
    """Chinese warning for a mismatch, else None."""
    if not res or res.get("status") != "mismatch":
        return None
    when = " %s " % res["time"] if res.get("time") else "最近"
    game = ("%s读取的一个存档" % when) if res.get("loaded") else ("%s的一局多人游戏" % when)
    src = "游戏缓存数据库" if res.get("source") == "live" else "正在使用的保存数据"
    diff = []
    if res.get("missing_n"):
        diff.append("缺少你启用的 %s" % _few(res["missing"], res["missing_n"]))
    if res.get("extra_n"):
        diff.append("多了你没启用的 %s" % _few(res["extra"], res["extra_n"]))
    return ("%s来自%s，它的模组组合和模组管理器当前选的模组组（%s）不同：%s。可能是读了别人的存档，"
            "刷出来的图会和你自己开局对不上。请用自己的模组组合开一局新游戏（到第一回合即可），再回来点“重新检测”。"
            % (src, game, res.get("group") or "-", "；".join(diff)))


def summary(res):
    """One-line Chinese summary for the diagnostics text."""
    if not res:
        return "-"
    s = res.get("status")
    src = "缓存数据库" if res.get("source") == "live" else "保存数据"
    if s == "unknown":
        return "%s：无法从 Modding.log 确认（不比较）" % src
    kind = "读取存档" if res.get("loaded") else ("新开一局" if res.get("mode") in ("", "SINGLEPLAYER") else
                                            "%s 游戏" % res.get("mode"))
    head = "%s：%s（%s，%s 个模组）" % (src, kind, res.get("time") or "-", res.get("game_mod_count"))
    if s == "new_game":
        return head + "，按当前模组组开局（不比较）"
    if s == "match":
        return head + "，与当前模组组（%s）一致" % res.get("group")
    return head + "，与当前模组组（%s）不同：缺少 %d 个、多了 %d 个" % (res.get("group"), res.get("missing_n"),
                                                         res.get("extra_n"))


# ------------------------------------------------------------------ DB snapshots
def write_record(snapshot_dir, game):
    """Keep the game's mod set next to a DB snapshot (once; best effort)."""
    p = os.path.join(snapshot_dir or "", SNAPSHOT_RECORD)
    if not game or not snapshot_dir or os.path.isfile(p):
        return
    try:
        with open(p + ".tmp", "w", encoding="utf-8") as f:
            json.dump({"source": LOG_NAME, "time": game.get("time"), "loaded": bool(game.get("loaded")),
                       "mode": game.get("mode") or "", "mods": list(game.get("mods") or [])}, f, indent=1)
        os.replace(p + ".tmp", p)
    except OSError:
        pass


def read_record(snapshot_dir):
    """The game record kept next to a DB snapshot, or None (older snapshots have none)."""
    try:
        with open(os.path.join(snapshot_dir or "", SNAPSHOT_RECORD), encoding="utf-8") as f:
            j = json.load(f)
    except (OSError, ValueError):
        return None
    if not isinstance(j, dict) or not isinstance(j.get("mods"), list):
        return None
    return j
