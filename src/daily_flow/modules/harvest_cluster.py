"""自动规划采集簇：按材料把传送点附近的采集物聚类，并规划一次传送后的连续走访路线。"""
from dataclasses import dataclass
from math import hypot, isfinite

from src.daily_flow.modules import harvest_nav, harvest_tour


@dataclass(frozen=True)
class PlannerConfig:
    reach_m: float = 50.0
    cluster_radius_m: float = 18.0
    cluster_z_m: float = 6.0
    visit_radius_m: float = 2.0
    max_walk_m: float | None = None
    min_cluster_size: int = 1


@dataclass(frozen=True)
class ClusterLeg:
    target: dict
    start_uv: tuple
    path_uv: tuple
    approach_uv: tuple
    distance_m: float


@dataclass(frozen=True)
class ClusterCandidate:
    entrance: dict
    entrance_pos: tuple
    legs: tuple
    skipped: tuple
    total_walk_m: float
    teleport_distance_m: float


@dataclass(frozen=True)
class ClusterPlan:
    cluster_id: str
    members: tuple
    candidate: ClusterCandidate
    alternatives: tuple


def _horizontal(a, b):
    return hypot(a['x'] - b['x'], a['y'] - b['y']) / 100.0


def _separation(a, b):
    return hypot(hypot(a['x'] - b['x'], a['y'] - b['y']), a['z'] - b['z']) / 100.0


def _mean_z(points):
    return sum(p['z'] for p in points) / len(points) / 100.0


def cluster_points(points, radius_m=12.0, z_tol_m=6.0, check=lambda: None):
    """平均连接聚类：同一片、同高度带的材料点归为一簇。"""
    clusters = [[p] for p in sorted(points, key=lambda p: (str(p.get('id')), p.get('x', 0), p.get('y', 0)))]
    while len(clusters) > 1:
        check()
        best = None
        for i in range(len(clusters)):
            a = clusters[i]
            for j in range(i + 1, len(clusters)):
                b = clusters[j]
                if abs(_mean_z(a) - _mean_z(b)) > z_tol_m:
                    continue
                avg = sum(_horizontal(p, q) for p in a for q in b) / (len(a) * len(b))
                if avg <= radius_m and (best is None or avg < best[0]):
                    best = (avg, i, j)
        if best is None:
            break
        _, i, j = best
        clusters[i].extend(clusters[j])
        del clusters[j]
    clusters.sort(key=lambda c: (-len(c), str(c[0].get('id'))))
    return clusters


def _plan_one(cluster, ports, cfg, query, cache, check):
    candidates = []
    for entrance, pos in ports:
        check()
        if not any(_separation(p, entrance) <= cfg.reach_m for p in cluster):
            continue
        initial = {}
        skipped = []
        for point in cluster:
            if _separation(point, entrance) > cfg.reach_m:
                skipped.append((point, 'outside_reach'))
                continue
            check()
            res = query(pos, entrance['z'], point, cfg.visit_radius_m, cache)
            check()
            if res and res.get('path'):
                distance = res.get('distance_m')
                if distance is None:
                    distance = harvest_nav.length(res['path'])
                if distance > cfg.reach_m:
                    skipped.append((point, 'path_exceeds_reach'))
                else:
                    initial[point['id']] = (point, res)
            else:
                skipped.append((point, (res or {}).get('reason', 'no_path')))
        if not initial:
            continue
        remaining = dict(initial)
        legs = []
        current_uv, current_z = pos, entrance['z']
        total = 0.0
        while remaining:
            best = None
            failed = {}
            for pid, (point, res) in remaining.items():
                if current_uv is pos and current_z == entrance['z']:
                    result = res
                else:
                    check()
                    result = query(current_uv, current_z, point, cfg.visit_radius_m, cache)
                    check()
                if result and result.get('path'):
                    distance = result.get('distance_m')
                    if distance is None:
                        distance = harvest_nav.length(result['path'])
                    if distance > cfg.reach_m:
                        failed[pid] = (point, 'path_exceeds_reach')
                        continue
                    if cfg.max_walk_m is not None and total + distance > cfg.max_walk_m:
                        failed[pid] = (point, 'cluster_walk_limit')
                        continue
                    if best is None or distance < best[0]:
                        best = (distance, pid, point, result)
                else:
                    failed[pid] = (point, (result or {}).get('reason', 'no_path'))
            if best is None:
                for pid, (point, reason) in failed.items():
                    skipped.append((remaining.pop(pid)[0], reason))
                break
            distance, pid, point, result = best
            path = tuple(result['path'])
            approach = tuple(result.get('approach_uv') or path[-1])
            legs.append(ClusterLeg(point, current_uv, path, approach, float(distance)))
            total += float(distance)
            remaining.pop(pid)
            current_uv = approach
            z = result.get('approach_z_cm')
            current_z = z if isinstance(z,(int,float)) and isfinite(z) else point['z']
        if legs:
            teleport_distance = min(_separation(leg.target, entrance) for leg in legs)
            candidates.append(ClusterCandidate(
                entrance, pos, tuple(legs), tuple(skipped), round(total, 3),
                round(teleport_distance, 3)))
    candidates.sort(key=lambda c: (-len(c.legs), c.teleport_distance_m, c.total_walk_m))
    if not candidates:
        return None
    return candidates[0], tuple(candidates[1:])


def plan_clusters(points, ports, config=None, query=None, *, check=lambda: None):
    """对材料点聚类、逐簇选传送入口与访问顺序。返回按 (目标数降序, 传送距离, 总路程) 排好的 ClusterPlan。"""
    cfg = config or PlannerConfig()
    if cfg.reach_m <= 0 or cfg.cluster_radius_m <= 0 or cfg.cluster_z_m < 0 or cfg.visit_radius_m <= 0:
        raise ValueError('簇规划参数无效')
    if cfg.min_cluster_size < 1 or (cfg.max_walk_m is not None and cfg.max_walk_m <= 0):
        raise ValueError('簇规划参数无效')
    clean = []
    seen = set()
    for point in points:
        if not all(isinstance(point.get(k), (int, float)) and isfinite(float(point[k]))
                   for k in ('x', 'y', 'z')):
            continue
        key = str(point.get('id', ''))
        if key in seen:
            continue
        seen.add(key)
        clean.append(point)
    points = clean
    if query is None:
        def query(start_uv, start_z, target, radius, cache):
            key = (round(float(start_uv[0]), 2), round(float(start_uv[1]), 2),
                   round(float(start_z), 1), str(target.get('id', '')), round(float(radius), 2))
            if key in cache:
                return cache[key]
            result = harvest_nav.plan_auto(start_uv, target, start_z, radius)
            path, reason = harvest_tour.checked_path(
                result, start_uv, target, harvest_nav.UNIT, radius, cfg.reach_m+2)
            if path is None:
                result = {'path': None, 'reason': reason}
            else:
                result = {**result, 'path': path, 'approach_uv': path[-1]}
            cache[key] = result
            return result
    cache = {}
    groups = cluster_points(points, cfg.cluster_radius_m, cfg.cluster_z_m, check)
    plans = []
    for index, group in enumerate(groups):
        check()
        if len(group) < cfg.min_cluster_size:
            continue
        found = _plan_one(group, ports, cfg, query, cache, check)
        if found is None:
            continue
        best, alternatives = found
        plans.append(ClusterPlan(f'cluster_{index:02d}', tuple(group), best, alternatives))
    plans.sort(key=lambda p: (-len(p.candidate.legs), p.candidate.teleport_distance_m,
                              p.candidate.total_walk_m, p.cluster_id))
    return plans
