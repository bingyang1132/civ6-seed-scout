"""Every machine-specific location the engine needs, resolved in ONE place (no path is hard-coded elsewhere).

Fields (the same names as the web app's config.json "paths" and detect.CHECKS):

  game_dir      Civilization VI install dir (holds Base\\, DLC\\Expansion2\\)
  mods_dir      Documents\\My Games\\Sid Meier's Civilization VI\\Mods
  workshop_dir  <Steam library>\\steamapps\\workshop\\content\\289070 (optional: Workshop mods only)
  user_dir      %LOCALAPPDATA%\\Firaxis Games\\Sid Meier's Civilization VI (Logs\\, Cache\\, Mods.sqlite)
  gameplay_db   DebugGameplay.sqlite      default: <user_dir>\\Cache\\ = the live cache of the LAST game started,
  config_db     DebugConfiguration.sqlite i.e. the mod set of that game ("start one game with your mod set first")

Resolution order, per field, first hit wins:
  1. explicit values: configure(...) / the CLI flags added by add_cli_args() (--game-dir, --gameplay-db, ...)
  2. environment variables AUTOCIV_GAME_DIR, AUTOCIV_MODS_DIR, AUTOCIV_WORKSHOP_DIR, AUTOCIV_USER_DIR,
     AUTOCIV_GAMEPLAY_DB, AUTOCIV_CONFIG_DB
  3. the web app's config file <HOME>\\config.json, key "paths" (HOME = env AUTOCIV_ROLLER_HOME, else
     %APPDATA%\\AutoCivRoller); an empty value there means "auto"
  4. auto-detection: Steam (registry SteamPath/InstallPath -> libraryfolders.vdf -> appmanifest_289070.acf) or
     Epic (launcher manifests); the Documents known folder (follows a relocated Documents); %LOCALAPPDATA%.

Derived locations (logs, saves, the HID mod folder, the game DLLs) are computed from these fields.
Parent processes pass their resolved values to child processes with child_environ() (step 2 there), so a
batch and its workers always agree.

Database snapshots: snapshot_dbs() copies the two cache DBs (sqlite online backup, consistent even while the
game writes) into <HOME>\\db_snapshots\\<content hash>\\ so a game started mid-batch cannot change the data under
running workers. db_info() gives path + size + mtime + sha256 for meta.json.
"""
import glob
import hashlib
import json
import os
import re
import sqlite3
import sys
import time

CIV6_APPID = "289070"
CIV6_DIRNAME = "Sid Meier's Civilization VI"
HID_FOLDER = "Civ6HarmonyInDiversity"
HID_GUID = "521b8777-0977-4859-a5ee-3e411a732e5c"
HD_CSD_FOLDER = "HD_CityStatesDiversity"
HD_CSD_GUID = "c0417322-9747-42d5-9717-b0df5a4c6e5d"
EXE_REL = [r"Base\Binaries\Win64Steam\CivilizationVI.exe", r"Base\Binaries\Win64EOS\CivilizationVI.exe"]
BIN_DIRS = [r"Base\Binaries\Win64Steam", r"Base\Binaries\Win64EOS"]
GAMECORE_REL = r"DLC\Expansion2\Binaries\Win64\GameCore_XP2_FinalRelease.dll"
GAMECORE_R_REL = r"DLC\Expansion2\Binaries\Win64\GameCore_XP2_Release.dll"

FIELDS = ("game_dir", "mods_dir", "workshop_dir", "user_dir", "gameplay_db", "config_db")
ENV_VARS = {k: "AUTOCIV_" + k.upper() for k in FIELDS}
CLI_FLAGS = {k: "--" + k.replace("_", "-") for k in FIELDS}
HOME_VAR = "AUTOCIV_ROLLER_HOME"

NEED_GAME_MSG = ("start Civilization VI once with your mod set (reach turn 1), so the game writes its cache "
                 "databases / 请先用你的模组组合进游戏开一局（到第一回合即可），游戏才会生成缓存数据库")


class EnvError(RuntimeError):
    pass


# ====================================================================== Windows helpers (no-ops elsewhere)
def _reg_value(root_name, key, value):
    if sys.platform != "win32":
        return None
    import winreg
    root = getattr(winreg, root_name)
    for view in (0, winreg.KEY_WOW64_32KEY, winreg.KEY_WOW64_64KEY):
        try:
            with winreg.OpenKey(root, key, 0, winreg.KEY_READ | view) as k:
                return winreg.QueryValueEx(k, value)[0]
        except OSError:
            continue
    return None


