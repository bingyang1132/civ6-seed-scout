"""Map fingerprint (地图指纹): which map logic and which map data a map was generated with.

    local(...)            -> components of THIS machine: {"profile", "maps", "post": {key: digest}, "data"}
    combine(comp, keys)   -> "<scripts>-<data>", 8 hex digits each: the id that is shown and stored
    check(...)            -> components + state for 设置 → 环境检测 (detect.detect_all, info["map_fp"])
    compare(a, b)         -> which part of two ids differs

SCRIPTS part: the Lua the generator would really run. "maps" = every .lua under HID's Maps folder plus the game's own
map scripts and utilities that HID does not replace (session.include_dirs; the vanilla profile has only the latter).
Scripts of other DLC packs (session.dlc_script_dirs) are left out: which packs a player owns must not change the id,
and the game build is checked separately (detect.gamecore_build). "post" = one digest per post-pass entry
(postpass.POSTPASS_MODS): its scripts, HID's own scripts that go with it ("hid_before") and what they include().
Only the entries that run for a map count towards its id.
DATA part: the gameplay-DB tables the generator reads (DATA below), found by recording every GameInfo / DB access of
real sessions (12 map scripts, HID of 2026-09 and 2026-12-22, vanilla) and by listing GameInfo.X in the map Lua; no
names or texts, and rows that cannot matter are filtered out. The map-affecting game modes of the last game are taken
out first, as the generator does.

What it is for: reminders only, nothing is ever blocked.
  verified    the scripts part equals one whose maps were compared plot by plot with real games (mapfp_known.py)
  unverified  never compared: a calm note, not a warning
  stale       map-related files are newer than the last game: new scripts would run on old data (visible reminder)
The data part never makes anyone "unverified": other mods change it legitimately and the generator follows it. It is
only compared between two machines (favourites, share codes).
unregistered(): HID gameplay scripts that change the map when a game starts and that the generator does not know.

After a new HID version passed the captures:  python mapfp.py   prints the digests to add to mapfp_known.py.
If DATA or the way the digests are made ever changes, give the id another shape (RX_ID): ids of two shapes are not
compared (compare() -> None), so nobody is told that a map differs only because the roller was updated.
"""
import hashlib
import json
import os
import re
import sqlite3
import xml.etree.ElementTree as ET

import mapfp_known
from paths import engine_env

RX_ID = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{8}$")
STALE_SLACK = 60        # seconds

# ---------------------------------------------------------------------------------------------- data part
# GlobalParameters rows read by the map Lua and by the engine (startpos.py, features.py, areas.py)
PARAMS = (
    "AVOID_FEATURE_MAX_MULTIPLIER", "AVOID_FEATURE_MAX_THRESHOLD", "BONUS_RESOURCE_FERTILITY",
    "CITY_FOOD_CONSUMPTION_PER_POPULATION", "CLIMATE_CHANGE_PERCENT_COASTAL_LOWLANDS", "COAST_FERTILITY",
    "FRESH_WATER_FERTILITY", "GOLD_EQUIVALENT_OTHER_YIELDS", "ICE_TILES_PERCENT", "LAKE_MAX_AREA_SIZE",
    "LAKE_PLOT_RANDOM", "LUXURY_RESOURCE_FERTILITY", "MOUNTAIN_ADJACENT_FERTILITY",
    "NATURAL_WONDER_ADJACENT_FERTILITY", "OCEAN_MIN_WATER_SIZE", "RIVER_FERTILITY", "RIVER_PLOTS_PER_EDGE",
    "RIVER_SEA_WATER_RANGE_DEFAULT", "RIVER_SOURCE_RANGE_DEFAULT", "SNOW_ICE_FERTILITY",
    "START_DISTANCE_FERTILITY_EXCLUSION_ZONE", "START_DISTANCE_MAJOR_CIVILIZATION",
    "START_DISTANCE_MAJOR_NATURAL_WONDER", "START_DISTANCE_MINOR_CIVILIZATION_START",
    "START_DISTANCE_MINOR_MAJOR_CIVILIZATION", "START_DISTANCE_MINOR_NATURAL_WONDER", "START_DISTANCE_RANGE_MAJOR",
    "START_FERTILITY_WEIGHT_BONUS", "START_FERTILITY_WEIGHT_CONTINENTAL_DIVIDE", "START_FERTILITY_WEIGHT_LUXURY",
    "START_LEGENDARY_BONUS_QUANTITY", "START_LEGENDARY_LUXURY_QUANTITY", "STRATEGIC_RESOURCE_FERTILITY",
    "STRATEGIC_RESOURCE_FERTILITY_STARTING_ERA_ADDITIONAL", "STRATEGIC_RESOURCE_FERTILITY_STARTING_ERA_RANGE",
    "TUNDRA_FERTILITY_MODIFIER")
