"""目标行「击败所有敌人：0/2」：左侧的红底交叉剑证明在战斗，右侧两个数字相同证明已打完。

街头揭发和剧情里的战斗没有倒计时，靠图标确认目标是「击败敌人」。图标不透明，模板只取圆内，不含会变的背景。
最后一个敌人倒下后图标还会留约 2 秒，所以另看数字。不认具体是几，只比较斜杠两边的字形。"""
from pathlib import Path

import numpy as np

BOX = (20, 235, 90, 308)  # 1080p 坐标
SCORE = .70  # 实测 4K 原图及其缩成 2K、1K：战斗中 0.73～1.00，其余约 2600 张最高 0.49
SLASH = .65  # 斜杠不在原位（两位数、别的文字、被特效盖住）就不判断
SAME = .75   # 两个字形的相似度：相同 0.76 以上，不同最高 0.68（3 和 5）
STROKE = .40  # 对齐后单个笔画的最大差：相同多在 0.30 以下，不同 0.48 以上；1/4、3/8 靠它分开
SIMPLE = .60
_ASSETS = Path(__file__).resolve().parents[3]/'assets/templates'
_cache = {}


def _image(name, flag):
    if name not in _cache:
        import cv2
        path = _ASSETS/name
        _cache[name] = cv2.imdecode(np.fromfile(path, np.uint8), flag) if path.is_file() else None
    return _cache[name]


def _locate(frame):
    """图标左上角；没有图标时为 None。整行文字随图标一起左右浮动几像素。"""
    import cv2
    icon = _image('sp_auto_fight_icon_1920x1080_38_258.png', cv2.IMREAD_COLOR)
    if icon is None:
        return None
    x, y, r, b = BOX
    _, score, _, at = cv2.minMaxLoc(cv2.matchTemplate(frame[y:b, x:r, :3], icon, cv2.TM_CCOEFF_NORMED))
    return (x+at[0], y+at[1]) if score >= SCORE else None


def visible(frame):
    return _locate(frame) is not None


def _spread(glyph):
    low, high = np.percentile(glyph, (30, 97))
    return (glyph.astype(np.float32)-low)/max(20, high-low)


def cleared(frame):
    """「2/2」这类两边相同的数字。看不清时为 False，由图标消失来停手。"""
    import cv2
    at, slash = _locate(frame), _image('sp_auto_fight_slash_1920x1080_234_260.png', cv2.IMREAD_GRAYSCALE)
    if at is None or slash is None:
        return False
    # 白字取三个颜色里最暗的一个，火光和红色滤镜就不会显得和字一样亮。
    line = frame[at[1]-3:at[1]+33, at[0]:at[0]+260, :3].min(2)
    _, score, _, spot = cv2.minMaxLoc(cv2.matchTemplate(line[1:34, 190:213], slash, cv2.TM_CCOEFF_NORMED))
    if score < SLASH:
        return False
    dx, dy = spot[0]-6, spot[1]-4
    left, right = line[6+dy:26+dy, 185+dx:198+dx], line[4+dy:28+dy, 203+dx:220+dx]
    if left.shape != (20, 13) or right.shape != (24, 17):
        return False
    _, score, _, (x, y) = cv2.minMaxLoc(cv2.matchTemplate(right, left, cv2.TM_CCOEFF_NORMED))
    if score < SAME:
        return False
    gap = cv2.blur(_spread(right[y:y+20, x:x+13])-_spread(left), (3, 3))
    return float(np.abs(gap[1:-1, 1:-1]).max()) <= STROKE


def simple_mode(frame):
    """右侧的「简化模式」和圆形图标。去掉背景只比笔画：街头战斗 0.76 以上，没有这行字的对决强敌最高 0.34。
    按键栏有两种布局，左右差 60 像素，两处都要找。"""
    import cv2
    mark = _image('sp_auto_fight_simple_1920x1080_1814_497.png', cv2.IMREAD_GRAYSCALE)
    if mark is None:
        return False
    strokes = cv2.morphologyEx(frame[483:541, 1730:1920, :3].min(2), cv2.MORPH_TOPHAT, np.ones((9, 9), np.uint8))
    return float(cv2.matchTemplate(strokes, mark, cv2.TM_CCOEFF_NORMED).max()) >= SIMPLE
