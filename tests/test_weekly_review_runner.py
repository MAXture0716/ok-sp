"""重案回顾 runner 的离线测试：假页面状态机 + 假输入，不创建真实游戏输入实例。"""
import json
import os
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase, skipIf
from unittest.mock import Mock, patch

from src.daily_flow.actions import ActionGateway, acquire_window_lease
from src.daily_flow.contracts import EvidenceLevel, ModuleResult, ModuleStatus
from src.daily_flow import reward_budget
from src.daily_flow.journal import ActionJournal, NoPendingJournal
from src.daily_flow.journal_parse import record_kind
from src.daily_flow.orchestrator import DailyOrchestrator
from src.daily_flow.report import DailyReport
from src.daily_flow.window_retry import INTERRUPTIONS
from tests.test_daily_flow_estate import load_task

try:
    from src.daily_flow.modules import weekly_review as wr
    from src.daily_flow.modules import weekly_review_runner as runner
    from src.daily_flow.modules import training_run as tr
    from src.daily_flow.modules.pc_ui import TODO_TRAINING
    from src.daily_flow.modules.reward_ui import HOME, MENU
except ModuleNotFoundError as error:
    if error.name != 'numpy':
        raise
    tr = None

COUNT_REGION = (16, 30, 700, 165)


@skipIf(tr is None, '需要 NumPy')
class _FakeGameCase(TestCase):
    """页面状态机：world/menu → todo → cards → detail → formation → battle；Esc 逐级回退。"""

    def setUp(self):
        self.task, _ = load_task()
        # 长按循环里的单调时钟；每轮前进50ms，用于验证 F 不依赖 OCR 的真实节拍。
        self.clock = [0.0]
        self.game = SimpleNamespace(state='world', title=wr.DUNGEONS[1], remaining=2, limit=3,
                                    stage='三阶',
                                    f2_works=True, mode='all',
                                    f_works=True, prompt=False, prompt_at=1.6, walked=0.0,
                                    energy=106, cost=60, claim_closes=True, claim_clicks=0,
                                    result_visible=True, result_confirms=True, result_clicks=0,
                                    result_returns_detail=True, claim_return_esc_works=True,
                                    diag_text='', glow=(960, 300), roof=None, turn_reveals=False,
                                    look_reveals=False, raised_scan_reveals=False,
                                    walking=False, during_walk_f=0, f_exhausts=False)
        self.window = SimpleNamespace(hwnd=7, visible_monitors=[])
        self.native = SimpleNamespace(
            target=7, size=(1920, 1080), hwnd_window=self.window,
            check=Mock(), calls=[],
            send_key=self._send_key, click_client=self._click, send_reward_esc=self._escape,
            activity_keys=self._activity_keys, training_turn=self._training_turn,
            activity_tap_during_hold=self._activity_tap_during_hold,
            weekly_scan_turn=self._weekly_scan_turn,
            weekly_scan_for_glow=self._weekly_scan_for_glow,
            weekly_look_up=self._weekly_look_up)
        self.task.executor.interaction = SimpleNamespace(foreground_input=Mock(return_value=self.native))
        self.task.executor.method = SimpleNamespace(hwnd_window=self.window)
        self.task.executor.feature_set = Mock()
        self.task.executor.next_frame = lambda: SimpleNamespace(shape=(1080, 1920, 3), state=self.game.state, mean=lambda: 37.0 if self.game.state in ('panel', 'exhausted', 'claimed') else 100.0)
        # main 的 BaseSPTask.next_frame 会先过「模式切换」弹窗识别（要可切片的真实画面）；
        # 本测试的假帧是 SimpleNamespace，直接从假执行器取帧，弹窗识别另有独立测试。
        self.task.next_frame = lambda: self.task.executor.next_frame()
        self.task.config['自动执行授权'] = True
        self.task.config['重案回顾（每周）'] = True
        self.task.config['重案回顾副本'] = self.game.title
        self.task._daily_simple_confirmed = True
        self.task.sleep = lambda _: None
        self.task.recover_daily = Mock(return_value='home')
        self.gateway = ActionGateway(self.task, NoPendingJournal())
        self.folder = TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.ledger = wr.WeeklyLedger(f'{self.folder.name}/weekly-review.json')
        self.module = runner.WeeklyReviewModule(self.ledger)
        self.ocr = patch.object(runner, '_read', side_effect=self._read)
        self.ocr2 = patch.object(wr, '_read', side_effect=self._read)
        self.pc = patch.object(runner, 'read_pc', side_effect=self._read_pc)
        self.glow = patch.object(runner, '_glow_point', side_effect=lambda frame: self.game.glow)
        self.roof = patch.object(runner, '_roof_point', side_effect=lambda frame: self.game.roof)
        for item in (self.ocr, self.ocr2, self.pc, self.glow, self.roof):
            item.start()
            self.addCleanup(item.stop)

    # ---- 假输入 ----
    def _send_key(self, key, down_time=None):
        self.native.calls.append(('key', key))
        if key == 'f2' and self.game.state == 'world' and self.game.f2_works:
            self.game.state = 'todo'

    def _click(self, action, point, guard):
        guard()
        self.native.calls.append(('click', action, tuple(point)))
        state = self.game.state
        if action == 'weekly_category' and state == 'todo':
            self.game.state = 'cards'
        elif action == 'weekly_card' and state == 'cards':
            self.game.state = 'detail'
        elif action == 'weekly_stage' and state == 'detail':
            self.game.stage = next((name for name, point in runner.STAGE_POINTS.items()
                                    if tuple(point) == tuple(self.native.calls[-1][2])), None)
        elif action == 'weekly_enter' and state == 'detail':
            self.game.state = 'formation'
        elif action == 'weekly_start_battle' and state == 'formation':
            self.game.state = 'battle'
        elif action == 'weekly_claim_confirm' and state == 'panel':
            self.game.claim_clicks += 1
            if self.game.claim_closes:
                self.game.state = 'claimed'
                if self.game.energy is not None:
                    self.game.energy -= self.game.cost
        elif action == 'weekly_claim_result_confirm' and state == 'claimed':
            self.game.result_clicks += 1
            if self.game.result_confirms:
                # 实机：结算页确认后先回周本难度选择界面，再由 runner 按 Esc 回世界。
                self.game.state = ('claim_return_detail'
                                   if self.game.result_returns_detail else 'world')

    def _activity_keys(self, keys, seconds, guard, release_when=None):
        guard()
        self.native.calls.append(('activity', tuple(keys), seconds))
        if tuple(keys) == ('f',):
            if self.game.walking:
                self.game.during_walk_f += 1
            if self.game.state == 'victory' and self.game.prompt and self.game.f_works:
                self.game.state = 'exhausted' if self.game.f_exhausts else 'panel'
                # 实机中弹窗一出现就全屏压暗，场景里的白光不再可见。
                self.game.glow = None
        elif tuple(keys) in (('w',), ('w', 'shift')):
            self.game.walking = True
            try:
                remaining = seconds
                with patch.object(runner, 'monotonic', side_effect=lambda: self.clock[0]):
                    while remaining > 0:
                        step = min(.05, remaining)
                        remaining -= step
                        self.clock[0] += step
                        self.game.walked += step
                        if self.game.state == 'victory' and self.game.walked >= self.game.prompt_at:
                            self.game.prompt = True
                        if release_when is not None and release_when():
                            break
            finally:
                self.game.walking = False

    def _activity_tap_during_hold(self, key, guard, *, down_time=.06):
        guard()
        self.native.calls.append(('activity', (key,), down_time))
        if key == 'f':
            if self.game.walking:
                self.game.during_walk_f += 1
            if self.game.state == 'victory' and self.game.prompt and self.game.f_works:
                self.game.state = 'exhausted' if self.game.f_exhausts else 'panel'
                self.game.glow = None

    def _escape(self, guard):
        guard()
        self.native.calls.append(('esc',))
        if self.game.state == 'claim_return_detail':
            if self.game.claim_return_esc_works:
                self.game.state = 'world'
            return
        self.game.state = {'detail': 'cards', 'cards': 'todo', 'todo': 'world', 'menu': 'world',
                           'battle': 'battle', 'formation': 'formation'}.get(self.game.state, self.game.state)

    def _training_turn(self, direction, guard, *, divisor=1):
        guard()
        self.native.calls.append(('turn', direction, divisor))
        if self.game.turn_reveals:
            self.game.glow = (960, 300)
        return 'turned'

    def _weekly_scan_turn(self, guard, units=600):
        guard()
        self.native.calls.append(('smooth_turn', units))
        if self.game.turn_reveals:
            self.game.glow = (960, 300)
        return 'turned'

    def _weekly_scan_for_glow(self, guard, observe, *, max_units=18000):
        guard()
        self.native.calls.append(('continuous_scan', max_units))
        if ('look_up',) in self.native.calls:
            if self.game.raised_scan_reveals == 'roof':
                self.game.roof = (960, 200)
            elif self.game.raised_scan_reveals == 'glow':
                self.game.glow = (960, 300)
            if self.game.glow is not None or self.game.roof is not None:
                return observe()
            return None
        if self.game.glow is not None:
            return observe()
        if self.game.turn_reveals:
            self.game.glow = (960, 300)
            return observe()
        return None

    def _weekly_look_up(self, guard):
        guard()
        self.native.calls.append(('look_up',))
        if self.game.look_reveals == 'roof':
            self.game.roof = (960, 200)
        elif self.game.look_reveals == 'glow':
            self.game.glow = (960, 300)

    # ---- 假 OCR / 页面读取 ----
    def _words(self, *texts):
        return [SimpleNamespace(text=text) for text in texts]

    def _read(self, task, frame, region):
        state = frame.state
        if state == 'world' and tuple(region) == runner.WORLD_ENERGY_REGION:
            if self.game.energy is None:
                return []
            return [SimpleNamespace(text=f'{self.game.energy}/240', x=.90, y=.055)]
        if state == 'todo' and tuple(region) == runner.CATEGORY_REGION:
            return self._words('重案回顾')
        if state == 'cards' and tuple(region) == runner.CARDS_REGION:
            return self._words(*wr.DUNGEONS)
        if state in ('detail', 'claim_return_detail'):
            if tuple(region) == COUNT_REGION:
                return self._words(self.game.title,
                                   f'本周可收取奖励次数：{self.game.remaining}/{self.game.limit}')
            if tuple(region) == runner.STAGE_TITLE_REGION:
                return self._words(f'{self.game.title}·{self.game.stage}')
            if tuple(region) == runner.DETAIL_ENTER:
                return self._words('进入历练')
        if state == 'formation':
            if tuple(region) == runner.FORMATION_HEAD:
                return self._words('搭档')
            if tuple(region) == runner.FORMATION_START:
                return self._words('开始战斗')
        if state == 'victory':
            if tuple(region) == runner.VICTORY_REGION:
                return self._words('历练完成')
        if state == 'panel':
            if tuple(region) == runner.PANEL_TITLE_REGION:
                return self._words('领取奖励')
            if tuple(region) == runner.PANEL_DESC_REGION:
                return self._words('可消耗精力领取对应奖励，请确认是否领取')
            if tuple(region) == runner.PANEL_ROW_REGION:
                return self._words('x1', f'消耗 x{self.game.cost}获取奖励')
            if tuple(region) == runner.PANEL_BUTTONS_REGION:
                return self._words('放弃奖励', '领取奖励')
            if tuple(region) == runner.PANEL_ENERGY_REGION:
                if self.game.energy is None:
                    return []
                return [SimpleNamespace(text=f'{self.game.energy}/240', x=.93, y=.055)]
        if state == 'claimed':
            if (tuple(region) == runner.CLAIM_RESULT_TITLE_REGION
                    and self.game.result_visible):
                return self._words('历练成功', '获得')
            if (tuple(region) == runner.CLAIM_RESULT_BUTTON_REGION
                    and self.game.result_visible):
                return self._words('确认')
            if tuple(region) == runner.DIAG_REGION and self.game.diag_text:
                return self._words(self.game.diag_text)
        if state == 'exhausted' and tuple(region) == runner.DIAG_REGION:
            return self._words('领取奖励', '可获取奖励次数已达上限，暂无法获取奖励',
                               '退出历练', '再来一次')
        return []

    def _read_pc(self, frame, task, features, mode):
        page = {'world': HOME, 'menu': MENU, 'todo': TODO_TRAINING,
                'cards': TODO_TRAINING}.get(frame.state, 'unknown')
        return SimpleNamespace(page=page)


