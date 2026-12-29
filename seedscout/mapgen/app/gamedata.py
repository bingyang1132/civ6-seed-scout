"""Lists for the request form, read from the game / mod files and DBs (read-only).

map_scripts(hid_dir, loc_db, game_dir, config_db)
                                the setup screen's list with HID enabled: every Maps/*.lua of the HID mod folder plus
                                the Gathering Storm scripts HID does not replace (Fractal, ...), all as MOD:<file>
                                (HID's map utilities); Chinese names as the game shows them (HID's HD_Texts.sql, then
                                the game's text). 千河 / 大草原 first.
vanilla_map_scripts(game_dir, config_db, loc_db)
                                the vanilla Gathering Storm setup screen's map scripts (base StandardMaps rows of the
                                configuration DB + the DLC packs' "Maps:Expansion2Maps" rows), engine spec XP2:<file>.
map_sizes(config_db, profile)   six standard sizes with default majors (MapSizes.DefaultPlayers) and city states
                                (hid: HD_CityStatesDiversity defaults 4/8/12/16/20/24; vanilla: the game's own
                                MapSizes.DefaultCityStates 3/6/9/12/15/18).
leaders(gameplay_db, names)     selectable leaders of full civs, with OceanStart flag and Chinese names.
city_states(gameplay_db, names) city-state civilizations with Chinese names.
"""
import glob
import os
import re
import sqlite3

from paths import engine_env  # mapgen/env.py (paths puts mapgen/ on sys.path)
import xml.etree.ElementTree as ET

HID_FOLDER = "Civ6HarmonyInDiversity"
FAVOURITES = ["Rivers.lua", "Great_Steppe.lua"]
# XP2 script names absent from the front-end localization DB (it only carries base-game text)
XP2_ZH = {"Archipelago_XP2.lua": "群岛", "Primordial.lua": "原始", "Splintered_Fractal.lua": "分裂碎片",
          "Wetlands_XP2.lua": "湿地"}
SIZES = ["MAPSIZE_DUEL", "MAPSIZE_TINY", "MAPSIZE_SMALL", "MAPSIZE_STANDARD", "MAPSIZE_LARGE", "MAPSIZE_HUGE"]
SIZE_ZH = {"MAPSIZE_DUEL": "决斗", "MAPSIZE_TINY": "极小", "MAPSIZE_SMALL": "小", "MAPSIZE_STANDARD": "标准",
           "MAPSIZE_LARGE": "大", "MAPSIZE_HUGE": "巨大"}
SIZE_EN = {"MAPSIZE_DUEL": "Duel", "MAPSIZE_TINY": "Tiny", "MAPSIZE_SMALL": "Small", "MAPSIZE_STANDARD": "Standard",
           "MAPSIZE_LARGE": "Large", "MAPSIZE_HUGE": "Huge"}
# HD_CityStatesDiversity Core/PostConfig.sql (the setup screen default with HID); majors: vanilla MapSizes.
HID_CITY_STATES = {"MAPSIZE_DUEL": 4, "MAPSIZE_TINY": 8, "MAPSIZE_SMALL": 12, "MAPSIZE_STANDARD": 16,
                   "MAPSIZE_LARGE": 20, "MAPSIZE_HUGE": 24}
DEFAULT_PLAYERS = {"MAPSIZE_DUEL": 2, "MAPSIZE_TINY": 4, "MAPSIZE_SMALL": 6, "MAPSIZE_STANDARD": 8,
                   "MAPSIZE_LARGE": 10, "MAPSIZE_HUGE": 12}


def _ro(path):
    return engine_env.connect_ro(path)


def _hid_texts(hid_dir, lang="zh_Hans_CN"):
    """{LOC tag: text} from the HID mod's Configs/HD_Texts.sql (literal tuples only; English ones may have no language)."""
    p = os.path.join(hid_dir or "", "Configs", "HD_Texts.sql")
    out = {}
    try:
        with open(p, encoding="utf-8-sig", errors="replace") as f:
            txt = f.read()
    except OSError:
        return out
    first = r'(?:"en_US"\s*,\s*)?' if lang == "en_US" else r'"%s"\s*,\s*' % lang
    for tag, text in re.findall(r'\(\s*' + first + r'"([A-Z0-9_]+)"\s*,\s*"((?:[^"]|"")*)"\s*\)', txt):
        out[tag] = text.replace('""', '"')
    return out


