"""ctypes host for Civilization VI's own Lua VM (Havok Script 2013.2, HavokScript_FinalRelease.dll).

The DLL is loaded from the game install in place (never copied).  State creation uses the
exported ``luaL_newstate`` which builds the same ``HksStateSettings`` as the ``lua_newstate``
the game executable calls (only the allocator differs: default vs. the game's own), so the
VM / compiler configuration is identical to the game's.

Usage::

    from hks import HksState
    L = HksState()                       # luaL_newstate + luaL_openlibs
    L.register("pyadd", lambda a, b: a + b)
    print(L.run("return pyadd(1, 2), 'x'"))   # -> [3.0, 'x']

Run anything risky through ``run_isolated`` (subprocess) so a native crash cannot kill the caller.
"""
import ctypes
import json
import os
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))


def _env():
    """mapgen/env.py (one resolver for every machine-specific path); luahost/ and mapgen/ are siblings."""
    try:
        import env
    except ImportError:
        sys.path.insert(0, os.path.join(os.path.dirname(HERE), "mapgen"))
        import env
    return env.current()


def game_dir():
    return _env().require("game_dir")


def dll_dir():
    return _env().bin_dir()


def __getattr__(name):            # old module constants, now resolved at use time
    if name == "GAME":
        return game_dir()
    if name == "DLL_DIR":
        return dll_dir()
    if name == "DLL_PATH":
        return os.path.join(dll_dir(), "HavokScript_FinalRelease.dll")
    raise AttributeError(name)

LUA_REGISTRYINDEX = -10000
LUA_GLOBALSINDEX = -10002          # verified: LuaState::GetGlobals_Stack stores 0xffffd8ee

P, I, D, S, SZ = ctypes.c_void_p, ctypes.c_int, ctypes.c_double, ctypes.c_char_p, ctypes.c_size_t
lua_CFunction = ctypes.CFUNCTYPE(ctypes.c_int, ctypes.c_void_p)


class _StackObj(ctypes.Structure):
    """LuaPlus::LuaStackObject {LuaState* state; int index} - returned by value via hidden pointer."""
    _fields_ = [("state", P), ("index", I)]


_dll = None
_api = {}


