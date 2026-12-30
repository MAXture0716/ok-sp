"""用灯和电门的事件关联、独立场景门框的方向及位置复核单核心电门。"""
from dataclasses import dataclass
from math import ceil, cos, degrees, dist, floor, hypot, isfinite, radians, sin

from .grid_layout import Point, _assembly, _positive, _yaw


@dataclass(frozen=True)
class Frame:
    center: Point
    yaw: float  # 门框横梁在水平面的方向，角度制


@dataclass(frozen=True)
class Gate:
    core: Point
    pedestal: Point
    seated: Point
    gate: Point
    light: Point
    yaw: float


def _event(obj, name):
    action, = (a for a in obj['Actions'] if a.get('LogicKey') == 'LogicEvent_' + name)
    return _positive(action['ActionID'])


def _state(obj, value):
    condition, = (c for c in obj['Conditions'] if c['IdentityName'] == 'State'
                  and type(c.get('TargetState')) is int and c['TargetState'] == value)
    return _positive(condition['ConditionID'])


def _linked(container, roles):
    core, socket, gate, light = roles
    # 条件和动作编号各自独立。重复编号或多个触发源都不能建立唯一联系。
    for field, key in (('Actions', 'ActionID'), ('Conditions', 'ConditionID')):
        ids = [_positive(item[key]) for obj in roles for item in obj[field]]
        if len(ids) != len(set(ids)):
            return False
    power = _event(light, 'LightOn')
    move = _event(gate, 'GateStartMove')
    rules = {}
    for rule in container['Rules']:
        actions = tuple(rule['ActionIDs'])
        conditions = tuple(rule['ConditionIDs'])
        if any(type(n) is not int for n in actions + conditions):
            return False
        for a in actions:
            if a in (power, move):
                if a in rules or rule['Once'] is not False:
                    return False
                rules[a] = conditions, actions
    return rules == {
        power: ((_state(core, 7), _state(socket, 3)),
                (_event(socket, 'PedestalBePlacedLegal'), _event(core, 'BatteryPlaceInPedestalLegal'), power)),
        move: ((_state(light, 1),), (move,)),
    }


def match(container, frames: list[Frame]) -> Gate | None:
    """仅用于同场景、同版本、唯一容器。不能判定门开关、角色楼层或任何宝箱的归属。"""
    try:
        _positive(container['InstanceID'])
        assembly = _assembly(container, 'GateStartMove')
        if not assembly:
            return None
        roles, points = assembly
        if not _linked(container, roles):
            return None
        yaw = degrees(_yaw(container['Rotation']) + _yaw(roles[2]['ObjectRelativeRotation']))
        if not isfinite(yaw):
            return None
        # 该款门框装配误差不到 15 个世界单位。先排除重合门框，再比横梁方向。
        frame, = (f for f in frames if dist(points[3], f.center) < 15)
        if not isfinite(frame.yaw) or abs((frame.yaw-yaw+90) % 180 - 90) >= 2:
            return None
        return Gate(*points, yaw % 360)
    except (KeyError, TypeError, AttributeError, ValueError, OverflowError):
        return None


def barrier_columns(gate: Gate, *, origin: tuple[float, float], cell: float,
                    half_width: float, thickness: float, height: float):
    """生成待核实门扇占用的碰撞列。原点为局部栅格 (0, 0) 的世界平面坐标。

    尺寸由同版门框给出。返回新列，供调用方按当前观测临时合并到 Patch，
    不改动静态场景。若现场确认通行，按原始碰撞列重建即可。
    """
    x, y, z = gate.gate
    ox, oy = origin
    if not all(type(n) in (float, int) and isfinite(n) for n in
               (x, y, z, gate.yaw, ox, oy, cell, half_width, thickness, height)):
        raise ValueError('电门位置或范围无效')
    if min(cell, half_width, thickness, height) <= 0 or not isfinite(z + height):
        raise ValueError('门框尺寸无效')
    radius = hypot(half_width, thickness / 2) / cell
    cx, cy = (x-ox)/cell, (y-oy)/cell
    if not (radius <= 128 and max(abs(cx), abs(cy)) < 1e7):
        raise ValueError('超出局部栅格范围')
    angle = radians(gate.yaw)
    c, s = cos(angle), sin(angle)
    along, normal = half_width / cell, thickness / (2*cell)
    # 分离轴检查。只测中心点会漏过夹在两列之间的薄门，斜门还需检查横梁轴和法线。
    dx = abs(c)*along + abs(s)*normal + .5
    dy = abs(s)*along + abs(c)*normal + .5
    edge = .5*(abs(c)+abs(s))
    spans = {}
    for i in range(ceil(cx-dx), floor(cx+dx)+1):
        for j in range(ceil(cy-dy), floor(cy+dy)+1):
            u, v = i-cx, j-cy
            if abs(c*u+s*v) <= along+edge and abs(c*v-s*u) <= normal+edge:
                spans[i, j] = [(z, z+height, False)]
    return spans
