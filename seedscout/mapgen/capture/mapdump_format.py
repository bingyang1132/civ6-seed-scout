"""MAPDUMP v3 line format (MapDump mod, MapDump/MapDump.lua): writer, block reader, validator, record parser.

Physical line (anything before "MAPDUMP|" is the game's context prefix and is ignored):
    MAPDUMP|<blk>|<seq>|<record>
Record: TAG|v1|v2...  values escaped (%XX for '%', '|', control and non-ASCII bytes).
Long records are split:  "+|piece" ... "=|last piece"  (concatenate the pieces, then split on '|').
Last line: END|<lines before END>|<Adler-32 of every earlier physical line + "\\n", as b*65536+a>.
"""
import re
from collections import defaultdict

PREFIX = "MAPDUMP|"
MAX_LINE = 400
BLK_RE = re.compile(r"^[GUL][0-9A-Fa-f]{4,}[0-9]*$")   # block id: context letter (G gameplay, U ui, L load digest) + nonce (hex) + counter



def esc(s):
    b = str(s).encode("utf-8")
    return "".join(f"~{c:02X}" if (c < 0x20 or c >= 0x7e or c in (0x7c, 0x25)) else chr(c) for c in b)


def unesc(s):
    if "%" not in s and "~" not in s:      # '~XX' is the escape; '%XX' = first in-game version (legacy)
        return s
    out = bytearray()
    i = 0
    while i < len(s):
        c = s[i]
        if c in "~%" and i + 2 < len(s) and re.fullmatch(r"[0-9A-F]{2}", s[i + 1:i + 3]):
            out.append(int(s[i + 1:i + 3], 16))
            i += 3
        else:
            out += c.encode("utf-8")
            i += 1
    return out.decode("utf-8", errors="replace")


def adler_update(a, b, data):
    for c in data:
        a = (a + c) % 65521
        b = (b + a) % 65521
    return a, b


def fmt(v):
    """Python mirror of MapDump.lua fmt() for the values the self-tests write."""
    if v is None:
        return "nil"
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, int):
        return str(v)
    if isinstance(v, float):
        return str(int(v)) if v.is_integer() else repr(v)
    if isinstance(v, (list, tuple)):
        return "[" + ",".join(fmt(x) for x in v) + "]"
    return esc(v)


class Writer:
    """Python twin of the Lua emitter (used by selftest_fake_log.py --format v3)."""

    def __init__(self, blk, out, prefix="MapDump: ", max_line=MAX_LINE):
        self.blk, self.out, self.prefix, self.max = blk, out, prefix, max_line
        self.seq, self.a, self.b = 0, 1, 0

    def phys(self, payload):
        self.seq += 1
        line = f"{PREFIX}{self.blk}|{self.seq}|{payload}"
        self.a, self.b = adler_update(self.a, self.b, (line + "\n").encode("ascii"))
        self.out.append(self.prefix + line)

    def raw(self, r):
        if len(r) <= self.max:
            self.phys(r)
            return
        i = 0
        while len(r) - i > self.max:
            self.phys("+|" + r[i:i + self.max])
            i += self.max
        self.phys("=|" + r[i:])

    def rec(self, *vals):
        self.raw("|".join(fmt(v) for v in vals))

    def finish(self):
        n = self.seq
        self.phys(f"END|{n}|{self.b * 65536 + self.a}")


# --------------------------------------------------------------------------- reading
def read_blocks(path_or_lines):
    """-> dict blk -> list of (seq, line_text_from_MAPDUMP, payload), in file order."""
    if isinstance(path_or_lines, str):
        with open(path_or_lines, "rb") as f:
            raw = f.read().decode("utf-8", errors="replace").splitlines()
    else:
        raw = path_or_lines
    blocks = defaultdict(list)
    for line in raw:
        k = line.find(PREFIX)
        if k < 0:
            continue
        text = line[k:].rstrip("\r\n")
        parts = text.split("|", 3)
        if len(parts) < 4 or not parts[2].isdigit() or not BLK_RE.match(parts[1]):
            continue          # v2 line (MAPDUMP|TAG|...) or garbage
        blocks[parts[1]].append((int(parts[2]), text, parts[3]))
    return blocks


def validate(lines):
    """lines of one block -> (status, problems, records).  status: complete | truncated | corrupt."""
    problems = []
    seqs = [s for s, _, _ in lines]
    end = None
    for idx, (s, t, p) in enumerate(lines):
        if p.startswith("END|"):
            end = idx
    # duplicate / out-of-order sequence numbers (interleaving of two loads with the same block id)
    if seqs != list(range(1, len(seqs) + 1)):
        exp = 1
        for s in seqs:
            if s != exp:
                problems.append(f"sequence break: expected {exp}, got {s}")
                break
            exp += 1
    if end is None:
        problems.append(f"no END line ({len(lines)} lines read)")
        status = "truncated"
    else:
        f = lines[end][2].split("|")
        n_decl, ck_decl = int(f[1]), int(f[2])
        body = lines[:end]
        a, b = 1, 0
        for _, t, _ in body:
            a, b = adler_update(a, b, (t + "\n").encode("utf-8", errors="replace"))
        if len(body) != n_decl:
            problems.append(f"END says {n_decl} lines, read {len(body)}")
        if b * 65536 + a != ck_decl:
            problems.append(f"checksum mismatch: END {ck_decl}, computed {b * 65536 + a}")
        if end != len(lines) - 1:
            problems.append(f"{len(lines) - 1 - end} lines after END")
        status = "complete" if not problems else "corrupt"
    records, acc = [], []
    for s, t, p in lines:
        if p.startswith("+|"):
            acc.append(p[2:])
            continue
        if p.startswith("=|"):
            p = "".join(acc) + p[2:]
            acc = []
        elif acc:
            problems.append(f"unterminated continuation before seq {s}")
            acc = []
        records.append(p.split("|"))
    return status, problems, records


