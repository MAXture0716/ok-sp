"""一键日常历练：不再有场数/预算/预留/倍率配置，按领奖页实际余额逐场付费。

新语义：每场领奖前读实际余额，>=60 自动双倍（60），30–59 自动单倍（30），<30 停止；
不设固定场数：结算页的「消耗：30 再来一次」会先实付 30 并直接进入下一场战斗（restarted=True，
retry_cost=30）。因此只有结算后余额同时够续战费 30 和下一场领奖门槛 30（next_floor=60）才点它；
否则退出结算页，由循环层按预计余额决定是否重新入场。下一场领奖页先核对预计值，再按实读余额
选倍率、付领奖费；回执 energy_before 记的就是该场领奖页实读余额（扣领奖费之前）。
旧 RUNS/BUDGET/RESERVE/RATE/ALLOW 键对一键日常不再生效；独立入口仍按旧策略。
用替身 execute 模拟每场实际余额与回执，只验证续战决策；不连接游戏、不发输入。
"""
from types import SimpleNamespace
from unittest import TestCase, skipIf
from unittest.mock import Mock, patch

from src.daily_flow import consumption_plan as cp
from src.daily_flow.actions import acquire_window_lease
from src.daily_flow.contracts import ModuleStatus
from src.daily_flow.journal import NoPendingJournal

try:
    from src.daily_flow.modules import daily_training, training_run as tr
    from tests import test_daily_training
except ModuleNotFoundError as error:
    if error.name != 'numpy':
        raise
    tr = None

AUTO = '自动历练'


class Game:
    """模拟每场领奖页读到的真实余额；outcomes[i] 决定第 i 场的回执。

    ok=已核验并退出；unverified=提交但未核验；unclear=提交后异常；unread=已核验但没读到入场前余额。
    一键日常（direct_only=True）每场按领奖页余额重选倍率：>=60 双倍 60，30–59 单倍 30，<30 停止；
    领奖后若余额还够下一场最低单倍 30，就点「再来一次」：实测一键日常不会当场扣 30
    （receipt.restarted=True），下一场直接从战斗开始；下一场领奖页完全以现场实读余额为准，
    不按上场预计值拦截。回执 energy_before 记这个实读值。
    独立入口（direct_only=False）仍按旧策略固定扣 tr.cost(task)，续战同样先付 30（=limit）。
    """

    def __init__(self, task, balance, outcomes=None, on_round=None):
        self.task, self.balance, self.outcomes = task, balance, outcomes or {}
        self.on_round = on_round or {}
        self.calls = []        # 每场 execute 收到的 (expected_energy, 实扣费用或 None)
        self.retry_flags = []  # 每场 execute 收到的 retry_next（是否允许结算页原地续战）
        self.restarts = []     # 每场 execute 收到的 from_restart（是否从上一场「再来一次」直接开打）
        self.readings = []     # 每场 execute 开头实读的余额（续战轮即下一场领奖页的重读值）

    def execute(self, task, native, lease, journal, sample, guard, *, receipt, expected_energy=None,
                reserve=0, direct_only=False, retry_next=None, from_restart=False, **kwargs):
        index = len(self.calls)
        self.retry_flags.append(retry_next)
        self.restarts.append(from_restart)
        self.readings.append(self.balance)
        outcome = self.outcomes.get(index, 'ok')
        # 退回入口重新进入（expected 非 None、不是续战轮）：只在入场前读到预计余额，
        # 实际必须落在 [预计, 预计+2（自然回复）] 内，否则不入场（TrainingSkip → 第 N 场未入场）。
        if expected_energy is not None and not from_restart and not (expected_energy <= self.balance <= expected_energy + 2):
            self.calls.append((expected_energy, None))
            raise tr.TrainingSkip(f'上场扣减不符：预计至少剩 {expected_energy}，实读 {self.balance}，不继续挑战')
        if from_restart:
            # 「消耗：30 再来一次」在上一场结算页已实付 30 并直接进入本轮战斗（续战轮已入场）。
            # 余额只能在打完后的领奖页读到：先比对预计值，对不上就不提交本轮领取、不扣领奖费，
            # execute 返回提示而不是抛异常（回执 entered=True、submitted=False）。
            receipt.entered = True
            receipt.energy_before = expected_energy
        if direct_only:
            fee = 60 if self.balance >= 60 else 30
            if self.balance < 30:
                self.calls.append((expected_energy, None))
                receipt.entered = True  # 已打完这一场，到领奖页才发现不足单倍 30，不提交领取
                raise tr.TrainingSkip(f'领奖页当前精力 {self.balance}，不足单倍 30，已停止')
        else:
            fee = tr.cost(task)
            if self.balance < fee:
                self.calls.append((expected_energy, None))
                raise tr.TrainingSkip('入场前核实余额不足')
            if reserve and self.balance - fee < reserve:
                self.calls.append((expected_energy, None))
                raise tr.LimitReached('入场前核实余额不足或低于预留')
        self.calls.append((expected_energy, fee))
        receipt.entered = True
        # 真实 execute 领奖前把 receipt.energy_before 记成本场领奖页实读余额（扣领奖费之前的基线），
        # 续战轮也一样（上一场留的预计值被实读值覆盖）。outcome='unread' 模拟没读到余额。
        receipt.energy_before = None if outcome == 'unread' else self.balance
        receipt.charged = fee
        receipt.submitted = True
        if outcome == 'unclear':
            raise RuntimeError('历练领取结果不明，不重试')
        receipt.verified = outcome != 'unverified'
        if receipt.verified:
            self.balance -= fee
            receipt.exited = True
            # 真实 execute 在核验后的结算页点「消耗：30 再来一次」：按钮先实付 30 才进入下一场。
            # 日常要留足续战费 30 + 下一场领奖门槛 30（next_floor=60）；独立入口 next_floor=本场费用。
            # 实测：一键日常点「再来一次」不会当场扣30；下轮领奖页按实读余额继续选倍率。
            # 只要求当前余额还够下一场最低单倍30。独立入口仍按旧预算策略实付续战费。
            next_floor = 30 if direct_only else fee
            if retry_next and not reserve and self.balance >= next_floor and receipt.energy_before is not None:
                receipt.restarted = True
                if not direct_only:
                    self.balance -= 30
                    receipt.retry_cost = 30
        if index in self.on_round:
            self.on_round[index](self)
        if receipt.restarted:
            return f'已核验{"双倍" if fee == 60 else "单倍"}奖励，通过「再来一次」进入下一场'
        return f'已按{"双倍" if fee == 60 else "单倍"}提交'


