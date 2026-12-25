"""内嵌消耗清单的真实离屏 Qt 控件测试；不启动游戏、不发输入、不保存用户配置。"""
import importlib.util
import os
import unittest

from src.daily_flow import consumption_plan as cp

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
HAS_QT = importlib.util.find_spec('PySide6') is not None

if HAS_QT:
    from PySide6.QtWidgets import QApplication, QWidget
    from PySide6.QtCore import QCoreApplication, QEvent, Signal
    from types import SimpleNamespace
    from src import consumption_ui


def _dispose_widgets(*widgets):
    """销毁本测试创建的离屏控件并清空延迟删除队列。

    离屏 Qt 不运行事件循环；如果控件留到后续测试的嵌套 exec() 里才执行
    DeferredDelete，PySide 会在那里崩溃。每个用例结束时自己收尾。
    """
    from shiboken6 import isValid
    for widget in widgets:
        if widget is not None and isValid(widget):
            widget.close()
            widget.deleteLater()
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    app = QApplication.instance()
    if app is not None:
        app.processEvents()


@unittest.skipUnless(HAS_QT, '需要 PySide6')
class InlineTrainingPlanEditorTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self._widgets = []

    def tearDown(self):
        _dispose_widgets(*reversed(self._widgets))

    def make_editor(self, mode, *, count='[]', all_='[]', rate=cp.RATE_AUTO, form=None):
        class Task:
            pass
        task = Task()
        task.config = {cp.TRAIN_MODE_KEY: mode, cp.RATE_KEY: rate,
                       cp.TRAIN_COUNT_PLAN_KEY: count, cp.TRAIN_ALL_PLAN_KEY: all_}
        editor = consumption_ui.InlineTrainingPlanEditor(task, form)
        self._widgets.append(editor)
        return task, editor

    def test_count_rows_select_category_target_and_budget_in_place(self):
        task, editor = self.make_editor(cp.MODE_COUNT)
        self.assertFalse(editor.add_button.isHidden())
        self.assertIn('尚未选择副本', editor.summary.text())
        editor.add_row()
        self.assertEqual(editor.rows, [{'target': cp.TRAIN_TARGETS[0], 'energy': 30}])
        self.assertEqual(editor.widgets[0]['energy'].singleStep(), 30)

        # 第二行仍从首个未用副本起；改分类会同步刷新合法副本，不需关闭任何窗口。
        editor.add_row()
        editor.widgets[0]['category'].setCurrentText('手法积累')
        first_names = cp.training_targets_in('手法积累')
        editor.widgets[0]['target'].setCurrentText(first_names[-1])
        editor.widgets[0]['energy'].setValue(120)
        second_category = next(group for group, names in cp.TRAINING_GROUPS if names[-1] != first_names[-1] and names[0] not in first_names)
        editor.widgets[1]['category'].setCurrentText(second_category)
        other_names = cp.training_targets_in(second_category)
        editor.widgets[1]['target'].setCurrentText(other_names[0])
        editor.widgets[1]['energy'].setValue(60)
        self.app.processEvents()
        self.assertEqual(cp.training_count_entries_from_config(task.config),
                         ((first_names[-1], 120), (other_names[0], 60)))
        self.assertIn('已选 2 个副本', editor.summary.text())
        self.assertIn('180 精力', editor.summary.text())

        editor._remove(1)
        self.assertEqual(cp.training_count_entries_from_config(task.config), ((first_names[-1], 120),))
        self.assertIn('1 个副本', editor.summary.text())

    def test_all_mode_only_selects_category_and_target_no_count_or_budget(self):
        task, editor = self.make_editor(cp.MODE_ALL)
        editor.add_row()
        self.assertNotIn('energy', editor.widgets[0])
        first = cp.TRAIN_TARGETS[0]
        second = next(target for target in cp.TRAIN_TARGETS if target != first and cp.training_category(target) != cp.training_category(first))
        editor.widgets[0]['category'].setCurrentText(cp.training_category(second))
        editor.widgets[0]['target'].setCurrentText(second)
        editor.add_row()
        self.assertEqual(cp.training_all_targets_from_config(task.config), (second, first))
        self.assertIn('实际扣费', editor.summary.text())
        self.assertIn('平分', editor.summary.text())
        self.assertEqual(task.config[cp.TRAIN_ALL_PLAN_KEY], f'[{{"target":"{second}"}},{{"target":"{first}"}}]')

    def test_mode_switch_reads_separate_saved_lists_and_none_shows_nothing(self):
        _, editor = self.make_editor(cp.MODE_COUNT)
        editor.add_row()
        target = cp.TRAIN_TARGETS[0]
        class Task: pass
        task = Task()
        task.config = {cp.TRAIN_MODE_KEY: cp.MODE_COUNT, cp.RATE_KEY: cp.RATE_AUTO,
                       cp.TRAIN_COUNT_PLAN_KEY: editor.task.config[cp.TRAIN_COUNT_PLAN_KEY],
                       cp.TRAIN_ALL_PLAN_KEY: cp.training_all_to_config((target,))}
        editor.task = task
        task.config[cp.TRAIN_MODE_KEY] = cp.MODE_ALL
        editor.refresh()
        self.assertEqual(editor.rows, [{'target': target}])
        self.assertFalse(hasattr(editor.widgets[0], 'energy'))
        task.config[cp.TRAIN_MODE_KEY] = cp.MODE_NONE
        editor.refresh()
        self.assertEqual(editor.rows, [])
        self.assertTrue(editor.add_button.isHidden())
        self.assertEqual(editor.summary.text(), '')
        # 未选择模式不删除已保存清单，稍后切回仍能恢复。
        self.assertEqual(cp.training_all_targets_from_config(task.config), (target,))

    def test_native_mode_change_rebuilds_same_editor_without_energy_field_in_all(self):
        """次数→全部时同一内嵌行立即重建；全部模式不得残留30精力预算。"""
        class ModeBox(QWidget):
            value_changed = Signal(object)

        mode_box = ModeBox()
        self._widgets.append(mode_box)
        form = SimpleNamespace(config_widget_by_key={cp.TRAIN_MODE_KEY: mode_box})
        task, editor = self.make_editor(cp.MODE_COUNT, form=form)
        editor.add_row()
        self.assertIn('energy', editor.widgets[0])
        task.config[cp.TRAIN_MODE_KEY] = cp.MODE_ALL
        mode_box.value_changed.emit(cp.MODE_ALL)
        self.app.processEvents()
        self.assertEqual(editor.mode, cp.MODE_ALL)
        # 次数清单保留但不再显示；全部清单为空，不伪造副本或预算。
        self.assertEqual(editor.rows, [])
        self.assertEqual(cp.training_count_entries_from_config(task.config),
                         ((cp.TRAIN_TARGETS[0], 30),))
        editor.add_row()
        self.assertNotIn('energy', editor.widgets[0])
        self.assertEqual(task.config[cp.TRAIN_ALL_PLAN_KEY],
                         f'[{{"target":"{cp.TRAIN_TARGETS[0]}"}}]')

    def test_count_row_keeps_budget_and_remove_visible_in_narrow_pane(self):
        task, editor = self.make_editor(cp.MODE_COUNT)
        editor.add_row()
        editor.resize(320, 180)
        editor.show()
        self.app.processEvents()
        holder = editor.rows_box.itemAt(0).widget()
        budget = editor.widgets[0]['energy']
        remove = next(child for child in holder.findChildren(type(editor.add_button))
                      if child.text() == '移除')
        self.assertTrue(budget.isVisible())
        self.assertTrue(remove.isVisible())
        self.assertGreater(budget.width(), 0)
        self.assertLessEqual(remove.geometry().right(), holder.width())
        self.assertTrue(editor.widgets[0]['category'].isVisible())
        self.assertTrue(editor.widgets[0]['target'].isVisible())
        editor.close()


