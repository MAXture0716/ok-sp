"""咖啡工坊营业页与结算前的有限操作。输入由活动执行层派发。"""
# Adapted from silverpalace-auto/coffee/coffee.py, levels and run.
# Revision cb9afc49b2a3a82a46810cbf821d21b014a68244.
# Copyright (c) 2026 Gloaming02 MIT — licenses/silverpalace-auto-MIT.txt
from src.daily_flow.ocr import read_region_words as _read

MODE = '营业模式'
DAILY, NEW, PEAK, FAST = MODES = ('日常营业·理论与实践', '日常营业·未通关', '峰值营业', '五杯速刷')
END = '允许五杯后提前结束经营'
REPLAY = '允许不领奖重新挑战'
STAGES = ('入门指南', '小杯、中杯、大杯?', '奶与咖的交织', '苦中亦有甜',
          '大胆的新尝试', '一点小小的挑战', '理论与实践')
LAST = len(STAGES)-1
STAGE_COSTS = (4, 4, 6, 6, 15, 15, 20)
_STAGE_PUNCT = str.maketrans('', '', '、,，.。·?？ \t\u3000')
_STAGE_KEYS = tuple(name.translate(_STAGE_PUNCT) for name in STAGES)
_STAGE_INDEX = dict(zip(_STAGE_KEYS, range(len(STAGES))))
_OCR_READ = _read
STAGE_HEADER = (526, 192, 1100, 286)
DAILY_TAB = (64, 90, 296, 156)
START_BUTTON = (1560, 900, 1780, 964)
LIST_TITLE = (104, 40, 214, 90)


def options(config):
    return (config.get(MODE, DAILY), config.get(END) is True, config.get(REPLAY) is True,
            config.get('通关后进入下一关') is True, config.get('当前关为末关') is True,
            config.get('末关额外次数', 0))


def _words(frame, task, box, read=None):
    reader = _read if read is None else read
    if reader is _OCR_READ and not callable(getattr(task, 'ocr', None)):
        return ()
    return reader(frame, task, *box)


def _joined(frame, task, box, read=None):
    return ''.join(_words(frame, task, box, read))


def parse_stage(words, *, strict_cost=True):
    """从右侧关名框读出唯一关卡号。允许标点差异、拆词，以及该关自身的标价数字。"""
    if not words:
        return None
    joined = ''.join(words).translate(_STAGE_PUNCT)
    if joined in _STAGE_INDEX:
        return _STAGE_INDEX[joined]
    if len(words) >= 2:
        for parts, token in ((words[:-1], words[-1]), (words[1:], words[0])):
            idx = _STAGE_INDEX.get(''.join(parts).translate(_STAGE_PUNCT))
            raw = token.strip()
            if idx is not None and (raw == str(STAGE_COSTS[idx]) if strict_cost else raw.isascii() and raw.isdigit()):
                return idx
    return None


def daily_tab_text(frame, task, *, read=None):
    return _joined(frame, task, DAILY_TAB, read) == '日常营业'


def list_title(frame, find, task, *, read=None):
    # 720p 窗口里每个字都落在整像素上，和整块识别图错开约一个像素，只有 0.87。有营业标签亮着时，直接读出「咖啡工坊」也算。
    lit = max(frame[101:142, 113:234, :3].mean(), frame[105:138, 368:468, :3].mean()) > 165
    return bool(find('daily', 41, 24, 284, 102) or (
        lit and _joined(frame, task, LIST_TITLE, read) == '咖啡工坊'))


def read_stage(frame, task, *, read=None, strict_cost=True):
    return parse_stage(_words(frame, task, STAGE_HEADER, read), strict_cost=strict_cost)


def stage_row_y(index):
    return round(248 + index*106.67)


def stage_row_matches(frame, task, index, *, read=None):
    y = stage_row_y(index)
    words = _words(frame, task, (73, y-42, 365, y+9), read)
    return bool(words) and ''.join(words).translate(_STAGE_PUNCT) == _STAGE_KEYS[index]


def start_button_text(frame, task, *, read=None):
    return _joined(frame, task, START_BUTTON, read)


def tabs(frame, task, find, *, read=None):
    """统一识别日常/峰值页签与末关模板（含 4K/2K 文字兜底）。"""
    daily_lit = frame[101:142, 113:234, :3].mean() > 165
    peak_lit = frame[105:138, 368:468, :3].mean() > 165
    # 4K、2K 缩小后笔画比识别图细，整块差一点不到 0.90。白底标签上完整读出「日常营业」同样算选中。
    daily = daily_lit and (find('active', 64, 74, 296, 169) or daily_tab_text(frame, task, read=read))
    peak = find('peak_tab', 311, 79, 518, 164, .87)
    peak_title = find('peak_title', 1232, 185, 1532, 305)
    theory = find('stage', 526, 192, 841, 314)
    return daily_lit, peak_lit, bool(daily), bool(peak), bool(peak_title), bool(theory)


def peak_to_daily(frame, task, find, peak_lit, *, read=None):
    # 720p 窗口里变暗的「日常营业」整块只有 0.88，字照样读得出；点标签正中。
    tab = find('daily_tab', 95, 84, 274, 159) or (daily_tab_text(frame, task, read=read) and (178, 123))
    if tab and peak_lit and frame[101:142, 113:234, :3].mean() < 70:
        return tab
    return None


