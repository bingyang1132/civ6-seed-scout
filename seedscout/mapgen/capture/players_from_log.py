"""Build a --players JSON for session.py from an in-game capture (Lua.log with MAPDUMP v2 lines from
capture/dump_map.lua).

    python players_from_log.py <Lua.log> [-o players.json]

Uses MAPDUMP|PLAYER lines (alive-list order, IDs, civ and leader types) and MAPDUMP|COUNTS /
MAPDUMP|EVERALIVE_IDS (barbarian slot present or not).  Fallback for a log without a dump: the HD
AssignStartingPlots prints only coordinates ("Major Start X: ..."), which do not identify civs, so no player
list can be recovered from a plain Lua.log -- the script then exits with an explanation.
"""
import argparse
import json
import sys


def parse(path):
    majors, minors, ever = [], [], None
    with open(path, encoding="utf-8", errors="replace") as f:
        for line in f:
            k = line.find("MAPDUMP|")
            if k < 0:
                continue
            p = line[k:].rstrip("\r\n").split("|")[1:]
            if p[0] == "PLAYER":
                kind, pos, pid, civ, leader = p[1], int(p[2]), int(float(p[3])), p[4], p[5]
                (majors if kind == "MAJOR" else minors).append((pos, pid, civ, leader))
            elif p[0] == "EVERALIVE_IDS":
                ever = [int(float(x)) for x in p[1].split(",") if x]
    majors.sort()
    minors.sort()
    return majors, minors, ever


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("log")
    ap.add_argument("-o", "--out")
    a = ap.parse_args()
    majors, minors, ever = parse(a.log)
    if not majors:
        sys.exit("no MAPDUMP|PLAYER lines: run capture/dump_map.lua (v2) in the game first; a plain Lua.log only "
                 "has start coordinates, not civ/leader types")
    spec = {
        "majors": [{"civ": c, "leader": l} for _, _, c, l in majors],
        "minors": [{"civ": c, "leader": l} for _, _, c, l in minors],
        "ids": {"majors": [pid for _, pid, _, _ in majors], "minors": [pid for _, pid, _, _ in minors]},
        "barbarians": bool(ever and 63 in ever),
        "source": a.log,
    }
    txt = json.dumps(spec, indent=1)
    if a.out:
        with open(a.out, "w", encoding="utf-8") as f:
            f.write(txt)
    print(txt)


if __name__ == "__main__":
    main()
