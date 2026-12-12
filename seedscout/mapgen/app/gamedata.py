"""Lists for the request form, read from the game / mod files and DBs (read-only).

map_scripts(hid_dir, loc_db)    HID map scripts: every Maps/*.lua of the HID mod folder, Chinese name from the
                                mod's Configs/HD_Texts.sql (zh_Hans_CN rows) for its own scripts, else the game's
                                localization DB (LOC_MAP_<STEM>), else the file name. 千河 / 大草原 first.
map_sizes(config_db)            six standard sizes with default majors (MapSizes.DefaultPlayers) and city states
                                (HID HD_CityStatesDiversity defaults 4/8/12/16/20/24).
leaders(gameplay_db, names)     selectable leaders of full civs, with OceanStart flag and Chinese names.
city_states(gameplay_db, names) city-state civilizations with Chinese names.
"""
import os
import re
import sqlite3
import xml.etree.ElementTree as ET

HID_FOLDER = "Civ6HarmonyInDiversity"
FAVOURITES = ["Rivers.lua", "Great_Steppe.lua"]
# XP2 script names absent from the front-end localization DB (it only carries base-game text)
XP2_ZH = {"Archipelago_XP2.lua": "群岛", "Primordial.lua": "原始", "Splintered_Fractal.lua": "分裂分形",
          "Wetlands_XP2.lua": "湿地"}
SIZES = ["MAPSIZE_DUEL", "MAPSIZE_TINY", "MAPSIZE_SMALL", "MAPSIZE_STANDARD", "MAPSIZE_LARGE", "MAPSIZE_HUGE"]
SIZE_ZH = {"MAPSIZE_DUEL": "决斗", "MAPSIZE_TINY": "极小", "MAPSIZE_SMALL": "小", "MAPSIZE_STANDARD": "标准",
           "MAPSIZE_LARGE": "大", "MAPSIZE_HUGE": "巨大"}
# HD_CityStatesDiversity Core/PostConfig.sql (the setup screen default with HID); majors: vanilla MapSizes.
HID_CITY_STATES = {"MAPSIZE_DUEL": 4, "MAPSIZE_TINY": 8, "MAPSIZE_SMALL": 12, "MAPSIZE_STANDARD": 16,
                   "MAPSIZE_LARGE": 20, "MAPSIZE_HUGE": 24}
DEFAULT_PLAYERS = {"MAPSIZE_DUEL": 2, "MAPSIZE_TINY": 4, "MAPSIZE_SMALL": 6, "MAPSIZE_STANDARD": 8,
                   "MAPSIZE_LARGE": 10, "MAPSIZE_HUGE": 12}


def _ro(path):
    return sqlite3.connect("file:%s?mode=ro" % path, uri=True)


def _hid_texts(hid_dir):
    """{LOC tag: zh text} from the HID mod's Configs/HD_Texts.sql (literal zh_Hans_CN tuples only)."""
    p = os.path.join(hid_dir or "", "Configs", "HD_Texts.sql")
    out = {}
    try:
        with open(p, encoding="utf-8-sig", errors="replace") as f:
            txt = f.read()
    except OSError:
        return out
    for tag, text in re.findall(r'\(\s*"zh_Hans_CN"\s*,\s*"([A-Z0-9_]+)"\s*,\s*"((?:[^"]|"")*)"\s*\)', txt):
        out[tag] = text.replace('""', '"')
    return out


def _loc(loc_db, tags):
    if not loc_db or not os.path.isfile(loc_db) or not tags:
        return {}
    try:
        con = _ro(loc_db)
        try:
            q = "select Tag, Text from LocalizedText where Language='zh_Hans_CN' and Tag in (%s)" % ",".join("?" * len(tags))
            return dict(con.execute(q, list(tags)).fetchall())
        finally:
            con.close()
    except sqlite3.Error:
        return {}