@skipIf(tr is None, '需要 NumPy')
class DailyBudgetRunTests(TestCase):
    def run_daily(self, balance, *, rate=None, budget=180, reserve=0, outcomes=None, on_round=None, runs=None, config=None):
        base = {AUTO: True, tr.TARGET: '日常筹备', '日常筹备': tr.EXERCISE,
                tr.ALLOW: True, tr.RATE: rate or tr.SINGLE, tr.BUDGET: budget, tr.RESERVE: reserve}
        if runs is not None:
            base[tr.RUNS] = runs  # 旧版残留的场数键对一键日常不起作用
        if config is not None:
            base.update(config)
        task = SimpleNamespace(config=base, info_set=Mock())
        game = Game(task, balance, outcomes, on_round)
        receipt = tr.TrainingReceipt()
        with patch.object(tr, 'execute', side_effect=game.execute):
            try:
                policy = tr.RunPolicy.read(task, daily=True)
                message = tr.run_rounds(policy, task, Mock(), Mock(), NoPendingJournal(), Mock(), lambda: None,
                                        target=tr.EXERCISE, receipt=receipt, direct_only=True, auto_rate=True)
            except RuntimeError as error:
                message = error
        verified = sum(r.verified for r in receipt.rounds)
        return game, receipt, verified, message

    def test_daily_charges_from_actual_balance_and_ignores_legacy_budget_keys(self):
        cases = (
            # 实际余额, 旧配置, 每场领奖页实读余额（回执 energy_before）, 每场领奖实扣, 每场结算后是否真的点了续战
            (240, dict(rate=tr.SINGLE, budget=180, runs=3),
             [240, 180, 120, 60], [60, 60, 60, 60], [True, True, True, False]),  # 旧预算不再限制
            (240, dict(rate=tr.DOUBLE, budget=30, reserve=180, runs=1),
             [240, 180, 120, 60], [60, 60, 60, 60], [True, True, True, False]),  # 旧 RATE/RUNS/BUDGET/RESERVE 全忽略
            (240, dict(budget=100), [240, 180, 120, 60], [60, 60, 60, 60], [True, True, True, False]),
            (240, dict(budget=0), [240, 180, 120, 60], [60, 60, 60, 60], [True, True, True, False]),
            (240, dict(budget=480, reserve=90), [240, 180, 120, 60], [60, 60, 60, 60], [True, True, True, False]),
            # 480：每场双倍60、续战不预扣；最后 60→0 后停，共8场。
            (480, dict(budget=480, rate=tr.DOUBLE),
             [480, 420, 360, 300, 240, 180, 120, 60], [60]*8, [True]*7+[False]),
            # 90：双倍60后实剩30；点免费续战，下一场领奖页实读30 → 单倍30 → 0停。
            (90, dict(), [90, 30], [60, 30], [True, False]),
            # 100：双倍60后实剩40；下一场实读40 → 单倍30 → 10停。
            (100, dict(), [100, 40], [60, 30], [True, False]),
            # 140→80：现场实测路径，80仍够双倍60→20停（不得按“再来一次扣30”误算成50）。
            (140, dict(), [140, 80], [60, 60], [True, False]),
            (60, dict(), [60], [60], [False]),
            (59, dict(), [59], [30], [False]),
            (30, dict(), [30], [30], [False]),
        )
        for balance, options, before, charges, restarted in cases:
            with self.subTest(balance=balance, options=options):
                game, receipt, verified, message = self.run_daily(balance, **options)
                self.assertEqual(receipt.planned_runs, 999)  # policy.runs 只是上限，不是固定场数
                self.assertEqual([fee for _, fee in game.calls], charges)
                self.assertEqual([r.charged for r in receipt.rounds], charges)
                self.assertEqual([r.energy_before for r in receipt.rounds], before)
                # 首场不带预计余额；之后每场预计值 = 上场领奖页实读余额 − 上场实选费用 − 上场续战费 30（若点了）。
                # 续战轮在下一场领奖页实读、回入口轮在入场前读，本组无反例故 readings == before。
                self.assertEqual([expected for expected, _ in game.calls], [None, *before[1:]])
                self.assertEqual(verified, len(charges))
                self.assertIs(receipt.limit_reached, True)
                self.assertIn('不足以领取下一场', message)
                # 每场 execute 都收到 retry_next=True（日常不受旧 RUNS/RESERVE 限制，允许续战）；
                # 是否真点「再来一次」由 execute 按结算后余额决定：够 60 的轮先付 30 续战费并 restarted=True；
                # 不够 60（含 90/100 的首场）则 restarted=False，退出结算页，由循环层按预计余额决定是否重入。
                self.assertEqual(game.readings, before)
                self.assertEqual(game.retry_flags, [True] * len(charges))
                self.assertEqual(game.restarts, [False] + restarted[:-1])
                self.assertEqual([r.restarted for r in receipt.rounds], restarted)
                self.assertEqual([r.retry_cost for r in receipt.rounds], [None] * len(restarted))
                self.assertTrue(all(r.exited for r in receipt.rounds))
                self.assertEqual(game.balance, before[-1] - charges[-1])

    def test_daily_stops_when_actual_balance_below_30(self):
        # 首场照常打完（入场不受预算门槛限制），到领奖页实读 29 < 30：不提交领取、不扣费，直接停止。
        game, receipt, verified, message = self.run_daily(29)
        self.assertEqual(verified, 0)
        self.assertEqual([fee for _, fee in game.calls], [None])
        self.assertEqual(game.readings, [29])
        self.assertTrue(receipt.entered)
        self.assertFalse(receipt.submitted)
        self.assertIsNone(receipt.charged)
        self.assertIsNone(receipt.retry_cost)
        self.assertIs(receipt.limit_reached, False)
        self.assertIn('不足单倍 30', str(message))

    def test_daily_uses_actual_reward_page_balance_not_a_stale_prediction(self):
        # 实测现场：140 领双倍60后实际仍读出80（「再来一次」没有当场扣30）。
        # 旧代码预扣30预测50并把80拒绝；现在只认领奖页实读：80→双倍60→20停。
        game, receipt, verified, message = self.run_daily(140)
        self.assertEqual([fee for _, fee in game.calls], [60, 60])
        self.assertEqual([r.energy_before for r in receipt.rounds], [140, 80])
        self.assertEqual([r.charged for r in receipt.rounds], [60, 60])
        self.assertEqual([r.retry_cost for r in receipt.rounds], [None, None])
        self.assertEqual([r.restarted for r in receipt.rounds], [True, False])
        self.assertEqual(game.restarts, [False, True])
        self.assertEqual(game.balance, 20)
        self.assertEqual(verified, 2)
        self.assertIs(receipt.limit_reached, True)
        self.assertIn('不足以领取下一场', message)
        # 即使中途读数因自然恢复上涨，也直接以新实读值为下一场基线，不再拿旧预测卡掉。
        game, receipt, verified, message = self.run_daily(
            240, on_round={0: lambda g: setattr(g, 'balance', g.balance + 20)})
        self.assertEqual([r.energy_before for r in receipt.rounds], [240, 200, 140, 80])
        self.assertEqual([fee for _, fee in game.calls], [60, 60, 60, 60])
        self.assertEqual(verified, 4)

    def test_legacy_rate_or_allow_change_does_not_stop_but_real_revocation_does(self):
        # 旧 RATE/ALLOW 改动不再影响已经获准的一键日常：继续按实际余额付费直到不足 30。
        for change in ({tr.RATE: tr.DOUBLE}, {tr.ALLOW: False}):
            with self.subTest(ignored=change):
                game, receipt, verified, message = self.run_daily(
                    240, on_round={0: lambda game, c=change: game.task.config.update(c)})
                # 240→180→120→60→0，共4场双倍，续战不预扣。
                self.assertEqual((verified, [fee for _, fee in game.calls]), (4, [60, 60, 60, 60]))
                self.assertEqual(game.restarts, [False, True, True, True])
                self.assertEqual([r.restarted for r in receipt.rounds], [True, True, True, False])
                self.assertIs(receipt.limit_reached, True)
                self.assertIn('不足以领取下一场', message)
        # 真正撤销授权（关闭自动历练/改目标/清掉已选副本）时下一场不再调用 execute。
        for change in ({AUTO: False}, {tr.TARGET: tr.OFF}, {'日常筹备': tr.training_options.CHOOSE}):
            with self.subTest(revoked=change):
                game, receipt, verified, message = self.run_daily(
                    240, on_round={0: lambda game, c=change: game.task.config.update(c)})
                self.assertEqual((verified, len(game.calls)), (1, 1))
                self.assertEqual(len(receipt.rounds), 1)
                self.assertEqual(game.restarts, [False])
                self.assertTrue(receipt.rounds[0].restarted)  # 第一场的「再来一次」是在撤销前点的
                self.assertIs(getattr(receipt, 'limit_reached', None), False)
                self.assertIn('已变化', message)

    def test_abnormal_receipts_stop_without_another_round(self):
        for outcome, verified in (('unverified', 1), ('unread', 2)):
            with self.subTest(outcome=outcome):
                game, receipt, got, message = self.run_daily(240, outcomes={1: outcome})
                self.assertEqual(len(game.calls), 2)
                self.assertEqual(got, verified)
                self.assertEqual(len(receipt.rounds), 2)
                self.assertEqual(game.restarts, [False, True])
                self.assertEqual([r.restarted for r in receipt.rounds], [True, False])
                if outcome == 'unverified':
                    self.assertFalse(receipt.rounds[1].verified)
                    self.assertFalse(receipt.rounds[1].exited)
                else:
                    self.assertTrue(receipt.rounds[1].verified)
                    self.assertIsNone(receipt.rounds[1].energy_before)
                    self.assertTrue(receipt.rounds[1].exited)
                self.assertIs(getattr(receipt, 'limit_reached', None), False)
        game, receipt, verified, message = self.run_daily(240, outcomes={2: 'unclear'})
        self.assertIsInstance(message, RuntimeError)
        self.assertEqual((verified, len(game.calls), [fee for _, fee in game.calls]), (2, 3, [60, 60, 60]))
        self.assertEqual([r.restarted for r in receipt.rounds], [True, True, False])
        self.assertFalse(receipt.rounds[2].verified)
        self.assertEqual([r.exited for r in receipt.rounds], [True, True, False])

    def test_verified_reserve_refusal_on_later_round_is_a_normal_limit(self):
        # 审查 N2：入场前核实余额后因预留拒绝，与预计值停止同样算正常到达上限；读数不符仍是异常。
        limit = getattr(tr, 'LimitReached', None)
        self.assertIsNotNone(limit, '缺少区分正常上限的拒绝类型')
        self.assertTrue(issubclass(limit, tr.TrainingSkip))
        for error, expected in ((limit('入场前核实余额 60，扣除本场 30 后低于预留 45，未进入'), True),
                                (tr.TrainingSkip('精力读数和上场扣减不符（应剩 210），不继续挑战'), False),
                                (tr.TrainingSkip('入场前未确认精力与授权，未进入'), False)):
            with self.subTest(error=str(error)):
                game = Game(None, 240)
                original = game.execute

                def execute(*args, error=error, **kwargs):
                    if len(game.calls) == 1:
                        game.calls.append(None)
                        raise error
                    return original(*args, **kwargs)
                task = SimpleNamespace(config={tr.ALLOW: True, tr.RATE: tr.SINGLE, tr.BUDGET: 180}, info_set=Mock())
                receipt = tr.TrainingReceipt()
                with patch.object(tr, 'execute', side_effect=execute):
                    message = tr.run_rounds(tr.RunPolicy.read(task, daily=True), task, Mock(), Mock(),
                                            NoPendingJournal(), Mock(), lambda: None, target=tr.EXERCISE,
                                            receipt=receipt, direct_only=True, auto_rate=True)
                self.assertEqual(len(game.calls), 2)
                self.assertIs(getattr(receipt, 'limit_reached', None), expected)
                self.assertIn('第 2 场未入场', message)

    def test_standalone_keeps_round_count(self):
        task = SimpleNamespace(config={tr.ALLOW: True, tr.RATE: tr.SINGLE, tr.RUNS: 3, tr.BUDGET: 180},
                               info_set=Mock())
        game = Game(task, 240)
        policy = tr.RunPolicy.read(task)
        self.assertEqual((policy.cost, policy.runs, policy.budget, policy.verify_each), (30, 3, 180, False))
        receipt = tr.TrainingReceipt()
        with patch.object(tr, 'execute', side_effect=game.execute):
            tr.run_rounds(policy, task, Mock(), Mock(), NoPendingJournal(), Mock(), lambda: None,
                          target=tr.EXERCISE, receipt=receipt)
        self.assertEqual(len(game.calls), 3)
        self.assertEqual([fee for _, fee in game.calls], [30, 30, 30])
        # 独立入口仍按旧预算策略：前两场结束后可在结算页「再来一次」。
        self.assertEqual(game.retry_flags, [True, True, False])
        self.assertEqual(game.restarts, [False, True, True])
        self.assertEqual([r.restarted for r in receipt.rounds], [True, True, False])
        # 独立入口的「再来一次」同样先实付 30 续战费：240→210→180（续战后下一场领奖页实读）→150→120。
        self.assertEqual([r.energy_before for r in receipt.rounds], [240, 180, 120])
        self.assertEqual([r.retry_cost for r in receipt.rounds], [30, 30, None])
        self.assertEqual([expected for expected, _ in game.calls], [None, 180, 120])
        self.assertTrue(all(r.exited for r in receipt.rounds))

    def test_standalone_still_observes_reserve(self):
        task = SimpleNamespace(config={tr.RATE: tr.SINGLE, tr.RUNS: 8, tr.BUDGET: 270, tr.RESERVE: 90},
                               info_set=Mock())
        game = Game(task, 240)
        receipt = tr.TrainingReceipt()
        policy = tr.RunPolicy.read(task)
        self.assertEqual((policy.cost, policy.runs, policy.budget, policy.reserve, policy.verify_each),
                         (30, 8, 270, 90, False))
        with patch.object(tr, 'execute', side_effect=game.execute):
            message = tr.run_rounds(policy, task, Mock(), Mock(), NoPendingJournal(), Mock(), lambda: None,
                                    target=tr.EXERCISE, receipt=receipt)
        # 240→210→180→150→120→90：再扣一场只剩 60，低于预留 90，按预计值正常停止（共 5 场）。
        self.assertEqual([fee for _, fee in game.calls], [30] * 5)
        self.assertEqual([r.energy_before for r in receipt.rounds], [240, 210, 180, 150, 120])
        self.assertEqual(game.retry_flags, [False] * 5)  # 有预留时不允许结算页续战
        self.assertEqual(game.restarts, [False] * 5)
        self.assertEqual([r.restarted for r in receipt.rounds], [False] * 5)
        self.assertTrue(all(r.exited for r in receipt.rounds))
        self.assertIs(receipt.limit_reached, True)
        self.assertIn('低于预留 90', message)


