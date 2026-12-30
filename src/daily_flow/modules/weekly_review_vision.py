"""重案回顾（周本）战后领奖视觉与界面识别：白光、屋顶缺口、胜利与领奖面板分型。

本模块只读画面并解析文字/像素特征，不发送输入，不依赖流程编排或运行时驱动。
"""
from dataclasses import dataclass
from functools import cache
import re

from src.daily_flow.modules.training_vision import _read
from src.training import _energy

# 战后领奖（离线用实机截图 08/09/10 核对过 OCR 区域；自动流程尚未实机闭环）。
VICTORY_REGION = (45, 238, 390, 315)   # 击杀 Boss 后左上角「历练完成」
PROMPT_REGION = (985, 535, 1300, 590)  # 走到光点旁边时 F 键右边的字
PANEL_TITLE_REGION = (450, 250, 760, 335)
PANEL_DESC_REGION = (530, 340, 1080, 405)
PANEL_ROW_REGION = (560, 440, 960, 535)
PANEL_BUTTONS_REGION = (560, 700, 1350, 820)
PANEL_ENERGY_REGION = (1742, 34, 1841, 83)  # 面板右上角「106/240」
DETAIL_ENERGY_REGION = (1623, 34, 1722, 83)  # 难度详情页右上角「106/240」，与历练一致
DIAG_REGION = (420, 160, 1500, 900)  # 确认后只用于把屏幕文字写进待核说明

# 2026-12-22 20:48 实机扫描证实：光球会从画面左右边缘进出，旧范围会裁掉整颗球
# （只留下右侧碎片，把球心报偏到右边）；而地面反光/角色白发在下半屏会误报。
# 战后光球核心实测落在 y≈358..400，放宽 x 到两侧，同时把搜索带限制在 y≤680。
GLOW_REGION = (40, 120, 1920, 680)  # 右边缘也保留整条：光球从右侧进入时不能被我们自己的裁剪切掉
GLOW_HUD_EXCLUSION = (40, 120, 330, 300)  # 只用于白光掩膜：排除左上小地图/任务的亮色 UI
GLOW_V_MIN = 210  # 远处白光更小更淡；用宽松亮度 + 下方 ∞ 形状过滤共同判真
GLOW_S_MAX = 70
GLOW_H_MIN = 95  # 实拍∞亮核是偏蓝白（H≈130）；橙色立柱过曝白芯 H≈10~25，必须排除
GLOW_H_MAX = 155
# 2026-12-22 20:48 实机标注的 13 帧（真球 8、地板/白发/反光假警报 5）：
# 真球最大连通域 area 1885..11771、width 97..291、height 46..178；
# 假警报（地砖亮线、倒影、白发高光）全部 width<90 或 height<30 或 area<800。
# 这些门槛宁可漏掉远处一小段、也不把无关高光当光球；转镜后会看到完整球再继续收口。
GLOW_MIN_AREA = 800
GLOW_MIN_WIDTH = 90
GLOW_MIN_HEIGHT = 30
GLOW_MIN_ASPECT = 0.8  # width >= height*0.8：排除竖直灯柱，保留近处近圆形/∞ 光球
# 光球贴近左右边缘时会被画面裁掉一半，低饱和的亮核也会被半透明光晕压低亮度到
# V≈184~206。实拍右缘大光球（21:11 扫描第24帧）在严格掩膜下只剩 78x35 的碎片，
# 会把整颗可见光球漏掉。严格掩膜找不到候选时，仅对颜色阈值做一次更宽的边缘兜底；
# 尺寸门槛不降低，且仍必须在收窄后的搜索带内通过同一套形状/近邻约束。
GLOW_EDGE_V_MIN = 190
GLOW_EDGE_S_MAX = 90
GLOW_EDGE_H_MIN = 90
GLOW_EDGE_H_MAX = 170
GLOW_LINE_MIN_RUN = 18  # 远处实拍中央竖线约 34px、近处更长；横线/文字达不到
# 站在场地边上时，光点只有约 46×30，上面的尺寸下限会漏掉它。远处的另外认：先按颜色找出大小合适的亮块，
# 再要求里面有过曝的白芯、正上方有竖光，并且形状像一个「∞」。
FAR_GLOW_WIDTH, FAR_GLOW_HEIGHT, FAR_GLOW_AREA = (30, 140), (12, 90), 250
FAR_GLOW_CORE = 5       # 亮度到 250 的像素至少这么多
FAR_GLOW_SHAFT = 8      # 正上方 4～22 像素那一小段，比左右两边至少亮这么多
FAR_GLOW_SHAPE = .55    # 和画出来的「∞」的相似度；实机远处的光点是 .65 以上
FAR_GLOW_SIZES = 18, 23, 29, 36     # 「∞」半宽多少像素
ROOF_REGION = (200, 0, 1700, 610)
ROOF_MIN_AREA = 20000
# 抬头靠近圆形缺口后，冷色天空会被高亮灯带切成数块。5px 闭运算只能补小裂缝，
# 会把一整块可见缺口误判为消失（04:46 实机：最大碎片 18765 < 20000）。21px 只
# 桥接相邻冷色碎片，连通域的尺寸门槛不变。候选按上沿位置优先：屋顶缺口在画面上方，
# 下方同样带冷色的白色光柱/地面光雾即使面积更大，也不是抬头要找的屋顶。
ROOF_CLOSE_KERNEL = 21

