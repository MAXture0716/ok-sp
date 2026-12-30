"""短程试录使用合成坐标与键态。只向临时目录保存，不启动键盘轮询。"""
from math import dist
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch

import numpy as np

from src import workshop_route_data
from src.daily_flow.modules import gather_short_route as short, harvest_run, street_ground
from src.daily_flow.modules.exploration.geo import MapGrid


class ShortRouteTests(TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(patch.object(short.gather_route, 'ROOT', self.root))
        grid = MapGrid((512, 512), 1, 1, (1000., 2000.), 50., {(0, 0): 1})
        entry = dict(title='合成图钉', kind='pin', landmark='测试地标', z=0.)
        self.session = SimpleNamespace(
            grid=grid, unit=.5, pose=(256., 256., 0.), ports=[(entry, (256., 256.))],
            current_landing=Mock(return_value=entry['title']), free_slot=harvest_run.Run.free_slot,
            check=Mock(), note=Mock(), native=SimpleNamespace(target=0, size=(1920, 1080)),
            lease=Mock(), task=Mock())
        self.target = dict(name='材料甲', item='41030001', id='test', x=2000., y=2000., z=0., u=276., v=256.)
        self.pool = [self.target]
        self.enterContext(patch.object(short.harvest_materials, 'breakthrough_materials',
                                      return_value={'材料甲': self.pool}))
        self.enterContext(patch.object(short, 'sleep'))
        self.enterContext(patch.object(short.gather_motion, 'Thread'))
        self.buttons = self.enterContext(patch.object(short.gather_motion, 'read_buttons', return_value=()))
        self.walker = self.enterContext(patch.object(short.harvest_walk, 'Walker'))
        self.tracker = self.enterContext(patch.object(short.gather_track, 'GuidedTracker')).return_value
        mask = street_ground.INSIDE
        picture = np.random.default_rng(5).integers(0, 180, mask.shape, dtype=np.uint8)
        self.tracker.anchor.return_value = short.gather_track._pack((picture, mask))

    def record(self, *, walking=None, settled=((8.2, 0.), (8.3, 0.)), terminal_keys=()):
        # 目标正东 10 米。先模拟行走，接着提供松键后的两次独立采样。
        self.session.pose = (*self.session.grid.center_px, 0.)
        if walking is None:
            walking = [(x, 0.) for x in (0., 2., 4., 6., 8.2)]
        samples = iter([*walking, *settled])
        self.buttons.side_effect = [()] + [('move_right',)] * (len(walking) - 2) + [(), terminal_keys, ()]

        def locate(session):
            x, y = next(samples)
            session.pose = self.tracker.atlas = (256 + x/session.unit, 256 - y/session.unit, 0.)
            return x, y, 0.

        def walk(goal, radius):
            read = self.walker.call_args.args[3]
            for _ in walking:
                pose = read()
            self.assertLessEqual(dist(pose[:2], goal), radius)
            return True

        self.tracker.read.side_effect = locate
        self.walker.return_value.go.side_effect = walk
        return short.record_nearby(self.session, '材料甲', 7)

    def test_complete_record_can_be_reloaded_and_shared(self):
        self.assertEqual(self.record(), 1)
        self.walker.return_value.go.assert_called_once_with((138., -128.), short.APPROACH_M)
        data = short.gather_route.load(1, '轨迹')
        self.assertEqual((data['version'], data['complete'], data['target_id']), (2, True, 'test'))
        self.assertEqual(data['start_world_xyz'], [1000., 2000., None])
        self.assertAlmostEqual(data['end_world_xyz'][0], 1830.)
        self.assertEqual(data['end_world_xyz'][1:], [2000., None])
        self.assertIn('move_right', {event['action'] for event in data['events']})
        shared = workshop_route_data.portable(data)
        self.assertEqual((shared['destination'], shared['material'], shared['line_number']), ('合成图钉', '材料甲', 7))
        self.assertEqual(shared['actions'], [])
        self.assertEqual(shared['points'], data['points'])

    def test_no_eligible_target_never_walks_or_saves(self):
        self.pool[:] = [dict(self.target, z=201.), dict(self.target, u=265.), dict(self.target, u=301.)]
        with self.assertRaisesRegex(RuntimeError, '未移动'):
            self.record()
        self.walker.assert_not_called()
        self.buttons.assert_not_called()
        self.assertFalse(list(self.root.iterdir()))

    def test_both_settled_samples_must_be_within_two_metres(self):
        # 帧间仅差 0.3 米，但首帧仍距目标 2.2 米。
        with self.assertRaisesRegex(RuntimeError, '未能确认短程终点'):
            self.record(settled=((7.8, 0.), (8.1, 0.)))
        self.assertFalse(list(self.root.iterdir()))

    def test_final_sample_cannot_exceed_short_route_length(self):
        # 绕行 35.98 米。最后 0.4 米仍在终点半径内，但总长已达 36.38 米。
        walk = [(0., y) for y in range(0, 13, 2)]
        walk.extend((x, 13.94) for x in (0., 2., 4., 6., 8.1))
        walk.extend((8.1, y) for y in range(12, -1, -2))
        with self.assertRaisesRegex(RuntimeError, '超出短程录制范围'):
            self.record(walking=walk, settled=((8.1, 0.), (8.5, 0.)))
        self.assertFalse(list(self.root.iterdir()))

    def test_manual_jump_or_sprint_after_walking_cancels_save(self):
        for action in ('jump', 'sprint'):
            with self.subTest(action=action):
                with self.assertRaisesRegex(RuntimeError, '额外跳跃或冲刺'):
                    self.record(terminal_keys=(action,))
                self.assertFalse(list(self.root.iterdir()))
