"""历练的离屏说明与预计消耗，以及新旧配置的迁移和保存。不开界面、不发输入。

一键日常不再有领取倍率/场数/预算/预留，开启「自动历练」并选中目标即授权；
独立历练没有 ALLOW 键，点击运行即授权，仍保留单倍/双倍及场数、预算、预留。
"""
from contextlib import contextmanager
import importlib.util
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from types import ModuleType, SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from src.daily_flow.journal import NoPendingJournal
from tests.test_coffee_pending_isolation import _ok_task_modules

try:
    from src.daily_flow.modules import training_run as tr
except ModuleNotFoundError as exc:
    if exc.name != 'numpy':
        raise
    tr = None

HAS_OK = importlib.util.find_spec('ok') is not None
AUTO = '自动历练'


def _training_task():
    """在替身或真实 OK 上构造 TrainingTask，只跳过 BaseTask 的运行环境初始化。"""
    stubs = _ok_task_modules()
    if stubs:
        errors = ModuleType('ok.task.exceptions')
        errors.TaskDisabledException = type('TaskDisabledException', (Exception,), {})
        stubs.update({'ok.task': ModuleType('ok.task'), 'ok.task.exceptions': errors})

    def base_init(self, *args, **kwargs):
        self.default_config, self.config_type, self.config_description = {}, {}, {}
        self.description = ''

    with patch.dict(sys.modules, stubs):
        from src.tasks import TrainingTask as module
        with patch('src.tasks.CombatTask.BaseTask.__init__', base_init), \
                patch('src.tasks.CombatTask.icon', return_value=None):
            task = module.TrainingTask()
    return module, task


@unittest.skipIf(tr is None, '需要 NumPy')
class StandaloneTrainingDisplayTests(unittest.TestCase):
    def setUp(self):
        self.module, self.task = _training_task()
        self.task.info_set = Mock()
        self.task.exit_after_task = False
        native = SimpleNamespace(hwnd_window=SimpleNamespace(visible_monitors=[]))
        executor = SimpleNamespace(interaction=SimpleNamespace(foreground_input=Mock(return_value=native)))
        self.enterContext(patch.object(type(self.task), 'executor', property(lambda _: executor), create=True))

        @contextmanager
        def lease():
            yield Mock()
        self.enterContext(patch.object(self.module, 'acquire_window_lease', lease))
        self.enterContext(patch.object(self.module, 'ActionJournal', NoPendingJournal))

    def shown(self):
        return dict(c.args for c in self.task.info_set.call_args_list).get(tr.ESTIMATE)

    def test_new_config_is_single_without_allow_and_description_matches(self):
        default = self.task.default_config
        self.assertEqual(default[tr.RATE], tr.SINGLE)
        self.assertEqual((default[tr.RUNS], default[tr.BUDGET], default[tr.RESERVE]), (1, 0, 0))
        self.assertNotIn(tr.ALLOW, default)
        self.assertNotIn(tr.ALLOW, self.task.config_type)
        self.task.config = dict(default)
        self.assertEqual(tr.cost(self.task), 30)
        self.assertIs(tr.authorized(self.task), True)  # 点击运行即授权，不需要 ALLOW 键
        instructions = getattr(self.task, 'instructions', None) or ''
        self.assertIn('点击运行即视为授权消耗精力', instructions)
        self.assertIn('默认单倍 30', instructions)
        self.assertIn('双倍 60', instructions)
        self.assertIn('点击运行即授权消耗精力', self.task.description)
        self.assertIn('F10', self.task.description)

    def test_estimate_is_shown_before_training_and_reasons_block_promise(self):
        seen = []

        def train(task, *args, **kwargs):
            seen.append(self.shown())
            return '模拟结果'

        with patch.object(tr, 'run_training', side_effect=train) as run:
            for change, expected in (
                    ({}, '单倍 30 精力/场 · 单场 · 本轮预计最多 1 场、30 精力'),
                    ({tr.ALLOW: False}, '最多 1 场、30 精力'),  # 旧 ALLOW 不再拦截独立历练
                    ({tr.RATE: tr.DOUBLE}, '双倍 60 精力/场 · 单场 · 本轮预计最多 1 场、60 精力')):
                self.task.config = {**self.task.default_config, **change}
                self.task.run()
                self.assertIn(expected, seen[-1])
                self.assertIn('不是实际扣除', seen[-1])
            self.assertEqual(run.call_count, 3)
            self.assertIn('领取倍率无效', tr.estimate({**self.task.default_config, tr.RATE: '无效'}).text())
            for change, reason in ((({'日常筹备': '请选择副本'}), '副本'),
                                   ({tr.TARGET: '重案回顾', '重案回顾': '永恒与瞬息'}, '重案回顾')):
                self.task.config = {**self.task.default_config, **change}
                self.task.run()
                self.assertIn(reason, self.shown())
                self.assertNotIn('最多', self.shown())
            self.assertEqual(run.call_count, 3)


