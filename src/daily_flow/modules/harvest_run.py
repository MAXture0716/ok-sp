"""按材料选择离传送落点最近的一组，沿街走访；到访不等于拾取。"""
import csv
from contextlib import nullcontext
from io import StringIO
from math import dist, isfinite
from statistics import median
from time import monotonic, sleep

from src.daily_flow.frame_gate import FrameGate, read_frame
from src.daily_flow.journal import ActionJournal
from src.daily_flow.key_runtime import check_key_runtime
from src.daily_flow.modules import (atlas_points, atlas_travel, fight_icon, gather_route,
                                    harvest_cluster, harvest_locate, harvest_materials, harvest_nav,
                                    harvest_walk, street_vision, harvest_tour)
from src.daily_flow.modules.exploration import pack


def uv(item):
    return item['u'], item['v']


def separation(item, entry):
    # 两组坐标都来自世界表。楼顶和地面的投影可能重合，因此传送排序计入高度差。
    return dist(tuple(item[k] for k in 'xyz'), tuple(entry[k] for k in 'xyz'))/100.


def choose(points, ports, here):
    if here is None:
        if not ports:
            raise RuntimeError('没有可用的传送入口')
        target = min(points, key=lambda p: min(separation(p, entry) for entry, _ in ports))
    else:
        target = min(points, key=lambda p: dist(uv(p), here))
    return target, sorted(ports, key=lambda e: separation(target, e[0]))


def near_targets(material, points, ports, reach):
    near = [p for p in points if any(separation(p, r) <= reach for r, _ in ports)]
    return visible_materials(material, near)


def visible_materials(material, points):
    # 仅白砂按楼层过滤。缺少匹配的分类时沿用邻近材料高度估算。
    # 福荣区狼王的狩猎附近，实测未找到该株。保留同一入口及周围其他点。
    near = [p for p in points
            if not (material == '金枝槲寄生' and str(p.get('id')) == '1104002')]
    if material != '可回收白砂':
        return near
    refs = [p for name, group in harvest_materials.materials().items() if name != material for p in group]
    def elevated(p):
        label = harvest_nav.floor(p)
        if label and label != 'unknown':
            return label == 'roof'
        samples = sorted(refs, key=lambda other: dist(uv(other), uv(p)))[:5]
        return bool(samples) and p['z'] > median(other['z'] for other in samples)+800
    return [p for p in near if not elevated(p)]


class RecordingDone(RuntimeError):
    pass


class _MinimapRun:
    """把采集会话适配成 minimap_lock.prepare 需要的最小接口。"""
    def __init__(self, session):
        self.session = session
        self.task, self.native, self.lease = session.task, session.native, session.lease
        self.gate = FrameGate()

        # 设置页可发送输入，与巡逻点入口使用同一真实待核验保护。
        self.journal = ActionJournal()

    def leave(self):
        if not self.world(self.frame()):
            raise RuntimeError('请先回到大世界再启动自动采集')

    def guard(self):
        self.journal.assert_clear()
        self.session.check()

    def frame(self):
        self.guard()
        frame = read_frame(self.gate, self.task, self.native, self.guard)
        self.guard()
        return frame

    def world(self, frame):
        return self.session.world(frame)


