"""仅从用户本机读取地图规划路线；不随包分发点位、底图或轨迹。"""
from dataclasses import dataclass
from hashlib import sha256
from itertools import pairwise
import json
from math import ceil, dist, isfinite
from pathlib import Path

from src.daily_flow.modules import atlas_points, harvest_cluster, harvest_tour

SOURCE = atlas_points.ROOT.parent / 'harvest_lines.json'
CONFIG_ROOT = atlas_points.ROOT.parent.parent
MAX_BYTES = 16 * 1024 * 1024
MAX_LINES = 256
MAX_STOPS = 256
RADIUS = 1.5
PREFIX = '地图选线 · '


@dataclass(frozen=True)
class Catalog:
    lines: dict
    combos: dict
    digest: str

    def options(self):
        return [*self.combos, *self.lines]


def _unique(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError('地图路线有重复字段')
        result[key] = value
    return result


def _name(value):
    return isinstance(value, str) and 0 < len(value) <= 80 and value.strip() == value and value.isprintable()


def _path(raw):
    return (isinstance(raw, list) and 0 < len(raw) <= 50000
            and all(isinstance(p, list) and len(p) == 2
                    and all(type(v) in (int, float) and isfinite(v) for v in p)
                    for p in raw))


def catalog(source=None, *, root=None):
    source = SOURCE if source is None else Path(source)
    root = CONFIG_ROOT if root is None else Path(root)
    try:
        if not source.exists() and not source.is_symlink():
            raise ValueError('缺少本机地图路线 JSON，请导入有权使用的资料后重启')
        try:
            atlas_points.checked_file(root, source, MAX_BYTES)
        except ValueError:
            raise ValueError('本机地图路线文件不可用，未启动采集') from None
        with source.open('rb') as stream:
            raw = stream.read(MAX_BYTES+1)
        if len(raw) > MAX_BYTES:
            raise ValueError('地图路线文件超过大小上限')
        try:
            data = json.loads(raw.decode('utf-8-sig'), object_pairs_hook=_unique)
        except (json.JSONDecodeError, UnicodeError):
            raise ValueError('地图路线 JSON 无法解析，未启动采集') from None
        if not isinstance(data, dict) or set(data) != {'map_version', 'lines', 'combos'}:
            raise ValueError('地图路线格式无效')
        if data['map_version'] != atlas_points.pack.SUPPORTED_VERSION:
            raise ValueError('地图路线与当前地图版本不匹配')
        lines, combos = data['lines'], data['combos']
        if (not isinstance(lines, dict) or not 0 < len(lines) <= MAX_LINES
                or not isinstance(combos, dict) or len(combos) > MAX_LINES
                or set(lines) & set(combos)):
            raise ValueError('地图路线或组合目录无效')
        for name, row in lines.items():
            if (not _name(name) or not isinstance(row, dict)
                    or set(row) not in ({'entry','material','stops'}, {'entry','material','stops','link'})
                    or not _name(row['entry']) or not _name(row['material'])):
                raise ValueError('地图路线信息无效')
            stops = row['stops']
            if (not isinstance(stops, list) or not 0 < len(stops) <= MAX_STOPS
                    or any(not isinstance(stop, list) or len(stop) != 2
                           or not _name(stop[0]) or not _path(stop[1]) for stop in stops)):
                raise ValueError('地图路线点位或路径无效')
            if 'link' in row:
                link = row['link']
                if (not isinstance(link, dict) or set(link) != {'from', 'path'}
                        or not _name(link['from']) or link['from'] not in lines
                        or link['from'] == name or not _path(link['path'])):
                    raise ValueError('地图路线衔接无效')
        for name, items in combos.items():
            if (not _name(name) or not isinstance(items, list) or not 0 < len(items) <= MAX_LINES
                    or any(not _name(item) or item not in lines for item in items)):
                raise ValueError('地图路线组合无效')
        return Catalog(lines, combos, sha256(raw).hexdigest())
    except (OSError, TypeError, OverflowError, RecursionError):
        raise ValueError('本机地图路线文件不可用，未启动采集') from None


def selection(data, names):
    if not names:
        raise ValueError('请先勾选地图路线')
    if (not isinstance(names, list) or len(names)>2*MAX_LINES
            or any(not isinstance(name, str) for name in names)):
        raise ValueError('地图路线已更新，请重新勾选')
    expanded = []
    for name in names:
        if name in data.combos:
            expanded.extend(data.combos[name])
        elif name in data.lines:
            expanded.append(name)
        else:
            raise ValueError('地图路线已更新，请重新勾选')
    return list(dict.fromkeys(expanded))


def plans(data, names, ports, materials, unit):
    """整批核对当前入口、材料编号、折线连续与接近半径；未通过不得传送。"""
    from src.daily_flow.modules.harvest_walk import MAX_FOLLOW_POINTS

    entries = {str(p['id']): (p, pos) for p,pos in ports}
    targets = {name: {str(p['id']): p for p in points} for name,points in materials.items()}
    chosen = selection(data, names)
    declared = {name: data.lines[name]['link'] for name in chosen
                if 'link' in data.lines[name] and data.lines[name]['link']['from'] in chosen}
    sources = {link['from'] for link in declared.values()}
    if len(sources) != len(declared) or sources.intersection(declared):
        raise ValueError('地图路线衔接重复或包含循环，未移动')
    for name, link in declared.items():
        previous, row = data.lines[link['from']], data.lines[name]
        if previous['entry'] != row['entry'] or previous['material'] != row['material']:
            raise ValueError('路线衔接入口或材料不一致，未移动')
    # 只衔接去重后正好前后相邻的两条。倒选或中间隔着其他路线时各走自己的入口。
    links = {name: declared[name] for prev, name in pairwise(chosen)
             if name in declared and declared[name]['from'] == prev}
    merged = {link['from'] for link in links.values()}
    result, used = [], set()
    for name in chosen:
        if name in merged:
            continue
        row = data.lines[name]
        stops = row['stops']
        if name in links:
            link = links[name]
            previous = data.lines[link['from']]
            stops = previous['stops'] + [[stops[0][0], link['path']]] + stops[1:]
            name = link['from'] + ' → ' + name
        if row['entry'] not in entries:
            raise ValueError('地图路线传送入口已变化，未移动')
        entry, origin = entries[row['entry']]
        start, legs = origin, []
        for key, raw in stops:
            target = targets.get(row['material'], {}).get(key)
            if not target or key in used:
                raise ValueError('地图路线材料点已变化或重复，未移动')
            path, _ = harvest_tour.checked_path({'path':raw}, start, target, unit, RADIUS, 365)
            if not path or any(dist(a,b)*unit > 2 for a,b in zip(path,path[1:])):
                raise ValueError('地图路线不连续或终点不符，未移动')
            # Walker.follow 逐段向上取整。除首点外，给落点漂移 2 米和起点容差 0.1 米留位。
            metres = ((u*unit, -v*unit) for u, v in path)
            steps = sum(ceil(dist(a, b)) for a, b in pairwise(metres))
            if 1 + ceil(2 + .1) + steps > MAX_FOLLOW_POINTS:
                raise ValueError('地图路线点位或路径无效')
            legs.append(harvest_cluster.ClusterLeg(target,start,path,path[-1],
                                                  sum(dist(a,b)*unit for a,b in zip(path,path[1:]))))
            start = path[-1]
            used.add(key)
        candidate = harvest_cluster.ClusterCandidate(entry,origin,tuple(legs),(),
                                                     sum(l.distance_m for l in legs),0.)
        result.append(harvest_cluster.ClusterPlan(PREFIX+name,tuple(l.target for l in legs),candidate,()))
    return result
