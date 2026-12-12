-- Offline native API for Civ VI map scripts, running on the game's own Havok Script VM.
-- Thin Lua layer over Python functions in table _N (see session.py). Geometry helpers that are
-- pure arithmetic (plot <-> index, adjacency) are done here in Lua for speed; their formulas are
-- the DLL's (see world.py).
-- Any API not defined here raises "UNIMPLEMENTED native: <name>" (namespace __index traps).
local N = _N
local W, H, WRAPX, WRAPY = N.grid()
local floor, ceil = math.floor, math.ceil

local function trunc(v)            -- lua_tonumber + truncation; nil -> 0
  if v == nil then return 0 end
  v = tonumber(v) or 0
  if v >= 0 then return floor(v) else return ceil(v) end
end

local function where()   -- first stack frame that belongs to a game script (skips prelude/wrappers)
  for level = 2, 60 do
    local info = debug.getinfo(level, "Sl")
    if not info then break end
    local src = tostring(info.short_src)
    if info.what ~= "C" and info.currentline and info.currentline > 0 and not src:find("prelude")
       and not src:find("pywrap") and not src:find("chunk") and not src:find("call") then
      return src .. ":" .. tostring(info.currentline)
    end
  end
  return "?"
end
_where = where

local function trap(nsname, sep)
  return { __index = function(t, k)
    return function(...)
      N.unimpl(nsname .. sep .. tostring(k), where(3))
      if LENIENT then return nil end    -- exploration mode: counted, returns nil (NOT a valid run)
      error("UNIMPLEMENTED native: " .. nsname .. sep .. tostring(k), 2)
    end
  end }
end

local function stub(name, ret)       -- deliberately marked stub: counted, returns `ret`
  return function(...)
    N.stub(name, where(3))
    return ret
  end
end

-- ---------------------------------------------------------------- print / helpers
print = function(...)
  local n = select("#", ...)
  local t = {}
  for i = 1, n do t[i] = tostring((select(i, ...))) end
  N.print(table.concat(t, "\t"))
end
-- math.clamp / table.fill are NOT in the Havok DLL (nil after luaL_openlibs) nor in any shipped .lua;
-- they are app-provided. Semantics INFERRED from their uses in map scripts.
math.clamp = function(v, lo, hi) if v < lo then return lo elseif v > hi then return hi end return v end
table.fill = function(value, n) local t = {} for i = 1, n do t[i] = value end return t end

-- ---------------------------------------------------------------- plots
local PlotM = setmetatable({}, trap("Plot", ":"))
local PlotMT = { __index = PlotM }
local P = {}
local function plot(i)
  if i == nil or i < 0 then return nil end
  local p = P[i]
  if not p then p = setmetatable({ __i = i }, PlotMT); P[i] = p end
  return p
end
local function pidx(p, fname)
  if type(p) ~= "table" or p.__i == nil then error((fname or "?") .. ": bad plot argument", 3) end
  return p.__i
end
_plot, _pidx = plot, pidx

local function getPlotXY(x, y)    -- map getPlot (vtable slot 0x58) with wrap
  if WRAPX then x = x % W end
  if WRAPY then y = y % H end
  if x < 0 or x >= W or y < 0 or y >= H then return nil end
  return y * W + x
end
local DX = { [0] = 0, 1, 1, 0, -1, -1 }
local DY = { [0] = 1, 0, -1, -1, 0, 1 }
local function adjXY(x, y, d)
  if d == -1 then return getPlotXY(x, y) end
  local dx, dy = DX[d], DY[d]
  if dx == nil then error("GetAdjacentPlot: direction out of range: " .. tostring(d), 3) end
  local ax = x - floor(y / 2) + dx
  local ny = y + dy
  return getPlotXY(ax + floor(ny / 2), ny)
end

function PlotM:GetX() return self.__i % W end
function PlotM:GetY() return floor(self.__i / W) end
function PlotM:GetIndex() return self.__i end
for _, m in ipairs(N.plot_methods()) do
  local f = N["plot_" .. m]
  PlotM[m] = function(self, ...) return f(pidx(self, "Plot:" .. m), ...) end
end
function PlotM:GetArea() return _area(N.plot_GetAreaID(self.__i)) end

-- ---------------------------------------------------------------- areas
local AreaM = setmetatable({}, trap("Area", ":"))
local AreaMT = { __index = AreaM }
function _area(id)
  if id == nil then return nil end
  return setmetatable({ __id = id }, AreaMT)
