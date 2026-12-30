"""采集路线的局部坐标系。只保存起点与沿途校正点的小地图地形，回放先匹配落点和镜头，再连续拼图。"""
from base64 import b64decode, b64encode
from math import ceil, cos, hypot, radians, sin
from time import monotonic

import cv2
import numpy as np

from src.daily_flow.modules import street_ground as street
from src.daily_flow.modules.marker_vision import MAP_METRES
from src.resolution import normalize_frame

R = street.RIM
N = R * 2 + 1
CENTER = street.SIDE // 2
START_RADIUS = 2.5  # 米。只允许在录制落点附近启动，匹配不到时不猜方向。


def _useful(picture, mask):
    return mask.sum() >= 4000 and cv2.meanStdDev(picture, mask=mask)[1].item() >= 5


def _unpack(anchor):
    # 固定大小的灰度和掩码，避免解码外部图片时按不可信尺寸分配内存。
    if not isinstance(anchor, dict) or anchor.get('format') != 'local-ground-1':
        raise ValueError('路线缺少可识别的起点，请重新录制')
    data = anchor.get('data')
    if isinstance(data, str) and len(data) == 4*((2*N*N+2)//3):
        raw = b64decode(data, validate=True)
        if len(raw) == 2*N*N:
            picture, mask = np.frombuffer(raw, np.uint8).reshape(2, N, N)
            if np.all(mask <= street.INSIDE) and _useful(picture, mask):
                return picture, mask
    raise ValueError('路线起点小地图损坏，请重新录制')


def _direction(reference, current, reach):
    """跨次传送不沿用上次朝向。允许少量平移，拒绝纹理重复而方向不唯一的起点。"""
    picture, mask = current
    half = street.HALF
    n, lo = 2*half+1, R-half-reach
    part = slice(lo, N-lo)
    base, known = (a[part, part].astype(np.float32) for a in reference)
    peaks = []
    for angle in range(0, 360, 6):
        turn = cv2.getRotationMatrix2D((R, R), -angle, 1.)
        turn[:, 2] -= R-half
        image = cv2.warpAffine(picture, turn, (n, n))
        valid = cv2.warpAffine(mask, turn, (n, n), flags=cv2.INTER_NEAREST)
        scores = street._alike(base, known, image.astype(np.float32), valid.astype(np.float32))
        peaks.append(float(scores.max()))
    k = int(np.argmax(peaks))
    if peaks[k] >= .60 and peaks[k] - max(peaks[(k+i) % 60] for i in range(4, 57)) >= .07:
        return 6*k


class _RollingGround(street.Ground):
    """在 Ground 写入新地形前拦截突跳；长路线把已走到边沿的画布挪回中心。"""
    offset = (0., 0.)
    radius = 0.

    def _fit(self, picture, mask, reach):
        if not _useful(picture, mask):
            return None
        found = super()._fit(picture, mask, reach)
        if found is None:
            return None
        x, y, yaw = found
        if hypot(x-self.last[0], y-self.last[1]) > (self.radius/MAP_METRES if self.radius else reach):
            return None
        if self.radius:
            # 用整个可见圆二次核对，避免局部路口相似导致误走。
            turn = cv2.getRotationMatrix2D((R, R), -yaw, 1.)
            turn[:, 2] += x-CENTER, y-CENTER
            part = slice(CENTER-R, CENTER+R+1)
            valid = self.known[part, part] & cv2.warpAffine(mask, turn, (N, N), flags=cv2.INTER_NEAREST)
            if valid.sum() < 3500:
                return None
            a = self.ground[part, part][valid > 0]
            b = cv2.warpAffine(picture, turn, (N, N))[valid > 0]
            if min(a.std(), b.std()) < 4 or not np.corrcoef(a, b)[0, 1] >= .72:
                return None
        self.seen = (picture, mask)
        return found

    def recenter(self):
        x, y, yaw = self.last
        dx, dy = round(x)-CENTER, round(y)-CENTER
        if max(abs(dx), abs(dy)) < CENTER//2:
            return
        shift = np.float32([[1, 0, -dx], [0, 1, -dy]])
        self.ground, self.known = (cv2.warpAffine(a, shift, a.shape[::-1], flags=cv2.INTER_NEAREST)
                                   for a in (self.ground, self.known))
        self.last = (x-dx, y-dy, yaw)
        self.offset = self.offset[0]+dx*MAP_METRES, self.offset[1]-dy*MAP_METRES


def _aligned(reference, seen, radius):
    reach = ceil(radius/MAP_METRES)+1
    yaw = _direction(reference, seen, reach)
    if yaw is None:
        return None
    ground = _RollingGround()
    ground.last, ground.radius = (CENTER, CENTER, yaw), radius
    ground.ground, ground.known = (np.zeros((street.SIDE, street.SIDE), np.uint8) for _ in range(2))
    ground._add(*reference, CENTER, CENTER, 0.)
    found = ground._fit(*seen, reach)
    if found is None:
        return None
    ground.last, ground.t, ground.radius = found, monotonic(), 0.
    ground._add(*seen, *found)
    return ground


def _pack(seen):
    if seen is None:
        raise ValueError('尚未录到有效小地图')
    picture, mask = seen
    data = (picture*mask).tobytes() + mask.tobytes()
    return {'format': 'local-ground-1', 'data': b64encode(data).decode('ascii')}


class Tracker:
    """sample 返回起点向右、向前的米数和镜头顺时针角度，失配返回 None。"""
    def __init__(self, anchor=None):
        self._origin = _unpack(anchor) if anchor is not None else None
        self._ground = _RollingGround()
        self._base = (0., 0., 0.)
        self._seen = None

    def anchor(self):
        return _pack(self._origin)

    def snapshot(self):
        return _pack(self._seen)

    def correct(self, anchor, pose):
        """从最近成功采样帧核对沿途地标，失配保留旧跟踪，不跳到录制坐标。"""
        if self._seen is None:
            return None
        ground = _aligned(_unpack(anchor), self._seen, 5.)
        if ground is None:
            return None
        self._ground, self._base = ground, tuple(pose)
        return self._position()

    def _position(self):
        ground = self._ground
        x, y, yaw = ground.last
        dx = ground.offset[0] + (x-CENTER)*MAP_METRES
        dy = ground.offset[1] + (CENTER-y)*MAP_METRES
        # 沿途地标的图像正上方是录制到该点时的镜头方向。
        right, front, heading = self._base
        c, s = cos(radians(heading)), sin(radians(heading))
        return (float(right+dx*c+dy*s), float(front-dx*s+dy*c), float((yaw+heading+180) % 360-180))

    def sample(self, frame):
        self._seen = None
        if not isinstance(frame, np.ndarray) or frame.ndim != 3 or frame.shape[2] < 3 or frame.dtype != np.uint8:
            return None
        frame = normalize_frame(frame)
        ground = self._ground
        if ground.last is None:
            seen = street._read(frame)
            if seen is None or not _useful(*seen):
                return None
            if self._origin is not None:
                aligned = _aligned(self._origin, seen, START_RADIUS)
                if aligned is None:
                    return None
                self._ground, self._seen = aligned, seen
                return self._position()
            # 对称地形无法区分前后，录制时就拒绝，避免辛苦跑完却无法回放。
            if _direction(seen, seen, ceil(START_RADIUS/MAP_METRES)+1) is None:
                return None
            self._origin = ground.seen = seen
        if ground(frame, monotonic()) is None:
            return None
        self._seen = ground.seen
        ground.recenter()
        return self._position()


class GuidedTracker(Tracker):
    """逐点录制专用。只有本帧通过大世界复核才可参与局部拼图。"""
    atlas = None
    pair = None
    reason = ''

    def read(self, session):
        located = session.sample() is not None
        self.atlas = session.pose if located else None
        frame = session.frame if located else session.record_frame
        if frame is None:
            self.reason = '未取得有效大世界画面'
            return None
        if not located:
            self.reason = session.locator.reason
            if self._origin is None:
                return None
        local = self.sample(frame)
        if located:
            if local is None and self.pair is not None:
                local = self._recover(frame)
            if local is not None:
                self.pair = local, self.atlas
            self.reason = '' if local is not None else '局部地形匹配失败'
        elif local is None:
            self.reason += '，局部地形匹配失败'
        else:
            self.pair = None  # 局部已前进，旧的双定位点不再用于恢复
        return local

    def _recover(self, frame):
        # 用上次同时定位的两套坐标转换增量，保持原始起点和沿途地标坐标系。
        from .harvest_locate import SCALE
        (x,y,yaw),(u,v,angle) = self.pair
        du,dv = self.atlas[0]-u,self.atlas[1]-v
        scale = MAP_METRES/SCALE
        if hypot(du,dv)*scale > 3.:
            return None
        seen = street._read(normalize_frame(frame))
        if seen is None or not _useful(*seen):
            return None
        ground = _RollingGround()
        ground.seen = seen
        if ground(normalize_frame(frame), monotonic()) is None:
            return None
        a = radians(angle-yaw)
        self._base = (x+(du*cos(a)+dv*sin(a))*scale,
                      y+(du*sin(a)-dv*cos(a))*scale,
                      (yaw+self.atlas[2]-angle+180)%360-180)
        self._ground, self._seen = ground, seen
        return self._position()
