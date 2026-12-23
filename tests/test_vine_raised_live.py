"""#198 新增规则的实机范围：牌底位置有实机画面依据的张数（目前只有十一张）才启用，其余只在离线对照中试算。

仅合成测试，画面与替身同 tests.test_vine_raised。
"""
from contextlib import redirect_stdout
import io
from itertools import product
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import cv2
import numpy as np

from src.daily_flow.modules import vine_recog as recog
from tests.test_vine_discard import FEATURES, scene, step, table
from tests.test_vine_duplicate import ELEVEN, DuplicateTable, play, read
from tests.test_vine_raised import AFTER, HAND, RAISED, BrightTable, bright, move
from tests.test_vine_receipt import DISCARD_KEY, PLAY_KEY, select
from tests.test_vine_recog import _state
from tools import offline_replay as replay

NINE = HAND + ('6R',)
OFF = '牌顶不在抬起或落下的位置'
TEXT = {8: '', 9: '9/9', 11: '11/11'}


def main_rules():
    """#198 之前的规则：牌顶超出容差就拒绝，不核对牌角偏移。"""
    return patch.object(recog, 'LIVE_REST_COUNTS', new=())


class LiveScopeTests(unittest.TestCase):
    def test_only_eleven_cards_are_enabled(self):
        # 增加张数须先有该张数的实机画面核对牌底位置，见 LIVE_REST_COUNTS 的说明。
        self.assertEqual(recog.LIVE_REST_COUNTS, {11})

    def test_eight_and_nine_match_the_old_rules_on_every_frame(self):
        seen = {'read': 0, 'refused': 0}
        for cards in (HAND, NINE):
            n = len(cards)
            frames = []
            for slot, up in product((0, 3, n-1), (True, False)):
                raised = (slot,) if up else ()
                rest = 742 if up else 809
                frames.append(table(cards, raised))
                frames += [bright(table(cards, raised), slot, top, rest=rest, count=n) for top in (722, 729, rest-15)]
                frames += [move(table(cards, raised), slot, dy, up=up, count=n) for dy in (-13, -11, -9, 9, 11, 13)]
            for frame in frames:
                got = [read(frame, n), recog._scan(frame, None, n), step(frame, play(1), size=TEXT[n])[0]]
                with main_rules():
                    old = [read(frame, n), recog._scan(frame, None, n), step(frame, play(1), size=TEXT[n])[0]]
                for state in (got[2], old[2]):
                    state.pop('audit', None)
                self.assertEqual(got, old)
                seen['read' if got[0] else 'refused'] += 1
        self.assertGreater(min(seen.values()), 10)

    def test_top_beyond_tolerance_is_refused_everywhere_for_eight_and_nine(self):
        for cards in (HAND, NINE):
            n = len(cards)
            frame = bright(table(cards, RAISED), 3, 729, count=n)
            self.assertIsNone(read(frame, n))
            self.assertEqual(recog.unread_reason(frame, n), f'第 4 张：{OFF}')
            state, _ = step(frame, play(*RAISED), size=TEXT[n])
            self.assertEqual((state['page'], state['reason'], state['unread']), ('unknown', '手牌未读全', f'第 4 张：{OFF}'))
            before = _state(cards, (2, 4, 5), RAISED, (recog.card_center_x(n, 3), 965))
            after = _state(cards, RAISED, RAISED, (1117, 692))
            self.assertTrue(recog.selection_matches(table(cards, RAISED), before, after))
            self.assertFalse(recog.selection_matches(frame, before, after))

    def test_eleven_uses_the_new_rule(self):
        frame = bright(table(ELEVEN, RAISED), 3, 729, count=11)
        self.assertEqual(read(frame, 11), (ELEVEN, RAISED))
        self.assertEqual(step(frame, play(*RAISED), size='11/11')[0]['click'], (1117, 692))
        before = _state(ELEVEN, (2, 4, 5), RAISED, (recog.card_center_x(11, 3), 965))
        after = _state(ELEVEN, RAISED, RAISED, (1117, 692))
        self.assertTrue(recog.selection_matches(frame, before, after))
        with main_rules():
            self.assertIsNone(read(frame, 11))
            self.assertFalse(recog.selection_matches(frame, before, after))

    def test_live_loop_with_eight_cards_still_stops_after_the_bright_lift(self):
        t = BrightTable([HAND, AFTER], {HAND: play(3), AFTER: play(7)}, max_inputs=3)
        result = t.run()
        self.assertEqual(t.inputs, [select(3)])
        self.assertRegex(result, f'手牌未读全（当前选牌失败）（第 4 张：{OFF}），停止操作')

    def test_receipt_ignores_a_new_hand_that_only_the_offline_rule_can_read(self):
        def glowing(t):
            if t.deals == 1 and t.hand_frame is not None and t.hand_frame <= 5:
                seen.append(t.receipts)
                return scene(bright(table(AFTER, (), t.plays, t.discards), 2, 765, rest=809), AFTER,
                             score=f'我方{t.score}对方{t.target}')
        seen = []
        t = DuplicateTable([HAND, AFTER], {HAND: ('discard', (0,), '弃牌', 0), AFTER: play(7)}, max_inputs=3, fault=glowing)
        t.run()
        self.assertEqual((set(seen), t.inputs), ({0}, [select(0), DISCARD_KEY, select(7)]))
        self.assertNotIn(PLAY_KEY, t.inputs)


