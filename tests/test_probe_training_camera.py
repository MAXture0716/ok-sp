# -*- coding: utf-8 -*-
"""离线探针脚本的纯参数/判别单测；不读真实窗口、不抓屏、不发送任何输入。"""
import argparse
import importlib.util
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock


_PATH = Path(__file__).resolve().parents[1] / 'scripts' / 'probe_training_camera.py'
_SPEC = importlib.util.spec_from_file_location('probe_training_camera_under_test', _PATH)
probe = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(probe)


class TimesTest(unittest.TestCase):
    def test_sorted_deduped(self):
        self.assertEqual(probe._parse_times('1.2,0.15,0.5,0.5'), [0.15, 0.5, 1.2])
        self.assertEqual(probe._parse_times(' 0.05 , 10 '), [0.05, 10.0])

    def test_rejects_empty_out_of_range_or_too_many(self):
        for text in ('', ' ', '0', '0.01', '10.1', 'abc', '-0.5',
                     '0.1,0.2,0.3,0.4,0.5,0.6,0.7'):
            with self.subTest(text=text), self.assertRaises(argparse.ArgumentTypeError):
                probe._parse_times(text)


class DragUnitsTest(unittest.TestCase):
    def test_valid_units(self):
        for value in (-900, -600, -20, 20, 600, 900):
            with self.subTest(value=value):
                self.assertTrue(probe.valid_units(value))
                self.assertEqual(probe._drag_type(str(value)), value)

    def test_invalid_units(self):
        for value in (0, 1, 10, 610, -910, 920, True, 600.0):
            with self.subTest(value=value):
                self.assertFalse(probe.valid_units(value))
        for text in ('0', '10', '610', '-910', 'abc', '600.0'):
            with self.subTest(text=text), self.assertRaises(argparse.ArgumentTypeError):
                probe._drag_type(text)


class TurnSideTest(unittest.TestCase):
    def test_only_reward_turn_pages_have_side(self):
        self.assertEqual(probe._turn_side('reward_left'), 'left')
        self.assertEqual(probe._turn_side('reward_right_far'), 'right')
        self.assertEqual(probe._turn_side('reward_left_edge'), 'left')
        self.assertEqual(probe._turn_side('reward_right_small'), 'right')
        for page in ('reward_center', 'reward_world', 'reward_left_entry', 'dusk_moon', 'unknown', None, ''):
            with self.subTest(page=page):
                self.assertIsNone(probe._turn_side(page))

    def test_direction_convention_matches_weekly_turn(self):
        # 线上 training_run: turn = -600 if side == 'left' else 600
        for page, expected in (('reward_left_far', -1), ('reward_right_far', 1),
                               ('reward_left_small', -1), ('reward_right_edge', 1)):
            side = probe._turn_side(page)
            sign = -1 if side == 'left' else 1
            self.assertEqual(sign, expected)
            self.assertTrue(probe.valid_units(sign * 600))


class ComparisonTest(unittest.TestCase):
    def test_delta_only_when_both_markers_exist(self):
        before = {'label': '00-before', 'reward_marker': [100, 200]}
        same = {'label': '01-post', 'reward_marker': [140, 185], 'page': 'reward_left',
                'since_drag_return_s': 0.25}
        missing = {'label': '02-post', 'reward_marker': None, 'page': 'unknown',
                   'since_drag_return_s': 0.6}
        rows = probe._comparison([before, same, missing], before)
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[0]['delta_from_before_px'], [40, -15])
        self.assertIsNone(rows[1]['delta_from_before_px'])

    def test_no_delta_when_before_missing(self):
        before = {'label': '00-before', 'reward_marker': None}
        after = {'label': '01-post', 'reward_marker': [100, 200]}
        rows = probe._comparison([before, after], before)
        self.assertIsNone(rows[0]['delta_from_before_px'])


class PreflightGateTest(unittest.TestCase):
    """用假窗口/只读桩验证入口闸；不调用任何真实鼠标或键盘 API。"""

    def _run(self, page, units, allow=False):
        import win32api
        import win32gui
        from src.estate_live import LiveInput
        win = SimpleNamespace(hwnd=123, size=(1920, 1080))
        integ = {'ok': True, 'game': 12288, 'probe': 12288}
        with mock.patch.object(win32gui, 'GetForegroundWindow', return_value=123), \
             mock.patch.object(win32gui, 'ClientToScreen', return_value=(960, 540)), \
             mock.patch.object(win32gui, 'WindowFromPoint', return_value=123), \
             mock.patch.object(win32api, 'GetAsyncKeyState', return_value=0), \
             mock.patch.object(LiveInput, '_any_input_held', return_value=False):
            return probe._preflight(win, {'page': page}, units, integ, allow_opposite=allow)

    def test_direction_mismatch_refused_by_default(self):
        r = self._run('reward_left_far', 600)
        self.assertFalse(r['ok'])
        self.assertTrue(any('不一致' in x for x in r['reasons']))
        self.assertFalse(r['opposite_direction_allowed'])

    def test_same_direction_allowed(self):
        r = self._run('reward_left_far', -600)
        self.assertTrue(r['ok'], r['reasons'])
        self.assertTrue(r['direction_matches_page'])
        self.assertFalse(r['opposite_direction_allowed'])

    def test_opposite_only_with_explicit_flag_on_turn_page(self):
        r = self._run('reward_left_far', 600, allow=True)
        self.assertTrue(r['ok'], r['reasons'])
        self.assertFalse(r['direction_matches_page'])
        self.assertTrue(r['opposite_direction_allowed'])
        r2 = self._run('unknown', 600, allow=True)
        self.assertFalse(r2['ok'])
        self.assertFalse(r2['page_is_turn'])
        self.assertFalse(r2['opposite_direction_allowed'])


class SavedFramePrivacyTest(unittest.TestCase):
    def test_persisted_frames_reuse_native_uid_blur_and_leave_input_untouched(self):
        import cv2
        import numpy as np
        frame = np.zeros((1080, 1920, 3), np.uint8)
        # 在原生 blur_area 覆盖的左下 UID 区放高对比条纹，未脱敏时必然可读。
        frame[1050:1076, 36:260] = 255
        original = frame.copy()
        with tempfile.TemporaryDirectory() as folder:
            with mock.patch.object(probe, 'analyze_frame', return_value=({}, None, None)):
                rec, _ = probe.process_frame(
                    frame, {'label': 'privacy-check'}, features={}, run_dir=Path(folder),
                    near_hint=None, compute_raw=False, screen_origin=None)
            raw = cv2.imread(str(Path(folder) / rec['file']))
            ann = cv2.imread(str(Path(folder) / rec['annotated_file']))
        self.assertIsNotNone(raw)
        self.assertIsNotNone(ann)
        self.assertTrue(np.array_equal(frame, original), '识别帧不应被落盘前的脱敏改写')
        self.assertFalse(np.array_equal(raw[1050:1076, 36:260], original[1050:1076, 36:260]))
        self.assertFalse(np.array_equal(ann[1050:1076, 36:260], original[1050:1076, 36:260]))
        self.assertEqual(rec['saved_frame_privacy'], 'ok.util.blur:blur_area')


if __name__ == '__main__':
    unittest.main()
