"""#386 用改动前的入口表核对两套界面、无界面启动和计划任务。"""
import importlib
import importlib.util
import json
import os
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch

import main
from src import task_registry as registry
from src.config import build_config

# 原版手动顺序。抽卡只在自己的页面，启动和保持取帧都不在列表。
MANUAL = ['DailyUnifiedTask', 'CombatTask', 'TrainingTask', 'CoffeeTask', 'CoffeeIdleTask',
          'VineTask', 'HotelTask', 'BountyTask', 'StreetHuntTask']
ASSIST = ['CombatAssist', 'AxisTask', 'StoryAssist', 'TravelAssist']
TOOLS = ['ConnectionCheckTask', 'PreviewTask', 'ScreenReadTask', 'DailyReadTask', 'DailyRoundTask',
         'SignInTask', 'MailReadTask', 'TrainingReadTask', 'DailyInspectionTask', 'EstateTask']
GROUPS = [('日常', ['DailyUnifiedTask']), ('角色培养', ['TrainingTask', 'HotelTask']),
          ('古董币获取', ['CoffeeTask', 'CoffeeIdleTask', 'VineTask', 'StreetHuntTask', 'BountyTask']),
          ('实时辅助', ['CombatTask', *ASSIST])]
# 参数、框架单次任务、常驻开关、旧编号从 1 起。空位必须拒绝，不能交给框架按位置启动。
# v0.0.37 起普通桌面 1 只登录。活动 2 原为红藤，加入速清后误指速清，按旧约定恢复红藤。
ROUTES = [
    ([], ['LauncherTask', *MANUAL, 'GachaTask'], ASSIST,
     ['LauncherTask', None, 'CoffeeTask', 'VineTask', None, 'CombatTask', 'TrainingTask', 'HotelTask']),
    (['--child-session'], [*MANUAL, 'GachaTask'], ASSIST,
     ['DailyUnifiedTask', None, 'CoffeeTask', 'VineTask', None, 'CombatTask', 'TrainingTask', 'HotelTask']),
    (['--combat'], ['CombatTask', 'GachaTask', 'LauncherTask'], [], ['CombatTask']),
    (['--activities'], ['CoffeeTask', 'CoffeeIdleTask', 'VineTask', 'GachaTask', 'LauncherTask'], [],
     ['CoffeeTask', 'VineTask', None]),
    (['--child-session', '--combat'], ['CombatTask', 'GachaTask'], [], ['CombatTask']),
    (['--child-session', '--activities'], ['CoffeeTask', 'CoffeeIdleTask', 'VineTask', 'GachaTask'], [],
     ['CoffeeTask', 'VineTask', None]),
    (['--tools'], TOOLS, [], TOOLS),
]


def start(args, exe=''):
    """停在交给框架的那一步，不连接设备。"""
    windows = SimpleNamespace(game_config=lambda: build_config('test.exe'),
                              connect_child_session=lambda: build_config('test.exe'),
                              choose=lambda tools: build_config('test.exe', diagnostics=tools))
    with (patch.dict(sys.modules, {'src.windows': windows, 'pyappify': SimpleNamespace(is_package_install=lambda: False)}),
          patch.dict(os.environ, OK_SP_GAME_EXE=exe), patch.object(os, 'chdir'),
          patch.object(sys, 'argv', ['main.py', *args]), patch.object(main, 'ensure_task_admin'),
          patch.object(main, 'create_app') as create):
        main.main()
        return create.call_args.args[0], sys.argv[1:]


