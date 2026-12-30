"""复制诊断信息: a compact plain-text report of one run for bug reports (app version, Windows, Python, the run's
settings, the environment summary, the first distinct error texts and the driver log tail).

Nothing personal is added beyond what paths contain, and the Windows user name is taken out of every path:
the user profile folder is written as %USERPROFILE% (strip_user).
"""
import os
import platform
import re
import sys

# drive + Users + the profile folder name, with \ or / or \\ (JSON-escaped) separators
_USER_RX = re.compile(r"[A-Za-z]:(?:\\\\|\\|/)Users(?:\\\\|\\|/)[^\\/\s\"'<>|:*?]+", re.I)


def strip_user(text):
    """Replace the user profile folder (and any other drive:/Users/<name>) by %USERPROFILE%."""
    t = str(text if text is not None else "")
    up = os.environ.get("USERPROFILE") or ""
    if len(up) > 3:
        for v in (up, up.replace("\\", "\\\\"), up.replace("\\", "/")):
            t = re.sub(re.escape(v), "%USERPROFILE%", t, flags=re.I)
    return _USER_RX.sub("%USERPROFILE%", t)


def _memory():
    """'31.9 GB（可用 12.3 GB）' or '' (Windows only)."""
    if sys.platform != "win32":
        return ""
    try:
        import ctypes

        class MS(ctypes.Structure):
            _fields_ = [("dwLength", ctypes.c_ulong), ("dwMemoryLoad", ctypes.c_ulong),
                        ("ullTotalPhys", ctypes.c_ulonglong), ("ullAvailPhys", ctypes.c_ulonglong),
                        ("ullTotalPageFile", ctypes.c_ulonglong), ("ullAvailPageFile", ctypes.c_ulonglong),
                        ("ullTotalVirtual", ctypes.c_ulonglong), ("ullAvailVirtual", ctypes.c_ulonglong),
                        ("ullAvailExtendedVirtual", ctypes.c_ulonglong)]
        m = MS()
        m.dwLength = ctypes.sizeof(m)
        if not ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(m)):
            return ""
        g = 2 ** 30
        return "%.1f GB（可用 %.1f GB；提交上限 %.1f GB，可用 %.1f GB）" % (
            m.ullTotalPhys / g, m.ullAvailPhys / g, m.ullTotalPageFile / g, m.ullAvailPageFile / g)
    except Exception:  # noqa: BLE001
        return ""


def system_lines():
    out = []
    try:
        wv = platform.win32_ver() if sys.platform == "win32" else ()
        ed = platform.win32_edition() if sys.platform == "win32" and hasattr(platform, "win32_edition") else ""
        out.append("Windows：%s%s%s（%s）" % (platform.platform(), " " + ed if ed else "",
                                           " build " + wv[1] if wv and wv[1] else "", platform.machine()))
    except Exception as e:  # noqa: BLE001
        out.append("Windows：未知（%s）" % e)
    out.append("Python（服务）：%s" % sys.version.replace("\n", " "))
    out.append("CPU 逻辑核心：%s · 内存：%s" % (os.cpu_count(), _memory() or "未知"))
    return out


def _field(env, k):
    f = ((env or {}).get("fields") or {}).get(k) or {}
    if not f:
        return "-"
    return "%s [%s] %s" % ("找到" if f.get("ok") else "未找到/有问题", f.get("source") or "-",
                          f.get("value") or "（未设置）")


