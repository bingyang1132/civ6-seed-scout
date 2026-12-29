"""One-page self-contained HTML report (Chinese UI, PNGs embedded as data URIs; copies also written next to it)."""
import base64
import html
import json
import os

import hexgeo
import render_png
import textout


def _e(s):
    return html.escape("" if s is None else str(s))


def _yn(b):
    return "是" if b else "否"


def _n(v):
    return "无" if v is None else str(v)


def _img(path):
    with open(path, "rb") as f:
        return "data:image/png;base64," + base64.b64encode(f.read()).decode("ascii")


def _players_table(rows, cs):
    h = ["距离", "城邦" if cs else "文明", "类型" if cs else "领袖", "陆路可达", "同陆块", "大陆", "坐标"]
    out = ["<table><tr>" + "".join("<th>%s</th>" % x for x in h) + "</tr>"]
    for r in rows:
        if r.get("plot", -1) < 0:
            out.append("<tr><td>-</td><td>%s</td><td colspan=5>无出生点</td></tr>" % _e(r["civ_zh"]))
            continue
        cls = ' class="key"' if r.get("key") else ""
        star = "★ " if r.get("key") else ""
        out.append("<tr%s><td class=num>%d</td><td>%s%s</td><td>%s</td><td>%s</td><td>%s</td><td>%s</td><td>(%d,%d)</td></tr>" % (
            cls, r["dist"], star, _e(r["civ_zh"]), _e(r.get("category_zh") if cs else r.get("leader_zh")),
            _yn(r["land_reachable"]), _yn(r["same_landmass"]),
            "同大陆" if r["same_continent"] else _e(r.get("continent_zh") or "-"), r["x"], r["y"]))
    out.append("</table>")
    return "\n".join(out)


def A_count(a, kind, n):
    h = (a.get("plot_counts") or {}).get(kind) or []
    return sum(h[1:n + 1])


DEFAULT_MAIN = ("CONSTRUCTION", "METALLURGY")
_CLS_ZH = {"bonus": "加成", "luxury": "奢侈", "strategic": "战略", "artifact": "文物"}


def _checks_html(fr):
    """条件检查: one row per rule of the filter (sentence, measured value, verdict / soft score)."""
    checks = fr.get("checks") or []
    if not checks:
        return ""
    out = ["<h2>条件检查</h2><table><tr><th>#</th><th>条件</th><th>类型</th><th>实际</th><th>结果</th></tr>"]

    def val(c):
        v = c.get("value")
        if c.get("detail"):
            return _e(c["detail"])
        if v is None:
            return "无" if c.get("fn") == "nearest" else "-"
        return _e(int(v) if isinstance(v, float) and v == int(v) else v)

    def verdict(c):
        if c.get("mode") == "soft":
            return ('<span class="ok">+%s</span>' % _e(c.get("score")) if c.get("score") else
                    '<span class="muted">+0</span>')
        return '<span class="ok">✔ 通过</span>' if c.get("pass") else '<span class="bad">✘ 未通过</span>'
    for k, c in enumerate(checks, 1):
        if c.get("off"):
            out.append('<tr><td class=num>%d</td><td class=muted>%s</td><td class=muted>停用</td><td></td><td></td></tr>'
                       % (k, _e(c.get("text"))))
            continue
        kind = "加分" if c.get("mode") == "soft" else ("必须（任一）" if c.get("group") else "必须")
        out.append("<tr%s><td class=num>%d</td><td>%s</td><td>%s</td><td class=num>%s</td><td>%s</td></tr>" % (
            "" if c.get("pass") or c.get("mode") == "soft" else ' class="failrow"', k,
            _e("任一条件满足即可" if c.get("group") else c.get("text")), kind,
            "" if c.get("group") else val(c), verdict(c)))
        for m in c.get("members") or []:
            out.append("<tr><td></td><td>　或 %s</td><td class=muted>组内</td><td class=num>%s</td><td>%s</td></tr>" % (
                _e(m.get("text")), val(m), verdict(m)))
    out.append("</table><p class=muted>“实际”是本图测得的值（距离为环数，“无” = 范围内没有）。产出为近似值。"
               "加分条件不影响是否通过，只计入分数。</p>")
    return "\n".join(out)   # shown first when the filter chose no category


