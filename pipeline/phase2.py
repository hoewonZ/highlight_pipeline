# -*- coding: utf-8 -*-
"""阶段 2 · VLM 画面分类（在阶段1 的 scenes.json 上直接补全，不单独产文件）。

读 result/scenes.json（阶段1 产出）+ tmp/frames/ 缩略图，对每场景跑 VLM，
直接补全 scenes[i].category / subtype / reason，写回同一文件，并在 stats
补一个 category 分布。

输出（仍在 result/scenes.json）：
  scenes[i] = {"idx","start","end","category","subtype","reason"}
  stats     = {..., "category_counts": {"gameplay":80, "game_ui":30, ...}}

解析统一走 common.parse_vlm_output（容错 JSON / 裸词 / 中文别名）。
所有可调项来自 cfg["phase2"]["vlm"]，不写死。
"""
import os
import time
import argparse
import shutil
import math
from copy import deepcopy
from collections import Counter
from functools import partial
from pathlib import Path
from itertools import chain

from pipeline.common import read_json, write_json, extract_json_object, error_guidance
from pipeline.config import make_config
from pipeline.console import section, summary
from pipeline.progress import progress
from pipeline.checkpoints import fingerprint, identity, load_checkpoint, phase2_key, phase2_images, ResultPublisher


# ---------------------------------------------------------------------------
# VLM 载入 / prompt
# ---------------------------------------------------------------------------
def load_vlm_model(model_dir, device, quant_4bit, max_new_tokens):
    import torch
    from transformers import AutoConfig, BitsAndBytesConfig
    from qwen_vl_utils import process_vision_info

    config = AutoConfig.from_pretrained(model_dir)
    if config.model_type == "qwen3_5":
        from transformers import AutoProcessor, Qwen3_5ForConditionalGeneration
        model_class = Qwen3_5ForConditionalGeneration
        processor_class = AutoProcessor
        process_vision_info = partial(process_vision_info, image_patch_size=16)
    else:
        from transformers import Qwen2_5_VLForConditionalGeneration, Qwen2_5_VLProcessor
        model_class = Qwen2_5_VLForConditionalGeneration
        processor_class = Qwen2_5_VLProcessor

    options = dict(config=config, device_map=device, dtype=torch.bfloat16)
    if quant_4bit:
        options["quantization_config"] = BitsAndBytesConfig(
            load_in_4bit=True, bnb_4bit_quant_type="nf4",
            bnb_4bit_compute_dtype=torch.bfloat16)
    model = model_class.from_pretrained(model_dir, **options)
    model.eval()
    processor = processor_class.from_pretrained(model_dir)
    try:
        if config.model_type == "qwen3_5":
            processor.image_processor.size = dict(shortest_edge=224 * 224, longest_edge=640 * 640)
        else:
            processor.image_processor.min_pixels = 224 * 224
            processor.image_processor.max_pixels = 640 * 640
    except Exception as exc:
        print(f'[p2警告] 无法设置模型图片像素范围，将使用处理器默认值；'
              f'显存占用可能变化。原始错误：{exc}', flush=True)
    return model, processor, process_vision_info, torch


def build_prompt(categories, subtypes, desc):
    choices = '\n'.join(f"- {c}: {', '.join(subtypes.get(c, ['general']))}" for c in categories)
    template = Path(__file__).with_name('prompts').joinpath('game.txt').read_text(encoding='utf-8')
    return template.replace('{choices}', choices).replace('{description}', desc)

def frame_stats(img_path):
    from PIL import Image
    import numpy as np
    with Image.open(img_path) as source:
        g = source.convert("L")
    g.thumbnail((160, 160))
    px = np.asarray(g, dtype=float)
    return float(px.mean()), float(px.std())


def _vlm_result_object(text):
    """Also accept a bare per-image array, as returned by the local 7B model."""
    import json
    import re
    cleaned = re.sub(r'^```(?:json)?\s*', '', text.strip(), flags=re.I)
    cleaned = re.sub(r'\s*```$', '', cleaned)
    try:
        obj = json.loads(cleaned)
    except ValueError:
        return extract_json_object(text)
    if isinstance(obj, list):
        return {'frame_results': obj}
    return obj if isinstance(obj, dict) else {}


