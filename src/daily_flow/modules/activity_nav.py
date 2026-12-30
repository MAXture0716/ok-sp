"""从大世界、主菜单或活动现场开始。每次只接受当前帧确认的下一步。"""
from collections.abc import Mapping
from src.daily_flow.loading import Loading, loading_percent
from src.daily_flow.reconnect import monotonic, recoveries

from src.daily_flow.activity_catalog import ACTIVITIES
from src.daily_flow.modules.pc_ui import HOME, MENU, activity_hud


class _Routes(Mapping):
    """保留 ROUTES[mode] 及回放工具的映射接口，取值时才加载对应的导航。"""

    def __getitem__(self, mode):
        return ACTIVITIES[mode].load_navigation()

    def __iter__(self):
        return iter(ACTIVITIES)

    def __len__(self):
        return len(ACTIVITIES)


ROUTES = _Routes()
# 菜单中间的骑术标签仍用于核对相邻列。它没有导航、点击图案或领奖入口。
_LABEL_BOXES = {mode: activity.card for mode, activity in ACTIVITIES.items()}
_LABEL_BOXES['riding'] = (380, 723, 598, 850)
CARDS = dict(sorted(_LABEL_BOXES.items(), key=lambda item: item[1][0]))
CARD_ART = {mode: activity.art for mode, activity in ACTIVITIES.items()}
AREAS = {'city': (370, 544, 534, 646), 'hub': (850, 324, 1066, 491)}
LABELS = {'menu': '打开主菜单', 'city': '城中动向', 'hub': '万能事务',
          **{mode: activity.label for mode, activity in ACTIVITIES.items()},
          'travel': '快速移动', 'approach': '靠近活动',
          'align': '对正咖啡柜台', 'interact': '进入红藤秘弈'}


def observe(mode, frame, task, hit, local_only=False):
    # F 交互/近距离标志优先。传送后再看到大世界时，绝不重开菜单。
    local = ROUTES[mode].step(frame, task, hit)
    if local or local_only:
        return local
    if activity_hud(frame, task, hit, .80) or hit('menu_anchor', 250, 255, 475, 355, .80):
        page = task.main_page(frame)
        if page == HOME:
            return 'menu', 'esc'
        if page == MENU:
            city = hit('activity_city', *AREAS['city'], .80)
            if city:
                return 'city', city
        return None
    hub = hit('activity_hub', *AREAS['hub'], .75) or hit('activity_hover', *AREAS['hub'], .78)
    if hub and hit('activity_income', 425, 491, 617, 687, .83) and hit(
            'activity_insights', 1256, 491, 1510, 687, .83):
        return 'hub', hub
    label = hit('activity_'+mode, *CARDS[mode], threshold=.72)
    if not label or not any(hit('activity_'+name, *box, threshold=.72) for name, box in CARDS.items() if name != mode):
        return None
    art = hit('activity_'+mode+'_art', *CARD_ART[mode], threshold=.85)
    if not art or abs(art[0]-label[0]) > 38 or not 215 <= label[1]-art[1] <= 280:
        return None
    # 点击后图案先变暗，标签和归一化匹配分数仍可能很高。
    x, y = art
    if (frame[y-75:y+75, x-75:x+75, :3].min(axis=2) > 126).sum() >= 500:
        return mode, art
    return None


def _same_entry(observed, expected):
    # 同一文字模板在动画中可能轻微抖动。始终相对首帧比较，不能逐帧漂移。
    return (observed and observed[0] == expected[0]
            and max(abs(a-b) for a, b in zip(observed[1], expected[1])) <= 3)


def _click_point(key, target, sync):
    # 城中动向的标签偏右下，首击和重试都点同一按钮中部。
    if sync and key == 'city':
        return target[0] - 57, target[1] - 26
    return target


