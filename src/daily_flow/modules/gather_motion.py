"""本地采集 V2。只有前台大世界有效定位之间的移动键变化可进入轨迹。"""
from collections import deque
from math import dist, isfinite
from threading import Event, Thread
from time import monotonic

from src.daily_flow.modules.motion_replay.keymap import KeyMapProfile
from src.daily_flow.modules.motion_replay.recorder import ActionRecorder
from src.daily_flow.modules.motion_replay.schema import validate_route_v2

KEYS = {'move_forward':'w', 'move_left':'a', 'move_backward':'s', 'move_right':'d',
        'sprint':'shift', 'jump':'space'}
VKS = (87,65,83,68,16,32)


def read_buttons(hwnd):
    import win32api
    import win32gui
    if win32gui.GetForegroundWindow() != hwnd:
        return None
    def down(vk):
        return bool(win32api.GetAsyncKeyState(vk) & 0x8000)
    if any(down(k) for k in (17,18,91,92,13,27,0x79)):
        return None
    return tuple(action for action,vk in zip(KEYS,VKS) if down(vk))


class Capture:
    def __init__(self, native, slot, destination, target):
        self.hwnd = native.target
        self.rec = ActionRecorder(profile=KeyMapProfile(bindings=dict(KEYS)))
        target = target or {}
        self.data = self.rec.start(route_id=slot, material=target.get('name'),
                                   target_id=target.get('id'), destination=destination,
                                   target_xyz=[target[k] for k in 'xyz'] if target and not target.get('manual') else None,
                                   window_resolution=tuple(native.size))
        self.data['material_id'] = target.get('item')
        self.buttons = ()
        self.world = []
        self.previous = None
        self.samples = deque(maxlen=64)
        self.stop = Event()
        self.valid_until = 0.
        self.worker = Thread(target=self.poll, daemon=True)

    def __enter__(self):
        self.worker.start()
        return self

    def __exit__(self, *args):
        self.stop.set()
        self.worker.join()

    def poll(self):
        # 只暂存两张定位帧之间的变化。超时、切窗或下一帧无效时丢弃。
        last = None
        while not self.stop.wait(.01):
            if monotonic() > self.valid_until:
                last = None
                continue
            state = read_buttons(self.hwnd)
            if state != last:
                self.samples.append((monotonic()*1000, state))
                last = state

    def change(self, state, stamp, index):
        for action in KEYS:
            if (action in state) != (action in self.buttons):
                event = self.rec.record_action(dict(action=action,
                    type='press' if action in state else 'release'),time_ms=stamp)
                if event is not None:
                    event['route_index'] = index
        self.buttons = state

    def feed(self, pose, index, world=None):
        now = monotonic()
        if pose is None:
            self.valid_until = 0.
            self.samples.clear()
            self.change((),now*1000,index)
            self.rec.update_pose(None)
            self.previous = None
            return
        state = read_buttons(self.hwnd)
        if state is None or now > self.valid_until:
            self.samples.clear()
        while self.samples and self.samples[0][0] <= now*1000:
            stamp,keys = self.samples.popleft()
            self.change(keys or (),stamp,self.previous[1] if self.previous else index)
        self.rec.update_pose(dict(x=pose[0],y=pose[1],heading=pose[2],source='local_minimap'),time_ms=now*1000)
        self.change(state or (),now*1000,index)
        if self.previous:
            turn = (pose[2]-self.previous[0]+180)%360-180
            if abs(turn) >= 2:
                self.rec.record_action(dict(action='camera_turn',type='move',delta_yaw=turn),time_ms=now*1000)
        if world is not None and not self.world:
            self.world.append(world)
        if self.world:
            self.world[1:] = [world]
        self.previous = pose[2],index
        self.valid_until = now+.25 if state is not None else 0.

    def feed_guided(self, session, tracker, pose, index):
        """手动和短程录制共用同一帧的局部坐标和底图锚点。"""
        from .gather_community_replay import recording_anchor
        world = None
        if pose is not None and tracker.atlas is not None:
            if not self.world:
                world, self.data['atlas_heading'] = recording_anchor(session.grid, tracker.atlas, pose)
            else:
                world = session.grid.map_to_world(*tracker.atlas[:2])
        self.feed(pose, index, world)

    def finish(self, base):
        self.stop.set()
        data = self.rec.stop()
        # 跟随器使用原生地标索引，绝不能用高频轨迹索引替代。
        data.update(base)
        data['version'] = 2
        for key in ('start','end'):
            data[key+'_world_xyz'] = None
            data[key+'_world_xyz_source'] = 'unavailable'
            xy = self.world[0 if key=='start' else -1] if self.world else None
            if xy is not None:
                data[key+'_world_xyz'] = [*xy,None]
                data[key+'_world_xyz_source'] = 'atlas_xy_cm_z_unavailable'
        data['checkpoints'] = [dict(index=c['index'],position=c['pose'][:2],
                                    heading=c['pose'][2]) for c in base['checks']]
        validate_route_v2(data,require_complete=True)
        return data