def _loc(loc_db, tags, lang="zh_Hans_CN"):
    if not loc_db or not os.path.isfile(loc_db) or not tags:
        return {}
    try:
        con = _ro(loc_db)
        try:
            q = "select Tag, Text from LocalizedText where Language=? and Tag in (%s)" % ",".join("?" * len(tags))
            return dict(con.execute(q, [lang] + list(tags)).fetchall())
        finally:
            con.close()
    except sqlite3.Error:
        return {}


def map_scripts(hid_dir, loc_db=None, game_dir=None, config_db=None):
    """The setup screen's map list of a Gathering Storm game with Harmony in Diversity enabled.

    hid_dir: the HID mod folder wherever it is installed (Mods or Steam Workshop), '' when absent.
    The game offers the Gathering Storm list (vanilla_map_scripts: domain Maps:Expansion2Maps; HID neither removes nor
    filters any of its rows) plus the rows of HID's Configs/MapScripts.xml. Every list entry runs under HID's
    ImportFiles "DL_MapGeneration" (criteria Expansion2): HID's Maps/*.lua replace the game's scripts of the same name
    (Continents, Splintered_Fractal, ...) and HID's Maps/Utility/*.lua replace the included utilities
    (AssignStartingPlots, MapUtilities, ResourceGenerator, ...) for EVERY map script, the game's own ones (Fractal,
    InlandSea, ...) included. Engine spec "MOD:<file>" models exactly that VFS (session.include_dirs("MOD"): HID Maps,
    HID Maps/Utility, then the Expansion2 and Base folders; session.find_script also looks in the DLC packs' Maps).
    Names: the setup screen's text of the row's Name tag (HID's HD_Texts.sql overrides first, then the game's
    localization DB / DLC ConfigText, then fallbacks). Order: 千河 / 大草原, HID's own maps, then the game's maps in
    setup-screen order (大陆, 分形体, 内海, ...), unsupported ones last.
    -> [{"file", "script", "zh", "hid_own", "hid_version", "group", "supported", "reason", "sort"}]
    (without game_dir only the HID folder's scripts are listed, as before)."""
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
    texts, texts_en = _hid_texts(hid_dir), _hid_texts(hid_dir, "en_US")
    game = {e["file"]: e for e in vanilla_map_scripts(game_dir, config_db, loc_db)} if game_dir else {}
    fallback_tags = {f: "LOC_MAP_" + f[:-4].upper().replace("_XP2", "") for f in files}
    loc = _loc(loc_db, sorted(set(fallback_tags.values())))
    loc_en = _loc(loc_db, sorted(set(fallback_tags.values())), "en_US")
    out = []
    for f in files:
        zh = None
        if f in own:
            zh = texts.get(own[f])
        elif f in game:          # HID's version of a game script: the game's row (Name tag, sort) with HID's text
            g = game[f]
            zh = texts.get(g.get("name_tag") or "") or (g["zh"] if g["zh"] != f[:-4].replace("_", " ") else None)
        if not zh:
            zh = texts.get(fallback_tags[f] + "_NAME") or loc.get(fallback_tags[f])
        g = game.get(f) or {}
        en = texts_en.get(own.get(f) or g.get("name_tag") or "") or (g.get("en") if f not in own else "") or \
            texts_en.get(fallback_tags[f] + "_NAME") or loc_en.get(fallback_tags[f]) or ""
        out.append({"file": f, "script": "MOD:" + f, "zh": zh or XP2_ZH.get(f) or VANILLA_ZH.get(f) or f[:-4].replace("_", " "),
                    "en": en, "hid_own": f in own, "hid_version": f not in own,
                    "group": "hid" if f in own or not g else "game", "supported": True, "reason": "", "sort": g.get("sort", 1)})
    have = set(files)
    for f, g in game.items():
        if f in have:
            continue
        # a game script HID does not replace: the game's file, HID's Maps/Utility includes (spec MOD:, see above)
        out.append({"file": f, "script": "MOD:" + f, "zh": texts.get(g.get("name_tag") or "") or g["zh"],
                    "en": texts_en.get(g.get("name_tag") or "") or g["en"], "hid_own": False, "hid_version": False,
                    "group": "game", "supported": g["supported"], "reason": g["reason"], "sort": g["sort"]})
    out.sort(key=lambda e: (not e["supported"],
                            FAVOURITES.index(e["file"]) if e["file"] in FAVOURITES else len(FAVOURITES),
                            e["group"] != "hid", e["sort"] if e["group"] == "game" else 0, e["zh"]))
    return out


