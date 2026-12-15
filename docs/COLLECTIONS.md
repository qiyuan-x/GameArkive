# 图鉴与名称规则

## 分类依据

栏目顺序参考米游社平台的共建图鉴：[绝区零·绳网情报站](https://baike.mihoyo.com/zzz/wiki/)、[崩坏：星穹铁道·开拓者笔记](https://www.miyoushe.com/sr/wiki/)。它们不是客户端文件清单，也不等同于游戏内的全部菜单。只接入可以从本地文件识别的栏目；没有稳定来源的委托、任务、成就等不创建空栏目。

| 游戏 | 栏目顺序（无侧边栏分隔小标题，角色优先） |
| --- | --- |
| 绝区零 | 代理人、主角与 NPC（铃/哲置顶）、邦布、敌人、音擎、驱动盘、道具与其他模型、其他图像 |
| 星穹铁道 | 角色、非玩家角色、敌对物种、光锥、遗器、其他图像 |

- 绝区零：代理人 ID 和图标编号不互相推算，分别来自 `agents.json` 的 `id` 和 `icon`。主角（铃、哲）并入「主角与 NPC」栏目并排在最前。只有符合完整后缀规则的图片作为立绘，调频小图、信物、觉醒、头像、活动图、界面元素另分。驱动盘按套装展示已匹配图标，非 3D 模型。
- 星穹铁道：光锥按五位编号聚合。优先直接读取纹理、选择同名高清卡面。图层保留真实资源 ID，单独的数字横幅不能作为光锥收录。遗器对应各套装的部位图标，1–4 为隧洞遗器，5–6 为位面饰品，搜索可用套装名。
- 音擎只接受完整编号的 `Weapon_…` 和 `Weapon_…_Model` 根节点。按组件和来源择一，不把 `_Part` 子网格、动作、特效当成可切换模型。角色的纯挂件节点（如 `*_Weapon`、`*Weapon`、`*_Cockpit`、`*_Floater` 等）不会混入外观列表。
- 多人模型按实际骨架和网格归组。挽昼加载三人的关联资源（成女 `Sunbringer` 为艾尔妲、少女 `Lindverne` 为林德薇恩、萝莉 `CampusLead` 为德蕾琪娜）；席德（`Seed` / `SeedSr` 老席德）座舱和浮游装置从本体查看；独立部件不套用人物待机。默认只显示当前动作实际驱动的人物和关联部件，不给其余人物自动叠加待机。可用图层树的小眼睛单独查看同一模型内的其他网格，不拼接其他模型，不改变导出内容。

## 本地名称

内置名称在 `src/games/<游戏>/mappings/`，用户覆盖在 `data/mappings/<游戏>/`。仅录入经官方或权威数据源核实的中文与英文名称，未核实条目保留提取原代号。

- 绝区零的 `agents.json`、`protagonists.json` 用 `skins` 指定「角色代号:外观代号」对应的时装。后缀只用于拆分资源，不作为译名。星铁的 `characters.json` 用 `variants` 标记形态，用 `skins` 标记时装。
- 动画名称直接保留原始提取的 `AnimationClip` 名称，不进行翻译。动作分类是筛选项，不是动作名。
- `motion_bases` 限定同骨架的基础动作。只有衣饰轨道的待机合并同角色、同骨架、同动作尾名的基础轨道，例外由 `idle_bases` 指定；没有匹配动作时保留静姿。

例如在 `data/mappings/zzz/images.json` 指定一张图片的归属和分类：

```json
{"items":{"IconRole13_GaCha_S":{"cn":"星见雅","group":"调频图"}}}
```

更新映射后重新打开该库。游戏包或扫描范围变化则需要更新扫描。未确认的名称保留编号或代号，原始名称仍可检索。

## 核对来源

- 代理人名称参考[角色官网](https://zenless.hoyoverse.com/zh-cn/character)，图标、音擎、驱动盘编号和名称核对 [EnkaNetwork](https://github.com/EnkaNetwork/API-docs/tree/master/store/zzz)。邦布及部分剧情人物分别参考[邦布列表](https://genshin-builds.com/cn/zenless/bangboos)和[中英文角色对照](https://endub.cc/all/)。
- 绝区零时装核对[物品表 DRESS](https://zzz.gg/zh-hans/items)及官方[3.0 公告](https://zzz.mihoyo.com/news/164823)、[3.3 商城](https://zzz.mihoyo.com/news/166935)、[3.4 公告](https://zzz.mihoyo.com/news/167568)。星铁时装按 [AvatarSkin、ItemConfigAvatarSkin](https://github.com/DimbreathBot/TurnBasedGameData/tree/main/ExcelOutput) 的 ID、预制体和 ItemName 哈希对应中文文本，另参见[星铁 4.6 公告](https://hsr.hoyoverse.com/zh-cn/news/166468)。
- 星铁角色、光锥、命途和遗器编号核对 [StarRailRes](https://github.com/Mar-7th/StarRailRes/tree/master/index_min/cn)。敌对物种以本地模型代号及变体编号匹配 [TurnBasedGameData](https://github.com/DimbreathBot/TurnBasedGameData) 的配置和中文名称。共用模型可能对应多个物种，按变体显示代表名称，不等于完整怪物列表。
- 绝区零敌人优先使用 [Gachabase 正式版敌人表](https://zzz.gachabase.net/enemies/all/release?lang=chs) 的 `OfficialName_Monster_*` 与本地代号对照，区别使用同一前缀的不同敌人。变体没有独立条目时，后缀仅用于标明模型差异。
- 以上仅作离线对照。扫描、预览和导出读取用户指定的本地目录，运行时不连接上述站点。
