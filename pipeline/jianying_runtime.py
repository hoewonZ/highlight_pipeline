"""Headless Jianying runtime helpers used by native draft export."""
import os
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

SETTINGS = ROOT / '.jianying_gui_settings.json'

USER_DRAFTS = Path(r'D:\C盘瘦身搬家目录(勿删改)\软件\剪映\草稿数据\10019\Projects\com.lveditor.draft')

def generation_error_guidance(error):
    """Turn exporter/library failures into a diagnosis followed by concrete actions."""
    detail = str(error)
    known = {
        'Select exactly one preview track': '尚未选定一条有效的预览轨。\n请在“草稿使用预览”中选择轨道，再点击“生成预览”。',
        'Preview must contain scenes and player dialogue': '所选预览缺少场景或玩家对白。\n请在原生时间轴中为这条预览轨加入场景和玩家对白，保存后重新生成。',
        'Clip outside draft timeline': '有片段超出了主视频的时长。\n请确认主视频素材和预览文件属于同一份录像，再在原生时间轴中把越界片段移回视频范围，保存后重新生成。',
        'Invalid frame-aligned clip': '有片段的起止时间无法对齐视频帧。\n请在原生时间轴中稍微扩大该片段的范围，保存预览轨后重新生成。',
        'Invalid timestamp': '片段时间无效。\n请在原生时间轴中检查起止时间，确保开始时间不小于 0、结束时间晚于开始时间，保存后重新生成。',
        'Invalid draft fps or duration': '无法读取视频的有效帧率或时长。\n请重新选择可正常播放的主视频，再点击“生成预览”。',
        'Expected one main video track': '草稿模板的轨道结构不符合要求。\n请使用生成器新建的项目重新生成；导入的模板需要一条主视频轨、两条头像轨和一条字幕轨。',
        'Each template track must contain exactly one segment': '草稿模板的轨道里有多个片段。\n请使用生成器新建的项目重新生成，或为每条模板轨只保留一个片段。',
        'Main template must span': '主视频模板包含变速、倒放、关键帧，或没有覆盖完整视频。\n请使用生成器新建的项目重新生成，或将模板主视频恢复为完整时长、正常速度。',
        'This exporter requires one uniform template text style': '模板字幕中混用了多套文字样式。\n请将模板字幕统一为一种字体和字号，或使用生成器新建的项目重新生成。',
        'Animated template keyframes': '模板的头像或字幕带有尚不支持的关键帧动画。\n请移除这些动画，或使用生成器新建的项目重新生成。',
        'Missing dialogue text': '预览里有一条对白没有文字。\n请在原生时间轴中补全该对白文字，或删除空白对白；保存预览轨后重新生成。',
    }
    for prefix, instructions in known.items():
        if detail.startswith(prefix):
            return instructions
    if isinstance(error, FileNotFoundError):
        path = error.filename or detail
        return f'找不到生成所需的文件：\n{path}\n\n请检查主视频、预览文件和表情文件夹是否被移动或删除，重新选择有效路径后再生成。'
    if any('\u4e00' <= char <= '\u9fff' for char in detail):
        return detail
    return ('生成过程中遇到无法自动判断的错误。\n请确认主视频可以播放、预览轨已保存、表情文件夹可以访问，再重新生成。'
            '\n如果仍然失败，请复制下方技术信息反馈。\n\n技术信息：\n' + detail)

def ensure_jianying_closed():
    """The editor caches its project index and overwrites external updates."""
    if os.name != 'nt':
        return
    result = subprocess.run(['tasklist', '/FI', 'IMAGENAME eq JianyingPro.exe', '/FO', 'CSV', '/NH'],
                            capture_output=True, creationflags=subprocess.CREATE_NO_WINDOW)
    if result.returncode != 0:
        raise RuntimeError('无法检查剪映运行状态，请稍后重试。')
    if b'jianyingpro.exe' in result.stdout.lower():
        raise RuntimeError('请先完全退出剪映，再新建或保存草稿。剪映运行时会缓存草稿登记，可能覆盖修改并产生重复项目。')

def same_draft_folder(entry, folder):
    """Match Windows junction aliases as the same physical project."""
    if not isinstance(entry, dict):
        return False
    raw = entry.get('draft_fold_path')
    if not raw:
        return False
    try:
        return os.path.normcase(str(Path(raw).resolve())) == os.path.normcase(str(Path(folder).resolve()))
    except (OSError, ValueError):
        return False