def documents_dir():
    """FOLDERID_Documents via SHGetKnownFolderPath (follows a relocated Documents folder, e.g. on D:)."""
    if sys.platform == "win32":
        try:
            import ctypes
            from ctypes import wintypes

            class GUID(ctypes.Structure):
                _fields_ = [("Data1", wintypes.DWORD), ("Data2", wintypes.WORD), ("Data3", wintypes.WORD),
                            ("Data4", ctypes.c_ubyte * 8)]
            # {FDD39AD0-238F-46AF-ADB4-6C85480369C7}
            g = GUID(0xFDD39AD0, 0x238F, 0x46AF, (ctypes.c_ubyte * 8)(0xAD, 0xB4, 0x6C, 0x85, 0x48, 0x03, 0x69, 0xC7))
            p = ctypes.c_wchar_p()
            if ctypes.windll.shell32.SHGetKnownFolderPath(ctypes.byref(g), 0, None, ctypes.byref(p)) == 0:
                v = p.value
                ctypes.windll.ole32.CoTaskMemFree(p)
                return v
        except Exception:  # noqa: BLE001
            pass
    return os.path.join(os.path.expanduser("~"), "Documents")


def file_version(path):
    """'a.b.c.d' from the PE version resource, or None."""
    if sys.platform != "win32" or not path or not os.path.isfile(path):
        return None
    try:
        import ctypes
        ver = ctypes.windll.version
        size = ver.GetFileVersionInfoSizeW(path, None)
        if not size:
            return None
        buf = ctypes.create_string_buffer(size)
        if not ver.GetFileVersionInfoW(path, 0, size, buf):
            return None
        ptr, ln = ctypes.c_void_p(), ctypes.c_uint()
        if not ver.VerQueryValueW(buf, "\\", ctypes.byref(ptr), ctypes.byref(ln)):
            return None
        words = (ctypes.c_uint32 * 13).from_address(ptr.value)
        ms, ls = words[2], words[3]
        return "%d.%d.%d.%d" % (ms >> 16, ms & 0xFFFF, ls >> 16, ls & 0xFFFF)
    except Exception:  # noqa: BLE001
        return None


# ====================================================================== Steam / Epic
def parse_vdf_kv(text):
    """Flat "key" "value" pairs of a Valve KeyValues text (enough for libraryfolders.vdf / appmanifest)."""
    return re.findall(r'"([^"\\]*(?:\\.[^"\\]*)*)"\s+"([^"\\]*(?:\\.[^"\\]*)*)"', text)


def _unescape(v):
    return v.replace("\\\\", "\\")


def steam_roots():
    out = []
    for root, key, val in (("HKEY_CURRENT_USER", r"Software\Valve\Steam", "SteamPath"),
                           ("HKEY_LOCAL_MACHINE", r"SOFTWARE\WOW6432Node\Valve\Steam", "InstallPath"),
                           ("HKEY_LOCAL_MACHINE", r"SOFTWARE\Valve\Steam", "InstallPath")):
        v = _reg_value(root, key, val)
        if v:
            out.append(os.path.normpath(v))
    pf = os.environ.get("ProgramFiles(x86)")
    if pf:
        out.append(os.path.join(pf, "Steam"))
    seen, res = set(), []
    for p in out:
        k = os.path.normcase(p)
        if k not in seen and os.path.isdir(p):
            seen.add(k)
            res.append(p)
    return res


def steam_libraries(steam_root):
    libs = [steam_root]
    for vdf in (os.path.join(steam_root, "steamapps", "libraryfolders.vdf"),
                os.path.join(steam_root, "config", "libraryfolders.vdf")):
        try:
            with open(vdf, encoding="utf-8", errors="replace") as f:
                txt = f.read()
        except OSError:
            continue
        for k, v in parse_vdf_kv(txt):
            if k == "path" or (k.isdigit() and (":" in v or v.startswith("/"))):
                libs.append(os.path.normpath(_unescape(v)))
    seen, res = set(), []
    for p in libs:
        k = os.path.normcase(p)
        if k not in seen:
            seen.add(k)
            res.append(p)
    return res


