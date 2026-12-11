"""Filter spec + batch screening of many maps.

Spec (JSON; every key optional, null/absent = not checked; see filter_example.json):
{
  "player": 0,                         human player id
  "key_city_states": ["CIVILIZATION_CSE_HAVANA", "阿卡德"],
  "require": {
    "key_cs_within": 15,               >= key_cs_min_count key city-states within N rings
    "key_cs_min_count": 1,
    "key_cs_land_reachable": true,     ... counting only those reachable by land
    "foreign_continent_within": 5,     nearest land plot of another continent type <= N
    "sea_within": 9,                   nearest sea-or-ocean (salt water, not lake) <= N
    "ocean_within": null,              nearest TERRAIN_OCEAN <= N
    "coastal": null,                   true/false: start plot next to salt water
    "river": null, "fresh_water": true,
    "min_ring3_production": 0, "min_ring3_food": 0,     sums over rings 1..3 (36 plots), visible resources only
    "min_nearest_major": 0, "max_nearest_major": null,  distance to the nearest other civ
    "min_luxury_types_r9": 0, "min_goody_huts_r9": 0,
    "min_walk_region": 0,              plots in the start's land-reachable region
    "industry_categories": ["CONSTRUCTION", "METALLURGY"],   HID resource usages (行业 categories, industry.py);
                                       empty/null = the industry_* conditions below are not checked
    "industry_within": 7,              rings counted (<= analyze.INDUSTRY_RADIUS)
    "industry_min_copies": 2,          a resource TYPE "qualifies" (can open an industry) with >= M plots within N
    "industry_min_types": 1,           >= K qualifying types having at least one chosen usage
    "industry_min_each": null,         for EACH chosen usage >= k qualifying types
    "industry_count_hidden": true,     count resources not visible at start (need a tech/civic); default true
    "wonders_within": 10,              range for the two natural-wonder conditions (nearest tile; one per wonder)
    "min_wonders": null,               >= K natural wonders within that range
    "required_wonders": null,          [FEATURE_X ...] all of them within that range
    "strategic_within": 9,             range for strategic_min (<= analyze.INDUSTRY_RADIUS)
    "strategic_min": null,             {"RESOURCE_HORSES": 2, "RESOURCE_IRON": 1}: plots (not amounts), hidden included
    "fresh_within": 5,                 rings 1..N for the fresh-water plot count (<= analyze.INDUSTRY_RADIUS)
    "min_fresh_plots": null, "max_fresh_plots": null,    land plots with fresh water (analyze.plot_counts rule)
    "mountain_within": 5,              rings 1..N for the mountain plot count
    "min_mountains": null, "max_mountains": null         plots with mountain terrain
  },
  "score": {weights, see DEFAULT_SCORE}
}
"""
import csv
import json
import os
import traceback

import analyze as A
import industry
import mapsource

DEFAULT_SCORE = {"key_cs": 30.0, "foreign_continent_r5": 20.0, "sea_r9": 10.0, "fresh_water": 10.0,
                 "ring3_production": 1.0, "ring3_food": 0.5, "luxury_types_r9": 3.0, "goody_r9": 2.0,
                 "industry_types": 5.0, "wonders": 3.0, "fresh_plots": 0.0, "mountains": 0.0}
DEFAULT_COUNT_WITHIN = 5
DEFAULT_INDUSTRY_WITHIN = 7
DEFAULT_MIN_COPIES = 2
DEFAULT_WONDERS_WITHIN = 10
DEFAULT_STRATEGIC_WITHIN = 9


def load_spec(path):
    if not path:
        return {"require": {}, "score": dict(DEFAULT_SCORE)}
    with open(path, encoding="utf-8") as f:
        spec = json.load(f)
    spec.setdefault("require", {})
    sc = dict(DEFAULT_SCORE)
    sc.update(spec.get("score") or {})
    spec["score"] = sc
    return spec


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
    """Qualifying resource types of the chosen HID usages (None when no usage is chosen).
    A type qualifies when it has >= industry_min_copies plots within industry_within rings (an industry can be
    opened on it). -> {"available", "within", "copies", "hidden", "q": qualifying types,
    "types": {resource: plots within N} (all types of the chosen usages present within N),
    "cats": {usage: qualifying types of that usage}}"""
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