def _scene_result(obj, cfg_vlm):
    """Normalize one image result and apply the shared death evidence check."""
    import json
    from pipeline.common import parse_vlm_output
    from pipeline.death_glyph import has_death_visual_evidence
    cats, subs = cfg_vlm['categories'], cfg_vlm['subtypes']
    alias = cfg_vlm.get('alias_cat', {})
    cat, sub, reason = parse_vlm_output(json.dumps(obj, ensure_ascii=False), cats, subs, alias)
    result = dict(category=cat, subtype=sub, reason=reason)
    if cfg_vlm.get('video_type') == 'vlog':
        valid_tags = {'restaurant', 'menu', 'ordering', 'preparation', 'food_display', 'eating', 'drinking', 'dining_interaction'}
        tags = obj.get('food_tags', [])
        result['food_tags'] = list(dict.fromkeys(t for t in tags if isinstance(t, str) and t in valid_tags)) if isinstance(tags, list) else []
    if cat == 'death':
        result['death_visual_evidence'] = obj
        if not has_death_visual_evidence(obj):
            alt = str(obj.get('alternative_category', '')).strip().lower()
            cat = alias.get(alt, alt)
            cat = cat if cat in cats and cat != 'death' else 'unknown'
            sub = str(obj.get('alternative_subtype', '')).strip().lower()
            result.update(category=cat, subtype=sub if sub in subs.get(cat, []) else 'general',
                          reason=('死亡证据不足；备选分类：' + str(obj.get('alternative_reason') or cat))[:120],
                          death_reclassification={'category': cat, 'source': 'alternative_category'})
    return result


def _normalize_frame_objects(obj, count):
    """Assign image indices in code; model output is ordered semantic data only."""
    rows = obj.get('frame_results') if obj else None
    if not isinstance(rows, list):
        rows = []
    result, missing = [], []
    complete = len(rows) == count
    for index in range(1, count + 1):
        # A short array does not reveal which image was omitted. Never shift later
        # classifications onto earlier images, or trust unsolicited model indices.
        row = rows[index - 1] if complete else None
        if isinstance(row, dict):
            result.append(dict(row, frame_index=index))
        else:
            missing.append(str(index))
            result.append(dict(frame_index=index, category='unknown', subtype='general',
                               reason='模型未返回可唯一对应此图片的分类'))
    detail = (f"需要{count}项，返回{len(rows)}项；图片{','.join(missing)}无法唯一对应，按unknown处理"
              if missing else '')
    return result, detail


def _split_scene_samples(sc, results, next_idx):
    """Partition at category/subtype changes, including transitions to/from unknown."""
    import math
    names, times, roles = sc.get('frames', []), sc.get('frame_times', []), sc.get('frame_roles', [])
    if len(results) < 2 or len(names) != len(results) or len(times) != len(results):
        return [], next_idx
    try:
        times = [float(t) for t in times]
        if (not all(math.isfinite(t) and sc['start'] <= t < sc['end'] for t in times)
                or any(b <= a for a, b in zip(times, times[1:]))):
            return [], next_idx
    except (TypeError, ValueError):
        return [], next_idx
    starts = [0] + [i for i in range(1, len(results))
                    if (results[i]['category'], results[i]['subtype']) !=
                       (results[i-1]['category'], results[i-1]['subtype'])]
    if len(starts) == 1:
        return [], next_idx
    parent = sc.get('source_scene', {'idx': sc['idx'], 'start': sc['start'], 'end': sc['end']})
    children = []
    for group, first in enumerate(starts):
        stop = starts[group+1] if group+1 < len(starts) else len(results)
        child = {k: v for k, v in sc.items() if k not in
                 ('category', 'subtype', 'reason', 'death_visual_evidence', 'death_reclassification',
                  'vlm_frame_results', 'frame_time')}
        idx = sc['idx'] if group == 0 else next_idx
        if group:
            next_idx += 1
        child.update(idx=idx, start=sc['start'] if group == 0 else times[first],
                     end=times[stop] if stop < len(results) else sc['end'],
                     frames=names[first:stop], frame_times=times[first:stop],
                     frame_roles=roles[first:stop] if len(roles) == len(results) else ['sample']*(stop-first),
                     source_scene=parent, split_source='vlm_sample_change',
                     split_boundary='sample_time', vlm_frame_results=results[first:stop])
        child.update(results[first])
        if any('food_tags' in r for r in results[first:stop]):
            child['food_tags'] = list(dict.fromkeys(tag for r in results[first:stop] for tag in r.get('food_tags', [])))
        children.append(child)
    return children, next_idx


