"""Game modes of the game's setup screen ("游戏模式": Apocalypse, Secret Societies, Monopolies, ...) as far as they matter
for map generation. Data-declared registry (like postpass.POSTPASS_MODS), standard library only; used by session.py /
roll.py (parse, apply), capture/collect.py (keys of the captured config ids) and the app (catalog, detection,

What the game does. A game mode is a boolean game-configuration value (GAMEMODE_<X>, ConfigurationGroup "Game").
The DLC pack that owns it loads extra gameplay XML only when it is on (modinfo criteria ConfigurationValueMatches
GAMEMODE_<X> = 1), so the cached gameplay DB (DebugGameplay.sqlite) of a game shows which modes that game had. Of the
game's own modes only two change the map:
  * Apocalypse (天启模式, often called 末日): DLC/GranColombia_Maya, component GranColombiaMayaGameplay_MODE (criteria
    RULESET_EXPANSION_2 + GAMEMODE_APOCALYPSE) adds GameCapabilities CAPABILITY_MEGADISASTERS
    (GranColombia_Maya_GameCapabilities.xml). The Gathering Storm TerrainGenerator.lua (DLC/Expansion2/Maps/Utility,
    line 360) then sets iDesiredVolcanoes = iDesiredVolcanoes * 2 + 2: more volcanoes, and every map-RNG draw after
    the terrain stage shifts. The same component adds FEATURE_COMET_LAKE (GranColombia_Maya_Features_MODE.xml, not a
    natural wonder; placed by meteor events during the game, never by the map scripts).
  * Secret Societies (秘密结社模式): DLC/Ethiopia, components EthiopiaGameplayXP{1,2}_MODE add RESOURCE_LEY_LINE
    (Ethiopia_SecretSocieties_MODE.xml: class RESOURCECLASS_LEY_LINE, Frequency 10, valid on flat and hill desert /
    plains / grass / tundra) and CAPABILITY_SECRETSOCIETIES. The map scripts react to the row, not to a capability:
    ResourceGenerator:__GetOtherResources treats every class other than STRATEGIC / LUXURY / ARTIFACT as "other"
    (bonus), so ley lines are scattered like a bonus resource with frequency 10 (this changes the whole bonus pass),
    and AssignStartingPlots:__AddLeyLine puts one more next to every major start (1 map-RNG draw per major).
Every other mode (Monopolies and Corporations, Heroes and Legends, Barbarian Clans, Dramatic Ages, Zombie Defense,
Tech and Civic Shuffle) only adds GameCapabilities / GlobalParameters / non-goody Improvements rows: nothing the map
scripts read (checked: no HasCapability call besides MEGADISASTERS in any map script, no Goody improvement, no
resource / feature row).

Offline. The engine follows a requested mode set, independent of what the cache DB holds: session.Session applies
`apply()` to its in-memory copy of the gameplay DB (gameinfo.GameInfoDB already copies the file into ":memory:"; the
user's cache and kept snapshots are never written). ON + rows missing -> the mode's map-relevant rows (MAP_TABLES only)
are inserted from the DLC's own XML, appended at the end of each table (rowid order = GameInfo Index; [I] the modes'
rows come after all other rows of their tables in a real game: the vanilla snapshot's last Features / Resources rows are
GranColombia_Maya's own, and no pack loaded later adds Features or Resources); OFF + rows present -> those rows are
deleted. Default = OFF unless a mode is passed. The HD profile supports no game mode: both are OFF whatever the cache
holds (rows found there are removed and the report says so).
"""
import os
import re
import sqlite3
import xml.etree.ElementTree as ET
import zlib


class ModeError(ValueError):
    """Chinese message for the user."""


# tables the map-generation code reads (Lua GameInfo, natives, scout); anything else a mode's XML touches is irrelevant
MAP_TABLES = ("Types", "GameCapabilities", "Resources", "Resource_ValidTerrains", "Resource_ValidFeatures",
              "Resource_Conditions", "Features", "Feature_ValidTerrains", "Feature_YieldChanges", "Improvements",
              "Improvement_ValidTerrains", "Improvement_ValidFeatures")
TYPE_KINDS = ("KIND_RESOURCE", "KIND_FEATURE", "KIND_IMPROVEMENT", "KIND_CAPABILITY")
KEY_RX = re.compile(r"^[a-z][a-z_]{0,39}$")

