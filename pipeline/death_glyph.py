"""CPU grayscale template matching for this game's central death glyph."""
from pathlib import Path
from functools import lru_cache
import cv2

def has_death_visual_evidence(result):
    """Accept death text or a prominent region unless the region is described as scattered marks."""
    import re
    kind, evidence = result.get('death_evidence_type'), result.get('death_evidence', '')
    if kind in ('text', 'center_red_notice'):
        if not isinstance(evidence, str) or not evidence.strip():
            return False
        if kind == 'text':
            return bool(re.search(r'死|失败|败北|战败|^败$|\bYOU\s+DIED\b|\bDEAD\b|\bGAME\s+OVER\b', evidence, re.I))
        if re.search(r'血迹|血点|血滴|血液|斑点|零散|人物|道具|blood|speckle|splatter|barrel', evidence, re.I):
            return False
        return (bool(re.search(r'红|red', evidence, re.I))
                and bool(re.search(r'中央|居中|中心|中间|center|centre', evidence, re.I))
                and bool(re.search(r'文字|字样|大字|红字|篆字|篆文|印记|印章|提示|符号|text|notice|symbol|glyph|stamp', evidence, re.I)))
    text = result.get('death_text', result.get('text', ''))
    if isinstance(text, str) and text.strip():
        keyword = re.search(r'死|失败|败北|战败|^败$|\bYOU\s+DIED\b|\bDEAD\b|\bGAME\s+OVER\b', text.strip(), re.I)
        if keyword and (result.get('death_text_red') is True or result.get('death_text_large') is True
                        or result.get('death_text_prominent') is True):
            return True
    description = result.get('red_region_description', '')
    if not (result.get('death_red_region_prominent') is True
            and isinstance(description, str) and description.strip()):
        return False
    # 模型可能一边标记 prominent，一边描述零散血迹或斑点；不能把这一矛盾直接视为确认。
    scattered = r'斑点|点状|散点|零散|零星|血迹|血点|血滴|血液|小块|小点|碎点|红桶|油桶|斑驳|speckles?|spots?|splatter|bloodstains?|barrels?'
    return not bool(re.search(scattered, description, re.I))


@lru_cache(maxsize=1)
def _templates():
    images = []
    for name in ('death_glyph.png', 'death_glyph_alt.png'):
        path = Path(__file__).parent / 'assets' / name
        image = cv2.imread(str(path), cv2.IMREAD_GRAYSCALE)
        if image is None:
            raise FileNotFoundError(path)
        images.append(image)
    return images


def glyph_score(image):
    gray = cv2.cvtColor(cv2.resize(image, (320, 180)), cv2.COLOR_BGR2GRAY)
    # Search near the centre; normalized coordinates tolerate source resolution.
    region = gray[18:170, 65:255]
    if region.std() < 2:
        return 0.0
    scores = []
    for original in _templates():
        for scale in (1.5, 1.75, 2.0, 2.25):
            template = cv2.resize(original, None, fx=scale, fy=scale)
            if template.shape[0] > region.shape[0] or template.shape[1] > region.shape[1]:
                continue
            scores.append(float(cv2.matchTemplate(region, template, cv2.TM_CCOEFF_NORMED).max()))
    return max(scores, default=0.0)
