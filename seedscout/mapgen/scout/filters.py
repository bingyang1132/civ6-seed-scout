"""Filter rules + batch screening of many maps.

A filter spec (JSON; what roll.py / scout.py / the app pass as --filter) is VERSION 2, a rule list:
{
  "version": 2,
  "player": 0,                                  human player id
  "key_city_states": ["CIVILIZATION_CSE_HAVANA"],   the city states a "key" city-state selector means (and the report
                                                highlights); names (中文) are resolved by analyze.resolve_keys
  "rules": [rule | group, ...]                  combined with AND
}
rule = {
  "id": "r1",  "on": true,                      id unique in the spec ([A-Za-z0-9_-]{1,16}); on = false: ignored
  "sel":    {"kind": K, facet: value, ...}      WHAT is counted (the facets of one selector are intersected)
  "region": {"r": N, "from": 0, "reach": "any"} rings from..N around the human start (from = 0 includes the start
                                                plot); reach: any | land (land-reachable) | landmass (same landmass)
                                                | continent (same continent type) | overseas (other landmass)
  "agg":    {"fn": F, "copies": M, "yield": Y}  HOW it is measured
  "cmp": ">=" | "<=" | "=" | "between",  "value": x,  "value2": y (between only, inclusive)
  "mode": "hard" | "soft",                      hard = must pass; soft = adds to the score, never rejects
  "weight": w,  "soft": "pass" | "per"          soft score = w if the comparison holds ("pass") or w x f(value)
                                                ("per": f = the value; for "nearest" f = (N+1-d)/(N+1), 0 if none)
}
group = {"id": "g1", "on": true, "any": [rule, ...]}   one OR level: passes if ANY enabled member passes
                                                (members are evaluated as hard rules; a group is always hard)

Selector kinds (KINDS) and their facets; plot kinds look at plots within WORLD_RADIUS (15) rings, entity kinds at
whole-map lists:
  resource   types [RESOURCE_X], classes / not_classes [bonus luxury strategic artifact], usages [HID usage keys
             = 行业 categories, industry.py], hidden (bool, default true: count resources not visible at start)
  feature    types [FEATURE_X] (empty = any feature that is not a natural wonder)
  terrain    types [TERRAIN_X], shapes [flat hills mountain]
  water      classes [lake sea ocean] (empty = any water; sea = coast water that is not a lake)
  fresh      land plots with fresh water (analyze.Context.fresh_water)      river   land plots with a river edge
  foreign    land plots of another continent type than the start           plot    any plot: land (any|land|water),
             yield_min {food: 2, ...} (approximate visible yields, rules.Rules.plot_yields)
  wonder     natural wonders (one per wonder, nearest tile): types (empty = any)
  city_state key (bool: one of key_city_states), categories [SCIENTIFIC ...], types [CIVILIZATION_X]
  major      other major civilizations' starts          goody   goody huts
  start      prop: walk_region | landmass (size in plots of the start's land-reachable region / landmass)
Aggregates (AGGS): count (plots / entities), distinct (distinct types), distinct_min (distinct types with >= copies
plots: the 行业 rule), nearest (distance of the nearest match; none = infinitely far: ">=" passes, "<=" fails),
sum (sum of one yield over the matched plots), value (start kind).

Legacy (version 1) specs {"require": {...}, "score": {...}} are converted on load (convert_legacy); their keys:
  "require": {
    "key_cs_within": 15, "key_cs_min_count": 1, "key_cs_land_reachable": true,
    "foreign_continent_within": 5, "sea_within": 9, "ocean_within": null,
    "coastal": null, "river": null, "fresh_water": true,
    "min_ring3_production": 0, "min_ring3_food": 0,
    "min_nearest_major": 0, "max_nearest_major": null,
    "min_luxury_types_r9": 0, "min_goody_huts_r9": 0, "min_walk_region": 0,
    "industry_categories": ["CONSTRUCTION", "METALLURGY"], "industry_within": 7, "industry_min_copies": 2,
    "industry_min_types": 1, "industry_min_each": null, "industry_count_hidden": true,
    "wonders_within": 10, "min_wonders": null, "required_wonders": null,
    "strategic_within": 9, "strategic_min": null,
    "fresh_within": 5, "min_fresh_plots": null, "max_fresh_plots": null,
    "mountain_within": 5, "min_mountains": null, "max_mountains": null
  },
  "score": {weights, see DEFAULT_SCORE: every non-zero weight becomes a soft rule}

evaluate(a, spec) -> {"pass", "score", "fails", "metrics", "rules": compact per-rule results [[id, pass 1/0/None,
value, soft score]], "checks": full per-rule results for reports, "probe": the map's stored rule table}.
"""
import base64
import csv
import json
import os
import re
import traceback
import zlib

import analyze as A
import industry
import mapsource
from rules import CS_CATEGORY_ZH, YIELD_ZH

SPEC_VERSION = 2
PLOT_RADIUS = A.WORLD_RADIUS        # plot kinds: at most this many rings (the stored probe has the same radius)
ENTITY_RADIUS = 120                 # entity kinds use whole-map lists
SHORTCUT_RADIUS = 60                # nearest water / foreign / river: whole-map nearest distances are stored
MAX_RULES = 40
MAX_GROUP = 10

RESOURCE_CLASSES = ("bonus", "luxury", "strategic", "artifact")
WATER_CLASSES = ("lake", "sea", "ocean")
SHAPES = ("flat", "hills", "mountain")
LAND = ("any", "land", "water")
YIELD_KEYS = A.YIELD_KEYS
CS_CATEGORIES = tuple(CS_CATEGORY_ZH)
START_PROPS = ("walk_region", "landmass")
REACH = ("any", "land", "landmass", "continent", "overseas")
CMPS = (">=", "<=", "=", "between")
MODES = ("hard", "soft")
SOFT_FNS = ("pass", "per")

