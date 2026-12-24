"""全部消耗执行编排的纯逻辑测试；不发送真实键鼠。"""
from types import SimpleNamespace
from unittest import TestCase, skipIf
from unittest.mock import Mock, patch

try:
    from src.daily_flow import consumption_plan as cp
    from src.daily_flow.modules import training_plan_executor as ex
    from src.daily_flow.modules import training_run as tr
    from src.daily_flow.modules.training_run import LimitReached, TrainingReceipt, TrainingSkip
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

        with patch.object(tr, 'run_training', side_effect=fake_run), patch.object(ex.training_nav, 'prepare'), \
                patch.object(ex.training_return, 'back', return_value='world') as back:
            out = ex.run_all_training(task, 'native', 'lease', 'journal', receipt=TrainingReceipt())
        return out, calls, back

    def test_95_energy_rotates_a_b_a_and_restores_user_config(self):
        task = self.task(95)
        before = dict(task.config)
        out, calls, back = self.run_plan(task)
        self.assertEqual([c['target'] for c in calls], [A, B, A])
        self.assertEqual([c['receipt'].verified for c in calls], [True, True, True])
        self.assertEqual(task.config, before)
        self.assertEqual(back.call_count, 3)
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
        _, calls, _ = self.run_plan(task)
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
        with self.assertRaisesRegex(RuntimeError, '第 2 场.*未入场'):
            self.run_plan(task, fail=fail)
        self.assertEqual(task.config, executable(A, B))

    def test_real_budget_limit_after_verified_round_is_named_limit(self):
        task = self.task(95)
        receipt = TrainingReceipt()
        calls, samples = [], 0
        def fake_run(task_, native, lease, journal, prepare=None, *, target=None, receipt=None, direct_only=False):
            calls.append(target)
            prepare(task_, native, lease, journal, lambda: SimpleNamespace(energy=task_._energy), lambda: None)
            if len(calls) == 2:
                raise LimitReached('余额不足 30，未进入下一场')
            receipt.entered = receipt.submitted = receipt.verified = receipt.exited = True
            if len(calls) == 1:
                receipt.planned_runs = 3
            return '已完成'
        with patch.object(tr, 'run_training', side_effect=fake_run), patch.object(ex.training_nav, 'prepare'), \
                patch.object(ex.training_return, 'back', return_value='world'):
            out = ex.run_all_training(task, 'native', 'lease', 'journal', receipt=receipt)
        self.assertEqual(calls, [A, B])  # 首场后第二场入场前余额不足，正常停止；不会尝试第三场。
        self.assertTrue(receipt.limit_reached)
        self.assertEqual(len(receipt.later_rounds), 1)
        self.assertEqual(out.count('已完成'), 1)
        self.assertEqual(task.config, executable(A, B))

    def test_later_entered_but_unfinished_skip_is_not_marked_limit(self):
        task = self.task(95); receipt = TrainingReceipt(); calls = []
        def fake_run(task_, native, lease, journal, prepare=None, *, target=None, receipt=None, direct_only=False):
            calls.append(target)
            prepare(task_, native, lease, journal, lambda: SimpleNamespace(energy=task_._energy), lambda: None)
            if len(calls) == 1:
                receipt.entered = receipt.submitted = receipt.verified = receipt.exited = True
                receipt.planned_runs = 3
                return '已完成'
            receipt.entered = True
            raise TrainingSkip('入场读帧异常，未提交领奖')
        with patch.object(tr, 'run_training', side_effect=fake_run), patch.object(ex.training_nav, 'prepare'), \
                patch.object(ex.training_return, 'back', return_value='world'):
            with self.assertRaises(TrainingSkip):
                ex.run_all_training(task, 'native', 'lease', 'journal', receipt=receipt)
        self.assertEqual(calls, [A, B])
        self.assertFalse(receipt.limit_reached)
        self.assertTrue(receipt.later_rounds[0].entered)
        self.assertEqual(task.config, executable(A, B))

    def test_changing_budget_rate_or_target_between_rounds_stops_and_keeps_edit(self):
        for key, value in ((tr.BUDGET, 480), (tr.RATE, tr.DOUBLE), (tr.training_options.TARGET, '日常筹备'),
                           (cp.training_category(A), '实战锻炼')):
            task = self.task(95)
            def change(n, t, key=key, value=value):
                if n == 1: t.config[key] = value
            with self.assertRaisesRegex(RuntimeError, '设置已变化|设置已改变'):
                self.run_plan(task, change=change)
            self.assertEqual(task.config[key], value)
            self.assertNotIn(tr.ALLOW, task.config)

    def test_neat_return_to_world_required_after_each_verified_round(self):
        task = self.task(60)
        with self.assertRaisesRegex(RuntimeError, '未确认回到大世界'):
            # 60→A、B；首场已领奖退出但明确状态丢失时，不能继续第二场。
            calls = []
            def fake_run(task_, native, lease, journal, prepare=None, *, target=None, receipt=None, direct_only=False):
                calls.append(target)
                prepare(task_, native, lease, journal, lambda: SimpleNamespace(energy=task_._energy), lambda: None)
                receipt.entered = receipt.submitted = receipt.verified = receipt.exited = True
                receipt.planned_runs = 2 if len(calls) == 1 else 1
                return '已完成'
            with patch.object(tr, 'run_training', side_effect=fake_run), patch.object(ex.training_nav, 'prepare'), \
                    patch.object(ex.training_return, 'back', return_value=None):
                ex.run_all_training(task, 'native', 'lease', 'journal', receipt=TrainingReceipt())
        self.assertEqual(calls, [A])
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
