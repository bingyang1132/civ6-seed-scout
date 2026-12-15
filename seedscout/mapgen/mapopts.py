"""Map options of the game's Advanced Setup screen ("高级设置": world age, temperature, rainfall, sea level,
resources, start position, ...), as the front end offers them for one map script. Read-only, standard library only;
used by session.py / roll.py (parse_map_options), capture/collect.py and the app (catalog + validation).

Where the game reads them: only Lua does. The map script calls MapConfiguration.GetValue(<id>)
(prelude.lua -> session cfg_map) and hands "resources" / "start" to ResourceGenerator / AssignStartingPlots; the
post-mapgen gameplay scripts (Sukritact's Oceans) read "rainfall" / "resources" themselves. No GameCore native of
the map-generation path reads a map option (StartPositioner only reads the start era); start position 1 / 3
(balanced / legendary) makes AssignStartingPlots call GameConfiguration.GetStartEra (prelude.lua).

"Random" (value 4 of world age / temperature / rainfall / sea level / resources) is NOT resolved by the front end
or by GameCore (only resolves leaders and city states): the value 4 reaches
the script, which draws the actual setting from the map RNG (TerrainBuilder.GetRandomNumber, e.g. "Random Sea
Level - Lua"), so it is reproduced exactly like every other map-RNG draw.

Catalog (options_for): the front end (Base/Assets/UI/Scripts/SetupParameters.lua) shows the rows of the
configuration queries "Parameters" (Key1/Key2 NULL) and "MapParameters" (Key1='Map', Key2=<map file>) of
ConfigurationGroup 'Map', single-player rows only, minus parameters whose ParameterDependencies on MAP_SCRIPT fail;
the last row per ParameterId wins. Rows come from the configuration DB (DebugConfiguration.sqlite) plus the config
XML that the cached DB may lack: the game's Base/Assets/Configuration/Data/{SetupParameters,MapSettings}.xml, every
DLC pack's map/config XML, and (HID profile) the HID mod's Configs/MapScripts.xml. Values = DomainValues of the
parameter's domain, names = LOC tags (Chinese from the localization DB, else ZH_FALLBACK).
"""
import glob
import os
import re
import sqlite3
import xml.etree.ElementTree as ET

# Keys of the six standard options (MapConfiguration ids) in setup-screen order, and their single-player default.
STANDARD_KEYS = ("world_age", "temperature", "rainfall", "sea_level", "resources", "start")
STANDARD_DEFAULT = 2
KEY_RX = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,39}$")
VALUE_MIN, VALUE_MAX = -999, 999
MAX_OPTIONS = 16
# Map-group parameters that are not "advanced setup" map options (map / size / seed / wrap are set elsewhere)
NOT_OPTIONS = {"MAP_SCRIPT", "MAP_SIZE", "RANDOM_SEED", "MAP_WRAP_ON"}
# Chinese of the game's own text (DebugLocalization.sqlite zh_Hans_CN), used when no localization DB is readable
ZH_FALLBACK = {
    "LOC_MAP_WORLD_AGE_NAME": "世界纪元", "LOC_MAP_WORLD_AGE_NEW_NAME": "新", "LOC_MAP_WORLD_AGE_STANDARD_NAME": "标准",
    "LOC_MAP_WORLD_AGE_OLD_NAME": "旧", "LOC_MAP_WORLD_AGE_RANDOM_NAME": "随机",
    "LOC_MAP_TEMPERATURE_NAME": "温度", "LOC_MAP_TEMPERATURE_HOT_NAME": "热", "LOC_MAP_TEMPERATURE_STANDARD_NAME": "标准",
    "LOC_MAP_TEMPERATURE_COLD_NAME": "冷", "LOC_MAP_TEMPERATURE_RANDOM_NAME": "随机",
    "LOC_MAP_RAINFALL_NAME": "降雨量", "LOC_MAP_RAINFALL_ARID_NAME": "干旱", "LOC_MAP_RAINFALL_STANDARD_NAME": "标准",
    "LOC_MAP_RAINFALL_WET_NAME": "潮湿", "LOC_MAP_RAINFALL_RANDOM_NAME": "随机",
    "LOC_MAP_SEA_LEVEL_NAME": "海平面", "LOC_MAP_SEA_LEVEL_LOW_NAME": "低", "LOC_MAP_SEA_LEVEL_STANDARD_NAME": "标准",
    "LOC_MAP_SEA_LEVEL_HIGH_NAME": "高", "LOC_MAP_SEA_LEVEL_RANDOM_NAME": "随机",
    "LOC_MAP_RESOURCES_NAME": "资源", "LOC_MAP_RESOURCES_SPARSE_NAME": "稀少", "LOC_MAP_RESOURCES_STANDARD_NAME": "标准",
    "LOC_MAP_RESOURCES_ABUNDANT_NAME": "丰富", "LOC_MAP_RESOURCES_RANDOM_NAME": "随机",
    "LOC_MAP_START_POSITION_NAME": "启动位置", "LOC_MAP_START_POSITION_BALANCED_NAME": "平衡",
    "LOC_MAP_START_POSITION_STANDARD_NAME": "标准", "LOC_MAP_START_POSITION_LEGENDARY_NAME": "传奇",
}
# Short explanation per standard option (the player's words in brackets), shown under the label
HINT_ZH = {"world_age": "新 = 山丘山脉多，旧 = 平坦", "temperature": "热 = 沙漠多，冷 = 冻土雪地多",
           "rainfall": "即潮湿度：影响森林、雨林、沼泽", "sea_level": "高 = 水域多、陆地少",
           "resources": "资源丰富度", "start": "即出生点：平衡 / 标准 / 传奇（平衡、传奇会在出生点附近补资源）"}


