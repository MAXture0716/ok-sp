"""北教堂区脚手架定位。只用几何示意与合成读数。"""
from types import SimpleNamespace
import unittest
from unittest.mock import Mock

import numpy as np

from src.daily_flow.frame_gate import FrameGate
from src.daily_flow.modules.exploration import grid_core as core


def frame(x=960, channels=3):
    a = np.zeros((1080, 1920, channels), np.uint8)
    a[117:177, x-58:x+58, :3] = (192, 170, 141)
    a[180:220, x-25:x+25, :3] = (96, 230, 252)
    return a


def words(metres=5, notice=''):
    labels = ['关闭故障电网', '使用液银操控', '将电激核心搬运到指',
              '定位置', '按下重置', f'{metres}m', f'{metres}m', notice]
    return [[(s, .99) for s in labels]]


class CoreTests(unittest.TestCase):
    def observe(self, frames=None, rows=None, ids=('grid', 'grid'), stamps=(1., 2.), check=None):
        ocr = Mock()
        ocr.ocr.side_effect = rows or [words(), words()]
        task = SimpleNamespace(executor=SimpleNamespace(ocr_lib=Mock(return_value=ocr)), sleep=Mock())
        data = iter(zip(frames or [frame(), frame(966)], stamps))

        def fetch():
            a, task.executor._last_frame_time = next(data)
            return a

        task.next_frame = fetch
        return core.observe(task, FrameGate(), client_size=(1920, 1080), target_id='grid',
                            identify=Mock(side_effect=ids), check=check or Mock())

    def test_reports_both_axes_even_when_horizontal_is_close(self):
        self.assertEqual(self.observe(), core.CoreSight('grid', 5, 6, -340))
        self.assertEqual(core.candidate(frame(932, 4)), (-28, -340))

    def test_rejects_foliage_and_partial_or_multiple_objects(self):
        a = frame()
        a[114:180, 835:874] = (192, 170, 141)
        self.assertIsNone(core.candidate(a))
        self.assertIsNone(core.candidate(frame(610) | frame(1350)))
        a = frame()
        a[:180] = 0
        self.assertIsNone(core.candidate(a))
        self.assertIsNone(core.candidate(frame()[:720]))
        self.assertIsNone(core.candidate(frame().astype(np.float32)))

    def test_conflicting_position_scene_or_metres(self):
        self.assertIsNone(self.observe(frames=[frame(), frame(978)]))
        self.assertIsNone(self.observe(frames=[frame(), np.zeros_like(frame())]))
        self.assertIsNone(self.observe(ids=('grid', None)))
        self.assertIsNone(self.observe(ids=('other', 'grid')))
        self.assertIsNone(self.observe(rows=[words(), words(6)]))
        self.assertIsNone(self.observe(rows=[words(11)] * 2))
        self.assertIsNone(self.observe(rows=[words(), words(notice='离开突发事件区域')]))

    def test_original_window_gate_and_cancellation(self):
        a = frame()
        with self.assertRaises(RuntimeError):
            self.observe(frames=[a, a.view()])
        with self.assertRaises(RuntimeError):
            self.observe(stamps=(1., 1.))
        with self.assertRaisesRegex(RuntimeError, '接管'):
            self.observe(check=Mock(side_effect=RuntimeError('接管')))
