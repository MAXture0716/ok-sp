"""按实时定位走向采集点。全局坐标为米，右、前为正，镜头由正北顺时针旋转。

规划路段受阻且落脚区通过检查时尝试翻越。小地图能读出街道时先找通路，实际位移不足时记下阻挡方向，
重新规划；反复靠不近则换边试走。到达只表示平面坐标接近，不代表已拾取。
"""
from src.daily_flow.modules.gather_walk import Trail
from math import ceil, atan2, degrees, dist, inf, isfinite
from time import monotonic, sleep

from src.daily_flow.key_runtime import check_key_runtime
from src.daily_flow.modules import material_walk as gather_walk, street_map
from src.daily_flow.modules.street_way import Way, ahead
from src.daily_flow.player_input import PlayerInput
from src.resolution import supported_size

LOST = 2.0
SIDE_SECONDS = 6.0
MAX_SIDES = 3
MAX_FOLLOW_POINTS = 2000
PLAN_REACH = 6.0
PLAN_LOOKAHEAD = 4.0  # 给绕障后的侧向位移留出回线余量
DETOUR_STEP = 4.0


def _bearing(here, goal):
    return degrees(atan2(goal[0]-here[0], goal[1]-here[1]))


def _rejoin_goal(trail, here, locked):
    """侧绕可能让原前视点超出按键距离。只在已选路段内缩短回线目标，不推进进度。"""
    if dist(here, locked) <= PLAN_REACH:
        return locked
    try:
        end = trail.path.index(locked, trail.index)
    except ValueError:
        return locked  # 投影点不一定是路点，无法确定区间时交给外层限距停止。
    for i in range(end - 1, trail.index - 1, -1):
        if dist(here, trail.path[i]) <= PLAN_REACH:
            return trail.path[i]
    return locked  # 整段都超距，不从后面的折返路上另找落点。


def world_path(pose, points):
    # 小地图坐标向右、向前为正，转换到北向固定的世界平面。
    x, y, yaw = pose
    s, c = ahead(yaw)
    return tuple((x+u*c+v*s, y-u*s+v*c) for u,v in points)


def lateral_stall(samples, now, here, heading):
    """只比较同方向按键下的前进量。横向来回晃动不算前进。"""
    dx, dy = ahead(heading)
    recent = [(t,x,y,yaw) for t,x,y,yaw in samples if now-t <= .85]
    if (len(recent) < 3 or now-recent[0][0] < .55
            or any(abs(gather_walk.wrap(yaw-heading)) > 25 for _,_,_,yaw in recent)):
        return False
    moves = [(x-here[0], y-here[1]) for _,x,y,_ in recent] + [(0.,0.)]
    forward = [x*dx+y*dy for x,y in moves]
    side = [x*dy-y*dx for x,y in moves]
    return (max(forward)-min(forward) < .55 and .25 <= max(side)-min(side) <= 2.6
            and sum(abs(a-b) for a,b in zip(side,side[1:]))-abs(side[0]) >= .35)


