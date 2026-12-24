"""战后历练的蓝白星芒观察（只读，不发送输入）。

周本夜间的光球由已经实机校准的 _eternal_glow_point 识别。日常历练的白昼竞技场
背景很亮，但真正奖励光球的主色仍是偏冷的蓝白（实拍 1920x1080：B≈248,G≈243,R≈240，
HSV H≈99,S≈8）；暖白雪峰、台阶和角色头发不满足该色域。此处仅返回屏内一个高置信
候选中心，不把它当作领奖按钮，也不以宝箱图标/文字距离代替方向。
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
    """返回白昼场地内最大的冷白星芒中心 (x,y)；无候选返回 None。

    只检测画面，不依赖可能尚未出现的宝箱图标、距离数字或领奖提示。掩膜取低饱和、
    蓝白到中性白的高亮区域，再以面积/宽高/填充度过滤零碎反光和细灯带。阈值来自
    2026-12-24 实拍基线；未取得距离/分辨率之外的泛化证据之前，不声称跨画质可靠。
    """
    if frame is None or getattr(frame, 'ndim', 0) != 3 or frame.shape[0] < 1080 or frame.shape[1] < 1920:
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
                or w < hh * 0.8 or area / float(w * hh) < DAY_STAR_MIN_FILL):
            continue
        # 排除紧贴画面下缘/左右极边的碎片；真实星芒可跨左右边缘，但其亮核必须在图内。
        if x <= x0 or y <= y0 or x + w >= x1 or y + hh >= y1:
            continue
        cx, cy = centers[index]
        values = v[labels == index]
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
        if best is None or area > best[0]:
            best = (area, (float(cx), float(cy)))
    return None if best is None else best[1]


def daily_star_point(frame):
    """夜间沿用周本已校准光球；白昼使用冷白星芒观察。失配时返回 None。"""
    if frame is None:
        return None
    # 夜间配方只看冷白高亮，误放给白天云层会把亮云当星芒。只在确实压暗的夜景使用。
    try:
        mean_v = float(frame[:1080, :1920, :3].mean())
        if mean_v < 115.0:
            from src.daily_flow.modules.weekly_review_runner import _eternal_glow_point
            point = _eternal_glow_point(frame)
        else:
            point = None
    except Exception:
        point = None
    if point is not None:
        return point
    return daylight_star_point(frame)
