"""一键日常与手动周本入口接入周本计划的离线集成测试（不启动游戏、不加载 Qt）。"""
import sys
import unittest
from types import ModuleType, SimpleNamespace
from threading import Event
from unittest.mock import Mock

from src.daily_flow import consumption_plan as cp
from src.daily_flow.modules import weekly_review, weekly_review_runner
from tests.test_daily_flow_estate import load_task


def _load_weekly_review_task_class():
    """按 load_task 的隔离方式加载真实 WeeklyReviewTask（其顶层依赖 OK 的 Qt 图标）。"""
    import importlib.util
    from pathlib import Path

    import src

    class Base:
        def __init__(self):
            self.default_config, self.config_type, self.config_description = {}, {}, {}
            self.exit_after_task = False
            self.executor = SimpleNamespace(check_enabled=Mock(), exit_event=Event())
            self.info_set, self.sleep = Mock(), Mock()
            self.log_info, self.log_warning = Mock(), Mock()

        def next_frame(self):
            return self.executor.next_frame()

    ok, kit, errors = (ModuleType(name) for name in ('ok', 'ok.ui.qt.kit', 'ok.task.exceptions'))
    ok.BaseTask = Base
    ok.og = SimpleNamespace(my_app=SimpleNamespace(ready=SimpleNamespace(emit=Mock())))
    kit.icon = lambda name: name
    errors.FinishedException = errors.TaskDisabledException = type('Stopped', (Exception,), {})
    names = ('ok', 'ok.ui.qt.kit', 'ok.task.exceptions', 'src.tasks.DailyUnifiedTask',
             'src.tasks.WeeklyReviewTask', 'src.tasks.BaseSPTask')
    saved = {name: sys.modules.get(name) for name in names}
    import src.tasks as tasks_package
    children = ('DailyUnifiedTask', 'WeeklyReviewTask', 'BaseSPTask')
    saved_children = {name: (name in vars(tasks_package), getattr(tasks_package, name, None))
                      for name in children}
    try:
        sys.modules.update({'ok': ok, 'ok.ui.qt.kit': kit, 'ok.task.exceptions': errors})
        for name in names[3:]:
            sys.modules.pop(name, None)
        file = Path(src.__file__).parent / 'tasks' / 'WeeklyReviewTask.py'
        spec = importlib.util.spec_from_file_location('test_weekly_review_task_entry', file)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module.WeeklyReviewTask
    finally:
        for name, value in saved.items():
            if value is None:
                sys.modules.pop(name, None)
            else:
                sys.modules[name] = value
        for name, (existed, value) in saved_children.items():
            if existed:
                setattr(tasks_package, name, value)
            elif name in vars(tasks_package):
                delattr(tasks_package, name)