@unittest.skipIf(tr is None or not HAS_OK, '需要 NumPy 与 OK 运行库')
class SavedConfigTests(unittest.TestCase):
    """用 OK 真实的 Config 读取已保存的 json，确认新默认值只用于缺失的键。"""

    def load(self, name, default, saved):
        from ok.util.config import Config
        folder = self.enterContext(TemporaryDirectory())
        if saved is not None:
            Path(folder, f'{name}.json').write_text(json.dumps(saved, ensure_ascii=False), encoding='utf-8')
        return Config(name, default, folder=folder)

    def test_new_defaults_drop_daily_training_controls_and_standalone_allow(self):
        from tests.test_daily_flow_estate import load_task
        daily_task = load_task()[0]
        daily = daily_task.default_config
        standalone_task = _training_task()[1]
        standalone = standalone_task.default_config
        for key in (tr.RUNS, tr.BUDGET, tr.RESERVE):
            self.assertNotIn(key, daily)
            self.assertNotIn(key, daily_task.config_type)
        self.assertEqual(daily[tr.RATE], '自动选择')  # 新「次数消耗」的领取倍率，不是旧按场限额。
        self.assertIs(daily[AUTO], False)
        fresh_daily = dict(self.load('DailyUnifiedTask', daily, None))
        for key in (tr.RUNS, tr.BUDGET, tr.RESERVE):
            self.assertNotIn(key, fresh_daily)
        self.assertEqual(fresh_daily[tr.RATE], '自动选择')
        self.assertIs(fresh_daily[AUTO], False)
        self.assertNotIn(tr.ALLOW, standalone)
        self.assertNotIn(tr.ALLOW, standalone_task.config_type)
        self.assertEqual((standalone[tr.RATE], standalone[tr.RUNS], standalone[tr.BUDGET],
                          standalone[tr.RESERVE]), (tr.SINGLE, 1, 0, 0))
        fresh_standalone = dict(self.load('TrainingTask', standalone, None))
        self.assertEqual(fresh_standalone[tr.RATE], tr.SINGLE)
        self.assertNotIn(tr.ALLOW, fresh_standalone)

    def test_daily_training_authorization_is_auto_selection(self):
        from tests.test_daily_flow_estate import load_task
        daily = load_task()[0].default_config
        base = {**daily, tr.TARGET: '日常筹备', '日常筹备': tr.EXERCISE}
        for config, allowed in (({**base, tr.ALLOW: True}, False),
                                ({**base, AUTO: True, tr.ALLOW: False}, True),
                                ({**daily, AUTO: True, tr.ALLOW: True}, False)):
            with self.subTest(config=config, allowed=allowed):
                self.assertIs(tr.authorized(SimpleNamespace(config=config)), allowed)
                estimate = tr.estimate(config, daily=True)
                if allowed:
                    self.assertIn('双倍优先', estimate.text())
                    self.assertGreater(estimate.max_energy, 0)
                else:
                    self.assertIn('不消耗精力', estimate.text())
                    self.assertEqual(estimate.max_energy, 0)
        saved = self.load('DailyUnifiedTask', daily, {
            AUTO: True, tr.TARGET: '日常筹备', '日常筹备': tr.EXERCISE,
            tr.ALLOW: False, tr.RATE: tr.DOUBLE, tr.RUNS: 3, tr.BUDGET: 90, tr.RESERVE: 10})
        kept = dict(saved)
        for key in (tr.RUNS, tr.BUDGET, tr.RESERVE):
            self.assertNotIn(key, kept)
        # 原生 Config 只做键合并；真正的 DailyUnifiedTask.migrate_config 会识别旧值并清除（见下）。
        self.assertEqual((kept[AUTO], kept[tr.RATE]), (True, tr.DOUBLE))
        self.assertFalse(kept.get(tr.ALLOW, False))
        self.assertIs(tr.authorized(SimpleNamespace(config=kept)), True)

    def test_saved_standalone_choices_survive_without_allow(self):
        standalone = _training_task()[1].default_config
        old = dict(self.load('TrainingTask', standalone, {tr.RATE: tr.DOUBLE, tr.ALLOW: True}))
        self.assertNotIn(tr.ALLOW, old)
        self.assertEqual((old[tr.RATE], old[tr.RUNS], old[tr.BUDGET], old[tr.RESERVE]),
                         (tr.DOUBLE, 1, 0, 0))
        self.assertEqual((tr.estimate(old).max_runs, tr.estimate(old).max_energy), (1, 60))
        self.assertIs(tr.authorized(SimpleNamespace(config=old)), True)
        kept = dict(self.load('TrainingTask', standalone, {tr.RUNS: 3, tr.BUDGET: 60, tr.ALLOW: True}))
        self.assertNotIn(tr.ALLOW, kept)
        self.assertEqual((kept[tr.RUNS], kept[tr.BUDGET], kept[tr.RESERVE]), (3, 60, 0))
        self.assertEqual((tr.estimate(kept).max_runs, tr.estimate(kept).max_energy), (2, 60))
        reserved = dict(self.load('TrainingTask', standalone, {tr.RESERVE: 10}))
        self.assertEqual(reserved[tr.RESERVE], 10)

    def test_daily_legacy_migration_removes_controls_and_uses_auto(self):
        from ok.util.config import Config
        from src.tasks.DailyUnifiedTask import DailyUnifiedTask

        def migrate(saved):
            with TemporaryDirectory() as folder, patch.object(Config, 'config_folder', folder):
                path = Path(folder, 'DailyUnifiedTask.json')
                path.write_text(json.dumps(saved, ensure_ascii=False), encoding='utf-8')
                task = DailyUnifiedTask(executor=SimpleNamespace(scene=None), app=None)
                task.load_config()
                return dict(task.config), json.loads(path.read_text(encoding='utf-8')), getattr(task, 'migration_notes', [])

        # 旧版多场却预算 0，本来就不会入场；迁移移除旧控件并关闭自动历练，旧 ALLOW=True 不再授权。
        raw = {tr.TARGET: '日常筹备', '日常筹备': tr.EXERCISE, tr.RUNS: 5, tr.BUDGET: 0,
               tr.RATE: tr.DOUBLE, tr.ALLOW: True}
        config, disk, notes = migrate(raw)
        for kept in (config, disk):
            for key in (tr.RUNS, tr.BUDGET, tr.RESERVE):
                self.assertNotIn(key, kept)
            self.assertEqual(kept[tr.RATE], '自动选择')
        self.assertEqual(config[AUTO], False)
        self.assertFalse(config.get(tr.ALLOW, False))
        self.assertTrue(notes)
        self.assertFalse(tr.authorized(SimpleNamespace(config=config)))
        self.assertFalse(tr.authorized(SimpleNamespace(config={**config, tr.ALLOW: True})))
        self.assertIn('不消耗精力', tr.estimate(config, daily=True).text())
        # 旧版明确只打一场且预算够单场时，迁移为显式 AUTO 选择并移除旧控件；授权由 AUTO 决定。
        raw = {tr.TARGET: '日常筹备', '日常筹备': tr.EXERCISE, tr.RUNS: 1, tr.BUDGET: 30,
               tr.RATE: tr.SINGLE, tr.ALLOW: False}
        config, disk, notes = migrate(raw)
        for kept in (config, disk):
            for key in (tr.RUNS, tr.BUDGET, tr.RESERVE):
                self.assertNotIn(key, kept)
            self.assertEqual(kept[tr.RATE], '自动选择')
        self.assertEqual(config[AUTO], True)
        self.assertFalse(config.get(tr.ALLOW, False))
        self.assertTrue(notes)
        self.assertIs(tr.authorized(SimpleNamespace(config=config)), True)
        self.assertIn('双倍优先', tr.estimate(config, daily=True).text())


if __name__ == '__main__':
    unittest.main()