def find_steam_civ6(libraries):
    """-> {"game_dir", "library", "buildid", "manifest"} or None."""
    for lib in libraries:
        man = os.path.join(lib, "steamapps", "appmanifest_%s.acf" % CIV6_APPID)
        if not os.path.isfile(man):
            continue
        with open(man, encoding="utf-8", errors="replace") as f:
            kv = dict(parse_vdf_kv(f.read()))
        gd = os.path.join(lib, "steamapps", "common", _unescape(kv.get("installdir") or CIV6_DIRNAME))
        if os.path.isdir(gd):
            return {"game_dir": gd, "library": lib, "buildid": kv.get("buildid"), "manifest": man}
    return None


def find_epic_civ6(manifest_dir=None):
    manifest_dir = manifest_dir or os.path.join(os.environ.get("ProgramData", r"C:\ProgramData"),
                                                r"Epic\EpicGamesLauncher\Data\Manifests")
    for p in sorted(glob.glob(os.path.join(manifest_dir, "*.item"))):
        try:
            with open(p, encoding="utf-8") as f:
                d = json.load(f)
        except (OSError, ValueError):
            continue
        if "civilization vi" in (d.get("DisplayName") or "").lower() and os.path.isdir(d.get("InstallLocation") or ""):
            return {"game_dir": d["InstallLocation"], "manifest": p, "version": d.get("AppVersionString")}
    return None


def autodetect(steam_root_list=None, epic_manifest_dir=None, local_appdata=None, documents=None):
    """Auto-detected value of every field ('' when not found) + info about how they were found."""
    info = {}
    libs = []
    for r in (steam_roots() if steam_root_list is None else steam_root_list):
        libs += steam_libraries(r)
    st = find_steam_civ6(libs)
    game_dir, workshop = "", ""
    if st:
        game_dir = st["game_dir"]
        info["platform"] = "Steam"
        info["steam_buildid"] = st["buildid"]
        workshop = os.path.join(st["library"], "steamapps", "workshop", "content", CIV6_APPID)
        if not os.path.isdir(workshop):
            for lib in libs:
                w = os.path.join(lib, "steamapps", "workshop", "content", CIV6_APPID)
                if os.path.isdir(w):
                    workshop = w
                    break
    else:
        ep = find_epic_civ6(epic_manifest_dir)
        if ep:
            game_dir = ep["game_dir"]
            info["platform"] = "Epic"
            info["epic_version"] = ep.get("version")
    docs = documents if documents is not None else documents_dir()
    mods = os.path.join(docs, "My Games", CIV6_DIRNAME, "Mods")
    la = local_appdata if local_appdata is not None else os.environ.get("LOCALAPPDATA", "")
    user = os.path.join(la, "Firaxis Games", CIV6_DIRNAME) if la else ""
    return {"game_dir": game_dir, "mods_dir": mods if os.path.isdir(mods) else "",
            "workshop_dir": workshop if workshop and os.path.isdir(workshop) else "",
            "user_dir": user if user and os.path.isdir(user) else "",
            "gameplay_db": os.path.join(user, "Cache", "DebugGameplay.sqlite") if user else "",
            "config_db": os.path.join(user, "Cache", "DebugConfiguration.sqlite") if user else ""}, info


# ====================================================================== app home + config file
def home_dir(create=True):
    h = os.environ.get(HOME_VAR)
    if not h:
        base = os.environ.get("APPDATA") or os.path.join(os.path.expanduser("~"), "AppData", "Roaming")
        h = os.path.join(base, "AutoCivRoller")
    h = os.path.normpath(h)
    if create:
        os.makedirs(h, exist_ok=True)
    return h


def config_path():
    return os.path.join(home_dir(create=False), "config.json")


def read_config_paths(path=None):
    path = path or config_path()
    try:
        with open(path, encoding="utf-8") as f:
            d = json.load(f)
        p = d.get("paths") if isinstance(d, dict) else None
        return {k: v for k, v in (p or {}).items() if k in FIELDS and isinstance(v, str) and v.strip()}, path
    except (OSError, ValueError):
        return {}, path


