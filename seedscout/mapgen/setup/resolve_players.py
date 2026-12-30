"""Offline reimplementation of how Civ VI resolves RANDOM players at game creation (single player).

Steps, in the game's order:
  1. random leaders: for each participating player id in ascending order, a random leader of a civilization
     that is not in use yet;
  2. random city-states: one shuffle of the available city-states (nothing assigned by default);
  3. dependent values (NO_BARBARIANS, FREE_CITIES, CITY_STATE_COUNT) -> the city-states are added (a second
     shuffle).
All draws come from the game sync RNG, which the game seeds with GAME_SYNC_RANDOM_SEED immediately before.
Generator: s = s*1103515245+12345, r = ((s>>16)*u16(max))>>16.

Inputs that are NOT derivable from the seeds and must match the game:
  * the gameplay database (which civs / leaders / city-states exist and their rowid order) = mod set;
  * the per-player LEADER_VALUES list written by the frontend (sorted by localized name: depends on the UI
    language, DLC ownership and mods). Only the order of leaders WITHIN one civilization matters (and which
    leaders are present). Default: leader_values.auto() = the latest GameCoreAppConfig.log if it matches the
    gameplay DB, else derived from the DB + localized names + ICU collation (see leader_values.py).

CLI:
  python resolve_players.py --game-seed 3300763906 --majors 2 --city-states 4
  python resolve_players.py --game-seed 123 --size MAPSIZE_HUGE --human LEADER_TRAJAN --city-states 24 -o p.json
  python resolve_players.py --check-save "...\\Saves\\Single\\x.Civ6Save"     (compare with a real game)
  python resolve_players.py --selftest
Output JSON = the --players format of mapgen/session.py (players.py), plus extra keys (trace, inputs).
"""
import argparse
import glob
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.dirname(HERE))
import config_sources  # noqa: E402
import env  # noqa: E402
import leader_values  # noqa: E402
import playersetup  # noqa: E402

# Fixture of the selftest (the logged 2026-12-10 19:56 game); NOT the default for other runs (see leader_values.py)
FIXTURE_LEADER_VALUES = os.path.join(HERE, "leader_values_default.json")


def default_gameplay_db():
    return env.current().require("gameplay_db")


def default_config_db():
    return env.current().require("config_db")


def saves_glob():
    return os.path.join(env.current().saves_dir(), "**", "*.Civ6Save")


def __getattr__(name):            # old module constants, now resolved at use time
    f = {"DEFAULT_GAMEPLAY_DB": default_gameplay_db, "DEFAULT_CONFIG_DB": default_config_db, "SAVES_GLOB": saves_glob,
         "DEFAULT_LEADER_VALUES": lambda: FIXTURE_LEADER_VALUES}
    if name in f:
        return f[name]()
    raise AttributeError(name)

A, C, MASK = 1103515245, 12345, 0xFFFFFFFF
FREE_CITIES_ID, BARBARIAN_ID = 62, 63


class SyncRandom:
    def __init__(self, seed):
        self.seed = seed & MASK
        self.trace = []

    def get(self, n, label="Unknown"):
        before = self.seed
        self.seed = (self.seed * A + C) & MASK
        r = ((self.seed >> 16) * (n & 0xFFFF)) >> 16
        self.trace.append((n, r, before, label))      # same columns as the game's RandCalls.csv
        return r


