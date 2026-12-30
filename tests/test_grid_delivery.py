"""电网刚吸附核心时仍然带电。合成画面不含游戏素材，不实际操作。"""
from types import SimpleNamespace
import unittest
from unittest.mock import Mock

import numpy as np

from src.daily_flow.frame_gate import FrameGate
from src.daily_flow.modules.exploration import grid_delivery as delivery
from src.daily_flow.modules.exploration.grid_grip import HeldCore


def scene():
    a = np.zeros((1080, 1920, 3), np.uint8)
    a[::2] = 30
    a[590:690, 990:1090] = (36, 191, 253)
    for region in (a[558:570, 938:1155], a[560:726, 940:956], a[560:726, 1136:1150], a[796:808, 930:1210]):
        region[:] = (207, 180, 159)
    a[746:792, 940:1208] = (80, 77, 110)
    a[743:751, 1212:1290] = (36, 191, 253)
    a[550:695, 1750:1870] = (193, 188, 106)
    return a


class DeliveryTests(unittest.TestCase):
    def setUp(self):
        self.a = scene()
        self.b = scene()
        self.b[590:690, 990:1090] = 0
        self.b[593:693, 996:1096] = (36, 191, 253)
        self.ocr = Mock()
        self.ocr.ocr.return_value = [[('抓取', .99), ('观察', .99), ('跳跃', .99)]]
        self.executor = SimpleNamespace(ocr_lib=Mock(return_value=self.ocr))
        self.task = SimpleNamespace(executor=self.executor, sleep=Mock())

    def observe(self, ids=('grid', 'grid'), check=None, stamps=(1, 2), held=HeldCore('grid', 11)):
        seq = iter(zip(stamps, (self.a, self.b)))

        def fetch():
            self.executor._last_frame_time, frame = next(seq)
            return frame

        self.task.next_frame = fetch
        return delivery.observe(self.task, FrameGate(), client_size=(1920, 1080), held=held,
                                identify=Mock(side_effect=ids), check=check or Mock())

    def test_seated_and_clear(self):
        self.b = np.pad(self.b, ((0, 0), (0, 0), (0, 1)))
        self.assertEqual(self.observe(), delivery.GridDelivery('grid', (1046, 643)))
        self.task.sleep.assert_called_once()
        self.assertEqual(self.ocr.ocr.call_count, 2)
        self.assertFalse(self.ocr.ocr.call_args.kwargs['det'])

    def test_auto_snap_before_power_off(self):
        for area, colour in [
            (np.s_[531:610, 1680:1820], (188, 117, 88)),
            (np.s_[614:633, 1640:1730], (63, 28, 191)),
            (np.s_[550:695, 1750:1870], (0, 0, 0)),
        ]:
            self.b = scene()
            self.b[area] = colour
            self.assertIsNotNone(delivery._seated(self.b))
            self.assertIsNone(self.observe())

    def test_missing_edges_socket_cable_and_ambiguous_core(self):
        for area in (np.s_[550:580, 925:1165], np.s_[550:730, 925:984], np.s_[550:730, 1130:1165],
                     np.s_[735:820, 920:1208], np.s_[735:769, 1210:1297], np.s_[590:690, 990:1090]):
            self.b = scene()
            self.b[area] = 0
            self.assertIsNone(self.observe())
        self.b = scene()
        self.b[460:540, 1290:1390] = (36, 191, 253)
        self.assertIsNone(self.observe())

    def test_task_or_exit_text_and_occlusion(self):
        for area in (np.s_[408:439, 91:243], np.s_[449:478, 91:230], np.s_[540:565, 126:214],
                     np.s_[897:927, 853:1065]):
            for colour in (0, 230):
                self.b = scene()
                self.b[area] = colour
                self.b[area][::2] = colour // 2
                self.assertIsNone(self.observe())

    def test_partial_or_conflicting_controls(self):
        for word in (('放下', .99), ('抓取', .89), ('抓取', True), ('抓取', float('nan')), ()):
            self.ocr.ocr.return_value = [[word, ('观察', .99), ('跳跃', .99)]]
            self.assertIsNone(self.observe())
        for bad in (None, [], [[]], [['抓取']], [[], []]):
            self.ocr.ocr.return_value = bad
            self.assertIsNone(self.observe())

    def test_target_change_or_drift(self):
        for labels in (('grid', 'other'), (None, 'grid')):
            self.assertIsNone(self.observe(ids=labels))
        with self.assertRaises(ValueError):
            self.observe(held=None)
        self.b = scene()
        self.b[590:690, 990:1090] = 0
        self.b[590:690, 1010:1110] = (36, 191, 253)
        self.assertIsNotNone(delivery._seated(self.b))
        self.assertIsNone(self.observe())

    def test_reused_capture_and_cancellation(self):
        with self.assertRaises(RuntimeError):
            self.observe(stamps=(1, 1))
        self.b = self.a.view()
        with self.assertRaises(RuntimeError):
            self.observe()
        self.b = scene()
        with self.assertRaisesRegex(RuntimeError, '接管'):
            self.observe(check=Mock(side_effect=[None] * 7 + [RuntimeError('接管')]))