# facet descriptors: (type, allowed values or list source); sources are validated against the app's DB lists
F_TYPES = {"resources", "features", "terrains", "natural_wonders", "city_states", "industry_categories"}
KINDS = {
    "resource": {"domain": "plot", "facets": {"types": ("list", "resources"), "classes": ("enums", RESOURCE_CLASSES),
                                              "not_classes": ("enums", RESOURCE_CLASSES),
                                              "usages": ("list", "industry_categories"), "hidden": ("bool", True)},
                 "aggs": ("count", "distinct", "distinct_min", "nearest"), "reach": True, "stages": {"resources"}},
    "feature": {"domain": "plot", "facets": {"types": ("list", "features")},
                "aggs": ("count", "distinct", "nearest"), "reach": True, "stages": {"features"}},
    "terrain": {"domain": "plot", "facets": {"types": ("list", "terrains"), "shapes": ("enums", SHAPES)},
                "aggs": ("count", "distinct", "nearest"), "reach": True, "stages": {"terrain"}},
    "water": {"domain": "plot", "facets": {"classes": ("enums", WATER_CLASSES)},
              "aggs": ("count", "nearest"), "reach": False, "stages": {"terrain"}},
    "fresh": {"domain": "plot", "facets": {}, "aggs": ("count", "nearest"), "reach": True,
              "stages": {"terrain", "rivers", "features"}},
    "river": {"domain": "plot", "facets": {}, "aggs": ("count", "nearest"), "reach": True,
              "stages": {"terrain", "rivers"}},
    "foreign": {"domain": "plot", "facets": {}, "aggs": ("count", "nearest"), "reach": False,
                "stages": {"terrain", "continents"}},
    "plot": {"domain": "plot", "facets": {"land": ("enum", LAND), "yield_min": ("yields", None)},
             "aggs": ("count", "sum"), "reach": True, "stages": {"terrain", "features", "resources"}},
    "wonder": {"domain": "entity", "facets": {"types": ("list", "natural_wonders")},
               "aggs": ("count", "nearest"), "reach": True, "stages": {"wonders", "starts"}},
    "city_state": {"domain": "entity", "facets": {"key": ("bool", False), "categories": ("enums", CS_CATEGORIES),
                                                  "types": ("list", "city_states")},
                   "aggs": ("count", "nearest"), "reach": True, "stages": {"starts"}},
    "major": {"domain": "entity", "facets": {}, "aggs": ("count", "nearest"), "reach": True, "stages": {"starts"}},
    "goody": {"domain": "entity", "facets": {}, "aggs": ("count", "nearest"), "reach": True, "stages": {"goody"}},
    "start": {"domain": "start", "facets": {"prop": ("enum", START_PROPS)}, "aggs": ("value",), "reach": False,
              "stages": {"terrain", "features"}},
}
AGGS = ("count", "distinct", "distinct_min", "nearest", "sum", "value")
ENT_LIST = {"wonder": "wonder", "city_state": "cs", "major": "major", "goody": "goody"}
# data that is final before post-mapgen scripts (Sukritact's Oceans, BD Wetlands ...) and goody huts run: those
# scripts add features (kelp, marsh ...) and resources; terrain, rivers, continents, natural wonders and starts
# come from the map script itself. Conservative: fresh water (oasis features), yields and impassable features
# (used by "land-reachable") are treated as late.
EARLY_STAGES = frozenset({"terrain", "rivers", "continents", "wonders", "starts"})

DEFAULT_SCORE = {"key_cs": 30.0, "foreign_continent_r5": 20.0, "sea_r9": 10.0, "fresh_water": 10.0,
                 "ring3_production": 1.0, "ring3_food": 0.5, "luxury_types_r9": 3.0, "goody_r9": 2.0,
                 "industry_types": 5.0, "wonders": 3.0, "fresh_plots": 0.0, "mountains": 0.0}
LEGACY_KEYS = ("key_cs_within", "key_cs_min_count", "key_cs_land_reachable", "foreign_continent_within", "sea_within",
               "ocean_within", "coastal", "river", "fresh_water", "min_ring3_production", "min_ring3_food",
               "min_nearest_major", "max_nearest_major", "min_luxury_types_r9", "min_goody_huts_r9", "min_walk_region",
               "industry_categories", "industry_within", "industry_min_copies", "industry_min_types",
               "industry_min_each", "industry_count_hidden", "wonders_within", "min_wonders", "required_wonders",
               "strategic_within", "strategic_min", "fresh_within", "min_fresh_plots", "max_fresh_plots",
               "mountain_within", "min_mountains", "max_mountains")
DEFAULT_COUNT_WITHIN = 5
DEFAULT_INDUSTRY_WITHIN = 7
DEFAULT_MIN_COPIES = 2
DEFAULT_WONDERS_WITHIN = 10
DEFAULT_STRATEGIC_WITHIN = 9

RX_ID = re.compile(r"^[A-Za-z0-9_\-]{1,16}$")
RX_TYPE = re.compile(r"^[A-Z][A-Z0-9_]{1,80}$")


class RuleError(ValueError):
    pass


# ====================================================================================== spec loading / conversion
def is_legacy(spec):
    return isinstance(spec, dict) and "rules" not in spec and ("require" in spec or "score" in spec
                                                                or spec.get("version") in (None, 1))


def load_spec(path):
    """Spec from a JSON file (legacy or version 2) -> normalised version 2 spec. None -> the default spec (no hard
    rules; the default ranking weights as soft rules)."""
    if not path:
        return upgrade({"require": {}, "score": dict(DEFAULT_SCORE)})
    with open(path, encoding="utf-8") as f:
        spec = json.load(f)
    return upgrade(spec)


def upgrade(spec):
    """Any spec -> version 2 (validated, ids filled in). Legacy specs keep their "require" (for the legacy metric
    columns) next to the converted rules."""
    spec = dict(spec or {})
    if is_legacy(spec):
        out = convert_legacy(spec)
        out["require"] = spec.get("require") or {}
        return out
    if spec.get("version") != SPEC_VERSION:
        raise RuleError("筛选规格版本 %r 不支持" % spec.get("version"))
    spec["rules"] = clean_rules(spec.get("rules") or [])
    spec.setdefault("player", 0)
    spec.setdefault("key_city_states", [])
    return spec


def _r(kind, sel=None, r=0, frm=0, reach="any", fn="count", cmp=">=", value=1, value2=None, mode="hard", weight=0.0,
       soft="pass", **agg):
    s = {"kind": kind}
    s.update(sel or {})
    a = {"fn": fn}
    a.update(agg)
    return {"on": True, "sel": s, "region": {"r": r, "from": frm, "reach": reach}, "agg": a, "cmp": cmp,
            "value": value, "value2": value2, "mode": mode, "weight": weight, "soft": soft}


def _num(v, default=None):
    if v is None or v == "" or isinstance(v, bool):
        return default
    try:
        return float(v) if isinstance(v, float) or (isinstance(v, str) and "." in v) else int(v)
    except (TypeError, ValueError):
        return default


