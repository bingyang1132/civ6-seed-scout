"""GameInfo backed by the real cached gameplay database.

Source: %LOCALAPPDATA%\\Firaxis Games\\Sid Meier's Civilization VI\\Cache\\DebugGameplay.sqlite,
opened read-only and copied into an in-memory sqlite DB (the file is never written).

FINDING: that cache reflects the VANILLA base ruleset (Rulesets table in DebugConfiguration has only
RULESET_STANDARD / GameCore "Base"; Features has 18 rows with only base natural wonders; no XP1/XP2
rows; no `HD_*` tables of the Harmony in Diversity mod). It is the front-end database, not the
database of an XP2 game with the mod.

Ruleset options:
  * "vanilla": the cache as-is (real row order / Index values for the base game).
  * "xp2" (default for XP2 scripts): the cache plus the XP1/XP2 gameplay XML files listed in
    Expansion2.modinfo that touch map-generation tables, applied in modinfo order (<Row> inserts,
    <Update>, <Delete>, <Replace>). APPROXIMATION: in a real game other DLC packs (natural-wonder packs,
    GranColombia_Maya, VikingsLandmarks, ...) and the mod also insert rows, and the true load order
    decides Index values of e.g. Features beyond the base rows. Terrains are unaffected (no file in
    XP1/XP2 or the mod inserts Terrains), so terrain indices are exact either way.
    Outputs therefore store type NAMES next to indices, and compare_with_game.py compares by name.

Lua semantics implemented (evidence: script usage; DLL GameInfo code is in the app, not GameCore):
  * GameInfo.T() iterates rows in Index order; Index = 0-based position in rowid order
    (consistent with MapUtilities `improvement.RowId - 1` used as the improvement index);
  * GameInfo.T[n] (number) -> row with that Index; GameInfo.T["TYPE"] -> row by primary key;
    a number that is not a valid Index is tried as a Hash;
  * row.Hash = Types.Hash of the primary-key value = signed int32 of ~crc32(type string)
    (verified against all checked Types rows of the cache);
  * BOOLEAN columns become Lua booleans, NULL becomes nil.
"""
import os
import re
import sqlite3
import xml.etree.ElementTree as ET
import zlib

import env

XP2_FILES = [  # Expansion2.modinfo, "Expansion2CoreContent" order, map-generation relevant files only
    r"DLC\Expansion2\Data\Expansion1_Features.xml",
    r"DLC\Expansion2\Data\Expansion1_GlobalParameters.xml",
    r"DLC\Expansion2\Data\Expansion1_Resources.xml",
    r"DLC\Expansion2\Data\Expansion2_Features.xml",
    r"DLC\Expansion2\Data\Expansion2_GameCapabilities.xml",
    r"DLC\Expansion2\Data\Expansion2_GlobalParameters.xml",
    r"DLC\Expansion2\Data\Expansion2_Maps.xml",
    r"DLC\Expansion2\Data\Expansion2_Resources.xml",
]


def type_hash(s):
    v = (~zlib.crc32(s.encode("utf-8"))) & 0xFFFFFFFF
    return v - (1 << 32) if v >= 1 << 31 else v


def _xmlval(v):
    if v is None or isinstance(v, int):
        return v
    lv = v.strip().lower()
    if lv == "true":
        return 1
    if lv == "false":
        return 0
    if re.fullmatch(r"-?\d+", v.strip()):
        return int(v)
    return v


# Ruleset "hd" = the gameplay DB resolved by env.py (default: the live cache DebugGameplay.sqlite, i.e. the
# mod set of the last game started; batches use a snapshot copy of it). The original development snapshot was
# taken after a game with the Harmony in Diversity mod (579 tables, 78 HD_ tables, Features 52 rows, Resources
# 359): XP1+XP2+all installed DLC+mod. Note: Features rowids have a gap (51, 52 deleted); Index is assumed =
# position (see rows()).
# "vanilla"/"xp2" need an explicit `cache=` path to a vanilla database (the cache of a game without mods).


def ruleset_db(ruleset="hd"):
    if ruleset == "hd":
        return env.current().require("gameplay_db")
    raise KeyError("ruleset %r needs an explicit cache= database path" % ruleset)


def __getattr__(name):            # old module constants, now resolved at use time
    if name in ("HD_SNAPSHOT", "CACHE"):
        return env.current().get("gameplay_db")
    if name == "GAME":
        return env.current().require("game_dir")
    if name == "RULESETS":
        return {"hd": env.current().get("gameplay_db")}
    raise AttributeError(name)


