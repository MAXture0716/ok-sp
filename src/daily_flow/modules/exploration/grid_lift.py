"""北教堂区电网升跃装置。只读提示，不能证明上层到达或电网解除。"""
from dataclasses import dataclass
from math import dist

import numpy as np

from . import grid_distance, hook_sight


@dataclass(frozen=True)
class LiftSight:
    target_id: str
    metres: int
    x: float
    y: float


def read_prompt(frame: np.ndarray, ocr) -> tuple[float, float] | None:
    """读取 1080p 画面中唯一升跃标记的中心像素。不能单独用来授权按键。"""
    if (not isinstance(frame, np.ndarray) or frame.dtype != np.uint8
            or frame.shape not in ((1080, 1920, 3), (1080, 1920, 4))):
        return None
    a = frame[:, :, :3]
    targets = hook_sight._targets(a)
    if len(targets) != 1:
        return None
    point, = targets
    x, y = round(point.x), round(point.y)
    if not (51 <= x <= 1861 and 70 <= y <= 1055):
        return None
    if np.count_nonzero(a[y-3:y+4, x-3:x+4].min(axis=2) > 203) < 8:
        return None
    # 同样的菱形也用于钩索。四字名称对应的按键比钩索更靠左。
    crops = [a[y-66:y-45, x-47:x-26], a[y-70:y-41, x-25:x+59], a[y-70:y-40, x-51:x+59]]
    raw = ocr.ocr(crops, det=False)
    if (not isinstance(raw, (tuple, list)) or len(raw) != 1
            or not isinstance(raw[0], (tuple, list)) or len(raw[0]) != 3):
        return None
    key, label, line = raw[0]
    # 整行 OCR 偶尔丢掉方框中的 F，独立按键裁剪仍须确认 F。
    if (hook_sight._exact(key, ('F',), .95)
            and hook_sight._exact(label, ('升跃装置',), .9)
            and hook_sight._exact(line, ('F升跃装置', 'F 升跃装置', '升跃装置'), .9)):
        return point.x, point.y
    return None


def observe(task, gate, *, client_size, target_id: str, identify, check) -> LiftSight | None:
    """持有窗口租约并停步后，复核同一对画面上的标记与任务距离。

    identify 独立核对探索页面、北教堂区装置位置和唯一目标。check 在接管、停止或窗口变化时抛出异常。
    坐标相对归一化画面左上角。证据不足返回 None，不操作游戏或修改进度。
    """
    points = []

    def with_lift(frame):
        found = identify(frame)
        check()
        if not isinstance(found, str) or found != target_id:
            return None
        point = read_prompt(frame, task.executor.ocr_lib('default'))
        if point is None or (points and dist(points[-1], point) > 4):
            return None
        points.append(point)
        return found

    reading = grid_distance.observe(task, gate, client_size=client_size, target_id=target_id,
                                    identify=with_lift, check=check)
    if reading is None or not 7 <= reading.metres <= 16:
        return None
    return LiftSight(reading.target_id, reading.metres, *points[-1])
