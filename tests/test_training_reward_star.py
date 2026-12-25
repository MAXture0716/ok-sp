"""训练战后星芒观察的边界回归；真实帧只读、不入库。"""
from pathlib import Path
import unittest

import cv2
import numpy as np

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



class TrainingRewardStarTests(unittest.TestCase):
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

    @unittest.skipUnless(Path(r'F:\ok-sp-c\reports\evidence\daily-v035-live-search.png').exists(),
                         '本机只读实拍证据未随源码分发')
    def test_real_photograph_true_star_and_cloud_negative_stay_separated(self):
        root = Path(r'F:\ok-sp-c\reports\evidence')
        def imread(name):
            return cv2.imdecode(np.fromfile(str(root / name), np.uint8), cv2.IMREAD_COLOR)
        truth = daylight_star_point(imread('daily-v035-live-search.png'))
        self.assertIsNotNone(truth)
        self.assertLess(abs(truth[0] - 1082), 12)
        self.assertLess(abs(truth[1] - 361), 12)
        trace = root / 'daily-star-trace'
        for path in sorted(trace.glob('star-*-False.png')):
            # 这些是实机白天天空/云（取名 False 表示未发现领奖点），不许再把云亮斑当成奖励方向。
            self.assertIsNone(daily_star_point(imread('daily-star-trace/' + path.name)))
