"""The map inside a game save (.Civ6Save) of the first turn, for the automatic check (autocheck.py). Read-only, standard
library only. Saves are untrusted input like the configurations of gamecfg.py: the file, every length, the unpacked size
and the number of plots are bounded, nothing in them is executed or used as a path; anything unexpected is a SaveError.

Layout (little endian; worked out from the user's own saves and checked plot by plot against captured games):
  the configuration as in a .Civ6Cfg (gamecfg.py): group A (preview: turn, time of saving, ...), group B, group C = the
    configuration the game played, random players filled in
  u32 1, 0, 1, 0, a group, a second group C = the configuration as the setup screen left it (random players still open)
  the game state: one zlib stream in frames of u32 length + data (at most 64 KiB each), ended by a sync flush
In the unpacked state the plots follow the words 14, 15, 6 and their number: 12 bytes that belong to no plot, then one
record per plot in plot order. Offsets inside a record; names are the game's type hashes (gamecfg.key), 0xFFFFFFFF = none:
  +0 terrain  +4 feature  +10 continent  +15 resource  +19 number of the resource (byte)  +21 improvement
  +36 river: bit 6 west, 7 north-west, 5 north-east edge; bit 3 = somebody starts here     +37 cliff: bits 1, 2, 0 likewise; bit 6 = the plot has an owner
  +39 number n of extra blocks (u32), which make the record of 55 bytes longer: by 4 + 20 n when there are any
Behind the last record: u32 1, width, height. That is the check that no record length was wrong.
An owned plot has a longer record and only exists once a city was founded, which changes the map (the feature under the
city goes): such a save is refused, it is no use for a comparison anyway.
"""
import struct
import zlib

import gamecfg
from gamecfg import CfgError, key

MAX_FILE = 24 * 1024 * 1024             # first-turn saves of a huge map: 2.4 MB
MAX_HEAD = 2 * 1024 * 1024              # the configurations come first (0.4 MB)
MAX_STATE = 48 * 1024 * 1024            # unpacked up to the end of the plots: 8 MB for a huge map
MAX_PLOTS = 40000                       # huge: 6996
FRAME = 65536
K_TURN, K_SAVED, K_ERA, K_VERSION = 0xBDE62C9D, 0x0EFE6D64, 0xE7170E55, 0x3A0545DA       # keys of group A
NONE = 0xFFFFFFFF
MARK = struct.pack("<III", 14, 15, 6)
MAX_EXTRA = 64                          # extra blocks of a plot; 0-2 seen on free plots, up to 5 on owned ones
OWNED = 0x40
LAYERS = ("terrain", "feature", "continent", "resource", "resource_count", "improvement",
          "river_w", "river_nw", "river_ne", "cliff_w", "cliff_nw", "cliff_ne", "start")

UNREADABLE = "读不懂这个存档的内容"


class SaveError(ValueError):
    """Chinese half sentence for the user: why this save cannot be used."""


def head(data):
    """Configuration part of a save -> {"turn", "saved" (seconds since 1970), "era", "version", "game": facts of the game
    as played (gamecfg.extract), "players": session.py's --players, "setup": facts of the setup screen or None,
    "duplicates": the same leader or civilization may appear twice, "end": where the game state may start}. data may be cut off behind the configurations."""
    if data[:8] != b"CIV6\x01\0\0\0":
        raise SaveError(UNREADABLE)
    try:
        r = gamecfg._Reader(data)
        r.p = 8
        a = r.group()
        r.take(8)
        r.group()
        r.take(4)
        c = r.group()
        if not isinstance(c.get(gamecfg.K_MAP), dict) or not isinstance(c.get(gamecfg.K_GAME), dict):
            raise SaveError(UNREADABLE)
        game = gamecfg.extract(c)
    except CfgError:
        raise SaveError(UNREADABLE)
    end, setup = r.p, None
    try:                                # only needed for the players: the map can be compared without it
        if [r.u32() for _ in range(4)] == [1, 0, 1, 0]:
            r.group()
            c2 = r.group()
            if isinstance(c2.get(gamecfg.K_MAP), dict) and isinstance(c2.get(gamecfg.K_GAME), dict):
                end, setup = r.p, gamecfg.extract(c2)
    except CfgError:
        pass
    era, ver = a.get(K_ERA), a.get(K_VERSION)
    return {"turn": gamecfg._int(a.get(K_TURN)), "saved": a.get(K_SAVED) if isinstance(a.get(K_SAVED), int) else 0,
            "era": era if isinstance(era, str) else "", "version": ver if isinstance(ver, str) else "",
            "game": game, "players": players(c), "setup": setup, "end": end,
            "duplicates": any(c[gamecfg.K_GAME].get(key("NO_DUPLICATE_" + k)) == 0 for k in ("LEADERS", "CIVILIZATIONS"))}


