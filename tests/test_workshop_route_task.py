"""跑图入口使用临时工坊路线、真实配置和合成定位，不访问游戏或网络。"""
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace as NS
from unittest import TestCase
from unittest.mock import Mock, patch

from ok.util.config import Config

from src import harvest_overlay, task_registry, workshop_routes as library
from src.daily_flow import minimap_lock
from src.daily_flow.modules import atlas_icons, atlas_points, gather_route, harvest_materials, harvest_run, material_walk
from src.daily_flow.modules.exploration.geo import MapGrid
from src.daily_flow.modules.gather_community_replay import PIXELS_PER_METRE
from src.daily_flow.window_lease import default_lease_manager
from src.tasks import GatherTask as gather, WorkshopRouteTask as ui
from src.tasks.AssistTask import TravelAssist
from tests.test_workshop_community_routes import shared


class WorkshopRouteTests(TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(patch.object(Config, 'config_folder', str(self.root)))
        self.enterContext(patch.object(gather_route, 'ROOT', self.root / '路线'))
        # Qt 模块会缓存 communicate，本用例只隔离任务刷新信号。
        self.enterContext(patch('ok.core.events.communicate.task'))
        self.enterContext(patch('ok.ui.qt.tasks.tasks_page.start_pending', return_value=False))
        self.native = NS(is_background=False, is_child_session=False, target=123, check=Mock(),
                         hwnd_window=NS(visible_monitors=[]))
        self.input = Mock(return_value=self.native)
        self.executor = NS(scene=None, onetime_tasks=[], current_job=None, start=Mock(), check_enabled=Mock(),
                           interaction=NS(foreground_input=self.input))
        self.assist = TravelAssist(self.executor, None)
        self.assist._enabled = True
        self.executor.trigger_tasks = [self.assist]
        self.ports = {'甲入口': dict(x=10000, y=20000), '乙入口': dict(x=10100, y=20100)}
        self.materials = ('材料甲', '材料乙')
        self.enterContext(patch.object(atlas_points, 'selectable', return_value=self.ports))
        self.icons = self.enterContext(patch.object(atlas_icons, 'has_template', return_value=True))
        self.maps = self.enterContext(patch.object(harvest_materials, 'require_catalog', return_value=self.materials))
        self.enterContext(patch.object(library, 'catalog', return_value=(set(self.materials), set(self.ports))))
        self.a = shared(destination='甲入口', atlas_heading=0, actions=[])
        self.b = shared(material='材料乙', destination='乙入口', start_world_xy=[10100, 20100], atlas_heading=0, actions=[])
        self.ka, self.kb = map(library.identity, (self.a, self.b))
        for data in (self.a, self.b):
            library.save_shared(data)
        self.task = self.load()
        self.executor.onetime_tasks.append(self.task)

    def load(self):
        task = ui.WorkshopRouteTask(self.executor, None)
        task.load_config()
        task.info_set, task.log_info = Mock(), Mock()
        return task

    def test_forget_refreshes_route_instructions_even_when_empty(self):
        self.task._select([self.ka, self.kb], ui.downloaded())
        with patch('ok.core.events.communicate.task') as events:
            self.task.forget({self.ka})
            self.assertNotIn('甲入口', self.task.instructions)
            self.assertIn('乙入口', self.task.config_description[ui.PICK])
            self.task.forget({self.kb})
            self.assertEqual(self.task.config_description[ui.PICK], '尚未选择路线')
            self.assertEqual(self.task.instructions, ui.HELP)
            self.assertEqual(events.emit.call_count, 2)

    def test_independent_settings_and_explicit_activation_never_start_or_change_gather(self):
        prior = self.root / 'GatherTask.json'
        prior.write_text(json.dumps({gather.MODE: gather.PATROL, gather.JSON_ROUTES: [self.kb]}), 'utf8')
        before = prior.read_bytes()
        library.select('材料乙', self.kb)
        self.assertEqual(self.task.name, '跑图')
        self.assertEqual(task_registry.definition(self.task).kind, task_registry.MANUAL)
        self.assertIs(self.task.config[minimap_lock.ALLOW], False)
        self.assertNotIn(gather.MODE, self.task.config)
        self.assertFalse(self.task.selected_route_keys())
        self.task.choose_community_route('材料甲', self.ka)
        self.assertEqual(self.load().selected_route_keys(), [self.ka])
        self.assertIn('材料甲', self.task.instructions)
        self.assertEqual(prior.read_bytes(), before)
        self.assertEqual(library.choices(), {'材料乙': self.kb})
        self.assertFalse(self.task.running or self.task.enabled)
        self.executor.start.assert_not_called()
        self.input.assert_not_called()

    def test_busy_wrong_material_and_missing_download_cannot_replace_selection(self):
        self.task.choose_community_route('材料乙', self.kb)
        for obj, key in ((self.task, 'running'), (self.task, '_enabled'), (self.executor, 'current_job')):
            with self.subTest(key=key), patch.object(obj, key, True):
                with self.assertRaises(library.RouteUnavailable):
                    self.task.choose_community_route('材料甲', self.ka)
                with self.assertRaises(library.RouteUnavailable):
                    self.task.remove_route(self.kb)
        for name, key in (('材料乙', self.ka), ('材料甲', '不存在')):
            with self.assertRaises(library.RouteUnavailable):
                self.task.choose_community_route(name, key)
        self.assertEqual(self.task.selected_route_keys(), [self.kb])

    def test_local_picker_only_accepts_exportable_manual_v2_and_uses_portable_identity(self):
        checked = dict(version=2, material='材料甲', line_number=9, destination='甲入口',
                       points=self.a['points'], events=[], atlas_heading=0, start_world_xyz=[10000,20000,None])
        pure = library.shared.portable(checked)
        key = library.identity(pure)
        items = [('本地', checked), ('社区', dict(checked, line_number=10)),
                 ('本地', dict(checked, line_number=11, version=1)),
                 ('本地', dict(checked, line_number=12, target_id='123')),
                 ('本地', dict(checked, line_number=13, target_xyz=[1,2,3])),
                 ('本地', dict(checked, line_number=14, start_world_xyz=None)),
                 ('本地', dict(checked, line_number=15, start_world_xyz=[20000,10000,None]))]
        with patch.object(library,'library',return_value=[(library.identity(d),s,d) for s,d in items]):
            self.assertEqual(ui.downloaded(), {key:pure})
            self.task.choose_community_route('材料甲',key)
            self.assertEqual(self.task.selected_route_keys(),[key])
            with patch.object(library, 'ROUTE_LIMIT', 1):
                self.assertEqual(ui.downloaded(), {})
                with self.assertRaises(library.RouteUnavailable):
                    self.task.run()
        self.input.assert_not_called()

    def test_no_selection_or_stale_second_item_refuses_entire_batch_before_input(self):
        with self.assertRaisesRegex(library.RouteUnavailable, '勾选'):
            self.task.run()
        self.task.config[ui.ORDER] = [self.ka, self.kb]
        for path in (gather_route.ROOT / '工坊').glob('*.json'):
            if library.read(path) == self.b:
                path.write_text('{"kind":"plugin","schema":1,"data":{}}', 'utf8')
        with self.assertRaisesRegex(library.RouteUnavailable, '已变化'):
            self.task.run()
        self.assertEqual(self.task.selected_route_keys(), [self.ka, self.kb])
        self.maps.side_effect = ValueError('缺少本机地图')
        with self.assertRaisesRegex(ValueError, '缺少本机地图'):
            self.task.run()
        self.input.assert_not_called()

    def test_picker_orders_refreshes_and_cancels_without_touching_other_routes(self):
        os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
        from PySide6.QtCore import Qt
        from PySide6.QtWidgets import QApplication, QDialog, QListWidget, QPushButton
        app = QApplication.instance() or QApplication([])
        other = dict(self.a, line_number=8)
        kc = library.identity(other)

        def choose(dialog):
            listing = dialog.findChild(QListWidget)
            buttons = {b.text(): b for b in dialog.findChildren(QPushButton)}
            self.assertEqual(listing.count(), 2)
            self.assertTrue(all(listing.item(i).flags() & Qt.ItemIsUserCheckable for i in range(2)))
            for i in range(2):
                listing.item(i).setCheckState(Qt.Checked)
            library.save_shared(other)
            buttons['刷新'].click()
            self.assertEqual(listing.count(), 3)
            for i in range(3):
                listing.item(i).setCheckState(Qt.Checked)
            listing.setCurrentRow(2)
            buttons['上移'].click()
            keys = [listing.item(i).data(Qt.UserRole) for i in range(3)]
            self.assertEqual(keys[1], kc)
            self.assertIn('材料甲', listing.item(1).text())
            self.assertIn('甲入口', listing.item(1).text())
            buttons['保存选择'].click()
            order.extend(keys)
            return dialog.result()

        order = []
        with patch.object(QDialog, 'exec', choose):
            self.task.choose_routes()
        self.assertEqual(self.load().selected_route_keys(), order)
        with patch.object(QDialog, 'exec', return_value=0):
            self.task.choose_routes()
        self.task.remove_route(self.ka)
        self.assertEqual(self.load().selected_route_keys(), [k for k in order if k != self.ka])
        self.assertEqual(len(ui.downloaded()), 3)
        self.input.assert_not_called()
        app.processEvents()

    def test_native_task_buttons_open_download_or_recording_without_starting(self):
        os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
        from PySide6.QtWidgets import QApplication, QMessageBox, QPushButton
        from ok.ui.qt.tasks.config_form import ConfigForm
        from src import workshop_route_dialog
        app = QApplication.instance() or QApplication([])
        self.task.choose_community_route('材料甲', self.ka)
        target = gather.GatherTask(self.executor, None)
        target.config = dict(target.default_config)
        target.config.update({gather.MODE: gather.JSON_MODE, gather.JSON_ROUTES: [self.kb], gather.SHORT: True,
                              gather.MATERIAL: '材料甲', gather.RECORD_CATEGORY: '材料乙'})
        target.route_file = self.root / '巡逻.json'
        target.run = Mock()
        self.executor.onetime_tasks.append(target)
        form = ConfigForm(self.task, self.task.config, self.task.default_config,
                          self.task.config_description, self.task.config_type)
        self.addCleanup(form.deleteLater)
        self.addCleanup(form.close)
        form.show()
        app.processEvents()
        buttons = {b.text(): b for b in form.findChildren(QPushButton) if b.isVisible()}
        self.assertTrue({'录制新路线', '工坊下载', '选择路线', '检查与导入'} <= buttons.keys(), buttons.keys())
        self.assertNotIn(ui.ORDER, form.config_widget_by_key)
        window = NS(tasks_page=NS(select_task=Mock()), switch_to=Mock())
        with (patch.object(QApplication, 'activeWindow', return_value=window),
              patch.object(workshop_route_dialog, 'gather_task', return_value=target),
              patch('ok.ui.qt.kit.show_toast') as toast, patch.object(ui, 'open_routes') as open_routes,
              patch.object(QMessageBox, 'warning') as warning):
            buttons['工坊下载'].click()
            open_routes.assert_called_once_with('cloud', self.task)
            with patch.object(self.task, 'running', True):
                buttons['录制新路线'].click()
                warning.assert_called_once()
                self.assertEqual(target.config[gather.MODE], gather.JSON_MODE)
                window.switch_to.assert_not_called()
            buttons['录制新路线'].click()
            for term in ('通用路线', '无需选材料', '手动传送', '站定', 'F7', '半秒', 'F10'):
                self.assertIn(term, toast.call_args.args[1])
        self.assertEqual(target.config[gather.MODE], gather.GUIDE)
        self.assertEqual(target.config[gather.MATERIAL], '材料甲')
        self.assertEqual(target.config[gather.RECORD_CATEGORY], gather_route.GENERIC)
        self.assertFalse(target.config[gather.SHORT])
        self.assertEqual(target.config[gather.JSON_ROUTES], [self.kb])
        self.assertEqual(self.task.selected_route_keys(), [self.ka])
        window.switch_to.assert_called_once_with(window.tasks_page)
        window.tasks_page.select_task.assert_called_once_with(target)
        target.run.assert_not_called()
        self.executor.start.assert_not_called()
        self.input.assert_not_called()

    def test_refuse_child_or_background_and_always_restore_travel_assist(self):
        self.task.config[ui.ORDER] = [self.ka]
        for flag in ('is_background', 'is_child_session'):
            self.native.hwnd_window.visible_monitors.append(self.native)
            with self.subTest(flag=flag), patch.object(self.native, flag, True), patch.object(harvest_run, 'Run') as run:
                with self.assertRaisesRegex(RuntimeError, '前台'):
                    self.task.run()
                run.assert_not_called()
                self.assertFalse(self.native.hwnd_window.visible_monitors)
                self.assertTrue(self.assist.enabled)
                self.assertFalse(default_lease_manager().held)

    def replay(self):
        self.task.config[ui.ORDER] = [self.kb, self.ka]
        self.native.hwnd_window.visible_monitors.append(self.native)
        self.session = self.enterContext(patch.object(harvest_run, 'Run')).return_value
        r = self.session
        r.grid = MapGrid((512, 512), 1, 1, (10000., 20000.), 39.0625, {(0, 0): 1})
        r.unit = r.grid.units_per_px / 100
        r.sample.side_effect = lambda: r.pose
        self.enterContext(patch.object(harvest_run.harvest_locate, 'Locator'))
        self.enterContext(patch.object(gather, 'sleep'))
        self.stop = self.enterContext(patch.object(gather, 'f10_down', return_value=False))
        self.enterContext(patch.object(harvest_overlay, 'show'))
        self.hide = self.enterContext(patch.object(harvest_overlay, 'hide'))
        self.walk = self.enterContext(patch.object(material_walk, 'walk'))
        def travel(entry):
            self.assertTrue(default_lease_manager().held)
            self.assertFalse(self.assist.enabled)
            r.pose = (*r.grid.world_to_map(entry['x'], entry['y']), 0.)
        r.atlas.travel.side_effect = travel

    def test_replay_stops_after_one_pass_in_selected_order(self):
        self.replay()
        r = self.session
        def walk(task, points, read, note, native, lease, actions):
            self.assertEqual(read(), (0., 0., 0.))
            r.pose = (r.pose[0], r.pose[1] - 4*PIXELS_PER_METRE, 0.)
        self.walk.side_effect = walk
        self.task.run()
        self.assertEqual([c.args[0] for c in r.atlas.travel.call_args_list], [self.ports['乙入口'], self.ports['甲入口']])
        r.prepare_minimap.assert_called_once()
        r.collect_cluster.assert_not_called()
        r.collect_lines.assert_not_called()
        self.assertEqual(self.hide.call_count, 2)
        self.assertFalse(self.native.hwnd_window.visible_monitors)
        self.assertTrue(self.assist.enabled)
        self.assertFalse(default_lease_manager().held)

    def test_generic_replay_checks_map_and_endpoint_without_material_catalog(self):
        self.replay()
        route = dict(self.a, material=gather_route.GENERIC)
        key = library.identity(route)
        self.task.config[ui.ORDER] = [key]
        self.maps.return_value = ()
        def walk(task, points, read, note, native, lease, actions):
            self.assertEqual(read(), (0., 0., 0.))
            u,v,_ = self.session.pose
            self.session.pose = (u, v - 4*PIXELS_PER_METRE, 0.)
        self.walk.side_effect = walk
        with (patch.object(library,'library',return_value=[(key,'社区',route)]),
              patch.object(harvest_materials,'breakthrough_materials',side_effect=AssertionError)):
            self.task.run()
        self.maps.assert_called_once_with(map_only=True)
        self.session.prepare_minimap.assert_called_once()
        self.session.atlas.travel.assert_called_once_with(self.ports['甲入口'])
        self.session.collect_cluster.assert_not_called()
        self.walk.assert_called_once()
        self.assertFalse(default_lease_manager().held)

    def test_failed_map_or_endpoint_does_not_move_on(self):
        self.replay()
        r = self.session
        r.prepare_minimap.side_effect = RuntimeError('未确认小地图')
        with self.assertRaisesRegex(RuntimeError, '小地图'):
            self.task.run()
        r.open_map.assert_not_called()
        self.walk.assert_not_called()
        r.prepare_minimap.side_effect = None
        with self.assertRaisesRegex(RuntimeError, '终点'):
            self.task.run()
        r.atlas.travel.assert_called_once()
        self.hide.assert_called_once()
        self.assertTrue(self.assist.enabled)
        self.assertFalse(default_lease_manager().held)

    def test_f10_on_landing_never_walks(self):
        self.replay()
        self.stop.return_value = True
        with self.assertRaisesRegex(RuntimeError, 'F10'):
            self.task.run()
        self.walk.assert_not_called()
        self.assertTrue(self.assist.enabled)
        self.assertFalse(default_lease_manager().held)
