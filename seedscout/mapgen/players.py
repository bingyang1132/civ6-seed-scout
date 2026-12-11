"""Game setup model: which players exist at map generation, their IDs, civ/leader types.

Input: --players JSON (file path or inline JSON), one of
  {"majors": [{"civ": "CIVILIZATION_X", "leader": "LEADER_Y"}, ...],
   "minors": [{"civ": "CIVILIZATION_Z", "leader": "LEADER_MINOR_CIV_Z"}, ...],
   "ids": {"majors": [0, 1, ...], "minors": [8, 9, ...]},      (optional, default below)
   "barbarians": true}                                           (optional)
or {"num_majors": 8, "num_minors": 12}  (types filled from the deterministic default list below),
or the output of setup/resolve_players.py or capture/players_from_log.py (same keys).

ID layout (DEFAULT, [I]): majors 0..N-1 in input order, minors N..N+M-1, barbarian 63 (what in-game captures
  show; a capture records the real IDs).
Defaults when only counts (or nothing) are given: N = Maps.DefaultPlayers (Std 8, Huge 12),
  M = MapSizes.DefaultCityStates -- the setup screen defaults: with city_state_defaults="hid" (session.py
  default) from HD_CityStatesDiversity Core/PostConfig.sql (Small 12, Std 16, Huge 24); with "config_db" from
  the configuration DB (Std 12, Huge 18).
  Civ/leader choice in a real game is random (game RNG, before map generation): the default list here is a
  deterministic placeholder (first full civs by LeaderType, one leader per civ, no OceanStart leader; city
  states by CivilizationType) and is NOT representative of any real game; setup/resolve_players.py computes the
  real one from the game seed.
GetWasEverAliveCount = N + M (+1 barbarian) [I] -- AddGoodies only loops 0..count-1 over
  Players[i]:WasEverAlive(), so any count >= N+M gives the same result. Players[i] exists for every slot 0..63
  (WasEverAlive false for unused slots) [I].
"""
import json
import os
import sqlite3

import env

BARBARIAN_ID = 63
# The user's real setup runs the mod HD_CityStatesDiversity, whose Core/PostConfig.sql updates
# MapSizes.DefaultCityStates (Duel 4, Tiny 8, Small 12, Standard 16, Large 20, Huge 24). The DebugConfiguration
# snapshot above predates/omits it (vanilla Std 12, Huge 18). CITY_STATE_DEFAULTS selects the source:
#   "hid"       -> parsed from PostConfig.sql (default of session.py since the HID map-script round)
#   "config_db" -> the snapshot (kept for the existing regression matrix, run_all.py passes it explicitly)
HID_POSTCONFIG_REL = os.path.join("Core", "PostConfig.sql")      # inside the HD_CityStatesDiversity mod


def hid_postconfig_path():
    d = env.current().find_mod(env.HD_CSD_GUID, env.HD_CSD_FOLDER)
    return os.path.join(d, HID_POSTCONFIG_REL) if d else ""


def __getattr__(name):            # old module constants, now resolved at use time
    if name == "CFG_DB":
        return env.current().get("config_db")
    if name == "HID_POSTCONFIG":
        return hid_postconfig_path()
    raise AttributeError(name)


def _cfg_default_city_states(size):
    try:
        c = sqlite3.connect(f"file:{env.current().require('config_db')}?mode=ro", uri=True)
        r = c.execute("select DefaultCityStates from MapSizes where Domain='StandardMapSizes' and MapSizeType=?",
                      (size,)).fetchone()
        return int(r[0]) if r else None
    except sqlite3.Error:
        return None


def _hid_default_city_states(size):
    """DefaultCityStates from the active `update MapSizes set ... DefaultCityStates = N ... MapSizeType = '...'`
    lines of HD_CityStatesDiversity Core/PostConfig.sql (commented-out lines ignored)."""
    import re
    try:
        txt = open(hid_postconfig_path(), encoding="utf-8-sig").read()
    except OSError:
        return None
    for line in txt.splitlines():
        if line.lstrip().startswith("--"):
            continue
        m = re.search(r"update\s+MapSizes\s+set\s+(.*?)\s+where\s+(.*?);", line, re.I)
        if not m:
            continue
        d = re.search(r"DefaultCityStates\s*=\s*(\d+)", m.group(1), re.I)
        t = re.search(r"MapSizeType\s*=\s*'([A-Z_]+)'", m.group(2))
        dom = re.search(r"Domain\s*=\s*'([A-Za-z]+)'", m.group(2))
        if d and t and t.group(1) == size and (dom is None or dom.group(1) == "StandardMapSizes"):
            return int(d.group(1))
    return None


