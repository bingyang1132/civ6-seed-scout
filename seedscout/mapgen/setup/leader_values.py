"""The per-player LEADER_VALUES list for THIS machine: which leaders a RANDOM slot can get and, the
only part that matters for the resolution, their order WITHIN one civilization.

How the game builds it (frontend, Base/Assets/UI/Scripts/SetupParameters.lua): the PlayerLeader parameter's
possible values (one per leader of the ruleset; the configuration database of the active mod set), sorted by
Utility_SortFunction (2041-2046): SortIndex, then Locale.Compare of the LOCALIZED leader name; written as
"Domain::LEADER_X,..." (Config_WriteAuxParameterValues 709-729). Locale.Compare is ICU 5.6 collation for the
display language (Localization_FinalRelease.dll links ICU 56; zh_Hans_CN = pinyin, the ICU default).

Sources, first usable one wins (auto()):
  1. an explicit file (json written by this module / GameCoreAppConfig.log / .Civ6Save / text)
  2. "log": the "Pre-resolved Configuration" of the user's latest GameCoreAppConfig.log (Logs dir, written by the
     game at every game start). Ground truth for that game. Used only if its leader set equals the gameplay DB's
     (i.e. the log belongs to the same mod set as the database).
  3. "derived": every full-civ leader of the gameplay DB (CivilizationLeaders; the set the frontend offers for the
     same mod set), sorted by ICU collation (Windows' own icu.dll) of its localized name in the display language
     of AppOptions.txt (DisplayLanguage). Names: zh_Hans_CN / en_US from scout/l10n (game + Mods + Workshop text
     files), other languages from the game's DebugLocalization.sqlite (base-game text only; mod leaders fall back
     to English). Checked on this machine's data (HID mod set, zh_Hans_CN): same 90 leaders as the logged list and
     the same order inside all 22 multi-leader civilizations (the only difference: two leaders of different
     civilizations with the same name swap places, which does not affect the resolution).
     Not modelled: Players.SortIndex of mod leaders (the frontend config DB of the mod set is not on disk; HID
     sets none), leaders hidden by DLC ownership (the gameplay DB of a game holds only owned content), ties of two
     equal names inside one civilization (reported in info["ties_within_civ"]).
  4. "fallback": Leaders rowid order (the game's own GetAllPossibleLeaders order, used when the list is empty);
     inside multi-leader civilizations this may pick a different leader than the game.

    python leader_values.py            show the list, its source and the comparison log vs derived
"""
import ctypes
import functools
import json
import os
import sqlite3
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
MAPGEN = os.path.dirname(HERE)
for _p in (HERE, MAPGEN):
    if _p not in sys.path:
        sys.path.insert(0, _p)
import config_sources  # noqa: E402
import env as _envmod  # noqa: E402

RANDOM_ENTRIES = ["RANDOM", "RANDOM_POOL1", "RANDOM_POOL2"]


def db_leaders(gameplay_db):
    """[(leader, civ)] of every full civ leader (GetAllPossibleLeaders order = Leaders.rowid)."""
    c = sqlite3.connect("file:%s?mode=ro" % gameplay_db, uri=True)
    try:
        rows = c.execute(
            "select L.LeaderType, CL.CivilizationType, L.Name from Leaders as L inner join CivilizationLeaders AS CL "
            "on CL.LeaderType = L.LeaderType inner join Civilizations as C on CL.CivilizationType = C.CivilizationType "
            "where IsBarbarianLeader=0 and StartingCivilizationLevelType='CIVILIZATION_LEVEL_FULL_CIV' "
            "ORDER BY L.rowid").fetchall()
    finally:
        c.close()
    return rows


def display_language(e=None):
    """DisplayLanguage of AppOptions.txt (e.g. zh_Hans_CN), else en_US."""
    e = e or _envmod.current()
    p = e.app_options()
    try:
        with open(p, encoding="utf-8-sig", errors="replace") as f:
            for line in f:
                parts = line.split()
                if len(parts) == 2 and parts[0] == "DisplayLanguage":
                    return parts[1]
    except OSError:
        pass
    return "en_US"


