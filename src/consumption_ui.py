"""精力消耗设置：直接嵌入 OK-SP 主设置页的历练清单和试算按钮（无游戏输入）。"""
from __future__ import annotations

try:
    from PySide6.QtCore import QCoreApplication, QEvent, QSignalBlocker, QTimer, Signal
    from PySide6.QtGui import QPainter
    from PySide6.QtWidgets import (QComboBox, QHBoxLayout, QLabel, QMessageBox, QPushButton,
                                   QSizePolicy, QSpinBox, QVBoxLayout, QWidget)
    from ok.ui.qt.kit.cards import SettingRow
    from src.look.controls import font as look_font, wide as look_width
    from src.look.controls import Pill as _LookPill, Select as _LookSelect, Stepper as _LookStepper
except ImportError:  # 无 Qt 的离线环境：设置结构/试算仍可导入，真正显示界面才需要 PySide6。
    class _MissingQt:
        def __init__(self, *args, **kwargs):
            raise RuntimeError('显示精力消耗设置界面需要 PySide6')

    class _MissingSignal:
        def __init__(self, *args, **kwargs):
            pass

    QWidget = SettingRow = QComboBox = QHBoxLayout = QLabel = QMessageBox = _MissingQt
    QPushButton = QSizePolicy = QSpinBox = QVBoxLayout = QTimer = _MissingQt
    QCoreApplication = QEvent = QSignalBlocker = _MissingQt
    Signal = _MissingSignal
    look_font = _LookPill = _LookSelect = _LookStepper = _MissingQt

from src.daily_flow import consumption_plan as cp
from src.daily_flow import reward_budget


class _PlanSelect(_LookSelect):
    """官方新界面自绘下拉的兼容层：保有旧清单代码用的 currentText/setCurrentText。"""

    def _need(self):
        # 副本名长短不同，按最长名称保留整列空间。分类列沿用控件的自然宽度。
        if self.options and self.options[0] in cp.TRAIN_TARGETS:
            return max(super()._need(), 49 + int(max(look_width(t, self.px) for t in cp.TRAIN_TARGETS)))
        return super()._need()

    def currentText(self):
        return self._say()

    def setCurrentText(self, text):
        text = str(text)
        index = self.options.index(text)
        if index != self.index:
            self.set_index(index)
            self.picked.emit(index)


class _BudgetStepper(_LookStepper):
    """官方自绘加减控件：30 起、30 步进，读出与 QSpinBox 时代相同的值语义。"""

    valueChanged = Signal(object)

    def _need(self):
        # 编辑时从两位数加到三位、四位，后面的移除按钮也不跳动。
        return max(super()._need(), int(look_width(self.say_(self.top), self.px)) + 7)

    def __init__(self, value, low, high, parent=None):
        super().__init__(int(value), int(low), int(high), cp.DAILY_UNIT,
                         say=lambda value: f'{int(value)} 精力', parent=parent)
        self.changed.connect(self.valueChanged.emit)

    def setValue(self, value):
        old = self.value
        self.set_value(int(value))
        if self.value != old:
            self.changed.emit(self.value)

    def singleStep(self):
        return cp.DAILY_UNIT


