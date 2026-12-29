"""Scout analysis of ONE generated map, run as a subprocess by the fallback engine (keeps the server responsive).

  python scout_job.py evaluate --engine-dir <mapgen> --map <session out dir> --filter <spec.json> --out <row.json>
  python scout_job.py report   --engine-dir <mapgen> --map <session out dir> --filter <spec.json> --out <dir>

<session out dir> may be a full or a --lite session.py output (lite: grid.npz + meta.json, read via litemap).
evaluate writes {"pass", "score", "fails", "metrics", "rules", "probe", "civ_zh", "leader_zh", "summary"}
(rules = per-rule [[id, pass, value, soft score]]; probe = filters.encode_probe of the map's rule table, used by
the app's 试算 to re-evaluate other rule lists later).
report writes <dir>/scout_report.html (+ png, scout.json) with the filter verdict at the top.
"""
import argparse
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))


def _setup(engine_dir):
    scout = os.path.join(engine_dir, "scout")
    for p in (HERE, scout, engine_dir):
        if p not in sys.path:
            sys.path.insert(0, p)


def _load(map_dir):
    import analyze as A
    import litemap
    import mapsource
    if litemap.is_lite_dir(map_dir):
        md = litemap.load_lite_dir(map_dir, mapsource=mapsource)
    else:
        md = mapsource.load(map_dir)
    return A, md, A.Context(md)


def _spec(path):
    with open(path, encoding="utf-8") as f:
        spec = json.load(f)
    return spec


def evaluate(map_dir, spec):
    import filters
    A, md, ctx = _load(map_dir)
    a = A.analyze(ctx, spec.get("player", 0), spec.get("key_city_states") or [])
    ev = filters.evaluate(a, spec)
    s, w, c = a["start"], a["water"], a["continents"]
    nf = c["nearest_foreign"]
    cs_near = [{"zh": r["civ_zh"], "dist": r["dist"], "land": r["land_reachable"]}
               for r in a["city_states"] if r.get("plot", -1) >= 0][:3]
    row = {"pass": ev["pass"], "score": ev["score"], "fails": ev["fails"], "metrics": ev["metrics"],
           "rules": ev["rules"], "probe": ev["probe"],
           "civ_zh": s.get("civ_zh"), "leader_zh": s.get("leader_zh"),
           "summary": {"terrain": s.get("terrain_zh"), "coastal": w["coastal"], "river": w["river"],
                       "fresh_water": w["fresh_water"], "foreign": nf["dist"] if nf else None,
                       "sea": w["nearest_saltwater"], "nearest_cs": cs_near,
                       "majors": [r["civ_zh"] for r in a["majors"]],
                       "city_states": [r["civ_zh"] for r in a["city_states"]]}}
    return row


def data_profile(map_dir):
    """"hid" / "vanilla" as recorded by session.py in meta.json (None for maps made before it was recorded)."""
    try:
        with open(os.path.join(map_dir, "meta.json"), encoding="utf-8") as f:
            return json.load(f).get("data_profile")
    except (OSError, ValueError):
        return None


def map_options_text(map_dir):
    """Chinese text of the non-default advanced-setup options recorded by session.py in meta.json ("" = defaults or
    a map made before options existed)."""
    try:
        with open(os.path.join(map_dir, "meta.json"), encoding="utf-8") as f:
            mo = json.load(f).get("map_options") or {}
    except (OSError, ValueError):
        return ""
    if not mo or not isinstance(mo, dict):
        return ""
    try:
        import mapopts
        return mapopts.describe(mo)
    except Exception:  # noqa: BLE001
        return "，".join("%s=%s" % kv for kv in sorted(mo.items()))


def game_modes_text(map_dir):
    """Chinese names of the map-affecting game modes recorded by session.py in meta.json ("" = none, or a map made
    before game modes existed)."""
    try:
        with open(os.path.join(map_dir, "meta.json"), encoding="utf-8") as f:
            gm = json.load(f).get("game_modes") or []
    except (OSError, ValueError):
        return ""
    if not gm or not isinstance(gm, list):
        return ""
    try:
        import gamemodes
        return gamemodes.describe(gm)
    except Exception:  # noqa: BLE001
        return "、".join(str(k) for k in gm)


def report(map_dir, spec, outdir, map_fp="", map_fp_note="", players_text=""):
    import filters
    import report_html
    A, md, ctx = _load(map_dir)
    a = A.analyze(ctx, spec.get("player", 0), spec.get("key_city_states") or [])
    ev = filters.evaluate(a, spec)
    # maps generated from vanilla (non-HID) data are experimental: never compared plot by plot with the game
    return report_html.write_report(ctx, a, outdir, filter_result=ev, experimental=data_profile(map_dir) == "vanilla",
                                    map_options_text=map_options_text(map_dir),
                                    game_modes_text=game_modes_text(map_dir),
                                    map_fp=map_fp, map_fp_note=map_fp_note, players_text=players_text)


def main(argv=None):
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser()
    ap.add_argument("cmd", choices=["evaluate", "report"])
    ap.add_argument("--engine-dir", required=True)
    ap.add_argument("--map", required=True)
    ap.add_argument("--filter", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--map-fp", default="", help="map fingerprint shown in the report")
    ap.add_argument("--map-fp-note", default="")
    ap.add_argument("--players-text", default="", help="excluded city states and leaders of the other civilizations")
    a = ap.parse_args(argv)
    _setup(a.engine_dir)
    spec = _spec(a.filter)
    if a.cmd == "evaluate":
        row = evaluate(a.map, spec)
        tmp = a.out + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(row, f, ensure_ascii=False)
        os.replace(tmp, a.out)
    else:
        print(report(a.map, spec, a.out, a.map_fp, a.map_fp_note, a.players_text))


if __name__ == "__main__":
    main()