# ------------------------------------------------------------------ ICU collation (Windows 10 1903+ ships icu.dll)
class _Icu:
    def __init__(self, locale):
        self.ok = False
        try:
            icu = ctypes.CDLL("icu.dll")
            icu.ucol_open.restype = ctypes.c_void_p
            icu.ucol_open.argtypes = [ctypes.c_char_p, ctypes.POINTER(ctypes.c_int)]
            icu.ucol_strcoll.restype = ctypes.c_int
            icu.ucol_strcoll.argtypes = [ctypes.c_void_p, ctypes.c_wchar_p, ctypes.c_int, ctypes.c_wchar_p, ctypes.c_int]
            icu.ucol_close.argtypes = [ctypes.c_void_p]
            err = ctypes.c_int(0)
            self.col = icu.ucol_open(locale.encode("ascii"), ctypes.byref(err))
            self.icu = icu
            self.ok = bool(self.col) and err.value <= 0          # negative = warning (fallback locale)
        except (OSError, AttributeError):
            pass

    def cmp(self, a, b):
        return self.icu.ucol_strcoll(self.col, a, -1, b, -1)


def _collator(locale):
    icu = _Icu(locale)
    if icu.ok:
        return icu.cmp, "ICU (icu.dll) locale " + locale
    # CompareStringEx with the Windows locale name (zh_Hans_CN -> zh-CN): same order for typical names
    try:
        k32 = ctypes.WinDLL("kernel32")
        name = {"zh_Hans_CN": "zh-CN", "zh_Hant_HK": "zh-HK"}.get(locale, locale.replace("_", "-"))

        def cmp(a, b):
            return k32.CompareStringEx(name, 0, a, -1, b, -1, None, None, 0) - 2
        return cmp, "CompareStringEx " + name
    except (OSError, AttributeError):
        return (lambda a, b: (a > b) - (a < b)), "code point order (no collator available)"


def _names(tags, language, e):
    """{tag: localized text} for the display language; source description."""
    out, src = {}, []
    if language in ("zh_Hans_CN", "en_US"):
        try:
            sys.path.insert(0, os.path.join(MAPGEN, "scout"))
            import l10n
            nm = l10n.Names.get()
            key = "zh" if language == "zh_Hans_CN" else "en"
            by_tag = {}
            for _t, ent in nm.types.items():
                if ent.get("tag") and ent.get(key):
                    by_tag[ent["tag"]] = ent[key]
            for t in tags:
                if t in by_tag:
                    out[t] = by_tag[t]
            src.append("scout/l10n text cache (%s)" % key)
        except Exception as ex:  # noqa: BLE001
            src.append("scout/l10n unavailable: %s" % ex)
    miss = [t for t in tags if t not in out]
    loc = e.localization_db()
    if miss and loc and os.path.isfile(loc):
        c = sqlite3.connect("file:%s?mode=ro" % loc, uri=True)
        try:
            for lang in (language, "en_US"):
                q = "select Tag, Text from LocalizedText where Language=? and Tag in (%s)" % ",".join("?" * len(miss))
                for t, txt in c.execute(q, [lang] + miss):
                    out.setdefault(t, txt)
                miss = [t for t in tags if t not in out]
                if not miss:
                    break
        finally:
            c.close()
        src.append("DebugLocalization.sqlite")
    return out, src


def derive(gameplay_db, language=None, e=None):
    """-> (list incl. the RANDOM entries, info)."""
    e = e or _envmod.current()
    language = language or display_language(e)
    rows = db_leaders(gameplay_db)
    leaders, civ_of, tag_of = [], {}, {}
    for l, c, tag in rows:
        if l not in civ_of:
            leaders.append(l)
            civ_of[l], tag_of[l] = c, tag
    names, nsrc = _names(sorted(set(tag_of.values())), language, e)
    cmp, csrc = _collator(language)
    key = {l: names.get(tag_of[l]) or l for l in leaders}
    out = sorted(leaders, key=functools.cmp_to_key(lambda a, b: cmp(key[a], key[b])))
    ties = []
    by_civ = {}
    for l in out:
        by_civ.setdefault(civ_of[l], []).append(l)
    for c, ls in by_civ.items():
        for a, b in zip(ls, ls[1:]):
            if cmp(key[a], key[b]) == 0:
                ties.append([c, a, b])
    info = {"source": "derived", "language": language, "collation": csrc, "names": nsrc,
            "unnamed": [l for l in leaders if tag_of[l] not in names], "ties_within_civ": ties,
            "multi_leader_civs": sum(1 for ls in by_civ.values() if len(ls) > 1),
            "confidence": "high" if (language in ("zh_Hans_CN", "en_US") and not ties and "ICU" in csrc) else "medium"}
    return RANDOM_ENTRIES + out, info


