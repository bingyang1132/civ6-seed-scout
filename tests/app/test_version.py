"""Game build check without loading the DLL (native/gamecore_host.build_hash_of_file on a synthetic PE file),
the Chinese messages and run refusal of a wrong build, Harmony in Diversity version parsing / notes."""
import hashlib
import json
import os
import struct
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from unittest import mock

APP = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), "seedscout", "mapgen", "app")
sys.path.insert(0, APP)
import detect  # noqa: E402

gch = detect._build_checker()   # native/gamecore_host.py next to mapgen/


def check_offsets():
    """The checked image offsets, in hash order (recorded through build_hash itself)."""
    offs = []
    gch.build_hash(lambda r: offs.append(r) or b"\0" * gch.CHECK_LEN)
    return offs


def synthetic_pe(path, sections, fill):
    """Minimal PE-like file: MZ header, PE signature, COFF header, an empty optional header of 0xF0 bytes and the
    section table; sections = [(virtual_address, virtual_size, raw_size, raw_ptr)], fill(raw_ptr, raw_size) -> bytes."""
    pe = 0x80
    opt = 0xF0
    head = bytearray(pe + 24 + opt + 40 * len(sections))
    head[0:2] = b"MZ"
    struct.pack_into("<I", head, 0x3C, pe)
    head[pe:pe + 4] = b"PE\0\0"
    struct.pack_into("<HH", head, pe + 4, 0x8664, len(sections))
    struct.pack_into("<H", head, pe + 20, opt)
    for i, (va, vsize, rsize, rptr) in enumerate(sections):
        o = pe + 24 + opt + 40 * i
        head[o:o + 8] = b".s%d" % i + b"\0" * (8 - len(b".s%d" % i))
        struct.pack_into("<IIII", head, o + 8, vsize, va, rsize, rptr)
    end = max([len(head)] + [rp + rs for _va, _vs, rs, rp in sections])
    data = bytearray(end)
    data[:len(head)] = head
    for _va, _vs, rs, rp in sections:
        data[rp:rp + rs] = fill(rp, rs)
    with open(path, "wb") as f:
        f.write(bytes(data))
    return bytes(data)


def noise(rp, n):
    out = b""
    i = 0
    while len(out) < n:
        out += hashlib.sha256(b"%d:%d" % (rp, i)).digest()
        i += 1
    return out[:n]


class PeHashTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.offs = check_offsets()
        lo, hi = min(self.offs), max(self.offs) + gch.CHECK_LEN
        self.va = lo & ~0xFFF
        self.raw = ((hi - self.va) + 0xFFF) & ~0xFFF
        self.ptr = 0x1400                       # file position differs from the image offset

    def test_offsets_mapped_through_section_table(self):
        p = os.path.join(self.tmp.name, "a.dll")
        # a first section below the checked range, then the one holding every checked offset
        data = synthetic_pe(p, [(0x1000, 0x400, 0x400, 0x1000), (self.va, self.raw + 0x2000, self.raw, self.ptr)], noise)
        want = gch.build_hash(lambda r: data[self.ptr + r - self.va:self.ptr + r - self.va + gch.CHECK_LEN])
        self.assertEqual(gch.build_hash_of_file(p), want)
        # same bytes as one long manual sha256 over the 16-byte slices, in CHECK order
        manual = hashlib.sha256(b"".join(data[self.ptr + r - self.va:self.ptr + r - self.va + 16]
                                         for r in self.offs)).hexdigest()
        self.assertEqual(want, manual)
        self.assertFalse(gch.build_ok(want))     # synthetic bytes are not the supported build
        self.assertTrue(gch.build_ok(gch.CHECK_SHA256))

    def test_offset_outside_sections(self):
        p = os.path.join(self.tmp.name, "b.dll")
        synthetic_pe(p, [(0x1000, 0x400, 0x400, 0x1000)], noise)
        with self.assertRaises(ValueError):
            gch.build_hash_of_file(p)
        # virtual size covers the offsets but the raw data does not (zero-filled in memory, not in the file)
        synthetic_pe(p, [(self.va, self.raw, 0x100, self.ptr)], noise)
        with self.assertRaises(ValueError):
            gch.build_hash_of_file(p)

    def test_not_a_pe(self):
        p = os.path.join(self.tmp.name, "c.dll")
        with open(p, "wb") as f:
            f.write(b"hello" * 100)
        with self.assertRaises(ValueError):
            gch.build_hash_of_file(p)
        with self.assertRaises(OSError):
            gch.build_hash_of_file(os.path.join(self.tmp.name, "missing.dll"))

    def test_detect_on_synthetic_dll(self):
        # the real checker through detect.gamecore_build: a PE of another build -> mismatch; a damaged file too
        game = os.path.join(self.tmp.name, "game")
        dll = os.path.join(game, "DLC", "Expansion2", "Binaries", "Win64", "GameCore_XP2_FinalRelease.dll")
        os.makedirs(os.path.dirname(dll))
        synthetic_pe(dll, [(self.va, self.raw, self.raw, self.ptr)], noise)
        detect._BUILD_CACHE.clear()
        self.assertEqual(detect.gamecore_build(game)["status"], "mismatch")
        with open(dll, "wb") as f:
            f.write(b"MZ" + b"\0" * 10)
        b = detect.gamecore_build(game)
        self.assertEqual(b["status"], "mismatch")
        self.assertTrue(b["error"])
        self.assertEqual(detect.gamecore_build(os.path.join(self.tmp.name, "nogame"))["status"], "nogame")


class MessageTest(unittest.TestCase):
    def test_messages(self):
        m = detect.build_message({"status": "mismatch"}, "1.0.11.20", "Steam")
        self.assertIn("游戏版本不是刷图器适配的 1.0.12.74（检测到 1.0.11.20）", m)
        self.assertIn("不要选测试分支", m)
        self.assertIn("Epic", detect.build_message({"status": "mismatch"}, "1.0.11.20", "Epic"))
        self.assertIn("没能读出游戏程序版本", detect.build_message({"status": "mismatch"}, None))
        self.assertIn("验证游戏文件完整性", detect.build_message({"status": "mismatch"}, "1.0.12.74"))
        self.assertIn("没有找到游戏核心文件", detect.build_message({"status": "missing", "dll": "X.dll"}, None))
        self.assertIn("读不到", detect.build_message({"status": "error", "dll": "X.dll", "error": "e"}, None))
        self.assertIsNone(detect.build_message({"status": "ok"}, "1.0.12.74"))
        self.assertIsNone(detect.build_message({"status": "nogame"}, None))

    def test_blocks_run(self):
        self.assertTrue(detect.build_blocks_run({"status": "mismatch"}))
        self.assertTrue(detect.build_blocks_run({"status": "missing"}))
        self.assertFalse(detect.build_blocks_run({"status": "ok"}))
        self.assertFalse(detect.build_blocks_run({"status": "error"}))
        self.assertFalse(detect.build_blocks_run({"status": "nogame"}))
        with mock.patch.dict(os.environ, {"AUTOCIV_SKIP_BUILD_CHECK": "1"}):
            self.assertFalse(detect.build_blocks_run({"status": "mismatch"}))
            self.assertTrue(detect.build_blocks_run({"status": "missing"}))


