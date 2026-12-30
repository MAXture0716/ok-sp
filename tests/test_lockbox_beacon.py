"""合成帧，真实 FrameGate，无窗口和游戏输入。"""
from types import SimpleNamespace as NS
from unittest import TestCase
from unittest.mock import Mock

import numpy as np

from src.daily_flow.frame_gate import FrameGate
from src.daily_flow.modules.exploration.lockbox_beacon import Beacon, Tracking, observe, read


def draw(a, x=390, y=660, color=(232, 222, 254)):
    yy, xx = np.mgrid[-15:16, -15:16]
    d = np.abs(yy)+np.abs(xx)
    a[y-15:y+16, x-15:x+16][(d <= 6) | ((12 <= d) & (d <= 14))] = color


class Guide(TestCase):
    def setUp(self):
        self.frame = np.zeros((1080, 1920, 3), np.uint8)
        draw(self.frame)
        self.rows = [[s, .99] for s in ('觅闻锁箱', '收集周围的线索，解开保险箱的密码', '6m', '6m')]
        self.ocr = Mock()
        self.ocr.ocr.return_value = [self.rows]
        self.executor = NS(_last_frame_time=123., ocr_lib=Mock(return_value=self.ocr))
        self.frames = [self.frame, self.frame.copy()]
        self.advance = True
        self.check = Mock()
        self.identify = Mock(return_value='A')

        def capture():
            if self.advance:
                self.executor._last_frame_time += .15
            return self.frames.pop(0)
        self.task = NS(executor=self.executor, next_frame=capture, sleep=Mock())

    def run_pair(self, previous=None):
        return observe(self.task, FrameGate(), client_size=(1920, 1080), target_id='A',
                       identify=self.identify, check=self.check, after_step=previous)

    def test_one_pink_one_story(self):
        draw(self.frame, 440, 570, (255, 250, 195))
        draw(self.frame, 69, 422)
        self.assertEqual(read(self.frame, self.ocr), Beacon(6, (390, 660)))
        self.assertFalse(self.ocr.ocr.call_args.kwargs['det'])
        self.assertEqual(len(self.ocr.ocr.call_args.args[0]), 4)

    def test_missing_or_two_markers(self):
        self.assertIsNone(read(np.zeros_like(self.frame), self.ocr))
        draw(self.frame, 1250, 385)
        self.assertIsNone(read(self.frame, self.ocr))
        self.ocr.ocr.assert_not_called()

    def test_invalid_layout(self):
        for a in (None, self.frame[:855], self.frame.astype(np.float32), self.frame[:, :, 0]):
            self.assertIsNone(read(a, self.ocr))
        self.ocr.ocr.assert_not_called()

    def test_title_and_both_distances(self):
        for i, value in enumerate(('锁箱', '另一任务', '5m', '6')):
            old = self.rows[i][0]
            self.rows[i][0] = value
            self.assertIsNone(read(self.frame, self.ocr))
            self.rows[i][0] = old
        for text in ('0m', '26m', '06m', '6.0m', '100m'):
            self.rows[2][0] = self.rows[3][0] = text
            self.assertIsNone(read(self.frame, self.ocr))

    def test_partial_or_weak(self):
        for score in (.89, float('nan'), 1.5, True, None):
            self.rows[2][1] = score
            self.assertIsNone(read(self.frame, self.ocr))
        for result in (None, [[]], [self.rows[:3]], [[None]*4]):
            self.ocr.ocr.return_value = result
            self.assertIsNone(read(self.frame, self.ocr))

    def test_motion_tolerance(self):
        self.frames[1].fill(0)
        draw(self.frames[1], 400)
        self.assertEqual(self.run_pair(Tracking('A', Beacon(11, (330, 550)))), Tracking('A', Beacon(6, (400, 660))))

    def test_unstable(self):
        self.frames[1].fill(0)
        draw(self.frames[1], 440)
        self.assertIsNone(self.run_pair())

    def test_changed_distance(self):
        new = self.rows[:2]+[['5m', .98]]*2
        self.ocr.ocr.side_effect = [[self.rows], [new]]
        self.assertIsNone(self.run_pair())

    def test_stalled_or_moving_away(self):
        for distance in (6, 4, 15):
            self.frames = [self.frame, self.frame.copy()]
            self.assertIsNone(self.run_pair(Tracking('A', Beacon(distance, (310, 530)))))

    def test_reuse(self):
        self.frames = [self.frame, self.frame.view()]
        with self.assertRaises(RuntimeError):
            self.run_pair()

    def test_same_stamp(self):
        self.advance = False
        with self.assertRaises(RuntimeError):
            self.run_pair()

    def test_target_changed(self):
        with self.assertRaises(ValueError):
            self.run_pair(Tracking('B', Beacon(9, (400, 350))))
        self.identify.side_effect = ['A', None]
        self.assertIsNone(self.run_pair())
        self.ocr.ocr.assert_called_once()

    def test_cancel_after_read(self):
        self.check.side_effect = [None]*3+[RuntimeError('停止')]
        with self.assertRaisesRegex(RuntimeError, '停止'):
            self.run_pair()
        self.task.sleep.assert_not_called()