def navigate(mode, first, task, native, journal, guard, read_frame, matcher):
    if not first or first[0] == 'ready':
        return
    activity = ACTIVITIES[mode]
    route = ROUTES[mode]
    if first[0] in ('menu', 'city', 'hub', mode):
        needed = (*route.NEEDS, 'activity_'+mode, 'activity_'+mode+'_art',
                  'activity_hub', 'activity_city', 'hud_h', *activity.extra_templates)
        if not all(task.executor.feature_set.feature_exists('sp_auto_'+k) for k in needed):
            return '活动导航模板不完整，请从活动现场启动'
    # 支持从链路中途接手。第一次操作之后不能跳过必要的页面确认。
    following = {'menu': ('city',), 'city': ('hub',), 'hub': (mode,),
                 mode: ('travel',), 'travel': ('approach', 'interact', 'ready'),
                 'approach': ('approach', 'interact', 'ready'), 'interact': ('ready',)}
    align = None
    if activity.align:
        # 咖啡工坊落地后可能未正对柜台：先按同一柜台的位置横移纠偏，对正后再前进。
        following.update(travel=following['travel']+('align',),
                         approach=following['approach']+('align',),
                         align=('align', 'approach', 'ready'))
        align = route.Aligner()
    last, previous, moved = None, first, 0
    window_pos = getattr(native, 'window_pos', False) is True
    sync = window_pos or getattr(native, 'sync_cursor', False) is True
    sync_coffee = mode == 'coffee' and sync
    pending = None
    sample = None
    changed = False
    frames = 0
    loader = Loading(task, monotonic)
    start = monotonic()
    while True:
        # 入场动画还未结束时标签和图案也可能命中。先等动画，再用新帧复核。
        if sync_coffee and last == mode and pending is not None and frames == 0:
            # 首击后先等卡片按压动画结束，再开始连续复核。
            task.sleep(.70)
            guard()
        elif sync_coffee and previous and previous[0] in ('city', 'hub', 'travel'):
            task.sleep(.5)
            guard()
        elif previous and previous[0] == mode:
            task.sleep(.70)
            guard()
        elif loader.since is None:
            task.sleep(.07)
        before = recoveries()
        frame = read_frame()
        if before != recoveries():
            previous = pending = None
        if loader.wait(loading_percent(frame, task)):
            previous = pending = None
            continue
        if sample is not None:
            frames += 1
            changed = changed or (frame[::32, ::32] != sample).any()
        # 补点资格取消后仍识别原卡片供诊断。following 只允许前往快速移动。
        local_only = (last == mode and not sync_coffee) or last in ('travel', 'approach', 'align', 'interact')
        current = observe(mode, frame, task, matcher(frame), local_only=local_only and pending is None)
        if loader.now()-start >= (35 if last == 'travel' else 14):
            name = LABELS[last] if last else '活动入口'
            if sample is not None:
                page = LABELS.get(current[0], current[0]) if current else '未识别'
                task.info_set('后台导航复核', f'{name}后读取 {frames} 帧，采样像素{"有" if changed else "无"}变化，最后识别：{page}')
            if window_pos and mode == 'coffee' and last in ('approach', 'align'):
                save = getattr(task, 'screenshot', None)
                if callable(save) and frame is not None:
                    save(name='咖啡柜台未确认', frame=frame)
                task.info_set('咖啡柜台复核', f'前进 {moved} 次，横移 {align.count} 次，未确认交互提示')
            return f'{name}后未确认下一步，已停止导航'
        # 只有免费入口在每张新帧上始终保持原位才允许再点一次。一次未识别也取消资格。
        if pending is not None:
            if not _same_entry(current, pending):
                if last == mode and (not current or current[0] != 'travel'):
                    reason = f'{current[0]} {current[1]}' if current else '未识别'
                    task.info_set('后台导航取消补点', f'{LABELS[last]} {pending[1]} · 第 {frames} 帧：{reason}')
                pending = None
            elif frames >= 3 and monotonic() - start >= 2:
                key, (x, y) = current
                original = pending
                pending = None
                point = _click_point(key, (x, y), sync_coffee)
                l, t, r, b = {**AREAS, mode: CARD_ART[mode], **route.AREAS}[key]
                if not (l <= point[0] < r and t <= point[1] < b):
                    return '活动导航补点位置异常'

                def still_here():
                    guard()
                    journal.assert_clear()
                    if native.point is not None:
                        fresh = read_frame()
                        if before != recoveries() or not _same_entry(
                                observe(mode, fresh, task, matcher(fresh)), original):
                            raise RuntimeError(f'{LABELS[key]}入口已变化，取消补点')
                        guard()

                native.click_client('activity_'+key, point, still_here)
                method = 'WindowPos' if window_pos else '同步光标'
                task.info_set('后台导航补点', f'{LABELS[key]} · 连续 {frames} 帧未切页 · {method}一次')
                continue
        if not current or (last and current[0] not in following[last]):
            previous = None
            continue
        key, target = current
        if key == 'ready':
            return
        # 动画时位置可能微移。只在连续两帧一致后派发一次，移动每段都需新证据。
        # 咖啡纠偏容许同一柜台 1–几像素的识别抖动；判断进展用最新一帧的位置。
        if not (current == previous or align and route.steady(previous, current)):
            previous = current
            continue
        problem = align and align.check(key, target, monotonic())
        if problem:
            return problem
        journal.assert_clear()
        guard()
        if key == 'menu' and target == 'esc':
            native.send_reward_esc(guard)
        elif key == 'approach' and target == 'w':
            if moved >= activity.forward_limit:
                return '未找到活动交互提示，已停止前进'
            native.activity_keys(('w',), .12, lambda: guard(holding=True))
            moved += 1
        elif key == 'align' and align and target[0] in ('a', 'd'):
            # 驱动只接受 0.12 秒单键 A/D。
            native.activity_keys((target[0],), .12, lambda: guard(holding=True))
            align.moved(target, monotonic())
        elif key == 'interact' and target == 'f':
            native.activity_keys(('f',), .06, lambda: guard(holding=True))
        else:
            l, t, r, b = {**AREAS, mode: CARD_ART[mode], **route.AREAS}[key]
            target = _click_point(key, target, sync)
            if not (l <= target[0] < r and t <= target[1] < b):
                return '活动导航按钮位置异常'
            if sync and key in ('city', 'hub', mode, 'travel'):
                def still_entry():
                    guard()
                    if native.point is not None:
                        fresh = read_frame()
                        if not _same_entry(observe(mode, fresh, task, matcher(fresh)), current):
                            raise RuntimeError(f'{LABELS[key]}入口已变化，未点击')
                        guard()
                native.click_client('activity_'+key, target, still_entry)
            else:
                native.click_client('activity_'+key, target, guard)
            if sync_coffee and key in ('city', 'hub', mode, 'travel'):
                pending = current
        if getattr(native, 'is_background', False) is True:
            sample, changed, frames = frame[::32, ::32].copy(), False, 0
        if last != key:
            task.info_set('活动导航', LABELS[key])
        last, previous, start = key, None, monotonic()
        loader.reset()
