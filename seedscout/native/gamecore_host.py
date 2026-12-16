"""Load Civ VI's GameCore DLL (the user's own copy) into this Python (x64) process and call its random
number generator and fractal generator directly, without the game.

Everything is in-memory only; nothing on disk is modified. The entry points are fixed offsets of the supported
game build (Steam 1.0.12.74); a build check (a hash over a few bytes at those offsets) refuses any other build.

What has to be provided to make the DLL usable outside the game:
  1. GameCore looks up a few "EXP_*" helper functions exported by the game EXE. They are supplied by temporarily
     hooking kernel32!GetProcAddress while LoadLibrary runs (and afterwards through GameCore's own import slot).
  2. The random number generator writes a log through a global log manager when one is set; a fake log manager
     that returns no logger is installed, so nothing is logged.
"""
import ctypes
import os
import struct
import sys
from ctypes import wintypes as wt

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))


def _env():
    """mapgen/env.py resolves the game dir (native/ and mapgen/ are siblings)."""
    try:
        import env
    except ImportError:
        sys.path.insert(0, os.path.join(os.path.dirname(HERE), "mapgen"))
        import env
    return env.current()


def __getattr__(name):            # old module constants, now resolved at use time
    if name == "GAME":
        return _env().require("game_dir")
    if name == "DEPDIR":
        return _env().bin_dir()
    if name == "DLL":
        return _env().gamecore_dll()
    if name == "DLLDIR":
        return os.path.dirname(_env().gamecore_dll())
    raise AttributeError(name)


class BuildMismatch(RuntimeError):
    pass


class SystemFunctionModified(RuntimeError):
    """kernel32!GetProcAddress does not start with the expected bytes: something (usually security software)
    has already hooked it, so it cannot be redirected safely."""


def _stage(msg):
    """Stage marker on stderr: when a worker is killed while loading, its stderr tail shows where it stopped."""
    try:
        sys.stderr.write("[gamecore] %s\n" % msg)
        sys.stderr.flush()
    except (OSError, ValueError, AttributeError):
        pass

# ---- entry points: offsets from the DLL image base (supported game build only) ----------
OFF_RANDOM_GET = 0x5FA070        # random number draw (this, max, label)
OFF_RANDOM_CTOR = 0x5F9F10       # random generator constructor
OFF_RANDOM_INIT = 0x5FA150       # random generator init(seed)
OFF_LOGMGR_GLOBAL = 0xB8AA90     # log manager pointer
OFF_MAPRAND_GLOBAL = 0xB8F460    # the map random generator used by Fractal.Create
OFF_FRAC_CTOR = 0x5E3680         # fractal constructor
OFF_FRAC_INIT = 0x5E3A50         # fracInit(this, xs, ys, grain, rand, flags, rifts, xexp, yexp)
OFF_FRAC_INIT_HINTED = 0x5E3AB0  # fracInitHinted(this,xs,ys,grain,rand,byte* hints,int hintsLen,flags,rifts,xexp,yexp)
OFF_FRAC_GETHEIGHT = 0x5E37B0    # int getHeight(this,x,y)
OFF_FRAC_HEIGHT_PCT = 0x5E3940   # int getHeightFromPercent(this,pct)
OFF_FRAC_RIDGES = 0x5E45E0       # ridgeBuilder(this, rand, numVoronoiSeeds, ridgeFlags, blendRidge, blendFract)
OFF_FRAC_TECTONIC = 0x5E4B10     # tectonicAction(this, rifts)

# Build check: sha256 over the first 16 bytes of each function above, in this order, as loaded from the DLL of
# Civilization VI 1.0.12.74 (build 1331792, the last PC patch). Only the hash is stored, no game bytes.
CHECK_OFFSETS = (OFF_RANDOM_GET, OFF_RANDOM_CTOR, OFF_RANDOM_INIT, OFF_FRAC_CTOR, OFF_FRAC_INIT, OFF_FRAC_GETHEIGHT,
              OFF_FRAC_HEIGHT_PCT, OFF_FRAC_RIDGES, OFF_FRAC_TECTONIC)
CHECK_SHA256 = "350f80dfe043db578c45adae6cec6a7df938555c609de4db46280614da417c54"
CHECK_LEN = 16