class Data:
    """Gameplay-database facts used by the resolver (read-only)."""

    def __init__(self, db_path):
        c = env.connect_ro(db_path)
        self.civs_of_leader = {}
        for leader, civ in c.execute("select LeaderType, CivilizationType from CivilizationLeaders order by rowid"):
            self.civs_of_leader.setdefault(leader, []).append(civ)
        self.leader_of_civ = {}
        for leader, civs in self.civs_of_leader.items():
            for civ in civs:
                self.leader_of_civ.setdefault(civ, leader)
        self.dup_leaders, self.dup_civs = {}, {}
        for a, b in c.execute("select LeaderType, OtherLeaderType from DuplicateLeaders"):
            self.dup_leaders.setdefault(a, []).append(b)
            self.dup_leaders.setdefault(b, []).append(a)
        for a, b in c.execute("select CivilizationType, OtherCivilizationType from DuplicateCivilizations"):
            self.dup_civs.setdefault(a, []).append(b)
            self.dup_civs.setdefault(b, []).append(a)
        # CivilizationDefinitions index order == rowid order of Civilizations [verified by 7 real games]
        self.city_states = [r[0] for r in c.execute(
            "select CivilizationType from Civilizations "
            "where StartingCivilizationLevelType='CIVILIZATION_LEVEL_CITY_STATE' order by rowid")]
        self.all_majors = [(civ, leader) for leader, civ in c.execute(
            "select L.LeaderType, CL.CivilizationType from Leaders as L inner join CivilizationLeaders AS CL "
            "on CL.LeaderType = L.LeaderType inner join Civilizations as C on CL.CivilizationType = "
            "C.CivilizationType where IsBarbarianLeader=0 and "
            "StartingCivilizationLevelType='CIVILIZATION_LEVEL_FULL_CIV' ORDER BY L.rowid")]


def possible_values(leader_values, data):
    """Possible (civ, leader) values of a player: LEADER_VALUES order, one (civ, leader) per CivilizationLeaders
    row; RANDOM / unknown leaders give no row. Empty -> all leaders (ORDER BY Leaders.rowid)."""
    out = [(civ, l) for l in leader_values for civ in data.civs_of_leader.get(l, [])]
    return out or list(data.all_majors)


def _leader_in_use(leader, players, data):
    """Leader already in use (ignores NO_DUPLICATE_LEADERS; DuplicateLeaders of the gameplay DB, both ways)."""
    aliases = set(data.dup_leaders.get(leader, []))
    return any(p["leader"] and (p["leader"] == leader or p["leader"] in aliases) for p in players)


def _civ_in_use(civ, players, data):
    """Civilization already in use (player civ, or the civs of its leader if the civ is unset)."""
    aliases = set(data.dup_civs.get(civ, []))
    for p in players:
        used = [p["civ"]] if p["civ"] else data.civs_of_leader.get(p["leader"], []) if p["leader"] else []
        if any(u == civ or u in aliases for u in used):
            return True
    return False


def pick_distinct_civ(pv, players, data, rng):
    """Random leader of a civilization that is not in use yet: a random civilization first (sorted by type
    name), then a random leader of it in LEADER_VALUES order."""
    cand = [i for i, (civ, l) in enumerate(pv)
            if not _leader_in_use(l, players, data) and not _civ_in_use(civ, players, data)]
    if not cand:
        return None
    civs = sorted(set(pv[i][0] for i in cand))          # std::sort(std::less<std::string>) + unique
    civ = civs[rng.get(len(civs), "Choose random civilization")]
    combo = [i for i in cand if pv[i][0] == civ]        # candidate order = LEADER_VALUES order
    return pv[combo[rng.get(len(combo), "Choose random civilization/leader combo")]]


def pick_distinct_leader(pv, players, data, rng):
    """Random leader when every civilization is in use: a civilization may repeat, a leader may not."""
    names = sorted({l for civ, l in pv if not _leader_in_use(l, players, data)})
    if not names:
        return None
    l = names[rng.get(len(names), "Choose random leader")]
    combo = [e for e in pv if e[1] == l]                # all possible values of that leader, not only the free ones
    return combo[rng.get(len(combo), "Choose random civilization/leader combo")]


def pick_leader(pv, removed, players, data, rng):
    """Leader of one random slot. removed: names of LEADER_POOL_1 / 2 when the slot uses a pool, else None.
    Pool slot: the possible values without them; when nobody is left (with
    NO_DUPLICATE_LEADERS on, the default) or the pool was never edited, the slot is an ordinary random one."""
    if removed:
        out = set(removed)
        pool = [e for e in pv if e[1] not in out]
        pick = pick_distinct_civ(pool, players, data, rng) or pick_distinct_leader(pool, players, data, rng)
        if pick:
            return pick
    pick = pick_distinct_civ(pv, players, data, rng) or pick_distinct_leader(pv, players, data, rng)
    if pick is None and pv:                             # last resort: any of them
        pick = pv[rng.get(len(pv), "Choose random civilization/leader combo")]
    return pick


