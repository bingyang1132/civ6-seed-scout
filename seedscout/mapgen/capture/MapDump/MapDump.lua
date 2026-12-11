-- ===========================================================================
-- MapDump.lua  (AutoCiv map capture, format v3)
--
-- Prints the generated map and the game setup of a NEW game to Lua.log, once, on the start turn, with no user
-- interaction.  Read-only: nothing here writes game state, draws random numbers or touches the UI.
-- Every engine call is wrapped in pcall; an error becomes a "SECTION_ERR" / "ERR:<msg>" value, never a Lua error.
--
-- The same file runs in two Lua contexts:
--   * gameplay script context (AddGameplayScripts): ContextPtr == nil -> StartGameplay() at the end of this file.
--     Has Game.GetRandomSeed (IGame), StartPositioner (maybe), Players/PlayerConfigurations/PlayerManager, Map.
--     At script load it prints only a small "loaddigest" block (feature/resource checksums + floodplain/swamp
--     plots); the full "gameplay" block follows at Events.LoadGameViewStateDone, i.e. after the engine's
--     LuaEvents.NewGameInitialized handlers (BD - Wetlands) ran (see OnTrigger near the end of this file).
--   * InGame UI context (MapDump_UI.lua does include("MapDump") then MapDump.StartUI()): has UI.GetAppVersion,
--     Modding.GetActiveMods, DB.ConfigurationQuery (every setup parameter), the UI-only PlayerConfiguration methods.
-- Both blocks carry the same session id  m<RANDOM_SEED>_g<GAME_SYNC_RANDOM_SEED>; collect.py merges them.
--
-- Line format (one physical line per print, ASCII only):
--   MAPDUMP|<blk>|<seq>|<record>
--   <blk>    block id: "G" (gameplay) or "U" (UI) + a per-load nonce; <seq> = 1, 2, 3 ... within the block
--   <record> TAG|field|field...   values escaped: '%', '~', '|', control and non-ASCII bytes -> ~XX
--   A record longer than MAX_LINE characters is split over several physical lines:
--   "+|<piece>" ... "+|<piece>" "=|<last piece>"  (the parser concatenates the pieces, then splits on '|').
--   Last line of a block: END|<number of lines before END>|<checksum> ; checksum = Adler-32 (b*65536+a) over
--   every earlier physical line of the block (exactly as printed, starting at "MAPDUMP|", plus "\n").
--
-- ADDING A FIELD: append one entry to MapDump.FIELDS (gameplay), MapDump.UI_FIELDS (UI), MapDump.SLOT_COLS
-- (one value per player slot), MapDump.UI_SLOT_COLS or MapDump.PLOT_COLS (one value per plot).  Nothing else needs
-- to change: collect.py stores every KV / column by name.  See README.md.
-- ===========================================================================

MapDump = MapDump or {}
local M = MapDump
M.FORMAT = "v3"
M.MOD_VERSION = "2"     -- 2: main gameplay dump after NewGameInitialized (LoadGameViewStateDone) + load digest
M.PREFIX = "MAPDUMP"
M.MAX_LINE = 400        -- max characters of <record> per physical line (Lua.log keeps >= 753-byte lines intact)

local floor = math.floor
local sfmt = string.format
local unpack = unpack or table.unpack

-- ---------------------------------------------------------------------------
-- formatting
-- ---------------------------------------------------------------------------
local function escch(c) return sfmt("~%02X", string.byte(c)) end
local function esc(s)
  -- keep printable ASCII except '%' and '|'.  A set with a high-byte range ("\128-\255") does NOT work on the
  -- game's Havok VM (found by tests/test_mapdump_lua.py --vm hks), so only an ASCII range is used.
  -- The escape character is '~', NOT '%': the game's print treats its argument as a printf format, so a
  -- "%E5..." sequence in a logged line was expanded into garbage (seen in game, 2026-12-10). No raw '%' may
  -- ever reach print.
  return (string.gsub(tostring(s), "[^ -$&-{}]", escch))
end
M.esc = esc