end
for _, m in ipairs(N.area_methods()) do
  AreaM[m] = function(self, ...) return N.area_call(self.__id, m, ...) end
end

-- ---------------------------------------------------------------- Map
Map = setmetatable({}, trap("Map", "."))
function Map.GetGridSize() return W, H end
function Map.GetPlotCount() return W * H end
function Map.GetMapSize() return N.map_size() end
function Map.IsWrapX() return WRAPX end
function Map.IsWrapY() return WRAPY end
function Map.GetPlot(x, y) return plot(getPlotXY(trunc(x), trunc(y))) end
function Map.GetPlotByIndex(i)
  i = trunc(i)
  if i < 0 or i >= W * H then return nil end
  return plot(i)
end
function Map.GetAdjacentPlot(x, y, d) return plot(adjXY(trunc(x), trunc(y), trunc(d))) end
-- each arg hks_obj_tonumber (a table/plot object or other non-number -> 0), then truncation
function Map.GetPlotDistance(...)
  local n = select("#", ...)
  local a = { ... }
  for k = 1, n do
    local v = a[k]
    if type(v) ~= "number" then a[k] = tonumber(v) or 0 end
  end
  return N.map_GetPlotDistance(unpack(a, 1, n))
end
function Map.GetPlotXYWithRangeCheck(x, y, dx, dy, r)
  return plot(N.map_GetPlotXYWithRangeCheck(trunc(x), trunc(y), trunc(dx), trunc(dy), trunc(r)))
end
-- Map.GetPlotXY: with exactly 2 args they are (dx, dy) and
-- x=y=0; otherwise args 1..4 = x, y, dx, dy (missing -> 0), 5th arg ignored.
-- getPlot(x + dx - floor(y/2) + floor((y+dy)/2), y + dy)
function Map.GetPlotXY(...)
  local n = select("#", ...)
  local a = { ... }
  local function arg(k) local v = a[k]; if v == nil then return 0 end; return trunc(v) end
  local x, y, dx, dy
  if n == 2 then x, y, dx, dy = 0, 0, arg(1), arg(2)
  else x, y, dx, dy = arg(1), arg(2), arg(3), arg(4) end
  return plot(getPlotXY(x + dx - floor(y / 2) + floor((y + dy) / 2), y + dy))
end
-- Map.GetAdjacentPlots: x, y = tonumber (missing -> 0); table t[k] = adjacent
-- plot in direction k-1 (0..5), raw-set to nil when off-map.
function Map.GetAdjacentPlots(x, y)
  x = (x == nil) and 0 or trunc(x); y = (y == nil) and 0 or trunc(y)
  local t = {}
  for d = 0, 5 do t[d + 1] = plot(adjXY(x, y, d)) end
  return t
end
function Map.FindSecondContinent(p, r) return N.map_FindSecondContinent(pidx(p, "Map.FindSecondContinent"), trunc(r)) end
function Map.FindWater(p, r, fresh) return N.map_FindWater(pidx(p, "Map.FindWater"), trunc(r), fresh) end
function Map.GetContinentsInUse() return N.map_GetContinentsInUse() end
function Map.GetContinentPlots(c) return N.map_GetContinentPlots(trunc(c)) end
function Map.GetLandPlotCount() return N.map_GetLandPlotCount() end

-- ---------------------------------------------------------------- AreaBuilder / Areas
AreaBuilder = setmetatable({}, trap("AreaBuilder", "."))
function AreaBuilder.Recalculate() N.areabuilder_Recalculate() end
function AreaBuilder.Calculate() N.areabuilder_Calculate() end
Areas = setmetatable({}, trap("Areas", "."))
function Areas.FindBiggestArea(water) return _area(N.areas_FindBiggestArea(water and true or false)) end
function Areas.GetArea(id) return _area(N.areas_GetArea(id)) end
function Areas.GetCount() return N.areas_GetCount() end
function Areas.GetLandCount() return N.areas_GetLandCount() end

