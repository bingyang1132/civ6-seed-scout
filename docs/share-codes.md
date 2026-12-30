# 分享码与收藏导出 / Share codes

## 分享码

收藏页每条收藏有一行分享码，形如 `SS1:eyJzIjoiUml2ZXJzLmx1YSIs…`：

- `SS1:` 是版本前缀，后面是 base64url 编码的紧凑 JSON：地图脚本、尺寸、文明数、城邦数、领袖、地图种子、游戏种子、
  模组适配设置、玩法数据库指纹、关键城邦、备注前 200 字。
- 把分享码粘贴到收藏页即可导入；“打开报告”会在你的电脑上用同样的设置重新生成这张图。
- **同样的结果需要同样的模组组合和游戏版本**。指纹 = 玩法数据库里地貌、资源、文明、领袖类型列表的哈希；
  与你当前的数据库不同时，导入会提醒。
- 带非默认高级设置的图，分享码以 `SS2:` 开头；带游戏模式（原版）的以 `SS3:` 开头；排除了城邦或指定了其他文明领袖的以 `SS4:` 开头（多出的键 `x` = 排除的城邦，`l` = 从 2 号位起各位置的领袖，空 = 随机）；用了随机领袖池的以 `SS5:` 开头（多出的键 `r` = 从领袖池 1、2 里去掉的领袖，内容先用 zlib 压缩再编码；0.5.2 起支持）。旧版刷图器不认识这几种，会提示升级，不会按默认设置生成一张不一样的图。
- 分享码里没有个人信息、文件路径或游戏数据。

## 导出 / 导入文件

收藏页勾选后可以导出为一个小 JSON 文件（`"format": "autociv-favorites"`, `"version": 1`）。导入时合并，按“设置 + 种子”去重。
导入的数据会逐项严格校验（类型、长度、格式、数值范围），只当数据使用。

---

**English summary.** Each favorite has a one-line share code `SS1:<base64url JSON>` with script, size, player
counts, leader, both seeds, post-mapgen mod settings, a fingerprint of the gameplay database, key city-states and
the first 200 characters of the note. Pasting it on the favorites page imports it; the map is regenerated
locally. Identical results need the same mod set and game version (a fingerprint mismatch is reported).
Codes start with `SS2:` for non-default map options, `SS3:` for game modes, `SS5:` for random leader pools (`r` = leaders taken out of pools 1 and 2; zlib-compressed JSON; 0.5.2 and later) and `SS4:` for excluded city-states (`x`) or
leaders chosen for the other civilizations (`l`, by slot); older versions refuse them. Favorites can also be exported / imported as a small JSON file (merged, de-duplicated, strictly validated).