def shuffled_city_states(data, used_civs, excluded, rng):
    """Available city-states (random-map path: all CITY_STATE level civs in definition-index order,
    sorted+unique, minus EXCLUDE_CITY_STATES, minus civs of in-use city-state players), then a forward
    Fisher-Yates shuffle with rng.get(n-i), label 0 = "Unknown"."""
    pool = [c for c in data.city_states if c not in set(excluded) and c not in used_civs]
    a, n = list(pool), len(pool)
    for i in range(n):
        j = rng.get(n - i) + i
        if j != i:
            a[i], a[j] = a[j], a[i]
    return a


def resolve(game_seed, majors, city_state_count, data, leader_values, excluded=(), no_barbarians=False,
            free_cities=True):
    """majors: list of dicts {"leader": "LEADER_X" | None (= RANDOM), "civ": optional, "human": bool,
    "leader_values": optional per-player list, "pool_excluded": leaders taken out of the leader pool of a random slot
    (absent = no pool)}; player IDs are 0..len(majors)-1 in this order.
    Returns the resolved setup + RNG trace."""
    rng = SyncRandom(game_seed)
    players = []
    for pid, m in enumerate(majors):
        leader = m.get("leader")
        civ = m.get("civ") or (data.civs_of_leader.get(leader, [None])[0] if leader else None)
        players.append({"id": pid, "leader": leader, "civ": civ, "human": bool(m.get("human")),
                        "random": leader is None, "lv": m.get("leader_values"), "pool": m.get("pool_excluded")})
    notes = []
    for p in players:                                   # ResolveRandomLeaders: ascending participating IDs
        if not p["random"]:
            continue                                    # "Player already has a leader selected, skipping!"
        pv = possible_values(p["lv"] if p["lv"] is not None else leader_values, data)
        pick = pick_leader(pv, p["pool"], players, data, rng)
        if pick is None:
            raise ValueError("no leader available")
        p["civ"], p["leader"] = pick
    # RandomCityStates: shuffle is always computed; with no pre-made random city-state slots nothing is assigned
    shuffled_city_states(data, set(), excluded, rng)
    n_random_cs_slots = 0
    # ResolveDependentValues: NO_BARBARIANS / FREE_CITIES occupy slots 63 / 62 first, then CITY_STATE_COUNT
    count = city_state_count - n_random_cs_slots
    minors = []
    if count > 0:
        order = shuffled_city_states(data, set(), excluded, rng)
        reserved = {FREE_CITIES_ID if free_cities else None, None if no_barbarians else BARBARIAN_ID}
        free_ids = [i for i in range(64) if i >= len(players) and i not in reserved]
        for k, civ in enumerate(order):
            if k >= len(free_ids):
                break
            minors.append({"id": free_ids[k], "civ": civ, "leader": data.leader_of_civ.get(civ, "LEADER_MINOR_CIV_" + civ[len("CIVILIZATION_"):]),
                           "slot_status": 1 if k < count else 5})
        if len(order) < count:
            notes.append(f"only {len(order)} city-states available for CITY_STATE_COUNT {count}")
    active = [m for m in minors if m["slot_status"] == 1]
    return {
        "majors": [{"civ": p["civ"], "leader": p["leader"]} for p in players],
        "minors": [{"civ": m["civ"], "leader": m["leader"]} for m in active],
        "ids": {"majors": [p["id"] for p in players], "minors": [m["id"] for m in active]},
        "barbarians": not no_barbarians,
        "hidden_city_state_slots": [{"id": m["id"], "civ": m["civ"]} for m in minors if m["slot_status"] == 5],
        "game_rng_after_resolution": {"seed": rng.seed, "draws": len(rng.trace)},
        "trace": rng.trace,
        "notes": notes,
    }