@unittest.skipUnless(HAS_QT, '需要 PySide6')
class ConsumptionWiringTests(unittest.TestCase):
    D0, D1 = '永恒与瞬息', '告别与焚毁'

    def setUp(self):
        self._widgets = []

    def tearDown(self):
        _dispose_widgets(*reversed(self._widgets))

    def test_first_open_window_has_room_for_inline_plan_rows(self):
        from src.config import build_config
        size = build_config('x.exe')['gui']['window_size']
        # 保持用户熟悉的 1200×800 首开；设置空间由收窄手动任务栏腾出。
        self.assertEqual((size['width'], size['height']), (1200, 800))
        self.assertEqual((size['min_width'], size['min_height']), (900, 560))
        from ok.ui.qt.tasks import tasks_page
        from src import task_settings
        task_settings.install()
        self.assertLessEqual(tasks_page.LIST_WIDTH, task_settings.TASK_LIST_WIDTH)
        self.assertLess(tasks_page.LIST_WIDTH, 372)

    def test_weekly_two_numbers_share_one_hard_total_of_three(self):
        """离屏原生数值框：单项到顶3，另一项再加时自动把前项挤回，合计永不超3。"""
        from PySide6.QtCore import QObject, Signal
        from ok.ui.qt.kit.inputs import NumberBox
        app = QApplication.instance() or QApplication([])
        class Editor(QObject):
            value_changed = Signal(object)
            def __init__(self, key, config):
                super().__init__()
                self.key, self.config = key, config
                self.spin_box = NumberBox(0, 0, cp.WEEKLY_MAX_COUNT, 1)
                self.spin_box.valueChanged.connect(self.update_config)
            def update_config(self, value):
                self.config[self.key] = value
                self.value_changed.emit(value)
        class Form(QObject):
            pass
        form = Form()
        form.config = {}
        form.config_widget_by_key = {key: Editor(key, form.config)
                                     for key in cp.WEEK_COUNT_KEYS.values()}
        self.assertTrue(consumption_ui.install_weekly_total_guard(form))
        first, second = [form.config_widget_by_key[key].spin_box for key in cp.WEEK_COUNT_KEYS.values()]
        self._widgets.extend((first, second))
        for _ in range(4):
            first.setValue(first.value() + 1)
        app.processEvents()
        self.assertEqual((first.spin_box.minimum(), first.spin_box.maximum()), (0, 3))
        self.assertEqual((first.value(), second.value()), (3, 0))
        second.setValue(1)  # 用户正在改的“告别”保留1；超额从另一项“永恒”让出，合计仍3
        app.processEvents()
        self.assertEqual((first.value(), second.value()), (2, 1))
        self.assertEqual(list(form.config.values()), [2, 1])
        plan = cp.weekly_plan({cp.WEEK_MODE_KEY: cp.MODE_ALL, **form.config})
        self.assertTrue(plan.ok)
        self.assertEqual(sum(count for _, count in plan.allocations), 3)

    def test_week_both_modes_directly_render_counts_no_edit_button_or_hidden_plan(self):
        class Task:
            config = {}
            config_type = {'自动重案回顾': {'sub_configs': {True: []}}}
            config_description = {}
            default_config = {'周本预计消耗': 60}
        task = consumption_ui.configure_weekly(Task())
        expect = [*cp.WEEK_COUNT_KEYS.values(), cp.WEEK_PREVIEW_KEY]
        self.assertEqual(task.config_type[cp.WEEK_MODE_KEY]['sub_configs'][cp.MODE_COUNT], expect)
        self.assertEqual(task.config_type[cp.WEEK_MODE_KEY]['sub_configs'][cp.MODE_ALL], expect)
        self.assertEqual([task.default_config[k] for k in cp.WEEK_COUNT_KEYS.values()], [0, 0])
        self.assertEqual(task.default_config[cp.WEEK_MODE_KEY], cp.MODE_NONE)
        for old in (cp.WEEK_COUNT_PLAN_KEY, cp.WEEK_COUNT_EDIT_KEY, cp.WEEK_COUNT_TARGET_KEY, cp.WEEK_COUNT_VALUE_KEY):
            self.assertNotIn(old, task.config_type)
            self.assertNotIn(old, task.default_config)
        for key in cp.WEEK_COUNT_KEYS.values():
            self.assertEqual(task.config_type[key], {'min': 0, 'max': cp.WEEKLY_MAX_COUNT, 'step': 1})
            self.assertIn('两项合计最多3次', task.config_description[key])

    def test_week_count_uses_two_inline_numbers_for_both_modes(self):
        base = {self.D0 + '次数': 1, self.D1 + '次数': 1}
        for mode in (cp.MODE_COUNT, cp.MODE_ALL):
            plan = cp.weekly_plan({cp.WEEK_MODE_KEY: mode, **base})
            self.assertTrue(plan.ok, plan.text)
            self.assertEqual(plan.allocations, ((self.D0, 1), (self.D1, 1)))
            self.assertIn('2 次', plan.text)
            self.assertIn('120 精力', plan.text)
        absent = cp.weekly_plan({cp.WEEK_MODE_KEY: cp.MODE_COUNT, self.D0 + '次数': 0, self.D1 + '次数': 0})
        self.assertFalse(absent.ok)
        only_second = cp.weekly_plan({cp.WEEK_MODE_KEY: cp.MODE_COUNT, self.D0 + '次数': 0, self.D1 + '次数': 2})
        self.assertTrue(only_second.ok, only_second.text)
        self.assertEqual(only_second.allocations, ((self.D1, 2),))

    def test_training_defaults_are_unselected_and_never_authorize_spending(self):
        class Task:
            default_config = {'自动历练': False}
            config_type = {'自动历练': {'sub_configs': {True: ['旧']}}}
            config_description = {}
        task = consumption_ui.configure_training(Task())
        self.assertEqual(task.default_config[cp.TRAIN_MODE_KEY], cp.MODE_NONE)
        self.assertEqual(task.default_config[cp.RATE_KEY], cp.RATE_AUTO)
        self.assertEqual(task.default_config[cp.TRAIN_COUNT_PLAN_KEY], '[]')
        self.assertEqual(task.default_config[cp.TRAIN_ALL_PLAN_KEY], '[]')
        self.assertFalse(task.default_config['自动历练'])  # 新配置默认关闭，不自行花费
        self.assertEqual(task.config_type['自动历练']['sub_configs'][True], [cp.TRAIN_MODE_KEY])
        self.assertEqual(task.config_type[cp.TRAIN_MODE_KEY]['options'], list(cp.MODES))
        self.assertEqual(task.config_type[cp.TRAIN_MODE_KEY]['sub_configs'], {
            cp.MODE_COUNT: [cp.EDIT_TRAIN_PLAN_KEY, cp.RATE_KEY, cp.TRAIN_PREVIEW_KEY],
            cp.MODE_ALL: [cp.EDIT_TRAIN_PLAN_KEY, cp.TRAIN_PREVIEW_KEY]})
        self.assertEqual(task.config_type[cp.RATE_KEY], {'type': 'drop_down', 'options': list(cp.RATE_OPTIONS)})
        self.assertEqual(task.config_type[cp.EDIT_TRAIN_PLAN_KEY], {'type': 'button', 'buttons': []})
        self.assertEqual(task.config_type[cp.TRAIN_COUNT_PLAN_KEY], {'hidden': True})
        self.assertEqual(task.config_type[cp.TRAIN_ALL_PLAN_KEY], {'hidden': True})
        self.assertEqual([b['text'] for b in task.config_type[cp.TRAIN_PREVIEW_KEY]['buttons']], ['试算'])
        # 默认配置（开关关、模式未选择）既不通过试算，也被执行闸门拒绝。
        self.assertFalse(cp.training_plan(task.default_config).ok)
        self.assertTrue(cp.execution_reason_for_training(task.default_config))
        # 只打开开关但仍未选择模式时同样不授权。
        enabled = dict(task.default_config, **{'自动历练': True})
        self.assertFalse(cp.training_plan(enabled).ok)
        self.assertTrue(cp.execution_reason_for_training(enabled))

    def test_inline_editor_is_claimed_only_by_training_plan_button(self):
        QApplication.instance() or QApplication([])
        class Task:
            config = {cp.TRAIN_MODE_KEY: cp.MODE_NONE, cp.RATE_KEY: cp.RATE_AUTO,
                      cp.TRAIN_COUNT_PLAN_KEY: '[]', cp.TRAIN_ALL_PLAN_KEY: '[]'}
        form = SimpleNamespace(task=Task(), config_widget_by_key={})
        for key in (cp.TRAIN_MODE_KEY, cp.RATE_KEY, cp.TRAIN_PREVIEW_KEY, cp.WEEK_MODE_KEY,
                    cp.WEEK_PREVIEW_KEY, cp.WEEK_COUNT_KEYS[self.D0]):
            self.assertIsNone(consumption_ui.create_inline_widget(form, key))
        editor = consumption_ui.create_inline_widget(form, cp.EDIT_TRAIN_PLAN_KEY)
        self.assertIsInstance(editor, consumption_ui.InlineTrainingPlanEditor)
        self._widgets.append(editor)
        self.assertIs(editor.task, form.task)
        self.assertIs(editor.form, form)
        # 任务对象尚未提供 config 时退回 None，不让表单构建崩溃。
        self.assertIsNone(consumption_ui.create_inline_widget(SimpleNamespace(), cp.EDIT_TRAIN_PLAN_KEY))


if __name__ == '__main__':
    unittest.main()
