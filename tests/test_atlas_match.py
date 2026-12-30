"""只读大地图投影。不发送输入；测试仅用合成纹理，实机匹配仍需校准。"""
import unittest

try:
    import cv2
    import numpy as np
    from src.daily_flow.modules.atlas_match import AtlasMatcher
except ImportError:
    cv2 = None


@unittest.skipIf(cv2 is None, '需要 OpenCV 和 numpy')
class TestAtlas(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        rng = np.random.default_rng(42)
        # 模拟道路、河岸与房屋。两半独立，以便构造拖图中途的混合截图。
        g = np.full((2048, 3072), 65, np.uint8)
        for x, y in rng.integers([0, 0], [3072, 2048], (9000, 2)):
            a, b = rng.integers(7, 59, 2)
            cv2.rectangle(g, (x, y), (x+a, y+b), int(rng.integers(80, 190)), -1)
        for x, y in rng.integers([0, 0], [3072, 2048], (200, 2)):
            dx, dy = rng.integers(-400, 400, 2)
            cv2.line(g, (x, y), (x+dx, y+dy), 26, 10, cv2.LINE_AA)
        cls.ground = g
        cls.matcher = AtlasMatcher(g)

    def scene(self, x, y, scale=1.):
        transform = np.float64([[scale, 0, 960-x*scale], [0, scale, 540-y*scale]])
        view = cv2.warpAffine(self.ground, transform, (1920, 1080))
        return cv2.cvtColor(view, cv2.COLOR_GRAY2BGR)

    def test_zoom_shadow_and_icons(self):
        for scale in (.625, 1., 1.7, 2.6):
            with self.subTest(scale=scale):
                frame = self.scene(1510, 990, scale)
                frame[:, :670] = frame[:, :670]*.42 + 9
                for x, y in np.random.default_rng(52).integers([0, 0], [1920, 1080], (60, 2)):
                    cv2.circle(frame, (x, y), 13, (40, 210, 180), -1)
                if scale > 1:
                    frame = cv2.cvtColor(frame, cv2.COLOR_BGR2BGRA)
                result = self.matcher.locate(frame)
                self.assertIsNotNone(result)
                k, tx, ty = result
                self.assertAlmostEqual(k, scale, delta=.003)
                self.assertAlmostEqual(1510*k+tx, 960, delta=1.6)
                self.assertAlmostEqual(990*k+ty, 540, delta=1.6)

    def test_invalid_or_insufficient(self):
        with self.assertRaises(ValueError):
            AtlasMatcher(np.zeros((512, 512), np.uint8))
        valid = self.scene(1200, 900)
        for frame in (None, valid[:100], self.ground, np.zeros_like(valid)):
            self.assertIsNone(self.matcher.locate(frame))
        tiny = np.zeros_like(valid)
        tiny[440:640, 800:1000] = valid[440:640, 800:1000]
        self.assertIsNone(self.matcher.locate(tiny))

    def test_rotated_and_mixed(self):
        view = self.scene(1080, 930)
        rotation = cv2.getRotationMatrix2D((960, 540), 7, 1.)
        self.assertIsNone(self.matcher.locate(cv2.warpAffine(view, rotation, (1920, 1080))))
        view[:, 960:] = self.scene(1900, 1070)[:, 960:]
        self.assertIsNone(self.matcher.locate(view))