def _map_defaults(size, config_db):
    c = env.connect_ro(config_db)
    r = c.execute("select DefaultPlayers, DefaultCityStates from MapSizes where Domain='StandardMapSizes' and "
                  "MapSizeType=?", (size,)).fetchone()
    if not r:
        raise SystemExit(f"unknown map size {size}")
    return int(r[0]), int(r[1])


# ----------------------------------------------------------------------------------------------- checking
def _expected_from_block(game, players):
    act = {i: p for i, p in players.items() if p.get("SLOT_STATUS") in (1, 3)}
    majors = {i: (p.get("CIVILIZATION_TYPE_NAME"), p.get("LEADER_TYPE_NAME")) for i, p in act.items()
              if p.get("CIVILIZATION_LEVEL_TYPE_NAME") == "CIVILIZATION_LEVEL_FULL_CIV"}
    minors = {i: p.get("CIVILIZATION_TYPE_NAME") for i, p in act.items()
              if p.get("CIVILIZATION_LEVEL_TYPE_NAME") == "CIVILIZATION_LEVEL_CITY_STATE"}
    return majors, minors


def check_save(path, data, verbose=True):
    """Re-resolve the pre-resolved (restart) configuration stored in a save and compare with the resolved one.
    Uses each player's own LEADER_VALUES from the save. Returns True if identical."""
    blocks = config_sources.read_save(path)
    if len(blocks) < 2:
        print(f"{path}: only {len(blocks)} configuration block(s), cannot check")
        return None
    (g1, p1), (g0, p0) = blocks[0], blocks[1]
    seed = g0.get("GAME_SYNC_RANDOM_SEED", g1.get("GAME_SYNC_RANDOM_SEED"))
    exp_maj, exp_min = _expected_from_block(g1, p1)
    ids = sorted(i for i, p in p0.items() if p.get("SLOT_STATUS") in (1, 3) and i < 62)
    majors = []
    for i in ids:
        p = p0[i]
        leader = p.get("LEADER_TYPE_NAME") or None
        majors.append({"leader": leader, "human": p.get("SLOT_STATUS") == 3,
                       "leader_values": config_sources.leader_list(p.get("LEADER_VALUES"))})
    excl = g0.get("EXCLUDE_CITY_STATES")
    excl = [] if not excl or isinstance(excl, tuple) else [x for x in str(excl).split(",") if x]
    res = resolve(seed, majors, int(g0.get("CITY_STATE_COUNT", 0)), data, None, excluded=excl)
    got_maj = {i: (m["civ"], m["leader"]) for i, m in zip(res["ids"]["majors"], res["majors"])}
    got_min = {i: m["civ"] for i, m in zip(res["ids"]["minors"], res["minors"])}
    ok = got_maj == exp_maj and got_min == exp_min
    hidden_exp = {i: p.get("CIVILIZATION_TYPE_NAME") for i, p in p1.items() if p.get("SLOT_STATUS") == 5}
    hidden_got = {h["id"]: h["civ"] for h in res["hidden_city_state_slots"]}
    hidden_ok = hidden_exp == hidden_got
    if verbose:
        print(f"{os.path.basename(path)}: seed {seed & MASK} majors {len(got_maj)} minors {len(got_min)} -> "
              f"{'MATCH' if ok else 'MISMATCH'} (hidden city-state slots {'match' if hidden_ok else 'differ'})")
        if not ok:
            for i in sorted(set(got_maj) | set(exp_maj)):
                if got_maj.get(i) != exp_maj.get(i):
                    print(f"   major {i}: game {exp_maj.get(i)} ours {got_maj.get(i)}")
            for i in sorted(set(got_min) | set(exp_min)):
                if got_min.get(i) != exp_min.get(i):
                    print(f"   minor {i}: game {exp_min.get(i)} ours {got_min.get(i)}")
    return ok