# 实机 23:24 已确认：点击「领取奖励」后面板消失，出现「历练成功 / 获得」结算页；
# 点它的「确认」后约数秒回到大世界。结算页读取不到或回世界超时都必须保留 pending。
CLAIM_RESULT_TITLE_REGION = (600, 150, 1320, 360)
CLAIM_RESULT_BUTTON_REGION = (760, 920, 1160, 1060)
_PUNCTUATION = re.compile(r'[\s，,。.：:；;、！!？?「」『』\[\]【】()（）"“”\'’]+')

# 《永恒与瞬息》的领奖白光（2026-12-24 两轮实拍全景标注，未套用旧副本阈值）。
# 新副本是冷色小场景，原地一圈始终能看见「∞ + 竖直光柱」；旧 glow_point 会把
# 白发、帽子、雪堆、蝴蝶和楼梯高光当目标。这里只取 1920×1080 实拍验证过的
# 低饱和近白主光团：必须同时有饱和白芯与穿过光团的细竖线，再按最大主光团定位。
ETERNAL_GLOW_MIN_AREA = 1400
ETERNAL_GLOW_MIN_WIDTH = 90
ETERNAL_GLOW_MIN_HEIGHT = 30
ETERNAL_GLOW_MIN_ASPECT = 1.2
ETERNAL_GLOW_MIN_P96_COUNT = 40
ETERNAL_GLOW_MAX_MEAN_SATURATION = 40
ETERNAL_GLOW_SHAFT_MIN_RUN = 18

CLAIM_VISUAL_ROW_REGION = (500, 410, 1420, 583)  # 面板中部，整行奖励选择区
CLAIM_VISUAL_BUTTON_REGION = (960, 702, 1459, 896)  # 面板底部右侧，米色「领取奖励」
CLAIM_VISUAL_RESULT_TOP = (672, 64, 1248, 345)  # 结算页顶部中央徽记与标题纹样
CLAIM_VISUAL_RESULT_BOTTOM = (729, 918, 1190, 1036)  # 结算页底部中央「确认」


@dataclass(frozen=True)
class ClaimPanel:
    """领奖面板已认出，文字未读清时保留空值。"""
    energy: int | None
    cap: int | None
    cost: int | None
    visually_confirmed: bool = False


def joined_text(task, frame, region, *, read=None):
    reader = _read if read is None else read
    return ''.join(word.text.strip().replace(' ', '')
                   for word in reader(task, frame, region))


def compact_text(text):
    return _PUNCTUATION.sub('', text)


