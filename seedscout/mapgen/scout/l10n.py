"""Chinese display names for scout output.

build():  scans the game's and the Mods folder's text files (READ-ONLY), keeps the zh_Hans_CN and en_US
          rows of LocalizedText / EnglishText / BaseGameText, resolves {LOC_X} references and writes
          scout/l10n_zh.json = {"types": {TYPE: {"zh": .., "en": ..}}, "sources": [...], "built": ...}
          for every row of the tables in NAME_TABLES (TYPE = CivilizationType, LeaderType, TerrainType ...).
Names():  cached lookup (zh first, then en, then a prettified TYPE).

Precedence (later wins): base game Vanilla_zh_Hans_CN.xml / en_US XML -> DLC Text XML (alphabetical) ->
local Mods folder (alphabetical by path, Civ6HarmonyInDiversity last). Steam Workshop items (all 289070 items
on disk, enabled or not) are read last but only FILL tags nobody else defined (an unrelated scenario mod
otherwise renamed FEATURE_ICE). This approximates the real load order, which depends on which mods are
enabled and their LoadOrder. Only literal INSERT / XML rows are read;
UPDATE ... SET Text = replace(...) statements are ignored (they do not touch names in practice).

    python mapgen\\scout\\l10n.py            (re)build the cache
    python mapgen\\scout\\l10n.py CIVILIZATION_AKKAD LEADER_MINOR_CIV_CSE_HAVANA
"""
import glob
import hashlib
import json
import os
import re
import sqlite3
import sys
import threading
import time
import xml.etree.ElementTree as ET

HERE = os.path.dirname(os.path.abspath(__file__))
if os.path.dirname(HERE) not in sys.path:
    sys.path.insert(0, os.path.dirname(HERE))
import env  # noqa: E402  (mapgen/env.py: game / Mods / Workshop dirs and the gameplay DB)


def _cache_path():
    """The name table is built from THIS machine's game + mod text files: kept in the app home
    (<HOME>/cache/l10n_zh.json); a scout/l10n_zh.json next to this file (development tree) is used if present."""
    if os.environ.get("AUTOCIV_L10N_CACHE"):
        return os.environ["AUTOCIV_L10N_CACHE"]
    local = os.path.join(HERE, "l10n_zh.json")
    if os.path.isfile(local):
        return local
    return os.path.join(env.home_dir(), "cache", "l10n_zh.json")


CACHE = _cache_path()
LANGS = ("zh_Hans_CN", "en_US")

# table -> (type column, name column)
NAME_TABLES = {
    "Civilizations": ("CivilizationType", "Name"),
    "Leaders": ("LeaderType", "Name"),
    "Terrains": ("TerrainType", "Name"),
    "Features": ("FeatureType", "Name"),
    "Resources": ("ResourceType", "Name"),
    "Continents": ("ContinentType", "Description"),
    "Technologies": ("TechnologyType", "Name"),
    "Civics": ("CivicType", "Name"),
    "Improvements": ("ImprovementType", "Name"),
    "Eras": ("EraType", "Name"),
    "Yields": ("YieldType", "Name"),
    "HD_ResourceClassificationTypes": ("ResourceClassificationType", "Name"),   # HID (absent without the mod)
}


def default_db():
    return env.current().get("gameplay_db") or None


# ------------------------------------------------------------------ SQL parsing
_TOK = re.compile(r"""--[^\n]*|/\*.*?\*/|'(?:[^']|'')*'|"(?:[^"]|"")*"|[A-Za-z_][A-Za-z_0-9]*|\S""", re.S)


def _sql_tokens(src):
    for m in _TOK.finditer(src):
        t = m.group(0)
        if t.startswith("--") or t.startswith("/*"):
            continue
        yield t


def _unq(t):
    if len(t) >= 2 and t[0] in "'\"" and t[-1] == t[0]:
        return t[1:-1].replace(t[0] * 2, t[0])
    return None


