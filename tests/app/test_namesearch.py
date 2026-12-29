"""What the page's name search needs from the server: English names (never made from the type id) and the pinyin table
(static/pinyin.js). The matching itself is JavaScript (static/app.js, searchHit)."""
import json
import os
import re
import sqlite3
import sys
import tempfile
import unittest

APP = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), "seedscout", "mapgen", "app")
sys.path.insert(0, APP)
import gamedata  # noqa: E402
import hidmeta  # noqa: E402

sys.path.insert(0, os.path.join(os.path.dirname(APP), "scout"))
import l10n  # noqa: E402


def pinyin_table():
    """{char: {syllables}} of static/pinyin.js."""
    with open(os.path.join(APP, "static", "pinyin.js"), encoding="utf-8") as f:
        words = re.search(r'const PINYIN = "([^"]*)";', f.read()).group(1).split(" ")
    out = {}
    for w in words:
        s = re.match(r"[a-z]+", w).group(0)
        for c in w[len(s):]:
            out.setdefault(c, set()).add(s)
    return out


class EnglishTest(unittest.TestCase):
    TYPES = {"LEADER_A": {"zh": "居鲁士", "en": "Cyrus"}, "CIVILIZATION_A": {"zh": "波斯", "en": "LOC_CIVILIZATION_A_NAME"},
             "CIVILIZATION_CS": {"zh": "阿卡德"}, "RESOURCE_X": {"zh": "小麦", "en": "小麦"}, "RESOURCE_Y": {"zh": "石", "en": ""}}

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        p = os.path.join(self.tmp.name, "l10n_zh.json")
        with open(p, "w", encoding="utf-8") as f:
            json.dump({"types": self.TYPES}, f)
        self.names = l10n.Names(p)
        self.db = os.path.join(self.tmp.name, "g.sqlite")
        con = sqlite3.connect(self.db)
        con.executescript("""
            create table Leaders (LeaderType, IsBarbarianLeader default 0, InheritFrom);
            create table CivilizationLeaders (LeaderType, CivilizationType);
            create table Civilizations (CivilizationType, StartingCivilizationLevelType);
            insert into Leaders (LeaderType) values ('LEADER_A');
            insert into CivilizationLeaders values ('LEADER_A', 'CIVILIZATION_A');
            insert into Civilizations values ('CIVILIZATION_A', 'CIVILIZATION_LEVEL_FULL_CIV'),
                                             ('CIVILIZATION_CS', 'CIVILIZATION_LEVEL_CITY_STATE');""")
        con.commit()
        con.close()

    def tearDown(self):
        self.tmp.cleanup()

    def test_en_name(self):
        self.assertEqual(self.names.en_name("LEADER_A"), "Cyrus")
        for t in ("CIVILIZATION_A", "CIVILIZATION_CS", "RESOURCE_X", "RESOURCE_Y", "RESOURCE_UNKNOWN", None):
            self.assertEqual(self.names.en_name(t), "", t)      # tag / missing / Chinese / empty / unknown

    def test_lists(self):
        ld, cs = gamedata.leaders(self.db, self.names), gamedata.city_states(self.db, self.names)
        self.assertEqual((ld[0]["leader_zh"], ld[0]["leader_en"], ld[0]["civ_zh"], ld[0]["civ_en"]), ("居鲁士", "Cyrus", "波斯", ""))
        self.assertEqual((cs[0]["zh"], cs[0]["en"]), ("阿卡德", ""))
        self.assertEqual(gamedata.leaders(self.db)[0]["leader_en"], "")          # no name table at all
        self.assertEqual({s["en"] for s in gamedata.map_sizes()}, {"Duel", "Tiny", "Small", "Standard", "Large", "Huge"})

    def test_map_scripts(self):
        hid, game = os.path.join(self.tmp.name, "hid"), os.path.join(self.tmp.name, "game")
        en = os.path.join(game, "DLC", "Expansion2", "Text", "en_US")
        for d in (os.path.join(hid, "Maps"), os.path.join(hid, "Configs"), en):
            os.makedirs(d)
        for f in ("Rivers.lua", "Odd.lua"):
            open(os.path.join(hid, "Maps", f), "w").close()
        with open(os.path.join(hid, "Configs", "HD_Texts.sql"), "w", encoding="utf-8") as f:
            f.write('insert into EnglishText (Tag, Text) values\n ("LOC_MAP_RIVERS_NAME", \t"Rivers ""N"""),\n ("LOC_OTHER", "x");\n'
                    'insert into LocalizedText (Language, Tag, Text) values ("zh_Hans_CN", "LOC_MAP_RIVERS_NAME", "千河");')
        by = {e["file"]: e for e in gamedata.map_scripts(hid)}               # no localization DB, no game folder
        self.assertEqual((by["Rivers.lua"]["zh"], by["Rivers.lua"]["en"], by["Odd.lua"]["en"]), ("千河", 'Rivers "N"', ""))
        with open(os.path.join(en, "Expansion2_ConfigText.xml"), "w", encoding="utf-8") as f:
            f.write('<GameData><BaseGameText><Row Tag="LOC_MAP_TERRA">\n <Text>Terra</Text></Row></BaseGameText></GameData>')
        van = {e["file"]: e for e in gamedata.vanilla_map_scripts(game)}
        self.assertEqual((van["Terra.lua"]["en"], van["Lakes.lua"]["en"]), ("Terra", ""))


class TableTest(unittest.TestCase):
    def test_readings(self):
        t = pinyin_table()
        for c, want in {"居": "ju", "长": "chang zhang", "重": "chong zhong", "乐": "le yue", "朝": "chao zhao", "都": "dou du",
                        "塞": "sai se", "藏": "cang zang", "单": "chan dan shan", "曾": "ceng zeng", "女": "nv", "略": "lve"}.items():
            self.assertEqual(t[c], set(want.split()), c)

    def test_gb2312(self):
        t, miss = pinyin_table(), []
        for hi in range(0xB0, 0xF8):
            for lo in range(0xA1, 0xFF):
                try:
                    c = bytes((hi, lo)).decode("gb2312")
                except UnicodeDecodeError:
                    continue
                if c not in t:
                    miss.append(c)
        self.assertEqual(miss, ["呒"])          # its only reading is ḿ

    @unittest.skipUnless(os.path.isfile(l10n.CACHE), "no name table on this machine")
    def test_names_of_this_machine(self):
        t = pinyin_table()
        with open(l10n.CACHE, encoding="utf-8") as f:
            names = [e.get("zh") or "" for e in json.load(f)["types"].values()]
        names += list(hidmeta.CS_CATEGORY_ZH.values()) + list(gamedata.SIZE_ZH.values()) + list(gamedata.VANILLA_ZH.values())
        self.assertEqual({c for n in names for c in n if "\u3400" <= c <= "\u9fff"} - set(t), set())


if __name__ == "__main__":
    unittest.main()