class Run:
    def __init__(self, task, native, lease):
        if getattr(native, 'is_child_session', False) or getattr(native, 'is_background', False):
            raise RuntimeError('材料采集只支持前台游戏窗口')
        self.task, self.native, self.lease = task, native, lease
        self.note = task.note
        self.gate = FrameGate()
        self.frame = self.pose = self.atlas = None
        self.size = tuple(native.size)
        self.excluded = set()
        self.waiting_for_port = False
        self.map_frame = None
        self.map_view = self.clicked_port = None
        self.landing_reason = ''
        self.map_status = '请在游戏地图手动传送'
        self.last_port = None
        self.display = lambda *args: None
        self.goal = None
        self.plan = ()
        self.remaining = ()
        self.visits = []
        self.deadline = monotonic()+3600
        self.check()
        data = pack.load_pack(atlas_points.ROOT)
        self.grid, self.ground = data.grid, pack.load_ground(data)
        self.unit = self.grid.units_per_px/100.
        # 风道等入口的标记不在实际落地处，比较距离用落点。
        self.ports = [(r, self.grid.world_to_map(*atlas_points.landing_xy(r))) for r in atlas_points.selectable().values()]

    def wait_focus(self):
        # 只在被动等传送时允许切出，失焦期间不读画面、不录按键、不发输入。
        if not self.waiting_for_port or not hasattr(self.native,'_check_binding'):
            return
        import win32gui
        previous = self.map_status
        while win32gui.GetForegroundWindow()!=self.native.target:
            self.lease.assert_valid()
            check_key_runtime(self.task)
            self.native._check_binding()
            if monotonic() >= self.deadline:
                raise RuntimeError('等待游戏窗口超时')
            self.map_status = '已暂停 · 请回到游戏窗口'
            sleep(.08)
        self.map_status = previous

    def check(self):
        self.lease.assert_valid()
        check_key_runtime(self.task)
        self.wait_focus()
        self.native.check()
        if tuple(self.native.size) != self.size or monotonic() >= self.deadline:
            raise RuntimeError('窗口尺寸变化或运行满一小时，已停止')

    def navigation_available(self, material, radius, reach):
        """只读预检路网或实际 V5 候选；文件存在本身不代表可规划。"""
        from src.daily_flow.modules import harvest_v5
        self.check()
        available = harvest_nav.v4_available() or harvest_nav.v3_available()
        if not available and radius in (1, 2) and reach in (50, 100):
            try:
                pool = harvest_materials.breakthrough_materials().get(material, ())
                pending = near_targets(material, pool, self.ports, reach)
                available = bool(harvest_v5.plans(material, pending, self.ports, int(reach)))
            except (*harvest_nav.ERRORS, AttributeError, IndexError, OverflowError, RecursionError):
                available = False
        self.check()
        return available

    def prepare_minimap(self):
        """走路前确认游戏小地图设为「锁定玩家视角」；固定正北会让朝向和移动方向错位。"""
        from src.daily_flow import minimap_lock
        minimap_lock.prepare(_MinimapRun(self), change_mode=False, return_world=True)

    def world(self, frame):
        return (frame is not None and street_vision.read_ring(frame) is not None
                and not fight_icon.visible(frame) and self.task.in_world(frame, 'detective'))

    def sample(self, *, locate=True):
        def missing():
            if locate and self.goal is not None:
                self.display(None, self.goal, self.plan)
            return None

        self.record_frame = None
        self.map_seen = False
        self.travel_button = None
        # 持键时直接取短等待的新画面，避免框架暂停阻塞松键。
        self.check()
        executor = self.task.executor
        if not executor.can_capture():
            return missing()
        raw = executor.method.get_frame(busy_wait=.055)
        self.check()
        if raw is None:
            return missing()
        frame = self.gate.accept(raw, client_size=self.size)
        if not self.world(frame):
            if not locate:
                from src.daily_flow.modules import map_travel, street_ui
                confirm = map_travel.confirm_button(frame)
                panel = map_travel.panel_open(frame)
                button = confirm or (map_travel.panel_button(frame) if panel else None)
                if button and button[0] in (map_travel.TRAVEL, map_travel.CONFIRM):
                    self.travel_button = button[1]
                    self.button_frame = frame if button[0] == map_travel.TRAVEL else None
                self.map_seen = bool(panel or confirm or street_ui.ready(frame,self.task,None))
                if self.map_seen and not panel and not confirm:
                    self.map_view = monotonic(),frame
            return missing()
        self.record_frame = frame
        self.map_frame = (monotonic(),frame)
        if not locate:
            return missing()
        pose = self.locator.sample(frame)
        if pose is None:
            return missing()
        self.frame, self.pose = frame, pose
        if self.goal is not None:
            self.display(pose, self.goal, self.plan)
        return pose[0]*self.unit, -pose[1]*self.unit, pose[2]

    def show_plan(self, points, aim, escaping):
        def pixel(point):
            return point[0]/self.unit, -point[1]/self.unit
        segment = tuple(map(pixel, points))
        if self.remaining and not escaping:
            segment = (segment or (self.pose[:2], pixel(aim))) + self.remaining
        self.plan = segment, pixel(aim), escaping
        self.display(self.pose, self.goal, self.plan)

    def locate(self, near=None):
        self.pose = None
        self.locator = harvest_locate.Locator(self.ground, near)
        until = monotonic()+15
        while monotonic() < until:
            if self.sample() is not None:
                u, v, angle = self.pose
                x, y = self.grid.map_to_world(u, v)
                self.note(f'全局定位 X {x:.0f}，Y {y:.0f} · 朝向 {angle%360:.0f}° · 匹配 {self.locator.score:.2f}')
                return self.pose
            sleep(.08)
        raise RuntimeError('无法确认室外位置，未继续移动。'+self.locator.reason)

    def open_map(self):
        if self.atlas is None:
            matcher = atlas_travel.AtlasMatcher(self.ground)
            self.atlas = atlas_travel.Atlas(self.task, self.native, self.lease, self.note, matcher)
        self.atlas.end = monotonic()+300
        page = self.atlas.page

        def before():
            self.check()
            if not self.world(page.frame()):
                raise RuntimeError('已离开大世界，取消打开地图')

        until = monotonic()+10
        sent = False
        while monotonic() < until:
            frame = page.frame()
            if page.ready(frame):
                return
            if not sent and self.world(frame):
                self.native.open_harvest_map(before, self.check)
                sent = True
            self.task.sleep(.2)
        raise RuntimeError('未看到城市大地图。请确认 M 键或手动打开地图并收起详情')

    def jump(self, target, options, walking=None):
        self.display(None, None)
        self.goal = None
        self.open_map()
        for entrance, pos in options:
            self.check()
            metres = separation(target, entrance)
            self.note(f'寻找 {entrance["title"]} · 距采集点约 {metres:.0f} 米')
            reason = self.atlas.try_direct(entrance)
            if reason is not None:
                self.excluded.add(entrance['id'])
                self.note(f'{entrance["title"]} {reason}，换下一个入口')
                continue
            self.last_port = entrance["code"]
            self.locate(pos)
            return entrance['title']
        return None

    def record(self, item, via, reached):
        self.visits.append((item['name'], item['id'], item['region'], item['x'], item['y'], item['z'], via,
                            '已靠近' if reached else '受阻跳过'))
        data = StringIO(newline='')
        table = csv.writer(data)
        table.writerow(['材料','点位编号','分区','目标X','目标Y','目标Z','到达方式','到访结果（不代表入账）'])
        table.writerows(self.visits)
        gather_route._save(gather_route.ROOT / '最近一次材料采集.csv', data.getvalue().encode('utf-8-sig'))

    def route_from(self, pos, target, entrance, radius=2):
        v3 = harvest_nav.plan_v3(pos, target, entrance['z'], radius)
        if v3 is not None:
            return v3['path']
        if (abs(target['z']-entrance['z']) > 600
                and harvest_nav.floor(target) in ('roof','underground')):
            return None
        return harvest_nav.route(self.cost,pos,uv(target))

    def approaches(self, pending, reach, radius=2):
        # 未知路况仍保留为实时试走候选。已知需要长距离绕路的组合不参与。
        pairs = []
        for p in pending:
            self.check()
            for r,pos in self.ports:
                direct = separation(p,r)
                if direct > reach:
                    continue
                path = self.route_from(pos,p,r,radius)
                if path is None:
                    continue
                distance = harvest_nav.length(path) if path else direct
                if distance <= reach:
                    pairs.append(((not path,distance,direct),p,r,pos))
        return sorted(pairs, key=lambda pair: pair[0])

    def walk_target(self, mover, target, radius, path, *, planned=False):
        if planned:
            self.remaining = ()
            def metres(point):
                return point[0]*self.unit, -point[1]*self.unit
            return mover.follow(map(metres, path or ()), metres(uv(target)), radius)
        if path is None:
            self.note('目标楼层与落点高度不一致，已跳过步行')
            return False
        turns = harvest_nav.bends(path)
        if len(turns) > 12:
            self.note('预计转弯过多，跳过复杂路线')
            return False
        if path:
            self.note(f'离线路程约 {harvest_nav.length(path):.1f} 米，途经 {len(turns)} 个转弯点')
        else:
            self.note('底图未确认通路，按小地图实时试走')
        points = list(turns)
        if path:
            end = path[-1]
            if dist(end, uv(target)) > .5 and (not points or dist(end, points[-1]) > .5):
                points.append(end)
        goal = uv(target)
        if not points or dist(points[-1], goal) > .5:
            points.append(goal)
        for i,(u,v) in enumerate(points):
            self.remaining = tuple(points[i+1:])
            self.plan = ()
            if not mover.go((u*self.unit,-v*self.unit), 1.5 if self.remaining else radius):
                return False
        return True

    def candidates(self, material, reach, limit=1, radius=2):
        pool = harvest_materials.breakthrough_materials().get(material, ())
        if not pool:
            raise RuntimeError('请先选择采集材料，仅支持大世界角色突破素材')
        if (type(limit) is not int or not 0 <= limit <= 500 or type(radius) is not int or not 1 <= radius <= 5
                or type(reach) is not int or not 10 <= reach <= 100):
            raise ValueError('采集点数、传送范围或靠近半径设置无效')
        pending = near_targets(material, pool, self.ports, reach)
        if material == '可回收白砂':
            count = sum(any(separation(p, r) <= reach for r, _ in self.ports) for p in pool)
            self.task.info_set('白砂筛选', f'范围内 {count} 个，疑似屋顶跳过 {count-len(pending)} 个')
            if count and not pending:
                raise RuntimeError(f'传送点 {reach} 米内的 {count} 个白砂点均疑似在高处，未移动。高度为估算值')
        if not pending:
            raise RuntimeError(f'{material} 在传送点 {reach} 米内没有符合条件的点')
        try:
            self.cost = harvest_nav.load()
        except harvest_nav.ERRORS:
            self.cost = None
            self.note('离线栅格不可用，保留实时避障')
        pairs = self.approaches(pending, reach, radius)
        pending = [p for p in pending if any(t is p for _,t,_,_ in pairs)]
        if not pending:
            raise RuntimeError('附近候选的估算路程均超出上限，未移动')
        return pending, pairs

    def unrecorded(self, material, pairs, radius, *, recording=False):
        if type(radius) is not int or not 0 <= radius <= 30:
            raise ValueError('已录区域避让半径应为 0 到 30 米')
        if not recording and not radius:
            return pairs
        ids = set()
        for i in range(1,100):
            if not (gather_route.folder(i)/'轨迹.json').is_file():
                continue
            try:
                data = gather_route.load(i,'轨迹')
                if data.get('material') == material:
                    ids.add(str(data.get('target_id')))
            except (OSError,ValueError,TypeError,KeyError,RuntimeError):
                continue
        # 只用原始录制目标作圆心，不把邻点继续扩散成整片街区。
        centers = [p for p in harvest_materials.breakthrough_materials()[material] if p['id'] in ids]
        skipped = {p['id'] for _,p,_,_ in pairs if p['id'] in ids or
                   (radius and any(separation(p,c) <= radius for c in centers))}
        if skipped:
            self.note(f'{material} · 跳过已录区域 {len(skipped)} 个点，避让半径 {radius} 米')
        return [pair for pair in pairs if pair[1]['id'] not in skipped]

    def selected_port(self, selection):
        """用手动点击图标前的地图画面找入口，不从人物当前位置猜最近的传送点。"""
        if selection is None or self.clicked_detail is None:
            return None
        frame, point = selection
        if not hasattr(self, 'click_matcher'):
            self.click_matcher = atlas_travel.AtlasMatcher(self.ground)
        transform = self.click_matcher.locate(frame)
        if transform is None:
            return None
        near = [(dist(point,atlas_travel.project(transform,r)),r) for r,_ in self.ports]
        near = sorted(((d,r) for d,r in near if d<=40),key=lambda item:item[0])
        if not near:
            return None
        if len(near)>1 or near[0][0]>20:
            from src.daily_flow.modules import gather_travel, street_ui
            text = ''.join(w for w,_ in gather_travel.read(self.clicked_detail,self.task,street_ui.SPOT_AREA))
            near = [(d,r) for d,r in near if atlas_travel.Atlas.matches(r,text)]
        return near[0][1] if len(near)==1 else None

    def current_landing(self):
        """仅接受全图定位复核通过且附近只有一个入口的落点。"""
        self.locator = harvest_locate.Locator(self.ground,None)
        for _ in range(3):
            if self.sample() is not None:
                if self.clicked_port:
                    selected = self.clicked_port
                    uv0 = self.grid.world_to_map(*atlas_points.landing_xy(selected))
                    gap = dist(self.pose[:2],uv0)*self.unit
                    self.landing_reason = f'{selected["landmark"]} · 距落点 {gap:.1f} 米'
                    if gap <= 6 and not any(r['code']!=selected['code'] and
                            dist(self.pose[:2],pos)*self.unit <= gap for r,pos in self.ports):
                        return selected['title']
                    return None
                closest = min((dist(self.pose[:2],pos)*self.unit for _,pos in self.ports),default=float('inf'))
                self.landing_reason = f'距最近落点 {closest:.1f} 米'
                nearby = [(r,dist(self.pose[:2],pos)*self.unit) for r,pos in self.ports
                          if dist(self.pose[:2],pos)*self.unit <= 3.]
                # 少数两个入口共用同一落点，仅在详情名称能消歧时接受。
                detail = getattr(self, 'clicked_detail', None)
                if len(nearby)>1 and detail is not None:
                    from src.daily_flow.modules import gather_travel, street_ui
                    title = ''.join(w for w,_ in gather_travel.read(detail,self.task,street_ui.SPOT_AREA))
                    nearby = [(r,d) for r,d in nearby if atlas_travel.Atlas.matches(r,title)]
                if len(nearby)==1 and nearby[0][1]<=1.5:
                    return nearby[0][0]['title']
                return None
            if self.record_frame is None:
                break
            sleep(.08)
        return None

    @staticmethod
    def free_slot(first):
        slot = next((i for i in range(first,100) if not any(
            (gather_route.folder(i)/name).exists() for name in ('轨迹.json','传送点.json'))),None)
        if slot is None:
            raise RecordingDone('本地录制空间已满，未传送')
        return slot

    def wait_for_landing(self, guard):
        self.waiting_for_port = True
        try:
            return self._wait_for_landing(guard)
        finally:
            self.waiting_for_port = False
            self.map_view = self.clicked_detail = self.button_frame = self.clicked_port = None

    def _wait_for_landing(self, guard):
        """点击证据只用于本次传送，未确认唯一落点时不启动操作录制。"""
        from src.daily_flow.modules.gather_click import TravelClick
        self.note('必须从传送点开始。请亲手打开游戏地图，点击快速移动，落地后站定。')
        self.map_status = '请亲手打开地图并点击快速移动'
        self.map_view = self.clicked_port = None
        selection = None
        with TravelClick(self.native.target) as mouse:
            deadline = 0.
            self.clicked_detail = self.button_frame = None
            world_since = None
            while True:
                self.wait_focus()
                guard()
                before = self.map_view
                self.sample(locate=False)
                now = monotonic()
                click = mouse.last
                if click and (before or self.map_view):
                    t,x,y = click
                    stamp,frame = before if before and before[0]<=t else self.map_view
                    if -.08 <= t-stamp <= .45 and now-t <= .4 and 100<x<1800 and 95<y<935:
                        selection = frame,(x,y)
                        self.map_view = None
                if mouse.observe(self.travel_button, now):
                    self.clicked_detail = self.button_frame
                    self.map_status = '已点击传送 · 落地后请站定'
                    self.landing_reason = ''
                    self.clicked_port = self.selected_port(selection)
                    selection = self.map_view = None
                    if self.clicked_port:
                        self.note('已识别地图点击 · '+self.clicked_port['title'])
                        self.map_status = self.clicked_port['landmark']+' · 等待落地'
                    deadline = now+60
                    world_since = None
                    self.note('已检测到手动传送，等待落地并核对传送点')
                if deadline and now > deadline:
                    deadline = 0.
                    self.map_status = '未确认落点，请重新打开地图并手动传送'
                    self.note(self.map_status)
                if deadline and self.record_frame is not None:
                    world_since = world_since or now
                    here = self.current_landing()
                    if here:
                        guard()
                        self.clicked_detail = self.button_frame = None
                        self.map_status = '已确认起点 · 请站定'
                        self.note(f'已识别传送落点 · {here}')
                        return here
                    reason = self.landing_reason or getattr(getattr(self,'locator',None),'reason','等待定位')
                    self.map_status = '核对起点 · '+reason
                    if monotonic()-world_since > 8:
                        deadline = 0.
                        self.map_status = '未录制 · '+reason+'，请重新传送'
                        self.note(self.map_status)
                sleep(.055)

    def recording_start(self, material, reach, first, destination, avoid=12):
        _, pairs = self.candidates(material, reach)
        pairs = self.unrecorded(material, pairs, avoid, recording=True)
        slot = self.free_slot(first)
        blocked = set()
        report = gather_route.ROOT/'最近一次材料采集.csv'
        if report.is_file():
            with report.open(encoding='utf-8-sig',newline='') as stream:
                for row in csv.DictReader(stream):
                    if row.get('材料') == material and row.get('到访结果（不代表入账）') == '受阻跳过':
                        blocked.add(row.get('点位编号'))
        pairs = [v for v in pairs if destination == atlas_points.NO_TARGET or v[2]['title'] == destination]
        if not pairs:
            raise RecordingDone('附近没有待录目标')
        if first==1 and destination==atlas_points.NO_TARGET:
            self.note('正在识别当前传送落点，请站定')
            here = self.current_landing()
            for _,target,entrance,pos in pairs:
                if here and entrance['title']==here:
                    path = self.route_from(self.pose[:2],target,entrance,2)
                    if (path is not None
                            and dist(self.pose[:2],uv(target))*self.unit<=reach
                            and harvest_nav.length(path)<=reach):
                        self.note(f'已识别当前落点 · {here}，直接录制')
                        return slot,here,target,path
        pairs.sort(key=lambda v: v[1]['id'] not in blocked)
        for _,target,entrance,pos in pairs:
            if entrance['id'] in self.excluded:
                continue
            self.note(f"准备录制 · {material} #{target['id']} · {entrance['title']}")
            via = self.jump(target,[(entrance,pos)])
            if not via:
                continue
            path = self.route_from(self.pose[:2],target,entrance,2)
            if path is None:
                self.note('实际落点与目标楼层/高度不一致，跳过该组合')
                continue
            if dist(self.pose[:2],uv(target))*self.unit > reach or harvest_nav.length(path) > reach:
                self.note('实际落点离目标过远，跳过该组合')
                continue
            return slot,via,target,path
        raise RecordingDone('没有可用于录制的近距离传送入口')

    def collect(self, material, limit, radius, reach=50, avoid=12):
        pending, pairs = self.candidates(material,reach,limit,radius)
        pairs = self.unrecorded(material,pairs,avoid)
        if not pairs:
            raise RuntimeError('附近均为已录区域。资源刷新后可把已录区域避让设为 0 米')
        remaining = {p['id'] for _,p,_,_ in pairs}
        pending = [p for p in pending if p['id'] in remaining]
        total = min(limit or len(pending), len(pending))
        self.note(f'{material} · 传送点 {reach} 米内有 {len(pending)} 个候选，最多访问 {total} 个')
        mover = harvest_walk.Walker(self.task, self.native, self.lease, self.sample, self.note, frame=lambda: self.frame,
                                    on_plan=self.show_plan)
        hits = blocked = 0
        while pending and len(self.visits) < total:
            self.check()
            valid = [pair for pair in pairs if pair[1] in pending and pair[2]['id'] not in self.excluded]
            if not valid:
                break
            nearby = []
            if self.pose and self.last_port is not None:
                for _,p,r,_ in valid:
                    direct = dist(self.pose[:2],uv(p))*self.unit
                    if r['code'] != self.last_port or direct > reach:
                        continue
                    path = self.route_from(self.pose[:2],p,r,radius)
                    if path is None:
                        continue
                    length = harvest_nav.length(path) if path else direct
                    if length <= reach:
                        nearby.append(((not path,length),p,path))
            via = '步行'
            if nearby:
                _,target,path = min(nearby,key=lambda x:x[0])
            else:
                _,target,entrance,pos = valid[0]
                ranked = [(entrance,pos)]
                via = self.jump(target, ranked)
                if via is None:
                    continue
                if dist(self.pose[:2], uv(target))*self.unit > reach:
                    pairs = [pair for pair in pairs if not (pair[1] is target and pair[2] is entrance)]
                    self.last_port = None
                    self.note('实际落地距目标过远，换另一处近点')
                    continue
                path = self.route_from(self.pose[:2],target,entrance,radius)
                if path is None:
                    pairs = [pair for pair in pairs if not (pair[1] is target and pair[2] is entrance)]
                    self.last_port = None
                    self.note('实际落点与目标楼层/高度不一致，改选近点')
                    continue
                if path and harvest_nav.length(path) > reach:
                    pairs = [pair for pair in pairs if not (pair[1] is target and pair[2] is entrance)]
                    self.last_port = None
                    self.note('实际落地后预计绕行超出上限，改选近点')
                    continue
            self.plan = ()
            self.goal = (target, len(self.visits)+1, total, self.unit)
            self.task.info_set('采集目标', f'{material} · 第 {len(self.visits)+1}/{total} 个 · 编号 {target["id"]}')
            reached = self.walk_target(mover, target, radius, path)
            pending.remove(target)
            hits += int(reached)
            blocked = 0 if reached else blocked+1
            self.record(target, via, reached)
            self.task.info_set('点位统计', f'已靠近 {hits}，受阻 {len(self.visits)-hits}')
            if blocked >= 3:
                raise RuntimeError('连续三个点无法接近，已停止。请检查楼层和实际通路')
            self.task.sleep(.22)
        if not self.visits:
            raise RuntimeError('附近没有识别到能直接传送的入口，未走远路')
        self.note(f'{material} · 到访 {len(self.visits)} 个点，已靠近 {hits} 个。实际拾取以游戏为准')

    def collect_cluster(self, material, limit=0, radius=2, reach=50, avoid=0,
                        cluster_radius=18, cluster_z=6, *, display_factory=None):
        """自动规划传送点附近的同材料簇，一次传送后连续走访整簇，不依赖手动录制路线。"""
        pool = harvest_materials.breakthrough_materials().get(material, ())
        if not pool:
            raise RuntimeError('请先选择采集材料，仅支持大世界角色突破素材')
        if (type(limit) is not int or not 0 <= limit <= 500 or type(radius) is not int
                or not 1 <= radius <= 5 or type(reach) is not int or not 10 <= reach <= 100
                or type(avoid) is not int or not 0 <= avoid <= 30):
            raise ValueError('采集点数、传送范围、靠近半径或避让设置无效')
        effective_radius = int(radius)
        if abs(self.unit-harvest_nav.UNIT)>1e-9:
            raise RuntimeError('采集底图比例与导航网格不一致，未移动')
        pending = near_targets(material, pool, self.ports, reach)
        if avoid:
            ids = set()
            for i in range(1, 100):
                if not (gather_route.folder(i) / '轨迹.json').is_file():
                    continue
                try:
                    data = gather_route.load(i, '轨迹')
                    if data.get('material') == material:
                        ids.add(str(data.get('target_id')))
                except (OSError, ValueError, TypeError, KeyError, RuntimeError):
                    continue
            centers = [p for p in pool if p['id'] in ids]
            pending = [p for p in pending if p['id'] not in ids
                       and not any(separation(p, c) <= avoid for c in centers)]
        if not pending:
            raise RuntimeError(f'{material} 在传送点 {reach} 米内没有符合条件的点')
        config = harvest_cluster.PlannerConfig(
            reach_m=float(reach), cluster_radius_m=float(cluster_radius),
            cluster_z_m=float(cluster_z), visit_radius_m=float(effective_radius))
        total = min(limit or len(pending), len(pending))
        self.note(f'{material} · {len(pending)} 个附近候选，最多走访 {total} 点；仅靠近不代表拾取')
        plans = self._harvest_plans(material, pending, config, limit, avoid)
        # 界面由任务入口组装；单独运行此流程不加载 Qt 或创建显示窗口。
        view = (display_factory(self.native.target, self.ground) if display_factory is not None
                else nullcontext(lambda *args: None))
        self.goal = None
        try:
            with view as display:
                self.display = display
                return self._walk_clusters(plans, material, limit, reach, effective_radius, total)
        finally:
            self.goal = None
            self.plan = ()
            self.remaining = ()
            self.display = lambda *args: None

    def line_plans(self, data, names):
        from src.daily_flow.modules import harvest_lines
        self.check()
        chosen = harvest_lines.selection(data,names)
        wanted = {data.lines[name]['material'] for name in chosen}
        pool = harvest_materials.breakthrough_materials()
        materials = {name: visible_materials(name,pool.get(name,())) for name in wanted}
        plans = harvest_lines.plans(data,chosen,self.ports,materials,self.unit)
        self.check()
        return plans

    def collect_lines(self, plans, *, display_factory=None):
        from src.daily_flow.modules import harvest_lines
        total = sum(len(plan.members) for plan in plans)
        self.check()
        view = (display_factory(self.native.target, self.ground) if display_factory is not None
                else nullcontext(lambda *args: None))
        try:
            with view as display:
                self.display = display
                return self._walk_clusters(plans, None, 0, 100, harvest_lines.RADIUS, total)
        finally:
            self.goal = None
            self.plan = self.remaining = ()
            self.display = lambda *args: None

    def _harvest_plans(self, material, pending, config, limit, avoid):
        """优先已有路线，按需规划剩余点。失败入口/访问结果纳入下一批。"""
        from src.daily_flow.modules import harvest_v5
        self.check()
        if not avoid and config.visit_radius_m in (1,2) and config.reach_m in (50,100):
            try:
                seeds = harvest_v5.plans(material, pending, self.ports, int(config.reach_m))
            except harvest_nav.ERRORS:
                seeds = []
                self.note('V5 路线文件不可用，使用地图规划')
            if seeds:
                self.note(f'预置路线候选 {len(harvest_tour.covered_ids(seeds))} 点')
                yield from seeds
        if limit and len(self.visits) >= limit:
            return
        pending = harvest_tour.remaining_targets(pending, self.visits)
        if not pending:
            return
        ports = [(entry,pos) for entry,pos in self.ports if entry['id'] not in self.excluded]
        self.check()
        plans = harvest_cluster.plan_clusters(pending, ports, config, check=self.check)
        planned = harvest_tour.covered_ids(plans)
        if not plans and not (harvest_nav.v4_available() or harvest_nav.v3_available()):
            self.note('缺少可用 V3/V4 导航地图，未规划其余点，不直线试走')
        self.note(f'补充地图规划：{len(planned)}/{len(pending)} 点有候选路线，'
                  f'{len(pending)-len(planned)} 点无已知路线；不直线试走')
        yield from plans

    def _fresh_uv(self):
        """规划和回执只能用本次新定位，不把 self.pose 当缓存兜底。"""
        for _ in range(6):
            self.check()
            metres = self.sample()
            if metres is not None and len(metres) == 3 and all(map(isfinite,metres)):
                return metres[0]/self.unit, -metres[1]/self.unit
            sleep(.08)
        raise RuntimeError('小地图未重新确认，已停止采集，不沿旧位置继续')

    def _plan_leg(self, plan, leg, here, z, radius, reach, *, retry=False):
        bound = max(reach,leg.distance_m) + 2
        from src.daily_flow.modules import harvest_lines
        if plan.cluster_id.startswith(harvest_lines.PREFIX):
            # 用户明确选线时，不换成运行时自动规划；失配或失败结束本轮。
            from src.daily_flow.modules import harvest_v5
            # 与 checked_path 的终点浮点容差一致。落点最多偏移两米，首个路点还可偏离入口 0.1 米。
            path = None if retry else harvest_v5.path_from(leg, here, radius + 1e-6, planner=None)
            valid, reason = harvest_tour.checked_path({'path':path}, here, leg.target,
                                                       self.unit, radius, bound + .1 + 1e-6)
            return valid, reason, leg.target['z']
        if not retry and plan.cluster_id.startswith('V5 '):
            from src.daily_flow.modules import harvest_v5
            path = harvest_v5.path_from(leg, here, radius, harvest_nav.plan_auto)
            valid, reason = harvest_tour.checked_path(
                {'path':path}, here, leg.target, self.unit, radius, bound)
            if valid:
                return valid, reason, leg.target['z']
            self.note(f'V5 接近路线需重新规划 #{leg.target["id"]}')
        self.check()
        result = harvest_nav.plan_auto(here, leg.target, z, radius)
        self.check()
        path, reason = harvest_tour.checked_path(result, here, leg.target, self.unit, radius, bound)
        if path is not None:
            risks = (result or {}).get('risks') or ()
            if result.get('fallback'):
                self.note(f'候选 #{leg.target["id"]} 使用 {result["fallback"]} 地图，首选地图未通过：{result.get("v4_reason","未知")}')
            if risks:
                self.note(f'地图候选 #{leg.target["id"]} · '+', '.join(map(str,risks))+'；非实机通行证明')
        z_ref = (result or {}).get('approach_z_cm')
        if not isinstance(z_ref,(float,int)) or not isfinite(z_ref):
            z_ref = leg.target['z']
        return path, reason, z_ref

    def _walk_clusters(self, plans, material, limit, reach, effective_radius, total_planned):
        mover = harvest_walk.Walker(self.task, self.native, self.lease, self.sample, self.note,
                                    frame=lambda: self.frame, on_plan=self.show_plan)
        mover.landing_ok = lambda here, direction: harvest_nav.safe_landing(here, direction, self.unit)
        hits = blocked = clusters_done = 0
        attempted = {str(v[1]) for v in self.visits}
        preset = material is None
        for number,plan in enumerate(plans,1):
            if preset:
                material = plan.members[0]['name']
                self.task.info_set('地图路线',f'{number}/{len(plans)} · {plan.cluster_id}')
            if limit and len(self.visits) >= limit:
                break
            self.check()
            for candidate in (plan.candidate,*plan.alternatives):
                if limit and len(self.visits) >= limit:
                    break
                self.check()
                entrance, pos = candidate.entrance, candidate.entrance_pos
                legs = [leg for leg in candidate.legs if str(leg.target['id']) not in attempted]
                if not legs or entrance['id'] in self.excluded:
                    continue
                self.note(f'自动规划 {plan.cluster_id}，{len(legs)} 点，入口 {entrance["title"]}')
                if self.jump(legs[0].target, [(entrance, pos)]) is None:
                    if preset:
                        raise RuntimeError('地图规划路线入口不可用，已停止剩余路线')
                    continue
                # Z 仅为地图/已确认入口的高度参考，小地图本身不能测量实际楼层。
                current_z = candidate.entrance['z']
                for index, leg in enumerate(candidate.legs):
                    if limit and len(self.visits) >= limit:
                        break
                    self.check()
                    target = leg.target
                    key = str(target['id'])
                    if key in attempted:
                        continue
                    # 传送落地、上一次绕行，以及静态路线起点偏移均重新定位。
                    self.goal = None
                    self.plan = ()
                    here = self._fresh_uv()
                    path, reason, z_ref = self._plan_leg(plan,leg,here,current_z,effective_radius,reach)
                    reached = False
                    if path is not None:
                        markers = tuple(uv(item.target) for item in candidate.legs[index + 1:]
                                        if str(item.target['id']) not in attempted)
                        self.goal = (dict(target, cluster_markers=markers, planned=True),
                                     len(self.visits)+1,max(1,total_planned),self.unit)
                        self.task.info_set('采集目标', f'{material} · 自动规划 · {target["id"]}')
                        for retry in (False,True):
                            self.check()
                            self.plan = (path,path[-1],False)
                            self.display(self.pose,self.goal,self.plan)
                            walked = self.walk_target(mover,target,effective_radius,path,planned=True)
                            after = self._fresh_uv()  # 不是按键完成时间或路线穿过的预测
                            reached = walked and dist(after,uv(target))*self.unit <= effective_radius+1e-6
                            if reached:
                                break
                            # 只对确实走了且已松键的失败重规划一次。不重复同一路线盲撞。
                            if preset or retry or dist(after,here)*self.unit <= .25:
                                reason = 'movement_blocked'
                                break
                            here = after
                            path, reason, z_ref = self._plan_leg(plan,leg,here,current_z,effective_radius,reach,retry=True)
                            if path is None:
                                break
                            self.note(f'受阻后从新定位重规划 #{key}')
                    if not reached:
                        self.note(f'跳过 #{key}，{reason}；没有确认靠近')
                    self.record(target, '自动规划走访' if reached else f'规划跳过:{reason}', reached)
                    attempted.add(key)
                    if reached:
                        current_z = z_ref
                    hits += int(reached)
                    blocked = 0 if reached else blocked+1
                    self.task.info_set('点位统计', f'已靠近 {hits}，跳过 {len(self.visits)-hits}')
                    if preset and not reached:
                        raise RuntimeError('地图规划路线未确认靠近，已停止剩余路线；实际拾取以游戏为准')
                    if blocked >= 5:
                        raise RuntimeError('连续五点无法接近，已停止。请核对楼层和实际通路')
                    self.task.sleep(.22)
                clusters_done += 1
        if preset:
            if not hits:
                raise RuntimeError('地图规划路线没有靠近任何目标')
            self.note(f'地图规划路线 · {clusters_done}/{len(plans)} 条，靠近 {hits}/{total_planned} 点；实际拾取以游戏为准')
            return
        if not self.visits:
            raise RuntimeError('附近没有可自动规划并接近的采集点，未沿未知路径步行')
        self.note(f'{material} · {clusters_done} 簇，走访 {len(self.visits)} 点，'
                  f'已靠近 {hits} 点；实际拾取以游戏为准')
