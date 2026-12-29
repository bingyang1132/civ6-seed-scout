"""Rule builder description for the request page + validation, legacy conversion, feasibility hints, rule codes.

The rule model itself (selector kinds, facets, aggregates, evaluation, sentences) lives in scout/filters.py; this
module adds what the UI needs and nothing the evaluator depends on:
  ui_catalog()      labels / widgets for every kind, facet, aggregate, comparison, reach of filters.KINDS (the
                    front end renders whatever /api/meta returns); tests/test_rules_app.py checks that the catalog
                    covers filters.KINDS exactly, so UI and evaluator cannot drift
  TEMPLATES         pre-filled rules for the "添加常用条件" menu;  BUILTIN_PRESETS: read-only rule lists
  build_spec(form)  submitted filter form -> filters.py version-2 spec (strictly validated). Old forms
                    ({"require", "score"} = version 1, saved presets / last request / favourites) are converted with
                    legacy_spec() + filters.convert_legacy()
  hints(...)        static feasibility hints per rule (order-of-magnitude pass probability from the map size)
  rules_code / parse_rules_code   "SR1:" codes for sharing a requirement set
"""
import base64
import json
import math
import os
import re
import sys
import zlib

_APP = os.path.dirname(os.path.abspath(__file__))
for _d in (os.path.join(os.environ.get("AUTOCIV_ENGINE_DIR") or os.path.dirname(_APP), "scout"),
           os.path.join(os.path.dirname(_APP), "scout")):
    if os.path.isdir(_d) and _d not in sys.path:
        sys.path.append(_d)
import filters  # noqa: E402  (scout/filters.py)


class SpecError(ValueError):
    pass


# ====================================================================================== UI catalog
KIND_UI = {
    "resource": {"label": "资源", "group": "资源与地貌", "unit": "格",
                 "help": "按具体资源、类别（加成/奢侈/战略）、和而不同用途（行业类别）选择，几个方面同时满足（交集）"},
    "feature": {"label": "地貌", "group": "资源与地貌", "unit": "格", "help": "森林、雨林、沼泽、泛滥平原、礁石等；不选 = 任意地貌（不含自然奇观）"},
    "terrain": {"label": "地形", "group": "资源与地貌", "unit": "格", "help": "具体地形，或按平地/丘陵/山脉"},
    "water": {"label": "水域格", "group": "水与陆地", "unit": "格", "help": "湖 = 不超过 9 格的连通水域；浅海 = 其余海岸水域；深海 = 海洋地形"},
    "fresh": {"label": "淡水陆地格", "group": "水与陆地", "unit": "格",
              "help": "按游戏规则有淡水的陆地格：任一边有河，或本格/相邻格是湖或绿洲；水域、山脉、不可通行格不算"},
    "river": {"label": "沿河陆地格", "group": "水与陆地", "unit": "格", "help": "6 条边中有河的陆地格"},
    "foreign": {"label": "异大陆陆地格", "group": "水与陆地", "unit": "格", "help": "大陆类型与出生格不同的陆地格"},
    "plot": {"label": "格（按产出）", "group": "水与陆地", "unit": "格",
             "help": "任意格，可限陆地/水域和产出下限；产出为近似值（地形+地貌+开局可见资源+相邻地貌）"},
    "wonder": {"label": "自然奇观", "group": "奇观与邻居", "unit": "个", "help": "多格奇观算 1 个，距离按最近的一格；不选 = 任意奇观"},
    "city_state": {"label": "城邦", "group": "奇观与邻居", "unit": "个", "help": "关键城邦（上面选的名单）、按类型（科技、军事…）或指定城邦"},
    "major": {"label": "其他文明", "group": "奇观与邻居", "unit": "个", "help": "其他主要文明的出生点"},
    "goody": {"label": "部落村庄", "group": "奇观与邻居", "unit": "个", "help": "地图生成时放置的部落村庄"},
    "start": {"label": "出生区域大小", "group": "奇观与邻居", "unit": "格", "help": "出生点所在的可步行区域或陆块的格数"},
}
FACET_UI = {
    "types": {"label": "具体类型", "widget": "pick"},
    "classes": {"label": "类别", "widget": "chips"},
    "not_classes": {"label": "排除类别", "widget": "chips"},
    "usages": {"label": "用途（行业类别）", "widget": "pick"},
    "hidden": {"label": "计入开局看不见的", "widget": "check",
               "help": "铁、硝石等需要科技/市政才能看见；默认计入：刷图就是为了提前知道"},
    "shapes": {"label": "地势", "widget": "chips"},
    "land": {"label": "格", "widget": "select"},
    "yield_min": {"label": "产出下限", "widget": "yields"},
    "key": {"label": "只算关键城邦", "widget": "check"},
    "categories": {"label": "城邦类型", "widget": "chips"},
    "prop": {"label": "大小", "widget": "select"},
}
ENUM_ZH = {"bonus": "加成", "luxury": "奢侈", "strategic": "战略", "artifact": "文物", "lake": "湖", "sea": "浅海",
           "ocean": "深海", "flat": "平地", "hills": "丘陵", "mountain": "山脉", "any": "陆地和水域", "land": "仅陆地",
           "water": "仅水域", "walk_region": "可步行区域", "landmass": "陆块"}