def map_sizes(config_db=None, profile="hid"):
    """Six standard sizes with default majors (MapSizes.DefaultPlayers) and city states: profile "hid" ->
    HID_CITY_STATES (HD_CityStatesDiversity's setup-screen default); "vanilla" -> the game's own
    MapSizes.DefaultCityStates of the configuration DB (Duel 3 ... Huge 18; no DLC / Expansion2 file changes it),
    VANILLA_CITY_STATES when the DB is not readable."""
    players = dict(DEFAULT_PLAYERS)
    cs = dict(HID_CITY_STATES if profile == "hid" else VANILLA_CITY_STATES)
    if config_db and os.path.isfile(config_db):
        try:
            con = _ro(config_db)
            try:
                for t, p, c in con.execute("select MapSizeType, DefaultPlayers, DefaultCityStates from MapSizes "
                                           "where Domain='StandardMapSizes'"):
                    if t in players and p:
                        players[t] = int(p)
                    if profile != "hid" and t in cs and c is not None:
                        cs[t] = int(c)
            finally:
                con.close()
        except sqlite3.Error:
            pass
    return [{"type": s, "zh": SIZE_ZH[s], "en": SIZE_EN[s], "majors": players[s], "city_states": cs[s]} for s in SIZES]


# ------------------------------------------------------------------ vanilla (Gathering Storm) map scripts
# The setup screen's map list for the Expansion2 ruleset is the parameter domain "Maps:Expansion2Maps"
# (Expansion2_Config.xml RulesetDomainOverrides): the union with the base "StandardMaps" rows (DomainValueUnions in
# Expansion2_StandardMaps.xml) minus its DomainValueFilters "difference" rows, plus every Maps row any DLC pack adds
# to "Maps:Expansion2Maps". Only Lua scripts can be generated offline (.Civ6Map files are fixed maps); rows with
# WorldBuilderOnly / StaticMap are not offered by the setup screen.
# Files: the Expansion2 ruleset loads DLC\Expansion2\Maps\<file> over Base\Assets\Maps\<file>; scripts that only a
# DLC pack ships live in DLC\<pack>\Maps (session.find_script resolves "XP2:<file>" the same way).
VANILLA_STANDARD_FALLBACK = [  # Base StandardMaps Lua rows (DebugConfiguration), used when no configuration DB
    ("Continents.lua", "LOC_MAP_CONTINENTS", 10), ("Fractal.lua", "LOC_MAP_FRACTAL", 20),
    ("InlandSea.lua", "LOC_MAP_INLANDSEA", 25), ("Island_Plates.lua", "LOC_MAP_ISLAND_PLATES", 30),
    ("Lakes.lua", "LOC_MAP_LAKES", 35), ("Pangaea.lua", "LOC_MAP_PANGAEA", 40), ("Seven_Seas.lua", "LOC_MAP_SEVEN_SEAS", 45),
    ("Shuffle.lua", "LOC_MAP_SHUFFLE", 50), ("Small_Continents.lua", "LOC_MAP_SMALL_CONTINENTS", 55),
    ("Terra.lua", "LOC_MAP_TERRA", 60), ("../../Assets/Maps/BalanceMaps/Mirror.lua", "LOC_MAP_MIRROR", 70)]
# Fallback names = the game's own zh_Hans_CN text (DebugLocalization.sqlite / DLC ConfigText), used without those files
VANILLA_ZH = {"Continents.lua": "大陆", "Fractal.lua": "分形体", "InlandSea.lua": "内海", "Island_Plates.lua": "岛屿板块",
              "Lakes.lua": "千湖", "Pangaea.lua": "盘古大陆", "Seven_Seas.lua": "七大汪洋", "Shuffle.lua": "随机",
              "Small_Continents.lua": "小型大陆", "Terra.lua": "特拉", "Continents_Islands.lua": "大陆和岛屿",
              "Primordial.lua": "原始", "Splintered_Fractal.lua": "分裂碎片", "Tilted_Axis.lua": "倾斜轴线",
              "Archipelago_XP2.lua": "群岛", "Highlands_XP2.lua": "高地", "Wetlands_XP2.lua": "湿地", "Mirror.lua": "镜像"}
