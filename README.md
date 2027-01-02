# Civ6 Seed Scout / 刷图器

[中文](#中文) | [English](#english)

## 中文

**刷图器**在你自己的电脑上离线复现《文明6》的开局地图生成（地图脚本 + 随机文明和城邦），按你设定的条件
批量筛选种子，在浏览器里显示结果。输出是“游戏种子 + 地图种子”，在游戏的高级设置里填入即可开出同一张图。

它不包含任何游戏文件：运行时直接读取你电脑上已安装的游戏、模组和游戏缓存数据库。

创意工坊介绍页：<https://steamcommunity.com/sharedfiles/filedetails/?id=3854550421>

### 能做什么

- 批量刷图：选地图脚本（千河 Rivers、大草原 Great_Steppe 等）、尺寸、你的领袖、种子范围、并行数。
- 从游戏配置导入：读取你在游戏设置页保存的配置，自动填好地图、尺寸、领袖等设置，可以选择带上种子。
- 排除城邦、指定自己和其他文明的领袖、随机领袖池 1 和 2，与游戏设置页一致。
- 地图高级设置：世界纪元、温度、降雨量、海平面、资源、启动位置，按地图脚本提供，与游戏“高级设置”一致（非默认设置已用游戏核心离线对比）。
- 游戏模式（原版环境）：天启、秘密结社会改变地图，勾选后按这个模式生成。
- 地图指纹：判断两台电脑、两个和而不同版本刷出的图会不会一样。
- 关键城邦一定出现：选上的城邦刷出的每张图都一定有，拿到种子按默认设置开局即可，不用在游戏里设城邦。
- 筛选和打分：出生点附近的关键城邦、异大陆、海洋、淡水、河流、自然奇观、战略资源、山脉格、
  和而不同（Harmony in Diversity）的行业资源等，见 [docs/filters.md](docs/filters.md)。
- 必须条件视图：在结果表上方勾掉部分“必须”条件，立即看到放宽后哪些图能通过，不用重新刷图。
- 每张图的详细报告：出生点 9 环逐格（地形、地貌、河流、资源）、全部文明和城邦、全图缩略图。
- 收藏与分享码：收藏的图可以导出或用一行 `SS1:…` 分享码发给别人，见 [docs/share-codes.md](docs/share-codes.md)。
- 自动抽检：你开过的局，第 1 回合的存档里有整张地图。刷图器会重新生成这张图并逐格比对，默认打开，不需要装模组。
- 一键验证：用 MapDump 采集模组记录真实开局，再离线重新生成并逐项对比，见 [docs/validation.md](docs/validation.md)。

### 系统要求

- Windows 10 (1903 或更新) / Windows 11，64 位。
- Steam 版《文明6》**1.0.12.74**，并安装 **风云变幻（Gathering Storm）**。其它版本会被构建校验拒绝。
- 用你要刷图的模组组合**至少开过一局游戏**（游戏才会写出缓存数据库）。刷图器会保存一份和而不同局的数据；之后游戏停在主菜单、缓存被原版数据覆盖时，自动使用保存的那份。
- **原版环境（试验性）**：没有安装或没有启用和而不同时，自动切到原版模式，使用游戏自带的地图脚本。原版模式与实机逐格对比过 2 局（大陆、小），完全一致；其他地图和尺寸还没有与实机对比过。需要先在不启用和而不同的情况下用风云变幻规则开过一局。
- 支持的地图生成后改图模组：Sukritact's Oceans、BD - Wetlands。
- 含库佩（海上出生）的局照常生成；你自己选库佩时，在有大洋的地图上出生在海里，按出生点筛选意义不大。

限制和已知差异见 [docs/limitations.md](docs/limitations.md)。

### 下载和使用

1. 从 [Releases](../../releases) 下载 `Civ6SeedScout-<版本>-win64.zip`，解压到任意文件夹（路径可以含空格和中文）。
2. 双击 `SeedScout.exe`（或 `SeedScout.bat`）。会打开控制台窗口，并在浏览器打开刷图器页面。
   程序没有数字签名，SmartScreen 提示时点“更多信息” → “仍要运行”。
3. 先看“设置 → 环境检测”页，再到“刷图要求”页开始。详细说明见 [docs/usage.md](docs/usage.md)。
4. 关闭控制台窗口即退出（后台计算一起结束）。

**和而不同更新后**：需要在和而不同规则下新开一局进到第一回合，刷图器会自动同步数据。此前刷图可能导致不一致。

设置、结果和收藏保存在 `%APPDATA%\AutoCivRoller\`，程序文件夹不会被写入。

### 从源码运行（开发）

需要 Python 3.12 x64、numpy、Pillow。

```powershell
python seedscout\mapgen\app\server.py --open          # 网页界面
python seedscout\mapgen\roll.py --help                # 命令行批量刷图
cmd /c seedscout\mapgen\cext\build.bat                # 可选：编译 C 加速模块（快约 4–5 倍，需要 MSVC 2022 Build Tools）
python -m unittest discover -s tests\app              # 测试（另有 tests\scout；tests\capture 见文件头）
python tools\build_seedscout.py --version 0.5.4       # 打包 dist\Civ6SeedScout-0.5.4-win64.zip（需要 MSVC 2022 Build Tools）
```

目录：`seedscout\mapgen\`（地图生成、`app\` 网页界面、`scout\` 分析与筛选、`setup\` 随机玩家、`capture\`
采集模组与对比器）、`seedscout\luahost\hks.py` 和 `seedscout\native\gamecore_host.py`（在本进程里加载用户自己的
游戏 DLL）、`tests\`、`tools\`（打包脚本与启动器源码）、`docs\`。

### 致谢与许可

感谢 [利牙菠萝](https://space.bilibili.com/542430892) 的赞助。

MIT，见 [LICENSE](LICENSE)。第三方组件见 [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md)。

本项目与 Firaxis Games、2K、Take-Two Interactive 没有关联。《文明》是其各自所有者的商标。

---

## English

**Civ6 Seed Scout** reproduces Civilization VI map generation (map script + random civilizations and
city-states) offline on your own PC, filters seeds in bulk by your criteria and shows the results in your
browser. The result is a *game seed + map seed* pair; enter both in the game's Advanced Setup to start
exactly that map.

It contains no game files: at run time it reads the game, mods and cache databases installed on your PC.

### Features

- Bulk rolling: map script (Rivers, Great_Steppe, ...), size, your leader, seed ranges, parallel workers.
- Import a configuration saved on the game's setup screen (.Civ6Cfg): map, size, leader and options are filled in,
  seeds on request.
- Vanilla rules: maps for the Apocalypse and Secret Societies modes, which change the map.
- Map fingerprint: tells whether two PCs or two Harmony in Diversity versions give the same map for a seed pair.
- Key city-states are guaranteed: every map of a batch contains the city-states you pick, so a seed can be
  played with default game settings.
- Filters and scoring: key city-states near the start, foreign continents, sea, fresh water, rivers, natural
  wonders, strategic resources, mountain tiles, Harmony in Diversity industry resources
  ([docs/filters.md](docs/filters.md)).
- Required-condition view: untick some required conditions above the results table to see at once which maps pass with
  the rest, without generating maps again.
- Per-map report: 9 rings around the start plot tile by tile, all civilizations and city-states, map overview.
- Favorites and share codes ([docs/share-codes.md](docs/share-codes.md)).
- Automatic check (on by default): reads the turn-1 save of your latest game, generates the same map again and compares it
  plot by plot. No mod needed. After a Harmony in Diversity update, start a new game first.
- One-click validation against real games recorded with the MapDump capture mod
  ([docs/validation.md](docs/validation.md)).

### Requirements

- Windows 10 (1903 or later) / Windows 11, 64-bit.
- Civilization VI from Steam, version **1.0.12.74**, with **Gathering Storm**. Other builds are rejected by a
  build check.
- Start **at least one game** with the mod set you want to roll for (the game then writes its cache databases).
- Supported mods that change the map after map generation: Sukritact's Oceans, BD - Wetlands.
- Games with Kupe (ocean-start leader) are generated normally; if you play him on a map with an ocean you start
  at sea, so start-based conditions mean little.

Limitations: [docs/limitations.md](docs/limitations.md).

### Download and use

1. Download `Civ6SeedScout-<version>-win64.zip` from [Releases](../../releases) and extract it anywhere.
2. Run `SeedScout.exe` (or `SeedScout.bat`). A console window opens and the app opens in your browser.
   The exe is not code-signed; on a SmartScreen warning click "More info" -> "Run anyway".
3. Check the environment page, then set up a roll. See [docs/usage.md](docs/usage.md).
4. Close the console window to quit (running batches stop too).

Settings, results and favorites are kept in `%APPDATA%\AutoCivRoller\`; the program folder is never written.

### Running from source

Python 3.12 x64 with numpy and Pillow; see the commands in the Chinese section above
(`seedscout\mapgen\app\server.py --open`, `seedscout\mapgen\roll.py`, the optional C extension, the tests and
`tools\build_seedscout.py`, which builds the release ZIP with a private Python runtime).

### Acknowledgements and license

Thanks to [利牙菠萝](https://space.bilibili.com/542430892) for sponsoring this project.

MIT, see [LICENSE](LICENSE). Third-party components: [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).

Not affiliated with Firaxis Games, 2K or Take-Two Interactive. Civilization is a trademark of its owners.
