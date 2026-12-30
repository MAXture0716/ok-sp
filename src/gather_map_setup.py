"""自动采集的本机地图资料。只调用离线导入器，不启动任务。"""


def _blocked(task, *, in_job=False):
    from src import harvest_overlay, start_queue
    from src.daily_flow.window_lease import default_lease_manager

    if harvest_overlay.external_map is not None:
        return '请先关闭独立采集地图，再重新检查。'
    executor = task.executor
    if (task.running or task.paused or task.enabled or harvest_overlay.recording_session is not None
            or start_queue.onetime_active(executor) or default_lease_manager().held
            or executor.exclusive_owner is not None or (not in_job and executor.current_job is not None)):
        return '请先结束正在运行、暂停或排队的任务，再重新检查。'
    if not in_job:
        from ok import og
        from ok.ui.qt.tasks.tasks_page import start_pending
        controller = getattr(getattr(og, 'app', None), 'start_controller', None)
        if getattr(controller, 'starting', False) or start_pending(task):
            return '任务正在启动，请等任务结束后重新检查。'
    return ''


def _work(task, source, replace):
    # 进入 OK 的串行后台队列后再核对一次。此处不访问任何 Qt 控件。
    reason = _blocked(task, in_job=True)
    if reason:
        return None, 'busy', reason
    try:
        from tools import gather_resource
    except ImportError:
        return None, 'unavailable', '缺少本机地图导入工具，请检查助手安装包是否完整。'
    try:
        if source:
            data = gather_resource.install(source, local_only=True, replace=replace)
        else:
            data = gather_resource.status()
        return data, '', ''
    except gather_resource.GatherResourceError as error:
        return None, error.code, str(error)
    except Exception:
        return None, 'unavailable', '无法读取地图资料，请检查文件和访问权限。'


