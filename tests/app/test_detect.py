"""Detection with fake directory trees (no registry, no real game needed)."""
import glob
import os
import sqlite3
import sys
import tempfile
import time
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), "seedscout", "mapgen", "app"))
import detect  # noqa: E402
import lastgame  # noqa: E402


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
        # GameCore DLL: a stand-in file, reported as the supported build (the build check has its own tests below)
        self.dll = os.path.join(self.game, "DLC", "Expansion2", "Binaries", "Win64", "GameCore_XP2_FinalRelease.dll")
        touch(self.dll, "stand-in")
        patcher = mock.patch.object(detect, "_file_build_ok", lambda path: True)
        patcher.start()
        self.addCleanup(patcher.stop)
        detect._BUILD_CACHE.clear()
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

    # ---- game build (GameCore DLL) and HID version in the environment check
    def test_build_ok_no_warning(self):
        d = self.detect()
        self.assertEqual(d["info"]["game_build"]["status"], "ok")
        self.assertEqual(d["info"]["game_build"]["expected"], "1.0.12.74")
        self.assertFalse(any("1.0.12.74" in w or "核心文件" in w for w in d["warnings"]), d["warnings"])
        self.assertTrue(any(c["ok"] and "1.0.12.74" in c["label"] for c in d["fields"]["game_dir"]["checks"]))

    def test_build_mismatch_warning(self):
        with mock.patch.object(detect, "_file_build_ok", lambda path: False), \
                mock.patch.object(detect, "file_version", lambda path: "1.0.11.20"):
            d = self.detect()
        self.assertEqual(d["info"]["game_build"]["status"], "mismatch")
        w = [x for x in d["warnings"] if "1.0.12.74" in x]
        self.assertEqual(len(w), 1, d["warnings"])
        self.assertIn("游戏版本不是刷图器适配的 1.0.12.74（检测到 1.0.11.20）", w[0])
        self.assertIn("全部出错", w[0])
        self.assertIn("Steam", w[0])
        g = d["fields"]["game_dir"]
        self.assertTrue(g["ok"])                 # the directory itself is fine: a reminder, not "环境未就绪"
        self.assertFalse(g["complete"])
        self.assertTrue(any(c["level"] == "error" and "1.0.12.74" in c["label"] for c in g["checks"]))

    def test_build_mismatch_same_exe_version(self):
        # exe says 1.0.12.74 but the DLL differs: modified / damaged file
        with mock.patch.object(detect, "_file_build_ok", lambda path: False), \
                mock.patch.object(detect, "file_version", lambda path: "1.0.12.74"):
            d = self.detect()
        w = [x for x in d["warnings"] if "GameCore_XP2_FinalRelease.dll" in x]
        self.assertEqual(len(w), 1, d["warnings"])
        self.assertIn("验证游戏文件完整性", w[0])

    def test_build_dll_missing(self):
        os.remove(self.dll)
        d = self.detect()
        self.assertEqual(d["info"]["game_build"]["status"], "missing")
        self.assertTrue(any("没有找到游戏核心文件" in w and "GameCore_XP2_FinalRelease.dll" in w for w in d["warnings"]))
        self.assertTrue(detect.build_blocks_run(d["info"]["game_build"]))

    def test_build_dll_unreadable(self):
        def boom(path):
            raise PermissionError(13, "denied")
        with mock.patch.object(detect, "_file_build_ok", boom):
            d = self.detect()
        b = d["info"]["game_build"]
        self.assertEqual(b["status"], "error")
        self.assertFalse(detect.build_blocks_run(b))
        self.assertTrue(any("读不到游戏核心文件" in w for w in d["warnings"]))
        self.assertTrue(any(c["level"] == "info" for c in d["fields"]["game_dir"]["checks"]))

    def test_build_cached_by_file_state(self):
        calls = []

        def count(path):
            calls.append(path)
            return True
        with mock.patch.object(detect, "_file_build_ok", count):
            detect.gamecore_build(self.game)
            detect.gamecore_build(self.game)
            self.assertEqual(len(calls), 1)
            with open(self.dll, "a", encoding="utf-8") as f:       # size changes -> checked again
                f.write("x")
            detect.gamecore_build(self.game)
            self.assertEqual(len(calls), 2)

    def test_hid_version_verified(self):
        d = self.detect()
        self.assertEqual(d["info"]["hid_check"]["status"], "verified")
        self.assertEqual(d["info"]["hid_check"]["version"], "2.2")
        self.assertFalse(any("和而不同版本" in w or "math.random" in w for w in d["warnings"]), d["warnings"])

    def test_hid_version_newer_and_old_scripts(self):
        touch(os.path.join(self.mods, "Civ6HarmonyInDiversity", "DL.modinfo"), '<Mod id="x" version="2.3">')
        touch(os.path.join(self.mods, "Civ6HarmonyInDiversity", "Maps", "Lakes.lua"),
              "local a = math.random(1, 3)\n-- math.random(2) in a comment\nlocal b = TerrainBuilder.GetRandomNumber(3)\n")
        d = self.detect()
        c = d["info"]["hid_check"]
        self.assertEqual((c["status"], c["math_random"]), ("newer", 1))
        # an HID version that was never compared with the game is a calm note, not a reminder (mapfp.py)
        self.assertFalse(any("2.3" in w for w in d["warnings"]), d["warnings"])
        self.assertIn("版本 2.3", c["version_note"])
        self.assertTrue(any("1 处 math.random" in w for w in d["warnings"]), d["warnings"])
        # vanilla profile: HID is not used, so its version is not a reminder
        self._disable_hid()
        d = self.detect()
        self.assertFalse(any("和而不同版本" in w or "math.random" in w for w in d["warnings"]), d["warnings"])

    # ---------------------------------------------------------------- last game's mod set (Modding.log)
    SUK = "4922ba47-61e1-4b15-9281-db996b14522d"
    HIDM = "521B8777-0977-4859-A5EE-3E411A732E5C"
    UI = "aaaaaaaa-0000-0000-0000-000000000001"        # enabled, UI only (no data component)
    NOSAVE = "aaaaaaaa-0000-0000-0000-000000000002"    # enabled, data component, AffectsSavedGames=0
    OFF = "aaaaaaaa-0000-0000-0000-000000000003"       # explicitly disabled data mod

    def _mods_full(self):
        """The fake Mods.sqlite plus Components / LocalizedText and three more mods of the selected group."""
        c = sqlite3.connect(os.path.join(self.user, "Mods.sqlite"))
        c.executescript("""
        create table Components(ComponentRowId integer primary key, ModRowId, ComponentId, ComponentType);
        create table LocalizedText(ModRowId, Tag, Locale, Text);
        insert into Mods values (3,3,'%s',1),(4,4,'%s',1),(5,5,'%s',1);
        insert into ModProperties values (3,'Name','UI Mod'),(4,'Name','No Save Mod'),(4,'AffectsSavedGames','0'),
            (5,'Name','LOC_OFF_NAME'),(2,'AffectsSavedGames','1');
        insert into LocalizedText values (5,'LOC_OFF_NAME','en_US','Off Mod'),(5,'LOC_OFF_NAME','zh_Hans_CN','关掉的模组'),
            (2,'Other','zh_Hans_CN','x');
        insert into Components values (1,1,'a','UpdateDatabase'),(2,2,'b','UpdateDatabase'),(3,3,'c','ReplaceUIScript'),
            (4,4,'d','UpdateDatabase'),(5,5,'e','AddGameplayScripts');
        insert into ModGroupItems values (2,3,0),(2,4,0),(2,5,1);
        """ % (self.UI, self.NOSAVE, self.OFF))
        c.commit()
        c.close()

    def _modlog(self, target, loaded=False, mode="SINGLEPLAYER", db=None, offset=0.0, path=None):
        """Synthetic Modding.log: start-up DB save, a game (new or loaded) with `target` as its mods, then a
        main-menu configuration with other mods; its mtime makes the game's DB save fall on db's mtime + offset."""
        def block(t, mods):
            return ["[%.3f] Configuring game content" % t, "[%.3f] Enabled Mods (in no particular order):" % t,
                    "[%.3f] No active mods." % t, "[%.3f] Target Mods (in no particular order):" % t] + \
                   ["[%.3f] %s (Mod %d)" % (t, m, i) for i, m in enumerate(mods)] + \
                   ["[%.3f] Game configuration needs to change to match target config." % (t + 0.1)]
        L = ["[1000.000] Bootstrapping game content", "[1000.100] Saving a debug version of the gameplay database.",
             "[1000.200] Set Default Enabled Mods", "[1000.200] Game Mode: Single-Player"]
        L += block(1001.0, [self.SUK, self.HIDM, self.UI, self.NOSAVE])
        if loaded:
            L += ["[1010.000] Stage: Loading a save", "[1010.100] Stage: Configure Content", "[1010.100] Game Mode: %s" % mode]
            L += block(1010.2, target)
            L += ["[1020.000] Saving a debug version of the gameplay database.", "[1022.000] Stage: Unserializing Game State"]
        else:
            L += block(1010.0, target)
            L += ["[1011.000] Stage: Configure Content", "[1011.000] Game Mode: %s" % mode,
                  "[1020.000] Saving a debug version of the gameplay database.", "[1021.000] Stage: Initializing a new game"]
        L += ["[1100.000] Set Default Enabled Mods", "[1100.000] Game Mode: Single-Player"]
        L += block(1100.5, [self.SUK, self.HIDM, self.UI, self.NOSAVE, self.OFF])   # back in the main menu
        L += ["[1200.000] Modding Framework - Shutting down framework."]
        p = path or os.path.join(self.user, "Logs", "Modding.log")
        touch(p, "\n".join(L) + "\n")
        db = db or os.path.join(self.user, "Cache", "DebugGameplay.sqlite")
        t = os.path.getmtime(db) + offset + (1200.0 - 1020.0)
        os.utime(p, (t, t))
        return p

    def _age_cache(self, hours=1.0):
        """Cache DBs written `hours` ago, Mods.sqlite a little before that (no older-than-Mods.sqlite reminder)."""
        t = time.time() - hours * 3600
        for f in ("DebugGameplay.sqlite", "DebugConfiguration.sqlite"):
            os.utime(os.path.join(self.user, "Cache", f), (t, t))
        os.utime(os.path.join(self.user, "Mods.sqlite"), (t - 100, t - 100))

    def test_lastgame_parse_log(self):
        p = self._modlog([self.SUK, self.HIDM], loaded=True)
        g = lastgame.parse_log(p)["game"]
        self.assertEqual((g["loaded"], g["mode"], g["save_ts"]), (True, "SINGLEPLAYER", 1020.0))
        self.assertEqual(g["mods"], [self.SUK, self.HIDM.lower()])       # the game's mods, not the main menu's
        g = lastgame.parse_log(self._modlog([self.SUK]))["game"]
        self.assertEqual((g["loaded"], g["mods"]), (False, [self.SUK]))
        # only the start-up DB save (game sitting in the main menu): no game
        touch(p, "[5.0] Saving a debug version of the gameplay database.\n[6.0] Configuring game content\n")
        self.assertIsNone(lastgame.parse_log(p)["game"])
        self.assertIsNone(lastgame.parse_log(os.path.join(self.r, "nolog.log")))

    def test_lastgame_log_must_match_db_time(self):
        db = os.path.join(self.user, "Cache", "DebugGameplay.sqlite")
        p = self._modlog([self.SUK], loaded=True, offset=-0.2)
        self.assertIsNotNone(lastgame.game_of_db(p, db))
        for off in (-3600.0, 600.0):          # the DB was written in another session / long after the log's DB save
            p = self._modlog([self.SUK], loaded=True, offset=off)
            self.assertIsNone(lastgame.game_of_db(p, db), off)

    def test_lastgame_compare(self):
        self._mods_full()
        ms = os.path.join(self.user, "Mods.sqlite")
        st = lastgame.group_state(ms)
        self.assertEqual(st["group"], "mine")
        self.assertEqual(st["on"], {self.SUK, self.HIDM.lower(), self.UI})      # NOSAVE: AffectsSavedGames=0
        self.assertEqual(st["off"], {self.OFF})
        self.assertEqual(st["names"][self.OFF], "关掉的模组")
        full = {"mods": [self.SUK, self.HIDM], "loaded": True, "mode": "SINGLEPLAYER", "time": "t"}
        self.assertEqual(lastgame.check(full, ms, "live")["status"], "match")   # UI / NOSAVE missing: no matter
        r = lastgame.check(dict(full, mods=[self.SUK]), ms, "live")
        self.assertEqual((r["status"], r["missing"], r["extra_n"]), ("mismatch", ["HID"], 0))
        r = lastgame.check(dict(full, mods=[self.SUK, self.HIDM, self.OFF]), ms, "live")
        self.assertEqual((r["status"], r["extra"]), ("mismatch", ["关掉的模组"]))
        self.assertIn("关掉的模组", lastgame.message(r))
        # a new single-player game is set up from the selected group: never reported
        r = lastgame.check(dict(full, mods=[self.SUK], loaded=False), ms, "live")
        self.assertEqual(r["status"], "new_game")
        self.assertIsNone(lastgame.message(r))
        r = lastgame.check(dict(full, mods=[self.SUK], loaded=False, mode="INTERNET"), ms, "live")
        self.assertEqual(r["status"], "mismatch")
        self.assertEqual(lastgame.check(None, ms, "live")["status"], "unknown")
        self.assertEqual(lastgame.check(full, os.path.join(self.r, "none.sqlite"), "live")["status"], "unknown")

    def test_lastgame_no_reminder_for_own_game(self):
        self._mods_full()
        self._modlog([self.SUK, self.HIDM, self.UI])
        d = self.detect()
        self.assertEqual(d["info"]["last_game"]["status"], "new_game")
        self.assertFalse(any("读了别人的存档" in w for w in d["warnings"]), d["warnings"])
        self._modlog([self.SUK, self.HIDM, self.UI], loaded=True)               # own save, same mods
        d = self.detect()
        self.assertEqual(d["info"]["last_game"]["status"], "match")
        self.assertFalse(any("读了别人的存档" in w for w in d["warnings"]), d["warnings"])
        # no log at all: nothing to say
        os.remove(os.path.join(self.user, "Logs", "Modding.log"))
        d = self.detect()
        self.assertEqual(d["info"]["last_game"]["status"], "unknown")
        self.assertFalse(any("读了别人的存档" in w for w in d["warnings"]), d["warnings"])

    def test_lastgame_reminder_for_foreign_save(self):
        import diag
        self._mods_full()
        self._modlog([self.SUK], loaded=True)                                    # HID missing from the save
        d = self.detect()
        self.assertEqual(d["info"]["last_game"]["status"], "mismatch")
        w = [x for x in d["warnings"] if "读了别人的存档" in x]
        self.assertEqual(len(w), 1, d["warnings"])
        self.assertIn("游戏缓存数据库", w[0])
        self.assertIn("（mine）", w[0])
        self.assertIn("HID", w[0])
        text = diag.run_report("0", "e", {}, {}, d)
        self.assertIn("上一局的模组组合：缓存数据库：读取存档", text)
        self.assertIn("提醒：" + w[0], text)
        # a log that does not belong to this DB (other session) is not trusted
        self._modlog([self.SUK], loaded=True, offset=-3600)
        d = self.detect()
        self.assertEqual(d["info"]["last_game"]["status"], "unknown")
        self.assertFalse(any("读了别人的存档" in x for x in d["warnings"]))

    def test_lastgame_not_doubled_with_stale_reminder(self):
        self._mods_full()
        t = os.path.getmtime(os.path.join(self.user, "Mods.sqlite"))
        db = os.path.join(self.user, "Cache", "DebugGameplay.sqlite")
        os.utime(db, (t - 3600, t - 3600))
        self._modlog([self.SUK], loaded=True)
        d = self.detect()
        self.assertEqual(d["info"]["last_game"]["status"], "mismatch")
        self.assertTrue(any("早于 Mods.sqlite" in x for x in d["warnings"]))
        self.assertFalse(any("读了别人的存档" in x for x in d["warnings"]), d["warnings"])

    def test_lastgame_kept_with_snapshot(self):
        # the foreign save's DB is kept as a copy; later the game sits in the main menu and the copy is used
        self._mods_full()
        self._db(os.path.join(self.user, "Cache", "DebugGameplay.sqlite"), "hid")
        self._age_cache()
        self._modlog([self.SUK], loaded=True)
        detect._REMEMBERED.clear()
        d = self.detect()
        self.assertEqual(d["info"]["last_game"]["status"], "mismatch")
        recs = glob.glob(os.path.join(self.r, "home", "db_snapshots", "*", lastgame.SNAPSHOT_RECORD))
        self.assertEqual(len(recs), 1)
        self._db(os.path.join(self.user, "Cache", "DebugGameplay.sqlite"), "base")   # main menu, new session
        os.remove(os.path.join(self.user, "Logs", "Modding.log"))
        d = self.detect()
        self.assertEqual(d["fields"]["gameplay_db"]["source"], "saved")
        self.assertEqual((d["info"]["last_game"]["status"], d["info"]["last_game"]["source"]), ("mismatch", "saved"))
        self.assertTrue(any("正在使用的保存数据" in x and "读了别人的存档" in x for x in d["warnings"]), d["warnings"])
        # an older copy without a record: unknown, no reminder
        os.remove(recs[0])
        d = self.detect()
        self.assertEqual(d["info"]["last_game"]["status"], "unknown")
        self.assertFalse(any("读了别人的存档" in x for x in d["warnings"]))


if __name__ == "__main__":
    unittest.main()