def ival(s):
    try:
        return int(s)
    except (TypeError, ValueError):
        try:
            f = float(s)
            return int(f) if f.is_integer() else None
        except (TypeError, ValueError):
            return None


def conv(s):
    """typed value: int if integral, else unescaped string (nil -> None, true/false -> bool)."""
    if s == "nil":
        return None
    if s == "true":
        return True
    if s == "false":
        return False
    v = ival(s)
    if v is not None and re.fullmatch(r"-?\d+", s):
        return v
    return unesc(s)


def parse_block(records):
    """records of one block -> dict."""
    d = {"kv": {}, "gameinfo": defaultdict(dict), "global_params": {}, "players_alive": {"MAJOR": [], "MINOR": []},
         "slot_columns": [], "slots": [], "ui_slot_columns": [], "ui_slots": [], "plot_columns": [], "plots": [],
         "params": {}, "player_params": defaultdict(dict), "mods": [], "enabled_mods": [], "errors": [],
         "fert_available": None, "grid": None, "header": None, "other": defaultdict(list)}
    for r in records:
        tag = r[0]
        if tag == "BEGIN":
            keys = ["format", "ctx", "sid", "map_seed", "game_seed", "turn", "start_turn", "when", "mod_version"]
            d["header"] = {k: conv(v) for k, v in zip(keys, r[1:])}
        elif tag == "KV":
            d["kv"][unesc(r[1])] = {"type": r[2], "value": conv(r[3]), "raw": r[3],
                                    "resolved": unesc(r[4]) if len(r) > 4 else ""}
        elif tag == "GRID":
            keys = ["width", "height", "map_size_index", "map_size_type", "plot_count", "wrap_x", "wrap_y"]
            d["grid"] = {k: conv(v) for k, v in zip(keys, r[1:])}
        elif tag == "GI":
            d["gameinfo"][r[1]][ival(r[2])] = unesc(r[3])
        elif tag == "GP":
            d["global_params"][r[1]] = {"type": r[2], "value": conv(r[3])}
        elif tag == "PLAYER":
            d["players_alive"][r[1]].append({"pos": ival(r[2]), "id": ival(r[3]), "civ": conv(r[4]),
                                             "leader": conv(r[5]), "start_plot": ival(r[6])})
        elif tag == "SLOTCOLS":
            d["slot_columns"] = r[1:]
        elif tag == "SLOT":
            d["slots"].append({k: conv(v) for k, v in zip(d["slot_columns"], r[1:])})
        elif tag == "UISLOTCOLS":
            d["ui_slot_columns"] = r[1:]
        elif tag == "UISLOT":
            d["ui_slots"].append({k: conv(v) for k, v in zip(d["ui_slot_columns"], r[1:])})
        elif tag == "FERT_AVAILABLE":
            d["fert_available"] = r[1] == "1"
            if len(r) > 2 and r[2]:
                d["errors"].append(["FERT_AVAILABLE", unesc(r[2])])
        elif tag == "PLOTCOLS":
            d["plot_columns"] = r[1:]
        elif tag == "P":
            d["plots"].append(r[1:])
        elif tag == "PARAM":
            d["params"][f"{r[1]}.{unesc(r[2])}"] = {"type": r[3], "value": conv(r[4]), "raw": r[4],
                                                     "resolved": unesc(r[5]) if len(r) > 5 else ""}
        elif tag == "PPARAM":
            d["player_params"][ival(r[1])][unesc(r[2])] = {"type": r[3], "value": conv(r[4]),
                                                            "resolved": unesc(r[5]) if len(r) > 5 else ""}
        elif tag == "MOD":
            d["mods"].append({"pos": ival(r[1]), "id": conv(r[2]), "name": conv(r[3]), "title": conv(r[4]),
                              "raw": unesc(r[5]) if len(r) > 5 else ""})
        elif tag == "ENABLEDMOD":
            d["enabled_mods"].append(unesc(r[2]) if len(r) > 2 else "")
        elif tag in ("SECTION_ERR", "P_ERR", "COL_ERR"):
            d["errors"].append([tag] + [unesc(x) for x in r[1:]])
        elif tag == "END":
            pass
        else:
            d["other"][tag].append([unesc(x) for x in r[1:]])
    return d