def _dialog(parent, task):
    from PySide6.QtCore import Qt, QTimer
    from PySide6.QtWidgets import (
        QCheckBox, QDialog, QFileDialog, QHBoxLayout, QLineEdit, QProgressBar, QVBoxLayout,
    )
    from ok.ui.qt.kit import Button, Label, theme
    from src.daily_flow.modules import atlas_points

    class Setup(QDialog):
        def __init__(self):
            super().__init__(parent)
            self.setWindowTitle('自动采集 · 地图资料')
            self.setWindowModality(Qt.ApplicationModal)
            self.resize(550, 365)
            self.installed = None
            self.pending = None
            self.importing = False
            self.poll = QTimer(self)
            self.poll.timeout.connect(self.collect)
            layout = QVBoxLayout(self)
            layout.setContentsMargins(22, 20, 22, 18)
            layout.setSpacing(12)
            title = QHBoxLayout()
            title.addWidget(Label('本机地图资料', 'display'), 1)
            self.check = Button('重新检查', 'refresh', size='small')
            self.check.clicked.connect(lambda: self.start(False))
            title.addWidget(self.check)
            layout.addLayout(title)
            self.summary = Label('', 'strong', word_wrap=True)
            self.summary.setTextFormat(Qt.PlainText)
            layout.addWidget(self.summary)
            layout.addWidget(Label(
                f'请选择以 {atlas_points.pack.SUPPORTED_VERSION} 结尾的版本文件夹，里面应包含地图、配置表和中文文本。'
                '导入只复制采集所需资料，不会上传文件或启动游戏。', 'secondary', word_wrap=True))
            row = QHBoxLayout()
            self.source = QLineEdit()
            self.source.setReadOnly(True)
            self.source.setPlaceholderText('尚未选择版本文件夹')
            row.addWidget(self.source, 1)
            self.pick = Button('选择文件夹')
            self.pick.clicked.connect(self.choose)
            row.addWidget(self.pick)
            layout.addLayout(row)
            self.consent = QCheckBox('我有权使用所选资料，确认仅在本机导入和使用')
            self.replace = QCheckBox('确认替换已安装的地图资料，保留已保存的路线')
            for box in (self.consent, self.replace):
                box.toggled.connect(self.sync)
                layout.addWidget(box)
            self.message = Label('', 'secondary', word_wrap=True)
            self.message.setTextFormat(Qt.PlainText)
            layout.addWidget(self.message, 1)
            self.progress = QProgressBar()
            self.progress.setRange(0, 0)
            self.progress.setFixedHeight(5)
            layout.addWidget(self.progress)
            buttons = QHBoxLayout()
            buttons.addStretch()
            self.dismiss = Button('关闭')
            self.dismiss.clicked.connect(self.reject)
            self.apply = Button('开始导入', variant='primary')
            self.apply.clicked.connect(lambda: self.start(True))
            buttons.addWidget(self.dismiss)
            buttons.addWidget(self.apply)
            layout.addLayout(buttons)
            theme.install(self)
            self.start(False)

        def sync(self):
            idle = self.pending is None
            ready = idle and self.installed is not None
            selected = ready and bool(self.source.text())
            self.check.setEnabled(idle)
            self.pick.setEnabled(ready)
            self.consent.setEnabled(selected)
            self.replace.setVisible(self.installed is True)
            self.replace.setEnabled(selected)
            self.apply.setText('替换并导入' if self.installed else '开始导入')
            self.apply.setEnabled(selected and self.consent.isChecked()
                                  and (not self.installed or self.replace.isChecked()))
            self.dismiss.setEnabled(idle or not self.importing)
            self.progress.setVisible(not idle)

        def choose(self):
            path = QFileDialog.getExistingDirectory(
                self, '选择本机地图资料的版本文件夹', '',
                QFileDialog.ShowDirsOnly | QFileDialog.DontResolveSymlinks)
            if path:
                self.source.setText(path)
                self.consent.setChecked(False)
                self.replace.setChecked(False)
                self.message.setText('校验通过后才会替换原资料。' if self.installed else '')
                self.sync()

        def start(self, importing):
            if self.pending is not None or (importing and not self.apply.isEnabled()):
                return
            source = self.source.text() if importing else ''
            replace = bool(importing and self.installed and self.replace.isChecked())
            self.consent.setChecked(False)
            self.replace.setChecked(False)
            reason = _blocked(task)
            if reason:
                self.installed = None
                self.message.setText(reason)
                self.sync()
                return
            self.importing = importing
            if not importing:
                self.installed = None
                self.summary.setText('正在检查已安装的地图资料…')
            self.message.setText('正在校验并导入，请勿退出助手。' if importing else '')
            try:
                job = task.executor.submit(lambda: _work(task, source, replace), name='采集地图资料')
            except Exception:
                self.installed = None
                self.summary.setText('暂时无法处理，请稍后重新检查。')
            else:
                self.pending = job.future
                self.destroyed.connect(job.future.cancel)
                self.poll.start(60)
            self.sync()

        def collect(self):
            if self.pending is None or not self.pending.done():
                return
            self.poll.stop()
            try:
                data, code, error = self.pending.result()
            except Exception:
                data, code, error = None, 'unavailable', '本次操作未完成，请重新检查。'
            self.pending = None
            if data:
                self.summary.setText(
                    f"已安装  ·  版本 {data['version']}\n"
                    f"{data['materials']} 种突破材料  ·  {data['ports']} 个传送入口"
                    f"（{data['ports_with_icon_template']} 个有图标）")
                self.installed = True
                if self.importing:
                    self.source.clear()
                    self.message.setText('导入完成。请重启助手更新材料列表，再录制或使用社区路线。')
                elif data['ports_without_icon_template']:
                    self.message.setText('部分入口缺少图标，这些入口暂时无法自动选择。')
            elif not self.importing and code == 'missing':
                self.installed = False
                self.summary.setText('尚未安装地图资料')
                self.message.setText('录制和使用社区采集路线前，需要先导入一次。')
            elif code in ('busy', 'unsafe', 'unavailable', 'exists', 'restore'):
                self.installed = None
                self.summary.setText('请重新检查地图资料')
                self.message.setText('已检测到其他资料，请重新检查后确认是否替换。' if code == 'exists' else error)
            elif self.importing:
                self.message.setText('导入失败。' + error)
            else:
                self.installed = True
                self.summary.setText('已安装的地图资料不可用')
                self.message.setText(error)
            self.sync()

        def reject(self):
            if self.pending is not None and self.importing:
                return
            self.poll.stop()
            super().reject()

    return Setup()


def open_setup(parent, task):
    from PySide6.QtCore import Qt
    dialog = _dialog(parent, task)
    dialog.setAttribute(Qt.WA_DeleteOnClose)
    dialog.exec()
