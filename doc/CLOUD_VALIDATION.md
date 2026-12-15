# Linux 云电脑验证

适用范围：CPU 场景检测及原生工作台调用的 Python 任务和预览服务。建议使用 Python 3.12，并确保系统有 FFmpeg、FFprobe。项目不再使用 Python/Tk 界面或 HTML 时间轴。

从项目根目录执行：

```bash
python -m venv .venv-cloud
. .venv-cloud/bin/activate
python -m pip install 'numpy==1.26.4' 'opencv-python-headless>=4.10,<4.12' \
  'scenedetect>=0.6.7,<0.7' 'Pillow>=10,<13' pytest
d=$(mktemp -d)
export HIGHLIGHT_SETTINGS_FILE="$d/settings.json"
ffmpeg -hide_banner -loglevel error \
  -f lavfi -i testsrc2=size=320x180:rate=24:duration=4 \
  -f lavfi -i sine=frequency=440:duration=4 \
  -c:v libx264 -pix_fmt yuv420p -c:a aac "$d/sample.mp4"
python -m pipeline.run --video "$d/sample.mp4" --workdir "$d/job" --phase 1
python -m pipeline.preview --serve --dir "$d/job/result" --video "$d/sample.mp4" --port 8011
```

预览服务只提供原生工作台使用的本地数据接口，根路径不承载网页。服务仅监听回环地址，不要将任务数据或原始录像公开。退出预览服务后执行以下回归：

```bash
python -m pytest -q tests/test_native_task_settings.py \
  tests/test_scene_storage_http.py tests/test_dialogue_storage_http.py \
  tests/test_preview_storage_http.py tests/test_content_scoring.py \
  tests/test_content_score_preview.py tests/test_phase1_limits.py \
  tests/test_phase1_adoption.py
```

阶段二视觉分类、阶段三整条模型链及剪映桌面导入未以此方式验收；需要分别验证相应依赖、权重、媒体和运行环境。WPF 原生窗口需在 Windows 验收。

仓库内三份提示词技能位于 `.agents/skills/`：`video-event-understanding`（事件理解）、`preview-file-editor`（剪辑预览）、`preview-dialogue-correction`（预览对白纠错）。规则资料在 `.agents/references/`，阶段二模型提示词另在 `pipeline/prompts/`；调整前区分应用层技能与模型分类提示词。
