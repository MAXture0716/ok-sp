"""奖励方向图标与光效的边界：强光轮廓兜底只跟踪宝箱图标，不把星芒/光弧当标记。合成图，不含游戏截图。"""
import unittest
from pathlib import Path

try:
    import cv2
    import numpy as np
except ModuleNotFoundError:
    cv2 = None

from src.daily_flow.modules.training_reward_vision import GLOW_SHAPES, glow_marker, observe_reward_marker

TEMPLATES = Path(__file__).resolve().parents[1] / 'assets' / 'templates'


def template(name):
    path = next(TEMPLATES.glob(f'sp_auto_{name}_1920x1080_*.png'))
    return cv2.imdecode(np.fromfile(path, np.uint8), cv2.IMREAD_COLOR)


@unittest.skipIf(cv2 is None, '需要 opencv')
class RewardVisionBoundaryTests(unittest.TestCase):
    def test_outline_fallback_follows_chest_icon_not_bright_glow_art(self):
        one, two = (template(name) for name in GLOW_SHAPES)
        frame = np.random.default_rng(7).integers(30, 70, (1080, 1920, 3), np.uint8)
        # 示意图，不是识别模板：蓝白地面弧 + 领奖点白竖柱都没有宝箱轮廓。
        cv2.ellipse(frame, (1250, 330), (80, 50), 0, 180, 360, (235, 220, 190), 9, cv2.LINE_AA)
        cv2.line(frame, (650, 150), (650, 430), (235, 245, 250), 3, cv2.LINE_AA)
        cv2.ellipse(frame, (650, 300), (100, 28), 0, 0, 360, (230, 240, 245), 4, cv2.LINE_AA)
        cv2.circle(frame, (650, 300), 14, (255, 255, 255), -1, cv2.LINE_AA)
        self.assertIsNone(glow_marker(frame, [one, two]))

        h, w = one.shape[:2]
        x, y = 900, 250
        frame[y:y+h, x:x+w] = one
        point = glow_marker(frame, [one, two])
        self.assertIsNotNone(point)
        self.assertLessEqual(max(abs(point[0]-x-w//2), abs(point[1]-y-h//2)), 2)
        self.assertGreater(abs(point[0]-1250), 100)
        self.assertGreater(abs(point[0]-650), 100)

    def test_outline_route_needs_world_hud_and_only_proposes_marker(self):
        called = []

        def glow():
            called.append(True)
            return (1400, 260)

        def no_hud(name, *args):
            return None

        hidden = observe_reward_marker(None, no_hud, glow=glow)
        self.assertEqual(hidden.page, 'unknown')
        self.assertIsNone(hidden.reward_marker)
        self.assertEqual(called, [])

        def world_hud(name, *args):
            return {'hud_h': (337, 55), 'hud_alt': (1838, 104)}.get(name)

        evidence = {}
        view = observe_reward_marker(None, world_hud, evidence=evidence, glow=glow)
        self.assertEqual(view.page, 'reward_right_far')
        self.assertEqual(view.reward_marker, (1400, 260))
        self.assertEqual(evidence['in_frame_glow'], (1400, 260))
        self.assertEqual(called, [True])


if __name__ == '__main__':
    unittest.main()
