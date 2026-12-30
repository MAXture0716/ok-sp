"""只走 OK 的任务初始化钩子，配置和方案均在临时目录。"""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch

from main import MANUAL_TASKS, register_tasks
from src.daily_flow import consumption_plan as cp, daily_order, daily_presets as presets, roam_topup as top
from src.daily_flow.daily_plans import BASE, Plans, borrow_timer, open_plans
from src.daily_flow.modules import training_queue as queue, training_run as run
from src.look.desk_meta import adopt_training
from src.tasks.DailyUnifiedTask import DailyUnifiedTask
from tests.test_daily_plans import Config, settings


class RecoveryTests(TestCase):
    def setUp(self):
        self.folder = Path(self.enterContext(TemporaryDirectory()))
        self.file = self.folder / 'DailyUnifiedTask.json'
        self.path = self.folder / 'daily_plans.json'
        self.initial = {**settings(), **top.DEFAULTS}
        presets.write_json(self.file, self.initial)
        self.task = self.start()

    def start(self):
        task = object.__new__(DailyUnifiedTask)
        task._executor = None
        task.config = Config(json.loads(self.file.read_bytes()))
        task.config.config_file = self.file
        task.log_error = Mock()
        task.post_init()
        return task

    def test_only_daily_recovers_and_only_with_marker(self):
        self.assertFalse(self.path.exists())
        plans = Plans(self.task)
        self.task.config['邮件'] = False
        before = self.path.read_bytes()
        self.assertFalse(self.start().config['邮件'])
        self.assertEqual(self.path.read_bytes(), before)
        self.task.config['邮件'] = True
        plans.clear()
        before = self.path.read_bytes()
        for mode in ('combat', 'activities'):
            config = dict(onetime_tasks=list(MANUAL_TASKS))
            register_tasks(config, **{mode: True})
            self.assertNotIn('DailyUnifiedTask', [name for _, name in config['onetime_tasks']])
            self.assertEqual(self.path.read_bytes(), before)
        self.assertEqual(self.start().config, self.initial)
        self.assertEqual(json.loads(self.file.read_bytes()), self.initial)
        self.assertFalse(json.loads(self.path.read_bytes())['temporary'])

    def test_clear_uses_latest_settings(self):
        plans = Plans(self.task)
        self.task.config['成就奖励'] = True
        self.task.config[top.ENERGY] = True
        expected = dict(self.task.config)
        plans.clear()
        task = SimpleNamespace(config=Config(json.loads(self.file.read_bytes())))
        task.config.config_file = self.file
        Plans(task)
        self.assertEqual(task.config, expected)

    def borrow(self):
        plans = Plans(self.task)
        plans.add('定时')
        plans.set_timer('定时')
        plans.add('平时')
        self.task.config[top.ENERGY] = True
        self.task.config['邮件'] = False
        expected = dict(self.task.config)
        borrow_timer(self.task)
        self.assertIs(self.task.config[top.ENERGY], False)
        self.task.config['领取次数'] = 2
        self.assertIs(json.loads(self.file.read_bytes())[top.ENERGY], False)
        return plans, dict(expected, 领取次数=2)

    def test_changes_made_during_a_timed_run_are_kept(self):
        """跑着的时候关掉授权、改了别的：正常归还和中途断掉都留着，借走的其余几项照旧还。
        没借走的几项也一样，中途断掉后不能拿方案里的旧值盖回去。"""
        for crash in (False, True):
            with self.subTest(crash=crash):
                self.setUp()
                config = self.task.config
                config.update({top.ENERGY: True, run.ALLOW: True, '邮件': True})
                plans = Plans(self.task)
                plans.add('定时')
                plans.set_timer('定时')
                plans.add('平时')
                config['邮件'] = False
                own = {'成就奖励': not config['成就奖励'], run.BUDGET: 60, run.RESERVE: 90}
                expected = dict(config, **{top.ENERGY: False, run.ALLOW: False, '领取次数': 2}, **own)
                give_back, _ = borrow_timer(self.task)
                self.assertTrue(config['邮件'] and config[top.ENERGY])
                for key in (top.ENERGY, run.ALLOW):
                    config[key] = False
                config['领取次数'] = 2
                self.assertFalse(own.keys() & json.loads(self.path.read_bytes())['original']['values'].keys())
                for key, value in own.items():
                    config[key] = value
                task = self.start() if crash else self.task
                if not crash:
                    give_back()
                self.assertEqual(task.config, expected)
                self.assertEqual(json.loads(self.file.read_bytes()), expected)
                self.assertFalse(json.loads(self.path.read_bytes())['temporary'])

    def test_borrow_then_two_interruptions(self):
        plans, expected = self.borrow()
        write = presets.write_json

        def stop(path, data, *args):
            if path == self.path and not data['temporary']:
                raise SystemExit
            write(path, data, *args)

        with patch.object(presets, 'write_json', stop), self.assertRaises(SystemExit):
            self.start()
        self.assertTrue(json.loads(plans.path.read_bytes())['temporary'])
        task = self.start()
        self.assertEqual(task.config, expected)
        self.assertEqual(json.loads(self.file.read_bytes()), expected)
        plans = Plans(task)
        plans.switch(BASE)
        plans.switch('平时')
        self.assertIs(task.config[top.ENERGY], False)

    def test_page_recovery_after_rename_or_delete(self):
        plans, expected = self.borrow()
        plans.rename('平时', '工作日')
        plans.delete('定时')
        task = SimpleNamespace(config=Config(json.loads(self.file.read_bytes())))
        task.config.config_file = self.file
        self.assertEqual(Plans(task).active, '工作日')
        self.assertEqual(task.config, expected)
        plans = task._daily_plans
        plans.clear()
        plans.delete('工作日')
        self.assertEqual(self.start().config, task.config)
        self.assertFalse(json.loads(self.path.read_bytes())['temporary'])

    def test_borrow_over_clear(self):
        plans = Plans(self.task)
        plans.add('平时')
        self.task.config[top.IDLE] = True
        plans.touched()
        expected = dict(self.task.config)
        plans.clear()
        self.task.config['成就奖励'] = True
        borrow_timer(self.task)
        self.task.config['领取次数'] = 2
        self.assertEqual(self.start().config, dict(expected, 领取次数=2))

    def test_own_ticks_and_limits_survive_an_interrupted_run_over_clear(self):
        """清空以后定时跑起来，玩家又自己勾了一项、收紧了精力：断掉重开，勾选回到清空前，自己改的都留着。"""
        plans = Plans(self.task)
        config = self.task.config
        own = next(k for k in config if k in daily_order.DEFAULT and config[k] is False)
        expected = dict(config, **{own: True, run.BUDGET: 60, run.RESERVE: 90})
        plans.clear()
        borrow_timer(self.task)
        self.assertIs(config[own], False)
        for key in (own, run.BUDGET, run.RESERVE):
            config[key] = expected[key]
        self.assertEqual(self.start().config, expected)
        self.assertEqual(json.loads(self.file.read_bytes()), expected)

    def test_damage_blocks_run(self):
        self.borrow()
        state = json.loads(self.path.read_bytes())
        for raw in (b'{', *(json.dumps(dict(state, original={top.ENERGY: v})).encode() for v in (1, True))):
            with self.subTest(raw=raw[:8]):
                self.path.write_bytes(raw)
                task = self.start()
                with patch('src.tasks.DailyUnifiedTask.create_recorder_for_task') as begin:
                    begin.return_value.try_begin.return_value = False
                    task.log_warning = Mock()
                    task.run()
                    begin.assert_not_called()
                self.assertIn('「日常」', str(task.log_error.call_args))
                self.assertEqual(self.path.read_bytes(), raw)
                self.assertIs(task.config[top.ENERGY], False)

    def test_opening_the_page_repairs_a_damaged_file(self):
        self.borrow()
        state = json.loads(self.path.read_bytes())
        broken = dict(state, original={top.ENERGY: True})
        for raw, names in ((json.dumps(broken).encode(), list(state['plans'])), (b'{', [BASE])):
            with self.subTest(raw=raw[:8]):
                self.path.write_bytes(raw)
                task = self.start()
                self.assertTrue(getattr(task, '_plan_error', None))
                plans, said = open_plans(task)
                self.assertIn('核对', said)
                self.assertIsNone(task._plan_error)
                self.assertEqual(sorted(plans.names), sorted(names))
                self.assertIs(task.config[top.ENERGY], False)       # 坏掉的授权不替玩家打开
                kept = [f for f in self.folder.glob('*.bad') if f.read_bytes() == raw]
                self.assertEqual(len(kept), 1)
                self.assertIsNone(getattr(self.start(), '_plan_error', None))
                self.assertEqual(open_plans(task)[1], None)
                kept[0].unlink()

    def test_unreadable_value_says_why_the_timer_did_not_start(self):
        plans = Plans(self.task)
        plans.add('定时')
        plans.set_timer('定时')
        self.task.config['邮件'] = 'yes'
        with self.assertRaisesRegex(ValueError, '「日常」'):
            borrow_timer(self.task)


