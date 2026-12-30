"""合成平面和虚拟时钟。所有按键发给模拟驱动。"""
from math import cos, dist, radians, sin
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch

from src.daily_flow.camera_turn import check_run
from src.daily_flow.modules import harvest_walk as hw
from tests.test_gather_walk import World


class City(World):
    def __init__(self, yaw=0, bounds=(), **kwargs):
        super().__init__(heading=yaw, **kwargs)
        self.bounds = bounds
        self.messages = []

    def open(self, x, y):
        return not any(left <= x <= right and low <= y <= high for left, low, right, high in self.bounds)

    def run(self, keys, seconds, guard, release):
        check_run(keys, seconds, release)
        guard()
        self.keys.append(keys)
        end = self.now+seconds
        angle = radians(self.heading + hw.gather_walk.DIRECTIONS[''.join(keys)])
        self.held = True
        try:
            while self.now < end:
                guard()
                self.now += .08
                x, y = self.point
                u, v = x+self.speed*.08*sin(angle), y+self.speed*.08*cos(angle)
                x = u if self.open(u, y) else x
                y = v if self.open(x, v) else y
                self.point = x, y
                self.history.append(self.point)
                if release():
                    break
        finally:
            self.held = False

    def say(self, msg):
        if self.held:
            raise AssertionError('仍在按键时发送进度')
        self.messages.append(msg)

    def route(self, target=(0., 21.), radius=1.1, sample=None, manual=False, frame=None):
        with (patch.object(hw, 'PlayerInput') as person,
              patch.object(hw, 'monotonic', lambda: self.now),
              patch.object(hw, 'sleep', self.sleep)):
            person.return_value.__enter__.return_value.acting.side_effect = lambda: manual and self.held
            w = hw.Walker(self, self, SimpleNamespace(assert_valid=Mock()), sample or self.sample, self.say, frame)
            return w.go(target, radius)


