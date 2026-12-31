"""自动抽检: savemap.py (the map in a first-turn save), autocheck.py (what is compared, when, what is said) and the question
asked before a batch when map files are newer than the last game. Saves are built here; the last class uses real captures
(development tree, or AUTOCIV_REPO = its folder) and is skipped without them."""
import io
import json
import os
import random
import shutil
import sqlite3
import struct
import subprocess
import sys
import tarfile
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
import zlib
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
for _p in (os.path.dirname(HERE), os.path.join(HERE, "..", "..", "seedscout", "mapgen", "app")):
    if os.path.isfile(os.path.join(_p, "autocheck.py")):
        sys.path.insert(0, os.path.abspath(_p))
        break

import numpy as np  # noqa: E402

import autocheck  # noqa: E402
import engine as engine_mod  # noqa: E402
import gamecfg  # noqa: E402
import mapfp  # noqa: E402
import savemap  # noqa: E402
import server  # noqa: E402
from gamecfg import key  # noqa: E402

HID = autocheck.engine_env.HID_GUID
W, H = 20, 12
TERRAINS, FEATURES = ["TERRAIN_A", "TERRAIN_B", "TERRAIN_SEA"], ["FEATURE_WOODS", "FEATURE_REEF"]
RESOURCES, CONTINENTS, HUT = ["RESOURCE_IRON", "RESOURCE_WHEAT"], ["CONTINENT_X", "CONTINENT_Y"], "IMPROVEMENT_GOODY_HUT"


# ------------------------------------------------------------------ a save, written
def group(items, array=False):
    out = [struct.pack("<I", len(items))]
    for k, v in (((None, v) for v in items) if array else items.items()):
        out.append(b"" if array else struct.pack("<I", key(k) if isinstance(k, str) else k))
        if isinstance(v, dict):
            out.append(struct.pack("<III", 10, 0x05000000, 0) + group(v))
        elif isinstance(v, list):
            out.append(struct.pack("<III", 11, 0x11000000, 0) + group(v, True))
        elif isinstance(v, str):
            raw = v.encode("utf-8") + b"\0"
            out.append(struct.pack("<III", 5, 0x21000000 | len(raw), 1) + raw)
        else:
            out.append(struct.pack("<IIII", 2, 0, 0, v & 0xFFFFFFFF))
    return b"".join(out)


def make_map(seed=1):
    r = random.Random(seed)
    some = lambda names, p: key(r.choice(names)) if r.random() < p else savemap.NONE  # noqa: E731
    m = {"w": W, "h": H, **{k: [] for k in savemap.LAYERS}}
    for i in range(W * H):
        res = some(RESOURCES, .2)
        for k, v in (("terrain", key(TERRAINS[i % 3])), ("feature", some(FEATURES, .3)), ("continent", some(CONTINENTS, .7)),
                     ("resource", res), ("resource_count", r.randint(1, 5) if res != savemap.NONE else 0),
                     ("improvement", key(HUT) if i % 50 == 7 else savemap.NONE), ("start", int(i % 60 == 20))):
            m[k].append(v)
        for k in savemap.LAYERS:
            if k.startswith(("river", "cliff")):
                m[k].append(int(r.random() < .1))
    return m


def plot_bytes(m, owned=()):
    out = [savemap.MARK, struct.pack("<I", m["w"] * m["h"]), bytes(12)]
    for i in range(m["w"] * m["h"]):
        g = lambda k: m[k][i]  # noqa: B023, E731
        b, extra = bytearray(43), i % 3
        struct.pack_into("<II", b, 0, g("terrain"), g("feature"))
        struct.pack_into("<I", b, 10, g("continent"))
        struct.pack_into("<IB", b, 15, g("resource"), g("resource_count"))
        struct.pack_into("<I", b, 21, g("improvement"))
        b[36] = g("river_w") << 6 | g("river_nw") << 7 | g("river_ne") << 5 | g("start") << 3
        b[37] = g("cliff_w") << 1 | g("cliff_nw") << 2 | g("cliff_ne") | (0x40 if i in owned else 0)
        struct.pack_into("<I", b, 39, extra)
        out.append(bytes(b) + bytes(4 + 20 * extra if extra else 0) + (bytes(17) if i in owned else b""))
        out.append(bytes(12) if i < m["w"] * m["h"] - 1 else struct.pack("<III", 1, m["w"], m["h"]))
    return b"".join(out)


def frames(state, size=65536):
    z = zlib.compressobj()
    raw = z.compress(state) + z.flush(zlib.Z_SYNC_FLUSH)
    return b"".join(struct.pack("<I", len(raw[i:i + size])) + raw[i:i + size] for i in range(0, len(raw), size))


