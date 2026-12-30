"""点完「回合开始」，鼠标还停在按钮的位置，那里正好是第 4 张手牌：牌被顶起一截，读不出手牌。

仅合成测试：画面由清单内的牌角和按钮模板拼成，run_activity、vine.Player、FrameGate 均为真实实现，
只有画面来源、文字识别、时钟和鼠标是替身。"""
import unittest
from unittest.mock import patch

from src.daily_flow.modules import vine, vine_recog as recog
from src.daily_flow.window_retry import WindowTemporarilyBlocked
from tests import test_vine_redeal as redeal
from tests.test_vine_discard import scene
from tests.test_vine_raised import move
from tests.test_vine_ten_cards import EIGHT, TEN, SizedTable, pick


class HoverTable(SizedTable):
    """从「回合开始」起步，记着鼠标在哪。鼠标压着的那张牌比落下时高 14 像素，和玩家那边报的一样。"""

    def __init__(self, hand, blocked=False):
        super().__init__([hand, hand], {hand: ('play', (0,), '散证', 30)}, max_inputs=2)
        self.phase, self.cursor, self.moves, self.blocked = 'round', None, [], blocked
        self.native.center_cursor = self.center

    def hand_scene(self):
        shown = super().hand_scene()
        count, frame = len(self.cards), shown.base
        for slot in range(count):
            left = recog._slot_x(count, slot)-16
            if self.cursor and left <= self.cursor[0] < left+110 and self.cursor[1] >= recog.RAISED_TOP:
                frame = move(frame, slot, -14, up=False, count=count)
                break
        return scene(frame, self.cards, **shown.text)

    def click(self, key, point, guard):
        super().click(key, point, guard)
        self.cursor = point

    def center(self, units, guard):
        guard()
        self.moves.append((units, self.inputs[-1][0]))
        if self.blocked:
            raise WindowTemporarilyBlocked('点击位置被遮挡')
        self.cursor = 960, 540

    def run(self):
        base = redeal.text_of(self.scene_of)
        with patch.object(redeal, 'text_of', new=lambda _: lambda frame, task, box:
                          '40/52' if box == vine.PILE_BOX else base(frame, task, box)):
            return super().run()


class RoundCursorTests(unittest.TestCase):
    def test_the_pointer_leaves_the_cards_before_the_new_hand_is_read(self):
        for hand in (EIGHT, TEN):
            with self.subTest(cards=len(hand)):
                table = HoverTable(hand)
                table.run()
                self.assertEqual(table.moves, [(0, 'activity_round')])
                self.assertEqual(table.inputs[1:], [pick(len(hand), 0)])
                self.assertLess(table.clock.now, 5)

    def test_a_blocked_window_changes_nothing_else(self):
        table = HoverTable(EIGHT, blocked=True)
        self.assertIn('手牌未读全', table.run())
        self.assertEqual([key for key, _ in table.inputs], ['activity_round'])


if __name__ == '__main__':
    unittest.main()
