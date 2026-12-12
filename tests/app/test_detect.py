"""Detection with fake directory trees (no registry, no real game needed)."""
import os
import sqlite3
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), "seedscout", "mapgen", "app"))
import detect  # noqa: E402


def touch(p, text=""):
    os.makedirs(os.path.dirname(p), exist_ok=True)
    with open(p, "w", encoding="utf-8") as f:
        f.write(text)


class FakeTree(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        r = self.r = self.tmp.name
        # Steam root with a second library holding the game
        self.steam = os.path.join(r, "Steam")
        self.lib2 = os.path.join(r, "Games", "SteamLibrary")
        touch(os.path.join(self.steam, "steamapps", "libraryfolders.vdf"),
              '"libraryfolders"\n{\n "0"\n {\n  "path"\t\t"%s"\n }\n "1"\n {\n  "path"\t\t"%s"\n  "apps" { "289070" "1" }\n }\n}\n'
              % (self.steam.replace("\\", "\\\\"), self.lib2.replace("\\", "\\\\")))
        touch(os.path.join(self.lib2, "steamapps", "appmanifest_289070.acf"),
              '"AppState"\n{\n "appid" "289070"\n "installdir" "Sid Meier\'s Civilization VI"\n "buildid" "123"\n}\n')
        self.game = os.path.join(self.lib2, "steamapps", "common", "Sid Meier's Civilization VI")
        touch(os.path.join(self.game, "Base", "Binaries", "Win64Steam", "CivilizationVI.exe"))
        os.makedirs(os.path.join(self.game, "Base", "Assets", "Maps"))
        os.makedirs(os.path.join(self.game, "DLC", "Expansion2"))
        self.ws = os.path.join(self.lib2, "steamapps", "workshop", "content", "289070")
        os.makedirs(os.path.join(self.ws, "2542898147"))
        # Documents / Mods with HID
        self.docs = os.path.join(r, "Docs")
        self.mods = os.path.join(self.docs, "My Games", "Sid Meier's Civilization VI", "Mods")
        touch(os.path.join(self.mods, "Civ6HarmonyInDiversity", "DL.modinfo"), '<Mod id="x" version="2.2">')
        touch(os.path.join(self.mods, "Civ6HarmonyInDiversity", "Maps", "Rivers.lua"))
        touch(os.path.join(self.mods, "HD_CityStatesDiversity", "a.modinfo"), '<Mod id="y" version="2.1">')
        # LOCALAPPDATA with Mods.sqlite + cache DBs
        self.la = os.path.join(r, "LocalAppData")
        self.user = os.path.join(self.la, "Firaxis Games", "Sid Meier's Civilization VI")
        os.makedirs(os.path.join(self.user, "Cache"))
        self._mods_sqlite(os.path.join(self.user, "Mods.sqlite"))
        g = sqlite3.connect(os.path.join(self.user, "Cache", "DebugGameplay.sqlite"))
        g.executescript("create table Civilizations(a); create table Leaders(a); create table Terrains(a); create table HD_X(a);")
        g.close()
        c = sqlite3.connect(os.path.join(self.user, "Cache", "DebugConfiguration.sqlite"))
        c.executescript("create table MapSizes(a);")
        c.close()
        # engine dir with a postpass registry
        self.eng = os.path.join(r, "mapgen")
        for f in ("session.py", os.path.join("setup", "resolve_players.py"), os.path.join("scout", "analyze.py")):
            touch(os.path.join(self.eng, f))
        touch(os.path.join(self.eng, "postpass.py"),
              'POSTPASS_MODS = [\n    {\n        "key": "suk_oceans",\n        "name": "Sukritact\'s Oceans",\n'
              '        "guid": "4922BA47-61e1-4b15-9281-db996b14522d",\n        "workshop_id": "2542898147",\n    },\n]\n'
              'KNOWN_UNSUPPORTED = [\n    {\n        "key": "bd_wetlands",\n        "name": "BD - Wetlands",\n'
              '        "guid": "73b1478a-73bf-4907-8914-b1b5acca388b",\n        "workshop_id": "2135724456",\n    },\n]\n')

    def _mods_sqlite(self, p):
        c = sqlite3.connect(p)
        c.executescript("""
        create table ModGroups(ModGroupRowId integer primary key, Name text, CanDelete, Selected, SortIndex);
        create table ModGroupItems(ModGroupRowId, ModRowId, Disabled);
        create table Mods(ModRowId integer primary key, ScannedFileRowId, ModId, Version);
        create table ModProperties(ModRowId, Name, Value);
        create table ScannedFiles(ScannedFileRowId integer primary key, Path, LastWriteTime);
        insert into ModGroups values (1,'default',0,0,0),(2,'mine',1,1,100);
        insert into Mods values (1,1,'4922ba47-61e1-4b15-9281-db996b14522d',1),(2,2,'{521B8777-0977-4859-A5EE-3E411A732E5C}',1);
        insert into ModProperties values (1,'Name','[COLOR_Green]Suk[ENDCOLOR] Oceans'),(2,'Name','HID');
        """)
        c.execute("insert into ScannedFiles values (1, ?, 0)", (self.ws.replace("\\", "/") + "/2542898147/x.modinfo",))
        c.execute("insert into ScannedFiles values (2, ?, 0)",
                  (os.path.join(self.mods, "Civ6HarmonyInDiversity", "DL.modinfo").replace("\\", "/"),))
        c.executescript("insert into ModGroupItems values (2,1,0),(2,2,0),(1,1,1);")
        c.commit()
        c.close()

    def tearDown(self):
        self.tmp.cleanup()

    def detect(self, cfg=None):
        return detect.detect_all(cfg or {}, self.eng, os.path.join(self.r, "home"), steam_root_list=[self.steam],
                                 epic_manifest_dir=os.path.join(self.r, "noepic"), local_appdata=self.la,
                                 documents=self.docs)

    def test_vdf_and_manifest(self):
        libs = detect.steam_libraries(self.steam)
        self.assertIn(os.path.normpath(self.lib2), libs)
        st = detect.find_steam_civ6(libs)
        self.assertEqual(os.path.normcase(st["game_dir"]), os.path.normcase(self.game))
        self.assertEqual(st["buildid"], "123")

    def test_all_fields_found(self):
        d = self.detect()
        f = d["fields"]
        for k in ("game_dir", "mods_dir", "workshop_dir", "user_dir", "gameplay_db", "config_db", "engine_dir"):
            self.assertTrue(f[k]["ok"], k)
            self.assertTrue(f[k]["complete"], (k, f[k]["checks"]))
        self.assertEqual(d["info"]["platform"], "Steam")
        self.assertEqual(d["info"]["enabled_group"], "mine")
        hid = {h["folder"]: h for h in d["info"]["hid"]}
        self.assertTrue(hid["Civ6HarmonyInDiversity"]["enabled"])
        self.assertEqual(hid["Civ6HarmonyInDiversity"]["version"], "2.2")
        self.assertFalse(hid["HD_CityStatesDiversity"]["enabled"])
        mm = {m["key"]: m for m in d["info"]["map_mods"]}
        self.assertTrue(mm["suk_oceans"]["present"] and mm["suk_oceans"]["enabled"] and mm["suk_oceans"]["supported"])
        self.assertFalse(mm["bd_wetlands"]["present"])
        self.assertFalse(mm["bd_wetlands"]["supported"])

    def test_manual_override_and_missing(self):
        d = self.detect({"game_dir": os.path.join(self.r, "nope")})
        g = d["fields"]["game_dir"]
        self.assertEqual(g["source"], "manual")
        self.assertFalse(g["ok"])
        self.assertTrue(any("文明6 安装目录" in w for w in d["warnings"]))

    def test_stale_db_warning(self):
        t = os.path.getmtime(os.path.join(self.user, "Mods.sqlite"))
        os.utime(os.path.join(self.user, "Cache", "DebugGameplay.sqlite"), (t - 3600, t - 3600))
        d = self.detect()
        self.assertTrue(any("DebugGameplay" in w and "早于" in w for w in d["warnings"]))

    def test_no_hid_warning(self):
        import shutil
        shutil.rmtree(os.path.join(self.mods, "Civ6HarmonyInDiversity"))
        d = self.detect()
        self.assertEqual(d["info"]["hid_dir"], "")
        self.assertTrue(any("没有找到和而不同" in w for w in d["warnings"]))

    def test_hid_from_workshop(self):
        # HID subscribed on the Workshop: a numbered folder, found by its mod id
        import shutil
        shutil.rmtree(os.path.join(self.mods, "Civ6HarmonyInDiversity"))
        item = os.path.join(self.ws, "1958135962")
        touch(os.path.join(item, "DL.modinfo"), '<?xml version="1.0"?>\n<Mod id="%s" version="2.2">' % detect.HID_GUID)
        touch(os.path.join(item, "Maps", "Rivers.lua"))
        d = self.detect()
        self.assertEqual(os.path.normcase(d["info"]["hid_dir"]), os.path.normcase(item))
        self.assertTrue(any(h["main"] for h in d["info"]["hid"]))
        self.assertFalse(any("没有找到和而不同" in w for w in d["warnings"]))

    def test_registry_regex_fallback(self):
        # a syntax error mid-edit must not break detection
        with open(os.path.join(self.eng, "postpass.py"), "a", encoding="utf-8") as f:
            f.write("\ndef broken(:\n")
        reg = detect.load_postpass_registry(self.eng)
        self.assertEqual([e["key"] for e in reg["supported"]], ["suk_oceans"])
        self.assertEqual([e["key"] for e in reg["unsupported"]], ["bd_wetlands"])

    # ---------------------------------------------------------------- data profiles (hid / vanilla)
    def _db(self, p, kind):
        """Fake gameplay DB: "hid" (HD_ table), "vanilla" (Gathering Storm marker), "base" (main-menu DB: the
        base schema has Civics_XP2 but no Leaders_XP2 / Maps_XP2 and no XP2 capability), "gs_nocap"."""
        os.makedirs(os.path.dirname(p), exist_ok=True)
        if os.path.exists(p):
            os.remove(p)
        g = sqlite3.connect(p)
        g.executescript("create table Civilizations(a); create table Leaders(a); create table Terrains(a);"
                        "create table Civics_XP2(a); create table GameCapabilities(GameCapability text);"
                        "insert into GameCapabilities values ('CAPABILITY_CIVICS');")
        if kind in ("vanilla", "hid", "gs_nocap"):
            g.executescript("create table Leaders_XP2(LeaderType, OceanStart); create table Maps_XP2(MapSizeType);")
        if kind in ("vanilla", "hid"):
            g.execute("insert into GameCapabilities values ('CAPABILITY_WORLD_CLIMATE')")
        if kind == "hid":
            g.execute("create table HD_X(a)")
        g.commit()
        g.close()
        return p

    def _snapshot(self, name, kind, created):
        d = os.path.join(self.r, "home", "db_snapshots", name)
        self._db(os.path.join(d, "DebugGameplay.sqlite"), kind)
        sqlite3.connect(os.path.join(d, "DebugConfiguration.sqlite")).close()
        touch(os.path.join(d, "snapshot.json"), '{"created": "%s", "sources": {"gameplay_db": {"mtime": "%s"}}}' % (created, created))
        return d

    def _disable_hid(self):
        c = sqlite3.connect(os.path.join(self.user, "Mods.sqlite"))
        c.execute("update ModGroupItems set Disabled=1 where ModRowId=2")
        c.commit()
        c.close()

    def test_db_qualification(self):
        d = os.path.join(self.r, "dbs")
        self.assertEqual(detect.classify_db(self._db(os.path.join(d, "h.sqlite"), "hid")), "hid")
        self.assertEqual(detect.classify_db(self._db(os.path.join(d, "v.sqlite"), "vanilla")), "vanilla")
        self.assertTrue(detect.has_vanilla(os.path.join(d, "v.sqlite")))
        self.assertFalse(detect.has_vanilla(os.path.join(d, "h.sqlite")))
        # the main-menu base-ruleset DB must not qualify for either profile
        self.assertEqual(detect.classify_db(self._db(os.path.join(d, "b.sqlite"), "base")), "base")
        self.assertEqual(detect.classify_db(self._db(os.path.join(d, "n.sqlite"), "gs_nocap")), "base")
        self.assertEqual(detect.classify_db(os.path.join(d, "missing.sqlite")), "")
        chk = detect.check_gameplay_db(os.path.join(d, "b.sqlite"))
        self.assertEqual(chk[-1]["level"], "info")
        self.assertIn("不能用来刷图", chk[-1]["label"])

    def test_choose_profile(self):
        hid_on = [{"main": True, "enabled": True}]
        hid_off = [{"main": True, "enabled": False}]
        self.assertEqual(detect.choose_profile("x", {"group": "g"}, hid_on)[0], "hid")
        self.assertEqual(detect.choose_profile("x", {"group": "g"}, hid_off)[0], "vanilla")
        self.assertEqual(detect.choose_profile("", {"group": "g"}, [])[0], "vanilla")
        self.assertEqual(detect.choose_profile("", None, [])[0], "vanilla")
        self.assertEqual(detect.choose_profile("x", None, [{"main": True, "enabled": None}])[0], "hid")  # no Mods.sqlite

    def test_profile_hid_enabled(self):
        d = self.detect()
        i = d["info"]
        self.assertEqual(i["profile"], "hid")
        self.assertFalse(i["experimental"])
        self.assertTrue(i["profile_data"]["ok"])

    def test_profile_vanilla_when_hid_disabled(self):
        self._disable_hid()
        d = self.detect()
        i = d["info"]
        self.assertEqual(i["profile"], "vanilla")
        self.assertTrue(i["experimental"])
        # the live DB holds an HID game: not usable for vanilla, and no vanilla copy kept -> refuse (message)
        self.assertFalse(i["profile_data"]["ok"])
        self.assertTrue(any("现在不能刷图" in w and "原版" in w for w in d["warnings"]))
        self.assertTrue(any("试验性" in w for w in d["warnings"]))

    def test_profile_vanilla_when_hid_absent(self):
        import shutil
        shutil.rmtree(os.path.join(self.mods, "Civ6HarmonyInDiversity"))
        self._db(os.path.join(self.user, "Cache", "DebugGameplay.sqlite"), "vanilla")
        d = self.detect()
        self.assertEqual(d["info"]["profile"], "vanilla")
        self.assertTrue(d["info"]["profile_data"]["ok"])
        self.assertEqual(d["fields"]["gameplay_db"]["source"], "auto")

    def test_saved_fallback_never_crosses_profiles(self):
        # live cache = main-menu base DB; one kept copy of each profile (the vanilla one is newer)
        self._db(os.path.join(self.user, "Cache", "DebugGameplay.sqlite"), "base")
        hid_snap = self._snapshot("aaaa", "hid", "2026-12-01 10:00:00")
        van_snap = self._snapshot("bbbb", "vanilla", "2026-12-05 10:00:00")
        self._snapshot("cccc", "base", "2026-12-09 10:00:00")       # a base copy is never a fallback
        d = self.detect()                                            # HID enabled -> hid profile
        g = d["fields"]["gameplay_db"]
        self.assertEqual(g["source"], "saved")
        self.assertEqual(os.path.dirname(g["value"]), hid_snap)
        self.assertEqual(os.path.dirname(d["fields"]["config_db"]["value"]), hid_snap)
        self.assertTrue(d["info"]["profile_data"]["ok"])
        self._disable_hid()                                          # vanilla profile
        d = self.detect()
        g = d["fields"]["gameplay_db"]
        self.assertEqual(g["source"], "saved")
        self.assertEqual(os.path.dirname(g["value"]), van_snap)
        self.assertEqual(d["info"]["saved_vanilla"]["kind"], "vanilla")
        self.assertIsNone(d["info"]["saved_hid"])
        # without a vanilla copy the HID copy is NOT used for vanilla
        import shutil
        shutil.rmtree(van_snap)
        d = self.detect()
        self.assertNotEqual(d["fields"]["gameplay_db"]["source"], "saved")
        self.assertFalse(d["info"]["profile_data"]["ok"])
        self.assertEqual(detect.saved_dbs(os.path.join(self.r, "home"), "vanilla"), None)
        self.assertEqual(os.path.dirname(detect.saved_hid_dbs(os.path.join(self.r, "home"))["gameplay_db"]), hid_snap)

    def test_epic_manifest(self):
        md = os.path.join(self.r, "epic")
        touch(os.path.join(md, "a.item"), '{"DisplayName": "Sid Meier\'s Civilization VI", "InstallLocation": "%s"}'
              % self.game.replace("\\", "\\\\"))
        self.assertEqual(detect.find_epic_civ6(md)["game_dir"], self.game)


if __name__ == "__main__":
    unittest.main()
