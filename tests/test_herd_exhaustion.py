"""刷怪换点复核。只使用合成头像及任务回放，不连接游戏。"""
from collections import Counter
from contextlib import nullcontext
from importlib.util import find_spec
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import cv2
import numpy as np

from src.daily_flow.modules import herd, herd_vision as vision


def frame(first=True, second=True):
    a = np.zeros((1080, 1920, 3), np.uint8)
    for tired, x, y in ((first, 197, 804), (second, 120, 911)):
        cv2.circle(a, (x, y), 32, (60, 180, 210), 2)
        for j in range(-18, 19, 4):
            color = (192, 192, 192) if tired else (224, 138, 82)
            cv2.line(a, (x-15, y+j), (x+16, y+j), color, 2)
        if tired:
            cv2.ellipse(a, (x, y), (31, 31), 0, -53, 53, (15, 18, 180), 3)
    return a


class Portraits(unittest.TestCase):
    def test_partial_results_retain_confirmed_drops(self):
        from src.daily_flow.failure import Kind, known_cause
        for message in ('换点前又遇敌，未能核对队员，已停下', '没看清一、二号位的状态，已停下', '一、二号位都已力竭，已停下'):
            for suffix in ('', '，打了 1 处 2 只，没读到掉落', '，打了 1 处 2 只，掉落 盎司 180'):
                with self.subTest(message=message, suffix=suffix):
                    cause = known_cause(message + suffix)
                    self.assertIs(cause.kind, Kind.PARTIAL)
                    self.assertEqual(cause.reason, message + suffix)

    def test_each_pair(self):
        for first in (False, True):
            for second in (False, True):
                a = frame(first, second)
                self.assertEqual(vision.exhausted_pair(a), (first, second))
                bgra = cv2.cvtColor(a, cv2.COLOR_BGR2BGRA)
                self.assertEqual(vision.exhausted_pair(bgra), (first, second))

    def test_bad_frames(self):
        for a in (None, frame()[:980], frame()[:, :, :2], frame().astype(float), np.zeros_like(frame())):
            self.assertIsNone(vision.exhausted_pair(a))

    def test_require_texture_rim_and_complete_arc(self):
        for box in ((781, 827, 175, 220), (794, 811, 222, 238), (768, 841, 154, 184)):
            a = frame()
            y, b, x, r = box
            a[y:b, x:r] = 0
            self.assertIsNone(vision.exhausted_pair(a))
        a = frame(False, False)
        cv2.ellipse(a, (197, 804), (31, 31), 0, -53, 53, (15, 18, 180), 3)
        self.assertIsNone(vision.exhausted_pair(a))


class NextArea(unittest.TestCase):
    def setUp(self):
        self.run = run = herd.HerdRun.__new__(herd.HerdRun)
        run.task = Mock(config={herd.STOP_EXHAUSTED: True, herd.LIMIT: 2, herd.MATERIAL: '狼人'})
        run.areas, run.enemies, run.total = 0, 0, Counter()
        run.routes = Mock()
        run.over, run.missed_roads, run.unknown, run.gone = [], [], {}, 0
        run.native = Mock()
        run.world = lambda a: a is not None
        run.gate = SimpleNamespace(resumed=False)
        run.reading = Mock(count=0)
        run.reading.read.side_effect = lambda fn: fn()
        run._loading = lambda: SimpleNamespace(now=iter(i*.1 for i in range(40)).__next__, wait=lambda value: False)
        self.enterContext(patch.object(herd.people, 'load'))
        self.enterContext(patch.object(herd.fight_icon, 'visible', return_value=False))
        self.enterContext(patch('src.daily_flow.page_run.loading_percent', return_value=None))

    def test_fresh_consensus_only(self):
        self.run.frame = Mock(side_effect=[frame(), None, frame(), frame(False, True), frame(False, True)])
        self.run.check_walkers()
        self.assertEqual(self.run.frame.call_count, 5)
        self.assertEqual(self.run.native.mock_calls, [])

    def test_timeout_and_takeover(self):
        self.run.wait = Mock(return_value=None)
        with self.assertRaisesRegex(herd.RoundOver, '没看清'):
            self.run.check_walkers()
        self.run.wait.side_effect = RuntimeError('手动接管')
        with self.assertRaisesRegex(RuntimeError, '手动接管'):
            self.run.check_walkers()

    def test_opt_in_only_and_never_after_limit(self):
        self.run.wait = Mock()
        for v in (None, False, 1, 'true'):
            self.run.task.config[herd.STOP_EXHAUSTED] = v
            self.run.check_walkers()
        self.run.task.config[herd.STOP_EXHAUSTED] = True
        self.run.areas = 2
        self.run.check_walkers()
        self.run.wait.assert_not_called()

    def test_keep_count_before_stopping(self):
        self.run.frame = Mock(side_effect=[frame(), frame()])
        self.run.fight_area = Mock(return_value=(2, {'盎司': 180}))
        self.run.visit = Mock(side_effect=lambda *a: self.run.fought())
        with self.assertRaisesRegex(herd.RoundOver, '力竭'):
            self.run.run()
        self.assertEqual((self.run.areas, self.run.enemies, self.run.total), (1, 2, {'盎司': 180}))
        self.run.visit.assert_called_once()

    def test_unconfirmed_drop_never_creates_a_receipt(self):
        self.run.frame = Mock(side_effect=[frame(), frame()])
        self.run.visit = Mock(return_value=herd.UNSURE)
        with self.assertRaisesRegex(herd.RoundOver, '力竭'):
            self.run.run()
        self.assertEqual(self.run.total, {})
        self.run.visit.assert_called_once()

    def test_recording_does_not_read_portraits(self):
        self.run.task.config[herd.RECORD] = True
        self.run.visit = Mock(return_value='录好')
        self.run.wait = Mock()
        self.assertEqual(self.run.run(), '录好')
        self.run.wait.assert_not_called()

    def test_new_ambush_does_not_imply_recovery(self):
        self.run.wait = Mock(side_effect=herd.street.Ambushed)
        with self.assertRaisesRegex(herd.RoundOver, '又遇敌'):
            self.run.check_walkers()
        self.assertEqual(self.run.native.mock_calls, [])


@unittest.skipUnless(find_spec('ok'), '需要项目锁定的 ok-script')
class NativeEntry(unittest.TestCase):
    def test_setting_defaults_off_and_keeps_total(self):
        from src.tasks import HerdTask as entry

        task = entry.HerdTask(executor=SimpleNamespace(scene=None), app=None)
        task.config = dict(task.default_config)
        self.assertIs(task.config[herd.STOP_EXHAUSTED], False)
        self.assertIn(herd.STOP_EXHAUSTED, task.advanced_keys)
        from src.look.desk_meta import groups
        self.assertEqual([name for name, _, keys, _ in groups(task) if herd.STOP_EXHAUSTED in keys], ['战斗'])
        self.assertLessEqual(len(task.config_description[herd.STOP_EXHAUSTED]), 36)
        task.config[herd.STOP_EXHAUSTED] = True

        def finished(run):
            run.areas, run.enemies = 1, 2
            run.total.update({'盎司': 180})
            run.wait = Mock(return_value=(True, True))
            run.check_walkers()

        with (patch.object(entry, 'PlayerInput', nullcontext), patch.object(entry.minimap_lock, 'prepare'),
              patch.object(herd.HerdRun, 'run', finished)):
            result = task.run_flow(SimpleNamespace(), None, None)
        self.assertIn('都已力竭', result)
        self.assertIn('打了 1 处 2 只，掉落 盎司 180', result)