def classify_scenes(scenes, frames_dir, cfg_vlm, override, next_scene_idx=None, *, checkpoint=None, on_update=None):
    """逐图分类；明确类别变化时按已有采样时间增补场景。

    黑屏用程序预判（mean/std 阈值），跳过推理。解析统一走 common.parse_vlm_output。
    """
    from pipeline.common import parse_vlm_output

    video_type = cfg_vlm.get('video_type', 'game')
    if video_type == 'vlog':
        cfg_vlm = dict(cfg_vlm)
        cfg_vlm['categories'] = ['talking', 'food', 'travel', 'shopping', 'scenery', 'daily', 'social', 'unknown']
        cfg_vlm['subtypes'] = {c: ['general'] for c in cfg_vlm['categories']}
        cfg_vlm['alias_cat'] = {'讲话':'talking', '美食':'food', '旅行':'travel', '购物':'shopping', '风景':'scenery', '日常':'daily', '社交':'social', '未知':'unknown'}
        choices = '\n'.join(f'- {c}: general' for c in cfg_vlm['categories'])
        prompt = Path(__file__).with_name('prompts').joinpath('vlog.txt').read_text(encoding='utf-8').replace('{choices}', choices)
    elif video_type == 'game':
        prompt = build_prompt(cfg_vlm['categories'], cfg_vlm['subtypes'], cfg_vlm.get('category_desc', ''))
    else:
        raise ValueError(f'未知视频类型: {video_type}')
    black_mean, black_std = cfg_vlm["black_mean"], cfg_vlm["black_std"]
    alias = cfg_vlm.get("alias_cat", {})
    cats = cfg_vlm["categories"]
    subs = cfg_vlm["subtypes"]
    from pipeline.vlm_batch import infer_scene_batches
    batch_size = int(cfg_vlm.get('batch_size', 1))
    if not 1 <= batch_size <= 16:
        raise ValueError('VLM批大小必须在1~16之间')
    work = []
    cache_keys = {}
    def publish():
        if on_update:
            on_update(scenes + supplements)
    image_plans = {}
    dedup_enabled = cfg_vlm.get('image_dedup_enabled', True)
    dedup_threshold = float(cfg_vlm.get('image_dedup_threshold', .98))
    dedup_workers = int(cfg_vlm.get('image_dedup_workers', 4))
    if not 1 <= dedup_workers <= 16:
        raise ValueError('CPU图片去重线程数必须在1~16之间')
    if not math.isfinite(dedup_threshold) or not 0 < dedup_threshold <= 1:
        raise ValueError('图片相似度阈值必须大于0且不超过1')
    original_images = submitted_images = 0
    input_images = skipped_death = skipped_black = missing_scenes = 0
    compared_scenes = reduced_scenes = dedup_errors = 0
    supplements = []
    next_idx = max(max((sc['idx'] for sc in scenes), default=0) + 1, next_scene_idx or 1)
    t0 = time.time()
    section('p2', '1/3 CPU预检查与场景内图片去重')
    for i, sc in enumerate(scenes, 1):
        progress(2, 'CPU预检查', i, len(scenes))
        sc.pop('vlm_image_dedup', None)
        sc.pop('food_tags', None)
        names = sc.get('frames')
        if names is None:
            names = [f"scene_{sc['idx']:03d}.jpg"]
        input_images += len(names)
        if video_type == "game" and sc.get("death"):
            skipped_death += 1
            sc["category"], sc["subtype"] = "death", "general"
            print(f"[p2] #{sc['idx']} | CPU确认死亡，跳过VLM")
            continue
        if sc.get('black_screen'):
            skipped_black += 1
            sc.update(category='black', subtype='general', reason='CPU持续黑屏检测')
            continue
        images = [os.path.join(frames_dir, name) for name in names]
        sc["category"], sc["subtype"], sc["reason"] = "unknown", "general", "缩略图缺失"
        if not images or not all(os.path.exists(image) for image in images):
            missing_scenes += 1
            missing = [image for image in images if not os.path.exists(image)]
            print(f"[p2警告] 场景#{sc['idx']}图片缺失，保留unknown，跳过VLM；"
                  f"缺失路径：{missing or '未提供采样图片'}。请恢复缩略图或重跑阶段1，"
                  '再使用reuse重试阶段2。', flush=True)
            continue
        try:
            brightness = [frame_stats(image) for image in images]
            mean_g, std_g = brightness[0]
        except Exception as exc:
            print(f"[p2警告] 场景#{sc['idx']}亮度预检查失败，跳过黑屏预判并继续VLM分类；"
                  f"图片：{images}。原始错误：{type(exc).__name__}: {exc}", flush=True)
            brightness = [(255.0,255.0)]
            mean_g, std_g = brightness[0]
        if all(mean < black_mean and std < black_std for mean,std in brightness):
            skipped_black += 1
            sc["category"] = "black"
            sc["reason"] = f"程序预判(均值{mean_g:.0f}<{black_mean:.0f} 且方差{std_g:.0f}<{black_std:.0f})"
            print(f"[p2] [{i}/{len(scenes)}] #{sc['idx']} -> black")
            continue
        work.append((i, sc, images))
    pending, work = work, []
    from pipeline.frame_dedup import plan_scene_dedup
    dedup_started = time.perf_counter()
    def saved_plans():
        keys, saved, missing = [], {}, []
        for index, item in enumerate(pending):
            key = fingerprint(['dedup-v1', dedup_threshold, dedup_enabled, [identity(p) for p in item[2]]])
            keys.append(key)
            value = load_checkpoint(Path(checkpoint['directory']).parent / 'dedup' / (key + '.json')) if checkpoint else None
            if value is not None:
                saved[index] = value
            else:
                missing.append(item[2])
        fresh = iter(plan_scene_dedup(missing, dedup_threshold, dedup_workers, dedup_enabled))
        for index, key in enumerate(keys):
            value = saved[index] if index in saved else next(fresh)
            if checkpoint and index not in saved and value[-1] is None:
                write_json(Path(checkpoint['directory']).parent / 'dedup' / (key + '.json'), value)
            yield value
    plans = saved_plans()
    for (i, sc, images), (kept, mapping, similarities, dedup_error) in zip(pending, plans):
        if dedup_error:
            dedup_errors += 1
            print(f"[p2] #{sc['idx']} 图片去重失败，保留全部图片: {dedup_error}")
        names = sc.get('frames', [os.path.basename(image) for image in images])
        sc['vlm_image_dedup'] = dict(enabled=bool(dedup_enabled), threshold=dedup_threshold,
            source_frames=names, original_count=len(images), submitted_count=len(kept),
            representative_indices=[k+1 for k in kept], sample_to_input=[k+1 for k in mapping],
            similarities=[round(value, 6) for value in similarities])
        image_plans[i] = (images, mapping)
        original_images += len(images)
        submitted_images += len(kept)
        if dedup_enabled and len(images) > 1:
            compared_scenes += 1
        if len(kept) < len(images):
            reduced_scenes += 1
            print(f"[p2] #{sc['idx']} 场景内图片去重：{len(images)} → {len(kept)}图，阈值{dedup_threshold:g}")
        work.append((i, sc, [images[k] for k in kept]))
        progress(2, '图片去重', len(work), len(pending))
    publish()
    image_stats = dict(input_images=input_images, before_dedup=original_images,
                       submitted=submitted_images, compared_scenes=compared_scenes,
                       reduced_scenes=reduced_scenes, missing_scenes=missing_scenes)
    reduction = original_images-submitted_images
    percent = 100*reduction/original_images if original_images else 0
    summary('p2', '图片去重与推理计划', [
        ('输入场景 / 引用图片', f'{len(scenes)} 个 / {input_images} 张'),
        ('CPU确认死亡 / 黑屏', f'{skipped_death} 个 / {skipped_black} 个（跳过VLM）'),
        ('缺图跳过场景', f'{missing_scenes} 个'),
        ('去重开关 / 相似度', f'{"开启" if dedup_enabled else "关闭"} / {dedup_threshold:g}'),
        ('参与去重场景', f'{compared_scenes} 个'),
        ('图片减少的场景', f'{reduced_scenes} 个'),
        ('去重失败保留原图', f'{dedup_errors} 个场景'),
        ('去重前待识别图片', f'{original_images} 张（已排除CPU判断与缺图场景）'),
        ('去重后待提交图片', f'{submitted_images} 张'),
        ('减少图片', f'{reduction} 张 / {percent:.1f}%'),
        ('去重线程上限 / 耗时', f'{dedup_workers} / {time.perf_counter()-dedup_started:.2f}s'),
        ('待推理场景 / 批大小', f'{len(work)} 个 / 每批最多 {batch_size} 个场景')])
    if not work:
        print('[p2] 无需VLM推理，保留CPU判断结果')
        return image_stats
    section('p2', '2/3 VLM批量分类（' + str(cfg_vlm['device']).upper() + '）')
    cached_work, fresh_work = [], []
    for item in work:
        i, sc, images = item
        cache_keys[i] = fingerprint([checkpoint.get('key') if checkpoint else None,
            {k: sc.get(k) for k in ('idx', 'start', 'end', 'frames', 'frame_times', 'frame_roles', 'death_candidate')},
            [identity(image) for image in images]])
        cached = load_checkpoint(Path(checkpoint['directory']) / (cache_keys[i] + '.json'), {}) if checkpoint else {}
        if cached.get('key') == cache_keys[i] and isinstance(cached.get('raw'), str):
            cached_work.append(([item], [cached['raw']], None))
        else:
            fresh_work.append(item)
    print(f'[p2] 已存档场景 {len(cached_work)}/{len(work)}，待推理 {len(fresh_work)}', flush=True)
    def fresh_batches():
        if not fresh_work:
            return
        progress(2, '加载VLM模型', state='waiting')
        model_started = time.time()
        print(f"[p2] 加载模型：{cfg_vlm['model']}；设备：{cfg_vlm['device']}；"
              f"4位量化：{cfg_vlm.get('quant_4bit', True)}。库的弃用或性能警告本身不代表任务失败。", flush=True)
        try:
            model, processor, process_vision_info, torch = load_vlm_model(
                cfg_vlm['model'], cfg_vlm['device'], cfg_vlm.get('quant_4bit', True), cfg_vlm['max_new_tokens'])
        except Exception as exc:
            print(f"[p2失败] VLM模型加载失败。{error_guidance(exc)} "
                  f"请核对模型文件和GPU环境。原始错误：{type(exc).__name__}: {exc}", flush=True)
            raise
        print(f'[p2] 模型加载完成 | 用时 {time.time()-model_started:.2f}s')
        yield from infer_scene_batches(fresh_work, prompt, model, processor, process_vision_info, torch,
            batch_size, cfg_vlm['max_new_tokens'], **({'include_food_tags': True} if video_type == 'vlog' else {}))
    batches = chain(cached_work, fresh_batches())
    completed = inferred_images = failed_images = 0
    progress(2, 'VLM分类（含复用）', 0, len(work))
    for items, answers, error in batches:
        for (i, sc, images), gen in zip(items, answers or ['']*len(items)):
            completed += 1
            if error is not None:
                failed_images += len(images)
                sc['reason'] = '推理异常：' + error[:120]
                print(f"[p2] [{completed}/{len(work)}] #{sc['idx']} | 推理失败: {error}")
                progress(2, 'VLM分类（失败项下次重试）', completed, len(work))
                publish()
                continue
            inferred_images += len(images)
            try:
                if not gen.strip():
                    raise ValueError('模型返回空内容，下次reuse重试')
                cat, sub, reason = parse_vlm_output(gen, cats, subs, alias)
                obj = _vlm_result_object(gen)
                sc.pop('vlm_frame_error', None)
                response_path = os.path.join(os.path.dirname(frames_dir), 'vlm_responses', f"scene_{sc['idx']:03d}.json")
                write_json(response_path, {'images': images, 'raw': gen})
                result = _scene_result(obj, cfg_vlm) if obj else dict(category=cat, subtype=sub, reason=reason)
                sc.pop('vlm_frame_results', None)
                input_results, detail = [result], ''
                if len(images) > 1 or (obj and 'frame_results' in obj):
                    frame_objects, detail = _normalize_frame_objects(obj, len(images))
                    input_results = [_scene_result(x, cfg_vlm) for x in frame_objects]
                all_images, mapping = image_plans[i]
                frame_results = [deepcopy(input_results[k]) for k in mapping]
                result = frame_results[0]
                sc['vlm_frame_results'] = frame_results
                if len({(r['category'],r['subtype']) for r in frame_results}) > 1:
                    print(f"[p2]   #{sc['idx']} 原采样分类序列: " +
                          ' → '.join(f"{r['category']}/{r['subtype']}" for r in frame_results))
                if detail:
                    failed_images += len(images)
                    sc['vlm_frame_error'] = detail
                    print(f"[p2] #{sc['idx']} {detail}；原始输出: {response_path}")
                # All correspondence metadata comes from the submitted scene, not VLM text.
                times = sc.get('frame_times', [])
                write_json(response_path, {'images': images, 'raw': gen,
                    'image_dedup': sc['vlm_image_dedup'],
                    'frame_results': [dict(r, frame_index=j + 1, image=all_images[j],
                                           representative_index=mapping[j]+1,
                                           frame_time=times[j] if j < len(times) else None)
                                      for j, r in enumerate(frame_results)]})
                for key in ('death_visual_evidence', 'death_reclassification'):
                    sc.pop(key, None)
                sc.update(result)
                if video_type == 'vlog':
                    sc['food_tags'] = list(dict.fromkeys(tag for r in frame_results for tag in r.get('food_tags', [])))
                cat, sub, reason = result['category'], result['subtype'], result['reason']
                if frame_results and sc['idx'] not in override:
                    children, next_idx = _split_scene_samples(sc, frame_results, next_idx)
                    if children:
                        sc.clear()
                        sc.update(children[0])
                        supplements.extend(children[1:])
                        print(f"[p2] #{sc['idx']} 按采样时间分为{len(children)}个场景")
                if sc["idx"] in override:
                    cat, sub = override[sc["idx"]]
                    reason = (reason + "｜人工校正").strip("｜")
                sc["category"], sc["subtype"], sc["reason"] = cat, sub, reason
                if checkpoint and not detail:
                    write_json(Path(checkpoint['directory']) / (cache_keys[i] + '.json'),
                               dict(key=cache_keys[i], raw=gen))
            except OSError:
                # A disk failure is not a model classification failure.
                raise
            except Exception as e:
                sc["reason"] = f"推理异常：{e}"[:60]
                failed_images += len(images)
                print(f"[p2警告] 场景#{sc['idx']}分类结果处理失败，未标记为完成；"
                      f"下次reuse将重试。原始错误：{type(e).__name__}: {e}", flush=True)
            publish()
            progress(2, 'VLM分类（逐项处理，汇总后台保存）', completed, len(work))
            print(f"[p2] [{completed}/{len(work)}] #{sc['idx']} | 提交{len(images)}图 | "
                  f"{sc['category']}/{sc['subtype']} | {sc['reason']}")
    scenes.extend(supplements)
    image_stats.update(inferred_images=inferred_images, failed_images=failed_images)
    print(f"[p2] VLM 分类完成 {len(scenes)} 个（{time.time()-t0:.1f}s）")
    return image_stats


