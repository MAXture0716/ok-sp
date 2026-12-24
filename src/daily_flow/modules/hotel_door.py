"""读旅馆左上角的房号、难度和选门提示。找门和走路在 hotel_sight、hotel_walk。"""
import re
from os.path import commonprefix
from unicodedata import normalize

from src.daily_flow.ocr import read_region_words as _read

_HARD = re.compile(r'辉煌岁月层级难度(III|II|IV|V)(?![IV])')
_EASY = '辉煌岁月层级难度I'
PROMPT = '选择一扇门进入下一房间'
_DOOR_NAMES = '战斗', '精英战斗', '菁英战斗', '首领战斗', '补给商店', '随机事件'


def parse_progress(words):
    """Read exactly one consistent hotel counter; enemy objectives are not counters."""
    if '辉煌岁月层级' not in ''.join(words):
        return None
    # 半透明 HUD 背景亮点常被 OCR 误识别为前导圆点（如 ·进度 / ·5/8）。
    cleaned = [w.strip('·•・.,:;-_ ') for w in words]
    # 原生 OCR 可能先返回数值，也可能先返回「进度」。不把远处的目标计数配给它。
    values = set()
    for i, word in enumerate(cleaned):
        match = re.fullmatch(r'(?:进度)?([1-9][0-9]*)/([1-9][0-9]*)', word)
        if not match:
            continue
        if not word.startswith('进度') and '进度' not in cleaned[max(i-1, 0):i+2]:
            return None
        values.add(tuple(map(int, match.groups())))
    if len(values) != 1:
        return None
    current, total = values.pop()
    return (current, total) if current <= total else None


def single_tier_bar(frame):
    import numpy as np
    band = frame[248:265, 241:288, :3]
    # 半透明 HUD 后的亮柱会产生竖线。保留浅金色字形及白色高光。
    bright = ((band.min(axis=2) > 145) & (band[:,:,1] >= 205)).sum(axis=0)
    columns = np.flatnonzero(bright >= 11)
    return bool(1 <= len(columns) <= 5 and columns[-1]-columns[0] < 5
                and 249 <= 241+columns.mean() <= 255 and (bright[19:] < 5).all())


def double_tier_bar(frame):
    """「难度」后面正好两条等高的竖线，别处都是空的。背景太亮、分不清条数时不算。"""
    import numpy as np
    band = frame[248:265, 236:290, :3]
    bright = ((band.min(axis=2) > 145) & (band[:,:,1] >= 205)).sum(axis=0)
    columns = np.flatnonzero(bright >= 11)
    if not len(columns):
        return False
    bars = np.split(columns, np.flatnonzero(np.diff(columns) > 1)+1)
    clear = np.ones(len(bright), bool)
    for bar in bars:
        clear[max(0, bar[0]-1):bar[-1]+2] = False
    return bool(len(bars) == 2 and max(map(len, bars)) <= 4 and (bright[clear] < 5).all()
                and 5 <= bars[1].mean()-bars[0].mean() <= 9)


def room_evidence(frame, task):
    progress, tier = _room_evidence(frame, task)
    # 深色木板房里 OCR 会把「难度 II」多读一条成 III，以画面上的竖线条数为准。
    return progress, 'II' if tier == 'III' and double_tier_bar(frame) else tier


def _room_evidence(frame, task):
    if frame is None or frame.shape[:2] != (1080, 1920):
        return None, None
    words = _read(frame, task, 30, 108, 395, 281)
    progress = parse_progress(words)
    if progress is None:
        # 背景亮线可使宽裁区丢失分子。只补缺失值，不覆盖冲突的完整计数。
        text = ''.join(words)
        if ('辉煌岁月层级' not in text or '进度' not in text or text.count('/') > 1
                or any(re.search(r'\d+/\d+', word) for word in words)):
            return None, None
        detail = _read(frame, task, 38,108,329,278)
        progress = parse_progress(detail)
        if not progress:
            return None, None
        counter = _read(frame, task, 40,110,162,217)
        expected = f'{progress[0]}/{progress[1]}'
        if sorted(counter) != sorted(('进度',expected)) and tuple(counter) != ('进度'+expected,):
            return None, None
        for word in words:
            if '/' in word:
                left,right = word.removeprefix('进度').split('/')
                if (left and left!=str(progress[0])) or (right and right!=str(progress[1])):
                    return None, None
        if hard := _HARD.search(''.join(detail)):
            return progress, hard[1]

    # 强制保留明确的高难度；不能因后面有其他文字而降为局部残缺读数 I。
    wide = ''.join(words)
    if hard := _HARD.search(wide):
        return progress, hard[1]
    line = ''.join(_read(frame, task, 28, 235, 410, 280))
    if hard := _HARD.search(line):
        return progress, hard[1]
    # 靠近门时两处宽裁区都可能只读到「难度」。窄裁区仅用于拦截，不能授权。
    tight = ''.join(_read(frame, task, 30, 240, 290, 275))
    if hard := _HARD.fullmatch(tight):
        return progress, hard[1]
    # 720p 时 OCR 经常漏掉孤立的 I。两处完整标题加独立竖线及两侧空白复核。
    easy_reads = (_EASY, _EASY[:-1], _EASY[:-1]+'1', _EASY[:-1]+'|', _EASY[:-1]+'「', _EASY[:-1]+'!')
    if (line in easy_reads and tight in easy_reads
            and wide.endswith(easy_reads) and single_tier_bar(frame)):
        return progress, 'I'
    # I 可能是 III 的残缺读数。只有两处明确为 I 且大块读数无冲突才允许接手。
    if line == _EASY and (wide.endswith(_EASY) or (
            wide.endswith(('辉煌岁月层级', '辉煌岁月层级难度'))
            and ''.join(_read(frame, task, 50, 238, 370, 276)) == _EASY)):
        return progress, 'I'
    return progress, None


def read_progress(frame, task):
    return room_evidence(frame, task)[0]


def counter(frame, task):
    """只读左上角的房号，不看难度：走路时要快。斜杠可能被拆开读两遍。"""
    match = re.fullmatch(r'进度([1-9]\d?)/{1,2}([1-9]\d?)', ''.join(_read(frame, task, 40,110,162,217)))
    return match and tuple(map(int, match.groups()))


def _prompt_text(text):
    """门标的名字会浮在这一行上，盖住一两个字。只允许连着的三个字以内读错，其余须逐字相同。"""
    head = len(commonprefix((text, PROMPT)))
    tail = len(commonprefix((text[head:][::-1], PROMPT[head:][::-1])))
    return head+tail >= len(PROMPT)-3 and abs(len(text)-len(PROMPT)) <= 2


def room_prompt(frame, task, *, progress=None):
    """Require the current frame's hotel counter and explicit next-room prompt."""
    if frame is None or frame.shape[:2] != (1080, 1920):
        return False
    words = _read(frame, task, 20, 280, 510, 335)
    if ''.join(words) != PROMPT:
        # 门名或浮动的 F 钩索会落进宽裁区。用任务栏本身独立复核，
        # 不把钩索当门标，也不允许单凭钩索开始扫视。
        if PROMPT not in ''.join(words) and not any(w in _DOOR_NAMES or _prompt_text(w) for w in words):
            return False
        if not _prompt_text(''.join(_read(frame, task, 65, 284, 340, 332))):
            return False
    progress = progress or read_progress(frame, task)
    return bool(progress and progress[0] < progress[1])
