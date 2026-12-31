"""Environment detection (read-only). Every function takes explicit roots so tests can use fake trees.

detect_all(overrides) -> {"fields": {name: field}, "info": {...}, "warnings": [...]}
  field = {"value": path, "source": "auto"|"manual"|"saved"|"none", "ok": bool, "checks": [{"label", "ok"}], "note"}
  info["profile"] = "hid" | "vanilla" (choose_profile: HID enabled in the game's selected mod group -> hid), with
  info["profile_data"]["ok"] = the effective gameplay DB serves that profile (classify_db).
"""
import glob
import json
import os
import re
import sqlite3
import sys
import time

CIV6_APPID = "289070"
CIV6_DIRNAME = "Sid Meier's Civilization VI"
HID_FOLDER = "Civ6HarmonyInDiversity"
HID_GUID = "521b8777-0977-4859-a5ee-3e411a732e5c"
EXE_REL = [r"Base\Binaries\Win64Steam\CivilizationVI.exe", r"Base\Binaries\Win64EOS\CivilizationVI.exe"]


# ------------------------------------------------------------------ shared with the engine
# Steam / Epic / Documents / version detection lives in mapgen/env.py (one implementation for the engine and the
# app); re-exported here under the old names.
_ENGINE_PKG = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ENGINE_PKG not in sys.path:
    sys.path.append(_ENGINE_PKG)
import env as engine_env  # noqa: E402
import lastgame  # noqa: E402  (mapgen/app/lastgame.py: the last game's mod set from Modding.log)
import mapfp  # noqa: E402  (mapgen/app/mapfp.py: map fingerprint)
import gamemodes  # noqa: E402  (mapgen/gamemodes.py: game modes a cached gameplay DB shows)

_reg_value = engine_env._reg_value
documents_dir = engine_env.documents_dir
file_version = engine_env.file_version
parse_vdf_kv = engine_env.parse_vdf_kv
_unescape = engine_env._unescape
steam_roots = engine_env.steam_roots
steam_libraries = engine_env.steam_libraries
find_steam_civ6 = engine_env.find_steam_civ6
find_epic_civ6 = engine_env.find_epic_civ6


# ------------------------------------------------------------------ checks per field
def _check(label, ok, optional=False, label_bad=None):
    """One check line. level: "ok" (✔ green), "error" (✘ red, a real problem) or "info" (○ blue: an optional or
    informational item that is absent / off; never a problem by itself). label_bad = wording when not ok."""
    ok = bool(ok)
    return {"label": label if ok or not label_bad else label_bad, "ok": ok,
            "level": "ok" if ok else ("info" if optional else "error")}


def check_game_dir(p):
    c = [_check("目录存在", p and os.path.isdir(p))]
    if c[0]["ok"]:
        c.append(_check("Base\\Assets\\Maps", os.path.isdir(os.path.join(p, "Base", "Assets", "Maps"))))
        c.append(_check("DLC\\Expansion2（风云变幻）", os.path.isdir(os.path.join(p, "DLC", "Expansion2"))))
        c.append(_check("CivilizationVI.exe", any(os.path.isfile(os.path.join(p, e)) for e in EXE_REL), True,
                        "未找到 CivilizationVI.exe（只影响显示游戏版本）"))
        b = gamecore_build(p)["status"]
        if b == "ok":
            c.append(_check("游戏版本 %s（核心文件校验一致）" % GAME_BUILD, True))
        elif b == "mismatch":
            c.append(_check("", False, False, "不是刷图器适配的 %s（核心文件校验不一致）" % GAME_BUILD))
        elif b == "missing":
            c.append(_check("", False, False, "缺少 %s（风云变幻的游戏核心文件）" % GAMECORE_NAME))
        else:
            c.append(_check("", False, True, "读不到 %s，没能确认游戏版本" % GAMECORE_NAME))
    return c


# ------------------------------------------------------------------ game build
# The engine calls functions of the game's GameCore DLL at fixed offsets that only fit one build. The authoritative
# check (native/gamecore_host.py: a hash over a few bytes at those offsets) runs after the DLL is loaded by the
# engine; gamecore_build() computes the same hash from the file on disk, so the environment check can tell before
# a run whose maps would all fail.
GAME_BUILD = "1.0.12.74"
GAMECORE_NAME = os.path.basename(engine_env.GAMECORE_REL)
_BUILD_CACHE = {}


def _build_checker():
    """native/gamecore_host.py (a sibling directory of mapgen/), imported on first use."""
    nd = os.path.join(os.path.dirname(_ENGINE_PKG), "native")
    if nd not in sys.path:
        sys.path.append(nd)
    import gamecore_host
    return gamecore_host


def _file_build_ok(path):
    """True when the DLL file is the supported build (OSError: unreadable; ValueError: not a usable PE image)."""
    g = _build_checker()
    return g.build_ok(g.build_hash_of_file(path))


def gamecore_build(game_dir):
    """Supported-build check of <game_dir>\\DLC\\Expansion2\\...\\GameCore_XP2_FinalRelease.dll from the file (the
    DLL is not loaded). Cached by (path, mtime, size).
    -> {"status": "ok" | "mismatch" | "missing" | "error" | "nogame", "dll": path or None, "error": text or None}
    mismatch also covers a file that is not a usable PE image (damaged / truncated): the engine cannot use it either."""
    if not game_dir or not os.path.isdir(game_dir):
        return {"status": "nogame", "dll": None, "error": None}
    dll = os.path.join(game_dir, engine_env.GAMECORE_REL)
    try:
        st = os.stat(dll)
    except FileNotFoundError:
        return {"status": "missing", "dll": dll, "error": None}
    except OSError as e:
        return {"status": "error", "dll": dll, "error": "%s: %s" % (type(e).__name__, e)}
    key = (os.path.normcase(os.path.abspath(dll)), st.st_mtime_ns, st.st_size)
    if key not in _BUILD_CACHE:
        try:
            res = {"status": "ok" if _file_build_ok(dll) else "mismatch", "dll": dll, "error": None}
        except ValueError as e:
            res = {"status": "mismatch", "dll": dll, "error": str(e)}
        except Exception as e:  # noqa: BLE001  (unreadable file, checker not importable ...)
            res = {"status": "error", "dll": dll, "error": "%s: %s" % (type(e).__name__, e)}
        _BUILD_CACHE[key] = res
    return dict(_BUILD_CACHE[key])


