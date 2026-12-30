"""Player settings of a batch besides the own leader and the counts: excluded city states and leaders fixed for the
other civilizations. Standard library only; used by roll.py, the app and the report.

  exclude_city_states  [CIVILIZATION_X, ...]  EXCLUDE_CITY_STATES of the game's setup screen; the order means nothing: sorted
  ai_leaders           [leader of slot 1, slot 2, ...]  "" = random; trailing "" dropped, so [] = all random
  leader_pools         [[LEADER_X, ...], [...]]  the leaders taken OUT of 随机领袖池 1 and 2, as the game stores them (LEADER_POOL_1 / 2);
                       [] when no slot uses a pool. A slot uses a pool when its leader (own or other) is RANDOM_POOL1 / RANDOM_POOL2.
Slot k (0 = the player) is called "k+1 号位" everywhere. Both empty = the settings of every version up to 0.5.0: keys,
rows and codes then carry nothing about them.
"""
import re

RX_CIV = re.compile(r"CIVILIZATION_[A-Za-z0-9_]{1,80}")
RX_LEADER = re.compile(r"LEADER_[A-Za-z0-9_]{1,80}")
POOLS = ("RANDOM_POOL1", "RANDOM_POOL2")     # leader values of the game's setup screen
POOL_ZH = {"RANDOM_POOL1": "领袖池 1", "RANDOM_POOL2": "领袖池 2"}
MAX_EXCLUDED = 300
MAX_AI = 23                     # 24 civilizations at most


class SetupError(ValueError):
    """Chinese message."""


def clean_excluded(v):
    """List (or comma text) -> sorted list without duplicates. Shape only."""
    if isinstance(v, str):
        v = [x.strip() for x in v.split(",") if x.strip()]
    v = v or []
    if not isinstance(v, (list, tuple)) or len(v) > MAX_EXCLUDED or \
            any(not isinstance(x, str) or not RX_CIV.fullmatch(x) for x in v):
        raise SetupError("排除的城邦格式错误")
    return sorted(set(v))


def clean_ai_leaders(v):
    """List (or comma text) by slot, starting with slot 1; None / "" / RANDOM = random. Shape only."""
    if isinstance(v, str):
        v = [x.strip() for x in v.split(",")]
    v = v or []
    if not isinstance(v, (list, tuple)):
        raise SetupError("其他文明的领袖格式错误")
    out = ["" if x in (None, "", "RANDOM") else x for x in v]
    while out and not out[-1]:
        out.pop()
    if len(out) > MAX_AI or any(x and (not isinstance(x, str) or not (x in POOLS or RX_LEADER.fullmatch(x))) for x in out):
        raise SetupError("其他文明的领袖格式错误")
    return out


def pool_used(human, ai_leaders):
    """(pool 1 used, pool 2 used)"""
    a = [human] + list(ai_leaders or [])
    return tuple(p in a for p in POOLS)


def clean_pools(v, human, ai_leaders):
    """List of two lists (or "A,B|C" text) of the leaders taken out -> the same, sorted, without duplicates, an unused
    pool emptied; [] when no slot uses a pool. Shape only: a name this machine's data lacks changes nothing."""
    if isinstance(v, str):
        v = [[x.strip() for x in t.split(",") if x.strip()] for t in v.split("|")]
    v = list(v) if isinstance(v, (list, tuple)) else [] if v is None else [None]
    v += [[]] * (2 - len(v))
    if len(v) != 2 or any(not isinstance(t, (list, tuple)) or len(t) > MAX_EXCLUDED or
                          any(not isinstance(x, str) or not RX_LEADER.fullmatch(x) for x in t) for t in v):
        raise SetupError("随机领袖池格式错误")
    used = pool_used(human, ai_leaders)
    return [sorted(set(t)) if u else [] for t, u in zip(v, used)] if any(used) else []


def _slot(l, pools):
    if l in POOLS:
        return {"leader": None, "pool_excluded": list(pools[POOLS.index(l)]) if pools else []}
    return {"leader": l or None}