# Fixture: the game of 2026-12-10 19:56 (GameCore.log + RandCalls.csv + AutoSave). Duel, 2 random majors,
# 4 city-states, HID mod set of the dev DB snapshot, leader order from leader_values_default.json (FIXTURE_LEADER_VALUES).
FIXTURE = {
    "seed": 3300763906, "n_majors": 2, "cs": 4,
    "majors": [("CIVILIZATION_PORTUGAL", "LEADER_JOAO_III"), ("CIVILIZATION_MACEDON", "LEADER_ALEXANDER")],
    "minors": ["CIVILIZATION_LA_VENTA", "CIVILIZATION_CSD_ACAPULCO", "CIVILIZATION_NAZCA", "CIVILIZATION_PRESLAV"],
    "minor_ids": [2, 3, 4, 5],
    # first rows of RandCalls.csv: (range, value, seed-before)
    "draws": [(56, 43, 3300763906), (1, 0, 3352019475), (55, 30, 345349200), (1, 0, 2402557513),
              (72, 28, 3487650638), (71, 32, 1722182767)],
    "draw_count": 148,                    # 4 leader draws + 2 x 72 shuffle draws before "random cost" draws
    "seed_after": 4046037374,             # RandCalls.csv row 149 seed (first InitializePlayers draw)
}


