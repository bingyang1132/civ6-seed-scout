"""Post-mapgen gameplay scripts ("postpass").

In the real game every mod's AddGameplayScripts file is loaded into the gameplay Lua context when a game
starts, in the order the modding framework registered them (Modding.log "GameplayScripts - Registering ...",
same order as their prints in Lua.log). That happens after GenerateMap() in the same process, and the map
RNG is NOT reseeded in between, so a gameplay script that draws TerrainBuilder.GetRandomNumber continues the
map stream where GenerateMap left it. Some mods change the map there (Sukritact's Oceans: kelp + sea
resources). This module runs such scripts offline, in the same World / Havok state / RNG as the map script,
each in a FRESH global environment (the game gives every gameplay script its own context; only Game
properties and ExposedMembers are shared).

Registry: POSTPASS_MODS (one entry per supported map-affecting mod). Selection (session.py --post-mods):
  auto (default)  per entry: (1) if a Modding.log of the game is known: run iff the entry's script was
                  registered there; (2) else if an enabled-mod list is known (capture.json ui.enabled_mods /
                  --mod-list): run iff the mod id is in it and its game-mode criterion holds (when the
                  game parameters are known); (3) else run iff the mod is present on disk.
  none            run nothing
  id,id,...       run exactly these registry entries (key, GUID or Workshop id), in registry order
The rule that fired is recorded per entry in meta.json["postpass"].
Phases: (1) every selected script is loaded in registration order (Suk does its work here); (2) then the
engine's new-game LuaEvents (NEW_GAME_LUA_EVENTS: NewGameInitialized) are fired, handlers in Add order
(BD - Wetlands' AddSwamp). Events.* handlers are recorded but never fired (game-core events are not modelled).
HID scripts that go with an entry ("hid_before"): newer HID builds ship a gameplay script of their own that the
game runs before the mod's script (hid_scripts()). It is not an entry: it follows the entry it belongs to, so the
selection above and stored lists such as "suk_oceans" keep their meaning on every HID build.
KNOWN_UNSUPPORTED lists map-affecting mods found in the user's mod set that are NOT modelled; when they are
enabled (or, without a mod list, present on disk) they are listed in meta.json["postpass"]
["unsupported_map_affecting_mods"] and a warning is printed.
"""
import json
import os
import re

import sys

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)
import env  # noqa: E402

HID_GUID = env.HID_GUID     # Harmony in Diversity (Civ6HarmonyInDiversity)

# One entry per supported mod. `order` = position in the game's gameplay-script registration order relative
# to the other entries (Modding.log of the captures: Suk_OceansMapGen.lua is the 12th of 93 registered
# scripts; none of the 11 before it draws from the map RNG or edits the map).
# `includes`: directories searched by include() before the common VFS dirs (the mod's own ImportFiles).
# The mod's folder ("root") is looked up at run time (env.find_mod: Workshop item, then a Mods folder holding the
# GUID), see mod_root().
# `hid_before`: scripts of the user's OWN HID folder that the game runs before `scripts`, under the same criteria;
# older HID builds do not have them and run exactly as before (hid_scripts()).
# `criteria`: game parameters (UI "Game.<id>") that the modinfo's ActionCriteria require.
POSTPASS_MODS = [
    {
        "key": "suk_oceans",
        "name": "Sukritact's Oceans",
        "guid": "4922ba47-61e1-4b15-9281-db996b14522d",
        "workshop_id": "2542898147",
        "scripts": ["Lua/Suk_OceansMapGen.lua"],
        # HID places kelp and sea resources itself since 2026-12-22 (cloud branch 24aa3c9); this script sets Suk's two
        # "already done" Game properties unless the map was not made by HID. DL.modinfo: LoadOrder -1000, criteria
        # Suk_Oceans_Rework_Expansion2 (= GAMEMODE_SUK_OCEANS 1), so it loads before every script of LoadOrder 0.
        "hid_before": ["ModSupport/SukOceans/HD_SkipSukMapGen.lua"],
        "includes": ["Lua"],
        "criteria": {"GAMEMODE_SUK_OCEANS": True},
        "order": 12,
    },
    {
        # Loads at position 27 of 93 (prints "Wetlands_FeatureGenerator.lua loaded", registers handlers only);
        # its AddSwamp() is a LuaEvents.NewGameInitialized handler, fired by the engine once after ALL gameplay
        # scripts have loaded (Lua.log: "Function AddSwamp initialized." right after the last script's prints).
        # With HID enabled, HID's ModSupport/WetLands/DL_Removes.sql deletes FEATURE_JNR_SWAMP and
        # FEATURE_FLOODPLAINS_TUNDRA, so g_FEATURE_SWAMP is nil and the first successful draw ends in
        # TerrainBuilder.SetFeatureType(plot, nil) -> luaL_checkinteger error: map-RNG draws, no map change.
        "key": "bd_wetlands",
        "name": "BD - Wetlands",
        "guid": "73b1478a-73bf-4907-8914-b1b5acca388b",
        "workshop_id": "2135724456",
        "scripts": ["Maps/Utility/Wetlands_FeatureGenerator.lua"],
        "includes": [],                 # no ImportFiles in its modinfo: include "MapEnums" -> HID's copy
        "criteria": {},
        "order": 27,
    },
]