-- ---------------------------------------------------------------- TerrainBuilder
TerrainBuilder = setmetatable({}, trap("TerrainBuilder", "."))
function TerrainBuilder.GetRandomNumber(max, label) return N.tb_GetRandomNumber(max, label) end
function TerrainBuilder.GetFractalFlags() return N.tb_GetFractalFlags() end
-- (L, out, first=1, trailing=1):
--   nargs == 3: (x, y, t), x/y = hksi_lua_tointeger
--   nargs == 2 : arg1 a Plot object -> that plot; anything else -> hksi_lua_tointeger(arg1) (nil/table/bool -> 0,
--                measured on the Havok DLL) -> (NULL if out of range)
--   other: EditPlotInstance returns 0 -> the glue does nothing
-- then luaL_checkinteger(t). A nil plot (e.g. Map.GetPlotByIndex(W*H)) therefore writes plot 0.
local function tointeger(v)            -- hksi_lua_tointeger (hks_obj_tonumber then (int))
  if type(v) == "number" then return trunc(v) end
  if type(v) == "string" then return trunc(tonumber(v) or 0) end
  return 0
end
local function editPlotXY(x, y)
  if x == -9999 or y == -9999 then return nil end
  if WRAPX then if x < 0 then x = W + math.fmod(x, W) elseif x >= W then x = math.fmod(x, W) end end
  if WRAPY then if y < 0 then y = H + math.fmod(y, H) elseif y >= H then y = math.fmod(y, H) end end
  if x < 0 or x >= W or y < 0 or y >= H then return nil end
  return y * W + x
end
function TerrainBuilder.SetTerrainType(...)
  local n = select("#", ...)
  local a1, a2, a3 = ...
  if n == 2 and type(a1) == "table" and a1.__i ~= nil then   -- the common path (unchanged)
    N.tb_SetTerrainType(a1.__i, a2); return
  end
  local i, t
  if n == 3 then i, t = editPlotXY(tointeger(a1), tointeger(a2)), a3
  elseif n == 2 then
    i, t = tointeger(a1), a2
    if i < 0 or i >= W * H then i = nil end
  else return end
  if t == nil or tonumber(t) == nil then error("SetTerrainType: luaL_checkinteger(2) failed", 2) end
  if i == nil then error("SetTerrainType: EditPlot returned NULL (native would pass a NULL plot) - not ported", 2) end
  N.note_glue("TerrainBuilder.SetTerrainType(non-plot arg -> EditPlot(tointeger))", where(3))
  N.tb_SetTerrainType(i, t)
end
function TerrainBuilder.SetFeatureType(p, f) return N.tb_SetFeatureType(pidx(p, "SetFeatureType"), f) end
function TerrainBuilder.StampContinents() N.tb_StampContinents() end
TerrainBuilder.AnalyzeChokepoints = stub("TerrainBuilder.AnalyzeChokepoints (no-op: result only feeds Plot:IsChokepoint, unused by map scripts)", nil)
for _, w in ipairs({ "NE", "NW", "W" }) do
  TerrainBuilder["Set" .. w .. "OfCliff"] = function(p, v) N.tb_SetCliff(pidx(p, "Set" .. w .. "OfCliff"), w, v) end
  TerrainBuilder["Set" .. w .. "OfRiver"] = function(p, ...)
    local v, flow, id = ...
    N.tb_SetRiver(pidx(p, "Set" .. w .. "OfRiver"), w, v, flow, id, 1 + select("#", ...))
  end
end
function TerrainBuilder.GenerateFloodplains(...) N.tb_GenerateFloodplains(...) end
function TerrainBuilder.CanHaveFeature(p, ...) return N.tb_CanHaveFeature(pidx(p, "CanHaveFeature"), ...) end
function TerrainBuilder.GetFeaturePlacementPlotList(p, ...)
  local l = N.tb_GetFeaturePlacementPlotList(pidx(p, "GetFeaturePlacementPlotList"), ...)
  if l == nil then return nil end
  local out = {}
  for k, i in ipairs(l) do out[k] = plot(i) end   -- TODO(verify): element type returned by the glue
  return out
end
function TerrainBuilder.SetMultiPlotFeatureType(plots, f) return N.tb_SetMultiPlotFeatureType(plots, f) end
function TerrainBuilder.AddIce(i, lvl) N.tb_AddIce(i, lvl) end
function TerrainBuilder.AddCoastalLowland(i, t) N.tb_AddCoastalLowland(i, t) end
function TerrainBuilder.GetInlandCorner(p) return plot(N.tb_GetInlandCorner(pidx(p, "GetInlandCorner"))) end
function TerrainBuilder.GetAdjacentFeatureCount(p, f) return N.tb_GetAdjacentFeatureCount(pidx(p, "GetAdjacentFeatureCount"), f) end