@skipIf(tr is None, '需要 NumPy')
class WeeklyBuildModulesTests(TestCase):
    def test_weekly_options_default_and_assemble_is_off(self):
        task, _ = load_task()
        self.assertIs(task.default_config[runner.ASSEMBLE_KEY], False)
        self.assertIn('尚未适配', task.config_description[runner.ASSEMBLE_KEY])

    def test_enabled_weekly_or_training_without_new_mode_is_explicitly_blocked(self):
        task, _ = load_task()
        task.executor.interaction = SimpleNamespace(foreground_input=Mock())
        self.assertNotIn('weekly_review', [m.module_id for m in task.build_modules()])
        for value in (False, 1, 'true', None):
            task.config['自动重案回顾'] = value
            self.assertNotIn('weekly_review', [m.module_id for m in task.build_modules()])
        task.config.pop('自动重案回顾')
        self.assertNotIn('weekly_review', [m.module_id for m in task.build_modules()])

        task.config['自动重案回顾'] = True
        modules = task.build_modules()
        ids = [m.module_id for m in modules]
        # v0.36 保留 gift.GiftModule（backup 668f5a2 的 build_modules 无条件包含它）。
        self.assertEqual(ids, ['estate', 'estate_assist', 'mail', 'reputation', 'achievement', 'gift', 'roam', 'detective'])
        weekly_skip = next(s for s in task._build_skips if s.module_id == 'weekly_review')
        self.assertIs(weekly_skip.status, ModuleStatus.NOT_AUTHORIZED)
        self.assertIn('未选择', weekly_skip.note)

        task.config.update({tr.training_options.AUTO: True, tr.TARGET: '日常筹备',
                            '日常筹备': tr.EXERCISE})
        modules = task.build_modules()
        ids = [m.module_id for m in modules]
        # v0.36 保留 gift.GiftModule（backup 668f5a2 的 build_modules 无条件包含它）。
        self.assertEqual(ids, ['estate', 'estate_assist', 'mail', 'reputation', 'achievement', 'gift', 'roam', 'detective'])
        training_skip = next(s for s in task._build_skips if s.module_id == 'training')
        self.assertIs(training_skip.status, ModuleStatus.NOT_AUTHORIZED)
        # PR1 沿用旧版历练目标回退（没有新消耗方式时提示选择分类/副本并授权）。
        self.assertIn('请选择分类和副本', training_skip.note)
        task.executor.interaction.foreground_input.assert_not_called()

    def test_weekly_target_entering_daily_training_is_rejected_without_input(self):
        from src.daily_flow.modules.daily_training import DailyTraining
        task, _ = load_task()
        task.config.update({tr.training_options.AUTO: True, tr.TARGET: '日常筹备',
                            '日常筹备': tr.EXERCISE})
        module = DailyTraining('永恒与瞬息')
        gateway = ActionGateway(task, NoPendingJournal())
        with acquire_window_lease() as lease:
            result = module.run(task, lease, gateway)
        # 重案回顾是独立周本任务，不进入日常历练；不匹配的目标在发任何输入前拒绝。
        self.assertIs(result.status, ModuleStatus.NOT_AUTHORIZED)
        self.assertIn('精力授权', result.note)

    def test_build_skips_keep_enum_and_report_is_serializable(self):
        """实机回归：未选周本时 _build_skips 的 evidence_level 曾传入字符串，保存报告时崩溃。"""
        task, _ = load_task()
        task.config['自动重案回顾'] = True
        task.build_modules()
        for skipped in task._build_skips:
            self.assertIsInstance(skipped.evidence_level, EvidenceLevel)
        report = DailyReport.create().finish('not_authorized')
        report.modules.extend(task._build_skips)
        with TemporaryDirectory() as folder:
            path = report.save(folder)
            saved = json.loads(Path(path).read_text(encoding='utf8'))
        self.assertEqual([item['evidence_level'] for item in saved['modules']],
                         [EvidenceLevel.PC_TEST.value])