class EntryTests(unittest.TestCase):
    def test_registration_and_effective_numbers(self):
        for flags, once, live, numbers in ROUTES:
            for mode in ([], ['--headless']) if '--child-session' not in flags else ([],):
                with self.subTest(flags=flags, mode=mode):
                    config, rest = start(flags + mode)
                    self.assertEqual(rest, mode)
                    self.assertEqual([n for _, n in config['onetime_tasks']], once)
                    self.assertEqual([n for _, n in config['trigger_tasks']], ['FramePumpTask', *live])
                    for number, target in enumerate(numbers, 1):
                        args = [*flags, *mode, '-t', str(number)]
                        if target is None:
                            with self.assertRaisesRegex(RuntimeError, '已移除'):
                                start(args)
                            continue
                        config, rest = start(args)
                        value = rest[-1]
                        names = [n for _, n in config['onetime_tasks']]
                        self.assertEqual(names[int(value) - 1] if value.isdecimal() else value, target, args)
                        self.assertEqual(names.count(target), 1)

    def test_diagnostic_environment_keeps_its_own_numbers(self):
        cfg, rest = start(['--headless', '--activities', '-t', '3'], exe='test.exe')
        self.assertEqual(rest, ['--headless', '-t', '3'])
        self.assertEqual([name for _, name in cfg['onetime_tasks']], TOOLS)
        self.assertEqual([name for _, name in cfg['trigger_tasks']], ['FramePumpTask'])

    def test_new_task_and_plugin_have_fallbacks(self):
        import runpy
        from src import config

        class SampleTask:
            pass

        class Plugin:
            pass

        sample, plugin = SampleTask(), Plugin()
        item = registry.Task('SampleTask', registry.MANUAL)
        with patch.dict(registry.TASKS, registry.index([item])):
            build = runpy.run_path(config.__file__)['build_config']
            cfg = build('test.exe')
            self.assertEqual(cfg['onetime_tasks'].count(['src.tasks.SampleTask', 'SampleTask']), 1)
            self.assertNotIn(list(item.entry), build('test.exe', diagnostics=True)['onetime_tasks'])
            self.assertEqual(registry.grouped([sample, plugin], []),
                             [('其他任务', [(sample, False), (plugin, False)])])
            self.assertEqual(registry.definition(sample).icon, 'dots')

    def test_bad_entries_name_the_task(self):
        task = registry.Task('SampleTask', registry.MANUAL)
        with self.assertRaisesRegex(ValueError, 'SampleTask'):
            registry.index([task, task])
        for other in (task._replace(kind='错别字'), task._replace(module='坏.路径'),
                      task._replace(mode='错别字'), task._replace(kind=registry.PAGE, number=3),
                      task._replace(number=2), task._replace(number=5),
                      task._replace(mode='activities', activity_number=3)):
            with self.subTest(other=other), self.assertRaisesRegex(ValueError, 'SampleTask'):
                registry.index([other])
        for name in ('MissingTask', 'GachaTask'):
            with self.assertRaisesRegex(ValueError, name):
                registry.manual(name)
        for fields in (dict(number=3), dict(old_name='旧任务'), dict(mode='activities', activity_number=2)):
            first = task._replace(**fields)
            with self.assertRaisesRegex(ValueError, 'NextTask.*SampleTask'):
                registry.index([first, first._replace(name='NextTask')])

    def test_registry_points_to_real_classes_without_importing_them(self):
        import ast
        for task in registry.TASKS.values():
            path, name = task.entry
            source = Path(main.__file__).parent.joinpath(*path.split('.')).with_suffix('.py')
            with self.subTest(task=name):
                classes = [node.name for node in ast.parse(source.read_bytes()).body if isinstance(node, ast.ClassDef)]
                self.assertEqual(classes.count(name), 1, path)

    def test_offline_import(self):
        import subprocess
        code = """
import sys
def block(event, args):
    blocked = ('ok', 'PySide6', 'src.look', 'src.tasks', 'src.windows')
    if event.startswith('socket.') or event == 'import' and args[0].startswith(blocked):
        raise RuntimeError(event)
sys.addaudithook(block)
import main
from src import task_registry as registry
from src.config import build_config
from src.task_registry import TASKS
main.register_tasks(build_config('test.exe'), activities=True)
"""
        subprocess.run([sys.executable, '-B', '-S', '-c', code], cwd=Path(main.__file__).parent, check=True)


