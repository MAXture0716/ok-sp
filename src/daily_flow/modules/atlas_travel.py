"""从当前大地图找目标。每次拖动后重新定位，静态坐标不构成点击授权。"""
import csv
from datetime import datetime
from io import StringIO
from math import dist
from time import monotonic

from src.daily_flow.modules import atlas_drag, atlas_icons as icons, atlas_points as db, gather_route, gather_travel
from src.daily_flow.modules import map_travel, street_ui
from src.daily_flow.modules.atlas_match import AtlasMatcher
from src.daily_flow.modules.exploration import pack

CENTER = (960, 540)
REPORT = '传送点扫描.csv'


def project(transform, target):
    s, x, y = transform
    return s*target['u']+x, s*target['v']+y


def visible(point):
    return 215 <= point[0] <= 1650 and 210 <= point[1] <= 865


def compatible(first, second):
    if first is None or second is None:
        return False
    s, x, y = first
    ratio = second[0]/s
    return all(dist((u, v), ((u-x)*ratio+second[1], (v-y)*ratio+second[2])) <= 4
               for u, v in ((180, 160), (1710, 920)))


def status(frame, other, transform, item):
    pred = project(transform, item)
    radius = 15 if item['kind'] == 'pin' else 39
    first, at = icons.recognize(db.ROOT, frame, item, pred, radius)
    if not at:
        return icons.UNKNOWN, None
    again, confirm = icons.recognize(db.ROOT, other, item, pred, radius)
    if first == again and confirm and dist(at, confirm) <= 3:
        return first, confirm
    return icons.UNKNOWN, None


def report(items, seen, filename=REPORT):
    stream = StringIO(newline='')
    writer = csv.writer(stream)
    writer.writerow(['目标编号', '区域', '分类', '目标', '最近地标参考', '本轮观察', '底图横坐标', '底图纵坐标', '检测时间'])
    for r in items:
        state, when = seen.get(r['id'], ('未检查', ''))
        writer.writerow([r['code'], r['area'], db.KINDS[r['kind']], r['name'], r['landmark'],
                         state, round(r['u'], 2), round(r['v'], 2), when])
    gather_route._save(gather_route.ROOT / filename, stream.getvalue().encode('utf-8-sig'))


