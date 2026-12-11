"""Audio synchronization ranges use the original picture clock."""


def validate_audio_sync_ranges(ranges):
    if not isinstance(ranges, list):
        raise ValueError('音轨同步区间必须是列表')
    previous_end = 0
    for item in ranges:
        if not isinstance(item, dict):
            raise ValueError('音轨同步区间无效')
        start, end, offset = (item.get(key) for key in ('start', 'end', 'offset_ms'))
        if (any(type(value) not in (int, float) or not -9_007_199_254_740 <= value <= 9_007_199_254_740
                for value in (start, end, offset))
                or not previous_end <= start < end or offset == 0):
            raise ValueError('音轨同步区间必须按时间排列、互不重叠，并具有非零偏移')
        previous_end = end
    return ranges


def validate_audio_sync_points(points):
    if not isinstance(points, list):
        raise ValueError('音画偏移点必须是列表')
    previous = -1
    total = 0
    for point in points:
        if not isinstance(point, dict):
            raise ValueError('音画偏移点无效')
        time, delta = point.get('time_ms'), point.get('delta_ms')
        if (type(time) is not int or not previous < time <= 9_007_199_254_740
                or type(delta) is not int or not 0 < abs(delta) <= 9_007_199_254_740):
            raise ValueError('音画偏移点必须按时间排序，时间与非零偏移均以整数毫秒表示')
        previous = time
        total += delta
        if abs(total) > 9_007_199_254_740:
            raise ValueError('累计音画偏移超出范围')
    return points


def effective_audio_sync_ranges(ranges, points, duration):
    """Compose original-picture ranges and cumulative points in microseconds."""
    edges = {0, duration}
    changes = {}
    for start, end, shift in ranges:
        if start >= duration:
            break
        end = min(end, duration)
        edges.update((start, end))
        changes[start] = changes.get(start, 0) + shift
        changes[end] = changes.get(end, 0) - shift
    for point in points:
        time = point['time_ms'] * 1000
        if time >= duration:
            break
        edges.add(time)
        changes[time] = changes.get(time, 0) + point['delta_ms'] * 1000
    result = []
    offset = 0
    bounds = sorted(edges)
    for start, end in zip(bounds, bounds[1:]):
        offset += changes.get(start, 0)
        if not offset:
            continue
        if result and result[-1][1:] == (start, offset):
            result[-1] = (result[-1][0], end, offset)
        else:
            result.append((start, end, offset))
    return result


def split_audio_sync(start, end, ranges):
    """Yield picture intervals and their signed offset, all in microseconds."""
    cursor = start
    for left, right, offset in ranges:
        if right <= cursor:
            continue
        if left >= end:
            break
        if cursor < left:
            yield cursor, left, 0
        cursor = min(end, right)
        yield max(start, left), cursor, offset
    if cursor < end:
        yield cursor, end, 0