def build_hash(read):
    """The build-check hash: read(offset) -> the CHECK_LEN bytes at that image offset (loaded copy or file)."""
    import hashlib
    return hashlib.sha256(b"".join(read(r) for r in CHECK_OFFSETS)).hexdigest()


def build_hash_of_file(path):
    """build_hash computed from the DLL file on disk, without loading it: each image offset is mapped to its file
    position through the PE section table. Raises OSError (unreadable) or ValueError (not a PE image, or an offset
    outside the file's section data)."""
    with open(path, "rb") as f:
        head = f.read(4096)
        if len(head) < 0x40 or head[:2] != b"MZ":
            raise ValueError("not a PE image (no MZ header)")
        pe = struct.unpack_from("<I", head, 0x3C)[0]
        if len(head) < pe + 24:
            f.seek(0)
            head = f.read(pe + 24)
        if head[pe:pe + 4] != b"PE\0\0":
            raise ValueError("not a PE image (no PE signature)")
        nsec, opt_size = struct.unpack_from("<H", head, pe + 6)[0], struct.unpack_from("<H", head, pe + 20)[0]
        sec0 = pe + 24 + opt_size
        if len(head) < sec0 + 40 * nsec:
            f.seek(0)
            head = f.read(sec0 + 40 * nsec)
            if len(head) < sec0 + 40 * nsec:
                raise ValueError("truncated section table")
        sections = [struct.unpack_from("<IIII", head, sec0 + 40 * i + 8) for i in range(nsec)]

        def read(off):
            for vsize, va, raw_size, raw_ptr in sections:
                if va <= off < va + max(vsize, raw_size):
                    if off - va + CHECK_LEN > raw_size:
                        break
                    f.seek(raw_ptr + off - va)
                    b = f.read(CHECK_LEN)
                    if len(b) == CHECK_LEN:
                        return b
                    break
            raise ValueError("offset %#x is not in the file's section data" % off)

        return build_hash(read)


def build_ok(h):
    """True when a build_hash value is the supported build's."""
    return h == CHECK_SHA256

FRAC_SIZE = 0x40024              # fractal object: header + int[256][256]
RANDOM_SIZE = 0x20               # random generator object

# fractal flags (same values as Civ4/Civ5)
FRAC_WRAP_X, FRAC_WRAP_Y, FRAC_PERCENT, FRAC_POLAR, FRAC_CENTER_RIFT, FRAC_INVERT_HEIGHTS = 1, 2, 4, 8, 16, 32

k32 = ctypes.WinDLL("kernel32", use_last_error=True)
k32.GetModuleHandleW.restype = ctypes.c_void_p
k32.GetModuleHandleW.argtypes = [ctypes.c_wchar_p]
k32.GetProcAddress.restype = ctypes.c_void_p
k32.GetProcAddress.argtypes = [ctypes.c_void_p, ctypes.c_char_p]
k32.VirtualProtect.argtypes = [ctypes.c_void_p, ctypes.c_size_t, wt.DWORD, ctypes.POINTER(wt.DWORD)]
k32.VirtualProtect.restype = wt.BOOL
k32.LoadLibraryExW.restype = ctypes.c_void_p
k32.LoadLibraryExW.argtypes = [ctypes.c_wchar_p, ctypes.c_void_p, wt.DWORD]
k32.FlushInstructionCache.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_size_t]
k32.GetCurrentProcess.restype = ctypes.c_void_p

PAGE_EXECUTE_READWRITE = 0x40
PAGE_READWRITE = 0x04


def _write_mem(addr, data):
    old = wt.DWORD()
    if not k32.VirtualProtect(addr, len(data), PAGE_EXECUTE_READWRITE, ctypes.byref(old)):
        raise OSError(ctypes.get_last_error(), "VirtualProtect")
    ctypes.memmove(addr, data, len(data))
    k32.VirtualProtect(addr, len(data), old.value, ctypes.byref(old))
    k32.FlushInstructionCache(k32.GetCurrentProcess(), addr, len(data))


GPA_T = ctypes.WINFUNCTYPE(ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p)