# ---------------------------------------------------------------------------
def run_phase2(cfg):
    from pipeline.preflight import prepare_phase
    if not os.path.exists(cfg["paths"]["scenes"]):
        print("[p2] 找不到 scenes.json，请先跑阶段1。")
        return None
    data = read_json(cfg["paths"]["scenes"])
    action, _ = prepare_phase(cfg, 2)
    if action == "skip":
        progress(2, '阶段二（复用）', 1, 1, state='complete')
        from pipeline.scene_intervals import finalize_scene_intervals
        if finalize_scene_intervals(data):
            write_json(cfg['paths']['scenes'], data)
            print('[p2] 复用分类结果，已完成去重叠、同类合并和重新编号')
        summary('p2', '阶段二完成（复用已有分类）', [
            ('最终场景', f"{len(data.get('scenes', []))} 个"),
            ('本次图片去重 / VLM', '未执行，使用已有结果'),
            ('输出文件', cfg['paths']['scenes'])])
        return data
    phase_started = time.time()
    old_marker = data.get('phase2_checkpoint', {})
    original_inputs = data.get('phase2_inputs')
    from pipeline.scene_intervals import restore_scene_postprocess_inputs
    if original_inputs and old_marker.get('scenes') == fingerprint(data['scenes']):
        data['scenes'] = deepcopy(original_inputs)
        for field in ('scene_postprocess_version', 'scene_postprocess_fingerprint', 'scene_postprocess_inputs'):
            data.pop(field, None)
    else:
        restore_scene_postprocess_inputs(data)
    scenes = data["scenes"]
    if cfg['phase2']['vlm'].get('video_type', 'game') != 'game' and any(sc.get('death') or sc.get('death_candidate') for sc in scenes):
        raise ValueError('已有场景包含游戏死亡检测结果，请关闭死亡检测并重跑阶段1后再分类')
    # 兼容旧版独立候选队列：先转成普通场景帧，再统一分类一次。
    max_idx = max((sc['idx'] for sc in scenes), default=0)
    for candidate in (data.get('death_candidates', []) if cfg['phase2']['vlm'].get('video_type', 'game') == 'game' else []):
        if candidate.get('scene_idx') or candidate.get('status') not in ('pending','error'):
            continue
        max_idx += 1
        t = candidate['frame_time']
        scenes.append({'idx':max_idx,'start':t,'end':min(candidate['end'],t+candidate['sample_duration']),
                       'frame_time':t,'death_candidate':True})
        shutil.copyfile(candidate['frame_path'], os.path.join(cfg['tmp']['frames'],f'scene_{max_idx:03d}.jpg'))
        candidate.update(scene_idx=max_idx,status='staged')
    data['phase2_inputs'] = deepcopy(scenes)
    key = phase2_key(cfg)
    with ResultPublisher(cfg['paths']['scenes']) as publisher:
        latest = None
        published_at = 0.0
        def publish(rows, force=False):
            nonlocal latest, published_at
            latest = rows
            now = time.monotonic()
            if not force and now - published_at < 1:
                return
            published_at = now
            snapshot = dict(data, scenes=rows, phase2_checkpoint=dict(key=key, complete=False, scenes=fingerprint(rows)))
            publisher.submit(snapshot)
        try:
            image_stats = classify_scenes(scenes, cfg['tmp']['frames'], cfg['phase2']['vlm'],
                cfg['phase2']['vlm'].get('override', {}), data.get('next_scene_idx'),
                checkpoint=dict(key=key, directory=os.path.join(cfg['tmp_dir'], 'checkpoints', 'phase2', 'responses')),
                on_update=publish) or {}
        except BaseException:
            print('[p2] 分类已中断；保留已写入的分类断点。保持原配置并使用reuse可复用有效结果，'
                  'redo会清理本阶段断点。', flush=True)
            if latest is not None and publisher.error is None:
                try:
                    publish(latest, force=True)
                except Exception as exc:
                    print(f'[p2警告] 中断时提交最终快照失败，保留原始中断原因：{exc}', flush=True)
            raise
        else:
            if latest is not None:
                publish(latest, force=True)
    progress(2, '场景区间整理', 0, 1)
    section('p2', '3/3 区间去重叠、同类合并与重新编号')
    before_postprocess = len(data['scenes'])
    from pipeline.scene_intervals import resolve_death_overlaps
    if cfg['phase2']['vlm'].get('video_type', 'game') == 'game':
        resolve_death_overlaps(data)
    scenes = data['scenes']
    by_idx = {sc['idx']:sc for sc in scenes}
    for candidate in (data.get('death_candidates', []) if cfg['phase2']['vlm'].get('video_type', 'game') == 'game' else []):
        scene = by_idx.get(candidate.get('scene_idx'))
        if scene:
            candidate.update(status='classified',category=scene.get('category','unknown'),
                             subtype=scene.get('subtype','general'),reason=scene.get('reason',''))
    from pipeline.scene_intervals import finalize_scene_intervals
    finalize_scene_intervals(data)
    scenes = data['scenes']
    scenes.sort(key=lambda sc: (sc['start'], sc['end']))
    data.setdefault('stats', {})['n_scenes'] = len(scenes)
    lengths = [sc['end'] - sc['start'] for sc in scenes]
    if lengths:
        data['stats'].update(scene_len_mean=round(sum(lengths)/len(lengths), 2),
                             scene_len_min=round(min(lengths), 2), scene_len_max=round(max(lengths), 2))
    data['stats']['death_scenes'] = sum(sc.get('category') == 'death' for sc in scenes)
    counts = Counter(s.get("category", "unknown") for s in scenes)
    data.setdefault("stats", {})["category_counts"] = dict(
        sorted(counts.items(), key=lambda x: -x[1]))
    complete = not image_stats.get('failed_images') and not image_stats.get('missing_scenes')
    data['phase2_checkpoint'] = dict(key=key, complete=complete, scenes=fingerprint(scenes),
                                    images=phase2_images(cfg, data['phase2_inputs']))
    write_json(cfg["paths"]["scenes"], data)
    progress(2, '阶段二' if complete else '阶段二（部分失败，reuse将重试）', 1, 1,
             state='complete' if complete else 'partial')
    summary('p2', '阶段二完成汇总', [
        ('整理前 / 最终场景', f'{before_postprocess} 个 / {len(scenes)} 个'),
        ('图片减少的场景', f"{image_stats.get('reduced_scenes', 0)} 个"),
        ('原待识别 / 优化后图片', f"{image_stats.get('before_dedup', 0)} 张 / {image_stats.get('submitted', 0)} 张"),
        ('完成推理 / 推理失败图片', f"{image_stats.get('inferred_images', 0)} 张 / {image_stats.get('failed_images', 0)} 张"),
        ('场景分类分布', ' / '.join(f'{category} {count}' for category,count in counts.most_common())),
        ('阶段二耗时', f'{time.time()-phase_started:.2f}s'),
        ('输出文件', cfg['paths']['scenes'])])
    if not complete:
        raise RuntimeError('阶段二仍有缺图或推理失败项；已保存成功结果，下次使用 reuse 继续。')
    return data


def main_with_config(cfg):
    run_phase2(cfg)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--video", required=True)
    ap.add_argument("--config", default=None)
    args = ap.parse_args()
    cfg = make_config(args.video, override=args.config)
    run_phase2(cfg)


if __name__ == "__main__":
    main()
