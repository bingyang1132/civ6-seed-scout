"""Build the distributable Civ6 Seed Scout (刷图器) folder + ZIP from a source tree and the LOCAL Python install.

    python tools\\build_seedscout.py [--version 0.5.2] [--no-zip] [--skip-launcher] [--from-public [DIR]]

Source tree: the tree this script lives in. Two layouts are recognised: the public repository (engine under
seedscout\\mapgen, seedscout\\luahost, seedscout\\native) and the development layout (mapgen\\, luahost\\,
native\\ at the top). --from-public takes the engine, launcher and package texts from a generated public tree
instead (default public\\civ6-seed-scout, written by tools\\make_public.py), so the shipped .py files are the
public ones; the output still goes to this tree's dist\\.

Output: dist\\Civ6SeedScout\\ and dist\\Civ6SeedScout-<version>-win64.zip (prints the sizes and the sha256).

    Civ6SeedScout\\SeedScout.exe       launcher (tools\\launcher\\SeedScout.c, built here with MSVC 2022 x64)
    Civ6SeedScout\\SeedScout.bat       fallback launcher (same environment, no job object)
    Civ6SeedScout\\runtime\\           private CPython (copied from the Python running this script: python.exe,
                                       python3*.dll, vcruntime140*.dll, DLLs\\, Lib\\ without test/tk/idle/...,
                                       site-packages: numpy + Pillow only) + python3XX._pth (isolated sys.path)
    Civ6SeedScout\\engine\\mapgen\\     the engine + web app, runtime files only (ENGINE_* rules below)
    Civ6SeedScout\\engine\\luahost\\hks.py, engine\\native\\gamecore_host.py
    Civ6SeedScout\\README.txt, LICENSE.txt, THIRD_PARTY_NOTICES.txt, licenses\\

Nothing is downloaded. Requirements: Python 3.12 x64 with numpy and Pillow installed (the runtime is copied from
it), MSVC 2022 Build Tools (launcher; mapgen\\cext\\_mgfast is rebuilt if its .pyd is missing or older than the C
source). The script finishes with a content audit (no game files, DBs, captures, personal paths).
"""
import argparse
import compileall
import fnmatch
import os
import re
import shutil
import subprocess
import sys
import time
import zipfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DIST = os.path.join(ROOT, "dist")
OUT = os.path.join(DIST, "Civ6SeedScout")
SRC = ROOT            # tree that provides tools\launcher and tools\dist_files
ENGINE_ROOT = ROOT    # directory that holds mapgen\, luahost\, native\
MAPGEN = os.path.join(ENGINE_ROOT, "mapgen")


def set_source(tree):
    """Use `tree` (public or development layout) as the source of the engine, launcher and package texts."""
    global SRC, ENGINE_ROOT, MAPGEN
    tree = os.path.abspath(tree)
    pub = os.path.join(tree, "seedscout")
    SRC = tree
    ENGINE_ROOT = pub if os.path.isdir(os.path.join(pub, "mapgen")) else tree
    MAPGEN = os.path.join(ENGINE_ROOT, "mapgen")
    if not os.path.isfile(os.path.join(MAPGEN, "session.py")):
        raise SystemExit("no engine found in %s" % tree)


set_source(ROOT)
VCVARS = os.path.join(os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)"),
                      r"Microsoft Visual Studio\2022\BuildTools\VC\Auxiliary\Build\vcvars64.bat")

