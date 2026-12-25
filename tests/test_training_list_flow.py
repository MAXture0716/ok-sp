"""一键日常「全部消耗」的页面流转：组间留在历练页面回列表，同副本续场走再来一次。

只模拟画面、导航按键和单场回执；驱动真实的 DailyTrainingAll、run_training、run_rounds
与 training_nav.prepare，不创建真实游戏输入实例。
"""
from types import SimpleNamespace
from unittest import TestCase, skipIf
from unittest.mock import Mock, patch

from src.daily_flow import consumption_plan as cp
from src.daily_flow.contracts import ModuleStatus
from src.daily_flow.journal import NoPendingJournal

AUTO = '自动历练'
TARGET_A = '资金筹集'
TARGET_B = '凶手的执意'

try:
    from src.daily_flow import battle_mode
    from src.daily_flow.modules import daily_training, training_nav
    from src.daily_flow.modules import training_run as tr
except ModuleNotFoundError as error:
    if error.name != 'numpy':
        raise
    battle_mode = daily_training = training_nav = tr = None


class ListFlowGame:
    """有状态的假画面/输入。prepare 必须逐级确认世界→菜单→列表，execute 只在列表选目标。"""

    def __init__(self, test, targets, energy, *, unknown_after_calls=None, back_ok=True):
        self.test = test
        self.targets = tuple(targets)
        self.balance = energy
        self.sample_balance = None  # 首读数可低于实际余额，用于触发追加余量组
        self.state = 'world'
        self.now = [100.0]
        self.events = []
        self.sends = []
        self.execute_calls = []
        self.open_calls = []
        self.prepare_calls = 0
        self.prepare_daily_calls = 0
        self.back_calls = 0
        self.back_ok = back_ok
        self.unknown_after_calls = unknown_after_calls
        self.unknown_after_gate_esc = False
        self.selected = None
        self.journal = NoPendingJournal()
        self.lease = SimpleNamespace(assert_valid=Mock())
        self.gateway = SimpleNamespace(journal=self.journal, expired=lambda: False)
        self.ensure_simple = Mock(name='ensure_simple')
        self.real_prepare = training_nav.prepare
        self.native = SimpleNamespace(
            send_reward_esc=self._esc, send_reward_point=self._point,
            hwnd_window=SimpleNamespace(visible_monitors=[]))
        self.task = SimpleNamespace(
            config={
                AUTO: True,
                cp.TRAIN_MODE_KEY: cp.MODE_ALL,
                cp.RATE_KEY: cp.RATE_AUTO,
                cp.TRAIN_COUNT_PLAN_KEY: '[]',
                cp.TRAIN_ALL_PLAN_KEY: cp.training_all_to_config(self.targets),
            },
            info_set=Mock(), sleep=self._sleep,
            executor=SimpleNamespace(interaction=SimpleNamespace(foreground_input=lambda: self.native)),
            prepare_daily=self._prepare_daily)
        self.module = None
        self.result = None

    def _sleep(self, seconds):
        self.now[0] += seconds

    def _clock(self):
        return self.now[0]

    def sample(self, *args, **kwargs):
        point = {'menu': (300, 300), 'roam': (669, 240)}.get(self.state)
        energy = self.balance if self.sample_balance is None else self.sample_balance
        return tr.Scene(self.state, point, energy)

    def _esc(self, guard):
        guard()
        page = self.state
        self.sends.append(('esc', page))
        self.events.append(('send_esc', page))
        if page == 'gate_walk' and self.unknown_after_gate_esc:
            self.state = 'unknown'
        elif page in ('world', 'open_prompt', 'gate_walk'):
            self.state = 'menu'
        else:
            raise AssertionError(f'未确认页面不按 Esc: {page}')

    def _point(self, action, point, guard):
        guard()
        self.sends.append((action, self.state))
        self.events.append(('send_point', self.state, action))
        self.test.assertEqual((action, self.state), ('roam_entry', 'menu'))
        self.state = 'list'

    def _prepare_daily(self, lease, journal):
        # 模拟 DailyUnifiedTask.prepare_daily：仅这里检查一次操作模式并置确认标记。
        self.prepare_daily_calls += 1
        battle_mode.ensure_simple(self.task, self.native, lease, journal)
        self.task._daily_simple_confirmed = True

    def _prepare(self, *args, **kwargs):
        self.prepare_calls += 1
        self.events.append(('prepare_enter', self.state))
        try:
            return self.real_prepare(*args, **kwargs)
        finally:
            self.events.append(('prepare_exit', self.state))

    def _back_in_world(self, task, native, lease, gateway):
        self.back_calls += 1
        self.events.append(('back_in_world', self.state))
        if self.back_ok:
            self.state = 'world'
        return self.back_ok

    def _open_session(self, task, native, lease, *, target, settings, navigable=False, auto_rate=False):
        self.test.assertIs(task, self.task)
        self.test.assertIs(native, self.native)
        self.test.assertIs(lease, self.lease)
        self.open_calls.append({'target': target, 'navigable': navigable, 'auto_rate': auto_rate})
        return SimpleNamespace(sample=self.sample, guard=lambda: None, turn_probe=None)

    def _execute(self, task, native, lease, journal, sample, guard, **options):
        receipt = options['receipt']
        self.sample_balance = None
        baseline = self.balance
        if baseline < 30:
            receipt.entered = True
            raise tr.TrainingSkip(f'领奖页读到精力 {baseline}，不足单场 30')
        single = bool(options['single_only'] or baseline < 60)
        price = 30 if single else 60
        page = self.state
        if options['from_restart']:
            self.test.assertEqual(page, 'battle')
        else:
            self.test.assertEqual(page, 'list')
        self.balance -= price
        restarted = bool(options['retry_next'] and self.balance >= 30)
        self.execute_calls.append({
            'target': options['target'], 'page': page, 'selected_before': self.selected,
            'single_only': options['single_only'], 'auto_rate': options['auto_rate'],
            'direct_only': options['direct_only'], 'from_restart': options['from_restart'],
            'retry_next': options['retry_next'], 'expected_energy': options['expected_energy'],
            'energy_before': baseline, 'charged': price, 'restarted': restarted,
        })
        if not options['from_restart']:
            self.selected = options['target']
        # 与真实回执一致：retry_next 的下一场从战斗页开始，否则主动退出到副本入口提示。
        receipt.entered = receipt.submitted = receipt.verified = receipt.exited = True
        receipt.energy_before = baseline
        receipt.charged = price
        receipt.restarted = restarted
        if restarted:
            self.state = 'battle'
        else:
            self.state = ('unknown' if self.unknown_after_calls == len(self.execute_calls)
                          else 'open_prompt')
        self.events.append(('execute', options['target'], page))
        return '已核验领奖并' + ('经「再来一次」进入下一场' if restarted else '退出结算页')

    def prepare_only(self):
        """只跑一次真实的 training_nav.prepare，验证入口退出与不盲点。"""
        with patch.object(training_nav, 'monotonic', side_effect=self._clock), \
             patch.object(battle_mode, 'available', return_value=True), \
             patch.object(battle_mode, 'ensure_simple', self.ensure_simple):
            return self._prepare(self.task, self.native, self.lease, self.journal,
                                 self.sample, lambda: None)

    def run(self):
        with patch.object(tr, 'open_session', side_effect=self._open_session), \
             patch.object(tr, 'execute', side_effect=self._execute), \
             patch.object(training_nav, 'monotonic', side_effect=self._clock), \
             patch.object(battle_mode, 'available', return_value=True), \
             patch.object(battle_mode, 'ensure_simple', self.ensure_simple), \
             patch.object(daily_training, '_back_in_world', side_effect=self._back_in_world), \
             patch.object(training_nav, 'prepare', side_effect=self._prepare):
            self.module = daily_training.DailyTrainingAll(self.targets)
            self.result = self.module.run(self.task, self.lease, self.gateway)
        return self


