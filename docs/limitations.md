# 限制 / Limitations

- **游戏版本**：只支持 Steam 版《文明6》**1.0.12.74**，并且必须安装 **风云变幻（Gathering Storm）**。
  刷图器在本进程里加载你电脑上游戏自带的 GameCore 和 Lua 运行库；加载前有构建校验，其它版本（包括 Epic 版的不同构建）
  会被拒绝，而不是给出错误的地图。
- **模组组合**：刷图读取游戏的缓存数据库，它对应**最后一次开局时**启用的模组。换了模组组合后，先进游戏用新组合开一局。
  刷图时的模组组合必须和你实际开局时一致，否则种子对应的地图会不同。
- **地图生成之后改地图的模组**：支持 Sukritact's Oceans（海带和海洋资源）和 BD - Wetlands（沼泽）。
  其它在开局后用玩法脚本改地图的模组不会被模拟；检测到这类已启用的模组时会给出警告。
- **库佩（Kupe，海上出生）**：AI 是库佩的局照常生成（千河、大草原没有深海，库佩和其他文明一样在陆地出生；
  有大洋的地图上按游戏的规则放到海上）。你自己选库佩的局也照常生成；在有大洋的地图上你会出生在海里，按出生点设的条件基本没有参考价值。
  含库佩的局还没有和实机逐格对比过。
- **多人游戏**：多人默认设置（开局位置“平衡”等）没有实现；只针对单人游戏。
- **产出数值**：报告和筛选里的粮锤等是近似值，不含文明/领袖特性、模组用修改器加的产出、改良和宜居度。
- **中文名**：从本机游戏、模组和创意工坊的文本文件里抓取，与实际启用的模组可能有出入。
- **系统**：Windows 10 1903 或更新、64 位。程序没有数字签名，可能触发 SmartScreen 或杀毒软件提示。

---

**English summary.** Steam build 1.0.12.74 with Gathering Storm only (other builds are rejected by a build
check). The mod set is taken from the game's cache databases, i.e. the mods of the last game you started: start
one game after changing mods, and play with the same mod set you rolled with. Post-mapgen map changes are
modelled for Sukritact's Oceans and BD - Wetlands only. Games with an AI Kupe (ocean-start leader) are generated
(on Rivers / Great Steppe he starts on land like everyone else); playing Kupe yourself is generated too, but on maps with
an ocean you start at sea, so start-based conditions mean little. Games with Kupe are not yet verified against the game.
Single player only. Yields are approximations. Display names come from the local game and mod text files.