AGG_UI = {"count": "数量", "distinct": "种类数", "distinct_min": "同种≥M 的种类数", "nearest": "最近距离（环）",
          "sum": "产出总和", "value": "大小"}
AGG_HELP = {"distinct_min": "每种资源在范围内至少 M 格才算一种（经验：同种 2 个可开该资源的行业）",
            "nearest": "范围内最近一个的环数；范围内没有 = 无穷远（≥ 通过，≤ 不通过）",
            "sum": "所选格的近似产出之和"}
CMP_UI = {">=": "≥", "<=": "≤", "=": "=", "between": "介于"}
REACH_UI = {"any": "不限", "land": "陆路可达", "landmass": "同陆块", "continent": "同大陆", "overseas": "隔海"}
REACH_HELP = "陆路可达 = 只走非山脉、非不可通行的陆地格能连通（不算登船）；同陆块 = 陆地（含山）连通；隔海 = 不在同一陆块"
MODE_UI = {"hard": "必须", "soft": "加分"}
SOFT_UI = {"pass": "满足时 +权重", "per": "每单位 ×权重"}
YIELD_UI = {k: filters.YZ[k] for k in filters.YIELD_KEYS}
LIST_SOURCES = ("resources", "features", "terrains", "natural_wonders", "city_states", "industry_categories")


def ui_catalog():
    kinds = {}
    for k, K in filters.KINDS.items():
        facets = {}
        for fk, (ft, arg) in K["facets"].items():
            d = dict(FACET_UI[fk])
            d["type"] = ft
            if ft == "list":
                d["source"] = arg
            elif ft in ("enums", "enum"):
                d["options"] = [{"key": v, "zh": ENUM_ZH.get(v) or filters.CS_CATEGORY_ZH.get(v, v)} for v in arg]
            elif ft == "bool":
                d["default"] = arg
            facets[fk] = d
        kinds[k] = dict(KIND_UI[k], domain=K["domain"], facets=facets, aggs=list(K["aggs"]), reach=K["reach"],
                        max_r=filters.ENTITY_RADIUS if K["domain"] == "entity" else filters.PLOT_RADIUS)
    return {"kinds": kinds, "aggs": AGG_UI, "agg_help": AGG_HELP, "cmps": CMP_UI, "reach": REACH_UI,
            "reach_help": REACH_HELP, "modes": MODE_UI, "soft": SOFT_UI, "yields": YIELD_UI,
            "plot_radius": filters.PLOT_RADIUS, "entity_radius": filters.ENTITY_RADIUS,
            "shortcut_radius": filters.SHORTCUT_RADIUS, "max_rules": filters.MAX_RULES}


# ====================================================================================== templates / presets
def _t(kind, sel=None, r=0, frm=0, reach="any", fn="count", cmp=">=", value=1, mode="hard", weight=0, soft="pass", **agg):
    s = {"kind": kind}
    s.update(sel or {})
    a = {"fn": fn}
    a.update(agg)
    return {"on": True, "sel": s, "region": {"r": r, "from": frm, "reach": reach}, "agg": a, "cmp": cmp, "value": value,
            "mode": mode, "weight": weight, "soft": soft}


INDUSTRY_RULE = _t("resource", {"usages": ["CONSTRUCTION", "METALLURGY"], "not_classes": ["strategic"], "hidden": True},
                   r=7, fn="distinct_min", copies=2)
