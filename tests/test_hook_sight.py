"""合成四角标记和模拟文字结果，不向游戏发输入。"""
from types import SimpleNamespace
import unittest
from unittest.mock import Mock

import cv2
import numpy as np

from src.daily_flow.frame_gate import FrameGate
from src.daily_flow.modules.exploration import hook_sight as sight


def frame(x=911, y=193):
    a = np.zeros((1080, 1920, 3), np.uint8)
    for i in (-14, 15):
        for j in (-14, 15):
            cv2.line(a, (x+i-5, y+j-5), (x+i+5, y+j+5), (35, 195, 220), 2)
    a[y-2:y+3, x-2:x+3] = 255
    return a


class TestHook(unittest.TestCase):
    def setUp(self):
        self.ocr = Mock()
        self.ok = [('F', .99), ('钩索', .98), ('F 钩索', .93)]
        self.ocr.ocr.return_value = [self.ok]
        self.executor = SimpleNamespace(_last_frame_time=100., ocr_lib=lambda _: self.ocr)

    def pair(self, first, second, *, identify=lambda _: 'bridge', check=lambda: None):
        queue = [first, second]

        def capture():
            self.executor._last_frame_time += .15
            return queue.pop(0)

        task = SimpleNamespace(executor=self.executor, next_frame=capture, sleep=Mock())
        return sight.observe(task, FrameGate(), client_size=(1920, 1080), target_id='bridge',
                             identify=identify, check=check)

    def test_stable_fresh_confirmation(self):
        self.assertEqual(self.pair(frame(), frame(912, 194)), sight.Hook(912.5, 194.5))
        self.assertEqual(self.ocr.ocr.call_count, 2)

    def test_stale_or_drifting(self):
        a = frame()
        with self.assertRaises(RuntimeError):
            self.pair(a, a.view())
        self.assertIsNone(self.pair(a, frame(957)))
        self.assertIsNotNone(self.pair(a, frame(914, 193)))
        self.assertIsNone(self.pair(a, frame(914, 196)))

    def test_target_change_or_revocation(self):
        identify = Mock(side_effect=['bridge', 'garden'])
        self.assertIsNone(self.pair(frame(), frame(), identify=identify))
        self.assertIsNone(self.pair(frame(), frame(), check=Mock(side_effect=[None]*7+[False])))

    def test_refuse_missing_partial_or_duplicate(self):
        a = frame()
        missing = a.copy()
        missing[193-20:193-7, 911-20:911-7] = 0
        off = a.copy()
        off[190:197, 908:915] = 0
        for bad in (None, a[:800], a[:, :, 0], a.astype(np.float32), frame(22, 85),
                    missing, off, a | frame(480, 314)):
            self.assertIsNone(sight.read(bad, self.ocr))
        self.ocr.ocr.assert_not_called()

    def test_reject_other_devices_and_low_confidence(self):
        a = frame()
        for i, other in enumerate(('E', '升跃装置', 'F 钩素')):
            for bad in ((other, .98), (self.ok[i][0], .5), (self.ok[i][0], True),
                        (self.ok[i][0], float('nan')), ('', 1.2), (None, .98), ()):
                rows = self.ok.copy()
                rows[i] = bad
                self.ocr.ocr.return_value = [rows]
                self.assertIsNone(sight.read(a, self.ocr))
        for raw in ([], None, [None], [self.ok[:2]]):
            self.ocr.ocr.return_value = raw
            self.assertIsNone(sight.read(a, self.ocr))
