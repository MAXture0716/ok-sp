"""咖啡工坊日常营业，国服 PC 1920×1080。只返回当前帧建议，不直接发键或领奖。"""
import cv2
import numpy as np
from time import monotonic

from src.daily_flow.modules.coffee_business import LAST, STAGES, levels
from src.daily_flow.modules.coffee_reward import result_view
from src.daily_flow.modules.coffee_order import (
    BEANS as _BEANS, CUPS as _CUPS, BASE_ADDINS as _BASE_ADDINS, SYRUPS as _SYRUPS, recover_addin,
)
from src.daily_flow.ocr import read_region_words

_EXTRAS = (*_BASE_ADDINS, *_SYRUPS)
# 配料面板第一排是按钮布局，不表示只能选一个。冰块可与牛奶同时出现。
_LIQUIDS = ('milk', 'water')
_MARKS = {'fruit': (0, 0), 'wine': (1, 0), 'wood': (2, 0),
          'small': (0, 1), 'medium': (1, 1), 'large': (2, 1),
          'milk': (0, 0), 'water': (2, 0), 'vanilla': (0, 1),
          'nut': (1, 1), 'sugar': (2, 1), 'cream': (0, 2), 'ice': None}
_NAMES = dict(zip(_MARKS, ('果香型', '酒香型', '木香型', '小杯', '中杯', '大杯',
                          '牛奶', '热水', '香草糖浆', '榛果糖浆', '焦糖糖浆', '雪顶', '冰块')))
_PAGES = ('beans', 'cups', 'extras', 'syrup', 'next', 'heat', 'powder', 'foam',
          'daily', 'active', 'stage', 'start', 'complete', 'stars', 'paid', 'skip', 'again', 'exit', 'claim')
_ENTRY = ('daily_tab', 'peak_tab', 'peak_title', 'enter_hint', 'enter_key')


def templates(*, required_only=False):
    keys = (*_MARKS, *_PAGES) if required_only else (*_MARKS, *_PAGES, *_ENTRY)
    return ['sp_auto_coffee_' + key for key in keys]


def _stage(frame, task):
    if not callable(getattr(task, 'ocr', None)):
        return None
    names = read_region_words(frame, task, 526, 192, 1100, 286)
    stages = [STAGES.index(name) for name in names if name in STAGES]
    return stages[0] if len(stages) == 1 else None


def _daily_tab_text(frame, task):
    return (callable(getattr(task, 'ocr', None))
            and read_region_words(frame, task, 64, 90, 296, 156) == ('日常营业',))


def _business(frame, find, task, *, expected=None):
    # 两个营业页共享标题和底部操作区。峰值营业只允许切到日常页。
    lit = frame[101:142, 113:234, :3].mean() > 165
    # 4K、2K 缩小后笔画比识别图细，整块差一点不到 0.90。白底标签上完整读出「日常营业」同样算选中。
    daily = lit and (find('active', 64, 74, 296, 169) or _daily_tab_text(frame, task))
    peak = find('peak_tab', 311, 79, 518, 164, .87)
    theory = find('stage', 526, 192, 841, 314)
    peak_title = find('peak_title', 1232, 185, 1532, 305)
    if daily and not (peak or peak_title):
        current = LAST if theory else _stage(frame, task)
        if expected is not None and current != expected:
            # 下一关只能是列表中确实亮起、名称相符的紧邻关卡。
            listing = levels(frame, require_selected=False)
            y = round(248 + expected*106.67)
            if (listing and expected < len(listing[0])
                    and read_region_words(frame, task, 73, y-42, 365, y+9) == (STAGES[expected],)):
                return {'page': 'select', 'click': (230, y), 'label': '选择' + STAGES[expected]}
            return {'page': 'transition'}
        start = find('start', 1523, 881, 1810, 980, .85)
        if (current is not None and start
                and (frame[912:952, 1613:1725, :3].min(axis=2) > 175).sum() >= 125):
            return {'page': 'list', 'click': start, 'label': STAGES[current] + ' · 开始制作',
                    'level': current}
    if peak and peak_title and not (daily or theory) and expected is None:
        tab = find('daily_tab', 95, 84, 274, 159)
        if (tab and frame[105:138, 368:468, :3].mean() > 165
                and frame[101:142, 113:234, :3].mean() < 70):
            return {'page': 'stage', 'click': tab, 'label': '切换至日常营业'}
    return {'page': 'unknown'}


def campaign_enabled(task):
    config = getattr(task, 'config', {})
    return (config.get('通关后进入下一关') is True and not config.get('领取次数', 0)
            and config.get('当前关为末关') is not True)


