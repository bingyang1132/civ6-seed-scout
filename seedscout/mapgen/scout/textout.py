"""Compact Chinese text rendering of an analysis (analyze.analyze output)."""
from hexgeo import DIR_ZH, Grid

TERR_CH = {"TERRAIN_GRASS": "草", "TERRAIN_PLAINS": "平", "TERRAIN_DESERT": "漠", "TERRAIN_TUNDRA": "苔",
           "TERRAIN_SNOW": "雪", "TERRAIN_COAST": "海", "TERRAIN_OCEAN": "洋"}
FEAT_CH = {"FEATURE_FOREST": "林", "FEATURE_JUNGLE": "雨", "FEATURE_MARSH": "沼", "FEATURE_HD_SWAMP": "沼",
           "FEATURE_FLOODPLAINS": "泛", "FEATURE_FLOODPLAINS_GRASSLAND": "泛", "FEATURE_FLOODPLAINS_PLAINS": "泛",
           "FEATURE_OASIS": "洲", "FEATURE_REEF": "礁", "FEATURE_ICE": "冰", "FEATURE_VOLCANO": "火",
           "FEATURE_VOLCANIC_SOIL": "灰", "FEATURE_GEOTHERMAL_FISSURE": "热", "FEATURE_SUK_KELP": "藻",
           "FEATURE_BURNT_FOREST": "烬", "FEATURE_BURNT_JUNGLE": "烬"}


def _d(v):
    return "无" if v is None else str(v)


def yn(b):
    return "是" if b else "否"


def summary_lines(a):
    m, s, w, c = a["map"], a["start"], a["water"], a["continents"]
    L = []
    L.append("地图: %s  尺寸 %s (%dx%d)  地图种子 %s  游戏种子 %s" % (m["script"], m["map_size_zh"], m["W"], m["H"],
                                                         m["map_seed"], m["game_seed"]))
    L.append("玩家 %d: %s (%s)  出生点 (%d,%d)  %s%s%s  大陆 %s" % (
        s["player"], s["civ_zh"], s["leader_zh"], s["x"], s["y"], s["terrain_zh"],
        ("/" + s["feature_zh"]) if s.get("feature_zh") else "", ("/" + s["resource_zh"]) if s.get("resource_zh") else "",
        c["start_zh"] or "无"))
    L.append("沿海 %s  湖边 %s  河流 %s  淡水 %s  | 最近: 浅海 %s  深海 %s  湖 %s  河 %s" % (
        yn(w["coastal"]), yn(w["lakeside"]), yn(w["river"]), yn(w["fresh_water"]), _d(w["nearest_sea"]),
        _d(w["nearest_ocean"]), _d(w["nearest_lake"]), _d(w["nearest_river"])))
    nf = c["nearest_foreign"]
    L.append("最近异大陆陆地: %s" % ("无" if not nf else "%d 环 (%s, %d,%d)" % (nf["dist"], nf["continent_zh"], nf["x"], nf["y"])))
    L.append("陆块 %d 格，可步行区域 %d 格" % (s["landmass_size"], s["walk_region_size"]))
    for k in ("r1", "r2", "r3"):
        r = a["rings"].get(k)
        if r:
            L.append("%s 环内(%d格): 粮%d 锤%d 金%d 科%d 文%d 信%d | 丘%d 山%d 林%d 雨%d 泛%d 水%d 奢%d 加成%d 战略%d(隐%d)" % (
                k[1:], r["plots"], r["food"], r["production"], r["gold"], r["science"], r["culture"], r["faith"],
                r["hills"], r["mountains"], r["woods"], r["rainforest"], r["floodplains"], r["water"], r["luxury"],
                r["bonus"], r["strategic"], r["hidden_resources"]))
    return L


def player_lines(rows, cs=True):
    L = []
    for r in rows:
        if r.get("plot", -1) < 0:
            L.append("  %-10s 无出生点" % r["civ_zh"])
            continue
        reach = "陆路可达" if r["land_reachable"] else ("同陆块(山阻隔)" if r["same_landmass"] else "隔海")
        extra = ("[%s]" % r.get("category_zh", "")) if cs else ("(%s)" % r["leader_zh"])
        L.append("  %s%3d 环  %s%s  %s  %s (%d,%d)" % ("★" if r.get("key") else " ", r["dist"], r["civ_zh"], extra,
                                                    reach, "同大陆" if r["same_continent"] else (r["continent_zh"] or "-"),
                                                    r["x"], r["y"]))
    return L


def ring_grid_lines(a, radius=9):
    """Hex picture of the preview: 2 characters per plot, odd rows indented (north up)."""
    prev = {(p["dq"], p["dr"]): p for p in a["preview"]}
    L = ["图例: 每格一字 = 资源；没有资源时是地貌或地形。◎ 玩家出生  Ｍ 文明  Ｃ 城邦  ＊ 村庄  Ｗ 奇观  ▲ 山（河流见上面的预览图）"]
    for dr in range(radius, -radius - 1, -1):
        # rows: axial r = dr; x offset in half-cells: dq + dr/2
        cells = {}
        for dq in range(-radius - abs(dr), radius + abs(dr) + 1):
            p = prev.get((dq, dr))
            if p is None:
                continue
            col = 2 * dq + dr + 2 * radius  # half-hex units
            cells[col] = _cell2(p)
        if not cells:
            continue
        line, pos = "", 0
        for col in sorted(cells):
            line += " " * (col - pos) + cells[col]
            pos = col + 2
        L.append(line.rstrip())
    return L


