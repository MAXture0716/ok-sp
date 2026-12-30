"""本地 OCR 结果与原生帧检查，不发送游戏输入。"""
from types import SimpleNamespace
import unittest
from unittest.mock import Mock

import numpy as np

from src.daily_flow.frame_gate import FrameGate
from src.daily_flow.modules.exploration import grid_distance as grid


def result(value='6m', notice=('', 0.0)):
    parts = ['关闭故障电网', '使用液银操控', '将电激核心搬运到指', '定位置', '按下重置', value, value]
    return [[(s, np.float32(.97)) for s in parts] + [notice]]


class GridDistanceTests(unittest.TestCase):
    def setUp(self):
        self.a = np.zeros((1080, 1920, 3), dtype=np.uint8)
        self.b = self.a.copy()
        self.ocr = Mock()
        self.executor = SimpleNamespace(ocr_lib=Mock(return_value=self.ocr))
        self.task = SimpleNamespace(executor=self.executor, sleep=Mock())

    def observe(self, *, frames=None, stamps=(1, 2), ids=('grid', 'grid'), check=None):
        stream = iter(zip([self.a, self.b] if frames is None else frames, stamps))

        def fetch():
            frame, self.executor._last_frame_time = next(stream)
            return frame

        self.task.next_frame = fetch
        return grid.observe(self.task, FrameGate(), client_size=(1920, 1080),
                            target_id='grid', identify=Mock(side_effect=ids), check=check or Mock())

    def test_six_metres_despite_planar_arrival(self):
        self.ocr.ocr.return_value = result()
        reading = self.observe()
        self.assertEqual(reading, grid.GridDistance('grid', 6))
        self.assertTrue(reading.review_floor)
        self.assertEqual(self.ocr.ocr.call_count, 2)
        self.executor.ocr_lib.assert_called_with('default')
        self.assertFalse(self.ocr.ocr.call_args.kwargs['det'])
        self.task.sleep.assert_called_once()

    def test_zero_and_threshold_are_readings_only(self):
        for value in (0, 4, 5, 20):
            self.ocr.ocr.return_value = result(f'{value}m')
            reading = self.observe()
            self.assertEqual(reading.metres, value)
            self.assertEqual(reading.review_floor, value > 4)

    def test_not_the_same_target_or_distance(self):
        self.ocr.ocr.return_value = result()
        self.assertIsNone(self.observe(ids=('grid', None)))
        self.assertIsNone(self.observe(ids=('grid', 'other')))
        self.ocr.ocr.side_effect = [result(), result('2m')]
        self.assertIsNone(self.observe())

    def test_exit_toast_over_stale_objective(self):
        for text in ('离开突发事件区域', ' 离开 突发事件区域 '):
            for i in (0, 1):
                data = [result('18m'), result('18m')]
                data[i] = result('18m', (text, .99))
                self.ocr.ocr.side_effect = data
                self.assertIsNone(self.observe())
                self.assertEqual(self.ocr.ocr.call_args.args[0][-1].shape, (30, 212, 3))

    def test_exit_region_is_a_veto_only(self):
        for notice in (None, ('',), (None, .99), ('', float('nan')), ('', True)):
            self.ocr.ocr.return_value = result(notice=notice)
            self.assertIsNone(grid.read(self.a, self.ocr))
        for notice in (('', .0), ('AAMA', .46)):
            self.ocr.ocr.return_value = result(notice=notice)
            self.assertEqual(grid.read(self.a, self.ocr), 6)
        data = result()
        data[0].pop()
        self.ocr.ocr.return_value = data
        self.assertIsNone(grid.read(self.a, self.ocr))

    def test_conflict_and_missing_context(self):
        for i in range(7):
            data = result()
            data[0][i] = ('1m' if i >= 5 else '校准故障灯具', .99)
            self.ocr.ocr.return_value = data
            self.assertIsNone(grid.read(self.a, self.ocr))
        for value in ('06m', '6', '6m²', '66.5m', '100m', '-1m', '6M'):
            self.ocr.ocr.return_value = result(value)
            self.assertIsNone(grid.read(self.a, self.ocr))

    def test_malformed_or_unreliable(self):
        for score in (True, None, -1, 1.1, .89, '1', float('nan'), float('inf')):
            data = result()
            data[0][5] = ('6m', score)
            self.ocr.ocr.return_value = data
            self.assertIsNone(grid.read(self.a, self.ocr))
        for data in (None, [], [[]], result() * 2, [[None] * 8]):
            self.ocr.ocr.return_value = data
            self.assertIsNone(grid.read(self.a, self.ocr))

    def test_rejects_reused_frame_and_stale_capture(self):
        self.ocr.ocr.return_value = result()
        with self.assertRaises(RuntimeError):
            self.observe(frames=[self.a, self.a.view()])
        with self.assertRaises(RuntimeError):
            self.observe(stamps=(2, 2))

    def test_stop_during_second_read(self):
        self.ocr.ocr.return_value = result()

        def check():
            if self.ocr.ocr.call_count == 2:
                raise RuntimeError('接管')

        with self.assertRaisesRegex(RuntimeError, '接管'):
            self.observe(check=check)

    def test_frame_layout_before_ocr(self):
        for frame in (None, self.a[1:], self.a[:, :, :2], self.a.astype(np.float32)):
            self.assertIsNone(grid.read(frame, self.ocr))
        self.ocr.ocr.assert_not_called()
        self.ocr.ocr.return_value = result()
        self.assertEqual(grid.read(np.zeros((1080, 1920, 4), dtype=np.uint8), self.ocr), 6)
        self.assertTrue(all(part.shape[-1] == 3 for part in self.ocr.ocr.call_args.args[0]))