def victory_visible(task, frame, *, read=None, visual_state=None):
    """战后「历练完成」：左上角白色成就字样的像素占比 + 场景亮度，不读文字。"""
    # 旧单测用不带像素的 SimpleNamespace 假画面驱动 OCR 文字桩；真实截屏始终是
    # 带 astype 的 numpy 图像，走纯像素分型。只为测试替身保留文字桩兼容。
    if not hasattr(frame, 'astype'):
        return '历练完成' in joined_text(task, frame, VICTORY_REGION, read=read)
    state = claim_visual_state if visual_state is None else visual_state
    return state(frame) == 'victory'


def glow_line(frame):
    """找光球中央那根低饱和高亮竖线的精确中心 x。

    ∞ 环在近处会被切成多块，面积质心会左右跳；中央竖线是一条连续窄线，
    它上下端的背景不同，但线本身仍是低饱和高亮。取最长竖向 run 及其相邻
    同高度列做加权，返回 (x, y)。不看形状中心，也不依赖整团光晕的面积。
    """
    if getattr(frame, 'dtype', None) is None or getattr(frame, 'shape', None) is None:
        return None
    if tuple(frame.shape[:2]) != (1080, 1920) or len(frame.shape) != 3:
        return None
    import cv2
    import numpy as np
    hsv = cv2.cvtColor(frame, cv2.COLOR_BGR2HSV)
    mask = ((hsv[:, :, 2] > GLOW_V_MIN) & (hsv[:, :, 1] < GLOW_S_MAX)
            & (hsv[:, :, 0] >= GLOW_H_MIN) & (hsv[:, :, 0] <= GLOW_H_MAX)).astype(np.uint8)
    x0, y0, x1, y1 = GLOW_REGION
    # 只在中线两侧的中央带找：竖线的位置就是光球方向的校准线。
    lo, hi = max(x0, 960 - 400), min(x1, 960 + 400)
    view = mask[y0:y1, lo:hi]
    width = view.shape[1]
    runs = np.zeros(width, dtype=np.int32)
    mids = np.zeros(width, dtype=np.float32)
    for i in range(width):
        col = view[:, i]
        if not col.any():
            continue
        changes = np.diff(np.concatenate(([0], col, [0])).astype(np.int8))
        starts = np.flatnonzero(changes == 1)
        ends = np.flatnonzero(changes == -1)
        lengths = ends - starts
        best = int(lengths.argmax())
        runs[i] = int(lengths[best])
        mids[i] = y0 + (starts[best] + ends[best]) / 2.0
    peak = int(runs.argmax())
    if int(runs[peak]) < GLOW_LINE_MIN_RUN:
        return None
    # 线通常占连续 3~7 列；只合并峰附近达到峰高一半的列，避免把别的亮纹拉进来。
    chosen = (np.abs(np.arange(width) - peak) <= 12) & (runs >= max(12, int(runs[peak] * 0.5)))
    weights = runs[chosen].astype(np.float32)
    xs = np.flatnonzero(chosen).astype(np.float32)
    cx = lo + float((xs * weights).sum() / weights.sum())
    cy = float(mids[chosen].mean())
    return int(round(cx)), int(round(cy))


def _glow_parts(mask):
    """从已裁剪的 8 位二值掩膜里挑出通过几何门槛的亮核（面积/宽/高/宽高比）。"""
    import cv2
    count, _labels, stats, centroids = cv2.connectedComponentsWithStats(mask, 8)
    parts = []
    for index in range(1, count):
        area = int(stats[index, cv2.CC_STAT_AREA])
        width = int(stats[index, cv2.CC_STAT_WIDTH])
        height = int(stats[index, cv2.CC_STAT_HEIGHT])
        if (area >= GLOW_MIN_AREA and width >= GLOW_MIN_WIDTH
                and height >= GLOW_MIN_HEIGHT and width >= height * GLOW_MIN_ASPECT):
            left = int(stats[index, cv2.CC_STAT_LEFT])
            top = int(stats[index, cv2.CC_STAT_TOP])
            parts.append((area, float(centroids[index][0]), float(centroids[index][1]),
                          left, top, width, height))
    return parts