def map_scripts(hid_dir, loc_db=None):
    """hid_dir: the HID mod folder wherever it is installed (Mods or Steam Workshop), '' when absent."""
    maps_dir = os.path.join(hid_dir or "", "Maps")
    if not hid_dir or not os.path.isdir(maps_dir):
        return []
    files = sorted(f for f in os.listdir(maps_dir) if f.lower().endswith(".lua"))
    own = {}
    try:
        root = ET.parse(os.path.join(hid_dir, "Configs", "MapScripts.xml")).getroot()
        for r in root.iter("Row"):
            if r.get("File") and r.get("Name"):
                own[r.get("File")] = r.get("Name")
    except (OSError, ET.ParseError):
        pass
    texts = _hid_texts(hid_dir)
    fallback_tags = {f: "LOC_MAP_" + f[:-4].upper().replace("_XP2", "") for f in files}
    loc = _loc(loc_db, sorted(set(fallback_tags.values())))
    out = []
    for f in files:
        zh = None
        if f in own:
            zh = texts.get(own[f])
        if not zh:
            zh = texts.get(fallback_tags[f] + "_NAME") or loc.get(fallback_tags[f])
        out.append({"file": f, "script": "MOD:" + f, "zh": zh or XP2_ZH.get(f) or f[:-4].replace("_", " "), "hid_own": f in own})
    out.sort(key=lambda e: (FAVOURITES.index(e["file"]) if e["file"] in FAVOURITES else len(FAVOURITES), e["zh"]))
    return out


def map_sizes(config_db=None):
    players = dict(DEFAULT_PLAYERS)
    if config_db and os.path.isfile(config_db):
        try:
            con = _ro(config_db)
            try:
                for t, p in con.execute("select MapSizeType, DefaultPlayers from MapSizes where Domain='StandardMapSizes'"):
                    if t in players and p:
                        players[t] = int(p)
            finally:
                con.close()
        except sqlite3.Error:
            pass
    return [{"type": s, "zh": SIZE_ZH[s], "majors": players[s], "city_states": HID_CITY_STATES[s]} for s in SIZES]


def leaders(gameplay_db, names=None):
    if not gameplay_db or not os.path.isfile(gameplay_db):
        return []
    con = _ro(gameplay_db)
    try:
        rows = con.execute(
            "select L.LeaderType, CL.CivilizationType from Leaders L join CivilizationLeaders CL on CL.LeaderType=L.LeaderType "
            "join Civilizations C on C.CivilizationType=CL.CivilizationType where L.IsBarbarianLeader=0 and "
            "C.StartingCivilizationLevelType='CIVILIZATION_LEVEL_FULL_CIV' order by L.rowid").fetchall()
        ocean = set()
        try:
            ocean = {r[0] for r in con.execute("select LeaderType from Leaders_XP2 where OceanStart=1")}
        except sqlite3.Error:
            pass
    finally:
        con.close()
    zh = (names.zh if names else (lambda t: t))
    out = [{"leader": l, "civ": c, "leader_zh": zh(l), "civ_zh": zh(c), "ocean_start": l in ocean} for l, c in rows]
    out.sort(key=lambda e: (e["civ_zh"], e["leader_zh"]))
    return out


def ocean_start_leaders(gameplay_db):
    try:
        con = _ro(gameplay_db)
        try:
            return {r[0] for r in con.execute("select LeaderType from Leaders_XP2 where OceanStart=1")}
        finally:
            con.close()
    except sqlite3.Error:
        return set()


def city_states(gameplay_db, names=None):
    if not gameplay_db or not os.path.isfile(gameplay_db):
        return []
    con = _ro(gameplay_db)
    try:
        rows = [r[0] for r in con.execute("select CivilizationType from Civilizations where "
                                          "StartingCivilizationLevelType='CIVILIZATION_LEVEL_CITY_STATE' order by rowid")]
    finally:
        con.close()
    zh = (names.zh if names else (lambda t: t))
    out = [{"civ": c, "zh": zh(c)} for c in rows]
    out.sort(key=lambda e: e["zh"])
    return out
