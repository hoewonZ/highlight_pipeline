"""Resolve scene overlays, merge adjacent labels, and rebuild chronological ids."""
from collections import Counter
from copy import deepcopy


def resolve_death_overlaps(data):
    # Final stage-two intervals have already been resolved.
    if data.get('scene_postprocess_version') in (1, 2, 3, 4):
        return False
    scenes = deepcopy(data.get('scenes', []))
    by_idx = {s['idx']: s for s in scenes}
    deaths = [s for s in scenes if s.get('death') and
              s.get('death_review', {}).get('status') == 'cpu_confirmed']
    if not deaths:
        return False
    before = deepcopy(scenes)
    for scene in deaths:
        trigger = by_idx.get(scene.get('before_black'))
        # A hit during/after the trigger cannot end at an earlier boundary.
        if trigger:
            boundary = scene.setdefault('death_boundary', {
                'observed_end': scene['end'], 'trigger_scene': trigger['idx'],
                'trigger_start': trigger['start'],
                'rule': 'end_at_dark_candidate_start' if scene['start'] < trigger['start'] else 'observed_end'})
            if boundary['rule'] == 'end_at_dark_candidate_start':
                scene['end'] = boundary['trigger_start']
    deaths.sort(key=lambda s: (s['start'], s['end'], s['idx']))
    merged = []
    for scene in deaths:
        if merged and scene['start'] <= merged[-1]['end']:
            previous = merged[-1]
            if scene['end'] > previous['end']:
                previous['before_black'] = scene.get('before_black')
                if 'death_boundary' in scene:
                    previous['death_boundary'] = deepcopy(scene['death_boundary'])
            previous['end'] = max(previous['end'], scene['end'])
            previous.setdefault('merged_death_scenes', []).append(scene['idx'])
        else:
            merged.append(scene)
    death_ids = {s['idx'] for s in deaths}
    next_idx = max(data.get('next_scene_idx', 1), max(by_idx, default=0) + 1)
    result = list(merged)
    for scene in scenes:
        if scene['idx'] in death_ids:
            continue
        intervals = [(scene['start'], scene['end'])]
        for death in merged:
            remaining = []
            for start, end in intervals:
                if death['end'] <= start or death['start'] >= end:
                    remaining.append((start, end))
                else:
                    if start < death['start']:
                        remaining.append((start, death['start']))
                    if death['end'] < end:
                        remaining.append((death['end'], end))
            intervals = remaining
        for i, (start, end) in enumerate(intervals):
            part = deepcopy(scene)
            if i:
                part['idx'] = next_idx
                next_idx += 1
            if (start, end) != (scene['start'], scene['end']):
                part.setdefault('death_overlap_source', {
                    'idx': scene['idx'], 'start': scene['start'], 'end': scene['end']})
                part.update(start=start, end=end)
                names, times = scene.get('frames', []), scene.get('frame_times', [])
                if names and len(names) == len(times):
                    keep = [j for j, t in enumerate(times) if start <= t < end]
                    if not keep:
                        # Keep a real evidence image and its actual timestamp, never
                        # fabricate scene_<new id>.jpg or an in-range capture time.
                        keep = [min(range(len(times)), key=lambda j: abs(times[j] - (start + end) / 2))]
                        part['frame_reference_outside_interval'] = True
                    part['frames'] = [names[j] for j in keep]
                    part['frame_times'] = [times[j] for j in keep]
                    for field in ('frame_roles', 'vlm_frame_results'):
                        if len(scene.get(field, [])) == len(names):
                            part[field] = [scene[field][j] for j in keep]
                elif 'frames' not in scene:
                    part['frames'] = [f"scene_{scene['idx']:03d}.jpg"]
            result.append(part)
    result.sort(key=lambda s: (s['start'], s['end'], s['idx']))
    if result == sorted(before, key=lambda s: (s['start'], s['end'], s['idx'])):
        return False
    data['scenes'] = result
    data['next_scene_idx'] = next_idx
    lengths = [s['end'] - s['start'] for s in result]
    stats = data.setdefault('stats', {})
    stats.update(n_scenes=len(result), death_scenes=sum(s.get('category') == 'death' for s in result),
                 category_counts=dict(Counter(s.get('category', 'unknown') for s in result)))
    if lengths:
        stats.update(scene_len_mean=round(sum(lengths) / len(lengths), 2),
                     scene_len_min=round(min(lengths), 2), scene_len_max=round(max(lengths), 2))
    return True