def _skip_result(frame, task, find):
    # 三按钮版紧框避开按钮右端菱形装饰(x≈764)，防止悬停高亮后被 OCR 误读成杂字；
    # 两按钮版紧框覆盖左键「退出」文字，绝不触及中间「重新挑战」或右侧「领取奖励」。
    if not callable(getattr(task, 'ocr', None)):
        return None
    skip = find('skip', 520, 945, 752, 1040, .85)
    if skip:
        words = read_region_words(frame, task, 490, 956, 745, 1022)
        if words == ('跳过并退出',):
            return skip
        return None
    exit_pt = find('exit', 616, 945, 795, 1040, .85)
    if exit_pt:
        words = (read_region_words(frame, task, 610, 956, 795, 1022)
                 or read_region_words(frame, task, 490, 956, 795, 1022))
        if words == ('退出',):
            return exit_pt
    return None


def _order(frame, find, *, features=None, report=None):
    # 在首行整条搜索各图标。杯型、配料和雪顶都可以省略；
    # 图标位置只用于排除重叠和检查漏认，不决定它是什么。
    groups = (_BEANS, _CUPS, _LIQUIDS, ('ice',), _SYRUPS, ('cream',))
    items, positions = [], []
    for group in groups:
        found = []
        for key in group:
            threshold = .92 if key in ('milk', 'ice') else .95 if key in _EXTRAS else .85
            point = find(key, 155, 208, 553, 340, threshold)
            if point:
                found.append((key, point[0]))
        if len(found) > 1 or (group is _BEANS and not found):
            if report:
                report('同类图标冲突：' + '、'.join(_NAMES[k] for k, _ in found) if found else '未匹配咖啡豆')
            return None
        if found:
            key, x = found[0]
            if any(abs(x - used) < 46 for used in positions):
                return None
            items.append(key)
            positions.append(x)
    # 对未被任何匹配解释的图标区做空白检查。未知配料不能当成没选配料。
    missing = [x for x in (204, 304, 404, 504)
               if not any(abs(at - x) <= 39 for at in positions)
               and frame[244:306, x-31:x+31, :3].std() > 15]
    if not missing:
        return tuple(items)
    if len(missing) != 1 or missing[0] == 204:
        return None
    x = missing[0]
    if any(abs(at - x) < 46 for at in positions):
        return None
    key, detail = recover_addin(frame, features, x)
    if key == 'water':
        # 热水与牛奶同组。补认时保持与常规识别相同的顺序。
        if any(k in _LIQUIDS for k in items) or any(
                (at < x) != (k in _BEANS or k in _CUPS) for k, at in zip(items, positions)):
            key, detail = None, '热水与已有配料或订单顺序冲突'
    elif any(k in _SYRUPS for k in items):
        key, detail = None, '已确认糖浆，剩余图标未确认'
    if report:
        report(f"第{(x-204)//100+1}格 · {detail}" + (f" · {_NAMES[key]}" if key in _EXTRAS else ""))
    if key is None:
        return None
    # 与常规匹配返回相同顺序，避免点击前复核因识别路径切换而中止。
    following = ('ice', *_SYRUPS, 'cream') if key == 'water' else ('cream',)
    items.insert(next((i for i, k in enumerate(items) if k in following), len(items)), key)
    return tuple(items)


def _selections(frame, slots):
    selected = set()
    for c, r in slots:
        x, y = 1549+145*c, 225+226*r
        # 圆形选中环、方形勾选框都比空白框亮，动画中间态不操作。
        count = (frame[y-14:y+14, x-14:x+14, :3].min(axis=2) > 142).sum()
        if count >= 205:
            selected.add((c, r))
        elif count > 50:
            return None
    return selected


def _foam_offset(frame):
    # 金色目标带纵向位置随订单变化。箭头尖端靠近目标时会发光，用左侧菱形定位。
    rail = frame[280:792, 1282:1292, :3]
    band = cv2.inRange(rail, (74, 111, 136), (187, 232, 255))
    rows = np.flatnonzero((band > 0).sum(axis=1) >= 6)
    if len(rows) < 87 or not 98 <= rows[-1]-rows[0] <= 110:
        return None
    center = (rows[0]+rows[-1])//2 + 280
    arrow = cv2.inRange(frame[271:804, 1220:1250, :3], (129, 216, 241), (226, 255, 255))
    width = (arrow > 0).sum(axis=1)
    scores = width[15:-15] - .5*(width[:-30]+width[30:])
    if scores.max() < 16:
        return None
    return int(scores.argmax()+286-center)


def _heat_target(frame, label_y):
    # 空槽的灰色准线与“精确火候”同高。只在观察到的布粉控件内定位。
    if not 400 <= label_y <= 495:
        return None
    center = int(label_y)
    rows = frame[center-12:center+13, 1269:1286, :3].mean(axis=(1, 2))
    best = int(rows.argmax())
    if not 100 < rows[best] < 180 or (rows > 100).sum() > 5:
        return None
    return center-12+best


