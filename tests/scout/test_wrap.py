"""Maps that do not wrap east-west (InlandSea, Tilted_Axis): the script's own GetMapInitData decides; loading and drawing."""
import os
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
for _p in (os.path.join(HERE, "..", ".."), os.path.join(HERE, "..", "..", "seedscout", "mapgen")):
    if os.path.isfile(os.path.join(_p, "session.py")):
        sys.path.insert(0, os.path.abspath(_p))
        break

sys.path.insert(0, os.path.join(sys.path[0], "scout"))
import hexgeo  # noqa: E402
import session  # noqa: E402

INIT = "function GetMapInitData(MapSize)\n\tlocal WrapX = %s;\n\treturn {Width = 1, Height = 1, WrapX = WrapX,}\nend\n"


class ScriptWrap(unittest.TestCase):
    def wrap(self, text):
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "m.lua")
            with open(p, "w", encoding="utf-8") as f:
                f.write(text)
            return session.script_wrap_x(p)

    def test_rules(self):
        self.assertTrue(self.wrap("function GenerateMap()\n\tlocal WrapX = false;\nend\n"))   # not in GetMapInitData
        self.assertFalse(self.wrap(INIT % "false" + "function GenerateMap()\nend\n"))
        self.assertTrue(self.wrap(INIT % "true"))
        self.assertTrue(self.wrap("-- " + (INIT % "false").replace("\n", "\n-- ")))              # commented out

    def test_grid_edges(self):
        g = hexgeo.Grid(10, 6, False)
        self.assertEqual(g.distance(g.index(0, 2), g.index(9, 2)), 9)
        self.assertEqual(hexgeo.Grid(10, 6, True).distance(20, 29), 1)


if __name__ == "__main__":
    unittest.main()