class DailyUnifiedWeeklyWiringTests(unittest.TestCase):
    D0, D1 = '永恒与瞬息', '告别与焚毁'

    def setUp(self):
        self.task, _ = load_task()
        self.task.config = dict(self.task.default_config)

    def test_weekly_defaults_disabled_and_ledger_button_is_advanced_only(self):
        defaults = self.task.default_config
        self.assertIs(defaults['自动重案回顾'], False)
        self.assertEqual(defaults[cp.WEEK_MODE_KEY], cp.MODE_NONE)
        self.assertEqual([defaults[key] for key in cp.WEEK_COUNT_KEYS.values()], [0, 0])
        self.assertEqual(defaults['重案回顾阶段'], '最高已解锁')
        self.assertIs(defaults[weekly_review_runner.ASSEMBLE_KEY], False)
        self.assertIn(weekly_review.LEDGER_UI_KEY, self.task.advanced_keys)
        self.assertNotIn(weekly_review.LEDGER_UI_KEY, defaults)
        self.assertNotIn(cp.WEEK_MODE_KEY, self.task.advanced_keys)

    def test_disabled_weekly_never_adds_a_module(self):
        for value in (False, 1, 'true', None):
            self.task.config['自动重案回顾'] = value
            modules = self.task.build_modules()
            self.assertNotIn('weekly_review', [module.module_id for module in modules])
        self.task.config.pop('自动重案回顾')
        self.assertNotIn('weekly_review', [module.module_id for module in self.task.build_modules()])

    def test_enabled_without_mode_is_reported_as_not_authorised(self):
        self.task.config['自动重案回顾'] = True
        modules = self.task.build_modules()
        self.assertNotIn('weekly_review', [module.module_id for module in modules])
        skip = next(s for s in self.task._build_skips if s.module_id == 'weekly_review')
        self.assertEqual(skip.status.name, 'NOT_AUTHORIZED')
        self.assertIn('未选择', skip.note)
        self.task.info_set.assert_any_call('重案回顾（每周）', skip.note)

    def test_enabled_valid_plan_runs_weekly_after_mail_and_before_gift(self):
        self.task.config.update({'自动重案回顾': True, cp.WEEK_MODE_KEY: cp.MODE_ALL,
                                 self.D0 + '次数': 2, self.D1 + '次数': 1})
        modules = self.task.build_modules()
        ids = [module.module_id for module in modules]
        self.assertIn('weekly_review', ids)
        self.assertLess(ids.index('mail'), ids.index('weekly_review'))
        self.assertLess(ids.index('weekly_review'), ids.index('gift'))
        weekly = next(module for module in modules if module.module_id == 'weekly_review')
        self.assertEqual(weekly.entries, ((self.D0, 2), (self.D1, 1)))
        self.assertFalse(any(s.module_id == 'weekly_review' for s in self.task._build_skips))

    def test_legacy_weekly_toggle_is_migrated_and_new_key_wins(self):
        migrate = self.task.__class__.__init__.__globals__['migrate_config']
        raw = {'重案回顾（每周）': True, '周本预计消耗': 60}
        config = {**self.task.default_config, **raw}
        notes = migrate(raw, config)
        self.assertIs(config['自动重案回顾'], True)
        self.assertNotIn('重案回顾（每周）', config)
        self.assertNotIn('周本预计消耗', config)
        self.assertEqual(config[cp.WEEK_MODE_KEY], cp.MODE_NONE)
        self.assertTrue(any('自动重案回顾' in note for note in notes))

        raw = {'自动重案回顾': False, '重案回顾（每周）': True, cp.WEEK_MODE_KEY: cp.MODE_COUNT,
               self.D0 + '次数': 2, self.D1 + '次数': 1}
        config = {**self.task.default_config, **raw}
        migrate(raw, config)
        self.assertIs(config['自动重案回顾'], False)  # 新键已经存在，以新键为准
        self.assertNotIn('重案回顾（每周）', config)
        self.assertEqual(config[cp.WEEK_MODE_KEY], cp.MODE_COUNT)
        self.assertEqual([config[self.D0 + '次数'], config[self.D1 + '次数']], [2, 1])

    def test_renamed_public_weekly_keys_keep_saved_values_and_drop_old_keys(self):
        migrate = self.task.__class__.__init__.__globals__['migrate_config']
        raw = {
            cp.LEGACY_WEEK_MODE_KEY: cp.MODE_COUNT,
            self.D0 + '次数': 2, self.D1 + '次数': 1,
            weekly_review_runner.LEGACY_ASSEMBLE_KEY: True,
            weekly_review.LEGACY_LEDGER_UI_KEY: '旧按钮项',
            cp.LEGACY_WEEK_PREVIEW_KEY: True,
        }
        config = {**self.task.default_config, **raw}
        notes = migrate(raw, config)
        self.assertEqual(config[cp.WEEK_MODE_KEY], cp.MODE_COUNT)
        self.assertIs(config[weekly_review_runner.ASSEMBLE_KEY], True)
        self.assertEqual([config[self.D0 + '次数'], config[self.D1 + '次数']], [2, 1])
        for old in (cp.LEGACY_WEEK_MODE_KEY, weekly_review_runner.LEGACY_ASSEMBLE_KEY,
                    weekly_review.LEGACY_LEDGER_UI_KEY, cp.LEGACY_WEEK_PREVIEW_KEY):
            self.assertNotIn(old, raw)
            self.assertNotIn(old, config)
        self.assertTrue(any('重案回顾精力消耗' in note for note in notes))

        raw = {cp.LEGACY_WEEK_MODE_KEY: cp.MODE_ALL, cp.WEEK_MODE_KEY: cp.MODE_COUNT,
               self.D0 + '次数': 1, self.D1 + '次数': 0}
        config = {**self.task.default_config, **raw}
        migrate(raw, config)
        self.assertEqual(config[cp.WEEK_MODE_KEY], cp.MODE_COUNT)
        self.assertNotIn(cp.LEGACY_WEEK_MODE_KEY, config)