def players(c):
    """Players of a played configuration in the form of setup/resolve_players.py; None when they are not complete."""
    out = {"majors": [], "minors": [], "ids": {"majors": [], "minors": []},
           "barbarians": c[gamecfg.K_GAME].get(key("GAME_NO_BARBARIANS")) != 1}
    kinds = {"CIVILIZATION_LEVEL_FULL_CIV": "majors", "CIVILIZATION_LEVEL_CITY_STATE": "minors"}
    slots = {}
    for p in c.values():
        i = p.get(key("PLAYER_ID")) if isinstance(p, dict) else None
        if isinstance(i, int) and 0 <= i < 62 and p.get(key("SLOT_STATUS")) in (1, 3):
            slots[i] = p
    for i in sorted(slots):
        kind = kinds.get(slots[i].get(key("CIVILIZATION_LEVEL_TYPE_NAME")))
        civ, leader = (slots[i].get(key(k)) for k in ("CIVILIZATION_TYPE_NAME", "LEADER_TYPE_NAME"))
        if not kind or not isinstance(civ, str) or not isinstance(leader, str) or not civ or not leader:
            return None
        out[kind].append({"civ": civ[:200], "leader": leader[:200]})
        out["ids"][kind].append(i)
    return out if out["majors"] else None


def _frames(data, pos):
    """Unpacked pieces of the game state that starts somewhere behind pos."""
    while True:                         # normally at pos itself; looked for when the second configuration was not read
        pos = data.find(b"\x78\x9c", pos, pos + (1 << 20)) - 4
        if pos < 0:
            raise SaveError(UNREADABLE)
        n = struct.unpack_from("<I", data, pos)[0]
        if 2 < n <= FRAME:
            break
        pos += 6
    z = zlib.decompressobj()
    while pos + 4 <= len(data):
        n = struct.unpack_from("<I", data, pos)[0]
        if not 0 < n <= FRAME or pos + 4 + n > len(data):
            return
        todo = data[pos + 4:pos + 4 + n]
        while todo:                     # at most 1 MiB at a time, however well a frame is packed
            try:
                yield z.decompress(todo, 1 << 20)
            except zlib.error:
                raise SaveError(UNREADABLE)
            todo = z.unconsumed_tail
        pos += 4 + n


def _parse(b, at):
    """Records of the plots whose MARK is at `at` -> map dict; None when it is not the plot array."""
    n = struct.unpack_from("<I", b, at + 12)[0]
    if not 100 <= n <= MAX_PLOTS:
        return None
    p, out = at + 28, {k: [] for k in LAYERS}
    add = [out[k].append for k in LAYERS]
    for i in range(n):
        if p + 43 + 12 > len(b):
            return None
        terrain, feature = struct.unpack_from("<II", b, p)
        continent, = struct.unpack_from("<I", b, p + 10)
        resource, count = struct.unpack_from("<IB", b, p + 15)
        improvement, = struct.unpack_from("<I", b, p + 21)
        river, cliff = b[p + 36], b[p + 37]
        if cliff & OWNED:
            if i and terrain in out["terrain"]:
                raise SaveError("存档时已经建了城，地图和刚开局时不一样了")
            return None
        extra, = struct.unpack_from("<I", b, p + 39)
        if extra > MAX_EXTRA:
            return None
        for f, v in zip(add, (terrain, feature, continent, resource, count if resource != NONE else 0, improvement,
                              river >> 6 & 1, river >> 7 & 1, river >> 5 & 1, cliff >> 1 & 1, cliff >> 2 & 1, cliff & 1, river >> 3 & 1)):
            f(v)
        p += 55 + (4 + 20 * extra if extra else 0)
    one, w, h = struct.unpack_from("<III", b, p - 12)
    if one != 1 or w * h != n:
        return None
    return dict(out, w=w, h=h)


def read_map(data, end):
    """Plots of a save (head()'s "end") -> {"w", "h", each of LAYERS: list in plot order}."""
    b, seen, need = bytearray(), 0, None
    parts = _frames(data, end)
    while True:
        part = next(parts, None)
        if part:
            b += part
            if len(b) > MAX_STATE:
                raise SaveError(UNREADABLE)
        while True:
            if need is None:
                at = b.find(MARK, seen)
                if at < 0 or at + 16 > len(b):
                    seen = max(seen, len(b) - 15) if at < 0 else at
                    break
                need = at + 16 + min(struct.unpack_from("<I", b, at + 12)[0], MAX_PLOTS) * 120
            if len(b) < need and part is not None:
                break
            m = _parse(b, at)
            if m:
                return m
            seen, need = at + 1, None
        if part is None:
            raise SaveError(UNREADABLE)


def load(path, limit=MAX_FILE):
    try:
        with open(path, "rb") as f:
            data = f.read(limit + 1)
    except OSError:
        raise SaveError("存档打不开")
    if len(data) > limit and limit == MAX_FILE:
        raise SaveError("存档太大，不像是第 1 回合的存档")
    return data


def read_head(path):
    return head(load(path, MAX_HEAD))