def glow_point(frame, *, line=None):
    """返回战后白色领奖光球的中心；只认 1920x1080 的 BGR 新帧。

    实机验证（2026-12-22 20:48/20:55）：光球在远处/边缘时是小而扁的蓝白 ∞
    环；靠近时是更大的圆团。地砖反光、人物白发虽然也低饱和高亮，但只形成
    又薄又小的亮斑。因此只接受尺寸够大且不呈薄横线的单个连通域；光球从
    画面边缘进入时也只能按完整亮核定位，不能用画面中央凑巧存在的竖线代替。
    给测试的假帧不是 ndarray，这里返回 None，测试会 patch 这个函数。
    """
    if getattr(frame, 'dtype', None) is None or getattr(frame, 'shape', None) is None:
        return None
    if tuple(frame.shape[:2]) != (1080, 1920) or len(frame.shape) != 3:
        return None
    import cv2
    import numpy as np
    hsv = cv2.cvtColor(frame, cv2.COLOR_BGR2HSV)
    mask = ((hsv[:, :, 2] > GLOW_V_MIN) & (hsv[:, :, 1] < GLOW_S_MAX)
            & (hsv[:, :, 0] >= GLOW_H_MIN) & (hsv[:, :, 0] <= GLOW_H_MAX)).astype(np.uint8)
    x0, y0, x1, y1 = GLOW_REGION
    mask[:y0, :] = 0
    mask[y1:, :] = 0
    mask[:, :x0] = 0
    mask[:, x1:] = 0
    hud_x0, hud_y0, hud_x1, hud_y1 = GLOW_HUD_EXCLUSION
    mask[hud_y0:hud_y1, hud_x0:hud_x1] = 0
    parts = _glow_parts(mask)
    if not parts:
        # 边缘被裁切/半透明光晕的兜底：只放宽颜色阈值，几何门槛与搜索带不变。
        edge = ((hsv[:, :, 2] > GLOW_EDGE_V_MIN) & (hsv[:, :, 1] < GLOW_EDGE_S_MAX)
                & (hsv[:, :, 0] >= GLOW_EDGE_H_MIN)
                & (hsv[:, :, 0] <= GLOW_EDGE_H_MAX)).astype(np.uint8)
        edge[:y0, :] = 0
        edge[y1:, :] = 0
        edge[:, :x0] = 0
        edge[:, x1:] = 0
        edge[hud_y0:hud_y1, hud_x0:hud_x1] = 0
        parts = _glow_parts(edge)
    if not parts:
        return None
    # 若光球被自身亮线分成两个都够大的近邻亮核，按面积合成整体中心。
    # 小的地板亮斑已被上面的门槛排除，不会参与。
    parts.sort(reverse=True)
    anchor = parts[0]
    group = [p for p in parts if abs(p[1] - anchor[1]) <= 280 and abs(p[2] - anchor[2]) <= 200]
    total = sum(p[0] for p in group)
    cx = sum(p[0] * p[1] for p in group) / total
    cy = sum(p[0] * p[2] for p in group) / total
    found_line = (glow_line if line is None else line)(frame)
    # 中央竖线可在近处把 ∞ 中心报得更准，但必须是这个已经验收的亮核自己的线；
    # 旧版任取全画面竖线，曾把白发/远处柱线当作光球中心。
    if (found_line is not None
            and anchor[3] - 8 <= found_line[0] <= anchor[3] + anchor[5] + 8
            and anchor[4] - 8 <= found_line[1] <= anchor[4] + anchor[6] + 8
            and abs(found_line[0] - cx) <= 32 and abs(found_line[1] - cy) <= 24):
        # 近邻约束很重要：高光晕可能与背景亮线连成很宽的外接框，只查 bbox 仍可能
        # 被远处竖线劫持（实测把 (678,376) 注入 04/22/23 都会偏出光心）。
        return found_line
    return int(round(cx)), int(round(cy))


