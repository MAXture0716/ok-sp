"""合成提示与本机 OCR 接口替身，不加载游戏资源。"""
from types import SimpleNamespace
import unittest
from unittest.mock import Mock

import numpy as np

from src.daily_flow.frame_gate import FrameGate
from src.daily_flow.modules.exploration import grid_lift as lift
from tests.test_grid_distance import result
from tests.test_hook_sight import frame


def prompt(line='F升跃装置'):
    return [[('F', .99), ('升跃装置', .98), (line, .94)]]


class GridLiftTests(unittest.TestCase):
    def setUp(self):
        self.ocr = Mock()
        self.executor = SimpleNamespace(_last_frame_time=1., ocr_lib=Mock(return_value=self.ocr))

    def pair(self, *, frames=None, ids=('grid', 'grid'), distance=10, second=None, check=None):
        data = iter(frames or (frame(), frame(912, 194)))
        self.ocr.ocr.side_effect = [prompt(), result(f'{distance}m'), prompt('升跃装置'),
                                    second or result(f'{distance}m')]

        def fetch():
            self.executor._last_frame_time += .15
            return next(data)

        task = SimpleNamespace(executor=self.executor, next_frame=fetch, sleep=Mock())
        return lift.observe(task, FrameGate(), client_size=(1920, 1080), target_id='grid',
                            identify=Mock(side_effect=ids), check=check or Mock())

    def test_two_distinct_frames_one_pair_of_observations(self):
        self.assertEqual(self.pair(), lift.LiftSight('grid', 10, 912.5, 194.5))
        self.assertEqual(self.ocr.ocr.call_count, 4)
        self.assertEqual([part.shape[:2] for part in self.ocr.ocr.call_args_list[0].args[0]],
                         [(21, 21), (29, 84), (30, 110)])

    def test_reject_other_device_or_weak_key(self):
        a = frame()
        for i, wrong in enumerate(('E', '钩索', 'F 钩索')):
            for item in [(wrong, .99), (prompt()[0][i][0], .3), ('F', True), (None, 1.), ()]:
                rows = prompt()
                rows[0][i] = item
                self.ocr.ocr.return_value = rows
                self.assertIsNone(lift.read_prompt(a, self.ocr))
        for data in [None, [], [None], [[]], prompt() * 2]:
            self.ocr.ocr.return_value = data
            self.assertIsNone(lift.read_prompt(a, self.ocr))

    def test_single_complete_marker_in_bounds(self):
        a = frame()
        missing = a.copy()
        missing[190:197, 908:915] = 0
        for bad in (None, a[:650], a[:, :, 0], a.astype(float), missing, a | frame(500, 220),
                    frame(41, 172), frame(910, 53)):
            self.assertIsNone(lift.read_prompt(bad, self.ocr))
        self.ocr.ocr.assert_not_called()
        self.ocr.ocr.return_value = prompt('F 升跃装置')
        self.assertEqual(lift.read_prompt(np.pad(a, ((0, 0), (0, 0), (0, 1))), self.ocr), (911.5, 193.5))

    def test_event_exit_distance_and_identity(self):
        self.assertIsNone(self.pair(second=result('10m', ('离开突发事件区域', .96))))
        self.assertIsNone(self.pair(second=result('11m')))
        self.assertIsNone(self.pair(distance=6))
        self.assertIsNone(self.pair(distance=17))
        self.assertIsNone(self.pair(ids=('grid', 'roof')))
        self.assertIsNone(self.pair(frames=(frame(), frame(916, 193))))

    def test_stop_and_stale_buffers(self):
        with self.assertRaisesRegex(RuntimeError, '接管'):
            self.pair(check=Mock(side_effect=RuntimeError('接管')))
        a = frame()
        with self.assertRaises(RuntimeError):
            self.pair(frames=(a, a.view()))
