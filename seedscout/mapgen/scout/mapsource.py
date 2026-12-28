"""Map sources for scout. Everything downstream only sees a MapData.

Required fields (all per-plot lists have length W*H, plot index = y*W + x, odd-r, y north):
  W, H, wrap_x                      grid size, X wrap
  terrain[i]      str               TerrainType, e.g. "TERRAIN_GRASS_HILLS" (hills/mountain are terrains in Civ VI)
  feature[i]      str|None          FeatureType (natural wonders included)
  resource[i]     str|None          ResourceType
  resource_count[i] int             (0 if unknown)
  continent[i]    str|None          ContinentType of the plot (Plot:GetContinentType), None for water / none
  improvement[i]  str|None          ImprovementType (goody huts = IMPROVEMENT_GOODY_HUT etc.)
  river_w/nw/ne[i], cliff_w/nw/ne[i]  bool  "plot is W/NW/NE of the river (cliff)" = its E/SE/SW edge
                                    (TerrainBuilder.SetWOfRiver / Plot:IsWOfRiver / IsNWOfCliff ...)
  players         [{"player": id, "civ": CivilizationType, "leader": LeaderType, "major": bool, "plot": i}]
                                    plot -1 = no start plot
Optional:
  info = {"map_seed", "game_seed", "script", "map_size", "ruleset", "database", "source", "kind"}
  human_player    int (capture: the local player); else the CLI --player (default 0)

Loaders:
  load_session_dir(dir)  mapgen/session.py output: plots.json (names), grid.npz (resource_count, edge flags),
                         meta.json (size/seeds/script/database, phase2.players + phase2.start_plots)
  load_json(file)        a "scout map JSON" = exactly the fields above in one object (export_json writes it);
                         intended for parsed in-game captures (mapgen/capture/)
  load(path)             dispatch on dir / file
"""
import json
import os

import numpy as np

EDGE_KEYS = ("river_w", "river_nw", "river_ne", "cliff_w", "cliff_nw", "cliff_ne")


class MapData:
    def __init__(self, W, H, wrap_x=True, **kw):
        self.W, self.H, self.wrap_x = int(W), int(H), bool(wrap_x)
        n = self.W * self.H
        self.terrain = kw.get("terrain") or [None] * n
        self.feature = kw.get("feature") or [None] * n
        self.resource = kw.get("resource") or [None] * n
        self.resource_count = kw.get("resource_count") or [0] * n
        self.continent = kw.get("continent") or [None] * n
        self.improvement = kw.get("improvement") or [None] * n
        for k in EDGE_KEYS:
            setattr(self, k, [bool(v) for v in (kw.get(k) or [False] * n)])
        self.players = kw.get("players") or []
        self.info = kw.get("info") or {}
        self.human_player = kw.get("human_player")
        for k in ("terrain", "feature", "resource", "resource_count", "continent", "improvement") + EDGE_KEYS:
            if len(getattr(self, k)) != n:
                raise ValueError("field %s has %d entries, expected %d" % (k, len(getattr(self, k)), n))

    @property
    def n(self):
        return self.W * self.H

    def to_json(self):
        d = {"W": self.W, "H": self.H, "wrap_x": self.wrap_x}
        for k in ("terrain", "feature", "resource", "resource_count", "continent", "improvement") + EDGE_KEYS:
            v = getattr(self, k)
            d[k] = [int(x) for x in v] if k in EDGE_KEYS else v
        d["players"] = self.players
        d["info"] = self.info
        if self.human_player is not None:
            d["human_player"] = self.human_player
        return d


def load_session_dir(path):
    path = os.path.abspath(path)
    with open(os.path.join(path, "meta.json"), encoding="utf-8") as f:
        meta = json.load(f)
    with open(os.path.join(path, "plots.json"), encoding="utf-8") as f:
        rows = json.load(f)
    cols = meta.get("plot_columns") or ["index", "terrain", "feature", "continent", "continent_type", "area",
                                        "river_w", "river_nw", "river_ne", "cliff_w", "cliff_nw", "cliff_ne",
                                        "resource", "improvement"]
    ci = {c: k for k, c in enumerate(cols)}
    W, H = int(meta["width"]), int(meta["height"])
    n = W * H
    if len(rows) != n:
        raise ValueError("%s: plots.json has %d rows, W*H=%d" % (path, len(rows), n))
    rows.sort(key=lambda r: r[ci["index"]])
    kw = {}
    kw["terrain"] = [r[ci["terrain"]] for r in rows]
    kw["feature"] = [r[ci["feature"]] for r in rows]
    kw["resource"] = [r[ci["resource"]] for r in rows]
    kw["continent"] = [r[ci["continent_type"]] for r in rows]
    kw["improvement"] = [r[ci["improvement"]] for r in rows] if "improvement" in ci else [None] * n
    for k in EDGE_KEYS:
        kw[k] = [bool(r[ci[k]]) for r in rows]
    gp = os.path.join(path, "grid.npz")
    if os.path.isfile(gp):
        g = np.load(gp)
        if "resource_count" in g.files:
            kw["resource_count"] = [int(v) for v in g["resource_count"]]
    p2 = meta.get("phase2") or {}
    players = []
    sp = {int(s["player"]): s for s in p2.get("start_plots", [])}
    pl = (p2.get("players") or {}).get("players") or {}
    ids = sorted(set(int(k) for k in pl) | set(sp))
    for pid in ids:
        a = pl.get(str(pid)) or {}
        s = sp.get(pid) or {}
        players.append({"player": pid, "civ": s.get("civ", a.get("civ")), "leader": s.get("leader", a.get("leader")),
                        "major": bool(s.get("major", a.get("major", False))), "plot": int(s.get("plot", -1))})
    msi = meta.get("map_size_index")
    info = {"map_seed": meta.get("map_seed"), "game_seed": meta.get("game_seed"), "script": meta.get("script"),
            "map_size_index": msi, "ruleset": meta.get("ruleset"), "database": meta.get("database"),
            "source": path, "kind": "session", "map_cfg": meta.get("map_cfg"), "result": meta.get("result")}
    info["map_size"] = None  # filled from the Maps table (W, H) by analyze.Context
    return MapData(W, H, wrap_x=meta.get("wrap_x", True), info=info, players=players, **kw)


def load_json(path):
    with open(path, encoding="utf-8") as f:
        d = json.load(f)
    W, H = d.pop("W"), d.pop("H")
    wrap = d.pop("wrap_x", True)
    info = d.get("info") or {}
    info.setdefault("source", os.path.abspath(path))
    info.setdefault("kind", "json")
    d["info"] = info
    return MapData(W, H, wrap_x=wrap, **d)


def load(path):
    if os.path.isdir(path):
        return load_session_dir(path)
    return load_json(path)


def export_json(md, path):
    with open(path, "w", encoding="utf-8") as f:
        json.dump(md.to_json(), f, ensure_ascii=False)


def find_maps(root):
    """Session output dirs (contain meta.json + plots.json) and *.scoutmap.json files under root."""
    out = []
    for dp, dns, fns in os.walk(root):
        if "meta.json" in fns and "plots.json" in fns:
            out.append(dp)
            dns[:] = []
            continue
        out += [os.path.join(dp, f) for f in fns if f.endswith(".scoutmap.json")]
    return sorted(out)