class GameInfoDB:
    def __init__(self, ruleset="hd", cache=None):
        cache = cache or ruleset_db(ruleset)
        self.path = cache
        src = sqlite3.connect("file:" + cache + "?mode=ro", uri=True)
        self.db = sqlite3.connect(":memory:")
        src.backup(self.db)
        src.close()
        # the cache's triggers call the engine's Make_Hash(); same hash as Types.Hash (verified)
        self.db.create_function("Make_Hash", 1, lambda s: type_hash(s) if s is not None else None)
        self.ruleset = ruleset
        self.applied = []
        self.skipped = []
        if ruleset == "xp2":
            for f in XP2_FILES:
                self._apply_xml(env.current().game_path(f))
        self._tables = {r[0] for r in self.db.execute("select name from sqlite_master where type='table'")}
        self._cache = {}
        self._hash = dict(self.db.execute("select Type, Hash from Types"))

    # ------------------------------------------------------------- XML overlay
    def _cols(self, t):
        return {r[1]: r for r in self.db.execute(f'pragma table_info("{t}")')}

    def _apply_xml(self, path):
        root = ET.parse(path).getroot()
        tables = {r[0] for r in self.db.execute("select name from sqlite_master where type='table'")}
        for tel in root:
            t = tel.tag
            if t not in tables:
                self.skipped.append((os.path.basename(path), t))
                continue
            cols = self._cols(t)
            for op in tel:
                if op.tag in ("Row", "Replace"):
                    vals = dict(op.attrib)
                    for ch in op:
                        vals[ch.tag] = ch.text
                    for c in vals:
                        if c not in cols:
                            self.db.execute(f'alter table "{t}" add column "{c}"')
                            cols = self._cols(t)
                    if t == "Types" and "Hash" not in vals:
                        vals["Hash"] = type_hash(vals["Type"])
                    ks = list(vals)
                    verb = "insert or replace" if op.tag == "Replace" else "insert or ignore"
                    self.db.execute(f'{verb} into "{t}" ({",".join(chr(34)+k+chr(34) for k in ks)}) '
                                    f'values ({",".join("?" * len(ks))})', [_xmlval(vals[k]) for k in ks])
                elif op.tag == "Update":
                    where = op.find("Where").attrib
                    sets = {}
                    s = op.find("Set")
                    sets.update(s.attrib)
                    for ch in s:
                        sets[ch.tag] = ch.text
                    for c in sets:
                        if c not in cols:
                            self.db.execute(f'alter table "{t}" add column "{c}"')
                            cols = self._cols(t)
                    self.db.execute(
                        f'update "{t}" set {",".join(chr(34)+k+chr(34)+"=?" for k in sets)} where '
                        + " and ".join(f'"{k}"=?' for k in where),
                        [_xmlval(v) for v in sets.values()] + [_xmlval(v) for v in where.values()])
                elif op.tag == "Delete":
                    w = op.attrib
                    if w:
                        self.db.execute(f'delete from "{t}" where ' + " and ".join(f'"{k}"=?' for k in w),
                                        [_xmlval(v) for v in w.values()])
                    else:
                        self.db.execute(f'delete from "{t}"')
            self.applied.append((os.path.basename(path), t))

    # ------------------------------------------------------------- row access
    def has_table(self, t):
        return t in self._tables

    def rows(self, t):
        """list of dicts in Index order (rowid order); adds 'Index', 'RowId' and 'Hash' (if a Type)."""
        if t in self._cache:
            return self._cache[t]
        if t not in self._tables:
            raise KeyError(f"GameInfo table {t!r} not in the {self.ruleset} database")
        info = list(self.db.execute(f'pragma table_info("{t}")'))
        names = [r[1] for r in info]
        bools = {r[1] for r in info if (r[2] or "").upper().startswith("BOOL")}
        pks = [r[1] for r in sorted(info, key=lambda r: r[5]) if r[5]]
        out = []
        for idx, rec in enumerate(self.db.execute(f'select rowid, * from "{t}" order by rowid')):
            d = {}
            for k, v in zip(names, rec[1:]):
                if v is None:
                    continue
                d[k] = bool(v) if k in bools else v
            d["Index"] = idx
            d["RowId"] = idx + 1     # see module docstring: RowId-1 == Index assumed (renumbered)
            if len(pks) == 1 and isinstance(d.get(pks[0]), str) and d[pks[0]] in self._hash:
                d["Hash"] = self._hash[d[pks[0]]]
            out.append(d)
        self._cache[t] = out
        self._pk = getattr(self, "_pk", {})
        self._pk[t] = pks
        return out

    def primary_key(self, t):
        self.rows(t)
        return self._pk[t]

    def index_of(self, t, key):
        pk = self.primary_key(t)[0]
        for r in self.rows(t):
            if r.get(pk) == key:
                return r["Index"]
        return None

    def name_of(self, t, idx):
        if idx is None or idx < 0:
            return None
        rows = self.rows(t)
        if idx >= len(rows):
            return f"?{idx}"
        return rows[idx][self.primary_key(t)[0]]

    def global_param(self, name, default=None):
        for r in self.rows("GlobalParameters"):
            if r.get("Name") == name:
                return r.get("Value")
        return default

    def has_capability(self, cap):
        return any(r.get("GameCapability") == cap for r in self.rows("GameCapabilities"))


if __name__ == "__main__":
    for rs in ("hd",):
        g = GameInfoDB(rs)
        print(rs, "Terrains", [r["TerrainType"] for r in g.rows("Terrains")])
        print(rs, "Features", [(r["Index"], r["FeatureType"]) for r in g.rows("Features")])
        print(rs, "Maps", [(r["Index"], r["MapSizeType"], r["PlateValue"], r["Continents"]) for r in g.rows("Maps")])
        print(rs, "applied", g.applied[:50], "skipped", g.skipped)
        print(rs, "LAKE_MAX_AREA_SIZE", g.global_param("LAKE_MAX_AREA_SIZE"), "OCEAN_MIN", g.global_param("OCEAN_MIN_WATER_SIZE"))