# Scripts the setup screen offers that the offline engine does not generate (shown greyed out with the reason).
# Every other Lua script of the list ran to the end offline (Small and Huge).
VANILLA_UNSUPPORTED = {
    "Mirror.lua": "镜像地图有自己的尺寸和出生点规则（只支持极小、对称出生点），离线引擎没有实现",
}
VANILLA_FAVOURITES = ["Continents.lua", "Pangaea.lua", "Fractal.lua"]
VANILLA_CITY_STATES = {"MAPSIZE_DUEL": 3, "MAPSIZE_TINY": 6, "MAPSIZE_SMALL": 9, "MAPSIZE_STANDARD": 12,
                       "MAPSIZE_LARGE": 15, "MAPSIZE_HUGE": 18}
XP2_DOMAIN = "Maps:Expansion2Maps"


def _xml_rows(path, table):
    try:
        root = ET.parse(path).getroot()
    except (OSError, ET.ParseError):
        return []
    out = []
    for t in root.iter(table):
        out += [dict(r.attrib) for r in t if r.tag == "Row"]
    return out


def _dlc_config_files(game_dir):
    """Configuration XML of every installed DLC pack (Config\\*.xml, Data\\*Config*.xml, Data\\*Maps*.xml; scenario
    packs excluded: they are separate rulesets)."""
    out = []
    root = os.path.join(game_dir or "", "DLC")
    try:
        packs = sorted(os.listdir(root), key=str.lower)
    except OSError:
        return out
    for p in packs:
        if "scenario" in p.lower():
            continue
        d = os.path.join(root, p)
        for sub, pat in (("Config", ".xml"), ("Data", None)):
            try:
                names = sorted(os.listdir(os.path.join(d, sub)))
            except OSError:
                continue
            for n in names:
                low = n.lower()
                if not low.endswith(".xml"):
                    continue
                if pat is None and not ("config" in low or "maps" in low):
                    continue
                out.append(os.path.join(d, sub, n))
    return out


def _dlc_zh_texts(game_dir, tags):
    """zh_Hans_CN text of the wanted tags from the DLC packs' *ConfigText*.xml (the front-end text; the cached
    DebugLocalization.sqlite only carries base-game text)."""
    out = {}
    if not tags:
        return out
    rx = re.compile(r'<(?:Replace|Row)\s+Tag="([A-Z0-9_]+)"\s+Language="zh_Hans_CN"\s*>\s*<Text>([^<]*)</Text>')
    for p in sorted(glob.glob(os.path.join(game_dir or "", "DLC", "*", "Text", "*ConfigText*.xml"))):
        if "scenario" in p.lower():
            continue
        try:
            with open(p, encoding="utf-8-sig", errors="replace") as f:
                txt = f.read()
        except OSError:
            continue
        for tag, text in rx.findall(txt):
            if tag in tags:
                out[tag] = text.strip()
    return out


def _dlc_en_texts(game_dir, tags):
    """English text of the wanted tags, from the packs' Text\\en_US\\*ConfigText*.xml (rows without a language)."""
    out = {}
    rx = re.compile(r'<(?:Replace|Row)\s+Tag="([A-Z0-9_]+)"\s*>\s*<Text>([^<]*)</Text>')
    for p in sorted(glob.glob(os.path.join(game_dir or "", "DLC", "*", "Text", "en_US", "*ConfigText*.xml"))) if tags else []:
        if "scenario" in p.lower():
            continue
        try:
            with open(p, encoding="utf-8-sig", errors="replace") as f:
                out.update((t, s.strip()) for t, s in rx.findall(f.read()) if t in tags)
        except OSError:
            continue
    return out


def _script_file(game_dir, f):
    """(physical path or '', engine spec) of a vanilla setup-screen map file."""
    base = os.path.basename(f.replace("\\", "/"))
    for d in [os.path.join(game_dir or "", "DLC", "Expansion2", "Maps"), os.path.join(game_dir or "", "Base", "Assets", "Maps")]:
        if os.path.isfile(os.path.join(d, base)):
            return os.path.join(d, base), "XP2:" + base
    for d in sorted(glob.glob(os.path.join(game_dir or "", "DLC", "*", "Maps"))):
        if "scenario" in d.lower():
            continue
        if os.path.isfile(os.path.join(d, base)):
            return os.path.join(d, base), "XP2:" + base
    return "", "XP2:" + base


