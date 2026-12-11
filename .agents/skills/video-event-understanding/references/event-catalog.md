# 事件分类与交接格式

## 客观分类

以可观察的动作、变化或话题为单位。移动、普通对话和界面操作若构成可辨认的一件事，同样记录。连续重复信号先检查是否属于同一过程，纯背景状态只作证据或上下文。类型依赖可扩展类别和子类。

| 类别 `type` | 常用 `subtype` 与判定线索 |
| --- | --- |
| `action` 动作或互动 | `interaction` 互动，`objective` 执行目标，其他子类按素材定义。 |
| `outcome` 状态或结果 | 按可观察结果选择子类，主体和原因可未知。 |
| `exploration` 移动或发现 | 按可观察的移动或发现选择子类。 |
| `narrative` 叙事内容 | 按素材记录可辨认的叙事片段或变化。 |
| `interface` 界面操作 | 连续浏览或操作可以归为一次事件，子类按素材定义。 |
| `transition` 状态切换 | `location` 换场，`session` 开始、暂停或恢复。 |
| `conversation` 对话事件 | 按可辨认的话题或交流过程选择子类；若只作为另一事件的证据，可保留在其证据表中。 |
| `unknown` 暂无法归类 | `unresolved` 有可定位的线索但暂时无法判断性质，记录可区分的解释。 |

优先复用类别。需要细分时增加客观子类，保留 `type` 上层桶并写明判定依据。源 `category/type/speaker` 与事件类型分别记录。使用描述事实的标题。类型扩展由对应技能提供，已有清单中的类别、编号和核验结果保持可读取。

## 关联与边界

- 候选证据可以通过主体和对象、场地和目标、动作与结果的连续性、明确指代或前后承接相连。时间相交只用于查找邻近线索。两条记录互不独立或互相矛盾时，写清它们各自支持的内容。
- 同一对象与目标的多次尝试分别定位，用 `part_of` 归入上层事件或用 `retry_of` 引用前一次。回顾、反应或结果可作为独立事件通过 `responds_to`、`outcome_of` 相连。只有时序证据可用 `follows`。有合理关联但尚无法判定用 `possible_link`。结果、因果或对象身份缺证据时写成待查问题。相关证据可跨事件复用。
- 事件 `start/end` 取动作本身可定位的范围，标明 `observed`、`estimated` 或 `unknown`。只知道一侧时另一侧用 `null`。瞬时状态可用同一秒数表示点事件。需要表达一个跨中断的上层事件时用子事件保留每次尝试范围。同期事件可以相交，时轴可以留白。前情及事后对话留在自己的证据时间。

## 事件清单 v1

工作目录的 `event_catalog.json` 是两个技能共享的交接文件。所有时间沿用原录像秒数。按 `start` 排列已定位事件，局部复核沿用原 ID 并保留其他范围的条目。顶层包含以下字段。

| 字段 | 约定 |
| --- | --- |
| `schema_version`、`video` | 版本 `1`，与本次分析匹配的录像路径或用户给定标识。 |
| `sources` | 以相对工作目录的路径为键，保存 `status`（`read/missing/excluded`）及已读 JSON 的 `sha256`（原始文件字节），可补 `reason`。 |
| `coverage` | 目标范围 `requested`，逐源实际扫过的 `scanned`（路径到区间列表），以及 `gaps`（时间、受影响源与原因）。区间用 `[start,end]` 数组表示，`end` 未知时用 `null`。完整扫描某源的范围与该源每秒都有记录是两回事。 |
| `events` | 下述事件对象列表。 |
| `unlocated_cues` | 暂无法绑定到事件时间的有意义线索，保留 `ref`、`observation` 和 `reason`。无条目时用空数组。 |

每个事件包含 `id`（如 `ev-001`）、`type`、`subtype`、`title`、`start`、`end`、`bounds`（`start` 和 `end` 各含 `status` 和 `reason`）、`occurrence`、`claims`、`evidence`、`relations`、`verification`。

- `occurrence` 含 `status`、`reason`、`evidence_ids`。状态取 `confirmed`（证据足以确认这一层级的事件）、`likely`（可信线索，仍缺确认）、`possible`（弱或冲突线索）、`refuted`（已有反证）。事件存在已确认时，结果仍可能未知。
- `claims` 逐项写 `id`、`field`（如主体、对象、类型、结果、原因、顺序、边界）、`value`、`status`、`evidence_ids`。状态为 `confirmed/likely/possible/unknown/refuted`，未知值用 `null`。竞争解释可用同一 `field` 的多个判断分别记录。每个判断引用直接支持或反驳它的证据。
- `evidence` 每项写事件内唯一的 `id`、`kind`（`scene/zone/speech/frame/video/audio`）、`ref`（相对路径加记录编号或媒体时间）、`start/end`、`role`（`supports/contradicts/context`）、`observation`（原始观察及对应的判断）。区分模型描述、转写和实际查看的原始媒体。
- `relations` 每项写 `type`、`event_id`、`reason`，目标须在同一清单内。无关系用空数组。
- `verification` 每项写 `id`、`target`（`occurrence` 或 claim ID）、`question`、`window`（原片 `[start,end]` 搜寻窗口）、`method`（`frame/video/audio`）、`status`、`evidence_ids`、`finding`。待查用 `pending` 和空观察，实际核验后用 `resolved`、`inconclusive` 或 `unavailable`，追加实际检查的证据并更新相应判断。确认为反证的问题同样可 `resolved`。需要更换方法时保留已查过的材料及结果。

例如，两人交谈的发生已确认，谈话中提及的某件事是否发生仍需单独判断。稍后的回顾若明确指向该事，可按语义关联。核验发现先前合并了两件事时，拆出独立事件并更新关联，保留可追溯的原证据。

交接前核对来源指纹和所有引用、已扫范围、非负且有序的边界、待查问题与实际结论。保存前回读现有清单并合并非本次范围的事件和核验。源文件指纹改变时，先重新比对受影响的记录和时间。局部更新后若仍有旧源证据，给这些证据单独标记 `source_sha256`，在 `coverage.gaps` 标出对应范围待重新比对。仍与同一原片匹配的已核验媒体证据可继续引用。

## 游戏派生评分

按[游戏事件与预览评分](../../../references/game-event-scoring.md)增加scoring_model、scoring_assessments和每事件scoring。evidence允许kind: score，明确派生计算及真实来源；它不参与occurrence的事实证明。保留公式、实际区间、分母、分类时长/占比/系数、有效对白、排除理由、分项贡献和综合分。
