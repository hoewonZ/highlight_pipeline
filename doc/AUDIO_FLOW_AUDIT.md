# 音轨流程检查（2026-11-02）

> 本文为历史检查记录，以下结论反映当时实现。后续已加入 CPU 游戏参考轨回声消除，位于 Demucs 之前，见[当前回声消除说明](REFERENCE_ECHO_CANCELLATION.md)及[使用说明](README.md)。此报告保留最初检查记录。后续曾加入 WavLM 声纹聚类，现已按用户要求移除，以减少阶段 3 耗时。当前玩家轨恢复 Demucs（可选）→ VAD → Whisper，统一标为 player。跨音轨串音去重和 NPC 角色识别仍未实现。

结论：分轨模式的抽轨、前置人声分离、玩家转写、AST 游戏事件分类、NPC 转写及合并流程已接通并通过短音频验证。当前没有实现说话人聚类；混合音轨也没有玩家/NPC 身份识别能力，不能将“Demucs 分离成功”等同于“玩家与 NPC 区分成功”。

## CPU / GPU 分工

| 模块 | 当前执行方式 |
| --- | --- |
| 阶段 1 PySceneDetect / OpenCV 场景边界检测、缩略图 | CPU |
| 阶段 2 Qwen2.5-VL-7B 画面分类 | 默认 CUDA，4-bit |
| 阶段 3 faster-whisper-medium 转写 | 默认 CUDA float16，按 asr.device 配置 |
| Demucs 人声分离 | 按 demucs.device 配置，默认 CUDA，保留原 CPU 回退 |
| AST 音频事件分类 | 原逻辑：CUDA 可用则使用 CUDA，否则 CPU |
| ffprobe / ffmpeg 抽轨、重采样、VAD、FFT、JSON 输出 | CPU |

安装 GPU 版 PyTorch 只为模型提供 CUDA 能力，没有将阶段 1、VAD 或 FFT 改为 GPU 算法。GUI 的 CPU 选项和原有回退行为已保留。

## 实际音轨路由

分轨模式：

1. 从选择的 `game_track` 和 `voice_track` 分别抽取音频，使用 `0:a:N` 音频流序号。
2. `voice.separate=true` 时，只对人声轨做 Demucs 分离；原始游戏轨保留。
3. 分离人声 → 能量 VAD → Whisper 转写 → 每句标记 `speaker=player`。
4. 原始游戏轨 → 16 kHz 重采样 → FFT 区间 → AST 分类 → 含语音的区间 Whisper 转写 → 每句标记 `speaker=npc`。
5. 两路句子按开始时间合并，输出 `speech.json`；事件区间输出 `game_sound.json`。

混合模式：

1. 只抽取 `source_track`，其他音轨不参与。
2. Demucs `vocals` 送入“玩家”分支；`no_vocals` 送入游戏事件和 NPC 分支。
3. **这里没有说话人角色识别。** NPC 人声同样可能被提取到 vocals，并被错误标为玩家；no_vocals 中 NPC 则可能消失。混合模式能分离和处理两路音频，但不能可靠完成玩家/NPC 区分。

## 本次已修复