def _update_hint(platform):
    store = "Epic 游戏库" if platform == "Epic" else "Steam"
    return "请在 %s 里把文明6更新到最新版本（不要选测试分支）" % store


def build_message(build, exe_version, platform=None):
    """Chinese warning for a game build the engine cannot use, or None (ok / no game dir: reported elsewhere)."""
    s = build.get("status")
    if s == "mismatch":
        if exe_version and exe_version != GAME_BUILD:
            return ("游戏版本不是刷图器适配的 %s（检测到 %s）：刷出来的图会全部出错或与游戏不一致。%s。"
                    % (GAME_BUILD, exe_version, _update_hint(platform)))
        if exe_version:          # the program says 1.0.12.74 but the DLL differs
            return ("游戏核心文件 %s 和刷图器适配的 %s 不一致（游戏程序版本是 %s）：刷出来的图会全部出错或与游戏不一致。"
                    "文件可能被修改或损坏，请在 %s 里“验证游戏文件完整性”。"
                    % (GAMECORE_NAME, GAME_BUILD, exe_version, "Epic 游戏库" if platform == "Epic" else "Steam"))
        return ("游戏核心文件 %s 不是刷图器适配的 %s 版本（没能读出游戏程序版本）：刷出来的图会全部出错或与游戏不一致。"
                "%s；已经是最新版时请“验证游戏文件完整性”。" % (GAMECORE_NAME, GAME_BUILD, _update_hint(platform)))
    if s == "missing":
        return ("没有找到游戏核心文件 %s：刷图需要文明6 风云变幻（DLC Expansion2），否则刷出来的图会全部出错。"
                "请确认安装了风云变幻，并“验证游戏文件完整性”。" % build.get("dll"))
    if s == "error":
        return ("读不到游戏核心文件 %s（%s），没能确认游戏版本是不是刷图器适配的 %s。如果刷出来的图全部出错，"
                "请先检查游戏版本。" % (build.get("dll"), build.get("error"), GAME_BUILD))
    return None


def build_blocks_run(build):
    """True when every map of a run would fail on this build (mismatch / missing DLL). AUTOCIV_SKIP_BUILD_CHECK=1
    (the engine's own override of its build check) lets a mismatching build through."""
    s = build.get("status")
    return s == "missing" or (s == "mismatch" and os.environ.get("AUTOCIV_SKIP_BUILD_CHECK") != "1")


# ------------------------------------------------------------------ Harmony in Diversity version
# Versions the engine was compared with tile by tile against real games (the HID captures in
# mapgen/capture/captures were all played with 2.2). The modinfo version alone does not tell builds apart: HID
# changed its map scripts within 2.2. Older HID map scripts drew from Lua's own math.random, which the map seed
# does not seed, so copied seeds gave a different map (fixed in HID's map scripts by using the map RNG); such a
# script is detected directly.
HID_VERIFIED = ("2.2",)
_MATH_RANDOM_RX = re.compile(r"\bmath\.random\s*\(")
_HID_SCAN_CACHE = {}


def version_tuple(v):
    """'2.2' -> (2, 2); None when the text is not a dotted number."""
    m = re.fullmatch(r"\s*v?(\d+(?:\.\d+)*)\s*", v or "")
    return tuple(int(x) for x in m.group(1).split(".")) if m else None


def _vcmp(a, b):
    n = max(len(a), len(b))
    a, b = a + (0,) * (n - len(a)), b + (0,) * (n - len(b))
    return (a > b) - (a < b)


def hid_math_random(hid_dir):
    """Number of math.random( calls (outside -- comment lines) in HID's Maps\\**\\*.lua; cached per file state."""
    files = []
    for f in glob.glob(os.path.join(hid_dir or "", "Maps", "**", "*.lua"), recursive=True):
        try:
            st = os.stat(f)
        except OSError:
            continue
        files.append((f, st.st_mtime_ns, st.st_size))
    key = (os.path.normcase(hid_dir or ""), tuple(sorted(files)))
    if key not in _HID_SCAN_CACHE:
        n = 0
        for f, _t, _s in files:
            try:
                with open(f, encoding="utf-8", errors="replace") as fh:
                    for line in fh:
                        s = line.lstrip()
                        if not s.startswith("--"):
                            n += len(_MATH_RANDOM_RX.findall(s.split("--", 1)[0]))
            except OSError:
                pass
        _HID_SCAN_CACHE.clear()
        _HID_SCAN_CACHE[key] = n
    return _HID_SCAN_CACHE[key]


def hid_version_check(hid_dir, version):
    """-> {"version", "verified": [...], "status": "verified" | "newer" | "older" | "unknown", "math_random": n,
    "version_note": text, "notes": [Chinese warnings]}. The version number is only a hint (builds with the same number
    differ): version_note is shown next to the map fingerprint (mapfp.py) when that one is not a compared one. notes
    = reminders: map scripts that still use math.random (the old copied-seed problem)."""
    out = {"version": version, "verified": list(HID_VERIFIED), "status": "unknown", "math_random": 0,
           "version_note": "", "notes": []}
    if not hid_dir:
        return out
    vt, known = version_tuple(version), [version_tuple(v) for v in HID_VERIFIED]
    if vt is not None:
        if any(_vcmp(vt, k) == 0 for k in known):
            out["status"] = "verified"
        elif all(_vcmp(vt, k) > 0 for k in known):
            out["status"] = "newer"
            out["version_note"] = "版本 %s 比对比过的 %s 新" % (version, "、".join(HID_VERIFIED))
        else:
            out["status"] = "older"
            out["version_note"] = "版本 %s 比对比过的 %s 旧，建议更新到最新版" % (version, "、".join(HID_VERIFIED))
    out["math_random"] = n = hid_math_random(hid_dir)
    if n:
        out["notes"].append("这份和而不同是旧版本：它的地图脚本里还有 %d 处 math.random（不受地图种子控制），"
                            "这样的旧版本把种子复制进游戏也开不出同一张图，刷图结果会和游戏里不一样。"
                            "请把和而不同更新到最新版。" % n)
    return out