TEMPLATES = [
    {"key": "industry", "name": "行业资源：建造/冶金 7 环 同种≥2（不含战略）", "requires": "industry_categories",
     "note": "属于建造或冶金用途、不是战略资源、7 环内同种至少 2 个（可开行业）的资源至少 1 种。战略资源开局不能开采，默认排除",
     "rules": [INDUSTRY_RULE]},
    {"key": "stone", "name": "指定资源：安山岩（巨石阵）4 环内", "requires_type": ("resources", "RESOURCE_STONE"),
     "note": "和而不同的巨石阵“必须建在靠近安山岩的平坦地形上”（数据库 Buildings.AdjacentResource = RESOURCE_STONE）；"
             "首都 3 环内的格与它相邻 → 4 环内要有安山岩。换成别的资源即可要求任意指定资源",
     "rules": [_t("resource", {"types": ["RESOURCE_STONE"]}, r=4)]},
    {"key": "horse_iron", "name": "马、铁各至少 2 格（9 环内）", "note": "按格数，开局看不见的也计入",
     "rules": [_t("resource", {"types": ["RESOURCE_HORSES"]}, r=9, value=2),
               _t("resource", {"types": ["RESOURCE_IRON"]}, r=9, value=2)]},
    {"key": "wonder", "name": "自然奇观至少 1 个（10 环内）", "note": "通常一个出生点附近最多一个自然奇观，要求更多很难满足",
     "rules": [_t("wonder", r=10)]},
    {"key": "key_cs", "name": "关键城邦 15 环内（陆路可达）", "note": "先在上面选关键城邦", "rules": [_t("city_state", {"key": True}, r=15, reach="land")]},
    {"key": "foreign5", "name": "异大陆 5 环内", "rules": [_t("foreign", r=5, fn="nearest", cmp="<=", value=5)]},
    {"key": "sea9", "name": "海（浅海或深海）9 环内", "rules": [_t("water", {"classes": ["sea", "ocean"]}, r=9, fn="nearest", cmp="<=", value=9)]},
    {"key": "fresh_plots", "name": "淡水陆地格：5 环内至少 15 格", "rules": [_t("fresh", r=5, frm=1, value=15)]},
    {"key": "mountains", "name": "山脉格：5 环内至多 6 格", "rules": [_t("terrain", {"shapes": ["mountain"]}, r=5, frm=1, cmp="<=", value=6)]},
    {"key": "river_start", "name": "沿河出生", "rules": [_t("river", r=0)]},
    {"key": "coastal_start", "name": "沿海出生（紧邻浅海或深海）", "rules": [_t("water", {"classes": ["sea", "ocean"]}, r=1, fn="nearest", cmp="<=", value=1)]},
    {"key": "fresh_start", "name": "淡水出生", "rules": [_t("fresh", r=0)]},
    {"key": "water_any", "name": "任一：9 环内有海 或 5 环内有异大陆", "note": "“任一”组示例",
     "rules": [{"any": [_t("water", {"classes": ["sea", "ocean"]}, r=9, fn="nearest", cmp="<=", value=9),
                        _t("foreign", r=5, fn="nearest", cmp="<=", value=5)]}]},
    {"key": "prod3", "name": "加分：3 环锤（每点 +1）", "rules": [_t("plot", r=3, frm=1, fn="sum", value=0, mode="soft", weight=1, soft="per", **{"yield": "production"})]},
    {"key": "lux9", "name": "加分：9 环奢侈种类（每种 +3）", "rules": [_t("resource", {"classes": ["luxury"]}, r=9, fn="distinct", value=0, mode="soft", weight=3, soft="per")]},
]
BUILTIN_PRESETS = [
    {"name": "和而不同：建造/冶金 7环（不含战略）", "requires": "industry_categories",
     "note": "替换当前条件：7 环内属于建造或冶金、不是战略资源、同种至少 2 个（可开行业）的资源至少 1 种；含开局看不见的资源",
     "filter": {"version": 2, "rules": [INDUSTRY_RULE]}},
    {"name": "默认排序（旧版评分权重）", "note": "替换当前条件：不设必须条件，只用旧版默认评分权重作为加分条件",
     "filter": {"version": 2, "rules": "default"}},
]


VANILLA_TEXT = {  # template key -> (name, note) in the vanilla profile (HID wording does not apply)
    "stone": ("指定资源：石头（巨石阵）4 环内",
              "巨石阵必须建在与石头相邻的平坦地形上（数据库 Buildings.AdjacentResource = RESOURCE_STONE）；"
              "首都 3 环内的格与它相邻 → 4 环内要有石头。换成别的资源即可要求任意指定资源"),
}


def templates(profile="hid"):
    """TEMPLATES for the active data profile. HID-only templates are not removed here: they carry "requires"
    (industry_categories, empty without HID data) and the page hides them; vanilla gets neutral texts."""
    if profile == "hid":
        return TEMPLATES
    out = []
    for t in TEMPLATES:
        t = dict(t)
        if t.get("key") in VANILLA_TEXT:
            t["name"], t["note"] = VANILLA_TEXT[t["key"]]
        out.append(t)
    return out


def default_rules():
    return filters.load_spec(None)["rules"]


def builtin_presets():
    out = []
    for b in BUILTIN_PRESETS:
        b = json.loads(json.dumps(b))
        if b["filter"]["rules"] == "default":
            b["filter"]["rules"] = default_rules()
        out.append(b)
    return out


