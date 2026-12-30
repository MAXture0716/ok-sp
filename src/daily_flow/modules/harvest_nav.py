"""只读取 AGY 的本地数据，不加载外部代码。坐标为原图像素，距离为米。"""
import csv
import json
from functools import lru_cache
from math import dist, inf
from zipfile import BadZipFile

import numpy as np

from src.daily_flow.modules import atlas_points, street_map

ROOT = atlas_points.ROOT.parent / 'AGY_三维地图与寻路研究'
UNIT = .390625
ERRORS = (OSError, ValueError, TypeError, KeyError, BadZipFile, EOFError, csv.Error)


@lru_cache(maxsize=1)
def floors():
    with (ROOT/'采集物楼层分类.csv').open(encoding='utf-8-sig', newline='') as file:
        rows = {}
        for r in csv.DictReader(file):
            key = r['material'], r['id']
            if key in rows:
                raise ValueError('楼层表点位重复')
            rows[key] = tuple(float(r[k]) for k in 'xyz'), r['label']
        return rows


def floor(p):
    try:
        entry = floors().get((p.get('name'), p.get('id')))
        if entry and dist(entry[0], tuple(p[k] for k in 'xyz')) < .1:
            return entry[1]
    except ERRORS:
        pass
    return None


@lru_cache(maxsize=1)
def load():
    data = ROOT/'data'
    meta = json.loads((data/'map_meta.json').read_text(encoding='utf8'))
    if (meta['downsample'] != 2 or meta['units_per_px'] != UNIT*100
            or meta['center_px'] != [3072,2048]
            or meta['center_world'] != [95852.190247,75424.949745]):
        raise ValueError('地图版本或比例不匹配')
    with np.load(data/'walkable_map.npz', allow_pickle=False) as f:
        cost, room = f['cost_map'], f['clearance_m']
    if cost.shape != (2048,3072) or room.shape != cost.shape:
        raise ValueError('地图栅格尺寸不匹配')
    cost[~(np.isfinite(cost) & (cost >= 1) & (room >= .6))] = inf
    return cost


def snap(cost, point):
    # 小范围吸附，首尾误差由实时定位补足。离道路太远时不强行规划。
    x,y = (round(t/2) for t in point)
    x0,y0 = max(0,x-13),max(0,y-13)
    ys,xs = np.nonzero(np.isfinite(cost[y0:y+14,x0:x+14]))
    if xs.size:
        xs,ys = xs+x0,ys+y0
        gaps = np.hypot(xs*2-point[0],ys*2-point[1])
        i = int(gaps.argmin())
        if gaps[i]*UNIT <= 10:
            return int(xs[i]),int(ys[i])


def route(cost, start, goal):
    if cost is None or dist(start,goal)*UNIT > 101:
        return ()
    a,b = snap(cost,start),snap(cost,goal)
    if a is None or b is None:
        return ()
    x,y = a
    dx,dy = b[0]-x,b[1]-y
    # 以起点为中心的奇数方阵，复用实时小地图的八方向、防切墙角搜索。
    r = max(abs(dx),abs(dy))+28
    tile = np.full((2*r+1,2*r+1),inf,np.float32)
    x0,y0 = max(0,x-r),max(0,y-r)
    sub = cost[y0:y+r+1,x0:x+r+1]
    i,j = y0-y+r,x0-x+r
    tile[i:i+sub.shape[0],j:j+sub.shape[1]] = sub
    axis = np.arange(-r,r+1)
    estimate = np.hypot(axis[None,:]-dx,axis[:,None]-dy)
    path = street_map._search(tile,estimate,estimate == 0)
    if not path:
        return ()
    return (start, *((2*(x+u-r),2*(y+v-r)) for v,u in path), goal)


def length(path):
    return sum(dist(p,q) for p,q in zip(path,path[1:]))*UNIT


def bends(path):
    """只取明显转折。贴近目标的末段始终交由实时避障。"""
    if len(path) < 3:
        return ()
    a,b = path[0],path[-1]
    span = dist(a,b)
    if span < 3/UNIT:
        return ()
    def deviation(i):
        x,y = path[i]
        return abs((x-a[0])*(b[1]-a[1])-(y-a[1])*(b[0]-a[0]))/span
    k = max(range(1,len(path)-1),key=deviation)
    if deviation(k)*UNIT < 2.5:
        return ()
    return bends(path[:k+1])+(path[k],)+bends(path[k:])


