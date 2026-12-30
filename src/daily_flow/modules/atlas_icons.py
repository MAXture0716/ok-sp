"""在已定位的大地图上复核图标。形状和颜色都对上才判断图钉状态。"""
from functools import lru_cache
from pathlib import Path
import re
from struct import unpack

import cv2
import numpy as np

from src.daily_flow.modules import atlas_points

OPEN = '图钉已开启'
CLOSED = '图钉未开启'
OTHER = '入口可见，需核对快速移动'
UNKNOWN = '未辨认'
PIN = 'T_Navigation_Transmission_Open'
LOCK = 'T_Navigation_Transmission_Close'


MAX_BYTES = 2_000_000
NO_TEMPLATE = '缺少可用的传送入口图标模板，未选择该入口'


def template_name(target):
    name = PIN if target.get('kind') == 'pin' else target.get('icon')
    return name if isinstance(name, str) and re.fullmatch(r'T_Navigation_[A-Za-z0-9_]{1,100}', name) else None


def template_paths(root, name):
    if template_name({'icon': name}) is None:
        return []
    return list(Path(root).glob('*/图片/' + name + '__*.png'))


def decode_template(root, path):
    data = atlas_points.checked_file(root, path, MAX_BYTES).read_bytes()
    # 真实识别器仅支持 RGBA 的图标，不把底图或可任意放大的图像算作模板。
    if len(data) < 33 or data[:16] != bytes.fromhex('89504e470d0a1a0a0000000d49484452'):
        raise ValueError('传送入口图标不是有效 PNG')
    w, h = unpack('>II', data[16:24])
    if not (1 <= w <= 2048 and 1 <= h <= 2048 and max(w,h) <= 16 * min(w,h)):
        raise ValueError('传送入口图标尺寸不合理')
    try:
        image = cv2.imdecode(np.frombuffer(data, np.uint8), cv2.IMREAD_UNCHANGED)
    except cv2.error as exc:
        raise ValueError('传送入口图标无法解码') from exc
    if (image is None or image.shape != (h, w, 4) or image.dtype != np.uint8
            or not np.any(image[..., 3] > 174)):
        raise ValueError('传送入口图标无法解码或缺少可见区域')
    return image


@lru_cache(maxsize=96)
def _picture(root, name):
    try:
        paths = template_paths(root, name)
        if len(paths) == 1:
            return decode_template(root, paths[0])
    except (ValueError, OSError):
        pass
    return None


def has_template(root, target):
    return _picture(root, template_name(target)) is not None


@lru_cache(maxsize=96)
def shapes(root, name):
    image = _picture(root, name)
    if image is None:
        return []
    out = []
    # 先预乘 alpha，避免透明边缘的颜色参与缩放。
    alpha = image[..., 3:4].astype(np.float32)/255
    rgba = np.concatenate([image[..., :3]*alpha, alpha], axis=2)
    for width in range(32, 130):
        height = round(width*image.shape[0]/image.shape[1])
        a = cv2.resize(rgba, (width, height), interpolation=cv2.INTER_LINEAR if width % 4 else cv2.INTER_AREA)
        x, y, w, h = cv2.boundingRect((a[..., 3] > .25).astype('uint8'))
        if not w or not h:
            continue
        part = a[y:y+h, x:x+w]
        ref = (part[..., :3]+105*(1-part[..., 3:4])).clip(0, 255).astype(np.uint8)
        valid = part[..., 3] > .68
        if valid.sum() < 35:
            continue
        out.append((cv2.cvtColor(ref, cv2.COLOR_BGR2GRAY), valid, width//2-x, height//2-y))
    return out


def recognize(root, frame, target, predicted, radius=15):
    """投影位置附近局部匹配，返回状态与图标中心。未确认时绝不回退到盲点。"""
    pin = target['kind'] == 'pin'
    name = template_name(target)
    px, py = (round(k) for k in predicted)
    bgr = frame[:, :, :3]
    best, at, tint = .0, None, 0
    for template, mask, dx, dy in shapes(root, name):
        h, w = template.shape
        x, y = px-radius-dx, py-radius-dy
        scan = bgr[y:y+h+radius*2, x:x+w+radius*2]
        if scan.shape[:2] != (h+radius*2, w+radius*2):
            continue
        score = cv2.matchTemplate(cv2.cvtColor(scan, cv2.COLOR_BGR2GRAY), template, cv2.TM_CCOEFF_NORMED)
        _, value, _, (i, j) = cv2.minMaxLoc(score)
        if value > best:
            sample = scan[j:j+h, i:i+w][mask].astype(np.float32)
            tint = np.mean(sample[:, 0]-sample[:, 2])
            best, at = value, (x+i+dx, y+j+dy)
    if best < (.64 if pin else .69):
        return UNKNOWN, None
    if not pin:
        return OTHER, at
    if tint >= 26:
        return OPEN, at
    if abs(tint) <= 13:
        return CLOSED, at
    return UNKNOWN, None
