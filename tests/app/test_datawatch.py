"""自动同步 (datawatch.py): the data of a new game is kept while the server runs, on a private copy of the game's folders."""
import os
import sqlite3
import sys
import threading
import time
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
for _p in (os.path.dirname(HERE), os.path.join(HERE, "..", "..", "seedscout", "mapgen", "app")):
    if os.path.isfile(os.path.join(_p, "datawatch.py")):
        sys.path.insert(0, os.path.abspath(_p))
        break
import datawatch  # noqa: E402
import detect  # noqa: E402
import mapfp  # noqa: E402
import server  # noqa: E402
import test_detect  # noqa: E402

TEXT = "提醒：和而不同已更新。需要在和而不同规则下新开一局进到第一回合，刷图器会自动同步数据。此前刷图可能导致不一致"


class FakeApp:
    """The part of server.App the watch uses, on the folders of test_detect.FakeTree."""
    stamp = server.App.stamp

    def __init__(self, tree):
        self.tree, self._env, self.runs = tree, None, 0

    def env(self, refresh=False):
        if refresh or self._env is None:
            self.runs += 1
            self._env = self.tree.detect()
        return self._env


class Watch(unittest.TestCase):
    def setUp(self):
        t = self.t = test_detect.FakeTree("test_vdf_and_manifest")
        t.setUp()
        self.addCleanup(t.doCleanups)
        self.addCleanup(t.tearDown)
        detect._REMEMBERED.clear()
        detect._SETTLED.clear()
        self.home, cache = os.path.join(t.r, "home"), os.path.join(t.user, "Cache")
        self.db, self.cfg = os.path.join(cache, "DebugGameplay.sqlite"), os.path.join(cache, "DebugConfiguration.sqlite")
        self.lua = os.path.join(t.mods, "Civ6HarmonyInDiversity", "Maps", "Rivers.lua")
        self.now = time.time()
        for p in (os.path.join(t.user, "Mods.sqlite"), self.lua, self.cfg):
            os.utime(p, (self.now - 9000,) * 2)
        self.game("old", self.now - 7200)
        self.open()

    def open(self):
        """The roller is started (again)."""
        detect._REMEMBERED.clear()
        self.app = FakeApp(self.t)
        self.w = datawatch.DataWatch(self.app)
        self.clock = 0

    def game(self, name, t=None, hd=True):
        """The game writes its database; hd=False: base-game data (main menu)."""
        os.remove(self.db)
        c = sqlite3.connect(self.db)
        c.executescript("create table Civilizations(a); create table Leaders(a); create table Terrains(a); create table Mark(a);")
        if hd:
            c.execute("create table HD_X(a)")
        c.execute("insert into Mark values (?)", (name,))
        c.commit()
        c.close()
        if t:
            os.utime(self.db, (t, t))

    def look(self, seconds=30):
        n = self.app.runs
        for _ in range(seconds // datawatch.EVERY):
            self.clock += datawatch.EVERY
            self.w.look(self.clock)
        return self.app.runs - n

    def mark(self):
        """Which game the data in use comes from."""
        c = sqlite3.connect(self.app._env["fields"]["gameplay_db"]["value"])
        try:
            return c.execute("select a from Mark").fetchone()[0]
        finally:
            c.close()

    def fp(self):
        return self.app._env["info"]["map_fp"]["state"]

    def test_new_game_is_kept_then_menu(self):
        self.look()
        self.assertEqual(self.look(60), 0)                          # nothing new: only stat calls
        os.utime(self.lua, (self.now - 3600,) * 2)                  # HD is updated
        self.app.env(refresh=True)
        self.assertEqual(self.fp(), "stale")
        self.assertIn(TEXT, self.app._env["warnings"])
        old = self.app.stamp()
        self.game("new")                                            # only seconds old when it is copied
        self.assertEqual(self.look(), 1)
        self.assertNotEqual(self.fp(), "stale")
        self.assertNotEqual(self.app.stamp(), old)                  # the page loads the new state
        saved = detect.saved_dbs(self.home, "hid")
        self.game("menu", hd=False)
        self.look()
        self.assertEqual((self.app._env["fields"]["gameplay_db"]["source"], self.mark()), ("saved", "new"))
        self.assertNotEqual(self.fp(), "stale")
        self.assertEqual(detect.saved_dbs(self.home, "hid")["gameplay_db"], saved["gameplay_db"])

    def test_closed_during_the_game_stays_stale(self):
        """The new game was played while the roller was closed and only menu data is left: the reminder stays."""
        self.look()
        os.utime(self.lua, (self.now - 3600,) * 2)
        self.game("new", self.now - 1800)
        self.game("menu", self.now - 600, hd=False)
        for _ in range(2):
            self.open()
            self.look()
            self.assertEqual((self.mark(), self.fp()), ("old", "stale"))
            self.assertIn(TEXT, self.app._env["warnings"])
            self.assertEqual(self.app._env["info"]["map_fp"]["confirm"]["text"], TEXT)
        # also when the kept copy lost the note on its game's time: the (later) time of the copy counts, not "unknown"
        import json
        side = os.path.join(os.path.dirname(self.app._env["fields"]["gameplay_db"]["value"]), "snapshot.json")
        with open(side, encoding="utf-8") as f:
            j = json.load(f)
        j.update(sources=None, created=time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(self.now - 7000)))
        with open(side, "w", encoding="utf-8") as f:
            json.dump(j, f)
        self.open()
        self.look()
        self.assertEqual(self.fp(), "stale")

    def test_same_data_again(self):
        """An update of the scripts only: the new game has byte for byte the data of the kept copy, which is fresh again."""
        self.look()
        with open(self.db, "rb") as f:
            data = f.read()
        os.utime(self.lua, (self.now - 3600,) * 2)
        self.app.env(refresh=True)
        self.assertEqual(self.fp(), "stale")
        with open(self.db, "wb") as f:
            f.write(data)
        self.look()
        self.game("menu", hd=False)
        self.look()
        self.assertEqual((self.app._env["fields"]["gameplay_db"]["source"], self.mark()), ("saved", "old"))
        self.assertNotEqual(self.fp(), "stale")

    def test_half_written_is_not_taken(self):
        self.look()
        kept = detect.saved_dbs(self.home, "hid")["gameplay_db"]
        self.game("new")
        with open(self.db, "rb") as f:
            data = f.read()
        with open(self.db, "wb") as f:
            f.write(data[:len(data) // 2])
        self.assertEqual(self.look(60), 0)                          # the writer pauses: not whole
        os.utime(self.db, (self.now - 60,) * 2)
        self.app.env(refresh=True)                                  # nor by a detection from a page
        self.assertEqual(detect.saved_dbs(self.home, "hid")["gameplay_db"], kept)
        with open(self.db, "wb") as f:
            f.write(data)
        open(self.db + "-journal", "wb").write(b"x")
        self.assertEqual(self.look(60), 0)
        os.remove(self.db + "-journal")
        n = 0
        for k in range(8):                                          # still growing / touched: wait
            os.utime(self.db, (self.now + k, self.now + k))
            n += self.look(3)
        self.assertEqual(n, 0)
        self.assertEqual(self.look(), 1)
        self.assertNotEqual(detect.saved_dbs(self.home, "hid")["gameplay_db"], kept)

    def test_failed_copy_is_tried_again(self):
        self.look()
        self.game("new")
        with mock.patch.object(detect.engine_env, "snapshot_dbs", side_effect=OSError("locked")):
            self.assertEqual(self.look(60), datawatch.TRIES)
        self.game("newer")
        with mock.patch.object(detect.engine_env, "snapshot_dbs", side_effect=OSError("locked")):
            self.look(9)
        self.look()
        self.assertEqual(len(os.listdir(os.path.join(self.home, "db_snapshots"))), 2)

    def test_thread_survives_errors(self):
        n = []
        done = threading.Event()

        def broken(now):
            n.append(now)
            if len(n) > 3:
                done.set()
            raise OSError("gone")
        with mock.patch.object(datawatch, "EVERY", 0.01), mock.patch.object(self.w, "look", broken):
            self.w.start()
            self.assertTrue(done.wait(10))
            self.assertTrue(self.w.thread.is_alive())
            self.w.look = lambda now: time.sleep(3600)              # parks the daemon thread
            time.sleep(0.05)
        os.remove(self.db)
        with self.assertRaises(OSError):
            datawatch.DataWatch(self.app).look(0)

    def test_batch_keeps_its_own_copy(self):
        import engine
        self.look()
        env = self.app._env
        run = os.path.join(self.home, "runs", "r1")
        os.makedirs(run)
        spec = {"paths": {k: env["fields"][k]["value"] for k in ("gameplay_db", "config_db", "engine_dir")}}
        with mock.patch.dict(os.environ, {"AUTOCIV_ROLLER_HOME": self.home}):
            engine.prepare_data(spec, run)
        p = spec["paths"]["gameplay_db"]
        with open(p, "rb") as f:
            before = f.read()
        self.game("new")
        self.look()
        with open(p, "rb") as f:
            self.assertEqual(f.read(), before)
        self.assertNotEqual(detect.saved_dbs(self.home, "hid")["gameplay_db"], p)

    def test_texts(self):
        self.assertEqual(mapfp.stale_notice("和而不同")["text"], TEXT)
        self.assertIn("荷兰", mapfp.stale_notice("和而不同")["why"])
        n = mapfp.stale_notice("BD - Wetlands")
        self.assertEqual(n["text"], "提醒：BD - Wetlands已更新。需要启用BD - Wetlands新开一局进到第一回合，刷图器会自动同步数据。此前刷图可能导致不一致")
        self.assertNotIn("和而不同", n["text"] + n["why"])


if __name__ == "__main__":
    unittest.main()
