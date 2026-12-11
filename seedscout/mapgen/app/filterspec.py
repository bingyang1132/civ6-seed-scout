"""Declarative description of the scout filter (mapgen/scout/filters.py) for the request form.

FIELDS drives the UI (the front end renders whatever /api/meta returns) and build_spec() turns the submitted
form into a filters.py spec. tests/test_filterspec.py checks that FIELDS covers exactly the `require` keys of
scout/filter_example.json and of filters.py's docstring, so a new filter there fails the tests until it is
described here.

Field kinds:  int  (number or empty = not checked)   tri (任意 / 是 / 否)   bool (checkbox)
              pick   (chips: list of keys from the /api/meta list named by "source"; empty = not checked; hidden in
                      the UI when that list is empty, e.g. no HID usage data in a non-HID database)
              counts ({key: minimum} for keys of the "source" list; empty / 0 = not checked)
needs_pick: the field only applies when the named pick field has a selection (like needs_keys for city states).
BUILTIN_PRESETS: read-only presets (partial filter forms) offered next to the user's presets.
"""

FRESH_RULE = ("第 1..N 环（不含出生格）中按游戏规则有淡水的陆地格：任一边有河，或本格/相邻格是湖（≤9 格的水域）"
              "或绿洲等提供淡水的地貌；水域、山脉、不可通行格不算")
MOUNTAIN_RULE = "第 1..N 环（不含出生格）中地形为山脉的格；自然奇观只有地形本身是山脉时才算"