_SIZES = "Duel Tiny Small Standard Large Huge"
_GOODY = "ImprovementType IN (SELECT ImprovementType FROM Improvements WHERE Goody = 1)"
# (table, columns, keep row order, filter). Row order counts where GameInfo's Index is used (rowid order); pure link
# tables are sorted, so the order in which two mods added their rows does not matter.
DATA = (
    ("Terrains", "TerrainType Hills Impassable Mountain ShallowWater Water", True, None),
    ("Terrain_YieldChanges", "TerrainType YieldType YieldChange", False, None),
    ("Features", "FeatureType AddsFreshWater Coast CustomPlacement DoubleAdjacentTerrainYield FollowRulesInWB "
                 "Impassable Lake MaxDistanceLand MinDistanceLand MinDistanceNW NaturalWonder NoAdjacentFeatures "
                 "NoCoast NoResource NoRiver RequiresRiver Tiles", True, None),
    ("Feature_AdjacentFeatures", "FeatureType FeatureTypeAdjacent", False, None),
    ("Feature_AdjacentTerrains", "FeatureType TerrainType", False, None),
    ("Feature_AdjacentYields", "FeatureType YieldType YieldChange", False, None),
    ("Feature_Floodplains", "FeatureType", False, None),
    ("Feature_NotAdjacentTerrains", "FeatureType TerrainType", False, None),
    ("Feature_NotNearFeatures", "FeatureType FeatureTypeAvoid", False, None),
    ("Feature_ValidTerrains", "FeatureType TerrainType", False, None),
    ("Feature_YieldChanges", "FeatureType YieldType YieldChange", False, None),
    ("Resources", "ResourceType AdjacentToLand Frequency LakeEligible NoRiver PeakEra PrereqCivic PrereqTech "
                  "RequiresRiver ResourceClassType RevealedEra SeaFrequency", True, None),
    ("Resource_Distribution", "Continents Scarce Average Plentiful PercentAdjusted", True, None),
    ("Resource_SeaLuxuries", "MapArgument " + _SIZES, True, None),
    ("Resource_SeaStrategics", "MapArgument " + _SIZES, True, None),
    ("Resource_ValidFeatures", "ResourceType FeatureType", False, None),
    ("Resource_ValidTerrains", "ResourceType TerrainType", False, None),
    ("Resource_YieldChanges", "ResourceType YieldType YieldChange", False, None),
    ("TypeTags", "Type Tag", False, "Type IN (SELECT ResourceType FROM Resources)"),
    ("HD_BanResourcesOnTerrainsOrFeatures", "ResourceType TerrainType FeatureType", False, None),
    ("HD_Monopoly_Resource_Categories", "ResourceType Category", False, None),
    ("StartBiasFeatures", "CivilizationType FeatureType Tier", True, None),
    ("StartBiasResources", "CivilizationType ResourceType Tier", True, None),
    ("StartBiasRivers", "CivilizationType Tier", True, None),
    ("StartBiasTerrains", "CivilizationType TerrainType Tier", True, None),
    ("HD_Negative_StartBiasFeatures", "CivilizationType FeatureType", True, None),
    ("Civilizations", "CivilizationType StartingCivilizationLevelType", False, None),
    ("CivilizationLeaders", "CivilizationType LeaderType", False, None),
    ("Leaders_XP2", "LeaderType OceanStart", False, None),
    ("Maps", "MapSizeType GridWidth GridHeight Continents DefaultPlayers NumNaturalWonders PlateValue", True, None),
    ("Continents", "ContinentType", True, None),
    ("CoastalLowlands", "CoastalLowlandType", True, None),
    ("Yields", "YieldType DefaultValue", True, None),
    ("Eras", "EraType ChronologyIndex", True, None),
    ("Technologies", "TechnologyType EraType", False, "TechnologyType IN (SELECT PrereqTech FROM Resources)"),
    ("Civics", "CivicType EraType", False, "CivicType IN (SELECT PrereqCivic FROM Resources)"),
    ("Improvements", "ImprovementType Coast Domain Goody GoodyRange MinimumAppeal RequiresRiver SameAdjacentValid "
                     "TilesPerGoody", True, "Goody = 1"),
    ("Improvements_XP2", "ImprovementType AllowImpassableMovement", False, _GOODY),
    ("Improvement_ValidFeatures", "ImprovementType FeatureType PrereqTech PrereqCivic", False, _GOODY),
    ("Improvement_ValidTerrains", "ImprovementType TerrainType PrereqTech PrereqCivic", False, _GOODY),
    ("Improvement_ValidResources", "ImprovementType ResourceType", False, None),
    ("RandomEvents", "EffectOperatorType IceLoss", False, None),
    ("GameCapabilities", "GameCapability", False, "GameCapability = 'CAPABILITY_MEGADISASTERS'"),
    ("GlobalParameters", "Name Value", False, "Name IN (%s)" % ",".join("'%s'" % p for p in PARAMS)),
)
TABLES = tuple(t[0] for t in DATA)
_CACHE = {}             # file / DB state -> digest