@skipIf(tr is None, '需要 NumPy')
class WeeklyRunnerFlowTests(_FakeGameCase):
    def _run(self, **config):
        self.task.config.update(config)
        with acquire_window_lease() as lease:
            return self.module.run(self.task, lease, self.gateway)

    def _clicks(self):
        return [call[1] for call in self.native.calls
                if call[0] == 'click' and call[1] != 'weekly_training_tab']

    def test_exhausted_ledger_skips_without_frames_or_input(self):
        self.task.executor.next_frame = Mock()
        self.ledger.record_exhausted(self.game.title, '最高已解锁',
                                     wr.WeeklyView(self.game.title, 0, 3),
                                     now=datetime.now().astimezone())
        result = self._run()
        self.assertIs(result.status, ModuleStatus.SKIPPED_COOLDOWN)
        self.assertIs(result.returned_home, True)
        self.assertEqual((result.actions, result.verified_actions), (0, 0))
        self.assertIn('账本', result.note)
        self.task.executor.interaction.foreground_input.assert_not_called()
        self.assertEqual(self.native.calls, [])
        self.assertFalse(self.task.executor.next_frame.called)

    def test_ledger_problem_fails_closed_before_input(self):
        with open(self.ledger.path, 'w', encoding='utf-8') as handle:
            handle.write('{"exhausted": []}')
        result = self._run()
        self.assertIs(result.status, ModuleStatus.FAILED)
        self.assertIs(result.returned_home, True)
        self.assertIn('账本', result.note)
        self.task.executor.interaction.foreground_input.assert_not_called()
        self.assertEqual(self.native.calls, [])

    def test_unsupported_stage_and_assemble_stop_before_input(self):
        result = self._run(重案回顾阶段='七阶')
        self.assertIs(result.status, ModuleStatus.NOT_IMPLEMENTED)
        self.assertIs(result.returned_home, True)
        self.assertIn('最高已解锁', result.note)
        result = self._run(重案回顾阶段='最高已解锁', **{runner.ASSEMBLE_KEY: True})
        self.assertIs(result.status, ModuleStatus.NOT_IMPLEMENTED)
        self.assertIs(result.returned_home, True)
        self.assertIn('一键装配', result.note)
        self.task.executor.interaction.foreground_input.assert_not_called()
        self.assertEqual(self.native.calls, [])

    def test_stage_selection_clicks_row_then_rechecks_heading_before_enter(self):
        outcome = '战斗画面消失，已停止。共操作 3 次'
        with patch.object(runner.combat, 'run_combat', Mock(return_value=outcome)):
            result = self._run(重案回顾副本=wr.DUNGEONS[1], 重案回顾阶段='一阶')
        self.assertEqual(self.game.stage, '一阶')
        self.assertIs(result.status, ModuleStatus.UNCONFIRMED)
        self.assertEqual(self._clicks(), ['weekly_category', 'weekly_card', 'weekly_stage',
                                          'weekly_enter', 'weekly_start_battle'])
        stage_call = next(call for call in self.native.calls
                          if call[0] == 'click' and call[1] == 'weekly_stage')
        self.assertEqual(stage_call[2], runner.STAGE_POINTS['一阶'])

    def test_invalid_dungeon_is_rejected_before_input(self):
        result = self._run(重案回顾副本='不存在的副本')
        self.assertIs(result.status, ModuleStatus.NOT_AUTHORIZED)
        self.assertIs(result.returned_home, True)
        self.assertEqual(self.native.calls, [])

    def test_zero_remaining_records_and_returns_world(self):
        self.game.remaining = 0
        result = self._run(重案回顾副本=wr.DUNGEONS[1], 重案回顾阶段='最高已解锁')
        self.assertIs(result.status, ModuleStatus.SKIPPED_COOLDOWN)
        self.assertIs(result.returned_home, True)
        self.assertEqual((result.actions, result.verified_actions), (0, 0))
        self.assertIn('0/3', result.note)
        self.assertEqual(self.game.state, 'world')
        self.assertEqual(self._clicks(), ['weekly_category', 'weekly_card'])
        self.assertEqual([c[0] for c in self.native.calls][-3:], ['esc', 'esc', 'esc'])
        now = datetime.now().astimezone()
        self.assertTrue(self.ledger.exhausted(wr.DUNGEONS[1], '最高已解锁', now=now))
        self.assertFalse(self.ledger.exhausted(wr.DUNGEONS[1], '三阶', now=now))
        self.assertFalse(self.ledger.exhausted(wr.DUNGEONS[0], '最高已解锁', now=now))
        # 第二轮直接由账本跳过，不再取帧/输入
        calls_before = list(self.native.calls)
        again = self._run()
        self.assertIs(again.status, ModuleStatus.SKIPPED_COOLDOWN)
        self.assertEqual(self.native.calls, calls_before)

    def test_positive_remaining_enters_formation_and_battle_then_unconfirmed(self):
        outcome = '战斗画面消失，已停止。共操作 3 次'
        combat = Mock(return_value=outcome)
        with patch.object(runner.combat, 'run_combat', combat):
            result = self._run(重案回顾副本=wr.DUNGEONS[1], 重案回顾阶段='最高已解锁')
        self.assertIs(result.status, ModuleStatus.UNCONFIRMED)
        self.assertIs(result.returned_home, False)
        self.assertFalse(result.returned_menu)
        self.assertEqual((result.actions, result.verified_actions), (1, 0))
        self.assertIn(outcome, result.note)
        self.assertIn('未再发送输入', result.note)
        self.assertEqual(self.game.state, 'battle')
        self.assertEqual(self._clicks(), ['weekly_category', 'weekly_card', 'weekly_enter',
                                          'weekly_start_battle'])
        start = [c for c in self.native.calls if c[0] == 'click' and c[1] == 'weekly_start_battle']
        self.assertEqual(start[0][2], runner.START_POINT)
        self.assertEqual(self.native.calls[-1][1], 'weekly_start_battle')
        combat.assert_called_once()
        args, kwargs = combat.call_args
        self.assertIs(args[0], self.task)
        self.assertIs(args[1], self.native)
        self.assertIs(args[3], self.gateway.journal)
        self.assertIs(kwargs['training'], True)
        self.assertFalse(self.ledger.exhausted(wr.DUNGEONS[1], '最高已解锁'))

    def test_combat_exception_after_start_is_uncertain_not_retried(self):
        combat = Mock(side_effect=RuntimeError('模擬异常'))
        with patch.object(runner.combat, 'run_combat', combat):
            result = self._run()
        self.assertIs(result.status, ModuleStatus.UNCERTAIN)
        self.assertIs(result.returned_home, False)
        self.assertEqual(result.actions, 1)
        self.assertIn('模擬异常', result.note)
        self.assertEqual(self.game.state, 'battle')

    def test_wrong_detail_title_stops_before_enter(self):
        self.game.title = wr.DUNGEONS[0]
        result = self._run(重案回顾副本=wr.DUNGEONS[1])
        self.assertIs(result.status, ModuleStatus.FAILED)
        self.assertIs(result.returned_home, False)
        self.assertIn('不符', result.note)
        self.assertEqual(self._clicks(), ['weekly_category', 'weekly_card'])
        self.assertEqual(self.game.state, 'detail')

    def test_missing_todo_after_f2_times_out_without_further_input(self):
        self.game.f2_works = False
        result = self._run()
        self.assertIs(result.status, ModuleStatus.FAILED)
        self.assertIs(result.returned_home, False)
        self.assertIn('F2', result.note)
        self.assertEqual(self.native.calls, [('key', 'f2'),
                                              ('click', 'weekly_training_tab',
                                               runner.TODO_TAB_POINT)])
        self.assertEqual(self.game.state, 'world')

    def test_menu_start_escapes_to_world_then_runs(self):
        self.game.state = 'menu'
        self.game.remaining = 0
        result = self._run()
        self.assertIs(result.status, ModuleStatus.SKIPPED_COOLDOWN)
        self.assertIs(result.returned_home, True)
        self.assertEqual(self.native.calls[0], ('esc',))
        self.assertEqual(self.native.calls[-3:], [('esc',), ('esc',), ('esc',)])
        self.assertEqual(self.game.state, 'world')

    def test_unconfirmed_simple_mode_skips_without_weekly_input(self):
        self.task._daily_simple_confirmed = False
        with patch.object(runner.battle_mode, 'available', return_value=False):
            result = self._run()
        self.assertIs(result.status, ModuleStatus.SKIPPED_NO_WORK)
        self.assertIs(result.returned_home, True)
        self.assertEqual(self.native.calls, [])
        self.assertEqual(self.game.state, 'world')


@skipIf(tr is None, '需要 NumPy')
class WeeklyOrchestratorTests(_FakeGameCase):
    def _follower(self):
        return SimpleNamespace(module_id='training', title='历练', order=35, supports_menu=True,
                               evidence_level=EvidenceLevel.PC_TEST,
                               run=Mock(return_value=ModuleResult('training', ModuleStatus.COMPLETED,
                                                                  returned_home=True)))

    def test_unconfirmed_battle_hard_stops_followers_and_skips_recovery(self):
        follower = self._follower()
        combat = Mock(return_value='战斗画面消失，已停止。共操作 2 次')
        with patch.object(runner.combat, 'run_combat', combat):
            report = DailyOrchestrator(self.task, [self.module, follower], self.gateway).run()
        follower.run.assert_not_called()
        self.task.recover_daily.assert_not_called()
        self.assertEqual([m.module_id for m in report.modules], ['weekly_review', 'training'])
        self.assertIs(report.modules[0].status, ModuleStatus.UNCONFIRMED)
        self.assertIs(report.modules[1].status, ModuleStatus.PENDING)
        self.assertNotEqual(report.overall_status, 'completed')
        self.assertTrue(any('停止后续' in note for note in report.notes))

    def test_halt_module_failed_with_home_still_stops_followers(self):
        def make(halt):
            failed = ModuleResult('weekly_review', ModuleStatus.FAILED, '重案回顾',
                                  EvidenceLevel.PC_TEST, returned_home=True)
            module = SimpleNamespace(module_id='weekly_review', title='重案回顾', order=34,
                                     config_key='重案回顾（每周）', supports_menu=True,
                                     evidence_level=EvidenceLevel.PC_TEST,
                                     run=Mock(return_value=failed))
            if halt:
                module.halt_on_failure = True
            return module

        for halt, expected_calls in ((True, 0), (False, 1)):
            follower = self._follower()
            self.task.recover_daily.reset_mock()
            report = DailyOrchestrator(self.task, [make(halt), follower], self.gateway).run()
            self.assertEqual(follower.run.call_count, expected_calls, halt)
            self.task.recover_daily.assert_not_called()
            self.assertIs(report.modules[1].status,
                          ModuleStatus.PENDING if halt else ModuleStatus.COMPLETED)

    def test_halt_module_unimplemented_precondition_stops_followers(self):
        blocked = ModuleResult('weekly_review', ModuleStatus.NOT_IMPLEMENTED, '重案回顾',
                               EvidenceLevel.PC_TEST, returned_home=True)
        module = SimpleNamespace(module_id='weekly_review', title='重案回顾', order=34,
                                 config_key='重案回顾（每周）', supports_menu=True,
                                 evidence_level=EvidenceLevel.PC_TEST,
                                 halt_on_failure=True, run=Mock(return_value=blocked))
        follower = self._follower()
        report = DailyOrchestrator(self.task, [module, follower], self.gateway).run()
        follower.run.assert_not_called()
        self.task.recover_daily.assert_not_called()
        self.assertIs(report.modules[1].status, ModuleStatus.PENDING)