def convert_legacy(spec):
    """Legacy flat spec ({"require", "score", "key_city_states", "player"}) -> version 2 spec with equivalent rules.
    Every legacy condition becomes one hard rule (several for industry_min_each / required_wonders /
    strategic_min); every non-zero score weight becomes a soft rule."""
    req = dict(spec.get("require") or {})
    sc = dict(DEFAULT_SCORE)
    for k, v in (spec.get("score") or {}).items():
        if k in sc and _num(v) is not None:
            sc[k] = float(_num(v))
    keys = list(spec.get("key_city_states") or [])
    g = lambda k, d=None: _num(req.get(k), d)  # noqa: E731
    out = []
    E = ENTITY_RADIUS
    if req.get("key_cs_within") is not None:
        out.append(_r("city_state", {"key": True}, r=min(g("key_cs_within"), E),
                      reach="land" if req.get("key_cs_land_reachable") else "any", value=g("key_cs_min_count", 1) or 1))
    for key, sel, kind in (("foreign_continent_within", {}, "foreign"),
                           ("sea_within", {"classes": ["sea", "ocean"]}, "water"),
                           ("ocean_within", {"classes": ["ocean"]}, "water")):
        if req.get(key) is not None:
            n = min(g(key), SHORTCUT_RADIUS)
            out.append(_r(kind, sel, r=n, fn="nearest", cmp="<=", value=g(key)))
    if req.get("coastal") is not None:
        out.append(_r("water", {"classes": ["sea", "ocean"]}, r=1, fn="nearest", cmp="<=" if req["coastal"] else ">=",
                      value=1 if req["coastal"] else 2))
    for key, kind in (("river", "river"), ("fresh_water", "fresh")):
        if req.get(key) is not None:
            out.append(_r(kind, r=0, cmp=">=" if req[key] else "<=", value=1 if req[key] else 0))
    for key, y in (("min_ring3_production", "production"), ("min_ring3_food", "food")):
        if g(key):
            out.append(_r("plot", {"land": "any"}, r=3, frm=1, fn="sum", value=g(key), **{"yield": y}))
    if g("min_nearest_major"):
        out.append(_r("major", r=E, fn="nearest", value=g("min_nearest_major")))
    if req.get("max_nearest_major") is not None:
        out.append(_r("major", r=min(g("max_nearest_major"), E), fn="nearest", cmp="<=", value=g("max_nearest_major")))
    if g("min_luxury_types_r9"):
        out.append(_r("resource", {"classes": ["luxury"]}, r=9, fn="distinct", value=g("min_luxury_types_r9")))
    if g("min_goody_huts_r9"):
        out.append(_r("goody", r=9, value=g("min_goody_huts_r9")))
    if g("min_walk_region"):
        out.append(_r("start", {"prop": "walk_region"}, fn="value", value=g("min_walk_region")))
    cats = [c for c in (req.get("industry_categories") or []) if c]
    iw = min(g("industry_within", DEFAULT_INDUSTRY_WITHIN), PLOT_RADIUS)
    icp = g("industry_min_copies") or DEFAULT_MIN_COPIES
    ih = True if req.get("industry_count_hidden") is None else bool(req.get("industry_count_hidden"))
    if cats:
        out.append(_r("resource", {"usages": cats, "hidden": ih}, r=iw, fn="distinct_min", value=g("industry_min_types", 0),
                      copies=icp))
        if g("industry_min_each"):
            for c in cats:
                out.append(_r("resource", {"usages": [c], "hidden": ih}, r=iw, fn="distinct_min",
                              value=g("industry_min_each"), copies=icp))
    ww = g("wonders_within", DEFAULT_WONDERS_WITHIN)
    if g("min_wonders"):
        out.append(_r("wonder", r=ww, value=g("min_wonders")))
    for f in req.get("required_wonders") or []:
        out.append(_r("wonder", {"types": [f]}, r=ww, value=1))
    sw = min(g("strategic_within", DEFAULT_STRATEGIC_WITHIN), PLOT_RADIUS)
    for res, n in (req.get("strategic_min") or {}).items():
        if _num(n):
            out.append(_r("resource", {"types": [res], "hidden": True}, r=sw, value=_num(n)))
    for w, lo, hi, kind, sel in (("fresh_within", "min_fresh_plots", "max_fresh_plots", "fresh", {}),
                                 ("mountain_within", "min_mountains", "max_mountains", "terrain", {"shapes": ["mountain"]})):
        n = max(1, min(g(w, DEFAULT_COUNT_WITHIN), PLOT_RADIUS))
        if req.get(lo) is not None:
            out.append(_r(kind, sel, r=n, frm=1, value=g(lo)))
        if req.get(hi) is not None:
            out.append(_r(kind, sel, r=n, frm=1, cmp="<=", value=g(hi)))
    # ---- score weights -> soft rules
    soft = lambda *a, **k: out.append(_r(*a, mode="soft", **k))  # noqa: E731
    if sc["key_cs"] and keys:
        soft("city_state", {"key": True}, r=min(g("key_cs_within") or 20, E),
             reach="land" if req.get("key_cs_land_reachable") else "any", fn="nearest", cmp="<=",
             value=min(g("key_cs_within") or 20, E), weight=sc["key_cs"], soft="per")
    if sc["foreign_continent_r5"]:
        soft("foreign", r=5, fn="nearest", cmp="<=", value=5, weight=sc["foreign_continent_r5"])
    if sc["sea_r9"]:
        soft("water", {"classes": ["sea", "ocean"]}, r=9, fn="nearest", cmp="<=", value=9, weight=sc["sea_r9"])
    if sc["fresh_water"]:
        soft("fresh", r=0, weight=sc["fresh_water"])
    for k, y in (("ring3_production", "production"), ("ring3_food", "food")):
        if sc[k]:
            soft("plot", {"land": "any"}, r=3, frm=1, fn="sum", value=0, weight=sc[k], soft="per", **{"yield": y})
    if sc["luxury_types_r9"]:
        soft("resource", {"classes": ["luxury"]}, r=9, fn="distinct", value=0, weight=sc["luxury_types_r9"], soft="per")
    if sc["goody_r9"]:
        soft("goody", r=9, value=0, weight=sc["goody_r9"], soft="per")
    if sc["industry_types"] and cats:
        soft("resource", {"usages": cats, "hidden": ih}, r=iw, fn="distinct_min", value=0, copies=icp,
             weight=sc["industry_types"], soft="per")
    if sc["wonders"] and (g("min_wonders") or req.get("required_wonders")):
        soft("wonder", r=ww, value=0, weight=sc["wonders"], soft="per")
    if sc["fresh_plots"]:
        soft("fresh", r=max(1, min(g("fresh_within", DEFAULT_COUNT_WITHIN), PLOT_RADIUS)), frm=1, value=0,
             weight=sc["fresh_plots"], soft="per")
    if sc["mountains"]:
        soft("terrain", {"shapes": ["mountain"]}, r=max(1, min(g("mountain_within", DEFAULT_COUNT_WITHIN), PLOT_RADIUS)),
             frm=1,
             value=0, weight=sc["mountains"], soft="per")
    for k, r in enumerate(out, 1):
        r["id"] = "L%d" % k
    return {"version": SPEC_VERSION, "player": spec.get("player", 0), "key_city_states": keys,
            "rules": clean_rules(out)}


# ====================================================================================== validation
def _err(path, msg):
    raise RuleError("%s：%s" % (path, msg))


def _strict_num(v, lo, hi, path, integer=False):
    if isinstance(v, bool) or v is None:
        _err(path, "需要数字")
    if isinstance(v, str):
        try:
            v = float(v.strip()) if "." in v else int(v.strip())
        except ValueError:
            _err(path, "需要数字，收到 %r" % v)
    if not isinstance(v, (int, float)) or v != v or v in (float("inf"), float("-inf")):
        _err(path, "需要数字")
    if integer:
        if v != int(v):
            _err(path, "需要整数")
        v = int(v)
    if not lo <= v <= hi:
        _err(path, "应在 %s–%s 之间" % (lo, hi))
    return v


def _str_list(v, path, allowed=None, source=None, valid=None, maxn=60):
    if v in (None, ""):
        return []
    if not isinstance(v, list) or len(v) > maxn:
        _err(path, "应为列表（最多 %d 项）" % maxn)
    out = []
    for x in v:
        if not isinstance(x, str) or not 0 < len(x) <= 80:
            _err(path, "列表项格式错误")
        if allowed is not None and x not in allowed:
            _err(path, "未知取值 %s" % x)
        if allowed is None and not RX_TYPE.match(x):
            _err(path, "类型名格式错误 %s" % x[:40])
        if source and valid is not None:
            vs = valid.get(source)
            if vs is None:
                _err(path, "当前玩法数据库没有这类数据")
            if x not in vs:
                _err(path, "当前玩法数据库里没有 %s" % x)
        if x not in out:
            out.append(x)
    return out