def check_mods_dir(p):
    c = [_check("目录存在", p and os.path.isdir(p))]
    return c


def find_hid(mods_dir, workshop_dir):
    """Folder of Harmony in Diversity: Mods\\Civ6HarmonyInDiversity, else any folder of the Mods dir or of the
    Steam Workshop dir (items are numbered folders) whose .modinfo carries HID's mod id. '' when absent."""
    try:
        e = engine_env.Env(explicit={"mods_dir": mods_dir, "workshop_dir": workshop_dir}, use_config=False)
        d = e.find_mod(HID_GUID, HID_FOLDER)
        return d if d and os.path.isdir(os.path.join(d, "Maps")) else ""
    except Exception:  # noqa: BLE001
        return ""


def check_workshop_dir(p):
    # optional: only needed for map-changing Workshop mods (Sukritact's Oceans ...)
    c = [_check("目录存在", p and os.path.isdir(p), True, "目录不存在（可选：只有用到工坊里改地图的模组时才需要）")]
    if c[0]["ok"]:
        c.append(_check("含工坊条目", any(n.isdigit() for n in os.listdir(p)), True, "没有工坊条目（可选）"))
    return c


def check_user_dir(p):
    c = [_check("目录存在", p and os.path.isdir(p))]
    if c[0]["ok"]:
        c.append(_check("Mods.sqlite", os.path.isfile(os.path.join(p, "Mods.sqlite")), True,
                        "没有 Mods.sqlite（无法判断启用了哪些模组，“自动”模组设置按全部关闭处理）"))
        c.append(_check("Cache 目录", os.path.isdir(os.path.join(p, "Cache"))))
    return c


def _sqlite_tables(p):
    try:
        con = engine_env.connect_ro(p)
        try:
            return {r[0] for r in con.execute("select name from sqlite_master where type='table'")}
        finally:
            con.close()
    except sqlite3.Error:
        return set()


def check_gameplay_db(p):
    c = [_check("文件存在", p and os.path.isfile(p))]
    if c[0]["ok"]:
        t = _sqlite_tables(p)
        c.append(_check("Civilizations / Leaders 表", {"Civilizations", "Leaders", "Terrains"} <= t))
        kind = classify_db(p)
        if kind == "hid":
            c.append(_check("含和而不同（HD_ 表）", True))
        elif kind == "vanilla":
            c.append(_check("风云变幻原版数据（不含和而不同）", True))
        else:
            c.append(_check("", False, True, "既不是和而不同也不是风云变幻的一局（多半是游戏停在主菜单时写的基础数据），"
                                             "不能用来刷图"))
    return c


def has_hid(p):
    """True when this gameplay DB was written by a game with Harmony in Diversity enabled (HD_ tables)."""
    return bool(p) and os.path.isfile(p) and any(x.startswith("HD_") for x in _sqlite_tables(p))


# Gathering Storm ruleset marker of a gameplay DB. The game rewrites Cache\DebugGameplay.sqlite with the ruleset of
# what it loads: at the main menu a small base-game DB (RULESET_STANDARD: 18 full civs, Features without volcanoes,
# no Leaders_XP2 / Maps_XP2 tables, although the base schema already has Civics_XP2 / Technologies_XP2), after a
# game is started the ruleset of that game. Only the Expansion2 ruleset loads Expansion2_GameCapabilities.xml
# (CAPABILITY_WORLD_CLIMATE) and the Expansion2 schema (Leaders_XP2 with OceanStart, Maps_XP2), so all three
# together mark a Gathering Storm game; a Rise and Fall game has neither.
GS_TABLES = ("Leaders_XP2", "Maps_XP2", "GameCapabilities")
GS_CAPABILITY = "CAPABILITY_WORLD_CLIMATE"
PROFILES = ("hid", "vanilla")
PROFILE_ZH = {"hid": "和而不同", "vanilla": "原版（风云变幻，试验性）"}


def is_gs_ruleset(p):
    """True when this gameplay DB holds a Gathering Storm (Expansion2 ruleset) game, see GS_TABLES."""
    if not p or not os.path.isfile(p) or not set(GS_TABLES) <= _sqlite_tables(p):
        return False
    try:
        con = engine_env.connect_ro(p)
        try:
            return con.execute("select 1 from GameCapabilities where GameCapability=?", (GS_CAPABILITY,)).fetchone() is not None
        finally:
            con.close()
    except sqlite3.Error:
        return False


def classify_db(p):
    """Data profile a gameplay DB can serve: "hid" (HD_ tables), "vanilla" (Gathering Storm ruleset without HD_
    tables), "base" (any other ruleset, e.g. the main-menu base-game DB) or "" (missing / unreadable)."""
    if not p or not os.path.isfile(p):
        return ""
    t = _sqlite_tables(p)
    if not t:
        return ""
    if any(x.startswith("HD_") for x in t):
        return "hid"
    return "vanilla" if is_gs_ruleset(p) else "base"


def has_vanilla(p):
    """True when this gameplay DB is usable for the vanilla profile (Gathering Storm, no Harmony in Diversity)."""
    return classify_db(p) == "vanilla"