@skipIf(tr is None, '需要 NumPy')
class WeeklyClaimTests(_FakeGameCase):
    """战后领奖状态机：历练完成 → W 靠近 → F → 面板核对 → 确认 → 只观察面板消失。"""

    def setUp(self):
        super().setUp()
        self.gateway = ActionGateway(self.task, ActionJournal(f'{self.folder.name}/pending.json'))
        self.task.config['允许消耗精力领奖'] = True

    def _battle(self, victory=True, outcome='战斗画面消失，已停止。共操作 3 次'):
        def run_battle(*args, **kwargs):
            self.game.state = 'victory' if victory else 'battle'
            return outcome
        return Mock(side_effect=run_battle)

    def _run_claim(self, **fields):
        win = fields.pop('victory', True)
        outcome = fields.pop('outcome', '战斗画面消失，已停止。共操作 3 次')
        for name, value in fields.items():
            setattr(self.game, name, value)
        with patch.object(runner.combat, 'run_combat', self._battle(win, outcome)):
            with acquire_window_lease() as lease:
                return self.module.run(self.task, lease, self.gateway)

    def _activities(self, key):
        walk_keys = (('w',), ('w', 'shift')) if key == 'w' else ((key,),)
        return [c for c in self.native.calls if c[0] == 'activity' and c[1] in walk_keys]

    def _confirm_clicks(self):
        return [c for c in self.native.calls if c[0] == 'click' and c[1] == 'weekly_claim_confirm']

    def test_victory_walk_f_confirm_settles_success_and_returns_world(self):
        result = self._run_claim()
        self.assertIs(result.status, ModuleStatus.COMPLETED)
        self.assertIs(result.returned_home, True)
        self.assertFalse(result.returned_menu)
        self.assertEqual((result.actions, result.verified_actions), (1, 1))
        self.assertIn('已领取周本奖励并确认返回大世界', result.note)
        self.assertIn('历练成功', result.note)
        self.assertEqual(self.game.state, 'world')
        self.assertEqual(self.game.claim_clicks, 1)
        self.assertEqual(self.game.result_clicks, 1)
        self.assertEqual(self._confirm_clicks(),
                         [('click', 'weekly_claim_confirm', runner.CLAIM_POINT)])
        # 只按一次冲刺长键（W+Shift）；F 在 W+Shift 仍按住时全程连点。
        # 弹窗压暗后不是 OCR 通知停手：连续8拍纯轮廓见不到光才停，给足 F 次数。
        walks = self._activities('w')
        self.assertEqual(len(walks), 1)
        self.assertEqual(walks[0][2], runner.CLAIM_WALK_SECONDS)
        self.assertGreaterEqual(self.game.walked, self.game.prompt_at)
        self.assertLess(self.game.walked, self.game.prompt_at + 1.1)
        presses = self._activities('f')
        self.assertGreater(len(presses), 1)
        self.assertEqual(self.game.during_walk_f, len(presses))
        self.assertTrue(all(call[2] == .06 for call in presses))
        # 先点「领取奖励」→结算页「确认」→回到周本难度选择界面按一次 Esc。
        inputs = [c for c in self.native.calls if c[0] in ('click', 'key', 'esc', 'activity')]
        self.assertEqual(inputs[-3], ('click', 'weekly_claim_confirm', runner.CLAIM_POINT))
        self.assertEqual(inputs[-2], ('click', 'weekly_claim_result_confirm',
                                     runner.CLAIM_RESULT_CONFIRM_POINT))
        self.assertEqual(inputs[-1], ('esc',))
        self.assertEqual(self.game.state, 'world')
        # 只有成功页 + 回到大世界都有证据后才清 pending；未读到次数 0，因此不写周本账本。
        self.assertFalse(self.gateway.journal.has_pending())
        self.assertFalse(self.ledger.exhausted(wr.DUNGEONS[1], '最高已解锁'))

    def test_result_confirm_return_to_weekly_detail_requires_esc_to_settle(self):
        # 该用例的假页面专门模拟实机：确认结算页先回周本难度页，不是直接 world。
        result = self._run_claim()
        self.assertIs(result.status, ModuleStatus.COMPLETED)
        self.assertTrue(result.returned_home)
        self.assertEqual([c for c in self.native.calls if c == ('esc',)], [('esc',)])
        self.assertFalse(self.gateway.journal.has_pending())

    def test_claim_return_detail_esc_that_does_not_return_world_keeps_pending(self):
        result = self._run_claim(claim_return_esc_works=False)
        self.assertIs(result.status, ModuleStatus.UNCERTAIN)
        self.assertIs(result.returned_home, False)
        self.assertEqual(self.game.result_clicks, 1)
        self.assertEqual([c for c in self.native.calls if c == ('esc',)], [('esc',)])
        self.assertTrue(self.gateway.journal.has_pending())
        self.assertIn('未确认回到大世界', result.note)

    def test_claim_allow_off_stops_after_victory_without_walk_or_f(self):
        self.task.config['允许消耗精力领奖'] = False
        result = self._run_claim()
        self.assertIs(result.status, ModuleStatus.UNCONFIRMED)
        self.assertIs(result.returned_home, False)
        self.assertIn('允许消耗精力领奖', result.note)
        self.assertEqual(self.game.state, 'victory')
        self.assertEqual(self.game.walked, 0.0)
        self.assertFalse([c for c in self.native.calls if c[0] == 'activity'])
        self.assertEqual(self._confirm_clicks(), [])
        self.assertFalse(self.gateway.journal.has_pending())

    def test_claim_allow_missing_is_not_treated_as_allowed(self):
        self.task.config.pop('允许消耗精力领奖', None)
        result = self._run_claim()
        self.assertIs(result.status, ModuleStatus.UNCONFIRMED)
        self.assertIn('未开启', result.note)
        self.assertEqual(self.game.state, 'victory')
        self.assertFalse([c for c in self.native.calls if c[0] == 'activity'])
        self.assertEqual(self._confirm_clicks(), [])

    def test_unexpected_cost_stops_at_panel_without_confirm(self):
        result = self._run_claim(cost=30)
        self.assertIs(result.status, ModuleStatus.UNCONFIRMED)
        self.assertIs(result.returned_home, False)
        self.assertIn('30', result.note)
        self.assertIn('60', result.note)
        self.assertEqual(self.game.state, 'panel')
        self.assertEqual(self.game.claim_clicks, 0)
        self.assertEqual(self._confirm_clicks(), [])
        self.assertFalse(self.gateway.journal.has_pending())
        self.assertGreater(len(self._activities('f')), 1)
        self.assertEqual(self.native.calls[-1][:2], ('activity', ('f',)))

    def test_insufficient_energy_stops_without_confirm(self):
        result = self._run_claim(energy=59)
        self.assertIs(result.status, ModuleStatus.UNCONFIRMED)
        self.assertIn('不足以', result.note)
        self.assertEqual(self.game.state, 'panel')
        self.assertEqual(self.game.claim_clicks, 0)
        self.assertFalse(self.gateway.journal.has_pending())

    def test_unreadable_energy_stops_without_confirm(self):
        result = self._run_claim(energy=None)
        self.assertIs(result.status, ModuleStatus.UNCONFIRMED)
        self.assertIn('精力没读清', result.note)
        self.assertEqual(self.game.state, 'panel')
        self.assertEqual(self.game.claim_clicks, 0)
        self.assertFalse(self.gateway.journal.has_pending())

    def test_walk_without_prompt_still_fires_f_while_held_then_stops(self):
        sleeps = []
        self.task.sleep = lambda seconds: sleeps.append(seconds)
        result = self._run_claim(prompt_at=99.0)
        self.assertIs(result.status, ModuleStatus.UNCONFIRMED)
        self.assertIn('未确认领奖面板', result.note)
        self.assertEqual(self.game.state, 'victory')
        walks = self._activities('w')
        # 白光居中却始终没有提示：W+Shift 一次连续按满，F 在持键期间持续连点。
        self.assertEqual(len(walks), 1)
        self.assertEqual(walks[0][2], runner.CLAIM_WALK_SECONDS)
        self.assertGreater(len(self._activities('f')), 1)
        self.assertEqual(self.game.during_walk_f, len(self._activities('f')))
        # 用户实测五连击起始间隔109–141ms；纯按键热路径取100ms周期，更快且给容错次数。
        self.assertEqual(runner.CLAIM_F_TAP_PERIOD_SECONDS, .10)
        presses = self._activities('f')
        self.assertGreaterEqual(len(presses), 30)
        self.assertTrue(all(call[2] == .06 for call in presses))
        # OCR 只在长持全部结束后的复核里调用，不插入任何一次 F 点按之间。
        self.assertFalse([c for c in self.native.calls if c[0] == 'click'
                          and c[1].startswith('weekly_claim')][:-1])
        self.assertEqual(self.game.claim_clicks, 0)
        self.assertFalse(self.gateway.journal.has_pending())

    def test_no_glow_or_roof_stops_after_scan_without_walking_or_f(self):
        # 旧流程 24 步×500=12000 单位是一圈；18000 实机多转半圈，浪费且无益。
        self.assertEqual(runner.CLAIM_SCAN_UNITS, 12000)
        self.assertEqual(runner.CLAIM_ROOF_SCAN_UNITS, 12000)
        result = self._run_claim(glow=None, roof=None)
        self.assertIs(result.status, ModuleStatus.UNCONFIRMED)
        self.assertIn('屋顶圆形缺口', result.note)
        self.assertEqual(self.game.state, 'victory')
        self.assertEqual(self.game.walked, 0.0)
        self.assertEqual(self._activities('w'), [])
        self.assertEqual(self._activities('f'), [])
        scans = [c for c in self.native.calls if c[0] == 'continuous_scan']
        self.assertEqual(scans, [('continuous_scan', runner.CLAIM_SCAN_UNITS),
                                 ('continuous_scan', runner.CLAIM_ROOF_SCAN_UNITS)])
        self.assertFalse([c for c in self.native.calls if c[0] == 'smooth_turn'])
        self.assertIn(('look_up',), self.native.calls)

    def test_scan_turns_to_reveal_glow_then_aligns_and_approaches(self):
        result = self._run_claim(glow=None, roof=None, turn_reveals=True)
        self.assertIs(result.status, ModuleStatus.COMPLETED)
        scans = [c for c in self.native.calls if c[0] == 'continuous_scan']
        self.assertEqual(scans, [('continuous_scan', runner.CLAIM_SCAN_UNITS)])
        self.assertFalse([c for c in self.native.calls if c[0] == 'smooth_turn'])
        self.assertNotIn(('look_up',), self.native.calls)
        self.assertTrue(self._activities('w'))
        self.assertEqual(self.game.claim_clicks, 1)
        self.assertEqual(self.game.result_clicks, 1)
        self.assertFalse(self.gateway.journal.has_pending())

    def test_smooth_aim_follows_pixel_error_and_does_not_use_stepwise_turns(self):
        def moving_glow(_frame):
            # 实机约 0.7px / 鼠标单位；正单位向右转，光点向左移。
            total = sum(c[1] for c in self.native.calls if c[0] == 'smooth_turn')
            return (1200 - total * .7, 300)

        with patch.object(runner, '_glow_point', side_effect=moving_glow):
            result = self._run_claim(glow=None, roof=None)
        self.assertIs(result.status, ModuleStatus.COMPLETED)
        self.assertEqual(self.game.claim_clicks, 1)
        self.assertEqual(self.game.result_clicks, 1)
        smooth = [c[1] for c in self.native.calls if c[0] == 'smooth_turn']
        self.assertEqual(smooth, [360])
        self.assertFalse([c for c in self.native.calls if c[0] == 'turn'])

    def test_occluded_glow_recovers_with_two_left_smooth_turns_before_any_rescan(self):
        calls = [0]

        def occluded_glow(_frame):
            calls[0] += 1
            if calls[0] == 1:
                return (520, 400)  # 第一次找到，进入 aim 后被角色挡住
            lefts = [c[1] for c in self.native.calls if c[0] == 'smooth_turn' and c[1] < 0]
            return (960, 300) if len(lefts) >= 2 else None

        with patch.object(runner, '_glow_point', side_effect=occluded_glow):
            result = self._run_claim(glow=(520, 400), roof=None)
        self.assertIs(result.status, ModuleStatus.COMPLETED)
        self.assertEqual(self.game.claim_clicks, 1)
        self.assertEqual(self.game.result_clicks, 1)
        smooth = [c[1] for c in self.native.calls if c[0] == 'smooth_turn']
        self.assertEqual(smooth, [-runner.CLAIM_OCCLUSION_STEP_UNITS,
                                  -runner.CLAIM_OCCLUSION_STEP_UNITS])
        self.assertFalse([c for c in self.native.calls if c[0] == 'turn'])

    def test_eternal_claim_uses_its_own_glow_detector_not_the_old_one(self):
        """新副本用实拍校准的∞光团；不能退回会误认白发/雪堆的旧检测。"""
        self.game.title = wr.DUNGEONS[0]
        self.task.config['重案回顾副本'] = wr.DUNGEONS[0]
        self.game.glow = (1200, 460)
        old = Mock(side_effect=AssertionError('old glow detector used for eternal'))

        def moving(_frame):
            turned = sum(c[1] for c in self.native.calls if c[0] == 'smooth_turn')
            return (1200 - turned * .7, 460)

        with patch.object(runner, '_eternal_glow_point',
                          side_effect=moving), \
                patch.object(runner, '_glow_point', old):
            result = self._run_claim()
        self.assertIs(result.status, ModuleStatus.COMPLETED)
        old.assert_not_called()
        # 与旧流程同一套平滑对中：240px×1.5=360单位，再真实W+Shift+F。
        self.assertEqual([c[1] for c in self.native.calls if c[0] == 'smooth_turn'], [360])
        self.assertTrue(self._activities('w'))
        self.assertTrue(self._activities('f'))
        self.assertEqual(self.game.claim_clicks, 1)

    def test_eternal_misses_one_circle_stops_without_look_up_walk_or_f(self):
        """小场景一圈仍看不见就停手；新副本不抬视角、不找屋顶、不前进不按F。"""
        self.game.title = wr.DUNGEONS[0]
        self.task.config['重案回顾副本'] = wr.DUNGEONS[0]
        roof = Mock(side_effect=AssertionError('roof lookup used for eternal'))
        with patch.object(runner, '_eternal_glow_point', return_value=None), \
                patch.object(runner, '_roof_point', roof):
            result = self._run_claim(glow=None, roof=None)
        self.assertIs(result.status, ModuleStatus.UNCONFIRMED)
        self.assertIn('《永恒与瞬息》', result.note)
        self.assertIn('旋转一圈', result.note)
        self.assertEqual([c for c in self.native.calls if c == ('continuous_scan',
                                                                runner.CLAIM_SCAN_UNITS)],
                         [('continuous_scan', runner.CLAIM_SCAN_UNITS)])
        self.assertFalse([c for c in self.native.calls if c[0] == 'look_up'])
        self.assertFalse(self._activities('w'))
        self.assertFalse(self._activities('f'))
        self.assertEqual(self.game.walked, 0.0)
        self.assertEqual(self.game.claim_clicks, 0)
        roof.assert_not_called()

    def test_eternal_glow_lost_inside_veil_never_interrupts_or_reaims(self):
        """已对中开冲后不再读光：即使贴到光幕里，也只保持一段 Shift+W 和固定节拍 F。"""
        self.game.title = wr.DUNGEONS[0]
        self.task.config['重案回顾副本'] = wr.DUNGEONS[0]

        def lost_near(_frame):
            return (960, 460) if self.game.walked < .5 else None

        with patch.object(runner, '_eternal_glow_point', side_effect=lost_near):
            result = self._run_claim(glow=None, roof=None, prompt_at=5.0)
        self.assertIs(result.status, ModuleStatus.COMPLETED)
        walks = self._activities('w')
        self.assertEqual(walks, [('activity', ('w', 'shift'), runner.CLAIM_WALK_SECONDS)])
        self.assertEqual(self.game.claim_clicks, 1)
        self.assertGreater(len(self._activities('f')), 10)
    def test_eternal_f_exhausted_notice_stops_at_once_without_steering_or_click(self):
        """实机回归：按 F 只打开次数耗尽提示；不能追旧白光、再按 F 或点确认。"""
        self.game.title = wr.DUNGEONS[0]
        self.task.config['重案回顾副本'] = wr.DUNGEONS[0]
        self.game.f_exhausts = True
        def moving(_frame):
            if self.game.state != 'victory':
                return None
            turned = sum(c[1] for c in self.native.calls if c[0] == 'smooth_turn')
            return (1600 - turned * .7, 460)

        with patch.object(runner, '_eternal_glow_point', side_effect=moving):
            result = self._run_claim(glow=None, roof=None, prompt=True, prompt_at=.3)
        self.assertIs(result.status, ModuleStatus.UNCONFIRMED)
        self.assertIn('可获取奖励次数已达上限', result.note)
        self.assertIn('不能证明领取成功', result.note)
        self.assertEqual(self.game.state, 'exhausted')
        self.assertEqual(self._activities('w')[0][2], runner.CLAIM_WALK_SECONDS)
        presses = self._activities('f')
        # 非OCR暗屏：F按下后第一帧压暗就松键，不再转视角或继续连点。
        self.assertEqual(len(presses), 1)
        self.assertEqual(self.game.during_walk_f, len(presses))
        # 暗屏立即松W+Shift停手；最后一拍F之后不得再发任何输入或点击。
        last_f = max(index for index, call in enumerate(self.native.calls)
                     if call == presses[-1])
        self.assertEqual(self.native.calls[last_f + 1:], [])
        self.assertFalse([c for c in self.native.calls if c[0] == 'click'
                          and c[1].startswith('weekly_claim')])
        self.assertEqual(self.game.claim_clicks, 0)
        self.assertEqual(self.game.result_clicks, 0)
        self.assertFalse(self.gateway.journal.has_pending())

    def test_eternal_f_exhausted_stops_even_if_stale_glow_bearing_triggers_release(self):
        """实机回归：第二段F已开耗尽提示，但按键后的旧帧仍报偏轴；松键后必须先识破提示，绝不追光。"""
        self.game.title = wr.DUNGEONS[0]
        self.task.config['重案回顾副本'] = wr.DUNGEONS[0]
        self.game.f_exhausts = True

        def stale_after_f(_frame):
            # F 已打开耗尽提示，但这一拍按键后的画面仍是提示淡入前的偏轴白光。
            if self.game.state == 'exhausted':
                return (430, 450)
            return (960, 450)

        with patch.object(runner, '_eternal_glow_point', side_effect=stale_after_f):
            result = self._run_claim(glow=None, roof=None, prompt=True, prompt_at=.3)
        self.assertIs(result.status, ModuleStatus.UNCONFIRMED)
        self.assertIn('可获取奖励次数已达上限', result.note)
        self.assertEqual(self.game.state, 'exhausted')
        self.assertEqual(len(self._activities('f')), 1)
        self.assertFalse([c for c in self.native.calls if c[0] in ('smooth_turn', 'training_turn')])
        self.assertEqual(self.game.claim_clicks, 0)
        self.assertEqual(self.game.result_clicks, 0)

    def test_roof_opening_fallback_aligns_and_approaches_when_glow_is_not_visible(self):
        result = self._run_claim(glow=None, roof=(960, 200), prompt_at=2.0)
        self.assertIs(result.status, ModuleStatus.COMPLETED)
        self.assertIn('已领取周本奖励', result.note)
        walks = self._activities('w')
        self.assertTrue(walks)
        self.assertGreaterEqual(self.game.walked, 2.0)
        # 固定约100ms节拍贯穿整段进入范围；F出现后按暗屏立即收手。
        self.assertGreater(len(self._activities('f')), 10)
        self.assertEqual(self.game.claim_clicks, 1)
        self.assertEqual(self.game.result_clicks, 1)
        self.assertFalse(self.gateway.journal.has_pending())

    def test_auto_look_up_reveals_roof_then_approaches_and_claims(self):
        result = self._run_claim(glow=None, roof=None, look_reveals='roof')
        self.assertIs(result.status, ModuleStatus.COMPLETED)
        self.assertIn(('look_up',), self.native.calls)
        self.assertIn('已领取周本奖励', result.note)
        self.assertTrue(self._activities('w'))
        self.assertEqual(self.game.claim_clicks, 1)
        self.assertEqual(self.game.result_clicks, 1)
        self.assertFalse(self.gateway.journal.has_pending())

    def test_look_up_then_rotates_until_roof_enters_view(self):
        result = self._run_claim(glow=None, roof=None, raised_scan_reveals='roof')
        self.assertIs(result.status, ModuleStatus.COMPLETED)
        scans = [c for c in self.native.calls if c[0] == 'continuous_scan']
        self.assertEqual(scans, [('continuous_scan', runner.CLAIM_SCAN_UNITS),
                                 ('continuous_scan', runner.CLAIM_ROOF_SCAN_UNITS)])
        self.assertIn(('look_up',), self.native.calls)
        self.assertTrue(self._activities('w'))
        self.assertEqual(self.game.claim_clicks, 1)
        self.assertFalse(self.gateway.journal.has_pending())

    def test_look_up_then_rotates_and_stops_on_glow_before_roof(self):
        result = self._run_claim(glow=None, roof=None, raised_scan_reveals='glow')
        self.assertIs(result.status, ModuleStatus.COMPLETED)
        scans = [c for c in self.native.calls if c[0] == 'continuous_scan']
        self.assertEqual(scans, [('continuous_scan', runner.CLAIM_SCAN_UNITS),
                                 ('continuous_scan', runner.CLAIM_ROOF_SCAN_UNITS)])
        self.assertIn(('look_up',), self.native.calls)
        self.assertTrue(self._activities('w'))
        self.assertEqual(self.game.claim_clicks, 1)
        self.assertFalse(self.gateway.journal.has_pending())

    def test_roof_walk_switches_to_live_glow_and_reaims_before_continuing(self):
        """屋顶只作起步方向；走近后看见偏轴白光，必须停步对白光再继续。"""
        state = {'centered': False}
        original_turn = self.native.weekly_scan_turn

        def bearing(_frame):
            if self.game.state != 'victory' or self.game.walked < .8:
                return None
            return (960, 300) if state['centered'] else (1400, 300)

        def turn(guard, units=600):
            state['centered'] = True
            return original_turn(guard, units=units)

        with patch.object(runner, '_current_glow', side_effect=bearing), \
                patch.object(self.native, 'weekly_scan_turn', side_effect=turn):
            result = self._run_claim(glow=None, roof=(960, 200), prompt_at=2.2)
        self.assertIs(result.status, ModuleStatus.COMPLETED)
        # 先按光点实际 x=1400 平滑转向，再继续冲刺；不是一路沿屋顶盲走。
        self.assertTrue([c for c in self.native.calls if c[0] == 'smooth_turn'])
        walks = self._activities('w')
        self.assertGreaterEqual(len(walks), 2)
        self.assertEqual(self.game.claim_clicks, 1)
        self.assertEqual(self.game.result_clicks, 1)
        self.assertFalse(self.gateway.journal.has_pending())

    def test_recovery_prefers_glow_when_glow_and_roof_are_both_visible(self):
        """同一帧既有白光又有屋顶时，白光优先；只有屋顶时才用屋顶起步。"""
        frame = SimpleNamespace()
        self.game.glow, self.game.roof = (812, 420), (960, 180)
        self.assertEqual(runner._recovery_target(frame), ('glow', (812, 420)))
        self.game.glow = None
        self.assertEqual(runner._recovery_target(frame), ('roof', (960, 180)))
    def test_roof_walk_keeps_one_uninterrupted_hold_until_modal_darkens(self):
        """整个接近过程只发一段 Shift+W+F；F 打开弹窗压暗屏幕后立刻松开。"""
        result = self._run_claim(glow=None, roof=(960, 200), prompt_at=5.7)
        self.assertIs(result.status, ModuleStatus.COMPLETED)
        walks = self._activities('w')
        self.assertEqual(walks, [('activity', ('w', 'shift'), runner.CLAIM_WALK_SECONDS)])
        self.assertGreaterEqual(self.game.walked, 5.7)
        self.assertLess(self.game.walked, runner.CLAIM_WALK_SECONDS)
        self.assertFalse([c for c in self.native.calls if c[0] == 'smooth_turn'])
        self.assertEqual(self.game.claim_clicks, 1)
        self.assertEqual(self.game.result_clicks, 1)
        self.assertFalse(self.gateway.journal.has_pending())
    def test_transient_frame_error_during_hold_is_surfaced_after_the_short_hold(self):
        """持键连点期间的偶发采样错误不导致盲点确认；结束仍停在未确认。"""
        original = self.task.executor.next_frame
        failed = [False]

        def flaky_next_frame():
            if self.game.state == 'victory' and self.game.walked > 0 and not failed[0]:
                failed[0] = True
                raise RuntimeError('重复画面对象，停止读取。')
            return original()

        self.task.executor.next_frame = flaky_next_frame
        result = self._run_claim(prompt_at=99.0)
        self.assertIs(result.status, ModuleStatus.UNCONFIRMED)
        self.assertIs(result.returned_home, False)
        self.assertEqual(result.actions, 1)
        self.assertIn('未确认领奖面板', result.note)
        self.assertEqual(self.game.claim_clicks, 0)
        self.assertTrue(self._activities('f'))
        self.assertGreater(self.game.walked, 0)
        self.assertLessEqual(self.game.walked, runner.CLAIM_WALK_SECONDS)
        self.assertFalse(self.gateway.journal.has_pending())

    def test_missing_panel_after_f_is_unconfirmed_without_confirm_click(self):
        result = self._run_claim(f_works=False)
        self.assertIs(result.status, ModuleStatus.UNCONFIRMED)
        self.assertIn('未确认领奖面板', result.note)
        self.assertEqual(self.game.state, 'victory')
        self.assertGreater(len(self._activities('f')), 1)
        self.assertEqual(self.game.during_walk_f, len(self._activities('f')))
        self.assertEqual(self.game.claim_clicks, 0)
        self.assertEqual(self._confirm_clicks(), [])
        self.assertFalse(self.gateway.journal.has_pending())

    def test_confirm_without_panel_closing_stays_pending_and_is_not_retried(self):
        result = self._run_claim(claim_closes=False)
        self.assertIs(result.status, ModuleStatus.UNCERTAIN)
        self.assertIs(result.returned_home, False)
        self.assertEqual(self.game.claim_clicks, 1)
        self.assertEqual(self.game.state, 'panel')
        self.assertIn('仍未消失', result.note)
        self.assertTrue(self.gateway.journal.has_pending())
        self.assertIn('仍未消失', self.gateway.journal._read()['uncertain'])
        self.assertEqual(len(self._confirm_clicks()), 1)
        self.assertEqual(self.native.calls[-1][:2], ('click', 'weekly_claim_confirm'))

    def test_missing_reward_result_page_keeps_pending_and_stops_followers(self):
        self.game.result_visible = False
        follower = SimpleNamespace(
            module_id='training', title='历练', order=35, supports_menu=True,
            evidence_level=EvidenceLevel.PC_TEST,
            run=Mock(return_value=ModuleResult('training', ModuleStatus.COMPLETED,
                                               returned_home=True)))
        with patch.object(runner.combat, 'run_combat', self._battle()):
            report = DailyOrchestrator(self.task, [self.module, follower], self.gateway).run()
        follower.run.assert_not_called()
        self.task.recover_daily.assert_not_called()
        self.assertEqual([m.module_id for m in report.modules], ['weekly_review', 'training'])
        self.assertIs(report.modules[0].status, ModuleStatus.UNCERTAIN)
        self.assertIs(report.modules[1].status, ModuleStatus.PENDING)
        self.assertTrue(report.pending)
        self.assertNotEqual(report.overall_status, 'completed')

    def test_confirmed_claim_completion_allows_followers_to_run(self):
        follower = SimpleNamespace(
            module_id='training', title='历练', order=35, supports_menu=True,
            evidence_level=EvidenceLevel.PC_TEST,
            run=Mock(return_value=ModuleResult('training', ModuleStatus.COMPLETED,
                                               returned_home=True)))
        with patch.object(runner.combat, 'run_combat', self._battle()):
            report = DailyOrchestrator(self.task, [self.module, follower], self.gateway).run()
        follower.run.assert_called_once()
        self.task.recover_daily.assert_not_called()
        self.assertEqual([m.module_id for m in report.modules], ['weekly_review', 'training'])
        self.assertIs(report.modules[0].status, ModuleStatus.COMPLETED)
        self.assertIs(report.modules[1].status, ModuleStatus.COMPLETED)
        self.assertFalse(report.pending)
        self.assertEqual(report.overall_status, 'completed')

    def test_missing_result_page_keeps_pending_without_clicking_or_followers(self):
        result = self._run_claim(result_visible=False)
        self.assertIs(result.status, ModuleStatus.UNCERTAIN)
        self.assertIs(result.returned_home, False)
        self.assertEqual(self.game.claim_clicks, 1)
        self.assertEqual(self.game.result_clicks, 0)
        self.assertTrue(self.gateway.journal.has_pending())
        self.assertIn('未确认领奖成功结算页', result.note)
        self.assertEqual(self.native.calls[-1][:2], ('click', 'weekly_claim_confirm'))

    def test_result_confirm_that_does_not_return_world_keeps_pending(self):
        result = self._run_claim(result_confirms=False)
        self.assertIs(result.status, ModuleStatus.UNCERTAIN)
        self.assertIs(result.returned_home, False)
        self.assertEqual(self.game.claim_clicks, 1)
        self.assertEqual(self.game.result_clicks, 1)
        self.assertTrue(self.gateway.journal.has_pending())
        self.assertIn('未确认回到大世界', result.note)
        self.assertEqual(self.native.calls[-1], ('click', 'weekly_claim_result_confirm',
                                                runner.CLAIM_RESULT_CONFIRM_POINT))