# ------------------------------------------------------------------ engine: what is shipped (relative to ENGINE_ROOT)
ENGINE_FILES = [
    # map generator (session + natives), bulk roller, environment resolver
    "mapgen/env.py", "mapgen/session.py", "mapgen/prelude.lua", "mapgen/areas.py", "mapgen/setters.py",
    "mapgen/stamp_continents.py", "mapgen/natives_misc.py", "mapgen/features.py", "mapgen/rivers.py",
    "mapgen/gameinfo.py", "mapgen/rng.py", "mapgen/world.py", "mapgen/players.py", "mapgen/startpos.py",
    "mapgen/improvements.py", "mapgen/eastl_sort.py", "mapgen/nativefrac.py", "mapgen/fastcall.py",
    "mapgen/postpass.py", "mapgen/roll.py", "mapgen/render.py", "mapgen/mapopts.py", "mapgen/gamemodes.py", "mapgen/playersetup.py",
    "mapgen/procerr.py",
    # game setup (random players)
    "mapgen/setup/resolve_players.py", "mapgen/setup/config_sources.py", "mapgen/setup/leader_values.py",
    "mapgen/setup/keycs.py",
    # capture comparison (app: one-click validation / import)
    "mapgen/capture/compare_capture.py", "mapgen/capture/compare_with_game.py", "mapgen/capture/mapdump_format.py",
    "mapgen/capture/collect.py", "mapgen/capture/players_from_log.py",
    "mapgen/capture/MapDump/MapDump.lua", "mapgen/capture/MapDump/MapDump.modinfo",
    "mapgen/capture/MapDump/MapDump_UI.lua", "mapgen/capture/MapDump/MapDump_UI.xml",
    # Lua VM host and GameCore host (load the user's own game DLLs at run time)
    "luahost/hks.py", "native/gamecore_host.py",
]
ENGINE_GLOBS = [  # (dir, pattern) non-recursive
    ("mapgen/scout", "*.py"), ("mapgen/scout", "filter_example.json"), ("mapgen/scout", "key_city_states.json"),
    ("mapgen/app", "*.py"), ("mapgen/app/static", "*"),
]
ENGINE_EXCLUDE = ["mapgen/scout/l10n_zh.json"]    # built per machine from the user's game/mod text files
CEXT_GLOB = ("mapgen/cext", "_mgfast*.pyd")

# ------------------------------------------------------------------ runtime
RUNTIME_ROOT_FILES = ["python.exe", "python3.dll", "python312.dll", "vcruntime140.dll", "vcruntime140_1.dll"]
DLLS_EXCLUDE = ["_tkinter.pyd", "tcl86t.dll", "tk86t.dll", "_test*.pyd", "_ctypes_test.pyd", "xxlimited*.pyd",
                "*.ico", "python_lib.cat", "_msi.pyd", "winsound.pyd"]
LIB_EXCLUDE_DIRS = {"test", "tests", "idlelib", "tkinter", "turtledemo", "ensurepip", "lib2to3", "venv",
                    "__pycache__", "site-packages", "pydoc_data", "msilib", "Tools"}
LIB_EXCLUDE_FILES = ["turtle.py", "*.exe", "*.pdb"]
SITE_PACKAGES = ["numpy", "numpy.libs", "numpy-*.dist-info", "PIL", "pillow.libs", "pillow-*.dist-info"]
SITE_EXCLUDE_DIRS = {"tests", "__pycache__", "testing", "f2py", "_pyinstaller", "typing"}
SITE_EXCLUDE_FILES = ["*.pyi", "*.pxd", "*.h", "*.c", "*.lib", "*.a"]

# ------------------------------------------------------------------ audit: must never be in the package
FORBIDDEN_NAMES = ["*.sqlite", "*.Civ6Save", "l10n_zh.json", "leader_values_default.json", "capture.json",
                   "*.modinfo.bak", "HavokScript*.dll", "GameCore*.dll", "CivilizationVI*.exe", "*.i64", "*.idb",
                   "*.gpr", "raw.log", "Lua.log", "Modding.log", "GameCoreAppConfig.log"]
FORBIDDEN_DIRS = ["decomp", "captures", "logs_archive", "symbols", "idb", "db", "out", "baseline"]
def _personal_rx():
    """Strings that identify this build machine: user name, repo path, detected game / Mods / Workshop paths and
    any absolute C:\\Users\\<name> path. Derived at build time so that no personal value is stored here."""
    words = {os.environ.get("USERNAME", ""), ROOT, SRC}
    try:
        sys.path.insert(0, MAPGEN)
        import env as engine_env
        e = engine_env.current()
        for k in ("game_dir", "mods_dir", "workshop_dir", "user_dir"):
            v = e.get(k)
            if v:
                words.add(os.path.dirname(v) if k == "game_dir" else v)
    except Exception as ex:  # noqa: BLE001
        log("audit: env detection failed (%s); checking the user name and repo path only" % ex)
    alts = []
    for w in sorted(x for x in words if x and len(x) >= 4):
        alts.append(re.escape(w))
        alts.append(re.escape(w.replace("\\", "\\\\")))
        alts.append(re.escape(w.replace("\\", "/")))
    alts.append(r"[A-Z]:\\{1,2}Users\\{1,2}(?!%|<|\{)\w")
    return re.compile("|".join(alts), re.I)


