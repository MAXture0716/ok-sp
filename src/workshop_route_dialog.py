"""创意工坊内的本地、社区采集路线。"""
from pathlib import Path

from src import workshop_routes as library

INSTALL_ROUTE = '安装并前往跑图'
INSTALL_HINT = '安装后「跑图」会选中这一条，替换当前跑图顺序。已有文件保留，点「运行」才会出发。'


def ensure_idle(task):
    """录制和选用路线前，都不能改动正在运行或排队的任务。"""
    from src import start_queue

    if task.running or task.enabled or start_queue.busy(task.executor):
        raise library.RouteUnavailable('请先结束正在运行或排队的任务，再录制或选用路线')


def gather_task(task=None):
    from ok import og
    from ok.ui.qt.tasks.tasks_page import start_pending
    find = getattr(getattr(og, 'executor', None), 'get_task_by_class_name', None)
    if task is None and find:
        task = find('GatherTask')
    if task is None:
        raise library.RouteUnavailable('请先在任务页启用自动采集功能。')
    controller = getattr(getattr(og, 'app', None), 'start_controller', None)
    if start_pending(task) or getattr(controller, 'starting', False):
        raise library.RouteUnavailable('任务正在启动，请稍后再试。')
    return task


def go_to_task(window, target, close=None, *, route=None):
    if close:
        close()
    if window is not None and getattr(window, 'tasks_page', None) is not None:
        dock = getattr(window, 'dock', None)
        if route and dock and '路线' in dock.keys and dock.desk():
            dock.pick('路线')
            shelf = dock.desk().shelf
            if shelf and shelf.select_download(route):
                return
        window.switch_to(window.tasks_page)
        window.tasks_page.select_task(target)


def runner(task=None):
    """新版任务和旧版单独的采集入口可以各自运行，不互相覆盖选择。"""
    if callable(getattr(type(task), 'selected_route_keys', None)):
        return task
    from ok import og
    find = getattr(getattr(og, 'executor', None), 'get_task_by_class_name', None)
    target = find('WorkshopRouteTask') if find else None
    return target if callable(getattr(type(target), 'selected_route_keys', None)) else None


def install_target(window, task=None):
    target = gather_task(runner(task) or task)
    ensure_idle(target)
    if getattr(window, 'tasks_page', None) is None:
        raise library.RouteUnavailable('请先打开任务页，或仅保存到路线库。')
    return target


class InstallWatch:
    """一次快捷安装期间，即使任务刚排队又取消，也不替玩家改选路线。"""

    def __init__(self, owner, window, task=None):
        from ok.core.events import communicate

        self.target = install_target(window, task)
        self.changed = False
        self.signal = communicate.task
        self.destroyed = owner.destroyed.connect(self.close)
        self.signal.connect(self.note)

    def note(self, task):
        # OK 在待启动、排队和结束时均发 task。事件到达界面时任务可能已停止。
        if task is self.target or any(t is task for t in getattr(self.target.executor, 'onetime_tasks', ())):
            self.changed = True

    def close(self):
        from PySide6.QtCore import QObject

        if self.destroyed is not None:
            self.signal.disconnect(self.note)
            QObject.disconnect(self.destroyed)
            self.destroyed = None


def download_for_use(client, item):
    """文件校验通过只代表下载的是预览版。选用前还要确认该版本仍在发布。"""
    from src.workshop_installed import require_current

    data = library.download(client, item)
    require_current(client, item)
    return data


def use_download(window, material, key, *, watch, task=None, close=None):
    """只在界面线程重新确认并选用刚保存的副本。"""
    target = install_target(window, task)
    if watch.changed or target is not watch.target:
        raise library.RouteUnavailable('下载期间任务状态有变化，请在采集路线库中手动启用。')
    target.choose_community_route(material, key)
    go_to_task(window, target, close, route=key)


def activate_route(task, material, key, *, material_field, mode_field, auto_mode):
    """在保存前重新核对任务和本地路线，仅更新选用状态与任务页。"""
    from ok.core.events import communicate

    ensure_idle(task)
    if material not in task.config_type[material_field]['options']:
        raise library.RouteUnavailable('请先导入本机地图资料并重启助手')
    if key is not None and not any(digest == key for digest, _, _ in library.for_material(material)):
        raise library.RouteUnavailable('本地路线有变化，请重新打开路线库')
    library.select(material, key)
    if key is not None:
        task.config[material_field] = material
        task.config[mode_field] = auto_mode
    elif task.config[mode_field] == auto_mode and task.config[material_field] == material:
        task.config[material_field] = '请选择材料'
    task.show_routes()
    communicate.task.emit(task)


