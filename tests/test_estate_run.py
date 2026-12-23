import unittest
from dataclasses import replace
from types import SimpleNamespace

from src.estate import View, HOME, CITY, MENU, ESTATE, EMPTY
from src.estate_run import EstateRun, ESC, BONUS, INCOME, button


class EstateRunTests(unittest.TestCase):
    def setUp(self):
        self.runflow = EstateRun(0)
        self.time = 0
        self.keys = []
        self.start = View(ESTATE, (33, 0), (1, 0), (90, 40), True, None, (10, 30), 1, False, True)
        self.mid = replace(self.start, balance=(100, 70), milestone=(80, None), red=True, milestone_ready=False)
        self.paid = replace(self.mid, balance=(133, 70), amount=(0, 0), available=False, cooldown=298)
        self.show(View(HOME), View(), View(MENU), View(CITY))
        self.assertEqual(self.keys, [ESC, CITY, '地产'])

    def show(self, *pages):
        for page in pages:
            for _ in range(2):
                self.time += .2
                key = self.runflow.tick(page, self.time)
                if key:
                    self.keys.append(key)

    def back(self):
        self.show(View(CITY), View(), View(MENU), View(HOME))
        self.assertTrue(self.runflow.home)
        self.assertEqual(self.keys[-3:], [ESC]*3)

    def test_both_rewards_and_return(self):
        self.show(self.start, self.start, View(), self.mid, self.mid, View(), self.paid)
        self.back()
        self.assertEqual(self.keys[3:-3], [BONUS, INCOME])
        self.assertIn('增量与收益一致', self.runflow.report())

    def test_live_start_inside_menu_and_stop_on_uncertainty(self):
        self.runflow = EstateRun(self.time, stop_uncertain=True)
        self.keys.clear()
        self.show(View(MENU), View(CITY), self.start, View(), self.start)
        self.time += 11
        self.show(self.start, self.mid, self.paid)
        self.assertTrue(self.runflow.finished)
        self.assertEqual(self.keys, [CITY, '地产', BONUS])
        self.assertIn('结果不明', self.runflow.report('所选窗口'))

    def test_skip_and_income_only(self):
        self.show(self.paid)
        self.back()
        self.assertEqual(len(self.keys), 6)
        self.setUp()
        self.show(self.mid, self.paid)
        self.back()
        self.assertEqual(self.keys[3:-3], [INCOME])

    def test_uncertain_never_retries(self):
        for first, wrong, key in [(self.start, replace(self.mid, balance=(100, 40)), BONUS),
                                  (self.mid, replace(self.paid, amount=(0, None)), INCOME)]:
            self.setUp()
            self.show(first, first, wrong, wrong, wrong)
            self.time += 11
            self.show(wrong)
            self.back()
            self.assertEqual(self.keys[3:-3], [key])
            self.assertIn('结果不明', self.runflow.report())

    def test_milestone_during_cooldown(self):
        first = replace(self.start, available=False, cooldown=150, amount=(0, 0))
        after = replace(self.mid, available=False, cooldown=149, amount=(0, 0))
        self.show(first, after)
        self.back()
        self.assertEqual(self.keys[3:-3], [BONUS])
        self.assertIn('直接跳过', self.runflow.report())

    def test_one_extra_requires_other_column_and_decreasing_cooldown(self):
        self.runflow.stop_uncertain = True
        start = replace(self.mid, amount=(51, 12), rate=(5, 1))
        paid = replace(self.paid, balance=(152, 82), rate=start.rate)
        self.show(start, paid)
        self.assertEqual(self.runflow.pending, INCOME)
        for balance in [(150, 82), (153, 82), (152, 83), (152, None)]:
            self.show(replace(paid, balance=balance), replace(paid, balance=balance, cooldown=297))
            self.assertEqual(self.runflow.pending, INCOME)
        self.show(paid, replace(paid, cooldown=297))
        self.back()
        self.assertEqual(self.keys[3:-3], [INCOME])
        self.assertIn('一栏多 1', self.runflow.report())

    def test_status_only_income_accepts_partial_toggle_and_balance_ocr_drop(self):
        self.runflow.income_status_only = True
        before = replace(self.mid, amount=(6293,548), balance=(90850,112146), rate=(540,10))
        after = replace(before, amount=(0,548), available=False, balance=(97152,112694), cooldown=300)
        self.show(before, replace(after, amount=(0,None)))
        self.assertEqual(self.runflow.pending, INCOME)
        self.assertEqual(self.runflow.tick(replace(after,balance=EMPTY),self.time+.2),ESC)
        self.keys.append(ESC)
        self.back()
        self.assertEqual(self.keys.count(INCOME), 1)
        self.assertIn('6,293 / 548', self.runflow.report())
        self.assertIn('0 / 548', self.runflow.report())
        self.assertIn('未逐笔核对金额', self.runflow.report())

    def test_status_only_still_needs_clear_in_same_estate_and_new_cooldown(self):
        for wrong in (replace(self.paid, cooldown=None), replace(self.paid, amount=(0,None)),
                      replace(self.paid, amount=(34,0)), replace(self.paid, amount=(33,1)),
                      replace(self.paid, stage=2), replace(self.paid, available=True)):
            self.setUp()
            self.runflow.income_status_only = True
            self.show(self.mid, wrong, wrong)
            self.assertEqual(self.runflow.pending,INCOME)
            self.assertEqual(self.keys.count(INCOME),1)

    def test_no_blind_input(self):
        self.show(replace(self.start, balance=EMPTY))
        self.back()
        self.assertEqual(len(self.keys), 6)
        box = SimpleNamespace(name=BONUS, x=100, y=360, width=60, height=20)
        self.assertEqual(button(BONUS, [box]), (130, 370))
        self.assertIsNone(button(BONUS, [box, box]))
        box.y = 99
        self.assertIsNone(button(BONUS, [box]))
