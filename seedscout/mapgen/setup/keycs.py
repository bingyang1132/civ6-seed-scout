"""Key city states (关键城邦): which city states a game gets, computed fast enough to scan many game seeds.

The app's key city states are guaranteed: every map of a batch contains all of them. Seeds whose city-state draw
lacks any key are dropped BEFORE the map is generated (random seeds: drawn again; seeds the user gave: a skipped row
naming the missing city states).

Fast presence check (exactly the city states of resolve_players.resolve, without the rest of the resolution):
the game RNG is seeded with the game seed; every RANDOM major player then makes exactly two draws (civilization,
then civilization/leader combo; a draw is made even when there is only one choice), the first city-state shuffle
makes one draw per available city state (its result is not used), and the city states of the game are the first
`take` entries of the second shuffle (forward Fisher-Yates: entry i is final after step i, so only `take` steps are
needed). The skipped draws are one affine step s -> a*s + c (mod 2^32) of the linear congruential generator.
take = min(CITY_STATE_COUNT, available city states, free player slots = 62 - majors). selftest / the unit tests
compare it with the full resolve on thousands of seeds.

    python keycs.py --selftest [--db DebugGameplay.sqlite] [--seeds 20000]
"""
import json
import math
import os
import time

A, C, MASK = 1103515245, 12345, 0xFFFFFFFF
FREE_SLOTS = 62           # player ids 0..61 (62 = free cities, 63 = barbarians, both on by default)

# Scan limits (attempts = game seeds checked). A batch stops looking when this many seeds in a row lack a key
# (deterministic: no time limit, so a resumed run finds the same seeds); the app refuses settings whose expected
# attempts per map exceed REFUSE_ATTEMPTS (the cap is then >= 20 x the expected attempts).
CAP_MIN = 200_000
CAP_FACTOR = 50
CAP_MAX = 200_000_000
REFUSE_ATTEMPTS = 10_000_000
SECONDS_PER_ATTEMPT = 7e-6       # measured 6.6 us (selftest prints it); for the time estimate shown in the app
WARN_SECONDS = 5.0               # estimated scan time per map above which the app warns


def _skip(k):
    """(a, c) with LCG^k(s) = a*s + c (mod 2^32)."""
    a, c = 1, 0
    ma, mc = A, C
    while k:
        if k & 1:
            a, c = (a * ma) & MASK, (c * ma + mc) & MASK
        ma, mc = (ma * ma) & MASK, (mc * ma + mc) & MASK
        k >>= 1
    return a, c


def take_count(pool_size, n_majors, city_states):
    return max(0, min(int(city_states), int(pool_size), FREE_SLOTS - int(n_majors)))


class Draw:
    """City states of a game from its seed. pool = Data.city_states minus excluded (definition order)."""

    def __init__(self, pool, n_majors, n_random_majors, city_states):
        self.pool = list(pool)
        self.n = len(self.pool)
        self.take = take_count(self.n, n_majors, city_states)
        self.ja, self.jc = _skip(2 * int(n_random_majors) + self.n)

    def minors(self, game_seed):
        """-> list of the game's city-state civs, in the order resolve() lists them."""
        s = (self.ja * (int(game_seed) & MASK) + self.jc) & MASK
        a, n = list(self.pool), self.n
        for i in range(self.take):
            s = (s * A + C) & MASK
            j = (((s >> 16) * ((n - i) & 0xFFFF)) >> 16) + i
            if j != i:
                a[i], a[j] = a[j], a[i]
        return a[:self.take]


def hit_rate(pool_size, take, k):
    """P(all k keys among `take` of `pool_size`) (hypergeometric; the game's shuffle is uniform up to rounding)."""
    if k <= 0:
        return 1.0
    if k > take or take <= 0 or k > pool_size:
        return 0.0
    return math.comb(pool_size - k, take - k) / math.comb(pool_size, take)


def scan_cap(p):
    """Seeds in a row without a hit after which a scan gives up."""
    if p <= 0:
        return CAP_MIN
    return int(min(CAP_MAX, max(CAP_MIN, CAP_FACTOR / p)))


