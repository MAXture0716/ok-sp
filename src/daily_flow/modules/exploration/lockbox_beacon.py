"""觅闻锁箱追踪，读取绑定房间内的任务距离和粉色标记。仅供观察。"""
from dataclasses import dataclass
from math import dist, isfinite
import re
from unicodedata import normalize

import cv2
import numpy as np


@dataclass(frozen=True)
class Beacon:
    metres: int
    xy: tuple[int, int]  # 1920×1080 画面上的标记中心，不是世界坐标


@dataclass(frozen=True)
class Tracking:
    target_id: str
    beacon: Beacon


def _marker(image):
    # 菱形实心、空隙和外框同时匹配。避开左侧任务栏里的同色图标。
    b, g, r = cv2.split(image[140:924, 202:1718].astype(np.int16))
    mask = ((r > 208) & (g > 150) & (r > g+11) & (r > b+3) & (b > g+1)).astype(np.uint8)
    y, x = np.mgrid[-15:16, -15:16]
    d = np.abs(x) + np.abs(y)
    diamond = ((d <= 6) | ((12 <= d) & (d <= 14))).astype(np.uint8)
    response = cv2.matchTemplate(mask, diamond, cv2.TM_CCORR_NORMED)
    _, peak, _, (u, v) = cv2.minMaxLoc(response)
    if peak < .76:
        return None
    response[max(0, v-18):v+19, max(0, u-18):u+19] = 0
    if response.max() > .70:
        return None
    return u+217, v+155


def read(frame, ocr):
    """用 OK 本地文字识别核对标题、任务说明、两种裁剪的距离及同帧唯一标记。"""
    if getattr(frame, 'shape', ()) not in ((1080, 1920, 3), (1080, 1920, 4)) or frame.dtype != np.uint8:
        return None
    image = frame[:, :, :3]
    xy = _marker(image)
    if xy is None:
        return None
    result = ocr.ocr([image[404:440, 74:209], image[449:478, 85:445],
                      image[479:505, 89:139], image[477:510, 82:150]], det=False)
    rows = result[0] if result else None
    if not rows or len(rows) != 4:
        return None
    for item in rows:
        if not isinstance(item, (list, tuple)) or len(item) != 2:
            return None
        text, score = item
        if (not isinstance(text, str) or isinstance(score, bool)
                or not isinstance(score, (int, float, np.floating)) or not isfinite(score) or not .90 <= score <= 1):
            return None
    title, task, a, b = [normalize('NFKC', text).strip() for text, _ in rows]
    if title != '觅闻锁箱' or task != '收集周围的线索,解开保险箱的密码':
        return None
    if a != b or not re.fullmatch(r'([1-9]|1[0-9]|2[0-5])m', a):
        return None
    return Beacon(int(a[:-1]), xy)


def observe(task, gate, *, client_size, target_id, identify, check, after_step=None):
    """调用方持有同一租约和 FrameGate，用独立的现场依据 identify(frame) 关联本地目标。

    两帧都要明确处于同一房间、同一目标的追踪状态，加载、对话或不确定时 identify 返回 None。
    只在已松键且画面稳定后调用。若刚走了一步，after_step 传入这一步之前同一目标的读数。
    距离没有缩短或变化超出一次短步时返回 None，不能用于继续走位、开箱或判定到账。
    """
    if not isinstance(target_id, str) or not target_id.strip():
        raise ValueError('必须先确认追踪目标')
    if after_step is not None and (not isinstance(after_step, Tracking) or after_step.target_id != target_id
                                   or not isinstance(after_step.beacon, Beacon)):
        raise ValueError('缺少上一步锁箱读数')

    def sample():
        check()
        frame = gate.accept(task.next_frame(), task.executor, client_size=client_size)
        check()
        identified = identify(frame)
        check()
        if identified != target_id:
            return None
        value = read(frame, task.executor.ocr_lib('default'))
        check()
        return value

    first = sample()
    if not first:
        return None
    task.sleep(.12)
    second = sample()
    if not second or first.metres != second.metres or dist(first.xy, second.xy) > 12:
        return None
    if after_step is not None and not 1 <= after_step.beacon.metres-second.metres <= 7:
        return None
    return Tracking(target_id, second)