def _industry_html(a, filter_result=None):
    """Compact table: one row per HID usage (行业类别) with its resource types and their copies within N rings;
    types with >= M copies (an industry can be opened on them) are marked ✔. N / M come from the filter when it
    uses industry categories (those usages first, yellow rows), else 7 / 2."""
    ind = a.get("industry") or {}
    if not ind.get("available"):
        return ""
    fm = ((filter_result or {}).get("metrics") or {}).get("ind") or {}
    chosen = list((fm.get("cats") or {}).keys())
    main = chosen or [k for k in DEFAULT_MAIN if any(c["key"] == k for c in ind.get("categories") or [])]
    N = fm.get("within", 7)
    M = fm.get("copies", 2)
    hidden_ok = fm.get("hidden", True)
    only_cls, not_cls = set(fm.get("classes") or ()), set(fm.get("not_classes") or ())
    cls_ok = lambda e: (not only_cls or e.get("class") in only_cls) and e.get("class") not in not_cls  # noqa: E731
    cats = sorted(ind.get("categories") or [],
                  key=lambda c: (c["key"] not in chosen, chosen.index(c["key"]) if c["key"] in chosen else 0))
    P = ["<h2>和而不同行业资源（资源用途）· %d 环内同种 ≥%d 个可开行业</h2>" % (N, M)]
    if fm:
        P.append("<p>筛选所选类别：可开行业的资源 <b>%d 种</b>（%s）；%s隐藏资源%s。</p>" % (
            fm["q"], "、".join("%s %d 种" % (_e(next((c["zh"] for c in cats if c["key"] == k), k)), q)
                              for k, q in fm["cats"].items()), "含" if hidden_ok else "不含",
            "".join(["；只计 " + "/".join(_CLS_ZH.get(c, c) for c in only_cls) if only_cls else "",
                     "；不含 " + "/".join(_CLS_ZH.get(c, c) for c in not_cls) if not_cls else ""])))
    head = ("<table><tr><th>类别</th><th>可开</th><th>资源：%d 环内个数（最近环数；隐 = 开局不可见·揭示科技；改良设施）"
            "<span class=muted> 灰色 = 只在 %d–%d 环</span></th></tr>" % (N, N + 1, ind["radius"]))
    P.append(head)
    rest = [c for c in cats if c["key"] not in main]
    for c in [c for c in cats if c["key"] in main] + [None] + rest:
        if c is None:
            P.append("</table><details><summary>其他类别（%d 个）</summary>%s" % (len(rest), head))
            continue
        items, q = [], 0
        for e in c["resources"]:
            n = sum(1 for d in e["dists"] if d <= N) if ((hidden_ok or not e.get("hidden")) and cls_ok(e)) else 0
            ok = n >= M
            q += ok
            t = "%s %d（%d环" % (_e(e["zh"]), n, e["min_dist"])
            if e.get("hidden"):
                t += '，<span class="bad">隐</span>·%s' % _e(e.get("reveal_zh") or "?")
            if e.get("improved_by_zh"):
                t += "，%s" % _e("/".join(e["improved_by_zh"]))
            t += "）"
            if ok:
                t = '<span class="ok">✔</span><b>%s</b>' % t
            elif n == 0:
                t = '<span class="muted">%s</span>' % t
            items.append(t)
        cls = ' class="key"' if c["key"] in chosen else ""
        P.append("<tr%s><td>%s%s</td><td class=num>%d</td><td>%s</td></tr>" % (
            cls, "★ " if c["key"] in chosen else "", _e(c["zh"]), q, "、".join(items)))
    P.append("</table></details><p class=muted>类别来自和而不同数据库（HD_Resource_Classification 中“用途”类；行业与公司模式的行业类别"
             "就是这些用途，见 HD_CorporationsDiversity/Database/Categories.sql）。一种资源通常有两种用途，会在两行各出现一次。"
             "经验规则：同一种资源在 %d 环内有 %d 个就能开这种资源的行业；不同种类可以各开一个。</p>" % (N, M))
    return "\n".join(P)


def _strategic_html(a, filter_result=None):
    sn = a.get("strategic_near")
    if sn is None:
        return ""
    st = ((filter_result or {}).get("metrics") or {}).get("strat") or {}
    N = st.get("within", 9)
    acc = {}
    for p in sn:
        if p["dist"] <= N:
            e = acc.setdefault(p["resource"], {"zh": p["zh"], "n": 0, "min": p["dist"], "rev": p["reveal_zh"]})
            e["n"] += 1
    txt = "、".join("%s %d 格（最近 %d 环%s）" % (_e(e["zh"]), e["n"], e["min"], ("，%s揭示" % _e(e["rev"])) if e["rev"] else "")
                   for e in sorted(acc.values(), key=lambda e: e["min"]))
    return "<tr><th>%d 环内战略（格数）</th><td>%s</td></tr>" % (N, txt or "无")


