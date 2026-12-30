"""合成地图上的社区路线回放。只替换游戏画面、设备、传送和本机目录。"""
from math import dist
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch

import numpy as np

from src import harvest_overlay, workshop_routes
from src.daily_flow.modules import (atlas_icons, atlas_points, gather_motion, gather_route,
                                    gather_track, harvest_locate, harvest_run, material_walk)
from src.daily_flow.modules.exploration.geo import MapGrid
from src.daily_flow.modules.exploration.replay import synthetic_map
from src.daily_flow.modules.gather_community_replay import CommunityReplay
from src.daily_flow.modules.marker_vision import MAP_METRES
from src.tasks import GatherTask as ui
from tests.test_gather_walk import World


class CommunityReplayTests(TestCase):
    @classmethod
    def setUpClass(cls):
        cls.ground = synthetic_map()
        height, width = cls.ground.shape
        cls.grid = MapGrid((width, height), 1, 1, (10000., 20000.), 39.0625, {(0, 0): 1})
        cls.scale = harvest_locate.SCALE / MAP_METRES

    def setUp(self):
        self.route = dict(map_version=harvest_run.pack.SUPPORTED_VERSION, material='材料甲',
                          destination='入口甲', line_number=1, start_world_xy=list(self.grid.center_world),
                          atlas_heading=90., points=[[0, 0], [0, 2], [0, 4]], actions=[])
        self.entry = dict(x=10000., y=20000.)
        self.lease = SimpleNamespace(assert_valid=Mock())
        w = self.world = World()
        w.get_frame = self.frame
        w.executor.can_capture = lambda: True
        self.task = SimpleNamespace(config={ui.MATERIAL: '材料甲', ui.JSON_ROUTES: ['路线甲']},
                                    executor=w.executor, note=Mock(), info_set=Mock(), _start=ui.GatherTask._start)
        self.enterContext(patch.object(harvest_run.pack, 'load_pack', return_value=SimpleNamespace(grid=self.grid)))
        self.enterContext(patch.object(harvest_run.pack, 'load_ground', return_value=self.ground))
        self.enterContext(patch.object(atlas_points, 'selectable', return_value={'入口甲': self.entry}))
        self.chosen = [self.route]
        self.enterContext(patch.object(harvest_run.Run, 'world', return_value=True))
        self.minimap = self.enterContext(patch.object(harvest_run.Run, 'prepare_minimap'))
        self.atlas = Mock()
        self.open_map = self.enterContext(patch.object(
            harvest_run.Run, 'open_map', autospec=True, side_effect=lambda run: setattr(run, 'atlas', self.atlas)))
        self.display = self.enterContext(patch.object(harvest_overlay, 'show')).return_value
        self.hide = self.enterContext(patch.object(harvest_overlay, 'hide'))
        self.f10 = self.enterContext(patch.object(ui, 'f10_down', return_value=False))
        self.person = self.enterContext(patch.object(material_walk, 'PlayerInput')).return_value.__enter__.return_value
        self.person.acting.return_value = False
        for module in (ui, material_walk):
            self.enterContext(patch.object(module, 'monotonic', lambda: w.now))
            self.enterContext(patch.object(module, 'sleep', w.sleep))

    def frame(self, **_):
        w = self.world
        u, v = self.grid.center_px
        at = (u+w.point[0]*self.scale, v-w.point[1]*self.scale)
        terrain = harvest_locate._projection(self.ground, at, w.heading, 0)
        frame = np.full((1080, 1920, 3), 60, np.uint8)
        frame[75:208, 124:257] = (terrain*.55+20).astype(np.uint8)[:, :, None]
        return frame

    def replay(self, mode=ui.JSON_MODE):
        with patch.object(workshop_routes, 'chosen', return_value=self.chosen):
            ui.GatherTask._run(self.task, mode, self.world, self.lease)

    def test_new_camera_and_turn_with_local_map_only(self):
        self.route['points'].extend([[2, 4], [4, 4]])
        self.replay()
        self.minimap.assert_called_once()
        self.atlas.travel.assert_called_once_with(self.entry)
        self.assertEqual(self.world.keys[0], ('d',))
        self.assertIn(('s',), self.world.keys)
        self.assertLess(dist(self.world.point, (4, -4)), 1.)
        self.assertNotIn('origin', self.route)
        self.assertNotIn('events', self.route)
        self.assertFalse(self.world.held)
        self.assertTrue(self.display.called)
        self.hide.assert_called_once()

    def test_selected_route_sprint_then_terminal_jump(self):
        self.route['actions'] = [[0, 'sprint', 0., 0., 100], [2, 'jump', 0., 4., 90]]
        w, steps = self.world, []

        def simulate(direction, extra, guard, next_keys):
            for _ in range(25):
                guard()
                steps.append((direction, extra))
                w.now += .1
                if direction:
                    self.assertEqual(direction, 'd')
                    w.point = (w.point[0]+.85, 0)
                result = next_keys(direction)
                if result is None:
                    return
                direction, extra = result
            self.fail('模拟按键未在限定时间内释放')

        w.run_route_action = simulate
        with patch.object(workshop_routes, 'selected', return_value=self.route):
            self.replay(ui.AUTO)
        self.assertEqual(steps[0], ('d', ('shift',)))
        self.assertIn(('', ('space',)), steps)
        self.assertFalse(w.held)

    def test_map_version_and_destination_mismatch_prevent_travel(self):
        self.route['map_version'] = 'old'
        with self.assertRaisesRegex(ValueError, '版本'):
            self.replay()
        self.route['map_version'] = harvest_run.pack.SUPPORTED_VERSION
        self.entry['x'] += 601.
        with self.assertRaisesRegex(ValueError, '传送点'):
            self.replay()
        self.open_map.assert_not_called()
        self.assertFalse(self.world.keys)

    def test_wrong_landing_cannot_move(self):
        self.world.point = (4, 0)
        with self.assertRaisesRegex(RuntimeError, '落点'):
            self.replay()
        self.atlas.travel.assert_called_once()
        self.assertFalse(self.world.keys)

    def test_repeated_frame_is_not_another_landing_confirmation(self):
        self.world.get_frame = Mock(return_value=self.frame())
        with self.assertRaisesRegex(RuntimeError, '重复画面'):
            self.replay()
        self.assertFalse(self.world.keys)

    def test_next_route_uses_fresh_landing_and_camera(self):
        w = self.world
        # 第二次落在另一片地形，录制者朝北，使用者朝西。
        offset = 80.
        xy = self.grid.map_to_world(self.grid.center_px[0]+offset*self.scale, self.grid.center_px[1])
        second = dict(self.route, line_number=2, destination='入口乙', atlas_heading=0., start_world_xy=list(xy))
        self.chosen = [self.route, second]
        atlas_points.selectable.return_value['入口乙'] = dict(x=xy[0], y=xy[1])
        starts = iter([((0., 0.), 0.), ((offset, 0.), 270.)])

        def land(_):
            w.point, w.heading = next(starts)

        self.atlas.travel.side_effect = land
        self.replay()
        self.assertEqual(self.atlas.travel.call_count, 2)
        self.assertEqual(self.hide.call_count, 2)
        self.assertLess(dist(w.point, (offset, 4)), 1.)
        self.assertFalse(w.held)

    def test_drop_and_heading_jump_require_new_evidence(self):
        run = SimpleNamespace(grid=self.grid, unit=.390625, ground=self.ground, sample=Mock())
        replay = CommunityReplay(run, self.route, self.entry)
        replay.start()

        def read(yaw):
            run.sample.return_value = None if yaw is None else True
            if yaw is not None:
                run.pose = (*self.grid.center_px, yaw)
            return replay.read()

        self.assertIsNone(read(359))
        self.assertEqual(read(1), (0., 0., -89.))
        self.assertIsNone(read(None))
        self.assertIsNone(read(2))
        self.assertIsNone(read(90))
        self.assertEqual(read(91), (0., 0., 1.))

    def test_passed_endpoint_then_bounced_or_lost_frames_is_not_success(self):
        session = SimpleNamespace(grid=self.grid, note=Mock())
        tracker = CommunityReplay(session, self.route, self.entry)
        for pose in (None, (0., 1., 0.)):
            tracker.read = Mock(side_effect=[(0., 4., 0.), pose]*4)
            with self.assertRaisesRegex(RuntimeError, '终点'):
                tracker.confirm_end(Mock(), Mock())
            self.assertEqual(tracker.read.call_count, 8)
            session.note.assert_not_called()
        tracker.read = Mock(side_effect=[(0., 3., 0.), (0., 4., 0.), (0., 4.1, 0.)])
        tracker.confirm_end(Mock(), Mock())
        self.assertEqual(tracker.read.call_count, 3)
        session.note.assert_called_once()

    def test_interruption_releases_and_hides_overlay(self):
        w = self.world
        for reason in ('F10', '失焦', '手动操作', '定位丢失'):
            with self.subTest(reason=reason):
                w.keys.clear()
                w.interrupt = reason if reason == '失焦' else None
                self.f10.side_effect = lambda: w.held and reason == 'F10'
                self.person.acting.side_effect = lambda: w.held and reason == '手动操作'
                w.executor.can_capture = lambda: not (w.keys and reason == '定位丢失')
                self.hide.reset_mock()
                with self.assertRaisesRegex(RuntimeError, reason):
                    self.replay()
                self.assertFalse(w.held)
                self.assertEqual(len(w.keys), 1)
                self.hide.assert_called_once()

    def test_trace_and_replay_use_recording_origin_even_if_character_already_moved(self):
        w = self.world
        tracker = gather_track.Tracker()
        self.assertIsNotNone(tracker.sample(self.frame()))
        target = dict(manual=True, name='材料甲', line_number=1)
        session = SimpleNamespace(grid=self.grid, goal=({}, 1, 1, .390625))
        capture = gather_motion.Capture(w, 1, '入口甲', target)
        positions = iter([2., 4.])

        def sample():
            distance = next(positions)
            u, v = self.grid.center_px
            tracker.atlas = (u-distance*self.scale, v, 275.)
            return 0., distance, 5.

        root = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(patch.object(gather_route, 'ROOT', root/'作者'))
        self.enterContext(patch.object(workshop_routes, 'catalog', return_value=({'材料甲'}, {'入口甲'})))
        self.enterContext(patch.object(atlas_icons, 'has_template', return_value=True))
        with (patch.object(ui, 'f7', side_effect=[False, True]),
              patch.object(gather_motion, 'read_buttons', return_value=())):
            ui.GatherTask._trace(self.task, tracker, sample, 1, Mock(), '入口甲', target, capture, session)
        data = gather_route.load(1, '轨迹')
        self.assertEqual(data['start_world_xyz'], [10000., 20000., None])
        self.assertEqual(data['atlas_heading'], -90.)
        self.assertEqual(data['points'], [[0, 0], [0, 2], [0, 4]])
        path = root/'路线.json'
        path.write_bytes(workshop_routes.share_package(data))
        self.enterContext(patch.object(gather_route, 'ROOT', root/'接收方'))
        shared = workshop_routes.read(path)
        self.assertFalse({'origin', 'checks', 'events'} & shared.keys())
        workshop_routes.save(shared)
        self.assertIsNone(workshop_routes.selected('材料甲'))
        self.task.config[ui.JSON_ROUTES] = [workshop_routes.identity(shared)]
        ui.GatherTask._run(self.task, ui.JSON_MODE, w, self.lease)
        self.assertLess(dist(w.point, (-4, 0)), 1.)