def vanilla_map_scripts(game_dir, config_db=None, loc_db=None):
    """Map scripts of the vanilla Gathering Storm setup screen (see the comment above), in setup-screen order with
    the favourites (大陆 / 盘古大陆 / 分形) first. -> [{"file", "script", "zh", "supported", "reason", "path",
    "sort"}]; unsupported entries stay in the list (the UI shows them disabled)."""
    rows = []
    if config_db and os.path.isfile(config_db):
        try:
            con = _ro(config_db)
            try:
                rows = [(f, n, s) for f, n, s, wb, st in con.execute(
                    "select File, Name, SortIndex, WorldBuilderOnly, StaticMap from Maps where Domain='StandardMaps'")
                        if f.lower().endswith(".lua") and not wb and not st]
            finally:
                con.close()
        except sqlite3.Error:
            rows = []
    if not rows:
        rows = list(VANILLA_STANDARD_FALLBACK)
    removed = set()
    for p in _dlc_config_files(game_dir):
        for r in _xml_rows(p, "DomainValueFilters"):
            if r.get("Domain") == XP2_DOMAIN and (r.get("Filter") or "").lower() == "difference":
                removed.add(r.get("Value"))
        for r in _xml_rows(p, "Maps"):
            f = r.get("File") or ""
            if (r.get("Domain") == XP2_DOMAIN and f.lower().endswith(".lua") and "{" not in f
                    and r.get("WorldBuilderOnly") not in ("1", "true") and r.get("StaticMap") not in ("1", "true")):
                try:
                    s = int(r.get("SortIndex") or 10)
                except ValueError:
                    s = 10
                rows.append((f, r.get("Name") or "", s))
    seen, ents = set(), []
    for f, name, sort in rows:
        if f in removed or f in seen:
            continue
        seen.add(f)
        ents.append((f, name, sort))
    tags = {n for _f, n, _s in ents if n}
    zh = _loc(loc_db, sorted(tags))
    zh.update({k: v for k, v in _dlc_zh_texts(game_dir, tags - set(zh)).items()})
    en = _loc(loc_db, sorted(tags), "en_US")
    en.update(_dlc_en_texts(game_dir, tags - set(en)))
    out = []
    for f, name, sort in ents:
        base = os.path.basename(f.replace("\\", "/"))
        path, spec = _script_file(game_dir, f)
        reason = VANILLA_UNSUPPORTED.get(base) or ("" if path else "游戏目录里没有这个脚本文件（相应的 DLC 没有安装？）")
        out.append({"file": base, "script": spec, "zh": zh.get(name) or VANILLA_ZH.get(base) or base[:-4].replace("_", " "),
                    "en": en.get(name) or "", "supported": not reason, "reason": reason, "path": path, "sort": sort,
                    "hid_own": False, "name_tag": name})
    out.sort(key=lambda e: (not e["supported"],
                            VANILLA_FAVOURITES.index(e["file"]) if e["file"] in VANILLA_FAVOURITES else len(VANILLA_FAVOURITES),
                            e["sort"], e["zh"]))
    return out


def _same_groups(con, sql):
    """{type: smallest type of its group} of a table of equal pairs, transitive like the setup screen's own check
    (SetupParameters.lua InsertIntoDuplicateBucket)."""
    try:
        pairs = con.execute(sql).fetchall()
    except sqlite3.Error:
        return {}
    g = {x: x for p in pairs for x in p}
    for _ in g:
        for a, b in pairs:
            g[a] = g[b] = min(g[a], g[b])
    return g


def en_of(names):
    """type -> English name for the page's search, "" when there is none (l10n.Names.en_name)."""
    return getattr(names, "en_name", None) or (lambda t: "")


def leaders(gameplay_db, names=None):
    """leader_group / civ_group: two civilizations of a game may share neither (playersetup.conflicts)."""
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
        lg = _same_groups(con, "select LeaderType, OtherLeaderType from DuplicateLeaders")
        cg = _same_groups(con, "select CivilizationType, OtherCivilizationType from DuplicateCivilizations")
    finally:
        con.close()
    zh, en = (names.zh if names else (lambda t: t)), en_of(names)
    out = [{"leader": l, "civ": c, "leader_zh": zh(l), "civ_zh": zh(c), "leader_en": en(l), "civ_en": en(c),
            "ocean_start": l in ocean, "leader_group": lg.get(l, l), "civ_group": cg.get(c, c)} for l, c in rows]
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
    zh, en = (names.zh if names else (lambda t: t)), en_of(names)
    out = [{"civ": c, "zh": zh(c), "en": en(c)} for c in rows]
    out.sort(key=lambda e: e["zh"])
    return out
