"""The name table (scout/l10n.py) always belongs to the gameplay DB in use, also when the game replaces that file while
the table is made. A table of the main-menu data shows English names AND changes the order of random leaders."""
import json
import os
import sqlite3
import sys
import tempfile
import unittest
from unittest import mock

APP = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), "seedscout", "mapgen", "app")
MAPGEN = os.path.dirname(APP)
for p in (APP, MAPGEN, os.path.join(MAPGEN, "scout"), os.path.join(MAPGEN, "setup")):
    if p not in sys.path:
        sys.path.insert(0, p)
import l10n  # noqa: E402
import leader_values  # noqa: E402

BASE = {"LEADER_A": ("CIVILIZATION_X", "LOC_A")}
HD = dict(BASE, LEADER_B=("CIVILIZATION_X", "LOC_B"), LEADER_C=("CIVILIZATION_X", "LOC_C"))
TEXT = {"LOC_A": "中", "LOC_B": "阿", "LOC_C": "波"}         # pinyin order B, C, A; by type name A, B, C


def write_db(path, leaders, hd):
    if os.path.exists(path):
        os.remove(path)
    c = sqlite3.connect(path)
    c.executescript("create table Leaders(LeaderType, Name, IsBarbarianLeader default 0);"
                    "create table Civilizations(CivilizationType, Name, StartingCivilizationLevelType);"
                    "create table CivilizationLeaders(CivilizationType, LeaderType);"
                    "insert into Civilizations values('CIVILIZATION_X','LOC_X','CIVILIZATION_LEVEL_FULL_CIV');")
    if hd:
        c.execute("create table HD_Things(a)")
    for l, (civ, tag) in leaders.items():
        c.execute("insert into Leaders(LeaderType, Name) values(?,?)", (l, tag))
        c.execute("insert into CivilizationLeaders values(?,?)", (civ, l))
    c.commit()
    c.close()


class NameTable(unittest.TestCase):
    def setUp(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.live, self.saved = os.path.join(t.name, "live.sqlite"), os.path.join(t.name, "saved.sqlite")
        write_db(self.live, HD, True)
        write_db(self.saved, HD, True)
        self.text = os.path.join(t.name, "text.sql")
        with open(self.text, "w", encoding="utf-8") as f:
            f.write("INSERT INTO LocalizedText (Language, Tag, Text) VALUES %s;"
                    % ", ".join("('zh_Hans_CN','%s','%s')" % kv for kv in TEXT.items()))
        self.during = lambda: None
        self.builds = 0

        def files(_hid=True):
            self.builds += 1
            self.during()
            return [], [self.text], []
        for m in (mock.patch.object(l10n, "CACHE", os.path.join(t.name, "names.json")), mock.patch.object(l10n, "_source_files", files),
                  mock.patch.object(l10n.Names, "_inst", None), mock.patch.object(l10n.Names, "_sig", None)):
            m.start()
            self.addCleanup(m.stop)

    def order(self):
        e = mock.Mock()
        e.localization_db.return_value = ""
        return leader_values.derive(self.saved, "zh_Hans_CN", e)[0][len(leader_values.RANDOM_ENTRIES):]

    def test_replaced_while_building(self):
        self.during = lambda: write_db(self.live, BASE, False)
        l10n.ensure(self.live)
        self.during = lambda: None
        self.assertEqual(l10n.Names.for_db(self.saved).zh("LEADER_B"), "阿")

    def test_replaced_before_building(self):
        """The table then holds the menu data and says so: the next use of the HD data makes it again."""
        l10n.types_key(l10n.read_types(self.live))
        write_db(self.live, BASE, False)
        l10n.build(db=self.live, verbose=False)
        self.assertEqual(l10n.Names.get().zh("LEADER_B"), "B")
        self.assertTrue(l10n.ensure(self.saved))
        self.assertEqual(l10n.Names.get().zh("LEADER_B"), "阿")       # also in a process that had read the old one
        self.assertFalse(l10n.ensure(self.saved))

    def test_table_of_an_older_version(self):
        """0.5.3 could leave a menu table marked as fitting (names.json.fp): it has no key, so it is made again."""
        with open(l10n.CACHE, "w", encoding="utf-8") as f:
            json.dump({"types": {"LEADER_A": {"zh": "中", "tag": "LOC_A"}}}, f)
        self.assertEqual(self.order(), ["LEADER_B", "LEADER_C", "LEADER_A"])
        self.assertEqual(self.order(), ["LEADER_B", "LEADER_C", "LEADER_A"])
        self.assertEqual(self.builds, 1)

    def test_empty_db_keeps_the_table(self):
        l10n.ensure(self.saved)
        write_db(self.live, {}, False)
        with self.assertRaises(ValueError):
            l10n.ensure(self.live)
        self.assertEqual(l10n.Names.get().zh("LEADER_B"), "阿")


if __name__ == "__main__":
    unittest.main()