# Map-affecting at game start, present in the user's mod set, NOT modelled (none left; format:
# {"key", "name", "guid", "workshop_id", "script", "note"}).
KNOWN_UNSUPPORTED = []

# LuaEvents fired by the engine after all gameplay scripts have loaded, in a NEW game only (no shipped or
# enabled-mod Lua raises them; Base/DLC scripts only .Add handlers). Handlers run in Add order.
NEW_GAME_LUA_EVENTS = ["NewGameInitialized"]



def vfs_tail():
    """Common include dirs of the gameplay VFS (files imported by enabled mods, then the game's own)."""
    e = env.current()
    return [e.game_path("DLC", "Expansion2", "Maps", "Utility"), e.game_path("Base", "Assets", "Maps", "Utility")]


def mod_root(e):
    """Folder of a registry entry's mod on this machine ('' when not installed)."""
    return env.current().find_mod(e.get("guid"), None, e.get("workshop_id"))


def hid_dir():
    return env.current().hid_dir()


def __getattr__(name):            # old module constants, now resolved at use time
    f = {"WORKSHOP": lambda: env.current().get("workshop_dir"), "MODS_DIR": lambda: env.current().get("mods_dir"),
         "HID_DIR": hid_dir, "GAME": lambda: env.current().require("game_dir"), "VFS_TAIL": vfs_tail}
    if name in f:
        return f[name]()
    raise AttributeError(name)


def _norm(s):
    return str(s).strip().lower()


def _entry_matches(e, token):
    t = _norm(token)
    return t in (_norm(e["key"]), _norm(e["guid"]), _norm(e.get("workshop_id", "")))


# ---------------------------------------------------------------------------------------- mod-list sources
def _parse_modding_log(path):
    """Gameplay scripts registered in the LAST 'Applying Components' block of a Modding.log (game order)."""
    with open(path, encoding="utf-8", errors="replace") as f:
        lines = f.read().splitlines()
    start = max((k for k, l in enumerate(lines) if "Modding Framework - Applying Components" in l), default=None)
    if start is None:
        return None
    out = []
    for l in lines[start:]:
        if "Finished Apply Components" in l:
            break
        m = re.search(r"GameplayScripts - Registering (.+)$", l)
        if m:
            out.append(m.group(1).strip().replace("\\", "/"))
    return out