def _short(h):
    return h.hexdigest()[:8]


def _remember(key, state, make):
    """make() cached under key while state is unchanged (one entry per key)."""
    hit = _CACHE.get(key)
    if hit is None or hit[0] != state:
        _CACHE[key] = hit = (state, make())
    return hit[1]


def _stat(p):
    try:
        st = os.stat(p)
        return st.st_mtime_ns, st.st_size
    except OSError:
        return None


def data_digest(gameplay_db, profile="hid", game_dir=""):
    """Digest of the map-relevant data of a gameplay DB (None when unreadable)."""
    st = _stat(gameplay_db) if gameplay_db else None
    return _remember(("data", gameplay_db, profile), st, lambda: _data(gameplay_db, profile, game_dir)) if st else None


def _data(gameplay_db, profile, game_dir):
    con = sqlite3.connect(":memory:")
    try:
        src = engine_env.connect_ro(gameplay_db)
        try:
            src.backup(con)
        finally:
            src.close()
        try:                    # without the last game's map-affecting modes, like a session (gamemodes.apply)
            import gamemodes
            con.create_function("Make_Hash", 1, lambda s: gamemodes._type_hash(s) if s is not None else None)
            gamemodes.apply_con(con, [], profile, game_dir)
        except Exception:  # noqa: BLE001  (then with them)
            pass
        return _data_con(con)
    except sqlite3.Error:
        return None
    finally:
        con.close()