class GameCore:
    def __init__(self, verbose=False):
        self.verbose = verbose
        self.exp_requests = []
        self._keep = []
        self._load()
        self._install_fake_logger()
        self._bind()

    # ---------------------------------------------------------------- loading
    def _make_exp_stubs(self):
        # empty string rep: string dtor frees (p-8) unless p == empty, so give it a zeroed buffer w/ header
        self._empty = ctypes.create_string_buffer(64)
        empty_ptr = ctypes.addressof(self._empty) + 32
        f_empty = ctypes.CFUNCTYPE(ctypes.c_void_p)(lambda: empty_ptr)
        f_noop = ctypes.CFUNCTYPE(None, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_int)(lambda a, b, c: None)
        noop_addr = ctypes.cast(f_noop, ctypes.c_void_p).value
        f_logcb = ctypes.CFUNCTYPE(ctypes.c_void_p)(lambda: noop_addr)
        self._keep += [f_empty, f_noop, f_logcb]
        # names not listed -> NULL (GetLoggingOptions / GetTelemetrySessionHash handle NULL themselves)
        return {
            b"EXP_GetEmptyBasicString": ctypes.cast(f_empty, ctypes.c_void_p).value,
            b"EXP_GetLogEventCallback": ctypes.cast(f_logcb, ctypes.c_void_p).value,
        }

    def _load(self):
        e = _env()
        DLL = e.gamecore_dll()
        os.add_dll_directory(e.bin_dir())
        os.add_dll_directory(os.path.dirname(DLL))
        stubs = self._make_exp_stubs()
        hk32 = k32.GetModuleHandleW("kernel32")
        hkb = k32.GetModuleHandleW("kernelbase")
        k32_gpa = k32.GetProcAddress(hk32, b"GetProcAddress")
        real_gpa = GPA_T(k32.GetProcAddress(hkb, b"GetProcAddress"))
        self._keep.append(real_gpa)
        req = self.exp_requests

        def hook(h, name):
            if name and name > 0xFFFF:
                s = ctypes.string_at(name)
                if s.startswith(b"EXP_"):
                    req.append(s.decode())
                    return stubs.get(s)
            return real_gpa(h, name)

        hook_c = GPA_T(hook)
        self._keep.append(hook_c)
        hook_addr = ctypes.cast(hook_c, ctypes.c_void_p).value
        self.hook_addr = hook_addr
        jmp = b"\xff\x25\x00\x00\x00\x00" + struct.pack("<Q", hook_addr)
        orig = ctypes.string_at(k32_gpa, len(jmp))
        if not (orig[:4] == b"\x4c\x8b\x04\x24" and orig[11:14] == b"\xcc\xcc\xcc"):
            raise SystemFunctionModified(
                "系统函数 kernel32!GetProcAddress 已经被其他程序修改过（开头字节 %s），最可能是安全软件"
                "（360、火绒或其他杀毒软件）注入的钩子，刷图器无法安全地加载游戏的 GameCore。请把刷图器所在的文件夹"
                "（以及它用的 Python）加入安全软件的信任区 / 白名单后重试。 / kernel32!GetProcAddress was already "
                "modified by another program (first bytes %s), most likely security software; add the tool folder "
                "to its trust list." % (orig.hex(), orig.hex()))
        _stage("patching GetProcAddress")
        _write_mem(k32_gpa, jmp)
        try:
            _stage("loading GameCore: %s" % DLL)
            h = k32.LoadLibraryExW(DLL, None, 0x00001100)  # SEARCH_DLL_LOAD_DIR | SEARCH_DEFAULT_DIRS
            err = ctypes.get_last_error()
            if not h:
                raise OSError(err, f"LoadLibraryExW({DLL}) failed")
            self.base = h
            # redirect GameCore's own IAT slot for kernel32!GetProcAddress to our hook (lazy EXP_ lookups)
            self._patch_iat(b"KERNEL32.dll", b"GetProcAddress", hook_addr)
        finally:
            _write_mem(k32_gpa, orig)
        self._check_build(DLL)
        _stage("GameCore loaded")
        if self.verbose:
            print(f"GameCore loaded at {self.base:#x}; EXP requests during load: {req}")

    def _check_build(self, path):
        h = build_hash(lambda r: ctypes.string_at(self.base + r, CHECK_LEN))
        if not build_ok(h) and os.environ.get("AUTOCIV_SKIP_BUILD_CHECK") != "1":
            raise BuildMismatch("%s 不是刷图器适配的游戏版本（文明6 1.0.12.74，带风云变幻的最后一个 PC 补丁）："
                                "函数地址不同。请把游戏更新到最新版本。 / %s is not the build this engine was made for "
                                "(Civilization VI 1.0.12.74, the last PC patch with Gathering Storm): function "
                                "addresses differ. Update the game." % (path, path))

    def _patch_iat(self, dll, func, new):
        b = self.base
        rd = lambda off, fmt: struct.unpack_from(fmt, ctypes.string_at(b + off, struct.calcsize(fmt)))[0]
        pe = rd(0x3C, "<I")
        imp_rva = rd(pe + 24 + 112 + 8, "<I")
        o = imp_rva
        while True:
            ilt, _, _, name, iat = struct.unpack("<IIIII", ctypes.string_at(b + o, 20))
            if not name:
                break
            if ctypes.string_at(b + name).lower() == dll.lower():
                i = 0
                while True:
                    e = rd(ilt + 8 * i, "<Q")
                    if not e:
                        break
                    if not e >> 63 and ctypes.string_at(b + (e & 0x7FFFFFFF) + 2) == func:
                        _write_mem(b + iat + 8 * i, struct.pack("<Q", new))
                        return b + iat + 8 * i
                    i += 1
            o += 20
        raise KeyError(func)

    def _install_fake_logger(self):
        # fake log manager: its logger lookup returns NULL, so draws are not logged
        f_null = ctypes.CFUNCTYPE(ctypes.c_void_p, ctypes.c_void_p, ctypes.c_uint32)(lambda this, h: None)
        self._keep.append(f_null)
        self._vtbl = (ctypes.c_void_p * 32)(*([ctypes.cast(f_null, ctypes.c_void_p).value] * 32))
        self._logmgr = (ctypes.c_void_p * 4)(ctypes.addressof(self._vtbl))
        slot = ctypes.c_uint64.from_address(self.base + OFF_LOGMGR_GLOBAL)
        self.logmgr_before = slot.value
        if slot.value == 0:
            slot.value = ctypes.addressof(self._logmgr)
        elif self.verbose:
            print(f"note: log manager global already set to {slot.value:#x}; leaving it")

    def _bind(self):
        b = self.base
        self._rand_get = ctypes.CFUNCTYPE(ctypes.c_uint16, ctypes.c_void_p, ctypes.c_uint16, ctypes.c_char_p)(b + OFF_RANDOM_GET)
        self._frac_ctor = ctypes.CFUNCTYPE(ctypes.c_void_p, ctypes.c_void_p)(b + OFF_FRAC_CTOR)
        self._frac_init = ctypes.CFUNCTYPE(None, ctypes.c_void_p, ctypes.c_int, ctypes.c_int, ctypes.c_int,
                                           ctypes.c_void_p, ctypes.c_int, ctypes.c_void_p, ctypes.c_int,
                                           ctypes.c_int)(b + OFF_FRAC_INIT)
        self._frac_init_hinted = ctypes.CFUNCTYPE(None, ctypes.c_void_p, ctypes.c_int, ctypes.c_int, ctypes.c_int,
                                                  ctypes.c_void_p, ctypes.c_void_p, ctypes.c_int, ctypes.c_int,
                                                  ctypes.c_void_p, ctypes.c_int, ctypes.c_int)(b + OFF_FRAC_INIT_HINTED)
        self._get_height = ctypes.CFUNCTYPE(ctypes.c_int, ctypes.c_void_p, ctypes.c_int, ctypes.c_int)(b + OFF_FRAC_GETHEIGHT)
        self._height_pct = ctypes.CFUNCTYPE(ctypes.c_int, ctypes.c_void_p, ctypes.c_int)(b + OFF_FRAC_HEIGHT_PCT)
        self._rand_ctor = ctypes.CFUNCTYPE(ctypes.c_void_p, ctypes.c_void_p)(b + OFF_RANDOM_CTOR)
        self._rand_init = ctypes.CFUNCTYPE(None, ctypes.c_void_p, ctypes.c_uint32)(b + OFF_RANDOM_INIT)
        self._ridges = ctypes.CFUNCTYPE(None, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_int, ctypes.c_int,
                                        ctypes.c_int, ctypes.c_int)(b + OFF_FRAC_RIDGES)

    # ---------------------------------------------------------------- RNG
    def new_random(self, seed, native_init=True):
        """A random generator object in our own memory. native_init: run the DLL's own ctor + init(seed);
        otherwise just poke the seed into a zeroed buffer (get() never touches the vtable)."""
        r = NativeRandom(self)
        if native_init:
            self._rand_ctor(r.addr)
            self._rand_init(r.addr, seed & 0xFFFFFFFF)
        else:
            r.seed = seed
        return r

    # ---------------------------------------------------------------- fractal
    def new_fractal(self):
        return NativeFractal(self)


