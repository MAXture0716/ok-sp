"""丰草区图钉 11132401 落点回归。使用隔离合成表和模拟定位，不连接游戏。"""
import csv
import json
from math import dist
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch

from src import workshop_routes
from src.daily_flow import battle_mode, minimap_lock
from src.daily_flow.modules import atlas_icons, atlas_points, harvest_run
from src.daily_flow.modules.exploration.geo import MapGrid
from src.daily_flow.modules.gather_community_replay import CommunityReplay


# 世界单位为厘米。实测站位与配置表的预期落点有约 0.71 米的定位误差。
ICON = (101602.97, 32659.26)
OBSERVED = (102281.88, 32854.64)
LANDING = (102314.001, 32918.10)
EXTRA = 'Pos=(X=711.031,Y=258.84,Z=90.4313);Rot=(P=0,Y=-129.733,R=0)'


class MinimapReturnTests(TestCase):
    def setUp(self):
        # 复用设置页模拟器，保留真实 ensure_simple 的首帧复核与退出逻辑。
        from tests.test_minimap_lock import SettingsTests
        self.pages = SettingsTests()
        self.addCleanup(self.pages.doCleanups)
        self.pages.setUp()
        self.pages.follow = True
        self.pages.task.executor.next_frame = self.pages.task.next_frame
        self.enterContext(patch.object(battle_mode, 'check_key_runtime'))

    def test_ready_minimap_only_returns_to_world_when_requested(self):
        pages = self.pages
        minimap_lock.prepare(pages.run, change_mode=False, return_world=True)
        self.assertEqual(pages.page, 'world')
        self.assertEqual(pages.actions, ['esc', (1560, 315), (1225, 60), (1845, 60), 'esc'])
        pages.actions.clear()
        minimap_lock.prepare(pages.run, change_mode=False)
        self.assertEqual(pages.page, 'menu')
        self.assertEqual(pages.actions, ['esc', (1560, 315), (1225, 60), (1845, 60)])

    def test_world_changed_after_two_ready_frames_stops_before_first_escape(self):
        self.pages.run.world = Mock(side_effect=[True, True, False])
        with self.assertRaisesRegex(RuntimeError, '离开大世界') as caught:
            minimap_lock.prepare(self.pages.run, change_mode=False, return_world=True)
        self.assertIsInstance(caught.exception.__cause__, battle_mode.WorldChanged)
        self.assertEqual(self.pages.actions, [])


class PinOffsetTests(TestCase):
    def test_only_position_xy_within_horizontal_limit(self):
        self.assertEqual(atlas_points._pin_offset(EXTRA), (711.031, 258.84))
        self.assertEqual(atlas_points._pin_offset('Pos=(X=-1200,Y=900,Z=90);'), (-1200., 900.))
        for raw in (None, '', 'Rot=(P=0,Y=-129.733,R=0)', 'Pos=(X=nan,Y=1,Z=0);',
                    'Pos=(X=..,Y=1,Z=0);', 'Pos=(X=1,Y=2,Z=1e400);',
                    'Pos=(X=4,Z=3);', 'Pos=(X=-1501,Y=0,Z=0);', 'Pos=(X=1200,Y=901,Z=0);'):
            with self.subTest(raw=raw):
                self.assertEqual(atlas_points._pin_offset(raw), (0., 0.))
        self.assertEqual(atlas_points.landing_xy(dict(x=11., y=20.)), (11., 20.))

    def test_import_preserves_icon_projection_and_corrects_only_pin_landing(self):
        from tests.test_gather_resource import fixture

        root = fixture(Path(self.enterContext(TemporaryDirectory())))
        self.addCleanup(atlas_points.load_points.cache_clear)
        npc = atlas_points.table_path(root, '13', 'p_functionalnpctable_main')
        position = json.dumps(['FVector', *ICON, 0])
        with npc.open('w', encoding='utf-8-sig', newline='') as stream:
            csv.writer(stream).writerows([
                ['Key', 'MapID', 'Type', 'Position', 'TemplateID', 'NPCInfoID', 'ExtraInfo'],
                ['11132401', 'region', '106', position, '241406001', '13', EXTRA],
                ['port', 'region', '106', position, '241406002', '13', EXTRA],
            ])
        grid = MapGrid((512, 512), 1, 1, ICON, 39.0625, {(0, 0): 11})
        with patch.object(atlas_points.pack, 'load_pack', return_value=SimpleNamespace(grid=grid)):
            entries = {p['kind']: p for p in atlas_points.selectable(root).values()}
        pin = entries['pin']
        self.assertEqual((pin['x'], pin['y']), ICON)
        self.assertEqual((pin['u'], pin['v']), grid.world_to_map(*ICON))
        self.assertLess(dist(atlas_points.landing_xy(pin), LANDING), 1e-6)
        self.assertEqual(atlas_points.landing_xy(entries['facility']), ICON)