def make_save(m, turn=1, owned=(), state=None, frame=65536, saved=None, game=(), maps=(), mods=(HID,), era="ERA_ANCIENT", second=True):
    def player(i, kind, civ, leader, status):
        return {"PLAYER_ID": i, "SLOT_STATUS": status, "CIVILIZATION_LEVEL_TYPE_NAME": "CIVILIZATION_LEVEL_" + kind,
                **({"CIVILIZATION_TYPE_NAME": civ, "LEADER_TYPE_NAME": leader} if civ else {})}

    def cfg(final):
        g = {"RULESET": gamecfg.RULESET, "GAME_SYNC_RANDOM_SEED": 77, "CITY_STATE_COUNT": 1, **dict(game)}
        g[gamecfg.K_MODS] = [{gamecfg.K_MOD_ID: x} for x in mods]
        c = {gamecfg.K_MAP: {"MAP_SCRIPT": "Rivers.lua", "MAP_SIZE": key("MAPSIZE_DUEL"), "RANDOM_SEED": 78, **dict(maps)},
             gamecfg.K_GAME: g, 1: player(0, "FULL_CIV", "CIVILIZATION_ROME", "LEADER_TRAJAN", 3),
             2: player(1, "FULL_CIV", *(("CIVILIZATION_KONGO", "LEADER_MVEMBA") if final else (None, None)), 1)}
        if final:
            c[3] = player(2, "CITY_STATE", "CIVILIZATION_GENEVA", "LEADER_MINOR_CIV_GENEVA", 1)
        return group(c)
    a = {savemap.K_TURN: turn, savemap.K_ERA: era, savemap.K_SAVED: int(saved or time.time())}
    out = b"CIV6\1\0\0\0" + group(a) + struct.pack("<II", 16, 1) + group({}) + struct.pack("<I", 1) + cfg(True)
    if second:
        out += struct.pack("<4I", 1, 0, 1, 0) + group({}) + cfg(False)
    rnd = random.Random(3).randbytes(5000)
    return out + frames(rnd + plot_bytes(m, owned) + rnd if state is None else state, frame) + b"\0" * 40


def read(data):
    return savemap.read_map(data, savemap.head(data)["end"])


class SaveMap(unittest.TestCase):
    def test_round_trip(self):
        m = make_map()
        for kw in ({}, {"frame": 700}, {"second": False}):
            self.assertEqual(read(make_save(m, **kw)), m)

    def test_head(self):
        h = savemap.head(make_save(make_map(), saved=1798592477))
        self.assertEqual((h["turn"], h["saved"], h["era"]), (1, 1798592477, "ERA_ANCIENT"))
        self.assertEqual((h["game"]["game_seed"], h["game"]["map_seed"], h["game"]["script"]), (77, 78, "Rivers.lua"))
        self.assertEqual(h["players"]["majors"][1], {"civ": "CIVILIZATION_KONGO", "leader": "LEADER_MVEMBA"})
        self.assertEqual(h["players"]["ids"], {"majors": [0, 1], "minors": [2]})
        self.assertEqual((h["setup"]["leader"], h["setup"]["ai_leaders"]), ("LEADER_TRAJAN", [None]))
        self.assertIsNone(savemap.head(make_save(make_map(), second=False))["setup"])

    def test_city_already_founded(self):
        with self.assertRaisesRegex(savemap.SaveError, "已经建了城"):
            read(make_save(make_map(), owned=(130, 131)))

    def test_truncated(self):
        d = make_save(make_map())
        for n in list(range(0, len(d) - 3500, 97)) + [7, 8, 9]:
            with self.assertRaises(savemap.SaveError, msg=n):
                read(d[:n])

    def test_corrupt(self):
        """Any damage ends in a SaveError or in a map of the right shape, never in another exception."""
        d, r = make_save(make_map()), random.Random(5)
        for _ in range(400):
            b = bytearray(d)
            for _ in range(r.choice((1, 3, 40))):
                b[r.randrange(len(b))] = r.randrange(256)
            try:
                m = read(bytes(b))
            except savemap.SaveError:
                continue
            self.assertTrue(all(len(m[k]) == m["w"] * m["h"] for k in savemap.LAYERS))
        for junk in (b"", b"CIV6\1\0\0\0", b"CIV6\1\0\0\0" + b"\xff" * 4000, r.randbytes(5000)):
            with self.assertRaises(savemap.SaveError):
                read(junk)

    def test_damaged_plots(self):
        """A wrong size, a wrong number and a wrong record length are noticed by the size behind the plots."""
        good = plot_bytes(make_map())
        for at, v in ((len(good) - 8, 21), (12, W * H - 1), (12, 0xFFFFFFFF), (28 + 39, 2), (28 + 39, 0x7FFFFFFF)):
            b = bytearray(good)
            struct.pack_into("<I", b, at, v)
            with self.assertRaises(savemap.SaveError):
                read(make_save(make_map(), state=bytes(b) + bytes(4000)))
        # the same words by chance before the plots do no harm
        self.assertEqual(read(make_save(make_map(), state=savemap.MARK + bytes(9) + savemap.MARK + b"\xff" * 9 + good)), make_map())

    def test_huge(self):
        bomb = make_save(make_map(), state=bytes(savemap.MAX_STATE + (8 << 20)))      # 56 MB of zeros in 60 kB
        self.assertLess(len(bomb), 200000)
        t = time.time()
        with self.assertRaises(savemap.SaveError):
            read(bomb)
        self.assertLess(time.time() - t, 20)
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "x.Civ6Save")
            with open(p, "wb") as f:
                f.truncate(savemap.MAX_FILE + 1)
            with self.assertRaisesRegex(savemap.SaveError, "太大"):
                savemap.load(p)
            with self.assertRaises(savemap.SaveError):
                savemap.read_head(p)


