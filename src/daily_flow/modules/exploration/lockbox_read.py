"""觅闻锁箱的四轮盘和奖励栏。只读 FrameGate 归一化后的画面，复用任务的本地 OCR。"""
from collections import Counter
from dataclasses import dataclass
from math import isfinite
import re
from unicodedata import normalize

import cv2
import numpy as np


@dataclass(frozen=True)
class Dials:
    digits: str
    selected: int
    page = 'lockbox'


@dataclass(frozen=True)
class Payout:
    """两项奖励的读数。数值本身不能证明归属，仍须复核同一锁箱。"""
    first: int
    last: int


_CENTERS = (613, 853, 1108, 1349)


def _selected(frame):
    # 选中的一列有完整金色轮廓，不用亮度最高的单个数字定位。
    selected = []
    for i, x in enumerate(_CENTERS):
        b, g, r = cv2.split(frame[458:654, x-48:x+48, :3])
        gold = (g > 160) & (r >= g) & (b < g)
        area = int(np.count_nonzero(gold))
        height = int(np.count_nonzero(gold.sum(axis=1) >= 5))
        if 1100 < area < 5400 and height >= 172:
            selected.append(i)
        elif area > 150 and (height > 66 or area > 1500):
            # 阁楼灯光可能照亮相邻轮的一个数字。超过单行的亮区不能当作反光。
            return None
    return selected[0] if len(selected) == 1 else None


def _lines(ocr, blocks):
    result = ocr.ocr(blocks, det=False)
    rows = result[0] if result else None
    if not rows or len(rows) != len(blocks):
        return []
    return [(normalize('NFKC', text).strip(), score) if isinstance(text, str) and
            isfinite(score) and 0 <= score <= 1 else ('', 0.) for text, score in rows]


def _read_dials(frame, ocr, selected):
    blocks = [frame[926:963, 1761:1865], frame[975:1008, 1762:1822]]
    blocks.extend(frame[y-14:y+14, x-14:x+14] for y in (947, 991) for x in (1706, 1742))
    # 单字识别易把 1 和按键框混淆。只拼接中排四个数，在两种字符宽度下检查一致性。
    for w, h in ((26, 34), (23, 34)):
        row = np.hstack([frame[562-h:562+h, x-w:x+w, 0] for x in _CENTERS])
        for gray in (np.clip(255. - row * 3.35, 0, 255), np.where(row >= 50, 0, 255)):
            line = cv2.copyMakeBorder(gray.astype('uint8'), 6, 6, 10, 10, cv2.BORDER_CONSTANT, value=255)
            blocks.append(cv2.cvtColor(line, cv2.COLOR_GRAY2BGR))
    rows = _lines(ocr, blocks)
    if [s for s, score in rows[:2] if score >= .90] != ['选择密码', '切换']:
        return None
    if ''.join(s for s, score in rows[2:6] if score >= .65) != 'WSAD':
        return None
    votes = Counter(s for s, score in rows[6:] if score >= .80 and re.fullmatch('[0-9]{4}', s))
    if len(votes) == 1 and sum(votes.values()) >= 3:
        return Dials(next(iter(votes)), selected)
    return None


@dataclass(frozen=True)
class SidebarPayout(Payout):
    """仓库五行提示，按晶体、盎司、声望比较。不同布局不能拼成连续回执。"""
    reputation: int


def _five_icons(image):
    for y in (410, 453, 494, 535, 578):
        b, g, r = cv2.split(image[y-15:y+15, 1634:1668])
        if np.count_nonzero((g > 112) & (r > 112) & (b > 106)) < 120 or g.std() < 33:
            return False
        if y == 410 and np.count_nonzero((g > 93) & (r > 150) & (b < 136)) < 65:
            return False
        if y == 535 and np.count_nonzero((b > 140) & (r < 175)) < 60:
            return False
    return True


def _sidebar(image, ocr):
    boxes = ((410, 1673, 1771), (410, 1778, 1829), (535, 1673, 1719),
             (535, 1778, 1850), (578, 1673, 1717), (578, 1778, 1829))
    # 给两字的物品名留一点横向边距，使用两个不同的裁剪高度交叉核对。
    blocks = []
    for half in (15, 17):
        for y, x, end in boxes:
            h = half - 1 if (y, x) == (535, 1673) else half
            left = x - 1 if h == 14 else x
            blocks.append(image[y-h:y+h, left:end])
    rows = _lines(ocr, blocks)
    if not rows or any(score < .90 for _, score in rows):
        return None
    labels = [s.replace('×', 'x').lower() for s, _ in rows]
    if labels[:6] != labels[6:] or labels[:6:2] != ['反应釜晶体', '盎司', '声望']:
        return None
    amounts = labels[1:6:2]
    if all(re.fullmatch('x[1-9][0-9]{0,4}', s) for s in amounts):
        return SidebarPayout(*(int(s[1:]) for s in amounts))
    return None


def read(frame, ocr):
    """返回盘面、六列弹窗或仓库五行奖励。未知布局绝不用于按键。"""
    if getattr(frame, 'shape', ()) not in ((1080, 1920, 3), (1080, 1920, 4)) or frame.dtype != np.uint8:
        return None
    image = frame[:, :, :3]
    selected = _selected(image)
    if selected is not None:
        return _read_dials(image, ocr, selected)
    rows = _lines(ocr, [image[588:624, 916:1000], image[705:739, 675:714], image[705:739, 1243:1309]])
    if _five_icons(image):
        if rows and rows[0][0] == '已获得':
            return None
        return _sidebar(image, ocr)
    if not rows or rows[0][0] != '已获得' or any(score < .90 for _, score in rows):
        return None
    if not all(re.fullmatch('[1-9][0-9]{0,4}', s) for s, _ in rows[1:]):
        return None
    return Payout(int(rows[1][0]), int(rows[2][0]))
