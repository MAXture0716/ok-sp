"""北教堂区电网底座的只读复核。只报告送达迹象，不授权按键或登记奖励。"""
from dataclasses import dataclass
from math import dist

import cv2
import numpy as np

from . import grid_grip, liquid_grip


@dataclass(frozen=True)
class GridDelivery:
    target_id: str
    core_xy: tuple[int, int]


def _seated(a: np.ndarray) -> tuple[int, int] | None:
    # 限定西向近景，底座居中偏右，宝箱在最右侧。金色部分会转动，用外框和底座另行核实。
    h, s, v = cv2.split(cv2.cvtColor(a[300:843, 640:1536], cv2.COLOR_BGR2HSV))
    gold = (h >= 15) & (h < 36) & (s > 64) & (v > 168)
    mask = cv2.dilate(gold.astype(np.uint8), np.ones((7, 7), np.uint8))
    stats = cv2.connectedComponentsWithStats(mask)[2]
    candidates = [(640 + x + w // 2, 300 + y + height // 2)
                  for x, y, w, height, area in stats[1:].tolist()
                  if 75 <= w <= 135 and 65 <= height <= 135 and area >= 3000]
    if len(candidates) != 1 or dist(candidates[0], (1040, 640)) > 24:
        return None

    # 玻璃边框的顶边、两侧和底座下沿。独立核对铜色面板及右侧通电后的黄色接线。
    b, g, r = cv2.split(a[550:820, 920:1300].astype(np.float32))
    rim = (b > 145) & (b > g * 1.012) & (b >= r * .999) & (r > 99) & (g > 111)
    if (rim[3:27, 15:237].sum() < 900 or rim[8:180, 10:61].sum() < 800
            or rim[8:180, 213:240].sum() < 600 or rim[239:268, 10:291].sum() < 1700):
        return None
    copper = (r > b + 12) & (r > g + 14) & (b > g - 7) & (r < 155) & (r > 70)
    if copper[194:249, 18:288].sum() < 3500 or gold[435:469, 570:657].sum() < 220:
        return None
    return candidates[0]


def _chest_visible(a: np.ndarray) -> bool:
    # 刚松手时仍有红色电弧和蓝色屏障。二者消退后还要看到右侧宝箱的青色光效。
    b, g, r = cv2.split(a[414:750, 1590:1919].astype(np.int16))
    barrier = (b > r + 22) & (b > g + 13) & (b > 135)
    arc = (r > 135) & (r > b + 35) & (r > g + 48)
    light = (b > 130) & (g > 127) & (b > r + 26) & (g > r + 26)
    return bool(barrier.sum() < 5000 and arc.sum() < 450 and light[52:324, 50:].sum() > 8500)


def _walking(a: np.ndarray, ocr) -> bool:
    # 该视角任务文字消失后是暗色砖墙，直接查亮字残留。黑帧、纯色遮挡和 OCR 漏读不能证明任务结束。
    for crop in (a[408:439, 91:243], a[449:478, 91:230], a[540:565, 126:214], a[897:927, 853:1065]):
        if crop.std() < 3 or np.count_nonzero(crop.min(axis=2) > 166) > 24:
            return False
    controls = liquid_grip._control_regions(a)[:3]
    raw = ocr.ocr(controls, det=False)
    if not isinstance(raw, (list, tuple)) or len(raw) != 1:
        return False
    words = liquid_grip._read_words(raw, len(controls))
    return words is not None and tuple(words) == liquid_grip._READY


def observe(task, gate, *, client_size, held: grid_grip.HeldCore, identify, check) -> GridDelivery | None:
    """沿用本次握持的目标及原窗口租约，停步后再取两帧。返回核心在归一化画面上的像素位置。

    identify(frame) 须独立核实北教堂区底座西向近景、探索状态和唯一电网编号。
    check 在停止、接管或窗口变化时抛出异常。不能根据松手、读不到任务或本结果自动开箱。
    """
    if not isinstance(held, grid_grip.HeldCore) or not isinstance(held.target_id, str) or not held.target_id.strip():
        raise ValueError('缺少本次电网握持目标')
    previous = None
    for i in range(2):
        if i:
            task.sleep(.12)
        check()
        frame = gate.accept(task.next_frame(), task.executor, client_size=client_size)
        check()
        if (not isinstance(frame, np.ndarray) or frame.dtype != np.uint8
                or frame.shape not in ((1080, 1920, 3), (1080, 1920, 4))):
            return None
        found = identify(frame)
        check()
        if not isinstance(found, str) or found != held.target_id:
            return None
        a = frame[:, :, :3]
        point = _seated(a)
        if point is None or (previous is not None and dist(previous, point) > 18) or not _chest_visible(a):
            return None
        walking = _walking(a, task.executor.ocr_lib('default'))
        check()
        if not walking:
            return None
        previous = point
    return GridDelivery(held.target_id, previous)
