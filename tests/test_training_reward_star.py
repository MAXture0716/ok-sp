"""训练战后星芒观察的合成边界回归；不依赖 pytest 或本机私人截图。"""
import unittest

import cv2
import numpy as np

from src.daily_flow.modules.training_reward_star import daily_star_point, daylight_star_point


def _panel(hsv, v, bright=False):
    """合成远景面板：低饱和冷色背景，中央为局部高亮的小核。"""
    frame = np.zeros((1080, 1920, 3), np.uint8)
    frame[:] = (hsv, 15, v)
    if bright:
        frame[300:380, 1000:1160] = (hsv, 10, min(255, v + 4))
    else:
        cv2.ellipse(frame, (1082, 361), (48, 29), 0, 0, 360, (hsv, 10, 255), -1)
    return cv2.cvtColor(frame, cv2.COLOR_HSV2BGR)


class RewardStarTest(unittest.TestCase):
    def test_bright_background_without_local_core_is_not_a_star(self):
        frame = _panel(105, 225)
        # 大亮斑中心也只比周围亮几级，不能因为过曝云层曾造成误报就当作星芒。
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

if __name__ == '__main__':
    unittest.main()
