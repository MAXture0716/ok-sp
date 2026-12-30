"""重案回顾视觉识别模块（weekly_review_vision）的独立单测与 monkeypatch 透传回归。"""
from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from src.daily_flow.modules import weekly_review_runner as runner
from src.daily_flow.modules import weekly_review_vision as vision

try:
    import cv2
    import numpy as np
except ModuleNotFoundError:
    cv2 = np = None


def _words(*texts):
    return [SimpleNamespace(text=t) for t in texts]


def _synthetic_orb_frame(cx=960, cy=390, *, half_w=90, half_h=30):
    """1920x1080 合成战后蓝白光球帧：同时满足 _glow_point 亮核与 _glow_line 竖线。"""
    frame = np.full((1080, 1920, 3), (45, 55, 95), dtype=np.uint8)
    # 偏蓝白（BGR=(255, 225, 215) -> HSV H≈128, S≈40, V=255）满足 strict 掩膜。
    cv2.ellipse(frame, (cx, cy), (half_w, half_h), 0, 0, 360, (255, 225, 215), -1)
    cv2.line(frame, (cx, cy - 35), (cx, cy + 35), (255, 225, 215), 5)
    return frame


def _visual_frame(kind):
    """构造命中 _claim_visual_state 各分型的最小 1920x1080 BGR 画面。"""
    frame = np.full((1080, 1920, 3), (80, 80, 80), dtype=np.uint8)
    if kind == 'victory':
        x0, y0, x1, y1 = vision.VICTORY_REGION
        # 左上成就区约 3% 低饱和亮白像素（区间 0.010..0.06）。
        frame[y0 + 10:y0 + 25, x0 + 10:x0 + 65] = (230, 230, 230)
    elif kind == 'reward_panel':
        rx0, ry0, rx1, ry1 = vision.CLAIM_VISUAL_ROW_REGION
        bx0, by0, bx1, by1 = vision.CLAIM_VISUAL_BUTTON_REGION
        frame[ry0:ry1, rx0:rx0 + 460] = (220, 110, 40)  # 饱和冷蓝（H≈108, S>200, V=220）
        frame[ry0:ry1, rx0 + 460:rx1] = (10, 10, 10)    # 暗底（约 50% ∈ [0.12, 0.66]）
        frame[by0 + 20:by1 - 20, bx0 + 20:bx1 - 20] = (140, 210, 235)  # 米黄（H≈22, S≈103, V=235）
    elif kind == 'claim_success':
        tx0, ty0, tx1, ty1 = vision.CLAIM_VISUAL_RESULT_TOP
        bx0, by0, bx1, by1 = vision.CLAIM_VISUAL_RESULT_BOTTOM
        frame[ty0 + 20:ty0 + 120, tx0 + 100:tx0 + 300] = (240, 120, 40)  # 亮且饱和冷蓝
        frame[by0 + 20:by0 + 80, bx0 + 100:bx0 + 260] = (220, 220, 220)  # 底部亮起
    elif kind == 'exhausted_notice':
        frame[:] = (15, 15, 15)  # 全屏暗底（row_dark=1.0, mean=15<=60, row_blue=0）
    return frame


class VisionIsolationAndExportsTests(unittest.TestCase):
    def test_cold_start_import_is_lightweight_and_acyclic(self):
        root = Path(__file__).resolve().parents[1]
        code = """
import sys
sys.path.insert(0, sys.argv[1])
import src.daily_flow.modules.weekly_review_vision as vision
forbidden = {
    'src.daily_flow.modules.weekly_review_runner',
    'src.daily_flow.modules.combat',
    'src.daily_flow.actions',
    'src.daily_flow.journal',
    'cv2',
    'numpy',
    'ok',
    'PySide6',
}
loaded = forbidden.intersection(sys.modules)
assert not loaded, sorted(loaded)
assert vision.ClaimPanel is not None
"""
        proc = subprocess.run([sys.executable, '-I', '-S', '-B', '-X', 'utf8', '-c', code, str(root)],
                              capture_output=True, encoding='utf-8', timeout=30)
        self.assertEqual(proc.returncode, 0, proc.stderr)

    def test_runner_claim_panel_identity_and_shape_cache(self):
        self.assertIs(runner.ClaimPanel, vision.ClaimPanel)
        self.assertTrue(hasattr(vision._glow_shape, 'cache_info'))