# ====================================================================================== legacy (version 1) form
FRESH_RULE = ("第 1..N 环（不含出生格）中按游戏规则有淡水的陆地格")
LEGACY_FIELDS = [
    {"key": "key_cs_within", "kind": "int", "label": "关键城邦在 N 环内", "min": 1, "max": 60, "default": None, "needs_keys": True},
    {"key": "key_cs_min_count", "kind": "int", "label": "关键城邦至少几个", "min": 1, "max": 20, "default": 1, "needs_keys": True},
    {"key": "key_cs_land_reachable", "kind": "bool", "label": "关键城邦须陆路可达", "default": False, "needs_keys": True},
    {"key": "foreign_continent_within", "kind": "int", "label": "异大陆在 N 环内", "min": 1, "max": 60, "default": None},
    {"key": "sea_within", "kind": "int", "label": "海在 N 环内", "min": 0, "max": 60, "default": None},
    {"key": "ocean_within", "kind": "int", "label": "深海在 N 环内", "min": 0, "max": 60, "default": None},
    {"key": "coastal", "kind": "tri", "label": "沿海", "default": None},
    {"key": "river", "kind": "tri", "label": "河流", "default": None},
    {"key": "fresh_water", "kind": "tri", "label": "淡水", "default": None},
    {"key": "min_ring3_production", "kind": "int", "label": "3 环内锤至少", "min": 0, "max": 500, "default": None},
    {"key": "min_ring3_food", "kind": "int", "label": "3 环内粮至少", "min": 0, "max": 500, "default": None},
    {"key": "min_luxury_types_r9", "kind": "int", "label": "9 环内奢侈品种类至少", "min": 0, "max": 50, "default": None},
    {"key": "min_goody_huts_r9", "kind": "int", "label": "9 环内部落村庄至少", "min": 0, "max": 50, "default": None},
    {"key": "min_nearest_major", "kind": "int", "label": "最近的文明至少 N 环", "min": 0, "max": 100, "default": None},
    {"key": "max_nearest_major", "kind": "int", "label": "最近的文明至多 N 环", "min": 0, "max": 100, "default": None},
    {"key": "min_walk_region", "kind": "int", "label": "可步行区域至少 N 格", "min": 0, "max": 100000, "default": None},
    {"key": "fresh_within", "kind": "int", "label": "淡水格统计范围 N 环内", "min": 1, "max": 12, "default": 5},
    {"key": "min_fresh_plots", "kind": "int", "label": "淡水陆地格至少", "min": 0, "max": 500, "default": None},
    {"key": "max_fresh_plots", "kind": "int", "label": "淡水陆地格至多", "min": 0, "max": 500, "default": None},
    {"key": "mountain_within", "kind": "int", "label": "山脉格统计范围 N 环内", "min": 1, "max": 12, "default": 5},
    {"key": "min_mountains", "kind": "int", "label": "山脉格至少", "min": 0, "max": 500, "default": None},
    {"key": "max_mountains", "kind": "int", "label": "山脉格至多", "min": 0, "max": 500, "default": None},
    {"key": "industry_categories", "kind": "pick", "source": "industry_categories", "label": "行业类别", "default": None},
    {"key": "industry_within", "kind": "int", "label": "行业统计范围", "min": 0, "max": 12, "default": 7, "needs_pick": "industry_categories"},
    {"key": "industry_min_copies", "kind": "int", "label": "同种至少 M 个", "min": 1, "max": 20, "default": 2, "needs_pick": "industry_categories"},
    {"key": "industry_min_types", "kind": "int", "label": "可开行业的资源至少 K 种", "min": 0, "max": 50, "default": 1, "needs_pick": "industry_categories"},
    {"key": "industry_min_each", "kind": "int", "label": "每类至少 k 种", "min": 0, "max": 50, "default": None, "needs_pick": "industry_categories"},
    {"key": "industry_count_hidden", "kind": "bool", "label": "计入开局看不见的资源", "default": True, "needs_pick": "industry_categories"},
    {"key": "wonders_within", "kind": "int", "label": "自然奇观范围", "min": 0, "max": 60, "default": 10},
    {"key": "min_wonders", "kind": "int", "label": "自然奇观至少 K 个", "min": 0, "max": 20, "default": None},
    {"key": "required_wonders", "kind": "pick", "source": "natural_wonders", "label": "指定自然奇观", "default": None},
    {"key": "strategic_within", "kind": "int", "label": "战略资源范围", "min": 0, "max": 12, "default": 9},
    {"key": "strategic_min", "kind": "counts", "source": "strategic_resources", "label": "战略资源至少几格", "default": None},
]
LEGACY_SCORE_KEYS = tuple(filters.DEFAULT_SCORE)
_BY_KEY = {f["key"]: f for f in LEGACY_FIELDS}


def _int(v, f):
    if v is None or v == "":
        return None
    if isinstance(v, bool):
        raise SpecError("%s：需要数字" % f["label"])
    try:
        x = int(str(v).strip())
    except ValueError:
        raise SpecError("%s：需要整数，收到 %r" % (f["label"], v))
    if x < f.get("min", -10 ** 9) or x > f.get("max", 10 ** 9):
        raise SpecError("%s：应在 %s–%s 之间" % (f["label"], f.get("min"), f.get("max")))
    return x


