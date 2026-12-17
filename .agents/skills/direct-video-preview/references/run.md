# 执行手册

## 环境与命令

PowerShell 示例。把 $video 换成用户路径，$job 选可用磁盘上的独立工作目录。不同文件使用不同目录。同一任务恢复时复用原路径。示例数字按实际输入替换。

```powershell
$skill = Join-Path $env:CODEX_HOME 'skills/direct-video-preview'
$cli = Join-Path $skill 'scripts/direct.py'
$video = 'D:\录像\本期.mkv'
$job = Join-Path ([IO.Path]::GetTempPath()) ('direct-' + [guid]::NewGuid().ToString('N'))
python -X utf8 $cli probe $video
python -X utf8 $cli scan $video --job $job --mic 1 --game 2 --mix 6
python -X utf8 $cli look $job --window 10 14 0.5
python -X utf8 $cli look $job --at 10.2 12.7
python -X utf8 $cli listen $job --track mic --window 10 14
```

- 若 CODEX_HOME 未定义，从实际 SKILL.md 的父目录定位。要求 PATH 可找到 Python、ffprobe 和 ffmpeg。按 HIGHLIGHT_ROOT、当前目录、技能 local.json 的 repo 字段定位 highlight_pipeline，使用其 .venv-gpu 与 .gui_settings.json。其他机器设置 HIGHLIGHT_ROOT，必要时用 HIGHLIGHT_SETTINGS_FILE 指向配置。需要已安装的 pipeline 依赖、本地 Whisper small/medium、AST 和可选 WavLM。模型从本机缓存或 model_root 读取，默认离线。先检查可用空间，16 kHz 单声道 PCM 每轨每小时约 115 MB，另需分析帧和模型空间。
- --mic 必填，--game 和 --mix 可省略。轨号是第几条音频流，从 1 开始。仅有混音时只给 --mic。--language 默认 zh，可指定 auto 或具体语言。scan 用 --model 指定粗转写模型。scan 和 detail 都可加 --device cpu。显存不足时先减负、再切 CPU。无 AST 可用时 detail 加 --no-ast，并说明声音覆盖缺失。无 medium 可在方案顶层设 "model":"small"。模型缺失不能伪装为已识别。
- scan 产物为 media.json、按秒 dBFS 的 levels.json、mic/game/mix.wav、vad.json、rough.json、rough.txt、frames.json 和 frames/page-*.jpg。frames.json 记录时间秒与关键帧文件名。长视频需结合粗稿与声音变化主动补帧，关键帧并非镜头切点。look 返回 review-* 路径，index.json 列出原片采样时刻。listen 返回短 WAV，--track 可选 mic/game/mix。转写行号从 0 开始。

## 写入方案

保留 scan 创建的 source。所有事件和剪点都用原片秒。以下仅为结构示例，证据和描述须替换为实际内容。

```json
{
  "source": "保留原值",
  "name": "分工之后",
  "summary": "先交代谁负责驾驶，再保留第一次转向和队友的反应。",
  "players": [],
  "events": [
    {
      "id": "E01", "type": "conversation", "subtype": "topic", "category": "gameplay",
      "title": "协商驾驶分工", "start": 10, "end": 22,
      "observation": "两人讨论驾驶与炮手，角色分别移向两个操作区。",
      "refs": ["rough.json#2", "frames/k0000007.jpg"]
    }
  ],
  "cuts": [
    {"event":"E01", "start":10.2, "end":21.8, "why":"从提问前的停顿进入，保留回答和移动到位。"}
  ]
}
```

事件 ID 唯一，refs 使用任务内真实相对路径，优先定点帧与对应转写行。category 可选 gameplay、game_ui、cutscene、unknown。可加 relations、verification、status，未证实线索放顶层 unlocated_cues。cuts 按时间排序且互不重叠，须与引用事件相交。可多段引用同一事件。默认向两侧约两秒内寻找语音空隙，按工作台 30 帧网格取整，合并重叠区间。需要精确控制时在该段加 "lock":true 关闭自动扩展，仍对齐网格。实际范围以 detail.json 的 edges 为准。

## 精转写、校订和交付

```powershell
python -X utf8 $cli detail $job
# 完成校订后执行，默认新建于配置的 workspace_root
python -X utf8 $cli build $job
# $project 使用 build 打印的项目根目录
python -X utf8 $cli check $project --api
```

- 同一对已知玩家且上下文确认身份时，可读 local.json 的 known_duo_reference 作为参考项目路径，将该项目 result/speech.json 的 players 数组复制到方案，再用 detail $job --reference $ref。先确认参考项目源录像可用、voice_track 为零基麦轨且姓名与 ID 对应。参考仅用于匹配音色。新玩家没有可靠样本则不用 --reference。已知姓名可在 players 填入 {"id":1,"name":"玩家名","color":"#185fa5"} 等条目。声纹匹配是建议，低分、差距小或过短的片段保持 player_unknown。不能仅凭性别、角色或前后顺序绑定。
- edits.json 保留 rows_hash，仅改 changes。例如 {"0":{"text":"你想当炮手吗？","player_id":2},"3":{"player_id":null},"5":{"drop":"试听确认是键盘声"}}。只填实际确认的改动，允许 emotion 使用本机 pipeline.dialogue_storage.EMOTIONS。不要因一句话不重要就删字幕。校订写入预览标签与 SRT，原始识别文本保留。若生成 edits-new.json，按时间和文本逐项重新匹配旧修改，再保存新版为 edits.json。核对 selection_notes.txt 里的越界和待核句，优先修正切点。
- 任务输入和转写批次有缓存。变更源文件、音轨或粗识别配置时用新任务目录。build --out 指定的是尚不存在的项目根目录。失败时查看异常和工作目录，避免覆盖用户编辑。check --api 启动临时本机预览服务并自动关闭，核对视频、场景、对白散列、事件、音轨与预览结构。原生项目以 result/、task_settings.json、preview_tracks.json 和 event_catalog.json 为主，附剪辑报告.html、selection_notes.txt、预览全程对白.srt 与证据。报告评分仅暂估，粗转写覆盖全片检出的玩家语音，精转写及字幕对应预览窗口。
