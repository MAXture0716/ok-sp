"""独立「自动历练」与一键日常共用新配置；新执行器接入前只试算，不发送任何输入。"""
from contextlib import contextmanager
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from tests.test_training_cost_display import _training_task, tr

from src.daily_flow import consumption_plan as cp

AUTO = '自动历练'
ALLOW = getattr(tr, 'ALLOW', '允许消耗精力领奖')


@unittest.skipIf(tr is None, '需要 NumPy')
class StandaloneTrainingTests(unittest.TestCase):
    def setUp(self):
        self.module, self.task = _training_task()
        self.task.info_set = Mock()
        self.task.show_outcome = Mock()
        self.task.exit_after_task = False
        self.foreground = Mock()
        executor = type('E', (), {'interaction': type('I', (), {'foreground_input': self.foreground})()})()
        self.enterContext(patch.object(type(self.task), 'executor', executor))

        @contextmanager
        def lease():
            yield Mock()
        self.enterContext(patch.object(self.module, 'acquire_window_lease', lease))
        self.enterContext(patch.object(self.module, 'ActionJournal',
                                      lambda: SimpleNamespace(assert_clear=lambda: None)))

    def info(self):
        return dict(c.args for c in self.task.info_set.call_args_list)

    def test_defaults_are_shared_prototype_without_legacy_queue_or_budget(self):
        default = self.task.default_config
        self.assertIs(default[AUTO], False)
        self.assertEqual((default[tr.RATE], default[cp.TRAIN_MODE_KEY]), ('自动选择', cp.MODE_NONE))
        self.assertEqual((default[cp.TRAIN_COUNT_PLAN_KEY], default[cp.TRAIN_ALL_PLAN_KEY]), ('[]', '[]'))
        for old in (tr.RUNS, tr.BUDGET, tr.RESERVE, ALLOW, '启用历练队列', '历练队列'):
            self.assertNotIn(old, default)
        self.assertEqual(self.task.config_type[AUTO]['sub_configs'], {True: [cp.TRAIN_MODE_KEY]})
        self.assertIn('尚未接入', self.task.instructions)

    def test_default_run_is_safely_refused_without_any_input(self):
        self.task.config = dict(self.task.default_config)
        self.task.run()
        self.assertIn('未开启自动历练', self.info()[tr.STOP])
        self.assertIn('不消耗精力', self.info()[tr.ESTIMATE])
        self.assertEqual(self.foreground.call_count, 0)
        self.task.show_outcome.assert_called_once()

    def test_enabled_but_no_mode_and_valid_plan_both_stop_before_input(self):
        base = {**self.task.default_config, AUTO: True}
        for cfg, expected in ((base, '未选择精力消耗方式'),
                              ({**base, cp.TRAIN_MODE_KEY: cp.MODE_ALL,
                                cp.TRAIN_ALL_PLAN_KEY: cp.training_all_to_config(('实战锻炼',))}, '尚未接入')):
            self.task.info_set.reset_mock()
            self.task.config = cfg
            self.task.run()
            self.assertIn(expected, self.info()[tr.STOP])
            self.assertEqual(self.info()[tr.VERIFIED], '未开始')
        self.assertEqual(self.foreground.call_count, 0)

    def test_old_standalone_authorization_is_disabled_and_removed_on_migration(self):
        raw = {tr.TARGET: '日常筹备', '日常筹备': tr.EXERCISE, tr.RUNS: 3, tr.BUDGET: 90,
               tr.RESERVE: 10, tr.RATE: tr.DOUBLE, ALLOW: True, '启用历练队列': True, '历练队列': ['x']}
        config = {**self.task.default_config, **raw}
        notes = self.task.migrate_config(raw, config)
        self.assertIs(config[AUTO], False)
        self.assertEqual(config[cp.TRAIN_MODE_KEY], cp.MODE_NONE)
        for old in (tr.RUNS, tr.BUDGET, tr.RESERVE, ALLOW, '启用历练队列', '历练队列'):
            self.assertNotIn(old, config)
            self.assertNotIn(old, raw)
        self.assertTrue(any('旧版独立历练' in note for note in notes))


if __name__ == '__main__':
    unittest.main()
