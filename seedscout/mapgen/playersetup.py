"""Player settings of a batch besides the own leader and the counts: excluded city states and leaders fixed for the
other civilizations. Standard library only; used by roll.py, the app and the report.

  exclude_city_states  [CIVILIZATION_X, ...]  EXCLUDE_CITY_STATES of the game's setup screen; the order means nothing: sorted
  ai_leaders           [leader of slot 1, slot 2, ...]  "" = random; trailing "" dropped, so [] = all random
Slot k (0 = the player) is called "k+1 号位" everywhere. Both empty = the settings of every version up to 0.5.0: keys,
rows and codes then carry nothing about them.
"""
import re

RX_CIV = re.compile(r"CIVILIZATION_[A-Za-z0-9_]{1,80}")
RX_LEADER = re.compile(r"LEADER_[A-Za-z0-9_]{1,80}")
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
    if len(out) > MAX_AI or any(x and (not isinstance(x, str) or not RX_LEADER.fullmatch(x)) for x in out):
        raise SetupError("其他文明的领袖格式错误")
    return out


def majors(human, ai_leaders, n):
    """The `majors` of resolve_players.resolve for n civilizations."""
    out = [{"leader": None} for _ in range(n)]
    out[0] = {"leader": human or None, "human": True}
    for k, l in enumerate(ai_leaders or [], 1):
        if l:
            if k >= n:
                raise SetupError("给 %d 号位指定了领袖，但只有 %d 个文明" % (k + 1, n))
            out[k] = {"leader": l}
    return out


def n_fixed(human, ai_leaders):
    return bool(human) + sum(bool(l) for l in ai_leaders or [])


def key_suffix(excluded, ai_leaders):
    """Appended to the key of a map; "" when both are empty."""
    return ("|excl=" + ",".join(excluded) if excluded else "") + ("|ai=" + ",".join(ai_leaders) if ai_leaders else "")


def conflicts(human, ai_leaders, groups, zh=lambda t: t):
    """Civilizations or leaders used twice, which the setup screen refuses by default (NO_DUPLICATE_LEADERS and
    NO_DUPLICATE_CIVILIZATIONS are on; SetupParameters.lua Parameter_FilterValues). groups: {leader: (leader group,
    civilization group)}, see gamedata.leaders; zh: leader -> name with its civilization. -> [text]"""
    seen_l, seen_c, out = {}, {}, []
    for k, l in enumerate([human or ""] + list(ai_leaders or [])):
        if not l:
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


def describe(excluded, ai_leaders, civ_zh=lambda t: t, leader_zh=lambda t: t):
    """-> [(title, text)] for reports and result pages; [] when both are empty."""
    out = []
    if excluded:
        out.append(("排除的城邦（%d 个）" % len(excluded), "、".join(sorted(civ_zh(c) or c for c in excluded))))
    if ai_leaders:
        out.append(("其他文明的领袖", "，".join("%d 号位 %s" % (k + 2, leader_zh(l) or l) for k, l in enumerate(ai_leaders) if l)
                    + "（没列出的位置随机）"))
    return out


def text(*a, **kw):
    return "；".join("%s：%s" % p for p in describe(*a, **kw))


HOW = "开局时必须在游戏里设成一样：排除同样的城邦，领袖放在同样的位置（你是 1 号位，其他文明从上到下是 2 号位、3 号位……），否则同一对种子开出来的不是这张图。"