def log(*a):
    print(*a, flush=True)


def copy(src, dst):
    os.makedirs(os.path.dirname(dst), exist_ok=True)
    shutil.copy2(src, dst)


def matches(name, pats):
    return any(fnmatch.fnmatch(name.lower(), p.lower()) for p in pats)


def copytree_filtered(src, dst, ex_dirs, ex_files):
    n = 0
    for root, dirs, files in os.walk(src):
        dirs[:] = [d for d in dirs if d not in ex_dirs]
        for f in files:
            if matches(f, ex_files) or f.endswith((".pyc", ".pyo")):
                continue
            copy(os.path.join(root, f), os.path.join(dst, os.path.relpath(os.path.join(root, f), src)))
            n += 1
    return n


def run_vcvars(cmd, cwd):
    if not os.path.isfile(VCVARS):
        raise SystemExit("MSVC 2022 Build Tools not found (%s)" % VCVARS)
    full = 'call "%s" >nul && %s' % (VCVARS, cmd)
    # one command STRING: a list would make Python escape the inner quotes as \" which cmd.exe does not understand
    p = subprocess.run('cmd /d /s /c "%s"' % full, cwd=cwd, capture_output=True, text=True, errors="replace")
    if p.returncode != 0:
        raise SystemExit("build failed:\n%s\n%s" % (p.stdout[-3000:], p.stderr[-3000:]))
    return p.stdout


# ------------------------------------------------------------------ steps
def build_launcher(dst):
    src = os.path.join(SRC, "tools", "launcher", "SeedScout.c")
    obj = os.path.join(DIST, "_build")
    os.makedirs(obj, exist_ok=True)
    exe = os.path.join(obj, "SeedScout.exe")
    if not os.path.isfile(VCVARS):
        log("WARNING: MSVC 2022 Build Tools not found (%s): SeedScout.exe NOT built; the package only has "
            "SeedScout.bat. Install the Build Tools (C++ workload) and rebuild." % VCVARS)
        return False
    run_vcvars('cl /nologo /utf-8 /O2 /W4 /DUNICODE /D_UNICODE /Fo"%s\\\\" /Fe"%s" "%s" /link /NOLOGO '
               '/SUBSYSTEM:CONSOLE kernel32.lib user32.lib' % (obj, exe, src), obj)
    copy(exe, os.path.join(dst, "SeedScout.exe"))
    log("launcher: SeedScout.exe (%d bytes)" % os.path.getsize(exe))
    return True


def ensure_cext():
    c = os.path.join(MAPGEN, "cext", "_mgfast.c")
    pyds = [os.path.join(MAPGEN, "cext", f) for f in os.listdir(os.path.join(MAPGEN, "cext"))
            if fnmatch.fnmatch(f, "_mgfast*.pyd")]
    want = "_mgfast" + __import__("sysconfig").get_config_var("EXT_SUFFIX")
    if not any(os.path.basename(p) == want and os.path.getmtime(p) >= os.path.getmtime(c) for p in pyds):
        log("building mapgen\\cext\\%s" % want)
        p = subprocess.run(["cmd", "/d", "/c", os.path.join(MAPGEN, "cext", "build.bat")], capture_output=True,
                           text=True, errors="replace")
        if p.returncode == 0 and not os.path.isfile(os.path.join(MAPGEN, "cext", want)):
            raise SystemExit("cext build did not produce " + want)
        if p.returncode != 0:
            raise SystemExit("cext build failed:\n" + p.stdout[-2000:] + p.stderr[-2000:])
    return want


