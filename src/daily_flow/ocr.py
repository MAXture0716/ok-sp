"""通过 ok-script 读取局部文字；保留既有裁图及规范化规则。"""
from unicodedata import normalize

import numpy as np


_kept = None, {}, {}   # 画面、这张上认过的、上一张上认过的：位置 → (那一块画面, 文字)


def keep(frame):
    """接下来几步都看这一张画面：同一处只认一次字，和上一张一模一样的地方也不重认。换了画面要重新调用。"""
    global _kept
    _kept = frame, {}, _kept[1]
    return frame


def read_region_words(frame, task, x, y, r, b):
    kept, known, before = _kept
    area, part = (x, y, r, b), frame[y:b, x:r, :3]
    if frame is not kept:
        return _words(part, task)
    if area not in known:
        old = before.get(area)
        same = old is not None and np.array_equal(old[0], part)
        known[area] = old if same else (part.copy(), _words(part, task))
    return known[area][1]


def _words(part, task):
    import cv2
    crop = cv2.resize(part, None, fx=2, fy=2, interpolation=cv2.INTER_CUBIC)
    words = task.ocr(frame=crop, threshold=.75, log=False, screenshot=False)
    return tuple(''.join(normalize('NFKC', w.name).split()) for w in words or ())