class Atlas:
    def __init__(self, task, native, lease, note, matcher):
        self.task, self.native, self.lease, self.note = task, native, lease, note
        self.matcher = matcher
        self.page = gather_travel._Map(task, native, lease)
        self.end = monotonic()+420

    def view(self):
        """要求两次独立投影，包括屏幕两端都一致，避免地图还在滑动时点下。"""
        previous = last = None
        for _ in range(7):
            if monotonic() >= self.end:
                raise RuntimeError('全图定位超时，已停止')
            frame = self.page.frame()
            result = self.matcher.locate(frame) if self.page.ready(frame) else None
            if compatible(previous, result):
                return result, last, frame
            previous, last = result, frame
            self.task.sleep(.14)
        raise RuntimeError('大地图定位失败。请打开城市大地图，收起详情，露出探索度和街道，稍微缩小后重试')

    def seek(self, item, view):
        previous = None
        for step in range(20):
            transform, _, _ = view
            point = project(transform, item)
            if visible(point):
                return view
            if previous is not None and dist(point, CENTER) >= dist(previous, CENTER)-12:
                raise RuntimeError('拖图后未接近目标，请检查地图边界或缩小地图')
            previous = point

            def guard():
                live = self.page.frame()
                if not self.page.ready(live) or not compatible(transform, self.matcher.locate(live)):
                    raise RuntimeError('拖动前地图发生变化，已停止')
            self.task.info_set('全图定位', f'{item["title"]} · 拖图 {step+1}')
            atlas_drag.drag(self.task, self.native, self.lease, (960-point[0], 540-point[1]), guard)
            view = self.view()
        raise RuntimeError('未能将传送点移入视野，停止拖图')

    def scan(self, items):
        seen = {}
        view = self.view()
        while len(seen) < len(items):
            pending = [r for r in items if r['id'] not in seen]
            nearest = min(pending, key=lambda r: dist(CENTER, project(view[0], r)))
            view = self.seek(nearest, view)
            transform, first, second = view
            for item in pending:
                if visible(project(transform, item)):
                    self.page.guard()
                    state, _ = status(first, second, transform, item)
                    seen[item['id']] = (state, datetime.now().strftime('%Y-%m-%d %H:%M:%S'))
            report(items, seen)
            self.task.info_set('已扫描', f'{len(seen)} / {len(items)}')
        opened = sum(entry[0] == icons.OPEN for entry in seen.values())
        other = sum(entry[0] == icons.OTHER for entry in seen.values())
        self.note(f'已检查 {len(seen)} 处，开启图钉 {opened} 个，其他可见入口 {other} 个。详见 {REPORT}')
        return seen

    def audit(self, items):
        """依次核对详情，不点快速移动。详情关闭后重新投影，不沿用旧视野。"""
        filename = '快速移动核验.csv'
        self.end = monotonic()+1200
        verified = 0
        seen = {}
        view = self.view()
        while len(seen) < len(items):
            pending = [r for r in items if r['id'] not in seen]
            item = min(pending, key=lambda r: dist(CENTER, project(view[0], r)))
            view = self.seek(item, view)
            state, point, check = self.icon(item, view)
            opened = False
            if point and state in (icons.OPEN, icons.OTHER):
                self.page.select(point, check)
                self.task.sleep(.55)
                state, evidence = self.inspect_detail(item)
                opened = evidence is not None
                verified += int(state == '可直接快速移动')
            seen[item['id']] = (state, datetime.now().strftime('%Y-%m-%d %H:%M:%S'))
            report(items, seen, filename)
            self.task.info_set('逐点核验', f'{len(seen)}/{len(items)} · 已确认 {verified} 个')
            if opened:
                self.close_detail(evidence)
                view = self.view()
            elif point and state != icons.CLOSED:
                view = self.view()
        self.note(f'共核对 {len(seen)} 项，{verified} 项显示快速移动。结果在 {filename}')
        return seen

    def close_detail(self, evidence):
        def guard():
            fresh = self.page.frame()
            if not map_travel.panel_open(fresh) or map_travel.confirm_button(fresh) or not map_travel.same_title(
                    evidence, map_travel.title_mark(fresh)):
                raise RuntimeError('地图详情已变化，停止核验')
            self.page.guard()
        self.native.send_reward_esc(guard)
        self.task.sleep(.55)

    def try_direct(self, item):
        """自动选择时，只有已知的不可用状态才允许换下一个。任何点击后异常都上抛。"""
        if not icons.has_template(db.ROOT, item):
            return icons.NO_TEMPLATE
        state, point, check = self.icon(item, self.seek(item, self.view()))
        if state not in (icons.OPEN, icons.OTHER) or not point:
            return state
        self.page.select(point, check)
        self.task.sleep(.55)
        result, evidence = self.inspect_detail(item)
        if result != '可直接快速移动':
            if evidence is not None:
                self.close_detail(evidence)
            self.view()
            return result
        live = self.page.frame()
        detail = gather_travel._detail(live, self.task)
        if (not detail or not self.matches(item, detail[0])
                or not map_travel.same_title(evidence, map_travel.title_mark(live))):
            raise RuntimeError('传送前地点或按钮发生变化，已停止')
        gather_travel.depart(self.page, self.task, self.native, *detail, self.note)
        return None

    def inspect_detail(self, item):
        previous = photo = None
        for _ in range(12):
            frame = self.page.frame()
            if map_travel.confirm_button(frame):
                raise RuntimeError('出现间接传送提示，停止核验，不点击确认')
            if map_travel.panel_open(frame):
                title = ''.join(w for w, _ in gather_travel.read(frame, self.task, street_ui.SPOT_AREA))
                button = map_travel.panel_button(frame)
                current = (title, button)
                shape = map_travel.title_mark(frame)
                if title and previous == current and map_travel.same_title(photo, shape):
                    if not self.matches(item, title):
                        return '详情名称不符', shape
                    if button and button[0] == map_travel.TRAVEL:
                        return '可直接快速移动', shape
                    if button and button[0] == map_travel.GOTO:
                        return '只显示前往', shape
                previous, photo = current, shape
            else:
                previous = photo = None
            self.task.sleep(.2)
        return '详情未确认', photo

    @staticmethod
    def matches(item, title):
        clean = ''.join(title.split())
        if not item['name'] or item['name'] not in clean:
            return False
        areas = {r['area'] for r in db.load_points() if r['area'] in clean}
        return item['kind'] != 'pin' or not areas or item['area'] in areas

    def icon(self, item, view):
        transform, first, second = view
        state, point = status(first, second, transform, item)


        def check(frame):
            current = self.matcher.locate(frame)
            if not compatible(transform, current):
                return False
            # 悬停时可能高亮，仍须在同一坐标确认同一图标。
            value, at = icons.recognize(db.ROOT, frame, item, point, 6)
            return value == state and at is not None and dist(at, point) <= 4

        return state, point, check

    def travel(self, item):
        if not icons.has_template(db.ROOT, item):
            raise RuntimeError(icons.NO_TEMPLATE)
        state, point, check = self.icon(item, self.seek(item, self.view()))
        if state == icons.CLOSED:
            raise RuntimeError('此思维图钉显示为未开启，未点击')
        if state not in (icons.OPEN, icons.OTHER) or not point:
            raise RuntimeError('已找到所在街区，无法确认目标图标。请检查地图筛选、解锁状态和缩放')
        self.note(f'已定位 {item["title"]}，核对详情')
        title, button = self.page.open(point, check)
        if not self.matches(item, title):
            raise RuntimeError(f'名称不匹配，目标「{item["name"]}」，实际「{title}」，未传送')
        gather_travel.depart(self.page, self.task, self.native, title, button, self.note)
        self.note('已点击快速移动，并检测到返回大世界。目标为 '+item['title'])


def run(task, native, lease, note, title=None, *, audit=False):
    choices = db.selectable()
    if title is not None and title not in choices:
        raise RuntimeError('请先在「全图目的地」中选择具体入口')
    note('正在加载城市底图，请保持大地图打开、收起右侧详情，松开鼠标')
    matcher = AtlasMatcher(pack.load_ground(pack.load_pack(db.ROOT)))
    atlas = Atlas(task, native, lease, note, matcher)
    if audit:
        return atlas.audit(list(choices.values()))
    if title is None:
        return atlas.scan(list(choices.values()))
    return atlas.travel(choices[title])
