# 阶段 3：Paraformer + fa-zh

原界面的语音转写区域增加 `paraformer` 方案。Paraformer 固定使用 **CPU INT8 ONNX 格式**，fa-zh 独立配置 `cpu` / `cuda` 与对齐批大小（1~32）。原 Whisper 配置仍可选择。

安装：使用项目 Python 执行 `-m pip install -r requirements-paraformer.txt`。

模型放在以下目录，也可以在界面选择其他本地目录：

- `models/sherpa-onnx-paraformer-zh-small-2024-03-09`：`model.int8.onnx`、`tokens.txt`。
- `models/funasr-fa-zh`：`model.pt`、`config.yaml`、`configuration.json`、`am.mvn`、`tokens.json`、`seg_dict`。

命令行参数示例：

```text
--set phase3.asr.backend=paraformer
--set phase3.asr.fa_device=cpu
--set phase3.asr.fa_batch_size=4
```

`phase3.asr.paraformer_threads` 与 `phase3.asr.fa_threads` 分别控制 CPU 线程数，默认 4。选择 Paraformer 时实际提交分组由 `fa_batch_size` 控制，Whisper 的 `batch_size` 不控制对齐批大小。显存不足时沿用已有减半重试机制。

VAD 分块后先逐块运行 Paraformer，再把音频和文字组成真正的 fa-zh 批次。对齐固定关闭随机扰动（dither=0）。按停顿和文字长度组织句子；缺失、越界、未知词元或过长单字的对齐保留文字并标记 review。边界限制在原音频块内，置信度缺失时保存 null，不生成虚构分数。

后端、模型路径、设备、批大小均进入现有阶段 3 缓存签名。切换方案后重新执行阶段 3，不复用旧后端转写。fa-zh 主要适配中文，英文混说需要核对对齐结果。

## 声纹分类兼容

Whisper 继续使用原有的对白区间取样方式。Paraformer 使用独立 Silero VAD 语音窗口建立声纹组，不依赖 ASR 分句；窗口按不超过 4.5 秒划分，最多合并 0.35 秒间隔。身份映射要求某个说话人的窗口覆盖至少 80% 的重叠语音证据，跨人或证据不足的对白仍为未确定。声纹模型、聚类置信门槛不变。

已有 Paraformer 结果缺少 `player_voice.method=independent_vad` 时，reuse 只更新声纹分类，不重新转写。Whisper 缓存判断保持原逻辑；关闭声纹分类时不要求该标记。

## 断句第二版

Paraformer 的有效字词对齐按 0.5 秒停顿、28 字或 6 秒句长限制拆分。对齐不可靠的块保留文字并进入 review，不强造切点。玩家对白还会检查独立声纹窗口：同一句内至少存在两段稳定的不同身份（各至少 0.35 秒、2 字）且文字与字词列表完全对应时，按字词边界拆开；未知部分保留为独立待确定对白，不强行分配。拆分后重新测量音量。

仅 Paraformer 使用新的结果和断点版本标记，防止复用旧断句。Whisper 的断句、分类调用和缓存键保持原行为。

Paraformer 的断句不执行 Whisper 相似文本去重；相邻重复字句可能是真实口语，保留原始对齐输出。新结果版本为 fa-zh-sentence-v3。
