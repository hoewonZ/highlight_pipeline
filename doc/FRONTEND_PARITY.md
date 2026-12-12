# Python 与 HTML：对齐 Windows 原生工作流

本轮改的是现有入口和操作，不替换模型、批处理算法或原生窗口。项目任务、源对白、预览和剪映草稿继续使用各自原有的数据格式。

| 入口 | 本轮新增或对齐 | 没有改变 |
| --- | --- | --- |
| Python 流水线 | 「开始执行 → 停止 → 保存任务配置」及主要选项文案与 Windows 原生一致；双向读取同一个 `task_settings.json`，兼容旧阶段三配置；区分全局默认与本任务设置；执行前保存、校验音轨、运行时锁定输入、异步停止，成功后记录最近任务 | 任务阶段、模型、工作目录选择及输出工具 |
| Python 草稿导出 | 选择安装目录、帧率、玩家配置与混合音轨，应用共用导出默认值；逐预览保留封面选择；显示目标路径、后台导出阶段和成功后的打开目录入口；覆盖需确认，通过共用发布流程写入、校验和登记 | 仍可先生成预览再导出；保留旧用法和覆盖备份；不会自动渲染成片 |
| HTML 时间轴 | 预览对白轨空白处右键「添加对白…」，以点击位置填写起点；左侧另有同功能按钮；支持精确裁剪和分割；双击对白或用卡片按钮、右键打开同一个单句文字/样式窗口；可预览、撤销、独立保存当前预览 | 新对白与样式只在当前预览，不写回源对白；样式到真正生成草稿时由共用后端写入 |

网页无法从本机文件选择框得到可供 Windows 剪映复用的绝对字体路径，导出路径需要单独填；可选本机字体文件用于本次浏览器预览。网页目前仍可用精确区间编辑，不照搬 WPF 的整段拖动、每位玩家专属子轨或 Windows 文件选择器。HTML 预览页不直接启动剪映草稿导出。Python 导出的人物布局继续保存在项目设置里，尚未迁移 WPF 的逐预览临时布局覆盖。

## 复测入口

Windows 原生版的「编辑布局」可选择「仅本次导出」或「保存为项目布局」。后者把经典／自定义模式、已调整的头像位置和翻转、字幕位置和样式写入本项目的 `jianying_config.json`，同项目重新打开后可用；人物勾选、陪伴表情和素材目录的临时改动不会一并写入。

- `python -m pytest -q tests/test_python_pipeline_parity.py tests/test_native_task_settings.py`：真实 Tk 与阶段一、两条音轨探测、同任务配置双向读写、停止任务。
- `python -m pytest -q tests/test_python_draft_export_parity.py tests/test_draft_export_progress.py tests/test_draft_overwrite.py tests/test_jianying_cover.py`：真实 Tk 流程、共用导出阶段、逐轨封面、覆盖保护、草稿结构。Windows 加密/登记边界用替身时，不能替代剪映实机打开。
- `node tests/check_timeline_line_edits.cjs`：HTML 编辑与真实预览 HTTP 写回、重新读取并进入共用草稿组装。
- `PYTHON=python CHROMIUM=/path/to/chromium node tests/browser/check_timeline_subtitle.cjs`：真实浏览器内走样式、右键添加、裁剪、分割、保存、重新打开。需已安装 Playwright 与 FFmpeg；用合成素材，不读取个人录屏。

阶段二、三的模型效果和 Windows 剪映实机导入不属于上述可在 Linux 云端核对的范围。
