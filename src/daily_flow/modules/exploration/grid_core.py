"""北教堂区脚手架上的金色方块候选。只读，不能证明可以抓取或电网已解。"""
from dataclasses import dataclass
from math import dist

import cv2
import numpy as np

from src.daily_flow.modules.exploration import grid_distance


@dataclass(frozen=True)
class CoreSight:
    target_id: str
    metres: int
    dx: int
    dy: int


def candidate(frame):
    """归一化画面中相对中心的像素差，右、下为正。必须另行核实任务和地标。"""
    if (not isinstance(frame, np.ndarray) or frame.dtype != np.uint8
            or frame.shape not in ((1080, 1920, 3), (1080, 1920, 4))):
        return None
    # 仅检查脚手架所在的视野，排除小地图和底部操作栏。
    b, g, r = cv2.split(frame[:780, 326:1730, :3].astype(np.float32))
    gold = (r > 222) & (g > 175) & (b < .79 * g) & (r >= g * .975)
    binary = cv2.dilate(gold.astype(np.uint8), np.ones((7, 7), np.uint8))
    _, _, stats, _ = cv2.connectedComponentsWithStats(binary)
    rim = ((b > 143) & (b >= g * 1.018) & (b >= r * 1.018)
           & (r > 76) & (g > 94) & (b < r * 1.75))
    found = None
    for x, y, w, h, area in stats[1:]:
        if not (30 <= w <= 92 and 24 <= h <= 89 and .7 <= w / h <= 1.95 and area >= 630):
            continue
        if gold[y:y+h, x:x+w].sum() < 255:
            continue
        u, v = int(x + w / 2), int(y + h / 2)
        if not (130 <= u < rim.shape[1] - 130 and 116 <= v <= 720):
            continue
        # 金色中心上方应有冷色方框的顶边和两侧。树叶缝中的天空会延伸到框外。
        box = rim[v-107:v-16, u-86:u+86]
        if box.sum() < 1570 or box.sum(axis=1).max() < 48:
            continue
        if min(box[:, :50].sum(axis=0).max(), box[:, -50:].sum(axis=0).max()) < 26:
            continue
        if max(rim[v-90:v, u-127:u-86].mean(), rim[v-90:v, u+86:u+127].mean()) > .045:
            continue
        if found is not None:
            return None
        found = u + 326 - 960, v - 540
    return found


def observe(task, gate, *, client_size, target_id, identify, check):
    """调用方持有后台窗口并已停步。identify 独立核实北教堂区脚手架和探索状态。

    复用电网观察的两次取帧、离场检查与距离一致性。结果仅提供观察方向，
    两帧必须都看见唯一且稳定的方块。偏差较大时不能据此发送抓取输入。
    """
    offsets = []

    def with_landmark(frame):
        key = identify(frame)
        check()
        if not isinstance(key, str) or key != target_id:
            return None
        offset = candidate(frame)
        if offset is None or (offsets and dist(offsets[-1], offset) >= 18):
            return None
        offsets.append(offset)
        return key

    reading = grid_distance.observe(task, gate, client_size=client_size, target_id=target_id,
                                    identify=with_landmark, check=check)
    if reading is None or not 2 <= reading.metres <= 10:
        return None
    return CoreSight(reading.target_id, reading.metres, *offsets[-1])