def route_dialog(parent, action='local', *, task=None, client=None, focus_key=None):
    from PySide6.QtCore import QTimer, Qt
    from PySide6.QtWidgets import QLineEdit, QDialog, QFileDialog, QHBoxLayout, QPlainTextEdit, QVBoxLayout
    from ok.ui.qt.kit import Button, ComboBox, Label, theme
    from concurrent.futures import ThreadPoolExecutor
    from src.workshop_cloud import Client
    if client is None:
        client = Client(previews={(library.KIND,library.SCHEMA):library.preview_shared})
    dialog = QDialog(parent)
    window = parent.window() if parent else None
    dialog.setWindowTitle('创意工坊 · 路线库')
    dialog.resize(720,500)
    layout = QVBoxLayout(dialog)
    layout.setContentsMargins(22,20,22,18)
    layout.setSpacing(12)
    heading = QHBoxLayout()
    heading.addWidget(Label('路线库', 'display'))
    heading.addStretch()
    record = Button('录制新路线', 'plus', 'secondary', 'small')
    record.setAutoDefault(False)
    record.setToolTip('前往手动录制设置，默认录制通用路线')
    manage = Button('管理已安装', 'download', 'secondary', 'small')
    manage.setAutoDefault(False)
    heading.addWidget(manage)
    heading.addWidget(record)
    layout.addLayout(heading)
    layout.addWidget(Label('工坊路线可直接选到「跑图」。需要连跑多条时，在跑图任务里点「选择路线」排序。','secondary',word_wrap=True))
    combo = ComboBox()
    combo.setAccessibleName('选择采集路线')
    layout.addWidget(combo)
    details = QPlainTextEdit()
    details.setReadOnly(True)
    details.setPlaceholderText('暂无路线。点「录制新路线」前往任务页，也可以导入社区路线。')
    from src.workshop_route_chart import chart
    diagram = chart(dialog)
    row = QHBoxLayout()
    row.addWidget(diagram, 2)
    row.addWidget(details, 3)
    layout.addLayout(row, 1)
    status = Label('','secondary',word_wrap=True)
    layout.addWidget(status)
    bar = QHBoxLayout()
    load = Button('导入 JSON','download','secondary','small')
    export = Button('导出 JSON',None,'secondary','small')
    publish = Button('分享路线','share','secondary','small')
    use = Button('启用此路线',None,'primary','small')
    cloud = Button('工坊下载','globe','secondary','small')
    bar.addWidget(cloud)
    bar.addWidget(load)
    bar.addWidget(export)
    bar.addWidget(publish)
    bar.addStretch()
    bar.addWidget(use)
    layout.addLayout(bar)
    items = []

    def browse():
        from src.workshop_installed import RecordError

        page = QDialog(dialog)
        page.setWindowTitle('工坊下载 · 路线')
        page.resize(540,390)
        col = QVBoxLayout(page)
        top = QHBoxLayout()
        code = QLineEdit()
        code.setPlaceholderText('可输入分享码 SP-123，留空查看公开路线')
        search = Button('查询','refresh','secondary','small')
        top.addWidget(code,1)
        top.addWidget(search)
        col.addLayout(top)
        results = ComboBox()
        col.addWidget(results)
        preview = QPlainTextEdit()
        preview.setReadOnly(True)
        preview.setAccessibleName('采集路线预览')
        preview.setPlaceholderText('选择作品后点「预览路线」，核对材料、起点和动作。')
        col.addWidget(preview, 1)
        message = Label('','secondary',word_wrap=True)
        message.setTextFormat(Qt.PlainText)
        col.addWidget(message)
        actions = QHBoxLayout()
        actions.addStretch()
        fetch = Button('仅保存','download','secondary','small')
        fetch.setToolTip('只保存到路线库，不改变已选路线')
        use_route = Button('预览路线',None,'primary','small')
        use_route.setAutoDefault(False)
        actions.addWidget(fetch)
        actions.addWidget(use_route)
        col.addLayout(actions)
        theme.install(page)
        works = []
        pool = ThreadPoolExecutor(max_workers=1)
        timer = QTimer(page)
        future = None
        operation = None
        previewed = None
        pending_item = None
        watch = None

        def reset_preview(*_):
            nonlocal previewed
            previewed = None
            preview.clear()
            use_route.setText('预览路线')
            use_route.setToolTip('')
            message.clear()

        def busy(value):
            for widget in (search, code, results):
                widget.setEnabled(not value)
            for widget in (fetch, use_route):
                widget.setEnabled(not value and 0 <= results.currentIndex() < len(works))

        def start(action, job):
            nonlocal future, operation
            if timer.isActive():
                return
            operation = action
            busy(True)
            message.setText('正在连接创意工坊…')
            future = pool.submit(job)
            timer.start(80)

        def query():
            text = code.text().strip().upper().removeprefix('SP-')
            works.clear()
            results.clear()
            reset_preview()
            busy(False)
            if text and not (text.isascii() and text.isdecimal() and len(text)<=12):
                message.setText('请输入数字分享码，例如 SP-123')
                return
            if text and int(text) <= 0:
                message.setText('请输入有效的分享码')
                return
            start('query', lambda: library.online(client, text))

        def get(quick):
            nonlocal watch, pending_item
            if timer.isActive() or not 0 <= results.currentIndex() < len(works):
                return
            item = works[results.currentIndex()]
            pending_item = item
            if quick and previewed != item:
                return start('preview', lambda: (item, client.preview(item)))
            if quick:
                try:
                    watch = InstallWatch(page, window, task)
                except library.RouteUnavailable as exc:
                    message.setText(str(exc))
                    return
                start('use', lambda: download_for_use(client, item))
            else:
                start('save', lambda: library.download(client, item))

        def completed():
            nonlocal previewed, watch
            if not future.done():
                return
            timer.stop()
            try:
                data = future.result()
                if operation == 'query':
                    works[:] = data
                    for work in works:
                        results.addItem(f'{work.name} · @{work.author} · {work.code}')
                    message.setText(f'共 {len(works)} 条可下载路线。' if works else
                                    '没有可用的采集路线。可以换一个分享码，或返回导入作者给你的 JSON。')
                elif operation == 'preview':
                    item, text = data
                    if results.currentIndex() >= 0 and works[results.currentIndex()] == item:
                        previewed = item
                        preview.setPlainText(text)
                        use_route.setText(INSTALL_ROUTE)
                        use_route.setToolTip(INSTALL_HINT)
                        message.setText(INSTALL_HINT)
                else:
                    from src.workshop_route_versions import remember
                    remember(client, pending_item, data)
                    key = library.identity(data)
                    refresh(key)
                    status.setText('已下载并校验。确认起点和动作后可启用。')
                    page.accept()
                    if operation == 'use':
                        try:
                            use_download(window, data['material'], key, watch=watch, task=task, close=dialog.accept)
                        except library.RouteUnavailable as exc:
                            status.setText('路线已保存，暂未启用。' + str(exc))
                        except (OSError, ValueError):
                            status.setText('路线已保存，未能选用，请检查本地路线文件。')
            except (library.RouteUnavailable, RecordError) as exc:
                reset_preview()
                message.setText(str(exc))
            except Exception:
                reset_preview()
                message.setText('未能下载或校验作品，请检查网络、分享码和路线版本。')
            finally:
                if watch:
                    watch.close()
                    watch = None
            busy(False)

        timer.timeout.connect(completed)
        results.currentIndexChanged.connect(reset_preview)
        search.clicked.connect(query)
        fetch.clicked.connect(lambda: get(False))
        use_route.clicked.connect(lambda: get(True))
        query()
        try:
            page.exec()
        finally:
            if watch:
                watch.close()
            timer.stop()
            pool.shutdown(wait=False,cancel_futures=True)
            page.deleteLater()

    playback = {}

    def playback_keys():
        playback.clear()
        if not items or not runner(task):
            return
        for key, source, data in items:
            if 'map_version' in data:
                playback[key] = key
            elif source == '本地':
                try:
                    portable = library.local_route(data)
                    if portable is not None:
                        playback[key] = library.identity(portable)
                except (ValueError, KeyError, TypeError, OSError, RuntimeError):
                    continue  # 老录制仍然能从原采集入口选择。

    def installed():
        from src.workshop_route_manage import manage_dialog
        key = items[combo.currentIndex()][0] if 0 <= combo.currentIndex() < len(items) else None
        chosen = manage_dialog(dialog, client, task=runner(task) or task, focus_key=key)
        refresh(chosen or key)

    def show(index):
        valid = 0 <= index < len(items)
        export.setEnabled(valid)
        use.setEnabled(valid)
        publish.setEnabled(valid and items[index][1]=='本地')
        if not valid:
            diagram.display(None)
            details.clear()
            status.setText('录制时按 F7 保存路线，按 F10 停止。')
            return
        key,_,data = items[index]
        diagram.display(data)
        details.setPlainText(library.preview(data))
        target = runner(task) if key in playback else None
        if target:
            enabled = playback[key] in target.selected_route_keys()
            use.setText('从跑图移除' if enabled else '选用并前往跑图')
            status.setText('已加入跑图，移除只改变跑图顺序，文件会保留。' if enabled else
                           '选用后跑图只安排这一条，原文件和自动采集设置保留。')
            return
        enabled = library.choices().get(data['material'])==key
        use.setText('取消启用' if enabled else '启用并前往采集')
        status.setText('这条路线已启用。取消启用不会删除文件。' if enabled else
                       '启用后替换该材料原来的选择，保留原路线文件。')

    def refresh(key=None):
        items[:] = sorted(library.library(),key=lambda v:(v[2]['material'],v[2]['line_number'],v[1]))
        from src.workshop_route_versions import titles
        names = titles()
        playback_keys()
        selected = library.choices() if any(d not in playback for d, _, _ in items) else {}
        combo.blockSignals(True)
        combo.clear()
        index = 0
        for i,(digest,source,data) in enumerate(items):
            target = runner(task) if digest in playback else None
            active = playback[digest] in target.selected_route_keys() if target else selected.get(data['material'])==digest
            text = names.get(digest, library.title(data))+'    '+source
            if source=='社区' and sum(library.title(v[2])==library.title(data) for v in items)>1:
                text += ' '+digest[:6]
            combo.addItem(text+('    已启用' if active else ''))
            if digest==key or (not key and active):
                index = i
        combo.setCurrentIndex(index if items else -1)
        combo.blockSignals(False)
        show(combo.currentIndex())

    def new_recording():
        target = gather_task(None if callable(getattr(type(task), 'selected_route_keys', None)) else task)
        target.prepare_community_recording()
        go_to_task(window, target, dialog.accept)

    def toggle():
        key,_,data = items[combo.currentIndex()]
        name = data['material']
        player = runner(task) if key in playback else None
        if player:
            target = install_target(window, player)
            key = playback[key]
            if key in target.selected_route_keys():
                target.remove_route(key)
                return refresh(items[combo.currentIndex()][0])
            target.choose_community_route(name, key)
            return go_to_task(window, target, dialog.accept, route=key)
        target = gather_task(None if callable(getattr(type(task), 'selected_route_keys', None)) else task)
        active = library.choices().get(name)==key
        target.choose_community_route(name, None if active else key)
        if not active:
            go_to_task(window, target, dialog.accept, route=key)
            return
        refresh(key)

    def import_json():
        path,_ = QFileDialog.getOpenFileName(dialog,'导入采集路线','','路线文件 (*.json)')
        if path:
            data = library.read(path)
            library.save(data)
            refresh(library.identity(data))
            status.setText('已导入或已有相同路线。当前启用状态未改变。')

    def export_json():
        data = items[combo.currentIndex()][2]
        payload = library.share_package(data)
        path,_ = QFileDialog.getSaveFileName(dialog,'导出采集路线',library.title(data)+'.json','路线文件 (*.json)')
        if path:
            dest = Path(path)
            if dest.exists() and dest.resolve().is_relative_to(library.routes.ROOT.resolve()):
                raise ValueError('请选择其他文件名，避免覆盖原路线')
            library.routes._save(dest,payload)
            status.setText('已导出纯数据路线，不含定位图片。可发给其他人导入。')

    def submit():
        _,source,data = items[combo.currentIndex()]
        if source != '本地':
            return
        if not client.token:
            status.setText('请先在创意工坊登录 GitHub，也可以导出 JSON 后在工坊网站投稿。')
            return
        raw = library.share_package(data)
        from src.workshop_route_submit import submit_dialog
        code = submit_dialog(dialog, client, data, len(raw))
        if code:
            status.setText(f'已提交审核，分享码 {code}。通过审核后其他玩家即可下载。')
            status.setTextInteractionFlags(Qt.TextSelectableByMouse)

    def attempt(fn,*args):
        try:
            fn(*args)
        except library.RouteUnavailable as exc:
            status.setText(str(exc))
        except (OSError,ValueError,RuntimeError,RecursionError):
            status.setText('操作失败，请检查路线格式、地图版本和文件权限。')

    combo.currentIndexChanged.connect(lambda i:attempt(show,i))
    record.clicked.connect(lambda:attempt(new_recording))
    manage.clicked.connect(lambda:attempt(installed))
    cloud.clicked.connect(lambda:attempt(browse))
    load.clicked.connect(lambda:attempt(import_json))
    export.clicked.connect(lambda:attempt(export_json))
    publish.clicked.connect(lambda:attempt(submit))
    use.clicked.connect(lambda:attempt(toggle))
    theme.install(dialog)
    attempt(refresh, focus_key)
    if action in ('import','cloud'):
        QTimer.singleShot(0,dialog,lambda:attempt(browse if action=='cloud' else import_json))
    return dialog