def within_civ_order(lv, gameplay_db):
    civ = {l: c for l, c, _ in db_leaders(gameplay_db)}
    out = {}
    for l in lv:
        if l in civ:
            out.setdefault(civ[l], []).append(l)
    return {c: ls for c, ls in out.items() if len(ls) > 1}


def from_log(gameplay_db, e=None):
    """-> (list, info) from the latest GameCoreAppConfig.log, or (None, info) if absent / other mod set."""
    e = e or _envmod.current()
    p = os.path.join(e.logs_dir(), "GameCoreAppConfig.log") if e.logs_dir() else ""
    info = {"source": "log", "path": p}
    if not p or not os.path.isfile(p):
        info["unusable"] = "no GameCoreAppConfig.log"
        return None, info
    try:
        lv = config_sources.read_leader_values(p)
    except Exception as ex:  # noqa: BLE001
        info["unusable"] = "unreadable: %s" % ex
        return None, info
    have = {l for l, _c, _t in db_leaders(gameplay_db)}
    got = {l for l in lv if l not in RANDOM_ENTRIES}
    if got != have:
        info["unusable"] = ("leader set differs from the gameplay DB (log from another mod set?): %d only in log, "
                            "%d only in DB" % (len(got - have), len(have - got)))
        return None, info
    info["mtime"] = os.path.getmtime(p)
    info["confidence"] = "exact (the game's own list of its latest game)"
    return lv, info


def auto(gameplay_db, explicit=None, e=None):
    """-> (leader list, info dict with "source")."""
    e = e or _envmod.current()
    if explicit:
        return config_sources.read_leader_values(explicit), {"source": "explicit", "path": explicit}
    lv, info = from_log(gameplay_db, e)
    if lv is not None:
        return lv, info
    tried = [info]
    try:
        lv, dinfo = derive(gameplay_db, e=e)
        dinfo["tried"] = tried
        return lv, dinfo
    except Exception as ex:  # noqa: BLE001
        tried.append({"source": "derived", "unusable": str(ex)})
    lv = [l for l, _c, _t in db_leaders(gameplay_db)]
    return list(dict.fromkeys(lv)), {"source": "fallback", "tried": tried,
                                    "confidence": "low: Leaders rowid order; multi-leader civs may differ"}


def main():
    import argparse
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--db", default=None, help="gameplay DB (default: env.py)")
    ap.add_argument("--language", default=None)
    ap.add_argument("--compare", default=None, help="another LEADER_VALUES source to compare the within-civ order with")
    ap.add_argument("-o", "--out", default=None, help="write {source, note, leaders} JSON")
    a = ap.parse_args()
    db = a.db or _envmod.current().require("gameplay_db")
    lv, info = auto(db)
    print(json.dumps({k: v for k, v in info.items() if k != "tried"}, ensure_ascii=False, default=str))
    der, dinfo = derive(db, a.language)
    log, linfo = from_log(db)
    for name, other in (("log", log), ("compare", config_sources.read_leader_values(a.compare) if a.compare else None)):
        if other is None:
            continue
        wa, wb = within_civ_order(der, db), within_civ_order(other, db)
        bad = {c: (wa.get(c), wb.get(c)) for c in set(wa) | set(wb) if wa.get(c) != wb.get(c)}
        print("derived vs %s: same leader set %s, within-civ order identical for %d/%d multi-leader civs%s"
              % (name, set(der) == set(other), len(wa) - len(bad), len(wa), "" if not bad else "; differ: %s" % bad))
    if a.out:
        with open(a.out, "w", encoding="utf-8") as f:
            json.dump({"source": info, "note": "written by setup/leader_values.py", "leaders": lv}, f, indent=0,
                      ensure_ascii=False, default=str)


if __name__ == "__main__":
    main()