def clean_rule(rule, path="条件", valid=None):
    """One rule -> normalised copy (defaults filled). Strict: unknown keys and out-of-range values raise RuleError.
    valid: {list source: set of known type names} (None = do not check type names against a DB)."""
    if not isinstance(rule, dict):
        _err(path, "格式错误")
    bad = set(rule) - {"id", "on", "sel", "region", "agg", "cmp", "value", "value2", "mode", "weight", "soft", "note"}
    if bad:
        _err(path, "未知字段 %s" % ", ".join(sorted(bad)))
    sel = rule.get("sel")
    if not isinstance(sel, dict) or sel.get("kind") not in KINDS:
        _err(path, "未知的选择对象 %r" % (sel.get("kind") if isinstance(sel, dict) else sel))
    kind = sel["kind"]
    K = KINDS[kind]
    bad = set(sel) - {"kind"} - set(K["facets"])
    if bad:
        _err(path, "%s 不支持 %s" % (kind, ", ".join(sorted(bad))))
    s = {"kind": kind}
    for fk, (ft, arg) in K["facets"].items():
        v = sel.get(fk)
        p = "%s.%s" % (path, fk)
        if ft == "list":
            v = _str_list(v, p, source=arg, valid=valid)
            if v:
                s[fk] = v
        elif ft == "enums":
            v = _str_list(v, p, allowed=arg)
            if v:
                s[fk] = v
        elif ft == "enum":
            if v in (None, ""):
                v = arg[0]
            if v not in arg:
                _err(p, "未知取值 %r" % v)
            s[fk] = v
        elif ft == "bool":
            if v is None:
                v = arg
            if not isinstance(v, bool):
                _err(p, "应为是/否")
            if v != arg or fk == "hidden":
                s[fk] = v
        elif ft == "yields":
            if v in (None, ""):
                continue
            if not isinstance(v, dict) or set(v) - set(YIELD_KEYS):
                _err(p, "产出格式错误")
            yv = {k: _strict_num(x, -50, 100, p + "." + k, True) for k, x in v.items() if x not in (None, "")}
            if yv:
                s[fk] = yv
    if kind == "resource":
        if "usages" in s and valid is not None and not valid.get("industry_categories"):
            _err(path, "当前玩法数据库没有和而不同资源用途数据")
    reg = rule.get("region") or {}
    if not isinstance(reg, dict) or set(reg) - {"r", "from", "reach"}:
        _err(path + ".region", "格式错误")
    agg = rule.get("agg") or {}
    if not isinstance(agg, dict) or set(agg) - {"fn", "copies", "yield"}:
        _err(path + ".agg", "格式错误")
    fn = agg.get("fn") or K["aggs"][0]
    if fn not in K["aggs"]:
        _err(path, "%s 不支持统计方式 %s" % (kind, fn))
    a = {"fn": fn}
    if fn == "distinct_min":
        a["copies"] = _strict_num(agg.get("copies", DEFAULT_MIN_COPIES), 1, 50, path + ".copies", True)
    if fn == "sum":
        y = agg.get("yield") or "production"
        if y not in YIELD_KEYS:
            _err(path, "未知产出 %r" % y)
        a["yield"] = y
    dom = K["domain"]
    if dom == "start":
        region = {"r": 0, "from": 0, "reach": "any"}
    else:
        if dom == "entity":
            hi = ENTITY_RADIUS
        elif fn == "nearest" and kind in ("water", "foreign", "river"):
            hi = SHORTCUT_RADIUS
        else:
            hi = PLOT_RADIUS
        r = _strict_num(reg.get("r", 0), 0, hi, path + " 范围（环）", True)
        frm = _strict_num(reg.get("from", 0) or 0, 0, r, path + " 起始环", True)
        reach = reg.get("reach") or "any"
        if reach not in REACH:
            _err(path, "未知可达方式 %r" % reach)
        if reach != "any" and not K["reach"]:
            _err(path, "%s 不支持“可达”限制" % kind)
        region = {"r": r, "from": frm, "reach": reach}
    cmp = rule.get("cmp") or ">="
    if cmp not in CMPS:
        _err(path, "未知比较 %r" % cmp)
    value = _strict_num(rule.get("value", 0), -1e6, 1e6, path + " 数值")
    value2 = None
    if cmp == "between":
        value2 = _strict_num(rule.get("value2"), -1e6, 1e6, path + " 上限")
        if value2 < value:
            _err(path, "区间上限小于下限")
    mode = rule.get("mode") or "hard"
    if mode not in MODES:
        _err(path, "未知模式 %r" % mode)
    weight = _strict_num(rule.get("weight", 0) or 0, -1000, 1000, path + " 权重")
    soft = rule.get("soft") or "pass"
    if soft not in SOFT_FNS:
        _err(path, "未知加分方式 %r" % soft)
    on = rule.get("on", True)
    if not isinstance(on, bool):
        _err(path, "on 应为是/否")
    out = {"id": rule.get("id"), "on": on, "sel": s, "region": region, "agg": a, "cmp": cmp, "value": value,
           "value2": value2, "mode": mode, "weight": weight if mode == "soft" else 0, "soft": soft}
    note = rule.get("note")
    if note not in (None, ""):
        if not isinstance(note, str) or len(note) > 200:
            _err(path, "备注过长")
        out["note"] = note
    return out


def clean_rules(rules, valid=None):
    """Rule list (rules and one-level OR groups) -> normalised list with unique ids. Raises RuleError."""
    if not isinstance(rules, list):
        raise RuleError("条件列表格式错误")
    if len(rules) > MAX_RULES:
        raise RuleError("条件最多 %d 条" % MAX_RULES)
    out, seen = [], set()

    def fix_id(x, k):
        i = x.get("id")
        if i is not None and (not isinstance(i, str) or not RX_ID.match(i)):
            raise RuleError("条件 %d：编号格式错误" % k)
        if not i or i in seen:
            n = 1
            while "r%d" % n in seen:
                n += 1
            i = "r%d" % n
        seen.add(i)
        return i

    for k, item in enumerate(rules, 1):
        if isinstance(item, dict) and "any" in item:
            if set(item) - {"id", "on", "any", "note"}:
                raise RuleError("条件组 %d：未知字段" % k)
            mem = item["any"]
            if not isinstance(mem, list) or not 1 <= len(mem) <= MAX_GROUP:
                raise RuleError("条件组 %d：应有 1–%d 条条件" % (k, MAX_GROUP))
            on = item.get("on", True)
            if not isinstance(on, bool):
                raise RuleError("条件组 %d：on 应为是/否" % k)
            g = {"id": None, "on": on, "any": []}
            for j, m in enumerate(mem, 1):
                if isinstance(m, dict) and "any" in m:
                    raise RuleError("条件组 %d：不能嵌套条件组" % k)
                c = clean_rule(m, "条件 %d.%d" % (k, j), valid)
                c["mode"], c["weight"] = "hard", 0
                g["any"].append(c)
            g["id"] = fix_id(item, k)
            for c in g["any"]:
                c["id"] = fix_id(c, k)
            out.append(g)
        else:
            c = clean_rule(item, "条件 %d" % k, valid)
            c["id"] = fix_id(c, k)
            out.append(c)
    return out


def leaves(rules):
    """[(rule, group id or None)] of every rule including group members."""
    out = []
    for it in rules:
        if "any" in it:
            out += [(m, it["id"]) for m in it["any"]]
        else:
            out.append((it, None))
    return out


# ====================================================================================== evaluation
_REACH_BIT = {"land": A.F_WALK, "landmass": A.F_LANDMASS, "continent": A.F_CONTINENT}
_WATER_ANY = A.F_LAKE | A.F_SEA | A.F_OCEAN
_SHORTCUT = {frozenset(["sea"]): "sea", frozenset(["ocean"]): "ocean", frozenset(["lake"]): "lake",
             frozenset(["sea", "ocean"]): "salt"}