def load_mod_info(source):
    """source: capture dir, capture.json, Modding.log, JSON file ({"enabled_mods": [...], "params": {...}} or
    a list of ids), or an inline comma list of ids. Returns dict(source, enabled_ids (set|None),
    params (dict|None), registered_scripts (list|None))."""
    info = {"source": source, "enabled_ids": None, "params": None, "registered_scripts": None}
    if source is None:
        return info
    p = str(source)
    if os.path.isdir(p):
        cj = os.path.join(p, "capture.json")
        if os.path.isfile(cj):
            info.update({k: v for k, v in load_mod_info(cj).items() if k != "source" and v is not None})
        ml = os.path.join(p, "logs", "Modding.log")
        if os.path.isfile(ml):
            info["registered_scripts"] = _parse_modding_log(ml)
            info["modding_log"] = ml
        return info
    if os.path.isfile(p):
        if p.lower().endswith(".log"):
            info["registered_scripts"] = _parse_modding_log(p)
            info["modding_log"] = p
            return info
        with open(p, encoding="utf-8") as f:
            d = json.load(f)
        if isinstance(d, list):
            info["enabled_ids"] = {_norm(x) for x in d}
            return info
        if "ui" in d or "gameplay" in d:            # collect.py capture.json
            ids, params = set(), {}
            for ctx in ("gameplay", "ui"):
                c = d.get(ctx) or {}
                for m in c.get("enabled_mods") or []:
                    mm = re.search(r"Id=([0-9A-Fa-f-]+)", str(m))
                    if mm:
                        ids.add(_norm(mm.group(1)))
                for k, v in (c.get("params") or {}).items():
                    if k.startswith("Game."):
                        params[k[5:]] = v.get("value") if isinstance(v, dict) else v
            info["enabled_ids"] = ids or None
            info["params"] = params or None
            return info
        info["enabled_ids"] = {_norm(x) for x in d.get("enabled_mods", [])} or None
        info["params"] = d.get("params")
        return info
    info["enabled_ids"] = {_norm(x) for x in p.split(",") if x.strip()}
    return info


def discover_mod_info(mod_list, players_path):
    """Explicit --mod-list wins; else the directory of a --players file if it is a capture directory."""
    if mod_list:
        return load_mod_info(mod_list)
    if players_path and os.path.isfile(str(players_path)):
        d = os.path.dirname(os.path.abspath(players_path))
        if os.path.isfile(os.path.join(d, "capture.json")):
            info = load_mod_info(d)
            info["source"] = d + " (directory of --players)"
            return info
    return load_mod_info(None)


def _script_registered(e, script, registered):
    want = (mod_root(e).replace("\\", "/").rstrip("/") + "/" + script).lower()
    return any(r.lower() == want or r.lower().endswith("/" + e["workshop_id"] + "/" + script.lower())
               for r in registered)


def _hid_registers(root, script):
    """True when HID's modinfo lists `script` in an AddGameplayScripts action (a file that is merely shipped is
    not run by the game)."""
    for name in sorted(os.listdir(root)):
        if not name.lower().endswith(".modinfo"):
            continue
        with open(os.path.join(root, name), encoding="utf-8-sig", errors="replace") as f:
            txt = re.sub(r"<!--.*?-->", "", f.read(), flags=re.S)
        for block in re.findall(r"<AddGameplayScripts\b.*?</AddGameplayScripts>", txt, re.S):
            files = re.findall(r"<File\b[^>]*>\s*(.*?)\s*</File>", block, re.S)
            if any(x.replace("\\", "/").lower() == script.lower() for x in files):
                return True
    return False


def hid_scripts(e, info, hid_root=None):
    """HID's own scripts that the game runs before the scripts of entry `e` -> list of {"script", "path", "run",
    "rule"}; [] when this HID build has none (or HID is absent / not enabled). Only asked for entries that run."""
    root = hid_dir() if hid_root is None else hid_root
    out = []
    if not root or not os.path.isdir(root) or \
            (info.get("enabled_ids") is not None and _norm(HID_GUID) not in info["enabled_ids"]):
        return out
    for sc in e.get("hid_before") or []:
        path = os.path.join(root, sc)
        reg = info.get("registered_scripts")
        if reg is not None:         # what that game really ran, whatever HID build is installed now
            if not any(r.lower().endswith("/" + sc.lower()) for r in reg):
                continue
            ok = os.path.isfile(path)
            rule = "registered in Modding.log" + ("" if ok else "; but missing in the installed HID")
        else:
            if not os.path.isfile(path) or not _hid_registers(root, sc):
                continue
            ok, rule = True, "in HID's modinfo (AddGameplayScripts)"
        out.append({"script": sc, "path": path, "run": ok, "rule": rule})
    return out


