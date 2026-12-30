"""跑图只回放工坊里的纯数据路线，选择与自动采集相互独立。"""
from collections import Counter

from ok.ui.qt.kit import icon

from src import workshop_routes as library
from src.daily_flow import minimap_lock
from src.tasks.BaseSPTask import BaseSPTask
from src.tasks.GatherTask import GatherTask, MAP_SETUP, RECORD_TIP, open_routes, replay_routes, route_input


PICK = '本机可用路线'
ORDER = '跑图顺序'
RECORD = '路线录制'
HELP = ('从大世界开始，保持游戏在前台。先导入地图资料，再手动录制或从工坊下载路线。'
        '在「选择路线」中勾选并排序，点「运行」后逐条传送到起点并回放。'
        '按 F10 停止。抵达终点不代表材料已拾取。')


def downloaded():
    """可用路线按纯数据摘要去重。本机录制与工坊相同路线共用一次选择。"""
    available = {}
    for key, source, data in library.library():
        if source == '本地':
            try:
                data = library.local_route(data)
                key = library.identity(data)
            except (ValueError, OSError, TypeError, KeyError, OverflowError, RecursionError):
                continue
        elif source != '社区' or 'map_version' not in data:
            continue
        available[key] = data
    return available


def _resolve(keys, catalog):
    if (not isinstance(keys, list) or not all(isinstance(k, str) and k in catalog for k in keys)
            or len(set(keys)) != len(keys)):
        raise library.RouteUnavailable('所选路线已变化或不可用，请检查地图资料，刷新后重新选择。')
    return [catalog[key] for key in keys]


def _idle(task):
    from ok import og
    from ok.ui.qt.tasks.tasks_page import start_pending
    from src.workshop_route_dialog import ensure_idle
    ensure_idle(task)
    if task.paused or getattr(task.executor, 'exclusive_owner', None) is not None:
        raise library.RouteUnavailable('请先结束暂停的任务或录制，再选择路线。')
    controller = getattr(getattr(og, 'app', None), 'start_controller', None)
    if start_pending(task) or getattr(controller, 'starting', False):
        raise library.RouteUnavailable('任务正在启动，请稍后再选路线。')


