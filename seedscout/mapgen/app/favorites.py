"""Favourite seeds (收藏): storage, export / import and one-line share codes. Pure logic, no HTTP.

Storage: <HOME>/favorites.json (independent of run directories, so deleting runs keeps the favourites)
    {"version": 1, "items": [item, ...]}
item = {
  "id":       12 hex chars (local only)
  "created":  "YYYY-MM-DD HH:MM:SS"
  "note":     str (<= 2000)          "tags": [str (<= 30)] (<= 20)
  "setup":    {"script", "script_zh", "size", "size_zh", "majors", "city_states", "human", "human_zh",
               "map_seed", "game_seed", "post_mods", "key_city_states"}   everything needed to regenerate the map;
               "exclude_city_states", "ai_leaders" and "leader_pools" (mapgen/playersetup.py) only when they are used
  "filter":   the request form's filter that found the map, for information and for the verdict of a regenerated
              report: version 2 {"version": 2, "rules", "key_city_states"} (older items: version 1 {"require",
              "key_city_states", "score"}, converted when used); null for share-code imports (share codes do not
              carry rules: requirement sets are shared separately as "SR1:" codes, app/filterspec.py)
  "result":   {"civ_zh", "leader_zh", "score", "status", "fails", "metrics"}   as shown when it was saved
  "fingerprint": gameplay-DB fingerprint (hidmeta.fingerprint) when saved
  "map_fp":   map fingerprint (mapfp.combine: map scripts + map data) of the run that made the map | null (older
              items); compared part by part with this machine's
  "origin":   {"run_id", "tag"} | null     the run it came from (its map may be deleted later)
  "regen":    {"run_id", "tag"} | null     the run that regenerated it on demand
}
post_mods is stored RESOLVED when known (the post-pass mods that actually ran, e.g. "suk_oceans", or "none"),
so the setup does not depend on the saving machine's enabled-mod list.

Share code: "SS1:" + base64url(compact JSON) with keys
    s script, z size, M majors, C city states, h human leader ("" = random), m map seed, g game seed,
    p post_mods, f DB fingerprint, k key city states (optional), n note (optional, <= 200 chars)
The map fingerprint, when known, is written as a FIRST "f" key before everything else, so the JSON object holds "f"
twice: a JSON reader keeps the last one, so every older version reads the DB fingerprint exactly as before (a new key
would make them reject the code), and parse_code() takes the first one. Codes without it are unchanged.
A map made with non-default advanced-setup options (setup "map_options", e.g. {"sea_level": 3}) gets the prefix
"SS2:" and the extra key o = {MapConfiguration id: value} (non-default values only); everything else is the same.
All-default maps keep writing SS1 codes, byte for byte as before, so they still import into old versions.
A map made with map-affecting game modes (vanilla profile only; setup "game_modes", e.g. ["apocalypse"],
mapgen/gamemodes.py) gets the prefix "SS3:" and the extra key e = [mode key, ...] (non-empty, registry order); "o"
may be present as in SS2. Maps without game modes keep writing SS1 / SS2 exactly as before.
A map made with excluded city states or chosen leaders for other civilizations gets the prefix "SS4:" and at least one
of the extra keys x = [civ type, ...] (excluded, sorted) and l = [leader of slot 1, slot 2, ...] ("" = random, no ""
at the end); "o" and "e" may be present as in SS2 / SS3. Maps without them keep their SS1 / SS2 / SS3 codes.
A map with a slot drawn from a leader pool ("h" or an entry of "l" is RANDOM_POOL1 / RANDOM_POOL2) gets the prefix
"SS5:" and the extra key r = [[leaders taken out of pool 1], [of pool 2]]; "x", "l", "o" and "e" may be present. The JSON of
an SS5 code is zlib-compressed: the two lists can name every leader.
Compatibility: SS1 codes (old or new) import as "all defaults"; SS1 / SS2 codes import as "no game modes". Versions up to 0.3.0 reject an SS2 code with
"分享码版本 SS2 不支持，请升级刷图器" (they accept only SS1 and reject unknown keys), so an old version never
regenerates such a map silently with the default options. Likewise versions before game modes reject SS3 codes
and versions up to 0.5.0 reject SS4 codes, up to 0.5.1 SS5 codes.
Everything imported (file or code) is validated strictly (types, lengths, patterns, ranges) and only ever used as
data: a regenerated map goes through the same validated run-spec path as a normal request.
"""
import base64
import json
import os
import re
import secrets
import threading
import time
import zlib

