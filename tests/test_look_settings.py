"""新界面的设置页：亮块和页面滑到点的那一段、半路能折返、自己去滚就让开、关了动画直接到位、还原以后照旧。离屏运行。"""
import ctypes
import importlib.util
import os
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import MagicMock, patch

if os.name == 'nt':
    ctypes.windll.kernel32.SetErrorMode(0x8007)

from src import look

QT = all(importlib.util.find_spec(name) for name in ('PySide6', 'ok', 'numpy'))


@unittest.skipUnless(QT, '需要 OK 和 Qt')
class SettingsCase(unittest.TestCase):
    """一个放着设置页的小窗口。时钟用手拨，不看这台电脑有没有关掉动画。"""

    @classmethod
    def setUpClass(cls):
        os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
        from PySide6.QtWidgets import QApplication
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        from ok import ConfigOption, og
        from ok.util.config import Config
        from ok.util.GlobalConfig import GlobalConfig
        from src.look import motion, settings
        self.enterContext(patch.object(Config, 'config_folder', self.enterContext(TemporaryDirectory())))
        options = [ConfigOption(f'第{n}组', {f'第{n}组开关': False, **{f'第{n}组第{i}项': True for i in range(4)}},
                                config_type={f'第{n}组开关': {'sub_configs': {True: [f'第{n}组第0项', f'第{n}组第1项']}}})
                   for n in range(5)]
        self.enterContext(patch.object(og, 'executor', MagicMock(global_config=GlobalConfig(options)), create=True))
        self.enterContext(patch.object(og, 'app', None, create=True))
        self.moves = True
        for module in (motion, settings):
            self.enterContext(patch.object(module, 'animations', lambda: self.moves))
        self.clock = motion.clock
        self.enterContext(patch.object(self.clock, 'manual', True))
        self.addCleanup(self.clock.settle)
        self.addCleanup(lambda: look._undo and look.uninstall())
        with patch.object(look, '_log'):
            self.assertTrue(look.install())
        self.page = self.open_page()
        self.bar, self.reel = self.page.scroll.verticalScrollBar(), self.page.reel

    def open_page(self):
        from ok.ui.qt.settings.settings_page import SettingsPage
        from PySide6.QtWidgets import QVBoxLayout, QWidget

        class Window(QWidget):
            def look_paint(self, _painter):
                pass

        self.win = win = Window()
        self.addCleanup(win.deleteLater)
        page = SettingsPage()
        layout = QVBoxLayout(win)
        layout.addWidget(page)
        win.resize(900, 420)
        win.show()
        self.app.processEvents()
        return page

    def step(self, seconds):
        for _ in range(round(seconds * 120)):
            self.clock.step(1 / 120)
        self.app.processEvents()

    def target(self, item):
        return min(self.bar.maximum(), item.target.y() - 8)


class SettingsLookTests(SettingsCase):
    def go(self, n):
        """从别处跳到第 n 组设置。"""
        self.page.scroll_to(self.page.anchors[n].target)

    def test_only_the_groups_are_left_on_the_page(self):
        self.assertTrue(self.page.anchors[0].parentWidget().isHidden())     # 各页已经排在「设置」左边那一列，里面不再套一列
        self.assertEqual(self.page.scroll.x(), 0)
        self.assertEqual(self.page.appearance_section.layout().itemAt(0).widget().text(), '外观')
        from src.look.settings import align
        align(self.page)
        self.win.resize(1700, 420)
        self.app.processEvents()
        self.assertLessEqual(self.page.appearance_section.width(), 860)     # 窗口再宽，一行也不拉长

    def test_page_glides_to_a_group_asked_for_elsewhere(self):
        item = self.page.anchors[3]
        self.go(3)
        self.assertEqual(self.bar.value(), 0)  # 还没走一步，什么都没跳
        self.step(.08)
        self.assertTrue(0 < self.bar.value() < self.target(item))
        self.step(2)
        self.assertEqual(self.bar.value(), self.target(item))
        self.assertTrue(self.reel.isHidden())
        self.assertFalse(self.clock.moving)

    def test_going_elsewhere_half_way_turns_round_without_a_jump(self):
        self.go(4)
        self.step(.1)
        before = self.bar.value()
        self.go(2)
        self.go(0)
        self.assertEqual(self.bar.value(), before)
        self.step(2)
        self.assertEqual(self.bar.value(), self.target(self.page.anchors[0]))
        self.assertFalse(self.clock.moving)

    def test_own_scrolling_takes_over_at_once(self):
        self.go(4)
        self.step(.1)
        self.bar.setValue(self.bar.value() + 30)
        at = self.bar.value()
        self.assertTrue(self.reel.isHidden())
        self.step(1)
        self.assertEqual(self.bar.value(), at)

    def test_everything_is_in_place_at_once_without_animations(self):
        self.moves = False
        self.go(3)
        self.assertEqual(self.bar.value(), self.target(self.page.anchors[3]))
        self.assertTrue(self.reel.isHidden())
        self.assertFalse(self.clock.moving)

    def test_page_goes_back_to_the_original_after_a_rollback(self):
        self.go(2)
        self.step(.05)
        with patch.object(look, '_log'):
            look.uninstall()
        self.assertTrue(self.reel.isHidden())
        self.assertFalse(self.page.anchors[0].parentWidget().isHidden())
        self.assertNotEqual(self.page.appearance_section.layout().itemAt(0).widget().text(), '外观')
        item = self.page.anchors[3]
        item.click()
        self.assertEqual(self.bar.value(), self.target(item))


if __name__ == '__main__':
    unittest.main()