class OptionError(ValueError):
    pass


# ------------------------------------------------------------------ parsing / formatting (engine command lines)
def parse_map_options(text):
    """"world_age=1,sea_level=3" (also a dict) -> {"world_age": 1, "sea_level": 3}. Generic: any MapConfiguration
    id with an integer value (the catalog check is the app's job; a capture may carry any value)."""
    if text in (None, ""):
        return {}
    if isinstance(text, dict):
        items = list(text.items())
    else:
        items = []
        for part in str(text).replace(";", ",").split(","):
            part = part.strip()
            if not part:
                continue
            if "=" not in part:
                raise OptionError("map option %r: expected key=value" % part)
            k, v = part.split("=", 1)
            items.append((k.strip(), v.strip()))
    out = {}
    for k, v in items:
        if not isinstance(k, str) or not KEY_RX.match(k):
            raise OptionError("map option key %r is not valid" % (k,))
        if isinstance(v, bool):
            raise OptionError("map option %s: value must be an integer" % k)
        try:
            iv = int(v) if not isinstance(v, float) else None
        except (TypeError, ValueError):
            iv = None
        if iv is None or not VALUE_MIN <= iv <= VALUE_MAX:
            raise OptionError("map option %s: value %r must be an integer in %d..%d" % (k, v, VALUE_MIN, VALUE_MAX))
        if k in out:
            raise OptionError("map option %s given twice" % k)
        out[k] = iv
    if len(out) > MAX_OPTIONS:
        raise OptionError("too many map options")
    return out


def format_map_options(opts):
    """{"sea_level": 3, "world_age": 1} -> "sea_level=3,world_age=1" (sorted, stable for keys / file names)."""
    return ",".join("%s=%d" % (k, int(opts[k])) for k in sorted(opts or {}))


# ------------------------------------------------------------------ catalog
def _ro(path):
    import env               # mapgen/env.py (same directory)
    return env.connect_ro(path)


def _xml_tables(path, tables):
    try:
        root = ET.parse(path).getroot()
    except (OSError, ET.ParseError):
        return {t: [] for t in tables}
    out = {t: [] for t in tables}
    for node in root:
        if node.tag in out:
            out[node.tag] += [dict(r.attrib) for r in node if r.tag == "Row"]
    return out


def dlc_config_files(game_dir):
    """Configuration XML of the installed DLC packs (Config\\*.xml, Data\\*Config*.xml / *Maps*.xml; scenario packs
    excluded) in pack order (same selection as app/gamedata._dlc_config_files)."""
    out = []
    root = os.path.join(game_dir or "", "DLC")
    try:
        packs = sorted(os.listdir(root), key=str.lower)
    except OSError:
        return out
    for p in packs:
        if "scenario" in p.lower():
            continue
        for sub, filt in (("Config", None), ("Data", ("config", "maps"))):
            try:
                names = sorted(os.listdir(os.path.join(root, p, sub)))
            except OSError:
                continue
            for n in names:
                low = n.lower()
                if low.endswith(".xml") and (filt is None or any(f in low for f in filt)):
                    out.append(os.path.join(root, p, sub, n))
    return out


