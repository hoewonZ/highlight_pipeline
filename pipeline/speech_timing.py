"""Word alignment and conservative review flags, in source-audio seconds."""
import math
import re


def needs_timing_review(row):
    """Review windows are localization evidence, never usable utterance bounds.

    Legacy ASR files have no range_kind, so recognize their failure reasons too.
    Low confidence alone does not imply that sentence boundaries are invalid.
    """
    timing = row.get('timing') or {}
    reasons = set(timing.get('reasons') or [])
    return (timing.get('range_kind') == 'review_only'
            or 'invalid_segment_bounds' in reasons
            or (timing.get('status') == 'review' and not timing.get('words')
                and bool(reasons & {'missing_words', 'invalid_word_bounds',
                                    'alignment_failed', 'missing_timestamps'})))


def timing_confirmed(clip):
    confirmation = clip.get('timing_confirmation')
    return (isinstance(confirmation, dict)
            and confirmation.get('start') == clip.get('start')
            and confirmation.get('end') == clip.get('end'))


def validate_dialogue_timing(clip, source=None):
    if not (needs_timing_review(source or {}) or needs_timing_review(clip)) or timing_confirmed(clip):
        return
    row = source or clip
    timing = row.get('timing') or {}
    bounds = timing.get('review_range') or [row.get('start', 0), row.get('end', 0)]
    def stamp(value):
        ms = round(float(value) * 1000)
        hours, ms = divmod(ms, 3600000)
        minutes, ms = divmod(ms, 60000)
        seconds, ms = divmod(ms, 1000)
        return f'{hours:02}:{minutes:02}:{seconds:02}.{ms:03}'
    raise ValueError(f'对白时间待复核：{clip.get("src", "")}「{clip.get("label", row.get("text", ""))}」。'
                     f'定位试听范围 {stamp(bounds[0])}–{stamp(bounds[1])}，该范围不是实际对白时长。'
                     '请在预览对话中定位试听，拖动左右边缘修正后选择“试听后确认当前对白时间”，'
                     '或移除这条不可靠对白；保存后重新生成预览。')


def aligned_sentence(segment, clip_start, clip_end, offset=0.0):
    text = segment.text.strip().strip("-—–_~ 　")
    if not text:
        return None
    start = max(clip_start, offset + segment.start)
    end = min(clip_end, offset + segment.end)
    reasons, words = [], []
    if not (math.isfinite(segment.start) and math.isfinite(segment.end)):
        raise ValueError("ASR 返回了非有限句段边界")
    if end <= start:
        # Whisper can emit zero-duration text when alignment fails. Preserve it
        # as an uncertain clip, never manufacture a precise one-frame utterance.
        start, end = clip_start, clip_end
        reasons.append('invalid_segment_bounds')
    previous = clip_start
    for word in getattr(segment, 'words', None) or []:
        a, b = offset + word.start, offset + word.end
        if not (math.isfinite(a) and math.isfinite(b) and b > a
                and clip_start <= a < b <= clip_end and a >= previous - .02):
            reasons.append('invalid_word_bounds')
            continue
        probability = getattr(word, 'probability', None)
        if probability is not None and not math.isfinite(probability):
            probability = None
        words.append(dict(start=round(a, 3), end=round(b, 3), word=word.word,
                          probability=probability))
        if probability is None or probability < .5:
            reasons.append('low_word_probability')
        if b - a > 2.5:
            reasons.append('long_word')
        if words and len(words) > 1 and a - previous > 2:
            reasons.append('long_internal_gap')
        previous = b
    normalize = lambda value: re.sub(r'[^\w]', '', value).lower()
    if not words:
        reasons.append('missing_words')
    elif normalize(''.join(w['word'] for w in words)) != normalize(text):
        reasons.append('word_text_mismatch')
    if words and not any(r in reasons for r in
                         ('invalid_word_bounds', 'word_text_mismatch', 'invalid_segment_bounds')):
        start, end = words[0]['start'], words[-1]['end']
    if end - start > max(8, len(normalize(text)) * .8):
        reasons.append('long_sentence')
    if start - clip_start < .08 or clip_end - end < .08:
        reasons.append('clip_edge')
    return dict(start=round(start, 3), end=round(end, 3), text=text,
                timing=dict(method='whisper_words', status='review' if reasons else 'aligned',
                            range_kind='review_only' if 'invalid_segment_bounds' in reasons else 'utterance',
                            reasons=sorted(set(reasons)), words=words,
                            source_segment=[round(offset + segment.start, 3),
                                            round(offset + segment.end, 3)],
                            review_range=[round(clip_start, 3), round(clip_end, 3)]))


def shift_sentence(row, offset, clip_start, clip_end):
    """Serial inference uses local seconds; shift every nested timestamp once."""
    import copy
    row = copy.deepcopy(row)
    row['start'] = round(max(clip_start, offset + row['start']), 3)
    row['end'] = round(min(clip_end, offset + row['end']), 3)
    if 'timing' in row:
        timing = row['timing']
        for word in timing['words']:
            word['start'] = round(word['start'] + offset, 3)
            word['end'] = round(word['end'] + offset, 3)
        timing['source_segment'] = [round(t + offset, 3) for t in timing['source_segment']]
        timing['review_range'] = [round(clip_start, 3), round(clip_end, 3)]
    return row


def mark_merged(row, other):
    """Deduplication can join text/times; old word alignment is no longer proof."""
    if 'timing' not in row and 'timing' not in other:
        return
    review_only = needs_timing_review(row) or needs_timing_review(other)
    ranges = [r['timing']['review_range'] for r in (row, other) if 'timing' in r]
    row['timing'] = dict(method=row.get('timing', other.get('timing', {})).get('method', 'whisper_words'), status='review',
                         reasons=['dedup_merged'], words=[],
                         range_kind='review_only' if review_only else 'utterance',
                         review_range=[min(r[0] for r in ranges), max(r[1] for r in ranges)])
