import unittest
from unittest.mock import MagicMock

from src.daily import Word
from src.daily_flow.modules.pc_ui import page
from src.daily_flow.modules.reward_ui import ROAM
from src.daily_flow.modules.roam import RoamModule, _claims, _footprint_total


def line(name, progress, reward, y, label=None):
    words = [Word(name, .34, (y-32)/1080), Word('进度'+progress, .32, (y+42)/1080),
             Word('+'+str(reward), .695, y/1080)]
    if label:
        words.append(Word(label, .80, y/1080))
    return words


class RoamClaimTest(unittest.TestCase):
    def test_total_recognizes_single_line_only_and_never_guesses_zero(self):
        task = MagicMock()
        engine = task.executor.ocr_lib.return_value
        for rows, total in (
            ([('0', .97)], 0), ([('20', .99)], 20), ([('100', 1.)], 100),
            ([], None), ([('100', .82)], None), ([('0', 1.), ('100', .99)], None),
            ([('1O0', .99)], None), ([('20/100', 1.)], None), ([('1234', 1.)], None),
        ):
            engine.ocr.return_value = [rows]
            self.assertEqual(_footprint_total(self.frame, task), total)
            engine.ocr.assert_called_with(self.frame.__getitem__.return_value, det=False)

    def setUp(self):
        self.frame = MagicMock()
        self.frame.__getitem__.return_value.mean.return_value = 190

    @staticmethod
    def hit(key, x, y, r, b, threshold):
        return next(((1543, cy) for cy in (364, 533) if y < cy < b), None)

    def test_second_claim_text_missing_keeps_both_bonuses(self):
        rows = line('累计消耗150点精力', '150/150', 60, 364, '领取')
        rows += line('释放3次绝技', '3/3', 20, 533)
        claims = _claims(self.frame, rows, self.hit)
        self.assertEqual(claims, [('累计消耗150点精力', 60, (1543, 364)), ('释放3次绝技', 20, (1543, 533))])
        entries = tuple((n, v) for n, v, _ in claims)
        initial = page(ROAM, payload=(20, entries, (20,), ()))
        multiple = page(ROAM, payload=(100, (), (100, 80, 60, 40, 20), ()))
        single = page(ROAM, payload=(80, entries[1:], (80, 60, 40, 20), ()))
        wrong = page(ROAM, payload=(80, ((entries[0][0], 20), entries[1]), (80, 60, 40, 20), ()))
        self.assertTrue(RoamModule.verified(initial, multiple))
        self.assertTrue(RoamModule.verified(initial, single))
        self.assertFalse(RoamModule.verified(initial, wrong))

    def test_line_left_of_the_points_is_not_part_of_the_number(self):
        for text, claims in (('-+20', [('登录游戏', 20, (1543, 364))]), ('-20', None), ('--+20', None)):
            rows = line('登录游戏', '1/1', 20, 364, '领取')
            rows[2] = Word(text, rows[2].x, rows[2].y)
            self.assertEqual(_claims(self.frame, rows, self.hit), claims, text)

    def test_uncertain_button_or_progress_has_no_target(self):
        for words in (line('登录游戏', '0/1', 20, 364),
                      line('登录游戏', '1/1', 20, 364, '前往'),
                      line('登录游戏', '1/1', 0, 364),
                      line('登录游戏', '1/1', 20, 364)[1:]):
            self.assertIsNone(_claims(self.frame, words, self.hit))
        ready = line('登录游戏', '1/1', 20, 364, '领取')
        self.assertIsNone(_claims(self.frame, ready, lambda *a, **kw: None))
        self.frame.__getitem__.return_value.mean.return_value = 93
        self.assertIsNone(_claims(self.frame, ready, self.hit))

    def test_total_strips_outer_whitespace_and_handles_empty_ocr_safely(self):
        task = MagicMock()
        engine = task.executor.ocr_lib.return_value
        for raw, total in (
            ([[(' 0 ', .97)]], 0), ([[('20\n', .99)]], 20), ([[(' 100\t', 1.)]], 100),
            ([], None), (None, None), ([None], None), ([[]], None),
            ([[('', 1.)]], None), ([[('   ', 1.)]], None), ([[('+20', 1.)]], None),
            ([[('-20', 1.)]], None), ([[('2 0', 1.)]], None), ([[('20.0', 1.)]], None),
            ([[('²⁰', 1.)]], None), ([[('٢٠', 1.)]], None), ([[('100', .89)]], None),
        ):
            engine.ocr.return_value = raw
            self.assertEqual(_footprint_total(self.frame, task), total, raw)

    def test_grey_tick_claimed_rows_accepted_without_text_and_gradients_rejected(self):
        import numpy as np
        from src.daily_flow.modules import roam_list, roam_reader
        self.assertIs(roam_list._tick, roam_reader._tick)

        def tick_frame(y, *, bright_btn=False, icon_red=90):
            frame = np.zeros((1080, 1920, 3), dtype=np.uint8)
            for x, dy in ((1480, 20), (1510, 40), (1570, 0), (1600, -30)):
                frame[y+dy-3:y+dy+4, x-3:x+4] = 60
            if bright_btn:
                frame[y-13:y+14, 1488:1503] = 200
            if icon_red:
                frame[y-25:y+25, 1250, 2] = icon_red
            return frame

        no_hit = lambda *a, **kw: None
        claimed_rows = line('登录游戏', '1/1', 20, 364)
        self.assertEqual(_claims(tick_frame(364), claimed_rows, no_hit), [])
        self.assertIsNone(_claims(tick_frame(364, icon_red=0), claimed_rows, no_hit))
        for center, height, expected in ((364, 49, None), (364, 64, []), (364, 65, None), (533, 59, None)):
            frame = tick_frame(364, icon_red=0)
            top = center-height//2
            frame[top:top+height, 1250, 2] = 90
            self.assertEqual(_claims(frame, claimed_rows, no_hit), expected, (center, height))
        # 按钮区域仍亮着、足迹图标仍亮着（未领取）或存在其他可领模板命中，不能当作已领。
        self.assertIsNone(_claims(tick_frame(364, bright_btn=True), claimed_rows, no_hit))
        self.assertIsNone(_claims(tick_frame(364, icon_red=255), claimed_rows, no_hit))
        self.assertIsNone(_claims(tick_frame(364), claimed_rows, self.hit))
        # 垂直亮度渐变会让 _tick 为真，缺少足迹图标时不能推断已领取。
        gradient = np.broadcast_to(np.clip(np.arange(1080, dtype=np.float32) * .25, 0, 255).astype(np.uint8)[:, None, None],
                                   (1080, 1920, 3)).copy()
        for bad in (claimed_rows, line('登录游戏', '0/1', 20, 364),
                    line('登录游戏', '1/1', 20, 364, '前往'),
                    line('登录游戏', '1/1', 20, 364, '领取'),
                    line('登录游戏', '1/1', 0, 364),
                    line('登录游戏', '1/1', 20, 364)[1:],
                    line('登录游戏', '1/1', 20, 310)):
            self.assertIsNone(_claims(gradient, bad, no_hit), bad)

    def test_full_progress_on_gradient_cannot_confirm_a_claim_at_100(self):
        import numpy as np
        from src.daily import TIERS, _list_tasks
        from src.daily_flow.modules.roam_reader import _tick_marks

        grey = np.clip(np.arange(1080)*.25, 0, 255).astype(np.uint8)
        frame = np.broadcast_to(grey[:, None, None], (1080, 1920, 3))
        words = line('登录游戏', '1/1', 20, 364)
        marks = _tick_marks(frame, words)
        before = page(ROAM, payload=(100, (('登录游戏', 20),), (), TIERS, ()))
        after = page(ROAM, payload=(100, (), (), TIERS, tuple(_list_tasks(words, marks))))
        self.assertFalse(RoamModule.verified(before, after))
        self.assertEqual(marks, [])

    def test_read_roam_isolates_single_unreached_locked_box_and_keeps_redlines(self):
        import numpy as np
        from types import SimpleNamespace
        from src.daily import DONE
        from src.daily_flow.modules.roam_reader import read_roam

        tier_y = {100: 342, 80: 429, 60: 515, 40: 601, 20: 688}

        def make_frame(total, done=(), *, channels=3, claim_y=364, grey_tick_y=None):
            frame = np.zeros((1080, 1920, channels), dtype=np.uint8)
            if claim_y is not None:
                frame[claim_y-13:claim_y+14, 1488:1503, :3] = 200
            if grey_tick_y is not None:
                frame[grey_tick_y-29:grey_tick_y+30, 1250, 2] = 90
                for x, dy in ((1480, 20), (1510, 40), (1570, 0), (1600, -30)):
                    frame[grey_tick_y+dy-3:grey_tick_y+dy+4, x-3:x+4, :3] = 60
            for level, y in tier_y.items():
                if level <= total and level not in done:
                    frame[y-19:y+19, 309:347, :3] = 200
                    frame[y-29:y-13, 344:360, :3] = (30, 30, 230)
            return frame

        def make_task(total, raw_words):
            task = MagicMock()
            task.executor.ocr_lib.return_value.ocr.return_value = [[(f' {total} ', .99)]]

            def ocr(frame, **_):
                h, w = frame.shape[:2]
                return [SimpleNamespace(name=t, x=(x-516)/1129*w-5, y=(cy-285)/581*h-5, width=10, height=10)
                        for t, x, cy in raw_words]
            task.ocr.side_effect = ocr
            return task

        def make_hit(total, done=(), *, miss_locked=(), miss_ready=(), claim_y=364):
            def hit(name, x, y, r, b, threshold=.8):
                if name == 'roam_claim':
                    return (1542, claim_y) if claim_y is not None and y < claim_y < b else None
                level = next(lvl for lvl, cy in tier_y.items() if y < cy < b)
                if level in done:
                    return (328, tier_y[level]) if name == 'gift_done' else None
                if level <= total:
                    if level in miss_ready:
                        return None
                    return (328, tier_y[level]) if name == 'gift' else None
                if level in miss_locked:
                    return None
                return (328, tier_y[level]) if name == 'gift_locked' else None
            return hit

        claim_words = [('登录游戏', 650, 332), ('进度1/1', 615, 406), ('+20', 1335, 364), ('领取', 1542, 364)]
        # 1. 单个未达标锁定礼盒漏模板：仍可确认页面并正常交付可领任务行（含 4 通道 BGRA 画面）。
        view = read_roam(make_frame(40, done=(20,), channels=4), make_task(40, claim_words),
                         make_hit(40, done=(20,), miss_locked=(100,)))
        self.assertEqual(view.page, ROAM)
        self.assertEqual(view.payload, (40, (('登录游戏', 20),), (40,), (20,)))

        # 2. >=2 个未达标锁定礼盒漏模板：按页面异常/遮挡拒绝，绝不放行。
        bad = read_roam(make_frame(40, done=(20,)), make_task(40, claim_words),
                        make_hit(40, done=(20,), miss_locked=(100, 80)))
        self.assertNotEqual(bad.page, ROAM)

        # 3. 已达标档位（level <= total）状态未确认：绝不放行（保住 _tiers_legal 和 RoamReview 红线）。
        bad_reached = read_roam(make_frame(40, done=(20,)), make_task(40, claim_words),
                                make_hit(40, done=(20,), miss_ready=(40,)))
        self.assertNotEqual(bad_reached.page, ROAM)

        # 4. 首屏全为无文字灰勾已领行：read_roam 识别为 DONE，不卡 uncertain，且单帧只算一次灰勾。
        from unittest.mock import patch
        from src.daily_flow.modules import roam_reader
        done_words = [('登录游戏', 650, 332), ('进度1/1', 615, 406), ('+20', 1335, 364)]
        with patch.object(roam_reader, '_tick_marks', wraps=roam_reader._tick_marks) as tick_spy:
            done_view = read_roam(make_frame(40, done=(40, 20), claim_y=None, grey_tick_y=364),
                                  make_task(40, done_words), make_hit(40, done=(40, 20), claim_y=None))
        self.assertEqual(done_view.page, ROAM)
        self.assertEqual(done_view.payload, (40, (), (), (40, 20)))
        self.assertEqual(done_view.listing[0].state, DONE)
        self.assertEqual(tick_spy.call_count, 1)