-- ---------------------------------------------------------------- Fractal
local FracM = setmetatable({}, trap("Fractal(instance)", ":"))
local FracMT = { __index = FracM }
Fractal = setmetatable({}, trap("Fractal", "."))
function Fractal.Create(...)
  return setmetatable({ __f = N.frac_Create(select("#", ...), ...) }, FracMT)
end
function Fractal.CreateRifts(w, h, g, flags, rifts, ...)
  local rid = nil
  if type(rifts) == "table" then rid = rifts.__f end
  return setmetatable({ __f = N.frac_CreateRifts(select("#", w, h, g, flags, rifts, ...), w, h, g, flags, rid, ...) }, FracMT)
end
function FracM:GetHeight(...)
  local n = select("#", ...)
  local a, b = ...
  if n == 1 then return N.frac_HeightPct(self.__f, trunc(a)) end
  if n == 2 then return N.frac_Height(self.__f, trunc(a), trunc(b)) end
  error("Invalid number of arguments.", 2)
end
function FracM:BuildRidges(num, flags, br, bf) N.frac_BuildRidges(self.__f, trunc(num), flags, trunc(br), trunc(bf)) end

-- ---------------------------------------------------------------- configuration / misc
MapConfiguration = setmetatable({}, trap("MapConfiguration", "."))
function MapConfiguration.GetValue(k) return N.cfg_map(k) end
GameConfiguration = setmetatable({}, trap("GameConfiguration", "."))
function GameConfiguration.GetValue(k) return N.cfg_game(k) end
function GameConfiguration.GetStartEra() return N.cfg_start_era() end
GameCapabilities = setmetatable({}, trap("GameCapabilities", "."))
function GameCapabilities.HasCapability(c) return N.has_capability(c) end
Game = setmetatable({}, trap("Game", "."))
function Game.GetRandNum(max, label) return N.game_GetRandNum(max, label) end

-- ---------------------------------------------------------------- GameInfo
GameInfo = setmetatable({}, { __index = function(t, name)
  local rows, pk = N.gi_rows(name)
  if rows == nil then return nil end
  local byIdx, byKey, byHash = {}, {}, {}
  for _, r in ipairs(rows) do
    byIdx[r.Index] = r
    if pk ~= nil and r[pk] ~= nil then byKey[r[pk]] = r end
    if r.Hash ~= nil then byHash[r.Hash] = r end
  end
  local tbl = setmetatable({}, {
    __call = function()
      local i = -1
      return function() i = i + 1; return byIdx[i] end
    end,
    __index = function(_, k)
      if type(k) == "number" then return byIdx[k] or byHash[k] end
      return byKey[k]
    end,
  })
  rawset(t, name, tbl)
  return tbl
end })

-- FlowDirectionTypes: app-provided enum (not defined in any shipped .lua). Values from the DLL's
-- river-setter flow asserts (NE edge {-1,2,5}, NW edge {-1,1,4}, W edge
-- {-1,0,3}) combined with which setter RiversLakes.lua calls for which direction.
FlowDirectionTypes = {
  NO_FLOWDIRECTION = -1, FLOWDIRECTION_NORTH = 0, FLOWDIRECTION_NORTHEAST = 1, FLOWDIRECTION_SOUTHEAST = 2,
  FLOWDIRECTION_SOUTH = 3, FLOWDIRECTION_SOUTHWEST = 4, FLOWDIRECTION_NORTHWEST = 5, NUM_FLOWDIRECTION_TYPES = 6,
}
-- GlobalParameters: app-provided global (scripts index it unguarded, so it must exist in-game).
-- Built from GameInfo.GlobalParameters; numeric-looking values become numbers (INFERRED; the
-- capture kit dumps type() and value of a few entries to settle it).
GlobalParameters = {}
for row in GameInfo.GlobalParameters() do
  local v = row.Value
  GlobalParameters[row.Name] = tonumber(v) or v
end