def _data_con(con):
    h = hashlib.sha256()
    for table, cols, ordered, where in DATA:
        have = {r[1] for r in con.execute('pragma table_info("%s")' % table)}
        h.update(("\n#%s:" % table).encode())
        if not have:
            continue
        use = [c for c in cols.split() if c in have]
        h.update(",".join(use).encode())
        try:
            rows = con.execute('SELECT %s FROM "%s"%s ORDER BY rowid' % (
                ",".join('"%s"' % c for c in use), table, " WHERE " + where if where else "")).fetchall()
        except sqlite3.Error:   # a filter column this schema lacks
            h.update(b"?")
            continue
        out = ["|".join("" if v is None else str(v) for v in r) for r in rows]
        for line in out if ordered else sorted(out):
            h.update(("\n" + line).encode("utf-8"))
    return _short(h)


# ------------------------------------------------------------------------------------------- scripts part
def normalise(raw):
    """File content without what differs between a Git checkout and a Workshop copy: BOM, line ends, last blanks."""
    if raw.startswith(b"\xef\xbb\xbf"):
        raw = raw[3:]
    return raw.replace(b"\r\n", b"\n").replace(b"\r", b"\n").rstrip()


def _file_digest(path):
    def read():
        with open(path, "rb") as f:
            return hashlib.sha256(normalise(f.read())).hexdigest()
    st = _stat(path)
    try:
        return _remember(("file", path), st, read) if st else "-"
    except OSError:
        return "-"


def _lua_files(top):
    """{path below top, lower case, '/'}: path of every .lua under a folder."""
    out = {}
    for d, _dirs, names in os.walk(top or ""):
        for n in names:
            if n.lower().endswith(".lua"):
                p = os.path.join(d, n)
                out[os.path.relpath(p, top).replace("\\", "/").lower()] = p
    return out


def map_files(profile, game_dir, hid_dir):
    """{name in the digest: path} of the map Lua the generator uses in this profile."""
    out = {}
    if profile == "hid":
        out = {"maps/" + k: p for k, p in _lua_files(os.path.join(hid_dir, "Maps") if hid_dir else "").items()}
    seen = {k.rsplit("/", 1)[-1] for k in out}
    for part in (("DLC", "Expansion2", "Maps"), ("Base", "Assets", "Maps")):       # = session.include_dirs
        for sub in ((), ("Utility",)):
            d = os.path.join(game_dir or "", *part, *sub)
            try:
                names = sorted(os.listdir(d)) if game_dir else []
            except OSError:
                names = []
            for n in names:
                if n.lower().endswith(".lua") and n.lower() not in seen:
                    seen.add(n.lower())
                    out["game/" + n.lower()] = os.path.join(d, n)
    return out


def _digest(files):
    """Digest of {name: path} (independent of where the folders are)."""
    h = hashlib.sha256()
    for k in sorted(files):
        h.update(("%s %s\n" % (k, _file_digest(files[k]))).encode("utf-8"))
    return _short(h)


_RX_INCLUDE = re.compile(r"\binclude\s*\(?\s*[\"']([^\"']+)[\"']")


def _read_code(path):
    """Lua source without line comments."""
    try:
        with open(path, encoding="utf-8-sig", errors="replace") as f:
            return "\n".join(line.split("--", 1)[0] for line in f)
    except OSError:
        return ""


def _includes(path):
    st = _stat(path)
    return _remember(("inc", path), st, lambda: _RX_INCLUDE.findall(_read_code(path))) if st else []


def post_files(entry, root, hid_dir, profile="hid"):
    """{name: path} of a post-pass entry's Lua: scripts, HID's scripts before it, and their include()s that the mod
    itself brings (HID's and the game's utilities are already in "maps"). {} when the mod is not installed."""
    if not root or not all(os.path.isfile(os.path.join(root, s)) for s in entry.get("scripts") or [""]):
        return {}
    out, todo = {}, [os.path.join(root, s) for s in entry["scripts"]]
    dirs = [_lua_files(os.path.join(root, d)) for d in entry.get("includes") or []]
    while todo:
        p = todo.pop()
        k = os.path.basename(p).lower()
        if k in out:
            continue
        out[k] = p
        for name in _includes(p):
            n = name.lower() if name.lower().endswith(".lua") else name.lower() + ".lua"
            todo += [d[n] for d in dirs if n in d][:1]
    if profile == "hid" and hid_dir:
        for s in entry.get("hid_before") or []:
            if os.path.isfile(os.path.join(hid_dir, s)):
                out["hid/" + s.lower()] = os.path.join(hid_dir, s)
    return out