@skipIf(tr is None, '需要 NumPy')
class WeeklySharedBudgetTests(_FakeGameCase):
    """重案回顾领奖接入 #435 共享精力预算：额度、待核锁与核验扣费。"""

    def setUp(self):
        super().setUp()
        self.journal = ActionJournal(f'{self.folder.name}/pending.json')
        self.gateway = ActionGateway(self.task, self.journal)
        self.task.config['允许消耗精力领奖'] = True
        self._set_budget(120)

    def _set_budget(self, limit, reserve=0):
        self.task.config.update({reward_budget.ENABLED: True, reward_budget.ENERGY_LIMIT: limit,
                                 reward_budget.ENERGY_RESERVE: reserve})
        self.task.shared_budget = reward_budget.SharedBudget.start(self.task.config)
        self.shared = self.task.shared_budget.energy

    def _battle(self):
        def run_battle(*args, **kwargs):
            self.game.state = 'victory'
            return '战斗画面消失，已停止。共操作 3 次'
        return Mock(side_effect=run_battle)

    def _reset_encounter(self):
        self.game.glow = (960, 300)
        self.game.prompt = False
        self.game.walked = 0.0
        self.game.during_walk_f = 0
        self.game.walking = False

    def _run_claim(self):
        with patch.object(runner.combat, 'run_combat', self._battle()):
            with acquire_window_lease() as lease:
                return self.module.run(self.task, lease, self.gateway)

    def test_quota_insufficient_stops_before_click_and_leaves_no_pending(self):
        self._set_budget(30, 0)
        result = self._run_claim()
        self.assertIs(result.status, ModuleStatus.UNCONFIRMED)
        self.assertIn('共享精力预算不允许本次领奖', result.note)
        self.assertIn('共享额度剩余 30，不足 60', result.note)
        self.assertEqual(self.game.claim_clicks, 0)
        self.assertEqual(self.game.state, 'panel')
        self.assertFalse(self.journal.has_pending())
        self.assertIsNone(self.shared.pending)
        self.assertEqual(self.shared.spent, 0)

    def test_partial_then_interruption_keeps_both_locks_for_following_training(self):
        self.game.energy = 240
        first = self._run_claim()
        self.assertIs(first.status, ModuleStatus.COMPLETED, first.note)
        self.assertEqual(self.shared.spent, 60)
        self.assertEqual(self.shared.remaining, 60)
        self.assertEqual(self.shared.balance, 180)
        self.assertIsNone(self.shared.pending)
        self.assertFalse(self.journal.has_pending())

        # 第二场已点击领取但面板不消失：不重试、不扫账，记录与共享预算同时保留待核。
        self._reset_encounter()
        self.game.claim_closes = False
        second = self._run_claim()
        self.assertIs(second.status, ModuleStatus.UNCERTAIN, second.note)
        self.assertEqual(self.game.claim_clicks, 2)
        self.assertEqual(self.shared.spent, 60)
        self.assertIsNotNone(self.shared.pending)
        self.assertTrue(self.journal.has_pending())
        self.assertEqual(record_kind(self.journal._read()), 'weekly_review')
        self.assertTrue(self.journal.for_module('weekly_review').has_pending())

        # 后续训练检查账本时看到周本待核，不能把剩余额度当可消费，也不能补药加场。
        self.task.shared_budget.check_records(self.journal)
        self.assertTrue(self.shared.journal_locked)
        self.assertEqual(self.shared.available(balance=240, authorized=60), 0)
        self.assertIn('上笔消费待核验', self.shared.blocked(60, balance=240, authorized=60))

    def test_exact_deduction_uses_confirm_and_regen_uses_charge_receipt(self):
        self.game.energy = 106
        exact = self._run_claim()
        self.assertIs(exact.status, ModuleStatus.COMPLETED, exact.note)
        self.assertEqual(self.shared.balance, 46)
        self.assertEqual(self.shared.spent, 60)

        self.game.state = 'world'
        self.game.energy = 100
        self.game.claim_closes = True
        self._reset_encounter()
        # 面板读 100，结算后自然恢复 1 点应读 41：按固定费用到账回执，不保留估算余额。
        original_read = self._read

        def regen_read(task, frame, region):
            if frame.state == 'world' and tuple(region) == runner.WORLD_ENERGY_REGION:
                return [SimpleNamespace(text='41/240', x=.90, y=.055)] if self.game.claim_clicks >= 2 else original_read(task, frame, region)
            return original_read(task, frame, region)
        with patch.object(runner, '_read', side_effect=regen_read):
            second = self._run_claim()
        self.assertIs(second.status, ModuleStatus.COMPLETED, second.note)
        self.assertEqual(self.shared.spent, 120)
        self.assertIsNone(self.shared.balance)
        self.assertIsNone(self.shared.pending)
        self.assertFalse(self.journal.has_pending())



    def _run_with_world_energy_after_claim(self, observed):
        """领奖后从大世界右上角读到的精力；None 表示这一帧读不到。"""
        original_read = self._read

        def fake_read(task, frame, region):
            if (frame.state == 'world' and tuple(region) == runner.WORLD_ENERGY_REGION
                    and self.game.claim_clicks >= 1):
                if observed is None:
                    return []
                return [SimpleNamespace(text=f'{observed}/240', x=.90, y=.055)]
            return original_read(task, frame, region)

        with patch.object(runner, '_read', side_effect=fake_read):
            return self._run_claim()

    def test_unreadable_panel_energy_writes_no_pending_and_never_clicks(self):
        self.game.energy = None
        result = self._run_claim()
        self.assertIs(result.status, ModuleStatus.UNCONFIRMED)
        self.assertIn('精力没读清', result.note)
        self.assertEqual(self.game.claim_clicks, 0)
        self.assertFalse(self.journal.has_pending())
        self.assertIsNone(self.shared.pending)
        self.assertEqual(self.shared.spent, 0)
        self.assertIsNone(self.shared.balance)

    def test_unreadable_panel_cost_writes_no_pending_and_never_clicks(self):
        self.game.cost = None
        result = self._run_claim()
        self.assertIs(result.status, ModuleStatus.UNCONFIRMED)
        self.assertIn('精力消耗读数为 None', result.note)
        self.assertEqual(self.game.claim_clicks, 0)
        self.assertFalse(self.journal.has_pending())
        self.assertIsNone(self.shared.pending)
        self.assertEqual(self.shared.spent, 0)
        self.assertIsNone(self.shared.balance)

    def test_unreadable_world_energy_after_claim_keeps_pending_without_retry(self):
        self.game.energy = 240
        result = self._run_with_world_energy_after_claim(None)
        self.assertIs(result.status, ModuleStatus.UNCERTAIN, result.note)
        self.assertIn('未读到符合本次消耗', result.note)
        self.assertEqual(self.game.claim_clicks, 1)
        self.assertTrue(self.journal.has_pending())
        self.assertEqual(record_kind(self.journal._read()), 'weekly_review')
        self.assertIsNotNone(self.shared.pending)
        self.assertEqual(self.shared.spent, 0)
        self.assertIsNone(self.shared.balance)

    def test_world_energy_delta_zero_one_two_are_accepted_and_out_of_range_kept_uncertain(self):
        for index, (delta, accepted) in enumerate(((0, True), (1, True), (2, True),
                                                    (-1, False), (3, False), (10, False))):
            with self.subTest(delta=delta):
                self.game.state = 'world'
                self.game.energy = 106
                self.game.claim_clicks = 0
                self.game.glow = (960, 300)
                self.game.prompt = False
                self.game.walked = 0.0
                self.game.during_walk_f = 0
                self.game.walking = False
                self.journal = ActionJournal(f'{self.folder.name}/pending-delta-{index}.json')
                self.gateway = ActionGateway(self.task, self.journal)
                self._set_budget(120, 0)
                self.ledger = wr.WeeklyLedger(f'{self.folder.name}/weekly-delta-{index}.json')
                self.module = runner.WeeklyReviewModule(self.ledger)
                result = self._run_with_world_energy_after_claim(46 + delta)
                if accepted:
                    self.assertIs(result.status, ModuleStatus.COMPLETED, result.note)
                    self.assertEqual(self.shared.spent, 60)
                    self.assertIsNone(self.shared.pending)
                    self.assertFalse(self.journal.has_pending())
                    if delta == 0:
                        self.assertEqual(self.shared.balance, 46)
                    else:
                        self.assertIsNone(self.shared.balance)
                else:
                    self.assertIs(result.status, ModuleStatus.UNCERTAIN, result.note)
                    self.assertIn('未读到符合本次消耗', result.note)
                    self.assertEqual(self.game.claim_clicks, 1)
                    self.assertTrue(self.journal.has_pending())
                    self.assertIsNotNone(self.shared.pending)
                    self.assertEqual(self.shared.spent, 0)
                    self.assertEqual(self.shared.remaining, 120)
                    self.assertIsNone(self.shared.balance)