def _picker(parent, selected):
    from PySide6.QtCore import Qt
    from PySide6.QtWidgets import (
        QDialog, QHBoxLayout, QListWidget, QListWidgetItem, QPlainTextEdit, QVBoxLayout,
    )
    from ok.ui.qt.kit import Button, Label, theme

    dialog = QDialog(parent)
    dialog.setWindowTitle('跑图 · 选择路线')
    dialog.resize(640, 505)
    layout = QVBoxLayout(dialog)
    layout.setContentsMargins(22, 20, 22, 18)
    layout.setSpacing(10)
    layout.addWidget(Label(PICK, 'display'))
    layout.addWidget(Label('可多选本机手动录制和工坊下载的路线。按从上到下的顺序跑图。', 'secondary', word_wrap=True))
    listing = QListWidget()
    listing.setAccessibleName('跑图顺序')
    layout.addWidget(listing, 1)
    tools = QHBoxLayout()
    count = Label('', 'secondary')
    tools.addWidget(count, 1)
    up, down, refresh = (Button(text, size='small') for text in ('上移', '下移', '刷新'))
    for button in (up, down, refresh):
        tools.addWidget(button)
    layout.addLayout(tools)
    preview = QPlainTextEdit()
    preview.setAccessibleName('路线预览')
    preview.setReadOnly(True)
    preview.setFixedHeight(135)
    preview.setPlaceholderText('没有可用路线。请检查地图资料，或回到任务页录制、下载路线。')
    from src.workshop_route_chart import chart
    diagram = chart(dialog)
    diagram.setFixedHeight(135)
    row = QHBoxLayout()
    row.addWidget(diagram, 2)
    row.addWidget(preview, 3)
    layout.addLayout(row)
    bar = QHBoxLayout()
    bar.addStretch()
    cancel, save = Button('取消'), Button('保存选择', variant='primary')
    bar.addWidget(cancel)
    bar.addWidget(save)
    layout.addLayout(bar)
    catalog = {}

    def checked():
        return [listing.item(i).data(Qt.UserRole) for i in range(listing.count())
                if listing.item(i).checkState() == Qt.Checked]

    def update():
        index = listing.currentRow()
        up.setEnabled(index > 0)
        down.setEnabled(0 <= index < listing.count()-1)
        keys = checked()
        missing = any(k not in catalog for k in keys)
        save.setEnabled(not missing)
        count.setText('请取消勾选失效的路线' if missing else f'已勾选 {len(keys)} 条')

    def show():
        item = listing.currentItem()
        data = catalog.get(item.data(Qt.UserRole)) if item else None
        diagram.display(data)
        preview.setPlainText(library.preview_shared(data) if data else '')
        update()

    def reload(keys):
        catalog.clear()
        catalog.update(downloaded())
        listing.clear()
        from src.workshop_route_versions import titles
        installed = titles()
        labels = {k: f"{installed.get(k, library.title(d))}  ·  起点 {d['destination']}" for k, d in catalog.items()}
        counts = Counter(labels.values())
        order = [*keys, *sorted(catalog.keys() - set(keys), key=lambda k: (labels[k], k))]
        for key in order:
            text = labels.get(key, '路线已失效，请取消勾选')
            if counts[text] > 1:
                text += '  ·  ' + key[:6]
            row = QListWidgetItem(text)
            row.setData(Qt.UserRole, key)
            row.setCheckState(Qt.Checked if key in keys else Qt.Unchecked)
            listing.addItem(row)
        if order:
            listing.setCurrentRow(0)
        show()

    def move(delta):
        index = listing.currentRow()
        if 0 <= index+delta < listing.count():
            listing.insertItem(index+delta, listing.takeItem(index))
            listing.setCurrentRow(index+delta)

    listing.itemChanged.connect(update)
    listing.currentRowChanged.connect(show)
    up.clicked.connect(lambda: move(-1))
    down.clicked.connect(lambda: move(1))
    refresh.clicked.connect(lambda: reload(checked()))
    save.clicked.connect(dialog.accept)
    cancel.clicked.connect(dialog.reject)
    theme.install(dialog)
    try:
        reload(selected)
        return checked() if dialog.exec() else None
    finally:
        dialog.deleteLater()


