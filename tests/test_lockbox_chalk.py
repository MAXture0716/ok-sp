"""合成墙面与真实 FrameGate，无游戏素材与输入。"""
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch

import cv2
import numpy as np

from src.daily_flow.frame_gate import FrameGate
from src.daily_flow.modules.exploration import lockbox_chalk as chalk


def draw(code='0007', x=550, y=550, channels=3):
    image = np.zeros((1080, 1920, channels), np.uint8)
    for index, s in enumerate(code):
        col = x+index*63
        if s == '7':
            cv2.line(image, (col, y-65), (col+42, y-65), (210, 210, 210), 4)
            cv2.line(image, (col+42, y-65), (col+13, y), (210, 210, 210), 4)
        else:
            cv2.rectangle(image, (col, y-65), (col+42, y), (210, 210, 210), 4)
    return image


class ReadTests(TestCase):
    def setUp(self):
        self.ocr = Mock()
        self.rows = [('0007', np.float32(.99))]*6
        self.ocr.ocr.return_value = [self.rows]

    def test_one_row_with_leading_zero(self):
        for channels in (3, 4):
            result = chalk.read(draw(channels=channels), self.ocr)
            self.assertEqual(result.digits, '0007')
            self.assertLess(result.rect[0], 570)
            self.assertEqual(len(self.ocr.ocr.call_args.args[0]), 6)
            self.assertFalse(self.ocr.ocr.call_args.kwargs['det'])

    def test_uncertain_layout_does_not_reach_ocr(self):
        for frame in [None, draw()[:900], draw()[:, :, 0], draw().astype(float),
                      draw(''), draw('000'), draw('12345'), draw('40000'), draw()+draw(y=700)]:
            self.assertIsNone(chalk.read(frame, self.ocr))
        self.ocr.ocr.assert_not_called()

    def test_ambiguous_ocr_returns_nothing(self):
        frame = draw()
        for bad in [None, [], [self.rows[:5]], [self.rows, self.rows]]:
            self.ocr.ocr.return_value = bad
            self.assertIsNone(chalk.read(frame, self.ocr))
        for vote in [('0008', .99), ('０００７', 1.), ('0007', True), ('0007', .89),
                     ('0007', np.nan), ('0007', 1.4), ('007', 1.), ('0007',), None]:
            self.ocr.ocr.return_value = [[vote, *self.rows[1:]]]
            self.assertIsNone(chalk.read(frame, self.ocr))


class Observation(TestCase):
    def setUp(self):
        self.ocr = Mock()
        self.ocr.ocr.return_value = [[('0007', .99)]*6]
        self.executor = SimpleNamespace(_last_frame_time=123., ocr_lib=Mock(return_value=self.ocr))
        self.check = Mock()
        self.identify = Mock(return_value='local')
        self.clock = self.enterContext(patch.object(chalk, 'monotonic', side_effect=[1., 1.25]))
        self.frames = [draw(), draw(x=553)]

        def capture():
            self.executor._last_frame_time += .25
            return self.frames.pop(0)
        self.task = SimpleNamespace(executor=self.executor, next_frame=capture, sleep=Mock())

    def observe(self, ident='local'):
        return chalk.observe(self.task, FrameGate(), client_size=(1920, 1080), target_id=ident,
                             identify=self.identify, check=self.check)

    def test_pair(self):
        pair = self.observe()
        self.assertEqual((pair.target_id, pair.chalk.digits), ('local', '0007'))
        self.assertEqual(self.identify.call_count, 2)
        self.assertEqual(self.check.call_count, 8)

    def test_copied_frame(self):
        self.frames[1] = self.frames[0].copy()
        self.assertIsNone(self.observe())

    def test_shared_frame_rejected_by_gate(self):
        self.frames[1] = self.frames[0]
        with self.assertRaises(RuntimeError):
            self.observe()

    def test_moved(self):
        self.frames[1] = draw(x=810)
        self.assertIsNone(self.observe())

    def test_disagreement(self):
        self.ocr.ocr.side_effect = [[[('0007', .99)]*6], [[('0009', .99)]*6]]
        self.assertIsNone(self.observe())

    def test_late_frame(self):
        self.clock.side_effect = [1., 6.]
        self.assertIsNone(self.observe())

    def test_target_change(self):
        with self.assertRaises(ValueError):
            self.observe('  ')
        self.identify.side_effect = ['local', None]
        self.assertIsNone(self.observe())
        self.ocr.ocr.assert_called_once()

    def test_cancel_after_ocr(self):
        self.check.side_effect = [None]*7+[RuntimeError('停止')]
        with self.assertRaisesRegex(RuntimeError, '停止'):
            self.observe()
