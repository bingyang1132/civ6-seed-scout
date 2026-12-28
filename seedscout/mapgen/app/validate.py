"""一键验证: regenerate a collected in-game capture offline and compare it with the capture.

Captures live in <captures_dir>/<name>/ (written by mapgen/capture/collect.py: capture.json, players.json,
session_cmd.txt, summary.txt). mapgen/capture/ is treated as read-only code and is only called via fixed
subprocess commands:
    session.py <whitelisted args from session_cmd.txt> --lite --out <HOME>/validations/<name>/run
    capture/compare_capture.py <capture dir> <run dir> --json <HOME>/validations/<name>/compare.json
    capture/collect.py                                  (import new captures from the game's Lua.log)
"""
import json
import os
import re
import shlex
import subprocess
import threading
import time

from engine import CREATE_NO_WINDOW

NAME_RX = re.compile(r"^[A-Za-z0-9_.\-]{1,120}$")
ARG_RULES = {  # flag -> validator regex of its value (anything else in session_cmd.txt is ignored)
    "--script": re.compile(r"^(MOD|XP2|BASE):[A-Za-z0-9_]+\.lua$"),
    "--size": re.compile(r"^MAPSIZE_[A-Z]+$"),
    "--seed": re.compile(r"^-?\d{1,11}$"),
    "--game-seed": re.compile(r"^-?\d{1,11}$"),
    "--start-era": re.compile(r"^ERA_[A-Z_]+$"),
    "--city-state-defaults": re.compile(r"^(hid|config_db)$"),
    "--game-predraws": re.compile(r"^\d{1,6}$"),
    "--post-mods": re.compile(r"^[A-Za-z0-9_,\-]{1,400}$"),
    "--game-modes": re.compile(r"^[a-z][a-z_]{0,39}(,[a-z][a-z_]{0,39}){0,7}$"),
    "--map-options": re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,39}=-?\d{1,3}(,[A-Za-z_][A-Za-z0-9_]{0,39}=-?\d{1,3}){0,15}$"),
}


def parse_session_cmd(text, capture_dir):
    """-> (args list for session.py without --out/--lite, info dict). Raises ValueError if unusable."""
    toks = shlex.split(text.strip().splitlines()[0] if text.strip() else "", posix=False)
    toks = [t[1:-1] if len(t) >= 2 and t[0] == t[-1] == '"' else t for t in toks]
    args, info = [], {}
    i = 0
    while i < len(toks):
        t = toks[i]
        if t in ARG_RULES and i + 1 < len(toks):
            v = toks[i + 1]
            if not ARG_RULES[t].match(v):
                raise ValueError("session_cmd.txt: %s 的值无效: %r" % (t, v))
            args += [t, v]
            info[t.lstrip("-")] = v
            i += 2
            continue
        i += 1
    for need in ("--script", "--size", "--seed", "--game-seed"):
        if need not in args:
            raise ValueError("session_cmd.txt 缺少 %s" % need)
    players = os.path.join(capture_dir, "players.json")
    if not os.path.isfile(players):
        raise ValueError("采集目录里没有 players.json")
    args += ["--players", players]   # always the capture's own file (session.py reads the mod set next to it)
    return args, info


def _read(p, n=None):
    try:
        with open(p, encoding="utf-8", errors="replace") as f:
            return f.read() if n is None else f.read(n)
    except OSError:
        return None


