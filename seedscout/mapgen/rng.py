"""The two random number streams (map RNG and game RNG) with per-draw logging.

The game's generator (verified bit-exact against the game's own code, 288k draws):
    seed = seed*1103515245 + 12345 (mod 2^32); result = ((seed >> 16) * (u16)max) >> 16
The draw always advances the seed, also for max 0 (result 0).

Lua argument conversion of TerrainBuilder.GetRandomNumber: luaL_checkinteger, which in the game's Lua VM truncates
toward zero and gives INT_MIN for values outside int32 (measured on the game's own Lua VM); then the low 16 bits
are used.

Seeding: map RNG seed = u32(MapConfiguration RANDOM_SEED), reseeded right before GenerateMap().
Game RNG seed = u32(GameConfiguration GAME_SYNC_RANDOM_SEED); setup/resolve_players.py replays the draws that
happen before map generation.
"""
A = 1103515245
C = 12345
MASK = 0xFFFFFFFF


def lua_to_int32(x):
    """truncation semantics (Havok luaL_checkinteger and the glue's truncation): trunc toward 0
    out-of-range or NaN -> -2147483648."""
    if x is None:
        return 0
    if isinstance(x, bool):
        x = int(x)
    try:
        if x != x:
            return -2147483648
        v = int(x)          # python int() truncates toward zero
    except (OverflowError, ValueError):
        return -2147483648
    if v < -2147483648 or v > 2147483647:
        return -2147483648
    return v


class LoggedRandom:
    """One CvRandom stream. `trace` is shared between streams so global order is kept."""

    def __init__(self, name, seed, trace, ctx=None):
        self.name = name
        self.seed = seed & MASK
        self.calls = 0
        self.trace = trace
        self.ctx = ctx if ctx is not None else ["<none>"]   # mutable: current native API name

    def get(self, num, label=None):
        num16 = int(num) & 0xFFFF
        self.seed = (self.seed * A + C) & MASK
        self.calls += 1
        r = ((self.seed >> 16) * num16) >> 16
        if isinstance(label, bytes):
            label = label.decode("latin-1")
        self.trace.append((self.name, int(num), num16, label, r, self.seed, self.ctx[-1]))
        return r


class RngSet:
    def __init__(self, map_seed, game_seed, game_predraws=0):
        self.trace = []
        self.ctx = ["<lua>"]
        self.map = LoggedRandom("map", map_seed, self.trace, self.ctx)
        self.game = LoggedRandom("game", game_seed, self.trace, self.ctx)
        # Unknown in reality (agenda draws before mapgen); default 0 = assumption, recorded in meta.
        for _ in range(game_predraws):
            self.game.get(0, "PREDRAW (assumed)")
        del self.trace[:]

    def push(self, name):
        self.ctx.append(name)

    def pop(self):
        self.ctx.pop()

    def dump(self, path):
        with open(path, "w", encoding="utf-8") as f:
            f.write("#seq\tstream\tmax\tmax_u16\tlabel\tresult\tseed_after\tcontext\n")
            for k, (s, m, m16, lab, r, sd, cx) in enumerate(self.trace):
                f.write(f"{k}\t{s}\t{m}\t{m16}\t{lab}\t{r}\t{sd}\t{cx}\n")
