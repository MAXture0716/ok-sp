"""精力消耗设置：直接嵌入 OK-SP 主设置页的历练清单和试算按钮（无游戏输入）。"""
from __future__ import annotations

try:
    from PySide6.QtCore import QSignalBlocker, QTimer, Signal
    from PySide6.QtWidgets import (QComboBox, QHBoxLayout, QLabel, QPushButton,
                                   QSizePolicy, QSpinBox, QVBoxLayout, QWidget)
    from ok.ui.qt.kit.cards import SettingRow
    _QT_AVAILABLE = True
except ModuleNotFoundError:
    # 配置模型和纯文本测试在无 Qt/OK 的便携包解释器中也可导入；只有真正创建编辑器时才需要 GUI。
    _QT_AVAILABLE = False

from src.daily_flow import consumption_plan as cp


def configure_training(task):
    """把精力消耗方式挂到历练任务；不覆盖或删除最新主分支原有设置。"""
    from src.daily_flow.modules import training_options, training_run
    from src.daily_flow.modules.training_targets import TARGET
    task.default_config.update({
        cp.TRAIN_MODE_KEY: cp.MODE_NONE,
        cp.TRAIN_COUNT_PLAN_KEY: '[]',
        cp.TRAIN_ALL_PLAN_KEY: '[]',
    })
    modes = task.config_type.setdefault(cp.TRAIN_MODE_KEY, {})
    modes.update({
        'type': 'drop_down', 'options': list(cp.MODES),
        'sub_configs': {
            cp.MODE_COUNT: [cp.EDIT_TRAIN_PLAN_KEY],
            cp.MODE_ALL: [cp.EDIT_TRAIN_PLAN_KEY],
        },
    })
    task.config_type[cp.TRAIN_COUNT_PLAN_KEY] = {'hidden': True}
    task.config_type[cp.TRAIN_ALL_PLAN_KEY] = {'hidden': True}
    # 保留一个原生按钮键让 ConfigForm 建槽，task_settings.install 的内嵌编辑器替换它。
    task.config_type[cp.EDIT_TRAIN_PLAN_KEY] = {'type': 'button', 'buttons': []}
    descriptions = getattr(task, 'config_description', None)
    if isinstance(descriptions, dict):
        descriptions.update({
            training_options.AUTO: '开启后选择精力消耗方式；未选择不会执行。',
            cp.TRAIN_MODE_KEY: '未选择不消耗；次数按各副本预算，全部按实际精力轮流平分。',
            cp.EDIT_TRAIN_PLAN_KEY: '在设置页内逐行添加分类、副本；次数模式另填预计消耗。',
        })
    if training_options.AUTO in task.config_type:
        shown = task.config_type[training_options.AUTO]['sub_configs'][True]
        if cp.TRAIN_MODE_KEY not in shown:
            at = shown.index(training_run.ALLOW) if training_run.ALLOW in shown else len(shown)
            shown.insert(at, cp.TRAIN_MODE_KEY)
    return task


def configure_weekly(task):
    """周本设置辅助：次数消耗与全部消耗都直接填两个次数；0=不打，合计最多3次。"""
    task.default_config.update({
        cp.WEEK_MODE_KEY: cp.MODE_NONE,
        **{key: 0 for key in cp.WEEK_COUNT_KEYS.values()},
    })
    counts = [*cp.WEEK_COUNT_KEYS.values()]
    task.config_type[cp.WEEK_MODE_KEY] = {
        'type': 'drop_down', 'options': list(cp.MODES),
        'sub_configs': {cp.MODE_COUNT: counts, cp.MODE_ALL: counts},
    }
    for key in cp.WEEK_COUNT_KEYS.values():
        task.config_type[key] = {'min': 0, 'max': cp.WEEKLY_MAX_COUNT, 'step': 1}
    descriptions = getattr(task, 'config_description', None)
    if isinstance(descriptions, dict):
        descriptions.update({
            cp.WEEK_MODE_KEY: f'每周最多 {cp.WEEKLY_MAX_COUNT} 次，两项合计不能超过；填 0 表示不打。',
            **{key: f'每场60精力；0=不打，两项合计最多{cp.WEEKLY_MAX_COUNT}次。'
               for key in cp.WEEK_COUNT_KEYS.values()},
        })
    return task


_WEEKLY_TOTAL_GUARD = '_oksp_weekly_total_guard'


