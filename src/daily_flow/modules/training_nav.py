"""只从已确认的大世界、主菜单或漫游页前往历练。"""
from dataclasses import replace
from math import isfinite

from src.daily_flow.reconnect import monotonic, recoveries

from src.daily_flow.menu import TODO_LOCKED
from src.daily_flow.modules.pc_ui import read_pc
from src.daily_flow.modules.reward_types import HOME, MENU
from src.daily_flow.modules.training_catalog import match_label, norm_text
from src.daily_flow.modules.training_entry import TrainingSkip, authorized
from src.daily_flow.modules.training_vision import Scene

_TOP_BAR = (240, 190, 1680, 280)
_TRAINING_TAB = (547, 200, 775, 276)
_TRAINING_NAME = '历练'
_SIBLING_TABS = ('城中漫游', '假想实验', '作战范式', '希尔伯特旅馆')


def _tab_bright(frame, point):
    cx, cy = point
    patch = frame[max(190, cy - 15):min(280, cy + 15), max(240, cx - 65):min(1680, cx + 65), :3]
    return bool(patch.size and (patch.min(axis=2) > 135).mean() >= .35)


def _ocr_training_tab(frame, task):
    """模板分数偏低时，仅在待办事项顶栏定位唯一未选中的「历练」页签，并交叉核验同行页签与亮底。"""
    ocr = getattr(task, 'ocr', None)
    if not callable(ocr):
        return None
    # 目标「历练」页签必须为暗底（未选中）；同时顶栏至少存在一处亮底选中页签，过滤弹窗压暗与已选中态。
    if frame[225:255, 540:600, :3].mean() >= 55:
        return None
    roam_bright = frame[225:255, 251:295, :3].mean() > 135
    if (not roam_bright
            and (frame[225:255, 240:540, :3].min(axis=2) > 135).mean() < .25
            and (frame[225:255, 775:1680, :3].min(axis=2) > 135).mean() < .08):
        return None
    x0, y0, x1, y1 = _TOP_BAR
    boxes = ocr(frame=frame[y0:y1, x0:x1, :3], threshold=.80, log=False, screenshot=False)
    training, siblings = [], []
    for box in boxes or ():
        raw = getattr(box, 'name', None)
        if not isinstance(raw, str):
            continue
        text = norm_text(raw)
        if not text:
            continue
        vals = tuple(getattr(box, key, None) for key in ('x', 'y', 'width', 'height'))
        if not all(isinstance(v, (int, float)) and not isinstance(v, bool) and isfinite(v) for v in vals):
            continue
        bx, by, bw, bh = vals
        if bw <= 0 or bh <= 0:
            continue
        cx, cy = round(x0 + bx + bw / 2), round(y0 + by + bh / 2)
        if not (240 <= cx < 1680 and 200 <= cy < 276):
            continue
        if match_label(text, _TRAINING_NAME):
            training.append((cx, cy))
        elif any(match_label(text, name) for name in _SIBLING_TABS):
            siblings.append((cx, cy))
    if len(training) != 1 or not siblings:
        return None
    cx, cy = training[0]
    left, top, right, bottom = _TRAINING_TAB
    if not (left <= cx < right and top <= cy < bottom):
        return None
    if _tab_bright(frame, (cx, cy)):
        return None
    if not (roam_bright or any(_tab_bright(frame, point) for point in siblings)):
        return None
    return cx, cy


def _same_nav(before, after):
    # 顶栏 OCR 复核允许 4 像素内微动，避免 1px 抖动卡住切页；其他页面及非坐标字段仍要求完全一致。
    return before == after or bool(
        before and after and before.page == 'roam' and after.page == 'roam'
        and before.point and after.point
        and replace(before, point=after.point) == after
        and max(abs(a - b) for a, b in zip(before.point, after.point)) <= 4)


def navigation_scene(frame, task, features, hit, bright_key=None):
    shape = getattr(frame, 'shape', ())
    valid_frame = len(shape) == 3 and shape[:2] == (1080, 1920) and shape[2] >= 3
    if hit('roam', 290, 191, 497, 281, .90):
        point = hit('training_nav_tab', 547, 200, 775, 276, .90)
        if (valid_frame and point and hit('foot', 215, 732, 352, 880, .90)
                and frame[225:255, 251:295, :3].mean() > 135
                and frame[225:255, 540:600, :3].mean() < 55):
            return Scene('roam', point)
        point = _ocr_training_tab(frame, task) if valid_frame else None
        return Scene('roam', point) if point else Scene()
    if not (hit('menu_anchor',250,255,475,355,.84) or hit('hud_h',310,25,365,88,.84)
            or bright_key and bright_key()):
        point = _ocr_training_tab(frame, task) if valid_frame else None
        return Scene('roam', point) if point else Scene()
    current = read_pc(frame, task, features, 'roam')
    if current.page == HOME:
        return Scene('world')
    if current.page == MENU and current.payload == (TODO_LOCKED,):
        return Scene('menu')
    if current.page == MENU and current.target('roam_entry'):
        return Scene('menu', current.target('roam_entry').point)
    return Scene()


def prepare(task, native, lease, journal, sample, guard, *, after_combat=False):
    def check():
        guard()
        lease.assert_valid()
        journal.assert_clear()
        if not authorized(task):
            raise RuntimeError('从大世界或主菜单开始需先选择领取倍率并允许消耗精力领奖')

    def wait(allowed):
        deadline = monotonic()+8
        prior = None
        while monotonic() < deadline:
            guard()
            before = recoveries()
            view = sample()
            if before == recoveries() and _same_nav(prior, view) and view.page in allowed:
                if view.page == 'menu' and view.point is None:
                    raise TrainingSkip(TODO_LOCKED)
                return view
            prior = view
            task.sleep(.1)
        reason = '未确认历练入口或下一页'
        if prior and prior.detail:
            reason += f'（{prior.detail}）'
            task.info_set('历练导航', reason)
        raise TrainingSkip(reason)

    # 战后已经在奖励画面按过一次 Esc，只接受主菜单，不重开菜单或更改操作模式。
    view = wait({'menu'} if after_combat else {
        'world','menu','roam','prep','scroll','list','travel','gate_walk','open_prompt','difficulty','enter','battle'})
    from src.daily_flow import battle_mode
    if (not after_combat and view.page in ('world', 'menu') and not getattr(task, '_daily_simple_confirmed', False)
            and battle_mode.available()):
        check()
        battle_mode.ensure_simple(task, native, lease, journal)
        view = wait({'world','menu'})
    for page, destinations in [('world',{'menu'}),('menu',{'roam','prep','scroll','list'}),('roam',{'prep','scroll','list'})]:
        if view.page != page:
            continue
        check()
        fresh = sample()
        if not _same_nav(view, fresh):
            raise RuntimeError('页面已切换，未发送历练操作')
        if page == 'world':
            native.send_reward_esc(check)
        else:
            action = 'roam_entry' if page == 'menu' else 'training_tab'
            native.send_reward_point(action, fresh.point, check)
        task.info_set('历练导航', {'world':'打开主菜单','menu':'进入待办事项','roam':'切到历练'}[page])
        view = wait(destinations)