class Compare(unittest.TestCase):
    def layers(self, change, **kw):
        a, b = make_map(), make_map()
        change(b)
        r = autocheck.compare_maps(a, b, **kw)
        return {x["key"]: x["n"] for x in r["layers"] if x["n"]}, r

    def test_each_layer(self):
        self.assertEqual(self.layers(lambda m: None)[0], {})
        for k, group_key in (("terrain", "terrain"), ("feature", "feature"), ("resource", "resource"), ("resource_count", "resource"),
                             ("continent", "continent"), ("improvement", "improvement"), ("river_nw", "river"), ("cliff_ne", "cliff")):
            def change(m):
                m[k][45] ^= 1       # noqa: B023
            bad, r = self.layers(change)
            self.assertEqual(bad, {group_key: 1}, k)
            self.assertEqual(next(x["at"] for x in r["layers"] if x["n"]), [[5, 2]])

    def test_start_moved(self):
        def move(m):
            m["start"][20], m["start"][21] = 0, 1
        self.assertEqual(self.layers(move)[0], {"start": 1})

    def test_villages_taken(self):
        game, ours = make_map(), make_map()
        game["improvement"][7] = savemap.NONE
        self.assertEqual(autocheck.compare_maps(game, ours, True)["huts_taken"], 1)
        self.assertFalse(any(x["n"] for x in autocheck.compare_maps(game, ours, True)["layers"]))
        self.assertTrue(any(x["n"] for x in autocheck.compare_maps(game, ours, False)["layers"]))
        self.assertTrue(any(x["n"] for x in autocheck.compare_maps(ours, game, True)["layers"]))     # one too many is no such case

    def test_size(self):
        ours = dict(make_map(), w=H, h=W)
        self.assertEqual([x["key"] for x in autocheck.compare_maps(make_map(), ours)["layers"]], ["size"])

    def test_players(self):
        a = savemap.head(make_save(make_map()))["players"]
        b = json.loads(json.dumps(a))
        b["minors"][0]["leader"] = "ANOTHER"             # city states: the civilization decides
        self.assertEqual(autocheck.compare_players(a, b), [])
        b["majors"][1]["leader"] = "LEADER_X"
        self.assertEqual(autocheck.compare_players(a, b), [1])


