"""The game's own saved configurations (.Civ6Cfg: "保存配置" on the setup screen, and the automatic ones) -> a request
of this tool. Read-only, standard library only. The files are untrusted input: size, entry count, nesting depth and
every length are checked against what is left of the file, nothing in them is executed or used as a path.

Layout (little endian; worked out from the user's own files, no third-party code):
  "CIV6", u32 1, group A (preview), u32 16, u32 1, group B, u32 1, group C (the configuration), trailing bytes.
  group = u32 count, then the entries: u32 key (only inside a dictionary), u32 kind, u32 flags, u32 stride, value
    flags 0x05000000            nested dictionary (a group)
    flags 0x11000000            array (a group whose entries have no key)
    flags 0x21000000 | n        n * stride bytes (kind 5 UTF-8 text, kind 6 UTF-16 text, both NUL-terminated; else raw)
    flags 0 or 0x20000000       one u32 (kind 1 bool, 2 int, 3 unsigned / hash, 5 = no text)
  key = the game's name hash, crc32 of the name without the final inversion; type values (map size) use the same hash.
Group C holds one dictionary for the map, one for the game and one per player slot (0..63).
"""
import json
import os
import re
import stat
import struct
import time
import zlib

import paths  # noqa: F401  (puts mapgen/ on sys.path)
import gamemodes
import playersetup

EXT = ".civ6cfg"
MAX_FILE = 2 * 1024 * 1024
MAX_DEPTH = 16
MAX_ENTRIES = 300000
MAX_LIST = 200                          # newest files offered
FOLDERS = (("Single", "单人"), ("Multi", "多人"), ("Hotseat", "热座"))
RULESET = "RULESET_EXPANSION_2"
RULESET_ZH = {"RULESET_STANDARD": "标准规则", "RULESET_EXPANSION_1": "迭起兴衰"}


class CfgError(ValueError):
    """Chinese message for the user."""


def key(name):
    return zlib.crc32(name.encode("utf-8")) ^ 0xFFFFFFFF


BAD = "这个文件读不懂：不是文明6保存的游戏配置，或者文件不完整"
K_MAP, K_GAME = 0x7DD11279, 0x871D5B63          # the map's and the game's dictionary in group C
K_MODS = key("ENABLED_MODS")
K_MOD_ID, K_MOD_TITLE, K_MOD_WORKSHOP = 0x04C45F54, 0x3034E172, 0x6DB0F592


class _Reader:
    def __init__(self, data):
        self.d, self.p, self.left = data, 0, MAX_ENTRIES

    def u32(self):
        if self.p + 4 > len(self.d):
            raise CfgError(BAD)
        v = struct.unpack_from("<I", self.d, self.p)[0]
        self.p += 4
        return v

    def take(self, n):
        if n > len(self.d) - self.p:
            raise CfgError(BAD)
        b = self.d[self.p:self.p + n]
        self.p += n
        return b

    def group(self, array=False, depth=0):
        n = self.u32()
        # an entry takes at least 12 bytes: a larger count cannot fit in the file
        if depth > MAX_DEPTH or n > self.left or n * 12 > len(self.d) - self.p:
            raise CfgError(BAD)
        self.left -= n
        out = [] if array else {}
        for _ in range(n):
            k = None if array else self.u32()
            kind, flags, stride = self.u32(), self.u32(), self.u32()
            if flags == 0x05000000:
                v = self.group(False, depth + 1)
            elif flags == 0x11000000:
                v = self.group(True, depth + 1)
            elif flags == 0x80000000:
                v = struct.unpack("<Q", self.take(8))[0]
            elif flags >> 24 == 0x21:
                v = self.text(kind, self.take((flags & 0xFFFFFF) * stride))
            elif flags in (0, 0x20000000):
                v = self.u32()
                if kind == 5:
                    v = None
            else:
                raise CfgError(BAD)
            if array:
                out.append(v)
            else:
                out[k] = v
        return out

    @staticmethod
    def text(kind, raw):
        if kind == 5:
            return raw.split(b"\0", 1)[0].decode("utf-8", "replace")
        if kind == 6:
            return raw[:len(raw) & ~1].decode("utf-16-le", "replace").split("\0", 1)[0]
        return None


