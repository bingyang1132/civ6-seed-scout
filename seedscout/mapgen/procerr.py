"""Readable reasons for processes that ended without a result (roll.py workers, the app's subprocesses).

    describe_exit(rc)                       -> Chinese explanation of an exit code, with the raw code
    failure_text(rc, stdout, stderr, who)   -> never-empty error text of a process that returned no result
    timeout_text(seconds, stdout, stderr, who)
    headline(error)                         -> one short line for a stored error text (any format, also rows
                                               written by older versions: "worker rc=N: ...", "timeout after N s")

The first line of failure_text / timeout_text is its headline; the rest is the process output (tail) with the
Python stack that faulthandler writes to stderr when a process crashes in native code.
"""
import re

OUT_TAIL = 3000          # characters of stderr kept in an error text
STDOUT_TAIL = 800        # characters of stdout kept when stderr is also there
HEAD_MAX = 200

# Exception codes a crashed Windows process exits with (the exit code is the code of the unhandled exception).
# key -> (short name, explanation)
EXIT_CODES = {
    0xC0000005: ("访问违规", "原生代码读写了无效内存，进程崩溃"),
    0xC000001D: ("非法指令", "CPU 不支持程序用到的某条指令，进程崩溃"),
    0xC0000094: ("整数除以零", "原生代码除以零，进程崩溃"),
    0xC00000FD: ("栈溢出", "调用层次过深，进程崩溃"),
    0xC0000017: ("内存不足", "系统无法再分配内存"),
    0xC0000135: ("缺少 DLL", "找不到程序需要的 DLL（例如 Visual C++ 运行库或游戏文件缺失）"),
    0xC0000139: ("DLL 入口点不存在", "DLL 的版本和程序不匹配（例如游戏文件或运行库版本不对）"),
    0xC0000142: ("DLL 初始化失败", "DLL 加载时初始化失败（系统资源不足或运行库损坏）"),
    0xC0000374: ("堆损坏", "原生代码破坏了内存堆，进程被系统结束"),
    0xC0000409: ("栈缓冲区溢出 / 快速失败", "程序检测到严重错误后主动中止（fast-fail）"),
    0xC0000417: ("C 运行库参数无效", "C 运行库检测到无效参数后中止"),
    0xC000013A: ("被中止", "进程被 Ctrl+C、关闭窗口或系统结束"),
    0xE06D7363: ("未处理的 C++ 异常", "原生代码抛出了没有被处理的 C++ 异常"),
}
SMALL_CODES = {
    3: "程序调用 abort() 中止（原生代码或 Python 的致命错误）",
    9: "进程被强制结束",
    -9: "进程被强制结束",
}


def _u32(rc):
    try:
        return int(rc) & 0xFFFFFFFF
    except (TypeError, ValueError):
        return None


def code_str(rc):
    """'0xC0000005（3221225477）' for exception codes, '1' for small codes, raw value kept."""
    u = _u32(rc)
    if u is None:
        return str(rc)
    if u >= 0x80000000:
        return "0x%08X（%s）" % (u, rc)
    return str(rc)


def describe_exit(rc):
    """(short, long) Chinese texts for an exit code; short is e.g. '访问违规（0xC0000005）'."""
    u = _u32(rc)
    if u is not None and u in EXIT_CODES:
        name, expl = EXIT_CODES[u]
        return "%s（0x%08X）" % (name, u), "%s，退出码 %s" % (expl, code_str(rc))
    if rc in SMALL_CODES:
        return "退出码 %s" % rc, SMALL_CODES[rc]
    if u is not None and u >= 0x80000000:
        return "异常退出（0x%08X）" % u, "进程因未处理的异常结束，退出码 %s" % code_str(rc)
    return "退出码 %s" % code_str(rc), ""


def _memory_hint(*texts):
    return any("MemoryError" in (t or "") for t in texts)


def _tail(s, n):
    s = (s or "").strip()
    return s if len(s) <= n else "…" + s[-n:]


def _output_block(stdout, stderr):
    err, out = (stderr or "").strip(), (stdout or "").strip()
    parts = []

    def label(name, s, n):
        return "--- %s%s ---" % (name, "（只保留最后 %d 字）" % n if len(s) > n else "")
    if err:
        parts.append(label("错误输出（stderr）", err, OUT_TAIL) + "\n" + _tail(err, OUT_TAIL))
    if out:
        n = STDOUT_TAIL if err else OUT_TAIL
        parts.append(label("标准输出（stdout）", out, n) + "\n" + _tail(out, n))
    return "\n".join(parts)


def failure_text(rc, stdout="", stderr="", who="工作进程"):
    """Error text of a process that ended without a result. Never empty; first line = headline."""
    short, long_ = describe_exit(rc)
    u = _u32(rc)
    if _memory_hint(stdout, stderr):
        head = "%s内存不足（MemoryError），%s" % (who, short)
    elif u is not None and (u in EXIT_CODES or u >= 0x80000000):
        head = "%s崩溃：%s" % (who, short)
    elif rc == 0:
        head = "%s退出（退出码 0）但没有返回结果" % who
    else:
        head = "%s出错退出，%s" % (who, short)
    lines = [head]
    if long_:
        lines.append(long_)
    block = _output_block(stdout, stderr)
    if block:
        lines.append(block)
    else:
        lines.append("%s无输出直接退出，退出码 %s（没有错误输出，也没有标准输出）" % (who, code_str(rc)))
    return "\n".join(lines)


def timeout_text(seconds, stdout="", stderr="", who="工作进程"):
    lines = ["超时：%s超过 %s 秒没有完成，已被结束" % (who, seconds)]
    block = _output_block(stdout, stderr)
    lines.append(block if block else "（结束前没有任何输出）")
    return "\n".join(lines)


_OLD_RC = re.compile(r"^worker rc=(-?\d+):\s*(.*)$", re.S)
_OLD_TIMEOUT = re.compile(r"^timeout after (\d+) s")
_EXC_LINE = re.compile(r"^([A-Za-z_][\w.]*(?:Error|Exception|Exit|Interrupt|Warning)|[A-Z]\w*Error)\b.*")


def _last_exception_line(text):
    lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
    for ln in reversed(lines):
        if _EXC_LINE.match(ln):
            return ln
    return lines[-1] if lines else ""


def _clip(s):
    s = " ".join(s.split())
    return s if len(s) <= HEAD_MAX else s[:HEAD_MAX - 1] + "…"


def headline(error):
    """One short line for an error text of any format."""
    t = str(error or "").strip()
    if not t:
        return "（没有错误信息）"
    m = _OLD_RC.match(t)
    if m:                                   # rows of older versions
        rc = int(m.group(1))
        short, _ = describe_exit(rc)
        rest = m.group(2).strip()
        if _memory_hint(rest):
            return "工作进程内存不足（MemoryError），%s" % short
        u = _u32(rc)
        kind = "崩溃" if u is not None and u >= 0x80000000 else "出错退出"
        return _clip("工作进程%s：%s%s" % (kind, short, "，" + _last_exception_line(rest) if rest else ""))
    m = _OLD_TIMEOUT.match(t)
    if m:
        return "超时：工作进程超过 %s 秒没有完成，已被结束" % m.group(1)
    if t.startswith("python:") or "Traceback (most recent call last)" in t:
        if _memory_hint(t):
            return "内存不足（MemoryError）"
        return _clip("Python 异常：" + _last_exception_line(t[7:] if t.startswith("python:") else t))
    return _clip(t.splitlines()[0])