# ------------------------------------------------------------------ the check with a stand-in for the server's App
class FakeApp:
    def __init__(self, root):
        self.home, self.saves = os.path.join(root, "home"), os.path.join(root, "Saves")
        os.makedirs(os.path.join(self.saves, "Single", "auto", "prev"))
        os.makedirs(self.home)
        self.hid = os.path.join(root, "Mods", "HD")
        os.makedirs(os.path.join(self.hid, "Maps"))
        self.lua = os.path.join(self.hid, "Maps", "Rivers.lua")
        with open(self.lua, "w") as f:
            f.write("-- map\n")
        self.db = os.path.join(root, "g.sqlite")
        con = sqlite3.connect(self.db)
        for t, col, names in (("Terrains", "TerrainType", TERRAINS), ("Features", "FeatureType", FEATURES), ("Resources", "ResourceType", RESOURCES),
                              ("Improvements", "ImprovementType", [HUT]), ("Continents", "ContinentType", CONTINENTS)):
            con.execute("create table %s (%s text)" % (t, col))
            con.executemany("insert into %s values (?)" % t, [(n,) for n in names])
        con.commit()
        con.close()
        self.cfg, self._env_t, self.refreshed, self.post = {}, time.time(), 0, "auto"
        vals = {"engine_dir": root, "python_exe": "py", "mods_dir": os.path.dirname(self.hid), "gameplay_db": self.db, "config_db": self.db,
                "game_dir": "", "workshop_dir": "", "user_dir": ""}
        self._env = {"fields": {k: {"ok": True, "value": v, "source": "auto", "label": k} for k, v in vals.items()},
                     "info": {"profile": "hid", "hid_dir": self.hid, "enabled_mod_ids": [HID], "map_mods": [],
                              "map_fp": {"profile": "hid", "maps": "11111111", "post": {}, "data": "22222222", "auto": [], "state": "verified"}}}

    def env(self, refresh=False):
        self.refreshed += bool(refresh)
        self._env_t = time.time()
        return self._env

    def meta(self):
        return {"scripts": [{"script": "MOD:Rivers.lua", "file": "Rivers.lua", "zh": "千河", "options": [
                    {"id": "rainfall", "zh": "降雨", "default": 2, "values": [{"value": 1}, {"value": 2}]}]}],
                "sizes": [{"type": "MAPSIZE_DUEL", "zh": "对决"}]}

    def p(self, k):
        return self._env["fields"][k]["value"]

    def saves_dir(self):
        return self.saves

    def require_game_build(self):
        pass

    require_profile_data = require_game_build

    def post_mods_setting(self, _env):
        return self.post


def write_lite(out, m):
    """What session.py --lite leaves behind for the map m."""
    os.makedirs(out, exist_ok=True)
    g = {k: np.array(m[k]) for k in ("resource_count",) + autocheck.litemap.EDGE_KEYS}
    for k, names in (("terrain", TERRAINS), ("feature", FEATURES), ("resource", RESOURCES), ("continent", CONTINENTS), ("improvement", [HUT])):
        idx = {key(n): i for i, n in enumerate(names)}
        g[k] = np.array([idx.get(v, -1) for v in m[k]], dtype=np.int32)
    np.savez(os.path.join(out, "grid.npz"), **g)
    with open(os.path.join(out, "meta.json"), "w") as f:
        json.dump({"width": m["w"], "height": m["h"], "result": {"error": None},
                   "phase2": {"start_plots": [{"plot": i} for i, v in enumerate(m["start"]) if v]}}, f)