def _entry_root(entry, env, hid_dir):
    return hid_dir if entry.get("guid", "").lower() == engine_env.HID_GUID else \
        env.find_mod(entry.get("guid"), None, entry.get("workshop_id"))


def local(profile, game_dir, hid_dir, mods_dir, workshop_dir, gameplay_db, registry):
    """Components of this machine; registry = postpass entries (detect.load_postpass_registry()["supported"])."""
    env = engine_env.Env(explicit={"mods_dir": mods_dir, "workshop_dir": workshop_dir}, use_config=False)
    files = map_files(profile, game_dir, hid_dir)
    post, used = {}, dict(files)
    for e in registry:
        pf = post_files(e, _entry_root(e, env, hid_dir), hid_dir, profile)
        if pf:
            post[e["key"]] = _digest(pf)
            used.update({"%s/%s" % (e["key"], k): p for k, p in pf.items()})
    return {"profile": profile, "maps": _digest(files) if files else None, "post": post,
            "data": data_digest(gameplay_db, profile, game_dir)}, used


def combine(comp, post_keys):
    """Id of a map made with these components and post-pass entries; None when a part is unknown."""
    if not comp or not comp.get("maps") or not comp.get("data"):
        return None
    post = comp.get("post") or {}
    h = hashlib.sha256(comp["maps"].encode())
    for k in sorted(set(post_keys or [])):
        h.update(("|%s:%s" % (k, post.get(k) or "-")).encode())
    return "%s-%s" % (_short(h), comp["data"])


def compare(a, b):
    """{"scripts": differs?, "data": differs?} of two ids; None when one is missing or malformed."""
    if not (isinstance(a, str) and isinstance(b, str) and RX_ID.match(a) and RX_ID.match(b)):
        return None
    return {"scripts": a[:8] != b[:8], "data": a[9:] != b[9:]}


def difference_text(diff):
    """What to tell the user about compare()'s result ("" = same map logic and data, or unknown)."""
    if not diff or not (diff["scripts"] or diff["data"]):
        return ""
    if diff["scripts"] and diff["data"]:
        what = "地图脚本和游戏数据都不同（和而不同或其他模组的版本、组合不一样）"
    elif diff["scripts"]:
        what = "地图脚本不同（和而不同或改地图的模组版本不一样）"
    else:
        what = "游戏数据不同（启用的模组或它们的版本不一样）"
    return what + "，重新生成的地图可能不一样"


# --------------------------------------------------------------------------------------------- known / state
def is_verified(comp, post_keys, kn=None):
    """The scripts part passed a comparison with real games: maps and every post-pass script that takes part."""
    kn = {"maps": mapfp_known.MAPS, "post": mapfp_known.POST} if kn is None else kn
    return bool(comp.get("maps")) and comp["maps"] in (kn["maps"].get(comp["profile"]) or {}) and \
        all((comp.get("post") or {}).get(k) in (kn["post"].get(k) or {}) for k in post_keys or [])


def _file_time(p):
    """Newest of written / created: unpacked archives and copied folders keep the old write time."""
    try:
        st = os.stat(p)
        return max(st.st_mtime, getattr(st, "st_birthtime", 0) or (st.st_ctime if os.name == "nt" else 0))
    except OSError:
        return 0


def _modinfo(hid_dir):
    """HID's modinfo, parsed (None when absent / unreadable); cached by file state."""
    try:
        p = next(os.path.join(hid_dir, n) for n in sorted(os.listdir(hid_dir)) if n.lower().endswith(".modinfo"))
    except (OSError, StopIteration, TypeError):
        return None

    def parse():
        try:
            return ET.parse(p).getroot()
        except (OSError, ET.ParseError):
            return None
    return _remember(("modinfo", hid_dir), (p, _stat(p)), parse)


