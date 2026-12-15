"""Rule data scout needs, read from a DebugGameplay.sqlite (read-only)."""
import glob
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

HERE = os.path.dirname(os.path.abspath(__file__))
YIELDS = ("YIELD_FOOD", "YIELD_PRODUCTION", "YIELD_GOLD", "YIELD_SCIENCE", "YIELD_CULTURE", "YIELD_FAITH")
YIELD_ZH = {"YIELD_FOOD": "粮", "YIELD_PRODUCTION": "锤", "YIELD_GOLD": "金", "YIELD_SCIENCE": "科",
            "YIELD_CULTURE": "文", "YIELD_FAITH": "信"}
CS_CATEGORY_ZH = {"SCIENTIFIC": "科技", "RELIGIOUS": "宗教", "TRADE": "商业", "CULTURAL": "文化",
                  "MILITARISTIC": "军事", "INDUSTRIAL": "工业", "CSE_MARITIME": "海事", "CSE_AGRICULTURAL": "农业"}


def default_db():
    """The gameplay DB resolved by mapgen/env.py (CLI/env AUTOCIV_GAMEPLAY_DB/app config/live cache)."""
    import sys
    if os.path.dirname(HERE) not in sys.path:
        sys.path.insert(0, os.path.dirname(HERE))
    import env
    return env.current().get("gameplay_db") or None


class Rules:
    _cache = {}

    @classmethod
    def load(cls, db=None):
        db = db if (db and os.path.isfile(db)) else default_db()
        if db not in cls._cache:
            cls._cache[db] = cls(db)
        return cls._cache[db]

    def __init__(self, db):
        self.db = db
        con = _connect_ro(db)
        con.row_factory = sqlite3.Row
        q = lambda s: [dict(r) for r in con.execute(s)]
        self.terrains = {r["TerrainType"]: r for r in q("SELECT * FROM Terrains")}
        self.features = {r["FeatureType"]: r for r in q("SELECT * FROM Features")}
        self.resources = {r["ResourceType"]: r for r in q("SELECT * FROM Resources")}
        self.civs = {r["CivilizationType"]: r for r in q("SELECT * FROM Civilizations")}
        self.leaders = {r["LeaderType"]: r for r in q("SELECT LeaderType, InheritFrom FROM Leaders")}
        self.tech_era = {r["TechnologyType"]: r["EraType"] for r in q("SELECT TechnologyType, EraType FROM Technologies")}
        self.civic_era = {r["CivicType"]: r["EraType"] for r in q("SELECT CivicType, EraType FROM Civics")}
        self.maps = {(r["GridWidth"], r["GridHeight"]): r["MapSizeType"] for r in q("SELECT * FROM Maps")}
        gp = {r["Name"]: r["Value"] for r in q("SELECT Name, Value FROM GlobalParameters")}
        self.lake_max = int(gp.get("LAKE_MAX_AREA_SIZE", 9))
        # first row per (type, yield) wins, like the game's GetYield (mapgen/startpos.py Yields)
        self.terrain_y, self.feature_y, self.resource_y, self.feature_adj = {}, {}, {}, {}
        for r in q("SELECT * FROM Terrain_YieldChanges ORDER BY rowid"):
            self.terrain_y.setdefault((r["TerrainType"], r["YieldType"]), r["YieldChange"])
        for r in q("SELECT * FROM Feature_YieldChanges ORDER BY rowid"):
            self.feature_y.setdefault((r["FeatureType"], r["YieldType"]), r["YieldChange"])
        for r in q("SELECT * FROM Resource_YieldChanges ORDER BY rowid"):
            self.resource_y.setdefault((r["ResourceType"], r["YieldType"]), r["YieldChange"])
        try:
            for r in q("SELECT * FROM Feature_AdjacentYields"):
                k = (r["FeatureType"], r["YieldType"])
                self.feature_adj[k] = self.feature_adj.get(k, 0) + r["YieldChange"]
        except sqlite3.Error:
            pass
        con.close()

    # ------------------------------------------------------------ predicates
    def t(self, typ, col):
        r = self.terrains.get(typ)
        return bool(r and r.get(col))

    def f(self, typ, col):
        r = self.features.get(typ)
        return bool(r and r.get(col))

    def is_water(self, terrain):
        return self.t(terrain, "Water")

    def is_mountain(self, terrain):
        return self.t(terrain, "Mountain")

    def is_hills(self, terrain):
        return self.t(terrain, "Hills")

    def is_natural_wonder(self, feature):
        return self.f(feature, "NaturalWonder")

    def impassable(self, terrain, feature):
        return self.t(terrain, "Impassable") or self.f(feature, "Impassable")

    def resource_class(self, res):
        r = self.resources.get(res) or {}
        return r.get("ResourceClassType")

    def resource_reveal(self, res):
        """(kind, type) of the tech/civic that reveals the resource, or None if visible at game start."""
        r = self.resources.get(res) or {}
        if r.get("PrereqTech"):
            return ("tech", r["PrereqTech"])
        if r.get("PrereqCivic"):
            return ("civic", r["PrereqCivic"])
        return None

    def is_city_state(self, civ):
        r = self.civs.get(civ) or {}
        return r.get("StartingCivilizationLevelType") == "CIVILIZATION_LEVEL_CITY_STATE"

    def cs_category(self, leader):
        """LEADER_MINOR_CIV_SCIENTIFIC etc. through the InheritFrom chain -> 'SCIENTIFIC'."""
        cur = leader
        for _ in range(8):
            if cur is None:
                return None
            par = (self.leaders.get(cur) or {}).get("InheritFrom")
            if par == "LEADER_MINOR_CIV_DEFAULT":
                return cur.replace("LEADER_MINOR_CIV_", "")
            cur = par
        return None

    def map_size(self, W, H):
        return self.maps.get((W, H))

    # ------------------------------------------------------------ yields
    def plot_yields(self, terrain, feature, resource, neighbour_features, include_resource=True):
        """Yields of an unimproved plot, as the game computes them at map generation (startpos.py Yields):
        terrain (x2 if a neighbour has a DoubleAdjacentTerrainYield feature), natural wonder replaces terrain,
        + feature, + resource, + Feature_AdjacentYields of neighbours; impassable -> 0.
        Not included: modifiers (civ/leader traits, HID modifiers, policies), improvements, appeal."""
        out = {}
        if self.impassable(terrain, feature):
            return {y: 0 for y in YIELDS}
        double = any(self.f(nf, "DoubleAdjacentTerrainYield") for nf in neighbour_features if nf)
        nw = self.is_natural_wonder(feature)
        for y in YIELDS:
            v = self.terrain_y.get((terrain, y), 0) * (2 if double else 1)
            if feature:
                if nw:
                    v = 0
                v += self.feature_y.get((feature, y), 0)
            if resource and include_resource:
                v += self.resource_y.get((resource, y), 0)
            for nf in neighbour_features:
                if nf:
                    v += self.feature_adj.get((nf, y), 0)
            out[y] = v
        return out