def configure_training(task):
    """新增「历练精力消耗」选择与内嵌清单；不改动官方已有的两级联动和旧字段。

    合规约束：官方「自动历练 → 历练目标 / 允许消耗精力领奖」「历练目标 → 分类 / 副本」
    以及「本轮精力预算」「预留精力」「领取倍率」「允许消耗精力领奖」等旧字段与语义全部保留；
    新键只补在「高级设置」里，旧配置迁移后为「旧版预算」，按官方旧预算路径执行。
    新配置默认：自动历练仍关闭；「历练精力消耗」默认启用并默认「全部消耗」。
    """
    from src.daily_flow.modules import training_options, training_run as _tr
    task.default_config.update({
        cp.TRAIN_MODE_KEY: cp.MODE_ALL,
        cp.TRAIN_COUNT_PLAN_KEY: '[]',
        cp.TRAIN_ALL_PLAN_KEY: '[]',
        cp.EDIT_TRAIN_PLAN_KEY: True,
        cp.TRAIN_PREVIEW_KEY: True,
    })
    # 消耗方式只是高级设置里的普通下拉：不给它配 sub_configs，避免把官方旧键（目标、倍率等）
    # 挂到新开关之下而在默认布局中消失。
    task.config_type[cp.TRAIN_MODE_KEY] = {'type': 'drop_down', 'options': list(cp.MODES)}
    # 官方旧倍率选项在前、默认值仍是单倍；新增「自动选择」排在后面。
    task.config_type[cp.RATE_KEY] = {
        'type': 'drop_down', 'options': list(cp.RATE_OPTIONS)}
    task.config_type[cp.TRAIN_COUNT_PLAN_KEY] = {'hidden': True}
    task.config_type[cp.TRAIN_ALL_PLAN_KEY] = {'hidden': True}
    # 内嵌清单编辑器接管这个按钮键（原生表单与新任务页都会把它换成同一份清单行）。
    task.config_type[cp.EDIT_TRAIN_PLAN_KEY] = {'type': 'button', 'buttons': []}
    task.config_type[cp.TRAIN_PREVIEW_KEY] = {
        'type': 'button', 'buttons': training_preview_buttons(task)}
    if hasattr(task, 'config_description'):
        task.config_description.update({
            training_options.AUTO: '开启后选择消耗方式与授权；未选择不会执行。',
            cp.TRAIN_MODE_KEY: '次数消耗按各副本预算；全部消耗按双倍优先打完所选副本。',
            cp.RATE_KEY: '自动选择按余额优先双倍；也可固定单倍或双倍。',
        })
    return task


def training_preview_buttons(task):
    return [{'text': '试算', 'callback': lambda *_: _show_plan(cp.training_plan(task.config),
                                                               '历练精力消耗试算')}]


def configure_weekly(task):
    """次数消耗与全部消耗都直接填两个周本次数；0=不打，两项合计最多3次。"""
    task.default_config.update({
        cp.WEEK_MODE_KEY: cp.MODE_NONE,
        **{key: 0 for key in cp.WEEK_COUNT_KEYS.values()},
    })
    for old in (cp.LEGACY_WEEK_EXPECTED_KEY, cp.WEEK_COUNT_PLAN_KEY,
                cp.WEEK_COUNT_TARGET_KEY, cp.WEEK_COUNT_VALUE_KEY, cp.WEEK_COUNT_EDIT_KEY):
        task.default_config.pop(old, None)
        task.config_type.pop(old, None)
        if hasattr(task, 'config_description'):
            task.config_description.pop(old, None)
    # 新任务页只保留消耗方式和两个次数；试算仍留给旧设置页，别混进小卡片。
    counts = [*cp.WEEK_COUNT_KEYS.values()]
    task.config_type[cp.WEEK_MODE_KEY] = {
        'type': 'drop_down', 'options': [cp.MODE_NONE, cp.MODE_COUNT, cp.MODE_ALL],
        'sub_configs': {cp.MODE_COUNT: counts, cp.MODE_ALL: counts},
    }
    for key in cp.WEEK_COUNT_KEYS.values():
        task.config_type[key] = {'min': 0, 'max': cp.WEEKLY_MAX_COUNT, 'step': 1}
    task.config_type[cp.WEEK_PREVIEW_KEY] = {
        'type': 'button', 'buttons': weekly_preview_buttons(task), 'hidden': True}
    if hasattr(task, 'config_description'):
        task.config_description.update({
            cp.WEEK_MODE_KEY: f'两关每周合计最多 {cp.WEEKLY_MAX_COUNT} 次，设 0 跳过。超出时自动调低另一关次数。',
            **{key: f'每场60精力；0=不打，两项合计最多{cp.WEEKLY_MAX_COUNT}次，仍受重案回顾次数与余额限制。'
               for key in cp.WEEK_COUNT_KEYS.values()},
        })
    return task


def weekly_preview_buttons(task):
    return [{'text': '试算', 'callback': lambda *_: _show_plan(cp.weekly_plan(task.config),
                                                               '重案回顾精力消耗试算')}]