def parse(data):
    """bytes -> the configuration dictionary (group C) with hashed keys. CfgError when it is not one."""
    if len(data) > MAX_FILE:
        raise CfgError("文件太大（超过 %d MB），不像是游戏配置" % (MAX_FILE >> 20))
    if data[:8] != b"CIV6\x01\0\0\0":
        raise CfgError(BAD)
    r = _Reader(data)
    r.p = 8
    r.group()
    if (r.u32(), r.u32()) != (16, 1):
        raise CfgError(BAD)
    r.group()
    if r.u32() != 1:
        raise CfgError(BAD)
    c = r.group()
    if not isinstance(c.get(K_MAP), dict) or not isinstance(c.get(K_GAME), dict):
        raise CfgError(BAD)
    return c


# ------------------------------------------------------------------ what the file says
def _clean(s):
    return re.sub(r"\s+", " ", re.sub(r"\[[A-Za-z_]+(:[^\]]*)?\]", "", s or "")).strip()


def loc_text(bundle):
    """Text of the game's {"TAG": [{"locale", "text"}]} (or {"plain text": []}); '' when unreadable."""
    if not isinstance(bundle, str):
        return ""
    try:
        j = json.loads(bundle)
        tag, rows = next(iter(j.items()))
        t = {r["locale"]: r["text"] for r in rows}
        s = t.get("zh_Hans_CN") or t.get("en_US") or next(iter(t.values()), "") or tag
    except (ValueError, TypeError, KeyError, AttributeError, StopIteration, RecursionError):
        return ""
    return _clean(s)[:80] if isinstance(s, str) else ""


def _int(v):
    """u32 -> signed; None for anything that is not a number."""
    if not isinstance(v, int):
        return None
    v &= 0xFFFFFFFF
    return v - (1 << 32) if v >> 31 else v


def _names(v):
    """A name list: the game writes it as a dictionary with the keys 1, 2, ... (seen in EXCLUDE_CITY_STATES); an array
    is accepted too."""
    if isinstance(v, dict):
        v = [v[k] for k in sorted(v)]
    return [x for x in v if isinstance(x, str)] if isinstance(v, list) else []


POOLS = playersetup.POOLS
POOL_ID = {key("LEADER_RANDOM_POOL_%d" % (k + 1)): n for k, n in enumerate(POOLS)}     # LeaderRandomPoolTypes: name hashes


def _leader(p):
    """Leader type, None = random, one of POOLS = drawn from that leader pool (the game then writes no name but the
    pool's id, which is the hash of its name)."""
    v = p.get(key("LEADER_TYPE_NAME"))
    if not isinstance(v, str) or v in ("", "RANDOM"):
        i = p.get(key("LEADER_RANDOM_POOL_ID"))
        return POOL_ID.get(i & 0xFFFFFFFF) if isinstance(i, int) else None
    return v