def _reach_ok(reach, f):
    if reach == "any":
        return True
    if reach == "overseas":
        return bool(f & A.F_LAND or f & (A.F_CONTINENT | A.F_FOREIGN)) and not f & A.F_LANDMASS
    return bool(f & _REACH_BIT[reach])


def _plot_match(rule, world, wonder_types):
    s, kind = rule["sel"], rule["sel"]["kind"]
    reach = rule["region"]["reach"]
    res = world.get("res") or {}
    if kind == "resource":
        types, cls, ncls, us = set(s.get("types") or ()), set(s.get("classes") or ()), set(s.get("not_classes") or ()), \
            set(s.get("usages") or ())
        hidden = s.get("hidden", True)

        def m(p):
            r = p[3]
            if not r:
                return False
            info = res.get(r) or {}
            return ((not types or r in types) and (not cls or info.get("class") in cls)
                    and info.get("class") not in ncls and (not us or bool(us & set(info.get("usages") or ())))
                    and (hidden or not info.get("hidden")))
    elif kind == "feature":
        types = set(s.get("types") or ())
        m = (lambda p: p[2] in types) if types else (lambda p: bool(p[2]) and p[2] not in wonder_types)
    elif kind == "terrain":
        types, shapes = set(s.get("types") or ()), set(s.get("shapes") or ())

        def shape(f):
            return "mountain" if f & A.F_MOUNTAIN else "hills" if f & A.F_HILLS else "flat" if f & A.F_LAND else None
        m = lambda p: (not types or p[1] in types) and (not shapes or shape(p[4]) in shapes)  # noqa: E731
    elif kind == "water":
        bits = 0
        for c in s.get("classes") or WATER_CLASSES:
            bits |= A.WATER_BITS[c]
        m = lambda p: bool(p[4] & bits)  # noqa: E731
    elif kind == "fresh":
        m = lambda p: bool(p[4] & A.F_FRESH)  # noqa: E731
    elif kind == "river":
        m = lambda p: bool(p[4] & A.F_RIVER)  # noqa: E731
    elif kind == "foreign":
        m = lambda p: bool(p[4] & A.F_FOREIGN) and bool(p[4] & A.F_LAND)  # noqa: E731
    elif kind == "plot":
        land = s.get("land", "any")
        ym = [(YIELD_KEYS.index(k), v) for k, v in (s.get("yield_min") or {}).items()]
        m = lambda p: ((land == "any" or bool(p[4] & A.F_LAND) == (land == "land"))  # noqa: E731
                       and all(p[5 + i] >= v for i, v in ym))
    else:
        raise RuleError("not a plot kind: %s" % kind)
    if reach == "any":
        return m
    return lambda p: _reach_ok(reach, p[4]) and m(p)


def _entity_match(rule, keys):
    s, kind = rule["sel"], rule["sel"]["kind"]
    reach = rule["region"]["reach"]
    types = set(s.get("types") or ())
    cats = set(s.get("categories") or ())
    key = s.get("key", False)
    return lambda e: ((not types or e[1] in types) and (not cats or e[2] in cats) and (not key or e[1] in keys)
                      and _reach_ok(reach, e[3]))


def _compare(rule, v):
    """None value: nearest = nothing found = infinitely far; other aggregates = unknown (fails)."""
    c, x = rule["cmp"], rule["value"]
    if v is None:
        return rule["agg"]["fn"] == "nearest" and c == ">="
    if c == ">=":
        return v >= x
    if c == "<=":
        return v <= x
    if c == "=":
        return v == x
    return x <= v <= rule["value2"]


def measure(world, rule, keys=()):
    """-> (value, detail). value None = nothing found (nearest) / not measurable (detail says why)."""
    s, reg, agg = rule["sel"], rule["region"], rule["agg"]
    kind, fn = s["kind"], agg["fn"]
    dom = KINDS[kind]["domain"]
    if dom == "start":
        return (world.get("start") or {}).get(s.get("prop", "walk_region")), None
    lo, hi = reg["from"], reg["r"]
    if dom == "entity":
        ents = (world.get("ents") or {}).get(ENT_LIST[kind]) or []
        m = _entity_match(rule, set(keys or ()))
        hit = [e for e in ents if lo <= e[0] <= hi and m(e)]
        if fn == "count":
            return len(hit), None
        return min((e[0] for e in hit), default=None), None
    if kind == "resource" and s.get("usages") and not world.get("usages", True):
        return None, "数据库没有和而不同资源用途数据"
    wr = world.get("radius", PLOT_RADIUS)
    if hi > wr:
        if fn == "nearest" and lo == 0 and reg["reach"] == "any" and kind in ("water", "foreign", "river"):
            key = kind if kind != "water" else _SHORTCUT.get(frozenset(s.get("classes") or ()))
            near = world.get("nearest") or {}
            if key is None:
                ds = [near.get(k) for k in ("sea", "ocean", "lake") if near.get(k) is not None]
                d = min(ds) if ds else None
            else:
                d = near.get(key)
            return (d if d is not None and d <= hi else None), None
        return None, "超出存储范围（%d 环）" % wr
    wonder_types = {e[1] for e in (world.get("ents") or {}).get("wonder") or []}
    m = _plot_match(rule, world, wonder_types)
    hit = [p for p in world.get("plots") or [] if lo <= p[0] <= hi and m(p)]
    if fn == "count":
        return len(hit), None
    if fn == "nearest":
        return min((p[0] for p in hit), default=None), None
    if fn == "sum":
        i = 5 + YIELD_KEYS.index(agg.get("yield", "production"))
        return sum(p[i] for p in hit), None
    col = {"resource": 3, "feature": 2, "terrain": 1}[kind]
    cnt = {}
    for p in hit:
        cnt[p[col]] = cnt.get(p[col], 0) + 1
    if fn == "distinct":
        return len(cnt), None
    return sum(1 for n in cnt.values() if n >= agg.get("copies", DEFAULT_MIN_COPIES)), None


def soft_score(rule, v, ok):
    w = rule.get("weight") or 0
    if not w:
        return 0.0
    if rule.get("soft") == "per":
        if rule["agg"]["fn"] == "nearest":
            n = rule["region"]["r"]
            f = 0.0 if v is None else max(0.0, (n + 1 - v) / (n + 1))
        else:
            f = v or 0
        return w * f
    return w if ok else 0.0


def eval_rule(world, rule, keys=()):
    v, detail = measure(world, rule, keys)
    ok = False if detail else _compare(rule, v)
    sc = soft_score(rule, v, ok) if rule["mode"] == "soft" else 0.0
    return {"id": rule["id"], "value": v, "pass": ok, "score": round(sc, 2), "detail": detail, "fn": rule["agg"]["fn"]}