class KeyFilter:
    """keys: civ types that every game must contain. pool_all: Data.city_states (definition order). fixed: number of
    civilizations with a chosen leader, the player's included (True / False = only the player's); each saves two draws."""

    def __init__(self, keys, pool_all, n_majors, fixed, city_states, excluded=()):
        self.keys = list(dict.fromkeys(keys))
        ex = set(excluded or ())
        self.pool_all = list(pool_all)
        self.excluded = ex
        self.pool = [c for c in self.pool_all if c not in ex]
        n_random = int(n_majors) - int(fixed)
        self.draw = Draw(self.pool, n_majors, n_random, city_states)
        self.take = self.draw.take
        self.city_states = int(city_states)
        self.p = hit_rate(len(self.pool), self.take, len(self.keys))
        self.cap = scan_cap(self.p)
        self._kset = set(self.keys)

    def missing(self, game_seed):
        """Keys the game of this seed does NOT get (empty list = all present)."""
        if not self.keys:
            return []
        got = set(self.draw.minors(game_seed))
        return [k for k in self.keys if k not in got]

    def ok(self, game_seed):
        return not self.keys or self._kset.issubset(self.draw.minors(game_seed))

    def expected_attempts(self):
        return math.inf if self.p <= 0 else 1.0 / self.p

    def problems(self, zh=None):
        """Chinese reasons why the keys cannot (or practically cannot) all appear; [] = fine."""
        zh = zh or (lambda t: t)
        out = []
        names = lambda ks: "、".join(zh(k) for k in ks)  # noqa: E731
        unknown = [k for k in self.keys if k not in self.pool_all]
        if unknown:
            out.append("关键城邦不在当前模组组合的城邦里：%s（切换过模组组合？请重新选择）" % names(unknown))
        excl = [k for k in self.keys if k in self.excluded]
        if excl:
            out.append("关键城邦被排除在本局之外：%s" % names(excl))
        if out:
            return out
        if len(self.keys) > self.take:
            if self.take < self.city_states:
                out.append("选了 %d 个关键城邦，但每局最多只有 %d 个城邦（%s）" % (
                    len(self.keys), self.take, "可用的城邦只有这么多" if self.take == len(self.pool) else
                    "文明数加城邦数超过了游戏的玩家位置上限"))
            else:
                out.append("选了 %d 个关键城邦，但每局只有 %d 个城邦：请减少关键城邦或增加城邦数"
                           % (len(self.keys), self.take))
        elif self.expected_attempts() > REFUSE_ATTEMPTS:
            out.append("按现在的设置，平均约 %s 个种子里才有 1 个同时含这 %d 个关键城邦，几乎凑不齐："
                       "请减少关键城邦或增加城邦数" % (fmt_count(self.expected_attempts()), len(self.keys)))
        return out

    def estimate(self):
        """-> {"k", "take", "pool", "p", "attempts", "seconds"} for the app (per map)."""
        e = self.expected_attempts()
        return {"k": len(self.keys), "take": self.take, "pool": len(self.pool), "p": self.p,
                "attempts": None if math.isinf(e) else e,
                "seconds": None if math.isinf(e) else e * SECONDS_PER_ATTEMPT}


def fmt_count(x):
    if x >= 1e8:
        return "%.1f亿" % (x / 1e8)
    if x >= 1e4:
        return "%.1f万" % (x / 1e4)
    return "%d" % round(x)


def scan(draw_seed, kf, need, stats, derive_game=lambda v: v):
    """Yields `need` values drawn by draw_seed() whose game seed (derive_game(value)) contains every key of kf.
    Deterministic for a deterministic draw_seed. Stops early (stats["capped"] = True) after kf.cap values in a row
    without a hit. stats: "checked" (values drawn), "pruned" (values dropped) are updated in place; an optional
    stats["tick"]() is called every 16384 draws (progress)."""
    found = 0
    since = 0
    tick = stats.get("tick")
    while found < need:
        v = draw_seed()
        stats["checked"] = stats.get("checked", 0) + 1
        if tick and not stats["checked"] & 0x3FFF:
            tick()
        if kf.ok(derive_game(v)):
            found += 1
            since = 0
            yield v
        else:
            stats["pruned"] = stats.get("pruned", 0) + 1
            since += 1
            if since >= kf.cap:
                stats["capped"] = True
                return