FIELDS = [
    {"key": "key_cs_within", "kind": "int", "group": "城邦", "label": "关键城邦在 N 环内", "unit": "环",
     "min": 1, "max": 60, "default": None, "needs_keys": True,
     "help": "选了关键城邦时才生效：至少有“个数”个关键城邦的出生点在 N 环以内"},
    {"key": "key_cs_min_count", "kind": "int", "group": "城邦", "label": "关键城邦至少几个", "unit": "个",
     "min": 1, "max": 20, "default": 1, "needs_keys": True},
    {"key": "key_cs_land_reachable", "kind": "bool", "group": "城邦", "label": "关键城邦须陆路可达",
     "default": False, "needs_keys": True, "help": "只走陆地、不过山和冰，不算登船"},
    {"key": "foreign_continent_within", "kind": "int", "group": "地理", "label": "异大陆在 N 环内", "unit": "环",
     "min": 1, "max": 60, "default": None},
    {"key": "sea_within", "kind": "int", "group": "地理", "label": "海（浅海或深海，不含湖）在 N 环内", "unit": "环",
     "min": 0, "max": 60, "default": None},
    {"key": "ocean_within", "kind": "int", "group": "地理", "label": "深海在 N 环内", "unit": "环",
     "min": 0, "max": 60, "default": None},
    {"key": "coastal", "kind": "tri", "group": "出生格", "label": "沿海（紧邻海，不含湖）", "default": None},
    {"key": "river", "kind": "tri", "group": "出生格", "label": "河流（出生格有河边）", "default": None},
    {"key": "fresh_water", "kind": "tri", "group": "出生格", "label": "淡水", "default": None},
    {"key": "min_ring3_production", "kind": "int", "group": "产出", "label": "3 环内锤至少", "min": 0, "max": 500,
     "default": None, "help": "1–3 环 36 格之和，近似值（地形+地貌+可见资源）"},
    {"key": "min_ring3_food", "kind": "int", "group": "产出", "label": "3 环内粮至少", "min": 0, "max": 500,
     "default": None},
    {"key": "min_luxury_types_r9", "kind": "int", "group": "产出", "label": "9 环内奢侈品种类至少", "min": 0,
     "max": 50, "default": None},
    {"key": "min_goody_huts_r9", "kind": "int", "group": "产出", "label": "9 环内部落村庄至少", "min": 0, "max": 50,
     "default": None},
    {"key": "min_nearest_major", "kind": "int", "group": "邻居", "label": "最近的文明至少 N 环", "unit": "环",
     "min": 0, "max": 100, "default": None},
    {"key": "max_nearest_major", "kind": "int", "group": "邻居", "label": "最近的文明至多 N 环", "unit": "环",
     "min": 0, "max": 100, "default": None},
    {"key": "min_walk_region", "kind": "int", "group": "邻居", "label": "可步行区域至少 N 格", "min": 0,
     "max": 100000, "default": None},
    # plot counts in rings 1..N (the start plot itself not counted); >= and <= bounds
    {"key": "fresh_within", "kind": "int", "group": "地形", "label": "淡水格统计范围 N 环内", "unit": "环",
     "min": 1, "max": 12, "default": 5, "help": FRESH_RULE},
    {"key": "min_fresh_plots", "kind": "int", "group": "地形", "label": "淡水陆地格至少", "unit": "格", "min": 0,
     "max": 500, "default": None, "help": FRESH_RULE},
    {"key": "max_fresh_plots", "kind": "int", "group": "地形", "label": "淡水陆地格至多", "unit": "格", "min": 0,
     "max": 500, "default": None, "help": FRESH_RULE},
    {"key": "mountain_within", "kind": "int", "group": "地形", "label": "山脉格统计范围 N 环内", "unit": "环",
     "min": 1, "max": 12, "default": 5, "help": MOUNTAIN_RULE},
    {"key": "min_mountains", "kind": "int", "group": "地形", "label": "山脉格至少", "unit": "格", "min": 0, "max": 500,
     "default": None, "help": MOUNTAIN_RULE},
    {"key": "max_mountains", "kind": "int", "group": "地形", "label": "山脉格至多", "unit": "格", "min": 0, "max": 500,
     "default": None, "help": MOUNTAIN_RULE},
    # HID resource usages (资源用途 = 行业类别, scout/industry.py). Off while no category is chosen.
    {"key": "industry_categories", "kind": "pick", "source": "industry_categories", "group": "行业",
     "label": "行业类别（资源用途）", "default": None,
     "help": "和而不同每种资源有两种用途（建造、冶金……），行业与公司模式的行业类别就是这些用途。不选 = 不检查"},
    {"key": "industry_within", "kind": "int", "group": "行业", "label": "统计范围 N 环内", "unit": "环",
     "min": 0, "max": 12, "default": 7, "needs_pick": "industry_categories"},
    {"key": "industry_min_copies", "kind": "int", "group": "行业", "label": "同一种资源至少 M 个才算“可开行业”",
     "unit": "个", "min": 1, "max": 20, "default": 2, "needs_pick": "industry_categories",
     "help": "经验：同一种资源在 7 环内有 2 个就能开这种资源的行业；更多只是选址更自由"},
    {"key": "industry_min_types", "kind": "int", "group": "行业", "label": "可开行业的资源至少 K 种", "unit": "种",
     "min": 0, "max": 50, "default": 1, "needs_pick": "industry_categories",
     "help": "属于所选类别、且 N 环内同种至少 M 个的不同资源种类数（不同种类可以各开一个行业）"},
    {"key": "industry_min_each", "kind": "int", "group": "行业", "label": "每个所选类别都至少 k 种可开行业资源",
     "unit": "种", "min": 0, "max": 50, "default": None, "needs_pick": "industry_categories"},
    {"key": "industry_count_hidden", "kind": "bool", "group": "行业", "label": "计入开局看不见的资源（铁、铝等需科技揭示）",
     "default": True, "needs_pick": "industry_categories", "help": "默认计入：刷图就是为了提前知道"},
    # natural wonders (a multi-tile wonder counts once; distance = its nearest tile)
    {"key": "wonders_within", "kind": "int", "group": "奇观", "label": "自然奇观范围 N 环内", "unit": "环",
     "min": 0, "max": 60, "default": 10, "help": "下面两项共用这个范围"},
    {"key": "min_wonders", "kind": "int", "group": "奇观", "label": "范围内自然奇观至少 K 个", "unit": "个",
     "min": 0, "max": 20, "default": None, "help": "多格奇观算 1 个，距离按最近的一格"},
    {"key": "required_wonders", "kind": "pick", "source": "natural_wonders", "group": "奇观",
     "label": "指定自然奇观（全部须在范围内）", "default": None},
    # strategic resources, counted in plots
    {"key": "strategic_within", "kind": "int", "group": "战略", "label": "战略资源范围 N 环内", "unit": "环",
     "min": 0, "max": 12, "default": 9},
    {"key": "strategic_min", "kind": "counts", "source": "strategic_resources", "group": "战略",
     "label": "战略资源至少几格（按资源分别填）", "default": None,
     "help": "按资源格数计：每格的“数量”是游戏里逐回合累积的，这里不算。开局看不见的（铁要青铜器）也计入"},
]