def check(m, spec):
    """-> list of failed requirement descriptions (empty = pass)."""
    req = spec.get("require") or {}
    fails = []

    def le(v, lim):
        return v is not None and v <= lim

    if req.get("key_cs_within") is not None:
        need = int(req.get("key_cs_min_count") or 1)
        if len(m["key_cs_in_range"]) < need:
            fails.append("关键城邦<=%d环 不足%d个" % (req["key_cs_within"], need))
    if req.get("foreign_continent_within") is not None and not le(m["foreign"], req["foreign_continent_within"]):
        fails.append("异大陆>%d" % req["foreign_continent_within"])
    if req.get("sea_within") is not None and not le(m["sea"], req["sea_within"]):
        fails.append("海>%d" % req["sea_within"])
    if req.get("ocean_within") is not None and not le(m["ocean"], req["ocean_within"]):
        fails.append("深海>%d" % req["ocean_within"])
    for k, zh in (("coastal", "沿海"), ("river", "河流"), ("fresh_water", "淡水")):
        if req.get(k) is not None and bool(m[k]) != bool(req[k]):
            fails.append("%s≠%s" % (zh, "是" if req[k] else "否"))
    if (req.get("min_ring3_production") or 0) > m["r3_prod"]:
        fails.append("3环锤<%s" % req["min_ring3_production"])
    if (req.get("min_ring3_food") or 0) > m["r3_food"]:
        fails.append("3环粮<%s" % req["min_ring3_food"])
    nm = m["nearest_major"]
    if req.get("min_nearest_major") and nm is not None and nm < req["min_nearest_major"]:
        fails.append("最近文明<%s" % req["min_nearest_major"])
    if req.get("max_nearest_major") is not None and (nm is None or nm > req["max_nearest_major"]):
        fails.append("最近文明>%s" % req["max_nearest_major"])
    if (req.get("min_luxury_types_r9") or 0) > m["lux_types_r9"]:
        fails.append("9环奢侈种类<%s" % req["min_luxury_types_r9"])
    if (req.get("min_goody_huts_r9") or 0) > m["goody_r9"]:
        fails.append("9环村庄<%s" % req["min_goody_huts_r9"])
    if (req.get("min_walk_region") or 0) > m["walk_region"]:
        fails.append("可步行区域<%s" % req["min_walk_region"])
    for lo, hi, k, n, zh in (("min_fresh_plots", "max_fresh_plots", "fresh", "fresh_n", "淡水格"),
                             ("min_mountains", "max_mountains", "mtn", "mtn_n", "山")):
        if k not in m:
            continue
        if req.get(lo) is not None and m[k] < req[lo]:
            fails.append("%d环%s<%s" % (m[n], zh, req[lo]))
        if req.get(hi) is not None and m[k] > req[hi]:
            fails.append("%d环%s>%s" % (m[n], zh, req[hi]))
    ind = m.get("ind")
    if ind is not None:
        if not ind["available"]:
            fails.append("数据库没有和而不同资源用途数据")
        else:
            w, cp = ind["within"], ind["copies"]
            if (req.get("industry_min_types") or 0) > ind["q"]:
                fails.append("%d环可开行业资源<%s种(同种≥%d)" % (w, req["industry_min_types"], cp))
            k = req.get("industry_min_each") or 0
            short = [c for c, q in ind["cats"].items() if q < k]
            if k and short:
                fails.append("%d环%s可开行业资源不足%d种" % (w, "/".join(industry.USAGE_ZH.get(c, c) for c in short), k))
    nw = m.get("nw")
    if nw is not None:
        if (req.get("min_wonders") or 0) > nw["n"]:
            fails.append("%d环自然奇观<%s" % (nw["within"], req["min_wonders"]))
        have = {f for f, _ in nw["list"]}
        miss = [f for f in (req.get("required_wonders") or []) if f not in have]
        if miss:
            fails.append("%d环内没有%s" % (nw["within"], "、".join(A.Names.get().zh(f) for f in miss)))
    st = m.get("strat")
    if st is not None:
        short = [k for k, n in (req.get("strategic_min") or {}).items() if st["counts"].get(k, 0) < n]
        if short:
            fails.append("%d环%s" % (st["within"], "、".join("%s<%d" % (A.Names.get().zh(k), req["strategic_min"][k])
                                                           for k in short)))
    return fails


def score(m, spec):
    w = spec.get("score") or DEFAULT_SCORE
    req = spec.get("require") or {}
    lim = float(req.get("key_cs_within") or 20)
    s = 0.0
    for d in m["key_cs_in_range"]:
        s += w.get("key_cs", 0) * max(0.0, (lim + 1 - d) / (lim + 1))
    if m["foreign"] is not None and m["foreign"] <= 5:
        s += w.get("foreign_continent_r5", 0)
    if m["sea"] is not None and m["sea"] <= 9:
        s += w.get("sea_r9", 0)
    if m["fresh_water"]:
        s += w.get("fresh_water", 0)
    s += w.get("ring3_production", 0) * m["r3_prod"] + w.get("ring3_food", 0) * m["r3_food"]
    s += w.get("luxury_types_r9", 0) * m["lux_types_r9"] + w.get("goody_r9", 0) * m["goody_r9"]
    if m.get("ind"):
        s += w.get("industry_types", 0) * m["ind"]["q"]
    s += w.get("fresh_plots", 0) * m.get("fresh", 0) + w.get("mountains", 0) * m.get("mtn", 0)
    if (req.get("min_wonders") or req.get("required_wonders")) and m.get("nw"):
        s += w.get("wonders", 0) * m["nw"]["n"]
    return round(s, 1)


def evaluate(a, spec):
    m = metrics(a, spec)
    f = check(m, spec)
    return {"metrics": m, "fails": f, "pass": not f, "score": score(m, spec)}


def screen(paths, player, keys, spec, reports_dir=None, verbose=True):
    rows = []
    for k, p in enumerate(paths):
        try:
            md = mapsource.load(p)
            ctx = A.Context(md)
            a = A.analyze(ctx, player, keys)
            ev = evaluate(a, spec)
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