class _RoofFragmentedSkyCase(TestCase):
    """抬头找屋顶缺口：同一块高亮冷色天空不能被灯带切碎后误判消失。"""

    def setUp(self):
        try:
            import cv2  # noqa: F401
            import numpy as np  # noqa: F401
        except ModuleNotFoundError:
            self.skipTest('需要 OpenCV 和 NumPy')

    def test_cold_sky_fragments_bridged_by_bright_band_form_one_roof(self):
        """04:46 实机：两块天空各自低于 20000，合并后是约 540px 宽的同一缺口。"""
        import numpy as np

        frame = np.zeros((1080, 1920, 3), np.uint8)
        cold_sky = (180, 120, 100)  # BGR：满足蓝>红、蓝>绿且 40<V<190
        frame[280:390, 800:950] = cold_sky
        frame[280:390, 958:1108] = cold_sky
        point = runner._roof_point(frame)
        self.assertIsNotNone(point)
        self.assertLessEqual(abs(point[0] - 954), 8)
        self.assertLessEqual(abs(point[1] - 334), 8)

    def test_upper_roof_opening_wins_over_larger_lower_cool_light_shaft(self):
        """屋顶在上方；下方更大块的冷色光柱不应当抢走屋顶的中心。"""
        import numpy as np

        frame = np.zeros((1080, 1920, 3), np.uint8)
        cold_sky = (180, 120, 100)
        frame[5:120, 760:1160] = cold_sky    # 顶部缺口：46,000 px
        frame[300:560, 700:1250] = cold_sky  # 下方光柱：140,000 px
        point = runner._roof_point(frame)
        self.assertIsNotNone(point)
        self.assertLessEqual(abs(point[0] - 960), 8)
        self.assertLessEqual(abs(point[1] - 60), 8)

    def test_empty_ceiling_still_has_no_roof_candidate(self):
        import numpy as np

        self.assertIsNone(runner._roof_point(np.zeros((1080, 1920, 3), np.uint8)))