def _heat_top(strip):
    # 1920×1080 客户区的火候条，y=320..789。
    rows = strip.mean(axis=1)
    if rows[:25].mean() > 55:
        return None
    filled = (rows[:, 2] > 155) & (rows[:, 1] > 125) & (rows[:, 0] > 60)
    indices = np.flatnonzero(filled)
    if len(indices) < 5:
        return 790 if (rows[:, 2] < 70).mean() > .94 else None
    if indices[-1] < len(rows)-10 or int(indices[-1]-indices[0]+1) > len(indices)+8:
        return None
    return int(indices[0])+320


def heat_release(frame, target_y=449):
    """按住期间每个新帧调用。True 松开，False 继续，None 无可靠读数，外层须设硬超时。"""
    if frame is None or frame.shape[:2] != (1080, 1920) or not target_y or not 400 <= target_y <= 495:
        return None
    top = _heat_top(frame[320:790, 1269:1286, :3])
    if top == 790 and _heat_target(frame, target_y) is None:
        return None
    # 30 fps 样本中每帧约上升 12 px，预留一帧给截图和松键。
    return None if top is None else top <= target_y+14


class Player:
    def __init__(self):
        self.heated = False
        self.foam_armed = True
        self.order = None
        self.order_until = 0.
        self.order_note = ''
        self.machine = None
        self.entered = False
        self.campaign_level = self.next_level = None
        self.campaign_played = self.campaign_won = self.next_was_locked = False

    def after_click(self, state, task):
        if state['page'] == 'list' and 'level' in state:
            level = state['level']
            if self.next_level is not None or (level < LAST and campaign_enabled(task)):
                self.campaign_level, self.next_level = level, None
                self.campaign_played = False
                self.next_was_locked = state.get('next_locked', False)
        elif state['page'] == 'campaign_exit':
            self.next_level = self.campaign_level + 1
            self.campaign_played = False
            self.campaign_won = state['won']

    def step(self, frame, task, hit):
        previous_machine, self.machine = self.machine, None
        if frame is None or frame.shape[:2] != (1080, 1920):
            return {'page': 'unknown'}

        def find(key, x, y, r, b, threshold=.90):
            return hit('coffee_'+key, x, y, r, b, threshold=threshold)

        # 录像出现过白色系统错误框。窗口身份、前台和焦点仍由外层复核。
        if (frame[390:724:6, 540:1290:6, :3].min(axis=2) > 208).mean() > .79:
            return {'page': 'unknown'}

        if self.campaign_level is not None and not campaign_enabled(task):
            return {'page': 'stuck', 'label': '已关闭下一关或调整领奖设置，停止自动连关'}
        if find('complete', 839, 151, 1080, 244):
            self.order = None
            if self.campaign_level is not None:
                if not self.campaign_played or self.next_level is not None:
                    return {'page': 'transition'}   # 点击后旧结算可能还在，不重发
                won = bool(find('stars', 960, 216, 1138, 300, .83))
                if self.campaign_level == LAST:
                    result = result_view(frame, task, hit)
                    if result or _skip_result(frame, task, find):
                        status = '已到末关「理论与实践」结算，未领奖'
                        if not won:
                            status += '，成绩未确认'
                        return {'page': 'stuck', 'label': status}
                elif won or self.next_was_locked:
                    skip = _skip_result(frame, task, find)
                    if skip:
                        return {'page': 'campaign_exit', 'click': skip, 'label': '不领奖并返回列表', 'won': won}
                else:
                    return {'page': 'stuck', 'label': '未确认本关通关，不自动进入下一关'}
                return {'page': 'transition'}
            return result_view(frame, task, hit) or {'page': 'transition'}

        if find('daily', 41, 24, 284, 102):
            self.entered = True
            self.order = None
            if self.campaign_level is not None:
                if self.next_level is None:
                    return {'page': 'transition'}  # 开局已派发，等制作画面
                if not self.campaign_won:
                    listing = levels(frame, require_selected=False)
                    if not (listing and self.next_level < len(listing[0])
                            and listing[0][self.campaign_level] > 0):
                        return {'page': 'transition'}  # 等待此前未解锁的紧邻关真正解锁
            action = _business(frame, find, task, expected=self.next_level)
            level = action.get('level')
            if level is not None and level < LAST and campaign_enabled(task):
                listing = levels(frame, require_selected=False)
                action['next_locked'] = bool(listing and len(listing[0]) == level+1)
            return action

        beans = find('beans', 1426, 135, 1613, 200, .86)
        extras = find('extras', 1426, 135, 1613, 200, .86)
        if beans or extras:
            self.entered = True
            self.campaign_played |= bool(self.campaign_level is not None and self.next_level is None)
            if (beans and extras) or not find('cups' if beans else 'syrup', 1427, 355, 1544, 423, .86):
                return {'page': 'transition'}
            # 切页时已选标志会先消失，等卡片的白色底栏恢复，防止把动画当作未选。
            if frame[337:352, 1446:1471, :3].mean() < 182:
                return {'page': 'transition'}
            # 只缓存第一步已勾选完、可以按“下一步”的那杯，确保第二步不跟随队列上移。
            # 直接从配料页启动则每帧复读首单，由执行层以 cards 连续核对，不复用未确认配方。
            if beans:
                self.order = None
            if extras and self.order and monotonic() > self.order_until:
                return {'page': 'stuck', 'label': '当前订单已超时，停止配料'}

            def report(detail):
                if detail != self.order_note and callable(getattr(task, 'info_set', None)):
                    task.info_set('咖啡订单复核', detail)
                self.order_note = detail

            features = getattr(getattr(task, 'executor', None), 'feature_set', None)
            order = self.order or _order(frame, find, features=features, report=report)
            # 确认是瓶子但口味待定时，仅允许选择明确的豆和杯，不缓存、不翻页。
            if not order or ('?' in order and (not beans or not any(k in _CUPS for k in order))):
                return {'page': 'unknown'}
            self.heated = False
            self.foam_armed = True
            panel = 'beans' if beans else 'extras'
            wanted = tuple(key for key in order if (key in (*_BEANS, *_CUPS)) == bool(beans))
            slots = [(i, j) for j in (0, 1) for i in range(3)]
            if extras:
                slots.append((0, 2))
            targets = {key: _MARKS[key] for key in wanted}
            if 'ice' in targets:
                # 冰块是新增原料，只对配料面板上确实读到的「冰块」按钮派发。
                candidates = [c for c in range(3) if read_region_words(
                    frame, task, 1444 + 145*c, 329, 1564 + 145*c, 361) == ('冰块',)]
                if len(candidates) != 1:
                    report('未能唯一定位冰块按钮')
                    return {'page': 'unknown'}
                targets['ice'] = (candidates[0], 0)
            if len(set(targets.values())) != len(targets):
                report('不同配料匹配到同一按钮，等待复核')
                return {'page': 'unknown'}
            selected = _selections(frame, slots)
            if selected is None or selected - set(targets.values()):
                return {'page': 'unknown'}
            for key in wanted:
                c, r = targets[key]
                if (c, r) not in selected:
                    return {'page': panel, 'click': (1506+145*c, 277+226*r), 'label': _NAMES[key],
                            'cards': order}
            if '?' in order:
                return {'page': 'unknown'}
            if (find('next', 1590, 953, 1742, 1023, .80) and
                    (frame[974:1003, 1644:1721, :3].min(axis=2) > 155).sum() >= 90):
                if beans:
                    self.order, self.order_until = order, monotonic()+10
                return {'page': panel, 'click': (1648, 989), 'label': '下一步', 'cards': order}
            return {'page': 'transition'}

        heat = find('heat', 1305, 396, 1464, 497, .85)
        if heat and find('powder', 1640, 800, 1810, 955, .81):
            self.order = None
            self.campaign_played |= bool(self.campaign_level is not None and self.next_level is None)
            # 刚出现的按钮是暗的。空槽、亮按钮和精确火候同时成立才允许单次按住。
            empty = (frame[516:777, 1271:1287, 2] < 70).mean() > .97
            bright = frame[899:909, 1661:1671, 1].mean() > 210
            if empty and bright and not self.heated:
                self.heated = True
                return {'page': 'brew', 'keys': ('space',), 'seconds': .95, 'label': '火候控制',
                        'target_y': _heat_target(frame, heat[1])}
            return {'page': 'brew'}

        if find('foam', 1640, 800, 1810, 955, .81):
            self.order = None
            offset = _foam_offset(frame)
            if offset is not None:
                if abs(offset) > 40:
                    self.foam_armed = True
                elif abs(offset) <= 21 and self.foam_armed:
                    self.foam_armed = False
                    return {'page': 'foam', 'keys': ('space',), 'seconds': .07, 'label': '牛奶打发'}
            return {'page': 'foam'}
        # 到店后仅响应同一行的 F 键与咖啡工坊图标、文字，不对其他交互提示按键。
        if not self.entered:
            hint = find('enter_hint', 986, 526, 1170, 602)
            key = hint and find('enter_key', 903, 529, 982, 600)
            if (key and abs(key[1]-hint[1]) <= 5 and 128 <= hint[0]-key[0] <= 141
                    and (frame[544:587, 1012:1147, :3].min(axis=2) > 175).sum() >= 175):
                self.machine = key, hint
                if self.machine == previous_machine:
                    self.entered = True
                    return {'page': 'enter', 'keys': ('f',), 'seconds': .06, 'label': '进入咖啡工坊'}
                return {'page': 'transition'}
        return {'page': 'unknown'}