def extract(c):
    """Configuration dictionary -> plain facts (no knowledge of this machine)."""
    m, g = c[K_MAP], c[K_GAME]
    slots = []
    for p in c.values():
        if not isinstance(p, dict):
            continue
        i, st = p.get(key("PLAYER_ID")), p.get(key("SLOT_STATUS"))
        level = p.get(key("CIVILIZATION_LEVEL_TYPE_NAME"))
        if isinstance(i, int) and 0 <= i < 64 and level in (None, "CIVILIZATION_LEVEL_FULL_CIV"):
            slots.append({"id": i, "status": st, "leader": _leader(p)})
    slots.sort(key=lambda s: s["id"])
    # slot status: 0 open, 1 computer, 2 closed, 3 taken by a player; a hand-saved single-player file has 1 for the
    # player as well, who is always player 0
    majors = [s for s in slots if s["status"] in (1, 3)]
    script = m.get(key("MAP_SCRIPT"))
    mods = []
    for e in g.get(K_MODS) if isinstance(g.get(K_MODS), list) else []:
        if isinstance(e, dict) and isinstance(e.get(K_MOD_ID), str):
            w = e.get(K_MOD_WORKSHOP)
            mods.append({"id": e[K_MOD_ID].strip("{}").lower(), "name": loc_text(e.get(K_MOD_TITLE)),
                         "workshop": w if isinstance(w, str) and re.fullmatch(r"[1-9]\d{0,19}", w, re.A) else ""})
    ruleset = g.get(key("RULESET"))
    return {"script": os.path.basename(script.replace("\\", "/"))[:120] if isinstance(script, str) else "",
            "map_name": loc_text(m.get(key("MAP_NAME"))),
            "size": m.get(key("MAP_SIZE")), "map_raw": m, "ruleset": ruleset if isinstance(ruleset, str) else "",
            "ruleset_name": loc_text(g.get(key("RULESET_NAME"))),
            "city_states": _int(g.get(key("CITY_STATE_COUNT"))),
            "majors": len(majors), "open": sum(s["status"] == 0 for s in slots),
            "humans": sum(s["status"] == 3 for s in slots),
            "leader": next((s["leader"] for s in majors if s["id"] == 0), None),
            # by position among the civilizations, like the slots of setup/resolve_players.py; closed slots do not count
            "ai_leaders": [s["leader"] for s in majors if s["id"] != 0],
            "pools": [_names(g.get(key("LEADER_POOL_%d" % k))) for k in (1, 2)],       # leaders taken out of each
            "game_seed": _int(g.get(key("GAME_SYNC_RANDOM_SEED"))), "map_seed": _int(m.get(key("RANDOM_SEED"))),
            "modes": [x["key"] for x in gamemodes.MODES if g.get(key(x["config_id"])) == 1],
            "no_huts": g.get(key("GAME_NO_GOODY_HUTS")) == 1,
            "no_city_states": _names(g.get(key("EXCLUDE_CITY_STATES"))),
            "no_wonders": _names(g.get(key("EXCLUDE_NATURAL_WONDERS"))), "mods": mods}


def read(data):
    return extract(parse(data))


# ------------------------------------------------------------------ the files
def saves_dir(mods_dir):
    """The Saves folder next to the Mods folder; '' when absent."""
    d = os.path.join(os.path.dirname(os.path.normpath(mods_dir)), "Saves") if mods_dir else ""
    return d if d and os.path.isdir(d) else ""


def _inside(path, root):
    a, b = os.path.normcase(os.path.realpath(path)), os.path.normcase(os.path.realpath(root))
    return a.startswith(b.rstrip("\\/") + os.sep)


def _files(root):
    """{id: (path, stat)}: id = path relative to the Saves folder with "/". Links leading out of it are skipped."""
    out = {}
    for sub, _zh in FOLDERS if root else ():
        for d, dirs, names in os.walk(os.path.join(root, sub)):
            rel = os.path.relpath(d, root)
            dirs[:] = [x for x in dirs if rel.count(os.sep) < 6 and _inside(os.path.join(d, x), root)]
            for n in names:
                p = os.path.join(d, n)
                if not n.lower().endswith(EXT) or not _inside(p, root):
                    continue
                try:
                    st = os.stat(p)
                except OSError:
                    continue
                if stat.S_ISREG(st.st_mode):
                    out[os.path.join(rel, n).replace("\\", "/")] = (p, st)
    return out


def _load(path):
    try:
        with open(path, "rb") as f:
            return f.read(MAX_FILE + 1)
    except OSError as e:
        raise CfgError("读不了这个文件：%s" % (e.strerror or e))


