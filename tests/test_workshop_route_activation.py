"""选用社区路线只改临时路线库和内存任务设置，不启动任务。"""
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch

from src import workshop_routes as library
from src.daily_flow.modules import atlas_icons, atlas_points, gather_route, harvest_materials
from src.tasks import GatherTask as ui
from tests.test_workshop_community_routes import shared


class ActivationTests(TestCase):
    def setUp(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(patch.object(gather_route, 'ROOT', root / '采集路线'))
        self.first, self.second = shared(), shared(material='材料乙')
        names = (self.first['material'], self.second['material'])
        ports = {self.first['destination']: dict(x=10000, y=20000)}
        self.enterContext(patch.object(harvest_materials, 'require_catalog', return_value=names))
        self.enterContext(patch.object(atlas_points, 'selectable', return_value=ports))
        self.enterContext(patch.object(atlas_icons, 'has_template', return_value=True))
        self.enterContext(patch.object(library, 'catalog', return_value=(set(names), set(ports))))
        for route in (self.first, self.second):
            library.save_shared(route)
        self.a, self.b = map(library.identity, (self.first, self.second))
        self.executor = SimpleNamespace(scene=None, onetime_tasks=[], current_job=None, start=Mock())
        self.signal = self.enterContext(patch('ok.core.events.communicate')).task.emit
        self.task = ui.GatherTask(self.executor, None)
        self.executor.onetime_tasks.append(self.task)
        self.task.config = dict(self.task.default_config)
        self.task.route_file = root / '巡逻.json'
        self.task.run = Mock(side_effect=AssertionError('选用路线不能运行任务'))

    def tearDown(self):
        self.task.run.assert_not_called()
        self.executor.start.assert_not_called()

    def test_activation_updates_material_and_mode_without_start_or_other_selections(self):
        task = self.task
        task.config.update({ui.MODE: ui.JSON_MODE, ui.MATERIAL: '材料乙', ui.JSON_ROUTES: [self.b]})
        library.select('材料乙', self.b)
        self.assertIsNone(library.selected('材料甲'))
        task.choose_community_route('材料甲', self.a)
        self.assertEqual((task.config[ui.MODE], task.config[ui.MATERIAL]), (ui.AUTO, '材料甲'))
        self.assertEqual(library.selected('材料甲'), self.first)
        self.assertEqual(library.selected('材料乙'), self.second)
        self.assertEqual(task.config[ui.JSON_ROUTES], [self.b])
        self.signal.assert_called_once_with(task)
        self.assertFalse(task.running or task.enabled)
        task.choose_community_route('材料乙', None)
        self.assertEqual(task.config[ui.MATERIAL], '材料甲')
        task.choose_community_route('材料甲', None)
        self.assertEqual(task.config[ui.MATERIAL], '请选择材料')
        self.assertEqual(library.choices(), {})
        self.assertEqual(len(list(library.library())), 2)

    def test_busy_refuses_both_enable_and_disable_before_writing(self):
        library.select('材料甲', self.a)
        before = dict(self.task.config)
        other = SimpleNamespace(enabled=False)
        self.executor.onetime_tasks.append(other)
        for obj, field in ((self.task, 'running'), (self.task, '_enabled'),
                           (other, 'enabled'), (self.executor, 'current_job')):
            with self.subTest(field=field), patch.object(obj, field, True):
                for key in (self.a, None):
                    with self.assertRaisesRegex(library.RouteUnavailable, '运行或排队'):
                        self.task.choose_community_route('材料甲', key)
        self.assertEqual(self.task.config, before)
        self.assertEqual(library.choices(), {'材料甲': self.a})
        self.signal.assert_not_called()

    def test_unavailable_material_wrong_route_or_removed_file_keeps_selection(self):
        library.select('材料乙', self.b)
        before = dict(self.task.config)
        with self.assertRaisesRegex(library.RouteUnavailable, '地图资料'):
            self.task.choose_community_route('缺少的材料', self.a)
        with self.assertRaisesRegex(library.RouteUnavailable, '路线有变化'):
            self.task.choose_community_route('材料甲', self.b)
        for path in (gather_route.ROOT / '工坊').glob('*.json'):
            if library.read(path) == self.first:
                path.unlink()
        with self.assertRaisesRegex(library.RouteUnavailable, '路线有变化'):
            self.task.choose_community_route('材料甲', self.a)
        self.assertEqual(library.choices(), {'材料乙': self.b})
        self.assertEqual(self.task.config, before)
        self.signal.assert_not_called()
