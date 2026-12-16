# MapDump（开发工具：实机地图采集模组） / MapDump (dev tool: in-game map capture mod)

**是什么**：一个文明6模组。每局**新游戏**的第 1 回合，它把游戏真实生成的地图（地形、地貌、河流、悬崖、资源、大陆、
村庄、出生点）和开局设置（种子、地图脚本、尺寸、全部玩家、启用的模组）写进游戏的 `Lua.log`，用来和刷图器离线
生成的结果逐格对比。只读：不改数据库、不改游戏状态、不消耗随机数，不影响存档；读档或后续回合不会记录。

**怎么用**：

1. 把这个 `MapDump` 文件夹复制到 `文档\My Games\Sid Meier's Civilization VI\Mods\MapDump`
   （发布包里在 `engine\mapgen\capture\MapDump`），在游戏的“附加内容 / 模组”里启用
   **MapDump (AutoCiv map capture)**，和平时的模组一起启用。需要风云变幻规则集。
2. 开一局新游戏，看到第 1 回合画面即可，不需要任何操作。可以连续开多局。
3. 输出在 `%LOCALAPPDATA%\Firaxis Games\Sid Meier's Civilization VI\Logs\Lua.log`（以 `MAPDUMP|` 开头的行）。
   游戏每次**启动**都会清空这个文件，所以在下次启动游戏之前导入：
   - 刷图器网页“设置”页签下的“一键验证”页：“从游戏日志导入新采集”，再对某个采集点“验证”；
   - 或命令行（在 `seedscout` 目录下）：`python mapgen\capture\collect.py` 把日志切成采集目录，
     按它打印的 `session.py` 命令离线生成，再 `python mapgen\capture\compare_capture.py <采集目录> <输出目录>`
     对比，输出第一个不一致的阶段和每个阶段的差异数。

完整说明见 [`docs/validation.md`](../../../../docs/validation.md)。日志行格式和校验在 `mapgen\capture\mapdump_format.py`，
模组本身的离线测试是 `tests\capture\test_mapdump_lua.py`。

---

**What it is**: a Civilization VI mod. On turn 1 of every **new** game it writes the map the game actually generated
(terrain, features, rivers, cliffs, resources, continents, goody huts, start positions) and the game setup (seeds,
map script, size, all players, enabled mods) to the game's `Lua.log`, so that Seed Scout's offline result can be
compared with it tile by tile. Read-only: no database changes, no game-state writes, no random-number draws, no
effect on saves; loading a save or later turns record nothing.

**How to use**:

1. Copy this `MapDump` folder to `Documents\My Games\Sid Meier's Civilization VI\Mods\MapDump` (in the release
   package it is `engine\mapgen\capture\MapDump`) and enable **MapDump (AutoCiv map capture)** in Additional Content
   next to your usual mods. Requires the Gathering Storm ruleset.
2. Start a new game and wait for the turn-1 screen; nothing else is needed. Several games in a row are fine.
3. Output: `%LOCALAPPDATA%\Firaxis Games\Sid Meier's Civilization VI\Logs\Lua.log` (lines starting with
   `MAPDUMP|`). The game clears this file at every launch, so import before the next launch: either the Seed Scout
   web page (Settings > validation: "import new captures from the game log", then "validate"), or from the
   `seedscout` folder `python mapgen\capture\collect.py`, the `session.py` command it prints, and
   `python mapgen\capture\compare_capture.py <capture dir> <output dir>` (first differing stage and per-stage
   mismatch counts).

Full guide: [`docs/validation.md`](../../../../docs/validation.md).