def _action_files(root, tag):
    """[(file, criteria id)] of the in-game actions of one kind."""
    out = []
    for e in root.iter(tag) if root is not None else ():
        crit = (e.get("criteria") or "").split(",")
        out += [((f.text or "").strip().replace("\\", "/"), [c.strip() for c in crit if c.strip()]) for f in e.findall("File")]
    return out


_RX_TABLES = re.compile(r"\b(?:%s)\b" % "|".join(TABLES), re.I)


def newer_files(used, hid_dir, profile, db_time):
    """Map-related files newer than the game that wrote the gameplay DB: the map Lua in use, and HID's data files that
    touch a table of DATA (only files that are newer are opened)."""
    if not db_time:
        return []
    t = db_time + STALE_SLACK
    out = [p for k, p in sorted(used.items()) if not k.startswith("game/") and _file_time(p) > t]
    if profile == "hid" and hid_dir:
        for f in sorted({f for f, _c in _action_files(_modinfo(hid_dir), "UpdateDatabase")}):
            p = os.path.join(hid_dir, f)
            if _file_time(p) > t:
                try:
                    with open(p, encoding="utf-8-sig", errors="replace") as fh:
                        if _RX_TABLES.search(fh.read()):
                            out.append(p)
                except OSError:
                    pass
    return out


# why a game has to be started after an update or another choice of mods (shown wherever that is asked for)
WHY = "资源和出生点的规则要等游戏开局、把所有模组合在一起才会生成，刷图器只能读上一局留下的那份。"


UNNAMED = "改地图的模组"


def owners(files, used, hid_dir, registry):
    """Name of the mod(s) the files of newer_files() belong to: 和而不同, or map mods of the registry."""
    root = os.path.normcase(os.path.abspath(hid_dir)).rstrip("\\/") + os.sep if hid_dir else None
    key, names = {p: k.split("/", 1)[0] for k, p in used.items()}, {e["key"]: e.get("name") or e["key"] for e in registry}
    who = ["和而不同" if root and os.path.normcase(os.path.abspath(p)).startswith(root) else names.get(key.get(p), UNNAMED)
           for p in files]
    return "、".join(sorted(set(who), key=lambda n: (n != "和而不同", n)))


def stale_notice(who):
    """The stale case for the player: {"text": the reminder (also asked before a batch), "why": the reason, folded away}."""
    hd = "和而不同" in who
    how = "在和而不同规则下" if hd else "启用%s" % who if who != UNNAMED else ""
    return {"text": "提醒：%s已更新。需要%s新开一局进到第一回合，刷图器会自动同步数据。此前刷图可能导致不一致" % (who, how),
            "why": "地图脚本由刷图器直接读%s的文件，更新后马上就是新的。%s%s" % (
                who, WHY, "例如和而不同改版后，荷兰从偏好海岸改成了偏好泛滥平原，用旧规则刷图，荷兰的出生点就不对。" if hd else "")}


# ------------------------------------------------------------------------ HID gameplay scripts we do not know
FLAGS = ("Suk_Kelp_Spawned", "Suk_Oceans_Resources_Spawned")     # properties that switch another map script off
# events the game fires when a new game is loaded: their handlers count as run at the start
_START_EVENTS = ("NewGameInitialized", "LoadGameViewStateDone", "LoadScreenClose")
_RX_SETTER = re.compile(r"\b(?:TerrainBuilder|ResourceBuilder|ImprovementBuilder)\s*[.:]\s*Set\w+")
_RX_TOKEN = re.compile(
    r"--\[\[.*?\]\]|--[^\n]*|\[\[.*?\]\]|\"(?:\\.|[^\"\\\n])*\"|'(?:\\.|[^'\\\n])*'|[A-Za-z_]\w*(?:\s*[.:]\s*[A-Za-z_]\w*)*|[^\s\w]",
    re.S)


