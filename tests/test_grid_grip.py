"""握持操作栏、外观与电网任务必须同帧成立。测试不操作游戏。"""
from types import SimpleNamespace
import unittest
from unittest.mock import Mock

import numpy as np

from src.daily_flow.frame_gate import FrameGate
from src.daily_flow.modules.exploration import grid_grip as grip
from tests.test_grid_distance import result


def controls():
    return [[('', 0.), ('', 0.), ('WU', .75), ('拉近/推远', .98), ('投掷', .98), ('放下', .99)]]


class GridGripTests(unittest.TestCase):
    def setUp(self):
        self.a = np.zeros((1080, 1920, 3), np.uint8)
        self.a[438:650, 858:1063] = (218, 198, 170)
        self.a[510:565, 913:996] = (45, 200, 250)
        self.b = self.a.copy()
        self.b[478:482, 902:930] = 0
        self.ocr = Mock()
        self.executor = SimpleNamespace(ocr_lib=Mock(return_value=self.ocr))
        self.task = SimpleNamespace(executor=self.executor, sleep=Mock())

    def observe(self, *, ids=('grid', 'grid'), check=None, distance='11m', other=None):
        frames = iter(enumerate((self.a, self.b), 1))

        def fetch():
            self.executor._last_frame_time, frame = next(frames)
            return frame

        self.task.next_frame = fetch
        self.ocr.ocr.side_effect = [controls(), result(distance), controls(), other or result(distance)]
        return grip.observe(self.task, FrameGate(), client_size=(1920, 1080),
                            target_id='grid', identify=Mock(side_effect=ids), check=check or Mock())

    def test_bgr_and_bgra_pair(self):
        self.b = np.pad(self.b, ((0, 0), (0, 0), (0, 1)))
        self.assertEqual(self.observe(), grip.HeldCore('grid', 11))
        self.assertEqual([len(c.args[0]) for c in self.ocr.ocr.call_args_list], [6, 8, 6, 8])
        self.task.sleep.assert_called_once()

    def test_no_core_or_rim(self):
        self.b[410:530, 835:960] = 0
        self.assertIsNone(self.observe())
        self.b = self.a.copy()
        self.b[510:565, 913:996] = 0
        self.assertIsNone(self.observe())

    def test_only_complete_exclusive_controls(self):
        for i in range(6):
            data = controls()
            data[0][i] = ('抓取', .22) if i < 3 else (data[0][i][0], .89)
            self.ocr.ocr.return_value = data
            self.assertFalse(grip._holding(self.a, self.ocr))
        for bad in [None, [[]], controls() * 2, [[('观察', True)] * 3 + controls()[0][3:]]]:
            self.ocr.ocr.return_value = bad
            self.assertFalse(grip._holding(self.a, self.ocr))

    def test_invalid_frame_before_ocr(self):
        for frame in (None, self.a[:1000], self.a[:, :, 0], self.a.astype(np.float32)):
            self.assertFalse(grip._holding(frame, self.ocr))
        self.ocr.ocr.assert_not_called()

    def test_binding_objective_and_range(self):
        self.assertIsNone(self.observe(ids=('grid', 'prism')))
        self.assertIsNone(self.observe(other=result('12m')))
        self.assertIsNone(self.observe(other=result('11m', ('离开突发事件区域', .99))))
        wrong = result('11m')
        wrong[0][0] = ('校准故障灯具', .99)
        self.assertIsNone(self.observe(other=wrong))
        for value in ('8m', '17m'):
            self.assertIsNone(self.observe(distance=value))

    def test_reused_frame_or_takeover(self):
        self.b = self.a.view()
        with self.assertRaises(RuntimeError):
            self.observe()
        self.ocr.reset_mock()
        with self.assertRaisesRegex(RuntimeError, '接管'):
            self.observe(check=Mock(side_effect=[None, None, RuntimeError('接管')]))
        self.ocr.ocr.assert_not_called()
