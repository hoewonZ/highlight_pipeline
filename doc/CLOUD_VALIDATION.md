# Linux 云电脑验证

适用范围：CPU 场景检测、Python 任务桥接、时间轴和预览数据编辑。这不是 Windows 原生界面的替代版本。建议使用 Python 3.12，并确保系统有 FFmpeg、FFprobe；Python 任务桥接还需可导入 tkinter，网页本身不需要 tkinter。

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

云电脑浏览器打开 `http://127.0.0.1:8011/` 查看时间轴。服务仅监听回环地址，不要将任务数据或原始录像公开。退出预览服务后执行以下回归；含网页逻辑的评分测试需要 Node.js：

```bash
python -m pytest -q tests/test_native_task_settings.py \
  tests/test_scene_storage_http.py tests/test_dialogue_storage_http.py \
  tests/test_preview_storage_http.py tests/test_content_scoring.py \
  tests/test_content_score_preview.py tests/test_phase1_limits.py \
  tests/test_phase1_adoption.py
```

阶段二视觉分类、阶段三整条模型链及剪映桌面导入未以此方式验收；需要分别验证相应依赖、权重、媒体和运行环境。WPF 原生窗口需在 Windows 验收。

仓库内三份提示词技能位于 `.agents/skills/`：`video-event-understanding`（事件理解）、`preview-file-editor`（剪辑预览）、`preview-dialogue-correction`（预览对白纠错）。规则资料在 `.agents/references/`，阶段二模型提示词另在 `pipeline/prompts/`；调整前区分应用层技能与模型分类提示词。