# ====================================================================== the environment object
class Env:
    """Resolved locations. Lazy: auto-detection runs only if a field is not given by steps 1-3."""

    def __init__(self, explicit=None, environ=None, config_file=None, use_config=True, detect_kw=None):
        self._explicit = {k: v for k, v in (explicit or {}).items() if k in FIELDS and v}
        self._environ = os.environ if environ is None else environ
        self._config_file = config_file
        self._use_config = use_config
        self._detect_kw = detect_kw or {}
        self._values = None
        self._sources = {}
        self._auto_info = None
        self._mod_cache = {}

    # ---------------------------------------------------------------- resolution
    def _resolve(self):
        if self._values is not None:
            return
        vals, src = {}, {}
        cfg, cfg_path = read_config_paths(self._config_file) if self._use_config else ({}, None)
        auto = None
        for k in FIELDS:
            if self._explicit.get(k):
                vals[k], src[k] = self._explicit[k], "explicit"
            elif self._environ.get(ENV_VARS[k]):
                vals[k], src[k] = self._environ[ENV_VARS[k]], "env:" + ENV_VARS[k]
            elif cfg.get(k):
                vals[k], src[k] = cfg[k], "config:" + str(cfg_path)
            else:
                if auto is None:
                    auto, self._auto_info = autodetect(**self._detect_kw)
                vals[k], src[k] = auto.get(k, ""), "auto" if auto.get(k) else "none"
        # the cache DBs follow a user_dir that was given explicitly (unless they are given themselves)
        for k, fn in (("gameplay_db", "DebugGameplay.sqlite"), ("config_db", "DebugConfiguration.sqlite")):
            if src[k] in ("auto", "none") and src["user_dir"] not in ("auto", "none") and vals["user_dir"]:
                vals[k], src[k] = os.path.join(vals["user_dir"], "Cache", fn), "derived from user_dir"
        self._values = {k: os.path.normpath(v) if v else "" for k, v in vals.items()}
        self._sources = src

    def get(self, field):
        self._resolve()
        return self._values[field]

    def source(self, field):
        self._resolve()
        return self._sources[field]

    def values(self):
        self._resolve()
        return dict(self._values)

    def require(self, field):
        v = self.get(field)
        isfile = field.endswith("_db")
        if v and (os.path.isfile(v) if isfile else os.path.isdir(v)):
            return v
        how = "set it with %s, env %s or the app's environment page" % (CLI_FLAGS[field], ENV_VARS[field])
        if field in ("gameplay_db", "config_db"):
            raise EnvError("%s not found (%s; source: %s). %s. Or %s."
                           % (field, v or "-", self.source(field), NEED_GAME_MSG, how))
        raise EnvError("%s not found (%s; source: %s): %s" % (field, v or "-", self.source(field), how))

    # ---------------------------------------------------------------- convenience
    game_dir = property(lambda s: s.get("game_dir"))
    mods_dir = property(lambda s: s.get("mods_dir"))
    workshop_dir = property(lambda s: s.get("workshop_dir"))
    user_dir = property(lambda s: s.get("user_dir"))
    gameplay_db = property(lambda s: s.get("gameplay_db"))
    config_db = property(lambda s: s.get("config_db"))

    def game_path(self, *rel):
        return os.path.join(self.require("game_dir"), *rel)

    def logs_dir(self):
        u = self.get("user_dir")
        return os.path.join(u, "Logs") if u else ""

    def mods_sqlite(self):
        u = self.get("user_dir")
        return os.path.join(u, "Mods.sqlite") if u else ""

    def localization_db(self):
        u = self.get("user_dir")
        return os.path.join(u, "Cache", "DebugLocalization.sqlite") if u else ""

    def saves_dir(self):
        m = self.get("mods_dir")
        base = os.path.dirname(m) if m else os.path.join(documents_dir(), "My Games", CIV6_DIRNAME)
        return os.path.join(base, "Saves")

    def app_options(self):
        u = self.get("user_dir")
        return os.path.join(u, "AppOptions.txt") if u else ""

    def bin_dir(self):
        """Base\\Binaries\\Win64Steam (Steam) or Win64EOS (Epic): HavokScript_FinalRelease.dll and friends."""
        g = self.require("game_dir")
        for b in BIN_DIRS:
            if os.path.isfile(os.path.join(g, b, "HavokScript_FinalRelease.dll")):
                return os.path.join(g, b)
        raise EnvError("HavokScript_FinalRelease.dll not found under %s\\Base\\Binaries" % g)

    def gamecore_dll(self):
        p = self.game_path(GAMECORE_REL)
        if not os.path.isfile(p):
            raise EnvError("%s not found: Civilization VI: Gathering Storm (DLC Expansion2) is required" % p)
        return p

    def find_mod(self, guid=None, folder=None, workshop_id=None):
        """Directory of a mod: Workshop item <workshop_id>, Mods\\<folder>, else any folder under Mods / Workshop
        whose *.modinfo declares <Mod id="guid">. '' when absent. Read-only."""
        key = (guid or "").lower(), folder, workshop_id
        if key in self._mod_cache:
            return self._mod_cache[key]
        ws, md = self.get("workshop_dir"), self.get("mods_dir")
        hit = ""
        if workshop_id and ws and os.path.isdir(os.path.join(ws, workshop_id)):
            hit = os.path.join(ws, workshop_id)
        elif folder and md and os.path.isdir(os.path.join(md, folder)):
            hit = os.path.join(md, folder)
        elif guid:
            rx = re.compile(r'<Mod\b[^>]*\bid="\{?%s\}?"' % re.escape(guid.lower()), re.I)
            for top in (md, ws):
                if not top or not os.path.isdir(top):
                    continue
                for d in sorted(os.listdir(top), key=str.lower):
                    for mi in sorted(glob.glob(os.path.join(top, d, "*.modinfo"))):
                        try:
                            with open(mi, encoding="utf-8-sig", errors="replace") as f:
                                if rx.search(f.read(4096)):
                                    hit = os.path.join(top, d)
                                    break
                        except OSError:
                            pass
                    if hit:
                        break
                if hit:
                    break
        self._mod_cache[key] = hit
        return hit

    def hid_dir(self):
        return self.find_mod(HID_GUID, HID_FOLDER)

    def hid_maps_dir(self):
        h = self.hid_dir()
        if not h or not os.path.isdir(os.path.join(h, "Maps")):
            raise EnvError("Harmony in Diversity (%s, mod id %s) not found in Mods (%s) or Workshop (%s)"
                           % (HID_FOLDER, HID_GUID, self.get("mods_dir") or "-", self.get("workshop_dir") or "-"))
        return os.path.join(h, "Maps")

    def child_environ(self, base=None):
        """os.environ + AUTOCIV_* for every resolved field: child processes resolve exactly the same values."""
        e = dict(os.environ if base is None else base)
        for k, v in self.values().items():
            if v:
                e[ENV_VARS[k]] = v
        return e

    def describe(self):
        self._resolve()
        return {k: {"value": self._values[k], "source": self._sources[k]} for k in FIELDS}


