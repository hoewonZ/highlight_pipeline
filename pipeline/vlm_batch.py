"""Batch scene requests while keeping each scene's images and answer together."""
from concurrent.futures import ThreadPoolExecutor
from threading import Lock
import time


def infer_scene_batches(work, instruction, model, processor, vision, torch, batch_size, tokens, include_food_tags=False):
    processor.tokenizer.padding_side = 'left'
    processor_lock = Lock()

    def prepare(items):
        started = time.perf_counter()
        # Only CPU work is performed by the single prefetch worker.
        with processor_lock:
            messages = []
            for item in items:
                content = []
                for index, path in enumerate(item[2], 1):
                    content.extend([{'type': 'text', 'text': f'图片{index}：'},
                                    {'type': 'image', 'image': path}])
                count = len(item[2])
                if count > 1:
                    import json
                    example = {'frame_results': [dict(category='类别',
                               subtype='子类', reason='简短依据') for _ in range(count)]}
                    if include_food_tags:
                        for row in example['frame_results']:
                            row['subtype'] = 'general'
                            row['food_tags'] = ['标签']
                    output_rule = (f'\n本次恰有{count}张图片。逐张独立判断，必须完整返回{count}项。'
                                   '数组各项严格对应输入图片顺序；不确定的图片也保留该项并填unknown。'
                                   '只返回分类和视觉依据，不返回编号、时间、文件名或区间。'
                                   '本次只返回以下结构的JSON，禁止只输出整体category：'
                                   + json.dumps(example, ensure_ascii=False)
                                   + ('。subtype 固定为 general。' if include_food_tags else '。death项在该项内附加提示词要求的死亡证据及非死亡备选；其他类别不需要。'))
                else:
                    output_rule = ('\n本次只有1张图片，返回格式：'
                                   + ('{"category":"类别","subtype":"general","reason":"简短依据","food_tags":[]}。' if include_food_tags else '{"category":"类别","subtype":"子类","reason":"简短依据"}。death时附加提示词要求的死亡证据及非死亡备选。'))
                content.append({'type': 'text', 'text': instruction + output_rule})
                messages.append([{'role': 'user', 'content': content}])
            texts = [processor.apply_chat_template(m, tokenize=False, add_generation_prompt=True,
                                                   enable_thinking=False)
                     for m in messages]
        images, videos = vision(messages)
        with processor_lock:
            prepared = processor(text=texts, images=images, videos=videos,
                                 padding=True, return_tensors='pt')
        return prepared, time.perf_counter() - started

    def infer(prepared, limit):
        inputs = output = None
        try:
            inputs = prepared.to(model.device)
            with torch.no_grad():
                output = model.generate(**inputs, max_new_tokens=limit, do_sample=False)
            with processor_lock:
                results = processor.batch_decode(output[:, inputs['input_ids'].shape[1]:],
                                                 skip_special_tokens=True)
            return [value.strip() for value in results]
        finally:
            inputs = output = None

    # Keep scene image order intact; group scene requests by image count.
    work = sorted(work, key=lambda item: len(item[2]))
    def batch_at(pos, size):
        end = pos
        while end < min(pos + size, len(work)) and len(work[end][2]) == len(work[pos][2]):
            end += 1
        return work[pos:end]

    pos, size = 0, batch_size
    with ThreadPoolExecutor(max_workers=1, thread_name_prefix='vlm-cpu') as pool:
        future = None
        while pos < len(work):
            items = batch_at(pos, size)
            error, oom, prepared = None, False, None
            if future is None:
                future = pool.submit(prepare, items)
            operation = '图片读取与输入准备'
            try:
                prepared, cpu_seconds = future.result()
                future = None  # Drop the future's reference before moving tensors to GPU.
                next_pos = pos + len(items)
                if next_pos < len(work):
                    future = pool.submit(prepare, batch_at(next_pos, size))
                started = time.perf_counter()
                operation = '模型推理与输出解码'
                answers = infer(prepared, max(tokens, 512 * len(items[0][2])))
                prepared = None
                if len(answers) != len(items):
                    raise RuntimeError('VLM返回数量与批次场景数量不一致')
                print(f'[p2-batch] {len(items)}场景/{sum(len(x[2]) for x in items)}图，'
                      f'CPU准备{cpu_seconds:.2f}s（可与前批重叠），'
                      f'推理及解码{time.perf_counter()-started:.2f}s')
            except Exception as exc:
                from pipeline.common import error_guidance
                prepared = None
                error = str(exc)
                scene_ids = [item[1]['idx'] for item in items]
                print(f'[p2批次警告] 场景{scene_ids}在{operation}时失败。'
                      f'{error_guidance(exc)} 原始错误：{type(exc).__name__}: {exc}', flush=True)
                oom = isinstance(exc, torch.cuda.OutOfMemoryError) or 'out of memory' in error.lower()
                if oom and len(items) > 1:
                    size = max(1, len(items)//2)
                    print(f'[p2] 显存不足，批大小降为{size}，重试当前未完成场景')
                else:
                    oom = False
                    print('[p2批次警告] 本批次记为失败并继续后续场景；'
                          '成功断点保留，失败项可在处理原因后使用reuse重试。', flush=True)
                # A prefetched batch used the old grouping. Discard before retrying.
                if future is not None:
                    try:
                        future.result()
                    except Exception:
                        pass
                    future = None
            if oom:
                torch.cuda.empty_cache()
                continue
            if error is not None:
                yield items, None, error
            else:
                yield items, answers, None
            pos += len(items)