class WalkTest(TestCase):
    def test_heading_and_arbitrary_world_origin(self):
        for angle in (0, 25, 83, 130, 180, -20, -93, -143):
            with self.subTest(yaw=angle):
                w = City(angle)
                w.point = 458., -972.
                target = 495., -914.
                self.assertTrue(w.route(target))
                self.assertLessEqual(dist(w.point, target), 1.1)
                self.assertFalse(w.held)

    def test_planned_walk_rejoins_forward_within_input_range(self):
        # 下一段先直走再拐弯，站定拾取会录到重复坐标。不能把离线 1.5 米误作脱离路线。
        for offset, expected in ((1.5, True), (7., False)):
            with self.subTest(offset=offset), patch.object(hw, 'PlayerInput') as person:
                city, goals = City(), []
                city.point = offset, 2.
                person.return_value.__enter__.return_value.acting.return_value = False
                with (patch.object(hw, 'monotonic', lambda: city.now),
                      patch.object(hw, 'sleep', city.sleep)):
                    walk = hw.Walker(city, city, SimpleNamespace(assert_valid=Mock()), city.sample,
                                     city.say, on_plan=lambda _, aim, __: goals.append((city.point, aim)))
                    arrival = walk.follow([(0,0), (0,9), (0,9), (6,9)], (6,9), 1.1)
                self.assertEqual(arrival, expected, city.messages)
                self.assertFalse(city.held)
                if expected:
                    here, aim = goals[0]
                    self.assertEqual(aim[0], 0)
                    self.assertGreater(aim[1], here[1])
                    self.assertLessEqual(dist(here, aim), 6)
                    self.assertTrue(all(dist(pos, guide) <= 6 for pos, guide in goals))
                    self.assertLessEqual(dist(city.point, (6,9)), 1.1)
                else:
                    self.assertFalse(city.keys)

    def test_already_there(self):
        w = City()
        self.assertTrue(w.route((.4, .5)))
        self.assertFalse(w.keys)

    def test_detect_wall_then_walk_around_either_end(self):
        for bounds in [(-3, 5, 3, 10), (-9, 5, 2, 8), (-2, 5, 9, 8)]:
            for angle in (0, 45, 90, 180):
                with self.subTest(bounds=bounds, angle=angle):
                    w = City(angle, [bounds])
                    self.assertTrue(w.route(), (w.point,w.messages))
                    self.assertLessEqual(dist(w.point, (0., 21.)), 1.1)
                    self.assertFalse(w.held)
                    self.assertTrue(any('受阻' in m for m in w.messages))
                    self.assertTrue(all(w.open(*p) for p in w.history))

    def test_unreachable_tries_both_sides_then_skips(self):
        w = City(0, speed=0)
        self.assertFalse(w.route())
        self.assertFalse(w.held)
        self.assertTrue(any('a' in k for k in w.keys))
        self.assertTrue(any('d' in k for k in w.keys))
        self.assertIn('跳过', w.messages[-1])
        self.assertLess(w.now, 30)

    def test_early_map_avoidance(self):
        from tests.test_street_map import blank
        grid = blank()
        c = hw.street_map.RADIUS
        grid[c-26:c-10, c-5:c+20] = hw.street_map.BLOCKED
        with patch.object(hw.street_map, 'read', return_value=grid):
            path = hw._Path((0,25), lambda: object())
            x, y = path.steer((0,0,0), 0)
            self.assertLess(x, -0.1)
            self.assertTrue(any(u < -1 for u,v in path.plan))
            self.assertLess(dist(path.plan[-1],(0,25)),1)

    def test_turn_local_plan_to_east(self):
        route = hw.world_path((100,-50,90), ((0,0),(0,5),(3,5)))
        for actual, expected in zip(route, ((100,-50),(105,-50),(105,-53))):
            self.assertLess(dist(actual,expected),1e-6)

    def test_opposite_keys_release_immediately(self):
        w = City(speed=-5.)
        with self.assertRaisesRegex(RuntimeError,'方向与定位相反'):
            w.route()
        self.assertFalse(w.held)
        self.assertEqual(len(w.keys),1)

    def test_stops_while_holding(self):
        for reason in ('失焦', 'F10', '定位丢失', '定位跳变', '手动操作', '窗口或尺寸变化', '取位过慢'):
            with self.subTest(reason=reason):
                w = City()
                if reason in ('F10','失焦'):
                    w.interrupt = reason

                def sample():
                    if w.keys and reason == '定位丢失':
                        return None
                    if w.keys and reason == '定位跳变':
                        return (60., 0., 0.)
                    if w.keys and reason == '窗口或尺寸变化':
                        w.size = 2560, 1440
                    if w.keys and reason == '取位过慢':
                        w.now += 1
                    return w.sample()
                with self.assertRaisesRegex(RuntimeError, reason):
                    w.route(sample=sample, manual=reason=='手动操作')
                self.assertFalse(w.held)
                self.assertEqual(w.keys, [('w',)])

    def test_lose_single_frame(self):
        w = City()
        seen = []

        def sample():
            seen.append(w.held)
            if len(seen) != 3:
                return w.sample()
        self.assertTrue(w.route(sample=sample))
        self.assertEqual(seen[:5], [False,False,True,False,False])

    def test_unstable_initial_fix_sends_nothing(self):
        w = City()
        i = 0
        def unstable():
            nonlocal i
            i += 1
            return (0, 0, 90*(i%2))
        with self.assertRaisesRegex(RuntimeError, '定位丢失'):
            w.route(sample=unstable)
        self.assertEqual(w.keys, [])

    def test_multiple_obstacles_at_normal_walking_speed(self):
        for yaw in (15, 135, -45):
            w = City(yaw, [(-6, 5, 4, 8), (1, 13, 10, 15)], speed=4.4)
            self.assertTrue(w.route())
            self.assertLessEqual(dist(w.point, (0., 21.)), 1.1)
            self.assertFalse(w.held)