def select(spec, info):
    """Returns (entries to run in order, per-entry decision list, unsupported list)."""
    spec = (spec or "auto").strip()
    decisions, run = [], []
    for e in sorted(POSTPASS_MODS, key=lambda e: e["order"]):
        root = mod_root(e)
        on_disk = bool(root) and all(os.path.isfile(os.path.join(root, s)) for s in e["scripts"])
        if spec.lower() == "none":
            ok, rule = False, "--post-mods none"
        elif spec.lower() != "auto":
            ok = any(_entry_matches(e, t) for t in spec.split(","))
            rule = "explicit --post-mods list" if ok else "not in explicit --post-mods list"
        elif info.get("registered_scripts") is not None:
            ok = all(_script_registered(e, s, info["registered_scripts"]) for s in e["scripts"])
            rule = "auto: gameplay script %s in Modding.log %s" % ("registered" if ok else "NOT registered",
                                                                   info.get("modding_log"))
        elif info.get("enabled_ids") is not None:
            ok = _norm(e["guid"]) in info["enabled_ids"]
            rule = "auto: mod id %s enabled-mod list (%s)" % ("in" if ok else "NOT in", info["source"])
            if ok and info.get("params") is not None:
                bad = {k: info["params"].get(k) for k, v in e["criteria"].items() if info["params"].get(k) != v}
                if bad:
                    ok, rule = False, rule + "; criteria not met: %s" % bad
                else:
                    rule += "; criteria met: %s" % e["criteria"]
            elif ok:
                rule += "; game parameters unknown, criteria %s assumed met" % e["criteria"]
        else:
            ok = on_disk
            rule = "auto: no mod list known; mod %s on disk (criteria %s assumed met)" % (
                "present" if on_disk else "NOT present", e["criteria"])
        if ok and not on_disk:
            ok, rule = False, rule + "; but scripts missing on disk"
        d = {"key": e["key"], "name": e["name"], "guid": e["guid"], "run": ok, "rule": rule}
        if ok:
            run.append(e)
            own = hid_scripts(e, info)
            if own:                 # key absent on HID builds without such a script
                d["hid_before"] = own
        decisions.append(d)
    unsupported = []
    for u in KNOWN_UNSUPPORTED:
        if info.get("registered_scripts") is not None:
            hit = any(r.lower().endswith("/" + u["workshop_id"] + "/" + u["script"].lower())
                      for r in info["registered_scripts"])
            why = "gameplay script registered in Modding.log"
        elif info.get("enabled_ids") is not None:
            hit = _norm(u["guid"]) in info["enabled_ids"]
            why = "mod id in enabled-mod list"
        else:
            hit = bool(mod_root(u)) and os.path.isfile(os.path.join(mod_root(u), u["script"]))
            why = "present on disk (no mod list known)"
        if hit:
            unsupported.append({"key": u["key"], "name": u["name"], "guid": u["guid"], "why_listed": why,
                                "note": u["note"]})
    return run, decisions, unsupported


# ---------------------------------------------------------------------------------------- Lua side
_PRELUDE_TRAP_NS = ["WorldBuilder", "RiverManager", "TerrainManager", "Locale", "UI"]


def _prelude_globals():
    """Global names the prelude defines (top-level assignments / function statements), plus the names
    session.py / hks.install_include put into _G before any map script runs."""
    names = set(_PRELUDE_TRAP_NS) | {"_N", "include", "LENIENT", "_where", "_area", "_plot", "_pidx"}
    with open(os.path.join(HERE, "prelude.lua"), encoding="utf-8") as f:
        for line in f:
            m = re.match(r"^(?:function\s+)?([A-Za-z_][A-Za-z0-9_]*)\s*(?:=|\()", line)
            if m and m.group(1) not in ("local", "for", "if", "end", "return"):
                names.add(m.group(1))
    return sorted(names)


