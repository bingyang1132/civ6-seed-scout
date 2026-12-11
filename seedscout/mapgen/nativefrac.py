"""Fractal.* backed by the game's own fractal generator (the user's GameCore DLL, loaded in-process by
native/gamecore_host.py, a sibling directory of mapgen/).

RNG: the game's fractal code draws from the game's random number generator. In THIS process only, that draw is
redirected to a ctypes callback that forwards (max, label) to our Python map-RNG object, so every draw is logged
with its label and the Python LoggedRandom stays the single source of truth for the stream state.
Self-test: `python nativefrac.py` (hooked native == unhooked native arithmetic).

Lua semantics reproduced:
  * numeric args: lua_tonumber + truncation toward zero; an absent argument reads as 0;
  * Create/CreateRifts xexp: nil -> 7, yexp: nil -> 6 (absent -> 0);
  * flag tables: a bit is set when the key's value is NOT nil (false also sets it!):
    FRAC_WRAP_X 1, FRAC_WRAP_Y 2, FRAC_PERCENT 4, FRAC_POLAR 8, FRAC_CENTER_RIFT 16, FRAC_INVERT_HEIGHTS 32;
  * GetHeight: 1 arg -> getHeightFromPercent, 2 args -> getHeight(x, y), else error.
"""
import ctypes
import os
import struct
import sys

NATIVE_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "native")
sys.path.insert(0, NATIVE_DIR)
import gamecore_host as gch  # noqa: E402

FLAG_BITS = {"FRAC_WRAP_X": 1, "FRAC_WRAP_Y": 2, "FRAC_PERCENT": 4, "FRAC_POLAR": 8,
             "FRAC_CENTER_RIFT": 16, "FRAC_INVERT_HEIGHTS": 32}

_GET_T = ctypes.CFUNCTYPE(ctypes.c_uint16, ctypes.c_void_p, ctypes.c_uint16, ctypes.c_void_p)


def flags_from_table(t):
    if not isinstance(t, dict):
        return 0
    f = 0
    for k, b in FLAG_BITS.items():
        if k in t and t[k] is not None:
            f |= b
    return f


class NativeFractalHost:
    def __init__(self):
        self.gc = gch.GameCore()
        self.rng = None          # LoggedRandom to forward to
        self.native_draws = 0
        self._install_hook()
        self.dummy_rand = self.gc.new_random(0, native_init=False)

    def _install_hook(self):
        def cb(this, num, label):
            lab = ctypes.string_at(label) if label else None
            self.native_draws += 1
            return self.rng.get(num, lab)
        self._cb = _GET_T(cb)
        addr = ctypes.cast(self._cb, ctypes.c_void_p).value
        target = self.gc.base + gch.OFF_RANDOM_GET
        self.orig_bytes = ctypes.string_at(target, 12)
        gch._write_mem(target, b"\x48\xB8" + struct.pack("<Q", addr) + b"\xFF\xE0")

    def create(self, rng, w, h, grain, flags, rifts=None, xexp=7, yexp=6):
        self.rng = rng
        f = self.gc.new_fractal()
        f.init(w, h, grain, self.dummy_rand, flags, rifts, xexp, yexp)
        return f

    def build_ridges(self, rng, frac, num, flags, br, bf):
        self.rng = rng
        frac.build_ridges(self.dummy_rand, num, flags, br, bf)


def _selftest():
    """hooked native vs pure-Python fractal.py (bit-exact port)."""
    import numpy as np
    sys.path.insert(0, NATIVE_DIR)
    try:
        import fractal as pyfrac
        import civrng
    except ImportError:
        print("SELFTEST skipped: the pure-Python reference fractal is not part of this tree")
        return
    from rng import LoggedRandom
    host = NativeFractalHost()
    ok = True
    for (w, h, grain, flags, xe, ye, seeds, rflags) in [(84, 54, 3, 9, 6, 5, 4, 0), (106, 66, 3, 1, -1, -1, 6, 1),
                                                        (84, 54, 2, 8, 6, 5, 4, 0)]:
        for seed in (1, 123456789):
            tr = []
            r = LoggedRandom("map", seed, tr)
            rifts = host.create(r, w, h, 1, 0, None, xe, ye)
            f = host.create(r, w, h, grain, flags, rifts, xe, ye)
            host.build_ridges(r, f, seeds, rflags, 1, 2)
            pr = civrng.CivRandom(seed)
            prf = pyfrac.Fractal(); prf.init(w, h, 1, pr, 0, None, xe, ye)
            pf = pyfrac.Fractal(); pf.init(w, h, grain, pr, flags, prf, xe, ye)
            pf.build_ridges(pr, seeds, rflags, 1, 2)
            a = f.height_map()
            b = np.array(pf.height_map())
            same = a.shape == b.shape and (a == b).all() and r.seed == pr.seed and r.calls == pr.calls
            ok &= bool(same)
            print(f"{w}x{h} grain{grain} flags{flags} exp{xe}/{ye} seeds{seeds} rflags{rflags} seed{seed}: "
                  f"draws={r.calls} same={same} labels={sorted(set(t[3] for t in tr))}")
    print("SELFTEST", "PASS" if ok else "FAIL")


if __name__ == "__main__":
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    _selftest()
