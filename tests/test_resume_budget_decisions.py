"""#376 保存、预览与两种启动选择共用真实剩余额度。"""
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from src.daily_flow import daily_resume as resume
from src.daily_flow.report import DailyReport
from src.daily_flow.reward_budget import SharedBudget
from src.daily_resume_dialog import format_resume_html, inspect_resume


class ResumeBudgetDecisions(unittest.TestCase):
    def setUp(self):
        folder = Path(self.enterContext(TemporaryDirectory()))
        self.store = resume.CheckpointStore(folder / 'daily-resume.json')
        self.order = ('mail', 'training', 'extra_hotel', 'extra_coffee')
        self.keys = dict(current_cycle_key='day', current_account_digest='account_hash',
                         current_config_digest='plan_hash', current_order=self.order)
        self.used = resume.BudgetSnapshot(confirmed=True, energy_used=60, energy_remaining=0,
                                          idle_trip_used=20, idle_trip_remaining=20)
        self.cp = resume.from_daily_report(
            DailyReport.create(), self.order, cycle_key='day', account_digest='account_hash',
            config_digest='plan_hash', budget=self.used)
        self.store.save(self.cp)

    def check_choices(self, live, expected, **kwargs):
        args = dict(self.keys, current_budget=live, live_pending_records=(), **kwargs)
        before = self.store.path.read_bytes()
        model = inspect_resume(self.store, **args)
        self.assertEqual(model.runnable_titles, tuple(
            item.title for item in self.cp.items if item.module_id in expected))
        for mode in ('resume', 'new_round'):
            with self.subTest(mode=mode):
                plan = resume.decide_resume(self.cp, mode=mode, **args)
                self.assertEqual(plan.runnable_module_ids, expected)
                self.assertEqual(plan.budget, model.effective_budget)
                self.assertEqual(plan.budget.energy_used, 60)
                self.assertEqual(plan.budget.idle_trip_used, 20)
        self.assertEqual(self.store.path.read_bytes(), before)
        return model

    def test_blank_or_disabled_live_budget_never_resets_saved_usage(self):
        blank = resume.BudgetSnapshot(confirmed=True, energy_remaining=60, idle_trip_remaining=40)
        for live in (blank, blank.to_dict(), resume.BudgetSnapshot.disabled(), {'enabled': False}):
            with self.subTest(live=live):
                model = self.check_choices(live, ('mail',))
                self.assertFalse(model.can_execute_spending)
                self.assertTrue(model.effective_budget.locked)
                html = format_resume_html(model)
                self.assertIn('已用 60，剩余待核实', html)
                self.assertIn('已用 20，剩余待核实', html)

    def test_missing_live_budget_does_not_authorize_from_disk(self):
        self.check_choices(None, ('mail',))
        plan = resume.decide_resume(self.cp, mode='resume', live_pending_records=(), **self.keys)
        self.assertEqual(plan.runnable_module_ids, ('mail',))

    def test_matching_spending_cannot_restore_exhausted_or_raise_remaining(self):
        higher = dict(self.used.to_dict(), energy_remaining=60, idle_trip_remaining=40)
        model = self.check_choices(higher, ('mail', 'extra_coffee'))
        self.assertIn('已用 60，剩余 0', format_resume_html(model))
        self.assertIn('已用 20，剩余 20', format_resume_html(model))
        self.assertEqual(model.effective_budget.energy_remaining, 0)
        self.assertEqual(model.effective_budget.idle_trip_remaining, 20)

    def test_live_accounts_and_reserves_are_checked_even_outside_the_dialog(self):
        cfg = {'跨任务共享预算': True, '共享精力上限': 60, '共享空闲行程上限': 40, '共享空闲行程预留': 10}
        live = SharedBudget.start(cfg)
        self.assertTrue(live.energy.begin('e', 60, balance=100, authorized=60))
        self.assertTrue(live.energy.confirm('e', balance=40, verified=True))
        self.assertTrue(live.idle_trip.begin('t', 20, balance=36, authorized=20))
        self.assertTrue(live.idle_trip.confirm('t', balance=16, verified=True))
        model = self.check_choices(live, ('mail', 'extra_coffee'), current_config=cfg)
        self.assertEqual(model.effective_budget.idle_trip_remaining, 6)
        self.check_choices(live, ('mail',), current_config={**cfg, '共享精力上限': 90})

    def test_new_round_without_a_checkpoint_does_not_inherit_old_usage(self):
        fresh = resume.decide_resume(None, mode='new_round', **self.keys, live_pending_records=(),
                                     current_budget=resume.BudgetSnapshot.disabled())
        self.assertEqual(fresh.runnable_module_ids, self.order)

    def test_checkpoint_does_not_supply_its_own_current_configuration(self):
        for missing in ('current_order', 'current_config_digest'):
            args = {k: v for k, v in self.keys.items() if k != missing}
            model = inspect_resume(self.store, **args, current_budget=self.used, live_pending_records=())
            self.assertFalse(model.can_resume)
            self.assertFalse(model.can_execute_spending)
            self.assertEqual(model.reason_code, 'config_changed')
            self.assertNotIn('已用 20，剩余 20', format_resume_html(model))

    def test_unreadable_live_records_block_even_free_tasks(self):
        class Unreadable:
            def __iter__(self):
                raise OSError('unreadable')

        model = inspect_resume(self.store, **self.keys, current_budget=self.used,
                               live_pending_records=Unreadable())
        self.assertFalse(model.can_resume)
        self.assertFalse(model.runnable_titles)
        self.assertIn('待核验记录无法读取', format_resume_html(model))
        for mode in ('resume', 'new_round'):
            plan = resume.decide_resume(self.cp, mode=mode, **self.keys, current_budget=self.used,
                                        live_pending_records=Unreadable())
            self.assertFalse(plan.allowed)
            self.assertEqual(plan.reason_code, 'pending_unverified')
            self.assertFalse(plan.runnable_module_ids)

    def test_gift_requires_budget_evidence_unless_explicitly_free(self):
        args = dict(self.keys, current_order=('gift', 'mail'), live_pending_records=())
        for free, expected in [((), ('mail',)), (('gift',), ('gift', 'mail'))]:
            plan = resume.decide_resume(None, mode='new_round', **args, free_override_modules=free)
            self.assertEqual(plan.runnable_module_ids, expected)

    def test_pending_iterator_is_read_once_and_blocks_related_modules(self):
        for mode in ('resume', 'new_round'):
            plan = resume.decide_resume(self.cp, mode=mode, **self.keys, current_budget=self.used,
                                        live_pending_records=iter(['training']))
            self.assertEqual(plan.blocked_pending_modules, ('training', 'extra_hotel'))
            self.assertTrue(plan.budget.locked)
            self.assertEqual(plan.runnable_module_ids, ('mail',))