-- ---------------------------------------------------------------- ResourceBuilder
-- CanHaveResource, SetResourceType, GetAdjacentResourceCount
-- (plot/xy/index arg parser).
ResourceBuilder = setmetatable({}, trap("ResourceBuilder", "."))
local anyStartPlotSet = false   -- set by the first Player:SetStartingPlot (only writer of)
function ResourceBuilder.CanHaveResource(p, r)
  -- ignoreExisting is hard-wired to 0 by the glue; resource row lookup (index, else hash)
  local i = pidx(p, "CanHaveResource")
  local v = N.rb_CanHaveResource(i, trunc(r))
  -- (start-position bit, set by
  -- SetPlotStartPositionState), after the r == -1 / existing-resource / district tests. Applied here
  -- so the C fast path stays unchanged; only a `true` from a resolved resource row can be affected.
  if v == true and anyStartPlotSet and N.plot_IsStartingPlot(i) then return false end
  return v
end
function ResourceBuilder.SetResourceType(p, r, count)
  N.rb_SetResourceType(pidx(p, "SetResourceType"), trunc(r), count)
end
function ResourceBuilder.GetAdjacentResourceCount(...)
  local n = select("#", ...)
  local a, b = ...
  local x, y
  if type(a) == "table" and a.__i ~= nil then x, y = a.__i % W, floor(a.__i / W)
  elseif n == 2 then x, y = trunc(tonumber(a) or 0), trunc(tonumber(b) or 0)
  elseif n == 1 then
    local i = trunc(tonumber(a) or 0)
    x = math.fmod(i, W); y = (i - x) / W           -- C truncating div/mod
  else return 0 end
  local s = 0
  for d = 0, 5 do
    local j = adjXY(x, y, d)
    if j ~= nil then s = s + N.plot_GetResourceCount(j) end    -- sums (count), not #resources
  end
  return s
end

-- ---------------------------------------------------------------- players (players.py / session.py)
-- glues: GetAliveMajorIDs, GetAliveMajorsCount, GetAliveMinorIDs
-- GetAliveMinorsCount, GetWasEverAliveCount
PlayerManager = setmetatable({}, trap("PlayerManager", "."))
for _, m in ipairs({ "GetAliveMajorIDs", "GetAliveMinorIDs" }) do
  PlayerManager[m] = function() local l = N["pm_" .. m](); local t = {}; for k, v in ipairs(l) do t[k] = v end; return t end
end
for _, m in ipairs({ "GetAliveMajorsCount", "GetAliveMinorsCount", "GetWasEverAliveCount" }) do
  PlayerManager[m] = function() return N["pm_" .. m]() end
end
-- PlayerConfigurations[id]: GetLeaderTypeName / GetCivilizationTypeName
local PCfgM = setmetatable({}, trap("PlayerConfiguration", ":"))
local PCfgMT = { __index = PCfgM }
function PCfgM:GetCivilizationTypeName() local c, l = N.pcfg(self.__id); return c end
function PCfgM:GetLeaderTypeName() local c, l = N.pcfg(self.__id); return l end
local PCfgCache = {}
PlayerConfigurations = setmetatable({}, { __index = function(t, id)
  if type(id) ~= "number" then return nil end
  local o = PCfgCache[id]
  if not o then o = setmetatable({ __id = id }, PCfgMT); PCfgCache[id] = o end
  return o
end })
-- Players[id] (0..63): SetStartingPlot, GetStartingPlot, WasEverAlive
local PlayerM = setmetatable({}, trap("Player", ":"))
local PlayerMT = { __index = PlayerM }
function PlayerM:SetStartingPlot(p) N.player_SetStartingPlot(self.__id, pidx(p, "Player:SetStartingPlot")); anyStartPlotSet = true end
function PlayerM:GetStartingPlot() local i = N.player_GetStartingPlot(self.__id); if i == nil then return nil end; return plot(i) end
function PlayerM:WasEverAlive() return N.player_WasEverAlive(self.__id) end
function PlayerM:GetID() return self.__id end
local PlayerCache = {}
Players = setmetatable({}, { __index = function(t, id)
  if type(id) ~= "number" or not N.player_exists(id) then return nil end
  local o = PlayerCache[id]
  if not o then o = setmetatable({ __id = id }, PlayerMT); PlayerCache[id] = o end
  return o
end })

-- ---------------------------------------------------------------- StartPositioner (startpos.py)
StartPositioner = setmetatable({}, trap("StartPositioner", "."))
local function checkint(v, name)
  if type(v) ~= "number" then
    local n = tonumber(v)
    if n == nil then error(name .. ": luaL_checkinteger failed", 3) end
    v = n
  end
  return trunc(v)
