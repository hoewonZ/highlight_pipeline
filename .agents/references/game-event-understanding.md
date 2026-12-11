# 游戏视频事件理解依赖

## 适用范围与依赖

供 [视频事件理解](../skills/video-event-understanding/SKILL.md) 在处理游戏素材时使用。先按通用证据流程核对素材，再用本参考理解项目产物、游戏线索与事件类别。

## 本项目产物与来源

- 工作目录通常含 `result/` 和 `tmp/`。检查 `result/scenes.json`、`result/game_sound.json`、`result/speech.json` 的 `video` 与目标录像。对应记录使用最终场景 `sc{idx}`、对话原数组零基下标 `sp{index}`、场景音原数组零基下标 `zn{index}`。旧场景缺编号时记文件及数组位置。全片时长优先核对录像或 `scenes.stats.duration_sec`。
- `scenes.json.scenes[]` 的 `category/subtype/reason` 描述画面。类别包括 `gameplay`、`game_ui`、`non_game_ui`、`cutscene`、`dialogue`、`loading`、`death`、`black` 和 `unknown`。玩法区间内可能有探索、多个动作或交战。
- 同位置配对 `frames[i]` 和 `frame_times[i]`，在 `tmp/frames` 查实际文件，参考 `frame_roles[i]` 和对应 `vlm_frame_results[i]`。缺显式帧列表时可查旧版 `frame_time`、来源映射及 `scene_NNN.jpg`，确认实际对应关系后才使用。
- `source_scene`、`source_scene_indices`、`scene_id_map`、`scene_overlap_map` 和后处理前记录可追溯来源。`death_candidates[]` 是候选采样，检查 `frame_time/frame_path/status`、分类和当前关联的 `scene_idx` 或 `scene_indices`。`start/end` 可能只是候选窗口。黑屏、加载、菜单与未知标签可提供转场线索。场景标签、红色画面或低血量不足以单独确认身死机制或结果。
- `game_sound.json.zones[]` 的 `start/end/type` 主桶为 `combat/speech/music/ambience/silence`，历史产物还可能有 `travel/dialogue/unknown`。查看可用的 `ast_raw/ast_conf/ast_top/has_speech/speech_conf`。粗分类可能来自 FFT 或 AST 折叠。战斗音提示活跃区间，胜负、敌人及交战主体需其他证据。
- `speech.json.speech[]` 提供 `start/end/text/speaker`，可能含 `player_id/emotion`。区分玩家、未确定玩家、NPC 和其他声源，通过 `players[]` 查已标记身份。表情及归属是分析或人工标记，仍需结合实际语音。游戏音语音与从同一游戏音转写的 NPC 台词存在依赖。玩家可能计划、猜测、回忆、开玩笑或描述另一玩家的视角。匹配的 `tmp/raw`、`tmp/sep` 或 `tmp/preview_audio` 可能有可复听音轨。

## 线索与连续追踪

### 目标、对话与连续追踪

- 识别玩家或 NPC 提及的目标、计划、提醒、命令、请求、强调、策略判断、评价、个人理解和复盘，保留原话、时间、对象和来源。分别判断话语本身、其指向与后续实际行动；猜测、提议和转述不等同于机制、胜负或事件事实。
- 依据上下文和可用原声的重音、语速、停顿、语调推测口吻，如疑问、提醒、玩笑或沮丧。仅凭转写时标为语义推测；有歧义或缺原声时留未知，影响判断时复听。不要凭背景音乐、音量或单帧断言玩家情绪和关系。
- 可参考“提出目标→探索或准备→尝试→结果或复盘”“NPC 线索→行动→回应”“受阻→观察机制→调整策略→再尝试”等结构追踪前后证据；它们不是固定顺序或必备步骤。按对象、场地、时间、动作和指代核验，允许多次尝试、交叉或中断；未找到关联或结果时保留待查，不补造因果。
- 关键时段可能没有对白：画面、游戏音或界面可提供独立线索，结合前后意图核验，不把静默当作无事件。长距离跳切前检查中间的入场、界面、线索和结果；`black`、`unknown` 等标签可能误判，按原始帧或视频核对。

### 有证据的战中 CG 与阶段变化

先核对本片是否呈现可辨认的对手、阶段或机制变化，再决定是否启用以下核验。普通交锋、受击、剧情倒地和操控恢复按对应画面记录。

- 将战中 CG 作为继续追踪同一交锋的线索。查看 CG 进入前的触发动作和恢复操控后的画面，核对新形态、血条或阶段提示、首招、机制变化与玩家应对。确认转阶段时，记录触发点、关键演出、新形态亮相（如有）和阶段代表性交锋的原片区间；转阶段使用 `combat/phase_change`，后续交锋归入对应实战事件，与同一次尝试关联。
- 二阶段及更后阶段的可辨认亮相与实际攻防均列入重点证据。依据画面与行动连续性核验同轮推进、重试或换敌；若重试直接进入后续阶段，核对是否沿用检查点，并向前追溯已跳过阶段的决胜、可辨认的过关画面及阶段转换，分别记录原片区间和所属尝试。阶段证据不足时标记待查，并继续追踪实际胜负。

## 游戏事件类别

沿用[通用清单格式](../skills/video-event-understanding/references/event-catalog.md)，对游戏事件使用以下类别和子类。源画面、声音及说话人类别与事件类别分别保存。

| `type` | 常用 `subtype` 与线索 |
| --- | --- |
| `combat` | `encounter` 交锋、`attempt` 一次尝试、`phase_change` 阶段变化。结合敌人、目标、场地与行动连续性。 |
| `action` | `maneuver` 操作、`interaction` 触发装置或交互、`objective` 执行目标。 |
| `outcome` | `death` 身死、`defeat` 失败、`victory` 获胜、`respawn` 复活、`reward` 结算或取得物品。 |
| `exploration` | `travel` 移动、`discovery` 发现地点、物品或机制。 |
| `narrative` | `cutscene` 过场、`npc_exchange` NPC 剧情互动、`story_change` 剧情进展。 |
| `interface` | `menu/equipment/map/external` 等界面操作。 |
| `transition` | `location/loading/session` 等状态切换。 |
| `conversation` | `coordination/reaction/review/topic` 等对话事件。 |
| `unknown` | `unresolved` 有线索但性质待查。 |

同一对象与目标的多次尝试可分别定位并用 `part_of` 或 `retry_of` 关联。复盘、反应或结果按语义用 `responds_to` 或 `outcome_of` 关联。敌人、场地、目标、机制和时间连续性是关联线索，只有共时不足以确认同一件事。

事件存在与结果分别判断。录像中出现可定位的结果提示或相关发言时，核对其指代、实际画面和先后顺序。

## 核验与交接

按通用证据流程分别核验事件存在、身份、结果、原因和边界，写入同一事件及问题 ID。来源、覆盖、未知项及局部更新沿用[事件清单约定](../skills/video-event-understanding/references/event-catalog.md)；按[游戏事件与预览评分](game-event-scoring.md)另附可复算的派生评分证据，不改变事实判断。