def _functions(src):
    """{function name (last part; "" = file level): [names it calls]}. Handlers of _START_EVENTS count as called at
    file level; other handlers run later in the game."""
    body, stack, prev = {"": []}, [""], []
    toks = [t for t in _RX_TOKEN.findall(src) if not t.startswith("--")]
    blocks = []
    for i, t in enumerate(toks):
        nxt = toks[i + 1] if i + 1 < len(toks) else ""
        if t == "function":
            if re.match(r"[A-Za-z_]", nxt) and nxt != "end":
                name = re.split(r"[.:]", nxt)[-1].strip()
            elif prev[-1:] == ["="] and len(prev) > 1:
                name = re.split(r"[.:]", prev[-2])[-1].strip()
            else:                   # passed to a call: its own node unless it is a new-game handler
                name = "" if any(e in p for p in prev[-4:] for e in _START_EVENTS) else "?%d" % i
            blocks.append(name)
            stack.append(name)
            body.setdefault(name, [])
        elif t in ("if", "do", "repeat"):
            blocks.append(None)
        elif t in ("end", "until"):
            if blocks and blocks.pop() is not None:
                stack.pop()
        elif re.match(r"[A-Za-z_]", t) and prev[-1:] != ["function"]:
            handler = nxt == ")" and any(e in p for p in prev[-3:] for e in _START_EVENTS)
            if nxt in ("(", "{") or nxt[:1] in "\"'" and nxt or handler:
                body["" if handler else stack[-1]].append(re.sub(r"\s", "", t))
        prev = (prev + [t])[-4:]
    return body


def _changes_map_at_start(src, shared):
    """True when loading the script (a new game does that) reaches a map setter or sets one of FLAGS."""
    fn = _functions(src)
    flags = any(f in "\n".join(line.split("--", 1)[0] for line in src.splitlines()) for f in FLAGS)
    seen, todo = set(), [""]
    while todo:
        f = todo.pop()
        if f in seen:
            continue
        seen.add(f)
        for call in fn.get(f) if f in fn else shared.get(f, ()):
            if _RX_SETTER.match(call) or (flags and call.endswith("SetProperty")):
                return True
            todo.append(re.split(r"[.:]", call)[-1])
    return False


def _criteria_met(root, ids, enabled_ids):
    """False only when a criterion surely fails: it needs a mod that is not enabled (ModInUse)."""
    if not ids or enabled_ids is None:
        return True
    for c in root.iter("Criteria"):
        if c.get("id") in ids:
            for m in c.iter("ModInUse"):
                mid = (m.text or (m[0].text if len(m) else "") or "").strip().lower()
                if re.match(r"^[0-9a-f-]{36}$", mid) and mid not in enabled_ids:
                    return False
    return True


def unregistered(hid_dir, registry, enabled_ids=None):
    """HID gameplay scripts (AddGameplayScripts) that change the map at the start of a new game but are not in the
    registry -> [relative path]. Limits: only handlers of _START_EVENTS are followed, not later game events."""
    root = _modinfo(hid_dir)
    if root is None or not registry or not any(e.get("scripts") for e in registry):
        return []
    have = {s.lower() for e in registry for k in ("scripts", "hid_before") for s in e.get(k) or []}
    todo = [(f, c) for f, c in _action_files(root, "AddGameplayScripts") if f.lower() not in have]
    en = None if enabled_ids is None else tuple(sorted(enabled_ids))
    state = (id(root), en, tuple(sorted(have)), tuple(_stat(os.path.join(hid_dir, f)) for f, _c in todo))

    def scan():
        src = {}
        for f, c in todo:
            try:
                with open(os.path.join(hid_dir, f), encoding="utf-8-sig", errors="replace") as fh:
                    src[f] = (fh.read(), c)
            except OSError:
                pass
        shared = {}
        for s, _c in src.values():      # functions of one HID script used by another (include)
            for name, calls in _functions(s).items():
                if name and not name.startswith("?"):
                    shared.setdefault(name, []).extend(calls)
        return [f for f, (s, c) in src.items() if _criteria_met(root, c, en) and _changes_map_at_start(s, shared)]
    return _remember(("unreg", hid_dir), state, scan)


