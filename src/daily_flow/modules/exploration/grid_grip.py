"""北教堂区电网脚手架。只核对握持，不推断送达、解谜或开箱。"""
from dataclasses import dataclass

import cv2
import numpy as np

from . import grid_distance, liquid_grip


@dataclass(frozen=True)
class HeldCore:
    target_id: str
    metres: int


def _core_visible(frame: np.ndarray) -> bool:
    # 握持时金色核心位于屏幕中央，四周有蓝白色液银边缘。单独一侧的亮栏杆不够。
    patch = frame[410:680, 835:1085]
    b, g, r = cv2.split(patch.astype(np.float32))
    rim = (b > 171) & (b >= g * 1.012) & (b >= r * 1.018) & (r > 105) & (g > 118)
    h, s, v = cv2.split(cv2.cvtColor(patch, cv2.COLOR_BGR2HSV))
    gold = (h >= 15) & (h < 36) & (s > 64) & (v > 168)
    return bool(gold.sum() > 310 and rim.sum() > 3800
                and min(rim[:120, :125].sum(), rim[:120, 125:].sum(),
                        rim[120:, :125].sum(), rim[120:, 125:].sum()) > 570)


def _holding(frame: np.ndarray, ocr) -> bool:
    if (not isinstance(frame, np.ndarray) or frame.dtype != np.uint8
            or frame.shape not in ((1080, 1920, 3), (1080, 1920, 4))):
        return False
    a = frame[:, :, :3]
    if not _core_visible(a):
        return False
    crops = liquid_grip._control_regions(a)
    raw = ocr.ocr(crops, det=False)
    if not isinstance(raw, (list, tuple)) or len(raw) != 1:
        return False
    words = liquid_grip._read_words(raw, len(crops))
    return words is not None and liquid_grip._held_controls(words, raw[0])


def observe(task, gate, *, client_size, target_id: str, identify, check) -> HeldCore | None:
    """停步且持有窗口租约后，核实同一对新帧上的电网任务、距离、操作栏和核心。

    identify(frame) 独立核对探索页面、脚手架位置与唯一目标。check 在停止、接管或窗口变化时抛出异常。
    仅用于木板附近 9 至 16 米的候选范围，无法确认时返回 None。无输入，不修改进度。
    """
    def with_core(frame):
        found = identify(frame)
        check()
        if not isinstance(found, str) or found != target_id:
            return None
        if not _holding(frame, task.executor.ocr_lib('default')):
            return None
        return found

    reading = grid_distance.observe(task, gate, client_size=client_size, target_id=target_id,
                                    identify=with_core, check=check)
    if reading is None or not 9 <= reading.metres <= 16:
        return None
    return HeldCore(reading.target_id, reading.metres)
