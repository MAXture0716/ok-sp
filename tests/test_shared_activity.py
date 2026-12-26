"""咖啡、速清与红藤共用真实行程预算，画面、点击和待核记录使用替身。"""
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from src.daily_flow import reward_budget
from src.daily_flow.journal import ActionJournal
from src.daily_flow.modules import coffee_reward as coffee, vine_reward as vine


def preview(shares, balance=80):
    return vine.Reward('ready', '竞秘胜利', balance, (1300, 990), shares, 3,
                       (795, 524) if shares > 1 else None)


class SharedActivityTests(unittest.TestCase):
    def setUp(self):
        self.task = SimpleNamespace(config={'领取次数': 3}, sleep=Mock(), info_set=Mock())
        self.journal = Mock(spec=ActionJournal)
        self.journal.coffee_reward.return_value = self.journal
        self.journal.begin.side_effect = ['first', 'second']
        self.clicks = []
        self.configure(32, 0)

    def configure(self, limit, reserve):
        config = {reward_budget.ENABLED: True, reward_budget.TRIP_LIMIT: limit, reward_budget.TRIP_RESERVE: reserve}
        owner = SimpleNamespace(config=config, shared_budget=reward_budget.SharedBudget.start(config))
        self.task.within = owner
        self.shared = owner.shared_budget.idle_trip

    def claim(self, module, frames, authorized):
        def click(action, point, guard):
            guard()
            self.clicks.append(action)
            if action != 'vine_minus':
                self.assertTrue(self.shared.pending)

        native = SimpleNamespace(click_client=click)
        return module.claim_once(self.task, native, Mock(spec=['assert_valid']), self.journal, Mock(side_effect=frames),
                                 Mock(), authorized)

    def coffee_claim(self, price=20, after=80):
        ready = coffee.Reward('ready', 100, price, (1298, 990), 0)
        paid = coffee.Reward('paid', after, 0, None, price * 1000)
        return self.claim(coffee, [ready]*3 + [paid]*26, 20)

    def test_idle_then_vine_reduces_to_two_whole_shares_and_stops(self):
        self.task.idle_clear = True
        self.task.config = {'消耗模式': '部分', '部分领取次数': 1}
        self.assertEqual(self.coffee_claim(), 20)
        self.task.config = {'领取次数': 3}
        paid = vine.Reward('paid', '竞秘胜利', 70, shares=2)
        self.assertEqual(self.claim(vine, [preview(3)]*3 + [preview(2)]*2 + [paid]*2, 15), 10)
        self.assertEqual(self.shared.spent, 30)
        blocked = self.claim(vine, [preview(3, 70)]*3, 15)
        self.assertFalse(blocked)
        self.assertIn(self.shared.blocked(5, balance=70, authorized=15), blocked.text)
        self.assertEqual(self.journal.begin.call_count, 2)
        self.assertEqual(self.clicks, ['coffee_claim', 'vine_minus', 'vine_claim'])

    def test_coffee_uses_visible_price_and_reserve(self):
        self.configure(20, 94)
        blocked = self.coffee_claim(15)
        self.assertFalse(blocked)
        self.assertIn(self.shared.blocked(15, balance=100, authorized=20), blocked.text)
        self.journal.begin.assert_not_called()
        self.assertEqual(self.coffee_claim(6, 94), 6)
        self.assertEqual(self.shared.spent, 6)

    def test_refused_binding_keeps_record_without_clicking(self):
        with patch.object(self.shared, 'begin', return_value=False), self.assertRaises(RuntimeError):
            self.coffee_claim()
        self.journal.mark_uncertain.assert_called_once()
        self.journal.confirm.assert_not_called()
        self.assertEqual(self.clicks, [])

    def test_changed_settings_after_journal_prevent_input(self):
        def change_limit(plan):
            self.task.within.config[reward_budget.TRIP_LIMIT] = 0
            return 'first'

        self.journal.begin.side_effect = change_limit
        with self.assertRaises(vine.RewardUncertain):
            self.claim(vine, [preview(1)]*3, 5)
        self.assertEqual(self.shared.pending, 'first')
        self.journal.mark_uncertain.assert_called_once()
        self.assertEqual(self.clicks, [])

    def test_unverified_coffee_locks_vine(self):
        with self.assertRaises(RuntimeError):
            self.coffee_claim(after=81)
        self.assertFalse(self.claim(vine, [preview(3)]*3, 15))
        self.assertEqual(self.shared.pending, 'first')
        self.assertEqual(self.shared.spent, 0)
        self.journal.begin.assert_called_once()
        self.journal.confirm.assert_not_called()
        self.assertEqual(self.clicks, ['coffee_claim'])

    def test_vine_regeneration_is_not_an_exact_balance_change(self):
        paid = vine.Reward('paid', '竞秘胜利', 76)
        with self.assertRaises(vine.RewardUncertain):
            self.claim(vine, [preview(1)]*3 + [paid]*2, 5)
        self.assertEqual(self.shared.pending, 'first')
        self.journal.confirm.assert_not_called()
        self.journal.mark_uncertain.assert_called_once()
        self.assertEqual(self.clicks, ['vine_claim'])

    def test_vine_unread_amount_charges_only_after_verified_balance(self):
        paid = vine.Reward('paid', '竞秘胜利', 70, shares=0)
        result = self.claim(vine, [preview(2)]*3 + [paid]*vine.UNREAD_FRAMES, 10)
        self.assertEqual(result.reason, 'amount_unread')
        self.assertEqual(self.shared.spent, 10)
        self.journal.confirm.assert_called_once()
