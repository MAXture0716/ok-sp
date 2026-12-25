"""历练预留精力：两种入口的场数上限、各起点的检查、旧配置等价与界面提示。只用替身，不开界面、不发输入。"""
import importlib.util
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from tests import test_training_cost_display as display
from tests import test_training_run as base  # 不导入测试类本身，避免重复运行

tr = display.tr


def _ok_config():
    try:
        if importlib.util.find_spec('ok') is None:
            return None
        from ok.util.config import Config
        return Config
    except Exception:  # OK 运行库不完整时只跳过真实 Config 检查
        return None


@unittest.skipIf(tr is None, '需要 NumPy')
class ReservePolicyTests(unittest.TestCase):
    def setUp(self):
        self.task = SimpleNamespace(config={tr.ALLOW: True, tr.RATE: tr.SINGLE, tr.RUNS: 5, tr.BUDGET: 180})

    def policy(self, **change):
        self.task.config.update(change)
        return tr.RunPolicy.read(self.task)

    def test_card_example_and_boundaries(self):
        # 余额 135、预留 45、预算 180、上限 5 场：单倍最多 3 场，双倍最多 1 场。
        self.assertEqual(self.policy(**{tr.RESERVE: 45}).remaining(0, 135), 3)
        self.assertEqual(self.policy(**{tr.RATE: tr.DOUBLE}).remaining(0, 135), 1)
        single = self.policy(**{tr.RATE: tr.SINGLE})
        self.assertFalse(single.keeps_reserve(45))       # 余额等于预留：不入场
        self.assertTrue(single.keeps_reserve(75))        # 扣费后恰好等于预留：允许
        self.assertFalse(single.keeps_reserve(74))
        self.assertFalse(single.keeps_reserve(None))     # 读不到余额不放行
        self.assertEqual(single.remaining(0, 40), 0)     # 预留大于余额
        # 预算与预留同时限制时取更严者。
        self.assertEqual(self.policy(**{tr.BUDGET: 60, tr.RESERVE: 0}).remaining(0, 240), 2)
        self.assertEqual(self.policy(**{tr.BUDGET: 60, tr.RESERVE: 150}).remaining(0, 240), 2)
        self.assertEqual(self.policy(**{tr.BUDGET: 180, tr.RESERVE: 180}).remaining(0, 240), 2)
        self.assertEqual(self.policy(**{tr.BUDGET: 180, tr.RESERVE: 180}).remaining(1, 210), 1)

    def test_old_config_policy_is_unchanged(self):
        # 旧配置没有预留键：策略与原三元组相等，预留 0 不影响任何判断。
        # 一键日常自 #142 起不设场数，只按预算：180 精力单倍最多 6 场，残留的场数键不起作用。
        for daily, saved, old in (
                (False, {tr.ALLOW: True, tr.RATE: tr.DOUBLE}, (60, 1, 60)),
                (False, {tr.ALLOW: True, tr.RATE: tr.SINGLE, tr.RUNS: 3, tr.BUDGET: 60}, (30, 3, 60)),
                (True, {tr.ALLOW: True, tr.RATE: tr.SINGLE, tr.RUNS: 3, tr.BUDGET: 180}, (30, 6, 180)),
                (True, {tr.ALLOW: True, tr.RATE: tr.DOUBLE, tr.BUDGET: 180}, (60, 3, 180)),
                (True, {tr.ALLOW: True, tr.RATE: tr.SINGLE, tr.BUDGET: 0}, (30, 1, 30)),
                (False, {tr.ALLOW: False, tr.RATE: tr.SINGLE, tr.RESERVE: 999}, (30, 1, 30))):
            with self.subTest(saved=saved):
                try:
                    policy = tr.RunPolicy.read(SimpleNamespace(config=saved), daily=daily)
                except tr.TrainingSkip as error:
                    self.fail(f'设置被拒绝：{error}')
                self.assertEqual(policy, tr.RunPolicy(*old))
                self.assertEqual(policy.reserve, 0)
                for balance in range(0, 241, 15):
                    self.assertEqual(policy.keeps_reserve(balance), balance >= policy.cost)

    def test_invalid_reserve_gives_reason(self):
        for value in (-1, 241, '45', True, 4.5, None):
            with self.subTest(value=value):
                with self.assertRaisesRegex(tr.TrainingSkip, '预留精力设置无效'):
                    self.policy(**{tr.RESERVE: value})
                for daily in (False, True):
                    config = {**self.task.config, tr.TARGET: '日常筹备', '日常筹备': tr.EXERCISE}
                    plan = tr.estimate(config, daily=daily)
                    self.assertIn('预留精力设置无效', plan.reason)
                    self.assertNotIn('最多', plan.text())
        # 设置变化：运行中 guard 用策略相等判断，改预留同样停止。
        self.assertNotEqual(self.policy(**{tr.RESERVE: 0}), self.policy(**{tr.RESERVE: 45}))

    def test_estimate_text_old_configs_byte_identical_and_reserve_shown(self):
        base = {tr.TARGET: '日常筹备', '日常筹备': tr.EXERCISE, tr.ALLOW: True}
        tail = '（上限，不是实际扣除；实际以每场结算核对为准）'
        daily_tail = '（上限，不是实际扣除；按实际余额、预算和预留逐场核对，每场结算核验后才继续）'
        # 独立入口的文字取自 origin/main（预留键加入前）的 estimate 输出；一键日常自 #142 起只按预算。
        golden = (
            (True, {**base, tr.RATE: tr.SINGLE, tr.RUNS: 3, tr.BUDGET: 180},
             '单倍 30 精力/场 · 预算 180 · 本轮预计最多 6 场、180 精力' + daily_tail),
            (True, {**base, tr.RATE: tr.DOUBLE, tr.RUNS: 3, tr.BUDGET: 100},
             '双倍 60 精力/场 · 预算 100 · 本轮预计最多 1 场、60 精力' + daily_tail),
            (False, {tr.ALLOW: True, tr.RATE: tr.SINGLE, tr.RUNS: 1, tr.BUDGET: 0},
             '单倍 30 精力/场 · 单场 · 本轮预计最多 1 场、30 精力' + tail),
            (False, {tr.ALLOW: True, tr.RATE: tr.DOUBLE, tr.RUNS: 3, tr.BUDGET: 120},
             '双倍 60 精力/场 · 计划 3 场 · 预算 120 · 本轮预计最多 2 场、120 精力' + tail),
            (False, {tr.ALLOW: True, tr.RATE: tr.DOUBLE, tr.RUNS: 1, tr.BUDGET: 30},
             '不消耗精力：本轮精力预算低于单场费用，不入场；若只想接手当前战斗，请关闭「允许消耗精力领奖」'),
            (True, {**base, tr.RATE: tr.SINGLE, tr.RUNS: 3, tr.BUDGET: 0},
             '单倍 30 精力/场 · 单场 · 本轮预计最多 1 场、30 精力' + daily_tail),
            (False, {tr.ALLOW: True, tr.RATE: tr.SINGLE, tr.RUNS: 3, tr.BUDGET: 0}, '不消耗精力：连续挑战须填写本轮总精力预算'))
        for daily, config, text in golden:
            with self.subTest(config=config):
                self.assertEqual(tr.estimate(config, daily=daily).text(), text)
                self.assertEqual(tr.estimate({**config, tr.RESERVE: 0}, daily=daily).text(), text)
        shown = tr.estimate({**golden[0][1], tr.RESERVE: 45}, daily=True)
        self.assertEqual((shown.max_runs, shown.max_energy, shown.reserve), (6, 180, 45))
        self.assertTrue(shown.text().startswith(golden[0][2]))
        self.assertIn('预留 45 精力', shown.text())
        self.assertIn('已核实余额', shown.text())
        self.assertNotIn('剩余', shown.text())  # 运行前没有余额，不写任何剩余量

    def test_run_rounds_calls_match_origin_main_for_reserve_zero(self):
        # 下表由 origin/main（aed4a42，预留键加入前）的 run_rounds 用同一替身录得：
        # ((是否单倍, 场数, 预算, 首场余额), ((expected_energy, from_restart, retry_next), ...), 末行结果)。
        recorded = (
            ((True, 1, 0, 240), ((None, False, False),), 'x'),
            ((True, 1, 0, 100), ((None, False, False),), 'x'),
            ((True, 3, 60, 240), ((None, False, True), (210, True, False)), '预算或剩余精力不足以领取下一场，已停止'),
            ((True, 3, 60, 100), ((None, False, True), (70, True, False)), '预算或剩余精力不足以领取下一场，已停止'),
            ((True, 3, 180, 240), ((None, False, True), (210, True, True), (180, False, False)), '第 3 场：x'),
            ((True, 3, 180, 100), ((None, False, True), (70, True, True), (40, False, False)), '第 3 场：x'),
            ((True, 5, 180, 240), ((None, False, True), (210, True, True), (180, False, True), (150, True, True), (120, False, False)), '第 5 场：x'),
            ((True, 5, 180, 100), ((None, False, True), (70, True, True), (40, False, True)), '预算或剩余精力不足以领取下一场，已停止'),
            ((True, 8, 480, 240), ((None, False, True), (210, True, True), (180, False, True), (150, True, True), (120, False, True), (90, True, True), (60, False, True), (30, True, False)), '第 8 场：x'),
            ((True, 8, 480, 100), ((None, False, True), (70, True, True), (40, False, True)), '预算或剩余精力不足以领取下一场，已停止'),
            ((False, 1, 0, 240), ((None, False, False),), 'x'),
            ((False, 1, 0, 100), ((None, False, False),), 'x'),
            ((False, 3, 60, 240), ((None, False, False),), '预算或剩余精力不足以领取下一场，已停止'),
            ((False, 3, 60, 100), ((None, False, False),), '预算或剩余精力不足以领取下一场，已停止'),
            ((False, 3, 180, 240), ((None, False, True), (180, True, True), (120, False, False)), '第 3 场：x'),
            ((False, 3, 180, 100), ((None, False, True),), '预算或剩余精力不足以领取下一场，已停止'),
            ((False, 5, 180, 240), ((None, False, True), (180, True, True), (120, False, False)), '预算或剩余精力不足以领取下一场，已停止'),
            ((False, 5, 180, 100), ((None, False, True),), '预算或剩余精力不足以领取下一场，已停止'),
            ((False, 8, 480, 240), ((None, False, True), (180, True, True), (120, False, True), (60, True, True)), '预算或剩余精力不足以领取下一场，已停止'),
            ((False, 8, 480, 100), ((None, False, True),), '预算或剩余精力不足以领取下一场，已停止'),
        )
        for (single, runs, budget, start), old_calls, old_last in recorded:
            for saved in ({}, {tr.RESERVE: 0}):  # 旧 json 无此键，或 OK 补入 0
                task = SimpleNamespace(config={tr.ALLOW: True, tr.RATE: tr.SINGLE if single else tr.DOUBLE,
                                               tr.RUNS: runs, tr.BUDGET: budget, **saved}, info_set=Mock())
                policy = tr.RunPolicy.read(task)
                calls = []

                def done(*args, receipt, **kwargs):
                    calls.append((kwargs['expected_energy'], kwargs['from_restart'], kwargs['retry_next']))
                    receipt.submitted = receipt.verified = receipt.exited = True
                    receipt.energy_before = start - (len(calls)-1)*policy.cost
                    receipt.restarted = len(calls) % 2 == 1 and kwargs['retry_next']
                    self.assertEqual((kwargs['reserve'], kwargs['on_entry']), (0, None))
                    return 'x'
                with patch.object(tr, 'execute', side_effect=done):
                    result = tr.run_rounds(policy, task, Mock(), Mock(), SimpleNamespace(assert_clear=lambda: None),
                                           Mock(), lambda: None, target=tr.EXERCISE)
                with self.subTest(single=single, runs=runs, budget=budget, start=start, saved=saved):
                    self.assertEqual(tuple(calls), old_calls)
                    self.assertEqual(result.splitlines()[-1], old_last)
                    self.assertNotIn(tr.EFFECTIVE, [c.args[0] for c in task.info_set.call_args_list])

    def test_remaining_with_unread_balance(self):
        # 读不到余额：预留 0 只按场数和预算计；预留大于 0 无法判断，给 0。
        self.assertEqual(self.policy(**{tr.RESERVE: 0, tr.BUDGET: 90}).remaining(0, None), 3)
        self.assertEqual(self.policy(**{tr.RESERVE: 0, tr.BUDGET: 90}).remaining(1, None), 2)
        self.assertEqual(self.policy(**{tr.RESERVE: 45}).remaining(0, None), 0)
        self.assertEqual(self.policy(**{tr.RESERVE: 0, tr.BUDGET: 180}).remaining(0, 40), 1)  # 已知余额仍限制