_CURRENT = None


def current():
    global _CURRENT
    if _CURRENT is None:
        _CURRENT = Env()
    return _CURRENT


def configure(**explicit):
    """Set explicit values (step 1) for this process; resets the cached resolution."""
    global _CURRENT
    old = dict(current()._explicit) if _CURRENT is not None else {}
    old.update({k: v for k, v in explicit.items() if v})
    _CURRENT = Env(explicit=old)
    return _CURRENT


def add_cli_args(ap, fields=FIELDS):
    g = ap.add_argument_group("locations (default: env AUTOCIV_*, then %s\\config.json, then auto-detection)"
                              % ("%" + "APPDATA%\\AutoCivRoller"))
    for k in fields:
        g.add_argument(CLI_FLAGS[k], dest="env_" + k, default=None, metavar="PATH")
    return ap


def apply_cli_args(a):
    vals = {k: getattr(a, "env_" + k, None) for k in FIELDS}
    if any(vals.values()):
        return configure(**vals)
    return current()


def cli_args_for(e=None):
    """[--game-dir X, ...] for every resolved field (to start a child with exactly these values)."""
    e = e or current()
    out = []
    for k, v in e.values().items():
        if v:
            out += [CLI_FLAGS[k], v]
    return out


# ====================================================================== databases: fingerprint + snapshot
def sha256_file(path, _cache={}):
    st = os.stat(path)
    key = (os.path.normcase(os.path.abspath(path)), st.st_size, st.st_mtime_ns)
    if key not in _cache:
        h = hashlib.sha256()
        with open(path, "rb") as f:
            for b in iter(lambda: f.read(1 << 20), b""):
                h.update(b)
        _cache[key] = h.hexdigest()
    return _cache[key]


