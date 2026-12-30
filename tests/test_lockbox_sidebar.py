"""仓库锁箱结算。只合成五行图标的色块和 OCR 结果。"""
import unittest
from unittest.mock import Mock

import numpy as np

from src.daily_flow.modules.exploration import lockbox_read as reader


class Sidebar(unittest.TestCase):
    def setUp(self):
        self.frame = np.zeros((1080, 1920, 3), np.uint8)
        for y in (410, 453, 494, 535, 578):
            self.frame[y-10:y+10, 1640:1660] = 214
        self.frame[400:410, 1640:1652] = (76, 115, 165)
        self.frame[525:535, 1640:1652] = (211, 142, 90)
        self.labels = ['反应釜晶体', 'x20', '盎司', '×4000', '声望', 'X40']
        self.ocr = Mock()

        def recognize(blocks, det):
            self.assertFalse(det)
            if len(blocks) == 3:
                return [[('', .98)]*3]
            self.assertEqual(len(blocks), 12)
            return [[(s, .97) for s in self.labels*2]]
        self.ocr.ocr.side_effect = recognize

    def test_layout_and_identity(self):
        value = reader.read(self.frame, self.ocr)
        self.assertIsInstance(value, reader.Payout)
        self.assertEqual((value.first, value.last, value.reputation), (20, 4000, 40))
        self.assertNotEqual(value, reader.Payout(20, 4000))
        self.labels[5] = 'x50'
        self.assertNotEqual(value, reader.read(self.frame, self.ocr))

    def test_partial_receipt(self):
        for i, s in enumerate(['晶体', '20', '其他', 'x0', '声', 'x4O']):
            with self.subTest(label=s):
                old = self.labels[i]
                self.labels[i] = s
                self.assertIsNone(reader.read(self.frame, self.ocr))
                self.labels[i] = old
        self.frame[480:510] = 0
        self.assertIsNone(reader.read(self.frame, self.ocr))

    def test_conflicting_scales_and_simultaneous_panels(self):
        rows = [(s, .98) for s in self.labels]*2
        for bad in [('x2', .98), ('x20', .78)]:
            rows[7] = bad
            self.ocr.ocr.side_effect = [[[('', 0.)]*3], [rows]]
            self.assertIsNone(reader.read(self.frame, self.ocr))
        rows[7] = ('x20', .98)
        self.ocr.ocr.side_effect = [[[('已获得', .99), ('20', .99), ('4000', .99)]], [rows]]
        self.assertIsNone(reader.read(self.frame, self.ocr))

    def test_one_bright_digit_does_not_hide_full_cursor(self):
        frame = np.zeros_like(self.frame)
        frame[458:654, 816:822] = (97, 216, 237)
        frame[458:654, 883:889] = (97, 216, 237)
        frame[458:506, 605:621] = (97, 216, 237)
        self.assertEqual(reader._selected(frame), 1)
        frame[506:554, 605:621] = (97, 216, 237)
        self.assertIsNone(reader._selected(frame))
        frame[458:654, 603:616] = (97, 216, 237)
        self.assertIsNone(reader._selected(frame))

    def test_one_bright_patch_is_not_a_cursor(self):
        frame = np.zeros_like(self.frame)
        frame[458:510, 605:635] = (97, 216, 237)
        self.assertIsNone(reader._selected(frame))