end
function StartPositioner.GetTotalOceanStartCandidates(water) return N.sp_GetTotalOceanStartCandidates(water and true or false) end
function StartPositioner.DivideMapIntoMajorRegions(n, a, b, largest)
  N.sp_DivideMapIntoMajorRegions(checkint(n, "DivideMapIntoMajorRegions"), checkint(a, "DivideMapIntoMajorRegions"),
                                 checkint(b, "DivideMapIntoMajorRegions"), largest and true or false)
end
function StartPositioner.DivideMapIntoMinorRegions(n) N.sp_DivideMapIntoMinorRegions(checkint(n, "DivideMapIntoMinorRegions")) end
function StartPositioner.GetNumMajorCivStarts() return N.sp_GetNumMajorCivStarts() end
function StartPositioner.GetNumMinorCivStarts() return N.sp_GetNumMinorCivStarts() end
local function startPlots(major, i)
  local l = N.sp_StartPlots(major, trunc(i))
  if l == nil then return end
  local t = {}
  for k, v in ipairs(l) do t[k] = v end
  return t
end
local function startInfo(major, i)
  local d = N.sp_StartInfo(major, trunc(i))
  if d == nil then return end
  local t = {}
  for k, v in pairs(d) do t[k] = v end
  return t
end
function StartPositioner.GetMajorCivStartPlots(i) return startPlots(true, i) end
function StartPositioner.GetMinorCivStartPlots(i) return startPlots(false, i) end
function StartPositioner.GetMajorCivStartInfo(i) return startInfo(true, i) end
function StartPositioner.GetMinorCivStartInfo(i) return startInfo(false, i) end
function StartPositioner.MarkMajorRegionUsed(i) N.sp_MarkMajorRegionUsed(checkint(i, "MarkMajorRegionUsed")) end
-- arg1 lua_tonumber (non-number -> 0) -> GetPlotByIndex; arg2 luaL_checkinteger; arg3 truthy
function StartPositioner.GetPlotFertility(...)
  local n = select("#", ...)
  local a, r, c = ...
  local idx = (type(a) == "number") and trunc(a) or trunc(tonumber(a) or 0)
  return N.sp_GetPlotFertility(idx, checkint(r, "GetPlotFertility"), (n >= 3 and c) and true or false)
end
-- arg1 truthy (water map); arg2 luaL_checkinteger (< 1 -> returns nothing); arg3, if a table:
-- rawgeti 1..objlen, each (int)tonumber (non-number -> 0); else an empty list. in startpos.py.
function StartPositioner.PlaceOceanStartCivs(water, n, majors)
  n = checkint(n, "PlaceOceanStartCivs")
  if n < 1 then return end
  local l = {}
  if type(majors) == "table" then
    for k = 1, #majors do
      local v = rawget(majors, k)
      l[k] = (type(v) == "number") and v or (tonumber(v) or 0)
    end
  end
  return N.sp_PlaceOceanStartCivs(water and true or false, n, unpack(l))
end
-- luaL_checkinteger(1) -> [(uint)k] (no bounds check: startpos raises)
function StartPositioner.GetOceanStartTile(k) return N.sp_GetOceanStartTile(checkint(k, "GetOceanStartTile")) end

-- ---------------------------------------------------------------- ImprovementBuilder (improvements.py)
ImprovementBuilder = setmetatable({}, trap("ImprovementBuilder", "."))
function ImprovementBuilder.CanHaveImprovement(p, imp, team)
  return N.ib_CanHaveImprovement(pidx(p, "CanHaveImprovement"), checkint(imp, "CanHaveImprovement"),
                                 checkint(team, "CanHaveImprovement"))
end
function ImprovementBuilder.SetImprovementType(p, imp, owner)
  imp = checkint(imp, "SetImprovementType")
  if imp ~= -1 then checkint(owner, "SetImprovementType") end
  N.ib_SetImprovementType(pidx(p, "SetImprovementType"), imp)
end

-- namespaces the scripts may touch but we do not provide: explicit traps
for _, ns in ipairs({ "ResourceBuilder", "StartPositioner", "ImprovementBuilder", "PlayerManager", "Players",
                      "WorldBuilder", "RiverManager", "TerrainManager", "Locale", "UI" }) do
  if rawget(_G, ns) == nil then rawset(_G, ns, setmetatable({}, trap(ns, "."))) end
end
