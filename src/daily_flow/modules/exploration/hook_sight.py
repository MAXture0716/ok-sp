"""只读大世界钩索提示，不推断楼层、可达性或抓取授权。"""
from dataclasses import dataclass
from math import isfinite
from numbers import Real

import cv2
import numpy as np


@dataclass(frozen=True)
class Hook:
    x: float
    y: float


def _targets(frame):
    # 按归一化的 1080p 画面寻找围绕白色中心的四个金色角标。
    b, g, r = cv2.split(frame.astype(np.int16))
    mask = ((r - b > 46) & (g - b > 33) & (r > 175)).astype(np.uint8)
    stats = cv2.connectedComponentsWithStats(mask)[2][1:]
    x, y, w, h, area = stats.T
    usable = (w >= 9) & (w <= 14) & (h >= 9) & (h <= 14) & (area >= 30) & (area <= 60)
    corners = stats[usable]
    if not 4 <= len(corners) <= 128:
        return []
    centers = corners[:, :2] + (corners[:, 2:4] - 1) / 2.
    result = []
    for u, v in centers:
        group = []
        for dx, dy in ((0, 0), (29, 0), (0, 29), (29, 29)):
            found = centers[np.max(np.abs(centers - (u + dx, v + dy)), axis=1) <= 2.]
            if len(found) != 1:
                break
            group.append(found[0])
        if len(group) != 4:
            continue
        x, y = map(float, np.mean(group, axis=0))
        result.append(Hook(x, y))
    return result


def _exact(row, label, minimum):
    if not isinstance(row, (tuple, list)) or len(row) != 2:
        return False
    word, score = row
    return (isinstance(word, str) and word.strip() in label
            and isinstance(score, Real) and not isinstance(score, bool)
            and minimum <= score <= 1 and isfinite(score))


def read(frame, ocr):
    """识别一处完整提示。升跃装置也有相同四角，必须复核按键、文字及整行。"""
    if (not isinstance(frame, np.ndarray) or frame.dtype != np.uint8
            or frame.shape != (1080, 1920, 3)):
        return None
    targets = _targets(frame)
    if len(targets) != 1:
        return None
    target, = targets
    # 只给裁图取整。两帧的漂移用原中心比较，避免半像素舍入改变距离。
    x, y = round(target.x), round(target.y)
    if not (31 <= x <= 1881 and 70 <= y <= 1055):
        return None
    dot = frame[y-3:y+4, x-3:x+4]
    if np.count_nonzero(dot.min(axis=2) > 203) < 8:
        return None
    key = frame[y-66:y-45, x-29:x-8]
    label = frame[y-70:y-41, x-9:x+39]
    line = frame[y-70:y-40, x-31:x+39]
    crops = [key, cv2.resize(label, None, fx=2, fy=2, interpolation=cv2.INTER_CUBIC),
             cv2.resize(line, None, fx=1.5, fy=1.5, interpolation=cv2.INTER_CUBIC)]
    raw = ocr.ocr(crops, det=False)
    if (not isinstance(raw, (list, tuple)) or not raw or not isinstance(raw[0], (list, tuple))
            or len(raw[0]) != 3):
        return None
    button, text, whole = raw[0]
    if (_exact(button, ('F',), .95) and _exact(text, ('钩索',), .80)
            and _exact(whole, ('F钩索', 'F 钩索'), .75)):
        return target
    return None


def observe(task, gate, *, client_size, target_id, identify, check):
    """只读两帧的标记中心，坐标属于归一化画面。

    调用方持有租约并沿用同一个 FrameGate。identify(frame) 需独立确认大世界场景、
    当前路线和唯一目标，返回目标编号。遮挡、交互冲突、场景不明时返回 None。
    check() 负责现场许可和接管检查。返回值不能证明可按键、已登台或拿到奖励。
    """
    if not isinstance(target_id, str) or not target_id.strip():
        raise ValueError('需要明确的钩索目标')

    def sample():
        if check() is False:
            return None
        frame = gate.accept(task.next_frame(), task.executor, client_size=client_size)
        if check() is False or identify(frame) != target_id:
            return None
        if check() is False:
            return None
        value = read(frame, task.executor.ocr_lib('default'))
        if check() is False:
            return None
        return value

    first = sample()
    if first is None:
        return None
    task.sleep(.15)
    second = sample()
    if second is None or (second.x-first.x)**2 + (second.y-first.y)**2 > 9:
        return None
    return second