def _sources(config_db, game_dir, hid_dir, profile):
    """[(label, {"Parameters": rows, "DomainValues": rows, "ParameterDependencies": rows})] in load order."""
    T = ("Parameters", "DomainValues", "ParameterDependencies")
    srcs = []
    base = os.path.join(game_dir or "", "Base", "Assets", "Configuration", "Data")
    for n in ("SetupParameters.xml", "MapSettings.xml"):
        p = os.path.join(base, n)
        if os.path.isfile(p):
            srcs.append(("game " + n, _xml_tables(p, T)))
    if config_db and os.path.isfile(config_db):
        try:
            con = _ro(config_db)
            con.row_factory = sqlite3.Row
            try:
                d = {}
                for t in T:
                    try:
                        d[t] = [{k: (None if r[k] is None else str(r[k])) for k in r.keys()}
                                for r in con.execute("select * from %s" % t)]
                    except sqlite3.Error:
                        d[t] = []
                srcs.append(("configuration DB", d))
            finally:
                con.close()
        except sqlite3.Error:
            pass
    for p in dlc_config_files(game_dir):
        srcs.append(("DLC " + os.path.relpath(p, os.path.join(game_dir, "DLC")), _xml_tables(p, T)))
    if profile == "hid" and hid_dir:
        p = os.path.join(hid_dir, "Configs", "MapScripts.xml")
        if os.path.isfile(p):
            srcs.append(("HID Configs/MapScripts.xml", _xml_tables(p, T)))
    return srcs


def _truthy(v, default=True):
    if v in (None, ""):
        return default
    return str(v).strip().lower() not in ("0", "false")


def _int(v):
    try:
        return int(str(v).strip())
    except (TypeError, ValueError):
        return None


def _loc(loc_db, tags):
    if not loc_db or not os.path.isfile(loc_db) or not tags:
        return {}
    try:
        con = _ro(loc_db)
        try:
            q = "select Tag, Text from LocalizedText where Language='zh_Hans_CN' and Tag in (%s)" % ",".join("?" * len(tags))
            return dict(con.execute(q, sorted(tags)).fetchall())
        finally:
            con.close()
    except sqlite3.Error:
        return {}


def load_sources(config_db=None, game_dir=None, hid_dir=None, profile="hid"):
    """The rows options_for reads (pass them as sources= when listing many scripts)."""
    return _sources(config_db, game_dir, hid_dir, profile)


def options_for(script, config_db=None, game_dir=None, hid_dir=None, profile="hid", loc_db=None, sources=None):
    """Advanced-setup map options of one map script, as the game's setup screen offers them.

    script: engine spec "MOD:Rivers.lua" / "XP2:Continents.lua" or a bare file name.
    -> [{"id": ConfigurationId, "param": ParameterId, "zh", "hint", "default", "sort", "source",
         "values": [{"value", "zh", "random"}]}], the standard six in STANDARD_KEYS order, then by SortIndex. Every value listed can be generated (random
    values are drawn by the script from the map RNG, see the module docstring)."""
    file = os.path.basename(str(script).split(":", 1)[-1].replace("\\", "/"))
    srcs = sources if sources is not None else _sources(config_db, game_dir, hid_dir, profile)
    params, order = {}, []
    deps = {}
    dvals = {}
    for label, d in srcs:
        for r in d["ParameterDependencies"]:
            deps.setdefault(r.get("ParameterId"), {})[(r.get("ConfigurationId"), r.get("Operator"),
                                                        r.get("ConfigurationValue"))] = r
        for r in d["DomainValues"]:
            if r.get("Key1") or r.get("Key2"):
                continue
            v = _int(r.get("Value"))
            if v is None:
                continue
            dvals.setdefault(r.get("Domain"), {})[v] = (r.get("Name") or "", _int(r.get("SortIndex")) or 0)
        for r in d["Parameters"]:
            if (r.get("ConfigurationGroup") or "") != "Map" or (r.get("ConfigurationId") or "") in NOT_OPTIONS:
                continue
            k1, k2 = r.get("Key1"), r.get("Key2")
            generic = not k1 and not k2
            mine = k1 == "Map" and k2 is not None and os.path.basename(k2.replace("\\", "/")) == file
            if not (generic or mine):
                continue
            if not _truthy(r.get("SupportsSinglePlayer")) or not _truthy(r.get("Visible")):
                continue
            pid = r.get("ParameterId")
            if pid not in params:
                order.append(pid)
            params[pid] = dict(r, _source=label)
    out = []
    for pid in order:
        r = params[pid]
        ok = True
        for (cid, op, val), _ in (deps.get(pid) or {}).items():
            if cid != "MAP_SCRIPT":
                continue                          # WORLD_BUILDER etc.: false in a normal game
            same = os.path.basename(str(val).replace("\\", "/")) == file
            if (op == "NotEquals" and same) or (op == "Equals" and not same):
                ok = False
        dom = dvals.get(r.get("Domain"))
        default = _int(r.get("DefaultValue"))
        if not ok or not dom or default is None:
            continue
        out.append({"id": r["ConfigurationId"], "param": pid, "name_tag": r.get("Name") or "",
                    "default": default, "sort": _int(r.get("SortIndex")) or 0, "source": r["_source"],
                    "values": [{"value": v, "name_tag": n} for v, (n, s) in sorted(dom.items(), key=lambda e: (e[1][1], e[0]))]})
    tags = {o["name_tag"] for o in out} | {v["name_tag"] for o in out for v in o["values"]}
    zh = dict(ZH_FALLBACK)
    zh.update({k: v for k, v in _loc(loc_db, {t for t in tags if t}).items() if v})
    for o in out:
        o["zh"] = zh.get(o["name_tag"]) or o["param"]
        o["hint"] = HINT_ZH.get(o["id"], "")
        for v in o["values"]:
            v["zh"] = zh.get(v["name_tag"]) or str(v["value"])
            v["random"] = "_RANDOM_" in v["name_tag"]
        if o["default"] not in {v["value"] for v in o["values"]}:
            o["values"].append({"value": o["default"], "name_tag": "", "zh": str(o["default"]), "random": False})
    rank = {k: i for i, k in enumerate(STANDARD_KEYS)}
    out.sort(key=lambda o: (rank.get(o["id"], len(rank)), o["sort"], o["id"]))
    return out


