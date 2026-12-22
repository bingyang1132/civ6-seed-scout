"""Error reporting: exit-code texts (mapgen/procerr.py), never-empty worker error texts (roll.run_job), error
summary / failure fields of the run API, 复制诊断信息 (diag.py)."""
import json
import os
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.request

APP = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), "seedscout", "mapgen", "app")
ENGINE = os.path.dirname(APP)
sys.path.insert(0, APP)
import engine  # noqa: E402
import diag  # noqa: E402
import procerr  # noqa: E402  (mapgen/procerr.py, on sys.path through paths.py)
import roll  # noqa: E402  (mapgen/roll.py, same)

RUN_ID = "20990101-000000-abcd"


class ExitCodeTest(unittest.TestCase):
    def test_known_codes(self):
        cases = {0xC0000005: "访问违规", 0xC0000135: "缺少 DLL", 0xC0000139: "DLL 入口点", 0xC0000409: "快速失败",
                 0xC0000374: "堆损坏", 0xC0000017: "内存不足", 0xC000013A: "被中止"}
        for code, word in cases.items():
            for rc in (code, code - (1 << 32)):          # unsigned (Python on Windows) and signed (cmd) forms
                short, long_ = procerr.describe_exit(rc)
                self.assertIn(word, short, hex(code))
                self.assertIn("0x%08X" % code, short)
                self.assertIn(str(rc), long_)             # the raw code is kept
        self.assertIn("-1073741510", procerr.describe_exit(-1073741510)[1])

    def test_unknown_and_small(self):
        self.assertEqual(procerr.describe_exit(1)[0], "退出码 1")
        self.assertIn("0xC0001234", procerr.describe_exit(0xC0001234)[0])
        self.assertIn("abort", procerr.describe_exit(3)[1])

    def test_failure_text_never_empty(self):
        t = procerr.failure_text(0xC0000005, "", "")
        self.assertTrue(t.startswith("工作进程崩溃：访问违规（0xC0000005）"))
        self.assertIn("工作进程无输出直接退出，退出码 0xC0000005（3221225477）", t)
        t = procerr.failure_text(1, None, None)
        self.assertIn("无输出直接退出，退出码 1", t)
        t = procerr.failure_text(0, "", "")
        self.assertIn("没有返回结果", t.splitlines()[0])
        t = procerr.failure_text(0xC0000005, "x" * 5000, "Windows fatal exception: access violation\n" + "y" * 9000)
        self.assertIn("stderr", t)
        self.assertIn("stdout", t)
        self.assertIn("…", t)                                   # tails only
        self.assertLess(len(t), procerr.OUT_TAIL + procerr.STDOUT_TAIL + 600)
        t = procerr.failure_text(1, "", "Traceback ...\nMemoryError")
        self.assertIn("内存不足（MemoryError）", t.splitlines()[0])
        t = procerr.timeout_text(900)
        self.assertIn("超过 900 秒", t)
        self.assertIn("没有任何输出", t)

    def test_headline(self):
        self.assertEqual(procerr.headline(""), "（没有错误信息）")
        self.assertIn("访问违规", procerr.headline("worker rc=3221225477: "))
        self.assertEqual(procerr.headline("worker rc=3221225477: "), procerr.headline(procerr.failure_text(3221225477)))
        self.assertIn("缺少 DLL", procerr.headline("worker rc=-1073741515: "))
        self.assertIn("ValueError: bad", procerr.headline("worker rc=1: Traceback (most recent call last):\n  x\nValueError: bad"))
        self.assertIn("900 秒", procerr.headline("timeout after 900 s"))
        tb = "python: Traceback (most recent call last):\n  File \"a.py\", line 1\nKeyError: 'LEADER_X'\n"
        self.assertEqual(procerr.headline(tb), "Python 异常：KeyError: 'LEADER_X'")
        self.assertEqual(procerr.headline("python: Traceback (most recent call last):\nMemoryError\n"), "内存不足（MemoryError）")
        t = procerr.failure_text(0xC0000409, "", "boom")
        self.assertEqual(procerr.headline(t), t.splitlines()[0])
        self.assertLessEqual(len(procerr.headline("z" * 1000)), procerr.HEAD_MAX)


