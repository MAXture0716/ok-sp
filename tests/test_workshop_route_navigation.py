"""用离屏工坊窗口和模拟任务验证导航，不连接游戏或工坊服务。"""
from importlib.util import find_spec
import os
from types import SimpleNamespace
from unittest import TestCase, skipUnless
from unittest.mock import Mock, call, patch

from src import workshop_route_dialog as routes


class RouteAvailabilityTests(TestCase):
    def test_running_enabled_or_busy_refuses_configuration(self):
        task = SimpleNamespace(running=False, enabled=False, executor=object())
        with patch('src.start_queue.busy', return_value=False) as busy:
            routes.ensure_idle(task)
            busy.assert_called_once_with(task.executor)
            for running, enabled, occupied in [(True, False, False), (False, True, False), (False, False, True)]:
                task.running, task.enabled, busy.return_value = running, enabled, occupied
                with self.assertRaises(routes.library.RouteUnavailable):
                    routes.ensure_idle(task)


@skipUnless(find_spec('PySide6') and find_spec('ok'), '需要桌面框架')
class RouteNavigationTests(TestCase):
    def setUp(self):
        os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
        from PySide6.QtWidgets import QApplication, QWidget
        from ok.ui.qt.tasks import tasks_page

        self.app = QApplication.instance() or QApplication([])
        self.window = QWidget()
        self.addCleanup(self.window.deleteLater)
        self.page = self.window.tasks_page = SimpleNamespace(select_task=Mock())
        self.window.switch_to = Mock()
        self.parent = QWidget(self.window)
        self.task = SimpleNamespace(prepare_community_recording=Mock(), choose_community_route=Mock(),
                                    run=Mock(), config={'允许自动修改小地图锁定': False})
        self.controller = SimpleNamespace(starting=False)
        self.executor = SimpleNamespace(get_task_by_class_name=Mock(return_value=self.task))
        self.og = SimpleNamespace(executor=self.executor, app=SimpleNamespace(start_controller=self.controller))
        self.pending = self.enterContext(patch.object(tasks_page, 'start_pending', return_value=False))
        self.client = Mock()
        self.items = self.enterContext(patch.object(routes.library, 'library', return_value=[]))
        self.choices = self.enterContext(patch.object(routes.library, 'choices', return_value={}))
        self.select = self.enterContext(patch.object(routes.library, 'select'))
        self.enterContext(patch.object(routes.library, 'preview', return_value='材料甲，测试入口'))

    def dialog(self, *, supplied=False):
        dialog = routes.route_dialog(self.parent, task=self.task if supplied else None, client=self.client)
        self.addCleanup(dialog.deleteLater)
        self.addCleanup(dialog.hide)
        dialog.show()
        self.app.processEvents()
        return dialog

    @staticmethod
    def button(dialog, text):
        from PySide6.QtWidgets import QPushButton
        return next(b for b in dialog.findChildren(QPushButton) if b.text() == text)

    def click(self, dialog, text):
        import ok
        with patch.object(ok, 'og', self.og):
            self.button(dialog, text).click()
            self.app.processEvents()

    def assert_stayed(self, dialog, reason):
        from PySide6.QtWidgets import QLabel
        self.assertTrue(dialog.isVisible())
        self.assertTrue(any(reason in label.text() for label in dialog.findChildren(QLabel)))
        self.window.switch_to.assert_not_called()
        self.page.select_task.assert_not_called()

    def tearDown(self):
        self.task.run.assert_not_called()
        self.select.assert_not_called()
        self.assertEqual(self.task.config, {'允许自动修改小地图锁定': False})
        self.assertFalse(self.client.mock_calls)

    def test_empty_library_prepares_recording_then_opens_task(self):
        from PySide6.QtWidgets import QDialog, QLabel
        dialog = self.dialog()
        title = next(label for label in dialog.findChildren(QLabel) if label.text() == '路线库')
        record = self.button(dialog, '录制新路线')
        self.assertTrue(record.isVisible() and record.isEnabled())
        self.assertFalse(record.autoDefault())
        self.assertLess(title.geometry().right(), record.geometry().left())
        self.assertLessEqual(abs(title.geometry().center().y()-record.geometry().center().y()), 1)
        self.assertFalse(self.button(dialog, '分享路线').isEnabled())
        self.assertFalse(self.button(dialog, '导出 JSON').isEnabled())
        events = Mock()
        events.attach_mock(self.task.prepare_community_recording, 'prepare')
        events.attach_mock(self.window.switch_to, 'switch')
        events.attach_mock(self.page.select_task, 'select')
        self.click(dialog, '录制新路线')
        self.executor.get_task_by_class_name.assert_called_once_with('GatherTask')
        self.assertEqual(events.mock_calls, [call.prepare(), call.switch(self.page), call.select(self.task)])
        self.task.choose_community_route.assert_not_called()
        self.assertEqual(dialog.result(), QDialog.Accepted)

    def test_missing_task_and_task_rejection_keep_the_library_open(self):
        dialog = self.dialog()
        self.executor.get_task_by_class_name.return_value = None
        self.click(dialog, '录制新路线')
        self.assert_stayed(dialog, '自动采集')
        self.task.prepare_community_recording.assert_not_called()
        self.executor.get_task_by_class_name.return_value = self.task
        self.task.prepare_community_recording.side_effect = routes.library.RouteUnavailable('请先结束排队的任务')
        self.click(dialog, '录制新路线')
        self.assert_stayed(dialog, '请先结束排队的任务')
        self.task.prepare_community_recording.assert_called_once_with()

    def test_task_entry_resets_recording_only_and_preserves_player_choices(self):
        from src.tasks import GatherTask as ui
        initial = {ui.MODE: ui.JSON_MODE, ui.MATERIAL: '材料甲', ui.JSON_ROUTES: ['已选路线'],
                   ui.RECORD_CATEGORY: '材料乙', ui.SHORT: True, ui.minimap_lock.ALLOW: False}
        target = SimpleNamespace(running=False, enabled=False, executor=self.executor, config=initial.copy(),
                                 show_routes=Mock(), run=Mock())
        target.prepare_community_recording = ui.GatherTask.prepare_community_recording.__get__(target)
        self.executor.get_task_by_class_name.return_value = target
        dialog = self.dialog()
        with patch('src.start_queue.busy', return_value=True) as busy, patch('ok.core.events.communicate') as events:
            self.click(dialog, '录制新路线')
            self.assert_stayed(dialog, '正在运行或排队')
            self.assertEqual(target.config, initial)
            events.task.emit.assert_not_called()
            busy.return_value = False
            self.click(dialog, '录制新路线')
            events.task.emit.assert_called_once_with(target)
        self.assertEqual(target.config, initial | {ui.MODE: ui.GUIDE, ui.SHORT: False, ui.RECORD_CATEGORY: '通用路线'})
        target.run.assert_not_called()
        self.page.select_task.assert_called_once_with(target)

    def test_pending_task_blocks_recording_and_enabling(self):
        self.items.return_value = [('key', '社区', dict(material='材料甲', line_number=1))]
        dialog = self.dialog(supplied=True)
        for pending, starting in ((True, False), (False, True)):
            self.controller.starting = starting
            self.pending.return_value = pending
            for button in ('录制新路线', '启用并前往采集'):
                with self.subTest(button=button, pending=pending):
                    self.click(dialog, button)
                    self.assert_stayed(dialog, '正在启动')
        self.executor.get_task_by_class_name.assert_not_called()
        self.task.prepare_community_recording.assert_not_called()
        self.task.choose_community_route.assert_not_called()

    def test_recording_from_existing_selection_does_not_toggle_it(self):
        self.items.return_value = [('key', '本地', dict(material='材料甲', line_number=1))]
        self.choices.return_value = {'材料甲': 'key'}
        dialog = self.dialog(supplied=True)
        self.assertTrue(self.button(dialog, '取消启用').isEnabled())
        self.click(dialog, '录制新路线')
        self.task.prepare_community_recording.assert_called_once_with()
        self.task.choose_community_route.assert_not_called()
        self.executor.get_task_by_class_name.assert_not_called()
        self.page.select_task.assert_called_once_with(self.task)

    def test_original_activate_and_deactivate_navigation(self):
        self.items.return_value = [('key', '社区', dict(material='材料甲', line_number=1))]
        self.choices.return_value = {'材料甲': 'key'}
        dialog = self.dialog()
        self.click(dialog, '取消启用')
        self.task.choose_community_route.assert_called_once_with('材料甲', None)
        self.assertTrue(dialog.isVisible())
        self.window.switch_to.assert_not_called()
        self.choices.return_value = {}
        self.click(self.dialog(), '启用并前往采集')
        self.task.choose_community_route.assert_called_with('材料甲', 'key')
        self.task.prepare_community_recording.assert_not_called()
        self.page.select_task.assert_called_once_with(self.task)

    def test_close_without_selection_does_not_prepare_or_navigate(self):
        self.dialog().reject()
        self.task.prepare_community_recording.assert_not_called()
        self.window.switch_to.assert_not_called()