def merge_and_renumber_scenes(scenes):
    """Merge touching category runs; keep the earliest member's thumbnail."""
    groups = []
    for scene in sorted(scenes, key=lambda s: (s['start'], s['end'], s['idx'])):
        if (groups and abs(groups[-1][-1]['end'] - scene['start']) <= 1e-6
                and groups[-1][0].get('category', 'unknown') == scene.get('category', 'unknown')):
            groups[-1].append(scene)
        else:
            groups.append([scene])
    result, id_map = [], {}
    for idx, members in enumerate(groups, 1):
        row = deepcopy(members[0])
        row.update(idx=idx, end=members[-1]['end'])
        row['source_scene_indices'] = [s['idx'] for s in members]
        for member in members:
            id_map[member['idx']] = idx
        if len(members) > 1:
            row['merged_from'] = deepcopy(members)
            if any('food_tags' in member for member in members):
                row['food_tags'] = list(dict.fromkeys(tag for member in members for tag in member.get('food_tags', [])))
            if len({s.get('subtype', 'general') for s in members}) > 1:
                row['subtype'] = 'general'
            # Preserve real file names: their numeric suffix belongs to capture time,
            # not to the newly assigned scene id. Never rename shared image files.
            names, times = row.get('frames', []), row.get('frame_times', [])
            if names:
                chosen = min(range(len(names)), key=lambda j: abs(times[j] - row['start'])) \
                    if len(times) == len(names) else 0
                row['frames'] = [names[chosen]]
                for field in ('frame_times', 'frame_roles', 'vlm_frame_results'):
                    values = row.get(field, [])
                    if len(values) == len(names):
                        row[field] = [values[chosen]]
                    else:
                        row.pop(field, None)
                if row.get('frame_times'):
                    row['frame_time'] = row['frame_times'][0]
                    if row['start'] <= row['frame_time'] < row['end']:
                        row.pop('frame_reference_outside_interval', None)
        result.append(row)
    # Remap active links; provenance stored in *_source / merged_from retains old ids.
    for row in result:
        if 'before_black' in row:
            row['source_before_black'] = row['before_black']
            if row['before_black'] in id_map:
                row['before_black'] = id_map[row['before_black']]
            else:
                row.pop('before_black')
        boundary = row.get('death_boundary')
        if boundary and 'trigger_scene' in boundary:
            boundary['source_trigger_scene'] = boundary['trigger_scene']
            if boundary['trigger_scene'] in id_map:
                boundary['trigger_scene'] = id_map[boundary['trigger_scene']]
            else:
                boundary.pop('trigger_scene')
    return result, id_map


