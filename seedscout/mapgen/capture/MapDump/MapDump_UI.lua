-- MapDump_UI.lua (InGame UI context).  All logic is in MapDump.lua; see the header there.
local ok, err = pcall(function()
  include("MapDump")
  MapDump.StartUI()
end)
if not ok then print("MAPDUMP-INFO|ui include failed: " .. tostring(err)) end
