"""离屏核对竖栏、没有专页的任务和键盘入口。"""
from importlib import import_module
import unittest
from unittest.mock import MagicMock, patch

from src import task_registry as registry
from src.look.motion import clock
from tests import test_look_desk as desk


@unittest.skipUnless(desk.QT, '需要 OK 和 Qt')
class EntryTests(unittest.TestCase):
    setUpClass = classmethod(desk.DeskTests.setUpClass.__func__)
    key = desk.DeskTests.key

    def setUp(self):
        desk.DeskTests.setUp(self)
        self.moves = False
        self.win.dock.pages = {'路线编辑': 'route'}

    def load(self, entries):
        executor = self.daily.executor
        tasks = []
        for module, name in entries:
            task = getattr(import_module(module), name)(executor=executor, app=None)
            task.load_config()
            task._enabled = False
            tasks.append(task)
        return tasks

    def test_other_after_route_without_duplicates(self):
        from src.tasks.HotelTask import HotelTask

        class PluginTask(HotelTask):
            pass

        executor = self.daily.executor
        plugin = PluginTask(executor=executor, app=None)
        plugin.load_config()
        routes = self.load([registry.manual(n).entry for n in ('GatherTask', 'HerdTask', 'WorkshopRouteTask')])
        executor.onetime_tasks.extend([*routes, plugin])
        self.page.refresh_tasks()
        self.desk.visit('路线')
        shelf = self.desk.shelf
        self.assertEqual([t.task for t in shelf.tiles], [routes[1], routes[0], None, plugin])
        tile = shelf.tiles[-1]
        self.assertIn(tile, shelf.others)
        self.assertIs(shelf.shop, routes[2])
        with patch.object(self.desk, 'play') as play:
            tile.click(tile.rect().topRight())
            play.assert_called_once_with(plugin)
        tile.click(tile.rect().center())
        self.assertIs(self.desk.task, plugin)

    def test_road_window_is_one_level_and_the_rest_is_in_the_menu(self):
        """「路线」的小窗不再往里套「全部设置」。少用的几项从右上角「…」进那一项自己的设置页。"""
        self.daily.executor.onetime_tasks.extend(self.load([registry.manual('HerdTask').entry]))
        self.page.refresh_tasks()
        self.desk.visit('路线')
        shelf = self.desk.shelf
        tile = next(t for t in shelf.tiles if type(t.task).__name__ == 'HerdTask')
        self.desk.open_sheet(shelf, tile, 0)
        clock.settle()
        self.assertIsNone(self.desk.sheet.all)
        self.assertNotIn('刷哪种材料', [field.key for field in self.desk.sheet.fields])
        self.desk.close_sheet(True)
        clock.settle()
        with patch.object(shelf, 'menu') as menu:
            shelf.more()
        dict(menu.call_args.args[1])['更多刷怪设置']()
        clock.settle()
        self.assertIs(self.desk.task, tile.task)
        self.assertIn('刷哪种材料', [field.key for field in self.desk.cards.body.fields])

    def mode(self, mode):
        executor = self.daily.executor
        executor.onetime_tasks = self.load(registry.entries(registry.MANUAL, mode))
        executor.trigger_tasks = []
        self.page.refresh_tasks()
        return executor.onetime_tasks

    def test_return_from_another_page(self):
        from src.look.shell import Dock
        win = self.win
        self.page.setObjectName('tasks')
        win._pages = {'tasks': self.page}
        win.navigation = nav = MagicMock()
        nav.keys.return_value = ['tasks']
        nav.item.return_value.text.return_value = '任务'
        win.stack = MagicMock()
        win.dock = dock = Dock(win)
        dock.setParent(win)
        for mode in ('combat', 'activities'):
            with self.subTest(mode=mode):
                tasks = self.mode(mode)
                nav.current_key.return_value = 'away'
                dock.sync()
                self.assertIn('任务', dock.names)
                self.assertNotIn('日常', dock.names)
                with patch.object(dock, 'go') as go:
                    dock.pick('任务')
                    go.assert_called_once_with('任务', 'tasks')
                nav.current_key.return_value = 'tasks'
                dock.sync()
                self.assertEqual(dock.now, '任务')
                self.assertIs(self.desk.task, tasks[0])
                self.desk.visit('路线')
                self.assertEqual([t.task for t in self.desk.shelf.tiles if t.task], tasks[1:])

    def test_daily_visit_without_daily(self):
        tasks = self.mode('combat')
        self.desk.visit('路线')
        self.desk.visit('日常')
        self.assertIs(self.desk.task, tasks[0])

    def tab_in(self, name):
        from PySide6.QtCore import Qt
        self.desk.visit(name)
        clock.settle()
        shelf = self.desk.shelf
        self.app.processEvents()
        previous = shelf.previousInFocusChain()
        while not previous.isVisible() or not previous.focusPolicy() & Qt.TabFocus or not previous.isEnabled():
            previous = previous.previousInFocusChain()
        previous.setFocus()
        self.key(previous, Qt.Key_Tab)
        self.assertTrue(shelf.hasFocus())
        self.assertIs(shelf.focus, shelf.tiles[0])
        return shelf

    def test_routes_without_editor_by_keyboard(self):
        from PySide6.QtCore import Qt
        route, = self.load([registry.manual('HerdTask').entry])
        self.daily.executor.onetime_tasks.append(route)
        self.page.refresh_tasks()
        shelf = self.tab_in('路线')
        self.key(shelf, Qt.Key_Right)
        with patch.object(self.desk, 'open_page') as opened:
            self.key(shelf, Qt.Key_Space)
            opened.assert_not_called()
        self.key(shelf, Qt.Key_Left)
        self.key(shelf, Qt.Key_Return)
        self.assertIs(self.desk.sheet.task, route)

    def test_helpers_by_keyboard(self):
        from PySide6.QtCore import Qt
        helper, = self.load([registry.TASKS['TravelAssist'].entry])
        self.daily.executor.trigger_tasks.append(helper)
        self.page.refresh_tasks()
        shelf = self.tab_in('辅助')
        self.key(shelf, Qt.Key_Down)
        with patch.object(self.desk, 'switch') as switch:
            self.key(shelf, Qt.Key_Space)
        switch.assert_called_once_with(helper, True)
        self.assertIsNone(self.desk.task)       # 快速传送只有开关，没有单独一页
