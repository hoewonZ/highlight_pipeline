"""Normalize Chinese ASR text while preserving word timestamps."""

from functools import lru_cache


@lru_cache(maxsize=1)
def simplified_converter():
    from opencc import OpenCC

    # Includes traditional variants such as 著 in 看著, without regional idiom replacement.
    return OpenCC('tw2s.json').convert


def simplify_speech(rows, language):
    if language != 'zh':
        return False

    convert = simplified_converter()
    changed = False
    for row in rows:
        text = convert(row['text'])
        if text != row['text']:
            row['text'] = text
            changed = True

        words = row.get('timing', {}).get('words') or []
        original = ''.join(word['word'] for word in words)
        converted = convert(original) if original else original
        if converted == original:
            continue

        # Convert phrases across token boundaries, then keep each token's span.
        same_length = len(original) == len(converted)
        offset = 0
        for word in words:
            end = offset + len(word['word'])
            word['word'] = converted[offset:end] if same_length else convert(word['word'])
            offset = end
        changed = True
    return changed