def _tri(v, f):
    if v in (None, "", "any"):
        return None
    if v in (True, "yes", "true", 1, "1"):
        return True
    if v in (False, "no", "false", 0, "0"):
        return False
    raise SpecError("%s：取值应为 任意/是/否" % f["label"])


def _pick(v, f, valid):
    if v in (None, ""):
        return None
    if not isinstance(v, list) or len(v) > 100 or not all(isinstance(x, str) and 0 < len(x) <= 80 for x in v):
        raise SpecError("%s：应为列表" % f["label"])
    out = [x.strip() for x in v if x.strip()]
    out = list(dict.fromkeys(out))
    if not out:
        return None
    if valid is not None:
        bad = [x for x in out if x not in valid]
        if bad:
            raise SpecError("%s：未知项 %s" % (f["label"], ", ".join(bad)))
    return out


def _counts(v, f, valid):
    if v in (None, ""):
        return None
    if not isinstance(v, dict) or len(v) > 50:
        raise SpecError("%s：格式错误" % f["label"])
    out = {}
    for k, n in v.items():
        if not isinstance(k, str) or len(k) > 80:
            raise SpecError("%s：格式错误" % f["label"])
        x = _int(n, {"label": "%s %s" % (f["label"], k), "min": 0, "max": 100})
        if not x:
            continue
        if valid is not None and k not in valid:
            raise SpecError("%s：未知资源 %s" % (f["label"], k))
        out[k] = x
    return out or None


def is_legacy_form(form):
    return isinstance(form, dict) and "rules" not in form and ("require" in form or "score" in form)


def legacy_spec(form, valid_lists=None):
    """Version-1 request form ({"require": {key: form value}, "key_city_states", "score"}) -> version-1 filters spec
    (the old form semantics: empty = not checked, key-city-state conditions need keys, ...)."""
    valid_lists = valid_lists or {}
    req_in = form.get("require") or {}
    if not isinstance(req_in, dict):
        raise SpecError("筛选条件格式错误")
    keys = form.get("key_city_states") or []
    if not isinstance(keys, list) or not all(isinstance(k, str) for k in keys):
        raise SpecError("关键城邦应为列表")
    keys = [k.strip() for k in keys if k.strip()]
    req = {}
    for f in LEGACY_FIELDS:
        v = req_in.get(f["key"], f["default"])
        kind = f["kind"]
        if kind == "int":
            v = _int(v, f)
        elif kind == "tri":
            v = _tri(v, f)
        elif kind == "bool":
            v = bool(v) if v not in (None, "") else None
        elif kind == "pick":
            v = _pick(v, f, valid_lists.get(f["source"]))
        elif kind == "counts":
            v = _counts(v, f, valid_lists.get(f["source"]))
        if f.get("needs_keys") and not keys:
            v = None
        req[f["key"]] = v
    for f in LEGACY_FIELDS:
        if f.get("needs_pick") and not req.get(f["needs_pick"]):
            req[f["key"]] = None
    score = {}
    for k in LEGACY_SCORE_KEYS:
        v = (form.get("score") or {}).get(k, filters.DEFAULT_SCORE[k])
        try:
            score[k] = float(v if v not in (None, "") else filters.DEFAULT_SCORE[k])
        except (TypeError, ValueError):
            raise SpecError("权重 %s 应为数字" % k)
    return {"key_city_states": keys, "require": req, "score": score}


# ====================================================================================== version-2 form
def _valid_for_rules(valid_lists):
    """{source: set or None} for filters.clean_rules (None = this DB has no such data)."""
    if valid_lists is None:
        return None
    return {s: (set(valid_lists[s]) if valid_lists.get(s) else None) for s in LIST_SOURCES}


def upgrade_form(form, valid_lists=None):
    """Any stored filter form -> version-2 form {"version": 2, "rules", "key_city_states"} (+ "upgraded": True when
    it was converted from version 1). Never raises: an unconvertible old form gives no rules and "upgrade_error"."""
    form = form if isinstance(form, dict) else {}
    keys = form.get("key_city_states")
    keys = list(dict.fromkeys(k for k in keys if isinstance(k, str))) if isinstance(keys, list) else []   # older saves: one pick stored several times
    if not is_legacy_form(form):
        out = {"version": 2, "rules": form.get("rules") if isinstance(form.get("rules"), list) else [],
               "key_city_states": keys}
        return out
    try:
        sp = filters.convert_legacy(legacy_spec(form, valid_lists))
        return {"version": 2, "rules": sp["rules"], "key_city_states": sp["key_city_states"], "upgraded": True}
    except (SpecError, filters.RuleError) as e:
        return {"version": 2, "rules": [], "key_city_states": keys, "upgraded": True, "upgrade_error": str(e)}