class Check(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.app = FakeApp(self.tmp.name)
        self.ac = autocheck.AutoCheck(self.app)
        self.ours, self.players, self.calls = make_map(), None, []
        self.old = time.time() - 9000
        os.utime(self.app.lua, (self.old, self.old))
        for target, name, new in ((autocheck.AutoCheck, "_child", staticmethod(self.child)), (engine_mod, "prepare_data", lambda spec, _d: spec),
                                  (mapfp, "_file_time", os.path.getmtime),
                                  (autocheck.detect, "load_postpass_registry", lambda _d: {"supported": []})):
            p = mock.patch.object(target, name, new)
            p.start()
            self.addCleanup(p.stop)

    def child(self, cmd, env, cwd, log, timeout=0):
        self.calls.append(cmd)
        log.append("")
        if "session.py" in cmd[1]:
            if self.ours is None:
                log.append("Traceback: boom")
                return 1
            write_lite(cmd[cmd.index("--out") + 1], self.ours)
        else:
            if self.players is None:
                return 1
            engine_mod._write_json(cmd[cmd.index("-o") + 1], self.players)
        return 0

    def put(self, name="auto/AutoSave_0001.Civ6Save", t=None, m=None, **kw):
        p = os.path.join(self.app.saves, "Single", *name.split("/"))
        t = t or time.time() - 100
        with open(p, "wb") as f:
            f.write(make_save(m or make_map(), saved=t, **kw))
        os.utime(p, (t, t))
        return p

    def run_check(self, **kw):
        self.ac.kick(**kw)
        t = self.ac.thread
        if t:
            t.join(60)
        s = self.ac.status()
        self.assertFalse(s["busy"])
        json.dumps(s)
        return s

    def test_never(self):
        self.assertEqual(self.run_check()["state"], "never")
        self.put("auto/AutoSave_0002.Civ6Save", turn=2)
        self.put("second turn.Civ6Save", turn=2)
        s = self.run_check()
        self.assertEqual((s["state"], self.calls), ("never", []))
        self.assertIn("第 1 回合", s["why"])

    def test_match_and_remembered(self):
        p = self.put()
        self.players = savemap.read_head(p)["players"]
        s = self.run_check()
        self.assertEqual((s["state"], s["players"], len(self.calls)), ("match", 0, 2))
        self.assertEqual((s["game"]["map"], s["game"]["game_seed"]), ("千河", 77))
        cmd = self.calls[0]
        self.assertEqual([cmd[cmd.index(k) + 1] for k in ("--script", "--size", "--seed", "--game-seed")], ["MOD:Rivers.lua", "MAPSIZE_DUEL", "78", "77"])
        self.assertEqual(engine_mod._read_json(cmd[cmd.index("--players") + 1])["majors"][1]["leader"], "LEADER_MVEMBA")
        # not again: next look, next start of the roller, after the game moved the file to auto\prev
        self.assertEqual(self.run_check()["state"], "match")
        self.ac = autocheck.AutoCheck(self.app)
        os.replace(p, os.path.join(self.app.saves, "Single", "auto", "prev", "AutoSave_0001.Civ6Save"))
        self.assertEqual(self.run_check()["state"], "match")
        self.assertEqual(len(self.calls), 2)
        # again: asked for, or other scripts / data
        self.run_check(force=True)
        self.assertEqual(len(self.calls), 4)
        self.app._env["info"]["map_fp"]["data"] = "33333333"
        self.run_check()
        self.assertEqual(len(self.calls), 6)

    def test_players_unknown(self):
        """Without the resolver's answer nothing is said about the players."""
        self.put()
        s = self.run_check()
        self.assertEqual((s["state"], s["players"]), ("match", None))
        self.calls.clear()
        self.put(second=False, t=time.time() - 50)
        self.assertEqual((self.run_check()["players"], len(self.calls)), (None, 1))

    def test_different(self):
        self.players = savemap.read_head(self.put())["players"]
        self.ours["resource"][40:44] = [key(RESOURCES[0])] * 4
        self.ours["resource_count"][40:44] = [9] * 4
        s = self.run_check()
        self.assertEqual(s["state"], "different")
        self.assertEqual({x["key"]: x["n"] for x in s["layers"] if x["n"]}, {"resource": 4})
        self.assertTrue(any("地形相同" in c for c in s["causes"]))
        self.ours["terrain"][3] = key(TERRAINS[1])
        self.players["majors"][1]["leader"] = "LEADER_X"
        s = self.run_check(force=True)
        self.assertEqual(s["players"], 1)
        self.assertTrue(any("基础部分" in c for c in s["causes"]) and any("领袖" in c for c in s["causes"]))
        self.assertEqual(self.ac._results().popitem()[1]["state"], "different")

    def test_causes(self):
        self.put()
        self.ours["feature"][40] = key(FEATURES[self.ours["feature"][40] == key(FEATURES[0])])
        self.app._env["info"]["map_mods"] = [{"key": "k", "name": "海洋模组", "guid": HID, "supported": True},
                                             {"key": "u", "name": "未知模组", "guid": HID, "supported": False}]
        self.app._env["info"]["map_fp"].update(state="unverified", unregistered=["a/New.lua"])
        self.app.post = "none"
        c = " ".join(self.run_check()["causes"])
        for t in ("New.lua", "未知模组", "海洋模组", "还没有和游戏对比过"):
            self.assertIn(t, c)

    def test_stale(self):
        self.put()
        self.app._env["info"]["map_fp"].update(state="stale", stale_who="和而不同")
        s = self.run_check()
        self.assertEqual((s["state"], self.calls), ("incomparable", []))
        self.assertEqual((s["why"], s["stale"]), (mapfp.stale_notice("和而不同")["text"], True))

    def test_updated_after_the_game(self):
        self.put()
        os.utime(self.app.lua)
        s = self.run_check()
        self.assertEqual((s["state"], self.calls), ("incomparable", []))
        self.assertIn("和而不同在这一局之后更新过", s["why"])
        # an older version of the file time in the save counts, not that of a copied file
        os.utime(self.app.lua, (self.old, self.old))
        p = self.put(t=self.old - 5000)
        os.utime(p)
        self.assertEqual(self.run_check()["state"], "incomparable")

    def test_not_comparable(self):
        for kw, text in (({"mods": ()}, "没有启用和而不同"), ({"game": {"RULESET": "RULESET_STANDARD"}}, "风云变幻"), ({"era": "ERA_MEDIEVAL"}, "远古"),
                         ({"maps": {"MAP_SCRIPT": "Unknown.lua"}}, "地图"), ({"maps": {"MAP_SIZE": 5}}, "尺寸"), ({"maps": {"rainfall": 9}}, "降雨"),
                         ({"game": {"GAME_NO_GOODY_HUTS": 1}}, "村庄"), ({"game": {"EXCLUDE_NATURAL_WONDERS": ["FEATURE_X"]}}, "奇观"),
                         ({"owned": (130,)}, "建了城"), ({"game": {"GAMEMODE_APOCALYPSE": 1}}, "天启")):
            self.put(**kw)
            s = self.run_check()
            self.assertEqual((s["state"], self.calls), ("incomparable", []), kw)
            self.assertIn(text, s["why"])

    def test_other_mods(self):
        self.put(mods=(HID, "aaaaaaaa-0000-0000-0000-000000000001"))
        user = os.path.join(self.tmp.name, "user")
        os.makedirs(user)
        self.app._env["fields"]["user_dir"]["value"] = user
        a, b, c = ("aaaaaaaa-0000-0000-0000-00000000000%d" % i for i in (1, 2, 3))
        names = {HID: "HD", a: "甲", b: "乙", c: "界面"}
        for data, on, state in (({a, b}, {HID, a}, "match"), ({a, b}, {HID, a, c}, "match"), ({a, b}, {HID, a, b}, "incomparable"), ({a, b}, {HID}, "incomparable")):
            with mock.patch.object(autocheck.lastgame, "group_state", lambda _p: {"on": on, "off": {a, b} - on, "data": data, "names": names}), \
                    mock.patch.object(autocheck.detect, "dlc_mod_ids", lambda _p: set()):
                s = self.run_check(force=True)
            self.assertEqual(s["state"], state, (data, on))
        self.assertIn("这一局多了", s["why"])

    def test_options_and_choice_of_save(self):
        """Non-default options are passed on; of one game the automatic save counts; an older game is used when the newest cannot be."""
        now = time.time()
        self.put("mine.Civ6Save", t=now - 10, maps={"rainfall": 1})
        self.put(t=now - 60, maps={"rainfall": 1})
        s = self.run_check()
        self.assertEqual((s["state"], s["game"]["file"]), ("match", "AutoSave_0001.Civ6Save"))
        self.assertIn("rainfall=1", self.calls[0])
        self.put("newest.Civ6Save", t=now, mods=(), game={"GAME_SYNC_RANDOM_SEED": 5})
        self.assertEqual(self.run_check()["game"]["file"], "AutoSave_0001.Civ6Save")

    def test_unreadable_is_quiet(self):
        with open(os.path.join(self.app.saves, "Single", "auto", "AutoSave_0001.Civ6Save"), "wb") as f:
            f.write(b"CIV6\1\0\0\0" + b"\x07" * 3000)
        self.assertEqual(self.run_check()["state"], "never")
        p = self.put()
        with open(p, "rb") as f:
            d = f.read()
        with open(p, "wb") as f:
            f.write(d[:savemap.head(d)["end"] + 300])
        s = self.run_check()
        self.assertEqual((s["state"], s["why"]), ("incomparable", savemap.UNREADABLE))

    def test_unknown_terrain_is_misread(self):
        m = make_map()
        m["terrain"][9] = 12345
        self.put(m=m)
        s = self.run_check()
        self.assertEqual((s["state"], s["why"], self.calls), ("incomparable", savemap.UNREADABLE, []))

    def test_error_is_tried_again(self):
        self.put()
        self.ours = None
        s = self.run_check()
        self.assertEqual(s["state"], "error")
        self.assertIn("boom", s["detail"])
        self.ours = make_map()
        self.assertEqual(self.run_check()["state"], "match")

    def test_off_and_failures(self):
        self.put()
        self.app.cfg["auto_check"] = False
        self.assertEqual((self.run_check()["state"], self.calls), ("off", []))
        self.app.cfg["auto_check"] = True
        with mock.patch.object(self.app, "saves_dir", side_effect=RuntimeError("x")):
            self.assertEqual(self.run_check()["state"], "error")
        with mock.patch.object(threading.Thread, "start", side_effect=RuntimeError("no thread")):
            self.ac.kick()
        self.assertEqual(self.run_check()["state"], "match")

    def test_one_at_a_time(self):
        self.put()
        gate, inside, most = threading.Event(), [], []
        real = self.child

        def slow(*a, **k):
            inside.append(1)
            most.append(len(inside))
            gate.wait(20)
            inside.pop()
            return real(*a, **k)
        with mock.patch.object(autocheck.AutoCheck, "_child", staticmethod(slow)):
            t0 = time.time()
            for _ in range(5):
                self.ac.kick()
            self.assertLess(time.time() - t0, 1)
            self.assertTrue(self.ac.status()["busy"])
            t = self.ac.thread
            gate.set()
            t.join(30)
        self.assertEqual(max(most), 1)
        self.assertEqual((self.ac.status()["state"], len(self.calls)), ("match", 2))      # looked again, nothing new

    def test_priority(self):
        seen = {}
        with mock.patch.object(subprocess, "run", lambda cmd, **k: seen.update(k) or subprocess.CompletedProcess(cmd, 0, "")):
            AUTOCHECK_CHILD(["x"], {}, ".", [])
        if os.name == "nt":
            self.assertTrue(seen["creationflags"] & subprocess.BELOW_NORMAL_PRIORITY_CLASS)


AUTOCHECK_CHILD = autocheck.AutoCheck.__dict__["_child"].__func__


# ------------------------------------------------------------------ the question before a batch
class Stale(unittest.TestCase):
    def test_owners(self):
        reg = [{"key": "suk", "name": "Oceans"}]
        used = {"maps/a.lua": r"C:\M\HD\Maps\a.lua", "suk/b.lua": r"C:\W\25\b.lua"}
        self.assertEqual(mapfp.owners(list(used.values()), used, r"C:\M\HD", reg), "和而不同、Oceans")
        self.assertEqual(mapfp.owners([r"C:\W\25\b.lua"], used, r"C:\M\HD", reg), "Oceans")
        self.assertEqual(mapfp.owners([r"C:\M\HD\x.sql"], used, r"C:\M\HD", reg), "和而不同")

    def test_server_asks_then_accepts(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        with mock.patch.dict(os.environ, {"AUTOCIV_ROLLER_HOME": tmp.name}):
            httpd = server.make_server(0)
        self.addCleanup(httpd.server_close)
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        self.addCleanup(httpd.shutdown)
        A, started = server.APP, []
        fp = {"state": "stale", "confirm": mapfp.stale_notice("和而不同")}
        engine = mock.Mock(start_run=lambda spec: started.append(spec) or "RUN")

        def post(path, body):
            r = urllib.request.Request("http://127.0.0.1:%d%s" % (httpd.server_address[1], path), json.dumps(body).encode(), {"Content-Type": "application/json"})
            try:
                return json.load(urllib.request.urlopen(r, timeout=20))
            except urllib.error.HTTPError as e:
                return e.code
        with mock.patch.object(A, "env", lambda refresh=False: {"info": {"map_fp": fp}}), mock.patch.object(A, "require_game_build", lambda: None), \
                mock.patch.object(A, "build_run_spec", lambda q: {"spec": q}), mock.patch.object(A, "last_request_key", lambda: "last_request"), \
                mock.patch.object(A, "get_engine", lambda: engine), mock.patch.object(server.config, "save"), \
                mock.patch.object(A.autocheck, "kick") as kick:
            j = post("/api/runs", {"request": {"x": 1}})
            self.assertEqual((j["ok"], j["confirm"], started), (False, fp["confirm"], []))
            kick.assert_not_called()
            self.assertEqual(post("/api/runs", {"request": {"x": 1}, "confirmed": True}), {"ok": True, "id": "RUN"})
            fp["state"] = "verified"
            self.assertEqual(post("/api/runs", {"request": {}})["id"], "RUN")
            self.assertEqual((len(started), kick.call_count), (2, 2))
            self.assertEqual(post("/api/config/autocheck", {"on": "yes"}), 400)
            self.assertEqual(post("/api/config/autocheck", {"on": False})["state"], "off")
            self.assertIs(A.cfg["auto_check"], False)
            self.assertTrue(post("/api/config/autocheck", {"on": True})["enabled"])


# ------------------------------------------------------------------ real first-turn saves
REPO = os.environ.get("AUTOCIV_REPO") or os.path.dirname(os.path.dirname(os.path.dirname(HERE)))
CAPS, CLONE = os.path.join(REPO, "mapgen", "capture", "captures"), os.path.join(REPO, "external", "hid", "Civ6HarmonyInDiversity")
SNAPS = os.path.join(os.environ.get("APPDATA", ""), "AutoCivRoller", "db_snapshots")
OLD_HD = "a45daa060c35f9ed1c57d05382d2deaa2c33aea9"
# folder of the save -> (kept data of that game, HD revision or None = vanilla), as truth/hd_options.py pins them. The save in
# the folder of the huge Fractal capture is a later game on a small Inland Sea map.
REAL = {"Great_Steppe_small_m607946223_g607946222": ("d227729fbd5ed773", OLD_HD), "Great_Steppe_small_m-579521588_g-579521589": ("d227729fbd5ed773", OLD_HD),
        "Fractal_huge_m4243_g4242": ("85cd9d201b148fbc", OLD_HD), "Continents_small_m777_g12345": ("42759c78848779cc", None)}


def repack(data, end, change):
    """The save with its unpacked state edited by change(bytearray, offsets of the plot records)."""
    b = bytearray(b"".join(savemap._frames(data, end)))
    at = b.find(savemap.MARK)
    p, recs = at + 28, []
    for _ in range(struct.unpack_from("<I", b, at + 12)[0]):
        recs.append(p)
        n, = struct.unpack_from("<I", b, p + 39)
        p += 55 + (4 + 20 * n if n else 0)
    change(b, recs)
    return data[:end] + frames(bytes(b))


def mtime(p):
    return os.path.getmtime(p) if os.path.isfile(p) else 0


class Real(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp()
        cls.addClassCleanup(shutil.rmtree, cls.tmp, True)
        cls.mods = {None: os.path.join(cls.tmp, "none", "Mods")}
        os.makedirs(cls.mods[None])

    def check(self, name, change=None):
        snap, rev = REAL[name]
        src, db = os.path.join(CAPS, name, "logs", "AutoSave_0001.Civ6Save"), os.path.join(SNAPS, snap)
        if not os.path.isfile(src) or not os.path.isdir(db) or not os.path.isdir(CLONE):
            self.skipTest("no capture data")
        if rev not in self.mods:
            top = os.path.join(self.tmp, "hd", "Mods")
            r = subprocess.run(["git", "-C", CLONE, "archive", "--format=tar", rev], capture_output=True)
            if r.returncode:
                self.skipTest("HD revision missing")
            with tarfile.open(fileobj=io.BytesIO(r.stdout)) as t:
                t.extractall(os.path.join(top, "Civ6HarmonyInDiversity"), filter="data")
            self.mods[rev] = top
        mods = self.mods[rev]
        saves = os.path.join(os.path.dirname(mods), "Saves", "Single", "auto")
        shutil.rmtree(os.path.dirname(saves), True)
        os.makedirs(saves)
        dst = shutil.copy2(src, saves)
        if change:
            t = os.path.getmtime(dst)
            with open(dst, "rb") as f:
                d = f.read()
            with open(dst, "wb") as f:
                f.write(repack(d, savemap.head(d)["end"], change))
            os.utime(dst, (t, t))
        home = tempfile.mkdtemp(dir=self.tmp)
        env = {"AUTOCIV_ROLLER_HOME": home, "AUTOCIV_L10N_CACHE": os.path.join(home, "l10n.json")}
        P = {"mods_dir": mods, "gameplay_db": os.path.join(db, "DebugGameplay.sqlite"), "config_db": os.path.join(db, "DebugConfiguration.sqlite")}
        P["user_dir"] = os.path.join(home, "user")          # with the logs of that game: its order of the leaders
        shutil.copytree(os.path.join(CAPS, name, "logs"), os.path.join(P["user_dir"], "Logs"), ignore=shutil.ignore_patterns("*.Civ6Save"))
        if rev is None:
            P["workshop_dir"] = mods
        engine_mod._write_json(os.path.join(home, "config.json"), {"paths": P})
        # file times: the exported files were created just now, but are of the revision's date
        sys.path.append(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(server.__file__))), "scout"))
        import l10n         # its table goes to the test's folder too (the path is fixed when it is imported)
        with mock.patch.dict(os.environ, env), mock.patch.object(l10n, "CACHE", env["AUTOCIV_L10N_CACHE"]), \
                mock.patch.object(mapfp, "_file_time", mtime):
            app = server.App()
            app.autocheck.kick()
            app.autocheck.thread.join(600)
            return app.autocheck.status()

    def assert_match(self, name):
        s = self.check(name)
        self.assertEqual((s["state"], [x["key"] for x in s.get("layers", []) if x["n"]], s.get("players")), ("match", [], 0), s)

    def test_hd_steppe_1(self):
        self.assert_match("Great_Steppe_small_m607946223_g607946222")

    def test_hd_steppe_2(self):
        self.assert_match("Great_Steppe_small_m-579521588_g-579521589")

    def test_hd_inland_sea(self):
        self.assert_match("Fractal_huge_m4243_g4242")

    def test_vanilla(self):
        self.assert_match("Continents_small_m777_g12345")

    def test_altered(self):
        def change(b, recs):
            for i in (500, 501, 900):                       # another continent id, one river, one start position
                struct.pack_into("<I", b, recs[i] + 10, 12345)
            b[recs[77] + 36] ^= 0x40
            i = next(i for i, p in enumerate(recs) if b[p + 36] & 8)
            b[recs[i] + 36] ^= 8
            b[recs[i + 1] + 36] ^= 8
        s = self.check("Great_Steppe_small_m607946223_g607946222", change)
        self.assertEqual((s["state"], {x["key"]: x["n"] for x in s["layers"] if x["n"]}), ("different", {"continent": 3, "river": 1, "start": 1}))
        self.assertTrue(s["causes"])


if __name__ == "__main__":
    unittest.main()
