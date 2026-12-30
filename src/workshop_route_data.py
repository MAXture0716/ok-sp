"""工坊采集路线 v2。只交换玩家走出的坐标和有限的动作，不携带定位图或原始输入。"""
from math import dist, isfinite
import re

from src.daily_flow.modules import atlas_points
from src.daily_flow.modules.gather_route import GAP, GENERIC, LIMIT

SUPPORTED_VERSION = atlas_points.pack.SUPPORTED_VERSION
FIELDS = {'map_version', 'material', 'destination', 'line_number', 'start_world_xy',
          'atlas_heading', 'points', 'actions'}
DURATIONS = {'jump': 1200, 'sprint': 10000}


def _number(value):
    return type(value) in (int, float) and abs(value) < 1e7 and isfinite(value)


def _pair(point, bound=100000):
    return (isinstance(point, list) and len(point) == 2
            and all(_number(n) and abs(n) < bound for n in point))


def _label(value, maximum):
    return (isinstance(value, str) and 0 < len(value) <= maximum and value.strip() == value
            and value.isprintable() and not re.search(r'[<>/\\]|^[a-zA-Z]:|^\.{1,2}$', value))


def validate(data):
    """客户端预览、导入、选用和作者投稿共用；工作坐标为厘米，局部点为米。"""
    if not isinstance(data, dict) or set(data) != FIELDS:
        raise ValueError('采集路线字段不完整或含有不支持的内容')
    if data['map_version'] != SUPPORTED_VERSION:
        raise ValueError('路线使用的地图版本不匹配，请使用相同版本的地图资料')
    if not (_label(data['material'], 48) and _label(data['destination'], 160)
            and type(data['line_number']) is int and 1 <= data['line_number'] <= 99999
            and _pair(data['start_world_xy'], 1e7) and _number(data['atlas_heading'])
            and -180 <= data['atlas_heading'] < 180):
        raise ValueError('材料、起点或朝向无效')
    points = data['points']
    if (not isinstance(points, list) or not 3 <= len(points) <= LIMIT
            or not all(map(_pair, points)) or dist(points[0], (0, 0)) > .5
            or any(dist(a, b) > GAP for a, b in zip(points, points[1:]))):
        raise ValueError('采集路点过少、过多或不连续')
    if not isinstance(data['actions'], list) or len(data['actions']) > 1024:
        raise ValueError('路线动作过多或格式不正确')
    last = 0
    for event in data['actions']:
        if not isinstance(event, list) or len(event) != 5:
            raise ValueError('路线动作格式不正确')
        index, name, x, y, ms = event
        if not (type(index) is int and last <= index < len(points)
                and isinstance(name, str) and name in DURATIONS
                and _pair([x, y]) and dist((x, y), points[index]) <= 1.5
                and type(ms) is int and 1 <= ms <= DURATIONS[name]):
            raise ValueError('路线动作、位置或按住时长无效')
        last = index
    return data


def portable(record):
    """从已校验的本地录制构建全新的数据对象，不把未知字段带到工坊。"""
    if 'map_version' in record:
        return validate(record)
    start = record.get('start_world_xyz')
    heading = record.get('atlas_heading')
    if (record.get('version') != 2 or not isinstance(start, list) or len(start) != 3
            or not _number(heading)):
        raise ValueError('这条路线没有完整的地图起点，请用「录制社区路线」重录后分享')
    from src.daily_flow.modules.gather_motion import Actions
    actions = [[i, name, *pos, min(DURATIONS[name], max(1, round(seconds*1000)))]
               for i, pos, name, seconds in Actions(record).queue]
    return validate(dict(map_version=SUPPORTED_VERSION, material=record['material'],
                         destination=record['destination'], line_number=record['line_number'],
                         start_world_xy=start[:2], atlas_heading=(heading+180) % 360-180,
                         points=record['points'], actions=actions))
