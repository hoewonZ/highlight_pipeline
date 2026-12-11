# -*- coding: utf-8 -*-
"""共享工具：IO + VLM 分类结果解析。

本模块集中放置与大模型交互相关的解析：
  1. parse_vlm_output —— 阶段2 VLM 分类结果解析（容错 JSON / 裸词 / 中文别名）
其余为通用 IO。解析必须逐项容错，避免一条坏样本拖垮整批。
"""
import os
import re
import json
import tempfile
import errno
import time


def error_guidance(exc):
    """给常见故障补充中文原因和可执行的处理建议；保留原异常供排查。"""
    if isinstance(exc, PermissionError) or getattr(exc, 'winerror', None) in (5, 32, 33):
        return '访问被拒绝或文件被占用；请关闭占用该文件的程序，并检查目录写入权限。'
    if getattr(exc, 'errno', None) == errno.ENOSPC or getattr(exc, 'winerror', None) == 112:
        return '磁盘空间不足；请释放输出目录所在磁盘的空间后重试。'
    if isinstance(exc, FileNotFoundError):
        return '文件或目录不存在；请检查素材、模型和缓存路径，确认磁盘仍已连接。'
    if isinstance(exc, json.JSONDecodeError):
        return 'JSON文件不完整或格式错误；请检查文件内容，优先从备份或断点恢复。'
    if 'out of memory' in str(exc).lower():
        return '内存或显存不足；请关闭其他占用程序，降低对应阶段的批大小后重试。'
    return '请结合下方原始异常和任务日志检查输入、配置及运行环境。'


def _replace_json(temporary, path):
    # Windows readers/scanners may briefly deny delete sharing. Retry only
    # the atomic replacement; never truncate/delete the previous result.
    delays = (.1, .2, .4, .8, 1.0, 1.0, 1.0)
    for attempt in range(len(delays) + 1):
        try:
            os.replace(temporary, path)
            if attempt:
                print(f'[保存] 文件占用已解除，重试后保存成功：{path}', flush=True)
            return
        except OSError as exc:
            retryable = (getattr(exc, 'winerror', None) in (5, 32, 33)
                         or (os.name == 'nt' and isinstance(exc, PermissionError)))
            if not retryable or attempt == len(delays):
                raise
            print(f'[保存警告] 替换文件被拒绝，可能被读取程序或扫描程序占用：{path}；'
                  f'{delays[attempt]:.1f}秒后进行第{attempt + 1}/{len(delays)}次重试，'
                  f'保留原文件。原始错误：{exc}', flush=True)
            time.sleep(delays[attempt])


# ============================================================================
# 通用 IO
# ============================================================================
def read_json(path, encoding="utf-8"):
    with open(path, encoding=encoding) as f:
        return json.load(f)


def write_json(path, obj, indent=2, separators=None):
    temporary = None
    try:
        os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
        # Readers see either the previous complete document or the next one.
        fd, temporary = tempfile.mkstemp(prefix='.json-', suffix='.tmp', dir=os.path.dirname(path) or '.')
        with os.fdopen(fd, 'w', encoding='utf-8') as f:
            if separators:
                json.dump(obj, f, ensure_ascii=False, separators=separators)
            else:
                json.dump(obj, f, ensure_ascii=False, indent=indent)
            f.flush()
        _replace_json(temporary, path)
    except Exception as exc:
        print(f'[保存失败] 无法写入JSON：{path}。本次未替换目标文件。'
              f'{error_guidance(exc)} 原始错误：{type(exc).__name__}: {exc}', flush=True)
        raise
    finally:
        if temporary is not None:
            try:
                os.unlink(temporary)
            except FileNotFoundError:
                pass
            except OSError as exc:
                print(f'[清理警告] 临时文件未能删除：{temporary}；不影响原始错误的上报。'
                      f'{error_guidance(exc)} 原始错误：{exc}', flush=True)



def write_text(path, text):
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        f.write(text)


def read_text(path, encoding="utf-8"):
    with open(path, encoding=encoding) as f:
        return f.read()


def ensure_dir(*parts):
    d = os.path.join(*parts)
    os.makedirs(d, exist_ok=True)
    return d


# ============================================================================
# VLM 分类结果解析（阶段2）
#    模型可能返回：严格 JSON / 带 markdown 的 JSON / 裸类别词 / 中文别名。
#    必须逐项容错，避免一条坏样本拖垮整批。
# ============================================================================
def extract_json_object(text):
    """Read the outer JSON object, including nested evidence and fenced outputs."""
    decoder = json.JSONDecoder()
    for i, char in enumerate(text or ''):
        if char != '{':
            continue
        try:
            obj, _ = decoder.raw_decode(text[i:])
            if isinstance(obj, dict):
                return obj
        except ValueError:
            pass
    return {}


def parse_vlm_output(text, categories, subtypes, alias_cat, default_cat="unknown"):
    """从模型输出提取 (category, subtype, reason)。

    解析优先级：
      1) 抽取第一个 {...} JSON 块，读取 category/subtype/reason，做别名/枚举校验
      2) 命中英文类别词（整词）
      3) 命中中文别名表
    任何一步失败都回退到更宽松的下一步；全失败返回 (default_cat, "general", "")
    """
    text = (text or "").strip()
    cat, sub, reason = default_cat, "general", ""

    # 1) JSON 块
    obj = extract_json_object(text)
    if obj:
        try:
            c = str(obj.get("category", "")).strip().lower()
            c = alias_cat.get(c, c)
            if c in categories:
                cat = c
            s = str(obj.get("subtype", "")).strip().lower()
            if s in subtypes.get(cat, []):
                sub = s
            reason = str(obj.get("reason", "")).strip()[:60]
            return cat, sub, reason
        except Exception:
            pass  # 落到裸词/别名解析

    low = text.lower()
    # 2) 英文类别词（整词边界）
    for c in categories:
        if re.search(r"(?<![a-z])" + re.escape(c) + r"(?![a-z])", low):
            return c, "general", ""
    # 3) 中文别名
    for key, val in alias_cat.items():
        if len(key) >= 2 and key in text:
            return val, "general", ""
    return cat, sub, reason
