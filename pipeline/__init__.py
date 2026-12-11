# -*- coding: utf-8 -*-
"""highlight_pipeline · 通用三阶段游戏画面/音频分析包。

阶段（无写死视频/路径，全部由 config.make_config 派生）：
  phase1  场景检测：画面边界 -> result/scenes.json（统计 + 场景 idx/start/end）
  phase2  VLM 分类：在 scenes.json 上直接补全每场景 category/subtype
  phase3  音频分析：玩家/NPC 语音合并 -> result/speech.json
                     游戏轨场景音 -> result/game_sound.json

处理过程中的中间数据（wav/分离/ASR临时/缩略图）统一落在 <workdir>/tmp/，
各阶段最终真源落在 <workdir>/result/。
（高光切片 / 多轨时间轴展示暂不处理。）

默认模型目录为 {ROOT}/models/，可用 HIGHLIGHT_MODEL_ROOT 指向外部目录。

运行入口见 pipeline/run.py。
"""