def choose_profile(hid_dir, enabled, hid_items=None):
    """Data profile from the game's mod manager state -> (profile, reason).
    hid: HID found on disk and enabled in the selected mod group (or the mod manager state is unknown: no
    Mods.sqlite; the old behaviour); vanilla: HID not installed, or installed but not enabled."""
    if not hid_dir:
        return "vanilla", "没有找到和而不同（本地 Mods 和创意工坊里都没有）"
    if enabled is None:
        return "hid", "找到了和而不同，但读不到游戏的模组管理器状态（Mods.sqlite），按启用处理"
    main_on = any(h.get("main") and h.get("enabled") for h in hid_items or [])
    if main_on:
        return "hid", "和而不同在当前模组组（%s）里已启用" % enabled.get("group")
    return "vanilla", "和而不同在当前模组组（%s）里没有启用" % enabled.get("group")


def saved_dbs(home, kind):
    """Newest DB snapshot in <home>/db_snapshots whose gameplay DB serves the profile `kind` ("hid" / "vanilla",
    classify_db). -> {"gameplay_db", "config_db", "created", "source_mtime", "kind"} or None."""
    best = None
    for side in glob.glob(os.path.join(home or "", "db_snapshots", "*", "snapshot.json")):
        d = os.path.dirname(side)
        g, c = os.path.join(d, "DebugGameplay.sqlite"), os.path.join(d, "DebugConfiguration.sqlite")
        if not (os.path.isfile(g) and os.path.isfile(c)):
            continue
        try:
            with open(side, encoding="utf-8") as f:
                j = json.load(f)
        except (OSError, ValueError):
            continue
        created, played = str(j.get("created") or ""), ((j.get("sources") or {}).get("gameplay_db") or {}).get("mtime")
        if (best is None or (created, played or "") > (best["created"], best["source_mtime"] or "")) and classify_db(g) == kind:
            best = {"gameplay_db": g, "config_db": c, "created": created, "kind": kind, "source_mtime": played}
    return best


def saved_hid_dbs(home):
    """Newest DB snapshot in <home>/db_snapshots whose gameplay DB contains HID (see saved_dbs)."""
    return saved_dbs(home, "hid")


def saved_vanilla_dbs(home):
    """Newest DB snapshot in <home>/db_snapshots holding a Gathering Storm game without HID (see saved_dbs)."""
    return saved_dbs(home, "vanilla")


_REMEMBERED = {}        # (path, mtime, size) of a live gameplay DB -> folder of its copy
_SETTLED = set()        # the same keys: unchanged for some seconds, as datawatch.py saw it


def db_key(p):
    st = os.stat(p)
    return (p, st.st_mtime, st.st_size)


def whole_db(p):
    """False for an SQLite file that is still being written: a journal beside it, or not the size its header says."""
    try:
        if any(os.path.exists(p + x) and os.path.getsize(p + x) for x in ("-journal", "-wal")):
            return False
        with open(p, "rb") as f:
            h = f.read(100)
        page = int.from_bytes(h[16:18], "big")
        size = (65536 if page == 1 else page) * int.from_bytes(h[28:32], "big")
        return h[:16] == b"SQLite format 3\0" and 0 < size == os.path.getsize(p)
    except OSError:
        return False


def remember_dbs(gameplay_db, config_db, home, game=None):
    """Keep a copy of the live cache DBs while they hold a usable game (HID or vanilla Gathering Storm, the caller
    checks): the game overwrites them with base-game data as soon as it is started again (main menu), and the
    roller then falls back to this copy (saved_dbs). Once per (file, mtime); files younger than 20 s are left for
    the next call (the game may still be writing), unless datawatch.py saw them unchanged for some seconds. game: the game that wrote the DBs (lastgame.game_of_db), kept
    next to the copy so the copy's mod set can still be checked later."""
    return remember_hid_dbs(gameplay_db, config_db, home, game)


def _played_again(d, mtime, game):
    """A game with exactly the data of an older kept copy (snapshot_dbs then returns that copy): give it the time of the
    new game, else it would not be the newest copy and would count as older than an update made in between."""
    side, now = os.path.join(d, "snapshot.json"), time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(mtime))
    with open(side, encoding="utf-8") as f:
        j = json.load(f)
    src = (j.get("sources") or {}).get("gameplay_db") or {}
    if now <= str(src.get("mtime") or ""):
        return
    j["sources"] = dict(j.get("sources") or {}, gameplay_db=dict(src, mtime=now))
    j["created"] = time.strftime("%Y-%m-%d %H:%M:%S")
    with open(side + ".tmp", "w", encoding="utf-8") as f:
        json.dump(j, f, indent=1)
    if game and os.path.isfile(os.path.join(d, lastgame.SNAPSHOT_RECORD)):
        os.remove(os.path.join(d, lastgame.SNAPSHOT_RECORD))        # written again for the new game by the caller
    os.replace(side + ".tmp", side)


def remember_hid_dbs(gameplay_db, config_db, home, game=None):
    """Keep a copy of the live cache DBs (old name of remember_dbs; the copy is the same for both profiles).
    Once per (file, mtime); files younger than 20 s are left for the next call (the game may still be writing)."""
    try:
        key = db_key(gameplay_db)
        if key in _REMEMBERED:                  # the game's log may have been written out only after the copy
            lastgame.write_record(_REMEMBERED[key], game)
            return
        if (key not in _SETTLED and time.time() - key[1] < 20) or not whole_db(gameplay_db) or not whole_db(config_db or ""):
            return
        snap = engine_env.snapshot_dbs(engine_env.Env(explicit={"gameplay_db": gameplay_db, "config_db": config_db}),
                                       root=os.path.join(home, "db_snapshots"))
        _played_again(snap["dir"], key[1], game)
        _REMEMBERED[key] = snap["dir"]
        lastgame.write_record(snap.get("dir"), game)
    except Exception:  # noqa: BLE001  (best effort: a failed copy only means no fallback later)
        pass


def check_config_db(p):
    c = [_check("文件存在", p and os.path.isfile(p))]
    if c[0]["ok"]:
        c.append(_check("MapSizes 表", "MapSizes" in _sqlite_tables(p)))
    return c


def check_engine_dir(p):
    c = [_check("目录存在", p and os.path.isdir(p))]
    if c[0]["ok"]:
        for f in ("session.py", os.path.join("setup", "resolve_players.py"), os.path.join("scout", "analyze.py")):
            c.append(_check(f, os.path.isfile(os.path.join(p, f))))
    return c