def default_lists(gi):
    civ_level = {r["CivilizationType"]: r.get("StartingCivilizationLevelType") for r in gi.rows("Civilizations")}
    ocean = set()
    if gi.has_table("Leaders_XP2"):
        ocean = {r["LeaderType"] for r in gi.rows("Leaders_XP2") if r.get("OceanStart")}
    majors, minors, seen = [], [], set()
    for r in sorted(gi.rows("CivilizationLeaders"), key=lambda r: r["LeaderType"]):
        c, l = r["CivilizationType"], r["LeaderType"]
        if civ_level.get(c) == "CIVILIZATION_LEVEL_FULL_CIV" and c not in seen and l not in ocean:
            seen.add(c)
            majors.append({"civ": c, "leader": l})
    for r in sorted(gi.rows("CivilizationLeaders"), key=lambda r: r["CivilizationType"]):
        if civ_level.get(r["CivilizationType"]) == "CIVILIZATION_LEVEL_CITY_STATE":
            minors.append({"civ": r["CivilizationType"], "leader": r["LeaderType"]})
    return majors, minors


class Setup:
    def __init__(self, gi, size_type, spec=None, city_state_defaults="hid"):
        self.gi = gi
        self.city_state_defaults = city_state_defaults
        self.notes = []
        spec = spec or {}
        maps = {r["MapSizeType"]: r for r in gi.rows("Maps")}
        dmaj, dmin = default_lists(gi)
        if "majors" in spec:
            self.majors = list(spec["majors"])
        else:
            n = spec.get("num_majors", maps[size_type].get("DefaultPlayers", 8))
            self.majors = dmaj[:n]
            self.notes.append(f"majors: {n} from the deterministic placeholder list (NOT game-representative)")
        if "minors" in spec:
            self.minors = list(spec["minors"])
        else:
            m = spec.get("num_minors")
            if m is None:
                if city_state_defaults == "hid":
                    m = _hid_default_city_states(size_type)
                    src = "HD_CityStatesDiversity Core/PostConfig.sql"
                elif city_state_defaults == "config_db":
                    m = _cfg_default_city_states(size_type)
                    src = "DebugConfiguration snapshot MapSizes"
                else:
                    raise ValueError(f"city_state_defaults: {city_state_defaults!r}")
                self.notes.append(f"minor count {m}: DefaultCityStates from {src}")
                if m is None:
                    m = int(1.5 * len(self.majors))
            if m > len(dmin):
                raise ValueError(f"{m} city states requested, placeholder list has {len(dmin)}")
            self.minors = dmin[:m]
            self.notes.append(f"minors: {m} from the deterministic placeholder list (NOT game-representative)")
        ids = spec.get("ids") or {}
        N, M = len(self.majors), len(self.minors)
        self.major_ids = list(ids.get("majors", range(N)))
        self.minor_ids = list(ids.get("minors", range(N, N + M)))
        if "ids" not in spec:
            self.notes.append("player IDs: default layout majors 0..N-1, minors N..N+M-1 [I]")
        self.barbarians = bool(spec.get("barbarians", True))
        self.by_id = {}
        for pid, p in zip(self.major_ids, self.majors):
            self.by_id[pid] = {"civ": p["civ"], "leader": p["leader"], "major": True}
        for pid, p in zip(self.minor_ids, self.minors):
            self.by_id[pid] = {"civ": p["civ"], "leader": p["leader"], "major": False}
        if self.barbarians:
            self.by_id.setdefault(BARBARIAN_ID, {"civ": "CIVILIZATION_BARBARIAN", "leader": "LEADER_BARBARIAN",
                                                 "major": False, "barbarian": True})
        self.was_ever_alive_count = N + M + (1 if self.barbarians else 0)
        self.start_plot = {}          # pid -> plot index (Player StartingValues location)

    @staticmethod
    def load(arg):
        if arg is None:
            return None
        if os.path.isfile(arg):
            with open(arg, encoding="utf-8") as f:
                return json.load(f)
        return json.loads(arg)

    def as_dict(self):
        return {"city_state_defaults": self.city_state_defaults, "major_ids": self.major_ids, "minor_ids": self.minor_ids, "barbarians": self.barbarians,
                "players": {str(k): v for k, v in sorted(self.by_id.items())},
                "was_ever_alive_count": self.was_ever_alive_count, "notes": self.notes}
