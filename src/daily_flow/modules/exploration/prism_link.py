"""临河区喷泉。只核对钩索旁上层光釜的入射光，不推断出射方向和机关结果。"""
from dataclasses import dataclass
from math import dist, isfinite
from numbers import Real

import cv2
import numpy as np

from src.daily_flow.modules.exploration import hook_sight


@dataclass(frozen=True)
class Incoming:
    x: int
    y: int


def _anchor(center):
    if not isinstance(center, (tuple, list)) or len(center) != 2:
        return False
    x, y = center
    return (all(isinstance(v, Real) and not isinstance(v, bool) for v in center)
            and 980 < x < 1490 and 160 <= y < 290 and isfinite(x) and isfinite(y))


def _ray(frame, x, y):
    # 沿光球左下方逐列采样。光线闪烁时，亮度会低于天空的一部分。
    dx = np.arange(33, 394)
    for slope in np.arange(.22, .53, .01):
        ys = y + np.rint(dx * slope).astype(int)[:, None] + np.arange(-14, 15)
        light = frame[ys, (x - dx)[:, None]].min(axis=2)
        # 中间至少两点发亮，避免把单个高亮像素当成光束。
        peak = np.partition(light[:, 10:19], -2, axis=1)[:, -2]
        border = np.maximum(light[:, :5].mean(axis=1), light[:, -5:].mean(axis=1))
        narrow = (peak > 206) & (peak > border + 15)
        # 中段可能穿云，近端、远端都必须与上下背景形成对比。
        if (np.count_nonzero((peak > 232) | narrow) >= 302
                and narrow[:80].sum() >= 22 and narrow[202:].sum() >= 100
                and narrow.sum() >= 143):
            return True
    return False


def read(frame, center, glass):
    """center 是钩索四角的中心。glass 是本机标定的上层光球中心裁图，缺失时返回未知。"""
    if (not isinstance(frame, np.ndarray) or frame.shape != (1080, 1920, 3)
            or frame.dtype != np.uint8 or not _anchor(center)
            or not isinstance(glass, np.ndarray) or glass.shape != (41, 41, 3)
            or glass.dtype != np.uint8 or glass.std() <= 12):
        return None
    x, y = (round(v) for v in center)
    # 钩索中心到键帽行左上角约 (-29, -70)。只看右上方的单个光球。
    patch = frame[y-157:y-55, x-24:x+139]
    scores = cv2.matchTemplate(patch, glass, cv2.TM_CCOEFF_NORMED)
    _, peak, _, (u, v) = cv2.minMaxLoc(scores)
    if peak < .64:
        return None
    scores[max(0, v-10):v+11, max(0, u-10):u+11] = 0
    if scores.max() > .48:
        return None
    ox, oy = x + u - 4, y + v - 137
    if 19 <= ox-x <= 103 and 82 <= y-oy <= 135 and _ray(frame, ox, oy):
        return Incoming(ox, oy)
    return None


def observe(task, gate, *, client_size, target_id, identify, glass, check):
    """调用方持有租约。identify(frame) 只在场景、目标和串联任务都核实后返回目标编号。
    每一帧同时核对钩索与光束。位置均为归一化屏幕像素。
    check() 核对取消、授权和人工接管，失败时返回 False 或抛出异常。
    """
    if not isinstance(target_id, str) or not target_id.strip():
        raise ValueError('缺少光釜目标编号')
    previous = None
    for i in range(2):
        if i:
            task.sleep(.15)
        if check() is False:
            return None
        frame = gate.accept(task.next_frame(), task.executor, client_size=client_size)
        if check() is False:
            return None
        found = identify(frame)
        if check() is False or not isinstance(found, str) or found != target_id:
            return None
        hook = hook_sight.read(frame, task.executor.ocr_lib('default'))
        if check() is False or hook is None:
            return None
        center = hook.x, hook.y
        orb = read(frame, center, glass)
        if check() is False or orb is None:
            return None
        if previous is not None:
            anchor, first = previous
            if dist(anchor, center) > 3 or dist((first.x, first.y), (orb.x, orb.y)) >= 5:
                return None
        previous = center, orb
    return orb
