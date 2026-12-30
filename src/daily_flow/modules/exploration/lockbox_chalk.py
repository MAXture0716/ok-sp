"""觅闻锁箱墙上的四位数字。只看画面，不读取地图答案，也不操作转盘。"""
from dataclasses import dataclass
from math import isfinite
import re
from time import monotonic

import cv2
import numpy as np


@dataclass(frozen=True)
class Chalk:
    digits: str
    rect: tuple[int, int, int, int]
    confidence: float


@dataclass(frozen=True)
class Clue:
    target_id: str
    chalk: Chalk


def _rows(blur, kernel):
    element = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (kernel, kernel))
    strokes = cv2.morphologyEx(blur, cv2.MORPH_TOPHAT, element)
    _, _, stats, _ = cv2.connectedComponentsWithStats((strokes > 13).astype(np.uint8))
    chars = sorted((int(x), int(y), int(w), int(h), int(n))
                   for x, y, w, h, n in stats
                   if 38 < h < 166 and 4 < w < 168 and n > 80
                   and x > 270 and x+w < 1900 and 175 < y < 810)
    for first in chars:
        x, y, w, h, _ = first
        if w > h:
            continue
        band = [r for r in chars
                if x-1.8*h <= r[0] <= x+5.45*h and abs(r[1]+r[3]/2-y-h/2) < h*.48
                and .58*h <= r[3] <= h*1.55 and .035 < r[4]/(r[2]*r[3]) < .58
                and r[2] < r[3]*1.4]
        near = [r for r in band if x <= r[0] <= x+3.65*h]
        if len(near) != 4 or near[0] != first:
            continue
        gaps = np.diff([r[0]+r[2]/2 for r in near])
        # 避免把较长的一行截成前四位或后四位。
        left, right = (r[0]+r[2]/2 for r in (near[0], near[-1]))
        if any(.38*h <= max(left-(r[0]+r[2]/2), r[0]+r[2]/2-right) <= min(1.55*h, 1.9*gaps.min())
               for r in band if r not in near):
            continue
        if gaps.min() < .38*h or gaps.max() > min(1.55*h, 1.9*gaps.min()):
            continue
        if any(p[0]+p[2] > q[0]+.06*h for p, q in zip(near, near[1:])):
            continue
        top = min(r[1] for r in near)
        right = max(r[0]+r[2] for r in near)
        bottom = max(r[1]+r[3] for r in near)
        if 1.7 < (right-x)/(bottom-top) < 4:
            yield x, top, right, bottom


def _views(gray):
    views = []
    for kernel in (13, 23):
        shape = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (kernel, kernel))
        roi = cv2.morphologyEx(gray, cv2.MORPH_TOPHAT, shape)
        for scale in (2, 4, 7):
            ink = 255-cv2.convertScaleAbs(roi, alpha=scale)
            ink = cv2.copyMakeBorder(ink, 5, 5, 8, 8, cv2.BORDER_CONSTANT, value=255)
            views.append(cv2.cvtColor(ink, cv2.COLOR_GRAY2BGR))
    return views


def _overlap(first, second):
    l, t, r, b = first
    x, y, u, v = second
    shared = max(0, min(r, u)-max(l, x))*max(0, min(b, v)-max(t, y))
    total = (r-l)*(b-t)+(u-x)*(v-y)-shared
    return shared/total if total > 0 else 0


def read(frame, ocr):
    """同一行四个笔画块，两个尺度合并候选。同一裁区的六次读数只算一帧。"""
    if (not isinstance(frame, np.ndarray) or frame.dtype != np.uint8
            or frame.shape not in ((1080, 1920, 3), (1080, 1920, 4))):
        return None
    gray = cv2.cvtColor(frame[:, :, :3], cv2.COLOR_BGR2GRAY)
    blur = cv2.GaussianBlur(gray, (3, 3), 0)
    boxes = list(_rows(blur, 17))
    for rect in _rows(blur, 25):
        if not any(_overlap(rect, prior) > .82 for prior in boxes):
            boxes.append(rect)
    if len(boxes) != 1:
        return None
    x, y, r, b = boxes[0]
    pad = int((b-y)*.1)
    if r+pad >= gray.shape[1]:
        return None
    views = _views(gray[y-pad:b+pad, x-pad:r+pad])
    result = ocr.ocr(views, det=False)
    if not isinstance(result, (list, tuple)) or len(result) != 1:
        return None
    rows = result[0]
    if not isinstance(rows, (list, tuple)) or len(rows) != len(views):
        return None
    votes = set()
    lowest = 1.
    for row in rows:
        if not isinstance(row, (list, tuple)) or len(row) != 2:
            return None
        text, score = row
        if (not isinstance(text, str) or not re.fullmatch('[0-9]{4}', text)
                or isinstance(score, bool) or not isinstance(score, (int, float, np.floating))
                or not isfinite(score) or not .90 <= score <= 1):
            return None
        votes.add(text)
        lowest = min(lowest, float(score))
    if len(votes) == 1:
        return Chalk(votes.pop(), boxes[0], lowest)


def observe(task, gate, *, client_size, target_id, identify, check):
    """调用方持有窗口租约，已松键并停止走位。identify 须独立确认当前追踪、地点与唯一目标。

    check 在接管、暂停、租约或目标变化时应抛出异常。仅返回这次观察，不能作为开箱授权。
    """
    if not isinstance(target_id, str) or not target_id.strip():
        raise ValueError('需要唯一的锁箱目标')

    def sample():
        check()
        frame = gate.accept(task.next_frame(), task.executor, client_size=client_size)
        stamp = monotonic()
        check()
        same = identify(frame) == target_id
        check()
        if not same:
            return None
        clue = read(frame, task.executor.ocr_lib('default'))
        check()
        if clue:
            return clue, frame[:1000, :, :3].copy(), stamp

    first = sample()
    if not first:
        return None
    task.sleep(.12)
    second = sample()
    if not second:
        return None
    a, before, start = first
    b, after, end = second
    if (not .1 <= end-start <= 4 or np.array_equal(before, after)
            or a.digits != b.digits or _overlap(a.rect, b.rect) < .75):
        return None
    return Clue(target_id, b)
