import base64
import sys
import unittest
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

try:
    import cv2
    import numpy as np
    from src.daily_flow.modules import gather_travel as travel
except ModuleNotFoundError as error:
    if error.name not in ('numpy', 'cv2'):
        raise
    np = None


@unittest.skipIf(np is None, '需要 NumPy 和 OpenCV')
class GatherTravelTests(unittest.TestCase):
    def setUp(self):
        self.point = (960, 540)
        self.map = np.full((1080, 1920, 3), 50, np.uint8)
        rng = np.random.default_rng(5)
        for x, y, w, h, level in rng.integers((752, 355, 10, 10, 80), (1150, 700, 46, 46, 220), (130, 5)):
            cv2.rectangle(self.map, (x, y), (x+w, y+h), (int(level),)*3, -1)
        cv2.circle(self.map, self.point, 22, (10, 240, 180), -1)
        self.tile = travel._crop(self.map, self.point)
        self.mark = {'title': '测试图钉', 'tile': base64.b64encode(self.tile).decode('ascii')}

    def test_mark_and_preview(self):
        self.assertTrue(np.array_equal(travel._load(self.mark), self.tile))
        preview = base64.b64decode(travel._preview(self.map, self.point))
        self.assertEqual(cv2.imdecode(np.frombuffer(preview, np.uint8), 1).shape, (320, 640, 3))
        with self.assertRaises(RuntimeError):
            travel._crop(self.map, (100, 90))
        for item in (None, {}, dict(self.mark, tile='*' * len(self.mark['tile']))):
            with self.assertRaises(RuntimeError):
                travel._load(item)

    def test_shift_zoom_and_changed_hover(self):
        finder = travel._Finder(self.tile)
        for zoom in (.8, 1., 1.3):
            matrix = cv2.getRotationMatrix2D(self.point, 0., zoom)
            matrix[:, 2] += [266, -75]
            view = cv2.warpAffine(self.map, matrix, (1920, 1080))
            cv2.circle(view, (1226, 465), 37, (0, 0, 0), -1)
            self.assertEqual(finder.find(view), (1226, 465))

    def test_wrong_area_and_duplicate_area(self):
        finder = travel._Finder(self.tile)
        unrelated = np.full_like(self.map, 55)
        cv2.circle(unrelated, self.point, 22, (10, 240, 180), -1)
        self.assertIsNone(finder.find(unrelated))
        duplicate = self.map.copy()
        duplicate[340:740, 140:620] = self.map[340:740, 720:1200]
        self.assertIsNone(finder.find(duplicate))

    def test_panel_requires_direct_travel_and_text(self):
        frame = np.full_like(self.map, 28)
        frame[:, 1322:1324] = (70, 130, 160)
        for name, x in (('前往', 1491), ('快速移动', 1620)):
            page = frame.copy()
            image = travel.map_travel._mark(name)
            h, w = image.shape
            left, top = x-w//2, 988-h//2
            page[top:top+h, left:left+w] = image[..., None]
            with patch.object(travel, 'read', return_value=[('测试图钉', (1, 2))]):
                expected = ('测试图钉', (1620, 988)) if name == '快速移动' else None
                self.assertEqual(travel._detail(page, None), expected)
            with patch.object(travel, 'read', return_value=[]):
                self.assertIsNone(travel._detail(page, None))

    def test_no_travel_on_wrong_title_or_late_change(self):
        task, native = MagicMock(), MagicMock()
        win = SimpleNamespace(GetAsyncKeyState=lambda _: 0)
        with patch.dict(sys.modules, win32api=win), patch.object(travel, '_Map') as page, \
                patch.object(travel, '_Finder') as finder, patch.object(travel, '_detail', return_value=None):
            finder.return_value.find.return_value = self.point
            page.return_value.open.return_value = ('错误图钉', self.point)
            with self.assertRaisesRegex(RuntimeError, '不一致'):
                travel.travel(task, native, None, task.note, self.mark)
            native.click_client.assert_not_called()
            native.click_client.side_effect = lambda action, pos, guard: guard()
            page.return_value.open.return_value = ('测试图钉', self.point)
            with self.assertRaisesRegex(RuntimeError, '地点或按钮变化'):
                travel.travel(task, native, None, task.note, self.mark)

    def test_bind_then_travel_stops_at_world(self):
        win = MagicMock()
        win.GetAsyncKeyState.side_effect = [0x8000, 0, 0, 0]
        win.WindowFromPoint.return_value = 55
        win.ScreenToClient.return_value = self.point
        task, native = MagicMock(), MagicMock()
        native.target, native.size = 55, (1920, 1080)
        page = travel._Map(task, native, None)
        page.guard, page.ready = MagicMock(), MagicMock(return_value=True)
        page.frame = MagicMock(return_value=self.map)
        native.click_client.side_effect = lambda action, point, guard: guard()
        with patch.dict(sys.modules, win32api=win, win32gui=win), patch.object(travel, '_Map', return_value=page), \
                patch.object(travel, '_detail', return_value=('测试图钉', (1620, 988))), \
                patch.object(travel.street_vision, 'read_ring', side_effect=[None, True, True, True]) as world:
            mark = travel.bind(task, native, None, task.note)
            self.assertEqual(mark['title'], '测试图钉')
            self.assertEqual(native.click_client.call_count, 1)
            travel.travel(task, native, None, task.note, mark)
            events = [call.args[:2] for call in native.click_client.call_args_list]
            self.assertEqual(events, [('gather_pin', self.point)]*2 + [('gather_travel', (1620, 988))])
            self.assertEqual(world.call_count, 4)

    def test_never_open_panel_with_competing_assist(self):
        task, native, lease = MagicMock(), MagicMock(), MagicMock(spec=['assert_valid'])
        task.executor.trigger_tasks = [type('TravelAssist', (), {'enabled': True})()]
        with self.assertRaisesRegex(RuntimeError, '地图快速传送'):
            travel._Map(task, native, lease).frame()
        native.click_client.assert_not_called()
        task.next_frame.assert_not_called()

    def test_lease_required_before_frame(self):
        task, native, lease = MagicMock(), MagicMock(), MagicMock(spec=['assert_valid'])
        lease.assert_valid.side_effect = RuntimeError('租约无效')
        with self.assertRaisesRegex(RuntimeError, '租约无效'):
            travel._Map(task, native, lease).frame()
        task.next_frame.assert_not_called()
        native.click_client.assert_not_called()