def build_spec(form, valid_city_states=None, valid_lists=None):
    """Submitted filter form -> filters.py version-2 spec {"version", "key_city_states", "rules"}.
    form = {"version": 2, "rules": [...], "key_city_states": [CIVILIZATION_X...]} or a version-1 form.
    valid_lists: {source: iterable of valid keys} (missing / empty = the gameplay DB has no such data); None = no
    type-name checks (tests)."""
    form = form or {}
    if not isinstance(form, dict):
        raise SpecError("筛选条件格式错误")
    if is_legacy_form(form):
        try:
            sp = filters.convert_legacy(legacy_spec(form, valid_lists))
        except filters.RuleError as e:
            raise SpecError(str(e))
        form = {"version": 2, "rules": sp["rules"], "key_city_states": sp["key_city_states"]}
    bad = set(form) - {"version", "rules", "key_city_states", "upgraded", "upgrade_error"}
    if bad:
        raise SpecError("未知筛选字段: %s" % ", ".join(sorted(bad)))
    if form.get("version", 2) != 2:
        raise SpecError("筛选条件版本 %r 不支持" % form.get("version"))
    keys = form.get("key_city_states") or []
    if not isinstance(keys, list) or not all(isinstance(k, str) for k in keys):
        raise SpecError("关键城邦应为列表")
    keys = list(dict.fromkeys(k.strip() for k in keys if k.strip()))      # repeated picks count once
    if len(keys) > 30:
        raise SpecError("关键城邦最多 30 个")
    if valid_city_states is not None:
        bad = [k for k in keys if k not in valid_city_states]
        if bad:
            raise SpecError("未知城邦: %s" % ", ".join(bad))
    try:
        rules = filters.clean_rules(form.get("rules") or [], _valid_for_rules(valid_lists))
    except filters.RuleError as e:
        raise SpecError(str(e))
    for r, _g in filters.leaves(rules):
        if r["sel"].get("key") and not keys and r.get("on", True):
            raise SpecError("“关键城邦”条件需要先选择关键城邦（%s）" % filters.describe_rule(r, lambda t: t))
    return {"version": 2, "key_city_states": keys, "rules": rules}


def zh_func(list_names):
    """type -> Chinese name from {source: {key: zh}} (the /api/meta lists)."""
    flat = {}
    for d in (list_names or {}).values():
        flat.update(d)
    return lambda t: flat.get(t, t)


def describe(spec, names=None, list_names=None):
    """Short Chinese summary of a spec (run lists)."""
    ln = dict(list_names or {})
    ln.setdefault("city_states", {}).update(names or {})
    zh = zh_func(ln)
    out = filters.describe_spec(spec, zh)
    keys = spec.get("key_city_states") or []
    if keys:
        out = "关键城邦：" + "、".join(zh(k) for k in keys) + "；" + out
    return out


def rule_texts(spec, list_names=None):
    zh = zh_func(list_names)
    out = {}
    for it in spec.get("rules") or []:
        out[it["id"]] = filters.describe_item(it, zh)
        for m in it.get("any") or []:
            out[m["id"]] = filters.describe_rule(m, zh)
    return out


# ====================================================================================== feasibility hints
LAND_FRACTION = 0.35        # rough land share of a HID map (labelled approximate in the UI)


def _area(r, frm=0):
    a = lambda n: 0 if n < 0 else 3 * n * (n + 1) + 1  # noqa: E731
    return a(r) - a(frm - 1)


def _poisson_cdf(k, lam):
    """P(X <= k)."""
    if k < 0:
        return 0.0
    s, t = 0.0, math.exp(-lam)
    for i in range(int(k) + 1):
        s += t
        t *= lam / (i + 1)
    return min(1.0, s)


def _p_count(rule, lam):
    c, v = rule["cmp"], rule["value"]
    ge = lambda x: 1.0 - _poisson_cdf(math.ceil(x) - 1, lam)  # noqa: E731
    le = lambda x: _poisson_cdf(math.floor(x), lam)  # noqa: E731
    if c == ">=":
        return ge(v)
    if c == "<=":
        return le(v)
    if c == "=":
        return le(v) - le(v - 1) if v == int(v) else 0.0
    return max(0.0, le(rule["value2"]) - le(math.ceil(rule["value"]) - 1))


def _p_nearest(rule, lam_of_r):
    """nearest <= d  <=>  at least one within min(d, r);  nearest >= d  <=>  none within d-1."""
    c, v, r = rule["cmp"], rule["value"], rule["region"]["r"]
    if c == "<=":
        return 1.0 - math.exp(-lam_of_r(min(int(v), r)))
    if c == ">=":
        return math.exp(-lam_of_r(min(int(math.ceil(v)) - 1, r))) if v > 0 else 1.0
    return None


