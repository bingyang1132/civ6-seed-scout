"""Lists for the HID-specific filters and the share-code fingerprint, read from the gameplay DB (read-only).

lists(gameplay_db, names, mods_dir, loc_db) -> {
    "industry_categories": [{"key", "zh", "en", "resources", "buildings_zh": [...]}]   [] without HID usage data
    "natural_wonders":     [{"key": FEATURE_X, "zh"}]
    "strategic_resources": [{"key": RESOURCE_X, "zh", "reveal_zh"}]
    "resources":           [{"key", "zh", "class", "usages": [usage keys], "reveal_zh"}]   map-placed resources
                           (Frequency or SeaFrequency > 0), for the rule builder's resource selector
    "features":            [{"key", "zh"}]  non-wonder features        "terrains": [{"key", "zh", "shape", "water"}]
    "city_states":         [{"key": CIVILIZATION_X, "zh", "cat", "cat_zh"}]  with the city-state category
    "cs_categories":       [{"key": SCIENTIFIC, "zh"}]
    "map_sizes":           {MAPSIZE_X: {"W", "H", "natural_wonders"}}  (Maps table; feasibility hints)
}   wonders, resources, features, terrains and city states also have "en", the English name or "" (search only)
fingerprint(gameplay_db) -> short hash of the Features / Resources / Civilizations / Leaders type lists: two
machines with the same mod set and game version give the same value (used by share codes / favorites).
"""
import glob
import hashlib
import os
import re
import sqlite3

from gamedata import en_of
from paths import engine_env  # mapgen/env.py (paths puts mapgen/ on sys.path)
import sys

_FP_CACHE = {}
_LIST_CACHE = {}


def _ro(path):
    return engine_env.connect_ro(path)


def fingerprint(gameplay_db):
    if not gameplay_db or not os.path.isfile(gameplay_db):
        return None
    k = (gameplay_db, os.path.getmtime(gameplay_db))
    if k in _FP_CACHE:
        return _FP_CACHE[k]
    h = hashlib.sha256()
    try:
        con = _ro(gameplay_db)
        try:
            for tbl, col in (("Features", "FeatureType"), ("Resources", "ResourceType"),
                             ("Civilizations", "CivilizationType"), ("Leaders", "LeaderType")):
                rows = sorted(r[0] for r in con.execute("SELECT %s FROM %s" % (col, tbl)))
                h.update(("%s:%d:" % (tbl, len(rows))).encode())
                h.update("\n".join(rows).encode("utf-8"))
        finally:
            con.close()
    except sqlite3.Error:
        return None
    fp = h.hexdigest()[:10]
    _FP_CACHE[k] = fp
    return fp


def _hid_zh_texts(mods_dir, tags, hid_dir=None):
    """zh_Hans_CN text of the wanted LOC tags from the HID mod family's .sql files (literal tuples only)."""
    out = {}
    if not tags:
        return out
    files = []
    for d in [hid_dir or os.path.join(mods_dir or "", "Civ6HarmonyInDiversity")] + \
            (sorted(glob.glob(os.path.join(mods_dir, "HD_*"))) if mods_dir else []):
        files += glob.glob(os.path.join(d, "**", "*.sql"), recursive=True)
    rx = re.compile(r'"zh_Hans_CN"\s*,\s*"(LOC_[A-Z0-9_]+)"\s*,\s*"((?:[^"]|"")*)"')
    for p in files:
        if os.sep + ".git" + os.sep in p:
            continue
        try:
            with open(p, encoding="utf-8-sig", errors="replace") as f:
                txt = f.read()
        except OSError:
            continue
        if "zh_Hans_CN" not in txt:
            continue
        for tag, text in rx.findall(txt):
            if tag in tags:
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


def _pretty(t):
    for p in ("BUILDING_", "FEATURE_", "RESOURCE_"):
        if t.startswith(p):
            t = t[len(p):]
    return t.replace("_", " ").title()


CS_CATEGORY_ZH = {"SCIENTIFIC": "科技", "RELIGIOUS": "宗教", "TRADE": "商业", "CULTURAL": "文化",
                  "MILITARISTIC": "军事", "INDUSTRIAL": "工业", "CSE_MARITIME": "海事", "CSE_AGRICULTURAL": "农业"}
CLASS_ORDER = {"bonus": 0, "luxury": 1, "strategic": 2, "artifact": 3}