class Validator:
    def __init__(self, home):
        self.root = os.path.join(home, "validations")
        os.makedirs(self.root, exist_ok=True)
        self.jobs = {}
        self.lock = threading.Lock()
        self.collect_job = None

    def _vdir(self, name):
        return os.path.join(self.root, name)

    def list(self, captures_dir):
        out = []
        if not captures_dir or not os.path.isdir(captures_dir):
            return out
        for n in sorted(os.listdir(captures_dir)):
            d = os.path.join(captures_dir, n)
            if not NAME_RX.match(n) or not os.path.isfile(os.path.join(d, "capture.json")):
                continue
            summ = _read(os.path.join(d, "summary.txt"), 4000) or ""
            e = {"name": n, "summary": summ.splitlines()[0] if summ else "", "summary_full": summ,
                 "mtime": time.strftime("%Y-%m-%d %H:%M", time.localtime(os.path.getmtime(os.path.join(d, "capture.json"))))}
            try:
                _, e["args"] = parse_session_cmd(_read(os.path.join(d, "session_cmd.txt")) or "", d)
            except ValueError as ex:
                e["args_error"] = str(ex)
            e["result"] = self.status(n)
            out.append(e)
        return out

    def status(self, name):
        st = None
        try:
            with open(os.path.join(self._vdir(name), "status.json"), encoding="utf-8") as f:
                st = json.load(f)
        except (OSError, ValueError):
            pass
        j = self.jobs.get(name)
        if st and st.get("state") == "running" and not (j and j.is_alive()):
            st["state"] = "interrupted"
        return st

    def _save(self, name, st):
        p = os.path.join(self._vdir(name), "status.json")
        with open(p + ".tmp", "w", encoding="utf-8") as f:
            json.dump(st, f, ensure_ascii=False, indent=1)
        os.replace(p + ".tmp", p)

    def start(self, name, captures_dir, python, engine_dir, dbs=None):
        if not NAME_RX.match(name or ""):
            raise ValueError("无效的采集名")
        cdir = os.path.join(captures_dir, name)
        if not os.path.isfile(os.path.join(cdir, "capture.json")):
            raise ValueError("采集不存在")
        args, info = parse_session_cmd(_read(os.path.join(cdir, "session_cmd.txt")) or "", cdir)
        with self.lock:
            j = self.jobs.get(name)
            if j and j.is_alive():
                raise ValueError("正在验证中")
            vd = self._vdir(name)
            os.makedirs(vd, exist_ok=True)
            t = threading.Thread(target=self._run, args=(name, cdir, vd, args, info, python, engine_dir, dbs), daemon=True)
            self.jobs[name] = t
            self._save(name, {"state": "running", "stage": "生成地图", "started": time.strftime("%Y-%m-%d %H:%M:%S"),
                              "args": info})
            t.start()

    def _run(self, name, cdir, vd, args, info, python, engine_dir, dbs=None):
        # the engine reads the DBs the app uses (the kept HID copy when the live cache holds base-game data)
        envd = dict(os.environ)
        envd.update({k: v for k, v in (dbs or {}).items() if v})
        run = os.path.join(vd, "run")
        cj = os.path.join(vd, "compare.json")
        for p in (cj,):
            if os.path.exists(p):
                os.remove(p)
        st = {"state": "running", "stage": "生成地图", "started": time.strftime("%Y-%m-%d %H:%M:%S"), "args": info}
        log = []
        try:
            t0 = time.time()
            cmd = [python, os.path.join(engine_dir, "session.py")] + args + ["--lite", "--out", run]
            p = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=3600,
                               cwd=engine_dir, creationflags=CREATE_NO_WINDOW, env=envd)
            log.append("$ " + subprocess.list2cmdline(cmd) + "\n" + ((p.stderr or "") + (p.stdout or ""))[-3000:])
            st["gen_seconds"] = round(time.time() - t0, 1)
            if p.returncode != 0 or not os.path.isfile(os.path.join(run, "meta.json")):
                raise RuntimeError("session.py 失败（退出码 %s）" % p.returncode)
            st["stage"] = "对比"
            self._save(name, st)
            cmd = [python, os.path.join(engine_dir, "capture", "compare_capture.py"), cdir, run, "--json", cj]
            p = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=1800,
                               cwd=engine_dir, creationflags=CREATE_NO_WINDOW, env=envd)
            st["compare_output"] = (p.stdout or "")[-20000:]
            log.append("$ " + subprocess.list2cmdline(cmd) + "\n" + (p.stderr or "")[-3000:])
            res = None
            try:
                with open(cj, encoding="utf-8") as f:
                    res = json.load(f)
            except (OSError, ValueError):
                pass
            if not res:
                raise RuntimeError("对比器没有输出结果（退出码 %s）" % p.returncode)
            st.update(state="done", first=res.get("first"), counts=res.get("counts"),
                      all_equal=not res.get("first"))
        except Exception as e:  # noqa: BLE001
            st.update(state="error", error=str(e))
        st["log"] = "\n".join(log)[-8000:]
        st["finished"] = time.strftime("%Y-%m-%d %H:%M:%S")
        self._save(name, st)

    # ---------------------------------------------------------------- collect.py
    def collect(self, python, engine_dir, out_dir=None):
        with self.lock:
            if self.collect_job and self.collect_job.get("state") == "running":
                raise ValueError("正在导入中")
            self.collect_job = {"state": "running", "started": time.strftime("%H:%M:%S"), "output": ""}
            threading.Thread(target=self._collect, args=(python, engine_dir, out_dir), daemon=True).start()

    def _collect(self, python, engine_dir, out_dir=None):
        cmd = [python, os.path.join(engine_dir, "capture", "collect.py")]
        if out_dir:
            cmd += ["--out", out_dir]           # the captures dir shown on the page (never the program folder)
        try:
            p = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=900,
                               cwd=engine_dir, creationflags=CREATE_NO_WINDOW)
            self.collect_job.update(state="done", code=p.returncode, output=((p.stdout or "") + (p.stderr or ""))[-20000:])
        except Exception as e:  # noqa: BLE001
            self.collect_job.update(state="error", output=str(e))