_CACHE = {}                             # path -> (mtime, size, facts | CfgError)


def _facts(path, st):
    k = (st.st_mtime_ns, st.st_size)
    c = _CACHE.get(path)
    if c is None or c[0] != k:
        try:
            v = read(_load(path))
        except CfgError as e:
            v = e
        if len(_CACHE) > 2 * MAX_LIST:
            _CACHE.clear()
        c = _CACHE[path] = (k, v)
    if isinstance(c[1], CfgError):
        raise c[1]
    return c[1]


def list_configs(root, meta):
    """Newest first: [{"id", "name", "folder", "auto", "time", "map", "size", "error"}], number left out."""
    files = sorted(_files(root).items(), key=lambda kv: -kv[1][1].st_mtime)
    folder = dict(FOLDERS)
    out = []
    for fid, (path, st) in files[:MAX_LIST]:
        parts = fid.split("/")
        e = {"id": fid, "name": parts[-1][:-len(EXT)], "folder": folder[parts[0]], "auto": "auto" in parts[1:-1],
             "time": time.strftime("%Y-%m-%d %H:%M", time.localtime(st.st_mtime)), "map": "", "size": "", "error": ""}
        try:
            x = _facts(path, st)
            s, z = find_script(x, meta), find_size(x, meta)
            e["map"], e["size"] = map_label(x, s), z["zh"] if z else ""
        except CfgError as err:
            e["error"] = str(err)
        out.append(e)
    return out, max(0, len(files) - MAX_LIST)


def read_listed(root, fid):
    """Facts of a listed file. The id is only looked up among the files found, never joined to a path."""
    hit = _files(root).get(fid) if isinstance(fid, str) else None
    if hit is None:
        raise CfgError("没有找到这份配置，请刷新列表")
    return _facts(*hit)


# ------------------------------------------------------------------ facts -> this tool's request
def find_script(x, meta):
    f = x["script"].lower()
    return next((s for s in meta["scripts"] if s["file"].lower() == f), None) if f else None


def find_size(x, meta):
    return next((s for s in meta["sizes"] if key(s["type"]) == x["size"]), None)


def map_label(x, script):
    return script["zh"] if script else x["map_name"] or x["script"] or "未知地图"


def _some(names, n=6):
    return "、".join(names[:n]) + (" 等 %d 个" % len(names) if len(names) > n else "")


