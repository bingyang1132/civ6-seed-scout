"""Harmony in Diversity "resource usages" (资源用途) = the 行业 / 公司 categories, read from the gameplay DB.

What the concept is (HID 2.2, verified in the DB snapshot and the mod's source):
  * HD_ResourceClassificationTypes rows with ParentClassificationType = 'USAGE' are the 28 usages
    (庄稼 农用 美食 水果 蔬菜 酿造 饮料 油料 皮革 服装 建造 燃料 化学 冶金 货币 运载 调料 海鲜 海货 海兽 庆典 医药
    文具 艺术 饰品 花木 珍兽 家居; names: Civ6HarmonyInDiversity/Texts/HD_Text_Classifications.sql).
  * HD_Resource_Classification maps every map resource to (normally) TWO usages, e.g. RESOURCE_IRON -> 建造 + 冶金,
    RESOURCE_STONE -> 建造 + ...; HID city-state-only resources (RESOURCE_HD_CS_*) have one.
  * HID buildings scale with the number of DISTINCT resource types of a usage the player owns
    (HD_Building_Base_On_ResourceClassification, DetectRange PLAYER; Gameplay/ResourceClassification.lua counts a
    type once if GetPlayerResourceAmount > 0). Example, BUILDING_WORKSHOP (建造, 冶金):
    "你每拥有一种建造或冶金资源，+2 生产力" (LOC_BUILDING_WORKSHOP_DESCRIPTION).
  * In the 行业与公司 game mode HD_CorporationsDiversity/Database/Categories.sql builds the industry / corporation
    categories from exactly these usages ("行业公司类别 来自“资源用途”": HD_Monopoly_Categories,
    HD_Monopoly_Resource_Categories = HD_Resource_Classification restricted to USAGE), so "建造行业 / 冶金行业" and
    "建造 / 冶金资源" are the same sets.
Nothing in the data ranks usages as "strong"; which ones matter is the player's choice (the filter lets them pick).

Usages.load(db) -> Usages (available=False when the DB has no HID tables: every caller must degrade gracefully).
"""
import os
import sqlite3


def _connect_ro(db):
    """Read-only connection with a URI-escaped path (mapgen/env.py connect_ro: '#', '%', '?' in folder names)."""
    import sys
    mg = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    if mg not in sys.path:
        sys.path.append(mg)
    import env
    return env.connect_ro(db)

# zh_Hans_CN names from Civ6HarmonyInDiversity/Texts/HD_Text_Classifications.sql (LOC_RESOURCE_CLASSIFICATION_HD_*_NAME);
# used when the l10n cache has no entry for the classification type.
USAGE_ZH = {
    "CROPS": "庄稼", "AGRICULTURE": "农用", "CUISINE": "美食", "FRUIT": "水果", "VEGETABLE": "蔬菜", "BREWING": "酿造",
    "BEVERAGE": "饮料", "OIL": "油料", "LEATHER": "皮革", "CLOTH": "服装", "CONSTRUCTION": "建造", "FUEL": "燃料",
    "CHEMISTRY": "化学", "METALLURGY": "冶金", "MINTING": "货币", "TRANSIT": "运载", "SEASONING": "调料",
    "SEAFOOD": "海鲜", "MARINE_PRODUCTS": "海货", "SEA_BEAST": "海兽", "CELEBRATION": "庆典", "MEDICINE": "医药",
    "STATIONERY": "文具", "ART": "艺术", "DECORATION": "饰品", "ORNAMENTAL": "花木", "BEAST": "珍兽", "HOUSEHOLD": "家居",
}
PREFIX = "RESOURCE_CLASSIFICATION_HD_"
# improvements that exist only for the industry / corporation mechanics, not for working the resource
_SKIP_IMPROVEMENTS = ("IMPROVEMENT_INDUSTRY", "IMPROVEMENT_CORPORATION")


def key_of(classification_type):
    return classification_type[len(PREFIX):] if classification_type.startswith(PREFIX) else classification_type


class Usages:
    _cache = {}

    @classmethod
    def load(cls, db):
        k = (db, os.path.getmtime(db) if db and os.path.isfile(db) else 0)
        if k not in cls._cache:
            cls._cache[k] = cls(db)
        return cls._cache[k]

    def __init__(self, db):
        self.db = db
        self.available = False
        self.categories = []        # [{"key", "type", "en", "zh", "sort", "resources": n, "buildings": [types]}]
        self.res_cats = {}          # resource type -> [usage keys] (sorted by usage sort index)
        self.improvements = {}      # resource type -> [improvement types] (generic, no trait / industry ones)
        if not db or not os.path.isfile(db):
            return
        try:
            con = _connect_ro(db)
        except sqlite3.Error:
            return
        try:
            rows = con.execute("SELECT ResourceClassificationType, SortIndex FROM HD_ResourceClassificationTypes "
                               "WHERE ParentClassificationType = 'USAGE' ORDER BY SortIndex").fetchall()
            rc = con.execute("SELECT ResourceType, ResourceClassificationType FROM HD_Resource_Classification").fetchall()
        except sqlite3.Error:
            con.close()
            return
        try:
            bl = con.execute("SELECT ResourceClassificationType, BuildingType FROM "
                             "HD_Building_Base_On_ResourceClassification").fetchall()
        except sqlite3.Error:
            bl = []
        try:
            imp = con.execute("SELECT v.ResourceType, v.ImprovementType FROM Improvement_ValidResources v "
                              "JOIN Improvements i ON i.ImprovementType = v.ImprovementType "
                              "WHERE i.TraitType IS NULL ORDER BY v.ImprovementType").fetchall()
        except sqlite3.Error:
            imp = []
        con.close()
        if not rows:
            return
        order = {t: s for t, s in rows}
        types = set(order)
        bmap = {}
        for t, b in bl:
            if t in types and b not in bmap.setdefault(t, []):
                bmap[t].append(b)
        per = {}
        for r, t in rc:
            if t in types:
                per.setdefault(r, set()).add(t)
        self.res_cats = {r: [key_of(t) for t in sorted(ts, key=lambda x: order[x])] for r, ts in per.items()}
        count = {}
        for ks in self.res_cats.values():
            for k in ks:
                count[k] = count.get(k, 0) + 1
        for t, s in rows:
            k = key_of(t)
            self.categories.append({"key": k, "type": t, "en": k.replace("_", " ").title(), "zh": USAGE_ZH.get(k, ""),
                                    "sort": s, "resources": count.get(k, 0), "buildings": bmap.get(t, [])})
        for r, i in imp:
            if not i.startswith(_SKIP_IMPROVEMENTS):
                self.improvements.setdefault(r, []).append(i)
        self.available = True

    def names(self, names=None):
        """Fill zh names from an l10n.Names (when it knows the classification type), else USAGE_ZH, else English."""
        for c in self.categories:
            z = ""
            if names is not None and c["type"] in getattr(names, "types", {}):
                z = names.zh(c["type"])
            c["zh"] = z or USAGE_ZH.get(c["key"]) or c["en"]
        return self

    def by_key(self):
        return {c["key"]: c for c in self.categories}