def _load():
    global _dll
    if _dll is not None:
        return _dll
    d = dll_dir()
    os.add_dll_directory(d)
    _dll = ctypes.CDLL(os.path.join(d, "HavokScript_FinalRelease.dll"))
    defs = {
        # name: (mangled, restype, argtypes)
        "luaL_newstate": ("?luaL_newstate@@YAPEAUlua_State@@XZ", P, []),
        "luaL_openlibs": ("?luaL_openlibs@@YAXPEAUlua_State@@@Z", None, [P]),
        "luaL_loadbuffer": ("?luaL_loadbuffer@@YAHPEAUlua_State@@PEBD_K1@Z", I, [P, S, SZ, S]),
        "luaL_checkstack": ("?luaL_checkstack@@YAXPEAUlua_State@@HPEBD@Z", None, [P, I, S]),
        "lua_close": ("?lua_close@@YAXPEAUlua_State@@@Z", None, [P]),
        "lua_pcall": ("?lua_pcall@@YAHPEAUlua_State@@HHH@Z", I, [P, I, I, I]),
        "lua_gettop": ("?lua_gettop@@YAHPEAUlua_State@@@Z", I, [P]),
        "lua_settop": ("?lua_settop@@YAXPEAUlua_State@@H@Z", None, [P, I]),
        "lua_pushvalue": ("?lua_pushvalue@@YAXPEAUlua_State@@H@Z", None, [P, I]),
        "lua_insert": ("?lua_insert@@YAXPEAUlua_State@@H@Z", None, [P, I]),
        "lua_type": ("?lua_type@@YAHPEAUlua_State@@H@Z", I, [P, I]),
        "lua_typename": ("?lua_typename@@YAPEBDPEAUlua_State@@H@Z", S, [P, I]),
        "lua_tonumber": ("?lua_tonumber@@YANPEAUlua_State@@H@Z", D, [P, I]),
        "lua_toboolean": ("?lua_toboolean@@YA_NPEAUlua_State@@H@Z", ctypes.c_bool, [P, I]),
        "lua_tolstring": ("?lua_tolstring@@YAPEBDPEAUlua_State@@HPEA_K@Z", P, [P, I, ctypes.POINTER(SZ)]),
        "lua_topointer": ("?lua_topointer@@YAPEBXPEAUlua_State@@H@Z", P, [P, I]),
        "lua_pushnil": ("?lua_pushnil@@YAXPEAUlua_State@@@Z", None, [P]),
        "lua_pushnumber": ("?lua_pushnumber@@YAXPEAUlua_State@@N@Z", None, [P, D]),
        "lua_createtable": ("?lua_createtable@@YAXPEAUlua_State@@HH@Z", None, [P, I, I]),
        "lua_getfield": ("?lua_getfield@@YAXPEAUlua_State@@HPEBD@Z", None, [P, I, S]),
        "lua_setfield": ("?lua_setfield@@YAXPEAUlua_State@@HPEBD@Z", None, [P, I, S]),
        "lua_rawset": ("?lua_rawset@@YAXPEAUlua_State@@H@Z", None, [P, I]),
        "lua_rawseti": ("?lua_rawseti@@YAXPEAUlua_State@@HH@Z", None, [P, I, I]),
        "lua_next": ("?lua_next@@YAHPEAUlua_State@@H@Z", I, [P, I]),
        "lua_objlen": ("?lua_objlen@@YA_KPEAUlua_State@@H@Z", SZ, [P, I]),
        # Not exported as plain lua_* (inline in the Havok headers); use the LuaPlus members.
        "PushLString": ("?PushLString@LuaState@LuaPlus@@QEAA?AVLuaStackObject@2@PEBD_K@Z", P,
                        [P, ctypes.POINTER(_StackObj), ctypes.c_char_p, SZ]),
        "PushBoolean": ("?PushBoolean@LuaState@LuaPlus@@QEAA?AVLuaStackObject@2@_N@Z", P,
                        [P, ctypes.POINTER(_StackObj), ctypes.c_bool]),
        "PushCClosure": ("?PushCClosure@LuaState@LuaPlus@@QEAA?AVLuaStackObject@2@P6AHPEAUlua_State@@@ZH@Z", P,
                         [P, ctypes.POINTER(_StackObj), lua_CFunction, I]),
    }
    for k, (m, r, a) in defs.items():
        fn = getattr(_dll, m)
        fn.restype, fn.argtypes = r, a
        _api[k] = fn
    return _dll


# lua_type codes as returned by this DLL (verified by tests/test_types in check_dialect.py)
TNIL, TBOOLEAN, TLIGHTUSERDATA, TNUMBER, TSTRING, TTABLE, TFUNCTION, TUSERDATA, TTHREAD = range(9)


class LuaError(Exception):
    pass


class LuaRef:
    """Opaque handle for a non-convertible Lua value (function, userdata, ...)."""
    def __init__(self, tname, ptr):
        self.tname, self.ptr = tname, ptr

    def __repr__(self):
        return f"<lua {self.tname} 0x{(self.ptr or 0):x}>"


_ERR = "\0__pyerr__"
_WRAP = """
local raw, name = ...
local function check(ok, ...)
  if ok == "%s" then error(name .. ": " .. tostring((...)), 2) end
  return ...
end
return function(...) return check(raw(...)) end
""" % _ERR.replace("\0", "\\0")


lua_Alloc = ctypes.CFUNCTYPE(ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_size_t, ctypes.c_size_t)