import paths  # noqa: F401  (puts mapgen/ on sys.path)
import playersetup

FORMAT = "autociv-favorites"
CODE_PREFIX = "SS1:"
CODE_PREFIX_OPTIONS = "SS2:"      # SS1 + "o" (non-default map options)
CODE_PREFIX_MODES = "SS3:"        # SS2 + "e" (map-affecting game modes; "o" optional)
CODE_PREFIX_PLAYERS = "SS4:"      # SS3 + "x" / "l" (excluded city states, leaders of the other civilizations)
CODE_PREFIX_POOLS = "SS5:"        # SS4 + "r" (leader pools; "x" / "l" optional)
MAX_CODE_JSON = 40000            # of an SS5 code, unpacked
MAX_CODE = 16000                  # all city states of a large mod list excluded still fit
MAX_ITEMS = 5000
MAX_IMPORT = 1000
SIZES = ("MAPSIZE_DUEL", "MAPSIZE_TINY", "MAPSIZE_SMALL", "MAPSIZE_STANDARD", "MAPSIZE_LARGE", "MAPSIZE_HUGE")
I32 = 2 ** 31
RX_SCRIPT = re.compile(r"^[A-Z][A-Z0-9]{1,7}:[A-Za-z0-9_\-. ]{1,80}\.lua$")   # MOD:, XP2: (vanilla), BASE:
RX_LEADER = re.compile(r"^LEADER_[A-Z0-9_]{1,80}$")
RX_HUMAN = re.compile(r"^(LEADER_[A-Z0-9_]{1,80}|%s)$" % "|".join(playersetup.POOLS))
RX_CIV = re.compile(r"^CIVILIZATION_[A-Z0-9_]{1,80}$")
RX_POST = re.compile(r"^(auto|none|[a-z0-9_]{1,40}(,[a-z0-9_]{1,40}){0,15})$")
RX_FP = re.compile(r"^[0-9a-f]{6,64}$")
RX_MAPFP = re.compile(r"^[0-9a-z:\-]{1,40}$")      # loose: another shape from a later version is kept, not compared
RX_ID = re.compile(r"^[0-9a-f]{12}$")
RX_OPT = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,39}$")
MAX_OPTS = 16
RX_MODE = re.compile(r"^[a-z][a-z_]{0,39}$")
MAX_MODES = 8
_lock = threading.Lock()


class FavError(ValueError):
    pass


# ------------------------------------------------------------------ storage
def path(home):
    return os.path.join(home, "favorites.json")


def load(home):
    try:
        with open(path(home), encoding="utf-8") as f:
            d = json.load(f)
        items = d.get("items") if isinstance(d, dict) else None
        return [x for x in items if isinstance(x, dict) and RX_ID.match(str(x.get("id", "")))] if isinstance(items, list) else []
    except (OSError, ValueError):
        return []


def save(home, items):
    p = path(home)
    with _lock:
        tmp = p + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump({"version": 1, "items": items}, f, ensure_ascii=False, indent=1)
        os.replace(tmp, p)


def new_id():
    return secrets.token_hex(6)


def now():
    return time.strftime("%Y-%m-%d %H:%M:%S")


def dedupe_key(setup):
    return (setup["script"], setup["size"], setup["majors"], setup["city_states"], setup.get("human") or "",
            setup["map_seed"], setup["game_seed"], setup.get("post_mods") or "auto",
            tuple(sorted((setup.get("map_options") or {}).items())), tuple(setup.get("game_modes") or ()),
            tuple(setup.get("exclude_city_states") or ()), tuple(setup.get("ai_leaders") or ()),
            tuple(tuple(t) for t in setup.get("leader_pools") or ()))


