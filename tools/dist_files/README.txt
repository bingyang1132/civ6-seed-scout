Civ6 Seed Scout / 文明6 刷图器   version {VERSION}
=====================================================================

中文
----
刷图器在本机离线复现《文明6》的地图生成（地图脚本 + 随机玩家），按你设定的条件批量筛选种子，
并在浏览器里显示结果。它直接调用你电脑上已安装游戏的 DLL 和数据库，不包含任何游戏文件。

系统要求
  * Windows 10 (1903 或更新) / Windows 11，64 位。
  * Steam 版《文明6》1.0.12.74（当前正式版），并已安装「风云变幻 Gathering Storm」DLC。
    没有风云变幻时，引擎无法加载 GameCore，会在检测页面报错；其它版本（例如 Epic 版的不同构建）
    会被构建校验拒绝，不会给出错误结果。
  * 使用 MOD 地图脚本（例如 Rivers、Great_Steppe）需要订阅/安装对应的模组（多样性和谐 HID 等）。
  * 至少用你要刷图的模组组合进入过一次游戏（开局即可），让游戏生成
    文档\My Games\Sid Meier's Civilization VI\Cache 里的 DebugGameplay.sqlite / DebugConfiguration.sqlite。
    刷图器读取这些缓存数据库；如果改了模组组合，请再开一局让缓存更新。
    刷图器会保存一份和而不同局的数据：之后游戏停在主菜单、缓存被原版数据覆盖时，自动使用保存的那份。
  * 不需要安装 Python：runtime\ 文件夹里带有私有的 Python 3.12、numpy、Pillow 和 VC 运行库。
  * 游戏可以同时运行，刷图器只读游戏目录、模组目录和创意工坊目录，从不修改它们。

第一次使用
  1. 把压缩包解压到任意文件夹（路径可以含空格和中文）。不要直接在压缩包里运行。
  2. 双击 SeedScout.exe（或 SeedScout.bat）。会打开一个控制台窗口，并在浏览器中打开刷图器页面。
     SeedScout.exe 没有数字签名，Windows SmartScreen 可能提示「已保护你的电脑」：
     点「更多信息」→「仍要运行」。个别杀毒软件可能误报，可以把文件夹加入信任。
  3. 先看「设置 → 环境检测」：游戏目录、模组目录、创意工坊目录和缓存数据库应自动找到；
     找不到时可以在设置里手动填写。
  4. 关闭控制台窗口即停止刷图器（后台计算也会一起结束）。

数据保存位置
  设置、刷图结果、收藏和数据库快照保存在 %APPDATA%\AutoCivRoller\
  （设置环境变量 AUTOCIV_ROLLER_HOME 可以改到别处）。程序文件夹本身不会被写入。

卸载
  关闭刷图器后删除解压出来的 Civ6SeedScout 文件夹；如果不再需要设置和结果，
  再删除 %APPDATA%\AutoCivRoller\。没有注册表项，也没有安装程序。

说明
  本工具与 Firaxis Games、2K、Take-Two 没有关联。《文明》是其各自所有者的商标。
  结果是离线模拟，与游戏内实际地图一致性已在多张实测地图上验证，但不能保证所有设置组合都一致。


English
-------
Seed Scout reproduces Civilization VI map generation (map script + random players) offline, filters
seeds in bulk by your criteria and shows the results in your browser. It calls the DLLs and databases of
the game installed on your PC; it contains no game files.

Requirements
  * Windows 10 (1903 or later) / Windows 11, 64-bit.
  * Civilization VI, Steam, version 1.0.12.74 (current release) with the Gathering Storm expansion.
    Without Gathering Storm the engine cannot load GameCore and the detection page shows an error; other
    game builds are rejected by a build check instead of producing wrong maps.
  * Mod map scripts (e.g. Rivers, Great_Steppe) need the corresponding mods (Harmony in Diversity etc.).
  * Start at least one game with the mod set you want to roll for, so that the game writes
    DebugGameplay.sqlite / DebugConfiguration.sqlite to Documents\My Games\Sid Meier's Civilization VI\Cache.
    Seed Scout reads these cache databases; start a game again after changing your mods.
  * No Python installation is needed: runtime\ contains a private Python 3.12 with numpy, Pillow and the
    Visual C++ runtime DLLs.
  * The game may be running at the same time. The game, Mods and Workshop folders are only read, never written.

First run
  1. Extract the ZIP anywhere (spaces and non-ASCII characters in the path are fine). Do not run it from
     inside the ZIP.
  2. Double-click SeedScout.exe (or SeedScout.bat). A console window opens and the app opens in your browser.
     SeedScout.exe is not code-signed: Windows SmartScreen may say "Windows protected your PC" - click
     "More info" -> "Run anyway". Some antivirus products may flag unsigned programs; allow the folder.
  3. Check the environment page: game, Mods and Workshop folders and the cache databases should be found
     automatically; otherwise enter them in the settings.
  4. Closing the console window stops Seed Scout, including running batches.

Where state is kept
  Settings, results, favorites and database snapshots: %APPDATA%\AutoCivRoller\
  (set the environment variable AUTOCIV_ROLLER_HOME to use another folder). The program folder is not written to.

Uninstall
  Close Seed Scout and delete the extracted Civ6SeedScout folder; delete %APPDATA%\AutoCivRoller\ as well if
  you no longer need the settings and results. There are no registry entries and no installer.

Notes
  Not affiliated with Firaxis Games, 2K or Take-Two Interactive. Civilization is a trademark of its owners.
  Results are an offline simulation, verified against several in-game maps; identical results for every
  possible setting combination are not guaranteed.

Licence: MIT (LICENSE.txt). Bundled third-party software: THIRD_PARTY_NOTICES.txt and licenses\.
Runtime: Python {PYVER}.
