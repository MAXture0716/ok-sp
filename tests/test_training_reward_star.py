"""训练战后星芒观察的边界回归；真实帧只读、不入库。"""
import os
from pathlib import Path
import unittest
from unittest.mock import patch

import cv2
import numpy as np

from src.daily_flow.modules import training_reward_star as star
from src.daily_flow.modules.training_reward_star import daily_star_point, daylight_star_point


def _panel(hsv, v, colour=False, bright=False):
    """合成远景面板：低饱和冷色背景，中央为局部高亮的小核。"""
    frame = np.zeros((1080, 1920, 3), np.uint8)
    frame[:] = (hsv, 15, v)
    if bright:
        frame[300:380, 1000:1160] = (hsv, 10, min(255, v + 4))
    else:
        cv2.ellipse(frame, (1082, 361), (48, 29), 0, 0, 360, (hsv, 10, 255), -1)
    return cv2.cvtColor(frame, cv2.COLOR_HSV2BGR)


def _synthetic_day_star(background_v=180):
    """随源码提交的确定性白昼正例：外环 242，16% 左右的小亮核 252，对比度足够。"""
    hsv = np.zeros((1080, 1920, 3), np.uint8)
    hsv[:] = (105, 15, background_v)
    cv2.ellipse(hsv, (1082, 361), (38, 23), 0, 0, 360, (105, 10, 242), -1)
    cv2.ellipse(hsv, (1082, 361), (18, 10), 0, 0, 360, (105, 8, 252), -1)
    return cv2.cvtColor(hsv, cv2.COLOR_HSV2BGR)


def _synthetic_night_glow(shaft=True, center=(1000, 350)):
    """随源码提交的确定性压暗正例：冷白主光团 + 穿过质心的细竖光轴。"""
    hsv = np.zeros((1080, 1920, 3), np.uint8)
    hsv[:] = (130, 20, 30)
    cv2.ellipse(hsv, center, (130, 42), 0, 0, 360, (130, 15, 250), -1)
    if shaft:
        cv2.rectangle(hsv, (center[0] - 3, 290), (center[0] + 3, 410), (130, 12, 255), -1)
    return cv2.cvtColor(hsv, cv2.COLOR_HSV2BGR)