def rule_hint(rule, ctx):
    """-> {"p": estimated pass probability or None, "notes": [(level, text)]}. ctx: see hint_context()."""
    s, reg, agg = rule["sel"], rule["region"], rule["agg"]
    kind, fn = s["kind"], agg["fn"]
    notes, p = [], None
    land = max(1.0, ctx["W"] * ctx["H"] * LAND_FRACTION)
    dom = filters.KINDS[kind]["domain"]
    if dom == "plot":
        area = _area(reg["r"], reg["from"])
        if fn in ("count", "distinct", "distinct_min") and rule["cmp"] in (">=", "between"):
            need = rule["value"] * (agg.get("copies", 1) if fn == "distinct_min" else 1)
            if need > area:
                notes.append(("bad", "不可能：范围内只有 %d 格" % area))
                p = 0.0
        if fn == "nearest" and rule["cmp"] == "<=" and rule["value"] > reg["r"]:
            notes.append(("info", "距离上限 %s 超过搜索范围 %d 环，按 %d 环计" % (filters._fmt(rule["value"]), reg["r"], reg["r"])))
    per = None          # expected matching entities per land plot, for Poisson estimates
    if kind == "wonder":
        nw, tot = ctx.get("natural_wonders") or 0, max(1, ctx.get("wonder_types") or 1)
        if s.get("types"):
            per = len(s["types"]) * min(1.0, nw / tot) / land
            notes.append(("info", "本尺寸地图共 %d 个自然奇观（数据库 Maps.NumNaturalWonders），从 %d 种里选" % (nw, tot)))
        else:
            per = nw / land
            notes.append(("info", "本尺寸地图共 %d 个自然奇观（数据库 Maps.NumNaturalWonders）" % nw))
        if fn == "count" and rule["cmp"] in (">=", "between") and rule["value"] > nw:
            notes.append(("bad", "不可能：整张图只有 %d 个自然奇观" % nw))
            p = 0.0
    elif kind == "city_state":
        # every map of a batch contains all key city states (seeds lacking one are dropped before generation,
        # setup/keycs.py): named key city states are certain, the other city states fill the remaining slots
        n, pool = ctx.get("city_states") or 0, max(1, ctx.get("cs_pool") or 1)
        keys = set(ctx.get("key_city_states") or [])
        named = set(s.get("types") or [])
        gone = named & (ctx.get("cs_excluded") or set())
        if gone:
            notes.append(("warn", "指定的城邦里有 %d 个已经在上面排除，每张图都没有" % len(gone)))
        if s.get("key"):
            named |= keys
        cats = set(s.get("categories") or [])
        cat_of = ctx.get("cs_cat") or {}
        in_cat = (lambda c: not cats or cat_of.get(c) in cats) if cat_of else (lambda c: True)  # noqa: E731
        k = len(keys)
        rest_n, rest_pool = max(0, n - k), max(1, pool - k)
        if named:
            sure = [c for c in named & keys if in_cat(c)]
            other = [c for c in named - keys - gone if in_cat(c)]
            exp = len(sure) + rest_n * len(other) / rest_pool
            if cats and not cat_of:
                exp *= sum((ctx.get("cs_cat_frac") or {}).get(c, 0) for c in cats) or 0
            if named & keys:
                notes.append(("info", "关键城邦每张图都有（刷图时已丢掉缺关键城邦的种子）"))
            if named - keys - gone:
                notes.append(("info", "每局随机 %d 个城邦（共 %d 种）：指定的非关键城邦出现在本局的概率约 %d%%" % (
                    n, pool, round(100 * min(1.0, rest_n * len(named - keys - gone) / rest_pool)))))
        elif cats:
            frac = sum((ctx.get("cs_cat_frac") or {}).get(c, 0) for c in cats) or 0
            if cat_of and keys:
                kc = sum(1 for c in keys if in_cat(c))
                exp = kc + rest_n * max(0.0, frac * pool - kc) / rest_pool
            else:
                exp = n * frac
        else:
            exp = n
        per = exp / land
    elif kind == "major":
        per = max(0, (ctx.get("majors") or 2) - 1) / land
    if per is not None and p is None:
        lam_of_r = lambda r: per * max(0, _area(r, reg["from"]) - (1 if reg["from"] == 0 else 0))  # noqa: E731
        if fn == "count":
            p = _p_count(rule, lam_of_r(reg["r"]))
        elif fn == "nearest":
            p = _p_nearest(rule, lam_of_r)
    if p is not None and rule.get("mode") == "hard":
        pct = 100 * p
        txt = ("≈ %.1f%%" % pct) if pct < 10 else ("≈ %d%%" % round(pct))
        if p == 0:
            pass
        elif p < 0.005:
            notes.append(("bad", "几乎不可能满足（粗略估计通过率 %s）" % txt))
        elif p < 0.05:
            notes.append(("warn", "很少能满足（粗略估计通过率 %s），可考虑放宽或改为加分" % txt))
        else:
            notes.append(("info", "粗略估计通过率 %s" % txt))
    return {"p": p, "notes": notes}