class WorkshopRouteTask(BaseSPTask):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.name = '跑图'
        self.icon = icon('scan')
        self.description = '按顺序回放手动录制或工坊下载的路线，按 F10 停止'
        self.instructions = HELP
        self.default_config.update({PICK: '', RECORD: '', MAP_SETUP: '', minimap_lock.ALLOW: False, ORDER: []})
        self.config_type.update({
            PICK: {'type': 'button', 'buttons': [
                {'text': '选择路线', 'callback': lambda *_: self.choose_routes()},
                {'text': '工坊下载', 'callback': lambda *_: open_routes('cloud', self)}]},
            RECORD: {'type': 'button', 'buttons': [
                {'text': '录制新路线', 'callback': lambda *_: self.open_recording()}]},
            MAP_SETUP: {'type': 'button', 'buttons': [
                {'text': '检查与导入', 'callback': lambda *_: self.setup_map()}]},
            ORDER: {'hidden': True},
        })
        self.config_description.update({PICK: '尚未选择路线', RECORD: '前往自动采集的录制设置，按住 F7 保存。',
                                        minimap_lock.ALLOW: minimap_lock.DESCRIPTION})
        self.config_tooltip = {minimap_lock.ALLOW: minimap_lock.TIP}

    def setup_map(self):
        from PySide6.QtWidgets import QApplication
        from src.gather_map_setup import open_setup
        open_setup(QApplication.activeWindow(), self)

    def open_recording(self):
        from PySide6.QtWidgets import QApplication, QMessageBox
        from ok.ui.qt.kit import show_toast
        from src.workshop_route_dialog import gather_task, go_to_task
        window = QApplication.activeWindow()
        try:
            _idle(self)
            if getattr(window, 'tasks_page', None) is None:
                raise library.RouteUnavailable('请先打开任务页，再录制新路线。')
            target = gather_task()
            target.prepare_community_recording()
            go_to_task(window, target)
            show_toast(window, RECORD_TIP, duration=12000)
        except library.RouteUnavailable as exc:
            QMessageBox.warning(window, self.name, str(exc))

    def load_config(self):
        super().load_config()
        if self.config.get(ORDER):
            self._describe(downloaded())

    def selected_route_keys(self):
        keys = (self.config or {}).get(ORDER)
        if not isinstance(keys, list) or not all(isinstance(k, str) for k in keys):
            return []
        return list(dict.fromkeys(keys))

    def _describe(self, catalog):
        keys = self.selected_route_keys()
        from src.workshop_route_versions import titles
        installed = titles()
        names = [f"{installed.get(k, library.title(catalog[k]))} · 起点 {catalog[k]['destination']}"
                 if k in catalog else '已失效，请重新选择' for k in keys]
        self.config_description[PICK] = f'已选 {len(names)} 条 · {names[0]}' if names else '尚未选择路线'
        self.instructions = '\n'.join([HELP, *(f'{i}. {name}' for i, name in enumerate(names, 1))])

    def _select(self, keys, catalog):
        from ok.core.events import communicate
        _resolve(keys, catalog)
        _idle(self)
        self.config[ORDER] = list(keys)
        self._describe(catalog)
        communicate.task.emit(self)

    def forget(self, gone):
        """删掉的路线也从跑图顺序里去掉。「全部」和跑图都按这份顺序走，留着会让其余几条一起不能跑。"""
        if self.config and gone.intersection(self.selected_route_keys()):
            from ok.core.events import communicate
            self.config[ORDER] = [k for k in self.config[ORDER] if k not in gone]
            self._describe(downloaded())
            communicate.task.emit(self)

    def choose_community_route(self, material, key):
        """工坊明确选用时只安排这一条，保存选择不会启动任务。"""
        _idle(self)
        catalog = downloaded()
        if key is None:
            keys = [k for k in self.selected_route_keys() if catalog.get(k, {}).get('material') != material]
        else:
            if not isinstance(key, str) or catalog.get(key, {}).get('material') != material:
                raise library.RouteUnavailable('本机未找到对应路线，请刷新并核对地图资料。')
            keys = [key]
        self._select(keys, catalog)

    def remove_route(self, key):
        """工坊取消单条路线时保留队列中同材料的其他路线。"""
        _idle(self)
        self._select([k for k in self.selected_route_keys() if k != key], downloaded())

    def choose_routes(self):
        from PySide6.QtWidgets import QApplication, QMessageBox
        parent = QApplication.activeWindow()
        try:
            _idle(self)
            keys = _picker(parent, self.selected_route_keys())
            if keys is not None:
                self._select(keys, downloaded())
        except library.RouteUnavailable as exc:
            QMessageBox.warning(parent, self.name, str(exc))

    def note(self, text):
        self.info_set('跑图进度', text)
        self.log_info(text)

    def run(self):
        from src.daily_flow.modules import harvest_materials, harvest_run
        keys = self.config.get(ORDER)
        if not keys:
            raise library.RouteUnavailable('请先在「选择路线」中勾选本机可用路线。')
        # 重查地图并清缓存。随后逐条 check_shared 复核入口和具体材料，通用路线不需要材料表。
        harvest_materials.require_catalog(map_only=True)
        routes = _resolve(keys, downloaded())
        with route_input(self) as (native, lease):
            session = harvest_run.Run(self, native, lease)
            session.prepare_minimap()
            replay_routes(self, native, lease, session, routes, GatherTask._start)