_LUA = r"""
local N = _N
local KEEP = {}
for _, k in ipairs(N.pp_keep_names()) do KEEP[k] = true end
local STDLIB = { string = 1, table = 1, math = 1, coroutine = 1, debug = 1, os = 1, io = 1, package = 1,
                 bit = 1, hks = 1, _VERSION = 1 }
local base = {}
for k, v in pairs(_G) do
  local keep = KEEP[k] or STDLIB[k]
  if not keep and type(v) == "function" then
    local ok, info = pcall(debug.getinfo, v, "S")
    keep = ok and info ~= nil and info.what == "C"
  end
  if keep then base[k] = v end
end
-- shared between all gameplay scripts of the game: Game properties and ExposedMembers
local props = {}
local ExposedMembers = {}
local GameNS = setmetatable({}, { __index = Game })
-- Game:GetProperty / Game:SetProperty (colon form, as all callers here use). New game: nothing set.
function GameNS.GetProperty(self, k) if type(self) ~= "table" then k = self end return props[k] end
function GameNS.SetProperty(self, k, v)
  if type(self) ~= "table" then k, v = self, k end
  props[k] = v
  N.pp_note_property(tostring(k), type(v))
end
local DBNS = {}
function DBNS.Query(sql, ...)
  local rows = N.pp_db_query(sql, ...)
  local out = {}
  for i, r in ipairs(rows) do local t = {} for k, v in pairs(r) do t[k] = v end out[i] = t end
  return out
end

-- LuaEvents / Events: one shared namespace each (the game's LuaEvents are shared between Lua contexts).
-- ev.Add(f) appends (a function already added is not added twice), ev.Remove(f) removes, LuaEvents.X(...)
-- calls the handlers in Add order. [I] Only LuaEvents.NewGameInitialized is ever fired here (by
-- _pp_fire_handler, from Python); Events.* registrations are only recorded.
local CUR_OWNER = "?"
local function NewEventNS(nsname)
  local evs = {}
  local ns = setmetatable({}, { __index = function(t, name)
    local hs = {}
    local ev = {}
    function ev.Add(f)
      for _, h in ipairs(hs) do if h.f == f then return end end
      hs[#hs + 1] = { f = f, owner = CUR_OWNER }
      N.pp_note_handler(nsname, name, CUR_OWNER)
    end
    function ev.Remove(f)
      for i, h in ipairs(hs) do if h.f == f then table.remove(hs, i) return end end
    end
    function ev.Count() return #hs end
    setmetatable(ev, { __call = function(_, ...) for _, h in ipairs(hs) do h.f(...) end end })
    evs[name] = hs
    rawset(t, name, ev)
    return ev
  end })
  return ns, evs
end
local LuaEventsNS, LUA_EVENT_HANDLERS = NewEventNS("LuaEvents")
local EventsNS = NewEventNS("Events")

function _pp_handler_count(name)
  local hs = LUA_EVENT_HANDLERS[name]
  return hs and #hs or 0
end
function _pp_handler_owner(name, k) return LUA_EVENT_HANDLERS[name][k].owner end
-- fire handler k of LuaEvents.<name> (protected). Returns ok, err, owner.
function _pp_fire_handler(name, k)
  local h = LUA_EVENT_HANDLERS[name][k]
  local ok, err = pcall(h.f)
  return ok, err, h.owner
end

-- TerrainBuilder.SetFeatureType as the gameplay context sees it: argument 2 is read with luaL_checkinteger,
-- so a nil / boolean / non-numeric argument RAISES. The message text is the usual Lua 5.1 form [I]. Numbers and numeric strings
-- go to the normal native unchanged (the map-side prelude converts nil to 0 instead; not used here).
local TBNS = setmetatable({}, { __index = TerrainBuilder })
function TBNS.SetFeatureType(p, f)
  if type(f) ~= "number" and not (type(f) == "string" and tonumber(f) ~= nil) then
    error("bad argument #2 to 'SetFeatureType' (number expected, got " .. type(f) .. ")", 2)
  end
  return TerrainBuilder.SetFeatureType(p, f)
end

-- Plot:GetProperty / Plot:SetProperty: per-plot key/value store [I] (new game: nothing set). Added to the
-- prelude's plot metatable only if it does not have them.
local plotProps = {}
do
  local p0 = Map.GetPlotByIndex(0)
  local PM = p0 and getmetatable(p0).__index
  if PM ~= nil and rawget(PM, "SetProperty") == nil then
    rawset(PM, "SetProperty", function(self, k, v)
      local i = self:GetIndex()
      plotProps[i] = plotProps[i] or {}
      plotProps[i][k] = v
      N.pp_note_plot_property(i, tostring(k), type(v))
    end)
    rawset(PM, "GetProperty", function(self, k)
      local t = plotProps[self:GetIndex()]
      return t and t[k]
    end)
  end
end

function _pp_run_script(path, chunk_name, prefix)
  local env = {}
  for k, v in pairs(base) do env[k] = v end
  env._G = env
  env.Game = GameNS
  env.ExposedMembers = ExposedMembers
  env.DB = DBNS
  env.LuaEvents = LuaEventsNS
  env.Events = EventsNS
  env.TerrainBuilder = TBNS
  CUR_OWNER = prefix
  env.print = function(...)
    local n = select("#", ...)
    local t = {}
    for i = 1, n do t[i] = tostring((select(i, ...))) end
    N.print(prefix .. ": " .. table.concat(t, "\t"))
  end
  env.include = function(name)
    local src, cname = N.pp_resolve(name)
    if src == nil then env.print("include: not found: " .. tostring(name)) return false end
    local f, err = loadstring(src, cname)
    if not f then error("include(" .. tostring(name) .. "): " .. tostring(err), 2) end
    setfenv(f, env)
    f()
    return true
  end
  local src = N.pp_read(path)
  local f, err = loadstring(src, chunk_name)
  if not f then return false, "syntax: " .. tostring(err) end
  setfenv(f, env)
  return pcall(f)
end
"""


