"""#193 十张牌的实机默认状态：牌位是推算的，实机画面核对前不读牌、不点击，只供离线对照。

仅合成测试，画面与替身同 tests.test_vine_ten_cards。
"""
from contextlib import redirect_stdout
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import cv2

from src.daily_flow import activities, failure
from src.daily_flow.modules import vine_recog as recog, vine_rules as rules
from tests.test_vine_discard import FEATURES, bleed_to, step, table
from tests.test_vine_duplicate import discard, play
from tests.test_vine_receipt import DISCARD_KEY
from tests.test_vine_ten_cards import EIGHT, ELEVEN, NINE, TEN, SizedTable, pick
from tools import offline_replay as replay

WAITING = '手牌 10 张的牌位还没有用实机画面核对，暂不操作'


class LiveScopeTests(unittest.TestCase):
    def test_ten_is_not_enabled(self):
        # 加入 10 之前须有真实 10/10 画面核对牌位，见 LIVE_HAND_COUNTS 的说明。
        self.assertEqual(rules.LIVE_HAND_COUNTS, (8, 9, 11))
        self.assertEqual(rules.HAND_COUNTS, (8, 9, 10, 11))

    def test_ten_is_refused_with_a_reason_even_when_every_card_reads(self):
        for frame in (table(TEN), table(TEN, (4,)), bleed_to(table(TEN), .70, 3)):
            self.assertIsNotNone(recog._scan(frame, None, 10))
            state, _ = step(frame, play(4), size='10/10')
            self.assertEqual(state, {'page': 'unknown', 'reason': WAITING, 'unsupported': True})
        self.assertFalse(activities.point_allowed('vine', 'hand', (recog.card_center_x(10, 4), 965)))
        for cards, size in ((EIGHT, ''), (NINE, '9/9'), (ELEVEN, '11/11')):
            self.assertEqual(step(table(cards), play(4), size=size)[0]['click'], (recog.card_center_x(len(cards), 4), 965))

    def explained(self, result):
        # 玩家看到的标题和建议须说明是张数未支持，不能归为等待超时或识别不清。
        cause = failure.known_cause(result)
        self.assertEqual((cause.kind, cause.reason), (failure.Kind.STOPPED, '助手暂不支持 10 张手牌，已停手'))
        self.assertEqual(cause.action, '这一局请手动打牌，手牌为 8、9 或 11 张时可以重新启动助手接着打')

    def test_loop_stops_without_input_and_says_why(self):
        t = SizedTable([TEN], {TEN: play(0)})
        result = t.run()
        self.assertEqual((t.inputs, t.decisions), ([], []))
        self.assertIn(WAITING, result)
        self.assertLess(t.clock.now, 18)
        self.explained(result)

    def test_changing_to_ten_after_a_discard_stops_and_never_resends(self):
        t = SizedTable([NINE, TEN], {NINE: discard(8), TEN: play(0)})
        result = t.run()
        self.assertEqual(t.inputs, [pick(9, 8), DISCARD_KEY])
        self.assertEqual(t.receipts, 0)
        self.assertIn(WAITING, result)
        self.assertRegex(result, '^新手牌确认超过提交后')
        self.explained(result)

    def test_one_change_enables_it(self):
        with patch.object(rules, 'LIVE_HAND_COUNTS', new=rules.HAND_COUNTS):
            t = SizedTable([TEN, EIGHT], {TEN: play(9), EIGHT: play(0)}, max_inputs=3)
            t.run()
        self.assertEqual(t.inputs[0], pick(10, 9))
        self.assertEqual(t.receipts, 1)


class OfflineTests(unittest.TestCase):
    def test_table_reads_ten_and_marks_it_offline_only(self):
        with tempfile.TemporaryDirectory() as folder:
            cv2.imwrite(str(Path(folder, '0.png')), table(TEN, (3,)))
            out = io.StringIO()
            with redirect_stdout(out):
                self.assertEqual(replay.main(['vine-table', folder, '--hand-size', '10'], features=FEATURES), 0)
        row, = json.loads(out.getvalue())['images']
        self.assertEqual(row['改后']['判定'], '牌桌已确认（仅离线，实机未启用）')
        self.assertEqual({s['改后'] for s in row['牌位']}, {'已读出（仅离线，实机未启用）'})
        self.assertEqual([s['槽'] for s in row['牌位'] if s['抬起']], [4])
        self.assertEqual((len(row['牌角位置']), row['提示']), (10, []))


if __name__ == '__main__':
    unittest.main()