class WeeklyReviewTaskEntryTests(unittest.TestCase):
    D0, D1 = '永恒与瞬息', '告别与焚毁'

    def setUp(self):
        cls = _load_weekly_review_task_class()
        self.task = cls()
        self.task.config = dict(self.task.default_config)

    def test_manual_entry_has_weekly_settings_and_no_training_section(self):
        defaults = self.task.default_config
        self.assertEqual(defaults[cp.WEEK_MODE_KEY], cp.MODE_NONE)
        self.assertEqual([defaults[key] for key in cp.WEEK_COUNT_KEYS.values()], [0, 0])
        self.assertEqual(defaults['重案回顾阶段'], '最高已解锁')
        self.assertEqual(self.task.advanced_keys, ('保存执行报告', '总超时（秒）', weekly_review.LEDGER_UI_KEY))
        self.assertEqual(self.task.icon, 'scan')
        self.assertEqual(self.task.name, '自动重案回顾')
        self.assertEqual(self.task.config_type['重案回顾阶段']['options'],
                         ['最高已解锁', '一阶', '二阶', '三阶', '四阶', '五阶', '六阶'])
        self.assertNotIn('自动历练', defaults)
        self.assertNotIn('自动重案回顾', defaults)  # 单独入口本身就是开关

    def test_manual_entry_blocks_unselected_and_builds_valid_plan(self):
        self.assertEqual(self.task.build_modules(), [])
        skip = self.task._build_skips[0]
        self.assertEqual((skip.module_id, skip.status.name), ('weekly_review', 'NOT_AUTHORIZED'))
        self.assertIn('未选择', skip.note)

        self.task.config.update({cp.WEEK_MODE_KEY: cp.MODE_COUNT,
                                 self.D0 + '次数': 0, self.D1 + '次数': 1})
        modules = self.task.build_modules()
        self.assertEqual([m.module_id for m in modules], ['weekly_review'])
        self.assertEqual(modules[0].entries, ((self.D1, 1),))

        self.task.config.update({self.D0 + '次数': 3, self.D1 + '次数': 1})
        self.assertEqual(self.task.build_modules(), [])
        self.assertEqual(self.task._build_skips[0].status.name, 'NOT_AUTHORIZED')
        self.assertIn('3', self.task._build_skips[0].note)

    def test_assemble_switch_is_explicitly_unadapted(self):
        from types import SimpleNamespace

        from src.daily_flow.contracts import ModuleStatus
        from src.daily_flow.modules.weekly_review_runner import WeeklyReviewModule

        self.task.config.update({cp.WEEK_MODE_KEY: cp.MODE_COUNT, self.D0 + '次数': 1,
                                 weekly_review_runner.ASSEMBLE_KEY: True})
        self.assertEqual([m.module_id for m in self.task.build_modules()], ['weekly_review'])
        self.assertIsNone(cp.execution_reason_for_weekly(self.task.config))

        class _MustNotBeTouched:
            def __getattr__(self, name):
                raise AssertionError(f'未适配的装配开关在发送输入前必须停手，不应访问 {name}')

        task = SimpleNamespace(config=self.task.config)
        module = WeeklyReviewModule(ledger=object(), dungeon=self.D0, claim_allowed=True)
        result = module.run(task, _MustNotBeTouched(), _MustNotBeTouched())
        self.assertEqual(result.status, ModuleStatus.NOT_IMPLEMENTED)
        self.assertEqual((result.actions, result.verified_actions, result.returned_home), (0, 0, True))
        self.assertIn('尚未实机验证', result.note)
        self.assertIn('未发送输入', result.note)

        self.task.config[weekly_review_runner.ASSEMBLE_KEY] = 'yes'
        result = module.run(task, _MustNotBeTouched(), _MustNotBeTouched())
        self.assertEqual(result.status, ModuleStatus.NOT_AUTHORIZED)
        self.assertEqual(result.actions, 0)
        self.assertIn('设置无效', result.note)
        self.assertIn('未发送输入', result.note)


class WeeklyFailureClassificationTests(unittest.TestCase):
    def test_weekly_safe_stop_messages_have_known_causes(self):
        from src.daily_flow.failure import Kind, known_cause

        stopped = ('周本连续扫描鼠标回中失败，已停止转动', '周本连续扫描线程未按时停止，已松开右键',
                   '不支持的并发活动点按', '周本平滑转向尺寸不明', '周本平滑转向步长无效',
                   '周本连续扫描尺寸不明', '周本连续扫描参数无效', '周本抬头尺寸不明')
        for text in stopped:
            cause = known_cause(text)
            self.assertIsNotNone(cause, text)
            self.assertEqual(cause.kind, Kind.STOPPED, text)
        blocked = ('周本平滑转向起点被遮挡，未调整视角', '周本平滑转向鼠标未回中，未调整视角',
                   '周本连续扫描起点被遮挡，未调整视角', '周本连续扫描鼠标未到起点，未调整视角',
                   '周本抬头回中坐标核对失败或被遮挡，未调整视角', '周本抬头鼠标回中未确认，未调整视角')
        for text in blocked:
            cause = known_cause(text)
            self.assertIsNotNone(cause, text)
            self.assertEqual(cause.kind, Kind.FOCUS, text)


if __name__ == '__main__':
    unittest.main()