def to_request(x, meta, data_note=""):
    """-> {"request": only the parts carried over, "seeds": {"game", "map"} | None, "summary": [text], "left": [text],
    "lost_leaders": number of chosen leaders the game data in use does not have}. data_note: how that data differs from
    the enabled mods (server.data_note), shown when a leader is lost."""
    req, left, got, lost = {}, [], [], []
    hid = meta["profile"] == "hid"
    if x["ruleset"] != RULESET:
        left.append("规则是“%s”，刷图器只按“风云变幻”生成"
                    % (RULESET_ZH.get(x["ruleset"]) or x["ruleset_name"] or x["ruleset"] or "未知"))
    s = find_script(x, meta)
    if s:
        req["script"] = s["script"]
        got.append(s["zh"])
        opts = {}
        for o in s.get("options") or []:
            v = _int(x["map_raw"].get(key(o["id"])))
            if v is None or v == o["default"]:
                continue
            if any(w["value"] == v for w in o["values"]):
                opts[o["id"]] = v
            else:
                left.append("高级设置“%s”的值刷图器不认识，用默认值" % o["zh"])
        req["map_options"] = opts
    else:
        un = next((u for u in meta["scripts_unsupported"] if u["file"].lower() == x["script"].lower()), None)
        if x["script"].lower().endswith(".civ6map"):
            why = "是固定地图，没有随机生成的过程"
        elif un:
            why = "刷图器不支持：%s" % un["reason"]
        else:
            why = "不在当前%s模式的地图列表里" % meta["profile_zh"]
        left.append("地图“%s”%s。地图脚本和高级设置保持页面上原来的选择" % (map_label(x, None), why))
    z = find_size(x, meta)
    if z:
        req["size"] = z["type"]
        got.append(z["zh"])
    else:
        left.append("地图尺寸不是游戏自带的六种，保持页面上原来的选择")
    if 2 <= x["majors"] <= 24:
        req["majors"] = x["majors"]
        got.append("%d 个文明" % x["majors"])
    else:
        left.append("文明数（%d）超出刷图器的范围 2–24" % x["majors"])
    if x["open"]:
        left.append("有 %d 个空位没有人，没算进文明数" % x["open"])
    if x["city_states"] is not None and 0 <= x["city_states"] <= 40:
        req["city_states"] = x["city_states"]
        got.append("%d 个城邦" % x["city_states"])
    else:
        left.append("城邦数没有读到，保持页面上原来的数字")
    lead = x["leader"]
    known = next((e for e in meta["leaders"] if e["leader"] == lead), None) if lead else None
    req["human"] = lead if known or lead in POOLS else ""
    if lead in POOLS:
        got.append("你的领袖从“%s”里随机" % playersetup.POOL_ZH[lead])
    elif known:
        got.append("领袖 %s" % known["leader_zh"])
    elif lead:
        lost.append("你的领袖 %s" % lead[:60])
    else:
        got.append("领袖随机")
    if req.get("map_options"):
        got.append("%d 项高级设置" % len(req["map_options"]))
    if x["humans"] > 1:
        left.append("有 %d 名真人玩家，刷图器只按 1 号位一名玩家生成" % x["humans"])
    names = {e["leader"]: e for e in meta["leaders"]}
    ai = []
    for k, l in enumerate(x["ai_leaders"] if "majors" in req else [], 2):
        if l in POOLS:
            ai += [l]
            continue
        if l and l not in names:
            lost.append("%d 号位的 %s" % (k, l[:60]))
        elif l:
            # only possible when the config allows duplicates; this tool does not
            if playersetup.conflicts(req["human"], ai + [l], {n: (e["leader_group"], e["civ_group"]) for n, e in names.items()}):
                left.append("%d 号位的领袖 %s 和前面的领袖或文明重复，改成随机" % (k, names[l]["leader_zh"]))
            else:
                ai += [l]
                continue
        ai.append("")
    if lost:
        left.insert(0, "%s：不在刷图器正在用的游戏数据里，暂时改成随机，刷出来的图会和这份配置开出来的不同。%s"
                       "请用这份配置的模组开一局（到第一回合即可），在“设置 → 环境检测”点“重新检测”，再导入一次" % ("、".join(lost), data_note))
    req["ai_leaders"] = playersetup.clean_ai_leaders(ai)
    if req["ai_leaders"]:
        n = playersetup.n_fixed("", ai)
        if n:
            got.append("其他文明的领袖 %d 个" % n)
    try:
        req["leader_pools"] = playersetup.clean_pools(x["pools"], req["human"], req["ai_leaders"])
    except playersetup.SetupError:
        req["leader_pools"] = playersetup.clean_pools([], req["human"], req["ai_leaders"])
        left.append("随机领袖池的内容读不懂，按全部领袖生成")
    for p, out in zip(POOLS, req["leader_pools"]):
        if p in [req["human"]] + req["ai_leaders"]:
            got.append("%s（%d 位领袖，用于 %d 个位置）" % (playersetup.POOL_ZH[p], len(set(names) - set(out)),
                                                 ([req["human"]] + req["ai_leaders"]).count(p)))
    on = [m for m in gamemodes.MODES if m["key"] in x["modes"] and m["affects_map"]]
    if hid:
        if on:
            left.append("%s：和而不同模式不支持" % "、".join(m["zh"] for m in on))
    else:
        offered = {m["key"]: m for m in meta["game_modes"]["offered"]}
        req["game_modes"] = [m["key"] for m in on if offered.get(m["key"], {}).get("available")]
        got += [m["zh"] for m in on if m["key"] in req["game_modes"]]
        left += ["%s：%s" % (m["zh"], offered.get(m["key"], {}).get("problem") or "这台电脑上不能用")
                 for m in on if m["key"] not in req["game_modes"]]
    known_cs = {c["civ"] for c in meta["city_states"]}
    req["exclude_city_states"] = sorted({c for c in x["no_city_states"] if c in known_cs})
    if req["exclude_city_states"]:
        got.append("排除 %d 个城邦" % len(req["exclude_city_states"]))
    gone = [c[:60] for c in x["no_city_states"] if c not in known_cs]
    if gone:
        left.append("排除的城邦里有 %d 个不在当前的游戏数据里（%s）" % (len(gone), _some(gone)))
    if x["no_wonders"]:
        left.append("排除的自然奇观（%d 个）：刷图器按全部自然奇观生成" % len(x["no_wonders"]))
    if x["no_huts"]:
        left.append("关闭了部落村庄：刷图器按有村庄生成")
    g, m = x["game_seed"], x["map_seed"]
    return {"request": req, "seeds": None if g is None or m is None else {"game": g, "map": m},
            "summary": got, "left": left, "lost_leaders": len(lost)}