def start_action(frame, task, find, level, *, read=None):
    start = find('start', 1523, 881, 1810, 980, .85)
    words = '开始制作' if start else start_button_text(frame, task, read=read)    # 鼠标停在按钮上时整块会变样，字照样读得出
    if (level is not None and words == '开始制作'
            and (frame[912:952, 1613:1725, :3].min(axis=2) > 175).sum() >= 125):
        return {'page': 'list', 'click': start or (1667, 932),
                'label': STAGES[level] + ' · 开始制作', 'level': level}, words
    return None, words


def levels(frame, *, require_selected=True):
    """读连续亮卡和明确星数；仅需要时才要求左栏选中亮边。"""
    if frame is None or frame.shape[:2] != (1080, 1920):
        return None
    stars, selected = [], []
    for i in range(len(STAGES)):
        y = round(270 + 106.67*i)
        if frame[y-38:y+6, 280:337, :3].mean() < 155:
            break
        counts = [(frame[y-12:y+12, x-13:x+13, 1] < 100).sum() for x in (97, 132, 168)]
        if any(60 <= n <= 120 or n > 450 for n in counts):
            return None
        stars.append(sum(int(n > 90) for n in counts))
        if (frame[y-42:y-2, 50:58, 1] > 230).sum() >= 40:
            selected.append(i)
    if len(selected) == 1 or not require_selected:
        return stars, selected[0] if len(selected) == 1 else None


def business(frame, task, find, mode, cleared=None, *, read=None):
    if frame is None or frame.shape[:2] != (1080, 1920):
        return {'page': 'unknown'}
    _, peak_lit, daily, peak, title, theory = tabs(frame, task, find, read=read)
    if peak and title and not (daily or theory):
        tab = peak_to_daily(frame, task, find, peak_lit, read=read)
        if tab:
            if mode != PEAK:
                return {'page': 'stage', 'click': tab, 'label': '切换至日常营业'}
            # “2”仅校验开局版式，不能用作领奖价格，领奖始终重读消耗。
            if (frame[921:957, 1490:1550, :3].mean() > 165
                    and _joined(frame, task, (1720, 284, 1845, 340), read) == '2'
                    and _joined(frame, task, (1550, 895, 1750, 982), read) == '开始制作'):
                return {'page': 'list', 'click': (1645, 940), 'label': '峰值营业 · 开始制作'}
    if not daily or peak or title:
        return {'page': 'unknown'}
    if mode == PEAK:
        if (frame[105:138, 368:468, :3].mean() < 70
                and _joined(frame, task, (302, 86, 523, 158), read) == '峰值营业'):
            return {'page': 'peak_tab', 'click': (422, 124), 'label': '切换至峰值营业'}
        return {'page': 'transition'}
    target = LAST
    stage, stage_read = (LAST, True) if theory else (None, False)

    def current_stage():
        nonlocal stage, stage_read
        if not stage_read:
            stage = read_stage(frame, task, read=read)
            stage_read = True
        return stage

    listing = levels(frame)
    if mode != DAILY or current_stage() != LAST or (listing and listing[1] != LAST):
        if not listing:
            return {'page': 'unknown'}
        stars, current = listing
        if mode == NEW:
            if cleared is not None and (len(stars) <= cleared or not stars[cleared]):
                return {'page': 'transition'}
            if 0 not in stars:
                return {'page': 'stuck', 'label': '未发现已解锁且未通关的关卡，停止营业'}
            target = stars.index(0)
            if cleared is not None and target <= cleared:
                return {'page': 'transition'}
        if target >= len(stars):
            return {'page': 'stuck', 'label': '未确认「理论与实践」已解锁'}
        y = stage_row_y(target)
        if not stage_row_matches(frame, task, target, read=read):
            return {'page': 'transition'}
        if current != target:
            return {'page': 'select', 'click': (230, y), 'label': '选择' + STAGES[target]}
        if target == LAST:
            if current_stage() != LAST:
                return {'page': 'transition'}
        elif theory or current_stage() != target:
            return {'page': 'transition'}
    action, _ = start_action(frame, task, find, target, read=read)
    return action or {'page': 'unknown'}


def end_step(frame, task, phase):
    """按发送 Esc 前的页面区分暂停、结束关卡和退出工坊。绝不点击重置、放弃、补充或通用确认。"""
    if phase == 'pause':
        if _joined(frame, task, (102, 948, 280, 1022)) == '退出经营':
            return {'page': 'leave', 'click': (191, 985), 'label': '退出经营'}
    elif phase == 'workshop':
        # 同名的「结束经营」关卡弹窗是取消/确认，不能在此复用。
        if ('结束经营' in _joined(frame, task, (810, 368, 1110, 458))
                and _joined(frame, task, (700, 482, 1220, 582)).rstrip('?？') == '是否退出咖啡工坊'
                and _joined(frame, task, (697, 604, 879, 676)) == '返回'
                and _joined(frame, task, (1040, 604, 1222, 676)) == '退出'):
            return {'page': 'workshop_exit', 'click': (1131, 640), 'label': '退出咖啡工坊'}
    elif phase == 'leave':
        joined = _joined(frame, task, (550, 300, 1370, 595))
        # 实机截图的标题区还带有一行装饰花纹，OCR 会把它当成首个杂字；不能要求标题恰好是第 0 项。
        if ('结束经营' in joined and '是否结束当前的日常营业关卡' in joined
                and not any(t in joined for t in ('放弃', '消耗', '购买', '补充', '重置', '失去'))
                and _joined(frame, task, (697, 604, 879, 676)) == '取消'
                and _joined(frame, task, (1040, 604, 1222, 676)) in ('确认', '确定')):
            return {'page': 'end', 'click': (1131, 640), 'label': '确认结束经营'}
    return {'page': 'transition'}
