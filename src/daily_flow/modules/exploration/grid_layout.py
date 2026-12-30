"""电网资料里的核心、底座和宝箱相对位置。纯几何复核，不能证明现场状态、可达或免费。"""
from dataclasses import dataclass
from math import cos, dist, isfinite, radians, sin

Point = tuple[float, float, float]


@dataclass(frozen=True)
class Layout:
    core: Point
    pedestal: Point
    seated: Point
    chest_frame: Point
    light: Point


def _number(x) -> float:
    if type(x) not in (int, float) or not isfinite(x):
        raise ValueError('无效坐标')
    return float(x)


def _point(obj) -> Point:
    return _number(obj['X']), _number(obj['Y']), _number(obj['Z'])


def _yaw(rotation) -> float:
    if _number(rotation['Pitch']) or _number(rotation['Roll']):
        raise ValueError('只支持水平旋转')
    return radians(_number(rotation['Yaw']))


def _rotate(point: Point, angle: float) -> Point:
    x, y, z = point
    c, s = cos(angle), sin(angle)
    return x*c - y*s, x*s + y*c, z


def _inside(point: Point, condition) -> bool:
    """按判定盒自己的朝向投影，拒绝边界和反向判定。"""
    if condition['CheckInsideOrOutside'] is not True:
        return False
    delta = tuple(a-b for a, b in zip(point, _point(condition['Center'])))
    local = _rotate(delta, -_yaw(condition['Rotation']))
    return all(abs(a) < b for a, b in zip(local, _point(condition['BoxExtent'])))


def _role(objects, key):
    obj, = (o for o in objects if any(a.get('LogicKey') == 'LogicEvent_' + key for a in o['Actions']))
    return obj


def _positive(value) -> int:
    if type(value) is not int or value <= 0:
        raise ValueError('无效对象编号')
    return value


def unlock_pair(record) -> tuple[int, int] | None:
    """按关联表观察到的十进制后两位拆分。返回值仍需核对容器、对象和空间位置。"""
    if not isinstance(record, dict) or type(record.get('CollectUnlockType')) is not int or record['CollectUnlockType'] != 2:
        return None
    param = record.get('UnlockParam')
    if not isinstance(param, list) or len(param) != 1:
        return None
    key = param[0]
    if (not isinstance(key, str) or not 3 <= len(key) <= 18 or not key.isascii()
            or not key.isdecimal() or key.startswith('0') or key.endswith('00')):
        return None
    return divmod(int(key), 100)


def _assembly(container, event):
    """电网和电门共有的单核心几何检查。事件和独立参考物由各调用方核实。"""
    objects = container['PuzzleObjects']
    if len(objects) != 4 or len({_positive(o['PuzzleObjectID']) for o in objects}) != 4:
        return None
    core = _role(objects, 'BatteryPlaceInPedestalLegal')
    socket = _role(objects, 'BatteryPedestalEnterCheckLegal')
    frame = _role(objects, event)
    light = _role(objects, 'LightOn')
    if len({o['PuzzleObjectID'] for o in (core, socket, frame, light)}) != 4:
        return None
    if core['FinishStateConfigValid'] is not True:
        return None
    seated = _point(core['ObjectFinishRelativeLocation'])
    ranges = [c for c in core['Conditions'] if c['IdentityName'] == 'Range']
    if len(ranges) != 2 or not all(_inside(seated, c) for c in ranges):
        return None
    base = _point(socket['ObjectRelativeLocation'])
    # 完成态要在底座上方，两个范围盒均须覆盖底座中心的平面坐标。
    if base[2] >= seated[2] or not all(_inside((*base[:2], seated[2]), c) for c in ranges):
        return None
    ox, oy, oz = _point(container['Location'])
    angle = _yaw(container['Rotation'])

    def world(point):
        x, y, z = _rotate(point, angle)
        out = ox+x, oy+y, oz+z
        if not all(isfinite(v) for v in out):
            raise ValueError('世界坐标溢出')
        return out

    start = _point(core['ObjectRelativeLocation'])
    if any(_inside(start, c) for c in ranges):
        return None
    points = (world(start), world(base), world(seated), world(_point(frame['ObjectRelativeLocation'])),
              world(_point(light['ObjectRelativeLocation'])))
    return (core, socket, frame, light), points


def locate(record, container, *, frame_tolerance: float) -> Layout | None:
    """调用方须先核对同版唯一容器。仅匹配单核心电网。未知规则仍须另行审查。"""
    try:
        pair = unlock_pair(record)
        if not pair:
            return None
        instance, target = pair
        if _positive(container['InstanceID']) != instance:
            return None
        assembly = _assembly(container, 'ChestFrameActive')
        if not assembly:
            return None
        roles, points = assembly
        if roles[3]['PuzzleObjectID'] != target:
            return None
        # 以独立收集点的平面坐标复核旋转和关联。容差由调用方按资料精度给出（世界单位）。
        reference = _number(record['PosX']), _number(record['PosY'])
        if dist(points[3][:2], reference) >= _number(frame_tolerance):
            return None
        return Layout(*points)
    except (KeyError, TypeError, AttributeError, ValueError, OverflowError):
        return None
