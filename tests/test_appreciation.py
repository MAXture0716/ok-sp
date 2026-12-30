"""微信赞赏是可关闭的本地图片弹窗，不切页面、不接触游戏。"""
import importlib.util
import os
from pathlib import Path
import unittest
from unittest.mock import patch


@unittest.skipUnless(all(importlib.util.find_spec(name) for name in ('PySide6', 'ok')), '需要 OK 和 Qt')
class AppreciationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
        from PySide6.QtWidgets import QApplication
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        from PySide6.QtWidgets import QWidget
        from ok.ui.qt.kit import Dialog, NavigationView
        from src import appreciation

        self.ui, self.dialog = appreciation, Dialog
        self.window = QWidget()
        self.addCleanup(self.window.deleteLater)
        self.addCleanup(self.window.close)
        self.window.resize(900, 560)
        self.nav = self.window.navigation = NavigationView(self.window)
        for title in ('任务', '日志', '待核验', '打轴', '抽卡', '路线编辑', '工坊', '设置', '关于'):
            self.nav.add_item(title, title, 'info', 'run', bottom=title in ('设置', '关于'))
        self.nav.set_current('任务')
        self.nav.resize(self.nav.width(), self.window.height())
        self.window.show()

    def dialogs(self):
        self.app.processEvents()
        return [d for d in self.window.findChildren(self.dialog) if d.isVisible()]

    def test_native_button_is_optional_and_reuses_readme_code(self):
        from PySide6.QtCore import Qt, QEvent
        from PySide6.QtGui import QKeyEvent
        from PySide6.QtWidgets import QLabel
        from ok.ui.qt.kit.navigation import NavItem

        with patch.object(Path, 'read_bytes', side_effect=AssertionError('不应在启动时加载赞赏码')):
            self.ui.install(self.window)
            self.ui.install(self.window)
        button, = self.nav.findChildren(NavItem, 'ok_sp_appreciation')
        self.nav.set_compact(True, animate=False)
        self.assertTrue(button.text_label.isHidden())
        self.assertFalse(self.dialogs())
        button.click()
        button.click()
        dialog, = self.dialogs()
        readme = (self.ui.CODE.parents[1] / 'README.md').read_text(encoding='utf-8')
        for value in (dialog.title_label.text(), dialog.message_label.text(), self.ui.CAPTION,
                      'docs/' + self.ui.CODE.name):
            self.assertIn(value, readme)
        picture, = [label for label in dialog.findChildren(QLabel) if label.accessibleName() == '微信赞赏码']
        self.assertFalse(picture.pixmap().isNull())
        self.assertTrue(dialog.rect().contains(dialog.panel.geometry()))
        self.assertEqual(dialog.ok_button.text(), '下次一定')
        self.app.sendEvent(dialog, QKeyEvent(QEvent.KeyPress, Qt.Key_Escape, Qt.NoModifier))
        self.assertFalse(self.dialogs())
        self.assertEqual(self.nav.current_key(), '任务')

    def test_compact_dock_button_preserves_page_and_stays_above_settings(self):
        from src.look import style
        from src.look.shell import Dock

        style.fill()
        self.addCleanup(style.restore)
        from types import SimpleNamespace
        page = SimpleNamespace(objectName=lambda: '任务')
        self.window._pages = {'任务': page}
        dock = Dock(self.window)
        dock.setParent(self.window)
        self.addCleanup(dock.hide)
        dock.sync()
        self.assertEqual(dock.keys['日常'], '任务')
        self.assertEqual(dock.now, '日常')
        self.assertNotIn('单做', dock.names)
        self.assertNotIn('辅助', dock.names)
        page.desk = SimpleNamespace(page=page, origin=None)
        dock.sync()
        self.assertEqual(dock.names, ['日常', '辅助', '打轴', '路线', '抽卡', '工坊', '设置'])
        dock.show()
        for height in (476, 716):
            dock.resize(84, height)
            self.app.processEvents()
            spots = dock.spots()
            self.assertGreater(dock.appreciation.y(), spots['工坊'].bottom())
            self.assertLess(dock.appreciation.geometry().bottom(), spots['设置'].top())
        dock.appreciation.click()
        dialog, = self.dialogs()
        dialog.ok_button.click()
        self.assertFalse(self.dialogs())
        self.assertEqual((dock.now, self.nav.current_key()), ('日常', '任务'))

    def test_missing_or_replaced_image_is_not_shown(self):
        from PySide6.QtWidgets import QLabel

        for other in ('missing.jpg', 'daily-ui.png'):
            with self.subTest(other=other), patch.object(self.ui, 'CODE', self.ui.CODE.with_name(other)):
                self.ui.show_appreciation(self.window)
                dialog, = self.dialogs()
                self.assertIn('暂时无法显示', dialog.message_label.text())
                self.assertFalse(any(w.accessibleName() == '微信赞赏码' for w in dialog.findChildren(QLabel)))
                dialog.ok_button.click()
                self.assertFalse(self.dialogs())