def check_python(p):
    return [_check("文件存在", p and os.path.isfile(p))]


def check_dir_writable(p):
    return [_check("目录存在或可创建", bool(p) and (os.path.isdir(p) or os.path.isdir(os.path.dirname(p))))]


def check_captures_dir(p):
    # optional: only the 一键验证 page uses it
    c = [_check("目录存在", p and os.path.isdir(p), True, "目录不存在（可选：只用于一键验证）")]
    if c[0]["ok"]:
        c.append(_check("含采集（capture.json）", bool(glob.glob(os.path.join(p, "*", "capture.json"))), True,
                        "还没有采集（可选：只用于一键验证）"))
    return c


CHECKS = {"game_dir": check_game_dir, "mods_dir": check_mods_dir, "workshop_dir": check_workshop_dir,
          "user_dir": check_user_dir, "gameplay_db": check_gameplay_db, "config_db": check_config_db,
          "engine_dir": check_engine_dir, "python_exe": check_python, "runs_dir": check_dir_writable,
          "captures_dir": check_captures_dir}

# fields the roller works without (their absence is shown as "info", not as an error)
OPTIONAL_FIELDS = ("workshop_dir", "captures_dir")

FIELD_LABELS = {"game_dir": "文明6 安装目录", "mods_dir": "本地 Mods 目录", "workshop_dir": "Steam 创意工坊目录（289070）",
                "user_dir": "游戏用户数据目录（Mods.sqlite、Cache）", "gameplay_db": "玩法数据库 DebugGameplay.sqlite",
                "config_db": "配置数据库 DebugConfiguration.sqlite", "engine_dir": "刷图引擎目录（mapgen）",
                "python_exe": "引擎用的 Python", "runs_dir": "刷图结果保存目录", "captures_dir": "实机采集目录（一键验证）"}


# ------------------------------------------------------------------ mods
def enabled_mods(mods_sqlite):
    """Enabled mods per the game's mod manager (Mods.sqlite, read-only): the selected ModGroup's items that are
    not Disabled. -> {"group": name, "mods": [{"id", "name", "path"}]} or None."""
    if not mods_sqlite or not os.path.isfile(mods_sqlite):
        return None
    try:
        con = engine_env.connect_ro(mods_sqlite)
        try:
            g = con.execute("select ModGroupRowId, Name from ModGroups where Selected=1 order by SortIndex limit 1").fetchone()
            if not g:
                return None
            rows = con.execute(
                "select m.ModId, (select Value from ModProperties p where p.ModRowId=m.ModRowId and p.Name='Name'), s.Path "
                "from ModGroupItems i join Mods m on m.ModRowId=i.ModRowId "
                "left join ScannedFiles s on s.ScannedFileRowId=m.ScannedFileRowId "
                "where i.ModGroupRowId=? and coalesce(i.Disabled,0)=0", (g[0],)).fetchall()
        finally:
            con.close()
    except sqlite3.Error:
        return None
    return {"group": g[1], "mods": [{"id": r[0].strip("{}").lower(), "name": _clean_name(r[1]), "path": r[2]} for r in rows]}


def dlc_mod_ids(mods_sqlite):
    """Ids of the game's own DLC packs in the mod manager's list (read-only): always on, never items of a mod group,
    while the game's saved configurations do list them."""
    try:
        con = engine_env.connect_ro(mods_sqlite)
        try:
            return {r[0].strip("{}").lower() for r in con.execute(
                "select m.ModId from Mods m join ScannedFiles s on s.ScannedFileRowId=m.ScannedFileRowId "
                "where replace(s.Path, '\\', '/') like '%../DLC/%'") if r[0]}
        finally:
            con.close()
    except (sqlite3.Error, OSError):
        return set()


def _clean_name(s):
    return re.sub(r"\[[A-Z_]+\]", "", s or "").strip()


def load_postpass_registry(engine_dir):
    """mapgen/postpass.py's registry (POSTPASS_MODS = modelled, KNOWN_UNSUPPORTED = map-affecting, not modelled),
    read defensively at call time: the file is loaded as a private module object (not put in sys.modules, so a
    later edit is picked up next time); on any failure (syntax error mid-edit, missing numpy ...) the literal
    entries are extracted by regex instead. -> {"supported": [...], "unsupported": [...], "error": str|None}"""
    out = {"supported": [], "unsupported": [], "error": None}
    p = os.path.join(engine_dir or "", "postpass.py")
    try:
        import importlib.util
        spec = importlib.util.spec_from_file_location("_autociv_postpass_probe", p)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        keep = ("key", "name", "guid", "workshop_id", "note")
        lists = ("scripts", "includes", "hid_before")       # for the map fingerprint (mapfp.py)
        out["supported"] = [dict({k: str(e[k]) for k in keep if e.get(k) is not None},
                                 **{k: [str(x) for x in e[k]] for k in lists if e.get(k)})
                            for e in getattr(mod, "POSTPASS_MODS", [])]
        out["unsupported"] = [{k: str(e[k]) for k in keep if e.get(k) is not None}
                              for e in getattr(mod, "KNOWN_UNSUPPORTED", [])]
        if out["supported"] or out["unsupported"]:
            return out
    except Exception:  # noqa: BLE001  fall back to text parsing
        pass
    try:
        with open(p, encoding="utf-8") as f:
            src = f.read()
    except OSError as e:
        out["error"] = "postpass.py 不可读: %s" % e
        return out
    for name, dest in (("POSTPASS_MODS", "supported"), ("KNOWN_UNSUPPORTED", "unsupported")):
        m = re.search(r"^%s\s*=\s*\[(.*?)^\]" % name, src, re.S | re.M)
        if not m:
            continue
        for block in re.split(r"^\s{4}\{", m.group(1), flags=re.M)[1:]:
            e = {}
            for k in ("key", "name", "guid", "workshop_id", "note"):
                mm = re.search(r'"%s"\s*:\s*"([^"]*)"' % k, block)
                if mm:
                    e[k] = mm.group(1)
            mm = re.search(r'"note"\s*:\s*\((.*?)\)\s*,\s*$', block, re.S | re.M)
            if mm:
                e["note"] = "".join(re.findall(r'"([^"]*)"', mm.group(1)))
            if e.get("key"):
                out[dest].append(e)
    if not out["supported"] and not out["unsupported"]:
        out["error"] = "postpass.py 中没有找到登记表"
    return out


