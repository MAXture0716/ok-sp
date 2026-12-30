"""离屏点真实导航、路线行、弹窗。只替换任务启动、外部资料和游戏返回。"""
from pathlib import Path
from unittest import TestCase, skipUnless
from unittest.mock import MagicMock, patch

from tests import test_look_desk as ui
from tests import test_look_entries as entries
from src.look.motion import clock


@skipUnless(ui.QT, '需要 OK 和 Qt')
class RouteClicks(TestCase):
    setUpClass = classmethod(ui.DeskTests.setUpClass.__func__)
    load = entries.EntryTests.load

    def setUp(self):
        from ok.util.config import Config
        from src import task_registry, workshop_routes
        from src.look.shell import Dock
        from src.look.desk import base
        ui.DeskTests.setUp(self)
        self.moves = False
        self.enterContext(patch.object(clock, 'timer', MagicMock()))
        self.library = self.enterContext(patch.object(workshop_routes, 'library', return_value=[]))
        self.started = self.enterContext(patch.object(base, 'start_task', side_effect=self.start))
        self.g, self.h, self.shop = self.load([task_registry.manual(n).entry for n in
                                              ('GatherTask', 'HerdTask', 'WorkshopRouteTask')])
        self.h.route_file = Path(Config.config_folder) / self.h.route_file.name
        self.daily.executor.onetime_tasks.extend([self.g, self.h, self.shop])
        self.page.refresh_tasks()
        w = self.win
        w.resize(1200, 800)
        self.page.setGeometry(w.rect().adjusted(114, 68, -20, -20))
        w.tasks_page = self.page
        w._pages = {'tasks': self.page}
        self.page.setObjectName('tasks')
        w.stack = MagicMock()
        w.stack.currentWidget.return_value = self.page
        w.navigation = MagicMock()
        w.navigation.keys.return_value = ['tasks']
        w.navigation.item.return_value.text.return_value = '任务'
        w.navigation.current_key.return_value = 'tasks'
        w.dock = Dock(w)
        w.dock.setParent(w)
        w.dock.resize(84, 710)
        w.dock.sync()
        w.dock.show()
        self.count = 0
        self.app.processEvents()
        clock.settle()

    def start(self, task, parent):
        task._enabled, task._paused = True, False

    def finish(self, task):
        task._enabled = False
        task._request = None
        self.desk.refresh()
        clock.settle()

    def tap(self, control, at=None):
        from PySide6.QtCore import QPointF
        self.assertTrue(control.isVisible() and control.isEnabled(), control)
        self.count += 1
        ui.DeskTests.click(self, control, at or QPointF(control.rect().center()))
        self.app.processEvents()
        clock.settle()

    def routes(self):
        self.count = 0
        self.tap(self.win.dock, self.win.dock.spots()['路线'].center())
        return self.desk.shelf

    def item(self, i=0, menu=None):
        from PySide6.QtCore import QPointF
        m = menu or self.desk.menu
        self.tap(m, QPointF(m.box.center().x(), m.box.top()+m.PAD+(i+.5)*m.ROW-m.slide.x))

    def tab(self, row, i):
        from PySide6.QtCore import QPointF
        bar = row.bar
        self.tap(bar, QPointF(sum(bar.edges[i:i+2])/2, 20))

    def add_hunt(self):
        from tests.test_herd_routes import road
        from src.daily_flow.modules.herd_routes import Routes
        Routes(self.h.route_file).add(road(怪物='女仆'))

    def add_gather(self):
        from tests.test_gather import road
        from src.daily_flow.modules.gather_routes import Routes
        files = Routes(self.g.route_file)
        files.saved['采集测试'] = road()
        files.save()
        self.g.config['采集路线'] = ['采集测试']
        self.g.show_routes()

    def test_existing(self):
        b = self.routes()
        self.assertEqual([t.name for t in b.tiles], ['刷怪物材料', '采集材料', '录一条新路'])
        self.tap(b.runs['hunt'].switch)
        self.started.assert_called_once_with(self.h, self.desk)
        self.assertEqual(self.count, 2)

    def test_record_hunt(self):
        self.record('hunt', self.h, self.add_hunt)

    def test_record_gather_and_next_day(self):
        self.record('gather', self.g, self.add_gather)
        self.finish(self.g)
        self.desk.visit('日常')
        clock.settle()
        tile = self.routes().runs['gather']
        self.assertEqual(tile.selected, self.g.route_rows()[0].key)
        self.tap(tile.switch)
        self.assertEqual(self.count, 2)
        self.assertEqual(self.g._request.keys, (tile.selected,))

    def record(self, kind, task, save):
        b = self.routes()
        if kind == 'hunt':
            self.tab(b.rec, 1)
        self.tap(b.rec.switch)
        if kind == 'gather':
            self.item()
        self.assertTrue(task._request.record)
        self.assertFalse(any(t.bar.isEnabled() for t in b.roads))
        self.assertFalse(any(t.switch.isEnabled() for t in b.runs.values()))
        save()
        task._saved = True
        self.finish(task)  # 游戏 F10，不算鼠标点击
        tile = b.runs[kind]
        self.assertIn('录好了', b.rec.say.text)
        self.assertEqual(tile.visible[1], tile.selected)
        self.tap(tile.switch)
        self.assertEqual(task._request.keys, (tile.selected,))
        self.assertEqual(self.count, 4)

    def test_one_hunt(self):
        self.add_hunt()
        tile = self.routes().runs['hunt']
        self.tab(tile, 1)
        self.tap(tile.switch)
        self.assertEqual(self.h._request.keys, (self.h.route_rows()[0].key,))
        self.assertEqual(self.count, 3)

    def test_preinstalled_workshop(self):
        from tests.test_workshop_community_routes import shared
        from src.workshop_routes import identity
        data = shared()
        key = identity(data)
        self.library.return_value = [(key, '社区', data)]
        tile = self.routes().runs['gather']
        self.tab(tile, 1)
        self.tap(tile.switch)
        self.assertEqual(self.g._request.keys, ('json:'+key,))
        self.assertEqual(self.count, 3)

    def test_keyboard_opens_selected_route_menu(self):
        from PySide6.QtCore import Qt
        self.add_gather()
        tile = self.routes().runs['gather']
        tile.bar.setFocus()
        ui.DeskTests.key(self, tile.bar, Qt.Key_Right)
        self.assertEqual(tile.selected, self.g.route_rows()[0].key)
        for key in (Qt.Key_Return, Qt.Key_Space, Qt.Key_Menu):
            ui.DeskTests.key(self, tile.bar, key)
            menu = self.desk.menu
            self.assertIsNotNone(menu)
            self.assertTrue(menu.opened)
            self.assertEqual([item[0] for item in menu.items], ['改名', '删除'])
            ui.DeskTests.key(self, menu, Qt.Key_Escape)
            clock.settle()
        ui.DeskTests.key(self, tile.bar, Qt.Key_Left)
        self.assertEqual(tile.selected, '')

    def test_recording_selection_waits_for_other_route_to_stop(self):
        b = self.routes()
        self.tap(b.rec.switch)
        self.item()
        self.add_gather()
        self.g._saved = True
        self.start(self.h, self.desk)
        self.finish(self.g)
        self.assertIs(b.active(), b.runs['hunt'])
        self.assertTrue(self.h.enabled)
        self.assertFalse(b.rec.switch.isEnabled())
        self.assertFalse(self.g.route_option('选中'))
        self.assertFalse(self.g.route_option('最近'))
        self.finish(self.h)
        key = self.g.route_rows()[0].key
        self.assertEqual(b.runs['gather'].selected, key)
        self.assertEqual(self.g.route_option('最近'), key)
        self.assertEqual(self.g.route_option('选中'), key)

    def test_rename_and_delete(self):
        from ok.ui.qt.kit import Dialog
        from PySide6.QtWidgets import QLineEdit
        self.add_gather()
        tile = self.routes().runs['gather']
        self.tab(tile, 1)

        def open_dialog(index):
            self.tab(tile, 1)
            self.item(index)
            return next(w for w in self.win.findChildren(Dialog) if w.isVisible())

        for name, reason in [('', '不能为空'), ('全部', '同名'), ('河边', '沿路')]:
            dialog = open_dialog(0)
            dialog.findChild(QLineEdit).setText(name)
            self.tap(dialog.ok_button)
            self.assertIn(reason, tile.say.text)
        self.assertEqual(self.g.route_rows()[0].name, '河边')
        dialog = open_dialog(1)
        self.assertTrue(self.g.route_rows())
        self.tap(dialog.ok_button)
        self.assertFalse(self.g.route_rows())
        self.assertFalse(tile.switch.isEnabled())

    def test_hide_and_restore(self):
        b = self.routes()
        tile = b.runs['hunt']
        self.tab(tile, 1)
        area = tile.selected
        self.tab(tile, 1)
        self.item(1)
        self.assertNotIn(area, tile.choices)
        self.assertFalse(any(r.area == area for r in self.h.route_rows()))
        self.tap(self.desk.dots)
        self.item(5)
        self.assertIn(area, tile.choices)
        self.assertEqual(len(self.h.route_rows()), 15)

    def test_workshop(self):
        from tests.test_workshop_community_routes import shared
        from src.workshop_routes import identity
        from PySide6.QtWidgets import QAbstractButton, QDialog
        data = shared()
        self.enterContext(patch('src.workshop_routes.catalog', return_value=({data['material']}, {data['destination']})))
        self.enterContext(patch('src.daily_flow.modules.atlas_points.selectable',
                                return_value={data['destination']: dict(x=10000, y=20000)}))
        self.enterContext(patch('src.daily_flow.modules.atlas_icons.has_template', return_value=True))
        key = identity(data)
        self.library.return_value = [(key, '社区', data)]
        b = self.routes()
        self.tap(self.desk.dots)
        with patch.object(QDialog, 'exec', QDialog.show):
            self.item()
        dialog = next(d for d in self.win.findChildren(QDialog) if '路线库' in d.windowTitle())
        use = next(btn for btn in dialog.findChildren(QAbstractButton) if '选用' in btn.text())
        self.tap(use)
        self.assertEqual(b.runs['gather'].selected, 'json:'+key)
        self.tap(b.runs['gather'].switch)
        self.assertEqual(self.g._request.keys, ('json:'+key,))
        self.assertEqual(self.count, 5)

    def import_map(self, trigger):
        from PySide6.QtWidgets import QFileDialog, QDialog
        job = MagicMock()
        job.future.result.return_value = (None, 'missing', '')
        self.daily.executor.submit.return_value = job
        with patch.object(QDialog, 'exec', QDialog.show), patch.object(QFileDialog, 'getExistingDirectory', return_value='示例'):
            trigger()
            setup = next(d for d in self.win.findChildren(QDialog) if '地图资料' in d.windowTitle())
            if setup.pending:
                setup.collect()
            self.tap(setup.pick)
            self.tap(setup.consent)
            job.future.result.return_value = (dict(version='示例', materials=1, ports=1, ports_with_icon_template=1,
                                                   ports_without_icon_template=0), '', '')
            self.tap(setup.apply)
            if setup.pending:
                setup.collect()
            self.assertTrue(setup.installed)
            self.tap(setup.dismiss)
        self.g.config_type['采集材料']['options'] = ['请选择材料', '材料甲']

    def test_material(self):
        b = self.routes()
        tile = b.runs['gather']
        self.tap(b, tile.rect().center())
        self.import_map(lambda: self.tap(self.desk.sheet.ask))
        before = self.count
        self.desk.visit('日常')
        clock.settle()
        b = self.routes()
        self.tap(b, b.runs['gather'].rect().center())
        self.tap(self.desk.sheet.ask)
        self.item()
        self.started.assert_called_once_with(self.g, self.desk)
        self.assertEqual(self.g.config['采集材料'], '材料甲')
        self.assertEqual(before + self.count, 11)