class _RealFrameGlowCase(TestCase):
    """真实战后帧回归：20:48 实机转镜采集，全分辨率无损保存。

    真光球（8帧）必须命中；同一场景的地砖反光、倒影、人物白发高光（5帧）
    必须返回 None。旧实现把这些假亮斑误报为光球，且把左缘的球心裁偏。
    """

    # 整帧实机截图不入库；本地回归把目录设到 tasks/<任务>/local 或其它不入库位置。
    FIXTURES = Path(os.environ.get('OK_SP_WEEKLY_GLOW_DIR') or Path(__file__).with_name('fixtures') / 'weekly_glow')
    EXPECTED = {
        '00': None, '02': (1474, 383), '03': (1078, 396), '04': (833, 396),
        '06': (279, 384), '11': None, '12': None, '13': None, '14': None,
        '20': (1873, 360), '21': (1512, 381), '22': (1237, 382), '23': (989, 393),
    }

    def setUp(self):
        try:
            import cv2  # noqa: F401
        except ModuleNotFoundError:
            self.skipTest('需要 OpenCV')
        if not self.FIXTURES.is_dir():
            self.skipTest('需要本地实机战后帧（整帧截图不入库，可用 OK_SP_WEEKLY_GLOW_DIR 指定）')

    def _frame(self, name):
        import cv2
        frame = cv2.imread(str(self.FIXTURES / f'{name}.webp'), cv2.IMREAD_COLOR)
        self.assertIsNotNone(frame, f'缺少真实图像夹具 {name}')
        self.assertEqual(frame.shape, (1080, 1920, 3))
        return frame

    def test_real_orb_frames_are_found_and_floor_or_hair_false_positives_are_rejected(self):
        for name, expected in self.EXPECTED.items():
            with self.subTest(frame=name):
                got = runner._glow_point(self._frame(name))
                if expected is None:
                    self.assertIsNone(got)
                else:
                    self.assertIsNotNone(got)
                    self.assertLessEqual(abs(got[0] - expected[0]), 3)
                    self.assertLessEqual(abs(got[1] - expected[1]), 3)

    def test_real_glow_line_cannot_override_missing_orb_candidate(self):
        """白发帧的_raw竖线检测仍有输出；没有通过几何门槛的候选时必须早退None。"""
        import cv2
        frame = self._frame('14')
        self.assertIsNotNone(runner._glow_line(frame))
        self.assertIsNone(runner._glow_point(frame))

    def test_centroid_of_orb_core_is_enough_without_line_refinement(self):
        """光球在边缘或近处时不一定有可用的竖线；仅凭已验收的大连通域也要对准。"""
        centroids = {
            '02': (1474, 383), '03': (1077, 396), '04': (834, 400), '06': (279, 384),
            '20': (1873, 360), '21': (1512, 381), '22': (1217, 394), '23': (980, 396),
        }
        with patch.object(runner, '_glow_line', return_value=None):
            for name, expected in centroids.items():
                with self.subTest(frame=name):
                    got = runner._glow_point(self._frame(name))
                    self.assertIsNotNone(got)
                    self.assertLessEqual(abs(got[0] - expected[0]), 3)
                    self.assertLessEqual(abs(got[1] - expected[1]), 3)

    def test_centered_live_glow_line_is_not_discarded_while_realigning(self):
        """04:31 实机：大光团暂未过 _glow_point 门槛，但中央竖线已在 (982,418)。"""
        with patch.object(runner, '_glow_point', return_value=None), \
                patch.object(runner, '_glow_line', return_value=(982, 418)):
            self.assertEqual(runner._current_glow(object()), (982, 418))
        # 偏轴时仍可供前进中暂停并按光转向；没有线则绝不产生方向。
        with patch.object(runner, '_glow_point', return_value=None), \
                patch.object(runner, '_glow_line', return_value=(1250, 410)):
            self.assertEqual(runner._current_glow(object()), (1250, 410))
        with patch.object(runner, '_glow_point', return_value=None), \
                patch.object(runner, '_glow_line', return_value=None):
            self.assertIsNone(runner._current_glow(object()))

    def test_an_unrelated_line_outside_the_orb_box_is_ignored(self):
        """不能像旧版一样只要竖线函数有值就无条件采信（例如把白发当球心）。"""
        centroids = {
            '02': (1474, 383), '03': (1077, 396), '04': (834, 400), '06': (279, 384),
            '20': (1873, 360), '21': (1512, 381), '22': (1217, 394), '23': (980, 396),
        }
        with patch.object(runner, '_glow_line', return_value=(678, 376)):
            for name in self.EXPECTED:
                with self.subTest(frame=name):
                    got = runner._glow_point(self._frame(name))
                    expected = centroids.get(name)
                    if expected is None:
                        self.assertIsNone(got)
                    else:
                        self.assertIsNotNone(got)
                        self.assertLessEqual(abs(got[0] - expected[0]), 3)
                        self.assertLessEqual(abs(got[1] - expected[1]), 3)