SCORE_FIELDS = [
    {"key": "key_cs", "label": "关键城邦（越近越高）", "default": 30.0},
    {"key": "foreign_continent_r5", "label": "5 环内异大陆", "default": 20.0},
    {"key": "sea_r9", "label": "9 环内有海", "default": 10.0},
    {"key": "fresh_water", "label": "淡水", "default": 10.0},
    {"key": "ring3_production", "label": "3 环锤（每点）", "default": 1.0},
    {"key": "ring3_food", "label": "3 环粮（每点）", "default": 0.5},
    {"key": "luxury_types_r9", "label": "9 环奢侈种类（每种）", "default": 3.0},
    {"key": "goody_r9", "label": "9 环村庄（每个）", "default": 2.0},
    {"key": "industry_types", "label": "可开行业的资源（每种，选了行业类别时）", "default": 5.0},
    {"key": "wonders", "label": "范围内自然奇观（每个）", "default": 3.0},
    {"key": "fresh_plots", "label": "淡水陆地格（每格，范围同筛选，默认 5 环）", "default": 0.0},
    {"key": "mountains", "label": "山脉格（每格，范围同筛选，默认 5 环；可填负数）", "default": 0.0},
]

# read-only presets shown next to the user's own; "filter" is merged into the current form
BUILTIN_PRESETS = [
    {"name": "和而不同：建造/冶金 7环", "requires": "industry_categories",
     "note": "7 环内属于建造或冶金、且同种至少 2 个（可开行业）的资源至少 1 种；含开局看不见的资源",
     "filter": {"require": {"industry_categories": ["CONSTRUCTION", "METALLURGY"], "industry_within": 7,
                            "industry_min_copies": 2, "industry_min_types": 1, "industry_min_each": "",
                            "industry_count_hidden": True}}},
]

_BY_KEY = {f["key"]: f for f in FIELDS}


class SpecError(ValueError):
    pass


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
    out = []
    for x in v:
        x = x.strip()
        if x and x not in out:
            out.append(x)
    if not out:
        return None
    if valid is None:
        raise SpecError("%s：当前玩法数据库没有这类数据" % f["label"])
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
        if valid is None:
            raise SpecError("%s：当前玩法数据库没有这类数据" % f["label"])
        if k not in valid:
            raise SpecError("%s：未知资源 %s" % (f["label"], k))
        out[k] = x
    return out or None


def build_spec(form, valid_city_states=None, valid_lists=None):
    """form = {"require": {key: value}, "key_city_states": [CIVILIZATION_X...], "score": {key: weight}}
    -> filters.py spec. Unknown keys are rejected; empty values mean "not checked".
    valid_lists: {source name: set of valid keys} for pick / counts fields; a missing or None entry means the
    gameplay DB has no such data (then nothing may be chosen for that field)."""
    form = form or {}
    valid_lists = valid_lists or {}
    req_in = form.get("require") or {}
    if not isinstance(req_in, dict):
        raise SpecError("筛选条件格式错误")
    unknown = set(req_in) - set(_BY_KEY)
    if unknown:
        raise SpecError("未知筛选条件: %s" % ", ".join(sorted(unknown)))
    keys = form.get("key_city_states") or []
    if not isinstance(keys, list) or not all(isinstance(k, str) for k in keys):
        raise SpecError("关键城邦应为列表")
    keys = [k.strip() for k in keys if k.strip()]
    if valid_city_states is not None:
        bad = [k for k in keys if k not in valid_city_states]
        if bad:
            raise SpecError("未知城邦: %s" % ", ".join(bad))
    req = {}
    for f in FIELDS:
        v = req_in.get(f["key"], f["default"])
        if f["kind"] == "int":
            v = _int(v, f)
        elif f["kind"] == "tri":
            v = _tri(v, f)
        elif f["kind"] == "bool":
            v = bool(v) if v not in (None, "") else None
        elif f["kind"] == "pick":
            v = _pick(v, f, valid_lists.get(f["source"]))
        elif f["kind"] == "counts":
            v = _counts(v, f, valid_lists.get(f["source"]))
        if f.get("needs_keys") and not keys:
            v = None
        req[f["key"]] = v
    for f in FIELDS:
        if f.get("needs_pick") and not req.get(f["needs_pick"]):
            req[f["key"]] = None
    if keys and req["key_cs_within"] is None:
        req["key_cs_min_count"] = None
        req["key_cs_land_reachable"] = None
    if not req.get("min_wonders") and not req.get("required_wonders"):
        req["wonders_within"] = None
    if not req.get("strategic_min"):
        req["strategic_within"] = None
    for w, lo, hi in (("fresh_within", "min_fresh_plots", "max_fresh_plots"),
                      ("mountain_within", "min_mountains", "max_mountains")):
        if req[lo] is not None and req[hi] is not None and req[lo] > req[hi]:
            raise SpecError("%s 大于 %s" % (_BY_KEY[lo]["label"], _BY_KEY[hi]["label"]))
        if req[lo] is None and req[hi] is None:
            req[w] = None
    score = {}
    for s in SCORE_FIELDS:
        v = (form.get("score") or {}).get(s["key"], s["default"])
        try:
            score[s["key"]] = float(v if v not in (None, "") else s["default"])
        except (TypeError, ValueError):
            raise SpecError("权重 %s 应为数字" % s["label"])
    return {"key_city_states": keys, "require": req, "score": score}