# ------------------------------------------------------------------ validation helpers
def _int(v, lo, hi, what):
    if isinstance(v, bool) or not isinstance(v, int):
        if isinstance(v, str) and re.match(r"^-?\d{1,11}$", v.strip()):
            v = int(v.strip())
        else:
            raise FavError("%s 应为整数" % what)
    if not lo <= v <= hi:
        raise FavError("%s 超出范围" % what)
    return v


def _str(v, maxlen, what, rx=None, allow_empty=True):
    if v is None:
        v = ""
    if not isinstance(v, str) or len(v) > maxlen or any(ord(c) < 32 and c not in "\n\t" for c in v):
        raise FavError("%s 格式错误" % what)
    if not v and not allow_empty:
        raise FavError("%s 不能为空" % what)
    if v and rx is not None and not rx.match(v):
        raise FavError("%s 格式错误" % what)
    return v


def clean_map_options(v):
    """{MapConfiguration id: int} (non-default advanced-setup options; {} = the game's defaults). Shape only: whether
    the script on this machine offers them is checked when the map is regenerated (server.check_setup)."""
    if v in (None, "", {}):
        return {}
    if not isinstance(v, dict) or len(v) > MAX_OPTS:
        raise FavError("高级设置格式错误")
    out = {}
    for k in sorted(v):
        if not isinstance(k, str) or not RX_OPT.match(k):
            raise FavError("高级设置格式错误")
        out[k] = _int(v[k], -999, 999, "高级设置 %s" % k)
    return out


def clean_game_modes(v):
    """[game mode key, ...] (map-affecting modes, mapgen/gamemodes.py; [] = none). Shape only, sorted and
    de-duplicated: whether this machine can build the mode's data is checked when the map is regenerated
    (server.check_setup / build_run_spec)."""
    if v in (None, "", []):
        return []
    if not isinstance(v, list) or len(v) > MAX_MODES:
        raise FavError("游戏模式格式错误")
    out = []
    for k in v:
        if not isinstance(k, str) or not RX_MODE.match(k):
            raise FavError("游戏模式格式错误")
        if k not in out:
            out.append(k)
    try:                      # registry order when the key is known (same order the run spec uses)
        import gamemodes
        order = {m["key"]: i for i, m in enumerate(gamemodes.MODES)}
        out.sort(key=lambda k: (order.get(k, len(order)), k))
    except ImportError:
        out.sort()
    return out


def clean_tags(tags):
    if tags in (None, ""):
        return []
    if isinstance(tags, str):
        tags = re.split(r"[,，;；\s]+", tags)
    if not isinstance(tags, list) or len(tags) > 50:
        raise FavError("标签格式错误")
    out = []
    for t in tags:
        t = _str(t, 30, "标签").strip()
        if t and t not in out:
            out.append(t)
    if len(out) > 20:
        raise FavError("标签最多 20 个")
    return out


def clean_setup(s):
    if not isinstance(s, dict):
        raise FavError("setup 格式错误")
    out = {"script": _str(s.get("script"), 100, "地图脚本", RX_SCRIPT, False),
           "size": _str(s.get("size"), 30, "地图尺寸", None, False),
           "majors": _int(s.get("majors"), 2, 24, "文明数"),
           "city_states": _int(s.get("city_states"), 0, 40, "城邦数"),
           "human": _str(s.get("human"), 100, "领袖", RX_HUMAN),
           "map_seed": _int(s.get("map_seed"), -I32, I32 - 1, "地图种子"),
           "game_seed": _int(s.get("game_seed"), -I32, I32 - 1, "游戏种子"),
           "post_mods": _str(s.get("post_mods") or "auto", 700, "模组适配", RX_POST),
           "script_zh": _str(s.get("script_zh"), 60, "脚本名"), "size_zh": _str(s.get("size_zh"), 20, "尺寸名"),
           "human_zh": _str(s.get("human_zh"), 80, "领袖名")}
    if out["size"] not in SIZES:
        raise FavError("未知地图尺寸")
    k = s.get("key_city_states") or []
    if not isinstance(k, list) or len(k) > 30:
        raise FavError("关键城邦格式错误")
    out["key_city_states"] = [_str(x, 100, "关键城邦", RX_CIV, False) for x in k]
    out["map_options"] = clean_map_options(s.get("map_options"))
    out["game_modes"] = clean_game_modes(s.get("game_modes"))
    try:
        ex = playersetup.clean_excluded(s.get("exclude_city_states"))
        ai = playersetup.clean_ai_leaders(s.get("ai_leaders"))
        playersetup.majors(None, ai, out["majors"])
        pools = playersetup.clean_pools(s.get("leader_pools"), out["human"], ai)
    except playersetup.SetupError as e:
        raise FavError(str(e))
    if ex:          # absent when unused: such an item is stored and exported as before
        out["exclude_city_states"] = ex
    if ai:
        out["ai_leaders"] = ai
    if pools:
        out["leader_pools"] = pools
    return out