def evaluate_world(world, spec, keys=(), names=None):
    """Pure evaluation of a version 2 spec over one map's world table (analyze.world_section or a decoded probe).
    keys: resolved key city-state types. -> {"pass", "score", "fails", "rules", "checks"}"""
    checks, compact, fails = [], [], []
    total = 0.0
    zh = names
    for it in spec["rules"]:
        if not it.get("on", True):
            checks.append({"id": it["id"], "off": True, "text": describe_item(it, zh)})
            continue
        if "any" in it:
            mem = []
            for m in it["any"]:
                if not m.get("on", True):
                    continue
                r = eval_rule(world, m, keys)
                r.update(text=describe_rule(m, zh), mode="hard")
                mem.append(r)
                compact.append([m["id"], int(r["pass"]), r["value"], 0])
            ok = any(r["pass"] for r in mem) if mem else True
            checks.append({"id": it["id"], "group": True, "pass": ok, "mode": "hard", "members": mem,
                           "text": describe_item(it, zh), "value": None, "score": 0})
            compact.append([it["id"], int(ok), None, 0])
            if not ok:
                fails.append("任一条件都不满足：" + "；".join("%s（实际 %s）" % (r["text"], fmt_value(m, r["value"]))
                                                     for r, m in zip(mem, [x for x in it["any"] if x.get("on", True)])))
            continue
        r = eval_rule(world, it, keys)
        r.update(text=describe_rule(it, zh), mode=it["mode"])
        checks.append(r)
        compact.append([it["id"], int(r["pass"]), r["value"], r["score"]])
        if it["mode"] == "hard" and not r["pass"]:
            fails.append(r["detail"] or "%s（实际 %s）" % (r["text"], fmt_value(it, r["value"])))
        total += r["score"]
    return {"pass": not fails, "score": round(total, 1), "fails": fails, "rules": compact, "checks": checks}


def evaluate(a, spec):
    """Analysis (analyze.analyze) + any spec -> {"metrics", "fails", "pass", "score", "rules", "checks", "probe"}."""
    legacy_req = (spec or {}).get("require") if is_legacy(spec) else None
    sp = upgrade(spec)
    world = a.get("world")
    keys = set(a.get("key_city_states") or [])
    if world is None:
        raise RuleError("analysis has no world table (analyze.py too old)")
    ev = evaluate_world(world, sp, keys)
    m = metrics(a, {"require": legacy_req or sp.get("require") or {}})
    if not legacy_req:
        ind = industry_metric_from_rules(world, sp)
        if ind is not None:
            m["ind"] = ind
    ev["metrics"] = m
    ev["probe"] = encode_probe(world)
    return ev


def industry_metric_from_rules(world, spec):
    """Legacy-shaped "ind" metric (report's 行业 section) from the first enabled resource rule with usages that
    uses distinct_min: {"available", "within", "copies", "hidden", "q", "types", "cats", "classes", "not_classes"}."""
    for r, _g in leaves(spec["rules"]):
        s = r["sel"]
        if r.get("on", True) and s["kind"] == "resource" and s.get("usages") and r["agg"]["fn"] == "distinct_min":
            cats = s["usages"]
            m = _plot_match(r, world, set())
            lo, hi = r["region"]["from"], r["region"]["r"]
            cnt, rc = {}, {}
            res = world.get("res") or {}
            for p in world.get("plots") or []:
                if lo <= p[0] <= hi and m(p):
                    cnt[p[3]] = cnt.get(p[3], 0) + 1
                    rc[p[3]] = (res.get(p[3]) or {}).get("usages") or []
            cp = r["agg"].get("copies", DEFAULT_MIN_COPIES)
            q = {x for x, n in cnt.items() if n >= cp}
            return {"available": bool(world.get("usages")), "within": hi, "copies": cp, "hidden": s.get("hidden", True),
                    "q": len(q), "types": cnt, "cats": {c: sum(1 for x in q if c in rc[x]) for c in cats},
                    "classes": s.get("classes") or [], "not_classes": s.get("not_classes") or []}
    return None


# ====================================================================================== probes (stored world)
PROBE_PREFIX = "WP1:"
MAX_PROBE = 400000          # encoded characters
MAX_PROBE_RAW = 8000000


