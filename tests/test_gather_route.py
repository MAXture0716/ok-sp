"""离线走一条有转角、超过一个校正周期的路线。"""
from math import dist
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from src.daily_flow.modules import gather_route as routes
from src.daily_flow.modules.gather_track import Tracker
from tests.test_gather_track import shot
from tests.test_gather_walk import World


class RouteTests(TestCase):
    def test_turned_route_with_landmark(self):
        tracker = Tracker()
        record = routes.Recorder(tracker)
        track = [(0, i) for i in range(31)] + [(i, 30) for i in range(1, 32)]
        for x, y in track:
            pose = tracker.sample(shot(x, y))
            self.assertIsNotNone(pose)
            record.add(pose, final=(x, y) == track[-1])
        with TemporaryDirectory() as tmp, patch.object(routes, 'ROOT', Path(tmp)):
            routes.store(1, '轨迹', record.finish())
            data = routes.load(1, '轨迹')
        self.assertEqual(len(data['checks']), 1)
        replay = Tracker(data['origin'])
        follow = routes.Follow(replay, data)
        world = World(heading=76)
        world.follow(data['points'], lambda: follow.update(replay.sample(shot(*world.point, world.heading))))
        self.assertEqual(follow.used, 1)
        self.assertLess(dist(world.point, track[-1]), 1.4)

    def test_separate_slots_and_backup(self):
        with TemporaryDirectory() as tmp, patch.object(routes, 'ROOT', Path(tmp)):
            for slot in (1, 2):
                routes.store(slot, '传送点', {'title': '原地点'})
            routes.store(1, '传送点', {'title': '新地点'})
            self.assertIn('原地点', (routes.folder(1)/'传送点.bak').read_text(encoding='utf8'))
            self.assertEqual(routes.load(2, '传送点')['title'], '原地点')
            self.assertEqual(routes.load(1, '传送点')['title'], '新地点')
            with self.assertRaises(ValueError):
                routes.folder('../')
            with self.assertRaises(RuntimeError):
                routes.load(1, '轨迹')

    def test_discontinuity(self):
        record = routes.Recorder(None)
        with self.assertRaises(RuntimeError):
            record.add((0, 20, 0))
        with self.assertRaises(ValueError):
            routes.validate(dict(origin={}, version=1, points=[[0, 0], [0, 1], [0, float('nan')]]))