def build_runtime(dst):
    base = sys.base_prefix
    rt = os.path.join(dst, "runtime")
    for f in RUNTIME_ROOT_FILES:
        copy(os.path.join(base, f), os.path.join(rt, f))
    n = 0
    for f in os.listdir(os.path.join(base, "DLLs")):
        if not matches(f, DLLS_EXCLUDE):
            copy(os.path.join(base, "DLLs", f), os.path.join(rt, "DLLs", f))
            n += 1
    n += copytree_filtered(os.path.join(base, "Lib"), os.path.join(rt, "Lib"), LIB_EXCLUDE_DIRS, LIB_EXCLUDE_FILES)
    sp = os.path.join(base, "Lib", "site-packages")
    for name in os.listdir(sp):
        if matches(name, SITE_PACKAGES):
            s = os.path.join(sp, name)
            if os.path.isdir(s):
                n += copytree_filtered(s, os.path.join(rt, "Lib", "site-packages", name), SITE_EXCLUDE_DIRS,
                                       SITE_EXCLUDE_FILES if not name.endswith(".dist-info") else [])
    # isolated sys.path: no PYTHONPATH / registry / user site; the script dir is not added (engine scripts put
    # their own directory on sys.path)
    ver = "python%d%d" % sys.version_info[:2]
    with open(os.path.join(rt, ver + "._pth"), "w", encoding="ascii") as f:
        f.write("Lib\nDLLs\nLib\\site-packages\nimport site\n")
    log("runtime: Python %s from %s (%d files)" % (sys.version.split()[0], base, n))
    return rt


def build_engine(dst, pyd):
    eng = os.path.join(dst, "engine")
    files = list(ENGINE_FILES)
    for d, pat in ENGINE_GLOBS:
        for f in sorted(os.listdir(os.path.join(ENGINE_ROOT, d))):
            if os.path.isfile(os.path.join(ENGINE_ROOT, d, f)) and fnmatch.fnmatch(f, pat):
                files.append(d + "/" + f)
    files.append("mapgen/cext/" + pyd)
    files = [f for f in files if f not in ENGINE_EXCLUDE]
    for f in files:
        src = os.path.join(ENGINE_ROOT, *f.split("/"))
        if not os.path.isfile(src):
            raise SystemExit("missing engine file: " + f)
        copy(src, os.path.join(eng, *f.split("/")))
    log("engine: %d files from %s" % (len(files), ENGINE_ROOT))
    return files


def write_docs(dst, version):
    tools = os.path.join(SRC, "tools", "dist_files")
    for f in ("README.txt", "LICENSE.txt", "THIRD_PARTY_NOTICES.txt", "SeedScout.bat"):
        with open(os.path.join(tools, f), encoding="utf-8") as fh:
            txt = fh.read().replace("{VERSION}", version).replace("{PYVER}", sys.version.split()[0])
        # .bat must be ANSI-safe; text files keep UTF-8 with BOM so Notepad shows Chinese correctly
        enc = "ascii" if f.endswith(".bat") else "utf-8-sig"
        with open(os.path.join(dst, f), "w", encoding=enc, newline="\r\n") as fh:
            fh.write(txt)
    lic = os.path.join(dst, "licenses")
    base = sys.base_prefix
    copy(os.path.join(base, "LICENSE.txt"), os.path.join(lic, "Python-LICENSE.txt"))
    sp = os.path.join(base, "Lib", "site-packages")
    for name in os.listdir(sp):
        if fnmatch.fnmatch(name, "numpy-*.dist-info") or fnmatch.fnmatch(name, "pillow-*.dist-info"):
            src = os.path.join(sp, name, "licenses")
            if os.path.isdir(src):
                shutil.copytree(src, os.path.join(lic, name.split("-")[0]), dirs_exist_ok=True)


def precompile(dst):
    # stdlib + site-packages: unchecked-hash pycs (never revalidated, valid after unzip whatever the timestamps);
    # engine: checked-hash (an edited .py is still picked up)
    rt = os.path.join(dst, "runtime", "Lib")
    compileall.compile_dir(rt, quiet=2, workers=0, invalidation_mode=__import__("py_compile").PycInvalidationMode.UNCHECKED_HASH)
    compileall.compile_dir(os.path.join(dst, "engine"), quiet=2, workers=0,
                           invalidation_mode=__import__("py_compile").PycInvalidationMode.CHECKED_HASH)