# key: stable id (command lines, run specs, share codes); config_id: the game-configuration value (MapDump records
# "Game.<config_id>"); zh: the game's own text (DLC Text/*_Translations_ConfigText.xml, zh_Hans_CN); profiles: data
# profiles that offer the mode; affects_map: whether map generation depends on it; capability / markers: how a cached
# gameplay DB shows it; files: the DLC XML the engine applies (map-relevant tables only); verified: compared with a
# real game (a capture) yet.
MODES = (
    {"key": "apocalypse", "config_id": "GAMEMODE_APOCALYPSE", "name_tag": "LOC_GAMEMODE_APOCALYPSE_NAME",
     "zh": "天启模式", "aka_zh": "末日", "profiles": ("vanilla",), "affects_map": True, "verified": True,
     "capability": "CAPABILITY_MEGADISASTERS",
     "markers": (("GameCapabilities", "GameCapability", "CAPABILITY_MEGADISASTERS"),),
     "dlc": "GranColombia_Maya", "dlc_zh": "大哥伦比亚与玛雅",
     "files": ("DLC/GranColombia_Maya/Data/GranColombia_Maya_GameCapabilities.xml",
               "DLC/GranColombia_Maya/Data/GranColombia_Maya_Features_MODE.xml"),
     "effect_zh": "火山更多（地形阶段的火山目标数 ×2+2），地图其余部分也会随之不同"},
    {"key": "secret_societies", "config_id": "GAMEMODE_SECRETSOCIETIES", "name_tag": "LOC_GAMEMODE_SECRETSOCIETIES_NAME",
     "zh": "秘密结社模式", "aka_zh": "", "profiles": ("vanilla",), "affects_map": True, "verified": True,
     "capability": "CAPABILITY_SECRETSOCIETIES",
     "markers": (("Resources", "ResourceType", "RESOURCE_LEY_LINE"),),
     "dlc": "Ethiopia", "dlc_zh": "埃塞俄比亚",
     "files": ("DLC/Ethiopia/Data/Ethiopia_GameCapabilities.xml",
               "DLC/Ethiopia/Data/Ethiopia_SecretSocieties_MODE.xml"),
     "effect_zh": "地图上有地脉（每个文明出生点旁各 1 个，其余像加成资源一样散布），资源、村庄等也会随之不同"},
    {"key": "monopolies", "config_id": "GAMEMODE_MONOPOLIES", "name_tag": "LOC_GAMEMODE_MONOPOLIES_NAME",
     "zh": "垄断与公司模式", "aka_zh": "", "profiles": ("vanilla",), "affects_map": False, "verified": False,
     "capability": "CAPABILITY_MONOPOLIES", "markers": (("GameCapabilities", "GameCapability", "CAPABILITY_MONOPOLIES"),),
     "dlc": "KublaiKhan_Vietnam", "dlc_zh": "忽必烈与越南", "files": ()},
    {"key": "heroes", "config_id": "GAMEMODE_HEROES", "name_tag": "LOC_GAMEMODE_HEROES_NAME",
     "zh": "英雄与传奇模式", "aka_zh": "", "profiles": ("vanilla",), "affects_map": False, "verified": False,
     "capability": "CAPABILITY_HEROES", "markers": (("GameCapabilities", "GameCapability", "CAPABILITY_HEROES"),),
     "dlc": "Babylon", "dlc_zh": "巴比伦", "files": ()},
    {"key": "barbarian_clans", "config_id": "GAMEMODE_BARBARIAN_CLANS", "name_tag": "LOC_GAMEMODE_BARBARIAN_CLANS_NAME",
     "zh": "蛮族氏族模式", "aka_zh": "", "profiles": ("vanilla",), "affects_map": False, "verified": False,
     "capability": "CAPABILITY_BARBARIAN_CLANS",
     "markers": (("GameCapabilities", "GameCapability", "CAPABILITY_BARBARIAN_CLANS"),),
     "dlc": "BarbarianClansMode", "dlc_zh": "", "files": ()},
    {"key": "dramatic_ages", "config_id": "GAMEMODE_DRAMATICAGES", "name_tag": "LOC_GAMEMODE_DRAMATICAGES_NAME",
     "zh": "动荡时代模式", "aka_zh": "", "profiles": ("vanilla",), "affects_map": False, "verified": False,
     "capability": "CAPABILITY_DRAMATICAGES",
     "markers": (("GameCapabilities", "GameCapability", "CAPABILITY_DRAMATICAGES"),),
     "dlc": "Byzantium_Gaul", "dlc_zh": "拜占庭与高卢", "files": ()},
    {"key": "zombies", "config_id": "GAMEMODE_TOWERDEFENSE", "name_tag": "LOC_GAMEMODE_TOWERDEFENSE_NAME",
     "zh": "丧尸之围模式", "aka_zh": "", "profiles": ("vanilla",), "affects_map": False, "verified": False,
     "capability": "CAPABILITY_TOWERDEFENSE",
     "markers": (("GameCapabilities", "GameCapability", "CAPABILITY_TOWERDEFENSE"),),
     "dlc": "Portugal", "dlc_zh": "葡萄牙", "files": ()},
    {"key": "tech_civic_shuffle", "config_id": "GAMEMODE_TREE_RANDOMIZER", "name_tag": "LOC_GAMEMODE_TREE_RANDOMIZER_NAME",
     "zh": "科技与市政随机模式", "aka_zh": "", "profiles": ("vanilla",), "affects_map": False, "verified": False,
     "capability": "CAPABILITY_TREE_RANDOMIZER",
     "markers": (("GameCapabilities", "GameCapability", "CAPABILITY_TREE_RANDOMIZER"),),
     "dlc": "TreeRandomizer", "dlc_zh": "", "files": ()},
)
BY_KEY = {m["key"]: m for m in MODES}
BY_CONFIG = {m["config_id"]: m for m in MODES}
NOTE_UNVERIFIED = "未与实机对比"