def map_mod_status(registry, workshop_dir, mods_dir, enabled):
    """Per registry entry: present on disk (workshop/<id> or a Mods folder holding its GUID) and enabled."""
    en_ids = {m["id"] for m in (enabled or {}).get("mods", [])}
    res = []
    for kind in ("supported", "unsupported"):
        for e in registry.get(kind, []):
            present = None
            if workshop_dir and e.get("workshop_id") and os.path.isdir(os.path.join(workshop_dir, e["workshop_id"])):
                present = os.path.join(workshop_dir, e["workshop_id"])
            res.append({"key": e["key"], "name": e.get("name") or e["key"], "workshop_id": e.get("workshop_id"),
                        "guid": e.get("guid"), "supported": kind == "supported", "note": e.get("note"),
                        "present": bool(present), "path": present,
                        "enabled": None if enabled is None else (e.get("guid", "").lower() in en_ids)})
    return res


def hid_related(mods_dir, enabled, hid_dir=""):
    """HID main mod (hid_dir: wherever it was found, Mods or Workshop) + HD_* companion folders in the Mods dir,
    with enabled state when known."""
    out = []
    en_paths = {os.path.normcase(os.path.dirname(os.path.normpath(m["path"] or ""))) for m in (enabled or {}).get("mods", [])}
    en_ids = {m["id"] for m in (enabled or {}).get("mods", [])}
    main = os.path.normcase(os.path.normpath(hid_dir)) if hid_dir else ""
    cands = [hid_dir] if hid_dir else []
    if mods_dir and os.path.isdir(mods_dir):
        cands += [os.path.join(mods_dir, n) for n in sorted(os.listdir(mods_dir)) if n.startswith("HD_")]
    for d in cands:
        n = os.path.basename(os.path.normpath(d))
        if not os.path.isdir(d):
            continue
        if main and os.path.normcase(os.path.normpath(d)) == main and n != HID_FOLDER:
            n = "%s（创意工坊 %s）" % (HID_FOLDER, n) if n.isdigit() else n
        mi = glob.glob(os.path.join(d, "*.modinfo"))
        ver = None
        if mi:
            try:
                with open(mi[0], encoding="utf-8-sig", errors="replace") as f:
                    m = re.search(r'<Mod[^>]*\sversion="([^"]+)"', f.read())
                    ver = m.group(1) if m else None
            except OSError:
                pass
        out.append({"folder": n, "modinfo": bool(mi), "version": ver, "path": d,
                    "main": bool(main) and os.path.normcase(os.path.normpath(d)) == main,
                    "enabled": None if enabled is None else (os.path.normcase(os.path.normpath(d)) in en_paths or
                                                              # the main mod also by its mod id: the scanned path of a
                                                              # Workshop item may be spelled differently
                                                              (bool(main) and os.path.normcase(os.path.normpath(d)) == main
                                                               and HID_GUID in en_ids))})
    return out


# ------------------------------------------------------------------ main entry
def auto_paths(engine_dir_default, steam_root_list=None, epic_manifest_dir=None, local_appdata=None, documents=None):
    """Auto-detected values for every field (may be '' when not found) + info about how they were found
    (game / Mods / Workshop / user dir / cache DBs: mapgen/env.autodetect, the engine's own detection)."""
    vals, info = engine_env.autodetect(steam_root_list=steam_root_list, epic_manifest_dir=epic_manifest_dir,
                                       local_appdata=local_appdata, documents=documents)
    eng = engine_dir_default
    cap = os.path.join(eng, "capture", "captures")
    vals.update({"engine_dir": eng, "python_exe": sys.executable, "runs_dir": "", "captures_dir": cap})
    return vals, info


def resolve(cfg_paths, auto, home):
    """Effective value per field: manual override if set, else auto. runs_dir defaults to <home>/runs."""
    eff = {}
    for k in CHECKS:
        man = (cfg_paths or {}).get(k) or ""
        if man:
            eff[k] = (man, "manual")
        elif k == "runs_dir":
            eff[k] = (os.path.join(home, "runs"), "auto")
        elif k == "captures_dir" and not (auto.get(k) and os.path.isdir(auto[k])):
            # engine/capture/captures exists only in a development tree; a packaged install keeps captures
            # in the app home (the program folder is never written)
            eff[k] = (os.path.join(home, "captures"), "auto")
        elif auto.get(k):
            eff[k] = (auto[k], "auto")
        else:
            eff[k] = ("", "none")
    return eff


def _mtime(p):
    try:
        return os.path.getmtime(p)
    except OSError:
        return None


def _fmt(t):
    return time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(t)) if t else None


