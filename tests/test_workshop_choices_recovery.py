"""选用记录损坏不影响浏览，但不能改写文件或改走自动规划。"""
from pathlib import Path
import stat
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch

from src import workshop_routes as library
from src.daily_flow.modules import atlas_icons, atlas_points, gather_route, harvest_run
from tests.test_workshop_community_routes import shared


class ChoicesCorruptionTests(TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name) / '采集路线'
        (root / '工坊').mkdir(parents=True)
        self.root = root
        self.enterContext(patch.object(gather_route, 'ROOT', root))
        self.enterContext(patch.object(atlas_points, 'selectable',
                                       return_value={'测试入口 · 12': {'x': 10000, 'y': 20000}}))
        self.enterContext(patch.object(atlas_points, 'landing_xy',
                                       return_value=[10000, 20000]))
        self.enterContext(patch.object(atlas_icons, 'has_template', return_value=True))
        self.enterContext(patch.object(library, 'catalog',
                                       return_value=({'材料甲'}, {'测试入口 · 12'})))
        self.choices_file = root / '工坊选用.json'

    def test_corrupt_choices_still_allow_browsing_and_explicit_json_selection(self):
        data = shared()
        library.save_shared(data)
        key = library.identity(data)
        self.choices_file.write_bytes(b'{broken')
        self.assertEqual(library.choices(), {})
        self.assertEqual(library.for_material('材料甲'), [(key, '社区', data)])
        self.assertEqual(library.chosen('材料甲', [key]), [data])
        self.assertEqual(library.chosen('材料甲', ['missing']), [])

    def test_corruption_stops_auto_before_planning_or_moving(self):
        from src.tasks import GatherTask as ui
        self.choices_file.write_bytes(b'{broken')
        task = SimpleNamespace(config={ui.MATERIAL: '材料甲', ui.RADIUS: 2, ui.REACH: 50, ui.LIMIT: 1},
                               note=Mock())
        with patch.object(harvest_run, 'Run') as run:
            run.return_value.navigation_available.return_value = True
            with self.assertRaisesRegex(library.RouteUnavailable, '工坊选用'):
                ui.GatherTask._run(task, ui.AUTO, Mock(), Mock())
        run.return_value.navigation_available.assert_not_called()
        run.return_value.prepare_minimap.assert_not_called()
        run.return_value.collect_cluster.assert_not_called()
        run.return_value.open_map.assert_not_called()

    def test_selected_route_still_resolves_after_recovery(self):
        data = shared()
        key = library.identity(data)
        library.save_shared(data)
        for content in (b'{broken', b'\xff\xfe', b'[]', b'null', b'{"version":2,"items":{}}',
                        b'{"a":null}', b'{"a":true}', b'{"a":"short"}', b'{"a":NaN}',
                        library.encode({' ': key}), library.encode({'材料甲': key, '材料乙': 'x'*64}),
                        b'{"a":"' + b'a'*64 + b'","a":"' + b'b'*64 + b'"}'):
            with self.subTest(content=content):
                self.choices_file.write_bytes(content)
                self.assertEqual(library.choices(), {})
                with self.assertRaises(library.RouteUnavailable):
                    library.selected('材料甲')
                for choice in (None, key):
                    with self.assertRaises(library.RouteUnavailable):
                        library.select('材料甲', choice)
                    self.assertEqual(self.choices_file.read_bytes(), content)
        library.routes._save(self.choices_file, library.encode({'材料甲': key}))
        self.assertEqual(library.selected('材料甲'), data)

    def test_first_use_and_missing_route_directory_are_distinct(self):
        (self.root/'工坊').rmdir()
        self.root.rmdir()
        self.assertIsNone(library.selected('材料甲'))
        self.assertFalse(self.root.exists())
        data = shared()
        library.save_shared(data)
        library.select('材料甲', library.identity(data))
        original = self.choices_file.read_bytes()
        only, = (self.root/'工坊').iterdir()
        only.unlink()
        only.parent.rmdir()
        with self.assertRaisesRegex(ValueError, '已选路线'):
            library.selected('材料甲')
        self.assertEqual(self.choices_file.read_bytes(), original)

    def test_io_error_does_not_count_as_an_absent_file(self):
        original = library.encode({'材料甲': 'a'*64})
        self.choices_file.write_bytes(original)
        for method in ('lstat', 'read_bytes'):
            with self.subTest(method=method), patch.object(Path, method, side_effect=PermissionError):
                self.assertEqual(library.choices(), {})
                with self.assertRaises(library.RouteUnavailable):
                    library.selected('材料甲')
                with self.assertRaises(library.RouteUnavailable):
                    library.select('材料乙', 'b'*64)
        self.assertEqual(self.choices_file.read_bytes(), original)

    def test_file_disappearing_after_stat_is_not_first_use(self):
        self.choices_file.write_bytes(b'{}')
        with patch.object(Path, 'read_bytes', side_effect=FileNotFoundError):
            with self.assertRaises(library.RouteUnavailable):
                library.selected('材料甲')
            with self.assertRaises(library.RouteUnavailable):
                library.select('材料甲', 'a'*64)

    def test_newer_selection_is_not_overwritten_during_save(self):
        library.select('材料乙', 'b'*64)
        write = library.atomic_write_bytes
        newer = library.encode({'材料乙': 'c'*64})

        def changed(path, data, **kw):
            self.choices_file.write_bytes(newer)
            return write(path, data, **kw)

        with patch.object(library, 'atomic_write_bytes', changed), self.assertRaisesRegex(
                library.RouteUnavailable, '已变动'):
            library.select('材料甲', 'a'*64)
        self.assertEqual(self.choices_file.read_bytes(), newer)
        self.assertFalse(list(self.root.glob('*.tmp')))

    def test_read_only_file_can_still_be_used_but_not_replaced(self):
        data = shared()
        library.save_shared(data)
        key = library.identity(data)
        library.select('材料甲', key)
        self.addCleanup(self.choices_file.chmod, stat.S_IWRITE | stat.S_IREAD)
        self.choices_file.chmod(stat.S_IREAD)
        self.assertEqual(library.selected('材料甲'), data)
        library.select('材料甲', key)  # 已选中，无需改写只读文件。
        with self.assertRaises(library.RouteUnavailable):
            library.select('材料甲', None)
        self.assertEqual(library.choices(), {'材料甲': key})

    def test_invalid_new_choice_does_not_damage_other_materials(self):
        library.select('材料乙', 'b'*64)
        for material, key in [(' ', 'a'*64), ('材料甲', ''), ('材料甲', 123), ('材料甲', 'z'*64)]:
            with self.subTest(material=material, key=key), self.assertRaises(library.RouteUnavailable):
                library.select(material, key)
        self.assertEqual(library.choices(), {'材料乙': 'b'*64})

    def test_install_can_keep_a_copy_without_activating_over_corrupt_choices(self):
        from src.tasks import GatherTask as ui
        data = shared()
        self.choices_file.write_bytes(b'{broken')
        library.save_shared(data)
        before = {ui.MODE: ui.JSON_MODE, ui.MATERIAL: '材料乙'}
        task = SimpleNamespace(config=before.copy(), config_type={ui.MATERIAL: {'options': ['材料甲']}},
                               executor=SimpleNamespace(onetime_tasks=[]), enabled=False, running=False,
                               show_routes=Mock())
        with self.assertRaisesRegex(library.RouteUnavailable, '工坊选用'):
            ui.GatherTask.choose_community_route(task, '材料甲', library.identity(data))
        self.assertEqual(self.choices_file.read_bytes(), b'{broken')
        self.assertEqual(task.config, before)
        task.show_routes.assert_not_called()
        self.assertEqual(len(library.for_material('材料甲')), 1)