def parse_sql(src):
    """Yield (lang, tag, text) from INSERT [OR REPLACE|IGNORE] INTO LocalizedText|EnglishText|BaseGameText
    (cols) VALUES (...), (...);  rows containing a non-literal value are skipped."""
    toks = list(_sql_tokens(src))
    n, i = len(toks), 0
    while i < n:
        if toks[i].upper() != "INSERT":
            i += 1
            continue
        j = i + 1
        while j < n and toks[j].upper() != "INTO" and toks[j] != ";":
            j += 1
        if j >= n - 1 or toks[j] == ";":
            i = j + 1
            continue
        table = toks[j + 1].strip('"`[]').lower()
        j += 2
        if table not in ("localizedtext", "englishtext", "basegametext") or j >= n or toks[j] != "(":
            i = j
            continue
        cols = []
        j += 1
        while j < n and toks[j] != ")":
            if toks[j] != ",":
                cols.append((_unq(toks[j]) or toks[j]).lower())
            j += 1
        j += 1
        if j >= n or toks[j].upper() != "VALUES":
            i = j
            continue
        j += 1
        while j < n and toks[j] == "(":
            vals, depth, cur, ok = [], 0, [], True
            j += 1
            while j < n:
                t = toks[j]
                if t == "(":
                    depth += 1
                elif t == ")":
                    if depth == 0:
                        break
                    depth -= 1
                if t == "," and depth == 0:
                    vals.append(cur)
                    cur = []
                else:
                    cur.append(t)
                j += 1
            vals.append(cur)
            j += 1  # past ')'
            row = {}
            for c, v in zip(cols, vals):
                if len(v) == 1 and _unq(v[0]) is not None:
                    row[c] = _unq(v[0])
                elif len(v) == 1 and v[0].upper() == "NULL":
                    row[c] = None
                else:
                    ok = False
            if ok and "tag" in row and "text" in row:
                lang = row.get("language") or "en_US"
                yield lang, row["tag"], row["text"]
            if j < n and toks[j] == ",":
                j += 1
        i = j


# ------------------------------------------------------------------ XML parsing
def parse_xml(path, default_lang="en_US"):
    try:
        root = ET.parse(path).getroot()
    except Exception:
        return
    for tbl in root:
        tn = tbl.tag.lower()
        if tn not in ("localizedtext", "englishtext", "basegametext"):
            continue
        for row in tbl:
            if row.tag not in ("Row", "Replace"):
                continue
            tag = row.get("Tag")
            lang = row.get("Language")
            text = row.get("Text")
            for ch in row:
                if ch.tag == "Tag":
                    tag = ch.text
                elif ch.tag == "Language":
                    lang = ch.text
                elif ch.tag == "Text":
                    text = ch.text or ""
            if tag and text is not None:
                yield (lang or default_lang), tag, text