@skipIf(tr is None, '需要 NumPy')
class TrainingListFlowTests(TestCase):
    def test_group_switch_returns_to_list_without_home_or_second_settings_check(self):
        game = ListFlowGame(self, (TARGET_A, TARGET_B), 95).run()

        self.assertEqual(game.result.status, ModuleStatus.COMPLETED)
        self.assertTrue(game.result.returned_home)
        self.assertEqual(game.result.verified_actions, 2)
        self.assertEqual(len(game.module.receipts), 2)
        self.assertEqual([c['target'] for c in game.execute_calls], [TARGET_A, TARGET_B])
        self.assertEqual([c['page'] for c in game.execute_calls], ['list', 'list'])
        self.assertEqual([c['single_only'] for c in game.execute_calls], [False, True])
        self.assertEqual([c['retry_next'] for c in game.execute_calls], [False, False])
        # 第二组是在列表上从 A 改选 B，不是沿用上一目标。
        self.assertEqual(game.execute_calls[1]['selected_before'], TARGET_A)
        self.assertEqual(game.selected, TARGET_B)
        self.assertEqual([c['target'] for c in game.open_calls], [TARGET_A, TARGET_B])
        self.assertTrue(all(c['navigable'] and c['auto_rate'] for c in game.open_calls))
        self.assertEqual(game.prepare_calls, 2)
        self.assertEqual(game.prepare_daily_calls, 1)
        self.assertEqual(game.ensure_simple.call_count, 1)
        self.assertEqual(game.ensure_simple.call_args.args,
                         (game.task, game.native, game.lease, game.journal))

        # 第一组结束到第二组选目标之间：只经 open_prompt→菜单→列表，不调用回大世界。
        first = game.events.index(('execute', TARGET_A, 'list'))
        second = game.events.index(('execute', TARGET_B, 'list'))
        self.assertEqual(game.events[first + 1:second], [
            ('prepare_enter', 'open_prompt'),
            ('send_esc', 'open_prompt'),
            ('send_point', 'menu', 'roam_entry'),
            ('prepare_exit', 'list'),
        ])
        self.assertNotIn('back_in_world', [e[0] for e in game.events[:second]])
        self.assertEqual(game.events[-2:], [('execute', TARGET_B, 'list'),
                                            ('back_in_world', 'open_prompt')])
        self.assertEqual(game.back_calls, 1)
        self.assertEqual(game.state, 'world')
        # 组间也没有进入 world / 重进主菜单设置页；只发送了两次导航输入。
        self.assertEqual(game.sends, [('esc', 'world'), ('roam_entry', 'menu'),
                                      ('esc', 'open_prompt'), ('roam_entry', 'menu')])

    def test_same_target_retries_in_place_without_prepare_or_settings(self):
        game = ListFlowGame(self, (TARGET_A,), 180).run()

        self.assertEqual(game.result.status, ModuleStatus.COMPLETED)
        self.assertTrue(game.result.returned_home)
        self.assertEqual(game.result.verified_actions, 3)
        self.assertEqual([c['target'] for c in game.execute_calls], [TARGET_A] * 3)
        self.assertEqual([c['page'] for c in game.execute_calls], ['list', 'battle', 'battle'])
        self.assertEqual([c['from_restart'] for c in game.execute_calls], [False, True, True])
        self.assertEqual([c['retry_next'] for c in game.execute_calls], [True, True, False])
        self.assertEqual([c['single_only'] for c in game.execute_calls], [False, False, False])
        self.assertEqual([c['charged'] for c in game.execute_calls], [60, 60, 60])
        self.assertEqual([c['energy_before'] for c in game.execute_calls], [180, 120, 60])
        self.assertEqual(game.balance, 0)
        self.assertEqual(len(game.module.receipts), 1)
        self.assertEqual(len(game.module.receipts[0].later_rounds), 2)

        # 同副本三场只有开场一次 prepare；续场从战斗页接续，不再导航也不重查操作模式。
        self.assertEqual(len(game.open_calls), 1)
        self.assertEqual(game.prepare_calls, 1)
        self.assertEqual(game.prepare_daily_calls, 1)
        self.assertEqual(game.ensure_simple.call_count, 1)
        self.assertEqual(game.sends, [('esc', 'world'), ('roam_entry', 'menu')])
        self.assertEqual([e[0] for e in game.events], [
            'prepare_enter', 'send_esc', 'send_point', 'prepare_exit',
            'execute', 'execute', 'execute', 'back_in_world',
        ])
        self.assertEqual(game.back_calls, 1)
        self.assertEqual(game.state, 'world')

    def test_even_extra_group_does_not_inherit_single_last_from_task(self):
        # 首读只有 30，计划只排 A 的单倍；结算实读 90，多出的 60 正好是 2 份偶数余量。
        game = ListFlowGame(self, (TARGET_A, TARGET_B), 90)
        game.sample_balance = 30
        game = game.run()

        self.assertEqual(game.result.status, ModuleStatus.COMPLETED)
        self.assertTrue(game.result.returned_home)
        self.assertEqual(game.result.verified_actions, 2)
        self.assertEqual([c['target'] for c in game.execute_calls], [TARGET_A, TARGET_A])
        self.assertEqual([c['page'] for c in game.execute_calls], ['list', 'list'])
        self.assertEqual([c['single_only'] for c in game.execute_calls], [True, False])
        self.assertEqual([c['charged'] for c in game.execute_calls], [30, 60])
        self.assertEqual([c['retry_next'] for c in game.execute_calls], [False, False])
        self.assertEqual(game.balance, 0)
        self.assertEqual(len(game.module.receipts), 2)
        # 第一组的 odd 只随本组传递；追加的偶数余量组不能被持久集合或首组元数据强制单倍。
        self.assertEqual(game.task._daily_all_battles,
                         ((TARGET_A, 1, True), (TARGET_B, 0, False)))
        self.assertFalse(hasattr(game.task, '_daily_all_single_last'))
        self.assertEqual(game.prepare_calls, 2)
        self.assertEqual(game.prepare_daily_calls, 1)
        self.assertEqual(game.ensure_simple.call_count, 1)
        self.assertEqual(game.back_calls, 1)
        self.assertNotIn('back_in_world', [e[0] for e in game.events[:-1]])
        self.assertEqual(game.events[-1][0], 'back_in_world')

    def test_odd_extra_group_forces_only_its_final_battle_single(self):
        # 首读 30 排 A 单倍，结算实读 120，余 90 是 3 份奇数余量：extra=(A, 2 场, odd=True)。
        game = ListFlowGame(self, (TARGET_A, TARGET_B), 120)
        game.sample_balance = 30
        game = game.run()

        self.assertEqual(game.result.status, ModuleStatus.COMPLETED)
        self.assertTrue(game.result.returned_home)
        self.assertEqual(game.result.verified_actions, 3)
        self.assertEqual([c['target'] for c in game.execute_calls], [TARGET_A] * 3)
        self.assertEqual([c['page'] for c in game.execute_calls], ['list', 'list', 'battle'])
        self.assertEqual([c['single_only'] for c in game.execute_calls], [True, False, True])
        self.assertEqual([c['charged'] for c in game.execute_calls], [30, 60, 30])
        self.assertEqual([c['from_restart'] for c in game.execute_calls], [False, False, True])
        self.assertEqual([c['retry_next'] for c in game.execute_calls], [False, True, False])
        self.assertEqual([c['energy_before'] for c in game.execute_calls], [120, 90, 30])
        self.assertEqual(game.balance, 0)
        self.assertEqual(len(game.module.receipts), 2)
        self.assertEqual(len(game.module.receipts[1].later_rounds), 1)
        self.assertFalse(hasattr(game.task, '_daily_all_single_last'))
        self.assertEqual(game.prepare_calls, 2)
        self.assertEqual(game.ensure_simple.call_count, 1)
        self.assertEqual(game.back_calls, 1)

    def test_unknown_page_after_group_stops_before_next_target_and_does_not_return_home(self):
        game = ListFlowGame(self, (TARGET_A, TARGET_B), 95, unknown_after_calls=1).run()

        self.assertEqual(game.result.status, ModuleStatus.PARTIAL)
        self.assertFalse(game.result.returned_home)
        self.assertFalse(game.result.returned_menu)
        self.assertIn('完成前 1 组后停止', game.result.note)
        self.assertIn(TARGET_B, game.result.note)
        self.assertIn('未确认历练入口或下一页', game.result.note)
        self.assertEqual([c['target'] for c in game.execute_calls], [TARGET_A])
        self.assertEqual([c['target'] for c in game.open_calls], [TARGET_A, TARGET_B])
        self.assertEqual(game.prepare_calls, 2)
        self.assertEqual(game.prepare_daily_calls, 1)
        self.assertEqual(game.ensure_simple.call_count, 1)
        self.assertEqual(game.back_calls, 0)
        self.assertNotIn('back_in_world', [e[0] for e in game.events])
        # 画面变为 unknown 后只读等待，不再发送任何导航输入。
        self.assertEqual(game.state, 'unknown')
        self.assertEqual(game.sends, [('esc', 'world'), ('roam_entry', 'menu')])
        self.assertEqual(game.result.verified_actions, 1)

    def test_final_world_return_unconfirmed_is_safe_not_returned(self):
        game = ListFlowGame(self, (TARGET_A,), 30, back_ok=False).run()

        self.assertEqual(game.result.status, ModuleStatus.NOT_RETURNED)
        self.assertFalse(game.result.returned_home)
        self.assertFalse(game.result.returned_menu)
        self.assertIn('未确认回到大世界', game.result.note)
        self.assertEqual(len(game.execute_calls), 1)
        self.assertEqual(game.back_calls, 1)
        self.assertEqual(game.state, 'open_prompt')

    def test_gate_walk_exits_once_to_list_without_rechecking_settings(self):
        game = ListFlowGame(self, (TARGET_A,), 60)
        game.state = 'gate_walk'
        game.task._daily_simple_confirmed = True
        game.prepare_only()

        self.assertEqual(game.sends, [('esc', 'gate_walk'), ('roam_entry', 'menu')])
        self.assertEqual(game.state, 'list')
        self.assertEqual(game.ensure_simple.call_count, 0)
        self.assertEqual(game.prepare_daily_calls, 0)

    def test_gate_walk_unknown_after_exit_stops_without_blind_click(self):
        game = ListFlowGame(self, (TARGET_A,), 60)
        game.state = 'gate_walk'
        game.unknown_after_gate_esc = True
        with self.assertRaisesRegex(tr.TrainingSkip, '未确认历练入口或下一页'):
            game.prepare_only()

        self.assertEqual(game.sends, [('esc', 'gate_walk')])
        self.assertEqual(game.state, 'unknown')
        self.assertEqual(game.ensure_simple.call_count, 0)
        self.assertTrue(any(call.args[:2] == ('历练导航', '离开副本入口，回主菜单按清单重新选择')
                            for call in game.task.info_set.call_args_list))


if __name__ == '__main__':
    import unittest
    unittest.main()
