"""本地采集路线。槽位各自保存传送点和实走轨迹，只有主动结束录制才替换轨迹。"""
import json
from base64 import b64decode
from math import dist, isfinite
from pathlib import Path
from tempfile import NamedTemporaryFile

ROOT = Path(__file__).resolve().parents[4] / '采集路线'
GENERIC = '通用路线'  # v2 路线分类，不是地图中的材料。
STEP, GAP, INTERVAL = 1.35, 6., 50.
LIMIT = 20000


def folder(slot):
    if type(slot) is not int or not 1 <= slot <= 99:
        raise ValueError('路线编号应在 1 到 99 之间')
    return ROOT / f'路线{slot:02d}'


def _save(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(dir=path.parent, delete=False) as stream:
        temp = Path(stream.name)
        stream.write(data)
    try:
        temp.replace(path)
    finally:
        temp.unlink(missing_ok=True)


def store(slot, kind, payload):
    path = folder(slot) / (kind + '.json')
    data = json.dumps(payload, ensure_ascii=False, allow_nan=False, separators=(',', ':')).encode()
    if len(data) > 32*1024*1024:
        raise ValueError('路线数据过大，请分段录制')
    if path.exists():
        _save(path.with_suffix('.bak'), path.read_bytes())
    _save(path, data)
    if kind == '传送点' and payload.get('preview'):
        _save(path.with_name('传送点.jpg'), b64decode(payload['preview'], validate=True))


def load(slot, kind):
    path = folder(slot) / (kind + '.json')
    if not path.is_file():
        raise RuntimeError(f'路线 {slot} 尚未保存{kind}')
    if path.stat().st_size > 32*1024*1024:
        raise ValueError('路线文件过大')
    data = json.loads(path.read_text(encoding='utf-8'))
    if not isinstance(data, dict):
        raise ValueError('采集文件格式不正确')
    if kind == '轨迹':
        validate(data)
    return data


def _vector(v, n):
    return isinstance(v, list) and len(v) == n and all(
        type(x) in (float, int) and abs(x) < 100000 and isfinite(x) for x in v)


def validate(data):
    points = data.get('points')
    if data.get('version') == 2:
        from src.daily_flow.modules.gather_motion import Actions, validate_route_v2
        validate_route_v2(data,require_complete=True)
        Actions(data)
    if (data.get('version') not in (1,2) or not isinstance(data.get('origin'), dict)
            or not isinstance(points, list) or not 3 <= len(points) <= LIMIT
            or not all(_vector(p, 2) for p in points) or dist(points[0], (0, 0)) > .5
            or any(dist(a, b) > GAP for a, b in zip(points, points[1:]))):
        raise ValueError('路线过短、不连续或格式不正确，请从传送落点重新录制')
    last = 0
    for item in data['checks']:
        index = item['index']
        if (type(index) is not int or not last < index < len(points) or not _vector(item['pose'], 3)
                or item['pose'][:2] != points[index] or not isinstance(item['anchor'], dict)):
            raise ValueError('路线校正点无效')
        last = index


class Recorder:
    def __init__(self, tracker):
        self.tracker = tracker
        self.points, self.checks = [[0., 0.]], []
        self.metres, self.next_check = 0., INTERVAL

    def add(self, pose, final=False):
        point = [round(v, 3) for v in pose[:2]]
        delta = dist(point, self.points[-1])
        if delta > GAP:
            raise RuntimeError('定位跳变，未覆盖原路线。请沿地面正常行走')
        if delta < (.25 if final else STEP):
            return
        if len(self.points) >= LIMIT:
            raise RuntimeError('本条路线过长，请分段录制')
        self.points.append(point)
        self.metres += delta
        if self.metres >= self.next_check:
            self.checks.append(dict(index=len(self.points)-1, pose=[*point, float(pose[2])],
                                    anchor=self.tracker.snapshot()))
            self.next_check += INTERVAL

    def finish(self):
        data = dict(version=1, origin=self.tracker.anchor(), points=self.points, checks=self.checks)
        validate(data)
        return data


class Follow:
    """只在依次走到录制位置附近时，用该处小地图纠偏，避免折返时提前匹配。"""
    def __init__(self, tracker, route):
        self.tracker, self.route = tracker, route
        self.index = self.used = 0
        self.tried = -1

    def update(self, pose):
        if pose is None:
            return None
        pts = self.route['points']
        near = range(self.index, min(self.index+5, len(pts)))
        i = min(near, key=lambda j: dist(pts[j], pose[:2]))
        if dist(pts[i], pose[:2]) < 3:
            self.index = i
        checks = self.route['checks']
        if self.used < len(checks):
            item = checks[self.used]
            gap = item['index'] - self.index
            if gap < -4:
                raise RuntimeError('路线校正点未能确认，已停止，避免偏离采集路线')
            if abs(gap) <= 3 and self.index != self.tried and dist(item['pose'][:2], pose[:2]) < 3.5:
                self.tried = self.index
                fixed = self.tracker.correct(item['anchor'], item['pose'])
                if fixed is not None:
                    self.used += 1
                    return fixed
        return pose