def _cell2(p):
    if p["dist"] == 0:
        return "◎"
    st = p.get("start")
    if st:
        return "Ｍ" if st["major"] else "Ｃ"
    if p.get("goody"):
        return "＊"
    if p.get("natural_wonder"):
        return "Ｗ"
    if p.get("mountain"):
        return "▲"
    t = p["terrain"].replace("_HILLS", "")
    if p.get("resource_zh") and not p.get("hidden"):
        return p["resource_zh"][0]
    f = p.get("feature")
    if f and f in FEAT_CH:
        return FEAT_CH[f]
    ch = TERR_CH.get(t, "?")
    if p.get("water") == "lake":
        ch = "湖"
    if p.get("hills"):
        ch = "丘"
    return ch


def _sides(dirs):
    return "、".join(DIR_ZH[d] for d in dirs or [])


def plot_table_lines(a, max_dist=9):
    L = ["环 dq,dr  (x,y)    地形          地貌            资源                河流在哪几边            悬崖在哪几边    大陆        其他"]
    for p in a["preview"]:
        if p["dist"] > max_dist:
            continue
        res = ""
        if p.get("resource_zh"):
            res = p["resource_zh"] + ("x%d" % p["resource_count"] if p.get("resource_count") else "")
            if p.get("hidden"):
                res += "(隐:" + p.get("reveal_zh", "") + ")"
        other = []
        if p.get("goody"):
            other.append("村庄")
        if p.get("start"):
            other.append(("文明:" if p["start"]["major"] else "城邦:") + p["start"]["name_zh"])
        if p.get("natural_wonder"):
            other.append("奇观")
        if p.get("water"):
            other.append({"lake": "湖", "sea": "浅海", "ocean": "深海"}[p["water"]])
        y = p.get("yields") or {}
        other.append("".join("%s%d" % (k, v) for k, v in (("粮", y.get("food", 0)), ("锤", y.get("production", 0)),
                                                          ("金", y.get("gold", 0))) if v))
        L.append("%d %3d,%-3d (%d,%d)  %s  %s  %s  %s  %s  %s  %s" % (
            p["dist"], p["dq"], p["dr"], p["x"], p["y"], _pad(p["terrain_zh"], 12), _pad(p.get("feature_zh", ""), 14),
            _pad(res, 18), _pad(_sides(p.get("river")), 22), _pad(_sides(p.get("cliff")), 14),
            _pad(p.get("continent_zh", ""), 10), " ".join(o for o in other if o)))
    return L


def _pad(s, n):
    w = sum(2 if ord(ch) > 0x2E80 else 1 for ch in s)
    return s + " " * max(0, n - w)


def full_text(a, table=True):
    L = summary_lines(a)
    L.append("")
    L.append("城邦 (按距离；★=关键城邦 %s):" % (",".join(a["key_city_states"]) or "未设"))
    L += player_lines(a["city_states"], cs=True)
    if a["absent_keys"]:
        L.append("  本局没有的关键城邦: " + ", ".join(a["absent_keys"]))
    L.append("文明 (按距离):")
    L += player_lines(a["majors"], cs=False)
    L.append("")
    lx = a.get("luxuries_within_9") or []
    L.append("9 环内奢侈: " + ("、".join("%s×%d(%d环%s)" % (e["zh"], e["count"], e["min_dist"],
                                                          ",隐" if e["hidden"] else "") for e in lx) or "无"))
    sx = a.get("strategics_within_9") or []
    L.append("9 环内战略: " + ("、".join("%s×%d(%d环,%s揭示)" % (e["zh"], e["count"], e["min_dist"], e["reveal_zh"])
                                        for e in sx) or "无"))
    nw = [e for e in a["natural_wonders"] if e["dist"] <= 15]
    L.append("15 环内自然奇观: " + ("、".join("%s(%d环)" % (e["zh"], e["dist"]) for e in nw) or "无"))
    gh = [e for e in a["goody_huts"] if e["dist"] <= 9]
    L.append("9 环内村庄: %d 个 (距离 %s)" % (len(gh), ",".join(str(e["dist"]) for e in gh)))
    L += industry_lines(a)
    L.append("")
    L += ring_grid_lines(a)
    if table:
        L.append("")
        L += plot_table_lines(a)
    return "\n".join(L) + "\n"


def industry_lines(a, chosen=(), within=7, copies=2):
    """和而不同行业资源 per usage: each type with its copies within `within` rings; ✔ = >= `copies` (can open an
    industry). chosen usages first, marked ★."""
    ind = a.get("industry") or {}
    if not ind.get("available"):
        return []
    cats = ind.get("categories") or []
    chosen = list(chosen or [])
    cats = sorted(cats, key=lambda c: (c["key"] not in chosen, chosen.index(c["key"]) if c["key"] in chosen else 0))
    L = ["行业资源 (%d 环内个数，✔ = 同种≥%d 可开行业，含隐藏资源；一种资源通常有两种用途):" % (within, copies)]
    for c in cats:
        parts, q = [], 0
        for e in c["resources"]:
            n = sum(1 for d in e["dists"] if d <= within)
            if not n:
                continue
            q += n >= copies
            parts.append("%s%s%d(%d环%s)" % ("✔" if n >= copies else "", e["zh"], n, e["min_dist"],
                                            (",隐:" + e["reveal_zh"]) if e.get("hidden") else ""))
        if parts:
            L.append("  %s%s 可开%d: %s" % ("★" if c["key"] in chosen else " ", c["zh"], q, "、".join(parts)))
    return L
