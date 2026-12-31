"""Per-machine saved state: <HOME>/config.json (HOME = env AUTOCIV_ROLLER_HOME or %APPDATA%\\AutoCivRoller).

{
  "version": 1,
  "paths":   {field: "" | manual path}     "" = use the auto-detected value (see detect.CHECKS for fields)
  "mods":    {"mode": "auto" | "off" | "custom", "custom": {registry key: true/false}}
  "engine":  "roll" | "local"               engine for NEW runs (default roll = mapgen/roll.py, when available)
  "workers": int                            parallel maps
  "last_request": {...}                     the request form as last submitted
  "presets": {name: request form}
  "auto_check": bool                        自动抽检 (autocheck.py)
}
Writes are atomic (temp file + replace). Unknown keys are kept.
Favourites live in their own file <HOME>/favorites.json (favorites.py), not here.
"""
import copy
import json
import os
import threading

import paths
from detect import CHECKS

DEFAULTS = {"version": 1, "paths": {k: "" for k in CHECKS}, "mods": {"mode": "auto", "custom": {}}, "engine": "roll",
            "workers": max(1, min(4, (os.cpu_count() or 2) - 1)), "last_request": None, "presets": {},
            "auto_check": True}
_lock = threading.Lock()


def _merge(base, over):
    out = copy.deepcopy(base)
    for k, v in (over or {}).items():
        if isinstance(v, dict) and isinstance(out.get(k), dict) and k != "presets":
            out[k] = _merge(out[k], v)
        else:
            out[k] = v
    return out


def load(path=None):
    path = path or paths.config_path()
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
        if not isinstance(data, dict):
            data = {}
    except (OSError, ValueError):
        data = {}
    return _merge(DEFAULTS, data)


def save(cfg, path=None):
    path = path or paths.config_path()
    with _lock:
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(cfg, f, ensure_ascii=False, indent=1)
        os.replace(tmp, path)
    return path


def validate_path_value(field, value):
    """Server-side check of a manual path: must be a str, absolute, no NUL / newline, not a UNC/device path."""
    if field not in CHECKS:
        raise ValueError("未知字段 %s" % field)
    if value in (None, ""):
        return ""
    if not isinstance(value, str) or len(value) > 1000 or any(c in value for c in "\0\r\n\"<>|*?"):
        raise ValueError("路径包含非法字符")
    v = os.path.normpath(value.strip())
    if not os.path.isabs(v):
        raise ValueError("请填写绝对路径")
    if v.startswith("\\\\"):
        raise ValueError("不支持网络路径（\\\\server\\share）和设备路径")
    if field == "python_exe" and not v.lower().endswith(".exe"):
        raise ValueError("Python 应指向 python.exe")
    return v


MOD_MODES = ("auto", "off", "custom")


def validate_mods(m, known_keys):
    if not isinstance(m, dict) or m.get("mode") not in MOD_MODES:
        raise ValueError("模组模式应为 auto / off / custom")
    custom = m.get("custom") or {}
    if not isinstance(custom, dict) or any(k not in known_keys or not isinstance(v, bool) for k, v in custom.items()):
        raise ValueError("模组开关无效")
    return {"mode": m["mode"], "custom": custom}