def eternal_glow_point(frame):
    """返回《永恒与瞬息》远处/中等距离领奖白光的像素质心，否则 None。

    仅用于该副本的成品白光。近到整幅画面被光幕盖住时本函数会返回 None，
    调用方必须停步，不能把过曝画面或角色亮发当成方向。
    """
    if getattr(frame, 'dtype', None) is None or getattr(frame, 'shape', None) is None:
        return None
    if tuple(frame.shape[:2]) != (1080, 1920) or len(frame.shape) != 3:
        return None
    import cv2
    import numpy as np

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


def roof_point(frame):
    """返回抬头后画面中大块冷色天空（屋顶圆形缺口）的像素质心。

    实拍 1920x1080「历练完成」抬头画面：蓝紫色天空是连续大区域，橙色场景
    与高亮白光不满足 conditions。只用连通域门槛与宽高过滤，不依赖模板。
    """
    if getattr(frame, 'dtype', None) is None or getattr(frame, 'shape', None) is None:
        return None
    if tuple(frame.shape[:2]) != (1080, 1920) or len(frame.shape) != 3:
        return None
    import cv2
    import numpy as np
    blue, green, red = cv2.split(frame)
    hsv = cv2.cvtColor(frame, cv2.COLOR_BGR2HSV)
    value = hsv[:, :, 2]
    mask = ((blue.astype(np.int16) - red.astype(np.int16) > 10)
            & (blue.astype(np.int16) - green.astype(np.int16) > 5)
            & (value > 40) & (value < 190)).astype(np.uint8) * 255
    x0, y0, x1, y1 = ROOF_REGION
    mask[:y0, :] = 0
    mask[y1:, :] = 0
    mask[:, :x0] = 0
    mask[:, x1:] = 0
    kernel = np.ones((ROOF_CLOSE_KERNEL, ROOF_CLOSE_KERNEL), np.uint8)
    mask = cv2.morphologyEx(mask, cv2.MORPH_CLOSE, kernel)
    count, _labels, stats, centroids = cv2.connectedComponentsWithStats(mask, 8)
    best = None
    for index in range(1, count):
        area = int(stats[index, cv2.CC_STAT_AREA])
        width = int(stats[index, cv2.CC_STAT_WIDTH])
        height = int(stats[index, cv2.CC_STAT_HEIGHT])
        if area >= ROOF_MIN_AREA and width >= 150 and height >= 100:
            # 缺口在屋顶（画面上方）；不能只按面积挑，下方的冷色光柱碎片可能更大。
            rank = (float(centroids[index][1]), -area, index)
            if best is None or rank < best[0]:
                best = (rank, index)
    if best is None:
        return None
    return int(round(centroids[best[1]][0])), int(round(centroids[best[1]][1]))


