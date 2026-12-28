"""PNG renderings: 9-ring hex preview around a start, and a whole-map thumbnail (Pillow).

Pointy-top hexes, north up. Axial (dq, dr) relative to the start -> pixel
    px = s*sqrt3*(dq + dr/2),  py = -1.5*s*dr
Corners in screen coordinates (y down) at angles 60k-30 deg; the edge towards direction d
(0 NE,1 E,2 SE,3 SW,4 W,5 NW) joins the corners at 270+60d and 330+60d degrees.
"""
import math
import os

from PIL import Image, ImageDraw, ImageFont

SQ3 = math.sqrt(3.0)
FONT_PATHS = [r"C:\Windows\Fonts\msyh.ttc", r"C:\Windows\Fonts\simhei.ttf", r"C:\Windows\Fonts\simsun.ttc"]
FONT_BOLD = [r"C:\Windows\Fonts\msyhbd.ttc"] + FONT_PATHS

TERRAIN_COL = {"TERRAIN_GRASS": (104, 166, 64), "TERRAIN_PLAINS": (196, 186, 96), "TERRAIN_DESERT": (236, 214, 152),
               "TERRAIN_TUNDRA": (156, 146, 124), "TERRAIN_SNOW": (236, 238, 244), "TERRAIN_COAST": (96, 156, 214),
               "TERRAIN_OCEAN": (38, 72, 150)}
LAKE_COL = (128, 196, 238)
MOUNTAIN_COL = (112, 104, 98)
FEATURE_TINT = {"FEATURE_FOREST": ((30, 100, 30), 0.35), "FEATURE_JUNGLE": ((10, 120, 80), 0.45),
                "FEATURE_MARSH": ((60, 120, 120), 0.35), "FEATURE_HD_SWAMP": ((60, 120, 120), 0.35),
                "FEATURE_FLOODPLAINS": ((200, 170, 60), 0.25), "FEATURE_FLOODPLAINS_GRASSLAND": ((200, 170, 60), 0.25),
                "FEATURE_FLOODPLAINS_PLAINS": ((200, 170, 60), 0.25), "FEATURE_ICE": ((240, 248, 255), 0.75),
                "FEATURE_OASIS": ((60, 190, 200), 0.3), "FEATURE_REEF": ((220, 120, 160), 0.25),
                "FEATURE_VOLCANO": ((150, 30, 20), 0.5), "FEATURE_VOLCANIC_SOIL": ((60, 40, 40), 0.3)}
FEAT_SHORT = {"FEATURE_FOREST": "森林", "FEATURE_JUNGLE": "雨林", "FEATURE_MARSH": "沼泽", "FEATURE_HD_SWAMP": "木沼",
              "FEATURE_FLOODPLAINS": "泛滥", "FEATURE_FLOODPLAINS_GRASSLAND": "泛滥", "FEATURE_FLOODPLAINS_PLAINS": "泛滥",
              "FEATURE_OASIS": "绿洲", "FEATURE_REEF": "礁石", "FEATURE_ICE": "冰", "FEATURE_GEOTHERMAL_FISSURE": "地热",
              "FEATURE_VOLCANO": "火山", "FEATURE_VOLCANIC_SOIL": "火山土", "FEATURE_SUK_KELP": "海藻",
              "FEATURE_BURNING_FOREST": "燃烧", "FEATURE_BURNT_FOREST": "烧毁", "FEATURE_BURNING_JUNGLE": "燃烧",
              "FEATURE_BURNT_JUNGLE": "烧毁"}
RES_COL = {"luxury": (128, 0, 160), "strategic": (190, 20, 20), "bonus": (110, 60, 10), "artifact": (60, 60, 60)}
RIVER_COL = (70, 170, 255)          # water
RIVER_BANK = (8, 40, 120)           # outline
CLIFF_COL = (120, 40, 0)
RING_STYLE = {3: ((255, 0, 200), 3), 5: ((255, 140, 0), 3), 9: ((20, 20, 20), 3)}
CONT_COL = (255, 255, 255)


