# 筛选条件 / Filters

不填或填空的条件不检查。先按“是否通过筛选”排序，再按分数排序。

## 数字的含义

- **距离 / 环**：六边形距离，横向卷绕，等于游戏里的“第几环”。
- **陆路可达**：只走陆地、不走山脉和不可通行地貌能连通；不算登船、隧道和领土。**同陆块**：陆地（含山）连通。
- **大陆 / 异大陆**：每格的大陆类型（游戏里大陆加成用的那个）。最近异大陆 = 最近一块大陆类型和出生格不同的陆地格。
- **浅海 / 深海 / 湖**：深海 = 海洋地形；湖 = 不超过 9 格的连通水域（与游戏的 IsLake 相同）；其余海岸地形为浅海。
  **沿海** = 出生格紧邻浅海或深海（湖不算）。
- **河流**：出生格 6 条边中有河。**淡水**：有河边，或 1 格内有湖或绿洲。
- **资源后面的 ?**：开局看不见，要科技或市政揭示（报告里写了是哪项）。
- **产出**：地形 + 地貌 + 开局可见资源 + 相邻地貌加成，按数据库规则计算；不含文明/领袖特性和改良，是近似值。

## 常用条件

| 条件 | 含义 |
|---|---|
| 关键城邦在 N 环内 | 默认不选；可以指定任意城邦（例如哈瓦那、阿卡德） |
| 关键城邦陆路可达 | 关键城邦与出生点陆路连通 |
| 异大陆在 N 环内 | 出生点 N 环内有不同大陆类型的陆地 |
| 海洋在 N 环内 | 出生点 N 环内有浅海或深海 |
| 淡水 / 河流 | 出生格有淡水 / 有河 |
| 3 环锤、粮 | 第 1–3 环的产出之和下限 |
| 最近文明距离 | 最近的其他主要文明出生点至少 N 格 |

## 和而不同（Harmony in Diversity）专属条件

数据库里没有和而不同的数据表时这些条件自动隐藏。

- **行业类别 = 资源用途**（建造、冶金、庄稼……共 28 类，每种资源通常两种用途，例如铁 = 建造 + 冶金）。
  条件：属于所选用途、且 N 环内同一种资源至少 M 个的**资源种类数** ≥ K；“每类至少 k 种”要求每个所选用途各自 ≥ k 种。
  可以选择是否计入开局看不见的资源。内置预设“和而不同：建造/冶金 7环”。
- 一种资源同时属于两个所选用途时，总种类只算一次，两个用途各算一次。

## 其它条件

- **自然奇观**：N 环内至少 K 个，或指定奇观都在 N 环内（多格奇观算 1 个，距离取最近的一格）。
- **战略资源**：按资源分别设 N 环内的最少**格数**（开局看不见的也计入）。
- **淡水格 / 山脉格**：第 1..N 环（不含出生格）中的格数，上下限可选。淡水格 = 有淡水的陆地格；山脉格 = 地形是山脉的格。

## 分数

关键城邦越近越高，异大陆、海洋、淡水各加分，再加 3 环锤粮、奢侈资源种类、村庄数；权重可以在页面上调整。

---

**English summary.** Empty conditions are not checked. Distances are hex rings with horizontal wrap. Conditions:
key city-states within N rings (optionally land-reachable), foreign continent within N, sea within N, fresh
water / river at the start, ring-3 production and food, distance to the nearest major civ, natural wonders,
strategic resource tile counts, fresh-water and mountain tile counts in rings 1..N, and - with Harmony in
Diversity - industry (resource usage) classes: at least K resource types of the selected usages with at least
M copies each within N rings. Yields are approximations (no civ/leader traits, no improvements).
