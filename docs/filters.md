# 筛选条件 / Filters

筛选条件是一张**条件列表**，每一行读起来像一句话，例如：

> **必须** 7 环内 资源（用途：建造/冶金；不含战略）同种≥2 的种类数 ≥ 1

全部“必须”条件都满足 = 通过；“加分”条件不淘汰地图，只影响排序。先按“是否通过”排序，再按分数排序。

## 一行条件由什么组成

| 部分 | 可选内容 |
|---|---|
| 模式 | **必须**（不满足就淘汰）/ **加分**（满足时 +权重，或每单位 ×权重） |
| 范围 | N 环内（1–15，城邦/奇观/文明/村庄可到 120）；可选“从第 M 环起”（例如第 1..5 环，不含出生格） |
| 可达 | 不限 / 陆路可达 / 同陆块 / 同大陆 / 隔海 |
| 对象 | 资源、地貌、地形（含丘陵/山脉）、自然奇观、城邦、其他文明出生点、部落村庄、淡水陆地格、沿河格、水域（湖/浅海/深海）、异大陆陆地格、按产出筛选的格、出生点属性 |
| 统计 | 数量（格数/个数）、种类数、**同种≥M 的种类数**（默认 M=2：同种 2 个可开该资源的行业）、最近距离（环）、产出总和 |
| 比较 | ≥、≤、=、介于 |

资源可以按**具体资源**（中文名，可搜索）、**类别**（加成/奢侈/战略/文物，可点成“✘ 排除”）、**和而不同用途**（行业类别）选择，几个方面同时满足（交集）；可选是否计入开局看不见的资源（默认计入）。

**“任一”组**：把相邻几行合成一组，组内满足任意一条即可（只支持一层）。每行可以复制、删除、停用、上下移动。

## 常用条件（“添加常用条件”菜单）

- 行业资源：建造/冶金 7 环、同种≥2、**不含战略资源**（战略资源开局不能开采）
- 指定资源：**安山岩 4 环内**（和而不同的巨石阵必须建在靠近安山岩的平坦地形上；换成别的资源即可要求任意资源）
- 马、铁各至少 2 格；自然奇观至少 1 个（10 环内）；关键城邦 15 环内（陆路可达）
- 异大陆 5 环内；海 9 环内；淡水格数；山脉格数；沿河 / 沿海 / 淡水出生；“任一”组示例；加分示例

## 能不能刷到：可行性提示

- **静态估计**：按地图尺寸（数据库 Maps.NumNaturalWonders、城邦数、陆地面积约 35%）粗略估计每条的通过率，并对过严的条件提示（例如小地图只有 4 个自然奇观，“5 环内 ≥2 个”约 4%）。不可能的条件（范围内格数不够、要求的奇观比全图还多）直接标出。综合通过率假设各条件独立，只是数量级。
- **运行中的统计**：每条条件单独的通过率、“瓶颈”（只因这一条没通过的地图数：放宽它就能多通过这么多）、全部必须条件同时满足的比例。
- **试算**：新版本刷出的每张图都存了一份出生点 15 环内的压缩摘要（约 5–7 KB/张）。修改条件后点“试算”，直接用以往同脚本、同尺寸批次的地图重新判断，不用重新生成地图。

## 数字的含义

- **距离 / 环**：六边形距离，横向卷绕，等于游戏里的“第几环”。
- **陆路可达**：只走陆地、不走山脉和不可通行地貌能连通；不算登船、隧道和领土。**同陆块**：陆地（含山）连通。**隔海**：不在同一陆块。
- **大陆 / 异大陆**：每格的大陆类型（游戏里大陆加成用的那个）。异大陆陆地格 = 大陆类型和出生格不同的陆地格。
- **浅海 / 深海 / 湖**：深海 = 海洋地形；湖 = 不超过 9 格的连通水域（与游戏的 IsLake 相同）；其余海岸地形为浅海。
  沿海出生 = 出生格紧邻浅海或深海（湖不算）。
- **河流**：格的 6 条边中有河。**淡水**：有河边，或 1 格内有湖或绿洲。
- **最近距离**：范围内一个都没有时算“无限远”：“≥”通过、“≤”不通过。
- **产出**：地形 + 地貌 + 开局可见资源 + 相邻地貌加成，按数据库规则计算；不含文明/领袖特性和改良，是近似值。

## 分享与旧版本

- **复制条件 / 粘贴条件**：条件码以 `SR1:` 开头，导入时严格检查（未知资源、超范围、格式错误都会拒绝）。地图分享码（`SS1:`）不带条件。
- 旧版本的预设、上次的要求和收藏里的旧条件（固定表单）会**自动转换**成条件列表，原来的评分权重变成“加分”条件，结果不变。

---

**English summary.** A filter is a list of rules; each rule reads like a sentence: *mode* (hard = must pass / soft =
adds weight when met or weight per unit), *region* (N rings, optional starting ring, reach: any / land-reachable /
same landmass / same continent / overseas), *selector* (resources by type, class - with exclusion, e.g. "not
strategic" - and Harmony in Diversity usage, features, terrain incl. hills/mountains, natural wonders, city-states by
type/category/key, other major starts, goody huts, fresh-water, river, water (lake/sea/ocean), foreign-continent
land plots, plots by yield, start properties), *aggregate* (count, distinct types, distinct types with at least M
copies, nearest distance, yield sum) and *comparison* (>=, <=, =, between). Adjacent rules can form one-level
"any of" groups. Templates include industry resources (construction/metallurgy, 7 rings, >=2 copies, strategic
excluded) and Andesite (RESOURCE_STONE) within 4 rings for Stonehenge. Feasibility: static per-rule estimates from
the map size (e.g. number of natural wonders), live per-rule pass rates with the bottleneck rule, and "trial"
re-evaluation of the stored per-map summaries (about 5-7 KB per map) of earlier runs. Rule lists can be shared as
`SR1:` codes; old fixed-form filters, presets and favourites are converted automatically. Nearest distance with
nothing found counts as infinitely far. Yields are approximations (no civ/leader traits, no improvements).