class _Path:
    """一个目标的一段路。按键只在外层控制，规划过程没有输入。"""
    def __init__(self, target, frame):
        self.way = Way(read_map=street_map.read if frame is not None else None)
        self.way.goal = self.way.anchor = target
        self.frame = frame
        self.best, self.progress = inf, -inf
        self.attempt, self.escape = 0, None
        self.side = 1
        self.updated = -inf
        self.intermediate = None
        self.plan = ()

    def steer(self, pose, now):
        here, yaw = pose[:2], pose[2]
        way = self.way
        far = way.far = dist(here, way.goal)
        if far < self.best-.7:
            self.best, self.progress = far, now
            self.attempt, self.escape = 0, None
        if now-self.progress >= SIDE_SECONDS:
            if self.attempt >= MAX_SIDES:
                return None
            self.attempt += 1
            self.progress = now
            self.side *= -1
            # 贴墙后侧退一点，换向时多走几米，越过原来反复撞到的地方。
            turn = _bearing(here, way.goal)+self.side*105
            dx, dy = ahead(turn, 4.+self.attempt*2)
            self.escape = here[0]+dx, here[1]+dy
            self.intermediate = None
            self.plan = ()
            way.unsure = here
            way.planned = -inf
        if self.escape:
            if dist(here, self.escape) > 1:
                return self.escape
            self.escape = None
        # A* 只在松键后运行。近处有可靠的直线时不重新求路。
        if self.frame is not None and far > 3 and now-self.updated >= .45:
            self.updated = now
            route = way._route(self.frame(), pose, way.side(pose))
            self.intermediate = None
            self.plan = world_path(pose, route.path) if route else ()
            if route is not None:
                dx, dy = ahead(yaw+route.heading, min(far, 4.))
                self.intermediate = here[0]+dx, here[1]+dy
        if self.intermediate and far > 3 and dist(here, self.intermediate) > 1:
            return self.intermediate
        self.plan = ()
        if not way.walls:
            return way.goal
        way.turn(now, pose)
        return way.next

    def blocked(self, pose, heading, now, detect_sway=False):
        way = self.way
        if detect_sway and lateral_stall(way.path, now, pose[:2], heading):
            way.walls.append((*pose[:2], *ahead(heading)))
            way.stalled = True
            way.rest()
            way.planned = -inf
        elif not way.blocked(now, (*pose[:2], heading)):
            return False
        x, y, u, v = way.walls[-1]
        way.stops.append((x+2*u-way.anchor[0], y+2*v-way.anchor[1]))
        # 保留近处受阻的信息，避免跨街区走远后把整段路都展开成密集网格。
        way.walls = [w for w in way.walls if dist(w[:2], pose[:2]) < 40][-18:]
        way.track = way.track[-100:]
        self.escape = self.intermediate = None
        self.plan = ()
        self.updated = -inf
        return True