def get(key):
    return BY_KEY.get(key)


def map_modes(profile="vanilla"):
    """The modes a profile offers that change the map (registry order)."""
    return [m for m in MODES if m["affects_map"] and profile in m["profiles"]]


def other_modes(profile="vanilla"):
    """Modes of the game that do not change the map (shown as "不影响地图")."""
    return [m for m in MODES if not m["affects_map"] and profile in m["profiles"]]


def label(m):
    return m["zh"] + ("（%s）" % m["aka_zh"] if m.get("aka_zh") else "")


# ------------------------------------------------------------------ parsing / formatting
def parse(text):
    """"apocalypse,secret_societies" / list / "" / "none" / None -> sorted list of map-affecting mode keys (registry
    order). Unknown keys or modes that do not change the map -> ModeError."""
    if text in (None, "", "none", [], ()):
        return []
    items = text if isinstance(text, (list, tuple, set)) else str(text).replace(";", ",").split(",")
    out = set()
    for k in items:
        if not isinstance(k, str):
            raise ModeError("游戏模式格式错误")
        k = k.strip()
        if not k or k == "none":
            continue
        m = BY_KEY.get(k)
        if m is None or not KEY_RX.match(k):
            raise ModeError("未知的游戏模式 %s" % k[:40])
        if not m["affects_map"]:
            raise ModeError("%s 不影响地图，不需要选择" % m["zh"])
        out.add(k)
    return [m["key"] for m in MODES if m["key"] in out]


def format_modes(keys):
    """sorted keys -> "apocalypse,secret_societies" ("" for none)."""
    return ",".join(parse(list(keys or [])))


def describe(keys, sep="、"):
    """Chinese text, e.g. "天启模式、秘密结社模式" ("" for none); unknown keys shown raw."""
    return sep.join(BY_KEY[k]["zh"] if k in BY_KEY else str(k) for k in (keys or []))


def from_config(values):
    """{config id or "Game.<config id>": truthy} (a capture's game parameters) -> (map-affecting keys, all enabled keys
    incl. modes that do not change the map, other enabled config ids the registry does not know)."""
    on, unknown = set(), []
    for k, v in (values or {}).items():
        cid = str(k).split(".", 1)[1] if str(k).startswith("Game.") else str(k)
        if not cid.startswith("GAMEMODE_"):
            continue
        if isinstance(v, dict):
            v = v.get("value")
        if v in (True, 1, "1", "true", "True"):
            m = BY_CONFIG.get(cid)
            if m:
                on.add(m["key"])
            else:
                unknown.append(cid)
    keys = [m["key"] for m in MODES if m["key"] in on]
    return [k for k in keys if BY_KEY[k]["affects_map"]], keys, sorted(unknown)


# ------------------------------------------------------------------ detection in a gameplay DB
def _has_row(con, table, col, value):
    try:
        return con.execute('select 1 from "%s" where "%s"=? limit 1' % (table, col), (value,)).fetchone() is not None
    except sqlite3.Error:
        return False


