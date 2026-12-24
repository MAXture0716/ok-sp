"""全部消耗执行编排的纯逻辑测试；不发送真实键鼠。"""
from types import SimpleNamespace
from unittest import TestCase, skipIf
from unittest.mock import Mock, patch

try:
    from src.daily_flow import consumption_plan as cp
    from src.daily_flow.modules import training_plan_executor as ex
    from src.daily_flow.modules import training_run as tr
    from src.daily_flow.modules.training_run import TrainingReceipt, TrainingSkip
    from tests.test_consumption_plan import all_config, count_config
except ModuleNotFoundError as error:
    if error.name != 'numpy':
        raise
    ex = None

A, B = '护卫的刚韧', '亡者的谕示'

def executable(*targets):
    d = all_config(targets)
    d[tr.training_options.AUTO] = True
    return d


@skipIf(ex is None, '需要 NumPy')
class AllPlanExecutionTests(TestCase):
    def task(self, energy=95):
        return SimpleNamespace(config=executable(A, B), info_set=Mock(), sleep=Mock(), _energy=energy)

    def run_plan(self, task, *, fail=None, change=None):
        calls, samples = [], 0

        def fake_run(task_, native, lease, journal, prepare=None, *, target=None, receipt=None, direct_only=False):
            nonlocal samples
            calls.append({'target': target, 'direct_only': direct_only,
                          'config': dict(task_.config), 'receipt': receipt})
            prepare(task_, native, lease, journal, sample, lambda: None)
            energy = getattr(task_, '_energy', None)
            if fail and fail(len(calls), receipt):
                raise fail(len(calls), receipt)
            receipt.entered = receipt.submitted = receipt.verified = receipt.exited = True
            receipt.planned_runs = max(1, energy // 30) if len(calls) == 1 else 1
            if change and change(len(calls), task_):
                change(len(calls), task_)
            return f'已完成{target}'

        def sample():
            nonlocal samples
            samples += 1
            return SimpleNamespace(energy=task._energy)

        with patch.object(tr, 'run_training', side_effect=fake_run), patch.object(ex.training_nav, 'prepare'):
            out = ex.run_all_training(task, 'native', 'lease', 'journal', receipt=TrainingReceipt())
        return out, calls

    def test_95_energy_rotates_a_b_a_and_restores_user_config(self):
        task = self.task(95)
        before = dict(task.config)
        out, calls = self.run_plan(task)
        self.assertEqual([c['target'] for c in calls], [A, B, A])
        self.assertEqual([c['receipt'].verified for c in calls], [True, True, True])
        self.assertEqual(task.config, before)
        plan_log = ' '.join(str(call.args[1]) for call in task.info_set.call_args_list if call.args[0] == '历练分配')
        self.assertIn('×2', plan_log)
        self.assertIn('×1', plan_log)
        for call in calls:
            c = call['config']
            self.assertTrue(call['direct_only'])
            self.assertIs(c[tr.ALLOW], True)
            self.assertEqual(c[tr.RATE], tr.SINGLE)
            self.assertEqual(c[tr.BUDGET], 30)
            self.assertEqual(c[tr.RESERVE], 0)
            self.assertEqual(c[cp.TRAINING_CATEGORY if hasattr(cp, 'TRAINING_CATEGORY') else tr.training_options.TARGET],
                             cp.training_category(call['target']))

    def test_60_energy_only_two_targets(self):
        task = self.task(60)
        _, calls = self.run_plan(task)
        self.assertEqual([c['target'] for c in calls], [A, B])
        self.assertEqual(task.config, executable(A, B))

    def test_insufficient_energy_never_enters(self):
        task = self.task(29)
        with self.assertRaises(TrainingSkip):
            self.run_plan(task)
        self.assertEqual(task.config, executable(A, B))

    def test_missing_energy_never_enters(self):
        task = self.task(None)
        with self.assertRaises(TrainingSkip):
            self.run_plan(task)
        self.assertEqual(task.config, executable(A, B))

    def test_second_target_pre_entry_skip_stops_without_retry(self):
        task = self.task(95)
        def fail(n, receipt):
            return TrainingSkip('未找到副本入口') if n == 2 else None
        out, calls = self.run_plan(task, fail=fail)
        self.assertEqual([c['target'] for c in calls], [A, B])
        self.assertIn('第 2 场', out)
        self.assertIn('未入场', out)
        self.assertEqual(task.config, executable(A, B))

    def test_disabling_auto_between_rounds_stops_and_keeps_user_false(self):
        task = self.task(95)
        def change(n, t):
            if n == 1: t.config[tr.training_options.AUTO] = False
        with self.assertRaisesRegex(RuntimeError, '自动历练已关闭'):
            self.run_plan(task, change=change)
        self.assertIs(task.config[tr.training_options.AUTO], False)
        # 临时策略键均恢复，没有遗留消耗授权。
        original = executable(A, B)
        stripped = {k: v for k, v in task.config.items() if k != tr.training_options.AUTO}
        self.assertEqual(stripped, {k: v for k, v in original.items() if k != tr.training_options.AUTO})

    def test_changing_plan_between_rounds_stops(self):
        task = self.task(95)
        def change(n, t):
            if n == 1: t.config[cp.TRAIN_ALL_PLAN_KEY] = all_config((B,))[cp.TRAIN_ALL_PLAN_KEY]
        with self.assertRaisesRegex(RuntimeError, '清单或模式已变化'):
            self.run_plan(task, change=change)
        self.assertEqual(task.config[cp.TRAIN_ALL_PLAN_KEY], all_config((B,))[cp.TRAIN_ALL_PLAN_KEY])
        self.assertNotIn(tr.ALLOW, all_config((B,)))

    def test_count_mode_not_accepted_by_all_executor(self):
        task = self.task(95); task.config = count_config(((A, 30),))
        with self.assertRaises(TrainingSkip):
            self.run_plan(task)
        self.assertEqual(task.config, count_config(((A, 30),)))