@skipIf(tr is None, '需要 NumPy')
class DailyModuleStatusTests(TestCase):
    """接到 DailyTraining：按余额不足 30 正常停下记为完成；真正撤销授权时不进入历练。"""

    def setUp(self):
        test_daily_training.DailyTrainingTests.setUp(self)
        # 正式界面走新的「全部消耗」授权；旧倍率/预算只是残留值，不应再阻断或截断本次执行。
        self.task.config.update({tr.TARGET: '日常筹备', '日常筹备': tr.EXERCISE,
                                 cp.TRAIN_MODE_KEY: cp.MODE_ALL,
                                 cp.TRAIN_ALL_PLAN_KEY: cp.training_all_to_config((tr.EXERCISE,)),
                                 tr.ALLOW: True, tr.RATE: tr.SINGLE, tr.BUDGET: 480})
        self.task._daily_simple_confirmed = True

    def play(self, balance, outcomes=None):
        game = Game(self.task, balance, outcomes)

        def train(task, native, lease, journal, *, target, receipt, direct_only, auto_rate=False, **kwargs):
            policy = tr.RunPolicy.read(task, daily=direct_only)
            with patch.object(tr, 'execute', side_effect=game.execute):
                return tr.run_rounds(policy, task, native, lease, journal, Mock(), lambda: None,
                                     target=target, receipt=receipt, direct_only=direct_only, auto_rate=auto_rate)

        with acquire_window_lease() as lease, patch.object(tr, 'run_training', side_effect=train), \
                patch.object(daily_training, 'read_pc', return_value=SimpleNamespace(page=daily_training.HOME)):
            return game, daily_training.DailyTraining(tr.EXERCISE).run(self.task, lease, self.gateway)

    def test_balance_limited_run_of_more_than_three_is_completed(self):
        game, result = self.play(300)
        # 300：双倍60 → 240；够续战门槛 60 → 实付30 → 210；210：双倍60 → 150 → 续战30 → 120；
        # 120：双倍60 → 60 → 续战30 → 30；第四场领奖页实读 30：单倍30 → 0，不够续战 → 退出；
        # 下一轮在循环层按预计值 0<30 正常停止。共 4 场实扣，续战 3 次。
        self.assertEqual([fee for _, fee in game.calls], [60, 60, 60, 60, 60])
        self.assertEqual(len(game.calls), 5)
        self.assertEqual(game.readings, [300, 240, 180, 120, 60])
        self.assertEqual(game.retry_flags, [True] * 5)
        self.assertEqual(game.restarts, [False, True, True, True, True])
        self.assertEqual((result.status, result.verified_actions, result.actions), (ModuleStatus.COMPLETED, 5, 5))

    def test_unverified_receipt_is_uncertain_not_completed(self):
        game, result = self.play(240, {1: 'unverified'})
        self.assertEqual(len(game.calls), 2)
        self.assertEqual(game.restarts, [False, True])
        self.assertEqual(game.retry_flags, [True, True])
        self.assertEqual(result.status, ModuleStatus.UNCERTAIN)

    def test_legacy_allow_flag_no_longer_blocks_daily(self):
        self.task.config[tr.ALLOW] = False
        game, result = self.play(90)
        self.assertEqual([fee for _, fee in game.calls], [60, 30])
        # 90：首场双倍 60 后剩 30→点免费「再来一次」，次场领奖页实读 30→单倍 30。
        self.assertEqual(game.restarts, [False, True])
        self.assertEqual(game.retry_flags, [True, True])
        self.assertEqual((result.status, result.verified_actions), (ModuleStatus.COMPLETED, 2))

    def test_unauthorised_never_starts(self):
        self.task.config[AUTO] = False
        with patch.object(tr, 'run_training') as run, acquire_window_lease() as lease:
            result = daily_training.DailyTraining(tr.EXERCISE).run(self.task, lease, self.gateway)
        run.assert_not_called()
        self.assertEqual(result.status, ModuleStatus.NOT_AUTHORIZED)
        self.task.executor.interaction.foreground_input.assert_not_called()