def detect_con(con):
    """{key: True / False} for every registered mode: whether the gameplay DB holds its rows."""
    return {m["key"]: any(_has_row(con, t, c, v) for t, c, v in m["markers"]) for m in MODES}


def detect(gameplay_db):
    """detect_con on a DB file (read-only). {} when the file cannot be read."""
    if not gameplay_db or not os.path.isfile(gameplay_db):
        return {}
    try:
        from env import connect_ro          # mapgen/env.py: read-only URI with % ? # escaped
        con = connect_ro(gameplay_db)
    except sqlite3.Error:
        return {}
    try:
        return detect_con(con)
    finally:
        con.close()


def in_db(gameplay_db):
    """Keys of the map-affecting modes whose rows the DB holds (registry order)."""
    d = detect(gameplay_db)
    return [m["key"] for m in MODES if m["affects_map"] and d.get(m["key"])]


# ------------------------------------------------------------------ the modes' rows (DLC XML)
def _val(v):
    if v is None or isinstance(v, int):
        return v
    s = v.strip()
    if s.lower() == "true":
        return 1
    if s.lower() == "false":
        return 0
    if re.fullmatch(r"-?\d+", s):
        return int(s)
    return v


def _type_hash(s):          # = gameinfo.type_hash (Types.Hash, ~crc32 as signed int32)
    v = (~zlib.crc32(s.encode("utf-8"))) & 0xFFFFFFFF
    return v - (1 << 32) if v >= 1 << 31 else v


def files_of(mode, game_dir):
    return [os.path.join(game_dir or "", *f.split("/")) for f in mode.get("files") or ()]


def missing_files(mode, game_dir):
    return [p for p in files_of(mode, game_dir) if not os.path.isfile(p)]


def mode_rows(mode, game_dir):
    """[(table, {column: value})] of the mode's map-relevant <Row> inserts, in file order. Types rows only of the
    kinds the map code looks up by hash. ModeError if a file is missing / unreadable."""
    out = []
    for p in files_of(mode, game_dir):
        try:
            root = ET.parse(p).getroot()
        except (OSError, ET.ParseError) as e:
            raise ModeError(unavailable_text(mode) + "（%s：%s）" % (os.path.basename(p), type(e).__name__))
        for tel in root:
            if tel.tag not in MAP_TABLES:
                continue
            for op in tel:
                if op.tag not in ("Row", "Replace"):
                    continue          # <Update> / <Delete> of these files touch no map table column (checked)
                vals = dict(op.attrib)
                for ch in op:
                    vals[ch.tag] = ch.text
                if tel.tag == "Types" and vals.get("Kind") not in TYPE_KINDS:
                    continue
                out.append((tel.tag, {k: _val(v) for k, v in vals.items()}))
    return out


def unavailable_text(mode):
    pack = "“%s”DLC（游戏目录 DLC\\%s）" % (mode["dlc_zh"], mode["dlc"]) if mode.get("dlc_zh") else \
        "DLC\\%s" % mode["dlc"]
    return ("%s需要%s里的数据文件，本机没有找到。请确认已拥有并安装这个 DLC；或者在游戏里开一局带%s的原版风云变幻游戏"
            "（到第一回合即可），再回到“设置 → 环境检测”点刷新。" % (mode["zh"], pack, mode["zh"]))


def problems(keys, gameplay_db, game_dir, profile):
    """Chinese refusals for generating with these modes on this machine ([] = fine)."""
    out = []
    keys = parse(list(keys or []))
    if keys and profile != "vanilla":
        return ["和而不同模式不支持游戏模式（%s 只用于原版）：请取消勾选" % describe(keys)]
    have = detect(gameplay_db) if gameplay_db else {}
    for k in keys:
        m = BY_KEY[k]
        if profile not in m["profiles"]:
            out.append("%s 不能用于当前模式" % m["zh"])
        elif not have.get(k) and missing_files(m, game_dir):
            out.append(unavailable_text(m))
    return out


# ------------------------------------------------------------------ applying to an in-memory gameplay DB
def _pk(con, table):
    info = list(con.execute('pragma table_info("%s")' % table))
    return [r[1] for r in sorted(info, key=lambda r: r[5]) if r[5]], {r[1] for r in info}


