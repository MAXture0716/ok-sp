"""战后回传的合成页面。使用真实导航、领取流程和临时提交记录。"""
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from src.daily_flow.failure import Kind, known_cause
from src.daily_flow.journal import ActionJournal
from src.daily_flow.modules import training_nav, training_run as tr
from src.daily_flow.modules.training_vision import Scene


class ReturnToRewardTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        root = Path(directory.name)
        self.journal = ActionJournal(root/'daily.json', root/'legacy.txt')
        self.task = SimpleNamespace(config={tr.ALLOW: True, tr.RATE: tr.SINGLE}, info_set=Mock(), sleep=Mock())
        self.receipt = tr.TrainingReceipt()
        self.actions = []
        self.listing = Scene('list', (872, 458), 120)
        self.travel = Scene('travel', (1624, 986))
        self.after = Scene('reward_adjacent', reward_marker=(815, 184))
        self.landing = Scene('reward_prompt')
        self.map_after = self.travel
        self.state = self.listing
        self.time = 0
        self.return_energy = 120
        self.payout_energy = 120
        self.reset_list = False

    def clock(self):
        self.time += .05
        return self.time

    def combat(self, *args, **kwargs):
        self.actions.append('battle')
        self.state = self.after
        return '模拟结束'

    def click(self, name, point, guard):
        guard()
        self.actions.append(name)
        returning = 'battle' in self.actions
        self.state = {
            'training_list': self.map_after if returning else self.travel,
            'training_travel': self.landing if returning else Scene('enter', (1675, 987), 120, 4),
            'training_enter': Scene('battle'),
            'esc': Scene('menu', (440, 300)),
            'roam_entry': Scene('roam', (640, 220)),
            'training_tab': Scene('prep', (440, 488), self.return_energy),
            'training_prep': Scene('scroll' if self.reset_list else 'list', self.listing.point, self.return_energy),
            'f': Scene('single', (1132, 762), self.payout_energy, alternate=(1314, 611)),
            'training_confirm': Scene('result', (708, 988)),
            'training_result': Scene('open_prompt'),
        }[name]

    def scroll(self, point, check):
        check()
        self.assertNotIn('scroll', self.actions, '同一轮驱动不允许二次下翻')
        self.actions.append('scroll')
        self.state = self.listing

    def turn(self, direction, check):
        check()
        self.assertEqual(self.state.page, 'reward_world')
        self.actions.append('原地寻奖')
        self.state = Scene('reward_prompt')
        return 'turned'

    def sample(self, reward=False, *, landing=False):
        if landing:
            self.assertNotIn('battle', self.actions, '战后回传不能按首次行装落地的 HUD 重新进场')
            self.assertEqual(self.actions[-1], 'training_travel')
        return self.state

    def sweep(self, direction, guard, observe, *, max_seconds):
        guard()
        self.actions.append('主动搜索')
        return observe()

    def play(self, *, target='凶手的执意', all_energy=False, reserve=0):
        native = SimpleNamespace(click_client=self.click, send_reward_point=self.click,
                                 training_scroll=self.scroll, training_turn=self.turn, training_aim_sweep=self.sweep,
                                 send_reward_esc=lambda check: self.click('esc', None, check),
                                 activity_keys=lambda keys, seconds, check: self.click(keys[0], None, check))
        with patch.object(tr, 'monotonic', self.clock), patch.object(training_nav, 'monotonic', self.clock), \
                patch.object(tr.combat, 'run_combat', self.combat):
            tr.run_rounds(tr.RunPolicy(30, 1, 60 if all_energy else 30, reserve), self.task, native,
                          Mock(spec=["assert_valid"]), self.journal,
                          self.sample, lambda: None, target=target, auto_rate=all_energy,
                          direct_only=True, receipt=self.receipt, prepare=training_nav.prepare)

    def test_checked_but_missing_star_returns_once(self):
        self.after = Scene('reward_adjacent', reward_marker=(815, 184), reward_star_checked=True)
        self.return_energy = self.payout_energy = 90
        self.play(all_energy=True, reserve=60)
        self.assertEqual(self.actions.count('主动搜索'), 1)
        self.assertLess(self.actions.index('主动搜索'), self.actions.index('esc'))
        self.assertEqual(self.actions.count('esc'), 1)
        self.assertEqual(self.actions.count('training_enter'), 1)
        self.assertEqual(self.actions.count('f'), 1)

    def test_uncertain_after_search_does_not_return(self):
        self.after = Scene('reward_world', reward_star_checked=True)
        def lost(*args, **kwargs):
            self.state = Scene('unknown')
        self.sweep = lost
        with self.assertRaisesRegex(RuntimeError, '搜索后画面未稳定'):
            self.play(all_energy=True, reserve=60)
        self.assertNotIn('esc', self.actions)
        self.assertNotIn('f', self.actions)

    def test_star_flash_cannot_start_a_sprint(self):
        self.after = Scene('reward_world', reward_star_checked=True)
        original = self.sample
        flashed = False

        def sample(reward=False, **kwargs):
            nonlocal flashed
            if reward and self.state is self.after and not flashed:
                flashed = True
                return tr.replace(self.after, reward_star=(960, 410))
            return original(reward, **kwargs)

        self.sample = sample
        self.return_energy = self.payout_energy = 90
        self.play(all_energy=True, reserve=60)
        self.assertTrue(flashed)
        self.assertEqual(self.actions.count('esc'), 1)
        self.assertEqual(self.actions.count('training_confirm'), 1)
        self.assertEqual(self.receipt.charged, 30)

    def test_return_once_then_claim_original_round(self):
        self.play()
        self.assertEqual(self.actions, [
            'training_list', 'training_travel', 'training_enter', 'battle',
            'esc', 'roam_entry', 'training_tab', 'training_prep', 'training_list', 'training_travel',
            'f', 'training_confirm', 'training_result'])
        self.assertTrue(self.receipt.verified)
        self.assertFalse(self.journal.has_pending())

    def test_gear_landing_hint_is_for_initial_teleport_only(self):
        read = self.sample
        self.sample = Mock(side_effect=read)
        self.play(target='督察的管制')
        self.assertTrue(any(c.kwargs.get('landing') for c in self.sample.call_args_list))
        self.assertEqual(self.actions.count('training_travel'), 2)
        self.assertEqual(self.actions.count('training_enter'), 1)
        self.assertEqual(self.actions.count('training_confirm'), 1)
        self.assertTrue(self.receipt.verified)

    def test_return_before_search_when_marker_is_off_screen(self):
        self.after = Scene('reward_world')
        self.play()
        self.assertEqual(self.actions.count('esc'), 1)
        self.assertTrue(self.receipt.verified)

    def test_already_in_range(self):
        self.after = Scene('reward_prompt')
        self.play()
        self.assertNotIn('esc', self.actions)
        self.assertTrue(self.receipt.verified)

    def test_reset_decay_list_searches_in_place_before_leaving_reward(self):
        self.state = Scene('scroll', (1160, 672), 120)
        self.reset_list = True
        self.after = Scene('reward_world')
        self.play(target='腐化实验')
        self.assertEqual(self.actions, ['scroll', 'training_list', 'training_travel', 'training_enter',
                                       'battle', '原地寻奖', 'f', 'training_confirm', 'training_result'])
        self.assertTrue(self.receipt.verified)
        self.assertFalse(self.journal.has_pending())

    def check_all_energy_single(self, *, returning):
        self.after = Scene('reward_world' if returning else 'reward_prompt')
        self.return_energy = self.payout_energy = 90
        self.play(all_energy=True, reserve=60)
        self.assertEqual(self.actions.count('esc'), int(returning))
        self.assertEqual(self.actions.count('training_travel'), 1 + int(returning))
        self.assertEqual(self.actions.count('training_enter'), 1)
        self.assertEqual(self.actions.count('training_confirm'), 1)
        self.assertEqual((self.receipt.energy_before, self.receipt.charged), (90, 30))
        self.assertTrue(self.receipt.verified)
        self.assertFalse(self.journal.has_pending())

    def test_all_energy_returns_with_single_fee_above_reserve(self):
        self.check_all_energy_single(returning=True)

    def test_all_energy_chest_already_in_range_allows_same_single_fee(self):
        self.check_all_energy_single(returning=False)

    def test_all_energy_final_balance_cannot_spend_reserve_after_return(self):
        self.after = Scene('reward_world')
        self.return_energy, self.payout_energy = 90, 89
        with self.assertRaisesRegex(RuntimeError, '低于预留'):
            self.play(all_energy=True, reserve=60)
        self.assertNotIn('training_confirm', self.actions)
        self.assertFalse(self.receipt.submitted)
        self.assertFalse(self.journal.has_pending())

    def changing_return_list(self, energy):
        click = self.click
        def changed(name, point, guard):
            click(name, point, guard)
            if name == 'training_prep' and 'battle' in self.actions:
                self.state = tr.replace(self.state, energy=energy)
        self.click = changed

    def test_return_rejects_drop_even_if_list_matches_original_entry(self):
        # 120 入场，战后分类 121、列表 120；不能只看它与入场相等就认为切页无误。
        self.return_energy = 121
        self.changing_return_list(120)
        with self.assertRaisesRegex(tr.TrainingSkip, '切换历练分类时精力读数变化'):
            self.play()
        self.assertEqual(self.actions.count('training_list'), 1)
        self.assertEqual(self.actions.count('training_enter'), 1)
        self.assertFalse(self.receipt.submitted)

    def test_all_energy_return_reserve_stops_before_second_map(self):
        self.return_energy = 89
        with self.assertRaisesRegex(tr.LimitReached, '低于预留 60'):
            self.play(all_energy=True, reserve=60)
        self.assertEqual(self.actions.count('training_prep'), 0)
        self.assertEqual(self.actions.count('training_travel'), 1)
        self.assertFalse(self.receipt.submitted)

    def test_scroll_rereads_energy_before_target_click(self):
        self.state = Scene('prep', (440, 488), 120)
        self.reset_list = True
        self.listing = tr.replace(self.listing, energy=119)
        with self.assertRaisesRegex(tr.TrainingSkip, '翻页时精力读数变化'):
            self.play(target='腐化实验')
        self.assertEqual(self.actions, ['training_prep', 'scroll'])
        self.assertFalse(self.receipt.entered)

    def test_unrecognized_destination(self):
        self.map_after = Scene()
        with self.assertRaisesRegex(RuntimeError, '直接快速移动'):
            self.play()
        self.assertEqual(self.actions.count('training_travel'), 1)
        self.assertFalse(self.receipt.submitted)

    def test_changed_return_energy_stops_before_second_travel_or_claim(self):
        self.return_energy = 90
        with self.assertRaisesRegex(RuntimeError, '战后回传时精力与入场基线不符') as stopped:
            self.play()
        self.assertEqual(known_cause(stopped.exception).kind, Kind.CONFLICT)
        self.assertEqual(self.actions.count('training_travel'), 1)
        self.assertNotIn('f', self.actions)
        self.assertFalse(self.receipt.submitted)

    def test_landing_at_challenge_prompt_never_starts_again(self):
        self.landing = Scene('open_prompt')
        with self.assertRaisesRegex(RuntimeError, '回传后') as stopped:
            self.play()
        self.assertEqual(known_cause(stopped.exception).kind, Kind.UNRECOGNIZED)
        self.assertEqual(self.actions.count('training_enter'), 1)
        self.assertNotIn('f', self.actions)
        self.assertFalse(self.receipt.submitted)
