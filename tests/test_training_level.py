"""左侧等级行的合成像素与模板替身。测试不依赖任何游戏图片。"""
import unittest

from src.daily_flow.modules.training_level import level_point, read_levels

try:
    import numpy as np
except ModuleNotFoundError:
    np = None


@unittest.skipIf(np is None, '需要 NumPy')
class TrainingLevelTests(unittest.TestCase):
    def layout(self, selected, highest):
        self.frame = np.full((1080, 1920, 3), 19, dtype=np.uint8)
        self.marks = {}
        for n in range(1, 7):
            _, y = level_point(n)
            self.marks[n, 'tier'] = (216, y-1)
            if n == selected:
                self.marks[n, 'selected'] = (38, y+1)
                self.frame[y-25:y+25, 35:351] = 185
                self.frame[y-11:y+9, 60:66] = 40
                self.frame[y-12:y+11, 111:171:4] = 225
            else:
                self.marks[n, 'row'] = (42, y)
                light = 115 if n <= highest else 52
                self.frame[y-11:y+9, 60:66] = light
                self.frame[y-12:y+11, 111:171:4] = light
                if n > highest:
                    self.marks[n, 'lock'] = (330, y+2)
                    self.frame[y-7:y+11, 320:339] = 81

    def hit(self, key, x, y, r, b, threshold):
        row = round(((y+b)/2-145)/81)+1
        pos = self.marks.get((row, key.removeprefix('training_level_')))
        if pos:
            self.assertTrue(x <= pos[0] < r and y <= pos[1] < b)
        return pos

    def test_selected_and_highest_are_distinct(self):
        for selected, highest in ((1,1), (1,4), (4,4), (3,6), (6,6)):
            with self.subTest(selected=selected, highest=highest):
                self.layout(selected, highest)
                self.assertEqual(read_levels(self.frame, self.hit), (selected, highest))
        self.assertEqual(level_point(1), (210,145))
        self.assertEqual(level_point(4), (210,388))
        self.assertEqual(level_point(6), (210,550))
        for value in (0, 7, True, 1.0):
            with self.assertRaises(ValueError):
                level_point(value)

    def test_not_seeing_lock_is_not_positive_evidence(self):
        self.layout(3, 3)
        del self.marks[4, 'lock']
        y = level_point(4)[1]
        self.frame[y-16:y+17, 310:350] = 19
        self.assertIsNone(read_levels(self.frame, self.hit))
        self.layout(3, 4)
        self.marks[4, 'lock'] = (330, y+2)
        self.assertIsNone(read_levels(self.frame, self.hit))

    def test_moving_flower_needs_fixed_edge_and_full_row(self):
        self.layout(3,3)
        del self.marks[3, 'selected']
        self.marks[3, 'edge'] = (30, 308)
        self.assertEqual(read_levels(self.frame, self.hit), (3, 3))
        self.marks[3, 'lock'] = (330, 309)
        self.assertIsNone(read_levels(self.frame, self.hit))
        del self.marks[3, 'lock']
        self.frame[288:327, 44:98] = 0
        self.assertIsNone(read_levels(self.frame, self.hit))

    def test_faint_tier_on_the_selected_row_needs_its_whole_name(self):
        """选中行白字压白底，「阶」差一点没认出：整行读得一字不差才算，别的行和锁档都不靠它放行。"""
        asked = []

        def named(level):
            asked.append(level)
            return answer
        self.layout(3, 3)
        answer = True
        self.assertEqual(read_levels(self.frame, self.hit, named), (3, 3))
        self.assertEqual(asked, [])                         # 认得出「阶」就不读字
        del self.marks[3, 'tier']
        self.assertIsNone(read_levels(self.frame, self.hit))
        self.assertEqual(read_levels(self.frame, self.hit, named), (3, 3))
        self.assertEqual(asked, [3])
        answer = False
        self.assertIsNone(read_levels(self.frame, self.hit, named))
        answer = True
        self.marks[3, 'lock_selected'] = (330, 309)         # 预览锁着的档
        self.assertIsNone(read_levels(self.frame, self.hit, named))
        # 没选中的和锁着的行仍不调用 named 放行：边界锁行（4）或两行同时缺失都停止。
        asked.clear()
        self.layout(3, 3)
        del self.marks[4, 'tier']
        self.assertIsNone(read_levels(self.frame, self.hit, named))
        self.assertEqual(asked, [])
        self.layout(3, 3)
        del self.marks[2, 'tier']
        del self.marks[5, 'tier']
        self.assertIsNone(read_levels(self.frame, self.hit, named))
        self.assertEqual(asked, [])
        # 前两行均已失败时短路返回，不再对后续选中行触发 named OCR。
        asked.clear()
        self.layout(3, 3)
        for row in (1, 2, 3):
            del self.marks[row, 'tier']
        self.assertIsNone(read_levels(self.frame, self.hit, named))
        self.assertEqual(asked, [])
        for other in (2, 5):                                # 单个非边界行缺失「阶」时不借 named，由连续性决定
            self.layout(3, 3)
            del self.marks[other, 'tier']
            self.assertEqual(read_levels(self.frame, self.hit, named), (3, 3))
            self.assertEqual(asked, [])

    def test_fixed_edge_does_not_promote_ordinary_row(self):
        self.layout(3,3)
        self.marks[4, 'edge'] = (30, 389)
        self.assertEqual(read_levels(self.frame, self.hit), (3, 3))
        del self.marks[4, 'lock']
        self.assertIsNone(read_levels(self.frame, self.hit))

    def preview_locked(self, selected):
        self.layout(3, 3)
        self.frame[270:345] = self.frame[108:183]
        del self.marks[3,'selected']
        self.marks[3,'row'] = (42,307)
        _, y = level_point(selected)
        for key in ('row','tier','lock'):
            del self.marks[selected,key]
        self.marks[selected,'edge'] = (30,y)
        self.marks[selected,'tier_inverse'] = (216,y-1)
        self.marks[selected,'lock_selected'] = (330,y+2)
        self.frame[y-25:y+25, 35:351] = 186
        self.frame[y-11:y+9, 60:66] = 100
        self.frame[y-12:y+11, 111:171:4] = 114
        self.frame[y-8:y+10, 321:337] = 81

    def test_selected_locked_is_separate_from_first_lock(self):
        for selected in (4, 5, 6):
            self.preview_locked(selected)
            self.assertEqual(read_levels(self.frame, self.hit), (selected, 3))

    def test_incomplete_inverse_lock_never_unlocks(self):
        for key in ('lock_selected', 'tier_inverse', 'edge'):
            self.preview_locked(4)
            del self.marks[4,key]
            self.assertIsNone(read_levels(self.frame, self.hit))
        self.preview_locked(5)
        self.frame[452:490,317:342] = 185
        self.assertIsNone(read_levels(self.frame, self.hit))

    def test_partial_or_inconsistent_rows_stop(self):
        for missing in ((3,'selected'), (4,'tier')):        # 选中行或边界行缺失必须停止
            self.layout(3,3)
            del self.marks[missing]
            self.assertIsNone(read_levels(self.frame, self.hit))
        self.layout(3,3)
        del self.marks[2,'tier']
        del self.marks[1,'row']                             # 两行同时缺失必须停止
        self.assertIsNone(read_levels(self.frame, self.hit))
        self.layout(3,3)
        self.frame[373:408, 315:346] = 0                    # 边界锁行（4）被遮挡必须停止
        self.assertIsNone(read_levels(self.frame, self.hit))
        self.layout(3,3)
        self.frame[282:332, 179:349] = 0                    # 选中行（3）被遮挡必须停止
        self.assertIsNone(read_levels(self.frame, self.hit))
        self.assertIsNone(read_levels(self.frame[:800], self.hit))

    def test_single_non_boundary_occluded_row_recovers_without_guessing_boundary(self):
        # 单个非边界行因遮挡或噪声未过像素门，不中断识别（含 4 通道 BGRA）。
        for row in (1, 2, 5, 6):
            with self.subTest(case='layout33', row=row):
                self.layout(3, 3)
                y = level_point(row)[1]
                self.frame[y-15:y+15, 100:182] = 0
                del self.marks[row, 'row']
                self.assertEqual(read_levels(self.frame, self.hit), (3, 3))
                bgra = np.concatenate([self.frame, np.full((1080, 1920, 1), 255, np.uint8)], axis=2)
                self.assertEqual(read_levels(bgra, self.hit), (3, 3))

        # 全解锁（6 档）时非边界行（1/2/4/5）可容忍，但边界行 6 绝不降级成 5。
        for row in (1, 2, 4, 5):
            self.layout(3, 6)
            del self.marks[row, 'tier']
            self.assertEqual(read_levels(self.frame, self.hit), (3, 6))
        self.layout(3, 6)
        del self.marks[6, 'tier']
        self.assertIsNone(read_levels(self.frame, self.hit))

        # 仅 1 档解锁时，非边界锁行（3..6）可容忍，但锁边界行 2 绝不误放行。
        self.layout(1, 1)
        del self.marks[5, 'lock']
        self.assertEqual(read_levels(self.frame, self.hit), (1, 1))
        self.layout(1, 1)
        del self.marks[2, 'lock']
        self.assertIsNone(read_levels(self.frame, self.hit))

        # 最高可用档（highest=4 的第 4 行）被遮挡绝不降级成 3。
        self.layout(3, 4)
        del self.marks[4, 'tier']
        self.assertIsNone(read_levels(self.frame, self.hit))

        # 预览锁档（selected=5, highest=3）时，1/2/6 可容忍，3/4/5 必须停止。
        for row in (1, 2, 6):
            self.preview_locked(5)
            del self.marks[row, 'tier']
            self.assertEqual(read_levels(self.frame, self.hit), (5, 3))
        for row in (3, 4, 5):
            self.preview_locked(5)
            self.marks.pop((row, 'tier'), None)
            self.marks.pop((row, 'tier_inverse'), None)
            self.assertIsNone(read_levels(self.frame, self.hit))

        # 任意两行同时不可读均停止。
        self.layout(3, 3)
        del self.marks[1, 'tier']
        del self.marks[5, 'tier']
        self.assertIsNone(read_levels(self.frame, self.hit))

    def test_occluded_row_never_hides_double_highlight_or_noncontiguous_unlock(self):
        # 非边界行缺失「阶」，但带有第二处高亮（selected / edge / 亮底）时必须停止。
        self.layout(3, 3)
        del self.marks[2, 'tier']
        del self.marks[2, 'row']
        self.marks[2, 'selected'] = (38, level_point(2)[1])
        self.assertIsNone(read_levels(self.frame, self.hit))

        self.layout(3, 3)
        del self.marks[2, 'tier']
        del self.marks[2, 'row']
        self.marks[2, 'edge'] = (30, level_point(2)[1])
        self.assertIsNone(read_levels(self.frame, self.hit))

        self.layout(3, 3)
        del self.marks[2, 'tier']
        y2 = level_point(2)[1]
        self.frame[y2-15:y2+19, 263:296] = 185
        self.assertIsNone(read_levels(self.frame, self.hit))

        # 已解锁行上方（row 2）带锁标即使缺失「阶」也视为冲突。
        self.layout(3, 3)
        del self.marks[2, 'tier']
        self.marks[2, 'lock'] = (330, y2)
        self.assertIsNone(read_levels(self.frame, self.hit))

        # 锁档下方（row 5）呈完整未锁像素特征，仅缺「阶」模板时绝不跳过。
        self.layout(3, 3)
        y5 = level_point(5)[1]
        del self.marks[5, 'tier']
        del self.marks[5, 'lock']
        self.frame[y5-25:y5+25, 35:351] = 19
        self.frame[y5-11:y5+9, 60:66] = 115
        self.frame[y5-12:y5+11, 111:171:4] = 115
        self.assertIsNone(read_levels(self.frame, self.hit))

    def test_noncontiguous_unlocks_or_multiple_highlights_stop(self):
        self.layout(3,1)
        self.assertIsNone(read_levels(self.frame, self.hit))
        self.layout(1,4)
        self.frame[272:342] = self.frame[110:180]
        del self.marks[3, 'row']
        self.marks[3, 'selected'] = (38, 308)
        self.assertIsNone(read_levels(self.frame, self.hit))