class _ClippedEdgeGlowCase(TestCase):
    """21:11 实机帧：右缘被裁切的大光球不能被严格阈值的尺寸门槛漏掉。

    严格掩膜下这颗近在眼前的光球只有 78x35 的低饱和亮核；若漏掉会让领奖流程
    无故转走视角。颜色阈值放宽的兜底必须仍拒绝同一轮扫描里没有光球的帧。
    """

    FIXTURES = Path(os.environ.get('OK_SP_WEEKLY_GLOW_EDGE_DIR') or Path(__file__).with_name('fixtures') / 'weekly_glow_edge')

    def setUp(self):
        try:
            import cv2  # noqa: F401
        except ModuleNotFoundError:
            self.skipTest('需要 OpenCV')
        if not self.FIXTURES.is_dir():
            self.skipTest('需要本地实机战后帧（整帧截图不入库，可用 OK_SP_WEEKLY_GLOW_EDGE_DIR 指定）')

    def _frame(self, name):
        import cv2
        frame = cv2.imread(str(self.FIXTURES / f'{name}.jpg'), cv2.IMREAD_COLOR)
        self.assertIsNotNone(frame)
        self.assertEqual(frame.shape, (1080, 1920, 3))
        return frame

    def test_clipped_right_edge_orb_is_found(self):
        got = runner._glow_point(self._frame('24'))
        self.assertIsNotNone(got)
        self.assertLessEqual(abs(got[0] - 1883), 3)
        self.assertLessEqual(abs(got[1] - 259), 3)

    def test_edge_fallback_still_rejects_empty_scene(self):
        for name in ('00', '13', '20'):
            with self.subTest(frame=name):
                self.assertIsNone(runner._glow_point(self._frame(name)))


if __name__ == '__main__':
    import unittest
    unittest.main()