@unittest.skipIf(cv2 is None or np is None, '需要 OpenCV 和 NumPy')
class VisionMonkeypatchSeamTests(unittest.TestCase):
    def test_runner_glow_line_patch_propagates_to_glow_point_and_current_glow(self):
        frame = _synthetic_orb_frame(960, 390)
        # 1) 压制 _glow_line -> _glow_point 回退到亮核质心
        with patch.object(runner, '_glow_line', return_value=None) as line_mock:
            centroid = runner._glow_point(frame)
            line_mock.assert_called_once()
        self.assertIsNotNone(centroid)
        self.assertLessEqual(abs(centroid[0] - 960), 2)
        self.assertLessEqual(abs(centroid[1] - 390), 2)

        # 2) _glow_line 返回亮核近邻内的微偏竖线 -> _glow_point 采信该竖线
        refined = (centroid[0] + 10, centroid[1] - 6)
        with patch.object(runner, '_glow_line', return_value=refined):
            self.assertEqual(runner._glow_point(frame), refined)

        # 3) _glow_line 返回亮核外无关竖线 -> _glow_point 拒绝并保留质心
        with patch.object(runner, '_glow_line', return_value=(678, 376)):
            self.assertEqual(runner._glow_point(frame), centroid)

        # 4) _glow_point 返回 None 时，_current_glow 走被 patch 的 _glow_line
        with patch.object(runner, '_glow_point', return_value=None), \
                patch.object(runner, '_glow_line', return_value=(982, 418)):
            self.assertEqual(runner._current_glow(object()), (982, 418))

    def test_runner_recovery_target_honors_current_glow_and_roof_patches(self):
        with patch.object(runner, '_current_glow', return_value=(812, 420)), \
                patch.object(runner, '_roof_point', side_effect=AssertionError('白光优先不应再找屋顶')):
            self.assertEqual(runner._recovery_target(object()), ('glow', (812, 420)))
        with patch.object(runner, '_current_glow', return_value=None), \
                patch.object(runner, '_roof_point', return_value=(960, 180)):
            self.assertEqual(runner._recovery_target(object()), ('roof', (960, 180)))

    def test_runner_claim_visual_state_patch_applies_on_real_ndarray_frames(self):
        frame = np.zeros((1080, 1920, 3), dtype=np.uint8)
        task = SimpleNamespace()

        with patch.object(runner, '_claim_visual_state', return_value='victory'):
            self.assertTrue(runner._victory_visible(task, frame))
            self.assertIsNone(runner._claim_panel(task, frame))
            self.assertFalse(runner._claim_exhausted_notice(task, frame))
            self.assertFalse(runner._claim_result_visible(task, frame))

        with patch.object(runner, '_claim_visual_state', return_value='exhausted_notice'):
            self.assertTrue(runner._claim_exhausted_notice(task, frame))

        with patch.object(runner, '_claim_visual_state', return_value='claim_success'):
            self.assertTrue(runner._claim_result_visible(task, frame))

        def fake_read(_task, _frame, region):
            if region == runner.PANEL_ROW_REGION:
                return _words('x1', '消耗 x60获取奖励')
            if region == runner.PANEL_ENERGY_REGION:
                return [SimpleNamespace(text='120/240', x=.93, y=.055)]
            return []

        with patch.object(runner, '_claim_visual_state', return_value='reward_panel'), \
                patch.object(runner, '_read', side_effect=fake_read):
            panel = runner._claim_panel(task, frame)
        self.assertIsInstance(panel, vision.ClaimPanel)
        self.assertEqual(panel, vision.ClaimPanel(120, 240, 60, visually_confirmed=True))

    def test_runner_read_and_victory_patches_propagate_to_exit_and_energy(self):
        task = SimpleNamespace(executor=SimpleNamespace(feature_set=None))
        fake = SimpleNamespace(shape=(1080, 1920, 3))

        with patch.object(runner, '_read', return_value=[SimpleNamespace(text='88/240', x=.90, y=.055)]):
            bal = runner._claim_detail_energy(task, fake)
        self.assertEqual((bal.amount, bal.cap), (88, 240))

        with patch.object(runner, '_read', return_value=_words('|领取奖励｜')):
            self.assertTrue(runner._reward_prompt(task, fake))

        with patch.object(runner, 'read_pc', return_value=SimpleNamespace(page='unknown')), \
                patch.object(runner, 'read_weekly_view', return_value=None), \
                patch.object(runner, '_read', return_value=[]), \
                patch.object(runner, '_victory_visible', return_value=True):
            self.assertEqual(runner._exit_page(task, fake), runner.ARENA)