def install_weekly_total_guard(form):
    """原生两项次数各自最多 3；任一加数变化后，自动压缩另一项使合计也不超过 3。"""
    if getattr(form, _WEEKLY_TOTAL_GUARD, False):
        return True
    widgets = getattr(form, 'config_widget_by_key', {}) or {}
    pairs = [(key, widgets.get(key)) for key in cp.WEEK_COUNT_KEYS.values()]
    if any(editor is None for _, editor in pairs):
        return False
    setattr(form, _WEEKLY_TOTAL_GUARD, True)

    def clamp(edited_key, *_):
        edited = widgets[edited_key]
        edited_value = int(edited.spin_box.value())
        other_key, other = next((key, editor) for key, editor in pairs if key != edited_key)
        allowed = max(0, cp.WEEKLY_MAX_COUNT - edited_value)
        if other.spin_box.value() > allowed:
            with QSignalBlocker(other.spin_box):
                other.spin_box.setValue(allowed)
            other.update_config(int(other.spin_box.value()))

    for key, editor in pairs:
        editor.spin_box.valueChanged.connect(lambda _value, key=key: clamp(key))
    return True


def create_inline_widget(form, key):
    """task_settings 的 ConfigForm 钩子：替换历练清单按钮为设置页内嵌行。"""
    if key in cp.WEEK_COUNT_KEYS.values():
        # 第一个次数控件创建时另一个尚未出现；等表单建完再挂合计上限保护。
        QTimer.singleShot(0, lambda: install_weekly_total_guard(form))
        return None
    if key != cp.EDIT_TRAIN_PLAN_KEY:
        return None
    task = getattr(form, 'task', None)
    if task is None:
        return None
    return InlineTrainingPlanEditor(task, form)