class HidVersionTest(unittest.TestCase):
    def test_version_tuple(self):
        self.assertEqual(detect.version_tuple("2.2"), (2, 2))
        self.assertEqual(detect.version_tuple(" v2.10.1 "), (2, 10, 1))
        self.assertIsNone(detect.version_tuple("abc"))
        self.assertIsNone(detect.version_tuple(None))
        self.assertIsNone(detect.version_tuple(""))

    def test_notes(self):
        with tempfile.TemporaryDirectory() as hid:
            os.makedirs(os.path.join(hid, "Maps", "Utility"))
            c = detect.hid_version_check(hid, "2.2")
            self.assertEqual((c["status"], c["notes"]), ("verified", []))
            c = detect.hid_version_check(hid, "2.2.0")
            self.assertEqual(c["status"], "verified")
            c = detect.hid_version_check(hid, "2.3")
            self.assertEqual(c["status"], "newer")
            self.assertIn("版本 2.3 比对比过的 2.2 新", c["version_note"])      # a hint, not a reminder
            self.assertEqual(c["notes"], [])
            c = detect.hid_version_check(hid, "2.1")
            self.assertEqual(c["status"], "older")
            self.assertIn("2.1", c["version_note"])
            self.assertEqual(c["notes"], [])
            c = detect.hid_version_check(hid, "dev")
            self.assertEqual((c["status"], c["notes"]), ("unknown", []))
            with open(os.path.join(hid, "Maps", "Utility", "x.lua"), "w", encoding="utf-8") as f:
                f.write("if math.random(3) == 1 then end  -- math.random(9)\n-- math.random(5)\nlocal y = math.random (1, 2)\n")
            c = detect.hid_version_check(hid, "2.2")
            self.assertEqual(c["math_random"], 2)
            self.assertEqual(len(c["notes"]), 1)
            self.assertIn("2 处 math.random", c["notes"][0])
        self.assertEqual(detect.hid_version_check("", "2.2")["notes"], [])


class RunRefusalTest(unittest.TestCase):
    """POST /api/runs (and resume / capture validation) is refused with HTTP 400 and the Chinese message while the
    game build is wrong or its DLL is missing."""

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        os.environ["AUTOCIV_ROLLER_HOME"] = cls.tmp.name
        import server
        cls.server = server
        cls.httpd = server.make_server(0)
        cls.port = cls.httpd.server_address[1]
        threading.Thread(target=cls.httpd.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()
        cls.httpd.server_close()
        cls.tmp.cleanup()

    def post(self, path, body):
        r = urllib.request.Request("http://127.0.0.1:%d%s" % (self.port, path), data=json.dumps(body).encode(),
                                   headers={"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(r, timeout=60) as resp:
                return resp.status, json.loads(resp.read())
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read())

    def fake_env(self, build, version="1.0.11.20"):
        env = {"fields": {}, "warnings": [],
               "info": {"game_build": build, "game_version": version, "platform": "Steam", "profile": "hid"}}
        return mock.patch.object(self.server.APP, "env", lambda refresh=False: env)

    def _msg(self, j):
        return j.get("error") or j.get("message") or json.dumps(j, ensure_ascii=False)

    def test_mismatch_refused(self):
        with self.fake_env({"status": "mismatch", "dll": "X.dll"}):
            code, j = self.post("/api/runs", {"request": {}})
            self.assertEqual(code, 400)
            self.assertIn("游戏版本不是刷图器适配的 1.0.12.74（检测到 1.0.11.20）", self._msg(j))
            code, j = self.post("/api/runs/20990101-000000-abcd/resume", {})
            self.assertEqual(code, 400)
            self.assertIn("1.0.12.74", self._msg(j))
            code, j = self.post("/api/captures/x/validate", {})
            self.assertEqual(code, 400)
            self.assertIn("1.0.12.74", self._msg(j))

    def test_missing_refused(self):
        with self.fake_env({"status": "missing", "dll": "X.dll"}, None):
            code, j = self.post("/api/runs", {"request": {}})
            self.assertEqual(code, 400)
            self.assertIn("没有找到游戏核心文件", self._msg(j))

    def test_ok_not_refused_by_build(self):
        with self.fake_env({"status": "ok", "dll": "X.dll"}, "1.0.12.74"):
            self.server.APP.require_game_build()       # no exception
        with self.fake_env({"status": "error", "dll": "X.dll", "error": "e"}, None):
            self.server.APP.require_game_build()       # unknown build: a reminder only


if __name__ == "__main__":
    unittest.main()
