"""Locations of the app itself, the engine and the per-machine state. No machine-specific path is hard-coded:

  APP_DIR      this package's directory (static files live in APP_DIR/static)
  ENGINE_DIR   the mapgen directory (session.py, setup/, scout/, capture/). Default: the parent of APP_DIR;
               overridable by env AUTOCIV_ENGINE_DIR or config "engine_dir".
  HOME         per-machine state: env AUTOCIV_ROLLER_HOME, else %APPDATA%\\AutoCivRoller
               (config.json, runs\\, validations\\, db_snapshots\\, cache\\). Same rule as the engine
               (mapgen/env.py home_dir, the one implementation).
"""
import os
import sys

APP_DIR = os.path.dirname(os.path.abspath(__file__))
STATIC_DIR = os.path.join(APP_DIR, "static")
_ENGINE_PKG = os.path.dirname(APP_DIR)          # mapgen/ (env.py lives there)
if _ENGINE_PKG not in sys.path:
    sys.path.append(_ENGINE_PKG)
import env as engine_env  # noqa: E402


def default_engine_dir():
    return os.environ.get("AUTOCIV_ENGINE_DIR") or os.path.dirname(APP_DIR)


def home_dir():
    return engine_env.home_dir()


def config_path():
    return os.path.join(home_dir(), "config.json")


def is_within(path, root):
    """True if `path` (resolved) is inside `root` (resolved). Both must be non-empty."""
    if not path or not root:
        return False
    p = os.path.normcase(os.path.realpath(path))
    r = os.path.normcase(os.path.realpath(root))
    return p == r or p.startswith(r.rstrip("\\/") + os.sep)