V3_ROOT = ROOT / 'v3'
V4_ROOT = ROOT / 'v4'


@lru_cache(maxsize=1)
def _v3():
    """懒加载 v3 离线地图；数据缺失时返回 None，由调用方回退 v1。"""
    if not (V3_ROOT / 'data' / 'grid_meta_v3.json').is_file():
        return None
    from src.daily_flow.modules import harvest_nav_v3
    return harvest_nav_v3.SilverMapNavV3(V3_ROOT)


def v3_available():
    try:
        return _v3() is not None
    except ERRORS:
        return False


@lru_cache(maxsize=1)
def _v4():
    """懒加载无录制路线依赖的 v4 地图；数据缺失时返回 None。"""
    if not (V4_ROOT / 'data' / 'grid_meta_v4.json').is_file():
        return None
    from src.daily_flow.modules import harvest_nav_v4
    return harvest_nav_v4.SilverMapNavV4(V4_ROOT)


def v4_available():
    try:
        return _v4() is not None
    except ERRORS:
        return False


def plan_v4(start_uv, target, start_z_cm, pickup_radius=2.0, allow_start_projection=False):
    """用不依赖录制走廊的 v4 地图规划；默认拒绝需要跨层起点投影的路径。"""
    try:
        from src.daily_flow.modules import harvest_nav_v4
        engine = _v4()
    except ERRORS:
        return None
    if engine is None:
        return None
    sx, sy = engine.map_to_world(float(start_uv[0]), float(start_uv[1]))
    try:
        # 接近点必须落在 pickup_radius 内；v4 默认再加 0.35m 会让末端多走一段
        # 资源中心方向的危险路，运行时用严格半径。
        cfg = harvest_nav_v4.NavV4Config(start_projection_enabled=bool(allow_start_projection),
                                         approach_extra_m=0.0)
        result = engine.find_collect_path(
            (sx, sy, float(start_z_cm)),
            (float(target['x']), float(target['y']), float(target['z'])),
            pickup_radius=float(pickup_radius), config=cfg)
    except ERRORS:
        return None
    risks = tuple(result.get('risks') or ())
    if result.get('ok') and not allow_start_projection and any(
            str(risk).startswith('start_z_projected') for risk in risks):
        return {'path': None, 'reason': 'start_z_projected_off_level', 'risks': risks}
    if not result.get('ok'):
        return {'path': None, 'reason': result.get('reason', 'unknown'), 'risks': risks}
    path = [(float(start_uv[0]), float(start_uv[1]))]
    path.extend((float(u), float(v)) for u, v in result.get('path_uv') or ())
    return {
        'path': tuple(path),
        'reason': result.get('reason', 'ok'),
        'distance_m': result.get('distance_m'),
        'snapped_start_m': result.get('snapped_start_m'),
        'approach_z_cm': (result.get('approach_xyz') or (result.get('path_xyz') or [[None,None,None]])[-1])[2],
        'risks': risks,
        'approach_uv': tuple(float(v) for v in (result.get('path_uv') or [()])[-1]) if result.get('path_uv') else None,
    }


def safe_landing(here, direction, unit):
    """按真实按键方向检查前方落地区域，拒绝桥外、水面与明显高差。"""
    try:
        nav = _v4()
        if nav is None:
            return False
        def cell(m):
            u = (here[0]+direction[0]*m)/unit
            v = -(here[1]+direction[1]*m)/unit
            return nav.is_walkable(*nav.map_to_world(u,v))
        start = cell(0)
        z = start.get('height_m')
        if z is None:
            return False
        for m in (0, .75, 1.5, 2., 2.5, 3.):
            info = cell(m) if m else start
            if (info.get('height_m') is None or abs(info['height_m']-z) > 1.2
                    or info.get('surface') in ('water','building_roof','airwall')
                    or info.get('obstacle_type') in ('water','building_roof','airwall_boundary','slope_or_cliff')):
                return False
            if m >= 2 and (not info['walkable'] or info.get('obstacle_type') == 'bridge_railing'):
                return False
        return True
    except ERRORS:
        return False


def plan_auto(start_uv, target, start_z_cm, pickup_radius=2.0):
    """自动规划簇路线使用的查询：优先 v4（无录制依赖）；v4 无路时用 v3 兜底。"""
    try:
        v4 = _v4()
    except ERRORS:
        v4 = None
    if v4 is not None:
        first = plan_v4(start_uv, target, start_z_cm, pickup_radius)
        if first is not None and first.get('path'):
            return first
        if v3_available():
            second = plan_v3(start_uv, target, start_z_cm, pickup_radius)
            if second is not None and second.get('path'):
                return {
                    **second,
                    'fallback': 'v3',
                    'v4_reason': (first or {}).get('reason', 'unavailable'),
                }
        return first
    return plan_v3(start_uv, target, start_z_cm, pickup_radius)


