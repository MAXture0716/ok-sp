"""单区巡宝的下一站建议（#190）。只比较已核实的正向轨迹，不发输入或写进度。"""
from dataclasses import dataclass
from math import isfinite
from typing import TYPE_CHECKING

from src.daily_flow.frame_gate import _stamp_problem
from src.daily_flow.modules.exploration.resource_compat import check_route_compatibility
from src.daily_flow.modules.exploration.resource_schema import LoadedMapResource
from src.daily_flow.modules.exploration.route import (
    DEFAULT_CONNECT_TOLERANCE_PX,
    DEFAULT_MAX_STEP_PX,
    MapResourceRef,
    Route,
    RouteStop,
    point_distance,
)

if TYPE_CHECKING:
    from src.daily_flow.modules.exploration.locate import Fix


@dataclass(frozen=True)
class ChestLeg:
    """终点是录制轨迹中的采样点。到达后仍须重新定位并单独核对箱子。"""
    route_id: str
    stop: RouteStop
    distance_px: float
    points: tuple[tuple[float, float], ...]


def _first_stop(route, position, verified, blocked, excluded):
    tolerance = min(DEFAULT_CONNECT_TOLERANCE_PX, route.connect_tolerance_px)
    distance = point_distance(position, route.start)
    if distance > tolerance:
        return None
    segments = {s.segment_id: s for s in route.segments}
    stops = {}
    for stop in route.stops:
        if stop.action == 'waypoint':
            continue
        segment = segments.get(stop.segment_id)
        i = stop.point_index
        if segment is None or i is None or not 0 <= i < len(segment.points):
            return None
        if point_distance(segment.points[i], (stop.u, stop.v)) > tolerance:
            return None
        stops.setdefault((segment.segment_id, i), []).append(stop)

    points = [route.start.xy]
    for segment in route.segments:
        key = (route.route_id, segment.segment_id)
        if key not in verified or key in blocked:
            return None
        for i, point in enumerate(segment.points):
            step = point_distance(points[-1], point)
            if step > (tolerance if i == 0 else DEFAULT_MAX_STEP_PX):
                return None
            distance += step
            if step:
                points.append(point.xy)
            here = stops.get((segment.segment_id, i), ())
            if not here:
                continue
            # 同点有多个动作、需暂停或观察时，不能自行跨过。
            if len(here) != 1 or here[0].action != 'chest_interact':
                return None
            stop = here[0]
            if (route.route_id, stop.stop_id) not in excluded:
                return ChestLeg(route.route_id, stop, distance, tuple(points))
    return None


def next_chest(
    routes: tuple[Route, ...],
    loaded: LoadedMapResource | None,
    resource: MapResourceRef,
    fix: 'Fix',
    *,
    epoch: int,
    after_stamp: float | None,
    verified: set[tuple[str, str]],
    blocked: set[tuple[str, str]],
    excluded: set[tuple[str, str]],
    pending_review: bool,
) -> ChestLeg | None:
    """由调用方传入本轮新定位和已核验的同区路线，按起点到停靠点的累计路程选站。

    verified / blocked 用 (路线 ID, 段 ID)，excluded 用 (路线 ID, 停靠点 ID)。
    这些集合须来自当前版本的路线，路线有改动时由调用方作废。存在未核验操作时整轮停。
    不从轨迹中途吸附、不反向推断可达性、不跨路线拼接。返回值不构成移动许可。
    """
    if loaded is None or pending_review is not False or fix.confirmed is not True:
        return None
    if after_stamp is not None and _stamp_problem(after_stamp, None):
        return None
    if fix.epoch != epoch or _stamp_problem(fix.stamp, after_stamp):
        return None
    position = fix.position
    if position is None or len(position) != 2 or not all(isfinite(x) for x in position):
        return None
    if len({r.route_id for r in routes}) != len(routes):
        return None
    choices = []
    for route in routes:
        if route.resource != resource or not check_route_compatibility(route, loaded).can_move:
            continue
        leg = _first_stop(route, position, verified, blocked, excluded)
        if leg is not None:
            choices.append(leg)
    return min(choices, key=lambda leg: (leg.distance_px, leg.route_id), default=None)
