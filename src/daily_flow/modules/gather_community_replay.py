"""社区路线只提供坐标。每一帧都在本机底图定位，再换回录制时的右、前坐标系。"""
from math import cos, dist, isfinite, radians, sin

from src.daily_flow.modules import atlas_points, harvest_locate
from src.daily_flow.modules.gather_track import START_RADIUS
from src.daily_flow.modules.marker_vision import MAP_METRES
from src.daily_flow.walk_intent import wrap


# 与 gather_motion.ReplayMap、GuidedTracker 使用相同的小地图尺度。
# session.unit 换算的是全图物理距离，不能用来替代局部拼图的比例。
PIXELS_PER_METRE = harvest_locate.SCALE / MAP_METRES


def recording_anchor(grid, atlas, pose):
    """开始采样时人可能已移动。用同一帧的两种定位还原局部 (0, 0) 对应的世界坐标。"""
    u, v, yaw = atlas
    right, front, turn = pose
    heading = wrap(yaw-turn)
    c, s = cos(radians(heading)), sin(radians(heading))
    origin = grid.map_to_world(u-(right*c+front*s)*PIXELS_PER_METRE,
                               v-(right*s-front*c)*PIXELS_PER_METRE)
    return origin, float(heading)


class CommunityReplay:
    """仅在本次传送后使用，不接受作者画面、按键或上次定位结果。"""

    def __init__(self, session, data, entry):
        if data['map_version'] != atlas_points.pack.SUPPORTED_VERSION:
            raise ValueError('社区路线与本机地图版本不符，未传送')
        self.session = session
        self.origin = session.grid.world_to_map(*data['start_world_xy'])
        port_xy = atlas_points.landing_xy(entry)
        self.port = session.grid.world_to_map(*port_xy)
        if not session.grid.contains(*self.origin) or dist(data['start_world_xy'], port_xy) > 600:
            raise ValueError('社区路线起点与传送点不符，未传送')
        self.heading = data['atlas_heading']
        self.cos = cos(radians(self.heading))
        self.sin = sin(radians(self.heading))
        # Follow 只负责路线进度。这里不读取地标，纠偏直接来自本机底图。
        events = [dict(type='press', action=action, route_index=index, position=(x, y), duration_ms=duration)
                  for index, action, x, y, duration in data['actions']]
        self.route = dict(data, checks=(), events=events, start_world_xyz=[*data['start_world_xy'], None])

    def start(self):
        self.session.locator = harvest_locate.Locator(self.session.ground, self.origin)
        self.previous = None

    def confirm_end(self, sleep, guard):
        """经过终点半径后还要松键站稳，避免把冲过终点或障碍回弹算作完成。"""
        goal = self.route['points'][-1]
        last = None
        for _ in range(8):
            sleep(.18)
            guard()
            pose = self.read()
            guard()
            if pose is None or dist(pose[:2], goal) > 1.5:
                last = None
                continue
            if last is not None and dist(pose[:2], last) <= .45:
                self.session.note(f'松键后已核对终点，偏差 {dist(pose[:2], goal):.2f} 米')
                return
            last = pose[:2]
        raise RuntimeError('松键后未能确认社区路线终点，已停止')

    def read(self, *, landing=False):
        # Run.sample 只在新鲜的大世界帧且定位成功时更新 pose，失败时不可读旧 pose。
        if self.session.sample() is None:
            self.previous = None
            return None
        u, v, yaw = self.session.pose
        if not all(map(isfinite, (u, v, yaw))) or not self.session.grid.contains(u, v):
            raise RuntimeError('社区路线定位无效，已停止')
        x = (u-self.origin[0])/PIXELS_PER_METRE
        y = (v-self.origin[1])/PIXELS_PER_METRE
        pose = (x*self.cos+y*self.sin, x*self.sin-y*self.cos, wrap(yaw-self.heading))
        if landing and (dist(pose[:2], (0, 0)) > START_RADIUS
                        or dist((u, v), self.port)*self.session.unit > 6):
            raise RuntimeError('传送落点与社区路线起点不符，未移动')
        # 落点朝向可以不同。丢帧或镜头发生突变时先松键，再用连续画面确认朝向。
        previous, self.previous = self.previous, pose
        if previous is None or abs(wrap(pose[2]-previous[2])) > 15:
            return None
        return pose
