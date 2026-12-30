"""只读大地图定位。输入是已确认在大地图页面的 1920×1080 截图，输出只说明底图投影。

地面底图不包含当前账号的解锁状态、图标或楼层，调用方仍须核对点位和快速移动按钮。
"""
import cv2
import numpy as np


# 避开探索度、右边控件、底部操作栏。边长为 8 的倍数，保证缩放前后换算一致。
LEFT, TOP, WIDTH, HEIGHT = 144, 136, 1600, 800
VIEW_SCALE = .625
TILE = 1024
BASE_SCALE = .75


def _points(keys, factor):
    # cv2.resize 以像素中心采样。忽略半像素会在地图放大后引入固定偏移。
    return (np.float32([k.pt for k in keys]) + .5) / factor - .5


def _fit(source, target):
    """先去掉异点，再按无旋转、等比例的屏幕投影重新拟合。"""
    if len(source) < 16:
        return None
    matrix, mask = cv2.estimateAffinePartial2D(source, target, ransacReprojThreshold=4., maxIters=1500)
    if matrix is None or abs(matrix[1, 0]) > matrix[0, 0]*.004:
        return None
    good = mask.ravel() == 1
    for _ in range(2):
        a, b = source[good].astype(float), target[good].astype(float)
        if len(a) < max(16, len(source)*.40):
            return None
        if cv2.contourArea(cv2.convexHull(b.astype(np.float32))) < WIDTH*HEIGHT*.06:
            return None
        ca, cb = a.mean(axis=0), b.mean(axis=0)
        scale = ((a-ca)*(b-cb)).sum()/max(1., ((a-ca)**2).sum())
        if not .58 <= scale <= 2.75:
            return None
        offset = cb - scale*ca
        good = np.linalg.norm(source*scale+offset-target, axis=1) < 3.5
    return float(scale), float(offset[0]), float(offset[1])


def _agreement(ground, view, result):
    """再看特征点以外的路网。有图标、文字或分区明暗变化时，分别核对 8×4 个区域。"""
    scale, x, y = result
    # 用半分辨率核验，图标遮盖或边缘图外区域不必全部通过。
    transform = np.float64([[scale/2, 0, (x-LEFT-.5)/2], [0, scale/2, (y-TOP-.5)/2]])
    size = WIDTH//2, HEIGHT//2
    aligned = cv2.warpAffine(ground, transform, size, flags=cv2.INTER_LINEAR)
    actual = cv2.resize(view, size, interpolation=cv2.INTER_AREA)
    def blocks(image):
        blurred = cv2.GaussianBlur(image, (5, 5), 1.2)
        values = blurred.reshape(4, 100, 8, 100).astype(np.float32)
        return values-values.mean(axis=(1, 3), keepdims=True)
    a, b = blocks(aligned), blocks(actual)
    aa, bb, ab = ((u*v).mean(axis=(1, 3)) for u, v in ((a, a), (b, b), (a, b)))
    good = (aa > 36) & (bb > 16) & (ab > .5*np.sqrt(aa*bb))
    return good.sum() >= 8 and good.any(axis=0).sum() >= 4 and good.any(axis=1).sum() >= 2


class AtlasMatcher:
    """每次任务复用一个实例。按块限制特征数量，避免整张大地图生成 SIFT 金字塔。"""

    def __init__(self, ground):
        if not isinstance(ground, np.ndarray) or ground.dtype != np.uint8 or ground.ndim != 2:
            raise ValueError('大地图底图必须为灰度图')
        self.ground = ground
        self.sift = cv2.SIFT_create(nfeatures=1600, contrastThreshold=.025)
        points, features = [], []
        height, width = ground.shape
        for y in range(0, height, TILE):
            for x in range(0, width, TILE):
                tile = ground[y:y+TILE, x:x+TILE]
                if min(tile.shape) < 64:
                    continue
                reduced = cv2.resize(tile, None, fx=BASE_SCALE, fy=BASE_SCALE, interpolation=cv2.INTER_AREA)
                keys, desc = self.sift.detectAndCompute(reduced, None)
                if len(keys) >= 2:
                    points.append(_points(keys, BASE_SCALE) + np.float32([x, y]))
                    features.append(desc)
        if not features:
            raise ValueError('底图没有足够的地形特征')
        self.points = np.concatenate(points)
        self.index = cv2.FlannBasedMatcher(dict(algorithm=1, trees=4), dict(checks=64))
        self.index.add([np.concatenate(features)])
        self.index.train()

    def locate(self, frame):
        """返回 screen = map * scale + (tx, ty) 的 (scale, tx, ty)。无法唯一确定则返回 None。"""
        if (not isinstance(frame, np.ndarray) or frame.dtype != np.uint8 or frame.ndim != 3
                or frame.shape[:2] != (1080, 1920) or frame.shape[2] not in (3, 4)):
            return None
        view = cv2.cvtColor(frame[TOP:TOP+HEIGHT, LEFT:LEFT+WIDTH], cv2.COLOR_BGR2GRAY)
        reduced = cv2.resize(view, None, fx=VIEW_SCALE, fy=VIEW_SCALE, interpolation=cv2.INTER_AREA)
        keys, desc = self.sift.detectAndCompute(reduced, None)
        if len(keys) < 16:
            return None
        pairs = self.index.knnMatch(desc, k=2)
        # 一处底图特征只计一次，限制重复图标的影响。
        valid = {m.trainIdx: m.queryIdx for m, n in pairs if m.distance < .74*n.distance}
        if len(valid) < 16:
            return None
        source = self.points[list(valid)]
        target = _points(keys, VIEW_SCALE)[list(valid.values())] + np.float32([LEFT, TOP])
        result = _fit(source, target)
        if not result or not _agreement(self.ground, view, result):
            return None
        # 拖图/切换时偶尔只更新了半个画面。另一批特征也能拼出一张地图时，等稳定帧。
        scale, x, y = result
        other = np.linalg.norm(source*scale+np.float32([x, y])-target, axis=1) > 12
        if other.sum() >= 16 and _fit(source[other], target[other]):
            return None
        return result