def _verified_portal_plan(engine, start_uv, start_xyz, target_xyz, pickup_radius):
    """只走显式 verified=true 的垂直连接：地面段网格规划 + 楼梯/电梯边 + 地面段。"""
    graph = engine.portal_graph
    edges = [edge for edge in graph.edges if edge.get('verified') is True]
    if not edges:
        return None
    best = None
    for edge in edges:
        if edge.get('gated') and not edge.get('verified'):
            continue
        if (edge.get('check_geometry') and hasattr(graph, 'geometry_edge_ok')
                and not graph.geometry_edge_ok(edge, engine)):
            continue
        a, b = graph.nodes.get(edge.get('a')), graph.nodes.get(edge.get('b'))
        if not a or not b:
            continue
        direction = edge.get('direction', 'both')
        pairs = ([(a, b), (b, a)] if direction == 'both' else
                 [(a, b)] if direction == 'up' else [(b, a)] if direction == 'down' else [])
        for entry, exit_ in pairs:
            entry_xyz, exit_xyz = entry['xyz_cm'], exit_['xyz_cm']
            first = engine.find_collect_path(start_xyz, entry_xyz, pickup_radius=2.0)
            if not first.get('ok') or not first.get('path_uv'):
                continue
            second = engine.find_collect_path(exit_xyz, target_xyz, pickup_radius=pickup_radius)
            if not second.get('ok') or not second.get('path_uv'):
                continue
            cost = ((first.get('distance_m') or 0.0) + (second.get('distance_m') or 0.0)
                    + float(edge.get('cost', 2.0)))
            if best is None or cost < best[0]:
                exit_uv = engine.world_to_map(exit_xyz[0], exit_xyz[1])
                points = [(float(start_uv[0]), float(start_uv[1]))]
                points.extend((float(u), float(v)) for u, v in first['path_uv'])
                points.append((float(exit_uv[0]), float(exit_uv[1])))
                points.extend((float(u), float(v)) for u, v in second['path_uv'])
                best = (cost, points, edge.get('kind', 'portal'))
    if best is None:
        return None
    return {'path': tuple(best[1]), 'reason': 'portal_graph_ok', 'distance_m': round(best[0], 2),
            'risks': (f'verified_portal:{best[2]}',)}


def plan_v3(start_uv, target, start_z_cm, pickup_radius=2.0):
    """用 v3 高度感知地图规划到采集物。数据不可用时返回 None。

    返回包含 path（原图像素折线，末点为资源附近接近点）与 reason 的字典；
    硬性高度不可达、无接近点等情况 path 为 None，调用方不应再回退直线试走。
    """
    try:
        engine = _v3()
    except ERRORS:
        return None
    if engine is None:
        return None
    sx, sy = engine.map_to_world(float(start_uv[0]), float(start_uv[1]))
    start_xyz = (sx, sy, float(start_z_cm))
    target_xyz = (float(target['x']), float(target['y']), float(target['z']))
    try:
        result = engine.find_collect_path(start_xyz, target_xyz, pickup_radius=float(pickup_radius))
    except ERRORS:
        return None
    if not result.get('ok'):
        try:
            via_portal = _verified_portal_plan(
                engine, start_uv, start_xyz, target_xyz, float(pickup_radius))
        except ERRORS:
            via_portal = None
        if via_portal is not None:
            return via_portal
        return {'path': None, 'reason': result.get('reason', 'unknown')}
    path = [(float(start_uv[0]), float(start_uv[1]))]
    path.extend((float(u), float(v)) for u, v in result.get('path_uv') or ())
    return {
        'path': tuple(path),
        'reason': result.get('reason', 'ok'),
        'distance_m': result.get('distance_m'),
        'snapped_start_m': result.get('snapped_start_m'),
        'approach_z_cm': (result.get('approach_xyz') or (result.get('path_xyz') or [[None,None,None]])[-1])[2],
        'risks': result.get('risks') or (),
        'approach_uv': tuple(float(v) for v in (result.get('path_uv') or [()])[-1]) if result.get('path_uv') else None,
    }
