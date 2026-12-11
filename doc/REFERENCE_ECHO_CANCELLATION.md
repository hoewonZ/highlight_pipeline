# 游戏参考轨回声消除

现已将 SpeexDSP CPU 回声消除接入阶段 3，默认开启，仅对“游戏轨 + 麦克风轨”的分轨模式生效。

```text
原始游戏轨 ─────────────────────→ FFT / AST → NPC 批量转写
     │
     └→ 参考信号
                ↓
麦克风轨 → 延迟估计 / CPU 回声消除 → Demucs（可选）→ VAD → 玩家批量转写
```

输入符合本次录制方式：麦克风录入两位真人的说话，同时录入电视播放的游戏声；独立游戏轨提供电视播放内容的参考。不是将原波形直接相减，也不是删除 NPC 出现时的整个麦克风区间。

## GUI 使用

重新打开 GUI，选择“已分轨”，正确指定游戏轨和人声轨。“音轨”页签新增“参考游戏轨消除麦克风中的电视游戏声”，默认勾选。此步骤先于 Demucs，CPU 运行；Whisper 的 GPU 批量推理保持不变。

关闭该选项即恢复原麦克风轨处理方式。混合模式缺少独立参考，不运行此步骤。输入游戏轨必须不包含要保留的真人/队友语音，否则其中的同源人声也可能被消除。

## 实现

- 每 30 秒估计一次时延，利用最多三个 8 秒片段的带通归一化互相关，搜索默认 ±1 秒延迟，适应录制时钟的缓慢漂移。
- SpeexDSP 自适应滤波处理电视扬声器到麦克风的传播变化与混响，20ms 帧、默认 200ms 回声尾长；预留 20ms 因果余量，使用最多 2 秒历史音频预热每块。
- 时延置信度低于 0.08 的块保留原麦克风，不做强行消除；诊断中明确标为 bypass_low_correlation。
- 默认强度 0.9，保守保留一部分原信号。只减少与游戏参考同源的声音，不整段静音。
- 输出采样数、采样率和原录音时间轴不变，参考轨只读。
- 此实现不包含额外残留回声神经抑制器、说话人聚类、转写后的跨轨去重，也不保证彻底消除电视失真或所有 NPC 残留。

本地 native DLL 来自 [MSYS2 官方 SpeexDSP 1.2.1-2 包](https://packages.msys2.org/packages/mingw-w64-x86_64-speexdsp)，下载校验官方 SHA256，库及 BSD-3-Clause LICENSE 保存在 models/speexdsp。参考算法接口与延迟要求见 [Speex 官方文档](https://www.speex.org/docs/manual/speex-manual/node7.html)。新环境 setup_gpu.bat 会安装此 CPU 库，或单独运行：

```powershell
.\.venv-gpu\Scripts\python.exe -m pipeline.echo_cancel --download
```

## 中间产物和复用

```text
<工作目录>/tmp/raw/voice_...wav        原始麦克风，保留
<工作目录>/tmp/raw/game_...wav         原始游戏参考，保留
<工作目录>/tmp/aec/voice_aec_<hash>.wav 消除后麦克风
<工作目录>/tmp/aec/voice_aec_<hash>.json 每块延迟、相关度、旁路和耗时记录
```

AEC 缓存按两路 WAV 的路径/大小/修改时间及参数区分。处理参数或输入改变时生成新缓存；Demucs 也使用对应 AEC 签名的独立目录，避免误用消除前或旧参数的 vocals。

speech.json 新增 reference_aec 状态与诊断路径，analysis_version=4。调整 AEC 开关、参数或音轨设置后，已有最终结果不会直接通过 reuse 检查；同一输入的原始抽轨与匹配的中间缓存可继续复用。redo 会清理该阶段 raw/sep/asr_tmp/aec 后全部重跑。

旁路块没有从音频中删除，只是保留原声，因此残留 NPC 仍可能进入玩家转写。mixture_reduction_db 是整体麦克风能量变化，不是纯回声抑制率，不能据此推断真人是否保留。

## 本次验证

- 42 项自动化测试通过，包括正负时延、无关信号、原时间轴、参考文件不变、低相关旁路、参数缓存、AEC 在 Demucs 前执行、混合模式跳过，以及原有 ASR 批量路径。
- 合成延迟/混响测试：纯回声区间抑制超过 15dB；近端同时发声时，近端投影增益保持在 0.85~1.15 内，并减少残留误差。
- 使用两位真实公开测试说话人的语音，叠加独立游戏人声及已知 100ms 延迟/混响：自动估计 100ms，双讲区间误差下降约 10.6dB，近端语音投影增益约 0.963。记录见 audit_run/aec_speech_qa/quality.json。这是已知合成声学路径，不是真实房间的准确率保证。
- 从本次真实录音多个位置抽样，检测到约 85~103ms 的相关电视声延迟；低相关位置不会当成可靠回声。
- 实际录音 120~150 秒片段估计时延为 94ms，CPU 处理 30 秒约 0.13 秒。麦克风总能量下降约 5.1dB，但真实录音没有干净真人真值，仍需试听确认两位玩家是否完整保留。
- GUI 以隐藏窗口实际初始化通过，开关传参已验证。

真实片段试听文件：

- 消除前：audit_run/aec_real_sample/microphone_before.wav
- 消除后：audit_run/aec_real_sample/processed/voice_aec_ca73864cb8e51fa2.wav
- 游戏参考：audit_run/aec_real_sample/game_reference.wav

不要把上述 30 秒处理耗时直接当成全录像耗时保证。实际时延突变、电视动态压缩/失真、削波或时钟漂移都可能降低效果；可以通过 GUI 关闭本步骤对比，也可在高级设置中调整 aec.min_correlation、aec.filter_ms、aec.strength 或明确的 aec.delay_ms。
