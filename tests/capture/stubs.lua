-- Stubbed Civ VI Lua API for the MapDump offline test (test_mapdump_lua.py).  Runs on lupa (Lua 5.1/5.4) and on
-- the game's Havok Script VM.  Only the API shapes MapDump.lua touches are modelled; values come from DATA, a text
-- blob built by the Python test from one of our session.py runs.
--
-- DATA sections ("#NAME" lines):
--   #PLOTS   one line per plot: t f r rc imp cont area wr nwr ner ef sef swf wc nwc nec start fert
--   #GI      Table<TAB>Index<TAB>Type<TAB>Hash<TAB>k=v;k=v      (extra columns for TerrainType flags etc.)
--   #PLAYERS id<TAB>kind<TAB>civ<TAB>leader<TAB>startplot        kind: MAJOR / MINOR / BARB
--   #CFG     group<TAB>key<TAB>luatype<TAB>value                 group: Map / Game
--   #SCALAR  key<TAB>value                                       (W, H, mapsize, turn, startturn, seed ...)

STUB = { printed = {}, events = {}, handlers = {}, luahandlers = {}, props = {}, ctxName = "MapDump" }

-- Events.X / LuaEvents.X: X.Add(f) appends to STUB.handlers[X] / STUB.luahandlers[X]; STUB_FireEvent(name) /
-- STUB_FireLuaEvent(name) call them in Add order (gameplay and UI context share the lists, like the game's
-- per-event dispatch to every context).  STUB.events stays the LoadScreenClose list (older driver code).
local function EventNS(store)
  return setmetatable({}, { __index = function(t, name)
    local ev = { Add = function(f0)
      -- one VM stands for several Lua contexts: run each handler in the context that registered it
      local ctx = STUB.ctx
      local f = function(...)
        if ctx == "ui" then STUB_UIContext() elseif ctx == "gameplay" then STUB_GameplayContext() end
        return f0(...)
      end
      store[name] = store[name] or {}
      table.insert(store[name], f)
      if name == "LoadScreenClose" and store == STUB.handlers then STUB.events[#STUB.events + 1] = f end
    end }
    rawset(t, name, ev)
    return ev
  end })
end
function STUB_FireEvent(name)
  local hs = STUB.handlers[name] or {}
  STUB.handlers[name] = {}
  if name == "LoadScreenClose" then STUB.events = {} end
  for _, f in ipairs(hs) do f() end
  return #hs
end
function STUB_FireLuaEvent(name)
  local hs = STUB.luahandlers[name] or {}
  for _, f in ipairs(hs) do f() end
  return #hs
end
function STUB_FeatureIndex(ftype)
  for _, r in ipairs(STUB.W.gi.Features.rows) do if r.FeatureType == ftype then return r.Index end end
  return nil
end
-- a BD - Wetlands-like NewGameInitialized handler: the first n resource-free floodplain plots -> FEATURE_HD_SWAMP
function STUB_AddFakeWetlands(n)
  LuaEvents.NewGameInitialized.Add(function()
    local swamp = STUB_FeatureIndex("FEATURE_HD_SWAMP")
    local fp = {}
    for _, t in ipairs({ "FEATURE_FLOODPLAINS", "FEATURE_FLOODPLAINS_GRASSLAND", "FEATURE_FLOODPLAINS_PLAINS" }) do
      local k = STUB_FeatureIndex(t); if k ~= nil then fp[k] = true end
    end
    local c = 0
    STUB.changed = {}
    for i, v in ipairs(STUB.W.plots) do
      if c >= n then break end
      if fp[v[2]] and v[4] == 0 then
        v[2] = swamp; c = c + 1
        STUB.props[i - 1] = { IsSwamp = 1 }
        STUB.changed[#STUB.changed + 1] = i - 1
      end
    end
  end)
end

local function split(s, sep)
  local out = {}
  local i = 1
  while true do
    local j = string.find(s, sep, i, true)
    if j == nil then out[#out + 1] = string.sub(s, i) break end
    out[#out + 1] = string.sub(s, i, j - 1)
    i = j + #sep
  end
  return out
end

function print(...)
  local t = {}
  for i = 1, select("#", ...) do t[i] = tostring((select(i, ...))) end
  STUB.printed[#STUB.printed + 1] = STUB.ctxName .. ": " .. table.concat(t, "\t")
end

function STUB_Load(data)
  local sec = nil
  local W = { plots = {}, gi = {}, players = {}, cfg = { Map = {}, Game = {} }, s = {} }
  for line in string.gmatch(data, "[^\n]+") do
    if string.sub(line, 1, 1) == "#" then
      sec = string.sub(line, 2)
    elseif sec == "PLOTS" then
      local v = {}
      for x in string.gmatch(line, "%S+") do v[#v + 1] = tonumber(x) end
      W.plots[#W.plots + 1] = v
    elseif sec == "GI" then
      local f = split(line, "\t")
      local row = { Index = tonumber(f[2]) }
      W.gi[f[1]] = W.gi[f[1]] or { rows = {}, col = nil }
      local tcol = ({ Terrains = "TerrainType", Features = "FeatureType", Resources = "ResourceType",
                      Continents = "ContinentType", Maps = "MapSizeType", Improvements = "ImprovementType",
                      GameSpeeds = "GameSpeedType", Eras = "EraType", Difficulties = "DifficultyType",
                      Civilizations = "CivilizationType", Leaders = "LeaderType",
                      CivilizationLevels = "CivilizationLevelType", TypeProperties = "Type" })[f[1]]
      row[tcol] = f[3]
      if f[4] ~= "nil" then row.Hash = tonumber(f[4]) end
      for kv in string.gmatch(f[5] or "", "[^;]+") do
        local k, v = string.match(kv, "^([^=]+)=(.*)$")
        if v == "true" then v = true elseif v == "false" then v = false elseif tonumber(v) then v = tonumber(v) end
        row[k] = v
      end
      local t = W.gi[f[1]].rows
      t[#t + 1] = row
    elseif sec == "PLAYERS" then
      local f = split(line, "\t")
      W.players[tonumber(f[1])] = { kind = f[2], civ = f[3], leader = f[4], start = tonumber(f[5]) }
    elseif sec == "CFG" then
      local f = split(line, "\t")
      local v = f[4]
      if f[3] == "number" then v = tonumber(v) elseif f[3] == "boolean" then v = (v == "true") end
      W.cfg[f[1]][f[2]] = v
    elseif sec == "SCALAR" then
      local f = split(line, "\t")
      W.s[f[1]] = tonumber(f[2]) or f[2]
    end
  end
  STUB.W = W
  STUB_MakeCommon()
end

-- ---------------------------------------------------------------------------
local PlotMT = {}
PlotMT.__index = PlotMT
local function col(p, k) return STUB.W.plots[p._i + 1][k] end
local function terr(p) return STUB.TerrByIndex[col(p, 1)] or {} end
function PlotMT:GetIndex() return self._i end
function PlotMT:GetX() return self._i % STUB.W.s.W end
function PlotMT:GetY() return math.floor(self._i / STUB.W.s.W) end
function PlotMT:GetTerrainType() return col(self, 1) end
function PlotMT:GetFeatureType() return col(self, 2) end
function PlotMT:GetResourceType() return col(self, 3) end
function PlotMT:GetResourceCount() return col(self, 4) end
function PlotMT:GetImprovementType() return col(self, 5) end
function PlotMT:GetContinentType() return col(self, 6) end
function PlotMT:GetAreaID() return col(self, 7) end
function PlotMT:IsWOfRiver() return col(self, 8) == 1 end
function PlotMT:IsNWOfRiver() return col(self, 9) == 1 end
function PlotMT:IsNEOfRiver() return col(self, 10) == 1 end
function PlotMT:GetRiverEFlowDirection() return col(self, 11) end
function PlotMT:GetRiverSEFlowDirection() return col(self, 12) end
function PlotMT:GetRiverSWFlowDirection() return col(self, 13) end
function PlotMT:IsWOfCliff() return col(self, 14) == 1 end
function PlotMT:IsNWOfCliff() return col(self, 15) == 1 end
function PlotMT:IsNEOfCliff() return col(self, 16) == 1 end
function PlotMT:GetRiverCrossingCount() return 0 end
function PlotMT:IsImpassable() return terr(self).Mountain == true end
function PlotMT:IsStartingPlot() return col(self, 17) == 1 end
function PlotMT:IsHills() return terr(self).Hills == true end
function PlotMT:IsMountain() return terr(self).Mountain == true end
function PlotMT:IsWater() return terr(self).Water == true end
function PlotMT:IsLake() return false end
function PlotMT:IsNaturalWonder() local f = STUB.FeatByIndex[col(self, 2)]; return f ~= nil and f.NaturalWonder == true end
function PlotMT:IsCoastalLand() error("IsCoastalLand: stub raises to exercise pcall") end
function PlotMT:GetOwner() return -1 end
function PlotMT:GetProperty(k) local t = STUB.props[self._i]; return t and t[k] end

local plotCache = {}
local function GetPlot(i)
  if i < 0 or i >= #STUB.W.plots then return nil end
  local p = plotCache[i]
  if p == nil then p = setmetatable({ _i = i }, PlotMT); plotCache[i] = p end
  return p
end

local function MakeGameInfo()
  local GI = {}
  STUB.TerrByIndex, STUB.FeatByIndex = {}, {}
  for name, t in pairs(STUB.W.gi) do
    local rows = t.rows
    local tab = {}
    for _, r in ipairs(rows) do
      if r.Index ~= nil then tab[r.Index] = r end
      for k, v in pairs(r) do
        if type(v) == "string" and string.match(k, "Type$") then tab[v] = r end
      end
    end
    setmetatable(tab, { __call = function()
      local i = 0
      return function() i = i + 1; return rows[i] end
    end })
    GI[name] = tab
  end
  for _, r in ipairs(STUB.W.gi.Terrains.rows) do STUB.TerrByIndex[r.Index] = r end
  for _, r in ipairs(STUB.W.gi.Features.rows) do STUB.FeatByIndex[r.Index] = r end
  return GI
end

local function IdsOf(kind)
  local out = {}
  for id = 0, 63 do
    local p = STUB.W.players[id]
    if p ~= nil and (kind == nil or p.kind == kind) then out[#out + 1] = id end
  end
  return out
end

local ListMT = { __index = { GetCount = function(self) return self.n end } }

local PlayerMT = {}
PlayerMT.__index = PlayerMT
function PlayerMT:GetID() return self.id end
function PlayerMT:IsInitialized() return true end
function PlayerMT:IsAlive() return true end
function PlayerMT:WasEverAlive() return true end
function PlayerMT:IsMajor() return self.d.kind == "MAJOR" end
function PlayerMT:IsBarbarian() return self.d.kind == "BARB" end
function PlayerMT:IsHuman() return self.id == 0 end
function PlayerMT:GetTeam() return self.id end
function PlayerMT:GetStartingPlot()
  if STUB.startPlotsHidden then return nil end
  if self.d.start == nil or self.d.start < 0 then return nil end
  return GetPlot(self.d.start)
end
function PlayerMT:GetCities() return setmetatable({ n = 0 }, ListMT) end
function PlayerMT:GetUnits() return setmetatable({ n = (self.d.kind == "BARB") and 0 or 2 }, ListMT) end

local CfgMT = {}
CfgMT.__index = CfgMT
local function pd(c) return STUB.W.players[c.id] end
function CfgMT:GetCivilizationTypeName() local d = pd(self); return d and d.civ or nil end
function CfgMT:GetLeaderTypeName() local d = pd(self); return d and d.leader or nil end
function CfgMT:GetCivilizationLevelTypeName()
  local d = pd(self)
  if d == nil then return nil end
  return ({ MAJOR = "CIVILIZATION_LEVEL_FULL_CIV", MINOR = "CIVILIZATION_LEVEL_CITY_STATE", BARB = "CIVILIZATION_LEVEL_TRIBE" })[d.kind]
end
function CfgMT:GetCivilizationLevelTypeID() local d = pd(self); return d and ({ MAJOR = 0, MINOR = 1, BARB = 3 })[d.kind] or -1 end
function CfgMT:GetSlotStatus() local d = pd(self); if d == nil then return 1 end; return self.id == 0 and 3 or 2 end
function CfgMT:GetHandicapTypeID() return STUB.W.s.handicapHash end
function CfgMT:GetStartingPosition() return { x = -1, y = -1 } end
function CfgMT:GetValue(k) if k == "TEAM" then return self.id end return nil end
function CfgMT:IsAI() return self.id ~= 0 end
function CfgMT:IsHuman() return self.id == 0 end
function CfgMT:IsAlive() return pd(self) ~= nil end
function CfgMT:GetTeam() return self.id end
function CfgMT:GetLeaderRandomPoolID() return -1 end
function CfgMT:IsLocked() return false end
function CfgMT:IsParticipant() return pd(self) ~= nil end

function STUB_MakeCommon()
  local W = STUB.W
  plotCache = {}
  GameInfo = MakeGameInfo()
  Map = {
    GetGridSize = function() return W.s.W, W.s.H end,
    GetPlotCount = function() return #W.plots end,
    GetPlotByIndex = GetPlot,
    GetMapSize = function() return W.s.mapsize end,
    IsWrapX = function() return true end,
    IsWrapY = function() return false end,
    GetLandPlotCount = function() return 0 end,
  }
  Players = {}
  for id, d in pairs(W.players) do Players[id] = setmetatable({ id = id, d = d }, PlayerMT) end
  PlayerConfigurations = {}
  for id = 0, 63 do PlayerConfigurations[id] = setmetatable({ id = id }, CfgMT) end
  PlayerManager = {
    GetAliveMajorIDs = function() return IdsOf("MAJOR") end,
    GetAliveMinorIDs = function() return IdsOf("MINOR") end,
    GetAliveIDs = function() return IdsOf(nil) end,
    GetWasEverAliveIDs = function() return IdsOf(nil) end,
    GetWasEverAliveMajorIDs = function() return IdsOf("MAJOR") end,
    GetAliveBarbarianIDs = function() return IdsOf("BARB") end,
    GetAliveMajorsCount = function() return #IdsOf("MAJOR") end,
    GetAliveMinorsCount = function() return #IdsOf("MINOR") end,
    GetWasEverAliveCount = function() return #IdsOf(nil) end,
    GetWasEverAliveMajorsCount = function() return #IdsOf("MAJOR") end,
    GetAliveBarbariansCount = function() return #IdsOf("BARB") end,
    GetFreeCitiesPlayerID = function() return 62 end,
  }
  MapConfiguration = { GetValue = function(k) return W.cfg.Map[k] end }
  GameConfiguration = {
    GetValue = function(k) return W.cfg.Game[k] end,
    GetStartTurn = function() return W.s.startturn end,
    GetStartYear = function() return -4000 end,
    GetGameSpeedType = function() return W.cfg.Game.GAME_SPEED_TYPE end,
    GetStartEra = function() return W.cfg.Game.GAME_START_ERA end,
    -- GetMaxTurns deliberately missing: the dump must print ERR and go on
  }
  Game = {
    GetCurrentGameTurn = function() return W.s.turn end,
    GetLocalPlayer = function() return 0 end,
  }
  GlobalParameters = { LAKE_MAX_AREA_SIZE = 4, OCEAN_MIN_WATER_SIZE = 9 }
  Events = EventNS(STUB.handlers)
  LuaEvents = EventNS(STUB.luahandlers)
  ExposedMembers = ExposedMembers or {}
end

function STUB_GameplayContext()
  STUB.ctx = "gameplay"
  STUB.ctxName = "MapDump"
  ContextPtr = nil
  UI, Modding, DB, Locale = nil, nil, nil, nil
  Game.GetRandomSeed = function() return STUB.W.s.gameRngNow end
  StartPositioner = { GetPlotFertility = function(i, maj) return STUB.W.plots[i + 1][18] end }
end

function STUB_UIContext()
  STUB.ctx = "ui"
  STUB.ctxName = "MapDump_UI"
  ContextPtr = {}
  Game.GetRandomSeed = nil
  StartPositioner = nil
  UI = { GetAppVersion = function() return "1.0.12.67 (stub)" end }
  Locale = { Lookup = function(k) if k == "LOC_HD_NAME" then return "和而不同 v2.2 " .. string.rep("y", 450) end return k end }
  Modding = { GetActiveMods = function()
    return { { Id = "521b8777-0977-4859-a5ee-3e411a732e5c", Name = "LOC_HD_NAME", Handle = 7 },
             { Id = "f7084454-10c6-4f1f-9fd6-9acd5b33cec4", Name = "MapDump (AutoCiv map capture)", Handle = 8 } }
  end }
  DB = { ConfigurationQuery = function(sql)
    local rows = {}
    for g, t in pairs(STUB.W.cfg) do
      for k, _ in pairs(t) do rows[#rows + 1] = { ConfigurationGroup = g, ConfigurationId = k } end
    end
    rows[#rows + 1] = { ConfigurationGroup = "Player", ConfigurationId = "TEAM" }
    table.sort(rows, function(a, b) return a.ConfigurationGroup .. a.ConfigurationId < b.ConfigurationGroup .. b.ConfigurationId end)
    return rows
  end }
  GameConfiguration.GetRuleSet = function() return "RULESET_EXPANSION_2" end
  GameConfiguration.GetParticipatingPlayerIDs = function() return IdsOf(nil) end
  GameConfiguration.GetEnabledMods = function() return { { Id = "x", Title = "y" } } end
end

function STUB_Fire(name)
  local n = 0
  for _, f in ipairs(STUB.events) do f(); n = n + 1 end
  STUB.events = {}
  return n
end
