"""scout: what a player rerolling starts cares about, for mapgen session outputs (or scout map JSON).

Run from the repository root:
  python mapgen\\scout\\scout.py text   <map>  [--player 0] [--key 哈瓦那,阿卡德] [--no-table]
  python mapgen\\scout\\scout.py report <map>  [--player 0] [--out DIR]   -> DIR\\scout_report.html (+ png, json)
  python mapgen\\scout\\scout.py png    <map>  [--player 0] [--out file.png]   (also writes <file>_map.png)
  python mapgen\\scout\\scout.py json   <map>  [--player 0] [--out file.json]
  python mapgen\\scout\\scout.py batch  <root> [--filter spec.json] [--player 0] [--csv out.csv] [--reports DIR]
  python mapgen\\scout\\scout.py export <session dir> <out.scoutmap.json>
  python mapgen\\scout\\scout.py l10n                                         (rebuild l10n_zh.json)
<map> = a session.py output directory or a *.scoutmap.json file. Default output dir: mapgen\\scout\\out\\<map name>[_p<player>].
"""
import argparse
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

import analyze as A  # noqa: E402
import mapsource  # noqa: E402

DEFAULT_KEYS_FILE = os.path.join(HERE, "key_city_states.json")


def default_keys():
    with open(DEFAULT_KEYS_FILE, encoding="utf-8") as f:
        return json.load(f)["key_city_states"]


def _keys(args):
    if getattr(args, "key", None):
        return [k for k in args.key.split(",") if k.strip()]
    return default_keys()


def _load(path, player):
    md = mapsource.load(path)
    ctx = A.Context(md)
    return md, ctx


def cmd_text(args):
    import textout
    md, ctx = _load(args.map, args.player)
    a = A.analyze(ctx, args.player, _keys(args))
    sys.stdout.write(textout.full_text(a, table=not args.no_table))


def cmd_json(args):
    md, ctx = _load(args.map, args.player)
    a = A.analyze(ctx, args.player, _keys(args))
    s = json.dumps(a, ensure_ascii=False, indent=1)
    if args.out:
        with open(args.out, "w", encoding="utf-8") as f:
            f.write(s)
        print("wrote", args.out)
    else:
        sys.stdout.write(s + "\n")


def cmd_png(args):
    import render_png
    md, ctx = _load(args.map, args.player)
    a = A.analyze(ctx, args.player, _keys(args))
    out = args.out or os.path.join(_outdir(md, args), "scout_rings.png")
    render_png.render_rings(ctx, a, out)
    tout = out.replace(".png", "_map.png") if out.endswith(".png") else out + "_map.png"
    render_png.render_thumbnail(ctx, a, tout)
    print("wrote", out, tout)


def _outdir(md, args):
    # default: scout\out\<map name>\ (session output dirs are treated as read-only)
    name = os.path.basename(os.path.normpath(md.info["source"])).replace(".scoutmap.json", "")
    if args.player is not None:
        name += "_p%d" % args.player
    d = getattr(args, "out_dir", None) or os.path.join(HERE, "out", name)
    os.makedirs(d, exist_ok=True)
    return d


def cmd_report(args):
    import report_html
    md, ctx = _load(args.map, args.player)
    a = A.analyze(ctx, args.player, _keys(args))
    d = _outdir(md, args)
    path = report_html.write_report(ctx, a, d, filter_result=None)
    print("wrote", path)


def cmd_batch(args):
    import filters
    spec = filters.load_spec(args.filter)
    player = args.player if args.player is not None else spec.get("player", 0)
    keys = _keys(args) if args.key else spec.get("key_city_states") or default_keys()
    rows = filters.screen(mapsource.find_maps(args.root), player, keys, spec, reports_dir=args.reports,
                          verbose=not args.quiet)
    sys.stdout.write(filters.format_table(rows, spec, show_all=args.all))
    if args.csv:
        filters.write_csv(rows, args.csv)
        print("wrote", args.csv)


def cmd_export(args):
    md = mapsource.load(args.map)
    mapsource.export_json(md, args.out)
    print("wrote", args.out)


def cmd_l10n(_args):
    import l10n
    l10n.build()


def main(argv=None):
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sp = ap.add_subparsers(dest="cmd", required=True)

    def common(p, out=True):
        p.add_argument("map")
        p.add_argument("--player", type=int, default=None, help="human player id (default: map's human_player or 0)")
        p.add_argument("--key", default=None, help="key city-states, comma separated (type or Chinese name); "
                                                   "default scout/key_city_states.json")
        if out:
            p.add_argument("--out", default=None)

    p = sp.add_parser("text"); common(p, out=False); p.add_argument("--no-table", action="store_true")
    p.set_defaults(fn=cmd_text)
    p = sp.add_parser("json"); common(p); p.set_defaults(fn=cmd_json)
    p = sp.add_parser("png"); common(p); p.set_defaults(fn=cmd_png)
    p = sp.add_parser("report"); common(p, out=False); p.add_argument("--out", dest="out_dir", default=None)
    p.set_defaults(fn=cmd_report)
    p = sp.add_parser("batch")
    p.add_argument("root")
    p.add_argument("--filter", default=None, help="filter spec JSON (see filter_example.json)")
    p.add_argument("--player", type=int, default=None)
    p.add_argument("--key", default=None)
    p.add_argument("--csv", default=None)
    p.add_argument("--reports", default=None, help="also write an HTML report per map under this dir")
    p.add_argument("--all", action="store_true", help="also list maps that fail the filter")
    p.add_argument("--quiet", action="store_true")
    p.set_defaults(fn=cmd_batch)
    p = sp.add_parser("export"); p.add_argument("map"); p.add_argument("out"); p.set_defaults(fn=cmd_export)
    p = sp.add_parser("l10n"); p.set_defaults(fn=cmd_l10n)
    args = ap.parse_args(argv)
    args.fn(args)


if __name__ == "__main__":
    main()
