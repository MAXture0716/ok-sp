"""战后历练的蓝白星芒观察（只读，不发送输入）。

日常历练的白昼竞技场背景很亮，但真正奖励光球的主色仍是偏冷的蓝白（实拍 1920x1080：
B≈248,G≈243,R≈240，HSV H≈99,S≈8）；暖白雪峰、台阶和角色头发不满足该色域。此处仅返回
屏内一个高置信候选中心，不把它当作领奖按钮，也不以宝箱图标/文字距离代替方向。

压暗夜景还保留旧 WIP 已实机校准的光球探测作为低亮度回退；该探测原本位于周本实现中，
这里只做不依赖周本的中性复制，避免历练为了一个只读观察去 import 周本模块。
"""
import cv2
import numpy as np

# 白昼实拍：完整 ∞ 星芒及竖光柱的冷白核在 (1082,361)，外接框约 95x57。
# 远处核变小，允许 >=280；过大的大片天空/雪坡不是星芒。HUD 留额外底边保护。
DAY_STAR_MIN_AREA = 280
DAY_STAR_MIN_WIDTH = 30
DAY_STAR_MIN_HEIGHT = 16
DAY_STAR_MAX_WIDTH = 360
DAY_STAR_MAX_HEIGHT = 220
DAY_STAR_MIN_FILL = 0.12
# 实拍白昼星芒：1522 个冷白高亮像素中 282 个 V>=250（18.5%），近过曝 58 个（3.8%）。
# 亮云碎片要么几乎没有近白核（<12%），要么整块过曝发白（>45%）；星芒是“小亮核 + 环带”。
DAY_STAR_MIN_NEAR_WHITE = 0.12
DAY_STAR_MAX_CLIPPED = 0.45
# 星芒是局部自发光：实拍中心 11x11 平均亮度比周围 110x80 区域中位数亮 40 级；
# 云/雪山亮斑是成片的，中心只比周围亮不到 10 级。以亮度差区分“光点”和“白背景”。
DAY_STAR_MIN_CONTRAST = 18.0
DAY_STAR_REGION = (40, 120, 1880, 760)
DAY_STAR_HUD_EXCLUSION = (40, 120, 330, 330)