def json_route_dialog(parent, material, selected=()):
    """「用JSON采集」为当前材料多选本地或社区路线。返回摘要列表，取消返回 None。"""
    from PySide6.QtCore import Qt
    from PySide6.QtWidgets import (
        QDialog, QHBoxLayout, QListWidget, QListWidgetItem, QPlainTextEdit, QVBoxLayout,
    )
    from ok.ui.qt.kit import Button, Label, theme
    dialog = QDialog(parent)
    dialog.setWindowTitle('用JSON采集 · 选择路线')
    dialog.resize(620, 500)
    layout = QVBoxLayout(dialog)
    layout.setContentsMargins(22, 20, 22, 18)
    layout.setSpacing(12)
    layout.addWidget(Label('选择 JSON 路线', 'display'))
    layout.addWidget(Label(
        f'当前材料：{material}。下面列出本地和社区的全部路线，勾选几条就按列表顺序逐条传送回放。',
        'secondary', word_wrap=True))
    items = library.for_material(material) if isinstance(material, str) and material != '请选择材料' else []
    selected = set(selected or ())
    counts = {}
    for _, source, data in items:
        key = (library.title(data), source)
        counts[key] = counts.get(key, 0) + 1
    listing = QListWidget(dialog)
    listing.setMinimumHeight(190)
    for digest, source, data in items:
        text = f'{library.title(data)} · {source}'
        if counts[(library.title(data), source)] > 1:
            text += ' ' + digest[:6]
        entry = QListWidgetItem(text)
        entry.setFlags(entry.flags() | Qt.ItemFlag.ItemIsUserCheckable)
        entry.setData(Qt.ItemDataRole.UserRole, digest)
        entry.setCheckState(Qt.CheckState.Checked if digest in selected else Qt.CheckState.Unchecked)
        listing.addItem(entry)
    layout.addWidget(listing, 1)
    details = QPlainTextEdit(dialog)
    details.setReadOnly(True)
    details.setPlaceholderText('选择一条路线可查看起点、路程和按键记录。')
    layout.addWidget(details)
    status = Label('', 'secondary', word_wrap=True)
    layout.addWidget(status)
    bar = QHBoxLayout()
    pick_all = Button('全选', None, 'secondary', 'small')
    pick_none = Button('清空', None, 'secondary', 'small')
    cancel = Button('取消', None, 'secondary', 'small')
    save = Button('保存选择', None, 'primary', 'small')
    bar.addWidget(pick_all)
    bar.addWidget(pick_none)
    bar.addStretch()
    bar.addWidget(cancel)
    bar.addWidget(save)
    layout.addLayout(bar)
    result = {'keys': None}

    def chosen_keys():
        return [listing.item(i).data(Qt.ItemDataRole.UserRole) for i in range(listing.count())
                if listing.item(i).checkState() == Qt.CheckState.Checked]

    def refresh_status():
        count = len(chosen_keys())
        if not items:
            status.setText('该材料暂无本地或社区 JSON 路线。请先用「材料路线」里的「工坊下载」或「导入 JSON」。')
        else:
            status.setText(f'当前材料共 {len(items)} 条路线，已勾选 {count} 条。')
        save.setEnabled(bool(items))

    def show(index):
        if 0 <= index < len(items):
            details.setPlainText(library.preview(items[index][2]))
        else:
            details.clear()

    def set_all(state):
        for i in range(listing.count()):
            listing.item(i).setCheckState(state)

    def accept():
        result['keys'] = chosen_keys()
        dialog.accept()

    listing.currentRowChanged.connect(show)
    listing.itemChanged.connect(lambda _: refresh_status())
    pick_all.clicked.connect(lambda: set_all(Qt.CheckState.Checked))
    pick_none.clicked.connect(lambda: set_all(Qt.CheckState.Unchecked))
    cancel.clicked.connect(dialog.reject)
    save.clicked.connect(accept)
    if items:
        listing.setCurrentRow(0)
    refresh_status()
    theme.install(dialog)
    dialog.exec()
    dialog.deleteLater()
    return result['keys']
