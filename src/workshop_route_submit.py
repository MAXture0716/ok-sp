"""作者确认投稿后才上传纯数据路线。"""


def submit_dialog(parent, client, route, size):
    from concurrent.futures import ThreadPoolExecutor
    from PySide6.QtCore import Qt, QTimer
    from PySide6.QtWidgets import QDialog, QHBoxLayout, QLineEdit, QPlainTextEdit, QVBoxLayout
    from ok.ui.qt.kit import Button, Label, theme
    from src import workshop_routes

    def find_original(code):
        if not code:
            if not client.token:
                raise workshop_routes.RouteUnavailable('请先到创意工坊登录 GitHub')
            from hashlib import sha256
            digest = sha256(workshop_routes.share_package(route)).hexdigest()
            items, _ = client.listing('mine')
            matches = [x.code for x in items if x.kind == workshop_routes.KIND
                       and (x.sha256 == digest or x.id == 'route-' + digest[:16])]
            if len(matches) != 1:
                raise workshop_routes.RouteUnavailable('未找到唯一的同内容投稿，请从「我的投稿」复制原分享码。')
            code = matches[0]
        return workshop_routes.original(client, code)

    class Submission(QDialog):
        def __init__(self):
            super().__init__(parent)
            self.setWindowTitle('分享路线')
            self.resize(570, 610)
            self.code = None
            self.pending = None
            self.poll = QTimer(self)
            self.poll.timeout.connect(self.finish)
            body = QVBoxLayout(self)
            body.setContentsMargins(22, 20, 22, 18)
            body.setSpacing(12)
            body.addWidget(Label('分享路线', 'title'))
            self.title_edit = QLineEdit()
            self.title_edit.setAccessibleName('路线标题')
            self.title_edit.setPlaceholderText('路线标题，例如「滨河公园沿河散步」')
            self.title_edit.setMaxLength(48)
            self.title_edit.setText(workshop_routes.title(route))
            body.addWidget(self.title_edit)
            preview = QPlainTextEdit()
            preview.setReadOnly(True)
            preview.setPlainText(workshop_routes.preview_shared(workshop_routes.shared.portable(route)))
            body.addWidget(preview)
            row = QHBoxLayout()
            self.original = QLineEdit()
            self.original.setAccessibleName('原分享码')
            self.original.setPlaceholderText('新作留空，更新填 SP-123')
            self.lookup = Button('查找原作', 'refresh', 'secondary', 'small')
            self.lookup.setToolTip('留空时只查找自己的同内容投稿，填分享码时读取原作版本和说明')
            self.lookup.clicked.connect(self.find)
            row.addWidget(self.original, 1)
            row.addWidget(self.lookup)
            body.addLayout(row)
            self.version = QLineEdit()
            self.version.setAccessibleName('投稿版本号')
            self.version.setPlaceholderText('版本号留空时，新作从 1.0.0 开始，更新自动递增')
            body.addWidget(self.version)
            self.notes = QPlainTextEdit()
            self.notes.setAccessibleName('路线说明')
            self.notes.setPlaceholderText('说明这条路线去哪里、需要提前解锁什么、沿途有哪些障碍。请勿填写个人信息。')
            self.notes.setMaximumHeight(86)
            body.addWidget(self.notes)
            self.changes = QPlainTextEdit()
            self.changes.setAccessibleName('更新说明')
            self.changes.setPlaceholderText('更新说明（可选，最多 500 字）')
            self.changes.setMaximumHeight(66)
            body.addWidget(self.changes)
            self.status = Label('', 'secondary', word_wrap=True)
            self.status.setTextFormat(Qt.PlainText)
            self.status.setText(f'分享文件 {size/1024:.1f} KiB。只提交路线说明、起点、路点与跳跃、冲刺动作。'
                                '审核通过后公开，不上传地图、截图或原始键鼠记录。')
            body.addWidget(self.status)
            buttons = QHBoxLayout()
            buttons.addStretch()
            self.cancel = Button('取消')
            self.send = Button('提交审核', 'share', 'primary')
            self.cancel.clicked.connect(self.reject)
            self.send.clicked.connect(self.submit)
            self.send.setEnabled(False)
            self.notes.textChanged.connect(self.changed)
            self.changes.textChanged.connect(self.changed)
            buttons.addWidget(self.cancel)
            buttons.addWidget(self.send)
            body.addLayout(buttons)
            theme.install(self)

        def changed(self):
            self.send.setEnabled(not self.pending and 1 <= len(self.notes.toPlainText().strip()) <= 1600
                                 and len(self.changes.toPlainText().strip()) <= 500)

        def busy(self, value):
            for widget in (self.lookup, self.cancel, self.send):
                widget.setEnabled(not value)
            for field in (self.title_edit, self.original, self.version, self.notes, self.changes):
                field.setReadOnly(value)
            if not value:
                self.changed()

        def find(self):
            if self.pending:
                return
            self.busy(True)
            self.finding = True
            self.status.setText('正在核对原作和版本…')
            self.pending = pool.submit(find_original, self.original.text().strip())
            self.poll.start(100)

        def submit(self):
            if self.pending:
                return
            self.busy(True)
            self.finding = False
            self.status.setText('正在提交审核，请稍候…')
            self.pending = pool.submit(workshop_routes.publish, client, route, self.notes.toPlainText(),
                                       code=self.original.text().strip(), version=self.version.text().strip(),
                                       notes=self.changes.toPlainText(), name=self.title_edit.text())
            self.poll.start(100)

        def finish(self):
            if not self.pending.done():
                return
            self.poll.stop()
            future, self.pending = self.pending, None
            self.busy(False)
            try:
                result = future.result()
                if self.finding:
                    if not self.title_edit.isModified():
                        self.title_edit.setText(result.name)
                    self.original.setText(result.code)
                    self.version.setText(workshop_routes.next_version(result.version))
                    if not self.notes.toPlainText().strip():
                        self.notes.setPlainText(result.description)
                    self.status.setText(f'将更新 {result.code}「{result.name}」，上一版为 {result.version}。请核对后提交。')
                    return
                self.code = result
            except ValueError as exc:
                self.status.setText(str(exc))
            except Exception:
                self.status.setText('无法核对原作，请检查登录和分享码。' if self.finding else
                                    '没有收到工坊确认，请先在「我的投稿」中核对结果，不要重复提交。')
            else:
                self.accept()
                return

        def reject(self):
            if not self.pending:
                super().reject()

        def closeEvent(self, event):
            if self.pending:
                event.ignore()
            else:
                super().closeEvent(event)

    pool = ThreadPoolExecutor(max_workers=1)
    dialog = Submission()
    try:
        dialog.exec()
        return dialog.code
    finally:
        pool.shutdown(wait=False, cancel_futures=True)
        dialog.deleteLater()