class Walker:
    def __init__(self, task, native, lease, sample, note, frame=None, on_plan=None):
        self.on_plan = on_plan
        self.landing_ok = None
        self.tried = []
        self.task, self.native, self.lease = task, native, lease
        self.sample, self.note, self.frame = sample, note, frame

    def follow(self, points, target, radius):
        """只跟随已规划的接近路径。米制重采样保留原折点。"""
        trail = Trail(self.note)
        dense = []
        for point in points:
            if len(point) != 2 or not all(map(isfinite, point)):
                raise ValueError('采集路线坐标无效')
            if not dense:
                dense.append(tuple(point))
                continue
            a, b = dense[-1]
            length = dist((a,b), point)
            if length > 500 or len(dense) + ceil(length) > MAX_FOLLOW_POINTS:
                raise ValueError('采集路线过长')
            steps = ceil(length)
            dense.extend((a+(point[0]-a)*i/steps, b+(point[1]-b)*i/steps)
                         for i in range(1, steps+1))
        if not dense or dist(dense[-1], target) > radius + 1e-6:
            self.note('规划终点超出采集半径，跳过该点')
            return False
        trail.path = dense
        return self.go(target, radius, trail=trail)

    def go(self, target, radius, *, trail=None):
        """True 已到达，False 确认受阻。定位、前台、停止或输入异常均直接上抛。"""
        native = self.native
        if getattr(native, 'is_child_session', False) or getattr(native, 'is_background', False):
            raise RuntimeError('自动采集只支持前台游戏窗口')
        if len(target) != 2 or not all(map(isfinite, target)) or not isfinite(radius) or radius <= 0:
            raise ValueError('采集目标或到达半径无效')
        size = tuple(native.size)
        path = _Path(tuple(target), self.frame)
        if trail is not None:
            endpoint = trail.path[-1]
            progress_at = monotonic()
            progress_index = 0
            rejoin = None
        previous = lost = candidate = None
        done = blocked = False
        last = monotonic()
        deadline = last + 240

        def guard():
            self.lease.assert_valid()
            check_key_runtime(self.task)
            native.check()  # LiveInput 同时检查 F10、进程、前台与截图绑定。
            window = self.task.executor.method.hwnd_window
            if (window is not native.hwnd_window or window.hwnd != native.target
                    or tuple(native.size) != size or not supported_size(size)):
                raise RuntimeError('采集时窗口或尺寸变化，已停止')
            if person.acting():
                raise RuntimeError('检测到手动操作，已停止采集')
            if monotonic() >= deadline:
                raise RuntimeError('移动到采集点超时，已停止')

        def read(held=None):
            nonlocal previous, lost, candidate, last, done, blocked
            guard()
            before = monotonic()
            pose = self.sample()
            guard()
            now = monotonic()
            if held and now-before > .6:
                raise RuntimeError('移动时取位过慢，已停下')
            if lost is not None and now-lost >= LOST:
                raise RuntimeError('小地图定位丢失，已停止采集')
            if pose is None:
                path.way.rest()
                candidate = None
                if lost is None:
                    lost = now
                return None
            if len(pose) != 3 or not all(map(isfinite, pose)):
                raise RuntimeError('采集定位坐标无效')
            here = pose[:2]
            if previous is not None and dist(here, previous) > min(5., 1.5+10*(now-last)):
                raise RuntimeError('采集定位跳变，已停下')
            if previous is None or lost is not None:
                # 起步及断帧恢复均须松键观察两次。不能将丢帧期间的轨迹推算成到达。
                if lost is None:
                    lost = now
                if (candidate is None or dist(candidate[:2], here) > .85
                        or abs(gather_walk.wrap(pose[2]-candidate[2])) > 15):
                    candidate = pose
                    return None
                candidate = None
                previous = here
            done = gather_walk._gap(previous if held else here, here, target) <= radius
            if trail is not None and trail.path:
                done = done and trail.index >= len(trail.path)-1 and rejoin is None
            previous, last, lost = here, now, None
            if held and not done:
                blocked = path.blocked(pose, pose[2]+gather_walk.DIRECTIONS[held], now, trail is not None)
            return pose

        def release():
            live = read(held)
            if live is not None:
                # 固定朝北小地图、键位反向等会导致实测位移与指令明显相反。
                dx, dy = ahead(pose[2]+gather_walk.DIRECTIONS[held])
                if (live[0]-pose[0])*dx+(live[1]-pose[1])*dy < -1.2:
                    raise RuntimeError('移动方向与定位相反，已松键。请检查 WASD 和小地图是否随镜头旋转')
            if live is None or done or blocked or dist(live[:2], aim) < .55:
                return True
            return gather_walk._direction(_bearing(live, aim)-live[2], held) != held

        def cross():
            # 松键后复核方向和落脚区。横向擦墙、绕行中或同一处失败过都不连跳。
            if (self.landing_ok is None or path.escape
                    or not path.way.stalled or not path.way.walls or trail.index >= len(trail.path)):
                return False
            live = read()
            if live is None or done:
                return False
            here = live[:2]
            if any(dist(here, point) < 5 for point in self.tried):
                return False
            heading = live[2]+gather_walk.DIRECTIONS[held]
            dx, dy = ahead(heading)
            _, _, nx, ny = path.way.walls[-1]
            landing = here[0]+2.5*dx, here[1]+2.5*dy
            if (nx*dx+ny*dy < .8 or
                    min(dist(landing, p) for p in trail.path[trail.index:trail.index+6]) > 1.1
                    or not self.landing_ok(here, (dx,dy))):
                return False
            self.note('持续移动但没有向前推进，按一次空格尝试翻越')
            fresh = read()
            if (fresh is None or done or dist(fresh[:2], here) > 1.5
                    or abs((fresh[0]-here[0])*dx+(fresh[1]-here[1])*dy) > .45
                    or not self.landing_ok(fresh[:2], (dx,dy))
                    or abs(gather_walk.wrap(fresh[2]-live[2])) > 5):
                return False
            here = fresh[:2]
            self.tried.append(here)
            started = monotonic()
            passed = False
            def observe(step):
                nonlocal passed
                at = read()
                if at is None:
                    return None
                elapsed = monotonic()-started
                x, y = at[0]-here[0], at[1]-here[1]
                passed = x*nx+y*ny >= 1.5 and x*dx+y*dy >= 1.5
                if done or passed or elapsed >= .85 or abs(x*dy-y*dx) > 1.2:
                    return None
                return step, ('space',) if elapsed < .07 else ()
            native.run_route_action(held, ('space',), guard, observe)
            path.way.rest()
            if passed and not done:
                # 复核松键后的位置，防止翻越动画短暂向前又被弹回。
                sleep(.12)
                final = read()
                passed = final is not None and (final[0]-here[0])*nx+(final[1]-here[1])*ny >= 1.5
            if passed:
                path.way.walls.pop()
                self.note('已越过受阻位置，继续沿原路线走')
            return passed

        with PlayerInput() as person:
            while not done:
                pose = read()
                if pose is None:
                    sleep(.055)
                    continue
                if done:
                    break
                attempt = path.attempt
                if trail is None:
                    aim = path.steer(pose, monotonic())
                else:
                    if rejoin is not None:
                        rejoin = _rejoin_goal(trail, pose[:2], rejoin)
                        if dist(pose[:2], rejoin) < .9:
                            rejoin = None
                            path.way.walls.clear()
                    guide = rejoin
                    if guide is None and len(trail.path) > 1:
                        guide = trail.next_goal(pose[:2], reach=PLAN_LOOKAHEAD)
                    # 一次按键可能走完整个短段，推进索引后须用同一帧复核到达。
                    if guide is None and dist(pose[:2], target) <= radius:
                        return True
                    aim = guide or endpoint
                    if trail.index > progress_index:
                        progress_at, progress_index = monotonic(), trail.index
                    # 已规划的绕行段禁止临时抄近路或大幅侧退穿越不同楼层。
                    if (dist(pose[:2], aim) > PLAN_REACH or monotonic()-progress_at >= SIDE_SECONDS
                            or (guide is None and dist(pose[:2], endpoint) < .15)):
                        self.note('偏离规划或受阻，已松键跳过')
                        return False
                    path.way.goal = aim
                    path.plan = tuple(trail.path[trail.index:]) or (endpoint,)
                    if rejoin is not None and rejoin in path.plan:
                        path.plan = path.plan[path.plan.index(rejoin):]
                    path.escape = None
                    if path.way.walls and guide is not None:
                        detour = path.way.plan(pose[:2])
                        length = dist(pose[:2], detour)
                        if detour != aim and .5 < length <= PLAN_REACH:
                            # 绕障首段超过四米时只走前四米，不能丢掉绕行方向又直奔墙面。
                            if length > DETOUR_STEP:
                                detour = tuple(a + (b - a) * (DETOUR_STEP / length)
                                               for a, b in zip(pose[:2], detour))
                            aim = path.escape = detour
                            path.plan = (aim, *path.plan)
                if aim is None:
                    self.note('采集点多次绕行仍无法接近，已松键跳过')
                    return False
                if self.on_plan:
                    self.on_plan(path.plan, aim, bool(path.escape))
                if attempt < path.attempt:
                    self.note(f'未能接近采集点，换边绕行 {path.attempt}/{MAX_SIDES}')
                held = gather_walk._direction(_bearing(pose, aim)-pose[2], None)
                if not path.way.path:
                    path.blocked(pose, pose[2]+gather_walk.DIRECTIONS[held], monotonic())
                guard()
                native.run(tuple(held), .65, guard, release)
                if blocked:
                    blocked = False
                    if trail is not None and rejoin is None:
                        if cross():
                            continue
                        rejoin = guide
                    self.note('前方受阻，已松键重新寻找通路')
        return True