def encode_probe(world):
    """World table -> one ASCII string "WP1:" + base64(zlib(compact JSON)) stored with each result row."""
    raw = json.dumps(world, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    return PROBE_PREFIX + base64.b64encode(zlib.compress(raw, 9)).decode("ascii")


def decode_probe(s):
    """Inverse of encode_probe with structural validation. Raises RuleError."""
    if not isinstance(s, str) or not s.startswith(PROBE_PREFIX) or len(s) > MAX_PROBE:
        raise RuleError("不是有效的地图摘要")
    try:
        d = zlib.decompressobj()
        raw = d.decompress(base64.b64decode(s[len(PROBE_PREFIX):], validate=True), MAX_PROBE_RAW)
        if d.unconsumed_tail:
            raise RuleError("地图摘要过大")
        w = json.loads(raw.decode("utf-8"))
    except (ValueError, zlib.error, UnicodeDecodeError):
        raise RuleError("地图摘要已损坏")
    ok = (isinstance(w, dict) and w.get("v") in (1, A.WORLD_VERSION) and isinstance(w.get("plots"), list)
          and isinstance(w.get("res"), dict) and isinstance(w.get("ents"), dict) and isinstance(w.get("radius"), int)
          and all(isinstance(p, list) and len(p) == 11 and isinstance(p[0], int) and isinstance(p[4], int)
                  for p in w["plots"])
          and all(isinstance(v, list) and all(isinstance(e, list) and len(e) == 4 and isinstance(e[0], int) for e in v)
                  for v in w["ents"].values()))
    if not ok:
        raise RuleError("地图摘要格式错误")
    return w


def river_data_ok(world, spec):
    """False when the rules look at rivers or fresh water and the stored table has them on the wrong plots (version 1)."""
    if world.get("v", 1) >= 2:
        return True
    return not any(r["sel"]["kind"] in ("river", "fresh") for r, _g in leaves(spec["rules"]) if r.get("on", True))


# ====================================================================================== statistics
def rule_stats(spec_rules, rows):
    """Per-rule statistics over result rows that carry "rules" ([[id, pass, value, score]]).
    -> {"n": rows evaluated, "passed": rows passing every hard rule, "rules": {id: {"n", "passed", "only",
        "min", "max", "median"}}}. "only" = rows for which this top-level hard item was the ONLY failing one
    (瓶颈条件: dropping it would have let those maps pass)."""
    top = {it["id"]: it for it in spec_rules if it.get("on", True)}
    hard = {i for i, it in top.items() if "any" in it or it.get("mode") == "hard"}
    st = {}
    n = passed = 0
    for row in rows:
        rr = row.get("rules")
        if not isinstance(rr, list):
            continue
        n += 1
        fails = []
        for e in rr:
            if not isinstance(e, list) or len(e) < 3:
                continue
            i, p, v = e[0], e[1], e[2]
            s = st.setdefault(i, {"n": 0, "passed": 0, "only": 0, "vals": []})
            s["n"] += 1
            s["passed"] += 1 if p else 0
            if isinstance(v, (int, float)) and not isinstance(v, bool):
                s["vals"].append(v)
            if i in hard and not p:
                fails.append(i)
        if not fails:
            passed += 1
        elif len(fails) == 1:
            st[fails[0]]["only"] += 1
    out = {}
    for i, s in st.items():
        vs = sorted(s.pop("vals"))
        s["min"] = vs[0] if vs else None
        s["max"] = vs[-1] if vs else None
        s["median"] = vs[len(vs) // 2] if vs else None
        out[i] = s
    return {"n": n, "passed": passed, "rules": out}


def early_rules(spec):
    """Which top-level HARD items depend only on data that is final before post-mapgen scripts and goody huts
    (EARLY_STAGES): a map failing one of those can be rejected before the post-pass. Soft rules never reject.
    -> {"early": [ids], "late": [ids], "stages": {id: [stages]}}"""
    sp = upgrade(spec)
    out = {"early": [], "late": [], "stages": {}}
    for it in sp["rules"]:
        if not it.get("on", True) or ("any" not in it and it["mode"] != "hard"):
            continue
        st = set()
        for m in (it["any"] if "any" in it else [it]):
            if m.get("on", True):
                st |= rule_stages(m)
        out["stages"][it["id"]] = sorted(st)
        out["early" if st <= EARLY_STAGES else "late"].append(it["id"])
    return out


def rule_stages(rule):
    k = rule["sel"]["kind"]
    st = set(KINDS[k]["stages"]) | ({"starts"} if KINDS[k]["domain"] != "start" else set())
    if rule["region"]["reach"] == "land":
        st.add("features")                       # impassable features (ice) split land regions
    if k == "plot" and rule["agg"]["fn"] == "count" and not rule["sel"].get("yield_min"):
        st -= {"features", "resources"}          # plain plot counts need terrain only
    return st


# ====================================================================================== sentences
CLASS_ZH = {"bonus": "加成", "luxury": "奢侈", "strategic": "战略", "artifact": "文物"}
WATER_ZH = {"lake": "湖", "sea": "浅海", "ocean": "深海"}
SHAPE_ZH = {"flat": "平地", "hills": "丘陵", "mountain": "山脉"}
REACH_ZH = {"land": "陆路可达", "landmass": "同陆块", "continent": "同大陆", "overseas": "隔海"}
PROP_ZH = {"walk_region": "可步行区域大小", "landmass": "陆块大小"}
YZ = {k: YIELD_ZH["YIELD_" + k.upper()] for k in YIELD_KEYS}


def _default_zh():
    try:
        nm = A.Names.get()
        return nm.zh
    except Exception:  # noqa: BLE001
        return lambda t: t


def _fmt(x):
    return str(int(x)) if isinstance(x, float) and x == int(x) else str(x)


def fmt_value(rule, v):
    if v is None:
        return "无" if rule["agg"]["fn"] == "nearest" else "-"
    return _fmt(v)


def selector_text(sel, zh=None):
    zh = zh or _default_zh()
    k = sel["kind"]
    names = lambda ts: "/".join(zh(t) for t in ts)  # noqa: E731
    if k == "resource":
        parts = []
        if sel.get("types"):
            parts.append(names(sel["types"]))
        if sel.get("usages"):
            parts.append("用途：" + "/".join(industry.USAGE_ZH.get(u, u) for u in sel["usages"]))
        if sel.get("classes"):
            parts.append("类别：" + "/".join(CLASS_ZH.get(c, c) for c in sel["classes"]))
        if sel.get("not_classes"):
            parts.append("不含" + "/".join(CLASS_ZH.get(c, c) for c in sel["not_classes"]))
        if sel.get("hidden") is False:
            parts.append("不含开局看不见的")
        return "资源" + ("（%s）" % "；".join(parts) if parts else "")
    if k == "feature":
        return "地貌（%s）" % names(sel["types"]) if sel.get("types") else "地貌（任意，不含自然奇观）"
    if k == "terrain":
        p = ([names(sel["types"])] if sel.get("types") else []) + (
            ["/".join(SHAPE_ZH[s] for s in sel["shapes"])] if sel.get("shapes") else [])
        return "地形（%s）" % "，".join(p) if p else "地形（任意）"
    if k == "water":
        return "水域（%s）" % "/".join(WATER_ZH[c] for c in sel.get("classes") or WATER_CLASSES)
    if k == "fresh":
        return "淡水陆地格"
    if k == "river":
        return "沿河陆地格"
    if k == "foreign":
        return "异大陆陆地格"
    if k == "plot":
        p = {"land": ["陆地"], "water": ["水域"]}.get(sel.get("land"), [])
        p += ["%s≥%s" % (YZ[y], v) for y, v in (sel.get("yield_min") or {}).items()]
        return "格" + ("（%s）" % "，".join(p) if p else "")
    if k == "wonder":
        return "自然奇观" + ("（%s）" % names(sel["types"]) if sel.get("types") else "")
    if k == "city_state":
        p = (["关键城邦"] if sel.get("key") else []) + (
            ["/".join(CS_CATEGORY_ZH.get(c, c) for c in sel["categories"]) + "类"] if sel.get("categories") else []) + (
            [names(sel["types"])] if sel.get("types") else [])
        return "城邦" + ("（%s）" % "，".join(p) if p else "")
    if k == "major":
        return "其他文明出生点"
    if k == "goody":
        return "部落村庄"
    if k == "start":
        return PROP_ZH.get(sel.get("prop", "walk_region"), "")
    return k


def describe_rule(rule, zh=None):
    """Chinese sentence, e.g. "7环内 资源（用途：建造/冶金；不含战略） 同种≥2 的种类数 ≥ 1"."""
    s, reg, a = rule["sel"], rule["region"], rule["agg"]
    dom = KINDS[s["kind"]]["domain"]
    parts = []
    if dom != "start":
        r, f = reg["r"], reg["from"]
        parts.append("出生格" if r == 0 else ("第%d–%d环" % (f, r) if f else "%d环内" % r))
    sel = selector_text(s, zh)
    if reg.get("reach", "any") != "any":
        sel += "（%s）" % REACH_ZH[reg["reach"]]
    parts.append(sel)
    unit = "个数" if dom == "entity" else "格数"
    parts.append({"count": unit, "distinct": "种类数", "distinct_min": "同种≥%d 的种类数" % a.get("copies", 2),
                  "nearest": "最近距离", "sum": "%s总和（近似）" % YZ.get(a.get("yield", "production"), ""),
                  "value": ""}[a["fn"]])
    c = rule["cmp"]
    v = _fmt(rule["value"])
    cmp = ("%s–%s" % (v, _fmt(rule["value2"]))) if c == "between" else "%s %s" % ({">=": "≥", "<=": "≤", "=": "="}[c], v)
    txt = " ".join(p for p in parts if p) + " " + cmp
    if rule.get("mode") == "soft":
        w = _fmt(rule.get("weight") or 0)
        txt = ("[加分 每单位×%s] " % w if rule.get("soft") == "per" else "[加分 满足+%s] " % w) + (
            " ".join(p for p in parts if p) if rule.get("soft") == "per" else txt)
    return txt


def describe_item(it, zh=None):
    if "any" in it:
        return "任一：" + " 或 ".join(describe_rule(m, zh) for m in it["any"] if m.get("on", True))
    return describe_rule(it, zh)


def describe_spec(spec, zh=None):
    sp = upgrade(spec)
    out = [("（停用）" if not it.get("on", True) else "") + describe_item(it, zh) for it in sp["rules"]]
    return "；".join(out) or "无条件（全部通过）"


# ====================================================================================== legacy metric columns
def metrics(a, spec):
    req = spec.get("require") or {}
    lim = req.get("key_cs_within") or 20
    land = bool(req.get("key_cs_land_reachable"))
    keys = [r for r in a["key_hits"] if r.get("plot", -1) >= 0 and (r["land_reachable"] or not land)]
    nf = a["continents"]["nearest_foreign"]
    r3 = a["rings"].get("r3", {})
    majors = [r["dist"] for r in a["majors"] if r.get("plot", -1) >= 0]
    return {
        "key_cs": [(r["civ_zh"], r["dist"], r["land_reachable"]) for r in a["key_hits"]],
        "key_cs_in_range": sorted(r["dist"] for r in keys if r["dist"] <= lim),
        "nearest_key_cs": min((r["dist"] for r in keys), default=None),
        "foreign": nf["dist"] if nf else None,
        "sea": a["water"]["nearest_saltwater"],
        "ocean": a["water"]["nearest_ocean"],
        "coastal": a["water"]["coastal"], "river": a["water"]["river"], "fresh_water": a["water"]["fresh_water"],
        "r3_prod": r3.get("production", 0), "r3_food": r3.get("food", 0),
        "nearest_major": min(majors) if majors else None,
        "lux_types_r9": len(a.get("luxuries_within_9") or []),
        "goody_r9": sum(1 for e in a["goody_huts"] if e["dist"] <= 9),
        "walk_region": a["start"]["walk_region_size"],
        "ind": industry_metrics(a, req),
        "nw": wonder_metrics(a, req),
        "strat": strategic_metrics(a, req),
        "fresh_n": _within(req, "fresh_within"), "fresh": A.count_within(a, "fresh_water", _within(req, "fresh_within")),
        "mtn_n": _within(req, "mountain_within"), "mtn": A.count_within(a, "mountain", _within(req, "mountain_within")),
    }


def _within(req, key):
    v = req.get(key)
    return DEFAULT_COUNT_WITHIN if v is None else int(v)


def industry_metrics(a, req):
    """Legacy: qualifying resource types of the chosen HID usages (None when no usage is chosen)."""
    cats = [c for c in (req.get("industry_categories") or []) if c]
    if not cats:
        return None
    ind = a.get("industry") or {}
    within = req.get("industry_within")
    within = DEFAULT_INDUSTRY_WITHIN if within is None else int(within)
    copies = req.get("industry_min_copies") or DEFAULT_MIN_COPIES
    hidden = req.get("industry_count_hidden")
    hidden = True if hidden is None else bool(hidden)
    cnt, rcats = {}, {}
    for p in ind.get("plots") or []:
        if p["dist"] <= within and (hidden or not p["hidden"]) and any(c in p["cats"] for c in cats):
            cnt[p["resource"]] = cnt.get(p["resource"], 0) + 1
            rcats[p["resource"]] = p["cats"]
    qual = {r for r, n in cnt.items() if n >= copies}
    return {"available": bool(ind.get("available")), "within": within, "copies": copies, "hidden": hidden,
            "q": len(qual), "types": cnt, "cats": {c: sum(1 for r in qual if c in rcats[r]) for c in cats}}


def wonder_metrics(a, req):
    within = req.get("wonders_within")
    within = DEFAULT_WONDERS_WITHIN if within is None else int(within)
    near = [e for e in a.get("natural_wonders") or [] if e["dist"] <= within]
    return {"within": within, "n": len(near), "list": [[e["feature"], e["dist"]] for e in near]}


def strategic_metrics(a, req):
    want = req.get("strategic_min") or {}
    if not want:
        return None
    within = req.get("strategic_within")
    within = DEFAULT_STRATEGIC_WITHIN if within is None else int(within)
    cnt = {k: 0 for k in want}
    for p in a.get("strategic_near") or []:
        if p["dist"] <= within and p["resource"] in cnt:
            cnt[p["resource"]] += 1
    return {"within": within, "counts": cnt}


# ====================================================================================== batch (scout.py batch)
def screen(paths, player, keys, spec, reports_dir=None, verbose=True):
    rows = []
    for k, p in enumerate(paths):
        try:
            md = mapsource.load(p)
            ctx = A.Context(md)
            a = A.analyze(ctx, player, keys)
            ev = evaluate(a, spec)
            ev.pop("probe", None)
            row = {"path": p, "map_seed": a["map"]["map_seed"], "game_seed": a["map"]["game_seed"],
                   "script": a["map"]["script"], "size": a["map"]["map_size"], "civ_zh": a["start"]["civ_zh"]}
            row.update(ev)
            if reports_dir:
                import report_html
                d = os.path.join(reports_dir, os.path.basename(os.path.normpath(p)).replace(".scoutmap.json", ""))
                os.makedirs(d, exist_ok=True)
                row["report"] = report_html.write_report(ctx, a, d, filter_result=ev)
        except Exception as e:  # keep screening the rest
            row = {"path": p, "error": "%s: %s" % (type(e).__name__, e), "pass": False, "score": -1}
            if verbose:
                traceback.print_exc()
        rows.append(row)
        if verbose:
            print("[%d/%d] %s %s" % (k + 1, len(paths), "PASS" if row.get("pass") else "----", p), flush=True)
    rows.sort(key=lambda r: (not r.get("pass"), -r.get("score", -1)))
    return rows


def _pad(s, n):
    s = str(s)
    w = sum(2 if ord(ch) > 0x2E80 else 1 for ch in s)
    return s + " " * max(0, n - w)


def format_table(rows, spec, show_all=False):
    hdr = ["#", "通过", "分数", "地图种子", "游戏种子", "脚本", "尺寸", "文明", "关键城邦(环)", "异大陆", "海", "淡水",
           "3环锤", "3环粮", "最近文明", "未通过原因 / 目录"]
    widths = [3, 4, 6, 10, 10, 22, 17, 8, 22, 6, 4, 4, 5, 5, 8, 0]
    out = ["".join(_pad(h, w) + " " for h, w in zip(hdr, widths)).rstrip()]
    n = 0
    for r in rows:
        if not show_all and not r.get("pass"):
            continue
        n += 1
        if "error" in r:
            out.append("%-3d 错误 %s  %s" % (n, r["error"], r["path"]))
            continue
        m = r["metrics"]
        ks = ",".join("%s%d%s" % (z, d, "" if lr else "海") for z, d, lr in m["key_cs"]) or "-"
        cells = [n, "是" if r["pass"] else "否", r["score"], r["map_seed"], r["game_seed"], r["script"], r["size"],
                 r["civ_zh"], ks, _n(m["foreign"]), _n(m["sea"]), "是" if m["fresh_water"] else "否", m["r3_prod"],
                 m["r3_food"], _n(m["nearest_major"]), (";".join(r["fails"]) + " " if r["fails"] else "") + r["path"]]
        out.append("".join(_pad(c, w) + " " for c, w in zip(cells, widths)).rstrip())
    tot = len(rows)
    npass = sum(1 for r in rows if r.get("pass"))
    out.append("共 %d 张图，通过 %d 张%s。关键城邦列中“海”= 不能陆路到达。" % (tot, npass, "" if show_all else "（加 --all 显示未通过的）"))
    return "\n".join(out) + "\n"


def _n(v):
    return "-" if v is None else v


def write_csv(rows, path):
    with open(path, "w", newline="", encoding="utf-8-sig") as f:
        w = csv.writer(f)
        w.writerow(["pass", "score", "map_seed", "game_seed", "script", "size", "civ", "key_cs", "foreign_continent",
                    "sea", "ocean", "coastal", "river", "fresh_water", "r3_prod", "r3_food", "nearest_major",
                    "lux_types_r9", "goody_r9", "fails", "path", "report", "error"])
        for r in rows:
            m = r.get("metrics") or {}
            w.writerow([r.get("pass"), r.get("score"), r.get("map_seed"), r.get("game_seed"), r.get("script"),
                        r.get("size"), r.get("civ_zh"),
                        ";".join("%s:%d" % (z, d) for z, d, _ in m.get("key_cs", [])), m.get("foreign"), m.get("sea"),
                        m.get("ocean"), m.get("coastal"), m.get("river"), m.get("fresh_water"), m.get("r3_prod"),
                        m.get("r3_food"), m.get("nearest_major"), m.get("lux_types_r9"), m.get("goody_r9"),
                        ";".join(r.get("fails", [])), r["path"], r.get("report"), r.get("error")])