def _rule_lists(out, gameplay_db, zh, en, U):
    """Lists for the rule builder (resources / features / terrains / city states with category / map sizes)."""
    try:
        con = _ro(gameplay_db)
        try:
            res = con.execute("SELECT ResourceType, ResourceClassType, PrereqTech, PrereqCivic FROM Resources WHERE "
                              "Frequency > 0 OR SeaFrequency > 0 ORDER BY rowid").fetchall()
            feats = [r[0] for r in con.execute("SELECT FeatureType FROM Features WHERE NaturalWonder = 0 ORDER BY rowid")]
            terr = con.execute("SELECT TerrainType, Hills, Mountain, Water FROM Terrains ORDER BY rowid").fetchall()
            cs = con.execute("SELECT c.CivilizationType, cl.LeaderType FROM Civilizations c LEFT JOIN CivilizationLeaders cl "
                             "ON cl.CivilizationType = c.CivilizationType WHERE c.StartingCivilizationLevelType = "
                             "'CIVILIZATION_LEVEL_CITY_STATE' ORDER BY c.rowid").fetchall()
            inh = dict(con.execute("SELECT LeaderType, InheritFrom FROM Leaders").fetchall())
            maps = con.execute("SELECT MapSizeType, GridWidth, GridHeight, NumNaturalWonders FROM Maps").fetchall()
        finally:
            con.close()
    except sqlite3.Error:
        return
    usages = U.res_cats if (U is not None and U.available) else {}
    out["resources"] = sorted(({"key": r, "zh": zh(r), "en": en(r), "class": (c or "").replace("RESOURCECLASS_", "").lower(),
                                "usages": list(usages.get(r) or []), "reveal_zh": zh(t or v) if (t or v) else ""}
                               for r, c, t, v in res), key=lambda e: (CLASS_ORDER.get(e["class"], 9), e["zh"]))
    out["features"] = [{"key": f, "zh": zh(f), "en": en(f)} for f in feats]
    out["terrains"] = [{"key": t, "zh": zh(t), "en": en(t), "shape": "mountain" if m else "hills" if h else "flat", "water": bool(w)}
                       for t, h, m, w in terr]

    def cat(leader):
        cur = leader
        for _ in range(8):
            if cur is None:
                return None
            par = inh.get(cur)
            if par == "LEADER_MINOR_CIV_DEFAULT":
                return cur.replace("LEADER_MINOR_CIV_", "")
            cur = par
        return None
    seen = {}
    for c, l in cs:
        if c not in seen or seen[c] is None:
            seen[c] = cat(l)
    out["city_states"] = sorted(({"key": c, "zh": zh(c), "en": en(c), "cat": k or "", "cat_zh": CS_CATEGORY_ZH.get(k or "", k or "")}
                                 for c, k in seen.items()), key=lambda e: e["zh"])
    used = {e["cat"] for e in out["city_states"] if e["cat"]}
    out["cs_categories"] = [{"key": k, "zh": z} for k, z in CS_CATEGORY_ZH.items() if k in used]
    out["map_sizes"] = {m: {"W": w, "H": h, "natural_wonders": n} for m, w, h, n in maps}


def lists(gameplay_db, names, mods_dir, loc_db, engine_dir, hid_dir=None):
    key = (gameplay_db, os.path.getmtime(gameplay_db) if gameplay_db and os.path.isfile(gameplay_db) else 0, mods_dir,
           hid_dir)
    if key in _LIST_CACHE:
        return _LIST_CACHE[key]
    out = {"industry_categories": [], "natural_wonders": [], "strategic_resources": [], "resources": [], "features": [],
           "terrains": [], "city_states": [], "cs_categories": [], "map_sizes": {}}
    if not gameplay_db or not os.path.isfile(gameplay_db):
        return out
    zh, en = (lambda t: names.zh(t)) if names is not None else _pretty, en_of(names)
    sd = os.path.join(engine_dir or "", "scout")
    try:
        if sd not in sys.path:
            sys.path.insert(0, sd)
        import industry
        U = industry.Usages.load(gameplay_db).names(names)
    except Exception:  # noqa: BLE001
        U = None
    if U is not None and U.available:
        btypes = sorted({b for c in U.categories for b in c["buildings"]})
        tags = {"LOC_%s_NAME" % b for b in btypes}
        bz = _loc(loc_db, tags)
        bz.update(_hid_zh_texts(mods_dir, tags, hid_dir))
        bname = {b: re.sub(r"\[[^\]]*\]", "", bz.get("LOC_%s_NAME" % b, "")).strip() or _pretty(b) for b in btypes}
        out["industry_categories"] = [{"key": c["key"], "zh": c["zh"], "en": c["en"], "resources": c["resources"],
                                       "buildings_zh": [bname[b] for b in c["buildings"]]} for c in U.categories]
    try:
        con = _ro(gameplay_db)
        try:
            nw = [r[0] for r in con.execute("SELECT FeatureType FROM Features WHERE NaturalWonder = 1 ORDER BY FeatureType")]
            st = con.execute("SELECT ResourceType, PrereqTech, PrereqCivic FROM Resources WHERE ResourceClassType = "
                             "'RESOURCECLASS_STRATEGIC' AND (Frequency > 0 OR SeaFrequency > 0) ORDER BY ResourceType").fetchall()
        finally:
            con.close()
    except sqlite3.Error:
        nw, st = [], []
    out["natural_wonders"] = sorted(({"key": f, "zh": zh(f), "en": en(f)} for f in nw), key=lambda e: e["zh"])
    _rule_lists(out, gameplay_db, zh, en, U)
    order = {"RESOURCE_HORSES": 0, "RESOURCE_IRON": 1}
    out["strategic_resources"] = sorted(({"key": r, "zh": zh(r), "en": en(r), "reveal_zh": zh(t or c) if (t or c) else ""}
                                         for r, t, c in st), key=lambda e: (order.get(e["key"], 9), e["key"]))
    _LIST_CACHE[key] = out
    return out