def _insert(con, table, vals):
    pks, cols = _pk(con, table)
    for c in vals:
        if c not in cols:
            con.execute('alter table "%s" add column "%s"' % (table, c))
    if table == "Types" and "Hash" not in vals:
        vals = dict(vals, Hash=_type_hash(vals["Type"]))
    ks = list(vals)
    cur = con.execute('insert or ignore into "%s" (%s) values (%s)' % (
        table, ",".join('"%s"' % k for k in ks), ",".join("?" * len(ks))), [vals[k] for k in ks])
    return cur.rowcount


def _delete(con, table, vals):
    pks, _ = _pk(con, table)
    if not pks or any(k not in vals for k in pks):
        return 0
    cur = con.execute('delete from "%s" where %s' % (table, " and ".join('"%s"=?' % k for k in pks)),
                      [vals[k] for k in pks])
    return cur.rowcount


def apply_con(con, wanted, profile, game_dir):
    """Make the gameplay DB connection `con` hold exactly the wanted map-affecting modes. Returns the report
    {"profile", "requested", "effective", "in_db", "changes": {key: "inserted N rows" / "removed N rows"}, "notes"}.
    ModeError when a wanted mode cannot be built (no DLC data) or the profile does not offer it."""
    wanted = parse(list(wanted or []))
    have = detect_con(con)
    rep = {"profile": profile, "requested": list(wanted), "in_db": [k for k in have if have[k]], "changes": {},
           "notes": []}
    if wanted and profile != "vanilla":
        raise ModeError("和而不同模式不支持游戏模式（%s 只用于原版）" % describe(wanted))
    for m in map_modes("vanilla"):
        k = m["key"]
        want = k in wanted
        if want == bool(have.get(k)):
            continue
        if want:
            if missing_files(m, game_dir):
                raise ModeError(unavailable_text(m))
            n = sum(_insert(con, t, v) for t, v in mode_rows(m, game_dir))
            rep["changes"][k] = "inserted %d rows" % n
        else:
            rows = mode_rows(m, game_dir) if not missing_files(m, game_dir) else []
            if not rows:          # no DLC XML here: remove at least the marker rows
                rows = [(t, {c: v}) for t, c, v in m["markers"]]
            n = sum(_delete(con, t, v) for t, v in reversed(rows))
            rep["changes"][k] = "removed %d rows" % n
            if profile != "vanilla":
                rep["notes"].append("the %s gameplay DB held %s rows (a game with that mode); removed: HD supports no "
                                    "game mode" % (profile, k))
    after = detect_con(con)
    rep["effective"] = [m["key"] for m in map_modes("vanilla") if after.get(m["key"])]
    if rep["effective"] != wanted:
        raise ModeError("游戏模式没能应用到数据库（%s，应为 %s）" % (",".join(rep["effective"]) or "无",
                                                       ",".join(wanted) or "无"))
    return rep


def apply(gi, wanted, profile, game_dir):
    """apply_con on a gameinfo.GameInfoDB (its in-memory copy) and reset its row caches."""
    rep = apply_con(gi.db, wanted, profile, game_dir)
    if rep["changes"]:
        gi._tables = {r[0] for r in gi.db.execute("select name from sqlite_master where type='table'")}
        gi._cache = {}
        gi._pk = {}
        gi._hash = dict(gi.db.execute("select Type, Hash from Types"))
        gi.modes_changed = True
    return rep


def catalog(profile, gameplay_db=None, game_dir=None):
    """For the app: {"offered": [{key, zh, label, effect_zh, verified, in_db, available, problem}], "others": [...],
    "in_db": [keys of all modes the DB shows], "default": [map modes the DB shows]}; offered is empty in the HD
    profile."""
    have = detect(gameplay_db) if gameplay_db else {}
    offered = []
    for m in map_modes(profile):
        miss = bool(missing_files(m, game_dir)) and not have.get(m["key"])
        offered.append({"key": m["key"], "zh": m["zh"], "label": label(m), "effect_zh": m.get("effect_zh", ""),
                        "verified": m["verified"], "in_db": bool(have.get(m["key"])), "available": not miss,
                        "problem": unavailable_text(m) if miss else ""})
    others = [{"key": m["key"], "zh": m["zh"], "in_db": bool(have.get(m["key"]))} for m in other_modes("vanilla")]
    return {"offered": offered, "others": others,
            "in_db": [m["key"] for m in MODES if have.get(m["key"])],
            "default": [o["key"] for o in offered if o["in_db"] and o["available"]]}