def _font(size, bold=False):
    for p in (FONT_BOLD if bold else FONT_PATHS):
        if os.path.isfile(p):
            try:
                return ImageFont.truetype(p, size)
            except OSError:
                pass
    return ImageFont.load_default()


def _mix(a, b, t):
    return tuple(int(a[k] * (1 - t) + b[k] * t) for k in range(3))


def _lum(c):
    return 0.299 * c[0] + 0.587 * c[1] + 0.114 * c[2]


def plot_colour(ctx, i):
    md = ctx.md
    t = md.terrain[i] or ""
    if ctx.mountain[i]:
        col = MOUNTAIN_COL if "SNOW" not in t else (200, 200, 210)
    elif ctx.wclass[i] == "lake":
        col = LAKE_COL
    else:
        base = t.replace("_HILLS", "").replace("_MOUNTAIN", "")
        col = TERRAIN_COL.get(base, (255, 0, 255))
        if ctx.hills[i]:
            col = _mix(col, (70, 50, 20), 0.28)
    f = md.feature[i]
    if f in FEATURE_TINT:
        tc, a = FEATURE_TINT[f]
        col = _mix(col, tc, a)
    if f and ctx.rules.is_natural_wonder(f):
        col = _mix(col, (200, 120, 255), 0.45)
    return col


def _corners(cx, cy, s):
    return [(cx + s * math.cos(math.radians(60 * k - 30)), cy + s * math.sin(math.radians(60 * k - 30)))
            for k in range(6)]


def _edge(cx, cy, s, d):
    a1, a2 = math.radians(270 + 60 * d), math.radians(330 + 60 * d)
    return (cx + s * math.cos(a1), cy + s * math.sin(a1)), (cx + s * math.cos(a2), cy + s * math.sin(a2))


def _river_paths(ctx, pos, ox, oy, s):
    """Rivers of the plots in `pos` as smooth pixel paths. A river runs along hex edges; each path goes from the middle
    of one edge to the middle of the next, bending at the corner between them, so the edges join into one winding line
    (three at a fork). At a source or mouth the path ends at the corner."""
    at = {}                     # corner (rounded pixel) -> [(corner, middle of the edge)]
    for i, (px, py) in pos.items():
        for d in ctx.river_edges(i):
            j = ctx.g.adj[i][d]
            if j in pos and j < i:
                continue        # the same edge, already added from the other plot
            p1, p2 = _edge(px + ox, py + oy, s, d)
            mid = ((p1[0] + p2[0]) / 2, (p1[1] + p2[1]) / 2)
            for c in (p1, p2):
                at.setdefault((round(c[0]), round(c[1])), []).append((c, mid))
    out = []
    for es in _merge_corners(at):
        c = es[0][0]
        if len(es) == 1:
            out.append([es[0][1], c])
        for a in range(len(es)):
            for b in range(a + 1, len(es)):
                m1, m2 = es[a][1], es[b][1]
                out.append([tuple((1 - t) ** 2 * m1[k] + 2 * t * (1 - t) * c[k] + t * t * m2[k] for k in (0, 1))
                            for t in [n / 8.0 for n in range(9)]])
    return out


def _merge_corners(at):
    """Corner groups; corners whose rounded pixels differ by one (float noise) are the same corner."""
    done = set()
    for (x, y) in sorted(at):
        if (x, y) in done:
            continue
        es = []
        for k in ((x + a, y + b) for a in (0, 1) for b in (-1, 0, 1)):
            if k in at and k not in done:
                done.add(k)
                es += at[k]
        yield es


def _draw_rivers(img, paths, width, bank):
    """Anti-aliased: drawn four times larger on masks, then scaled down. Outline first, so joints stay clean."""
    if not paths:
        return
    k = 4
    x0 = max(0, int(min(p[0] for q in paths for p in q)) - width)
    y0 = max(0, int(min(p[1] for q in paths for p in q)) - width)
    x1 = min(img.width, int(max(p[0] for q in paths for p in q)) + width + 1)
    y1 = min(img.height, int(max(p[1] for q in paths for p in q)) + width + 1)
    for w, col in ((width + 2 * bank, RIVER_BANK), (width, RIVER_COL)):
        mask = Image.new("L", ((x1 - x0) * k, (y1 - y0) * k), 0)
        md = ImageDraw.Draw(mask)
        r = w * k / 2.0
        for q in paths:
            pts = [((x - x0) * k, (y - y0) * k) for x, y in q]
            md.line(pts, fill=255, width=int(w * k), joint="curve")
            for x, y in (pts[0], pts[-1]):
                md.ellipse([x - r, y - r, x + r, y + r], fill=255)
        img.paste(col, (x0, y0), mask.resize((x1 - x0, y1 - y0), Image.LANCZOS))