class RunJobTest(unittest.TestCase):
    """roll.run_job against real worker processes made to fail by AUTOCIV_TEST_FAIL_WORKER."""

    def job(self, mode):
        env = dict(os.environ, AUTOCIV_TEST_FAIL_WORKER=mode)
        return {"key": "k", "script": "MOD:Rivers.lua", "size": "MAPSIZE_SMALL", "human": None, "map_seed": 2,
                "game_seed": 1, "name": "n", "_environ": env}

    def run_mode(self, mode, timeout=120):
        row = roll.run_job(self.job(mode), timeout)
        self.assertEqual(row["status"], "error")
        self.assertTrue(row["error"].strip())
        return row["error"]

    def test_crash(self):
        e = self.run_mode("crash")
        self.assertTrue(e.startswith("工作进程崩溃：访问违规（0xC0000005）"), e[:200])
        self.assertIn("Windows fatal exception: access violation", e)     # faulthandler's stack in stderr
        self.assertIn("_test_failure_hook", e)

    def test_raise(self):
        e = self.run_mode("raise")
        self.assertTrue(e.startswith("python: "))
        self.assertEqual(procerr.headline(e), "Python 异常：RuntimeError: AUTOCIV_TEST_FAIL_WORKER=raise: test exception")

    def test_silent(self):
        e = self.run_mode("silent")
        self.assertIn("无输出直接退出，退出码 1", e)
        e = self.run_mode("dllexit")
        self.assertIn("缺少 DLL（0xC0000135）", e.splitlines()[0])
        self.assertIn("无输出直接退出", e)

    def test_timeout(self):
        e = self.run_mode("hang", timeout=3)
        self.assertTrue(e.startswith("超时：工作进程超过 3 秒没有完成"), e)

    def test_hook_inert(self):
        roll.os.environ.pop("AUTOCIV_TEST_FAIL_WORKER", None)
        self.assertIsNone(roll._test_failure_hook())


# Child process for ArenaTest (the arena sits at a fixed address and can be created once per process): churns
# 300 strings of 1 MB (string.rep's buffer growth makes that ~1.6 GB of arena) while the live heap stays tiny,
# prints the bytes the arena handed out.
_ARENA_CHILD = r"""
import os, sys
sys.path.insert(0, sys.argv[1])
try:
    import session                      # puts luahost/ on sys.path
    import fastcall, hks
    arena = fastcall.make_arena()
    L = hks.HksState(arena=arena)
except Exception as e:                  # no game / Havok DLL on this machine
    print("SKIP %s: %s" % (type(e).__name__, e)); sys.exit(0)
n = L.run("local n = 0 for i = 1, 300 do n = n + #string.rep('x', 1048576 + i) end return n")[0]
if getattr(arena, "c_arena", False):
    b, size, top, calls = fastcall._mgfast.arena_info()
else:
    top = arena.top
print("USED %d %d" % (top - arena.base, n))
"""


class ArenaTest(unittest.TestCase):
    """The Lua arena is a bump allocator (frees are never reused, so heap addresses repeat run to run): it has to hold
    everything a map ever allocates, not only the live heap. 0.4.3 capped it at 1 GB, and some Huge maps with
    non-default options failed with "Error: Out of memory." ."""

    def run_child(self, env):
        import subprocess
        p = subprocess.run([sys.executable, "-c", _ARENA_CHILD, ENGINE], capture_output=True, text=True,
                           encoding="utf-8", errors="replace", timeout=600, env=dict(os.environ, **env))
        out = p.stdout.strip().splitlines()
        self.assertEqual(p.returncode, 0, p.stdout[-2000:] + p.stderr[-2000:])
        if out and out[-1].startswith("SKIP"):
            self.skipTest(out[-1])
        self.assertTrue(out and out[-1].startswith("USED "), p.stdout[-2000:] + p.stderr[-2000:])
        used, n = map(int, out[-1].split()[1:])
        self.assertGreater(used, 1 << 30)            # the old cap really was exceeded
        self.assertGreater(n, 300 << 20)

    def test_churn_over_1gb_c_arena(self):
        self.run_child({})

    def test_churn_over_1gb_python_arena(self):
        self.run_child({"MAPGEN_NO_CEXT": "1"})


def _write(path, obj):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        f.write(obj if isinstance(obj, str) else json.dumps(obj, ensure_ascii=False))