def run_report(version, engine_name, poll, meta, env, failure=None, log_text="", max_errors=3):
    """-> the diagnostics text (user name already stripped from every path)."""
    run, prog = poll.get("run") or {}, poll.get("progress") or {}
    sp = (meta or {}).get("spec") or {}
    P = sp.get("paths") or {}
    info = (env or {}).get("info") or {}
    L = ["=== Civ6 Seed Scout 诊断信息 ===",
         "应用版本：%s · 刷图引擎：%s" % (version, engine_name or run.get("engine") or "-")]
    L += system_lines()
    L.append("Python（刷图）：%s" % (P.get("python") or "-"))
    L.append("")
    L.append("--- 批次 ---")
    L.append("批次：%s · 创建 %s · 状态 %s%s" % (run.get("id"), run.get("created"), run.get("status"),
                                            "（退出码 %s）" % failure.get("code") if failure and failure.get("code")
                                            is not None else ""))
    sd = sp.get("seeds") or {}
    seeds = sd.get("mode")
    if sd.get("mode") in ("random", "fixed_map"):
        seeds = "%s × %s" % (sd.get("mode"), sd.get("count")) + (
            "，地图种子 %s" % sd.get("map_seed") if sd.get("mode") == "fixed_map" else "")
    elif sd.get("mode") == "list":
        seeds = "list × %d" % len(sd.get("pairs") or [])
    L.append("设置：脚本 %s · 尺寸 %s · 文明 %s · 城邦 %s · 领袖 %s · 并行 %s · 数据模式 %s · 高级设置 %s · 游戏模式 %s · 模组适配 %s · 种子 %s"
             % (sp.get("script"), sp.get("size"), sp.get("majors"), sp.get("city_states"), sp.get("human") or "随机",
                sp.get("workers"), sp.get("profile") or "hid", sp.get("map_options_text") or "默认",
                sp.get("game_modes_text") or "无",
                sp.get("post_mods") or "auto", seeds))
    if sp.get("players_text"):
        L.append("%s [%s]" % (sp["players_text"], ",".join((sp.get("exclude_city_states") or []) + (sp.get("ai_leaders") or []) +
                                                        ["%s-%s" % (p, "/".join(t)) for p, t in zip(("pool1", "pool2"), sp.get("leader_pools") or []) if t])))
    L.append("进度：完成 %s/%s · 通过 %s · 跳过 %s · 出错 %s" % (
        prog.get("done"), prog.get("total"), prog.get("passed"), prog.get("skipped"), prog.get("errors")))
    L.append("数据：玩法数据库 %s · LEADER_VALUES 来源 %s%s" % (
        P.get("gameplay_db") or "-", P.get("leader_values_source") or "-",
        " · LEADER_VALUES 出错：%s" % P["leader_values_error"] if P.get("leader_values_error") else ""))
    L.append("")
    L.append("--- 环境（现在） ---")
    L.append("数据模式：%s（%s）· 当前数据来源：%s" % (info.get("profile") or "-", info.get("profile_reason") or "-",
                                            ((info.get("profile_data") or {}).get("source")) or "-"))
    gv = info.get("game_version") or "-"
    bs = (info.get("game_build") or {}).get("status")
    bs = {"ok": "核心文件校验一致", "mismatch": "核心文件校验不一致", "missing": "缺少核心文件",
          "error": "核心文件读取失败"}.get(bs)
    L.append("游戏版本：%s%s%s · 模组组：%s（启用 %s 个）" % (
        gv, "（Steam build %s）" % info["steam_buildid"] if info.get("steam_buildid") else "",
        "（%s）" % bs if bs else "",
        info.get("enabled_group") or "-", info.get("enabled_mod_count") if info.get("enabled_mod_count") is not None else "-"))
    hid = [h for h in info.get("hid") or [] if h.get("main")]
    if hid:
        L.append("和而不同：%s" % "；".join("%s %s%s" % (h.get("folder"), h.get("version") or "-",
                                                       "（已启用）" if h.get("enabled") else "（未启用）") for h in hid))
    if info.get("last_game_text"):
        L.append("上一局的模组组合：%s" % info["last_game_text"])
    for k in ("game_dir", "mods_dir", "workshop_dir", "user_dir", "gameplay_db", "config_db", "python_exe",
              "engine_dir"):
        L.append("%s：%s" % (k, _field(env, k)))
    for w in (env or {}).get("warnings") or []:
        L.append("提醒：%s" % w)
    if failure:
        L.append("")
        L.append("--- 批次失败 ---")
        L.append(failure.get("text") or failure.get("head") or "")
    es = prog.get("error_summary")
    if es:
        L.append("")
        L.append("--- 错误（共 %d 张，%d 种原因；列出前 %d 种） ---" % (es["n"], es["kinds"], min(max_errors, es["kinds"])))
        for i, g in enumerate(es["groups"][:max_errors], 1):
            L.append("[%d] %d 张，例如 %s" % (i, g["count"], "、".join(t for t in g["tags"] if t)))
            L.append(g["text"])
    if log_text and not (failure and not failure.get("all_errors")):   # a roll.py failure text ends with the log
        L.append("")
        L.append("--- 运行日志（最后几行） ---")
        L.append(log_text)
    return strip_user("\n".join(L)).rstrip() + "\n"