def _clean_json_value(v, depth=0):
    """Plain JSON data only (dict / list / str / number / bool / null), bounded depth and size."""
    if depth > 10:      # a version-2 filter: filter > rules > group > any > rule > sel > types > str
        raise FavError("数据嵌套过深")
    if v is None or isinstance(v, (bool, int, float)):
        if isinstance(v, float) and v != v:
            raise FavError("数据含 NaN")
        return v
    if isinstance(v, str):
        if len(v) > 500:
            raise FavError("数据中的文字过长")
        return v
    if isinstance(v, list):
        if len(v) > 200:
            raise FavError("数据中的列表过长")
        return [_clean_json_value(x, depth + 1) for x in v]
    if isinstance(v, dict):
        if len(v) > 200:
            raise FavError("数据中的对象过大")
        return {_str(k, 80, "键"): _clean_json_value(x, depth + 1) for k, x in v.items()}
    raise FavError("数据类型错误")


def clean_item(x, keep_local=False):
    """Validate an item from an import file (or from the store when keep_local). Returns a new dict."""
    if not isinstance(x, dict):
        raise FavError("收藏项格式错误")
    it = {"id": x["id"] if keep_local and RX_ID.match(str(x.get("id", ""))) else new_id(),
          "created": _str(x.get("created"), 19, "时间") or now(),
          "note": _str(x.get("note"), 2000, "备注"), "tags": clean_tags(x.get("tags")),
          "setup": clean_setup(x.get("setup")),
          "fingerprint": _str(x.get("fingerprint"), 64, "指纹", RX_FP) or None,
          "map_fp": x["map_fp"] if isinstance(x.get("map_fp"), str) and RX_MAPFP.match(x["map_fp"]) else None}
    f = x.get("filter")
    it["filter"] = _clean_json_value(f) if isinstance(f, dict) else None
    r = x.get("result")
    it["result"] = _clean_json_value(r) if isinstance(r, dict) else {}
    for k in ("origin", "regen"):
        o = x.get(k) if keep_local else None
        it[k] = {"run_id": str(o.get("run_id")), "tag": str(o.get("tag"))} if isinstance(o, dict) else None
    return it


# ------------------------------------------------------------------ building items
KEY_METRICS = ("key_cs", "nearest_key_cs", "foreign", "sea", "ocean", "coastal", "river", "fresh_water", "r3_prod",
               "r3_food", "nearest_major", "lux_types_r9", "goody_r9", "ind", "nw", "strat", "fresh", "fresh_n",
               "mtn", "mtn_n")


def item_from_run(run_meta, row, fingerprint, map_fp=None):
    """Favourite from a run's run.json + one result row. map_fp: map fingerprint recorded with the run."""
    sp = (run_meta or {}).get("spec") or {}
    post = sp.get("post_mods") or "auto"
    if isinstance(row.get("postpass"), list):          # the post-pass mods that actually ran for this map
        post = ",".join(k for k in row["postpass"] if isinstance(k, str)) or "none"
    req = sp.get("request") or {}
    setup = {"script": sp.get("script"), "script_zh": sp.get("script_zh") or "", "size": sp.get("size"),
             "size_zh": sp.get("size_zh") or "", "majors": sp.get("majors"), "city_states": sp.get("city_states"),
             "human": sp.get("human") or "", "human_zh": sp.get("human_zh") or "",
             "map_seed": row.get("map_seed"), "game_seed": row.get("game_seed"), "post_mods": post,
             "key_city_states": list(((sp.get("filter") or {}).get("key_city_states")) or []),
             "map_options": dict(sp.get("map_options") or {}),
             "game_modes": list(sp.get("game_modes") or []),
             "exclude_city_states": sp.get("exclude_city_states"), "ai_leaders": sp.get("ai_leaders"),
             "leader_pools": sp.get("leader_pools")}
    m = row.get("metrics") or {}
    res = {"civ_zh": row.get("civ_zh"), "leader_zh": row.get("leader_zh"), "score": row.get("score"),
           "status": row.get("status"), "fails": row.get("fails") or [],
           "metrics": {k: m[k] for k in KEY_METRICS if k in m}}
    it = {"id": new_id(), "created": now(), "note": "", "tags": [], "setup": setup,
          "filter": req.get("filter") if isinstance(req.get("filter"), dict) else None, "result": res,
          "fingerprint": fingerprint, "map_fp": map_fp, "origin": {"run_id": run_meta.get("id"), "tag": row.get("tag")}, "regen": None}
    return clean_item(it, keep_local=True)