class Actions:
    """只接收确定的逻辑动作，不执行 JSON 内指定的物理键、脚本或鼠标指令。"""
    def __init__(self, route):
        self.queue = deque()
        self.until = {}
        self.down = ()
        for event in route['events']:
            if event['type'] != 'press' or event['action'] not in ('jump','sprint'):
                continue
            i,pos,duration = (event.get(k) for k in ('route_index','position','duration_ms'))
            if (type(i) is not int or not 0 <= i < len(route['points']) or not pos
                    or dist(pos,route['points'][i]) > 1.5
                    or type(duration) not in (int,float) or not isfinite(duration) or duration < 0
                    or (self.queue and i < self.queue[-1][0])):
                raise ValueError('动作触发位置或持续时间无效，已停止回放')
            self.queue.append((i,pos,event['action'],duration*.001))

    def update(self,index,here,now):
        pressed = set(self.down)
        while self.queue:
            i,pos,name,seconds = self.queue[0]
            if index > i+3:
                raise RuntimeError('未经过录制动作位置，停止回放')
            if index < i or dist(here,pos) > 1.2 or KEYS[name] in pressed:
                break
            self.queue.popleft()
            pressed.add(KEYS[name])
            self.until[name] = now+min(1.2 if name=='jump' else 10.,max(.07,seconds))
        self.down = tuple(KEYS[k] for k in ('sprint','jump') if self.until.get(k,0)>now)
        return self.down


class ReplayMap:
    """用录制时首帧全图锚点和实时地形跟踪坐标估算图上位置。只显示，不控制输入。"""
    def __init__(self,session,route,slot,display):
        from .harvest_locate import SCALE
        from .marker_vision import MAP_METRES
        from math import radians,cos,sin
        self.display = display
        self.unit = session.unit
        self.slot = slot
        self.route = route
        self.yaw = route['atlas_heading']
        x,y,_ = route['start_world_xyz']
        u,v = session.grid.world_to_map(x,y)
        c,s = cos(radians(self.yaw)),sin(radians(self.yaw))
        scale = SCALE / MAP_METRES

        def point(xy):
            right,front = xy
            return u+(right*c+front*s)*scale,v+(right*s-front*c)*scale
        self.point = point
        self.line = tuple(map(point,route['points']))

    def update(self,pose,index,actions):
        if pose is None:
            return
        u,v = self.point(pose[:2])
        path = self.line[index:index+100]
        end = self.line[-1]
        hint = '跟随'
        if actions and actions.queue:
            i,pos,name,_ = actions.queue[0]
            end = self.point(pos)
            path = self.line[index:i+1]+(end,)
            hint = '空格' if name=='jump' else 'Shift'
        elif actions and actions.down:
            hint = '+'.join(actions.down)
        item = dict(name=self.route.get('material') or '路线',u=end[0],v=end[1],
                    replay=self.slot,keys=hint)
        self.display((u,v,pose[2]+self.yaw),(item,index+1,len(self.line),self.unit),
                     (((u,v),*path),end,False))
