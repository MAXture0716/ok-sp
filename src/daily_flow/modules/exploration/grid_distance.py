"""故障电网的任务距离。只读，不能作为同层、可抓取或已开箱的证据。"""
from dataclasses import dataclass
from math import isfinite
from numbers import Real
import re

import numpy as np


@dataclass(frozen=True)
class GridDistance:
    target_id: str
    metres: int

    @property
    def review_floor(self):
        """仅在调用方已接近平面坐标时提示检查楼层和入口。"""
        return self.metres > 4


def read(frame, ocr):
    """针对归一化的中文探索画面，两种距离裁剪属于同一帧。"""
    if (not isinstance(frame, np.ndarray) or frame.dtype != np.uint8
            or frame.shape not in ((1080, 1920, 3), (1080, 1920, 4))):
        return None
    a = frame[:, :, :3]
    # 按标点和换行拆开说明，避免把逗号旁边的栏杆当作文字。
    regions = [
        a[408:439, 91:243], a[449:478, 91:230], a[449:478, 246:452],
        a[480:507, 90:164], a[540:565, 126:214],
        a[509:534, 93:136], a[508:537, 91:139],
        # 离场提示出现时，左侧任务栏可能仍显示旧距离。只作否决信号，不能据此判断是否完成。
        a[897:927, 853:1065],
    ]
    raw = ocr.ocr(regions, det=False)
    if not isinstance(raw, (tuple, list)) or len(raw) != 1:
        return None
    rows = raw[0]
    if not isinstance(rows, (tuple, list)) or len(rows) != len(regions):
        return None
    words = []
    for i, row in enumerate(rows):
        if not isinstance(row, (tuple, list)) or len(row) != 2:
            return None
        text, score = row
        if (not isinstance(text, str) or isinstance(score, bool) or not isinstance(score, Real)
                or not 0 <= score <= 1 or not isfinite(score)):
            return None
        if i == len(regions) - 1:
            # 没有提示时此区域通常是空串、零置信度。原七项仍要求高置信度。
            if '离开突发事件区域' in ''.join(text.split()):
                return None
            continue
        if score < .90:
            return None
        words.append(text.strip())
    if words[:5] != ['关闭故障电网', '使用液银操控', '将电激核心搬运到指', '定位置', '按下重置']:
        return None
    if words[5] != words[6] or not re.fullmatch(r'(?:0|[1-9][0-9]?)m', words[5]):
        return None
    return int(words[5][:-1])


def observe(task, gate, *, client_size, target_id, identify, check):
    """在已停步且持有窗口租约时复核。目标绑定由调用方独立提供。

    identify(frame) 只在位置与场景均匹配时返回目标编号。战斗、转场、遮挡或标识
    不唯一时返回 None。check 遇停止请求、窗口变化或接管应抛出异常。
    """
    if not isinstance(target_id, str) or not target_id.strip():
        raise ValueError('缺少电网目标编号')
    previous = None
    for i in range(2):
        if i:
            task.sleep(.12)
        check()
        frame = gate.accept(task.next_frame(), task.executor, client_size=client_size)
        check()
        found = identify(frame)
        check()
        if not isinstance(found, str) or found != target_id:
            return None
        metres = read(frame, task.executor.ocr_lib('default'))
        check()
        if metres is None or (i and metres != previous):
            return None
        previous = metres
    return GridDistance(target_id, previous)