def _d(v, default):
    return default if v is None else v


SPECIAL = ("industry_", "wonders_within", "min_wonders", "required_wonders", "strategic_", "fresh_within",
           "min_fresh_plots", "max_fresh_plots", "mountain_within", "min_mountains", "max_mountains")


def describe(spec, names=None, list_names=None):
    """Short Chinese summary of the active requirements (for run lists). list_names: {source: {key: zh}}."""
    out = []
    req = spec.get("require") or {}
    ln = list_names or {}
    for f in FIELDS:
        v = req.get(f["key"])
        if f["key"].startswith(SPECIAL):
            continue
        if v is None or (f["kind"] == "bool" and not v):
            continue
        if f["kind"] == "tri" or f["kind"] == "bool":
            out.append("%s=%s" % (f["label"].split("（")[0], "是" if v else "否"))
        elif " N " in f["label"]:
            out.append(f["label"].replace(" N ", " %s " % v))
        else:
            out.append("%s %s" % (f["label"], v))
    cats = req.get("industry_categories") or []
    if cats:
        cn = ln.get("industry_categories") or {}
        t = "行业 %s：%s 环内同种≥%s 个的资源≥%s 种" % ("/".join(cn.get(c, c) for c in cats), _d(req.get("industry_within"), 7),
                                              _d(req.get("industry_min_copies"), 2), _d(req.get("industry_min_types"), 0))
        if req.get("industry_min_each"):
            t += "，每类≥%d 种" % req["industry_min_each"]
        if req.get("industry_count_hidden") is False:
            t += "（不含隐藏资源）"
        out.append(t)
    nw = _d(req.get("wonders_within"), 10)
    if req.get("min_wonders"):
        out.append("%s 环内自然奇观≥%d" % (nw, req["min_wonders"]))
    if req.get("required_wonders"):
        wn = ln.get("natural_wonders") or {}
        out.append("%s 环内有%s" % (nw, "、".join(wn.get(w, w) for w in req["required_wonders"])))
    if req.get("strategic_min"):
        sn = ln.get("strategic_resources") or {}
        out.append("%s 环内%s" % (_d(req.get("strategic_within"), 9),
                                 "、".join("%s≥%d格" % (sn.get(k, k), n) for k, n in req["strategic_min"].items())))
    for w, lo, hi, zh in (("fresh_within", "min_fresh_plots", "max_fresh_plots", "淡水陆地格"),
                          ("mountain_within", "min_mountains", "max_mountains", "山脉格")):
        b = [x for x in (("≥%s" % req[lo]) if req.get(lo) is not None else "",
                         ("≤%s" % req[hi]) if req.get(hi) is not None else "") if x]
        if b:
            out.append("%s 环内%s%s" % (_d(req.get(w), 5), zh, "且".join(b)))
    keys = spec.get("key_city_states") or []
    if keys:
        out.insert(0, "关键城邦：" + "、".join((names or {}).get(k, k) for k in keys))
    return "；".join(out) or "无条件（全部通过）"
