"""整个窗口只留一层玻璃：直接放在底上的框是玻璃卡片，框里的框、弹窗里的框都不是。"""
import os
import unittest
from importlib.util import find_spec
from unittest.mock import patch

from src import look

QT = find_spec('ok') and find_spec('PySide6')


@unittest.skipUnless(QT, '需要 OK 和 Qt')
class PlateTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
        from PySide6.QtWidgets import QApplication
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        from PySide6.QtWidgets import QHBoxLayout, QPlainTextEdit, QScrollArea, QStackedWidget, QVBoxLayout, QWidget
        from ok.ui.qt.kit.cards import Card
        from src.look import plates
        self.addCleanup(lambda: look._undo and look.uninstall())
        with patch.object(look, '_log'):
            self.assertTrue(look.install())
        self.plates, self.Card = plates, Card

        class Window(QWidget):
            def look_paint(self, _painter):
                pass

        self.win = win = Window()
        self.addCleanup(win.deleteLater)
        win.stack = QStackedWidget()
        QHBoxLayout(win).addWidget(win.stack)
        self.page, self.scroll, self.view = QWidget(), QScrollArea(), QWidget()
        self.scroll.setWidgetResizable(True)
        rows = QVBoxLayout(self.view)
        self.outer, self.inner, self.next = Card(), Card(), Card(look='inset')
        QVBoxLayout(self.outer).addWidget(self.inner)
        for card in (self.outer, self.next):
            card.setFixedHeight(240)
            rows.addWidget(card)
        self.scroll.setWidget(self.view)
        self.text = QPlainTextEdit()
        plates.box(self.text)
        page = QVBoxLayout(self.page)
        page.addWidget(self.scroll, 1)
        page.addWidget(self.text)
        win.stack.addWidget(self.page)
        win.resize(700, 520)
        win.show()
        self.app.processEvents()

    def drawn(self):
        """画一遍，记下每块玻璃画在哪。"""
        from src.look import glass
        seen = []
        with patch.object(glass, 'plate', lambda p, rect, kind, *_, **__: seen.append((rect.toRect(), kind))):
            self.win.grab()
        return seen

    def test_only_the_outermost_boxes_are_glass(self):
        self.assertEqual([bool(x.property('plate')) for x in (self.outer, self.next, self.text, self.inner)], [True, True, True, False])
        seen = self.drawn()
        self.assertEqual({kind for _, kind in seen}, {'card'})
        rects = [rect for rect, _ in seen]
        self.assertEqual(len(rects), 3)
        self.assertIn(self.outer.geometry(), rects)
        self.assertIn(self.next.geometry(), rects)
        self.assertFalse(self.outer.geometry().intersects(self.next.geometry()))

    def test_hidden_boxes_and_dialogs_are_left_alone(self):
        from PySide6.QtWidgets import QDialog, QVBoxLayout
        self.next.hide()
        self.assertEqual(len(self.drawn()), 2)
        dialog = QDialog(self.win)
        card = self.Card()
        QVBoxLayout(dialog).addWidget(card)
        dialog.show()
        self.addCleanup(dialog.close)
        self.app.processEvents()
        self.assertFalse(card.property('plate'))

    def test_a_box_moved_into_another_one_stops_being_glass(self):
        self.outer.layout().addWidget(self.next)
        self.next.show()
        self.app.processEvents()
        self.assertFalse(self.next.property('plate'))
        self.assertEqual(len(self.drawn()), 2)

    def test_edges_fade_only_towards_what_is_left(self):
        edges = {edge.side: edge for edge in self.view.look_canvas.edges}
        bar = self.scroll.verticalScrollBar()
        self.assertGreater(bar.maximum(), 40)
        self.assertEqual((edges['top'].left(), edges['bottom'].left()), (0, bar.maximum()))
        bar.setValue(bar.maximum())
        self.assertEqual((edges['top'].left(), edges['bottom'].left()), (bar.maximum(), 0))

    def test_rollback_gives_the_boxes_back(self):
        with patch.object(look, '_log'):
            look.uninstall()
        self.assertFalse(self.outer.property('plate'))
        self.assertFalse(hasattr(self.view, 'look_canvas'))
        self.assertEqual(self.drawn(), [])


if __name__ == '__main__':
    unittest.main()