def _show_plan(plan, title):
    if plan.ok:
        QMessageBox.information(None, title, plan.text)
    else:
        QMessageBox.warning(None, title, plan.text)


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
        # 若设置页已关闭，控件会跟随表单销毁，同时取消尚未执行的连接。
        QTimer.singleShot(0, form, lambda: install_weekly_total_guard(form))
        return None
    if key != cp.EDIT_TRAIN_PLAN_KEY:
        return None
    task = getattr(form, 'task', None)
    if task is None:
        return None
    return InlineTrainingPlanEditor(task, form)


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
            top.addWidget(self._category)
            top.addWidget(self._target)
            top.addStretch(1)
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
            line.addWidget(self._category)
            line.addWidget(self._target)
            line.addStretch(1)
            if self._energy is not None:
                line.addWidget(self._energy)
            line.addWidget(self._remove)
            self._outer.addLayout(line)
        for control in controls:
            control.show()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        # 按这次实际字体/样式量出的单行宽度判断，不再用会留下大片空白的固定阈值。
        self._arrange(event.size().width() < self._single_width())

    def _single_width(self):
        controls = [self._category, self._target]
        if self._energy is not None:
            controls.append(self._energy)
        controls.append(self._remove)
        widths = [min(c.sizeHint().width(), c.maximumWidth()) if c.maximumWidth() < 100000 else c.sizeHint().width()
                  for c in controls]
        return sum(widths) + 6 * (len(controls) - 1)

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
        self._summary_bound = set()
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
        head = QHBoxLayout()
        self.heading = QLabel()
        self.counter = QLabel()
        head.addWidget(self.heading)
        head.addWidget(self.counter)
        head.addStretch(1)
        self.add_button = _LookPill('soft', '添加副本', 'plus', parent=self.body)
        self.add_button.clicked.connect(self.add_row)
        head.addWidget(self.add_button)
        root.addLayout(head)
        self.rows_box = QVBoxLayout()
        self.rows_box.setContentsMargins(0, 0, 0, 0)
        self.rows_box.setSpacing(5)
        root.addLayout(self.rows_box)
        self.summary = QLabel()
        self.summary.setContentsMargins(0, 7, 0, 0)
        self.summary.setWordWrap(True)
        self.summary.setProperty('role', 'secondary')
        root.addWidget(self.summary)
        self.refresh()
        # The editor stays visible when switching COUNT ↔ ALL. Native mode
        # changes must rebuild it from the newly selected plan, not leave the
        # previous mode's controls on screen.
        self._bind_mode()
        QTimer.singleShot(0, self, self._bind_mode)
        # 原生 SettingRow 会随主窗口重绘；清单里的系统输入控件不会自动换肤，
        # 用官方当前主题色统一绘制并跟随四个主题刷新。
        try:
            from ok.ui.qt.kit import theme
            theme.changed.connect(self._apply_theme)
        except Exception:
            pass
        self._apply_theme()

    def _bind_mode(self):
        if self.form is None:
            return
        widgets = getattr(self.form, 'config_widget_by_key', {}) or {}
        if not self._mode_bound:
            widget = widgets.get(cp.TRAIN_MODE_KEY)
            if widget is not None:
                widget.value_changed.connect(self._mode_changed)
                self._mode_bound = True
        for key in (cp.GOAL, cp.RATE_KEY, cp.RESERVE, reward_budget.ENABLED,
                    reward_budget.ENERGY_LIMIT, reward_budget.ENERGY_RESERVE):
            widget = widgets.get(key)
            if widget is not None and key not in self._summary_bound:
                widget.value_changed.connect(self.refresh_summary)
                self._summary_bound.add(key)

    def _mode_changed(self, *_):
        self.refresh()

    def refresh_summary(self, *_):
        self._refresh_summary()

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

    def fit_height(self, width):
        """按实际宽度重排后返回完整内容高度（含摘要换行），供新界面 Sheet 撑开。"""
        width = int(width)
        margin = self._row_layout.contentsMargins()
        inner = width - margin.left() - margin.right()
        self.setMinimumHeight(0)
        # 只调 heightForWidth 会拿到旧宽度的缓存值，摘要折行后会低估一行。
        # 先按目标宽度同步布局一次，再取候选高度的最大值。
        self.resize(width, 1)
        QCoreApplication.sendPostedEvents(self, QEvent.Type.LayoutRequest)
        layout = self.layout()
        for row in self.widgets:
            holder = row['category'].parentWidget()
            holder._arrange(inner < holder._single_width())
            holder.layout().invalidate()
            holder.layout().activate()
        self.body.layout().invalidate()
        self.body.layout().activate()
        layout.invalidate()
        layout.activate()
        candidates = [
            self.heightForWidth(width),
            layout.totalHeightForWidth(width),
            self.sizeHint().height(),
            self.minimumSizeHint().height(),
            44,
        ]
        return max(int(value) for value in candidates if value is not None and value >= 0)

    def showEvent(self, event):
        try:
            super().showEvent(event)
        except Exception:
            pass
        if self._mode() != self.mode:
            self.refresh()
        self._apply_theme()

    def _clear(self):
        self.widgets = []
        while self.rows_box.count():
            item = self.rows_box.takeAt(0)
            if item.widget() is not None:
                widget = item.widget()
                widget.hide()
                widget.setParent(None)
                widget.deleteLater()

    def _rebuild(self, write=False):
        if self._building:
            return
        self._building = True
        try:
            self._clear()
            for index, row in enumerate(self.rows):
                target = row.get('target') if row.get('target') in cp.TRAIN_TARGETS else cp.TRAIN_TARGETS[0]
                category_name = cp.training_category(target)
                category = _PlanSelect([group for group, _ in cp.TRAINING_GROUPS],
                                       [group for group, _ in cp.TRAINING_GROUPS].index(category_name))
                category.setToolTip('分类')
                target_names = list(cp.training_targets_in(category_name))
                target_box = _PlanSelect(target_names, target_names.index(target))
                target_box.setToolTip('副本')
                # 与官方新建“分类/副本”下拉同款：自绘胶囊、箭头和主题色，
                # 分类与副本各自对齐，右侧保留预算和操作。
                record = {'category': category, 'target': target_box}
                energy = None
                if self.mode == cp.MODE_COUNT:
                    energy = _BudgetStepper(int(row.get('energy', cp.DAILY_UNIT)),
                                            cp.DAILY_UNIT, cp.MAX_DAILY_BUDGET)
                    energy.setToolTip('该副本本次预计消耗精力（30 的倍数）')
                    record['energy'] = energy
                remove = _LookPill('soft', '移除')
                remove.setAccessibleName(f'移除第 {index + 1} 个副本')
                remove.setToolTip('移除这一行')
                remove.clicked.connect(lambda _=False, i=index: self._remove(i))
                record['remove'] = remove
                holder = _ResponsiveTrainingRow(category, target_box, remove, energy)
                self.rows_box.addWidget(holder)
                self.widgets.append(record)
            available = self.mode in (cp.MODE_COUNT, cp.MODE_ALL)
            self.add_button.setVisible(available)
            self.heading.setVisible(available)
            self.counter.setVisible(available)
            self.add_button.setEnabled(available and len(self.rows) < len(cp.TRAIN_TARGETS))
            if not available:
                self.summary.setVisible(False)
            else:
                self.summary.setVisible(True)
            for i, record in enumerate(self.widgets):
                record['category'].picked.connect(lambda _idx, n=i: self._category_changed(n))
                record['target'].picked.connect(self._changed_fields)
                if 'energy' in record:
                    record['energy'].changed.connect(self._changed_fields)
            if write:
                self._write()
            else:
                self._refresh_summary()
        finally:
            self._building = False
        if write:
            # 添加/删除/切换分类都走重建；期间控件中间信号被屏蔽，
            # 完成后发一次最终值，让外层 Sheet 按新行数重新量高度。
            self._emit_value()

    def _commit(self):
        for row, record in zip(self.rows, self.widgets):
            row['target'] = record['target'].currentText()
            if 'energy' in record:
                row['energy'] = record['energy'].value

    def _write(self):
        if self.mode == cp.MODE_COUNT:
            self.task.config[cp.TRAIN_COUNT_PLAN_KEY] = cp.training_count_to_config(
                tuple((row['target'], row['energy']) for row in self.rows))
        elif self.mode == cp.MODE_ALL:
            self.task.config[cp.TRAIN_ALL_PLAN_KEY] = cp.training_all_to_config(
                tuple(row['target'] for row in self.rows))
        self._refresh_summary()
        if not self._building:
            self._emit_value()

    def _emit_value(self):
        self.value_changed.emit(self.task.config.get(
            cp.TRAIN_COUNT_PLAN_KEY if self.mode == cp.MODE_COUNT else cp.TRAIN_ALL_PLAN_KEY, '[]'))

    def paintEvent(self, event):
        super().paintEvent(event)
        if self.mode not in (cp.MODE_COUNT, cp.MODE_ALL):
            return
        from ok.ui.qt.kit import theme
        with QPainter(self) as p:
            p.setRenderHint(QPainter.Antialiasing)
            p.setPen(theme.color('border'))
            p.setBrush(theme.color('well'))
            p.drawRoundedRect(self.rect().adjusted(1, 1, -1, -1), 18, 18)
            if self.rows:
                y = self.body.y() + self.summary.y()
                p.drawLine(self.body.x(), y, self.body.x() + self.body.width(), y)

    def _apply_theme(self, *_):
        """下方清单按钮/下拉/加减都是官方自绘控件；只给原生摘要文字同步主题字色。"""
        try:
            from ok.ui.qt.kit import theme

            def css(name):
                color = theme.color(name)
                return f'rgba({color.red()},{color.green()},{color.blue()},{color.alpha()})'

            self.heading.setFont(look_font(14, 600))
            self.heading.setStyleSheet(f'color:{css("text")}; background:transparent;')
            self.counter.setFont(look_font(12, 600))
            self.counter.setStyleSheet(f'color:{css("link")}; background:{css("live_soft")};'
                                       'border-radius:9px; padding:1px 7px;')
            self.summary.setFont(look_font(12.5))
            self.summary.setStyleSheet(f'color:{css("text_secondary")}; background:transparent;')
            self.update()
        except Exception:
            pass

    def preferred_width(self):
        """卡片内容至少要留出的宽度：按当前字体下的控件实际宽度计算，不靠硬编码列宽。"""
        rows = []
        for record in self.widgets:
            controls = [record['category'], record['target'], record.get('energy'), record['remove']]
            controls = [c for c in controls if c is not None]
            widths = [min(c.sizeHint().width(), c.maximumWidth()) if c.maximumWidth() < 100000 else c.sizeHint().width()
                      for c in controls]
            rows.append(sum(widths) + 6 * (len(controls) - 1))
        return max(300, 36 + max(rows, default=264), self.summary.sizeHint().width() + 36)

    def _refresh_summary(self):
        self.heading.setText('备用副本' if self.task.config.get(cp.GOAL) is True else '副本清单')
        self.counter.setText(str(len(self.rows)))
        self.update()
        if self.mode == cp.MODE_ALL and cp.effective_training_mode(self.task.config) == cp.MODE_LEGACY:
            plan = cp.training_plan(self.task.config)
            self.summary.setText(f'{plan.title or plan.error} · {cp.training_limits(self.task.config)}'
                                 '\n清单为空，沿用旧单目标设置。')
            return
        if self.task.config.get(cp.GOAL) is True and self.mode in (cp.MODE_COUNT, cp.MODE_ALL):
            plan = cp.training_plan(self.task.config)
            limits = cp.training_limits(self.task.config)
            self.summary.setText(f'{plan.title or plan.error} · {limits}\n没有可打的培养目标时才按原设置执行。')
        elif self.mode == cp.MODE_COUNT:
            if not self.rows:
                text = '尚未选择副本。点「添加副本」，逐行选分类、副本并填预计消耗（30 的倍数）。'
            else:
                total = sum(row['energy'] for row in self.rows)
                problem = cp.validate_training_count_entries(
                    tuple((row['target'], row['energy']) for row in self.rows),
                    self.task.config.get(cp.RATE_KEY, cp.RATE_AUTO))
                text = f'已选 {len(self.rows)} 个副本 · 计划上限 {total} 精力 · {cp.training_limits(self.task.config)}'
                if problem:
                    text += f'\n{problem}'
            self.summary.setText(text)
        elif self.mode == cp.MODE_ALL:
            if not self.rows:
                text = '尚未选择副本。点「添加副本」，逐行选分类和副本。'
            else:
                text = (f'已选 {len(self.rows)} 个副本 · {cp.training_limits(self.task.config)}\n'
                        '每 30 精力为一份，按顺序均分。优先双倍，余一份领单倍。')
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
