# 使用说明 / Usage

## 1. 第一次启动

1. 解压 ZIP，双击 `SeedScout.exe`。控制台窗口里会显示本机地址（`http://127.0.0.1:<端口>/`），浏览器自动打开。
   只监听本机 127.0.0.1，不联网。可以加参数，例如 `SeedScout.exe --port 8765`。
2. 第一次打开时会从你电脑上的游戏和模组文本里生成中文名表（几秒钟，保存在 `%APPDATA%\AutoCivRoller\cache\`）。
   改了模组后，删除该文件即可重新生成。

## 2. 环境检测（“设置”页签下）

每一项有三种状态：✔ 正常；✘ 需要处理；○ 可选项不存在或仅提示。

| 项 | 说明 |
|---|---|
| 文明6 安装目录 | 自动从 Steam 注册表 / libraryfolders.vdf 查找；必须是 Steam 1.0.12.74 + 风云变幻 |
| 本地 Mods 目录 | “文档\My Games\Sid Meier's Civilization VI\Mods”（跟随“文档”的真实位置） |
| 创意工坊目录 | `steamapps\workshop\content\289070`（可选，只用于读取工坊模组） |
| 游戏缓存数据库 | `DebugGameplay.sqlite` / `DebugConfiguration.sqlite`：**是最后一次开局时的模组组合**。显示的时间比模组列表旧时会提醒“先进游戏开一局” |
| 刷图结果目录、实机采集目录 | 默认在 `%APPDATA%\AutoCivRoller\` 下 |

每一项都可以手动填写覆盖。刷图开始时会把两个缓存数据库复制一份快照，刷图过程中再开游戏不会影响正在进行的批次。

## 3. 刷图要求

- **从游戏配置导入**（页面顶部）：读取“文档\My Games\Sid Meier's Civilization VI\Saves”里你在游戏设置页保存的配置（.Civ6Cfg，单人、多人、热座，含自动保存的），填好下面的地图设置；也可以用“选择文件”打开别处的配置。勾选“带上种子”会把那一局的种子填进“指定列表”。没有带入的设置会逐条列出；模组和现在启用的不同时只提醒，刷图按现在启用的模组算。
- **地图脚本**：千河（Rivers）、大草原（Great_Steppe）排在最前，也可以选其它脚本。
- **尺寸**：文明数和城邦数按尺寸给默认值（与游戏设置界面一致），可以改。
- **我的领袖**：可搜索；留空 = 随机。刷图时其余 AI 和城邦按游戏种子算出真实的随机结果。
- **排除城邦**（可选，默认收起）：和游戏里选择城邦时去掉勾选一样，排除的城邦每张图都不会有。剩下的城邦不够时，每局只有剩下的那些，和游戏里一样。
- **其他文明的领袖**（可选，默认收起）：你是 1 号位，其他文明按游戏设置页从上到下是 2 号位、3 号位……点一个位置选领袖，不选的随机。和游戏的默认设置一样，领袖和文明都不能重复。
- **随机领袖池**（可选，默认收起）：和游戏里的领袖池 1、领袖池 2 一样，去掉勾选的领袖不会从这个池里抽到；“我的领袖”和其他位置都可以选“领袖池 1”或“领袖池 2”。
  用了这三项，开局时必须在游戏里设成一样（同样的城邦、同样的位置、同样的领袖池），否则同一对种子开出来的不是这张图。
- **种子**：随机 N 对 / 固定地图种子 + N 个游戏种子（地形相同，AI、城邦、出生点不同）/ 指定列表。
- **并行数**：巨大地图每个进程峰值约 1 GB 内存。
- **关键城邦**（可选）：选上的城邦刷出的每张图都一定有。缺任何一个的种子在生成地图之前就丢掉，页面上显示命中率和每张图大约多花的时间；自己填的种子缺关键城邦时不生成，结果表里显示“跳过”并写明缺哪个。条件里“只算关键城邦”也指这份名单。
- **游戏模式**（只在原版模式下显示）：天启模式（末日）、秘密结社模式会改变地图，勾选后整批图按这个模式生成，开局时在游戏里勾选同样的模式；默认按上一局游戏的设置勾选。其他模式不影响地图，不用选。和而不同模式不支持游戏模式。
- **筛选条件和评分权重**：见 [filters.md](filters.md)。可以存为命名预设。
- **模组设置**（“设置”页签下）：会在地图生成之后改地图的模组（Sukritact's Oceans、BD - Wetlands）：自动（按游戏里当前启用的模组）/
  全部关闭 / 逐个指定。

## 4. 运行与结果

开始、停止、继续；显示完成数、张/分钟、预计剩余时间。结果表可以按列排序，种子旁的“复制”按钮复制“游戏种子 地图种子”。
点一行打开这张图的详细报告（出生点 9 环逐格表、全部文明和城邦、全图）。历史批次可以在下拉框里重新打开。

**拿去开局**：高级设置里填“游戏种子”和“地图种子”；领袖（包括给其他文明指定的，位置也要相同）、文明数、城邦数、领袖池、排除的城邦、模组组合都要和刷图时一致，
其它设置用默认值（难度和速度不影响地图）。

## 5. 收藏

结果行或报告里点 ☆ 收藏。收藏页有备注和标签；原批次删除后，“打开报告”会按保存的设置重新生成这张图。
分享码和导出导入见 [share-codes.md](share-codes.md)。

## 6. 命令行（开发者）

```powershell
python seedscout\mapgen\roll.py --script Rivers.lua --size huge --human LEADER_TRAJAN --count 200 --workers 8
python seedscout\mapgen\roll.py --script Great_Steppe.lua --size huge --human LEADER_TRAJAN --map-seeds 777 --game-seeds random:100
python seedscout\mapgen\scout\scout.py report <输出目录>
```

`roll.py --help` 列出全部参数。结果写在 `--out` 目录的 `results.jsonl` / `results.csv`，可以随时中断，再次运行同样的命令会跳过已经算过的局。

## 7. 数据保存位置与卸载

`%APPDATA%\AutoCivRoller\`（可用环境变量 `AUTOCIV_ROLLER_HOME` 改到别处）：`config.json`（设置）、`runs\`（刷图结果）、
`favorites.json`、`validations\`、`captures\`、`db_snapshots\`、`cache\`。卸载 = 删除程序文件夹和这个目录。

---

**English summary.** Start `SeedScout.exe`; the app listens on 127.0.0.1 only. The environment page detects the
game, Mods, Workshop folders and the game's cache databases (they reflect the mod set of the last game you
started). Set map script, size, your leader (empty = random), seed mode, workers, filters and the post-mapgen
mod adaptations, then run. Results can be sorted, copied (game seed + map seed) and opened as a detailed
report. To play a result, enter both seeds in Advanced Setup with the same leader, player counts, excluded
city-states and mod set. State lives in `%APPDATA%\AutoCivRoller\`.