class NativeRandom:
    def __init__(self, gc):
        self.gc = gc
        self.buf = ctypes.create_string_buffer(RANDOM_SIZE)
        self.addr = ctypes.addressof(self.buf)

    seed = property(lambda s: ctypes.c_uint32.from_address(s.addr + 8).value,
                    lambda s, v: setattr(ctypes.c_uint32.from_address(s.addr + 8), "value", v & 0xFFFFFFFF))
    calls = property(lambda s: ctypes.c_uint32.from_address(s.addr + 12).value)

    def get(self, num, log=None):
        return self.gc._rand_get(self.addr, num, log)


class NativeFractal:
    """A fractal object in our own memory: header fields (xs, ys, flags, fracX, fracY, fracXExp, fracYExp, xInc,
    yInc) followed by int frac[256][256] ([x][y])."""

    def __init__(self, gc):
        self.gc = gc
        self.buf = ctypes.create_string_buffer(FRAC_SIZE + 16)
        self.addr = ctypes.addressof(self.buf)
        gc._frac_ctor(self.addr)

    def header(self):
        v = struct.unpack("<9i", ctypes.string_at(self.addr, 0x24))
        return dict(zip(["xs", "ys", "flags", "fracX", "fracY", "fracXExp", "fracYExp", "xInc", "yInc"], v))

    def init(self, xs, ys, grain, rand, flags, rifts=None, xexp=7, yexp=6):
        self.gc._frac_init(self.addr, xs, ys, grain, rand.addr, flags, rifts.addr if rifts else None, xexp, yexp)
        return self

    def init_hinted(self, xs, ys, grain, rand, hints, flags, rifts=None, xexp=7, yexp=6):
        hb = (ctypes.c_ubyte * len(hints))(*hints)
        self.gc._frac_init_hinted(self.addr, xs, ys, grain, rand.addr, hb, len(hints), flags,
                                  rifts.addr if rifts else None, xexp, yexp)
        return self

    def build_ridges(self, rand, num_plates, flags, blend_ridge, blend_fract):
        self.gc._ridges(self.addr, rand.addr, num_plates, flags, blend_ridge, blend_fract)
        return self

    def raw(self):
        """the whole int[256][256] backing array, indexed [x][y]"""
        return np.frombuffer(ctypes.string_at(self.addr + 0x24, 0x40000), dtype="<i4").reshape(256, 256).copy()

    def frac(self):
        h = self.header()
        return self.raw()[: h["fracX"] + 1, : h["fracY"] + 1]

    def get_height(self, x, y):
        return self.gc._get_height(self.addr, x, y)

    def height_map(self):
        """getHeight(x,y) for every plot, returned as array [y][x]"""
        h = self.header()
        return np.array([[self.get_height(x, y) for x in range(h["xs"])] for y in range(h["ys"])], dtype=np.int32)

    def height_from_percent(self, pct):
        return self.gc._height_pct(self.addr, pct)


if __name__ == "__main__":
    gc = GameCore(verbose=True)
    r = gc.new_random(12345)
    print("first draws (seed 12345, range 100):", [r.get(100) for _ in range(10)], "calls", r.calls)