def hint_context(lists, size, majors=None, city_states=None, key_city_states=(), excluded=()):
    ms = (lists.get("map_sizes") or {}).get(size) or {"W": 84, "H": 54, "natural_wonders": 5}
    cs = lists.get("city_states") or []
    if excluded:        # city states that no game of the batch has
        cs = [e for e in cs if e.get("key") not in excluded]
        city_states = min(12 if city_states is None else city_states, len(cs))
    cats = {}
    for e in cs:
        cats[e.get("cat")] = cats.get(e.get("cat"), 0) + 1
    return {"W": ms["W"], "H": ms["H"], "natural_wonders": ms.get("natural_wonders") or 0,
            "wonder_types": len(lists.get("natural_wonders") or []) or 1, "majors": majors or 8,
            "city_states": city_states if city_states is not None else 12, "cs_pool": len(cs) or 1,
            "cs_cat_frac": {k: v / max(1, len(cs)) for k, v in cats.items()},
            "cs_cat": {e.get("key"): e.get("cat") for e in cs if isinstance(e, dict) and e.get("key")},
            "key_city_states": list(key_city_states), "cs_excluded": set(excluded)}


def hints(spec, ctx):
    """{id: {"p", "notes"}} for every rule and group + "joint": rough joint pass probability of the hard rules
    (independence assumed; None when no hard rule could be estimated) and "unknown": hard items without estimate."""
    out = {}
    joint, known, unknown = 1.0, 0, []
    for it in spec["rules"]:
        if not it.get("on", True):
            continue
        if "any" in it:
            ps = []
            for m in it["any"]:
                if m.get("on", True):
                    out[m["id"]] = rule_hint(dict(m, mode="hard"), ctx)
                    ps.append(out[m["id"]]["p"])
            p = None if not ps or any(x is None for x in ps) else 1.0 - math.prod(1.0 - x for x in ps)
            out[it["id"]] = {"p": p, "notes": []}
        else:
            out[it["id"]] = rule_hint(it, ctx)
            p = out[it["id"]]["p"] if it["mode"] == "hard" else 1.0
            if it["mode"] != "hard":
                continue
        if p is None:
            unknown.append(it["id"])
        else:
            joint *= p
            known += 1
    return {"rules": out, "joint": joint if known else None, "unknown": unknown}


# ====================================================================================== SR1 rule codes
RULES_PREFIX = "SR1:"
MAX_RULES_CODE = 20000


def rules_code(spec):
    """Requirement set -> "SR1:" + base64url(deflate(compact JSON {"r": rules, "k": key city states}))."""
    d = {"r": spec.get("rules") or []}
    if spec.get("key_city_states"):
        d["k"] = spec["key_city_states"]
    raw = json.dumps(d, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    return RULES_PREFIX + base64.urlsafe_b64encode(zlib.compress(raw, 9)).decode("ascii").rstrip("=")


def parse_rules_code(code, valid_city_states=None, valid_lists=None):
    """-> {"version": 2, "rules", "key_city_states"} validated exactly like a submitted form. Raises SpecError."""
    if not isinstance(code, str):
        raise SpecError("条件码应为文字")
    code = "".join(code.split())
    if len(code) > MAX_RULES_CODE:
        raise SpecError("条件码过长")
    m = re.match(r"^SR(\d+):([A-Za-z0-9_\-]+)$", code)
    if not m:
        raise SpecError("不是条件码（应以 SR1: 开头）")
    if m.group(1) != "1":
        raise SpecError("条件码版本 SR%s 不支持，请升级刷图器" % m.group(1))
    b = m.group(2)
    try:
        z = zlib.decompressobj()
        raw = z.decompress(base64.urlsafe_b64decode(b + "=" * (-len(b) % 4)), 200000)
        if z.unconsumed_tail:
            raise SpecError("条件码内容过大")
        d = json.loads(raw.decode("utf-8"))
    except (ValueError, zlib.error, UnicodeDecodeError):
        raise SpecError("条件码已损坏（无法解码）")
    if not isinstance(d, dict) or set(d) - {"r", "k"} or not isinstance(d.get("r"), list):
        raise SpecError("条件码内容错误")
    sp = build_spec({"version": 2, "rules": d["r"], "key_city_states": d.get("k") or []}, valid_city_states,
                    valid_lists)
    return {"version": 2, "rules": sp["rules"], "key_city_states": sp["key_city_states"]}