def merge(items, new_items):
    """Append new items not already present (same setup + seeds). -> (items, added, duplicates)"""
    have = {dedupe_key(i["setup"]) for i in items}
    added, dup = [], 0
    for n in new_items:
        k = dedupe_key(n["setup"])
        if k in have:
            dup += 1
            continue
        have.add(k)
        added.append(n)
    if len(items) + len(added) > MAX_ITEMS:
        raise FavError("收藏最多 %d 条" % MAX_ITEMS)
    return items + added, added, dup


# ------------------------------------------------------------------ export / import file
def export_doc(items, fingerprint):
    keep = ("created", "note", "tags", "setup", "filter", "result", "fingerprint", "map_fp")
    # version 2 only when an item carries non-default map options: versions up to 0.3.0 read version 1 only and
    # would drop the options silently (their clean_setup ignores unknown keys), so they must refuse such a file
    # version 3 likewise when an item carries game modes (versions before game modes read only 1 / 2)
    # version 4 when an item excludes city states or has chosen leaders for other civilizations (up to 0.5.0: 1 to 3)
    # version 5 when an item uses a leader pool (up to 0.5.1: 1 to 4)
    if any((i.get("setup") or {}).get("leader_pools") for i in items):
        ver = 5
    elif any(_players(i.get("setup") or {}) for i in items):
        ver = 4
    elif any((i.get("setup") or {}).get("game_modes") for i in items):
        ver = 3
    else:
        ver = 2 if any((i.get("setup") or {}).get("map_options") for i in items) else 1
    return {"format": FORMAT, "version": ver, "exported": now(), "fingerprint": fingerprint,
            "items": [{k: i.get(k) for k in keep} for i in items]}


def parse_export(doc):
    if not isinstance(doc, dict) or doc.get("format") != FORMAT:
        raise FavError("不是刷图器导出的收藏文件")
    if doc.get("version") not in (1, 2, 3, 4, 5):
        raise FavError("收藏文件版本 %r 不支持" % doc.get("version"))
    items = doc.get("items")
    if not isinstance(items, list) or len(items) > MAX_IMPORT:
        raise FavError("收藏文件内容错误（最多 %d 条）" % MAX_IMPORT)
    return [clean_item(x) for x in items]


# ------------------------------------------------------------------ share code
def _players(setup):
    return bool(setup.get("exclude_city_states") or setup.get("ai_leaders"))