def detect_all(cfg_paths, engine_dir_default, home, **auto_kw):
    auto, info = auto_paths(engine_dir_default, **auto_kw)
    eff = resolve(cfg_paths, auto, home)
    # data profile (hid / vanilla) from the game's mod manager: HID enabled in the selected mod group -> hid
    user = eff["user_dir"][0]
    mods_sqlite = os.path.join(user, "Mods.sqlite") if user else None
    en = enabled_mods(mods_sqlite)
    info["hid_dir"] = find_hid(eff["mods_dir"][0], eff["workshop_dir"][0])
    info["hid"] = hid_related(eff["mods_dir"][0], en, info["hid_dir"])
    profile, why = choose_profile(info["hid_dir"], en, info["hid"])
    info["profile"], info["profile_reason"], info["profile_zh"] = profile, why, PROFILE_ZH[profile]
    info["experimental"] = profile == "vanilla"
    # The live cache DB is used while it holds a game of the active profile (and a copy of every usable game,
    # HID or vanilla, is kept); otherwise (game sitting in the main menu, or the last game was played with the
    # other mod set) the newest kept copy of the active profile is used. A manually set path is never replaced.
    saved, live_g = None, eff["gameplay_db"]
    live_kind = classify_db(live_g[0]) if live_g[0] else ""
    # the game that wrote the live cache DB, when the game's Modding.log can vouch for it (mod set, loaded save?)
    live_game = (lastgame.game_of_db(os.path.join(user, "Logs", lastgame.LOG_NAME), live_g[0])
                 if user and live_g[0] and live_g[1] != "manual" else None)
    if live_g[1] != "manual":
        if live_kind in PROFILES and eff["config_db"][0]:
            remember_dbs(live_g[0], eff["config_db"][0], home, live_game)
        if live_kind != profile:
            saved = saved_dbs(home, profile)
            if saved:
                eff["gameplay_db"] = (saved["gameplay_db"], "saved")
                if eff["config_db"][1] != "manual":
                    eff["config_db"] = (saved["config_db"], "saved")
    eff_kind = classify_db(eff["gameplay_db"][0]) if eff["gameplay_db"][0] else ""
    info["profile_data"] = {"kind": eff_kind, "ok": eff_kind == profile or eff["gameplay_db"][1] == "manual",
                            "source": eff["gameplay_db"][1], "live_kind": live_kind}
    fields = {}
    for k, (v, src) in eff.items():
        checks = CHECKS[k](v) if v else [_check("未设置", False, k in OPTIONAL_FIELDS,
                                                 "未设置（可选）" if k in OPTIONAL_FIELDS else None)]
        fields[k] = {"label": FIELD_LABELS[k], "value": v, "auto": auto.get(k, ""), "source": src,
                     "checks": checks, "ok": all(c["ok"] for c in checks[:1]) and bool(v),
                     "optional": k in OPTIONAL_FIELDS,
                     "complete": all(c["ok"] for c in checks if c["level"] != "info")}
    warnings = []
    gd = eff["game_dir"][0]
    exe = next((os.path.join(gd, e) for e in EXE_REL if gd and os.path.isfile(os.path.join(gd, e))), None)
    info["game_version"] = file_version(exe) if exe else None
    info["game_build"] = dict(gamecore_build(gd), expected=GAME_BUILD)
    bm = build_message(info["game_build"], info["game_version"], info.get("platform"))
    if bm:
        warnings.append(bm)
    user = eff["user_dir"][0]
    mods_sqlite = os.path.join(user, "Mods.sqlite") if user else None
    t_mods = _mtime(mods_sqlite) if mods_sqlite else None
    dbs, stale = {}, set()
    for k in ("gameplay_db", "config_db"):
        t = _mtime(eff[k][0]) if eff[k][0] else None
        dbs[k] = {"path": eff[k][0], "mtime": _fmt(t), "age_hours": round((time.time() - t) / 3600, 1) if t else None}
        if t and t_mods and t < t_mods - 60 and eff[k][1] != "saved":
            stale.add(k)
            warnings.append("%s（%s）早于 Mods.sqlite（%s）：上次开局之后改过模组设置，数据库可能不是当前模组组合。%s"
                            "请进游戏开一局（到第一回合即可）再回来刷新。" % (FIELD_LABELS[k], _fmt(t), _fmt(t_mods),
                                                           mapfp.WHY if k == "gameplay_db" else ""))
    info["databases"] = dbs
    # mod set of the game behind the effective gameplay DB vs the selected mod group (a loaded save brings its own)
    src = eff["gameplay_db"][1]
    if src == "saved":
        info["last_game"] = lastgame.check(lastgame.read_record(os.path.dirname(eff["gameplay_db"][0])),
                                           mods_sqlite, "saved")
    else:
        info["last_game"] = lastgame.check(live_game if src != "manual" else None, mods_sqlite, "live")
    info["last_game_text"] = lastgame.summary(info["last_game"])
    lm = lastgame.message(info["last_game"])
    if lm and "gameplay_db" not in stale:       # the older-than-Mods.sqlite reminder already says "start a game"
        warnings.append(lm)
    info["saved_hid"] = saved if profile == "hid" else None
    info["saved_vanilla"] = saved if profile == "vanilla" else None
    live_ok = live_g[1] != "manual" and live_g[0] and os.path.isfile(live_g[0])
    if profile == "hid":
        if saved:
            warnings.append("游戏当前的缓存数据库不含和而不同（游戏停在主菜单，或最近一局没有启用和而不同），已改用上次保存的"
                            "和而不同数据（来自 %s 的一局）。如果之后改过模组组合，请用新组合开一局（到第一回合即可）再回来刷新。"
                            % (saved["source_mtime"] or saved["created"]))
        elif live_ok and live_kind != "hid":
            warnings.append("游戏当前的缓存数据库不含和而不同（游戏停在主菜单，或最近一局没有启用和而不同），也没有保存过和而不同数据："
                            "现在不能刷图。请启用和而不同开一局（到第一回合即可），再回来点“重新检测”。")
    else:
        warnings.append("当前是原版模式（%s）：使用游戏自带的风云变幻地图脚本和原版数据。原版模式是试验性的，"
                        "已和实机逐格对比过 2 局（大陆、小），完全一致；其他地图和尺寸还没有对比过。" % why)
        if saved:
            warnings.append("游戏当前的缓存数据库不是原版风云变幻的一局（游戏停在主菜单，或最近一局启用了和而不同），已改用上次保存的"
                            "原版数据（来自 %s 的一局）。如果之后改过模组组合，请用新组合开一局（到第一回合即可）再回来刷新。"
                            % (saved["source_mtime"] or saved["created"]))
        elif live_ok and live_kind != "vanilla":
            warnings.append("游戏当前的缓存数据库不是原版风云变幻的一局（游戏停在主菜单，或最近一局启用了和而不同），也没有保存过"
                            "原版数据：现在不能刷图。请在不启用和而不同的情况下（用现在的模组组合）选“风云变幻”规则开一局"
                            "（到第一回合即可），再回来点“重新检测”。")
    info["game_modes"] = game_modes_info(eff["gameplay_db"][0], profile, eff["game_dir"][0])
    if info["game_modes"]["note"]:
        warnings.append(info["game_modes"]["note"])
    info["mods_sqlite_mtime"] = _fmt(t_mods)
    info["enabled_group"] = en["group"] if en else None
    info["enabled_mod_count"] = len(en["mods"]) if en else None
    info["enabled_mod_ids"] = [m["id"] for m in en["mods"]] if en else None
    if not info["hid_dir"]:
        warnings.append("没有找到和而不同：本地 Mods 目录和 Steam 创意工坊目录里都没有，所以按原版模式刷图。要刷和而不同的图，"
                        "请先订阅并启用和而不同；如果已经订阅，请在上面手动填写“Steam 创意工坊目录”（…\\steamapps\\workshop\\content\\289070）。")
    elif en is not None and profile == "vanilla":
        warnings.append("和而不同在当前模组组（%s）里没有启用，所以按原版模式刷图。要刷和而不同的图，请在游戏的模组管理器里启用它。"
                        % en["group"])
    main = next((h for h in info["hid"] if h.get("main")), None)
    info["hid_check"] = hid_version_check(info["hid_dir"], main.get("version") if main else None)
    if profile == "hid":      # the HID version matters only when its map scripts and data are used
        warnings.extend(info["hid_check"]["notes"])
    reg = load_postpass_registry(eff["engine_dir"][0])
    info["registry_error"] = reg["error"]
    info["map_mods"] = map_mod_status(reg, eff["workshop_dir"][0], eff["mods_dir"][0], en)
    info["map_fp"] = map_fingerprint(eff, info, profile, reg, saved)
    # one "start a game" reminder is enough
    warnings.extend(w for w in info["map_fp"]["warnings"]
                    if not (info["map_fp"]["state"] == "stale" and "gameplay_db" in stale and w == info["map_fp"]["warnings"][0]))
    info["engine_builtin"] = engine_builtin_paths(eff["engine_dir"][0])
    for k in ("game_dir", "mods_dir", "gameplay_db"):
        if not fields[k]["ok"]:
            warnings.append("%s 未找到，请手动填写。" % FIELD_LABELS[k])
    return {"fields": fields, "info": info, "warnings": warnings}


