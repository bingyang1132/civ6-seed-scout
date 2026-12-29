"""Read the game-setup configuration the game itself wrote, for checking resolve_players.py.

Two sources (both written by the game, read-only here):
  * %LOCALAPPDATA%/Firaxis Games/Sid Meier's Civilization VI/Logs/GameCoreAppConfig.log
    line after "Pre-resolved Configuration": JSON dump of the whole configuration right before the random
    players are resolved (exe logs it).
  * a .Civ6Save: the header holds the configuration twice: block 1 = resolved (what the game played),
    block 2 = the "restart" configuration, i.e. the pre-resolved one (AI leaders still unset). Values are
    stored as [u32 key hash = ~crc32(name)][u32 type][8 bytes][payload]; type 2/3 int at +16, type 5 string
    with u32 length (low 24 bits) at +8 and the bytes at +16. Players are introduced by a PLAYER_ID entry;
    the entries that follow (until the next PLAYER_ID) belong to that player. This is a heuristic scanner
    (no full parser): it only looks for the keys listed in KEYS.
"""
import json
import os
import struct
import zlib



def log_dir():
    """<user_dir>/Logs, resolved by mapgen/env.py."""
    import sys
    sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    import env
    return env.current().logs_dir()


def __getattr__(name):            # old module constant, now resolved at use time
    if name == "LOG_DIR":
        return log_dir()
    raise AttributeError(name)


def key_hash(k):
    return (~zlib.crc32(k.encode())) & 0xFFFFFFFF


PLAYER_KEYS = ["PLAYER_ID", "SLOT_STATUS", "CIVILIZATION_TYPE_NAME", "LEADER_TYPE_NAME", "LEADER_VALUES",
               "LEADER_RANDOM_POOL_ID", "CIVILIZATION_LEVEL_TYPE_NAME"]
GAME_KEYS = ["GAME_SYNC_RANDOM_SEED", "RANDOM_SEED", "CITY_STATE_COUNT", "MAP_SIZE", "MAP_SCRIPT",
             "EXCLUDE_CITY_STATES", "NO_DUPLICATE_LEADERS", "NO_DUPLICATE_CIVILIZATIONS", "RULESET"]
_H = {key_hash(k): k for k in PLAYER_KEYS + GAME_KEYS}


def _name_list(d, o):
    """Text values of the dictionary whose entry starts at o (a name list: keys 1, 2, ..., see app/gamecfg.py); None when
    it is not one."""
    try:
        n = struct.unpack_from("<I", d, o + 16)[0]
        if n > 1000:
            return None
        p, out = o + 20, []
        for _ in range(n):
            _k, kind, flags, _stride = struct.unpack_from("<IIII", d, p)
            if kind != 5 or flags >> 24 != 0x21:
                return None
            ln = flags & 0xFFFFFF
            out.append(d[p + 16:p + 16 + ln].split(b"\0")[0].decode("utf-8", "replace"))
            p += 16 + ln
        return out
    except struct.error:
        return None


def _scan(d, lim):
    ev = []
    n = min(lim, len(d)) - 24
    for o in range(0, n):
        k = _H.get(struct.unpack_from("<I", d, o)[0])
        if not k:
            continue
        t = struct.unpack_from("<I", d, o + 4)[0]
        if t in (1, 2, 3, 6):
            v = struct.unpack_from("<i" if t == 2 else "<I", d, o + 16)[0]
        elif t == 5:
            ln = struct.unpack_from("<I", d, o + 8)[0] & 0xFFFFFF
            v = d[o + 16:o + 16 + ln].split(b"\0")[0].decode("utf-8", "replace")
        elif t == 10 and k == "EXCLUDE_CITY_STATES" and _name_list(d, o) is not None:
            v = ",".join(_name_list(d, o))           # comma text, as resolve_players.check_save reads it
        else:
            v = ("type", t)
        ev.append((o, k, v))
    return ev


def read_save(path, lim=0x100000):
    """-> list of (game_dict, {player_id: dict}) blocks in file order (normally [resolved, pre-resolved])."""
    d = open(path, "rb").read()
    out, game, players, cur = [], {}, {}, None
    for o, k, v in _scan(d, lim):
        if k == "PLAYER_ID":
            if v in players:                       # a second configuration block starts
                out.append((game, players))
                game, players = {}, {}
            cur = players.setdefault(v, {"PLAYER_ID": v})
        elif k in GAME_KEYS:
            game.setdefault(k, v)
        elif cur is not None:
            cur.setdefault(k, v)
    out.append((game, players))
    return out


def read_preresolved_log(path=None):
    """-> (game_dict, {player_id: dict}) from the last "Pre-resolved Configuration" of GameCoreAppConfig.log."""
    path = path or os.path.join(log_dir(), "GameCoreAppConfig.log")
    lines = open(path, encoding="utf-8", errors="replace").read().split("\n")
    idx = [i for i, l in enumerate(lines) if l.startswith("Pre-resolved Configuration")]
    if not idx:
        raise ValueError(f"no 'Pre-resolved Configuration' in {path}")
    j = json.loads(lines[idx[-1] + 1])
    game = {k: v.get("value") for k, v in j["GAME_ROOT"]["value"].items() if k in GAME_KEYS}
    game.update({k: v.get("value") for k, v in j["MAP_ROOT"]["value"].items() if k in GAME_KEYS})
    players = {}
    for key, v in j.items():
        if key.startswith("PLAYER_"):
            p = {k: x.get("value") for k, x in v["value"].items() if k in PLAYER_KEYS}
            players[int(key[7:])] = p
    return game, players


def leader_list(leader_values):
    """LEADER_VALUES string 'Domain::LEADER_X,...' -> ['LEADER_X', ...] in order (RANDOM entries kept; the
    native code drops them because they have no CivilizationLeaders row)."""
    if not leader_values:
        return []
    return [x.split("::", 1)[-1] for x in leader_values.split(",") if x]


def read_leader_values(path):
    """Accept a GameCoreAppConfig.log, a .Civ6Save, a JSON written by this module, or a plain text file with
    the LEADER_VALUES string. Returns the longest LEADER_VALUES list found (a player whose list was not
    filtered by other players' picks)."""
    low = path.lower()
    if low.endswith(".civ6save"):
        cands = [p.get("LEADER_VALUES") for _, pl in read_save(path) for p in pl.values()]
    elif low.endswith(".json"):
        j = json.load(open(path, encoding="utf-8"))
        return list(j["leaders"])
    else:
        txt = open(path, encoding="utf-8", errors="replace").read()
        if "Pre-resolved Configuration" in txt:
            _, pl = read_preresolved_log(path)
            cands = [p.get("LEADER_VALUES") for p in pl.values()]
        else:
            cands = [txt.strip()]
    cands = [c for c in cands if isinstance(c, str) and c]
    if not cands:
        raise ValueError(f"no LEADER_VALUES in {path}")
    return leader_list(max(cands, key=len))