class FixedArena:
    """Bump allocator over a VirtualAlloc'd region at a FIXED virtual address, so every heap
    address the VM sees is identical from run to run (experiment: Havok's table iteration order
    for string/table keys depends on object addresses).  Memory is never reused, so the bump pointer
    grows with everything the VM ever allocated (a Huge map: 0.7-1.2 GB, while the live Lua heap stays
    ~30 MB); the whole size is reserved up front and committed in CHUNK steps as the pointer grows, so
    a large reservation costs address space only."""
    CHUNK = 16 << 20

    def __init__(self, base=0x0000_0100_0000_0000, size=4 << 30):
        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.VirtualAlloc.restype = ctypes.c_void_p
        k32.VirtualAlloc.argtypes = [ctypes.c_void_p, ctypes.c_size_t, ctypes.c_uint32, ctypes.c_uint32]
        p = k32.VirtualAlloc(base, size, 0x2000, 0x04)    # MEM_RESERVE, PAGE_READWRITE
        if p != base:
            raise OSError(f"VirtualAlloc at fixed base failed: {p!r} err={ctypes.get_last_error()}")
        self.base, self.size, self.top = base, size, base
        self.committed = base                               # [base, committed) is usable
        self.sizes = {}

        def commit(end):
            want = min(base + size, base + -(-(end - base) // self.CHUNK) * self.CHUNK)
            if not k32.VirtualAlloc(self.committed, want - self.committed, 0x1000, 0x04):   # MEM_COMMIT
                return False
            self.committed = want
            return True

        def alloc(ud, ptr, osize, nsize):
            if nsize == 0:
                self.sizes.pop(ptr, None)
                return None
            if ptr and nsize <= self.sizes.get(ptr, 0):
                return ptr
            n = (nsize + 15) & ~15
            if self.top + n > self.base + self.size:
                return None
            if self.top + n > self.committed and not commit(self.top + n):
                return None
            q = self.top
            self.top += n
            if ptr:
                ctypes.memmove(q, ptr, min(self.sizes.get(ptr, osize), nsize))
                self.sizes.pop(ptr, None)
            self.sizes[q] = nsize
            return q
        self.fn = lua_Alloc(alloc)


class HksState:
    def __init__(self, openlibs=True, arena=None):
        """arena=None: luaL_newstate (default allocator, same HksStateSettings as the game).
        arena=FixedArena(): lua_newstate with a deterministic fixed-address allocator
        (the game itself calls lua_newstate with its own allocator)."""
        _load()
        self.a = _api
        self.arena = arena
        if arena is None:
            self.L = self.a["luaL_newstate"]()
        else:
            fn = getattr(_dll, "?lua_newstate@@YAPEAUlua_State@@P6APEAXPEAX0_K1@Z0@Z")
            fn.restype, fn.argtypes = P, [lua_Alloc, P]
            self.L = fn(arena.fn, None)
        if not self.L:
            raise RuntimeError("luaL_newstate returned NULL")
        self._cbs = []          # keep ctypes callbacks alive
        if openlibs:
            self.a["luaL_openlibs"](self.L)

    # ---- low-level push / read -------------------------------------------------
    def push(self, v, _depth=0):
        a, L = self.a, self.L
        a["luaL_checkstack"](L, 4, b"hks.py push")
        if v is None:
            a["lua_pushnil"](L)
        elif isinstance(v, bool):
            a["PushBoolean"](L, ctypes.byref(_StackObj()), v)
        elif isinstance(v, (int, float)):
            a["lua_pushnumber"](L, float(v))
        elif isinstance(v, (str, bytes)):
            b = v.encode("utf-8") if isinstance(v, str) else v
            a["PushLString"](L, ctypes.byref(_StackObj()), b, len(b))
        elif isinstance(v, (list, tuple)):
            a["lua_createtable"](L, len(v), 0)
            for i, x in enumerate(v, 1):
                self.push(x, _depth + 1)
                a["lua_rawseti"](L, -2, i)
        elif isinstance(v, dict):
            a["lua_createtable"](L, 0, len(v))
            for k, x in v.items():
                self.push(k, _depth + 1)
                self.push(x, _depth + 1)
                a["lua_rawset"](L, -3)
        elif callable(v):
            self._push_pyfunc(v, getattr(v, "__name__", "pyfunc"))
        else:
            raise TypeError(f"cannot push {type(v)}")

    def to_py(self, idx, _seen=None, _depth=0):
        a, L = self.a, self.L
        if idx < 0 and idx > LUA_REGISTRYINDEX:
            idx = a["lua_gettop"](L) + idx + 1
        t = a["lua_type"](L, idx)
        if t == TNIL or t == -1:
            return None
        if t == TBOOLEAN:
            return bool(a["lua_toboolean"](L, idx))
        if t == TNUMBER:
            x = a["lua_tonumber"](L, idx)
            return x
        if t == TSTRING:
            n = SZ(0)
            p = a["lua_tolstring"](L, idx, ctypes.byref(n))
            raw = ctypes.string_at(p, n.value)
            try:
                return raw.decode("utf-8")
            except UnicodeDecodeError:
                return raw
        if t == TTABLE:
            ptr = a["lua_topointer"](L, idx)
            _seen = _seen if _seen is not None else {}
            if ptr in _seen or _depth > 50:
                return LuaRef("table(cycle)", ptr)
            out = {}
            _seen[ptr] = out
            a["luaL_checkstack"](L, 4, b"hks.py to_py")
            a["lua_pushnil"](L)
            while a["lua_next"](L, idx):
                k = self.to_py(-2, _seen, _depth + 1)
                out[k if not isinstance(k, dict) else id(k)] = self.to_py(-1, _seen, _depth + 1)
                a["lua_settop"](L, -2)
            n = len(out)
            if n and all(type(k) is float for k in out) and \
                    sorted(out) == [float(i) for i in range(1, n + 1)]:
                return [out[float(i)] for i in range(1, n + 1)]
            return out
        return LuaRef(a["lua_typename"](L, t).decode(), a["lua_topointer"](L, idx))

    # ---- running code ----------------------------------------------------------
    def load(self, src, name="=chunk"):
        b = src.encode("utf-8") if isinstance(src, str) else src
        r = self.a["luaL_loadbuffer"](self.L, b, len(b), name.encode())
        if r != 0:
            msg = self.to_py(-1)
            self.a["lua_settop"](self.L, -2)
            raise LuaError(f"load error {r}: {msg}")

    def _pcall(self, nargs, base):
        r = self.a["lua_pcall"](self.L, nargs, -1, 0)   # LUA_MULTRET = -1
        if r != 0:
            msg = self.to_py(-1)
            self.a["lua_settop"](self.L, base)
            raise LuaError(f"runtime error {r}: {msg}")
        top = self.a["lua_gettop"](self.L)
        res = [self.to_py(i) for i in range(base + 1, top + 1)]
        self.a["lua_settop"](self.L, base)
        return res

    def run(self, src, *args, name="=chunk"):
        """Compile and run Lua source; extra args are passed as `...`. Returns list of results."""
        base = self.a["lua_gettop"](self.L)
        self.load(src, name)
        for x in args:
            self.push(x)
        return self._pcall(len(args), base)

    def run_file(self, path, chunkname=None):
        with open(path, "rb") as f:
            src = f.read()
        if src.startswith(b"\xef\xbb\xbf"):
            src = src[3:]
        return self.run(src, name=chunkname or ("@" + os.path.basename(path)))

    def call(self, fname, *args):
        """Call global function `fname` (dotted names allowed)."""
        base = self.a["lua_gettop"](self.L)
        self.load("local f = " + fname + " return f(...)", "=call")
        for x in args:
            self.push(x)
        return self._pcall(len(args), base)

    # ---- globals ---------------------------------------------------------------
    def set_global(self, name, value):
        self.push(value)
        self.a["lua_setfield"](self.L, LUA_GLOBALSINDEX, name.encode())

    def get_global(self, name):
        self.a["lua_getfield"](self.L, LUA_GLOBALSINDEX, name.encode())
        v = self.to_py(-1)
        self.a["lua_settop"](self.L, -2)
        return v

    # ---- Python callbacks --------------------------------------------------------
    def _push_pyfunc(self, fn, name):
        """Push a Lua function that calls Python `fn`.  Python exceptions become Lua errors
        raised by a small Lua wrapper (never longjmp/throw through ctypes frames)."""
        state = self

        def tramp(L):
            try:
                n = state.a["lua_gettop"](L)
                args = [state.to_py(i) for i in range(1, n + 1)]
                res = fn(*args)
                if res is None:
                    res = ()
                elif not isinstance(res, tuple):
                    res = (res,)
                state.a["lua_settop"](L, 0)
                state.push(True)            # status marker consumed by the Lua wrapper
                for x in res:
                    state.push(x)
                return len(res) + 1
            except BaseException as e:   # noqa: BLE001
                state.a["lua_settop"](L, 0)
                state.push(_ERR)
                state.push(f"{type(e).__name__}: {e}")
                return 2
        cb = lua_CFunction(tramp)
        self._cbs.append(cb)
        base = self.a["lua_gettop"](self.L)
        self.load(_WRAP, "=pywrap")
        self.a["PushCClosure"](self.L, ctypes.byref(_StackObj()), cb, 0)
        self.push(name)
        r = self.a["lua_pcall"](self.L, 2, 1, 0)
        if r != 0:
            msg = self.to_py(-1)
            self.a["lua_settop"](self.L, base)
            raise LuaError(f"wrap failed: {msg}")

    def register(self, name, fn):
        """Expose Python callable as global `name` (dotted names like 'Map.GetPlot' allowed;
        intermediate tables are created)."""
        parts = name.split(".")
        if len(parts) == 1:
            self._push_pyfunc(fn, name)
            self.a["lua_setfield"](self.L, LUA_GLOBALSINDEX, name.encode())
            return
        self.run("local path = ... local t = _G for i = 1, #path do t[path[i]] = t[path[i]] or {} t = t[path[i]] end",
                 parts[:-1])
        self.a["lua_getfield"](self.L, LUA_GLOBALSINDEX, parts[0].encode())
        for p in parts[1:-1]:
            self.a["lua_getfield"](self.L, -1, p.encode())
            self.a["lua_insert"](self.L, -2)
            self.a["lua_settop"](self.L, -2)
        self._push_pyfunc(fn, name)
        self.a["lua_setfield"](self.L, -2, parts[-1].encode())
        self.a["lua_settop"](self.L, -2)

    def close(self):
        if self.L:
            self.a["lua_close"](self.L)
            self.L = None


# ---- include() support ---------------------------------------------------------------

def default_include_dirs(mod_first=True):
    """Ordered search path roughly mirroring what a map script sees (mod > XP2 > XP1 > Base)."""
    mod = _env().hid_maps_dir() if mod_first else None
    GAME = game_dir()
    dirs = []
    if mod_first:
        dirs += [mod, os.path.join(mod, "Utility")]
    dirs += [os.path.join(GAME, r"DLC\Expansion2\Maps"), os.path.join(GAME, r"DLC\Expansion2\Maps\Utility"),
             os.path.join(GAME, r"DLC\Expansion1\Maps"), os.path.join(GAME, r"DLC\Expansion1\Maps\Utility"),
             os.path.join(GAME, r"Base\Assets\Maps"), os.path.join(GAME, r"Base\Assets\Maps\Utility")]
    return [d for d in dirs if os.path.isdir(d)]


def install_include(state, dirs, log=None, once=False):
    """Provide a game-like global `include(name)`: resolves `name` (with or without .lua,
    case-insensitive) against `dirs` in order and runs it in the global environment.
    The real game resolves against its virtual file system of all loaded content; this is an
    approximation.  `log` (list) receives (name, resolved_path or None)."""
    loaded = set()

    def resolve(name):
        base = name if name.lower().endswith(".lua") else name + ".lua"
        for d in dirs:
            try:
                for fn in os.listdir(d):
                    if fn.lower() == base.lower():
                        return os.path.join(d, fn)
            except OSError:
                pass
        return None

    def py_resolve(name):
        p = resolve(str(name))
        if log is not None:
            log.append((name, p))
        if p is None:
            return None
        if once and p in loaded:
            return False
        loaded.add(p)
        with open(p, "rb") as f:
            src = f.read()
        if src.startswith(b"\xef\xbb\xbf"):
            src = src[3:]
        return src, "@" + os.path.basename(p)

    state.register("__hks_resolve", py_resolve)
    state.run("""
local resolve, load, loadstring = __hks_resolve, load, loadstring
function include(name)
  local src, chunk = resolve(name)
  if src == nil then print("include: not found: " .. tostring(name)) return false end
  if src == false then return true end
  local f, err = loadstring(src, chunk)
  if not f then error("include(" .. tostring(name) .. "): " .. tostring(err), 2) end
  f()
  return true
end
""")


# ---- subprocess isolation ------------------------------------------------------------

def run_isolated(code, timeout=60):
    """Run a Python snippet (that imports hks) in a child process; returns (rc, stdout, stderr).
    A native crash (access violation) shows up as a non-zero rc instead of killing the caller."""
    p = subprocess.run([sys.executable, "-c", "import sys; sys.path.insert(0, %r)\n" % HERE + code],
                       capture_output=True, text=True, timeout=timeout)
    return p.returncode, p.stdout, p.stderr


if __name__ == "__main__":
    L = HksState()
    print(L.run("return _VERSION"))
