"""电网核心与底座的观测路线。只给候选站位，现场移动和交互仍由任务独立核实。"""
from dataclasses import dataclass
from math import hypot, isfinite

from .grid_layout import Layout, Point
from .terrain_walk import Patch


@dataclass(frozen=True)
class Approach:
    # 步行观察按底座至核心的顺序。末端存在遮挡时，停在外围复核，不进入未知区域。
    survey: tuple[Point, ...]
    excluded: int


def approach(patch: Patch, origin: tuple[float, float], layout: Layout, *, near: float, far: float,
             eye: float, above: float, avoid: set[tuple[int, int]], max_nodes: int,
             buffer: int = 0) -> Approach | None:
    """origin 是 (0, 0) 列的世界平面坐标。输入数据须已绑定同一地图版本。

    near、far 限定正常观察区间，above 是物体相对脚下地面的高度上限。
    buffer 以路径采样间隔计，仅在靠近核心的末段进入待查区域时额外退让。
    """
    if (type(buffer) is not int or buffer < 0 or not all(type(v) in (int, float) and isfinite(v)
                                                         for v in (*origin, *layout.core, *layout.seated))):
        return None
    ox, oy = origin

    def cell(point: Point) -> Point:
        # 只有步行节点位于格心。观测距离和视线使用物体在格内的真实位置。
        x, y, z = point
        return (x-ox)/patch.cell, (y-oy)/patch.cell, z

    def positions(target):
        return patch.viewpoints(target, near=near, far=far, eye=eye, above=above)

    core = cell(layout.core)
    seat = cell(layout.seated)
    if tuple(map(round, core[:2])) == tuple(map(round, seat[:2])):
        return None
    starts = positions(core)
    ends = {p for p in positions(seat) if p[:2] not in avoid}
    if not starts or not ends:
        return None
    path = patch.connect(starts, ends, max_nodes=max_nodes, avoid=avoid)
    if not path:
        return None
    # 只能截掉核心侧的一段。中途有待查区域时，不能直接连起两端。
    first = next((i for i, p in enumerate(path) if p[:2] not in avoid), len(path))
    if any(p[:2] in avoid for p in path[first:]):
        return None
    first += buffer if first else 0
    if first >= len(path):
        return None
    x, y, z = path[first]
    # 退让后重新查视线和高度。只允许退到近区半径之外的有限距离。
    if (not 0 < core[2]-z <= above or hypot(x-core[0], y-core[1])*patch.cell > far+near
            or not patch.visible((x, y, z+eye), core)):
        return None
    points = tuple((ox+x*patch.cell, oy+y*patch.cell, z) for x, y, z in reversed(path[first:]))
    return Approach(points, first)
