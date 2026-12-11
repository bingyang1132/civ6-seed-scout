# 正确性验证（MapDump 采集模组） / Validation

刷图器的结果是离线模拟。为了确认它和真实游戏逐格一致，可以用随附的 **MapDump** 模组记录真实开局，再让刷图器用同样的
种子和玩家离线重新生成，逐阶段对比。

## MapDump 做什么

- 每局**新游戏**的第 1 回合，把生成的地图（地形、地貌、河流、悬崖、资源、大陆、村庄、出生点）和开局设置
  （种子、地图脚本、尺寸、全部玩家、启用的模组）写进游戏的 `Lua.log`。
- 只读：不改数据库、不改游戏状态、不消耗随机数，不影响存档。读档或后续回合不会记录。

## 步骤

1. **安装模组（一次）**：把发布包里的 `engine\mapgen\capture\MapDump` 文件夹（源码仓库里是
   `seedscout\mapgen\capture\MapDump`）复制到 `文档\My Games\Sid Meier's Civilization VI\Mods\MapDump`。
   在游戏的“附加内容 / 模组”里启用 **MapDump (AutoCiv map capture)**，和你平时的模组一起启用。
2. **开局**：用你平时的设置开一局新游戏（种子可以不填），等读条结束、看到第 1 回合画面即可，不需要任何操作。
   可以连续开多局，每局开完回到主菜单再开下一局。
3. **导入**：`Lua.log` 在每次**启动游戏**时会被清空。所以在下一次启动游戏之前，打开刷图器“设置”页签下的“一键验证”页，
   点“从游戏日志导入新采集”。每局会成为一个采集目录（默认在 `%APPDATA%\AutoCivRoller\captures\`）。
4. **验证**：在同一页对某个采集点“验证”。刷图器用采集里的地图种子、游戏种子、玩家和模组列表离线重新生成，
   逐阶段（海陆、地势、地形、大陆、河流、悬崖、地貌、自然奇观、资源、出生点、村庄）对比，
   显示“全部一致”或第一个不一致的阶段及差异数量。

## 已验证的范围

开发时用 6 局实机采集（千河小地图 2 局、大草原小地图 2 局和巨大地图 1 局、大陆巨大地图 1 局；和而不同模组组合，
含 Sukritact's Oceans 和 BD - Wetlands）对比，全部阶段逐格一致。不同的模组组合、地图脚本或设置可能有差异；遇到不一致时，欢迎附上采集目录里的
`summary.txt` 提交 issue（采集里含你的模组列表和游戏日志片段，提交前请自行检查）。

---

**English summary.** The bundled MapDump mod writes the generated map and the game setup of every new game to
`Lua.log` on turn 1 (read-only; it changes nothing). Install it by copying the `MapDump` folder to your Mods
folder and enabling it, start a new game, then - before the next game launch, because `Lua.log` is cleared on
start - click "import new captures from the game log" on the validation page and "validate" a capture. Seed
Scout regenerates the map offline from the captured seeds, players and mod list and compares it stage by stage,
reporting "all identical" or the first differing stage.
