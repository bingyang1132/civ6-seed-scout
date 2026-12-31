"""自动同步: keeps the data of the player's newest game while the roller runs, without a click and without an open page.

The game writes its gameplay database when a game is started and overwrites it with base-game data when it returns to the
main menu. A look every few seconds costs one stat call per file. Only when the files are new, whole and unchanged for
SETTLE seconds is the normal detection run (App.env), which copies the data of a usable game into <HOME>/db_snapshots
(detect.remember_dbs). Running batches are not affected: they work on the copy they were started with.
Every error is swallowed: without this thread the roller behaves as before (detection on use).
"""
import threading
import time

import detect

EVERY = 3           # seconds between looks
SETTLE = 6          # seconds without a change before a file counts as written
TRIES = 3           # detections for the same files when the copy fails


class DataWatch:
    def __init__(self, app):
        self.app = app
        self.thread = None
        self.seen = self.since = self.done = None
        self.tries = 0

    def start(self):
        if self.thread is None:
            self.thread = threading.Thread(target=self._loop, daemon=True, name="datawatch")
            self.thread.start()

    def _loop(self):
        while True:
            try:
                self.look(time.monotonic())
            except Exception:  # noqa: BLE001  (the files may be gone or locked right now: next look)
                pass
            time.sleep(EVERY)

    def look(self, now):
        """One look. -> True when the detection was run."""
        env = self.app._env or self.app.env()
        paths = []
        for k in ("gameplay_db", "config_db"):      # the live files, also while a kept copy is in use
            f = env["fields"][k]
            paths.append(f["value"] if f["source"] == "manual" else f["auto"])
        key = tuple(detect.db_key(p) for p in paths)
        if key != self.seen:
            self.seen, self.since, self.tries = key, now, 0
            return False
        if key == self.done or now - self.since < SETTLE or not all(detect.whole_db(p) for p in paths):
            return False
        self.tries += 1
        detect._SETTLED.clear()
        detect._SETTLED.add(key[0])
        env = self.app.env(refresh=True)
        usable = env["info"].get("profile_data", {}).get("live_kind") in detect.PROFILES and env["fields"]["gameplay_db"]["source"] != "manual"
        if key[0] in detect._REMEMBERED or not usable or self.tries >= TRIES:
            self.done = key
        return True