def audit(dst):
    bad = []
    PERSONAL_RX = _personal_rx()
    for root, dirs, files in os.walk(dst):
        rel = os.path.relpath(root, dst)
        parts = rel.replace("\\", "/").split("/")
        if parts[0] == "engine" and any(p in FORBIDDEN_DIRS for p in parts[1:]):
            bad.append("forbidden dir " + rel)
        for f in files:
            p = os.path.join(root, f)
            if matches(f, FORBIDDEN_NAMES):
                bad.append("forbidden file " + os.path.relpath(p, dst))
            if parts[0] in ("engine", ".") and f.lower().endswith((".py", ".lua", ".json", ".txt", ".html", ".js",
                                                                   ".css", ".bat", ".md", ".xml", ".modinfo")):
                with open(p, encoding="utf-8", errors="replace") as fh:
                    for k, line in enumerate(fh, 1):
                        if PERSONAL_RX.search(line):
                            bad.append("personal path in %s:%d: %s" % (os.path.relpath(p, dst), k, line.strip()[:120]))
    if bad:
        raise SystemExit("AUDIT FAILED:\n  " + "\n  ".join(bad))
    log("audit: OK (no game files, databases, captures, development artefacts or personal paths)")


def make_zip(dst, version):
    z = os.path.join(DIST, "Civ6SeedScout-%s-win64.zip" % version)
    if os.path.exists(z):
        os.remove(z)
    with zipfile.ZipFile(z, "w", zipfile.ZIP_DEFLATED, compresslevel=9) as zf:
        for root, dirs, files in os.walk(dst):
            dirs.sort()
            for f in sorted(files):
                p = os.path.join(root, f)
                zf.write(p, os.path.join("Civ6SeedScout", os.path.relpath(p, dst)))
    return z


def dir_size(d):
    return sum(os.path.getsize(os.path.join(r, f)) for r, _, fs in os.walk(d) for f in fs)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--version", default="0.5.2")
    ap.add_argument("--no-zip", action="store_true")
    ap.add_argument("--skip-launcher", action="store_true", help="keep an already built dist\\_build\\SeedScout.exe")
    ap.add_argument("--from-public", nargs="?", const=os.path.join(ROOT, "public", "civ6-seed-scout"), default=None,
                    metavar="DIR", help="take the engine, launcher and texts from this public tree "
                                        "(default public\\civ6-seed-scout, see tools\\make_public.py)")
    ap.add_argument("--allow-no-exe", action="store_true", help="package without SeedScout.exe if it cannot be built")
    a = ap.parse_args()
    if a.from_public:
        set_source(a.from_public)
    if sys.version_info[:2] != (3, 12) or sys.maxsize < 2 ** 32:
        raise SystemExit("run this with the 64-bit Python 3.12 whose runtime is to be bundled")
    t0 = time.time()
    if os.path.isdir(OUT):
        shutil.rmtree(OUT)
    os.makedirs(OUT)
    log("source: %s (engine %s)" % (SRC, ENGINE_ROOT))
    if a.skip_launcher and os.path.isfile(os.path.join(DIST, "_build", "SeedScout.exe")):
        copy(os.path.join(DIST, "_build", "SeedScout.exe"), os.path.join(OUT, "SeedScout.exe"))
    else:
        build_launcher(OUT)
    if not os.path.isfile(os.path.join(OUT, "SeedScout.exe")) and not a.allow_no_exe:
        raise SystemExit("SeedScout.exe missing (install the MSVC 2022 Build Tools, or pass --allow-no-exe)")
    pyd = ensure_cext()
    build_runtime(OUT)
    build_engine(OUT, pyd)
    write_docs(OUT, a.version)
    audit(OUT)
    precompile(OUT)
    log("folder: %s  %.1f MB" % (OUT, dir_size(OUT) / 2 ** 20))
    if not a.no_zip:
        z = make_zip(OUT, a.version)
        h = __import__("hashlib").sha256()
        with open(z, "rb") as fh:
            for blk in iter(lambda: fh.read(1 << 20), b""):
                h.update(blk)
        log("zip:    %s  %.1f MB (%d bytes)  sha256 %s" % (z, os.path.getsize(z) / 2 ** 20, os.path.getsize(z),
                                                         h.hexdigest()))
    log("done in %.0f s" % (time.time() - t0))


if __name__ == "__main__":
    main()