# ------------------------------------------------------------------ build
def _source_files(use_hid=True):
    """(game files, Mods files, Workshop files). use_hid=False (vanilla profile: Harmony in Diversity not enabled):
    the HID folder and its HD_* companions are read like Workshop items, i.e. they only fill tags nobody else
    defined (HID renames base content, e.g. RESOURCE_STONE)."""
    e = env.current()
    GAME, MODS, WORKSHOP = e.require("game_dir"), e.get("mods_dir"), e.get("workshop_dir")
    files = []
    base = os.path.join(GAME, "Base", "Assets", "Text")
    files += [os.path.join(base, "Vanilla_zh_Hans_CN.xml")]
    files += sorted(glob.glob(os.path.join(base, "en_US", "*.xml")))
    files += sorted(glob.glob(os.path.join(GAME, "DLC", "*", "Text", "**", "*.xml"), recursive=True))
    def walk(top):
        out = []
        if os.path.isdir(top):
            for root, _dirs, fns in os.walk(top):
                for fn in fns:
                    if fn.lower().endswith((".sql", ".xml")):
                        out.append(os.path.join(root, fn))
        return out
    hid = (e.hid_dir() or os.path.join(MODS, "Civ6HarmonyInDiversity")).lower()
    mods = sorted(walk(MODS), key=lambda p: (p.lower().startswith(hid), p.lower()))
    # scenario DLC/text (CivRoyale renames FEATURE_ICE etc.) is never loaded in a normal game
    files = [f for f in files if os.path.isfile(f) and "scenario" not in f.lower()]
    ws = sorted(walk(WORKSHOP), key=str.lower)
    if e.hid_dir() and not any(p.lower().startswith(hid) for p in mods):
        # HID subscribed on the Workshop: its text overrides like the local copy does (not fill-only)
        mods += [p for p in ws if p.lower().startswith(hid)]
        ws = [p for p in ws if not p.lower().startswith(hid)]
    if not use_hid:
        hd = os.path.join(MODS or "", "HD_").lower()
        off = [p for p in mods if p.lower().startswith(hid) or p.lower().startswith(hd)]
        mods = [p for p in mods if p not in set(off)]
        ws = ws + off
    return files, mods, ws


def _resolve(text, table, depth=0):
    if text is None or depth > 5:
        return text
    return re.sub(r"\{(LOC_[A-Za-z0-9_]+)\}", lambda m: _resolve(table.get(m.group(1), m.group(0)), table, depth + 1),
                  text)


def read_types(db):
    """[(type, table, LOC tag)] of every named type of a gameplay DB, read in one go."""
    con = env.connect_ro(db)
    out = []
    try:
        con.execute("BEGIN")
        for tbl, (tc, nc) in NAME_TABLES.items():
            try:
                out += [(typ, tbl, tag) for typ, tag in con.execute("SELECT %s, %s FROM %s" % (tc, nc, tbl))]
            except sqlite3.Error:
                continue
    finally:
        con.close()
    return out


def types_key(rows, hid=True):
    """What a name table was made for: these types and tags, with HD's texts in charge or not."""
    return ("hid:" if hid else "vanilla:") + hashlib.sha256(repr(sorted(map(repr, rows))).encode("utf-8")).hexdigest()[:16]


def build(db=None, out=None, verbose=True, hid=True):
    """hid=False: vanilla profile (see _source_files).
    The game replaces its live DB whenever it starts a game or returns to the main menu, also during the seconds the
    text files take. So the types are read first, and the table carries the key of the types it really holds: never
    a key taken from the DB at another moment (ensure)."""
    db, out = db or default_db(), out or CACHE
    db_rows = read_types(db)
    if not any(tbl == "Leaders" for _typ, tbl, _tag in db_rows):
        raise ValueError("no leaders in %s" % db)
    text = {l: {} for l in LANGS}
    game_files, mod_files, ws_files = _source_files(hid)
    nfiles = 0
    fill_only = set(ws_files)
    for p in game_files + mod_files + ws_files:
        low = p.lower()
        if low.endswith(".xml"):
            # cheap pre-filter: skip XML that has no text table
            try:
                with open(p, "rb") as f:
                    head = f.read()
            except OSError:
                continue
            if b"LocalizedText" not in head and b"EnglishText" not in head and b"BaseGameText" not in head:
                continue
            rows = parse_xml(p)
        else:
            try:
                with open(p, "r", encoding="utf-8-sig", errors="replace") as f:
                    src = f.read()
            except OSError:
                continue
            if not re.search(r"(?i)localizedtext|englishtext|basegametext", src):
                continue
            rows = parse_sql(src)
        nfiles += 1
        for lang, tag, t in rows:
            if lang in text:
                if p in fill_only:
                    text[lang].setdefault(tag, t)
                else:
                    text[lang][tag] = t
    types = {}
    for typ, tbl, tag in db_rows:
        e = {"table": tbl, "tag": tag}
        for l, key in (("zh_Hans_CN", "zh"), ("en_US", "en")):
            v = text[l].get(tag)
            if v is not None:
                e[key] = _resolve(v, text[l]).strip()
        types[typ] = e
    data = {"built": time.strftime("%Y-%m-%d %H:%M:%S"), "database": db, "files_with_text": nfiles, "hid": bool(hid),
            "key": types_key(db_rows, hid),
            "counts": {l: len(text[l]) for l in LANGS}, "types": types}
    os.makedirs(os.path.dirname(os.path.abspath(out)), exist_ok=True)
    tmp = "%s.%d.%d.tmp" % (out, os.getpid(), threading.get_ident())     # parallel workers may build at the same time
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=0, sort_keys=True)
    os.replace(tmp, out)
    if verbose:
        miss = sum(1 for e in types.values() if "zh" not in e)
        print("l10n: %d text files, zh %d / en %d tags; %d types, %d without zh -> %s"
              % (nfiles, len(text["zh_Hans_CN"]), len(text["en_US"]), len(types), miss, out))
    return data


