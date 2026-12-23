"""城市地产可为后续菜单型模块保留主菜单，不再为下一项重开菜单。"""
import unittest
from types import SimpleNamespace

from src.daily_flow.contracts import ModuleStatus
from src.daily_flow.modules.estate import EstateModule
from src.estate import CITY, HOME, MENU, View
from src.estate_run import ESC, EstateRun


def feed(run, pages):
    keys = []
    for index, page in enumerate(pages, 1):
        key = run.tick(run.observe(View(page), []), index * .3)
        if key:
            keys.append(key)
    return keys


class EstateMenuHandoffTests(unittest.TestCase):
    def returning(self, *, keep_menu):
        run = EstateRun(0.0, stop_uncertain=True, income_status_only=True,
                        keep_menu=keep_menu)
        run.returning = True
        run.expected = CITY
        run.deadline = 100.0
        return run

    def test_keep_menu_stops_at_menu_without_extra_esc(self):
        run = self.returning(keep_menu=True)
        self.assertEqual(feed(run, (CITY, CITY, MENU, MENU)), [ESC])
        self.assertTrue(run.finished)
        self.assertFalse(run.home)
        self.assertTrue(run.kept_menu)

    def test_default_still_returns_home(self):
        run = self.returning(keep_menu=False)
        self.assertEqual(feed(run, (CITY, CITY, MENU, MENU, HOME, HOME)), [ESC, ESC])
        self.assertTrue(run.finished)
        self.assertTrue(run.home)
        self.assertFalse(run.kept_menu)

    def test_module_accepts_menu_handoff_and_reports_it(self):
        module = EstateModule()
        self.assertTrue(module.supports_menu)
        flow = self.returning(keep_menu=True)
        feed(flow, (CITY, CITY, MENU, MENU))
        cycle = SimpleNamespace(
            pending=False, error=None, incomplete_evidence=False, locked_actions=0,
            verified_actions=1, mutating_actions=1, skipped_cooldown=False,
            notes=(), actions=1)
        result = module._result(cycle, flow)
        self.assertEqual(result.status, ModuleStatus.COMPLETED)
        self.assertTrue(result.returned_menu)
        self.assertFalse(result.returned_home)


if __name__ == '__main__':
    unittest.main()