class TrainingRewardStarTests(unittest.TestCase):
    def test_glare_with_neighbouring_white_line_cannot_steal_direction(self):
        for thickness, width in ((17, 0), (25, 1), (31, 5), (35, 13), (61, 0)):
            with self.subTest(height=thickness, shaft=width):
                hsv = cv2.cvtColor(_synthetic_day_star(), cv2.COLOR_BGR2HSV)
                top, end = 500 - thickness // 2, 501 + thickness // 2
                hsv[460:541, 1470:1470+width] = (0, 0, 246)
                hsv[top:end, 1320:1621] = (105, 10, 242)
                hsv[top:end, 1440:1511] = (105, 8, 252)
                point = daily_star_point(cv2.cvtColor(hsv, cv2.COLOR_HSV2BGR))
                self.assertAlmostEqual(point[0], 1082, delta=1)
                hsv[315:405, 1015:1150] = (105, 15, 180)
                self.assertIsNone(daily_star_point(cv2.cvtColor(hsv, cv2.COLOR_HSV2BGR)))

    def test_two_plausible_stars_are_ambiguous(self):
        image = _synthetic_day_star()
        image[315:405, 715:850] = image[315:405, 1015:1150]
        self.assertIsNone(daily_star_point(image))

    def test_synthetic_daytime_star_is_positive_in_ci_without_local_photo(self):
        frame = _synthetic_day_star()
        self.assertGreater(float(frame.mean()), 115.0)
        point = daily_star_point(frame)
        self.assertIsNotNone(point)
        self.assertLess(abs(point[0] - 1082), 3)
        self.assertLess(abs(point[1] - 361), 3)

    def test_synthetic_night_glow_is_positive_and_requires_shaft(self):
        frame = _synthetic_night_glow()
        self.assertLess(float(frame.mean()), 115.0)
        self.assertEqual(star.eternal_glow_point(frame), (1000, 350))
        point = daily_star_point(frame)
        self.assertIsNotNone(point)
        self.assertLess(abs(point[0] - 1000), 3)
        self.assertLess(abs(point[1] - 350), 3)
        no_shaft = _synthetic_night_glow(shaft=False)
        self.assertIsNone(star.eternal_glow_point(no_shaft))
        self.assertIsNone(daily_star_point(no_shaft))

    def test_dark_frame_falls_back_to_daylight_formula_when_night_probe_misses(self):
        frame = _synthetic_day_star(background_v=80)
        self.assertLess(float(frame.mean()), 115.0)
        # 白昼小星宽 77px，低于夜间光球的 90px 门槛：夜间探针失配，白昼配方认出。
        self.assertIsNone(star.eternal_glow_point(frame))
        self.assertIsNotNone(daylight_star_point(frame))
        point = daily_star_point(frame)
        self.assertIsNotNone(point)
        self.assertLess(abs(point[0] - 1082), 3)
        self.assertLess(abs(point[1] - 361), 3)

    def test_bright_frame_skips_night_probe_and_dark_frame_tries_it_first(self):
        dark = _synthetic_night_glow()
        with patch.object(star, 'eternal_glow_point', return_value=(321, 222)) as night, \
                patch.object(star, 'daylight_star_point', return_value=(111, 333)) as day:
            self.assertEqual(daily_star_point(dark), (321, 222))
        night.assert_called_once_with(dark)
        day.assert_not_called()
        with patch.object(star, 'eternal_glow_point', return_value=None) as night, \
                patch.object(star, 'daylight_star_point', return_value=(111, 333)) as day:
            self.assertEqual(daily_star_point(dark), (111, 333))
        night.assert_called_once_with(dark)
        day.assert_called_once_with(dark)
        bright = _synthetic_day_star()
        with patch.object(star, 'eternal_glow_point', side_effect=AssertionError('白昼不应调用夜景探针')), \
                patch.object(star, 'daylight_star_point', return_value=(1082, 361)) as day:
            self.assertEqual(daily_star_point(bright), (1082, 361))
        day.assert_called_once_with(bright)

    def test_invalid_dtype_size_and_channels_are_rejected(self):
        valid = _synthetic_day_star()
        for frame in (None, valid.astype(np.uint16), valid[:, :, :1], valid[:540], 'not-a-frame'):
            with self.subTest(shape=getattr(frame, 'shape', type(frame).__name__)):
                self.assertIsNone(daily_star_point(frame))
                self.assertIsNone(star.eternal_glow_point(frame))

    def test_bright_background_without_local_core_is_not_a_star(self):
        frame = _panel(105, 225)
        # 大亮斑中心也只比周围亮几级，不能因为我们曾对云误判就当作星芒。
        frame[300:380, 1000:1160] = (105, 15, 229)
        self.assertIsNone(daily_star_point(frame))

    def test_saturated_flat_patch_without_local_core_is_rejected(self):
        frame = _panel(105, 225)
        frame[300:380, 1000:1160] = (105, 10, 255)
        # 没有局部核，对比不足；这代表过曝云片/反光而不是能量星。
        self.assertIsNone(daily_star_point(frame))

    def test_warm_snow_or_ui_is_not_a_cold_white_star(self):
        frame = _panel(105, 180)
        cv2.ellipse(frame, (1082, 361), (48, 29), 0, 0, 360, (20, 30, 255), -1)
        self.assertIsNone(daily_star_point(frame))

    def test_real_photograph_true_star_and_cloud_negative_stay_separated(self):
        folder = os.environ.get('OK_SP_TRAINING_STAR_DIR')
        if not folder:
            self.skipTest('本地实拍帧未随源码分发，可用 OK_SP_TRAINING_STAR_DIR 指定')
        root = Path(folder)

        def imread(name):
            return cv2.imdecode(np.fromfile(str(root / name), np.uint8), cv2.IMREAD_COLOR)
        truth = daylight_star_point(imread('daily-v035-live-search.png'))
        self.assertIsNotNone(truth)
        self.assertLess(abs(truth[0] - 1082), 12)
        self.assertLess(abs(truth[1] - 361), 12)
        negatives = sorted((root / 'daily-star-trace').glob('star-*-False.png'))
        self.assertTrue(negatives, '缺少白天天空/云的反例帧')
        for path in negatives:
            # 这些是实机白天天空/云（取名 False 表示未发现领奖点），不许再把云亮斑当成奖励方向。
            self.assertIsNone(daily_star_point(imread('daily-star-trace/' + path.name)))
