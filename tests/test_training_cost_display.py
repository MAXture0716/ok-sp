"""独立历练的离屏说明与预计消耗，以及 OK 保存配置在新默认值下的保留。不开界面、不发输入。"""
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
        with patch('src.tasks.CombatTask.BaseSPTask.__init__', base_init), \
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

    def test_new_config_is_single_and_description_matches(self):
        self.assertEqual(self.task.default_config[tr.RATE], tr.SINGLE)
        self.assertIs(self.task.default_config[tr.ALLOW], False)
        instructions = getattr(self.task, 'instructions', None) or ''
        self.assertIn('默认单倍 30', instructions)
        self.assertIn('双倍 60', instructions)
        self.assertIn('F10', self.task.description)
        self.assertEqual((self.task.default_config[tr.RUNS], self.task.default_config[tr.BUDGET]), (1, 0))

    def test_estimate_is_shown_before_training_and_reasons_block_promise(self):
        seen = []

        def train(task, *args, **kwargs):
            seen.append(self.shown())
            return '模拟结果'

        with patch.object(tr, 'run_training', side_effect=train) as run:
            for change, expected in (({tr.ALLOW: True}, '单倍 30 精力/场 · 单场 · 本轮预计最多 1 场、30 精力'),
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

    def test_new_defaults_drop_daily_training_controls_and_keep_standalone_allow(self):
        from src.daily_flow import consumption_plan as cp
        from tests.test_daily_flow_estate import load_task
        daily_task = load_task()[0]
        daily = daily_task.default_config
        standalone_task = _training_task()[1]
        standalone = standalone_task.default_config
        # 一键日常：旧场数/预算/预留与「允许消耗精力领奖」已移出界面，改由消耗计划授权。
        for key in (tr.RUNS, tr.BUDGET, tr.RESERVE, tr.ALLOW):
            self.assertNotIn(key, daily)
            self.assertNotIn(key, daily_task.config_type)
        self.assertEqual(daily[tr.RATE], cp.RATE_AUTO)  # 新「次数消耗」的领取倍率，不是旧按场限额。
        self.assertEqual(daily[cp.TRAIN_MODE_KEY], cp.MODE_NONE)
        self.assertIs(daily[AUTO], False)
        fresh_daily = dict(self.load('DailyUnifiedTask', daily, None))
        for key in (tr.RUNS, tr.BUDGET, tr.RESERVE, tr.ALLOW):
            self.assertNotIn(key, fresh_daily)
        self.assertEqual(fresh_daily[tr.RATE], cp.RATE_AUTO)
        self.assertEqual(fresh_daily[cp.TRAIN_MODE_KEY], cp.MODE_NONE)
        self.assertIs(fresh_daily[AUTO], False)
        # 独立历练保留 v0.36 的授权键、倍率、场数、预算与预留。
        self.assertIs(standalone[tr.ALLOW], False)
        for key in (tr.RATE, tr.RUNS, tr.BUDGET, tr.RESERVE):
            self.assertIn(key, standalone_task.config_type)
        self.assertEqual((standalone[tr.RATE], standalone[tr.RUNS], standalone[tr.BUDGET],
                          standalone[tr.RESERVE]), (tr.SINGLE, 1, 0, 0))
        fresh_standalone = dict(self.load('TrainingTask', standalone, None))
        self.assertEqual(fresh_standalone[tr.RATE], tr.SINGLE)
        self.assertIs(fresh_standalone[tr.ALLOW], False)
        self.assertEqual((fresh_standalone[tr.RUNS], fresh_standalone[tr.BUDGET],
                          fresh_standalone[tr.RESERVE]), (1, 0, 0))

    def test_daily_training_authorization_requires_consumption_plan(self):
        from src.daily_flow import consumption_plan as cp
        from tests.test_daily_flow_estate import load_task
        daily_task = load_task()[0]
        daily = daily_task.default_config
        base = {**daily, AUTO: True}
        # 新界面：只开「自动历练」、旧 ALLOW 或空清单都不能授权，必须选出有效的消耗计划。
        for config in (base,
                       {**base, tr.ALLOW: True},
                       {**base, cp.TRAIN_MODE_KEY: cp.MODE_COUNT},
                       {**base, cp.TRAIN_MODE_KEY: cp.MODE_ALL}):
            with self.subTest(config=config):
                self.assertIs(tr.authorized(SimpleNamespace(config=config)), False)
                estimate = tr.estimate(config, daily=True)
                self.assertIn('不消耗精力', estimate.text())
                self.assertEqual((estimate.max_energy, estimate.max_runs), (0, 0))
        count = {**base, cp.TRAIN_MODE_KEY: cp.MODE_COUNT, cp.RATE_KEY: cp.RATE_AUTO,
                 cp.TRAIN_COUNT_PLAN_KEY: cp.training_count_to_config((('凶手的执意', 90),))}
        estimate = tr.estimate(count, daily=True)
        self.assertIs(tr.authorized(SimpleNamespace(config=count)), True)
        self.assertIn('不消耗精力：次数消耗 · 1 个副本 · 预计 90 精力', estimate.text())
        self.assertEqual(estimate.max_energy, 0)  # 计划文案不是旧的按场上限承诺。
        everything = {**base, cp.TRAIN_MODE_KEY: cp.MODE_ALL,
                      cp.TRAIN_ALL_PLAN_KEY: cp.training_all_to_config(('凶手的执意', '资金筹集'))}
        self.assertIs(tr.authorized(SimpleNamespace(config=everything)), True)
        self.assertIn('不消耗精力：全部消耗 · 已选 2 个副本', tr.estimate(everything, daily=True).text())
        # 没有任何新计划字段的旧字典仍走官方旧单目标实现：需要旧授权 + 合法倍率。
        legacy = {k: v for k, v in base.items() if k != cp.TRAIN_MODE_KEY}
        legacy.update({tr.TARGET: '日常筹备', '日常筹备': tr.EXERCISE})
        self.assertIs(tr.authorized(SimpleNamespace(config=legacy)), False)
        legacy.update({tr.ALLOW: True, tr.RATE: tr.SINGLE})
        self.assertIs(tr.authorized(SimpleNamespace(config=legacy)), True)
        shown = tr.estimate(legacy, daily=True).text()
        self.assertIn('单倍 30 精力/场 · 预算 180 · 本轮预计最多 6 场、180 精力', shown)
        # 「自动历练」只控制一键日常是否运行该模块；旧字典的 authorized 仍只看旧授权键。
        self.assertIs(tr.authorized(SimpleNamespace(config={**legacy, AUTO: False})), True)
        self.assertIn('历练未启用', tr.estimate({**legacy, AUTO: False}, daily=True).text())
        # OK 加载旧 json：旧授权键不在默认值里被丢弃；旧倍率与新「领取倍率」同名，保留旧值但未选择消耗方式。
        saved = self.load('DailyUnifiedTask', daily, {
            AUTO: True, tr.TARGET: '日常筹备', '日常筹备': tr.EXERCISE,
            tr.ALLOW: False, tr.RATE: tr.DOUBLE, tr.RUNS: 3, tr.BUDGET: 90, tr.RESERVE: 10})
        kept = dict(saved)
        for key in (tr.RUNS, tr.BUDGET, tr.RESERVE):
            self.assertNotIn(key, kept)
        # 原生 Config 只做键合并；真正的 DailyUnifiedTask.migrate_config 会识别旧值并清理（见下）。
        self.assertEqual((kept[AUTO], kept[tr.RATE], kept[cp.TRAIN_MODE_KEY]), (True, tr.DOUBLE, cp.MODE_NONE))
        self.assertFalse(kept.get(tr.ALLOW, False))
        self.assertIs(tr.authorized(SimpleNamespace(config=kept)), False)
        self.assertIn('未选择精力消耗方式', tr.estimate(kept, daily=True).text())

    def test_saved_standalone_choices_survive_with_allow(self):
        standalone = _training_task()[1].default_config
        old = dict(self.load('TrainingTask', standalone, {tr.RATE: tr.DOUBLE, tr.ALLOW: True}))
        self.assertIs(old[tr.ALLOW], True)
        self.assertEqual((old[tr.RATE], old[tr.RUNS], old[tr.BUDGET], old[tr.RESERVE]),
                         (tr.DOUBLE, 1, 0, 0))
        self.assertEqual((tr.estimate(old).max_runs, tr.estimate(old).max_energy), (1, 60))
        self.assertIs(tr.authorized(SimpleNamespace(config=old)), True)
        kept = dict(self.load('TrainingTask', standalone, {tr.RUNS: 3, tr.BUDGET: 60, tr.ALLOW: True}))
        self.assertIs(kept[tr.ALLOW], True)
        self.assertEqual((kept[tr.RUNS], kept[tr.BUDGET], kept[tr.RESERVE]), (3, 60, 0))
        self.assertEqual((tr.estimate(kept).max_runs, tr.estimate(kept).max_energy), (2, 60))
        self.assertIs(tr.authorized(SimpleNamespace(config=kept)), True)
        reserved = dict(self.load('TrainingTask', standalone, {tr.RESERVE: 10}))
        self.assertEqual(reserved[tr.RESERVE], 10)
        self.assertIs(reserved[tr.ALLOW], False)  # 只保存预留不会顺带授权消费
        self.assertIs(tr.authorized(SimpleNamespace(config=reserved)), False)
        # 未授权时旧独立入口不承诺消耗，仍只接手当前战斗。
        self.assertIn('未授权', tr.estimate(reserved).text())
        self.assertIsNone(tr.estimate(reserved).reason and None)
        self.assertNotIn('最多', tr.estimate(reserved).text())
        self.assertEqual(tr.RunPolicy.read(SimpleNamespace(config=reserved)), tr.RunPolicy(30, 1, 30))

    def test_daily_legacy_migration_removes_controls_and_uses_auto(self):
        from ok.util.config import Config
        from src.daily_flow import consumption_plan as cp
        from src.tasks.DailyUnifiedTask import DailyUnifiedTask

        def migrate(saved):
            with TemporaryDirectory() as folder, patch.object(Config, 'config_folder', folder):
                path = Path(folder, 'DailyUnifiedTask.json')
                path.write_text(json.dumps(saved, ensure_ascii=False), encoding='utf-8')
                task = DailyUnifiedTask(executor=SimpleNamespace(scene=None), app=None)
                task.load_config()
                return dict(task.config), json.loads(path.read_text(encoding='utf-8')), list(getattr(task, 'migration_notes', []))

        # 旧版多场却预算 0，本来就不会入场；迁移移除旧控件并关闭自动历练，旧 ALLOW=True 不再授权。
        raw = {tr.TARGET: '日常筹备', '日常筹备': tr.EXERCISE, tr.RUNS: 5, tr.BUDGET: 0,
               tr.RATE: tr.DOUBLE, tr.ALLOW: True}
        config, disk, notes = migrate(raw)
        for kept in (config, disk):
            for key in (tr.RUNS, tr.BUDGET, tr.RESERVE, tr.ALLOW):
                self.assertNotIn(key, kept)
            self.assertEqual(kept[tr.RATE], cp.RATE_AUTO)
            self.assertEqual(kept[cp.TRAIN_MODE_KEY], cp.MODE_NONE)
        self.assertEqual(config[AUTO], False)
        self.assertEqual(disk[AUTO], False)
        self.assertTrue(notes)
        self.assertFalse(tr.authorized(SimpleNamespace(config=config)))
        self.assertFalse(tr.authorized(SimpleNamespace(config={**config, tr.ALLOW: True})))
        self.assertIn('不消耗精力', tr.estimate(config, daily=True).text())
        # 旧版明确只打一场且预算够单场时，迁移保留自动历练开启并移除旧控件；
        # 旧 RUNS/BUDGET/RATE 只折算开关，不折算成新的消耗计划，授权仍要重新选择消耗方式。
        raw = {tr.TARGET: '日常筹备', '日常筹备': tr.EXERCISE, tr.RUNS: 1, tr.BUDGET: 30,
               tr.RATE: tr.SINGLE, tr.ALLOW: False}
        config, disk, notes = migrate(raw)
        for kept in (config, disk):
            for key in (tr.RUNS, tr.BUDGET, tr.RESERVE, tr.ALLOW):
                self.assertNotIn(key, kept)
            self.assertEqual(kept[tr.RATE], cp.RATE_AUTO)
            self.assertEqual(kept[cp.TRAIN_MODE_KEY], cp.MODE_NONE)
        self.assertEqual(config[AUTO], True)
        self.assertEqual(disk[AUTO], True)
        self.assertFalse(config.get(tr.ALLOW, False))
        self.assertTrue(notes)
        self.assertIs(tr.authorized(SimpleNamespace(config=config)), False)
        self.assertIs(tr.authorized(SimpleNamespace(config={**config, tr.ALLOW: True})), False)
        estimate = tr.estimate(config, daily=True)
        self.assertIn('不消耗精力：未选择精力消耗方式；未选择不会自动历练。', estimate.text())
        self.assertEqual(estimate.max_energy, 0)
        # 迁移后重新选好次数消耗清单即可授权，无需再打开旧 ALLOW。
        chosen = {**config, cp.TRAIN_MODE_KEY: cp.MODE_COUNT,
                  cp.TRAIN_COUNT_PLAN_KEY: cp.training_count_to_config((('凶手的执意', 60),))}
        self.assertIs(tr.authorized(SimpleNamespace(config=chosen)), True)
        self.assertIn('次数消耗 · 1 个副本 · 预计 60 精力', tr.estimate(chosen, daily=True).text())


if __name__ == '__main__':
    unittest.main()