@unittest.skipIf(cv2 is None or np is None, '需要 OpenCV 和 NumPy')
class VisionPixelBehaviorAndSafetyTests(unittest.TestCase):
    def test_claim_visual_state_five_classes_and_precedence(self):
        for expected in ('victory', 'reward_panel', 'claim_success', 'exhausted_notice', 'other'):
            with self.subTest(expected=expected):
                self.assertEqual(vision.claim_visual_state(_visual_frame(expected)), expected)

        # 优先级验证：victory 高于 reward_panel；reward_panel 高于 claim_success。
        both_vr = _visual_frame('reward_panel')
        x0, y0, _, _ = vision.VICTORY_REGION
        both_vr[y0 + 10:y0 + 25, x0 + 10:x0 + 65] = (230, 230, 230)
        self.assertEqual(vision.claim_visual_state(both_vr), 'victory')

        both_rc = _visual_frame('reward_panel')
        tx0, ty0, _, _ = vision.CLAIM_VISUAL_RESULT_TOP
        bx0, by0, _, _ = vision.CLAIM_VISUAL_RESULT_BOTTOM
        both_rc[ty0 + 20:ty0 + 120, tx0 + 100:tx0 + 300] = (240, 120, 40)
        both_rc[by0 + 20:by0 + 80, bx0 + 100:bx0 + 260] = (220, 220, 220)
        self.assertEqual(vision.claim_visual_state(both_rc), 'reward_panel')

    def test_non_standard_and_readonly_frames_match_fail_closed_contract(self):
        bad_inputs = (
            None,
            object(),
            SimpleNamespace(shape=(1080, 1920, 3)),
            np.zeros((720, 1280, 3), dtype=np.uint8),
            np.zeros((768, 1366, 3), dtype=np.uint8),
            np.zeros((1440, 2560, 3), dtype=np.uint8),
            np.zeros((2160, 3840, 3), dtype=np.uint8),
            np.zeros((1080, 1920), dtype=np.uint8),
        )
        for sample in bad_inputs:
            self.assertIsNone(vision.glow_line(sample))
            self.assertIsNone(vision.glow_point(sample))
            self.assertIsNone(vision.eternal_glow_point(sample))
            self.assertIsNone(vision.roof_point(sample))
            self.assertIsNone(vision.claim_visual_metrics(sample))
            self.assertEqual(vision.claim_visual_state(sample), 'other')

        # 非 uint8 的 1080p 帧在 claim_visual_metrics 中可安全转换；只读帧不得就地修改。
        ro = _synthetic_orb_frame(960, 390)
        ro.flags.writeable = False
        self.assertIsNotNone(vision.glow_point(ro))
        self.assertIsNotNone(vision.glow_line(ro))
        self.assertIsNone(vision.roof_point(ro))
        self.assertIsNone(vision.eternal_glow_point(ro))
        f32 = _visual_frame('victory').astype(np.float32)
        f32.flags.writeable = False
        self.assertEqual(vision.claim_visual_state(f32), 'victory')

    def test_claim_panel_and_world_energy_catch_only_runtime_error(self):
        task = SimpleNamespace()
        panel_frame = _visual_frame('reward_panel')

        def raise_runtime(*_args):
            raise RuntimeError('ocr fade')

        def raise_value(*_args):
            raise ValueError('bug')

        self.assertEqual(
            vision.claim_panel(task, panel_frame, read=raise_runtime),
            vision.ClaimPanel(None, None, None, visually_confirmed=True),
        )
        with self.assertRaises(ValueError):
            vision.claim_panel(task, panel_frame, read=raise_value)

        self.assertIsNone(vision.claim_detail_energy(task, panel_frame, read=raise_runtime))
        with self.assertRaises(ValueError):
            vision.claim_detail_energy(task, panel_frame, read=raise_value)


if __name__ == '__main__':
    unittest.main()