def finalize_scene_intervals(data):
    """Resolve candidates, merge touching equal labels, and number in time order.

    Original model inputs and image references survive for redo and diagnostics.
    Failed candidates are archived rather than overlaid.
    """
    import hashlib
    import json
    import math

    def fingerprint(rows):
        return hashlib.sha256(json.dumps(rows, sort_keys=True, ensure_ascii=False).encode()).hexdigest()

    if data.get('scene_postprocess_version') in (1, 2, 3):
        restore_scene_postprocess_inputs(data)
    original = data.get('scenes', [])
    if (data.get('scene_postprocess_version') == 4
            and data.get('scene_postprocess_fingerprint') == fingerprint(original)):
        return False
    resolve_death_overlaps(data)
    rows = deepcopy(data.get('scenes', []))
    # A later phase-two redo must classify the original sample intervals again,
    # including failed candidates, rather than already clipped display rows.
    data['scene_postprocess_inputs'] = deepcopy(rows)
    known = {'gameplay', 'game_ui', 'non_game_ui', 'dialogue', 'loading', 'cutscene', 'black', 'death'}
    candidate_results = [deepcopy(s) for s in rows if s.get('death_candidate')]
    if candidate_results:
        data['candidate_classifications'] = candidate_results
    usable = []
    for scene in rows:
        start, end = scene.get('start'), scene.get('end')
        if (type(start) not in (int, float) or type(end) not in (int, float)
                or not math.isfinite(start) or not math.isfinite(end) or end <= start):
            raise ValueError(f"无效场景区间: {scene.get('idx')}")
        if scene.get('death_candidate') and (scene.get('category') not in known
                                            or str(scene.get('reason', '')).startswith('推理异常')):
            continue
        if 'frames' not in scene:
            scene['frames'] = [f"scene_{scene['idx']:03d}.jpg"]
            scene['frame_times'] = [scene.get('frame_time', (start + end) / 2)]
            scene['frame_roles'] = ['candidate' if scene.get('death_candidate') else 'reference']
        usable.append(scene)

    def priority(scene):
        confirmed = scene.get('death') and scene.get('death_review', {}).get('status') == 'cpu_confirmed'
        rank = 3 if confirmed else 2 if scene.get('death_candidate') else 1
        return (-rank, scene['end'] - scene['start'], scene['idx'])

    # Sweep endpoints. Known supplemental classifications replace the base scene
    # only inside their own interval; CPU-confirmed death remains authoritative.
    starts, ends = {}, {}
    for i, scene in enumerate(usable):
        starts.setdefault(scene['start'], []).append(i)
        ends.setdefault(scene['end'], []).append(i)
    boundaries = sorted(set(starts) | set(ends))
    active, pieces = set(), []
    for start, end in zip(boundaries, boundaries[1:]):
        active.difference_update(ends.get(start, []))
        active.update(starts.get(start, []))
        if not active:
            continue
        winner = min(active, key=lambda i: priority(usable[i]))
        if pieces and pieces[-1][2] == winner and pieces[-1][1] == start:
            pieces[-1] = (pieces[-1][0], end, winner)
        else:
            pieces.append((start, end, winner))

    result, mapping, used_ids = [], {}, set()
    next_idx = max(data.get('next_scene_idx', 1), max((s['idx'] for s in rows), default=0) + 1)
    for start, end, winner in pieces:
        source = usable[winner]
        part = deepcopy(source)
        if source['idx'] in used_ids:
            part['idx'] = next_idx
            next_idx += 1
        used_ids.add(part['idx'])
        if (start, end) != (source['start'], source['end']):
            part.setdefault('candidate_overlap_source', {
                'idx': source['idx'], 'start': source['start'], 'end': source['end']})
            names, times = source.get('frames', []), source.get('frame_times', [])
            if names and len(names) == len(times):
                keep = [j for j, t in enumerate(times) if start <= t < end]
                if not keep:
                    keep = [min(range(len(times)), key=lambda j: abs(times[j] - (start + end) / 2))]
                    part['frame_reference_outside_interval'] = True
                part['frames'] = [names[j] for j in keep]
                part['frame_times'] = [times[j] for j in keep]
                for field in ('frame_roles', 'vlm_frame_results'):
                    if len(source.get(field, [])) == len(names):
                        part[field] = [source[field][j] for j in keep]
        part.update(start=start, end=end)
        part.pop('death_candidate', None)
        result.append(part)
        mapping.setdefault(str(source['idx']), []).append(part['idx'])
    result, final_ids = merge_and_renumber_scenes(result)
    mapping = {old: sorted({final_ids[idx] for idx in parts}) for old, parts in mapping.items()}
    for candidate in data.get('death_candidates', []):
        old = candidate.get('scene_idx')
        if old is not None:
            candidate.setdefault('source_scene_idx', old)
            candidate['scene_indices'] = mapping.get(str(old), [])
            candidate.pop('scene_idx', None)
            candidate['status'] = 'classified' if candidate['scene_indices'] else 'unresolved'
    data['scenes'] = result
    data['scene_id_map'] = mapping
    data['scene_overlap_map'] = mapping
    data['next_scene_idx'] = len(result) + 1
    data['scene_postprocess_version'] = 4
    data['scene_postprocess_fingerprint'] = fingerprint(result)
    lengths = [s['end'] - s['start'] for s in result]
    stats = data.setdefault('stats', {})
    stats.update(n_scenes=len(result), death_scenes=sum(s.get('category') == 'death' for s in result),
                 category_counts=dict(Counter(s.get('category', 'unknown') for s in result)))
    if lengths:
        stats.update(scene_len_mean=round(sum(lengths) / len(lengths), 2),
                     scene_len_min=round(min(lengths), 2), scene_len_max=round(max(lengths), 2))
    print(f"[p2] 场景后处理：{len(original)} → {len(result)}；候选覆盖去重、相邻同类合并、按时间重新编号")
    return True


def restore_scene_postprocess_inputs(data):
    """Restore original sample intervals for a model rerun or legacy merge rollback."""
    if data.get('scene_postprocess_version') not in (1, 2, 3, 4) or 'scene_postprocess_inputs' not in data:
        return False
    data['scenes'] = deepcopy(data['scene_postprocess_inputs'])
    for field in ('scene_postprocess_version', 'scene_postprocess_fingerprint', 'scene_id_map', 'scene_overlap_map'):
        data.pop(field, None)
    data['next_scene_idx'] = max((s['idx'] for s in data['scenes']), default=0) + 1
    for candidate in data.get('death_candidates', []):
        if 'source_scene_idx' in candidate:
            candidate['scene_idx'] = candidate['source_scene_idx']
            candidate.pop('scene_indices', None)
            candidate['status'] = 'staged'
    return True
