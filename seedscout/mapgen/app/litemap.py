"""Load a `session.py --lite` output directory (grid.npz + meta.json, no plots.json) as a scout MapData.

The lite grid stores GameInfo indices (int32, -1 = none). GameInfo Index = 0-based position in rowid order
(mapgen/gameinfo.py, confirmed in game), so names come from the same gameplay DB the session used
(meta.json "database", read-only). Validated against the full output of the same seeds
(tests/test_litemap.py compares with scout.mapsource.load_session_dir when a full dir is available).
"""
import json
import os

import numpy as np

EDGE_KEYS = ("river_w", "river_nw", "river_ne", "cliff_w", "cliff_nw", "cliff_ne")
_TABLES = {"terrain": ("Terrains", "TerrainType"), "feature": ("Features", "FeatureType"),
           "resource": ("Resources", "ResourceType"), "improvement": ("Improvements", "ImprovementType"),
           "continent": ("Continents", "ContinentType")}
_name_cache = {}


def index_names(db):
    """{grid key: [type name by Index]} for a gameplay DB (cached per path)."""
    key = os.path.normcase(os.path.abspath(db))
    if key not in _name_cache:
        from paths import engine_env      # mapgen/env.py
        con = engine_env.connect_ro(db)
        try:
            _name_cache[key] = {k: [r[0] for r in con.execute('SELECT "%s" FROM "%s" ORDER BY rowid' % (col, t))]
                                for k, (t, col) in _TABLES.items()}
        finally:
            con.close()
    return _name_cache[key]


def is_lite_dir(path):
    return (os.path.isfile(os.path.join(path, "meta.json")) and os.path.isfile(os.path.join(path, "grid.npz"))
            and not os.path.isfile(os.path.join(path, "plots.json")))


def load_lite_dir(path, db=None, mapsource=None):
    """-> scout MapData. `mapsource` = the scout mapsource module (passed in so this file has no path setup)."""
    if mapsource is None:
        import mapsource  # noqa: F401  (scout dir must be on sys.path)
    path = os.path.abspath(path)
    with open(os.path.join(path, "meta.json"), encoding="utf-8") as f:
        meta = json.load(f)
    db = db or meta.get("database")
    if not db or not os.path.isfile(db):
        raise FileNotFoundError("gameplay DB of this map not found: %s" % db)
    names = index_names(db)
    g = np.load(os.path.join(path, "grid.npz"))
    W, H = int(meta["width"]), int(meta["height"])
    kw = {}
    for k, lst in names.items():
        arr = g[k]
        kw[k] = [lst[v] if 0 <= v < len(lst) else None for v in arr.tolist()]
    kw["resource_count"] = [int(v) for v in g["resource_count"].tolist()]
    for k in EDGE_KEYS:
        kw[k] = [bool(v) for v in g[k].tolist()]
    p2 = meta.get("phase2") or {}
    sp = {int(s["player"]): s for s in p2.get("start_plots", [])}
    pl = (p2.get("players") or {}).get("players") or {}
    players = []
    for pid in sorted(set(int(k) for k in pl) | set(sp)):
        a = pl.get(str(pid)) or {}
        s = sp.get(pid) or {}
        players.append({"player": pid, "civ": s.get("civ", a.get("civ")), "leader": s.get("leader", a.get("leader")),
                        "major": bool(s.get("major", a.get("major", False))), "plot": int(s.get("plot", -1))})
    info = {"map_seed": meta.get("map_seed"), "game_seed": meta.get("game_seed"), "script": meta.get("script"),
            "map_size_index": meta.get("map_size_index"), "ruleset": meta.get("ruleset"), "database": db,
            "source": path, "kind": "session-lite", "map_cfg": meta.get("map_cfg"), "result": meta.get("result"),
            "map_size": None}
    return mapsource.MapData(W, H, wrap_x=meta.get("wrap_x", True), info=info, players=players, **kw)
