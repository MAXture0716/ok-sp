"""采集路线的传送点书签。只点已展开在视野里的地图，不以同图标或固定屏幕位置代替识别。"""
from base64 import b64decode, b64encode
from math import dist
from time import monotonic

import cv2
import numpy as np

from src.daily_flow.frame_gate import FrameGate
from src.daily_flow.key_runtime import check_key_runtime
from src.daily_flow.modules import map_travel, street_ui, street_vision
from src.daily_flow.ocr import read
from src.resolution import supported_size


# 只保存图钉周围 480×400 灰度图。屏幕边缘、标题、UID 和图钉自身不参与特征匹配。
W, H = 240, 200
AREA = (90, 140, 1770, 980)
F7 = 0x76


def _crop(frame, point):
    x, y = point
    a, b, c, d = AREA
    if not a + W <= x <= c - W or not b + H <= y <= d - H:
        raise RuntimeError('请将图钉拖到地图中央附近再标记。')
    return cv2.cvtColor(frame[y-H:y+H, x-W:x+W, :3], cv2.COLOR_BGR2GRAY)


def _preview(frame, point):
    # 与定位使用的灰度图分开。保留地图区名和路网以便找回位置，略去底部 UID 栏。
    image = cv2.resize(frame[:960, :, :3], (640, 320), interpolation=cv2.INTER_AREA)
    center = tuple(round(n / 3) for n in point)
    for width, color in ((5, (0, 0, 0)), (3, (35, 80, 255))):
        cv2.circle(image, center, 17, color, width, cv2.LINE_AA)
    ok, data = cv2.imencode('.jpg', image, [cv2.IMWRITE_JPEG_QUALITY, 90])
    if not ok:
        raise RuntimeError('传送点预览图生成失败。')
    return b64encode(data).decode('ascii')


def _load(mark):
    if isinstance(mark, dict) and isinstance(mark.get('title'), str) and 2 <= len(mark['title']) <= 100:
        data = mark.get('tile')
        if isinstance(data, str) and len(data) == 4 * H * W * 4 // 3:
            try:
                return np.frombuffer(b64decode(data, validate=True), np.uint8).reshape(2*H, 2*W)
            except ValueError:
                pass
    raise RuntimeError('无效的传送点，请重新标记。')


class _Finder:
    def __init__(self, tile):
        self.tile = tile
        self.sift = cv2.SIFT_create(contrastThreshold=.025)
        mask = cv2.circle(np.full_like(tile, 255), (W, H), 50, 0, -1)
        self.keys, self.desc = self.sift.detectAndCompute(tile, mask)
        if len(self.keys) < 15:
            raise RuntimeError('图钉周围地形特征不足，请调整地图缩放后重新标记。')

    def find(self, frame):
        a, b, c, d = AREA
        view = cv2.cvtColor(frame[b:d, a:c, :3], cv2.COLOR_BGR2GRAY)
        keys, desc = self.sift.detectAndCompute(view, None)
        if len(keys) < 15:
            return None
        matches = cv2.BFMatcher().knnMatch(self.desc, desc, k=2)
        good = [p for p, q in matches if p.distance < .72 * q.distance]
        if len(good) < 15:
            return None
        src = np.float32([self.keys[m.queryIdx].pt for m in good])
        dst = np.float32([keys[m.trainIdx].pt for m in good])
        matrix, mask = cv2.estimateAffinePartial2D(src, dst, ransacReprojThreshold=3.)
        if matrix is None or not .65 <= matrix[0, 0] <= 1.55 or abs(matrix[1, 0]) > .025:
            return None
        inliers = src[mask.ravel() == 1]
        if len(inliers) < max(15, len(src)*.55):
            return None
        # 同一个图标上的许多角点不能代表整个街区。匹配点要从各侧包围图钉。
        if cv2.pointPolygonTest(cv2.convexHull(inliers), (W, H), True) < 38:
            return None
        x, y = np.rint(matrix @ [W, H, 1]).astype(int)
        if not (90 < x < view.shape[1]-90 and 90 < y < view.shape[0]-90):
            return None
        # 几何拟合之后再核对周围地形，防止不变的图标群在缩放后给出错误位置。
        aligned = cv2.warpAffine(view, matrix, (2*W, 2*H), flags=cv2.INTER_LINEAR | cv2.WARP_INVERSE_MAP)
        if not self.still(aligned):
            return None
        return int(x+a), int(y+b)

    def still(self, image):
        mask = cv2.circle(np.full_like(self.tile, 255), (W, H), 55, 0, -1)
        value = cv2.matchTemplate(image, self.tile, cv2.TM_CCOEFF_NORMED, mask=mask)[0, 0]
        return bool(np.isfinite(value) and value > .62)


def _detail(frame, task):
    if not map_travel.panel_open(frame) or map_travel.confirm_button(frame):
        return None
    button = map_travel.panel_button(frame)
    if not button or button[0] != map_travel.TRAVEL:
        return None
    words = read(frame, task, street_ui.SPOT_AREA)
    title = ''.join(word for word, _ in words)
    if 2 <= len(title) <= 100:
        return title, button[1]