def table_key(path=None):
    """Key of the table on disk; None: no table, unreadable, or from a version without keys (0.5.3 and earlier)."""
    try:
        with open(path or CACHE, encoding="utf-8") as f:
            return json.load(f).get("key")
    except (OSError, ValueError, AttributeError):
        return None


def ensure(db, hid=True):
    """Make the table on disk the one of this gameplay DB. -> True when it had to be built."""
    if table_key() == types_key(read_types(db), hid):
        return False
    build(db=db, verbose=False, hid=hid)
    return True


def _pretty(typ):
    s = typ
    for p in ("CIVILIZATION_", "LEADER_MINOR_CIV_", "LEADER_", "TERRAIN_", "FEATURE_", "RESOURCE_", "CONTINENT_",
              "TECH_", "CIVIC_", "IMPROVEMENT_"):
        if s.startswith(p):
            s = s[len(p):]
            break
    return s.replace("_", " ").title()


class Names:
    _inst = None
    _sig = None

    def __init__(self, path=None):
        path = path or CACHE
        self.types = {}
        if os.path.isfile(path):
            with open(path, encoding="utf-8") as f:
                self.types = json.load(f).get("types", {})

    @classmethod
    def get(cls):
        """The table on disk, read again when it was rebuilt meanwhile (the app runs for hours)."""
        if not os.path.isfile(CACHE):
            build(verbose=False)
        st = os.stat(CACHE)
        sig = (CACHE, st.st_mtime_ns, st.st_size)
        if cls._inst is None or cls._sig != sig:
            cls._inst, cls._sig = cls(), sig
        return cls._inst

    @classmethod
    def for_db(cls, db):
        """The names of exactly this gameplay DB's types (the order of random leaders depends on them)."""
        con = env.connect_ro(db)
        try:
            hid = con.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name LIKE 'HD\\_%' ESCAPE '\\' LIMIT 1").fetchone()
        finally:
            con.close()
        ensure(db, bool(hid))
        return cls.get()

    def zh(self, typ):
        if typ is None:
            return ""
        e = self.types.get(typ)
        if e:
            return e.get("zh") or e.get("en") or _pretty(typ)
        return _pretty(typ)

    def en(self, typ):
        e = self.types.get(typ) or {}
        return e.get("en") or _pretty(typ or "")

    def en_name(self, typ):
        """The English name for searching: "" when the text files have none (missing, a bare tag, not in Latin
        letters); never made from the type."""
        s = (self.types.get(typ) or {}).get("en") or ""
        return "" if "LOC_" in s or not re.search(r"[A-Za-z]", s) else s


if __name__ == "__main__":
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    if len(sys.argv) > 1:
        nm = Names.get()
        for t in sys.argv[1:]:
            print(t, nm.zh(t), "/", nm.en(t))
    else:
        build()