def _dashed(dr, p1, p2, fill, width, dash=5, gap=4):
    L = math.hypot(p2[0] - p1[0], p2[1] - p1[1])
    if L == 0:
        return
    ux, uy = (p2[0] - p1[0]) / L, (p2[1] - p1[1]) / L
    t = 0.0
    while t < L:
        e = min(L, t + dash)
        dr.line([(p1[0] + ux * t, p1[1] + uy * t), (p1[0] + ux * e, p1[1] + uy * e)], fill=fill, width=width)
        t = e + gap


def _text_c(dr, xy, s, font, fill, stroke=None):
    kw = {}
    if stroke:
        kw = {"stroke_width": 2, "stroke_fill": stroke}
    dr.text(xy, s, font=font, fill=fill, anchor="mm", **kw)


def _short(s, n):
    return s if len(s) <= n else s[:n]


def render_rings(ctx, a, path, radius=9, s=34):
    md, g = ctx.md, ctx.g
    c = a["start"]["plot"]
    plots = {p["plot"]: p for p in a["preview"] if p["dist"] <= radius}
    pos = {}
    for p in plots.values():
        dq, dr_ = p["dq"], p["dr"]
        pos[p["plot"]] = (s * SQ3 * (dq + dr_ / 2.0), -1.5 * s * dr_)
    xs = [v[0] for v in pos.values()]
    ys = [v[1] for v in pos.values()]
    margin = s + 8
    legend_w = 330
    title_h = 64
    W = int(max(xs) - min(xs) + 2 * margin) + legend_w
    H = int(max(ys) - min(ys) + 2 * margin) + title_h
    ox, oy = margin - min(xs), margin - min(ys) + title_h
    img = Image.new("RGB", (W, H), (250, 250, 246))
    dr = ImageDraw.Draw(img)
    f_small, f_res, f_mid, f_big = _font(11), _font(13, True), _font(14, True), _font(20, True)
    f_tiny = _font(10)
    # 1. hex fills
    for i, (px, py) in pos.items():
        cx, cy = px + ox, py + oy
        dr.polygon(_corners(cx, cy, s), fill=plot_colour(ctx, i), outline=(90, 90, 90))
    # 2. continent boundaries (between land plots of different continent types)
    for i, (px, py) in pos.items():
        if ctx.water[i]:
            continue
        for d in range(6):
            j = g.adj[i][d]
            if j == -1 or j not in pos or j < i or ctx.water[j]:
                continue
            if md.continent[i] != md.continent[j]:
                p1, p2 = _edge(px + ox, py + oy, s, d)
                dr.line([p1, p2], fill=(0, 0, 0), width=5)
                _dashed(dr, p1, p2, CONT_COL, 3, dash=4, gap=3)
    # 3. ring outlines
    dist = {i: plots[i]["dist"] for i in pos}
    for rr, (col, wd) in RING_STYLE.items():
        if rr > radius:
            continue
        for i, (px, py) in pos.items():
            if dist[i] != rr:
                continue
            for d in range(6):
                j = g.adj[i][d]
                if j == -1 or g.distance(c, j) > rr:
                    p1, p2 = _edge(px + ox, py + oy, s, d)
                    dr.line([p1, p2], fill=col, width=wd)
    # 4. cliffs and rivers (rivers last = on top)
    for i, (px, py) in pos.items():
        for d in ctx.cliff_edges(i):
            p1, p2 = _edge(px + ox, py + oy, s - 2, d)
            _dashed(dr, p1, p2, CLIFF_COL, 4, dash=3, gap=2)
    _draw_rivers(img, _river_paths(ctx, pos, ox, oy, s), 6, 1.5)
    # 5. labels
    labels = []
    for i, (px, py) in pos.items():
        p = plots[i]
        cx, cy = px + ox, py + oy
        bg = plot_colour(ctx, i)
        ink = (0, 0, 0) if _lum(bg) > 120 else (255, 255, 255)
        top = []
        if p.get("mountain"):
            top.append("山")
        elif p.get("hills"):
            top.append("丘")
        if p.get("feature_zh") and not p.get("natural_wonder"):
            top.append(FEAT_SHORT.get(p["feature"], _short(p["feature_zh"], 2)))
        if p.get("water") == "lake":
            top.append("湖")
        if top:
            _text_c(dr, (cx, cy - s * 0.52), "·".join(top), f_small, ink)
        if p.get("natural_wonder"):
            _text_c(dr, (cx, cy - s * 0.5), _short(p["feature_zh"], 4), f_small, (90, 0, 120), stroke=(255, 255, 255))
        if p.get("resource_zh"):
            rc = RES_COL.get(p.get("resource_class"), (0, 0, 0))
            txt = _short(p["resource_zh"], 3)
            if p.get("hidden"):
                txt = txt + "?"
                rc = _mix(rc, (128, 128, 128), 0.35)
            _text_c(dr, (cx, cy - 1), txt, f_res, rc, stroke=(255, 255, 255))
        y = p.get("yields") or {}
        if not ctx.mountain[i] and not ctx.impass[i]:
            ys_ = "%d/%d" % (y.get("food", 0), y.get("production", 0))
            if y.get("gold"):
                ys_ += "/%d金" % y["gold"]
            _text_c(dr, (cx, cy + s * 0.55), ys_, f_tiny, ink)
        if p.get("goody"):
            dr.rectangle([cx - 11, cy - 9, cx + 11, cy + 9], fill=(150, 90, 20), outline=(255, 255, 255), width=2)
            _text_c(dr, (cx, cy), "村", f_mid, (255, 255, 255))
        st = p.get("start")
        if p["dist"] == 0:
            dr.ellipse([cx - 17, cy - 17, cx + 17, cy + 17], fill=(230, 20, 20), outline=(255, 255, 255), width=3)
            _text_c(dr, (cx, cy), "我", f_mid, (255, 255, 255))
        elif st:
            labels.append((cx, cy, st))
    # start markers last, with a name plate that may overlap neighbouring hexes
    f_plate = _font(12, True)
    for cx, cy, st in labels:
        key = st.get("civ") in set(a["key_city_states"])
        fill = (200, 0, 0) if st["major"] else (240, 190, 0)
        dr.ellipse([cx - 10, cy - 16, cx + 10, cy + 4], fill=fill, outline=(0, 0, 0) if not st["major"] else
                   (255, 255, 255), width=2)
        if key:
            _text_c(dr, (cx, cy - 6), "★", f_small, (160, 0, 0))
        name = ("★" if key else "") + st["name_zh"]
        tw = dr.textlength(name, font=f_plate)
        box = [cx - tw / 2 - 3, cy + 6, cx + tw / 2 + 3, cy + 22]
        dr.rectangle(box, fill=(255, 255, 255) if not st["major"] else (200, 0, 0),
                     outline=(0, 0, 0))
        _text_c(dr, (cx, cy + 14), name, f_plate, (0, 0, 0) if not st["major"] else (255, 255, 255))
    # 6. title + legend
    m, st0 = a["map"], a["start"]
    title = "%s 的出生点 (%d,%d)  %s %s  游戏种子 %s  地图种子 %s" % (st0["civ_zh"], st0["x"], st0["y"], m["script"],
                                                         m["map_size_zh"] or "", m["game_seed"], m["map_seed"])
    dr.text((12, 10), title, font=f_big, fill=(0, 0, 0))
    w = a["water"]
    nf = a["continents"]["nearest_foreign"]
    sub = "最近异大陆 %s  浅海 %s  深海 %s  湖 %s  沿海 %s  河流 %s  淡水 %s" % (
        nf["dist"] if nf else "无", _n(w["nearest_sea"]), _n(w["nearest_ocean"]), _n(w["nearest_lake"]),
        "是" if w["coastal"] else "否", "是" if w["river"] else "否", "是" if w["fresh_water"] else "否")
    dr.text((12, 38), sub, font=f_mid, fill=(40, 40, 40))
    lx = W - legend_w + 10
    ly = title_h + 4
    dr.text((lx, ly), "图例", font=f_mid, fill=(0, 0, 0))
    ly += 24
    items = [("swatch", TERRAIN_COL["TERRAIN_GRASS"], "草原"), ("swatch", TERRAIN_COL["TERRAIN_PLAINS"], "平原"),
             ("swatch", TERRAIN_COL["TERRAIN_DESERT"], "沙漠"), ("swatch", TERRAIN_COL["TERRAIN_TUNDRA"], "冻土"),
             ("swatch", TERRAIN_COL["TERRAIN_SNOW"], "雪地"), ("swatch", TERRAIN_COL["TERRAIN_COAST"], "浅海"),
             ("swatch", TERRAIN_COL["TERRAIN_OCEAN"], "深海"), ("swatch", LAKE_COL, "湖"),
             ("swatch", MOUNTAIN_COL, "山脉 (不可通行)"),
             ("text", None, "格内上行: 丘=丘陵 山=山脉, 地貌"), ("text", None, "格内中行: 资源 (颜色=类别)"),
             ("res", RES_COL["luxury"], "奢侈资源"), ("res", RES_COL["strategic"], "战略资源"),
             ("res", RES_COL["bonus"], "加成资源"),
             ("text", None, "资源名后加 ? = 开局不可见 (需科技/市政)"),
             ("text", None, "格内下行: 粮/锤 (/金) 近似产出"),
             ("river", None, "河流 (沿格边流，两侧的格都算临河)"), ("dash", CLIFF_COL, "悬崖"),
             ("cont", None, "大陆分界 (黑底白虚线)"),
             ("line", RING_STYLE[3][0], "3 环边界"), ("line", RING_STYLE[5][0], "5 环边界"),
             ("line", RING_STYLE[9][0], "9 环边界"),
             ("dot", (230, 20, 20), "我 = 玩家出生点"), ("dot", (200, 0, 0), "其他文明出生点"),
             ("dot", (240, 190, 0), "城邦"), ("box", (150, 90, 20), "村 = 部落村庄"),
             ("swatch", _mix((104, 166, 64), (200, 120, 255), 0.45), "自然奇观")]
    for kind, col, label in items:
        if kind == "swatch":
            dr.rectangle([lx, ly + 2, lx + 22, ly + 16], fill=col, outline=(60, 60, 60))
        elif kind in ("line",):
            dr.line([(lx, ly + 9), (lx + 22, ly + 9)], fill=col, width=4)
        elif kind == "river":
            _draw_rivers(img, [[(lx + t, ly + 9 + 3 * math.sin(t / 3.5)) for t in range(23)]], 5, 1.5)
        elif kind == "dash":
            _dashed(dr, (lx, ly + 9), (lx + 22, ly + 9), col, 4, 3, 2)
        elif kind == "cont":
            dr.line([(lx, ly + 9), (lx + 22, ly + 9)], fill=(0, 0, 0), width=5)
            _dashed(dr, (lx, ly + 9), (lx + 22, ly + 9), CONT_COL, 3, 4, 3)
        elif kind == "res":
            dr.text((lx + 2, ly), "资", font=f_res, fill=col)
        elif kind == "dot":
            dr.ellipse([lx + 4, ly + 1, lx + 18, ly + 15], fill=col)
        elif kind == "box":
            dr.rectangle([lx + 3, ly + 1, lx + 19, ly + 15], fill=col)
        dr.text((lx + 30, ly + 1), label, font=f_small if kind == "text" else f_small, fill=(0, 0, 0))
        ly += 21
    # continents in view
    ly += 8
    dr.text((lx, ly), "视野内大陆 (最近距离):", font=f_mid, fill=(0, 0, 0))
    ly += 22
    for e in a["continents"].get("within_9", []):
        mark = " (出生大陆)" if e["continent"] == a["continents"]["start"] else ""
        dr.text((lx + 8, ly), "%s  %d 环%s" % (e["continent_zh"], e["min_dist"], mark), font=f_small, fill=(0, 0, 0))
        ly += 18
    img.save(path)
    return path