def selftest(data, leader_values):
    fails = 0
    # 1. RNG primitive vs RandCalls.csv rows
    r = SyncRandom(FIXTURE["seed"])
    for n, v, s in FIXTURE["draws"]:
        if r.seed != s or r.get(n) != v:
            fails += 1
            print("FAIL rng row", (n, v, s))
    # 2. full resolution vs the logged game
    if leader_values is None:
        print("SELFTEST", "OK (RNG and saves only)" if fails == 0 else f"FAILED ({fails})")
        return fails == 0
    res = resolve(FIXTURE["seed"], [{"leader": None, "human": True}, {"leader": None}], FIXTURE["cs"], data,
                  leader_values)
    got = ([(m["civ"], m["leader"]) for m in res["majors"]], [m["civ"] for m in res["minors"]],
           res["ids"]["minors"])
    exp = (FIXTURE["majors"], FIXTURE["minors"], FIXTURE["minor_ids"])
    if got != exp:
        fails += 1
        print("FAIL fixture game:", got, "expected", exp)
    if res["game_rng_after_resolution"] != {"seed": FIXTURE["seed_after"], "draws": FIXTURE["draw_count"]}:
        fails += 1
        print("FAIL rng state after resolution", res["game_rng_after_resolution"])
    # 3. human with a fixed leader is skipped (no draws) and its civ is excluded
    res2 = resolve(FIXTURE["seed"], [{"leader": "LEADER_JOAO_III", "human": True}, {"leader": None}], 0, data,
                   leader_values)
    if res2["majors"][1]["civ"] == "CIVILIZATION_PORTUGAL" or res2["trace"][0][0] != 55:
        fails += 1
        print("FAIL fixed human leader", res2["majors"], res2["trace"][:2])
    # 4. real saves, if present (user data; skipped when absent)
    saves = sorted(glob.glob(saves_glob(), recursive=True))
    seen, n_ok, n_chk = set(), 0, 0
    for s in saves:
        try:
            g = config_sources.read_save(s)[0][0]
        except Exception as e:                           # noqa: BLE001
            print("skip", s, e)
            continue
        key = tuple(None if v is None else v & MASK for v in (g.get("GAME_SYNC_RANDOM_SEED"), g.get("RANDOM_SEED")))
        if key in seen:
            continue
        seen.add(key)
        ok = check_save(s, data)
        if ok is None:
            continue
        n_chk += 1
        n_ok += bool(ok)
    print(f"saves: {n_ok}/{n_chk} distinct games reproduced (mismatches can also mean the mod set changed)")
    print("SELFTEST", "OK" if fails == 0 else f"FAILED ({fails})")
    return fails == 0


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--game-seed", type=lambda x: int(x, 0), help="GAME_SYNC_RANDOM_SEED (signed or unsigned)")
    ap.add_argument("--map-seed", type=lambda x: int(x, 0), default=None,
                    help="RANDOM_SEED; only echoed into the output (it does not affect the players)")
    ap.add_argument("--size", default="MAPSIZE_HUGE", help="map size, for the default counts")
    ap.add_argument("--majors", type=int, default=None, help="number of major players (default: map default)")
    ap.add_argument("--city-states", type=int, default=None,
                    help="CITY_STATE_COUNT (default: MapSizes.DefaultCityStates of the configuration DB)")
    ap.add_argument("--human", default=None, help="human leader (slot 0); omit or RANDOM for random")
    ap.add_argument("--fixed", action="append", default=[], help="ID=LEADER_X: a non-random AI slot (RANDOM_POOL1 / 2: that leader pool)")
    ap.add_argument("--leader-pools", default="", help="leaders taken out of leader pools 1 and 2: A,B|C")
    ap.add_argument("--exclude-city-states", default="", help="comma list (Advanced Setup city-state picker)")
    ap.add_argument("--no-barbarians", action="store_true")
    ap.add_argument("--db", default=None, help="gameplay DB of the same mod set (default: env.py: the live cache)")
    ap.add_argument("--config-db", default=None, help="configuration DB (default: env.py)")
    ap.add_argument("--leader-values", default=None,
                    help="LEADER_VALUES source: a json written by setup/leader_values.py, GameCoreAppConfig.log, "
                         ".Civ6Save or text (default: leader_values.auto(): latest log, else derived; --selftest: "
                         "the fixture leader_values_default.json)")
    env.add_cli_args(ap, fields=("game_dir", "mods_dir", "workshop_dir", "user_dir"))
    ap.add_argument("-o", "--out", default=None)
    ap.add_argument("--trace", action="store_true", help="keep the RNG trace in the output")
    ap.add_argument("--check-save", nargs="*", default=None)
    ap.add_argument("--selftest", action="store_true")
    a = ap.parse_args()
    env.apply_cli_args(a)
    a.db = a.db or default_gameplay_db()
    data = Data(a.db)
    if a.selftest:
        src = a.leader_values or (FIXTURE_LEADER_VALUES if os.path.isfile(FIXTURE_LEADER_VALUES) else None)
        if src is None:
            lv = None
            print("selftest: the fixture leader_values_default.json is not part of this tree; the fixture-game "
                  "checks are skipped (RNG and real-save checks still run; --leader-values enables them)")
        else:
            lv = config_sources.read_leader_values(src)
            auto_lv, auto_info = leader_values.auto(a.db)
            same = leader_values.within_civ_order(auto_lv, a.db) == leader_values.within_civ_order(lv, a.db)
            print("auto LEADER_VALUES source on this machine: %s; within-civ order %s the fixture"
                  % (auto_info.get("source"), "equals" if same else "DIFFERS from"))
        sys.exit(0 if selftest(data, lv) else 1)
    lv, lv_info = leader_values.auto(a.db, a.leader_values)
    if a.check_save is not None:
        paths = a.check_save or sorted(glob.glob(saves_glob(), recursive=True))
        res = [check_save(p, data) for p in paths]
        sys.exit(0 if all(r is not False for r in res) else 1)
    if a.game_seed is None:
        ap.error("--game-seed is required")
    dmaj, dcs = _map_defaults(a.size, a.config_db or default_config_db())
    n = a.majors or dmaj
    cs = dcs if a.city_states is None else a.city_states
    human = a.human if a.human and a.human != "RANDOM" else None
    ai = [""] * (n - 1)
    for f in a.fixed:
        i, l = f.split("=", 1)
        ai[int(i) - 1] = l
    majors = playersetup.majors(human, ai, n, playersetup.clean_pools(a.leader_pools, human, ai))
    excl = [x for x in a.exclude_city_states.split(",") if x]
    res = resolve(a.game_seed, majors, cs, data, lv, excluded=excl, no_barbarians=a.no_barbarians)
    res["inputs"] = {"game_seed": a.game_seed & MASK, "map_seed": None if a.map_seed is None else a.map_seed & MASK,
                     "size": a.size, "majors": n, "city_states": cs, "human": human, "db": a.db,
                     "leader_values": {k: v for k, v in lv_info.items() if k != "tried"},
                     "excluded_city_states": excl}
    if not a.trace:
        res.pop("trace")
    txt = json.dumps(res, indent=1)
    if a.out:
        open(a.out, "w", encoding="utf-8").write(txt)
    print(txt)


if __name__ == "__main__":
    main()