def majors(human, ai_leaders, n, pools=()):
    """The `majors` of resolve_players.resolve for n civilizations."""
    out = [{"leader": None} for _ in range(n)]
    out[0] = dict(_slot(human, pools), human=True)
    for k, l in enumerate(ai_leaders or [], 1):
        if l:
            if k >= n:
                raise SetupError("给 %d 号位指定了领袖，但只有 %d 个文明" % (k + 1, n))
            out[k] = _slot(l, pools)
    return out


def n_fixed(human, ai_leaders):
    """Slots whose leader is chosen: they make no random draw. A pool slot draws like a random one."""
    return sum(bool(l) and l not in POOLS for l in [human] + list(ai_leaders or []))


def key_suffix(excluded, ai_leaders, pools=()):
    """Appended to the key of a map; "" when all are empty."""
    return ("|excl=" + ",".join(excluded) if excluded else "") + ("|ai=" + ",".join(ai_leaders) if ai_leaders else "") + \
        ("|pools=" + "|".join(",".join(t) for t in pools) if pools else "")


def conflicts(human, ai_leaders, groups, zh=lambda t: t):
    """Civilizations or leaders used twice, which the setup screen refuses by default (NO_DUPLICATE_LEADERS and
    NO_DUPLICATE_CIVILIZATIONS are on; SetupParameters.lua Parameter_FilterValues). groups: {leader: (leader group,
    civilization group)}, see gamedata.leaders; zh: leader -> name with its civilization. -> [text]"""
    seen_l, seen_c, out = {}, {}, []
    for k, l in enumerate([human or ""] + list(ai_leaders or [])):
        if not l or l in POOLS:
            continue
        lg, cg = groups.get(l) or (l, l)
        who = "%d 号位" % (k + 1) if k else "你"
        if lg in seen_l:
            w, o = seen_l[lg]
            out.append("领袖重复：%s和%s都是%s" % (w, who, zh(l)) if o == l else
                       "领袖重复：%s的%s和%s的%s是同一位领袖" % (w, zh(o), who, zh(l)))
        elif cg in seen_c:
            w, o = seen_c[cg]
            out.append("文明重复：%s的%s和%s的%s" % (w, zh(o), who, zh(l)))
        seen_l.setdefault(lg, (who, l))
        seen_c.setdefault(cg, (who, l))
    return out


def pool_text(removed, leaders, leader_zh=lambda t: t):
    """One pool in words, the shorter way round. leaders: every leader of this machine's data."""
    out = set(removed)
    kept, gone = [l for l in leaders if l not in out], [l for l in leaders if l in out]
    if not gone:
        return "全部领袖"
    if not kept:
        return "没有领袖（游戏会改从全部领袖里抽）"
    names = lambda a: "、".join(leader_zh(l) or l for l in a)  # noqa: E731
    return "只有这 %d 位：%s" % (len(kept), names(kept)) if len(kept) <= len(gone) else \
        "去掉 %d 位：%s" % (len(gone), names(gone))


def describe(excluded, ai_leaders, civ_zh=lambda t: t, leader_zh=lambda t: t, pools=(), human=None, leaders=()):
    """-> [(title, text)] for reports and result pages; [] when all are empty. leaders: needed with pools."""
    out = []
    if excluded:
        out.append(("排除的城邦（%d 个）" % len(excluded), "、".join(sorted(civ_zh(c) or c for c in excluded))))
    if ai_leaders:
        out.append(("其他文明的领袖", "，".join("%d 号位 %s" % (k + 2, POOL_ZH.get(l) or leader_zh(l) or l) for k, l in enumerate(ai_leaders) if l)
                    + "（没列出的位置随机）"))
    if human in POOLS:
        out.append(("你的领袖", "从“%s”里随机" % POOL_ZH[human]))
    for name, removed, used in zip(POOLS, pools or (), pool_used(human, ai_leaders)):
        if used:
            out.append((POOL_ZH[name], pool_text(removed, leaders, leader_zh)))
    return out


def text(*a, **kw):
    return "；".join("%s：%s" % p for p in describe(*a, **kw))


HOW = "开局时必须在游戏里设成一样：排除同样的城邦，领袖放在同样的位置（你是 1 号位，其他文明从上到下是 2 号位、3 号位……），用到的领袖池勾选同样的领袖，否则同一对种子开出来的不是这张图。"