def daylight_star_point(frame):
    """返回白昼场地内唯一的冷白星芒中心 (x,y)；无候选或方向不唯一返回 None。

    只检测画面，不依赖可能尚未出现的宝箱图标、距离数字或领奖提示。掩膜取低饱和、
    蓝白到中性白的高亮区域，再以面积/宽高/填充度过滤零碎反光和细灯带。阈值来自
    2026-12-24 实拍基线；未取得距离/分辨率之外的泛化证据之前，不声称跨画质可靠。
    """
    if (frame is None or getattr(frame, 'ndim', 0) != 3 or frame.shape[0] < 1080
            or frame.shape[1] < 1920 or frame.shape[2] < 3 or frame.dtype != np.uint8):
        return None
    roi = frame[:1080, :1920, :3]
    hsv = cv2.cvtColor(roi, cv2.COLOR_BGR2HSV)
    h, s, v = cv2.split(hsv)
    mask = ((h >= 82) & (h <= 160) & (s <= 34) & (v >= 230)).astype('uint8')
    x0, y0, x1, y1 = DAY_STAR_REGION
    mask[:y0] = 0
    mask[y1:] = 0
    mask[:, :x0] = 0
    mask[:, x1:] = 0
    hx0, hy0, hx1, hy1 = DAY_STAR_HUD_EXCLUSION
    mask[hy0:hy1, hx0:hx1] = 0
    count, labels, stats, centers = cv2.connectedComponentsWithStats(mask, 8)
    best = None
    for index in range(1, count):
        x, y, w, hh, area = (int(k) for k in stats[index])
        if (area < DAY_STAR_MIN_AREA or w < DAY_STAR_MIN_WIDTH or hh < DAY_STAR_MIN_HEIGHT
                or w > DAY_STAR_MAX_WIDTH or hh > DAY_STAR_MAX_HEIGHT
                or not hh * .8 <= w <= hh * 3
                or not DAY_STAR_MIN_FILL <= area / float(w * hh) <= .90):
            continue
        # 排除紧贴画面下缘/左右极边的碎片；真实星芒可跨左右边缘，但其亮核必须在图内。
        if x <= x0 or y <= y0 or x + w >= x1 or y + hh >= y1:
            continue
        cx, cy = centers[index]
        # 只统计本连通域，防止附近独立的白线给横向亮带补出假光柱。
        member = labels[y:y+hh, x:x+w] == index
        columns = member.sum(axis=0)
        mid = int(round(cx)) - x
        center = columns[max(0, mid-3):mid+4]
        wing = max(1, w // 7)
        if (center.max() < hh * .75 or np.median(center) < hh * .40
                or np.median(center) < max(columns[:wing].mean(), columns[-wing:].mean()) + hh * .12):
            continue
        values = v[y:y+hh, x:x+w][member]
        near_white = float((values >= 250).sum()) / float(area)
        clipped = float((values >= 255).sum()) / float(area)
        if not (DAY_STAR_MIN_NEAR_WHITE <= near_white <= DAY_STAR_MAX_CLIPPED
                and clipped <= DAY_STAR_MAX_CLIPPED):
            continue
        yi, xi = int(cy), int(cx)
        core = float(v[max(0, yi - 5):yi + 6, max(0, xi - 5):xi + 6].mean())
        around = float(np.median(v[max(0, yi - 40):yi + 40, max(0, xi - 55):xi + 55]))
        if core - around < DAY_STAR_MIN_CONTRAST:
            continue
        if best is not None:
            return None
        best = float(cx), float(cy)
    return best


# 夜间/压暗场地：沿用旧 WIP 已实机验证的白光主光团配方，阈值与几何过滤不变。
# 只接受同时有饱和白芯与穿过光团的细竖轴的主光团，排除白发、雪堆、蝴蝶等冷白亮斑。
GLOW_REGION = (40, 120, 1920, 680)
GLOW_HUD_EXCLUSION = (40, 120, 330, 300)
ETERNAL_GLOW_MIN_AREA = 1400
ETERNAL_GLOW_MIN_WIDTH = 90
ETERNAL_GLOW_MIN_HEIGHT = 30
ETERNAL_GLOW_MIN_ASPECT = 1.2
ETERNAL_GLOW_MIN_P96_COUNT = 40
ETERNAL_GLOW_MAX_MEAN_SATURATION = 40
ETERNAL_GLOW_SHAFT_MIN_RUN = 18


def eternal_glow_point(frame):
    """返回夜间/压暗场地远处或中等距离领奖白光的像素质心，失配返回 None。

    近到整幅画面被光幕盖住时返回 None，由调用方按没有可靠领奖点处理，不能把过曝
    画面或角色亮发当成方向。输入只接受 1920x1080 三通道帧；不再依赖周本模块。
    """
    if (getattr(frame, 'dtype', None) != np.uint8 or getattr(frame, 'shape', None) is None
            or tuple(frame.shape) != (1080, 1920, 3)):
        return None
    hsv = cv2.cvtColor(frame, cv2.COLOR_BGR2HSV)
    hue, saturation, value = cv2.split(hsv)
    mask = ((value > 190) & (saturation < 90)
            & (hue >= 90) & (hue <= 170)).astype(np.uint8)
    x0, y0, x1, y1 = GLOW_REGION
    mask[:y0, :] = 0
    mask[y1:, :] = 0
    mask[:, :x0] = 0
    mask[:, x1:] = 0
    hx0, hy0, hx1, hy1 = GLOW_HUD_EXCLUSION
    mask[hy0:hy1, hx0:hx1] = 0
    count, labels, stats, centroids = cv2.connectedComponentsWithStats(mask, 8)
    best = None
    for index in range(1, count):
        area = int(stats[index, cv2.CC_STAT_AREA])
        width = int(stats[index, cv2.CC_STAT_WIDTH])
        height = int(stats[index, cv2.CC_STAT_HEIGHT])
        if (area < ETERNAL_GLOW_MIN_AREA or width < ETERNAL_GLOW_MIN_WIDTH
                or height < ETERNAL_GLOW_MIN_HEIGHT
                or width < height * ETERNAL_GLOW_MIN_ASPECT):
            continue
        bx = int(stats[index, cv2.CC_STAT_LEFT])
        by = int(stats[index, cv2.CC_STAT_TOP])
        member = labels[by:by + height, bx:bx + width] == index
        values = value[by:by + height, bx:bx + width][member]
        sats = saturation[by:by + height, bx:bx + width][member]
        if int(values.max()) < 252 or int((values >= 252).sum()) < ETERNAL_GLOW_MIN_P96_COUNT:
            continue
        if float(sats.mean()) >= ETERNAL_GLOW_MAX_MEAN_SATURATION:
            continue
        # 白光竖轴必须穿过光团；只测质心两侧窄带，避免把角色长发的竖向
        # 亮纹或大面积亮背景当光。最长连续长度就是轴亮线的贯穿距离。
        cx = int(round(float(centroids[index][0])))
        left = max(0, cx - 12)
        right = min(1920, cx + 13)
        shaft = (value[:, left:right] > 225) & (saturation[:, left:right] < 70)
        longest = 0
        for column in range(shaft.shape[1]):
            changed = np.diff(np.concatenate(([0], shaft[:, column], [0])).astype(np.int8))
            starts = np.flatnonzero(changed == 1)
            ends = np.flatnonzero(changed == -1)
            if len(starts):
                longest = max(longest, int((ends - starts).max()))
        if longest < ETERNAL_GLOW_SHAFT_MIN_RUN:
            continue
        if best is None or area > best[0]:
            best = (area, int(round(float(centroids[index][0]))),
                    int(round(float(centroids[index][1]))))
    if best is None:
        return None
    return best[1], best[2]


def daily_star_point(frame):
    """按画面亮度分派星芒观察：压暗夜景先试夜间光球，失配再回退白昼配方。

    输入不符合 1920x1080 三通道帧时返回 None。保留旧 WIP 的亮度门槛：夜景配方
    只看冷白高亮，误用于白天会把亮云当星芒；白昼配方在暗场也可作为兜底。
    """
    if frame is None:
        return None
    # 旧 WIP 在压暗画面先用周本已校准的夜间光球探测；这里是其非周本共享复制。
    try:
        mean_v = float(frame[:1080, :1920, :3].mean())
        if mean_v < 115.0:
            point = eternal_glow_point(frame)
        else:
            point = None
    except Exception:
        point = None
    if point is not None:
        return point
    return daylight_star_point(frame)