def make_roll_run(runs, status="failed", code=0xC0000005, log="started\n"):
    d = os.path.join(runs, RUN_ID)
    spec = {"script": "MOD:Rivers.lua", "size": "MAPSIZE_SMALL", "workers": 2, "profile": "hid", "majors": 6,
            "city_states": 8, "seeds": {"mode": "random", "count": 4}, "filter": {},
            "paths": {"python": "C:" + "\\" + "Users" + "\\" + "alice\\py\\python.exe"}}
    _write(os.path.join(d, "run.json"), {"id": RUN_ID, "engine": "roll", "created": "2099-01-01 00:00:00",
                                         "spec": spec, "pairs": [None] * 4, "cmd": ["x", "roll.py"]})
    rows = [{"map_seed": 2, "game_seed": 1, "status": "error", "error": procerr.failure_text(0xC0000005, "", "")},
            {"map_seed": 4, "game_seed": 3, "status": "error", "error": "worker rc=3221225477: "},
            {"map_seed": 6, "game_seed": 5, "status": "error", "error": "python: Traceback (most recent call last):\nValueError: v"},
            {"map_seed": 8, "game_seed": 7, "status": "error", "error": ""}]
    _write(os.path.join(d, "results.jsonl"), "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows))
    _write(os.path.join(d, "state.json"), {"status": status, "code": code})
    _write(os.path.join(d, "roll.log"), log)
    return d


class RunApiFieldsTest(unittest.TestCase):
    def test_summary_and_failure(self):
        with tempfile.TemporaryDirectory() as runs:
            make_roll_run(runs, log="line1\nTraceback (most recent call last):\nOSError: disk\n")
            eng = engine.RollEngine(runs)
            out = eng.poll(RUN_ID)
            es = out["progress"]["error_summary"]
            self.assertEqual(es["n"], 4)
            self.assertEqual(es["groups"][0]["count"], 2)          # the two access violations, old and new format
            self.assertIn("访问违规", es["groups"][0]["head"])
            self.assertEqual(es["latest"]["tag"], "m8_g7")
            for r in out["rows"]:
                self.assertTrue(r["error"].strip())
                self.assertTrue(r["error_head"].strip())
            f = out["run"]["failure"]
            self.assertIn("roll.py 意外退出", f["head"])
            self.assertIn("访问违规", f["head"])
            self.assertIn("OSError: disk", f["head"])
            self.assertIn("roll.log", f["text"])
            self.assertEqual(f["code"], 0xC0000005)

    def test_failure_empty_log(self):
        with tempfile.TemporaryDirectory() as runs:
            make_roll_run(runs, code=1, log="")
            f = engine.RollEngine(runs).poll(RUN_ID)["run"]["failure"]
            self.assertIn("roll.log 是空的", f["text"])

    def test_no_errors(self):
        self.assertIsNone(engine.error_summary([{"status": "pass"}]))

    def test_local_engine_step_error(self):
        e = str(engine.LocalEngine._step_error("session.py", 3221225477, "", False, 1800))
        self.assertTrue(e.startswith("session.py 崩溃：访问违规（0xC0000005）"), e)
        self.assertIn("无输出直接退出", e)
        e = str(engine.LocalEngine._step_error("session.py", 1, "abc\n[1/2] x", True, 1800))
        self.assertTrue(e.startswith("超时：session.py 超过 1800 秒"), e)
        self.assertIn("[1/2] x", e)
        rows = engine.decorate_rows([{"status": "error", "error": None}, {"status": "pass"}])
        self.assertTrue(rows[0]["error"] and rows[0]["error_head"])
        self.assertNotIn("error_head", rows[1])


class RunStateTest(unittest.TestCase):
    def test_all_errors_is_failed(self):
        with tempfile.TemporaryDirectory() as runs:
            make_roll_run(runs, status="done", code=0)
            eng = engine.RollEngine(runs)
            run = eng.poll(RUN_ID)["run"]
            self.assertEqual(run["status"], "failed")
            self.assertTrue(run["failure"]["all_errors"])
            self.assertIn("全部 4 张都出错", run["failure"]["head"])
            self.assertIn("访问违规", run["failure"]["head"])
            lst = engine.Engines(runs, ENGINE).list_runs()
            self.assertEqual(lst[0]["status"], "failed")

    def test_one_good_row_is_done(self):
        rows = [{"tag": "a", "status": "error"}, {"tag": "b", "status": "fail"}]
        self.assertEqual(engine.derive_status("done", rows), "done")
        self.assertEqual(engine.derive_status("stopped", rows[:1]), "stopped")
        self.assertEqual(engine.derive_status("done", rows[:1]), "failed")

    def test_latest_per_tag(self):
        rows = [{"tag": "a", "status": "error"}, {"tag": "b", "status": "pass"}, {"tag": "a", "status": "fail"}]
        self.assertEqual(engine.latest_per_tag(rows), [{"tag": "a", "status": "fail"}, {"tag": "b", "status": "pass"}])

    def test_stop_artifacts_dropped(self):
        with tempfile.TemporaryDirectory() as runs:
            d = make_roll_run(runs, status="stopped")
            n = engine.RollEngine._drop_stop_errors(d, 2)
            self.assertEqual(n, 2)
            self.assertEqual(len(engine.RollEngine(runs).poll(RUN_ID)["rows"]), 2)
            self.assertEqual(engine.RollEngine._drop_stop_errors(d, 2), 0)

    def test_resume_retries_errors(self):
        with tempfile.TemporaryDirectory() as runs:
            make_roll_run(runs, status="stopped")
            eng = engine.RollEngine(runs)
            got = []
            eng._spawn = lambda run_id, d, cmd, spec=None: got.append(cmd)
            eng.resume(RUN_ID)
            self.assertEqual(got[0][-1], "--retry-errors")
            self.assertEqual(got[0].count("--retry-errors"), 1)


class SqlitePathTest(unittest.TestCase):
    """'#' and '%' in a folder name must not break the read-only sqlite URI (file:...?mode=ro)."""

    def test_special_chars(self):
        import sqlite3
        import env
        with tempfile.TemporaryDirectory() as tmp:
            d = os.path.join(tmp, "a#b%20c")
            os.makedirs(d)
            p = os.path.join(d, "x.sqlite")
            c = sqlite3.connect(p)
            c.execute("create table t (v)")
            c.execute("insert into t values (7)")
            c.commit()
            c.close()
            c = env.connect_ro(p)
            try:
                self.assertEqual(c.execute("select v from t").fetchone()[0], 7)
                with self.assertRaises(sqlite3.OperationalError):        # really read-only
                    c.execute("insert into t values (8)")
            finally:
                c.close()
            import gamedata
            c = gamedata._ro(p)
            self.assertEqual(c.execute("select v from t").fetchone()[0], 7)
            c.close()

    def test_no_unescaped_uri_left(self):
        top = os.path.dirname(ENGINE)
        dirs = [ENGINE] + [os.path.join(ENGINE, x) for x in ("app", "scout", "setup", "capture")] + \
            [os.path.join(top, "luahost"), os.path.join(top, "native")]
        bad = []
        for dp in dirs:                                   # the shipped Python folders (not recursive)
            if not os.path.isdir(dp):
                continue
            for fn in os.listdir(dp):
                if fn.endswith(".py") and fn != "env.py":
                    with open(os.path.join(dp, fn), encoding="utf-8", errors="replace") as f:
                        if "mode=ro" in f.read():
                            bad.append(os.path.join(dp, fn))
        self.assertEqual(bad, [])


class DiagTest(unittest.TestCase):
    def test_strip_user(self):
        p = "C:" + "\\" + "Users" + "\\" + "alice"
        t = diag.strip_user("a %s\\AppData\\x b %s/Docs c %s" % (p, p.replace("\\", "/"), p.replace("\\", "\\\\")))
        self.assertNotIn("alice", t)
        self.assertIn("%USERPROFILE%\\AppData\\x", t)
        up = os.environ.get("USERPROFILE")
        if up:
            self.assertNotIn(up.lower(), diag.strip_user("x " + up + "\\y").lower())

    def test_report(self):
        with tempfile.TemporaryDirectory() as runs:
            d = make_roll_run(runs)
            eng = engine.RollEngine(runs)
            out = eng.poll(RUN_ID)
            meta = engine._read_json(os.path.join(d, "run.json"))
            t = diag.run_report("9.9.9", "roll", out, meta, {"fields": {}, "info": {"profile": "hid"}},
                                failure=out["run"]["failure"], log_text=eng.log_text(d))
            for want in ("9.9.9", "Windows", "Python", "MOD:Rivers.lua", "MAPSIZE_SMALL", "并行 2", "访问违规",
                         "ValueError: v", "roll.log"):
                self.assertIn(want, t)
            self.assertNotIn("alice", t)
            self.assertIn("%USERPROFILE%\\py\\python.exe", t)


class DiagApiTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        os.environ["AUTOCIV_ROLLER_HOME"] = cls.tmp.name
        import server
        cls.server = server
        cls.httpd = server.make_server(0)
        cls.port = cls.httpd.server_address[1]
        threading.Thread(target=cls.httpd.serve_forever, daemon=True).start()
        make_roll_run(os.path.join(cls.tmp.name, "runs"))

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()
        cls.httpd.server_close()
        cls.tmp.cleanup()

    def get(self, path):
        with urllib.request.urlopen("http://127.0.0.1:%d%s" % (self.port, path), timeout=120) as r:
            return json.loads(r.read())

    def test_run_fields(self):
        j = self.get("/api/runs/" + RUN_ID)
        self.assertEqual(j["run"]["status"], "failed")
        self.assertIn("访问违规", j["run"]["failure"]["head"])
        self.assertEqual(j["progress"]["error_summary"]["n"], 4)
        self.assertTrue(all(r.get("error_head") for r in j["rows"]))

    def test_diag(self):
        t = self.get("/api/runs/%s/diag" % RUN_ID)["text"]
        self.assertIn(self.server.VERSION, t)
        self.assertIn("访问违规", t)
        self.assertNotIn("alice", t)
        up = os.environ.get("USERPROFILE")
        if up:
            self.assertNotIn(up.lower(), t.lower())

    def test_diag_bad_id(self):
        try:
            self.get("/api/runs/..%5cx/diag")
            self.fail("expected HTTP 400")
        except urllib.error.HTTPError as e:
            self.assertEqual(e.code, 400)


if __name__ == "__main__":
    unittest.main()