MAP_NAME_RX = re.compile(r"\bmaps?\b|\bterrain\b|地图|地形", re.I)
NOT_MAP_RX = re.compile(r"tack|\bpins?\b|search|mini|label|option|钉|标记|搜索|小地图|选项", re.I)


def _has_maps(d):
    try:
        return any(n.lower().endswith((".lua", ".civ6map")) for n in os.listdir(os.path.join(d, "Maps")))
    except OSError:
        return False


def compare_mods(x, enabled, registry, hid_guid, workshop_dir, dlc=()):
    """Mods of the file against those enabled now. enabled: detect.enabled_mods(); registry: env info map_mods;
    dlc: ids of the game's own packs, not compared (files list them, mod groups do not).
    -> [text]: the mods that matter for the map by name, the rest as a number. [] = nothing to say."""
    if not enabled or not x["mods"]:
        return []
    then = {m["id"]: m for m in x["mods"]}
    now = {m["id"].lower(): m for m in enabled["mods"]}
    named = {(r.get("guid") or "").lower(): r["name"] for r in registry or []}
    named[hid_guid.lower()] = "和而不同"

    def label(i, m, folder):
        """name when the mod matters for the map, else ''"""
        n = m.get("name") or ""
        if i in named:
            return named[i]
        if folder and os.path.isdir(folder):
            hit = _has_maps(folder)
        else:                           # not on this machine: only the title is left to go by
            hit = bool(MAP_NAME_RX.search(n)) and not NOT_MAP_RX.search(n)
        return (n if n and not n.startswith("LOC_") else m.get("workshop") or i) if hit else ""

    only_then = [label(i, m, os.path.join(workshop_dir, m["workshop"]) if workshop_dir and m["workshop"] else "")
                 for i, m in then.items() if i not in now and i not in dlc]
    only_now = [label(i, m, os.path.dirname(m["path"]) if m.get("path") else "")
                for i, m in now.items() if i not in then]
    out = []
    a, b = sorted(filter(None, only_then)), sorted(filter(None, only_now))
    if a:
        out.append("配置里启用、现在没有启用：%s" % _some(a))
    if b:
        out.append("现在启用、配置里没有：%s" % _some(b))
    if (hid_guid.lower() in then) != (hid_guid.lower() in now):
        out.append("和而不同启用与否决定用哪套地图和数据，要刷那份配置的图，请先把模组换成一样的")
    rest = len(only_then) + len(only_now) - len(a) - len(b)
    if rest:
        out.append("%s %d 个模组不同，看起来不影响地图" % ("另有" if out else "有", rest))
    return out