class ScanLog:
    """Counts of the key city-state check of a run -> <run>/key_scan.json (the app shows them) and the final
    log line (roll.py and the app's built-in engine). Random seeds: "checked" drawn, "pruned" dropped (stats of
    scan()); given seeds: "given" checked, "given_skipped" recorded as skipped."""

    def __init__(self, path, gate, planned):
        self.path, self.gate, self.planned = path, gate, planned
        self.stats = {"checked": 0, "pruned": 0, "tick": self.write}
        self.found = self.given = self.given_skipped = 0
        self._t = 0.0

    def note_pair(self, checked):
        if checked:
            self.found += 1

    def note_given(self, missing):
        self.given += 1
        self.given_skipped += bool(missing)

    def data(self, final=False):
        st = self.stats
        return {"keys": self.gate.keys, "take": self.gate.take, "pool": len(self.gate.pool), "p": self.gate.p,
                "cap": self.gate.cap, "planned": self.planned, "checked": st.get("checked", 0) + self.given,
                "skipped": st.get("pruned", 0) + self.given_skipped, "random_checked": st.get("checked", 0),
                "random_pruned": st.get("pruned", 0), "found": self.found, "given": self.given,
                "given_skipped": self.given_skipped, "capped": bool(st.get("capped")), "final": final,
                "time": time.strftime("%Y-%m-%d %H:%M:%S")}

    def write(self, final=False):
        now = time.time()
        if not final and now - self._t < 0.5:
            return
        self._t = now
        try:
            with open(self.path + ".tmp", "w", encoding="utf-8") as f:
                json.dump(self.data(final), f, ensure_ascii=False)
            os.replace(self.path + ".tmp", self.path)
        except OSError:
            pass

    def summary(self):
        d = self.data(True)
        t = "为凑齐关键城邦检查了 %d 个种子，跳过 %d 个" % (d["checked"], d["skipped"])
        if d["capped"]:
            t += "；连续 %d 个随机种子都缺关键城邦，已停止寻找，只凑到 %d 个种子" % (d["cap"], d["found"])
            if d["planned"]:
                t += "（要 %d 个）" % d["planned"]
        return t


# ============================================================================================== selftest
def selftest(db=None, seeds=20000, verbose=True):
    """Fast minors == resolve_players.resolve minors on `seeds` seeds per configuration (real gameplay DB)."""
    import random
    import sys
    here = os.path.dirname(os.path.abspath(__file__))
    sys.path.insert(0, here)
    import resolve_players as RP
    data = RP.Data(db or RP.default_gameplay_db())
    lv = [l for _c, l in data.all_majors]        # LEADER_VALUES do not change the number of draws
    rnd = random.Random(1)
    human = data.all_majors[0][1]
    configs = [(12, None, 24, 0), (12, human, 24, 0), (8, None, 16, 0), (6, human, 12, 0), (2, None, 4, 0),
               (24, None, 40, 0), (10, human, 0, 0), (4, None, 99, 0), (12, human, 24, 4), (8, None, 16, 7)]
    bad = 0
    for nmaj, hum, ncs, nai in configs:
        excl = rnd.sample(data.city_states, 3) if nmaj == 8 else []
        majors = [{"leader": None} for _ in range(nmaj)]
        majors[0] = {"leader": hum, "human": True}
        civs = {}
        for c, l in data.all_majors[1:]:
            civs.setdefault(c, l)
        civs.pop(data.all_majors[0][0], None)
        for k, l in zip(rnd.sample(range(1, nmaj), nai), rnd.sample(list(civs.values()), nai)):
            majors[k] = {"leader": l}
        kf = KeyFilter([], data.city_states, nmaj, (hum is not None) + nai, ncs, excluded=excl)
        n_ok = 0
        for _ in range(seeds):
            g = rnd.getrandbits(32)
            try:
                full = [m["civ"] for m in RP.resolve(g, majors, ncs, data, lv, excluded=excl)["minors"]]
            except NotImplementedError:
                continue
            fast = kf.draw.minors(g)
            if fast != full:
                bad += 1
                if verbose and bad < 5:
                    print("MISMATCH", nmaj, hum, ncs, g, fast, full)
            else:
                n_ok += 1
        if verbose:
            print("majors %d human %s other fixed leaders %d city states %d excluded %d: %d seeds identical" % (
                nmaj, hum or "RANDOM", nai, ncs, len(excl), n_ok))
    kf = KeyFilter(data.city_states[:3], data.city_states, 12, False, 24)
    t = time.perf_counter()
    n = 50000
    for g in range(n):
        kf.ok(g)
    dt = (time.perf_counter() - t) / n
    if verbose:
        print("fast check: %.1f us per seed (Huge-like, 24 of %d)" % (dt * 1e6, len(data.city_states)))
        print("SELFTEST", "OK" if bad == 0 else "FAILED (%d)" % bad)
    return bad == 0


if __name__ == "__main__":
    import argparse
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--selftest", action="store_true")
    ap.add_argument("--db", default=None)
    ap.add_argument("--seeds", type=int, default=20000)
    a = ap.parse_args()
    if a.selftest:
        raise SystemExit(0 if selftest(a.db, a.seeds) else 1)
    ap.print_help()