class TrainingTests(TestCase):
    def test_moving_never_raises_the_old_limits(self):
        target = next(t for t in cp.TRAIN_TARGETS if any(t == v[1] for v in queue.OPTIONS.values()))
        group = cp.training_category(target)

        def old(rounds, budget, reserve=0):
            return {queue.ENABLE: False, queue.QUEUE: [], run.RUNS: rounds, run.TARGET: group, group: target,
                    run.RATE: run.SINGLE, run.BUDGET: budget, run.RESERVE: reserve}

        for rounds, budget, reserve, kept, energy, left in ((4, 90, 120, 0, 90, 120), (2, 480, 30, 60, 60, 60)):
            with self.subTest(budget=budget):
                daily = SimpleNamespace(config={run.RESERVE: kept})
                self.assertTrue(adopt_training(daily, SimpleNamespace(config=old(rounds, budget, reserve))))
                self.assertEqual(cp.training_count_entries_from_config(daily.config), ((target, energy),))
                self.assertEqual(daily.config[run.RESERVE], left)
        for rounds, budget in ((2, 0), (2, 20)):        # 旧入口自己也不会打
            with self.subTest(budget=budget):
                daily, training = SimpleNamespace(config={}), SimpleNamespace(config=old(rounds, budget))
                with self.assertRaisesRegex(ValueError, '已保留'):
                    adopt_training(daily, training)
                self.assertEqual((daily.config, training.config), ({}, old(rounds, budget)))

    def test_shared_cap_limits_preview_but_not_migrated_queue(self):
        from src.daily_flow import reward_budget
        target = next(t for t in cp.TRAIN_TARGETS if any(t == v[1] for v in queue.OPTIONS.values()))
        for rate, unit in ((run.SINGLE, 30), (run.DOUBLE, 60)):
            with self.subTest(rate=rate):
                daily = SimpleNamespace(config={reward_budget.ENABLED: True, reward_budget.ENERGY_LIMIT: 60})
                old = {queue.ENABLE: True, queue.QUEUE: [queue.label(cp.training_category(target), target, 3)],
                       run.RATE: rate, run.BUDGET: 3 * unit, run.RESERVE: 0, run.RUNS: 1}
                self.assertTrue(adopt_training(daily, SimpleNamespace(config=old)))
                self.assertEqual(cp.training_count_entries_from_config(daily.config), ((target, 3 * unit),))
                preview = cp.training_plan({**daily.config, cp.AUTO: True})
                self.assertTrue(preview.ok)
                self.assertEqual(preview.allocations, ((target, 60 // unit),))

    def test_a_queue_that_outgrows_its_budget_stays_where_it_is(self):
        """前面的打不了时，旧队列会拿省下的预算打后面的。装不下就不搬，免得把后面的副本丢掉。"""
        targets = [t for t in cp.TRAIN_TARGETS if any(t == v[1] for v in queue.OPTIONS.values())][:2]
        for budget, moved in ((60, False), (90, False), (120, True)):
            with self.subTest(budget=budget):
                old = {queue.ENABLE: True, queue.QUEUE: [queue.label(cp.training_category(t), t, 2) for t in targets],
                       run.RATE: run.SINGLE, run.BUDGET: budget, run.RESERVE: 0, run.RUNS: 1}
                before = {**old, queue.QUEUE: list(old[queue.QUEUE])}
                daily, training = SimpleNamespace(config={}), SimpleNamespace(config=old)
                if moved:
                    self.assertTrue(adopt_training(daily, training))
                    self.assertEqual(cp.training_count_entries_from_config(daily.config), tuple((t, 60) for t in targets))
                    continue
                with self.assertRaisesRegex(ValueError, '已保留'):
                    adopt_training(daily, training)
                self.assertEqual((daily.config, old), ({}, before))

    def test_disabled_queue(self):
        target, other = [t for t in cp.TRAIN_TARGETS if any(t == v[1] for v in queue.OPTIONS.values())][:2]
        group = cp.training_category(target)
        saved = [queue.label(cp.training_category(other), other, 3)]
        for n in (1, 2):
            with self.subTest(n=n):
                old = {queue.ENABLE: False, queue.QUEUE: saved.copy(), run.RUNS: n,
                       run.TARGET: group, group: target, run.RATE: run.SINGLE, run.BUDGET: 60}
                daily, training = SimpleNamespace(config={}), SimpleNamespace(config=old)
                touched = Mock()
                for _ in range(2):
                    adopt_training(daily, training, touched)
                self.assertEqual(old[queue.QUEUE], saved)
                self.assertEqual(old[run.RUNS], 1)
                self.assertEqual(touched.call_count, int(n > 1))
                self.assertEqual(cp.training_count_entries_from_config(daily.config),
                                 ((target, 60),) if n == 2 else ())