def _reuse(name):
    return getattr(base.TrainingRunTest, name)


@unittest.skipIf(tr is None, '需要 NumPy')
class ReserveRunTests(unittest.TestCase):
    """用 tests/test_training_run.py 的同一套替身走真实 run_rounds 与 execute。"""
    setUp = _reuse('setUp')
    play = _reuse('play')
    standalone = _reuse('standalone')

    def info(self):
        return dict(c.args for c in self.task.info_set.call_args_list)

    def chain(self, daily, rate, reserve, balance, outcome=None, runs=5, budget=180, start=None):
        self.moves.clear()
        self.clicks.clear()
        self.task.info_set.reset_mock()
        self.task.config.update({tr.ALLOW: True, tr.RATE: rate, tr.RUNS: runs, tr.BUDGET: budget, tr.RESERVE: reserve})
        receipt = tr.TrainingReceipt()
        start = start or tr.Scene('list', (872, 458), balance)
        result = self.play(start, outcome, energy=balance, direct_only=daily, receipt=receipt,
                           initial='single' if rate == tr.SINGLE else 'double',
                           policy=tr.RunPolicy.read(self.task, daily=daily))
        return result, receipt

    def test_card_example_standalone_entry(self):
        # 预留只在独立入口生效：余额 135、预留 45、上限 5 场时单倍最多 3 场、双倍最多 1 场。
        # 一键日常已取消预留/预算，按消耗计划执行（覆盖见 test_training_run 与 test_daily_training_budget）。
        for rate, count, energy in ((tr.SINGLE, 3, 90), (tr.DOUBLE, 1, 60)):
            with self.subTest(rate=rate):
                result, receipt = self.chain(False, rate, 45, 135)
                self.assertEqual(self.moves.count('training_confirm'), count)
                self.assertEqual(self.moves.count('training_enter'), count)
                self.assertEqual(self.moves.count('training_travel'), 1)
                self.assertEqual([r.energy_before for r in receipt.rounds if r.submitted],
                                 [135 - i*(30 if rate == tr.SINGLE else 60) for i in range(count)])
                self.assertEqual(sum(r.verified and r.exited for r in receipt.rounds), count)
                fee = 30 if rate == tr.SINGLE else 60
                self.assertEqual(receipt.planned_runs, 5)
                self.assertIs(getattr(receipt, 'limit_reached', None), True)
                # 有效场数在首场入场前按已核实余额给出；停止原因写明是预计值。
                shown = [c.args[1] for c in self.task.info_set.call_args_list if c.args[0] == tr.EFFECTIVE]
                self.assertEqual(len(shown), count)  # 每场入场前按核实余额更新
                self.assertTrue(all(f'{count} 场 · 预计最多消耗 {energy} 精力' in text for text in shown))
                self.assertIn('第 1 场入场前核实余额 135', shown[0])
                last = result.splitlines()[-1]
                left = 135 - count*fee
                self.assertEqual(last, f'预计剩余精力 {left}（未核实）扣除下一场 '
                                       f'{fee} 后低于预留 45，已停止')
                self.assertNotIn('核实余额 ' + str(left), result)
                self.assertFalse(self.journal.has_pending())

    def test_balance_equal_to_reserve_or_below_sends_no_input(self):
        # 独立入口：余额等于或低于预留、或扣费后不足预留时不发任何输入。
        for reserve, balance in ((45, 45), (240, 135), (45, 74)):
            for start in (None, tr.Scene('enter', (1675, 987), balance, 4)):
                with self.subTest(reserve=reserve, balance=balance, start=start):
                    result, receipt = self.chain(False, tr.SINGLE, reserve, balance, start=start)
                    self.assertIn(f'低于预留 {reserve}', result)
                    self.assertFalse(receipt.entered)
                    self.assertEqual(self.moves, [])

    def test_exact_boundary_runs_one_round(self):
        result, receipt = self.chain(False, tr.SINGLE, 45, 75)
        self.assertEqual(self.moves.count('training_confirm'), 1)
        self.assertIn('预计剩余精力 45（未核实）', result)

    def test_reserve_skips_retry_and_rechecks_balance_at_entry(self):
        # 结算页有「再来一次」也不用：预留生效时每场退回入口，入场前核实实际余额。
        result, receipt = self.chain(False, tr.SINGLE, 45, 135, outcome='retry')
        self.assertEqual(self.moves.count('training_retry'), 0)
        self.assertEqual(self.moves.count('training_result'), 3)
        self.assertEqual(self.moves.count('training_enter'), 3)
        self.assertEqual(self.moves.count('training_confirm'), 3)
        self.assertFalse(any(r.restarted for r in receipt.rounds))
        # 预留 0：原地续战照旧。
        result, receipt = self.chain(False, tr.SINGLE, 0, 135, outcome='retry', runs=3, budget=90)
        self.assertEqual(self.moves.count('training_retry'), 2)
        self.assertEqual(self.moves.count('training_enter'), 1)

    def test_daily_ignores_round_count_budget_and_reserve(self):
        # 新一键日常由消耗计划决定场数与倍率：旧 RUNS/BUDGET/RESERVE/RATE 不再产生任何上限或预留。
        from src.daily_flow import consumption_plan as cp
        config = {tr.ALLOW: True, tr.RATE: tr.SINGLE, tr.RUNS: 5, tr.BUDGET: 180, tr.RESERVE: 45}
        standalone = tr.RunPolicy.read(SimpleNamespace(config=config))
        self.assertEqual(standalone, tr.RunPolicy(30, 5, 180, 45))
        daily_config = {**config, cp.TRAIN_MODE_KEY: cp.MODE_ALL,
                        cp.TRAIN_ALL_PLAN_KEY: cp.training_all_to_config((tr.EXERCISE,))}
        expected = tr.RunPolicy(30, tr.AUTO_DAILY_RUNS, 30*tr.AUTO_DAILY_RUNS, 0, True)
        self.assertEqual(tr.RunPolicy.read(SimpleNamespace(config=daily_config), daily=True), expected)
        for key, value in ((tr.RUNS, 1), (tr.RUNS, 99), (tr.RUNS, '3'), (tr.BUDGET, 0), (tr.BUDGET, 60),
                           (tr.RESERVE, 240), (tr.RATE, tr.DOUBLE)):
            with self.subTest(key=key, value=value):
                self.assertEqual(tr.RunPolicy.read(SimpleNamespace(config={**daily_config, key: value}), daily=True),
                                 expected)
        shown = tr.estimate(daily_config, daily=True).text()
        self.assertIn('全部消耗 · 已选 1 个副本', shown)
        self.assertNotIn('预留', shown)
        self.assertNotIn('最多', shown)
        # 没有任何消耗方式键的旧字典仍走官方单目标规则（预算与预留仅在该旧路径有效）。
        legacy = {**config, tr.TARGET: '日常筹备', '日常筹备': tr.EXERCISE}
        self.assertEqual(tr.RunPolicy.read(SimpleNamespace(config=legacy), daily=True), tr.RunPolicy(30, 6, 180, 45))

    def test_daily_count_plan_charges_fixed_amounts_without_retry(self):
        # 新的次数消耗清单按副本预算固定扣费；每场不使用结算页「再来一次」续战，而是逐场回到入口按计划执行。
        from src.daily_flow import consumption_plan as cp
        # 测试替身用 verify_each=True 模拟「按领奖页实读余额自动选倍率」的一键日常全部消耗；
        # 次数消耗在生产里走 charge_limit（固定 30/60），这里用同价的固定策略驱动同一个 run_rounds 分支。
        for rate, budget, balance, fee, count in ((cp.SINGLE, 90, 135, 30, 3), (cp.DOUBLE, 120, 135, 60, 2)):
            with self.subTest(rate=rate):
                self.setUp()
                self.task.config = {cp.TRAIN_MODE_KEY: cp.MODE_COUNT, cp.RATE_KEY: rate,
                                    cp.TRAIN_COUNT_PLAN_KEY: cp.training_count_to_config(((tr.EXERCISE, budget),))}
                self.assertTrue(cp.training_plan(self.task.config).ok)
                self.assertFalse(self.task.config.get(tr.ALLOW, False))
                self.assertIs(tr.authorized(self.task), True)
                receipt = tr.TrainingReceipt()
                original = tr.run_rounds

                def rounds(policy, *args, **kwargs):
                    kwargs['auto_rate'] = False
                    kwargs['charge_limits'] = (fee,) * count
                    return original(policy, *args, **kwargs)

                with patch.object(tr, 'run_rounds', side_effect=rounds):
                    result = self.play(tr.Scene('list', (872, 458), balance), 'retry', energy=balance,
                                       direct_only=True, receipt=receipt,
                                       policy=tr.RunPolicy(fee, count, budget, 0, False))
                self.assertEqual(self.moves.count('training_retry'), 0)
                self.assertEqual(self.moves.count('training_confirm'), count)
                self.assertEqual(self.moves.count('training_enter'), count)
                self.assertEqual(self.moves.count('training_result'), count)
                self.assertEqual([r.energy_before for r in receipt.rounds], [balance - i*fee for i in range(count)])
                self.assertEqual([r.charged for r in receipt.rounds], [fee] * count)
                self.assertEqual(sum(r.verified and r.exited for r in receipt.rounds), count)
                self.assertFalse(any(r.restarted for r in receipt.rounds))
                self.assertEqual(receipt.planned_runs, count)
                self.assertFalse(self.journal.has_pending())

    def test_unexpected_balance_between_rounds_stops_without_resubmitting(self):
        # 独立入口：上场没有按预期扣减（或期间余额变化），下一场入场前读数与预计不符，不入场、不重复提交。
        # 新一键日常的余额核对与停止由 test_training_run 的消耗计划测试覆盖。
        result, receipt = self.chain(False, tr.SINGLE, 45, 135, outcome='wrong_deduction')
        self.assertEqual(self.moves.count('training_confirm'), 1)
        self.assertEqual(self.moves.count('training_enter'), 1)
        self.assertIn('扣减不符', result)
        self.assertFalse(self.journal.has_pending())

    def test_reentry_balance_must_match_estimate_before_reserve_is_trusted(self):
        # 下一场退回入口：读数低于预计（期间被花掉）、高于预计（恢复或未扣）或疑似错读时都不入场。
        self.task.config.update({tr.ALLOW: True, tr.RATE: tr.SINGLE})
        for page in ('difficulty', 'enter'):
            for seen in (95, 104, 106, 501, None):
                with self.subTest(page=page, seen=seen):
                    clicks = []
                    driver = SimpleNamespace(click_client=lambda *a: clicks.append(a),
                                             activity_keys=lambda *a: clicks.append(a), training_turn=Mock())
                    view = tr.Scene(page, (1675, 987) if page == 'enter' else (210, 388), seen, 4)
                    with patch.object(tr.combat, 'run_combat') as fight:
                        result = tr.execute(self.task, driver, Mock(), self.journal, lambda reward=False: view,
                                            lambda: None, receipt=tr.TrainingReceipt(), expected_energy=105,
                                            reserve=45)
                    self.assertIn('扣减不符', result)
                    self.assertEqual(clicks, [])
                    fight.assert_not_called()

    def test_unreadable_balance_sends_no_input(self):
        for start in (tr.Scene('list', (872, 458), None), tr.Scene('enter', (1675, 987), None, 4)):
            result, receipt = self.chain(False, tr.SINGLE, 45, 135, start=start)
            self.assertEqual(self.moves, [])
            self.assertFalse(receipt.entered)

    def test_takeover_mid_battle_unchanged(self):
        result, receipt = self.chain(False, tr.SINGLE, 45, 135, start=tr.Scene('battle'))
        self.assertEqual(self.moves, ['combat'])
        self.assertFalse(receipt.submitted)
        self.assertIn('未领取或放弃奖励', result)
        # 未授权：预留与场数设置都不读取，仍只打当前场。
        self.moves.clear()
        self.task.config.update({tr.ALLOW: False, tr.RESERVE: 240})
        policy = tr.RunPolicy.read(self.task)
        self.assertEqual(policy, tr.RunPolicy(30, 1, 30))
        self.play(tr.Scene('battle'), policy=policy, direct_only=False, receipt=tr.TrainingReceipt())
        self.assertEqual(self.moves, ['combat'])

    def test_conflicting_entry_reading_is_reported_as_conflict_not_verified(self):
        # 难度页读 135，入场页读 60：读数冲突，按原因停止，不把冲突读数称为核实余额。
        self.task.config.update({tr.ALLOW: True, tr.RATE: tr.SINGLE})
        state = {'view': tr.Scene('difficulty', (210, 388), 135, 4)}
        clicks = []

        def click(name, point, guard):
            clicks.append(name)
            state['view'] = tr.Scene('enter', (1675, 987), 60, 4)
        driver = SimpleNamespace(click_client=click, activity_keys=Mock(), training_turn=Mock())
        result = tr.execute(self.task, driver, Mock(), self.journal, lambda reward=False: state['view'],
                            lambda: None, receipt=tr.TrainingReceipt(), reserve=45)
        self.assertEqual(clicks, ['training_difficulty'])
        self.assertEqual(result, '入场前未确认精力与授权，未进入')
        # 直接从入场页起步只有单次读数：写「读到」，不写「核实」。
        result = tr.execute(self.task, driver, Mock(), self.journal,
                            lambda reward=False: tr.Scene('enter', (1675, 987), 74, 4),
                            lambda: None, receipt=tr.TrainingReceipt(), reserve=45)
        self.assertEqual(result, '入场页读到余额 74，扣除本场 30 后低于预留 45，未进入')

    def test_effective_rounds_updated_when_a_later_round_stops(self):
        result, receipt = self.chain(False, tr.SINGLE, 45, 135, outcome='wrong_deduction')
        shown = [c.args[1] for c in self.task.info_set.call_args_list if c.args[0] == tr.EFFECTIVE]
        self.assertIn('3 场', shown[0])
        self.assertEqual(shown[-1], '已核验 1 场后停止（入场时预计最多 3 场），原因见停止原因或结果')
        # 单场且已核验：不写停止。
        result, receipt = self.chain(False, tr.SINGLE, 45, 135, runs=1, budget=0)
        shown = [c.args[1] for c in self.task.info_set.call_args_list if c.args[0] == tr.EFFECTIVE]
        self.assertEqual(len(shown), 1)
        self.assertIn('1 场 · 预计最多消耗 30 精力', shown[0])

    def test_effective_count_matches_verified_receipts_when_stopped_by_exception(self):
        # 维护者复现：单倍、3 场、预算 90、预留 45、余额 240。领奖已核验、未退出结算页时窗口失效。
        # 「历练有效场数」与独立入口「本轮核对场数」都按 receipt.verified 计，应为 1，不重复计数。
        cases = (
            ('verified_not_exited', lambda r: r.verified and not r.exited, 1, 1, False),
            # 点击前失效：未点击；点击后、核验前失效：回执不明。两者都保留待核记录，计 0。
            ('submitted_not_clicked', lambda r: r.submitted and not r.verified, 0, 0, True),
            ('clicked_not_verified', lambda r: 'training_confirm' in self.moves and not r.verified, 0, 1, True),
            ('after_exit', lambda r: r.exited, 1, 1, False),
        )
        for name, when, count, clicks, pending in cases:
            with self.subTest(name):
                self.setUp()
                self.task.config.update({tr.ALLOW: True, tr.RATE: tr.SINGLE, tr.RUNS: 3, tr.BUDGET: 90,
                                         tr.RESERVE: 45})
                receipt = tr.TrainingReceipt()

                def guard():
                    if any(when(r) for r in receipt.rounds):
                        raise RuntimeError('历练窗口或客户区变化')
                with self.assertRaisesRegex(RuntimeError, '窗口'):
                    self.play(tr.Scene('list', (872, 458), 240), None, energy=240, direct_only=False,
                              receipt=receipt, guard=guard, policy=tr.RunPolicy.read(self.task))
                self.assertEqual(self.moves.count('training_confirm'), clicks)
                self.assertEqual(sum(r.verified for r in receipt.rounds), count)
                shown = [c.args[1] for c in self.task.info_set.call_args_list if c.args[0] == tr.EFFECTIVE]
                self.assertIn('3 场 · 预计最多消耗 90 精力', shown[0])
                self.assertEqual(shown[-1], f'已核验 {count} 场后停止（入场时预计最多 3 场），原因见停止原因或结果')
                self.assertEqual(self.journal.has_pending(), pending)

    def test_restart_path_uses_estimate_only_to_stop(self):
        # 防御性检查：run_rounds 在预留大于 0 时不传 retry_next，生产路径到不了这里；
        # 保留给直接调用 execute 的代码（如 #63）。原地续战的起点只有预计余额：不领奖，原因标明未核实。
        self.task.config.update({tr.ALLOW: True, tr.RATE: tr.SINGLE})
        clicks = []
        driver = SimpleNamespace(click_client=lambda *a: clicks.append(a), activity_keys=lambda *a: clicks.append(a),
                                 training_turn=lambda *a, **k: clicks.append(a))
        with patch.object(tr.combat, 'run_combat') as fight:
            result = tr.execute(self.task, driver, Mock(), self.journal, lambda reward=False: tr.Scene('battle'),
                                lambda: None, receipt=tr.TrainingReceipt(), expected_energy=70,
                                from_restart=True, reserve=45)
        self.assertIn('预计余额（未核实） 70', result)
        self.assertNotIn('核实余额 70', result.replace('预计余额（未核实）', ''))
        fight.assert_not_called()
        self.assertEqual(clicks, [])

    def test_legacy_daily_config_without_consumption_mode_keeps_budget_and_reserve_rules(self):
        # 没有新消耗方式键的旧字典仍按官方旧单目标规则：忽略场数键，只按预算与预留。
        config = {tr.ALLOW: True, tr.RATE: tr.SINGLE, tr.RUNS: 5, tr.BUDGET: 180, tr.RESERVE: 45}
        daily = tr.RunPolicy.read(SimpleNamespace(config=config), daily=True)
        standalone = tr.RunPolicy.read(SimpleNamespace(config=config))
        self.assertEqual(daily, tr.RunPolicy(30, 6, 180, 45))
        self.assertEqual(standalone, tr.RunPolicy(30, 5, 180, 45))
        without = {k: v for k, v in config.items() if k != tr.RUNS}
        for runs in (1, 3, 8, 99, '3'):
            self.assertEqual(tr.RunPolicy.read(SimpleNamespace(config={**without, tr.RUNS: runs}), daily=True), daily)
        for balance in (240, 135, 75, 60):
            self.assertEqual(daily.remaining(0, balance), min(6, (balance - 45) // 30))
        self.assertIn('预算 180 · 本轮预计最多 6 场、180 精力',
                      tr.estimate({**config, tr.TARGET: '日常筹备', '日常筹备': tr.EXERCISE}, daily=True).text())


@unittest.skipIf(tr is None, '需要 NumPy')
class ReserveDisplayTests(display.StandaloneTrainingDisplayTests):
    # 复用父类的 TrainingTask 构造与替身，不重复运行父类测试。
    test_new_config_is_single_and_description_matches = None
    test_estimate_is_shown_before_training_and_reasons_block_promise = None

    def test_standalone_offers_reserve_setting_with_safe_default(self):
        from tests.test_daily_flow_estate import load_task
        daily = load_task()[0]
        task = self.task
        self.assertEqual(task.default_config[tr.RESERVE], 0)
        self.assertEqual(task.config_type[tr.RESERVE], {'min': 0, 'max': 240})
        self.assertIn('0 不预留', task.config_description[tr.RESERVE])
        self.assertLessEqual(len(task.config_description[tr.RESERVE]), 40)
        self.assertIn('预留精力', getattr(task, 'instructions', None) or '')
        keys = list(task.default_config)
        self.assertEqual(keys.index(tr.RESERVE), keys.index(tr.BUDGET)+1)
        # 一键日常改用消耗计划，不再生成或展示旧的场数/预算/预留/授权配置。
        for legacy in (tr.RUNS, tr.BUDGET, tr.RESERVE, tr.ALLOW, tr.TARGET):
            self.assertNotIn(legacy, daily.default_config)
        for legacy in (tr.RUNS, tr.BUDGET, tr.RESERVE, tr.ALLOW):
            self.assertNotIn(legacy, daily.config_description)
        self.assertNotIn('预留', getattr(daily, 'instructions', None) or '')

    def test_estimate_and_stop_reason_shown(self):
        def train(task, *args, receipt, **kwargs):
            receipt.planned_runs = 5
            receipt.submitted = receipt.verified = receipt.exited = True
            return '第 1 场：已核验\n预计剩余精力 45（未核实）扣除下一场 30 后低于预留 45，已停止'

        self.task.config = {**self.task.default_config, tr.ALLOW: True, tr.RUNS: 5, tr.BUDGET: 180, tr.RESERVE: 45}
        with patch.object(tr, 'run_training', side_effect=train):
            self.task.run()
        info = dict(c.args for c in self.task.info_set.call_args_list)
        self.assertIn('预留 45 精力', info[tr.ESTIMATE])
        self.assertEqual(info[tr.VERIFIED], '1/5')
        self.assertIn('低于预留 45', info[tr.STOP])

    def test_daily_shows_consumption_plan_estimate_not_legacy_reserve(self):
        from tests.test_daily_flow_estate import load_task
        from src.daily_flow import consumption_plan as cp
        daily = load_task()[0]
        daily.config.update({'自动历练': True, tr.TARGET: '日常筹备', '日常筹备': tr.EXERCISE,
                             tr.ALLOW: True, tr.RESERVE: 45})
        daily.build_modules()
        shown = dict(c.args for c in daily.info_set.call_args_list)[tr.ESTIMATE]
        # 一键日常的预计来自新的消耗计划；旧预留/授权/预算键不参与。未选择消耗方式时不承诺任何场数。
        self.assertIn('未选择精力消耗方式', shown)
        self.assertNotIn('预留 45 精力', shown)
        self.assertEqual(shown, tr.estimate(daily.config, daily=True).text())
        # 选择「全部消耗」清单后展示计划本身：说明按当时余额自动选倍率与分配规则，不承诺固定场数或预留。
        daily.config[cp.TRAIN_MODE_KEY] = cp.MODE_ALL
        daily.config[cp.TRAIN_ALL_PLAN_KEY] = cp.training_all_to_config((tr.EXERCISE,))
        self.assertTrue(cp.training_plan(daily.config).ok)
        daily.build_modules()
        shown = dict(c.args for c in daily.info_set.call_args_list)[tr.ESTIMATE]
        self.assertIn('全部消耗', shown)
        self.assertIn('当前仅展示分配规则', shown)
        self.assertNotIn('预留 45 精力', shown)
        self.assertNotIn('最多', shown)
        self.assertEqual(shown, tr.estimate(daily.config, daily=True).text())


@unittest.skipIf(tr is None or _ok_config() is None, '需要 NumPy 与 OK 的 Config')
class ReserveSavedConfigTests(unittest.TestCase):
    """独立入口用 OK 真实的 Config 读取预留键加入前保存的 json：补入 0，其余保持，策略与预计文字不变。"""

    def test_old_json_gains_zero_reserve_and_keeps_everything_else(self):
        from tests.test_daily_flow_estate import load_task
        Config = _ok_config()
        # 只有独立入口还有预留配置键；一键日常已移除该键，旧 json 不再补入或使用。
        for saved in ({tr.ALLOW: True, tr.RATE: tr.DOUBLE},
                      {tr.ALLOW: True, tr.RATE: tr.SINGLE, tr.RUNS: 3, tr.BUDGET: 60}):
            with self.subTest(saved=saved):
                holder = SimpleNamespace(default_config={}, config_type={}, config_description={})
                tr.configure(holder, daily=False)
                folder = self.enterContext(TemporaryDirectory())
                Path(folder, 'T.json').write_text(json.dumps(saved, ensure_ascii=False), encoding='utf-8')
                loaded = dict(Config('T', holder.default_config, folder=folder))
                self.assertEqual(loaded[tr.RESERVE], 0)
                for key, value in saved.items():
                    if key in holder.default_config:
                        self.assertEqual(loaded[key], value)
                without = {k: v for k, v in loaded.items() if k != tr.RESERVE}
                self.assertEqual(tr.RunPolicy.read(SimpleNamespace(config=loaded)),
                                 tr.RunPolicy.read(SimpleNamespace(config=without)))
                self.assertEqual(tr.estimate(loaded).text(), tr.estimate(without).text())
        # 新一键日常的默认配置里没有预留/场数/预算/旧授权键；真实 Config 加载旧 json 也不会再补入它们。
        daily = load_task()[0]
        folder = self.enterContext(TemporaryDirectory())
        Path(folder, 'Daily.json').write_text(json.dumps(
            {tr.ALLOW: True, tr.RATE: tr.DOUBLE, tr.RUNS: 5, tr.BUDGET: 180, tr.RESERVE: 45,
             tr.TARGET: '日常筹备', '日常筹备': tr.EXERCISE}, ensure_ascii=False), encoding='utf-8')
        loaded = dict(Config('Daily', daily.default_config, folder=folder))
        for legacy in (tr.RUNS, tr.BUDGET, tr.RESERVE, tr.ALLOW, tr.TARGET):
            self.assertNotIn(legacy, daily.default_config)
            self.assertNotIn(legacy, loaded)
        self.assertNotEqual(loaded[tr.RATE], tr.SINGLE)  # 旧倍率不是新「次数消耗」的倍率选择。
        self.assertEqual(loaded.get('_历练次数消耗清单'), '[]')
        self.assertFalse(tr.authorized(SimpleNamespace(config=loaded)))


if __name__ == '__main__':
    unittest.main()
