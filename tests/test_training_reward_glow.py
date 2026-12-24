"""奖励强光盖住画面时：H 键只比键帽内部，奖励标记按轮廓找。用仓库内模板合成，不含游戏截图。"""
import unittest
from pathlib import Path

try:
    import cv2
    import numpy as np
except ModuleNotFoundError:
    cv2 = None

from src.daily_flow.modules.training_reward_vision import (
    GLOW_SHAPES, glow_marker, hud_key, key_inside, observe_reward_marker, prompt_key)

TEMPLATES = Path(__file__).resolve().parents[1] / 'assets' / 'templates'


def template(name):
    path = next(TEMPLATES.glob(f'sp_auto_{name}_1920x1080_*.png'))
    return cv2.imdecode(np.fromfile(path, np.uint8), cv2.IMREAD_COLOR)


@unittest.skipIf(cv2 is None, '需要 opencv')
class KeyInsideTests(unittest.TestCase):
    def frame(self, key, border):
        frame = np.full((1080, 1920, 3), 60, np.uint8)
        patch = key.copy()
        if border is not None:  # 键帽外圈换成强光
            patch[:] = border
            patch[3:-3, 3:-3] = key[3:-3, 3:-3]
        h, w = key.shape[:2]
        frame[41:41+h, 322:322+w] = patch
        return frame

    def test_key_is_found_whatever_surrounds_it(self):
        key = template('hud_h')
        for border in (None, 255, 0):
            with self.subTest(border=border):
                self.assertTrue(key_inside(self.frame(key, border), key))

    def test_missing_or_other_key_is_rejected(self):
        key = template('hud_h')
        self.assertFalse(key_inside(np.full((1080, 1920, 3), 60, np.uint8), key))
        noise = np.random.default_rng(1).integers(0, 255, (1080, 1920, 3), np.uint8)
        self.assertFalse(key_inside(noise, key))
        self.assertFalse(key_inside(self.frame(cv2.flip(cv2.transpose(key), 0)[:key.shape[0], :key.shape[1]], None), key))

    def test_hud_key_covers_a_washed_out_border_only(self):
        from types import SimpleNamespace
        key = template('hud_h')
        features = SimpleNamespace(feature_dict={'sp_auto_hud_h': SimpleNamespace(mat=key)})
        self.assertTrue(hud_key(self.frame(key, 255), features))
        self.assertFalse(hud_key(np.full((1080, 1920, 3), 60, np.uint8), features))
        self.assertFalse(hud_key(self.frame(key, 255), None))
        self.assertFalse(hud_key(self.frame(key, 255), SimpleNamespace(feature_dict={})))

    def test_prompt_key_ignores_what_is_behind_the_key(self):
        key = template('training_reward_f')
        for behind in (None, 255, 0):  # 沙漏底座、光柱是亮的，台阶是暗的
            frame = np.full((1080, 1920, 3), 60, np.uint8)
            patch = key.copy()
            if behind is not None:
                patch[:] = behind
                patch[2:30, 3:31] = key[2:30, 3:31]
            frame[548:548+key.shape[0], 928:928+key.shape[1]] = patch
            with self.subTest(behind=behind):
                self.assertTrue(prompt_key(frame, key))
        self.assertFalse(prompt_key(np.full((1080, 1920, 3), 60, np.uint8), key))
        frame[:] = 60
        other = template('hud_h')
        frame[548:548+other.shape[0], 928:928+other.shape[1]] = other
        self.assertFalse(prompt_key(frame, key))  # 同样的键帽，别的字母不算

    def test_entrance_prompt_needs_its_label_as_well_as_the_key(self):
        from src.daily_flow.modules.training_run import recognize
        for label, key, page in ((True, True, 'open_prompt'), (True, False, 'unknown'), (False, True, 'unknown')):
            hit = lambda name, *a: (1100, 563) if name == 'training_start' and label else None
            with self.subTest(label=label, key=key):
                self.assertEqual(recognize(None, None, hit, plain_key=lambda: key).page, page)

    def test_bright_key_also_needs_clear_alt(self):
        def hit(alt):
            return lambda name, *a: (1840, 105) if name == 'hud_alt' and alt >= a[-1] else None
        for alt, page in ((.95, 'reward_world'), (.85, None)):
            with self.subTest(alt=alt):
                view = observe_reward_marker(None, hit(alt), bright_key=lambda: True)
                self.assertEqual(getattr(view, 'page', None) == 'reward_world', page == 'reward_world')


@unittest.skipIf(cv2 is None, '需要 opencv')
class GlowMarkerTests(unittest.TestCase):
    def test_two_shapes_must_agree(self):
        one, two = (template(name) for name in GLOW_SHAPES)
        # 细微纹理：纯色处相关系数没有意义
        blank = np.random.default_rng(2).integers(190, 211, (1080, 1920, 3), np.uint8)
        self.assertIsNone(glow_marker(blank, [one, two]))
        frame = blank.copy()
        h, w = one.shape[:2]
        frame[250:250+h, 800:800+w] = one
        point = glow_marker(frame, [one, one])
        self.assertIsNotNone(point)
        self.assertLessEqual(max(abs(point[0]-800-w//2), abs(point[1]-250-h//2)), 2)
        twice = frame.copy()
        twice[250:250+h, 1200:1200+w] = one  # 两处一样像时不选
        self.assertIsNone(glow_marker(twice, [one, one]))


if __name__ == '__main__':
    unittest.main()