def share_code(item):
    s = item["setup"]
    d = {"s": s["script"], "z": s["size"], "M": s["majors"], "C": s["city_states"], "h": s.get("human") or "",
         "m": s["map_seed"], "g": s["game_seed"], "p": s.get("post_mods") or "auto"}
    if item.get("fingerprint"):
        d["f"] = item["fingerprint"]
    if s.get("key_city_states"):
        d["k"] = s["key_city_states"]
    if item.get("note"):
        d["n"] = item["note"][:200]
    if s.get("map_options"):
        d["o"] = {k: s["map_options"][k] for k in sorted(s["map_options"])}
    if s.get("game_modes"):
        d["e"] = list(s["game_modes"])
    if s.get("exclude_city_states"):
        d["x"] = list(s["exclude_city_states"])
    if s.get("ai_leaders"):
        d["l"] = list(s["ai_leaders"])
    if s.get("leader_pools"):
        d["r"] = [list(t) for t in s["leader_pools"]]
    raw = json.dumps(d, ensure_ascii=False, separators=(",", ":"))
    if item.get("map_fp") and d.get("f"):
        raw = '{"f":%s,' % json.dumps(item["map_fp"]) + raw[1:]       # first of two "f" keys, see the module text
    raw = raw.encode("utf-8")
    if d.get("r"):
        raw = zlib.compress(raw, 9)
    prefix = CODE_PREFIX_POOLS if d.get("r") else CODE_PREFIX_PLAYERS if _players(s) else CODE_PREFIX_MODES if d.get("e") else CODE_PREFIX_OPTIONS if d.get("o") else CODE_PREFIX
    return prefix + base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def parse_code(code):
    """-> item (new id, no origin). Raises FavError with a Chinese message."""
    if not isinstance(code, str):
        raise FavError("分享码应为文字")
    code = "".join(code.split())
    if len(code) > MAX_CODE:
        raise FavError("分享码过长")
    m = re.match(r"^SS(\d+):([A-Za-z0-9_\-]+)$", code)
    if not m:
        raise FavError("不是分享码（应以 SS1: 开头）")
    if m.group(1) not in ("1", "2", "3", "4", "5"):
        raise FavError("分享码版本 SS%s 不支持，请升级刷图器" % m.group(1))
    b = m.group(2)
    try:
        raw = base64.urlsafe_b64decode(b + "=" * (-len(b) % 4))
        if m.group(1) == "5":
            z = zlib.decompressobj()
            raw = z.decompress(raw, MAX_CODE_JSON)
            if not z.eof:
                raise ValueError("cut off or too long")
        first = []

        def pairs(p):
            f = [v for k, v in p if k == "f"]
            first.extend(f[:1] if len(f) > 1 else [])
            return dict(p)
        d = json.loads(raw.decode("utf-8"), object_pairs_hook=pairs)
    except (ValueError, UnicodeDecodeError, zlib.error):
        raise FavError("分享码已损坏（无法解码）")
    allowed = "szMChmgpfkn" + {"1": "", "2": "o", "3": "oe", "4": "oexl", "5": "oexlr"}[m.group(1)]
    if not isinstance(d, dict) or set(d) - set(allowed):
        raise FavError("分享码内容错误")
    if m.group(1) == "2" and not isinstance(d.get("o"), dict):
        raise FavError("分享码内容错误")
    if m.group(1) == "3" and (not isinstance(d.get("e"), list) or not d["e"]
                              or ("o" in d and not isinstance(d["o"], dict))):
        raise FavError("分享码内容错误")
    if m.group(1) in "45" and (not (d.get("x") or d.get("l") or m.group(1) == "5")
                              or any(k in d and not isinstance(d[k], list) for k in "xle")
                              or ("o" in d and not isinstance(d["o"], dict))):
        raise FavError("分享码内容错误")
    used = any(playersetup.pool_used(d.get("h"), d.get("l")))         # a pool needs "r", and "r" a pool
    if used != (m.group(1) == "5") or used and not isinstance(d.get("r"), list):
        raise FavError("分享码内容错误")
    setup = {"script": d.get("s"), "size": d.get("z"), "majors": d.get("M"), "city_states": d.get("C"),
             "human": d.get("h") or "", "map_seed": d.get("m"), "game_seed": d.get("g"), "post_mods": d.get("p"),
             "key_city_states": d.get("k") or [], "map_options": d.get("o") or {},
             "game_modes": d.get("e") or [], "exclude_city_states": d.get("x"), "ai_leaders": d.get("l"),
             "leader_pools": d.get("r")}
    for k in ("majors", "city_states", "map_seed", "game_seed"):
        if isinstance(setup[k], bool) or not isinstance(setup[k], int):
            raise FavError("分享码内容错误")
    return clean_item({"note": d.get("n") or "", "tags": ["分享码导入"], "setup": setup, "filter": None,
                       "result": {}, "fingerprint": d.get("f"), "map_fp": first[0] if first else None})