class OfflineTrialTests(unittest.TestCase):
    def report(self, *frames, size=8):
        with tempfile.TemporaryDirectory() as folder:
            for i, frame in enumerate(frames):
                cv2.imwrite(str(Path(folder, f'{i}.png')), frame)
            out = io.StringIO()
            with redirect_stdout(out):
                self.assertEqual(replay.main(['vine-table', folder, '--hand-size', str(size)], features=FEATURES), 0)
        return json.loads(out.getvalue())['images']

    def test_eight_and_nine_are_evaluated_and_marked_offline_only(self):
        for cards in (HAND, NINE):
            n = len(cards)
            row, plain = self.report(bright(table(cards, RAISED), 3, 729, count=n), table(cards, RAISED), size=n)
            self.assertEqual(row['改前']['原因'], '手牌未读全')
            self.assertEqual(row['改后']['判定'], '牌桌已确认（仅离线，实机未启用）')
            slot = row['牌位'][3]
            self.assertEqual((slot['改前'], slot['改后']), (f'拒绝：{OFF}', '已读出（仅离线，实机未启用）'))
            self.assertEqual((slot['抬起'], slot['依据']), (True, '牌底、牌角和牌身'))
            self.assertEqual({s['改后'] for i, s in enumerate(row['牌位']) if i != 3}, {'已读出'})
            self.assertEqual((plain['改前'], plain['改后']['判定']), (plain['改后'], '牌桌已确认'))

    def test_eleven_is_not_marked(self):
        row, plain = self.report(bright(table(ELEVEN, RAISED), 3, 729, count=11), table(ELEVEN), size=11)
        self.assertEqual((row['改后']['判定'], row['牌位'][3]['改后']), ('牌桌已确认', '已读出'))
        self.assertEqual(plain['改后']['判定'], '牌桌已确认')

    def test_hand_with_every_readable_card_raised_does_not_stop_the_batch(self):
        # 五张可读的牌都已抬起，其余都是灰纹牌：没有落下的牌可选，这张和后面的图仍要逐槽列出。
        cards, raised = HAND[:5]+(recog.MASKED,)*3, (0, 1, 2, 3, 4)
        frame = table(HAND, raised)
        y, u = np.indices((154, 83))
        for slot in (5, 6, 7):
            x = recog._slot_x(8, slot)
            frame[790:980, x-16:x+79] = 0
            frame[814:968, x-10:x+73] = (102 + 40*np.sin(u*.35 + 1.5*np.sin(y*.14)))[..., None]
        self.assertEqual(read(frame), (cards, raised))
        rows = self.report(frame, table(HAND, RAISED))
        self.assertEqual([row['改后']['判定'] for row in rows], ['牌桌已确认']*2)
        self.assertEqual([s['改后'] for s in rows[0]['牌位']], ['已读出']*5+['灰纹牌']*3)
        self.assertEqual({s['改后'] for s in rows[1]['牌位']}, {'已读出'})

    def test_offline_rejection_of_a_card_read_live_is_shown(self):
        # 亮底使移动中的牌看似到位：实机沿用原规则，离线新规则不采用，两者都写出。
        frame = move(table(HAND, RAISED), 3, 12, up=True)
        frame = bright(frame, 3, 735, rest=754)
        self.assertEqual(read(frame), (HAND, RAISED))
        slot = self.report(frame)[0]['牌位'][3]
        self.assertEqual(slot['改前'], '已读出')
        self.assertEqual(slot['改后'], '已读出（离线规则不采用：牌顶与牌角位置不一致，实机未启用）')


if __name__ == '__main__':
    unittest.main()