if _QT_AVAILABLE:
    class _ResponsiveTrainingRow(QWidget):
        """一行副本设置：宽时横排，窄时把预计消耗和移除换到第二行。"""

        def __init__(self, category, target_box, remove, energy=None):
            super().__init__()
            self._category = category
            self._target = target_box
            self._energy = energy
            self._remove = remove
            self._compact = None
            self._outer = QVBoxLayout(self)
            self._outer.setContentsMargins(0, 2, 0, 2)
            self._outer.setSpacing(4)
            self._arrange(False)

        def _arrange(self, compact):
            compact = bool(compact and self._energy is not None)
            if compact == self._compact:
                return
            self._compact = compact
            while self._outer.count():
                item = self._outer.takeAt(0)
                if item.layout() is not None:
                    while item.layout().count():
                        item.layout().takeAt(0)
            controls = [self._category, self._target]
            if self._energy is not None:
                controls.append(self._energy)
            controls.append(self._remove)
            if compact:
                top = QHBoxLayout()
                top.setContentsMargins(0, 0, 0, 0)
                top.setSpacing(6)
                top.addWidget(self._category, 1)
                top.addWidget(self._target, 2)
                bottom = QHBoxLayout()
                bottom.setContentsMargins(0, 0, 0, 0)
                bottom.setSpacing(6)
                bottom.addWidget(self._energy)
                bottom.addStretch(1)
                bottom.addWidget(self._remove)
                self._outer.addLayout(top)
                self._outer.addLayout(bottom)
            else:
                line = QHBoxLayout()
                line.setContentsMargins(0, 0, 0, 0)
                line.setSpacing(6)
                line.addWidget(self._category, 1)
                line.addWidget(self._target, 2)
                if self._energy is not None:
                    line.addWidget(self._energy)
                line.addWidget(self._remove)
                self._outer.addLayout(line)
            for control in controls:
                control.show()

        def resizeEvent(self, event):
            super().resizeEvent(event)
            # 阈值按右栏实际宽度：低于约420px时预算/移除保持可见，不挤到视口外。
            self._arrange(event.size().width() < 420)

        def compact(self):
            return self._compact


    class InlineTrainingPlanEditor(SettingRow):
        """在 ConfigForm 原生卡片中内嵌的可变行列表。

        次数消耗：分类 → 副本 → 预计消耗（30 起、30 步进）+ 添加/移除。
        全部消耗：分类 → 副本 + 添加/移除，无逐副本预算或次数。
        所有编辑立即写入本任务的隐藏清单键，由 OK 原生保存按钮写盘。
        """

        value_changed = Signal(str)

        def __init__(self, task, form=None):
            super().__init__('', '', None)
            self.key = cp.EDIT_TRAIN_PLAN_KEY
            self.task = task
            self.form = form
            self._mode_bound = False
            self.mode = None
            self.rows = []
            self.widgets = []
            self._building = False
            layout = self._row_layout
            while layout.count():
                item = layout.takeAt(0)
                if item.layout() is not None:
                    while item.layout().count():
                        child = item.layout().takeAt(0)
                        if child.widget() is not None:
                            child.widget().setParent(None)
                elif item.widget() is not None:
                    item.widget().setParent(None)
            layout.setSpacing(0)
            self.body = QWidget(self)
            layout.addWidget(self.body, 1)
            root = QVBoxLayout(self.body)
            root.setContentsMargins(0, 0, 0, 0)
            root.setSpacing(6)
            self.rows_box = QVBoxLayout()
            self.rows_box.setContentsMargins(0, 0, 0, 0)
            self.rows_box.setSpacing(5)
            root.addLayout(self.rows_box)
            bottom = QHBoxLayout()
            self.add_button = QPushButton('＋ 添加副本')
            self.add_button.clicked.connect(self.add_row)
            bottom.addWidget(self.add_button)
            bottom.addStretch(1)
            root.addLayout(bottom)
            self.summary = QLabel()
            self.summary.setWordWrap(True)
            self.summary.setProperty('role', 'secondary')
            root.addWidget(self.summary)
            self.refresh()
            # The editor stays visible when switching COUNT ↔ ALL. Native mode
            # changes must rebuild it from the newly selected plan, not leave the
            # previous mode's controls on screen.
            self._bind_mode()
            QTimer.singleShot(0, self._bind_mode)

        def _bind_mode(self):
            if self._mode_bound or self.form is None:
                return
            widget = (getattr(self.form, 'config_widget_by_key', {}) or {}).get(cp.TRAIN_MODE_KEY)
            if widget is None:
                return
            widget.value_changed.connect(self._mode_changed)
            self._mode_bound = True

        def _mode_changed(self, *_):
            self.refresh()

        def _mode(self):
            return self.task.config.get(cp.TRAIN_MODE_KEY, cp.MODE_NONE)

        def update_value(self):
            self.refresh()

        def refresh(self):
            mode = self._mode()
            self.mode = mode
            if mode == cp.MODE_ALL:
                targets = cp.training_all_targets_from_config(self.task.config)
                self.rows = [{'target': target} for target in (targets or ())]
            elif mode == cp.MODE_COUNT:
                entries = cp.training_count_entries_from_config(self.task.config)
                self.rows = [{'target': target, 'energy': energy} for target, energy in (entries or ())]
            else:
                self.rows = []
            self._rebuild(write=False)

        def showEvent(self, event):
            try:
                super().showEvent(event)
            except Exception:
                pass
            if self._mode() != self.mode:
                self.refresh()

        def _clear(self):
            self.widgets = []
            while self.rows_box.count():
                item = self.rows_box.takeAt(0)
                if item.widget() is not None:
                    item.widget().deleteLater()

        def _rebuild(self, write=False):
            if self._building:
                return
            self._building = True
            try:
                self._clear()
                for index, row in enumerate(self.rows):
                    target = row.get('target') if row.get('target') in cp.TRAIN_TARGETS else cp.TRAIN_TARGETS[0]
                    category_name = cp.training_category(target)
                    category = QComboBox()
                    category.addItems([group for group, _ in cp.TRAINING_GROUPS])
                    category.setCurrentText(category_name)
                    category.setToolTip('分类')
                    target_box = QComboBox()
                    target_box.addItems(list(cp.training_targets_in(category_name)))
                    target_box.setCurrentText(target)
                    target_box.setToolTip('副本')
                    # Let both selectors shrink with the settings pane. Native defaults
                    # reserve the longest item's width and push budget/remove offscreen.
                    for box in (category, target_box):
                        box.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
                        box.setMinimumContentsLength(4)
                        box.setMinimumWidth(0)
                        box.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
                    record = {'category': category, 'target': target_box}
                    energy = None
                    if self.mode == cp.MODE_COUNT:
                        energy = QSpinBox()
                        energy.setRange(cp.DAILY_UNIT, cp.MAX_DAILY_BUDGET)
                        energy.setSingleStep(cp.DAILY_UNIT)
                        energy.setSuffix(' 精力')
                        energy.setValue(int(row.get('energy', cp.DAILY_UNIT)))
                        energy.setToolTip('该副本本次预计消耗精力（30 的倍数）')
                        energy.setMinimumWidth(96)
                        energy.setMaximumWidth(132)
                        energy.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Fixed)
                        record['energy'] = energy
                    remove = QPushButton('移除')
                    remove.setToolTip('移除这一行')
                    remove.setFixedWidth(58)
                    remove.clicked.connect(lambda _=False, i=index: self._remove(i))
                    holder = _ResponsiveTrainingRow(category, target_box, remove, energy)
                    self.rows_box.addWidget(holder)
                    self.widgets.append(record)
                available = self.mode in (cp.MODE_COUNT, cp.MODE_ALL)
                self.add_button.setVisible(available)
                self.add_button.setEnabled(available and len(self.rows) < len(cp.TRAIN_TARGETS))
                if not available:
                    self.summary.setVisible(False)
                else:
                    self.summary.setVisible(True)
                for i, record in enumerate(self.widgets):
                    record['category'].currentIndexChanged.connect(lambda _idx, n=i: self._category_changed(n))
                    record['target'].currentIndexChanged.connect(self._changed_fields)
                    if 'energy' in record:
                        record['energy'].valueChanged.connect(self._changed_fields)
                if write:
                    self._write()
                else:
                    self._refresh_summary()
            finally:
                self._building = False

        def _commit(self):
            for row, record in zip(self.rows, self.widgets):
                row['target'] = record['target'].currentText()
                if 'energy' in record:
                    row['energy'] = record['energy'].value()

        def _write(self):
            if self.mode == cp.MODE_COUNT:
                self.task.config[cp.TRAIN_COUNT_PLAN_KEY] = cp.training_count_to_config(
                    tuple((row['target'], row['energy']) for row in self.rows))
            elif self.mode == cp.MODE_ALL:
                self.task.config[cp.TRAIN_ALL_PLAN_KEY] = cp.training_all_to_config(
                    tuple(row['target'] for row in self.rows))
            self._refresh_summary()
            if not self._building:
                self.value_changed.emit(self.task.config.get(
                    cp.TRAIN_COUNT_PLAN_KEY if self.mode == cp.MODE_COUNT else cp.TRAIN_ALL_PLAN_KEY, '[]'))

        def _refresh_summary(self):
            if self.mode == cp.MODE_COUNT:
                if not self.rows:
                    text = '尚未选择副本。点「添加副本」，逐行选分类、副本并填预计消耗（30 的倍数）。'
                else:
                    total = sum(row['energy'] for row in self.rows)
                    problem = cp.validate_training_count_entries(
                        tuple((row['target'], row['energy']) for row in self.rows),
                        self.task.config.get(cp.RATE_KEY, cp.SINGLE))
                    text = f'已选 {len(self.rows)} 个副本 · 预计合计消耗 {total} 精力'
                    if problem:
                        text += f'\n{problem}'
                self.summary.setText(text)
            elif self.mode == cp.MODE_ALL:
                if not self.rows:
                    text = '尚未选择副本。点「添加副本」，逐行选分类和副本。'
                else:
                    text = f'已选 {len(self.rows)} 个副本；未选择时不执行。全部消耗按实读精力每场 30 计、向下取整，再按所选顺序轮流平分。'
                self.summary.setText(text)
            else:
                self.summary.setText('')

        def _changed_fields(self, *_):
            if self._building:
                return
            self._commit()
            self._write()

        def _category_changed(self, index):
            if self._building:
                return
            self._commit()
            category = self.widgets[index]['category'].currentText()
            names = cp.training_targets_in(category)
            if self.rows[index]['target'] not in names:
                self.rows[index]['target'] = names[0]
            self.widgets = []
            self._rebuild(write=True)

        def _remove(self, index):
            if self._building:
                return
            self._commit()
            del self.rows[index]
            self.widgets = []
            self._rebuild(write=True)

        def add_row(self):
            if self._building or self.mode not in (cp.MODE_COUNT, cp.MODE_ALL):
                return
            self._commit()
            used = {row['target'] for row in self.rows}
            unused = [name for name in cp.TRAIN_TARGETS if name not in used]
            if not unused:
                return
            row = {'target': unused[0]}
            if self.mode == cp.MODE_COUNT:
                row['energy'] = cp.DAILY_UNIT
            self.rows.append(row)
            self.widgets = []
            self._rebuild(write=True)

else:  # pragma: no cover - 无 GUI 的单元测试只导入配置模型
    _ResponsiveTrainingRow = None
    InlineTrainingPlanEditor = None
