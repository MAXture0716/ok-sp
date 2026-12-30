"""真实画面在本地回放，仓库内只保留模板调用与区域约束测试。"""
import unittest
from src.daily_flow.modules.training_catalog import GROUPS, category, list_target


class _Frame:
    shape = (1080, 1920, 3)
    def __getitem__(self, key):
        return self
    def min(self, axis):
        return self
    def __gt__(self, value):
        return self
    def mean(self):
        return .99


class CatalogTest(unittest.TestCase):
    def test_gear_landing_needs_hud_but_no_door_text(self):
        from src.daily_flow.modules import training_targets as targets
        def read(target, landing=True, hud=True):
            return targets.recognize(None, None, lambda key, *a: hud and key == 'hud_h',
                                     target, landing=landing).page

        for target in GROUPS['行装整顿']:
            with self.subTest(target=target):
                self.assertEqual(read(target), 'gate_walk')
                self.assertEqual(read(target, landing=False), 'unknown')
                self.assertEqual(read(target, hud=False), 'unknown')
        self.assertEqual(read('燃烧实验'), 'unknown')

    def test_walking_only_looks_for_the_prompt(self):
        """起步前已经认过入口。按着 W 走时不认字，也不找别的图标，一眼才够快；左上角按键不在了就停。"""
        from types import SimpleNamespace
        from unittest.mock import Mock
        from src.daily_flow.modules import training_run as run
        read = Mock(side_effect=AssertionError('走着的时候不该认字'))
        for seen, page, detail in (({'hud_h'}, 'gate_walk', ''), ((), 'unknown', ''),
                                   ({'hud_h', 'training_start', 'training_interact'}, 'open_prompt', ''),
                                   ({'hud_h', 'training_start'}, 'unknown', '看到了开启历练，没认出交互键')):
            asked = []

            def hit(name, *area):
                asked.append(name)
                return (1, 1) if name in seen else None
            with self.subTest(seen=seen):
                view = run.recognize(None, SimpleNamespace(ocr=read), hit, False, '实战锻炼', walking=True)
                self.assertEqual((view.page, view.detail), (page, detail))
                self.assertLessEqual(set(asked), {'training_start', 'training_interact', 'training_reward_f', 'hud_h'})
        for seen, page in (({'training_interact', 'training_take'}, 'reward_prompt'), ({'training_take'}, 'unknown'),
                           ({'hud_h', 'hud_alt'}, 'reward_world'), ({'hud_h'}, 'unknown'), ({'hud_alt'}, 'unknown')):
            with self.subTest(reward=seen):
                view = run.recognize(None, SimpleNamespace(ocr=read), lambda name, *area: (1, 1) if name in seen else None,
                                     True, '实战锻炼', walking=True)
                self.assertEqual(view.page, page)

    def setUp(self):
        self.seen = {'heading': (664,239), 'catalog_active': (270,508), 'potential': (351,518)}

    def hit(self, name, x, y, r, b, threshold=.9):
        pt = self.seen.get(name.removeprefix('training_'))
        return pt if pt and x <= pt[0] < r and y <= pt[1] < b else None

    def test_all_categories_and_unknown(self):
        self.assertEqual([len(items) for items in GROUPS.values()], [3,7,4,6,1])
        for group, items in GROUPS.items():
            for item in items:
                self.assertEqual(category(item), group)
        self.assertIsNone(category('不存在'))
        for target in ('不存在', '永恒与瞬息'):
            self.assertIsNone(list_target(_Frame(), self.hit, target))

    def test_scroll_only_for_visible_last_card(self):
        read = lambda: list_target(_Frame(), self.hit, '腐化实验')
        self.assertIsNone(read())
        self.seen.update(catalog_decay=(848,739), catalog_price=(779,666), potential_go=(870,666))
        self.assertEqual(read(), ('scroll', (1160,672)))
        self.seen['catalog_decay'] = (848,662)
        self.assertIsNone(read())
        self.seen.update(catalog_price=(779,796), potential_go=(870,795))
        self.assertEqual(read(), ('list', (870,795)))
        self.seen['notice'] = (960,414)
        self.assertIsNone(read())

    def test_last_row_title_alone_requires_a_visible_template_and_safe_click(self):
        def locate(x, y):
            return list_target(_Frame(), self.hit, '腐化实验', lambda box: [('腐化实验', x, y)])

        self.assertEqual(locate(848, 739), ('scroll', (1160, 672)))
        for y in (690, 750):
            self.seen['catalog_decay'] = (848, y)
            self.assertEqual(locate(848, y), ('list', (848, y)))
        for y in (689, 751):
            self.seen['catalog_decay'] = (848, y)
            self.assertEqual(locate(848, y), ('scroll', (1160, 672)))

    def test_clipped_decay_card_only_when_template_and_label_agree(self):
        self.seen['catalog_decay'] = (848,739)
        def locate(*words):
            return list_target(_Frame(), self.hit, '腐化实验', lambda box: words)
        label = ('腐化实验',849,738)
        self.assertEqual(locate(('重力实验',849,532),label,('潜质突破材料-腐化',824,768)),
                         ('list',(848,739)))
        for words in [(), (('纯化实验',849,738),), (('腐化实验',849,533),),
                      (('腐化实验',801,739),), (label,('腐化实验',850,700))]:
            self.assertEqual(locate(*words),('scroll',(1160,672)))
        self.seen['notice'] = (960,414)
        self.assertIsNone(locate(label))

    def test_tab_selected_card_and_matching_price(self):
        read = lambda: list_target(_Frame(), self.hit, '滚石的炮火')
        self.seen.update(gear=(352,618))
        self.assertEqual(read(), ('prep', (352,618)))
        self.seen.update(catalog_active=(270,607), gear_go=(1523,836))
        self.assertIsNone(read())
        self.seen.update(catalog_stone=(1463,324), catalog_gear_price=(1342,321))
        self.assertIsNone(read())
        self.seen['catalog_gear_price'] = (1625,321)
        self.assertEqual(read(), ('list', (1523,836)))

    def test_price_and_tab_may_be_read_when_templates_miss(self):
        self.seen.update(gear=(352,618), catalog_active=(270,607), gear_go=(1523,836), catalog_stone=(1463,324))

        def listed(price, tab=(), hit_tab=True):
            if not hit_tab:
                self.seen.pop('gear', None)
            return list_target(_Frame(), self.hit, '滚石的炮火', lambda box: list(tab if box[0] == 267 else price))
        for good_price in ([('30', 1625, 321)], [('３０', 1625, 321)], [(' 30 ', 1625, 321)],
                           [('×30', 1625, 321)], [('x30', 1625, 321)], [('X30', 1625, 321)],
                           [('×', 1605, 321), ('30', 1625, 321)], [('30', 1625, 321), ('×', 1605, 321)]):
            with self.subTest(good_price=good_price):
                self.assertEqual(listed(good_price), ('list', (1523,836)))
        for price in ([], [('60', 1625, 321)], [('×60', 1625, 321)], [('3', 1625, 321)],
                      [('230', 1625, 321)], [('130', 1625, 321)], [('300', 1625, 321)], [('30/240', 1625, 321)],
                      [('30', 1610, 321), ('0', 1630, 321)], [('30', 1610, 321), ('60', 1630, 321)],
                      [('30', 1610, 321), ('30', 1630, 321)], [('×', 1605, 300), ('30', 1625, 321)]):
            with self.subTest(bad_price=price):
                self.assertIsNone(listed(price))
        # 相邻分类渗入 107px 裁区时按同行聚合，绝不拼跨行也不误点邻项。
        for good_tab in ([('行装整顿', 352, 618)], [('●行装整顿', 352, 618)],
                         [('潜质探索', 352, 552), ('行装整顿', 352, 618)],
                         [('行装', 330, 618), ('整顿', 374, 618), ('手法积累', 352, 650)]):
            with self.subTest(good_tab=good_tab):
                self.assertEqual(listed([('30', 1625, 321)], good_tab, False), ('list', (1523,836)))
        for tab in ([], [('手法积累', 352, 618)], [('行装整', 352, 618)],
                    [('潜质探索行装整顿', 352, 618)], [('行装整顿', 352, 560), ('行装整顿', 352, 618)]):
            with self.subTest(bad_tab=tab):
                self.assertIsNone(listed([('30', 1625, 321)], tab, False))

    def test_card_title_and_heading_ocr_fallback_preserve_geometry_and_safety(self):
        # 卡片标题模板漏检时按同列 OCR 补读，并保持价格坐标几何约束（80 <= point[0]-price[0] <= 104）。
        self.seen.update(potential_go=(870, 668))

        def read_grid(box):
            if box[0] == 730:
                return [('燃烧实验', 848, 327), ('·重力实验', 848, 533), ('腐化实验', 848, 739)]
            return [('×', 755, 668), ('30', 779, 668)]

        self.assertEqual(list_target(_Frame(), self.hit, '重力实验', read_grid), ('list', (870, 668)))
        # 腐化实验标题靠底触发滚动，不会盲点。
        self.assertEqual(list_target(_Frame(), self.hit, '腐化实验', read_grid), ('scroll', (1160, 672)))
        # 标价水平距离越界（870 - 760 = 110 > 104）仍拒绝。
        self.assertIsNone(list_target(_Frame(), self.hit, '重力实验',
                                      lambda box: [('重力实验', 848, 533)] if box[0] == 730 else [('×', 745, 668), ('30', 760, 668)]))

        # 行装整顿卡片标题模板漏检时同样可由 OCR 唯一确认。
        self.seen.update(gear=(352, 618), catalog_active=(270, 607), gear_go=(1523, 836), catalog_gear_price=(1625, 321))
        self.assertEqual(list_target(_Frame(), self.hit, '滚石的炮火', lambda box: [('滚石的炮火', 1463, 324)]),
                         ('list', (1523, 836)))
        self.assertIsNone(list_target(_Frame(), self.hit, '滚石的炮火', lambda box: [('督察的管制', 1463, 324)]))

        # heading 模板漏检：仅在亮底历练页签 + OCR 读到「历练」时放行；_Frame 暗底仍拦截。
        self.seen.pop('heading')
        self.assertIsNone(list_target(_Frame(), self.hit, '滚石的炮火',
                                      lambda box: [('历练', 669, 239)] if box[0] == 560 else [('滚石的炮火', 1463, 324)]))
        import numpy as np
        bright = np.full((1080, 1920, 4), 200, dtype=np.uint8)
        for heading_text in ('·历练', '历练·', '历练•'):
            self.assertEqual(list_target(bright, self.hit, '滚石的炮火',
                                         lambda box, h=heading_text: [(h, 669, 239)] if box[0] == 560 else [('滚石的炮火', 1463, 324)]),
                             ('list', (1523, 836)))
        self.assertIsNone(list_target(bright, self.hit, '滚石的炮火',
                                      lambda box: [('日常历练', 669, 239)] if box[0] == 560 else [('滚石的炮火', 1463, 324)]))

    def test_direct_visible_target_and_shifted_tabs(self):
        self.seen.update(prep_entry=(352,424), target=(656,317),
                         exercise=(656,646), route=(1524,646), catalog_active=(270,316))
        self.assertEqual(list_target(_Frame(), self.hit, '实战锻炼'), ('list',(1524,646)))
        self.seen.update(catalog_active=(270,668), prep_entry=(352,388))
        self.assertEqual(list_target(_Frame(), self.hit, '资金筹集'), ('prep',(352,388)))