class _Map:
    def __init__(self, task, native, lease):
        self.task, self.native, self.lease = task, native, lease
        self.gate = FrameGate()

    def guard(self):
        self.lease.assert_valid()
        # 标记结束或核对失败后，若仍有详情栏，常驻快速传送会在租约释放时立刻接手。
        if any(type(t).__name__ == 'TravelAssist' and t.enabled
               for t in getattr(self.task.executor, 'trigger_tasks', ()) or ()):
            raise RuntimeError('请先关闭「地图快速传送」常驻辅助，避免它在采集任务结束后代点传送。')
        if getattr(self.native, 'is_child_session', False):
            raise RuntimeError('传送点标记和自动传送仅支持前台 16:9 窗口。')
        check_key_runtime(self.task)
        self.native.check()  # 原生窗口绑定、前台、F10
        if self.native.is_background or not supported_size(self.native.size):
            raise RuntimeError('传送点标记和自动传送仅支持前台 16:9 窗口。')

    def frame(self):
        self.guard()
        return self.gate.accept(self.task.next_frame(), self.task.executor, client_size=self.native.size)

    def ready(self, frame):
        return not map_travel.panel_open(frame) and street_ui.ready(frame, self.task, None)

    def select(self, point, check):
        def guard():
            frame = self.frame()
            if not self.ready(frame) or not check(frame):
                raise RuntimeError('地图位置变化，停止点击。')
            self.guard()
        self.native.click_client('gather_pin', point, guard)

    def open(self, point, check):
        self.select(point, check)
        end, prior = monotonic() + 7, None
        self.task.sleep(.5)
        while monotonic() < end:
            value = _detail(self.frame(), self.task)
            if value and value == prior:
                return value
            prior = value
            self.task.sleep(.15)
        raise RuntimeError('没能确认图钉名称及「快速移动」，请选能直接传送的图钉。')


def bind(task, native, lease, note):
    """用户把鼠标放到地图上的图钉并按 F7。标记不点击「快速移动」。"""
    import win32api
    import win32gui
    page = _Map(task, native, lease)
    note('打开大地图，关闭详情，移到中央附近的图钉上按 F7，随后松手')
    end, down = monotonic() + 120, False
    while monotonic() < end:
        page.guard()
        if win32api.GetAsyncKeyState(F7) & 0x8000:
            down = True
        elif down:
            break
        task.sleep(.03)
    else:
        raise RuntimeError('等待 F7 超时。')
    cursor = win32gui.GetCursorPos()
    if win32gui.WindowFromPoint(cursor) != native.target:
        raise RuntimeError('鼠标没有停在游戏窗口。')
    x, y = win32gui.ScreenToClient(native.target, cursor)
    point = round(x * 1920 / native.size[0]), round(y * 1080 / native.size[1])
    frame = page.frame()
    if not page.ready(frame):
        raise RuntimeError('没有看到地图左上角的探索度，请收起右侧详情再标记。')
    tile = _crop(frame, point)
    finder = _Finder(tile)
    located = finder.find(frame)
    if located is None or dist(located, point) > 4:
        raise RuntimeError('图钉周围地图无法唯一定位，请调整缩放再标记。')
    title, _ = page.open(point, lambda f: finder.still(_crop(f, point)))
    return {'title': title, 'preview': _preview(frame, point), 'tile': b64encode(tile.tobytes()).decode('ascii')}


def travel(task, native, lease, note, mark):
    """从当前可见地图选点，回到大世界后由调用方核对路线起点。"""
    import win32api
    finder = _Finder(_load(mark))
    page = _Map(task, native, lease)
    note(f'请在大地图显示「{mark["title"]}」附近，收起详情，保持与标记时相近的缩放，松开鼠标')
    end, prior = monotonic() + 90, None
    while monotonic() < end:
        frame = page.frame()
        if not win32api.GetAsyncKeyState(1) & 0x8000 and page.ready(frame):
            point = finder.find(frame)
            if point and prior and dist(prior, point) <= 3:
                break
            prior = point
        else:
            prior = None
        task.sleep(.25)
    else:
        raise RuntimeError('没有在可见地图中确认该传送点，请拖到对应区域并恢复标记时的缩放。')

    def same_map(frame):
        found = finder.find(frame)
        return found is not None and dist(found, point) <= 4

    title, target = page.open(point, same_map)
    if title != mark['title']:
        raise RuntimeError(f'当前地点「{title}」与标记「{mark["title"]}」不一致，未传送。')

    return depart(page, task, native, title, target, note)


def depart(page, task, native, title, target, note):
    """已核对入口后，只接受同一标题、同一位置的直接快速移动。"""

    def guard():
        if _detail(page.frame(), task) != (title, target):
            raise RuntimeError('地点或按钮变化，已取消传送。')
        page.guard()

    note(f'已核对「{title}」，等待传送结束')
    native.click_client('gather_travel', target, guard)
    end, seen = monotonic() + 60, 0
    while monotonic() < end:
        task.sleep(.25)
        frame = page.frame()
        seen = seen+1 if not map_travel.panel_open(frame) and street_vision.read_ring(frame) else 0
        if seen >= 3:
            return
    raise RuntimeError('未确认传送回到大世界，停止采集。')