- GUI `_overrides()` 读取不存在的 `spk_threshold` / `spk_min_dur`，导致任何任务在启动前 KeyError。去掉了未实现功能的无效参数。
- 只选阶段 1、2 时，GUI 原来生成 `--from 1`，实际会连阶段 3 一起执行。新增 CLI `--to`，保留连续阶段和死亡检测语义。
- GUI 恢复设置后同步音轨输入框启用状态。
- 分轨模式校验音轨范围，阻止负数、越界、游戏轨和人声轨相同的错误配置；ffprobe 失败会明确报错。
- Demucs 子进程使用当前流水线 `sys.executable`，避免转去 PATH 上缺依赖或不同版本的 Python。
- Demucs 输出路径按配置模型名称解析，不再写死 htdemucs；要求 vocals/no_vocals 两个文件完整存在。
- Demucs/ffmpeg 子进程输出按 UTF-8 容错解码，避免 Windows GBK 解码异常掩盖实际错误。
- ASR 尊重 `phase3.asr.device`；GUI 选择 `auto` 语言转为 Whisper 接受的 `None`。显式 CPU 运行时直接使用 CPU int8。
- VLM 加载器实际使用传入的 device，默认仍为 CUDA。
- AST 的 AudioSet 多标签输出改用 sigmoid；保留独立 `has_speech` / `speech_conf`，战斗与语音并存时仍会进入 NPC 转写，避免粗分类桶屏蔽语音。[AST 作者验证代码](https://github.com/YuanGongND/ast/blob/master/src/traintest.py) 使用 sigmoid 处理模型输出。阈值仍需要在真实游戏录音上校准。
- 阶段 1 与安装的 PySceneDetect 0.6.7.1 兼容：使用 `FrameTimecode.get_seconds()`；没有切点的视频也保留完整场景。
- 新增项目独立 `.venv-gpu`、安装脚本、依赖清单和 GPU 检查脚本，GUI 默认选择该解释器。没有替换系统 Python 的依赖。

## 仍存在的功能缺口与限制

1. **说话人聚类没有实现。** 代码没有声纹嵌入、聚类、说话人编号或跨段匹配；所有人声轨句子仅统一标 `player`。预览支持 player1/player2、GUI 留有聚类日志匹配，都不代表实际具备该能力。本地 emotion2vec 模型也没有被流程调用。
2. **玩家/NPC 是按音源标记，不是识别人声身份。** 分轨只有在录制时两类音源已经正确分开时才可靠。游戏轨中的队友语音/串音也会被当成 NPC；人声轨中的游戏漏音会被当成玩家。Demucs 不能单独解决角色归属。
3. **reuse 不感知参数或输入文件变化。** 现有 `preflight.py` 仅按两个结果文件是否存在判断完成；更换轨号、模型、分离设置后使用 reuse 可能直接跳过阶段 3。复用同一工作目录处理不同视频也有旧 WAV/Demucs 缓存风险。GUI 默认 redo，本次实际验证全部使用 redo；配置变动后应重跑。
4. **VAD 只是能量阈值，并非专门的人声模型。** 持续背景声可能被视为发声；短片段合并逻辑可能跨过长静音连接到上一段。
5. **FFT 区间粒度有限。** 当前 3 秒窗只取前 2048 个采样计算特征，短于窗口的音频和尾部覆盖不足；较长 FFT 区间内 AST 取各块最大概率，会把局部语音扩大为整个区间的语音候选。
6. **AST 加载失败仍保留原降级行为。** 会打印日志并沿用 FFT 标签，此时不能把结果称为 AST 分类成功；FFT dialogue 区间仍可能进入 NPC 转写。
7. 本次没有真实多人游戏录像、人工逐句标注或声纹标签，因此不评估真实玩家/NPC 分类准确率、多人聚类准确率及转写字错率。
8. 邻近文本去重会把 2.5 秒内重复的真实台词也合并；混合测试中相同示例音频的两次发声在转写后合为 1 句。这是当前去重启发式的限制。

## 验证记录

- 11 项自动化测试通过，覆盖 GUI 参数传递、全部 7 种阶段选择组合、实际 ffmpeg 双音轨交换抽取、分轨只分离人声、混合只分析选定源轨、非法轨号、Demucs 解释器/模型路径、自动语言、ASR 设备、AST 战斗与语音并存时仍转写。
- GPU 环境：RTX 5060 Laptop GPU，PyTorch 2.8.0+cu128，CUDA 12.8；实际 CUDA kernel 通过。CTranslate2 4.8.4 支持 GPU float16；pip check 无依赖冲突。
- GUI 在正常桌面环境中以隐藏窗口完成 App 初始化和参数组装。沙箱内 Tcl 库读取失败，经正常环境验证为访问限制。
- 阶段 1 对 4 秒合成视频完成 CPU 场景检测，得到 1 个完整场景和 1 张缩略图，结果在 `audit_run/scene_cpu/result/`。
- 阶段 2 的本地 Qwen2.5-VL-7B 模型以 4-bit 成功加载到 cuda:0，约占 5949 MiB；本次未对真实游戏画面做分类准确率验证。
- Whisper medium 在 cuda/float16 上对项目自带短音频实际转写，得到 `Kids are talking by the door!`。
- 本地 AST 成功在 cuda:0 完成推理，短音频的最高标签为 Speech；Demucs CUDA 路径完成分离并生成完整双 stem 文件。
- 分轨端到端验证：合成双轨视频将自带短音频分别放在人声轨和延迟 3 秒的游戏轨。实际运行完成 Demucs → 玩家 ASR → FFT/AST → NPC ASR → 合并，得到玩家 1 句、NPC 1 句，两句均为上述英文；结果在 `audit_run/split_smoke/result/`。这是路由与模型衔接测试，不是角色识别准确率测试。
- 混合端到端验证：把上述两条音轨合为一条再执行 mixed 流程，完成 Demucs → 两路处理及 44.1 kHz 到 16 kHz 重采样，最终玩家 1 句、NPC 0 句。两次人声进入 vocals，转写后又被邻近去重合并；背景音一路被判为静音。结果在 `audit_run/mixed_smoke/result/`，说明混合处理执行成功不代表角色区分正确。

复查命令（项目根目录）：

```powershell
.\.venv-gpu\Scripts\python.exe -m unittest discover -s tests -v
.\.venv-gpu\Scripts\python.exe -m pipeline.check_gpu
.\.venv-gpu\Scripts\python.exe -m pip check
```

依赖环境可通过 `setup_gpu.bat` 重建；`requirements-lock-gpu.txt` 记录本次实际安装版本。