class PostPass:
    def __init__(self, spec="auto", mod_list=None, players_path=None):
        self.spec = spec
        self.info = discover_mod_info(mod_list, players_path)
        self.entries, self.decisions, self.unsupported = select(spec, self.info)
        self.report = None
        self.pre = None

    # ------------------------------------------------------------------ snapshot of the pre-pass state
    def _snapshot(self, s):
        w = s.world
        self.pre = {"grid": w.snapshot(), "trace_len": len(s.rng.trace),
                    "fertility_final": s._fertility_array(), "prints_len": len(s.prints),
                    "map_calls": s.rng.map.calls, "game_calls": s.rng.game.calls}

    def run(self, s):
        """Called by Session.run after GenerateMap() returned. Runs the selected scripts in order."""
        rep = {"spec": self.spec, "mod_info_source": self.info.get("source"),
               "modding_log": self.info.get("modding_log"), "decisions": self.decisions,
               "unsupported_map_affecting_mods": self.unsupported, "scripts": [], "ran": []}
        self.report = rep
        for u in self.unsupported:
            print("WARNING: unsupported map-affecting mod enabled: %s (%s): %s" % (u["name"], u["guid"], u["note"]))
        if not self.entries:
            return
        self._snapshot(s)
        L, w, gi = s.L, s.world, s.gi
        props = []
        L.register("_N.pp_keep_names", lambda: _prelude_globals())
        L.register("_N.pp_note_property", lambda k, t: props.append((k, t)))
        handlers, plot_props = [], []
        L.register("_N.pp_note_handler", lambda ns, ev, owner: handlers.append("%s.%s <- %s" % (ns, ev, owner)))
        L.register("_N.pp_note_plot_property", lambda i, k, t: plot_props.append((int(i), k, t)))

        def db_query(sql, *args):
            # DB.Query (gameplay context): rows of the gameplay database as tables keyed by column name.
            # [I] 1-based array in SQLite result order; INTEGER/REAL -> number, TEXT -> string, NULL -> absent.
            # the session's in-memory copy when game modes changed it (gamemodes.py), else the DB file as before
            own = getattr(gi, "modes_changed", False)
            db = gi.db if own else env.connect_ro(gi.path)
            try:
                cur = db.execute(sql, [a for a in args])
                cols = [c[0] for c in cur.description]
                out = []
                for row in cur.fetchall():
                    out.append({c: v for c, v in zip(cols, row) if v is not None})
            finally:
                if not own:
                    db.close()
            rep.setdefault("db_queries", []).append({"sql": " ".join(str(sql).split()), "rows": len(out)})
            return out
        L.register("_N.pp_db_query", db_query)

        def read(path):
            with open(path, "rb") as f:
                src = f.read()
            return src[3:] if src.startswith(b"\xef\xbb\xbf") else src
        L.register("_N.pp_read", read)

        cur_dirs = []

        def resolve(name):
            base = str(name)
            base = base if base.lower().endswith(".lua") else base + ".lua"
            for d in cur_dirs:
                try:
                    for fn in os.listdir(d):
                        if fn.lower() == base.lower():
                            p = os.path.join(d, fn)
                            s.include_log.append(("postpass:" + str(name), p))
                            return read(p), "@" + fn
                except OSError:
                    pass
            s.include_log.append(("postpass:" + str(name), None))
            return None
        L.register("_N.pp_resolve", resolve)
        L.run(_LUA, name="@postpass.lua")

        HID_DIR = hid_dir()
        hid_on = (self.info.get("enabled_ids") is None or HID_GUID in self.info["enabled_ids"]) and \
            bool(HID_DIR) and os.path.isdir(HID_DIR)
        for e in self.entries:
            # VFS for include(): the mod's own imported files, then files imported by HID (it ImportFiles
            # Maps/Utility/MapEnums.lua + MapUtilities.lua, DL.modinfo "DL_MapGeneration"), then the game's.
            root = mod_root(e)
            cur_dirs[:] = [os.path.join(root, d) for d in e["includes"]]
            if hid_on:
                cur_dirs.append(os.path.join(HID_DIR, "Maps", "Utility"))
            cur_dirs.extend(vfs_tail())
            rep["ran"].append(e["key"])
            jobs = [(os.path.join(root, sc), sc) for sc in e["scripts"]]
            if getattr(s, "data_profile", "hid") != "vanilla":      # HID installed but not in this game's data
                own = next((d.get("hid_before") or [] for d in self.decisions if d["key"] == e["key"]), [])
                jobs = [(h["path"], h["script"]) for h in own if h["run"]] + jobs
            for path, sc in jobs:
                prefix = os.path.splitext(os.path.basename(sc))[0]
                t0, p0 = len(s.rng.trace), len(s.prints)
                feat0, res0 = w.feature.copy(), w.resource.copy()
                s.stage_marks.append(("postpass start " + prefix, len(s.rng.trace), "-"))
                s.rng.push("postpass:" + prefix)
                try:
                    ok, err = self._call(L, path, prefix)
                finally:
                    s.rng.pop()
                if not ok:
                    # the game logs "Runtime Error: ..." and goes on with the next gameplay script
                    s.prints.append("Runtime Error: " + str(err))
                s.stage_marks.append(("postpass end " + prefix, len(s.rng.trace), "-"))
                rep["scripts"].append({
                    "mod": e["key"], "script": path, "ok": bool(ok), "error": None if ok else str(err),
                    "map_draws": sum(1 for t in s.rng.trace[t0:] if t[0] == "map"),
                    "game_draws": sum(1 for t in s.rng.trace[t0:] if t[0] == "game"),
                    "features_changed": int((w.feature != feat0).sum()),
                    "resources_changed": int((w.resource != res0).sum()),
                    "prints": s.prints[p0:],
                })
        # phase 2: the engine fires the new-game LuaEvents once all gameplay scripts are loaded (new game only;
        # this offline run is always a new game). Handlers in Add order, each protected.
        rep["events"] = []
        for ev in NEW_GAME_LUA_EVENTS:
            n = L.call("_pp_handler_count", ev)
            n = int((n[0] if isinstance(n, (list, tuple)) else n) or 0)
            for k in range(1, n + 1):
                t0, p0 = len(s.rng.trace), len(s.prints)
                feat0, res0 = w.feature.copy(), w.resource.copy()
                ow = L.call("_pp_handler_owner", ev, k)
                ow = ow[0] if isinstance(ow, (list, tuple)) else ow
                tag = "%s:LuaEvents.%s[%d]" % (ow, ev, k)
                s.stage_marks.append(("postpass start " + tag, len(s.rng.trace), "-"))
                s.rng.push("postpass:" + tag)
                try:
                    r = L.call("_pp_fire_handler", ev, k)
                finally:
                    s.rng.pop()
                r = r if isinstance(r, (list, tuple)) else (r,)
                ok = bool(r[0]) if r else False
                err = r[1] if len(r) > 1 else None
                owner = r[2] if len(r) > 2 else None
                s.stage_marks.append(("postpass end " + tag, len(s.rng.trace), "-"))
                # No "Runtime Error" line is added to prints: in the game an error in this handler leaves no
                # trace in Lua.log (BD - Wetlands, 5 games: nothing after "Function AddSwamp initialized.").
                rep["events"].append({
                    "event": "LuaEvents." + ev, "handler": k, "owner": owner, "ok": ok,
                    "error": None if ok else str(err).split("\n")[0],
                    "map_draws": sum(1 for t in s.rng.trace[t0:] if t[0] == "map"),
                    "game_draws": sum(1 for t in s.rng.trace[t0:] if t[0] == "game"),
                    "features_changed": int((w.feature != feat0).sum()),
                    "resources_changed": int((w.resource != res0).sum()),
                    "prints": s.prints[p0:],
                })
        rep["handlers_registered"] = handlers
        rep["plot_properties_set"] = {"count": len(plot_props),
                                      "keys": sorted({k for _, k, _ in plot_props})}
        rep["game_properties_set"] = props
        g = self.pre["grid"]
        rep["total_changed_vs_prepass"] = {k: int((getattr(w, k) != g[k]).sum()) for k in g}
        rep["prepass_trace_len"] = self.pre["trace_len"]

    @staticmethod
    def _call(L, path, prefix):
        r = L.call("_pp_run_script", path, "@" + os.path.basename(path), prefix)
        if not isinstance(r, (list, tuple)):
            r = (r,)
        ok = bool(r[0]) if r else False
        err = r[1] if len(r) > 1 else None
        return ok, err

    # ------------------------------------------------------------------ outputs
    def save_prepass(self, s, outdir, lite):
        """grid_prepass.npz / startpos_prepass.npz (+ rng_trace_prepass.tsv) = the state at the end of
        GenerateMap, byte-identical to what grid.npz / startpos.npz / rng_trace.tsv were before this stage
        existed (regression hashes). Not written in lite mode (bulk rolling)."""
        if self.pre is None or lite:
            return
        np.savez_compressed(os.path.join(outdir, "grid_prepass.npz"), **self.pre["grid"])
        w, sp = s.world, s.sp
        region_major = np.full(w.n, -1, np.int32)
        region_minor = np.full(w.n, -1, np.int32)
        for arr, lst in ((region_major, sp.major), (region_minor, sp.minor)):
            for k, r in enumerate(lst):
                for i in sp.start_plots(arr is region_major, k) or []:
                    if arr[i] == -1:
                        arr[i] = k
        extra = {"fertility_final": self.pre["fertility_final"], "region_major": region_major,
                 "region_minor": region_minor, "start_bit": w.start_bit.copy()}
        for k, v in s.fertility_snapshots.items():
            extra["fertility_" + k] = v
        np.savez_compressed(os.path.join(outdir, "startpos_prepass.npz"), **extra)
        if not lite:
            full = s.rng.trace[:]
            del s.rng.trace[self.pre["trace_len"]:]
            s.rng.dump(os.path.join(outdir, "rng_trace_prepass.tsv"))
            s.rng.trace[:] = full