EXPERIMENTAL_NOTE = ("试验性：这张图按原版风云变幻（没有启用和而不同）的数据生成。原版模式已和实机逐格对比过 2 局（大陆、小），"
                     "完全一致；其他地图和尺寸还没有对比过。")


OPTIONS_HOW = "开局时在游戏的“高级设置”里设成一样，否则同一对种子开出来的不是这张图。"


def write_report(ctx, a, outdir, filter_result=None, experimental=False, map_options_text="", game_modes_text="",
                 map_fp="", map_fp_note="", players_text=""):
    """experimental: maps from the vanilla (non-HID) data profile get a banner (EXPERIMENTAL_NOTE).
    map_options_text: the map's non-default advanced-setup options in Chinese ("" = all defaults); shown with
    OPTIONS_HOW so the player sets the same values in the game.
    game_modes_text: the map-affecting game modes it was generated with in Chinese ("" = none)
    so the player turns on the same modes in the game.
    players_text: excluded city states and leaders chosen for the other civilizations ("" = none, mapgen/playersetup.py)
    map_fp, map_fp_note: map fingerprint of the batch (app/mapfp.py) and a remark on it ("" = not recorded)."""
    os.makedirs(outdir, exist_ok=True)
    rp = render_png.render_rings(ctx, a, os.path.join(outdir, "scout_rings.png"))
    tp = render_png.render_thumbnail(ctx, a, os.path.join(outdir, "scout_map.png"))
    with open(os.path.join(outdir, "scout.json"), "w", encoding="utf-8") as f:
        json.dump(a, f, ensure_ascii=False, indent=1)
    m, s, w, c = a["map"], a["start"], a["water"], a["continents"]
    nf = c["nearest_foreign"]
    P = []
    P.append("""<!DOCTYPE html><html lang="zh-CN"><head><meta charset="utf-8"><meta name="scout-renderer" content="%d"><title>刷图报告 %s %s</title>
<style>
html{background:#ece9e2}
body{font-family:"Microsoft YaHei",sans-serif;margin:18px auto;padding:18px 32px 28px;color:#222;font-size:15px;line-height:1.5;max-width:1320px;background:#fff;border-radius:8px;box-shadow:0 1px 6px rgba(0,0,0,.12)}
img{display:block;margin:6px auto} .grid>table{flex:0 0 auto;align-self:flex-start} .grid>div{flex:1 1 560px;min-width:0} .hdr{text-align:center;margin-bottom:6px}
h1{font-size:24px;margin:4px 0} h2{font-size:19px;border-bottom:2px solid #c33;padding-bottom:2px;margin-top:22px}
table{border-collapse:collapse;font-size:14.5px;margin:4px 0} td,th{border:1px solid #ccc;padding:3px 8px;text-align:left}
th{background:#f0ece4} td.num{text-align:right} tr.key td{background:#fff3c4;font-weight:bold} tr.failrow td{background:#fde8e8}
.seeds{font-size:19px;background:#222;color:#fff;padding:8px 14px;display:inline-block;border-radius:4px}
.seeds b{color:#ffd54a;font-size:24px;margin:0 6px} .ok{color:#080;font-weight:bold} .bad{color:#c00;font-weight:bold}
.grid{display:flex;flex-wrap:wrap;gap:24px} .muted{color:#777;font-size:13px} img{max-width:100%%;border:1px solid #bbb}
pre{font-family:"Microsoft YaHei UI",monospace;font-size:14.5px;line-height:1.15;background:#fafaf5;padding:8px}
.exp{background:#fff3c4;border:2px solid #d9a400;color:#5a4300;font-weight:bold;padding:8px 12px;border-radius:4px;margin:0 0 10px}
</style></head><body>""" % (hexgeo.RENDERER, _e(m["game_seed"]), _e(m["map_seed"])))
    if experimental:
        P.append('<div class="exp">%s</div>' % _e(EXPERIMENTAL_NOTE))
    if map_options_text:
        P.append('<div class="exp">高级设置（非默认）：%s<br>%s</div>'
                 % (_e(map_options_text), _e(OPTIONS_HOW)))
    if game_modes_text:
        P.append('<div class="exp">游戏模式（开局时在游戏设置里勾选同样的模式）：%s</div>'
                 % _e(game_modes_text))
    if players_text:
        import playersetup
        P.append('<div class="exp">%s。<br>%s</div>' % (_e(players_text), _e(playersetup.HOW)))
    P.append("<div class=hdr><h1>刷图报告：%s（%s） · %s</h1>" % (_e(s["civ_zh"]), _e(s["leader_zh"]), _e(m["script"])))
    P.append('<div class="seeds">游戏种子<b>%s</b> 地图种子<b>%s</b> 地图 %s · 尺寸 %s（%dx%d）</div>' % (
        _e(m["game_seed"]), _e(m["map_seed"]), _e(m["script"]), _e(m["map_size_zh"]), m["W"], m["H"]))
    P.append('<p class="muted">数据来源：%s（%s）。离线生成结果依赖当前启用的模组和游戏版本，换了模组组合后同一组种子会得到不同的图；'
             '文明/城邦名单若来自 session.py 的默认占位设置，不代表真实开局的随机结果。</p></div>' % (_e(m["source"]), _e(m["kind"])))
    if map_fp:
        P.append('<p class="muted">地图指纹：%s%s。另一台电脑的地图指纹也是这个，同一组种子才会是同一张图。</p>'
                 % (_e(map_fp), ("（%s）" % _e(map_fp_note)) if map_fp_note else ""))
    if filter_result:
        fr = filter_result
        P.append("<p>筛选：%s，分数 %s%s</p>" % ('<span class="ok">通过</span>' if fr["pass"] else '<span class="bad">未通过</span>',
                                           fr["score"], ("（" + "；".join(_e(x) for x in fr["fails"]) + "）") if fr["fails"] else ""))
        P.append(_checks_html(fr))

    # ---- summary
    P.append("<h2>概要</h2><div class=grid><table>")
    rows = [("出生点", "(%d,%d) %s%s%s" % (s["x"], s["y"], s["terrain_zh"], (" / " + s["feature_zh"]) if s.get("feature_zh") else "",
                                         (" / " + s["resource_zh"]) if s.get("resource_zh") else "")),
            ("出生大陆", c["start_zh"] or "无"),
            ("最近异大陆陆地", ("%d 环（%s）" % (nf["dist"], nf["continent_zh"])) if nf else "无"),
            ("5 环内有异大陆", _yn(nf and nf["dist"] <= 5)),
            ("沿海（紧邻海洋，非湖）", _yn(w["coastal"])), ("湖边", _yn(w["lakeside"])),
            ("河流（出生格有河边）", _yn(w["river"])), ("淡水", _yn(w["fresh_water"])),
            ("最近浅海 / 深海 / 湖 / 河", "%s / %s / %s / %s 环" % (_n(w["nearest_sea"]), _n(w["nearest_ocean"]),
                                                          _n(w["nearest_lake"]), _n(w["nearest_river"]))),
            ("9 环内有海", _yn(w["nearest_saltwater"] is not None and w["nearest_saltwater"] <= 9)),
            ("陆块大小 / 可步行区域", "%d / %d 格" % (s["landmass_size"], s["walk_region_size"]))]
    if a.get("plot_counts"):
        fm = (filter_result or {}).get("metrics") or {}
        rs = sorted({3, 5, 7} | {x for x in (fm.get("fresh_n"), fm.get("mtn_n")) if x})
        rows.append(("淡水陆地格（%s 环内）" % "/".join(map(str, rs)),
                     " / ".join(str(A_count(a, "fresh_water", r)) for r in rs)))
        rows.append(("山脉格（%s 环内）" % "/".join(map(str, rs)), " / ".join(str(A_count(a, "mountain", r)) for r in rs)))
    for k, v in rows:
        P.append("<tr><th>%s</th><td>%s</td></tr>" % (_e(k), _e(v)))
    P.append("</table><div>")
    # key city-states
    P.append("<b>关键城邦</b>（%s）<table><tr><th>城邦</th><th>距离</th><th>陆路可达</th><th>大陆</th></tr>" %
             _e("、".join(ctx.names.zh(k) for k in a["key_city_states"]) or "未设置"))
    for r in a["key_hits"]:
        P.append("<tr class=key><td>★ %s</td><td class=num>%s</td><td>%s</td><td>%s</td></tr>" % (
            _e(r["civ_zh"]), r.get("dist", "-"), _yn(r.get("land_reachable")),
            "同大陆" if r.get("same_continent") else _e(r.get("continent_zh"))))
    for k in a["absent_keys"]:
        P.append("<tr><td>%s</td><td colspan=3>本局没有</td></tr>" % _e(ctx.names.zh(k)))
    P.append("</table>")
    # ring yields
    P.append("<b>出生点周围产出（近似）</b><table><tr><th>范围</th><th>格</th><th>粮</th><th>锤</th><th>金</th><th>科</th><th>文</th>"
             "<th>信</th><th>丘陵</th><th>山</th><th>森林</th><th>雨林</th><th>泛滥</th><th>水域</th><th>奢侈</th><th>加成</th><th>战略(隐)</th></tr>")
    for k in ("r1", "r2", "r3", "r5", "r9"):
        r = a["rings"].get(k)
        if not r:
            continue
        P.append("<tr><td>1–%s 环</td>%s</tr>" % (k[1:], "".join("<td class=num>%s</td>" % v for v in (
            r["plots"], r["food"], r["production"], r["gold"], r["science"], r["culture"], r["faith"], r["hills"],
            r["mountains"], r["woods"], r["rainforest"], r["floodplains"], r["water"], r["luxury"], r["bonus"],
            "%d(%d)" % (r["strategic"], r["hidden_resources"])))))
    cy = a.get("center_yields") or {}
    P.append("</table><p class=muted>出生格自身：%s。产出 = 地形 + 地貌 + 开局可见资源 + 相邻地貌加成（数据库规则表），不含文明/领袖特性、"
             "和而不同的修改器产出、改良设施、市中心加成，只作比较用。</p>" % _e(
                 " ".join("%s%d" % (k, v) for k, v in cy.items()) or "无"))
    P.append("</div></div>")

    # ---- resources / wonders
    P.append("<h2>9 环内资源、奇观、村庄</h2><table>")
    lx = a.get("luxuries_within_9") or []
    sx = a.get("strategics_within_9") or []
    P.append("<tr><th>奢侈</th><td>%s</td></tr>" % (_e("、".join("%s×%d（%d环%s）" % (e["zh"], e["count"], e["min_dist"],
                                                                          "，隐藏" if e["hidden"] else "") for e in lx)) or "无"))
    P.append("<tr><th>战略</th><td>%s</td></tr>" % (_e("、".join("%s×%d（%d环，%s揭示）" % (e["zh"], e["count"], e["min_dist"],
                                                                             e["reveal_zh"]) for e in sx)) or "无"))
    nw = [e for e in a["natural_wonders"] if e["dist"] <= 20]
    P.append("<tr><th>20 环内自然奇观</th><td>%s</td></tr>" % (_e("、".join("%s（%d环）" % (e["zh"], e["dist"]) for e in nw)) or "无"))
    P.append(_strategic_html(a, filter_result))
    gh = [e for e in a["goody_huts"] if e["dist"] <= 9]
    P.append("<tr><th>9 环内部落村庄</th><td>%d 个（距离 %s）</td></tr></table>" % (len(gh), _e("、".join(str(e["dist"]) for e in gh)) or "-"))

    # ---- HID resource usages (行业 categories)
    P.append(_industry_html(a, filter_result))

    # ---- images
    P.append("<h2>出生点 9 环预览</h2><img src=\"%s\" alt=\"9环预览\">" % _img(rp))
    P.append("<h2>全图</h2><img src=\"%s\" alt=\"全图\">" % _img(tp))

    # ---- lists
    P.append("<h2>城邦（按距离）</h2>")
    P.append(_players_table(a["city_states"], True))
    P.append("<h2>文明（按距离）</h2>")
    P.append(_players_table(a["majors"], False))

    # ---- details
    P.append("<h2>9 环逐格明细</h2><details><summary>展开（%d 格）</summary><pre>%s</pre></details>" % (
        len(a["preview"]), _e("\n".join(textout.plot_table_lines(a)))))
    P.append("<details><summary>文字版 9 环示意</summary><pre>%s</pre></details>" % _e("\n".join(textout.ring_grid_lines(a))))
    P.append("""<h2>说明</h2><ul class=muted>
<li>距离 = 六边形环数（横向卷绕），与游戏内“第几环”一致。</li>
<li>浅海 = 非湖的海岸水域；深海 = 海洋地形；湖 = 不超过 LAKE_MAX_AREA_SIZE（9）格的连通水域。沿海 = 出生格紧邻浅海或深海。</li>
<li>异大陆 = 大陆类型（Plot:GetContinentType）与出生格不同的陆地格。</li>
<li>陆路可达 = 只走非山脉、非不可通行（冰、部分奇观）的陆地格能连通；不考虑登船、隧道和边界。同陆块 = 陆地（含山）连通。</li>
<li>资源名后的 “?” / “隐藏” = 开局不可见，需要对应科技或市政揭示。</li>
<li>淡水陆地格 = 第 1..N 环中按游戏规则有淡水的陆地格：任一边有河，或本格/相邻格是湖或绿洲等提供淡水的地貌；水域、山脉、不可通行格不算。山脉格 = 地形为山脉的格（自然奇观只有地形是山脉时才算）。都不含出生格本身。</li>
</ul></body></html>""")
    path = os.path.join(outdir, "scout_report.html")
    with open(path, "w", encoding="utf-8") as f:
        f.write("\n".join(P))
    return path