def map_fingerprint(eff, info, profile, reg, saved):
    """mapfp.check for the paths in use. Reminders only: a failure here must not stop anything."""
    try:
        g, src = eff["gameplay_db"]
        # when the game wrote the data: the live cache file's time, or that of the game a kept copy came from; a DB set
        # by hand is trusted
        t = None
        if src == "saved" and saved:
            try:
                t = time.mktime(time.strptime(saved["source_mtime"] or saved["created"], "%Y-%m-%d %H:%M:%S"))
            except (TypeError, ValueError):
                t = None
        elif src != "manual" and g:
            t = _mtime(g)
        en = info.get("enabled_mod_ids")
        r = mapfp.check(profile, eff["game_dir"][0], info["hid_dir"] if profile == "hid" else "", eff["mods_dir"][0],
                        eff["workshop_dir"][0], g, reg["supported"], None if en is None else {x.lower() for x in en}, t)
        note = (info.get("hid_check") or {}).get("version_note")
        if profile == "hid" and note and r["state"] == "unverified":
            r["text"] += "（%s）" % note
        return r
    except Exception as e:  # noqa: BLE001
        return {"profile": profile, "maps": None, "post": {}, "data": None, "auto": [], "id": None, "state": "unknown",
                "verified": False, "text": "没能算出地图指纹（%s）" % type(e).__name__, "warnings": [], "newer": [],
                "unregistered": []}


def game_modes_info(gameplay_db, profile, game_dir):
    """Game modes the game behind the gameplay DB in use had on (as far as its data shows them: each mode adds its own
    rows), for 设置 → 环境检测. In the HD profile the map-affecting ones are ignored when generating."""
    try:
        have = gamemodes.detect(gameplay_db) if gameplay_db else {}
    except Exception:  # noqa: BLE001
        have = {}
    on = [m for m in gamemodes.MODES if have.get(m["key"])]
    out = {"in_db": [m["key"] for m in on],
           "text": "、".join(m["zh"] + ("" if m["affects_map"] else "（不影响地图）") for m in on) or "无",
           "map": [m["key"] for m in on if m["affects_map"]], "note": "", "unavailable": ""}
    if profile != "vanilla" and out["map"]:
        out["note"] = ("上一局开了%s：和而不同模式不支持游戏模式，刷图时按关闭处理（从内存里的数据副本去掉这些模式的内容，"
                       "不改游戏的缓存文件）。" % gamemodes.describe(out["map"]))
    elif profile == "vanilla":
        miss = [m for m in gamemodes.map_modes("vanilla")
                if not have.get(m["key"]) and gamemodes.missing_files(m, game_dir)]
        if miss:
            out["unavailable"] = "这台电脑上不能刷带%s的图：%s" % (
                "、".join(m["zh"] for m in miss), "；".join(gamemodes.unavailable_text(m) for m in miss))
    return out


def engine_builtin_paths(engine_dir):
    """What the engine itself resolves (mapgen/env.py: env AUTOCIV_* > config.json > auto-detection) for each
    location, so the UI can show whether engine and app agree. The engine has no hard-coded machine paths."""
    out = []
    try:
        e = engine_env.Env()
        for k in engine_env.FIELDS:
            v = e.get(k)
            out.append({"file": "env.py", "name": k, "value": v, "source": e.source(k),
                        "exists": bool(v) and os.path.exists(v)})
    except Exception as ex:  # noqa: BLE001
        out.append({"file": "env.py", "name": "error", "value": str(ex), "exists": False})
    return out