class LandingTests(TestCase):
    def setUp(self):
        self.grid = MapGrid((512, 512), 1, 1, ICON, 39.0625, {(0, 0): 11})
        self.pin = dict(code='11132401', title='丰草区图钉', landmark='测试地标', kind='pin',
                        x=ICON[0], y=ICON[1], landing_xy=LANDING)
        self.ports = {self.pin['title']: self.pin}
        self.enterContext(patch.object(atlas_points, 'selectable', return_value=self.ports))
        self.enterContext(patch.object(harvest_run.pack, 'load_pack', return_value=SimpleNamespace(grid=self.grid)))
        self.enterContext(patch.object(harvest_run.pack, 'load_ground'))
        self.enterContext(patch.object(harvest_run.harvest_locate, 'Locator'))
        self.enterContext(patch.object(harvest_run.Run, 'check'))

    def session(self):
        run = harvest_run.Run(SimpleNamespace(note=Mock()), SimpleNamespace(size=(1920, 1080)), Mock())
        run.pose = (*self.grid.world_to_map(*OBSERVED), 0.)
        run.sample = Mock(side_effect=lambda: run.pose)
        return run

    def test_observed_landing_with_and_without_click(self):
        run = self.session()
        self.assertAlmostEqual(dist(ICON, OBSERVED) / 100, 7.06, places=2)
        self.assertLess(dist(LANDING, OBSERVED) / 100, 1.5)
        self.assertEqual(run.ports[0][1], self.grid.world_to_map(*LANDING))
        for clicked in (self.pin, None):
            with self.subTest(clicked=bool(clicked)):
                run.clicked_port = clicked
                run.pose = (*self.grid.world_to_map(*OBSERVED), 0.)
                self.assertEqual(run.current_landing(), self.pin['title'])
                run.pose = (*self.grid.world_to_map(*ICON), 0.)
                self.assertIsNone(run.current_landing())

    def test_closer_or_ambiguous_entrance_prevents_acceptance(self):
        self.ports['其他入口'] = dict(self.pin, code='other', title='其他入口', landing_xy=OBSERVED)
        run = self.session()
        run.clicked_port = self.pin
        self.assertIsNone(run.current_landing())
        run.clicked_port = None
        self.assertIsNone(run.current_landing())
        run.clicked_port = self.ports['其他入口']
        self.assertEqual(run.current_landing(), '其他入口')

    def test_offset_does_not_relax_distance_or_fresh_frame_checks(self):
        run = self.session()
        for clicked, limit in ((self.pin, 600), (None, 150)):
            run.clicked_port = clicked
            for delta, expected in ((limit - 1, self.pin['title']), (limit + 1, None)):
                run.pose = (*self.grid.world_to_map(LANDING[0] + delta, LANDING[1]), 0.)
                self.assertEqual(run.current_landing(), expected)
        run.pose = (*self.grid.world_to_map(*LANDING), 0.)
        run.sample = Mock(return_value=None)
        run.record_frame = None
        self.assertIsNone(run.current_landing())

    def test_community_validation_and_replay_share_the_corrected_landing(self):
        data = dict(map_version=atlas_points.pack.SUPPORTED_VERSION, material='材料甲',
                    destination=self.pin['title'], line_number=1, start_world_xy=list(OBSERVED),
                    atlas_heading=0., points=[[0, 0], [0, 2], [0, 4]], actions=[])
        self.enterContext(patch.object(workshop_routes, 'catalog', return_value=({'材料甲'}, set(self.ports))))
        self.enterContext(patch.object(atlas_icons, 'has_template', return_value=True))
        run = self.session()
        self.assertEqual(workshop_routes.check_shared(data), data)
        replay = CommunityReplay(run, data, self.pin)
        replay.start()
        self.assertIsNone(replay.read(landing=True))
        self.assertEqual(replay.read(landing=True), (0., 0., 0.))
        wrong = dict(data, start_world_xy=list(ICON))
        with self.assertRaises(workshop_routes.RouteUnavailable):
            workshop_routes.check_shared(wrong)
        with self.assertRaises(ValueError):
            CommunityReplay(run, wrong, self.pin)
