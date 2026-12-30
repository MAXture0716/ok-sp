"""采集路线版本管理。网络请求只读，窗口关闭后放弃尚未确认的下载。"""
from src import workshop_route_versions as versions, workshop_routes as library
from src.workshop import version
from src.workshop_installed import RecordError


def selected_keys(task=None):
    """在卸载确认之后检查两类任务。运行、排队或启动时均不能移动副本。"""
    from ok import og
    from ok.ui.qt.tasks.tasks_page import start_pending
    from src import start_queue

    executor = getattr(og, 'executor', None) or getattr(task, 'executor', None)
    find = getattr(executor, 'get_task_by_class_name', None)
    controller = getattr(getattr(og, 'app', None), 'start_controller', None)
    if not callable(find):
        raise RecordError('无法核对任务状态，暂不卸载')
    tasks = []
    for candidate in (task, find('GatherTask'), find('WorkshopRouteTask')):
        if candidate is not None and all(t is not candidate for t in tasks):
            tasks.append(candidate)
    if not tasks or getattr(controller, 'starting', False) or start_queue.busy(executor):
        raise RecordError('请先停止正在运行或排队的任务，再卸载路线')
    chosen = set()
    for current in tasks:
        if current.enabled or current.running or start_pending(current):
            raise RecordError('任务正在启动或运行，暂不卸载')
        read = getattr(current, 'selected_route_keys', None)
        keys = read() if callable(read) else current.config.get('JSON路线', [])
        if not isinstance(keys, list) or not all(isinstance(k, str) for k in keys):
            raise RecordError('无法核对已勾选路线，暂不卸载')
        chosen.update(keys)
    return chosen