def validate(choice, options):
    """Check a request's {id: value} against options_for(...). Unknown ids or values -> OptionError (Chinese).
    -> the NON-default choices only ({} = all defaults), the form every run spec / share code stores."""
    if choice in (None, ""):
        return {}
    if not isinstance(choice, dict) or len(choice) > MAX_OPTIONS:
        raise OptionError("高级设置格式错误")
    by_id = {o["id"]: o for o in options}
    out = {}
    for k, v in choice.items():
        o = by_id.get(k)
        if o is None:
            raise OptionError("这个地图脚本没有高级设置项 %s（换过地图脚本？请重新选择）" % k)
        if isinstance(v, bool):
            raise OptionError("高级设置 %s 的值无效" % o["zh"])
        try:
            iv = int(v)
        except (TypeError, ValueError):
            raise OptionError("高级设置 %s 的值无效" % o["zh"])
        if iv not in {x["value"] for x in o["values"]}:
            raise OptionError("高级设置 %s 没有取值 %s" % (o["zh"], v))
        if iv != o["default"]:
            out[k] = iv
    return out


def describe(choice, options=None, sep="；"):
    """Chinese text of the non-default choices, e.g. "海平面：高；资源：丰富" ("" when all defaults). Without a
    catalog the standard names are used (ZH_FALLBACK), unknown ids / values are shown raw."""
    if not choice:
        return ""
    by_id = {o["id"]: o for o in options or []}
    std = {"world_age": ("LOC_MAP_WORLD_AGE", ("NEW", "STANDARD", "OLD", "RANDOM")),
           "temperature": ("LOC_MAP_TEMPERATURE", ("HOT", "STANDARD", "COLD", "RANDOM")),
           "rainfall": ("LOC_MAP_RAINFALL", ("ARID", "STANDARD", "WET", "RANDOM")),
           "sea_level": ("LOC_MAP_SEA_LEVEL", ("LOW", "STANDARD", "HIGH", "RANDOM")),
           "resources": ("LOC_MAP_RESOURCES", ("SPARSE", "STANDARD", "ABUNDANT", "RANDOM")),
           "start": ("LOC_MAP_START_POSITION", ("BALANCED", "STANDARD", "LEGENDARY"))}
    rank = {k: i for i, k in enumerate(STANDARD_KEYS)}
    parts = []
    for k in sorted(choice, key=lambda k: (rank.get(k, 99), k)):
        v = choice[k]
        o = by_id.get(k)
        if o:
            name = o["zh"]
            vz = next((x["zh"] for x in o["values"] if x["value"] == v), str(v))
        elif k in std:
            pre, names = std[k]
            name = ZH_FALLBACK.get(pre + "_NAME", k)
            vz = ZH_FALLBACK.get("%s_%s_NAME" % (pre, names[v - 1]), str(v)) if isinstance(v, int) and 1 <= v <= len(names) else str(v)
        else:
            name, vz = k, str(v)
        parts.append("%s：%s" % (name, vz))
    return sep.join(parts)
