"""通过 Qt 队列把任务结果传给主线程，复用框架截图查看器。"""
from dataclasses import replace

from PySide6.QtCore import QObject, QTimer, Signal, Slot, Qt
from PySide6.QtGui import QImage
from src.daily import Observation
from src.daily_flow.failure import ResultView
from src.daily_flow.journal import is_pending_block
from src.overview import (PENDING_PAGE_TITLE, Overview, PendingPage, PendingWatch, attach_pending_entry,
                          confirming, show_blocked_prompt)
from PySide6.QtWidgets import QApplication, QDialog, QVBoxLayout, QPlainTextEdit
from ok.ui.qt.debug.diagnosis_page import ScreenshotView


class Preview(QObject):
    ready = Signal(object, object)
    blocked = Signal(str, str)

    def __init__(self, exit_event):
        super().__init__()
        self.dialog = None
        self.pending_page = None
        self.waiting = None
        self.ready.connect(self.show_result, Qt.ConnectionType.QueuedConnection)
        self.blocked.connect(self.show_blocked, Qt.ConnectionType.QueuedConnection)

    def on_show_main_window(self, window):
        QApplication.setWindowIcon(window.windowIcon())
        self.window = window
        self.dialog = None
        from ok import og
        from src.windows import install_auto_connect, install_game_start
        install_game_start(og.app)
        try:
            install_auto_connect()
        except Exception:
            pass
        try:
            from src import log_overlay
            log_overlay.install()
        except Exception:
            pass  # 日志小窗只是显示，装不上不影响启动
        self.pending_watch = PendingWatch(window)  # #68：有待核验记录时提示并给出只读入口
        # #143：主界面左侧常驻入口，关闭提示或重启后仍能找到。旧框架没有 add_page 时只保留其他入口。
        if callable(getattr(window, 'add_page', None)):
            page = PendingPage()
            try:
                window.add_page(page, 'alert', PENDING_PAGE_TITLE, 'run')
            except Exception:  # 入口页加不上时保留提示和结果窗口里的入口，不影响启动
                page.deleteLater()
            else:
                self.pending_page = page
                self.pending_watch.page = page
        from ok.core.events import communicate
        communicate.notification.connect(self._on_notification)

    def _on_notification(self, message, title=None, error=False, *_args, **_kwargs):
        """任务因待核验记录报错停止时，转到主线程弹出直达该笔记录的提示（#143）。只读。"""
        if error and is_pending_block(message):
            self.blocked.emit(message, title if isinstance(title, str) else '')

    @Slot(str, str)
    def show_blocked(self, message, title):
        result, self.waiting = self.waiting, None
        if result is None:
            show_blocked_prompt(message, task=title)
        elif show_blocked_prompt(message, task=title, result=result) is None and not confirming():
            self.show_result(None, replace(result, prompted=False))  # 记录已不在，提示不会出现

    def show_waiting(self):
        """受阻提示没有随后到达时，仍用结果窗口显示。"""
        if self.waiting is not None:
            result, self.waiting = self.waiting, None
            self.show_result(None, replace(result, prompted=False))

    @Slot(object, object)
    def show_result(self, frame, text):
        if isinstance(text, ResultView) and text.prompted:  # 详情放进紧接着的 #143 提示，不开第二个窗口（#149）
            self.waiting = text
            QTimer.singleShot(2000, self.show_waiting)
            return
        if self.dialog is not None:
            self.dialog.close()
        dialog = QDialog(self.window)
        self.dialog = dialog
        dialog.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        dialog.finished.connect(lambda _: setattr(self, 'dialog', None))
        layout = QVBoxLayout(dialog)
        if frame is not None:
            h, w = frame.shape[:2]
            view = ScreenshotView()
            fmt = QImage.Format.Format_BGR888 if frame.shape[2] == 3 else QImage.Format.Format_RGB32
            view.set_image(None, QImage(frame.data, w, h, frame.strides[0], fmt).copy())
            layout.addWidget(view, 3)
            dialog.setWindowTitle(f'截图预览 · {w} × {h}')
            screen = self.window.screen().availableGeometry()
            dialog.resize(min(960, int(screen.width() * .8)), min(660, int(screen.height() * .8)))
        else:
            dialog.setWindowTitle('OCR 识别结果')
            dialog.resize(560, 360)
        if isinstance(text, Observation):
            activity = isinstance(text, ResultView) and text.page != '一键日常'
            dialog.setWindowTitle(f'{text.page} · 执行结果' if activity else '日常总览 · ' + text.page)
            if activity:  # 独立活动停止后只提示，不抢游戏或玩家正在用的窗口焦点（#149）
                dialog.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
            if frame is None:
                screen = self.window.screen().availableGeometry()
                dialog.resize(min(900, int(screen.width()*.82)), min(580, int(screen.height()*.75)))
            result = Overview()
            result.show_observation(text)
            layout.addWidget(result, 3)
        elif text:
            if frame is None and text.startswith('城市地产 · 独立窗口'):
                dialog.setWindowTitle('自动地产 · 独立窗口验收')
            elif frame is None and text.startswith('城市地产 · 游戏窗口'):
                dialog.setWindowTitle('自动地产收益领取 · 执行结果')
            result = QPlainTextEdit()
            result.setReadOnly(True)
            result.setPlainText(text)
            layout.addWidget(result, 1)
        attach_pending_entry(layout)
        dialog.show()
