"""合成归一化图像。用真实 FrameGate 检查重用和过期画面。"""
from types import SimpleNamespace
import unittest
from unittest.mock import Mock

import cv2
import numpy as np

from src.daily_flow.frame_gate import FrameGate
from src.daily_flow.modules.exploration import prism_link as prism
from tests.test_hook_sight import frame as hook_frame


CENTER = (1232.625, 219.625)
TARGET = 'fountain'


class PrismLink(unittest.TestCase):
    def setUp(self):
        self.glass = np.random.default_rng(123).integers(256, size=(41, 41, 3), dtype=np.uint8)

    def frame(self, dx=0, level=255, center=(1232, 220)):
        a = hook_frame(*center)
        a[95:136, 1268+dx:1309+dx] = self.glass
        cv2.line(a, (1260+dx, 126), (884+dx, 277), (level,)*3, 4)
        return a

    def pair(self, a, b, identify=lambda _: TARGET, check=lambda: None, dt=.15):
        ocr = Mock()
        ocr.ocr.return_value = [[('F', .99), ('钩索', .98), ('F 钩索', .91)]]
        executor = SimpleNamespace(_last_frame_time=100., ocr_lib=lambda _: ocr)
        queue = iter((a, b))

        def capture():
            executor._last_frame_time += dt
            return next(queue)

        task = SimpleNamespace(executor=executor, next_frame=capture, sleep=Mock())
        return prism.observe(task, FrameGate(), client_size=(1920, 1080), target_id='fountain',
                             identify=identify, check=check, glass=self.glass)

    def test_pulse_and_cloud(self):
        a = self.frame(level=216)
        a[:300, 1080:1160] = 255
        self.assertEqual(self.pair(a, self.frame(2)), prism.Incoming(1290, 115))

    def test_ambiguous_or_missing_glass(self):
        a = self.frame()
        a[95:136, 1320:1361] = self.glass
        self.assertIsNone(prism.read(a, CENTER, self.glass))
        a[95:136, 1268:1361] = 0
        self.assertIsNone(prism.read(a, CENTER, self.glass))

    def test_require_both_ends_and_both_sides(self):
        for region in (np.s_[:, :1080], np.s_[:, 1160:1264], np.s_[:, :1264]):
            for fill in (0, 255):
                a = self.frame()
                a[region] = fill
                self.assertIsNone(prism.read(a, CENTER, self.glass))
        a = self.frame(level=0)
        cv2.line(a, (1260, 126), (884, 277), (255, 255, 255), 34)
        self.assertIsNone(prism.read(a, CENTER, self.glass))

    def test_reject_invalid_inputs(self):
        a = self.frame()
        for bad in (None, (True, 200), ('1230', 235), (1230, float('inf')), (950, 212), (1232, 157)):
            self.assertIsNone(prism.read(a, bad, self.glass))
        for bad in (None, a[:555], a[:, :, 0], a.astype(np.float32)):
            self.assertIsNone(prism.read(bad, CENTER, self.glass))
        for bad in (None, self.glass[:40], self.glass.astype(float), np.zeros_like(self.glass)):
            self.assertIsNone(prism.read(a, CENTER, bad))

    def test_no_old_or_duplicate_frames(self):
        a = self.frame()
        with self.assertRaises(RuntimeError):
            self.pair(a, a.view())
        with self.assertRaises(RuntimeError):
            self.pair(a, self.frame(), dt=0)

    def test_change_of_target_or_position(self):
        for b in (None, 'other', ('fountain', CENTER)):
            self.assertIsNone(self.pair(self.frame(), self.frame(), identify=Mock(side_effect=[TARGET, b])))
        self.assertIsNone(self.pair(self.frame(), self.frame(center=(1235, 222))))
        self.assertIsNone(self.pair(self.frame(), self.frame() | hook_frame(451, 223)))
        self.assertIsNone(self.pair(self.frame(), self.frame(5)))
        self.assertIsNone(self.pair(self.frame(), self.frame(level=0)))

    def test_lost_authority(self):
        for i in range(10):
            self.assertIsNone(self.pair(self.frame(), self.frame(), check=Mock(side_effect=[None]*i+[False])))
