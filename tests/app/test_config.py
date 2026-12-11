import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), "seedscout", "mapgen", "app"))
import config  # noqa: E402


class ConfigTest(unittest.TestCase):
    def test_round_trip_and_defaults(self):
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "config.json")
            c = config.load(p)
            self.assertEqual(c["mods"]["mode"], "auto")
            self.assertIn("game_dir", c["paths"])
            c["paths"]["game_dir"] = r"D:\Games\Civ6"
            c["presets"]["千河 哈瓦那"] = {"script": "MOD:Rivers.lua", "filter": {"require": {"sea_within": 9}}}
            c["mods"] = {"mode": "custom", "custom": {"suk_oceans": False}}
            c["extra_future_key"] = 1
            config.save(c, p)
            c2 = config.load(p)
            self.assertEqual(c2["paths"]["game_dir"], r"D:\Games\Civ6")
            self.assertEqual(c2["presets"]["千河 哈瓦那"]["filter"]["require"]["sea_within"], 9)
            self.assertEqual(c2["mods"]["custom"], {"suk_oceans": False})
            self.assertEqual(c2["extra_future_key"], 1)
            self.assertEqual(c2["paths"]["mods_dir"], "")      # defaults merged in

    def test_corrupt_file(self):
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "config.json")
            with open(p, "w") as f:
                f.write("{not json")
            self.assertEqual(config.load(p)["version"], 1)

    def test_home_env(self):
        import paths
        with tempfile.TemporaryDirectory() as d:
            old = os.environ.get("AUTOCIV_ROLLER_HOME")
            os.environ["AUTOCIV_ROLLER_HOME"] = os.path.join(d, "h")
            try:
                self.assertEqual(paths.config_path(), os.path.join(d, "h", "config.json"))
            finally:
                if old is None:
                    del os.environ["AUTOCIV_ROLLER_HOME"]
                else:
                    os.environ["AUTOCIV_ROLLER_HOME"] = old

    def test_path_validation(self):
        v = config.validate_path_value
        self.assertEqual(v("game_dir", ""), "")
        self.assertTrue(v("game_dir", r"D:\x\y").endswith("y"))
        for bad in ("relative\\dir", r"\\server\share", "C:\\a\nb", 'C:\\a"b', 123):
            with self.assertRaises(ValueError):
                v("game_dir", bad)
        with self.assertRaises(ValueError):
            v("not_a_field", r"C:\x")
        with self.assertRaises(ValueError):
            v("python_exe", r"C:\x\calc.bat")

    def test_mods_validation(self):
        self.assertEqual(config.validate_mods({"mode": "custom", "custom": {"a": True}}, {"a"})["custom"], {"a": True})
        for bad in ({"mode": "x"}, {"mode": "custom", "custom": {"zzz": True}}, {"mode": "auto", "custom": {"a": 1}}):
            with self.assertRaises(ValueError):
                config.validate_mods(bad, {"a"})


if __name__ == "__main__":
    unittest.main()
