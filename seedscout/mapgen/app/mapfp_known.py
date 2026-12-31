"""Map scripts whose maps were compared plot by plot with real games (used by mapfp.py; python mapfp.py prints the
digests of this machine). Add a line when the captures of a new version passed; keep the old ones: their maps are
still right."""

MAPS = {        # data profile -> {digest of the map scripts: what was compared}
    "hid": {"e2f80085": "Harmony in Diversity 2.2, map files of 2026-09-03: 8 games, 2026-12",
            "5c096651": "Harmony in Diversity that places sea resources itself, 2026-12-22: 1 game (Continents, small), 2026-12-27",
            "955d687d": "Harmony in Diversity 75a65c6 (scattered hills), 2 games (Continents, duel; Rivers_And_Lakes, huge), 2026-12-29 / 31"},
    "vanilla": {"8869dc43": "Gathering Storm 1.0.12.74: 2 games (Continents, small; one with both map modes), 2026-12"},
}
POST = {        # post-pass entry (postpass.POSTPASS_MODS key) -> {digest: what was compared}
    "suk_oceans": {"55aa509b": "Sukritact's Oceans in the 8 Harmony in Diversity games",
                   "1a00e735": "Sukritact's Oceans + HD_SkipSukMapGen.lua: 1 game, 2026-12-27"},
    "bd_wetlands": {"2346319b": "BD - Wetlands in the 8 Harmony in Diversity games"},
}
