"""历练的离屏说明与预计消耗，以及新旧配置的迁移和保存。不开界面、不发输入。

一键日常有「消耗全部 / 消耗部分」两种模式：全部沿用自动倍率；部分保留单倍/双倍、预算和预留。
一键日常须开启自动历练、选中目标并允许消耗精力领奖；独立历练没有 ALLOW 键，点击运行即授权。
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
        self.task.default_config['按培养目标选副本'] = False  # 这里和子类只测下拉框里的副本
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
        self.assertIs(default[tr.ALLOW], False)
        self.assertNotIn(tr.ALLOW, self.task.config_type)
        self.task.config = dict(default)
        self.assertEqual(tr.cost(self.task), 30)
        self.assertIs(tr.authorized(self.task), False)
        instructions = getattr(self.task, 'instructions', None) or ''
        self.assertIn('授权后默认单倍 30', instructions)
        self.assertIn('默认单倍 30', instructions)
        self.assertIn('双倍 60', instructions)
        self.assertIn('授权后才消耗精力', self.task.description)
        self.assertIn('F10', self.task.description)

    def test_estimate_is_shown_before_training_and_reasons_block_promise(self):
        seen = []

        def train(task, *args, **kwargs):
            seen.append(self.shown())
            return '模拟结果'

        with patch.object(tr, 'run_training', side_effect=train) as run:
            for change, expected in (
                    ({tr.ALLOW: True}, '单倍 30 精力/场 · 单场 · 本轮预计最多 1 场、30 精力'),
                    ({tr.ALLOW: True, tr.RATE: tr.DOUBLE}, '最多 1 场、60 精力')):
                self.task.config = {**self.task.default_config, **change}
                self.task.run()
                self.assertIn(expected, seen[-1])
                self.assertIn('不是实际扣除', seen[-1])
            self.task.config = dict(self.task.default_config)
            self.task.run()
            self.assertIn('未授权', seen[-1])
            self.assertNotIn('最多', seen[-1])
            self.assertEqual(run.call_count, 3)
            self.assertIn('领取倍率无效', tr.estimate({**self.task.default_config, tr.ALLOW: True, tr.RATE: '无效'}).text())
            for change, reason in ((({'日常筹备': '请选择副本'}), '副本'),
                                   ({tr.TARGET: '重案回顾', '重案回顾': '永恒与瞬息'}, '重案回顾')):
                self.task.config = {**self.task.default_config, tr.ALLOW: True, **change}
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

    def test_new_defaults_expose_daily_spend_mode_and_standalone_allow(self):
        from tests.test_daily_flow_estate import load_task
        daily_task = load_task()[0]
        daily = daily_task.default_config
        standalone_task = _training_task()[1]
        standalone = standalone_task.default_config
        self.assertNotIn(tr.RUNS, daily)
        self.assertEqual((daily[tr.SPEND], daily[tr.RATE], daily[tr.BUDGET], daily[tr.RESERVE]),
                         (tr.SPEND_ALL, tr.SINGLE, 180, 0))
        self.assertEqual(daily_task.config_type[tr.SPEND]['options'], [tr.SPEND_ALL, tr.SPEND_PART])
        for key in (tr.RATE, tr.BUDGET, tr.RESERVE):
            self.assertIn(key, daily)
            self.assertIn(key, daily_task.config_type)
        self.assertIs(daily[AUTO], False)
        self.assertIs(daily[tr.ALLOW], False)
        fresh_daily = dict(self.load('DailyUnifiedTask', daily, None))
        for key in (tr.RUNS,):
            self.assertNotIn(key, fresh_daily)
        self.assertEqual((fresh_daily[tr.SPEND], fresh_daily[tr.BUDGET]), (tr.SPEND_ALL, 180))
        self.assertIs(fresh_daily[AUTO], False)
        self.assertIs(standalone[tr.ALLOW], False)
        self.assertNotIn(tr.ALLOW, standalone_task.config_type)
        self.assertEqual((standalone[tr.RATE], standalone[tr.RUNS], standalone[tr.BUDGET],
                          standalone[tr.RESERVE]), (tr.SINGLE, 1, 0, 0))
        fresh_standalone = dict(self.load('TrainingTask', standalone, None))
        self.assertEqual(fresh_standalone[tr.RATE], tr.SINGLE)
        self.assertIs(fresh_standalone[tr.ALLOW], False)

    def test_daily_training_authorization_requires_allow_target_and_mode(self):
        from tests.test_daily_flow_estate import load_task
        daily = load_task()[0].default_config
        base = {**daily, tr.TARGET: '日常筹备', '日常筹备': tr.EXERCISE}
        # 授权与调度门槛分开：ALLOW 只控制是否允许花费精力；目标未选/自动历练关闭仍不进入调度。
        self.assertIs(tr.authorized(SimpleNamespace(config={**base, tr.ALLOW: True})), True)
        for config in ({**base, AUTO: True, tr.ALLOW: True},
                       {**base, AUTO: True, tr.ALLOW: True, tr.SPEND: tr.SPEND_PART}):
            with self.subTest(allowed=config):
                self.assertIs(tr.authorized(SimpleNamespace(config=config)), True)
                estimate = tr.estimate(config, daily=True)
                if config.get(tr.SPEND) == tr.SPEND_PART:
                    self.assertEqual((estimate.rate, estimate.cost, estimate.max_runs), (tr.SINGLE, 30, 6))
                else:
                    self.assertIn('双倍优先', estimate.text())
                self.assertGreater(estimate.max_energy, 0)
        for config in ({**base, AUTO: True, tr.ALLOW: False},
                       {**base, AUTO: False, tr.ALLOW: False}):
            with self.subTest(denied=config):
                self.assertIs(tr.authorized(SimpleNamespace(config=config)), False)
                estimate = tr.estimate(config, daily=True)
                self.assertIn('不消耗精力', estimate.text())
                self.assertEqual(estimate.max_energy, 0)
        saved = self.load('DailyUnifiedTask', daily, {
            AUTO: True, tr.TARGET: '日常筹备', '日常筹备': tr.EXERCISE,
            tr.ALLOW: False, tr.RATE: tr.DOUBLE, tr.RUNS: 3, tr.BUDGET: 90, tr.RESERVE: 10})
        # Config 直接读取旧 JSON 时先补入新默认值；真实任务的 migrate_config 会把没有模式键的旧配置落为消耗部分。
        kept = dict(saved)
        kept[tr.SPEND] = tr.SPEND_PART
        self.assertNotIn(tr.RUNS, kept)
        self.assertEqual((kept[tr.SPEND], kept[tr.RATE], kept[tr.BUDGET], kept[tr.RESERVE]),
                         (tr.SPEND_PART, tr.DOUBLE, 90, 10))
        self.assertEqual((kept[AUTO], kept[tr.ALLOW]), (True, False))
        self.assertIs(tr.authorized(SimpleNamespace(config=kept)), False)
        kept[tr.ALLOW] = True
        self.assertIs(tr.authorized(SimpleNamespace(config=kept)), True)
        plan = tr.estimate(kept, daily=True)
        self.assertEqual((plan.rate, plan.cost, plan.max_runs, plan.max_energy), (tr.DOUBLE, 60, 1, 60))

    def test_saved_standalone_choices_survive_with_explicit_allow(self):
        standalone = _training_task()[1].default_config
        old = dict(self.load('TrainingTask', standalone, {tr.RATE: tr.DOUBLE, tr.ALLOW: True}))
        self.assertIs(old[tr.ALLOW], True)
        self.assertEqual((old[tr.RATE], old[tr.RUNS], old[tr.BUDGET], old[tr.RESERVE], old[tr.ALLOW]),
                         (tr.DOUBLE, 1, 0, 0, True))
        self.assertEqual((tr.estimate(old).max_runs, tr.estimate(old).max_energy), (1, 60))
        self.assertIs(tr.authorized(SimpleNamespace(config=old)), True)
        # 旧 json 没有授权键时补入默认 False，不能静默开始消耗。
        missing = dict(self.load('TrainingTask', standalone, {tr.RATE: tr.DOUBLE}))
        self.assertIs(missing[tr.ALLOW], False)
        self.assertIs(tr.authorized(SimpleNamespace(config=missing)), False)
        self.assertEqual((tr.estimate(missing).max_runs, tr.estimate(missing).max_energy), (0, 0))
        kept = dict(self.load('TrainingTask', standalone, {tr.RUNS: 3, tr.BUDGET: 60, tr.ALLOW: True}))
        self.assertIs(kept[tr.ALLOW], True)
        self.assertEqual((kept[tr.RUNS], kept[tr.BUDGET], kept[tr.RESERVE], kept[tr.ALLOW]), (3, 60, 0, True))
        self.assertEqual((tr.estimate(kept).max_runs, tr.estimate(kept).max_energy), (2, 60))
        reserved = dict(self.load('TrainingTask', standalone, {tr.RESERVE: 10}))
        self.assertEqual(reserved[tr.RESERVE], 10)
        self.assertIs(reserved[tr.ALLOW], False)

    def test_daily_legacy_migration_preserves_partial_spend_and_authorization(self):
        from ok.util.config import Config
        from src.tasks.DailyUnifiedTask import DailyUnifiedTask

        def migrate(saved):
            with TemporaryDirectory() as folder, patch.object(Config, 'config_folder', folder):
                path = Path(folder, 'DailyUnifiedTask.json')
                path.write_text(json.dumps(saved, ensure_ascii=False), encoding='utf-8')
                task = DailyUnifiedTask(executor=SimpleNamespace(scene=None), app=None)
                task.load_config()
                return dict(task.config), json.loads(path.read_text(encoding='utf-8')), getattr(task, 'migration_notes', [])

        # 旧版多场却预算 0，本来就不会入场；迁移关闭自动历练和授权，不明降为消耗全部。
        raw = {tr.TARGET: '日常筹备', '日常筹备': tr.EXERCISE, tr.RUNS: 5, tr.BUDGET: 0,
               tr.RATE: tr.DOUBLE, tr.ALLOW: True}
        config, disk, notes = migrate(raw)
        for kept in (config, disk):
            self.assertNotIn(tr.RUNS, kept)
            self.assertEqual((kept[tr.SPEND], kept[tr.RATE], kept[tr.BUDGET]), (tr.SPEND_PART, tr.DOUBLE, 0))
        self.assertEqual((config[AUTO], config[tr.ALLOW]), (True, False))
        self.assertTrue(notes)
        self.assertFalse(tr.authorized(SimpleNamespace(config=config)))
        # 迁移后原授权关闭；用户之后主动重新允许精力消耗，才按保留的单倍/双倍与预算生效。
        self.assertTrue(tr.authorized(SimpleNamespace(config={**config, tr.ALLOW: True})))
        self.assertIn('不消耗精力', tr.estimate(config, daily=True).text())
        # 旧版明确只打一场且预算够单场：迁移保留自动选择、原倍率/预算与授权状态。
        raw = {tr.TARGET: '日常筹备', '日常筹备': tr.EXERCISE, tr.RUNS: 1, tr.BUDGET: 30,
               tr.RATE: tr.SINGLE, tr.ALLOW: False}
        config, disk, notes = migrate(raw)
        for kept in (config, disk):
            self.assertNotIn(tr.RUNS, kept)
            self.assertEqual((kept[tr.SPEND], kept[tr.RATE], kept[tr.BUDGET]), (tr.SPEND_PART, tr.SINGLE, 30))
        self.assertEqual((config[AUTO], config[tr.ALLOW]), (True, False))
        self.assertTrue(notes)
        self.assertIs(tr.authorized(SimpleNamespace(config=config)), False)
        self.assertIn('不消耗精力', tr.estimate(config, daily=True).text())
        config[tr.ALLOW] = True
        self.assertIs(tr.authorized(SimpleNamespace(config=config)), True)
        plan = tr.estimate(config, daily=True)
        self.assertEqual((plan.rate, plan.cost, plan.max_runs, plan.max_energy), (tr.SINGLE, 30, 1, 30))


if __name__ == '__main__':
    unittest.main()
