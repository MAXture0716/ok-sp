"""使用模拟键盘驱动和虚拟时钟，无窗口、无真实输入。"""
import unittest
from math import cos, dist, radians, sin
from types import SimpleNamespace
from unittest.mock import Mock, patch

from src.daily_flow.camera_turn import check_run
from src.daily_flow.modules import material_walk as gw


class World:
    def __init__(self, heading=0, speed=7):
        self.size = (1920, 1080)
        self.target = 11
        self.hwnd_window = SimpleNamespace(hwnd=self.target)
        self.executor = SimpleNamespace(check_enabled=Mock(), method=self)
        self.now, self.speed, self.heading = 0., speed, heading
        self.point = (0., 0.)
        self.history, self.keys = [], []
        self.held, self.interrupt = False, None
        self.note = Mock()

    def check(self):
        if self.interrupt and self.held:
            raise RuntimeError(self.interrupt)

    def run(self, keys, seconds, guard, release):
        check_run(keys, seconds, release)
        guard()
        self.keys.append(keys)
        end = self.now + seconds
        bearing = radians(self.heading + gw.DIRECTIONS[''.join(keys)])
        self.held = True
        try:
            while self.now < end:
                guard()
                self.now += .08
                x, y = self.point
                self.point = x+self.speed*.08*sin(bearing), y+self.speed*.08*cos(bearing)
                self.history.append(self.point)
                if release():
                    break
        finally:
            self.held = False

    def sample(self):
        return (*self.point, self.heading)

    def sleep(self, seconds):
        self.now += seconds

    def follow(self, points, sample=None, manual=False):
        with (patch.object(gw, 'PlayerInput') as player,
              patch.object(gw, 'monotonic', lambda: self.now),
              patch.object(gw, 'sleep', self.sleep)):
            player.return_value.__enter__.return_value.acting.side_effect = lambda: manual and self.held
            gw.walk(self, points, sample or self.sample, self.note, self, SimpleNamespace(assert_valid=Mock()))


class TestGatherWalk(unittest.TestCase):
    def test_roundtrip_with_turns_and_different_cameras(self):
        route = [(0, y) for y in range(0, 9, 2)] + [(4, 8), (6, 8), (6, 4), (6, 0), (2, 0), (0, 0)]
        for heading in (0, 22, 45, 90, 135, 170, -37, -145):
            with self.subTest(heading=heading):
                w = World(heading)
                w.follow(route)
                self.assertFalse(w.held)
                self.assertLess(dist(w.point, route[-1]), 1)
                for point in route[1:]:
                    self.assertLess(min(dist(p, point) for p in w.history), 1)
                self.assertIn(f'{len(route)}/{len(route)}', w.note.call_args.args[0])

    def test_stop_if_stuck_or_start_too_far_or_gap(self):
        w = World(speed=0)
        with self.assertRaisesRegex(RuntimeError, '受阻'):
            w.follow([(0, 0), (0, 2)])
        self.assertFalse(w.held)
        w = World()
        w.point = (4., 0.)
        with self.assertRaisesRegex(RuntimeError, '起点'):
            w.follow([(0, 0), (0, 2)])
        with self.assertRaisesRegex(RuntimeError, '断点'):
            w.follow([(0, 0), (0, 10)])
        self.assertFalse(w.keys)

    def test_interrupt_while_holding(self):
        for expected in ('F10', '失焦', '手动操作', '定位丢失', '跳变'):
            with self.subTest(expected=expected):
                w = World()
                if expected in ('F10', '失焦'):
                    w.interrupt = expected

                def sample():
                    if w.keys and expected == '定位丢失':
                        return None
                    if w.keys and expected == '跳变':
                        return (20, 1, 0)
                    return w.sample()
                with self.assertRaisesRegex(RuntimeError, expected):
                    w.follow([(0, 0), (0, 3)], sample, expected == '手动操作')
                self.assertFalse(w.held)
                self.assertEqual(w.keys, [('w',)])

    def test_temporary_loss_releases_before_retry(self):
        w = World()
        held = []

        def sample():
            held.append(w.held)
            if len(held) == 2:
                return None
            return w.sample()

        w.follow([(0, 0), (0, 3)], sample)
        self.assertEqual(held[:3], [False, True, False])
        self.assertFalse(w.held)