local fmt
local function ser(t, depth)
  depth = depth or 0
  if depth > 3 then return "{...}" end
  local n = #t
  local keys, parts = {}, {}
  for k, _ in pairs(t) do keys[#keys + 1] = k end
  local isArray = true
  for _, k in ipairs(keys) do
    if type(k) ~= "number" or k < 1 or k > n or k ~= floor(k) then isArray = false break end
  end
  if isArray then
    for i = 1, n do parts[i] = fmt(t[i], depth + 1) end
    return "[" .. table.concat(parts, ",") .. "]"
  end
  table.sort(keys, function(a, b) return tostring(a) < tostring(b) end)
  for _, k in ipairs(keys) do parts[#parts + 1] = esc(tostring(k)) .. "=" .. fmt(t[k], depth + 1) end
  return "{" .. table.concat(parts, ",") .. "}"
end

fmt = function(v, depth)
  local t = type(v)
  if t == "nil" then return "nil" end
  if t == "boolean" then return v and "true" or "false" end
  if t == "number" then
    if v ~= v then return "nan" end
    if v == floor(v) and v > -9007199254740992 and v < 9007199254740992 then return sfmt("%.0f", v) end
    return sfmt("%.17g", v)
  end
  if t == "string" then return esc(v) end
  if t == "table" then
    local ok, s = pcall(ser, v, depth)
    if ok then return s end
    return "ERR:ser"
  end
  return esc(t)       -- userdata / function: type name only (addresses would make dumps differ)
end
M.fmt = fmt

local function b01(v) if v == true then return 1 elseif v == false then return 0 end return v end
M.b01 = b01

-- call f(...) protected; error -> "ERR:<message>" (a string, so it still prints)
local function try(f, ...)
  if f == nil then return "ERR:nil" end
  local ok, v = pcall(f, ...)
  if ok then return v end
  -- Havok appends "stack traceback:" to pcall messages: keep the first line, at most 160 characters
  local msg = tostring(v)
  local cut = string.find(msg, "stack traceback", 1, true)
  if cut then msg = string.sub(msg, 1, cut - 1) end
  msg = string.gsub(msg, "[\r\n\t]", " ")
  return "ERR:" .. string.sub(msg, 1, 160)
end
M.try = try

local function isErr(v) return type(v) == "string" and string.sub(v, 1, 4) == "ERR:" end

-- ---------------------------------------------------------------------------
-- emitter: sequence numbers, chunking, checksum
-- ---------------------------------------------------------------------------
local nonceCounter = 0
local function Nonce()
  nonceCounter = nonceCounter + 1
  local s = string.match(tostring({}), "(%x+)%s*$") or "0"
  s = string.sub(s, -6)
  local c = 0
  if os ~= nil and os.clock ~= nil then
    local ok, v = pcall(os.clock)
    if ok and type(v) == "number" then c = floor(v * 1000) % 4096 end
  end
  return s .. sfmt("%03x", c) .. nonceCounter
end

local Emitter = {}
Emitter.__index = Emitter

function M.NewEmitter(ctx, printFn)
  local e = setmetatable({}, Emitter)
  e.blk = ctx .. Nonce()
  e.seq = 0
  e.a, e.b = 1, 0
  e.print = printFn or print
  return e
end

function Emitter:sum(line)
  local a, b = self.a, self.b
  local n = #line
  local i = 1
  while i <= n do
    local j = i + 63
    if j > n then j = n end
    local bytes = { string.byte(line, i, j) }
    for k = 1, #bytes do
      a = a + bytes[k]
      b = b + a
    end
    a = a % 65521
    b = b % 65521
    i = j + 1
  end
  a = (a + 10) % 65521          -- the "\n" that ends the line
  b = (b + a) % 65521
  self.a, self.b = a, b
end

function Emitter:phys(payload)
  self.seq = self.seq + 1
  local line = M.PREFIX .. "|" .. self.blk .. "|" .. self.seq .. "|" .. payload
  self:sum(line)
  self.print(line)
end

-- rec(TAG, v1, v2, ...): values formatted with fmt
function Emitter:rec(...)
  local n = select("#", ...)
  local parts = {}
  for i = 1, n do parts[i] = fmt((select(i, ...))) end
  self:raw(table.concat(parts, "|"))
end

-- raw(record string already escaped)
function Emitter:raw(r)
  local max = M.MAX_LINE
  if #r <= max then self:phys(r) return end
  local i = 1
  while #r - i + 1 > max do
    self:phys("+|" .. string.sub(r, i, i + max - 1))
    i = i + max
  end
  self:phys("=|" .. string.sub(r, i))
end

function Emitter:finish()
  local n = self.seq
  self:phys("END|" .. n .. "|" .. sfmt("%.0f", self.b * 65536 + self.a))
end

-- ---------------------------------------------------------------------------
-- lookups
-- ---------------------------------------------------------------------------
-- Hash -> "Table:Type" for hashed configuration values (MAP_SIZE, GAME_SPEED_TYPE, GAME_HANDICAP, ...)
M.HASH_TABLES = {
  { "Maps", "MapSizeType" }, { "GameSpeeds", "GameSpeedType" }, { "Eras", "EraType" },
  { "Difficulties", "DifficultyType" }, { "Civilizations", "CivilizationType" }, { "Leaders", "LeaderType" },
  { "CivilizationLevels", "CivilizationLevelType" }, { "Calendars", "CalendarType" }, { "TurnTimers", "TurnTimerType" },
}
local hashIndex
local function HashName(v)
  if type(v) ~= "number" or v == 0 then return "" end
  if hashIndex == nil then
    hashIndex = {}
    for _, spec in ipairs(M.HASH_TABLES) do
      pcall(function()
        for row in GameInfo[spec[1]]() do
          if row.Hash ~= nil and hashIndex[row.Hash] == nil then hashIndex[row.Hash] = spec[1] .. ":" .. tostring(row[spec[2]]) end
        end
      end)
    end
  end
  return hashIndex[v] or ""
end
M.HashName = HashName

local csCategory
local function CityStateCategory(civ)
  if type(civ) ~= "string" then return nil end
  if csCategory == nil then
    csCategory = {}
    pcall(function()
      for row in GameInfo.TypeProperties() do
        if row.Name == "CityStateCategory" then csCategory[row.Type] = row.Value end
      end
    end)
  end
  return csCategory[civ]
end
M.CityStateCategory = CityStateCategory

local function MC(key) return function() return MapConfiguration.GetValue(key) end end
local function GC(key) return function() return GameConfiguration.GetValue(key) end end
M.MC, M.GC = MC, GC

local function MapSeed() local v = try(MC("RANDOM_SEED")); if isErr(v) then return nil end return v end
local function GameSeed() local v = try(GC("GAME_SYNC_RANDOM_SEED")); if isErr(v) then return nil end return v end
function M.SessionId()
  return "m" .. fmt(MapSeed()) .. "_g" .. fmt(GameSeed())
end

local function PlotIndex(p)
  if p == nil then return -1 end
  local ok, i = pcall(function() return p:GetIndex() end)
  if ok and type(i) == "number" then return i end
  return -1
end

local function IdList(v)
  if type(v) ~= "table" then return v end
  local out = {}
  for k, x in ipairs(v) do
    if type(x) == "number" then out[k] = x
    else
      local ok, id = pcall(function() return x:GetID() end)     -- lists of player objects
      out[k] = ok and id or tostring(x)
    end
  end
  return out
end

local function CountOf(f)
  local ok, v = pcall(f)
  if not ok or v == nil then return nil end
  if type(v) == "number" then return v end
  local ok2, n = pcall(function() return v:GetCount() end)
  if ok2 then return n end
  return nil
end

-- Locale.GetCurrentLanguage(): a table with .Type in shipped Options.lua; an object with :GetType() otherwise
local function LanguageType()
  local l = Locale.GetCurrentLanguage()
  if type(l) == "table" and l.Type ~= nil then return l.Type end
  return l:GetType()
end
-- Modding.GetActiveMods() reduced to id / name / version (whatever the entries carry)
local function ModList()
  local out = {}
  for k, v in ipairs(Modding.GetActiveMods() or {}) do
    out[k] = { Id = v.Id, Name = v.Name, Title = v.Title, Version = v.Version }
  end
  return out
end
M.LanguageType, M.ModList = LanguageType, ModList

-- ---------------------------------------------------------------------------
-- FIELD TABLES (add one entry to add a value)
-- ---------------------------------------------------------------------------
-- { name, getter }  -> record  KV|name|luatype|value|resolved-hash-name
M.FIELDS = {
  -- map configuration (MapConfiguration.GetValue keys = ConfigurationId of the Parameters table)
  { "MAPCFG.RANDOM_SEED", MC("RANDOM_SEED") },
  { "MAPCFG.MAP_SCRIPT", MC("MAP_SCRIPT") },
  { "MAPCFG.MAP_SIZE", MC("MAP_SIZE") },
  { "MAPCFG.world_age", MC("world_age") },
  { "MAPCFG.temperature", MC("temperature") },
  { "MAPCFG.rainfall", MC("rainfall") },
  { "MAPCFG.sea_level", MC("sea_level") },
  { "MAPCFG.start", MC("start") },
  { "MAPCFG.resources", MC("resources") },
  { "MAPCFG.MAP_WRAP_ON", MC("MAP_WRAP_ON") },
  { "MAPCFG.BonusDistribution", MC("BonusDistribution") },
  { "MAPCFG.continents", MC("continents") },
  { "MAPCFG.landmass", MC("landmass") },
  -- game configuration
  { "GAMECFG.GAME_SYNC_RANDOM_SEED", GC("GAME_SYNC_RANDOM_SEED") },
  { "GAMECFG.RULESET", GC("RULESET") },
  { "GAMECFG.GAME_HANDICAP", GC("GAME_HANDICAP") },
  { "GAMECFG.GAME_START_ERA", GC("GAME_START_ERA") },
  { "GAMECFG.GAME_SPEED_TYPE", GC("GAME_SPEED_TYPE") },
  { "GAMECFG.CITY_STATE_COUNT", GC("CITY_STATE_COUNT") },
  { "GAMECFG.EXCLUDE_CITY_STATES", GC("EXCLUDE_CITY_STATES") },
  { "GAMECFG.EXCLUDE_NATURAL_WONDERS", GC("EXCLUDE_NATURAL_WONDERS") },
  { "GAMECFG.LEADER_POOL_1", GC("LEADER_POOL_1") },
  { "GAMECFG.LEADER_POOL_2", GC("LEADER_POOL_2") },
  { "GAMECFG.NO_DUPLICATE_LEADERS", GC("NO_DUPLICATE_LEADERS") },
  { "GAMECFG.NO_DUPLICATE_CIVILIZATIONS", GC("NO_DUPLICATE_CIVILIZATIONS") },
  { "GAMECFG.NO_TEAMS", GC("NO_TEAMS") },
  { "GAMECFG.GAME_NO_BARBARIANS", GC("GAME_NO_BARBARIANS") },
  { "GAMECFG.GAME_NO_GOODY_HUTS", GC("GAME_NO_GOODY_HUTS") },
  { "GAMECFG.GAME_TURN_LIMIT", GC("GAME_TURN_LIMIT") },
  { "GAMECFG.GAME_MAX_TURNS", GC("GAME_MAX_TURNS") },
  { "GAMECFG.CALENDAR_TYPE", GC("CALENDAR_TYPE") },
  { "GAMECFG.TURN_PHASE_TYPE", GC("TURN_PHASE_TYPE") },
  { "GAMECFG.TURN_TIMER_TYPE", GC("TURN_TIMER_TYPE") },
  { "GAMECFG.WORLD_BUILDER", GC("WORLD_BUILDER") },
  { "GAMECFG.GAMEMODES_ENABLED_NAMES", GC("GAMEMODES_ENABLED_NAMES") },
  -- requested by the setup-resolution research
  { "API.MapConfiguration.GetMapSize", function() return MapConfiguration.GetMapSize() end },
  { "API.MapConfiguration.GetScript", function() return MapConfiguration.GetScript() end },
  { "API.Locale.GetCurrentLanguage", function() return LanguageType() end },
  { "MODS.ActiveMods", function() return ModList() end },
  -- configuration API (GameConfiguration bindings of GameCore: lua_bindings.csv)
  { "API.GameConfiguration.GetStartTurn", function() return GameConfiguration.GetStartTurn() end },
  { "API.GameConfiguration.GetStartYear", function() return GameConfiguration.GetStartYear() end },
  { "API.GameConfiguration.GetMaxTurns", function() return GameConfiguration.GetMaxTurns() end },
  { "API.GameConfiguration.GetGameSpeedType", function() return GameConfiguration.GetGameSpeedType() end },
  { "API.GameConfiguration.GetStartEra", function() return GameConfiguration.GetStartEra() end },
  -- game state
  { "API.Game.GetCurrentGameTurn", function() return Game.GetCurrentGameTurn() end },
  { "API.Game.GetLocalPlayer", function() return Game.GetLocalPlayer() end },
  { "RNG.Game.GetRandomSeed", function() return Game.GetRandomSeed() end },   -- CURRENT game RNG seed (no draw)
  { "API.Map.GetMapSize", function() return Map.GetMapSize() end },
  { "API.Map.GetPlotCount", function() return Map.GetPlotCount() end },
  { "API.Map.GetLandPlotCount", function() return Map.GetLandPlotCount() end },
  { "API.Map.IsWrapX", function() return Map.IsWrapX() end },
  { "API.Map.IsWrapY", function() return Map.IsWrapY() end },
  { "API.PlayerManager.GetAliveMajorsCount", function() return PlayerManager.GetAliveMajorsCount() end },
  { "API.PlayerManager.GetAliveMinorsCount", function() return PlayerManager.GetAliveMinorsCount() end },
  { "API.PlayerManager.GetWasEverAliveCount", function() return PlayerManager.GetWasEverAliveCount() end },
  { "API.PlayerManager.GetWasEverAliveMajorsCount", function() return PlayerManager.GetWasEverAliveMajorsCount() end },
  { "API.PlayerManager.GetAliveBarbariansCount", function() return PlayerManager.GetAliveBarbariansCount() end },
  { "API.PlayerManager.GetFreeCitiesPlayerID", function() return PlayerManager.GetFreeCitiesPlayerID() end },
  { "LIST.AliveMajorIDs", function() return IdList(PlayerManager.GetAliveMajorIDs()) end },
  { "LIST.AliveMinorIDs", function() return IdList(PlayerManager.GetAliveMinorIDs()) end },
  { "LIST.AliveIDs", function() return IdList(PlayerManager.GetAliveIDs()) end },
  { "LIST.WasEverAliveIDs", function() return IdList(PlayerManager.GetWasEverAliveIDs()) end },
  { "LIST.WasEverAliveMajorIDs", function() return IdList(PlayerManager.GetWasEverAliveMajorIDs()) end },
  { "LIST.AliveBarbarianIDs", function() return IdList(PlayerManager.GetAliveBarbarianIDs()) end },
}

-- UI context only (InGame).  Evidence: Base/Assets/UI/Menus/InGameTopOptionsMenu.lua (UI.GetAppVersion,
-- Modding.GetActiveMods, GameConfiguration.GetEnabledGameModesMetaString), AdvancedSetup.lua etc.
M.UI_FIELDS = {
  { "UI.AppVersion", function() return UI.GetAppVersion() end },
  { "UI.Language", function() return LanguageType() end },
  { "UI.LanguageRaw", function() return Locale.GetCurrentLanguage() end },
  { "UI.Game.GetLocalPlayer", function() return Game.GetLocalPlayer() end },
  { "UI.MapConfiguration.GetMapSize", function() return MapConfiguration.GetMapSize() end },
  { "UI.MapConfiguration.GetScript", function() return MapConfiguration.GetScript() end },
  { "UICFG.GetRuleSet", function() return GameConfiguration.GetRuleSet() end },
  { "UICFG.GetStartTurn", function() return GameConfiguration.GetStartTurn() end },
  { "UICFG.GetStartEra", function() return GameConfiguration.GetStartEra() end },
  { "UICFG.GetGameSpeedType", function() return GameConfiguration.GetGameSpeedType() end },
  { "UICFG.GetCalendarType", function() return GameConfiguration.GetCalendarType() end },
  { "UICFG.GetEnabledGameModesMetaString", function() return GameConfiguration.GetEnabledGameModesMetaString() end },
  { "UICFG.GetParticipatingPlayerIDs", function() return IdList(GameConfiguration.GetParticipatingPlayerIDs()) end },
  { "UICFG.GetAIPlayerIDs", function() return IdList(GameConfiguration.GetAIPlayerIDs()) end },
  { "UICFG.GetHumanPlayerIDs", function() return IdList(GameConfiguration.GetHumanPlayerIDs()) end },
  { "UICFG.GetInUsePlayerIDs", function() return IdList(GameConfiguration.GetInUsePlayerIDs()) end },
  { "UICFG.GetAvailablePlayerIDs", function() return IdList(GameConfiguration.GetAvailablePlayerIDs()) end },
  { "UICFG.GetHiddenPlayerCount", function() return GameConfiguration.GetHiddenPlayerCount() end },
  { "UICFG.IsHotseat", function() return GameConfiguration.IsHotseat() end },
  { "UICFG.IsAnyMultiplayer", function() return GameConfiguration.IsAnyMultiplayer() end },
  { "UICFG.IsSavedGame", function() return GameConfiguration.IsSavedGame() end },
  { "UICFG.GameSeed", GC("GAME_SYNC_RANDOM_SEED") },
  { "UICFG.MapSeed", MC("RANDOM_SEED") },
  { "UICFG.MAP_SCRIPT", MC("MAP_SCRIPT") },
}

-- one column per player slot.  f(id, player, playerConfig) ; booleans printed 1/0
local function SP(id, pl) return pl:GetStartingPlot() end
M.SLOT_COLS = {
  { "id", function(id) return id end },
  { "hasPlayer", function(id, pl) return pl ~= nil end },
  { "hasConfig", function(id, pl, c) return c ~= nil end },
  { "initialized", function(id, pl) return pl:IsInitialized() end },
  { "alive", function(id, pl) return pl:IsAlive() end },
  { "everAlive", function(id, pl) return pl:WasEverAlive() end },
  { "major", function(id, pl) return pl:IsMajor() end },
  { "barbarian", function(id, pl) return pl:IsBarbarian() end },
  { "freeCities", function(id) return PlayerManager.GetFreeCitiesPlayerID() == id end },
  { "human", function(id, pl) return pl:IsHuman() end },
  { "team", function(id, pl) return pl:GetTeam() end },
  { "civ", function(id, pl, c) return c:GetCivilizationTypeName() end },
  { "leader", function(id, pl, c) return c:GetLeaderTypeName() end },
  { "civLevel", function(id, pl, c) return c:GetCivilizationLevelTypeName() end },
  { "slotStatus", function(id, pl, c) return c:GetSlotStatus() end },
  { "handicap", function(id, pl, c) local h = c:GetHandicapTypeID(); local n = HashName(h); if n ~= "" then return n end return h end },
  { "csCategory", function(id, pl, c) return CityStateCategory(c:GetCivilizationTypeName()) end },
  { "startPlot", function(id, pl) return PlotIndex(SP(id, pl)) end },
  { "startX", function(id, pl) local p = SP(id, pl); if p == nil then return -1 end return p:GetX() end },
  { "startY", function(id, pl) local p = SP(id, pl); if p == nil then return -1 end return p:GetY() end },
  { "cfgStartPos", function(id, pl, c) return c:GetStartingPosition() end },
  { "leaderPool", function(id, pl, c) return c:GetLeaderRandomPoolID() end },
  { "cfgHuman", function(id, pl, c) return c:IsHuman() end },
  { "localPlayer", function(id) return Game.GetLocalPlayer() == id end },
  { "leaderValues", function(id, pl, c) return c:GetValue("LEADER_VALUES") end },
  { "cities", function(id, pl) return CountOf(function() return pl:GetCities() end) end },
  { "units", function(id, pl) return CountOf(function() return pl:GetUnits() end) end },
}

-- UI-side PlayerConfiguration methods (used by the shipped front-end / in-game UI)
M.UI_SLOT_COLS = {
  { "id", function(id) return id end },
  { "civ", function(id, c) return c:GetCivilizationTypeName() end },
  { "leader", function(id, c) return c:GetLeaderTypeName() end },
  { "civLevelID", function(id, c) return c:GetCivilizationLevelTypeID() end },
  { "slotStatus", function(id, c) return c:GetSlotStatus() end },
  { "isAI", function(id, c) return c:IsAI() end },
  { "isHuman", function(id, c) return c:IsHuman() end },
  { "isAlive", function(id, c) return c:IsAlive() end },
  { "team", function(id, c) return c:GetTeam() end },
  { "handicap", function(id, c) local h = c:GetHandicapTypeID(); local n = HashName(h); if n ~= "" then return n end return h end },
  { "leaderRandomPoolID", function(id, c) return c:GetLeaderRandomPoolID() end },
  { "isLocked", function(id, c) return c:IsLocked() end },
  { "isParticipant", function(id, c) return c:IsParticipant() end },
  { "startingPosition", function(id, c) return c:GetStartingPosition() end },
  { "civLevel", function(id, c) return c:GetCivilizationLevelTypeName() end },
  { "leaderValues", function(id, c) return c:GetValue("LEADER_VALUES") end },
}

-- one column per plot.  f(plot, index).  The v2 columns come first (compare_with_game.py reads them by name).
local FERT_OK = false
M.PLOT_COLS = {
  { "i", function(p, i) return i end },
  { "x", function(p) return p:GetX() end },
  { "y", function(p) return p:GetY() end },
  { "terrain", function(p) return p:GetTerrainType() end },
  { "feature", function(p) return p:GetFeatureType() end },
  { "resource", function(p) return p:GetResourceType() end },
  { "rescount", function(p) return p:GetResourceCount() end },
  { "improvement", function(p) return p:GetImprovementType() end },
  { "continent", function(p) return p:GetContinentType() end },
  { "areaid", function(p) return p:GetAreaID() end },
  { "wRiver", function(p) return p:IsWOfRiver() end },
  { "nwRiver", function(p) return p:IsNWOfRiver() end },
  { "neRiver", function(p) return p:IsNEOfRiver() end },
  { "eFlow", function(p) return p:GetRiverEFlowDirection() end },
  { "seFlow", function(p) return p:GetRiverSEFlowDirection() end },
  { "swFlow", function(p) return p:GetRiverSWFlowDirection() end },
  { "wCliff", function(p) return p:IsWOfCliff() end },
  { "nwCliff", function(p) return p:IsNWOfCliff() end },
  { "neCliff", function(p) return p:IsNEOfCliff() end },
  { "riverCross", function(p) return p:GetRiverCrossingCount() end },
  { "impass", function(p) return p:IsImpassable() end },
  { "startplot", function(p) return p:IsStartingPlot() end },
  { "fert", function(p, i) if not FERT_OK then return "NA" end return StartPositioner.GetPlotFertility(i, -1) end },
  -- v3 additions
  { "hills", function(p) return p:IsHills() end },
  { "mountain", function(p) return p:IsMountain() end },
  { "water", function(p) return p:IsWater() end },
  { "lake", function(p) return p:IsLake() end },
  { "naturalWonder", function(p) return p:IsNaturalWonder() end },
  { "coastalLand", function(p) return p:IsCoastalLand() end },
  { "owner", function(p) return p:GetOwner() end },
}

-- GameInfo index -> type name tables (the comparer resolves plot indices with these)
M.GI_TABLES = {
  { "Terrains", "TerrainType" }, { "Features", "FeatureType" }, { "Resources", "ResourceType" },
  { "Continents", "ContinentType" }, { "Maps", "MapSizeType" }, { "Improvements", "ImprovementType" },
}
M.GLOBAL_PARAMS = { "LAKE_MAX_AREA_SIZE", "OCEAN_MIN_WATER_SIZE", "START_DISTANCE_MAJOR_NATURAL_WONDER",
                    "START_DISTANCE_MINOR_NATURAL_WONDER", "START_DISTANCE_RANGE_MAJOR" }

-- ---------------------------------------------------------------------------
-- sections
-- ---------------------------------------------------------------------------
local function EmitFields(e, list)
  for _, f in ipairs(list) do
    local v = try(f[2])
    e:rec("KV", f[1], type(v), v, HashName(v))
  end
end

local function Header(e, ctx, when)
  local turn = try(function() return Game.GetCurrentGameTurn() end)
  local st = try(function() return GameConfiguration.GetStartTurn() end)
  e:rec("BEGIN", M.FORMAT, ctx, M.SessionId(), MapSeed(), GameSeed(), turn, st, when, M.MOD_VERSION)
end

function M.SecGrid(e)
  local W, H = Map.GetGridSize()
  local idx = try(function() return Map.GetMapSize() end)
  local sizeType = try(function() return GameInfo.Maps[idx].MapSizeType end)
  e:rec("GRID", W, H, idx, sizeType, try(function() return Map.GetPlotCount() end),
        b01(try(function() return Map.IsWrapX() end)), b01(try(function() return Map.IsWrapY() end)))
  return W, H
end

function M.SecGameInfo(e)
  for _, spec in ipairs(M.GI_TABLES) do
    local tname, col = spec[1], spec[2]
    local ok, err = pcall(function()
      for row in GameInfo[tname]() do e:rec("GI", tname, row.Index, row[col], row.Hash) end
    end)
    if not ok then e:rec("SECTION_ERR", "GI." .. tname, tostring(err)) end
  end
end

function M.SecGlobals(e)
  for _, k in ipairs(M.GLOBAL_PARAMS) do
    local v = try(function() return GlobalParameters[k] end)
    e:rec("GP", k, type(v), v)
  end
end

function M.SecAlive(e)
  -- v2-compatible lines: alive-list order (kind, 1-based position, id, civ, leader, start plot index)
  for _, spec in ipairs({ { "MAJOR", "GetAliveMajorIDs" }, { "MINOR", "GetAliveMinorIDs" } }) do
    local ok, l = pcall(function() return PlayerManager[spec[2]]() end)
    if ok and type(l) == "table" then
      for k, id in ipairs(IdList(l)) do
        local c = PlayerConfigurations[id]
        e:rec("PLAYER", spec[1], k, id, try(function() return c:GetCivilizationTypeName() end),
              try(function() return c:GetLeaderTypeName() end),
              try(function() return PlotIndex(Players[id]:GetStartingPlot()) end))
      end
    else
      e:rec("SECTION_ERR", "PLAYER." .. spec[1], tostring(l))
    end
  end
end

function M.SecSlots(e)
  local names = {}
  for k, col in ipairs(M.SLOT_COLS) do names[k] = col[1] end
  e:rec("SLOTCOLS", unpack(names))
  for id = 0, 63 do
    local pl = try(function() return Players[id] end)
    local c = try(function() return PlayerConfigurations[id] end)
    if isErr(pl) then pl = nil end
    if isErr(c) then c = nil end
    if pl ~= nil or c ~= nil then
      local vals = {}
      for k, col in ipairs(M.SLOT_COLS) do
        local v = try(col[2], id, pl, c)
        if isErr(v) and (pl == nil or c == nil) then v = "NA" end     -- column needs the missing object
        vals[k] = b01(v)
      end
      e:rec("SLOT", unpack(vals, 1, #M.SLOT_COLS))
    end
  end
end

function M.SecFertilityProbe(e)
  FERT_OK = false
  local ok, v = pcall(function() return StartPositioner.GetPlotFertility(0, -1) end)
  FERT_OK = ok and type(v) == "number"
  e:rec("FERT_AVAILABLE", FERT_OK and 1 or 0, ok and "" or tostring(v))
end

function M.SecPlots(e, W, H)
  local names = {}
  for k, col in ipairs(M.PLOT_COLS) do names[k] = col[1] end
  e:rec("PLOTCOLS", unpack(names))
  local n = try(function() return Map.GetPlotCount() end)
  if type(n) ~= "number" then n = (W or 0) * (H or 0) end
  local ncol = #M.PLOT_COLS
  local colErr = {}
  for i = 0, n - 1 do
    local p = try(function() return Map.GetPlotByIndex(i) end)
    if p == nil or isErr(p) then
      e:rec("P_ERR", i, tostring(p))
    else
      local parts = { "P" }
      for k, col in ipairs(M.PLOT_COLS) do
        local v = try(col[2], p, i)
        if isErr(v) then
          if not colErr[k] then colErr[k] = true; e:rec("COL_ERR", col[1], i, v) end   -- full message once
          v = "ERR"
        end
        parts[k + 1] = fmt(b01(v))
      end
      e:raw(table.concat(parts, "|", 1, ncol + 1))
    end
  end
  e:rec("PLOTS_DONE", n)
end

local function Section(e, name, f, ...)
  local ok, err = pcall(f, e, ...)
  if not ok then e:rec("SECTION_ERR", name, tostring(err)) end
end

-- ---------------------------------------------------------------------------
-- digest: cheap fingerprint of features / resources, written at script load (block ctx "loaddigest") and again
-- inside the main gameplay dump, so collect.py can show what changed between load and the main dump (e.g.
-- LuaEvents.NewGameInitialized handlers such as BD - Wetlands' AddSwamp).
--   DIGEST|<plots>|<adler32 feature column>|<adler32 resource column>|<watched plots>
--   WATCH|i.f.rc,i.f.rc,...   every plot whose feature type name contains one of M.WATCH_FEATURES
-- ---------------------------------------------------------------------------
M.WATCH_FEATURES = { "FLOODPLAINS", "SWAMP" }

local function Adler(a, b, s)
  local n = #s
  local i = 1
  while i <= n do
    local j = i + 63
    if j > n then j = n end
    local bytes = { string.byte(s, i, j) }
    for k = 1, #bytes do
      a = a + bytes[k]
      b = b + a
    end
    a = a % 65521
    b = b % 65521
    i = j + 1
  end
  return a, b
end

function M.SecDigest(e)
  local watch = {}
  pcall(function()
    for row in GameInfo.Features() do
      for _, pat in ipairs(M.WATCH_FEATURES) do
        if string.find(tostring(row.FeatureType), pat, 1, true) then watch[row.Index] = true end
      end
    end
  end)
  local n = Map.GetPlotCount()
  local fa, fb, ra, rb = 1, 0, 1, 0
  local fbuf, rbuf, items = {}, {}, {}
  for i = 0, n - 1 do
    local p = Map.GetPlotByIndex(i)
    local f, r, rc = -2, -2, -2
    if p ~= nil then
      f = p:GetFeatureType()
      r = p:GetResourceType()
      rc = p:GetResourceCount()
    end
    fbuf[#fbuf + 1] = fmt(f)
    rbuf[#rbuf + 1] = fmt(r)
    if #fbuf >= 256 then
      fa, fb = Adler(fa, fb, table.concat(fbuf, ",") .. ",")
      ra, rb = Adler(ra, rb, table.concat(rbuf, ",") .. ",")
      fbuf, rbuf = {}, {}
    end
    if watch[f] then items[#items + 1] = i .. "." .. fmt(f) .. "." .. fmt(rc) end
  end
  if #fbuf > 0 then
    fa, fb = Adler(fa, fb, table.concat(fbuf, ",") .. ",")
    ra, rb = Adler(ra, rb, table.concat(rbuf, ",") .. ",")
  end
  e:rec("DIGEST", n, sfmt("%.0f", fb * 65536 + fa), sfmt("%.0f", rb * 65536 + ra), #items)
  e:raw("WATCH|" .. table.concat(items, ","))
end

-- Wetlands probe (read-only): does the game DB have the features the BD - Wetlands script asks for, and how many
-- plots carry its "IsSwamp" plot property?  (With HID, FEATURE_JNR_SWAMP is deleted by HID's DL_Removes.sql.)
local function GIIndex(tname, tkey)
  local row = GameInfo[tname][tkey]
  if row == nil then return nil end
  return row.Index
end
local function CountPlotProperty(key, value)
  local n, c = Map.GetPlotCount(), 0
  for i = 0, n - 1 do
    local p = Map.GetPlotByIndex(i)
    if p ~= nil and p:GetProperty(key) == value then c = c + 1 end
  end
  return c
end
M.PROBE_FIELDS = {
  { "GI.FEATURE_JNR_SWAMP", function() return GIIndex("Features", "FEATURE_JNR_SWAMP") end },
  { "GI.FEATURE_HD_SWAMP", function() return GIIndex("Features", "FEATURE_HD_SWAMP") end },
  { "GI.FEATURE_FLOODPLAINS_TUNDRA", function() return GIIndex("Features", "FEATURE_FLOODPLAINS_TUNDRA") end },
  { "PLOTPROP.IsSwamp1", function() return CountPlotProperty("IsSwamp", 1) end },
}

-- full gameplay-style dump (map + players).  Used by the gameplay context, and by the UI context as a fallback
function M.DumpMain(e)
  Section(e, "fields", EmitFields, M.FIELDS)
  Section(e, "trigger", EmitFields, M.TRIGGER_FIELDS or {})
  Section(e, "probe", EmitFields, M.PROBE_FIELDS)
  Section(e, "digest", M.SecDigest)
  local W, H
  Section(e, "grid", function(ee) W, H = M.SecGrid(ee) end)
  Section(e, "gameinfo", M.SecGameInfo)
  Section(e, "globals", M.SecGlobals)
  Section(e, "alive", M.SecAlive)
  Section(e, "slots", M.SecSlots)
  Section(e, "fertility", M.SecFertilityProbe)
  Section(e, "plots", M.SecPlots, W, H)
end

function M.SecParams(e)
  -- every setup parameter the configuration database knows (UI context: DB.ConfigurationQuery)
  local rows = DB.ConfigurationQuery("SELECT DISTINCT ConfigurationGroup, ConfigurationId FROM Parameters ORDER BY ConfigurationGroup, ConfigurationId")
  local players = {}
  for id = 0, 63 do
    local c = try(function() return PlayerConfigurations[id] end)
    if c ~= nil and not isErr(c) then
      local civ = try(function() return c:GetCivilizationTypeName() end)
      if civ ~= nil and not isErr(civ) then players[#players + 1] = { id, c } end
    end
  end
  for _, r in ipairs(rows or {}) do
    local g, k = r.ConfigurationGroup, r.ConfigurationId
    if g == "Game" then
      local v = try(GC(k)); e:rec("PARAM", g, k, type(v), v, HashName(v))
    elseif g == "Map" then
      local v = try(MC(k)); e:rec("PARAM", g, k, type(v), v, HashName(v))
    elseif g == "Player" then
      for _, pc in ipairs(players) do
        local v = try(function() return pc[2]:GetValue(k) end)
        e:rec("PPARAM", pc[1], k, type(v), v, HashName(v))
      end
    end
  end
end

function M.SecMods(e)
  local mods = Modding.GetActiveMods()
  for k, v in ipairs(mods or {}) do
    local name = v.Name
    local loc = try(function() return Locale.Lookup(name) end)
    local info = try(function() return Modding.GetModInfo(v.Handle) end)
    e:rec("MOD", k, v.Id, name, loc, v, info)
  end
  local en = try(function() return GameConfiguration.GetEnabledMods() end)
  if type(en) == "table" then
    for k, v in ipairs(en) do e:rec("ENABLEDMOD", k, v) end
  else
    e:rec("ENABLEDMOD", 0, en)
  end
end

function M.SecUISlots(e)
  local names = {}
  for k, col in ipairs(M.UI_SLOT_COLS) do names[k] = col[1] end
  e:rec("UISLOTCOLS", unpack(names))
  for id = 0, 63 do
    local c = try(function() return PlayerConfigurations[id] end)
    if c ~= nil and not isErr(c) then
      local vals = {}
      for k, col in ipairs(M.UI_SLOT_COLS) do vals[k] = b01(try(col[2], id, c)) end
      e:rec("UISLOT", unpack(vals, 1, #M.UI_SLOT_COLS))
    end
  end
end

-- ---------------------------------------------------------------------------
-- triggers
-- ---------------------------------------------------------------------------
local function Info(msg) pcall(print, "MAPDUMP-INFO|" .. esc(msg)) end
M.Info = Info

local function IsStartTurn()
  local turn = try(function() return Game.GetCurrentGameTurn() end)
  local st = try(function() return GameConfiguration.GetStartTurn() end)
  if type(turn) ~= "number" or type(st) ~= "number" then return true, turn, st end   -- unknown: dump anyway
  return turn == st, turn, st
end

local function MapReady()
  local ok, ready = pcall(function()
    if Map.GetPlotCount() <= 0 then return false end
    local ids = PlayerManager.GetAliveMajorIDs()
    if ids == nil or #ids == 0 then return false end
    for _, id in ipairs(IdList(ids)) do
      if Players[id]:GetStartingPlot() == nil then return false end
    end
    return true
  end)
  return ok and ready == true
end

local function Exposed()
  if ExposedMembers == nil then return nil end
  -- ExposedMembers survives from one game to the next within one launch of the application, so the state is
  -- kept per session id (seeds); otherwise only the first game of a launch would be dumped (seen in game).
  ExposedMembers.MapDump = ExposedMembers.MapDump or {}
  local sid = M.SessionId()
  ExposedMembers.MapDump[sid] = ExposedMembers.MapDump[sid] or {}
  return ExposedMembers.MapDump[sid]
end

function M.RunGameplayDump(when)
  local x = Exposed()
  if x ~= nil and x.gameplayDone then Info("gameplay dump already written for " .. M.SessionId()); return end
  local e = M.NewEmitter("G")
  Header(e, "gameplay", when)
  M.DumpMain(e)
  e:finish()
  if x ~= nil then x.gameplayDone = true; x.sid = M.SessionId(); x.blk = e.blk; x.pending = nil end
  Info("gameplay dump written: " .. e.blk .. " " .. M.SessionId() .. " lines=" .. e.seq)
end

-- compact digest at script load (the state the old v3 "when=load" dump showed), own block, ctx "loaddigest"
function M.RunLoadDigest()
  local x = Exposed()
  if x ~= nil and x.loadDigestDone then return end
  local e = M.NewEmitter("L")
  Header(e, "loaddigest", "load")
  Section(e, "probe", EmitFields, M.PROBE_FIELDS)
  Section(e, "digest", M.SecDigest)
  e:finish()
  if x ~= nil then x.loadDigestDone = true end
  Info("load digest written: " .. e.blk .. " " .. M.SessionId() .. " lines=" .. e.seq)
end

-- Trigger state of this load of the gameplay script (a new Lua context per game, so plain locals are per game).
-- (M.TRIG is reused if this file is included twice into one Lua state, as the offline test does; in the game each
-- context has its own state)
local TRIG = M.TRIG or { ngi = 0 }
M.TRIG = TRIG
M.TRIGGER_FIELDS = {
  { "TRIGGER.NewGameInitialized", function() return TRIG.ngi end },          -- times the LuaEvent fired so far
  { "TRIGGER.MapReadyAtLoad", function() return TRIG.mapReadyAtLoad end },
  { "TRIGGER.LoadDigest", function() return TRIG.digest end },               -- "written" / "skipped" / error
}

-- Main gameplay dump, NOT at script load any more: BD - Wetlands (and possibly other mods) change the map in a
-- LuaEvents.NewGameInitialized handler, which the engine fires once after ALL gameplay scripts have loaded
-- (Lua.log: "Wetlands_FeatureGenerator: Function AddSwamp initialized." right after MapDump's load-time line).
-- MapDump is the last registered gameplay script, but the order in which LuaEvents handlers of different scripts
-- run is not known, so the dump is taken at the NEXT event: Events.LoadGameViewStateDone (also delivered to
-- gameplay scripts: "Custom Notifications" gameplay script prints from it right after the UI's
-- "LoadScreen: OnLoadGameViewStateDone", before LoadScreenClose; HID's gameplay handlers of that event only
-- register further handlers).  Fallback: Events.LoadScreenClose.  `when` = trigger name, prefixed "ngi+" when
-- NewGameInitialized fired before it.  If the start plots are still missing at LoadGameViewStateDone the dump
-- waits for LoadScreenClose.
local function OnTrigger(name, force)
  local ok, err = pcall(function()
    local x = Exposed()
    if x ~= nil and x.gameplayDone then return end
    if not force and not MapReady() then
      Info("gameplay dump: map not ready at " .. name .. ", waiting")
      return
    end
    M.RunGameplayDump((TRIG.ngi > 0 and "ngi+" or "") .. name)
  end)
  if not ok then Info("gameplay dump failed at " .. name .. ": " .. tostring(err)) end
end
M.OnTrigger = OnTrigger

function M.StartGameplay()
  local ok, err = pcall(function()
    local isStart, turn, st = IsStartTurn()
    if not isStart then
      Info("not the start turn (turn " .. tostring(turn) .. ", start " .. tostring(st) .. "): no dump")
      return
    end
    local x = Exposed()
    if x ~= nil then x.pending = true end
    TRIG.mapReadyAtLoad = MapReady()
    if TRIG.mapReadyAtLoad then
      local okd, errd = pcall(M.RunLoadDigest)
      TRIG.digest = okd and "written" or ("ERR:" .. tostring(errd))
    else
      TRIG.digest = "skipped: map not ready at load"
    end
    local subscribed = {}
    local okn = pcall(function()
      LuaEvents.NewGameInitialized.Add(function() TRIG.ngi = TRIG.ngi + 1 end)
    end)
    subscribed[#subscribed + 1] = okn and "NewGameInitialized" or "NewGameInitialized:ERR"
    local okv = pcall(function()
      Events.LoadGameViewStateDone.Add(function() OnTrigger("loadgameviewstatedone", false) end)
    end)
    subscribed[#subscribed + 1] = okv and "LoadGameViewStateDone" or "LoadGameViewStateDone:ERR"
    local okc = pcall(function()
      Events.LoadScreenClose.Add(function() OnTrigger("loadscreenclose", true) end)
    end)
    subscribed[#subscribed + 1] = okc and "LoadScreenClose" or "LoadScreenClose:ERR"
    Info("gameplay dump deferred (" .. table.concat(subscribed, ",") .. ")")
  end)
  if not ok then Info("gameplay start failed: " .. tostring(err)) end
end

function M.RunUIDump()
  local x = Exposed()
  if x ~= nil and x.uiDone then Info("ui dump already written for " .. M.SessionId()); return end
  local e = M.NewEmitter("U")
  local fallback = (x == nil) or (not x.gameplayDone and not x.pending)
  Header(e, "ui", fallback and "loadscreenclose+map" or "loadscreenclose")
  Section(e, "ui_fields", EmitFields, M.UI_FIELDS)
  Section(e, "params", M.SecParams)
  Section(e, "mods", M.SecMods)
  Section(e, "ui_slots", M.SecUISlots)
  if fallback then
    -- the gameplay script did not run (or ExposedMembers is not shared): dump the map from the UI context
    M.DumpMain(e)
  end
  e:finish()
  if x ~= nil then x.uiDone = true end
  Info("ui dump written: " .. e.blk .. " " .. M.SessionId() .. " lines=" .. e.seq)
end

function M.StartUI()
  local ok, err = pcall(function()
    Events.LoadScreenClose.Add(function()
      local ok2, err2 = pcall(function()
        local isStart, turn, st = IsStartTurn()
        if not isStart then
          Info("ui: not the start turn (turn " .. tostring(turn) .. ", start " .. tostring(st) .. "): no dump")
          return
        end
        M.RunUIDump()
      end)
      if not ok2 then Info("ui dump failed: " .. tostring(err2)) end
    end)
  end)
  if not ok then Info("ui start failed: " .. tostring(err)) end
end

-- gameplay script context: no ContextPtr.  (UI context: MapDump_UI.lua calls MapDump.StartUI().)
if ContextPtr == nil and not MAPDUMP_NO_AUTOSTART then
  M.StartGameplay()
end