def _n(v):
    return "无" if v is None else str(v)


def render_thumbnail(ctx, a, path, s=5.0, label_cs=True):
    """Whole map, X-rolled so the human start is centred (maps that wrap); starts marked; 9-ring outline; continent borders."""
    md, g = ctx.md, ctx.g
    c = a["start"]["plot"]
    cx0, _cy0 = g.xy(c)
    shift = md.W // 2 - cx0 if md.wrap_x else 0          # a map that does not wrap has real edges
    hw = s * SQ3
    margin = 8
    title_h = 30
    Wpx = int(hw * (md.W + 0.5) + 2 * margin)
    Hpx = int(1.5 * s * (md.H - 1) + 2 * s + 2 * margin) + title_h
    img = Image.new("RGB", (Wpx, Hpx), (20, 20, 30))
    dr = ImageDraw.Draw(img)

    def centre(i):
        x, y = g.xy(i)
        xx = (x + shift) % md.W
        px = margin + hw * (xx + 0.5 * (y & 1)) + hw / 2
        py = title_h + margin + s + 1.5 * s * (md.H - 1 - y)
        return px, py, xx

    for i in range(md.n):
        px, py, _ = centre(i)
        dr.polygon(_corners(px, py, s + 0.5), fill=plot_colour(ctx, i))
    # continent borders
    for i in range(md.n):
        if ctx.water[i]:
            continue
        px, py, xx = centre(i)
        for d in range(6):
            j = g.adj[i][d]
            if j == -1 or ctx.water[j] or md.continent[j] == md.continent[i]:
                continue
            _jx, _jy, jxx = centre(j)
            if abs(jxx - xx) > 2:
                continue
            p1, p2 = _edge(px, py, s, d)
            dr.line([p1, p2], fill=(0, 0, 0), width=2)
    # 9-ring outline around the human start
    for (i, dist, _dq, _dr) in g.within(c, 9):
        if dist != 9:
            continue
        px, py, xx = centre(i)
        for d in range(6):
            j = g.adj[i][d]
            if j == -1 or g.distance(c, j) > 9:
                p1, p2 = _edge(px, py, s, d)
                dr.line([p1, p2], fill=(255, 255, 255), width=2)
    f = _font(11, True)
    fb = _font(16, True)
    for p in md.players:
        i = p.get("plot", -1)
        if i is None or i < 0:
            continue
        px, py, _ = centre(i)
        if p["player"] == a["start"]["player"]:
            continue
        key = p["civ"] in set(a["key_city_states"])
        if p["major"]:
            dr.ellipse([px - 6, py - 6, px + 6, py + 6], fill=(220, 0, 0), outline=(255, 255, 255), width=2)
            _text_c(dr, (px, py - 13), _short(ctx.names.zh(p["civ"]), 4), f, (255, 255, 255), stroke=(120, 0, 0))
        else:
            r = 6 if key else 4
            dr.ellipse([px - r, py - r, px + r, py + r], fill=(255, 210, 0), outline=(0, 0, 0), width=1)
            if label_cs and key:
                _text_c(dr, (px, py - 12), "★" + _short(ctx.names.zh(p["civ"]), 4), f, (255, 230, 120),
                        stroke=(0, 0, 0))
    px, py, _ = centre(c)
    dr.ellipse([px - 9, py - 9, px + 9, py + 9], fill=(255, 30, 30), outline=(255, 255, 255), width=3)
    _text_c(dr, (px, py - 18), "我", fb, (255, 255, 255), stroke=(200, 0, 0))
    m = a["map"]
    dr.text((8, 6), "全图 (%s)  红=文明  黄=城邦  ★=关键城邦  白框=9环  黑线=大陆分界   %s 地图种子 %s"
            % ("以出生点为中心横向平移" if md.wrap_x else "左右不相连", m["script"], m["map_seed"]), font=_font(13, True), fill=(255, 255, 255))
    img.save(path)
    return path