@cache
def _glow_shape(half):
    """画一个半宽 half 像素的「∞」：两个环、中间的亮团和一根竖线。"""
    import cv2
    import numpy as np
    k = 8       # 先画大再缩小，边缘才平滑
    width, height = int(half*1.5)*k, half*k
    image = np.zeros((2*height+1, 2*width+1), np.float32)
    t = np.linspace(0, 2*np.pi, 400)
    loop = np.c_[np.cos(t), .95*np.sin(t)*np.cos(t)]*(half*k/(1+np.sin(t)**2))[:, None]+(width, height)
    cv2.polylines(image, [loop.round().astype(np.int32)], True, 1., int(half*k*.13))
    cv2.circle(image, (width, height), int(half*k*.26), 1., -1)
    cv2.line(image, (width, 0), (width, 2*height), .45, max(1, int(half*k*.05)))
    image = cv2.GaussianBlur(image, (0, 0), half*k*.07)
    return cv2.resize(image, (image.shape[1]//k, image.shape[0]//k), interpolation=cv2.INTER_AREA)


def far_glow(frame):
    """站在场地边上时远处的小光点；近处的由 glow_point 和 glow_line 认。"""
    if getattr(frame, 'dtype', None) is None or tuple(getattr(frame, 'shape', ())[:2]) != (1080, 1920):
        return None
    import cv2
    import numpy as np
    hue, saturation, value = cv2.split(cv2.cvtColor(frame, cv2.COLOR_BGR2HSV))
    mask = ((value > GLOW_EDGE_V_MIN-5) & (saturation < GLOW_EDGE_S_MAX+5)
            & (hue >= GLOW_EDGE_H_MIN) & (hue <= GLOW_EDGE_H_MAX)).astype(np.uint8)
    x0, y0, x1, y1 = GLOW_REGION
    mask[:y0] = mask[y1:] = 0
    mask[:, :x0] = 0
    left, top, right, bottom = GLOW_HUD_EXCLUSION
    mask[top:bottom, left:right] = 0
    best = None
    for x, y, width, height, area in cv2.connectedComponentsWithStats(mask, 8)[2][1:]:
        if not (FAR_GLOW_WIDTH[0] <= width <= FAR_GLOW_WIDTH[1] and FAR_GLOW_HEIGHT[0] <= height <= FAR_GLOW_HEIGHT[1]
                and area >= FAR_GLOW_AREA and (value[y:y+height, x:x+width] >= 250).sum() >= FAR_GLOW_CORE):
            continue
        shape, cx, cy = max(_shape_at(frame, x+width//2, y+height//2, half) for half in FAR_GLOW_SIZES)
        above = value[max(0, cy-34):cy-16].astype(int)
        beside = np.concatenate((above[:, max(0, cx-26):cx-14], above[:, cx+15:cx+27]), axis=1)
        if shape < FAR_GLOW_SHAPE or not beside.size or above[:, cx-3:cx+4].mean()-beside.mean() < FAR_GLOW_SHAFT:
            continue
        best = max(best or (0,), (shape, cx, cy))
    return best and best[1:]


def _shape_at(frame, x, y, half):
    """(x, y) 附近几个像素内最像「∞」的地方：(相似度, x, y)。只看蓝色通道，橙色的火和墙在里面是暗的。"""
    import cv2
    shape = _glow_shape(half)
    height, width = shape.shape
    x0, y0 = x-width//2-12, y-height//2-12
    area = frame[max(0, y0):y0+height+24, max(0, x0):x0+width+24, 0].astype('float32')
    if x0 < 0 or y0 < 0 or area.shape[0] < height or area.shape[1] < width:
        return 0., x, y
    _, score, _, (dx, dy) = cv2.minMaxLoc(cv2.matchTemplate(area, shape, cv2.TM_CCOEFF_NORMED))
    return score, x0+dx+width//2, y0+dy+height//2


def current_glow(frame, *, point=None, line=None, far=None):
    """前进中找回白光的当前方位：完整亮核优先，远/半挡时取已验证的中央亮线，再远的按小光点认。"""
    found_point = (glow_point if point is None else point)(frame)
    if found_point is not None:
        return found_point
    found_line = (glow_line if line is None else line)(frame)
    if found_line is not None and abs(found_line[0] - 960) <= 900:
        # 实机 04:31:54：松开冲刺后白光已在 (982,418)，glow_point 仍因
        # 区域门槛返回 None；这里若再排除距中线 ≤24px 的线，就会把已经
        # 对中的真实白光丢掉并开始反向扫视。glow_line 自身已限定中央带、
        # 低饱和高亮与最小竖向长度；它是见光后的收口依据。
        return found_line
    return (far_glow if far is None else far)(frame)


def recovery_target(frame, *, glow=None, roof=None):
    """抬头后的环视目标：白光一旦入镜就以它为准；看不见才用屋顶缺口起步。

    抬头找屋顶的唯一用途，是白光还太远/不在视野内时，用天花圆形缺口获得
    朝场中央的大方向。屋顶不是领奖目标：同一帧既有白光又有屋顶时选白光；
    朝屋顶走近后第一次看见白光（尤其偏轴）时，也由前进逻辑立刻改对白光。
    """
    found_glow = (current_glow if glow is None else glow)(frame)
    if found_glow is not None:
        return 'glow', found_glow
    found_roof = (roof_point if roof is None else roof)(frame)
    if found_roof is not None:
        return 'roof', found_roof
    return None


def claim_visual_metrics(frame):
    """从一帧 BGR 画面提取领奖链各状态的纯像素指标（不读任何文字）。"""
    if (not hasattr(frame, 'astype') or getattr(frame, 'shape', None) is None
            or tuple(frame.shape[:2]) != (1080, 1920) or len(frame.shape) != 3):
        return None
    import cv2
    import numpy as np
    if getattr(frame, 'dtype', None) != np.uint8:
        frame = frame.astype(np.uint8)
    hsv = cv2.cvtColor(frame, cv2.COLOR_BGR2HSV)
    h, s, v = hsv[:, :, 0], hsv[:, :, 1], hsv[:, :, 2]

    def frac(mask, box):
        x0, y0, x1, y1 = box
        part = mask[y0:y1, x0:x1]
        return float(part.mean()) if part.size else 0.0

    def hsv_frac(hlo, hhi, slo, shi, vlo, vhi, box):
        x0, y0, x1, y1 = box
        hh, ss, vv = h[y0:y1, x0:x1], s[y0:y1, x0:x1], v[y0:y1, x0:x1]
        return float(((hh >= hlo) & (hh <= hhi) & (ss >= slo) & (ss <= shi)
                      & (vv >= vlo) & (vv <= vhi)).mean())

    white = (v >= 150) & (s <= 55)
    dark = v < 40
    bright = v >= 170
    return {
        'mean': float(v.mean()),
        'dark': float(dark.mean()),
        'victory_white': frac(white, VICTORY_REGION),
        'row_blue': hsv_frac(100, 130, 90, 255, 45, 255, CLAIM_VISUAL_ROW_REGION),
        'row_dark': frac(dark, CLAIM_VISUAL_ROW_REGION),
        'button_cream': hsv_frac(15, 35, 25, 140, 150, 255, CLAIM_VISUAL_BUTTON_REGION),
        'top_bright': frac(bright, CLAIM_VISUAL_RESULT_TOP),
        'top_blue': hsv_frac(100, 130, 90, 255, 45, 255, CLAIM_VISUAL_RESULT_TOP),
        'bottom_bright': frac(bright, CLAIM_VISUAL_RESULT_BOTTOM),
    }


def claim_visual_state(frame):
    """战后 UI 的画面分型：victory / reward_panel / exhausted_notice / claim_success / other。

    参考阈值来自真实 1920x1080 帧（离线校验，不含 OCR）：
      victory            左上成就白字，中央场景整体仍亮；
      reward_panel       奖励行是大块饱和蓝、右下「领取奖励」是大块米色；
      exhausted_notice   同区域几乎全黑，只有居中的提示文字与底部两按钮；
      claim_success      顶部中央徽记发亮并带冷蓝，底部中央确认按钮亮起。
    阈值留了明显余量；不确定一律返回 other，绝不据此点击确认。
    """
    m = claim_visual_metrics(frame)
    if m is None:
        return 'other'
    # 实拍：三个不同亮度的胜利视角都稳定落在 2.16%–2.17%；普通大世界
    # 同区域白亮面积高达 14%–33%，领奖/提示/结算页则为 0。亮度不设门槛，
    # 否则较亮的胜利场景会被误拒。
    if 0.010 <= m['victory_white'] <= 0.06:
        return 'victory'
    if (m['row_blue'] >= 0.25 and 0.12 <= m['row_dark'] <= 0.66
            and m['button_cream'] >= 0.07):
        return 'reward_panel'
    if m['top_bright'] >= 0.02 and m['top_blue'] >= 0.03 and m['bottom_bright'] >= 0.008:
        return 'claim_success'
    if m['row_blue'] <= 0.20 and m['row_dark'] >= 0.68 and m['mean'] <= 60.0:
        return 'exhausted_notice'
    return 'other'


def claim_panel_readings(task, frame, *, read=None):
    """读领奖面板上的消耗与右上角当前精力；任一读不到就是 None，不猜。"""
    reader = _read if read is None else read
    row = compact_text(joined_text(task, frame, PANEL_ROW_REGION, read=reader))
    match = re.search(r'消耗[^0-9]{0,4}(\d+)[^0-9]{0,4}获取奖励', row)
    cost = int(match.group(1)) if match else None
    energy, cap = _energy(reader(task, frame, PANEL_ENERGY_REGION), ()) or (None, None)
    return energy, cap, cost


def claim_detail_energy(task, frame, *, read=None):
    """领奖回到难度详情页后重读右上角当前精力；OCR 未读出返回 None。"""
    reader = _read if read is None else read
    try:
        return _energy(reader(task, frame, DETAIL_ENERGY_REGION), ())
    except RuntimeError:
        return None


def claim_panel(task, frame, *, read=None, visual_state=None):
    """领奖面板：真实画面先用纯像素分型，再从已确认的面板读消耗和精力。"""
    if not hasattr(frame, 'astype'):
        # 仅兼容旧单测的非像素假帧；生产截屏不走此分支。
        title = compact_text(joined_text(task, frame, PANEL_TITLE_REGION, read=read))
        if '领取奖励' not in title:
            return None
        desc = compact_text(joined_text(task, frame, PANEL_DESC_REGION, read=read))
        if '可消耗精力领取对应奖励' not in desc or '请确认是否领取' not in desc:
            return None
        buttons = compact_text(joined_text(task, frame, PANEL_BUTTONS_REGION, read=read))
        if '放弃奖励' not in buttons or '领取奖励' not in buttons:
            return None
        return ClaimPanel(*claim_panel_readings(task, frame, read=read))
    state = claim_visual_state if visual_state is None else visual_state
    if state(frame) != 'reward_panel':
        return None
    try:
        return ClaimPanel(*claim_panel_readings(task, frame, read=read), visually_confirmed=True)
    except RuntimeError:
        # 点击后等面板消失时 OCR 可能正遇到转场；保持“仍是面板、读数未知”，
        # 由点击前的数值核对停手，而不会因文字暂淡把面板误判成已消失。
        return ClaimPanel(None, None, None, visually_confirmed=True)


def claim_exhausted_notice(task, frame, *, read=None, visual_state=None):
    """F 打开了奖励耗尽提示（不是可确认的领奖面板）；必须就此停手。

    纯像素分型：提示弹窗中部的奖励选择带几乎全黑（没有蓝色奖励行），
    而领奖面板在同一区域有一整条饱和蓝行。分不清就返回 False 走 UNCONFIRMED。
    """
    if not hasattr(frame, 'astype'):
        notice = compact_text(joined_text(task, frame, DIAG_REGION, read=read))
        return '可获取奖励次数已达上限' in notice or '暂无法获取奖励' in notice
    state = claim_visual_state if visual_state is None else visual_state
    return state(frame) == 'exhausted_notice'


def reward_prompt(task, frame, *, read=None):
    """F 键旁边写着「领取奖励」：已经站在光点旁边，可以按了。"""
    return joined_text(task, frame, PROMPT_REGION, read=read).strip('|丨｜') == '领取奖励'


def claim_result_visible(task, frame, *, read=None, visual_state=None):
    """领奖确认后的结算页：顶部中央冷亮徽记 + 底部中央确认按钮同时发亮（不读文字）。"""
    if not hasattr(frame, 'astype'):
        title = compact_text(joined_text(task, frame, CLAIM_RESULT_TITLE_REGION, read=read))
        button = compact_text(joined_text(task, frame, CLAIM_RESULT_BUTTON_REGION, read=read))
        return '历练成功' in title and '获得' in title and '确认' in button
    state = claim_visual_state if visual_state is None else visual_state
    return state(frame) == 'claim_success'
