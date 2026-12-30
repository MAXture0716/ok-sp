"""自动采集计划的边界：坐标/路径只是候选，实时靠近只记录到访。"""
from math import dist, isfinite


def checked_path(result, start, target, unit, radius, max_metres):
    """验证导航器输出的实际折线；不能用返回的估算长度代替。"""
    if result is None:
        return None, 'map_unavailable'
    if not isinstance(result,dict):
        return None, 'invalid_path'
    if not result.get('path'):
        return None, result.get('reason', 'no_path')
    # 目前没有可核验的跨层动作执行器，不能把垂直连接画成平面步行。
    if result.get('reason') == 'portal_graph_ok' or any(
        str(risk).startswith(('start_z_projected', 'approach_outside_pickup', 'approach_dz_too_high', 'unverified_portal'))
        for risk in (result.get('risks') or ())
    ):
        return None, 'unverified_height_or_endpoint'
    try:
        points = tuple(tuple(p) for p in result['path'])
        if (not points or not isfinite(unit) or unit <= 0
                or any(len(p) != 2 or not all(map(isfinite,p)) for p in points)):
            return None, 'invalid_path'
        snap = result.get('snapped_start_m')
        if snap is not None and (not isfinite(snap) or snap > 2):
            return None, 'start_snap_too_far'
        if dist(points[0],start)*unit > .1:
            return None, 'start_mismatch'
        if dist(points[-1],(target['u'],target['v']))*unit > radius+1e-6:
            return None, 'endpoint_outside_radius'
        metres = sum(dist(a,b)*unit for a,b in zip(points,points[1:]))
        if metres > max_metres:
            return None, 'path_exceeds_limit'
        return points, 'ok'
    except (TypeError, ValueError, OverflowError):
        return None, 'invalid_path'


def remaining_targets(pending, visits):
    """到访或已有最终失败记录的点不再加入下一批；失败入口不会耗尽全部目标。"""
    attempted = {str(visit[1]) for visit in visits}
    seen = set()
    result = []
    for point in pending:
        key = str(point['id'])
        if key not in attempted and key not in seen:
            seen.add(key)
            result.append(point)
    return result


def covered_ids(plans):
    return {str(leg.target['id']) for plan in plans
            for candidate in (plan.candidate,*plan.alternatives) for leg in candidate.legs}
