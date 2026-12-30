"""日常结束后，卡片和详细结果都保留本轮内容。"""
import unittest
from unittest.mock import patch

from src.daily_flow.contracts import ModuleResult, ModuleStatus
from tests import test_daily_result_view, test_look_desk
from tests.test_plain import run_task


class QuietResults(unittest.TestCase):
    def test_first_and_replacement_without_popup(self):
        case = test_daily_result_view.DailyTaskDisplayTests()
        self.addCleanup(case.doCleanups)
        case.setUp()
        case.task.config.update({'保存执行报告': False, '自动历练': False})
        app = case.module.og.my_app
        for old in (None, '上次失败'):
            with self.subTest(old=old):
                app.last = old
                report = run_task(ModuleResult('mail', ModuleStatus.SKIPPED_NO_WORK, '邮件')).daily_report
                report.rechecked = True
                with patch.object(case.module.DailyOrchestrator, 'run', return_value=report), patch(
                        'src.daily_shutdown.capture_daily_game', return_value=None):
                    case.task.run()
                case.emit.assert_not_called()
                self.assertEqual(app.last, report.to_observation())


@unittest.skipUnless(test_look_desk.QT, '需要 OK 和 Qt')
class CardResults(unittest.TestCase):
    def test_finished_unticked_card_draws_text_and_badge(self):
        from PySide6.QtGui import QImage, QPainter
        from src.look.motion import clock
        test_look_desk.DeskTests.setUpClass()
        case = test_look_desk.DeskTests()
        self.addCleanup(case.doCleanups)
        case.setUp()
        board = case.desk.board
        mail = next(t for t in board.tiles if t.key == '邮件')
        case.desk.plans.clear()
        board.place(still=True)
        task = run_task(ModuleResult('mail', ModuleStatus.COMPLETED))
        case.daily.daily_now = None
        case.daily.daily_report, case.daily.daily_round = task.daily_report, task.daily_round
        board.follow(False)
        clock.settle()
        self.assertFalse(board.picked(mail))
        self.assertEqual((mail.kind, mail.say.now), ('ok', '领好了'))
        image = QImage(board.size(), QImage.Format_ARGB32)
        with patch.object(mail.say, 'draw') as draw, patch.object(mail, 'dot') as dot, QPainter(image) as painter:
            mail.face(painter, mail.rect(), 1.)
            draw.assert_called_once()
            dot.assert_called_once()
        case.daily.daily_report = None
        case.daily.running = True
        board.follow(True)
        self.assertEqual(mail.kind, '')
        self.assertNotEqual(mail.say.now, '领好了')
