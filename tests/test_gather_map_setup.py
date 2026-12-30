"""地图资料弹窗只使用模拟执行器、模拟导入和离屏 Qt。"""
from concurrent.futures import ThreadPoolExecutor
from importlib.util import find_spec
import os
from pathlib import Path
import subprocess
import sys
from threading import Event, get_ident
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from src import gather_map_setup as setup
from tools import gather_resource as resources


class ImportTests(unittest.TestCase):
    def test_setup_import_needs_no_desktop_or_vision_packages(self):
        code = ("import sys; from src import gather_map_setup; "
                "assert not ({'ok', 'PySide6', 'numpy', 'cv2'} & set(sys.modules))")
        subprocess.run([sys.executable, '-B', '-S', '-c', code], check=True,
                       cwd=Path(__file__).resolve().parents[1], timeout=10)


@unittest.skipUnless(find_spec('PySide6') and find_spec('ok'), '需要桌面框架')
class SetupTests(unittest.TestCase):
    def setUp(self):
        os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
        from PySide6.QtWidgets import QApplication, QFileDialog
        from src import harvest_overlay
        self.app = QApplication.instance() or QApplication([])
        self.pool = self.enterContext(ThreadPoolExecutor(max_workers=1))
        self.executor = SimpleNamespace(
            current_job=None, current_task=None, exclusive_owner=None, onetime_tasks=[],
            submit=lambda fn, name: SimpleNamespace(future=self.pool.submit(fn)))
        self.task = SimpleNamespace(executor=self.executor, enabled=False, paused=False, running=False)
        self.executor.onetime_tasks.append(self.task)
        self.existing = dict(version='测试版本', materials=4, ports=10,
                             ports_with_icon_template=9, ports_without_icon_template=1)
        self.status = self.enterContext(patch.object(resources, 'status', return_value=self.existing))
        self.install = self.enterContext(patch.object(resources, 'install', return_value=self.existing))
        self.pick = self.enterContext(patch.object(QFileDialog, 'getExistingDirectory', return_value='模拟版本'))
        self.enterContext(patch.object(harvest_overlay, 'external_map', None))
        self.enterContext(patch.object(harvest_overlay, 'recording_session', None))

    def show(self):
        dialog = setup._dialog(None, self.task)
        self.addCleanup(dialog.deleteLater)
        self.addCleanup(dialog.hide)
        dialog.show()
        return dialog

    def finish(self, dialog):
        dialog.pending.result(5)
        dialog.collect()
        self.app.processEvents()

    def test_modal_entry_polls_result_and_does_not_import_on_open(self):
        from PySide6.QtCore import QTimer
        dialog = setup._dialog(None, self.task)
        summaries = []

        def received():
            if dialog.pending is None:
                summaries.append(dialog.summary.text())
                dialog.close()

        dialog.poll.timeout.connect(received)
        timeout = QTimer(dialog)
        timeout.timeout.connect(dialog.reject)
        timeout.start(5000)
        with patch.object(setup, '_dialog', return_value=dialog):
            setup.open_setup(None, self.task)
        self.assertEqual(len(summaries), 1)
        self.assertIn('测试版本', summaries[0])
        self.install.assert_not_called()

    def test_first_import_requires_new_consent_and_finishes_off_gui_thread(self):
        main = get_ident()

        def missing():
            self.assertNotEqual(main, get_ident())
            raise resources.GatherResourceError('missing', '模拟缺失')

        def install(*args, **kwargs):
            self.assertNotEqual(main, get_ident())
            return self.existing

        self.status.side_effect = missing
        self.install.side_effect = install
        dialog = self.show()
        self.finish(dialog)
        self.assertIn('尚未安装', dialog.summary.text())
        self.assertFalse(dialog.replace.isVisible())
        dialog.pick.click()
        dialog.apply.click()
        self.install.assert_not_called()
        dialog.consent.click()
        self.pick.return_value = '第二份模拟版本'
        dialog.pick.click()
        self.assertFalse(dialog.apply.isEnabled())
        dialog.consent.click()
        dialog.apply.click()
        dialog.apply.click()
        self.finish(dialog)
        self.install.assert_called_once_with('第二份模拟版本', local_only=True, replace=False)
        self.assertIn('重启', dialog.message.text())
        self.assertFalse(dialog.apply.isEnabled())

    def test_explicit_replace_and_close_during_import(self):
        gate = Event()
        self.addCleanup(gate.set)
        self.install.side_effect = lambda *a, **kw: gate.wait(5) and self.existing
        dialog = self.show()
        self.finish(dialog)
        self.assertIn('测试版本', dialog.summary.text())
        self.assertIn('缺少图标', dialog.message.text())
        dialog.pick.click()
        dialog.consent.click()
        self.assertFalse(dialog.apply.isEnabled())
        dialog.replace.click()
        dialog.apply.click()
        dialog.reject()
        dialog.close()
        self.assertTrue(dialog.isVisible())
        self.assertFalse(dialog.pick.isEnabled())
        gate.set()
        self.finish(dialog)
        self.install.assert_called_once_with('模拟版本', local_only=True, replace=True)
        dialog.close()
        self.assertFalse(dialog.isVisible())

    def test_task_or_map_in_use_blocks_write_and_rechecks_after_queueing(self):
        from src import harvest_overlay
        with patch.object(harvest_overlay, 'external_map', object()):
            dialog = self.show()
            self.assertFalse(dialog.pick.isEnabled())
            self.status.assert_not_called()
        dialog.check.click()
        self.finish(dialog)
        dialog.pick.click()
        dialog.consent.click()
        dialog.replace.click()
        gate = Event()
        self.addCleanup(gate.set)
        self.pool.submit(gate.wait, 5)
        dialog.apply.click()
        self.task.running = True
        gate.set()
        self.finish(dialog)
        self.install.assert_not_called()
        self.assertIn('任务', dialog.message.text())
        self.assertFalse(dialog.apply.isEnabled())

    def test_failed_replace_clears_both_confirmations_and_omits_private_errors(self):
        dialog = self.show()
        self.finish(dialog)
        dialog.pick.click()
        dialog.consent.click()
        dialog.replace.click()
        self.install.side_effect = OSError('private-path')
        dialog.apply.click()
        self.finish(dialog)
        self.assertNotIn('private-path', dialog.message.text())
        self.assertFalse(dialog.consent.isChecked() or dialog.replace.isChecked())
        self.assertFalse(dialog.apply.isEnabled())

    def test_status_may_finish_after_window_is_destroyed(self):
        from PySide6.QtCore import QCoreApplication, QEvent
        entered, gate = Event(), Event()
        self.addCleanup(gate.set)
        self.status.side_effect = lambda: entered.set() or gate.wait(5) and self.existing
        dialog = setup._dialog(None, self.task)
        dialog.show()
        pending = dialog.pending
        self.assertTrue(entered.wait(5))
        dialog.close()
        dialog.deleteLater()
        QCoreApplication.sendPostedEvents(None, QEvent.DeferredDelete)
        gate.set()
        pending.result(5)
        self.app.processEvents()
        self.install.assert_not_called()