def db_info(path):
    """{path, size, mtime, sha256} of a database file (meta.json: which data a run used)."""
    if not path or not os.path.isfile(path):
        return {"path": path, "missing": True}
    st = os.stat(path)
    info = {"path": os.path.abspath(path), "size": st.st_size,
            "mtime": time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(st.st_mtime)), "sha256": sha256_file(path)}
    side = os.path.join(os.path.dirname(path), "snapshot.json")
    if os.path.isfile(side):
        try:
            with open(side, encoding="utf-8") as f:
                info["snapshot_of"] = json.load(f).get("sources")
        except (OSError, ValueError):
            pass
    return info


def ro_uri(path):
    """'file:<path>?mode=ro' for sqlite3.connect(..., uri=True). The characters that are special in a URI
    (% ? #) are escaped: a home, user or game folder may contain them (C:/Users/A#B/...)."""
    p = os.fspath(path).replace("%", "%25").replace("?", "%3f").replace("#", "%23")
    return "file:%s?mode=ro" % p


def connect_ro(path, **kw):
    """Read-only sqlite connection to a file path (ro_uri)."""
    return sqlite3.connect(ro_uri(path), uri=True, **kw)


def _backup(src, dst):
    tmp = dst + ".tmp"
    if os.path.exists(tmp):
        os.remove(tmp)
    s = connect_ro(src)
    d = sqlite3.connect(tmp)
    try:
        s.backup(d)
    finally:
        d.close()
        s.close()
    os.replace(tmp, dst)


def snapshot_dbs(e=None, root=None):
    """Copy the gameplay + configuration DBs into <root or HOME\\db_snapshots>\\<hash>\\ (deduplicated by content
    of the source files) and return {"gameplay_db", "config_db", "dir", "fingerprint", "sources"}. The copies are
    made with sqlite's online backup (consistent even if the game writes at that moment)."""
    e = e or current()
    g, c = e.require("gameplay_db"), e.require("config_db")
    fp = hashlib.sha256((sha256_file(g) + sha256_file(c)).encode()).hexdigest()
    root = root or os.path.join(home_dir(), "db_snapshots")
    d = os.path.join(root, fp[:16])
    out = {"gameplay_db": os.path.join(d, "DebugGameplay.sqlite"), "config_db": os.path.join(d, "DebugConfiguration.sqlite"),
           "dir": d, "fingerprint": fp}
    side = os.path.join(d, "snapshot.json")
    if os.path.isfile(side) and os.path.isfile(out["gameplay_db"]) and os.path.isfile(out["config_db"]):
        with open(side, encoding="utf-8") as f:
            out["sources"] = json.load(f).get("sources")
        return out
    os.makedirs(d, exist_ok=True)
    srcs = {}
    for k, src in (("gameplay_db", g), ("config_db", c)):
        st = os.stat(src)
        srcs[k] = {"path": src, "size": st.st_size, "sha256": sha256_file(src),
                   "mtime": time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(st.st_mtime))}
        _backup(src, out[k])
    # the source may have been rewritten while we copied: then the hash no longer names the content
    if sha256_file(g) != srcs["gameplay_db"]["sha256"] or sha256_file(c) != srcs["config_db"]["sha256"]:
        raise EnvError("the game rewrote its cache databases while they were being copied; try again")
    with open(side + ".tmp", "w", encoding="utf-8") as f:
        json.dump({"created": time.strftime("%Y-%m-%d %H:%M:%S"), "fingerprint": fp, "sources": srcs}, f, indent=1)
    os.replace(side + ".tmp", side)
    out["sources"] = srcs
    return out


if __name__ == "__main__":
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    import argparse
    ap = argparse.ArgumentParser(description="Show the resolved engine locations")
    add_cli_args(ap)
    ap.add_argument("--snapshot", action="store_true", help="also snapshot the cache DBs into the app home")
    a = ap.parse_args()
    e = apply_cli_args(a)
    d = e.describe()
    d["derived"] = {"hid_dir": e.hid_dir(), "logs_dir": e.logs_dir(), "saves_dir": e.saves_dir()}
    if a.snapshot:
        d["snapshot"] = snapshot_dbs(e)
    print(json.dumps(d, indent=1, ensure_ascii=False))
