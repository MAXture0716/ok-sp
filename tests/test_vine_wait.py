"""#442 提交后逐帧对照。沿用 #436 的假时钟和合成牌桌，不发送真实输入。"""
import unittest
from types import SimpleNamespace as NS
from unittest.mock import Mock, patch

from src.daily_flow import window_retry
from src.daily_flow.actions import acquire_window_lease
from src.daily_flow.activities import run_activity
from src.daily_flow.window_retry import UNCLEAR_INPUT, WindowTemporarilyBlocked, hard_stop
from tests.test_vine_long_animation import HIDDEN, NEW_HAND, PLAY, ROUND_WIN, SUBMIT, WIN_CLICK, Loop
from tests.test_vine_redeal import AFTER, AFTER_NO_D, BLANK, DISCARD_CLICK, H1, H2, SELECT_FIRST, Harness, Scene


SHOW = '上一手待确认，等待演出，已等 0 秒，期间不点击'
REMINDERS = [f'计分演出还没完，已等 {s} 秒，期间不点击' for s in (18, 33, 48, 63, 78)]
SECOND = '上一手待确认，等待新手牌：等待第二帧确认，复核 0 次，期间不点击'
COUNTERS = '上一手待确认，等待新手牌：剩余次数未确认，复核 1 次，期间不点击'
DISCARDED = '新手牌已确认（弃牌回执），恢复正常决策'


class WaitTests(unittest.TestCase):
    def check_trace(self, game, inputs, elapsed, statuses):
        self.assertEqual(game.inputs, inputs)
        self.assertAlmostEqual(game.clock.now - game.submitted_at, elapsed)
        self.assertEqual([c.args[1] for c in game.task.info_set.call_args_list if c.args[0] == '牌局状态'], statuses)
        # 这段只点鼠标，不应按住或松开任何键盘按键。
        game.native.activity_keys.assert_not_called()
        game.native.send_key_down.assert_not_called()
        game.native.send_key_up.assert_not_called()

    def watch_keys(self, game):
        game.native.activity_keys = Mock()
        game.native.send_key_down = Mock()
        game.native.send_key_up = Mock()

    def test_play(self):
        self.enterContext(patch('src.daily_flow.activities.unique_hit', new=lambda *a: None))
        timeout = '出牌或弃牌后画面未恢复（等待演出，已等 90 秒，复核 0 次），停止操作'
        cases = (
            ('原牌未扣次数', lambda t: PLAY, 18.06, None, '未确认出牌或弃牌次数减少，停止操作',
             ['上一手待确认，等待结算与新手牌恢复，期间不点击']),
            ('一直收桌', lambda t: HIDDEN, 90.1, None, timeout, [SHOW, *REMINDERS]),
            ('计分后发牌', lambda t: HIDDEN if t < 45 else NEW_HAND, 45.47, SELECT_FIRST, '已继续',
             [SHOW, *REMINDERS[:2], '新手牌已确认（出牌回执），恢复正常决策']),
            ('回合胜利', lambda t: HIDDEN if t < 3 else ROUND_WIN, 3.46, WIN_CLICK, '已继续',
             [SHOW, '牌局画面已恢复，继续核对操作']),
        )
        for name, frames, elapsed, click, result, statuses in cases:
            with self.subTest(name):
                game = Loop(frames)
                self.watch_keys(game)
                self.assertEqual(game.run(), result)
                self.check_trace(game, [SUBMIT, click] if click else [SUBMIT], elapsed, statuses)

    def test_interrupted(self):
        self.enterContext(patch('src.daily_flow.activities.unique_hit', new=lambda *a: None))
        self.enterContext(patch.object(window_retry, 'INTERRUPTIONS', window_retry.InterruptionLog()))
        for event in ('遮挡', '按下 F10，停止本次前台操作', '检测到按键或鼠标按下，停止输入。', UNCLEAR_INPUT):
            with self.subTest(event):
                game = Loop(lambda t: HIDDEN)
                self.watch_keys(game)

                def check():
                    if game.submitted_at is not None and game.elapsed() >= 2:
                        if event == '遮挡':
                            raise WindowTemporarilyBlocked(event)
                        raise hard_stop(event)

                def unclear(*args):
                    game.click(*args)
                    raise hard_stop(UNCLEAR_INPUT)

                game.native.check = check
                if event == UNCLEAR_INPUT:
                    game.native.click_client = unclear
                if event == '遮挡':
                    self.assertEqual(game.run(), '窗口遮挡或失焦仍未恢复，已复核 3 次：遮挡')
                    self.assertEqual(game.infos('窗口遮挡复核'), [f'{i}/3，2 秒后重新识别：遮挡' for i in (1, 2, 3)])
                    self.check_trace(game, [SUBMIT], 8.1, [SHOW])
                else:
                    with self.assertRaises(RuntimeError) as caught:
                        game.run()
                    self.assertEqual(str(caught.exception), event)
                    self.check_trace(game, [SUBMIT], 0 if event == UNCLEAR_INPUT else 2.1,
                                     [] if event == UNCLEAR_INPUT else [SHOW])

    def test_discard(self):
        one, two = Scene(H1, (), AFTER), Scene(H2, (), AFTER)
        unread = Scene(H1, (), AFTER_NO_D)

        def alternating(t):
            if t < 17.5:
                return BLANK
            return one if round((t-17.5)/.2) % 2 == 0 else two

        cases = (
            ('两帧相同', lambda t: one, .87, [DISCARD_CLICK, SELECT_FIRST],
             '出现确认提示，未继续红藤操作，请手动核对', [SECOND, DISCARDED]),
            ('两帧不同', alternating, 20.1, [DISCARD_CLICK],
             '出牌或弃牌后等待第二帧确认超时，复核 0 次，停止操作', [SHOW, SECOND]),
            ('次数不清', lambda t: unread, 20.05, [DISCARD_CLICK],
             '已重新识别 3 次，出牌或弃牌剩余次数未读全（剩余次数未确认，等待中复核 3 次），停止操作', [COUNTERS]),
            ('一直收桌', lambda t: BLANK, 30.1, [DISCARD_CLICK],
             '出牌或弃牌后画面未恢复（等待演出，已等 30 秒，复核 0 次），停止操作', [SHOW]),
        )
        for name, frames, elapsed, inputs, result, statuses in cases:
            with self.subTest(name):
                game = Harness(self, frames)
                self.watch_keys(game)
                self.assertEqual(game.run(), result)
                self.check_trace(game, inputs, elapsed, statuses)

    def test_ocr_per_frame(self):
        unread, hand = Scene(H1, (), AFTER_NO_D), Scene(H1, (), AFTER)
        game = Harness(self, lambda t: unread if t < .6 else hand)
        self.watch_keys(game)
        calls = []
        game.on_capture = lambda game: calls.append(0)

        def ocr(frame, **kwargs):
            calls[-1] += 1
            return [NS(name='我方1200对方8000')] if frame.shape[:2] == (88, 800) else []

        # 不替换 vine._text，直接数每帧调用 task.ocr 的次数。
        game.task.ocr = ocr
        with patch('src.daily_flow.activities.monotonic', new=lambda: game.clock.now), acquire_window_lease() as lease:
            run_activity(game.task, game.native, lease, NS(assert_clear=Mock()), 'vine', game.make_player, ())
        self.assertEqual(calls, [3, 1, 1, 1, 2, 4, 2, 0])
        self.check_trace(game, [DISCARD_CLICK, SELECT_FIRST], 1.27,
                         [COUNTERS, '上一手待确认，等待新手牌：等待第二帧确认，复核 2 次，期间不点击', DISCARDED])