def manage_dialog(parent, client, *, task=None, focus_key=None):
    from concurrent.futures import ThreadPoolExecutor
    from PySide6.QtCore import QTimer, Qt
    from PySide6.QtWidgets import QDialog, QHBoxLayout, QLineEdit, QPlainTextEdit, QVBoxLayout
    from ok.ui.qt.kit import Button, ComboBox, Dialog, Label, theme

    page = QDialog(parent)
    page.setWindowTitle('已安装的采集路线')
    page.resize(610, 530)
    col = QVBoxLayout(page)
    col.setContentsMargins(20, 18, 20, 18)
    col.setSpacing(10)
    col.addWidget(Label('已安装的采集路线', 'title'))
    col.addWidget(Label('更新和回退均保留原文件。返回路线库后可手动启用，不会自动切换或开始采集。',
                        'secondary', word_wrap=True))
    saved = ComboBox()
    saved.setAccessibleName('本机已安装版本')
    remove = Button('卸载此版本', None, 'secondary', 'small')
    code = QLineEdit()
    code.setPlaceholderText('输入分享码 SP-123，查询可安装的历史版本')
    code.setAccessibleName('路线分享码')
    search = Button('检查版本', 'refresh', 'secondary', 'small')
    for field, action in ((saved, remove), (code, search)):
        row = QHBoxLayout()
        row.addWidget(field, 1)
        row.addWidget(action)
        col.addLayout(row)
    public = ComboBox()
    public.setAccessibleName('公开路线版本')
    col.addWidget(public)
    details = QPlainTextEdit()
    details.setReadOnly(True)
    details.setAccessibleName('路线版本详情')
    col.addWidget(details, 1)
    status = Label('', 'secondary', word_wrap=True)
    status.setTextFormat(Qt.PlainText)
    col.addWidget(status)
    actions = QHBoxLayout()
    close = Button('返回路线库')
    preview = Button('预览版本', None, 'secondary', 'small')
    save = Button('另存此版本', 'download', 'primary', 'small')
    for button in (remove, search, close, preview, save):
        button.setAutoDefault(False)
    actions.addWidget(close)
    actions.addStretch()
    actions.addWidget(preview)
    actions.addWidget(save)
    col.addLayout(actions)
    theme.install(page)
    pool = ThreadPoolExecutor(max_workers=1)
    timer = QTimer(page)
    installed, offered = [], []
    pending = ready = result = None

    def selection(combo, rows):
        i = combo.currentIndex()
        return rows[i] if 0 <= i < len(rows) else None

    def controls():
        for widget in (saved, code, search, public):
            widget.setEnabled(pending is None)
        remove.setEnabled(pending is None and selection(saved, installed) is not None)
        item = selection(public, offered)
        preview.setEnabled(pending is None and item is not None)
        save.setEnabled(pending is None and item is not None and ready == item)

    def show(*_):
        nonlocal ready
        ready = None
        current, item = selection(saved, installed), selection(public, offered)
        status.setText('')
        save.setText('另存此版本')
        if item:
            details.setPlainText(f'{item.code} · v{item.version} · @{item.author}\n{item.description}\n\n'
                                 f'更新说明\n{item.notes or "未填写"}\n\nSHA-256  {item.sha256}')
            if current and current.code == item.code:
                if version(item.version) > version(current.version):
                    save.setText('更新并另存')
                elif version(item.version) < version(current.version):
                    save.setText('回退到此版')
                else:
                    save.setText('定位此版本')
        elif current:
            details.setPlainText(f'{current.title} · @{current.author}\n{current.code} · v{current.version}\n'
                                 f'{current.origin}\n\n工坊 SHA-256  {current.digest}\n本地路线  {current.key}')
        else:
            details.setPlainText('暂无已登记版本。也可输入分享码，安装仍公开的版本。')
        controls()

    def clear(*_):
        offered.clear()
        public.clear()
        show()

    def change(*_):
        current = selection(saved, installed)
        code.setText(current.code if current else '')
        clear()

    def refresh():
        installed[:] = versions.records(client)
        saved.blockSignals(True)
        saved.clear()
        for item in installed:
            saved.addItem(f'{item.title} · {item.code} · v{item.version}')
        saved.setCurrentIndex(next((i for i, item in enumerate(installed) if item.key == focus_key), 0))
        saved.blockSignals(False)
        change()

    def start(operation):
        nonlocal pending
        if pending is not None:
            return
        item = selection(public, offered)
        if operation == 'query':
            clear()
            try:
                number = library.share_code(code.text())
            except library.RouteUnavailable as error:
                status.setText(str(error))
                return
            future = pool.submit(versions.public, client, number)
        elif item is None:
            return
        elif operation == 'preview':
            future = pool.submit(client.preview, item)
        elif ready == item:
            future = pool.submit(versions.download, client, item)
        else:
            return
        pending = operation, future, item
        controls()
        status.setText('正在核对工坊版本…')
        timer.start(80)

    def finish():
        nonlocal pending, ready, result
        if not pending or not pending[1].done():
            return
        timer.stop()
        operation, future, item = pending
        pending = None
        try:
            value = future.result()
            if operation == 'query':
                offered[:] = value
                for work in offered:
                    local = any(r.code == work.code and r.revision == work.revision for r in installed)
                    public.addItem(f'{work.name} · v{work.version}' + (' · 已保存' if local else ''))
                show()
                status.setText('请先预览要安装的版本。' if offered else '没有可用的公开版本，保留本机副本。')
            elif operation == 'preview':
                ready = item
                details.setPlainText(f'{item.code} · v{item.version} · @{item.author}\n\n{value}')
                status.setText('确认后将定位或另存这一版，不改变选用状态。')
            else:
                versions.remember(client, item, value)
                result = library.identity(value)
                page.accept()
        except (RecordError, library.RouteUnavailable) as error:
            ready = None
            status.setText(str(error))
        except Exception:
            ready = None
            status.setText('无法核对版本，请检查网络、分享码和本地地图后重试。')
        controls()

    def uninstall():
        row = selection(saved, installed)
        if not row or pending:
            return
        confirm = Dialog(page, f'卸载 {row.code} v{row.version}？',
                         '独立副本将移入本机「工坊备份」。手动导入或其他版本共用的文件会保留。',
                         ok_text='卸载', cancel_text='取消')
        try:
            if not confirm.exec():
                return
            backup = versions.uninstall(client, row, guard=lambda: selected_keys(task))
            refresh()
            status.setText('已移至本机备份。' if backup else '已移除安装记录，保留共用或手动导入的副本。')
        except (RecordError, library.RouteUnavailable) as error:
            status.setText(str(error))
        except Exception:
            status.setText('无法核对本地副本，请检查文件及选用状态。')
        finally:
            confirm.deleteLater()

    timer.timeout.connect(finish)
    saved.currentIndexChanged.connect(change)
    code.textEdited.connect(clear)
    public.currentIndexChanged.connect(show)
    close.clicked.connect(page.reject)
    remove.clicked.connect(uninstall)
    search.clicked.connect(lambda: start('query'))
    preview.clicked.connect(lambda: start('preview'))
    save.clicked.connect(lambda: start('save'))
    try:
        try:
            refresh()
        except (OSError, RecordError):
            for button in (save, remove, search, preview):
                button.setEnabled(False)
            code.setEnabled(False)
            status.setText('无法读取路线安装记录，请保留并检查「工坊版本.json」。')
        page.exec()
        return result
    finally:
        timer.stop()
        pool.shutdown(wait=False, cancel_futures=True)
        page.deleteLater()