# ------------------------------------------------------------------------------------- 设置 → 环境检测
def check(profile, game_dir, hid_dir, mods_dir, workshop_dir, gameplay_db, registry, enabled_ids, db_time, kn=None):
    """-> {"profile", "maps", "post", "data", "auto": [entries that take part by default], "id", "state":
    "verified" | "unverified" | "stale" | "unknown", "verified": bool, "text": one line for the page,
    "warnings": [reminders], "newer": [file names], "unregistered": [paths]}; stale: also "stale_who" (mod names) and
    "confirm" (stale_notice(), asked before a batch)."""
    comp, used = local(profile, game_dir, hid_dir, mods_dir, workshop_dir, gameplay_db, registry)
    auto = [e["key"] for e in registry if e["key"] in comp["post"]
            and (enabled_ids is None or e.get("guid", "").lower() in enabled_ids)]
    out = dict(comp, auto=auto, id=combine(comp, auto), warnings=[], newer=[], unregistered=[])
    who = "和而不同" if profile == "hid" else "游戏"
    if not comp["maps"]:
        out.update(state="unknown", verified=False, text="没有找到%s的地图脚本" % who)
        return out
    out["verified"] = is_verified(comp, auto, kn)
    out["state"] = "verified" if out["verified"] else "unverified"
    out["text"] = "已验证：这个版本的地图脚本刷出的图和游戏里逐格对比过，一致" if out["verified"] else \
        "未验证：这个版本的地图脚本还没有和游戏对比过，刷出的图可能和游戏里不一样"
    if out["verified"] and profile != "hid":        # the vanilla mode as a whole is still called experimental
        out["text"] = "地图脚本和游戏自带的一样，没有改动"
    act = {k: p for k, p in used.items() if k.split("/", 1)[0] in ("maps", "game") or k.split("/", 1)[0] in auto}
    new = newer_files(act, hid_dir, profile, db_time)
    out["newer"] = [os.path.basename(p) for p in new]
    if new:
        mod = owners(new, act, hid_dir, registry)
        out["stale_who"], out["confirm"] = mod, stale_notice(mod)
        out["state"] = "stale"
        out["text"] = "文件比上次开局新：先进游戏开一局（到第一回合即可）再刷图"
        out["warnings"].append(out["confirm"]["text"])
    if profile == "hid":
        out["unregistered"] = unregistered(hid_dir, registry, enabled_ids)
        if out["unregistered"]:
            out["warnings"].append(
                "这份和而不同有刷图器还不认识的脚本，它在开局时会改地图：%s。刷出的图很可能和游戏里不一样，请等刷图器更新。"
                % "、".join(os.path.basename(f) for f in out["unregistered"]))
    return out


def report_note(comp):
    """Short remark behind the id in a report, from the state recorded when the batch was started."""
    return {"unverified": "这个版本的地图脚本还没有和游戏对比过",
            "stale": "刷图时和而不同或模组的文件比上次开局新，可能和游戏里不一样"}.get((comp or {}).get("state"), "")


def main():
    """Print this machine's digests (to extend mapfp_known.py after the captures passed)."""
    import sys

    import detect
    import paths
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    r = detect.detect_all({}, paths.default_engine_dir(), paths.home_dir())["info"]["map_fp"]
    print(json.dumps({k: r[k] for k in ("profile", "maps", "post", "data", "id", "state", "newer", "unregistered")},
                     ensure_ascii=False, indent=1))


if __name__ == "__main__":
    main()
