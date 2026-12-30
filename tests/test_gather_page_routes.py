"""路线页调用方回归。用原任务，替换窗口和移动，不连接游戏。"""
import json
from contextlib import nullcontext
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace as NS
from unittest import TestCase
from unittest.mock import Mock, patch

from src import workshop_routes as library
from src.daily_flow.modules import gather, gather_routes, herd, herd_routes, harvest_run
from src.tasks import GatherTask as ui, HerdTask as hunt
from tests.test_gather import road, SPOTS
from tests.test_herd_routes import road as monster


class Page(TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.executor = NS(scene=None, onetime_tasks=[], current_job=None, check_enabled=Mock())
        self.enterContext(patch('src.daily_flow.modules.harvest_materials.require_catalog', return_value=()))
        self.enterContext(patch.object(library, 'library', return_value=[]))
        self.enterContext(patch.object(ui, 'f10_down', return_value=False))
        self.enterContext(patch.object(ui, 'PlayerInput', nullcontext))
        self.enterContext(patch.object(ui.minimap_lock, 'prepare'))
        self.enterContext(patch('ok.ui.qt.tasks.tasks_page.start_task', lambda task, parent: task.run()))
        self.enterContext(patch.object(ui.CombatTask, 'run',
            lambda task: task.run_flow(NS(check=Mock()), NS(assert_valid=Mock()), NS(path=self.root/'pending.json'))))
        self.task = ui.GatherTask(self.executor, None)
        self.task.config = dict(self.task.default_config)
        self.task.route_file = self.root/gather_routes.FILE
        self.task.info_set = Mock()
        self.task.log_info = Mock()
        self.files = gather_routes.Routes(self.task.route_file)

    def test_legacy_names_do_not_rewrite_files_or_selections(self):
        old = f'{SPOTS[1]} 2026-12-27 12:34:56'
        self.files.saved[old] = road(SPOTS[1])
        self.files.save()
        raw = self.files.path.read_bytes()
        t = self.task
        t.config[gather.ROADS] = [old]
        row, = t.route_rows()
        self.assertEqual((row.name, row.area, row.source), ('丰草区 1', '丰草区', '自己录的'))
        self.assertTrue(row.checked and row.seconds > 0 and row.points)
        t.rename_route(row.key, '河边')
        self.assertEqual(t.route_rows()[0].name, '河边')
        self.assertEqual(self.files.path.read_bytes(), raw)
        self.assertEqual(t.config[gather.ROADS], [old])
        t.delete_route(row.key)
        self.assertFalse(t.route_rows())
        self.assertFalse(t.config[gather.ROADS])

    def test_wolves_grouped_and_builtin_cannot_be_edited(self):
        t = hunt.HerdTask(self.executor, None)
        t.config = dict(t.default_config)
        t.route_file = self.root/herd_routes.FILE
        rows = t.route_rows()
        self.assertEqual(len({r.key for r in rows}), 15)
        self.assertGreater(len({r.area for r in rows}), 1)
        for row in rows:
            self.assertTrue(row.area.endswith('区') and row.points and row.seconds > 0)
            self.assertEqual((row.name, row.monster, row.source), ('狼人 · '+row.area, '狼人', '自带的'))
        with self.assertRaises(ValueError):
            t.delete_route(rows[0].key)
        herd_routes.Routes(t.route_file).add(monster(怪物='女仆'))
        mine = t.route_rows()[0]
        t.rename_route(mine.key, '花房')
        self.assertEqual(t.route_rows()[0].name, '花房')
        t.delete_route(mine.key)
        self.assertEqual(len(t.route_rows()), 15)

    def test_monster_task_consumes_request_once_even_on_failure(self):
        t = hunt.HerdTask(self.executor, None)
        t.config = dict(t.default_config)
        t.route_file = self.root/herd_routes.FILE
        t.info_set = Mock()
        self.enterContext(patch.object(hunt, 'PlayerInput', nullcontext))
        only = t.route_rows()[1]
        saved = deepcopy(t.config)
        seen = []

        def capture(run):
            seen.append(run.only)
            return '打了 0 处 0 只，没读到掉落'

        with patch.object(herd.HerdRun, 'run', capture):
            t.run_only([only.key])
            t.run()
        self.assertEqual(seen, [[herd_routes.BUILTIN[1]], None])
        self.assertEqual(t.config, saved)
        with patch.object(herd.HerdRun, 'run', side_effect=RuntimeError('无法到达')):
            with self.assertRaisesRegex(RuntimeError, '无法到达'):
                t.record_one()
        self.assertFalse(t.config[herd.RECORD])
        self.assertIn('没存下来', str(t.info_set.call_args_list))

    def test_cancel_before_launch_does_not_leak_into_next_run(self):
        t = self.task
        with patch('ok.ui.qt.tasks.tasks_page.start_task', return_value=None):
            t.record_one(next(iter(t.record_starts())))
        with patch.object(t, '_run') as normal, patch.object(ui, 'route_input') as context:
            context.return_value.__enter__.return_value = (None, None)
            t.config.update({ui.MODE: ui.AUTO, ui.MATERIAL: '材料'})
            with patch('src.daily_flow.modules.harvest_materials.require_catalog', return_value=('材料',)):
                t.run()
            normal.assert_called_once_with(ui.AUTO, None, None)

    def test_cancel_pending_launch_and_reject_stale_road_before_input(self):
        from ok.core.events import communicate
        t = self.task
        self.files.saved['甲'] = road()
        self.files.save()
        row, = t.route_rows()
        with (patch('ok.ui.qt.tasks.tasks_page.start_task'),
              patch('ok.ui.qt.tasks.tasks_page.start_pending', return_value=False) as pending,
              patch.object(t, '_idle_routes')):
            pending.return_value = True
            t.run_only(row.key)
            self.assertIsNotNone(t._request)
            pending.return_value = False
            communicate.task.emit(t)
            self.assertIsNone(t._request)
            pending.return_value = True
            t.run_only(row.key)
            self.files.saved['甲'] = road(SPOTS[1])
            self.files.save()
            pending.return_value = False
            with self.assertRaises(ValueError):
                t.run()
            self.assertIsNone(t._request)
            ui.minimap_lock.prepare.assert_not_called()
            communicate.task.emit(t)

    def test_record_once_selects_only_after_save(self):
        t = self.task
        starts = t.record_starts()
        self.assertEqual(len(starts), len(SPOTS))
        self.assertEqual(len(set(starts.values())), len(starts))
        self.assertNotIn('蜡尸', ''.join(starts.values()))
        start = next(k for k, name in starts.items() if name.startswith('丰草区'))
        with (patch.object(gather.GatherRun, 'land', return_value=(None, None)),
              patch.object(gather.GatherRun, 'take', return_value=(
                  road()['轨迹'], NS(total={}), 12, False)) as take):
            t.record_one(start)
            self.assertFalse(t.config[gather.RECORD])
            row, = t.route_rows()
            self.assertTrue(row.checked)
            self.assertEqual(row.name, '丰草区 1')
            take.side_effect = RuntimeError('定位中断')
            with self.assertRaisesRegex(RuntimeError, '定位中断'):
                t.record_one(start)
        self.assertFalse(t.config[gather.RECORD])
        self.assertIn('没存下来', str(t.info_set.call_args_list))
        self.assertEqual(len(t.route_rows()), 1)
        with patch.object(gather.GatherRun, 'run', return_value='走完') as play:
            t.run_checked()
            play.assert_called_once()

    def test_deleting_a_json_route_keeps_the_rest_runnable_after_a_restart(self):
        """删掉一条工坊格式的录制，跑图顺序里也要去掉它。留着的话「全部」会把剩下的几条一起当成失效，一条都不跑。"""
        from src.tasks.WorkshopRouteTask import ORDER, WorkshopRouteTask
        data = dict(destination='福荣区 · 1', duration_ms=1000, points=[[0, 0]])
        saved = {'甲': data, '乙': data}
        library.library.side_effect = lambda: [(key, '本地', dict(d)) for key, d in saved.items()]
        shop = WorkshopRouteTask(self.executor, None)
        shop.config = {ORDER: ['甲', '乙']}
        shop.selected_route_keys = lambda: list(shop.config[ORDER])
        self.executor.onetime_tasks.append(shop)
        self.task.config[ui.JSON_ROUTES] = ['甲', '乙']
        def remove(key, aliases):
            saved.pop(key)
            return set(aliases)

        with patch.object(ui.page, 'remove_local_json', side_effect=remove), patch('ok.core.events.communicate.task'):
            self.task.delete_route('json:甲')
        self.assertEqual((shop.config[ORDER], self.task.config[ui.JSON_ROUTES]), (['乙'], ['乙']))
        again = ui.GatherTask(self.executor, None)
        again.config, again.route_file = dict(self.task.config), self.task.route_file
        with patch.object(again, '_launch') as launch:
            again.run_checked(shop)
        self.assertEqual(launch.call_args.args[0].keys, ('json:乙',))

    def local_choice(self):
        self.enterContext(patch.object(library.routes, 'ROOT', self.root))
        self.enterContext(patch.object(library, 'checked', lambda data: data))
        data = dict(version=1, origin={}, checks=[], points=[[0, 0], [0, 1], [0, 4]],
                    material='白砂', destination='福荣区 · 1', line_number=1)
        path = library.routes.folder(1)/'轨迹.json'
        path.parent.mkdir()
        path.write_bytes(library.encode(data))
        key = library.identity(data)
        library.select('白砂', key)
        library.select('小罐螺', 'a'*64)
        library.library.side_effect = lambda: [(key, '本地', data)] if path.exists() else []
        return path, key, data

    def test_deleted_local_route_only_clears_missing_material_choices(self):
        path, key, data = self.local_choice()
        self.task.delete_route('json:' + key)
        self.assertEqual(library.choices(strict=True), {'小罐螺': 'a'*64})
        self.assertIsNone(library.selected('白砂'))
        self.assertEqual(path.with_name(f'已删除-{key}.bak').read_bytes(), library.encode(data))

    def test_delete_keeps_a_workshop_copy_selected(self):
        path, key, data = self.local_choice()
        library.library.side_effect = lambda: [(key, '本地' if path.exists() else '社区', data)]
        self.task.delete_route('json:' + key)
        self.assertFalse(path.exists())
        self.assertEqual(library.selected('白砂'), data)

    def test_choice_write_failure_restores_the_recording(self):
        path, key, data = self.local_choice()
        with patch.object(library, 'atomic_write_bytes', side_effect=OSError), self.assertRaises(library.RouteUnavailable):
            self.task.delete_route('json:' + key)
        self.assertEqual(path.read_bytes(), library.encode(data))
        self.assertEqual(library.selected('白砂'), data)

    def test_changed_selection_reports_how_to_reselect(self):
        from src.daily_flow.failure import known_cause
        with self.assertRaises(ValueError) as raised:
            ui.page.resolve([], ['old'])
        self.assertIsNotNone(known_cause(str(raised.exception)))

    def test_deleting_an_old_recording_does_not_renumber_the_others(self):
        """没写编号的旧录制按排在前面几条来编号。删掉第一条以后，后面几条还得是原来那几条，原文件也不改。"""
        self.enterContext(patch.object(library.routes, 'ROOT', self.root))
        self.enterContext(patch.object(library, 'checked', lambda data: data))
        files = []
        for slot in (1, 2, 3):
            path = library.routes.folder(slot)/'轨迹.json'
            path.parent.mkdir()
            path.write_text(json.dumps({'version': 1, 'origin': {}, 'checks': [], 'points': [[0, 0], [0, slot], [0, 4]],
                                        'material': '白砂', 'destination': '福荣区 · 1'}), encoding='utf-8')
            files.append((path, path.read_bytes()))
        keys = [library.identity(data) for data in library.local()]
        for gone in (0, 1):
            ui.page.remove_local_json(keys[gone])
            self.assertEqual([library.identity(data) for data in library.local()], keys[gone+1:])
        self.assertEqual(files[2][0].read_bytes(), files[2][1])
        self.assertEqual(library.next_number('白砂'), 4)

    def test_mixed_batch_and_one_shot(self):
        t = self.task
        self.files.saved = {'甲': road(), '乙': road(SPOTS[1])}
        self.files.save()
        data = dict(destination='图钉 · 教堂南区 · 门 · 1', points=[[0, 0], [0, 2], [0, 4]],
                    material='材料', map_version=1)
        self.enterContext(patch.object(library, 'library', return_value=[
            (key, '社区', dict(data, line_number=i)) for i, key in enumerate('abc', 1)]))
        t.config.update({gather.ROADS: ['乙'], gather.ROUNDS: 2, ui.JSON_ROUTES: ['a'],
                         ui.MATERIAL: '别的材料', ui.MODE: ui.AUTO})
        workshop = NS(selected_route_keys=lambda: ['b', 'a'])
        saved = deepcopy(t.config)
        rows = [r for r in t.route_rows(workshop) if r.checked]
        self.assertEqual([r.source for r in rows], ['自己录的', '工坊装的', '工坊装的'])
        log = []

        def patrol(run, files):
            self.assertEqual(run.rounds, 1)
            log.append(run.chosen[0][1]['巡逻点'])
            return '走完'

        def replay(task, native, lease, session, selected, wait):
            log.extend(d['line_number'] for d in selected)

        with (patch.object(gather.GatherRun, 'run', patrol), patch.object(harvest_run, 'Run'),
              patch.object(ui, 'replay_routes', replay)):
            t.run_checked(workshop)
            self.assertEqual(log, [str(SPOTS[1]), 2, 1]*2)
            log.clear()
            t.run_checked(workshop, order=[rows[i].key for i in (1, 0, 2)])
            self.assertEqual(log, [2, str(SPOTS[1]), 1]*2)
            log.clear()
            with self.assertRaises(ValueError):
                t.run_checked(workshop, order=[rows[0].key])
            with self.assertRaises(ValueError):
                t.run_checked(NS(selected_route_keys=lambda: ['失效']))
            self.assertFalse(log)
            t.run_only([rows[2].key, rows[0].key])
            self.assertEqual(log, [1, str(SPOTS[1])])
            log.clear()
            with self.assertRaises(ValueError):
                t.run_only([rows[0].key, '失效'])
            self.assertFalse(log)
        self.assertEqual(t.config, saved)