@unittest.skipUnless(all(importlib.util.find_spec(n) for n in ('ok', 'numpy', 'PySide6')), '需要 OK 和 Qt')
class PageTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
        from PySide6.QtWidgets import QApplication
        cls.app = QApplication.instance() or QApplication([])

    def executor(self, flags):
        config, _ = start(flags)
        executor = SimpleNamespace(scene=None, current_task=None)
        for kind in ('onetime_tasks', 'trigger_tasks'):
            tasks = [getattr(importlib.import_module(path), name)(executor=executor, app=None)
                     for path, name in config[kind]]
            setattr(executor, kind, tasks)
        return executor

    def test_local_estate_replay_keeps_its_own_tasks(self):
        from src import estate_local
        # 本地工具的独立窗口只用回放任务。替掉回放目录和启动进程的步骤。
        with (patch.object(estate_local, 'PAGES', ()), patch.object(estate_local, '_title', ''),
              patch.object(estate_local, '_child', None), patch.object(estate_local, 'atexit'),
              patch.object(estate_local, 'subprocess'), patch.object(estate_local, 'sys', executable='test.exe')):
            config = estate_local.launch()
        self.assertEqual([n for _, n in config['onetime_tasks']], ['AutoEstateTask', 'EstateTask'])
        self.assertEqual([n for _, n in config['trigger_tasks']], ['FramePumpTask', *ASSIST])

    def test_headless_class_names_select_the_original_instances(self):
        from ok import OK
        app = object.__new__(OK)
        for flags, _, _, _ in ROUTES:
            if '--child-session' in flags:
                continue
            app.task_executor = executor = self.executor(flags)
            for live, tasks in ((False, executor.onetime_tasks), (True, executor.trigger_tasks)):
                for task in tasks:
                    path, name = registry.definition(task).entry
                    with self.subTest(flags=flags, name=name):
                        for value in (name, f'{path}.{name}'):
                            self.assertEqual(app.get_task(value), (task, live))

    def test_original_and_new_lists(self):
        from ok.ui.qt.tasks.tasks_page import visible_tasks
        from src.look.tasklist import TaskList
        view = TaskList(None)
        self.addCleanup(view.deleteLater)
        for flags, once, live, _ in ROUTES:
            with self.subTest(flags=flags):
                manual, triggers = visible_tasks(self.executor(flags))
                visible = [n for n in once if n not in ('GachaTask', 'LauncherTask')]
                self.assertEqual([type(t).__name__ for t in manual], visible)
                self.assertEqual([type(t).__name__ for t in triggers], live)
                view.rebuild(manual, triggers)
                groups = [('其他任务', TOOLS)] if flags == ['--tools'] else GROUPS
                expected = [(title, [n for n in names if n in visible + live]) for title, names in groups]
                self.assertEqual([(title, [type(r.task).__name__ for r in rows]) for title, rows in view.parts],
                                 [(title, names) for title, names in expected if names])
                self.assertEqual([r.task for r in view.rows if r.live], triggers)

    def test_task_page_uses_registered_icon_and_summary(self):
        from src.look import desk, tasklist

        class SampleTask:
            name, description, enabled = '样例', '任务说明', False

        task = SampleTask()
        view = tasklist.TaskList(None)
        self.addCleanup(view.deleteLater)
        item = registry.Task('SampleTask', registry.MANUAL)
        for entry, title, icon, note in [(item, '其他任务', 'dots', '任务说明'),
                                         (item._replace(group='日常', icon='star', summary='简述'), '日常', 'star', '简述')]:
            with patch.dict(registry.TASKS, registry.index([entry])):
                view.rebuild([task], [])
                view.rebuild([task], [])
                self.assertEqual([r.task for r in view.rows], [task])
                self.assertEqual((view.parts[0][0], tasklist.symbol_of(task), desk.summary(task)), (title, icon, note))

    def test_bad_setting_reference_names_the_task_and_key(self):
        from src.look.desk import setting_keys

        class SampleTask:
            pass

        for names, keys in [(['次数'], []), (['次数'], ['次数（场）', '次数（轮）']), (['次数', '次数'], ['次数'])]:
            with self.assertRaisesRegex(ValueError, 'SampleTask.*次数'):
                setting_keys(SampleTask(), names, keys)

    def test_layout_references_and_daily_defaults(self):
        from src.daily_flow import daily_order, extras
        from src.look import desk, tasklist
        from src.look.icons import SYMBOLS
        executor = self.executor([])
        tasks = {type(t).__name__: t for t in executor.onetime_tasks + executor.trigger_tasks}
        for name in MANUAL + ASSIST:
            task = tasks[name]
            task.config = dict(task.default_config)
            with self.subTest(name=name):
                self.assertIn(tasklist.symbol_of(task), SYMBOLS)
                self.assertNotEqual(tasklist.symbol_of(task), 'dots')
                self.assertTrue(desk.summary(task))
                advanced = [k for _, _, keys, _ in desk.groups(task) for k in keys]
                self.assertCountEqual(advanced, getattr(task, 'advanced_keys', ()))
        daily = tasks['DailyUnifiedTask']
        self.assertEqual(daily_order.DEFAULT, ('城市地产', '地产协助', '邮件', '自动历练', '每日送礼', '城中漫游/足迹',
                                               '侦探行令', '希尔伯特旅馆', '咖啡工坊', '速清空闲行程', '红藤秘弈', '自动刷狼人', '自动悬赏'))
        self.assertEqual([k for k in daily_order.DEFAULT if daily.default_config[k]], ['城市地产', '邮件', '城中漫游/足迹', '侦探行令'])
        after = desk.after_items(daily)
        self.assertEqual([row[0] for row in after], list(daily_order.EXTRAS.values()))
        for key, _, symbol, text, quick, full, other in after:
            self.assertIs(other, tasks[extras.TASKS[key]])
            self.assertEqual(symbol, tasklist.symbol_of(other))
            self.assertTrue(text(other, quick))
            self.assertEqual(full, desk.common(other))
            self.assertLessEqual(set(quick), other.default_config.keys())
        vine = tasks['VineTask']
        keys = next(keys for title, _, keys, _ in desk.groups(vine) if title == '换关和换人')
        self.assertNotIn('末关额外次数', desk.shown(vine, keys))
        vine.config['当前关为末关'] = True
        self.assertEqual(desk.shown(vine, keys).count('末关额外次数'), 1)

    def test_quick_and_full_fields_share_saved_config(self):
        from ok.util.config import Config
        from src.look import desk
        folder = self.enterContext(TemporaryDirectory())
        self.enterContext(patch.object(Config, 'config_folder', folder))
        path = Path(folder, 'CoffeeTask.json')
        path.write_text('{"领取次数": 3}', encoding='utf-8')
        executor = self.executor([])
        daily = executor.onetime_tasks[1]
        for task in executor.onetime_tasks:
            task.config = dict(task.default_config)
        coffee = next(t for t in executor.onetime_tasks if type(t).__name__ == 'CoffeeTask')
        coffee.load_config()
        *_, quick, full, owner = next(row for row in desk.after_items(daily) if row[0] == '咖啡工坊')
        self.assertIs(owner, coffee)
        line = desk.Field(owner, quick[0], 'line')
        card = desk.Field(coffee, full[0], 'card')
        self.addCleanup(line.deleteLater)
        self.addCleanup(card.deleteLater)
        self.assertEqual((line.control.value, card.control.value), (3, 3))
        line.control.turn(1)
        card.refresh()
        self.assertEqual(card.control.value, 4)
        card.control.turn(1)
        line.refresh()
        self.assertEqual(line.control.value, 5)
        self.assertEqual(json.loads(path.read_text(encoding='utf-8'))['领取次数'], 5)
