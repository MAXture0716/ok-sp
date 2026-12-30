"""桌边服务交易测试。只用模拟点击和独立临时记录。"""
from collections import Counter
from contextlib import contextmanager
import gc
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
import weakref
from unittest.mock import Mock, patch

from src.daily_flow.journal import ActionJournal
from src.daily_flow.modules.vine_plan import Strategy
from src.daily_flow.vine_engine import es_value


class VineShopTest(unittest.TestCase):
    def setUp(self):
        from src.daily_flow.modules import vine_shop
        self.shop = vine_shop
        root = TemporaryDirectory()
        self.addCleanup(root.cleanup)
        self.journal = ActionJournal(Path(root.name)/'action.json', Path(root.name)/'estate.txt').vine_shop()
        self.task = SimpleNamespace(config={vine_shop.OPTION: True}, sleep=Mock(),
                                    ocr=Mock(return_value=[]), info_set=Mock())
        self.native = Mock()
        self.lease = SimpleNamespace(assert_valid=Mock())
        self.frame = SimpleNamespace(shape=(1080,1920,3))
        self.marks = {'vine_shop','vine_refresh','vine_next','vine_shop_ledger'}
        self.enterContext(patch.object(vine_shop, '_lit', new=lambda *a: True))
        self.enterContext(patch.object(vine_shop, 'stock', new=lambda *a: None))
        self.banner = ()
        self.balance = 30
        self.price = ('3','购买')
        self.label = ('同心拉格','提升同族等级,+15传闻+3可信度')
        self.refusal = ''
        self.static_refusal = ''
        self.enterContext(patch.object(vine_shop, '_read', side_effect=self.ocr))
        self.extra_offers = self.enterContext(patch.object(vine_shop, '_extra_offers', return_value=()))
        self.owned_count = self.enterContext(patch.object(vine_shop, '_owned_count', return_value=None))
        self.full_notice = self.enterContext(patch.object(vine_shop, '_full_notice', return_value=False))

    def ocr(self, frame, task, x, y, r, b):
        if x == 331:
            return (str(self.balance),)
        if x == 821:
            return self.price
        if x == 589:
            return self.label
        return self.banner

    def hit(self, name, x, y, r, b, threshold=.9):
        if name == 'vine_notice':
            return (960,410) if self.phase == 'notice' else None
        if self.phase == 'banner':
            return None
        if name in self.marks:
            return (1,1)
        if self.phase == 'empty':
            return (x+100,623) if name=='vine_shop_empty' and (x,y) in ((592,522),(1132,522)) else None
        return {('vine_shop_flush',582,492):(740,542), ('vine_shop_cost3',786,672):(823,697),
                ('vine_shop_buy',851,672):(894,697)}.get((name,x,y))

    def run_shop(self, *events, **kwargs):
        stream = iter(events)
        def read():
            # 剧本结束后余额看不清，不能凭空补一笔扣到 27 的回执。
            self.phase, value = next(stream, ('empty', None))
            self.task.ocr.return_value = ([SimpleNamespace(name=self.refusal)]
                                          if self.phase in ('notice','toast') else [])
            if self.static_refusal:
                self.task.ocr.return_value.append(SimpleNamespace(name=self.static_refusal))
            if self.phase=='banner':
                self.banner = value
            else:
                self.balance = value
            return self.frame, self.hit
        return self.shop.handle_shop(self.task,self.native,self.lease,self.journal,read,lambda:None, **kwargs)

    def test_incomplete_banner_adds_one_upgrade_to_known_values(self):
        for banner in ((), ('同族4级','95','15'), ('同族5级','110','18')):
            with self.subTest(banner=banner):
                strategy = Strategy()
                strategy.latest_levels = {'同族': (65, 9)}
                frames = [('banner', banner)] if banner else []
                updated = self.run_shop(('offer',30),('offer',30), *frames,
                                        ('empty',27),('empty',27), strategy=strategy)
                self.assertEqual(updated, {'同族': (80, 12)})
                self.assertEqual(strategy.latest_levels, updated)

    def test_complete_banner_corrects_an_earlier_estimate(self):
        strategy = Strategy()
        saved = []
        updated = self.run_shop(('offer',30),('offer',30),('empty',27),('empty',27),
                                ('offer',27),('offer',27),('banner',('同族4级','95','15')),
                                ('banner',('同族5级','110','18')),('empty',24),('empty',24),
                                strategy=strategy, on_verified=lambda: saved.append(dict(strategy.latest_levels)))
        self.assertEqual(saved, [{'同族': (65, 9)}, {'同族': (110, 18)}])
        self.assertEqual(updated, {'同族': (110, 18)})
        self.assertEqual(strategy.latest_levels, updated)
        self.assertEqual(self.native.click_client.call_count, 2)

    def test_next_lager_valuation_includes_missed_upgrade(self):
        strategy = Strategy()
        self.run_shop(('offer',30),('offer',30),('empty',27),('empty',27), strategy=strategy)
        state = dict(knowers=[], slots=5, levels=strategy.latest_levels)
        shop = es_value.ValueShop(state, strategy.money, 8, es_value.TARGETS)
        _, _, _, after, _, _ = next(shop.candidates([dict(name='同心拉格', price=3)]))
        self.assertEqual(after['levels']['同族'], [80, 12])

    def test_without_strategy_keeps_both_upgrades_when_second_banner_is_missing(self):
        updated = self.run_shop(('offer',6),('offer',6),('banner',('同族3级','80','12')),
                                ('banner',('同族4级','95','15')),('offer',3),('offer',3),
                                ('offer',3),('offer',3),('empty',0),('empty',0))
        self.assertEqual(updated, {'同族': (110, 18)})
        self.assertEqual(self.native.click_client.call_count, 2)

    def test_without_strategy_uses_previous_visit_and_returns_only_this_visit(self):
        levels = {'同族': (65, 9), '成对': (45, 4)}
        updated = self.run_shop(('offer',3),('offer',3),('empty',0),('empty',0), levels=levels)
        self.assertEqual(updated, {'同族': (80, 12)})
        self.assertEqual(levels, {'同族': (80, 12), '成对': (45, 4)})

    def test_missed_banner_needs_matching_lager_name_kind_and_delta(self):
        self.price = ('4','购买')
        for name, kind, delta, expected in (
                ('烟熏拉格', '三二互证', (25, 3), {'三二互证': (85, 9)}),
                ('双料拉格', '双发', (20, 2), {'双发': (60, 4)}),
                ('未知拉格', '双发', (20, 2), {}),
                ('双料拉格', '双发', (20, 3), {}),
                ('双料拉格', '三方', (20, 2), {})):
            with self.subTest(name=name, kind=kind, delta=delta):
                self.extra_offers.return_value = (self.shop.Offer(kind, delta, 3, (0,222), (894,697), name=name),)
                updated = self.run_shop(('offer',3),('offer',3),('empty',0),('empty',0))
                self.assertEqual(updated, expected)

    def test_verified_upgrade_single_submission(self):
        def click(key, point, guard):
            guard()
            self.assertTrue(self.journal.has_pending())
            self.assertEqual((key,point),('vine_upgrade',(894,697)))
        self.native.click_client.side_effect = click
        self.assertEqual(self.run_shop(('offer',30),('offer',30),('banner',('同族1级','50','6')),
                                      ('banner',('同族2级','65','9')),('empty',27),('empty',27)),
                         {'同族':(65,9)})
        self.native.click_client.assert_called_once()
        self.assertFalse(self.journal.has_pending())

    def test_unauthorized_low_clues_wrong_card_price_or_missing_ledger_skips(self):
        self.task.config.clear()
        self.assertEqual(self.run_shop(('offer',30),('offer',30)),{})
        self.task.config[self.shop.OPTION]=True
        self.assertEqual(self.run_shop(('offer',2),('offer',2)),{})
        self.assertEqual(self.run_shop(('offer',30),('offer',27)),{})
        self.price=('4','购买')
        self.assertEqual(self.run_shop(('offer',30),('offer',30)),{})
        self.price=('3','购买')
        self.label=('衰变','摧毁最多2张选定传闻')
        self.assertEqual(self.run_shop(('offer',30),('offer',30)),{})
        self.marks.remove('vine_shop_ledger')
        self.assertEqual(self.run_shop(('offer',30),('offer',30)),{})
        self.native.click_client.assert_not_called()
        self.assertFalse(self.journal.has_pending())

    def test_wrong_card_animation_blocks_retry(self):
        with self.assertRaisesRegex(RuntimeError, '不重试'):
            self.run_shop(('offer',30),('offer',30),('banner',('四家族2级','120','12')))
        self.assertTrue(self.journal.has_pending())
        with self.assertRaises(RuntimeError):
            self.run_shop(('offer',30),('offer',30))
        self.native.click_client.assert_called_once()

    def test_slow_banner_then_two_empty_frames_confirm_one_purchase(self):
        frames = [('banner', ('同族1级', '50', '6'))] * 110
        updated = self.run_shop(('offer',30), ('offer',30), *frames, ('empty',27), ('empty',27))
        self.assertEqual(updated, {'同族': (65, 9)})
        self.native.click_client.assert_called_once()
        self.assertFalse(self.journal.has_pending())

    def test_animation_without_expected_clue_delta_is_not_success(self):
        with self.assertRaisesRegex(RuntimeError, '不重试'):
            self.run_shop(('offer',27),('offer',27),('banner',('同族1级','50','6')),
                          ('banner',('同族2级','65','9')))
        self.assertTrue(self.journal.has_pending())
        self.native.click_client.assert_called_once()

    def test_old_level_two_with_product_still_present_cannot_confirm_new_upgrade(self):
        with self.assertRaisesRegex(RuntimeError, '不重试'):
            self.run_shop(('offer',30),('offer',30),('banner',('同族2级','65','9')),
                          *([('offer',27)]*60))
        self.assertTrue(self.journal.has_pending())
        self.native.click_client.assert_called_once()

    def test_refused_cap_waits_for_same_shop_without_debit_and_skips(self):
        # 通用文案合成测试，不代表已从实机确认提示原文。
        self.refusal = '购买次数已达上限，无法购买'
        strategy = Strategy()
        strategy.latest_levels = {'同族': (65, 9)}
        self.assertEqual(self.run_shop(('offer',30),('offer',30),('notice',30),
                                       ('offer',30),('offer',30), strategy=strategy), {})
        self.assertEqual(strategy.latest_levels, {'同族': (65, 9)})
        self.native.click_client.assert_called_once()
        self.assertFalse(self.journal.has_pending())
        self.task.info_set.assert_any_call('本局升级', '同族 已达上限或不可购买，继续其他商品')

    def test_refusal_with_debit_or_missing_return_keeps_pending(self):
        self.refusal = '无法购买'
        with self.assertRaisesRegex(RuntimeError, '不重试'):
            self.run_shop(('offer',30),('offer',30),('notice',27),
                          ('offer',30),('offer',30))
        self.assertTrue(self.journal.has_pending())
        self.native.click_client.assert_called_once()

    def test_cap_toast_without_notice_template_must_disappear(self):
        self.refusal = '无法购买'
        self.assertEqual(self.run_shop(('offer',30),('offer',30),('toast',30),
                                       ('toast',30),('offer',30),('offer',30)), {})
        self.native.click_client.assert_called_once()
        self.assertFalse(self.journal.has_pending())

    def test_persistent_refusal_dialog_is_not_blindly_dismissed(self):
        self.refusal = '等级已满'
        with self.assertRaisesRegex(RuntimeError, '不重试'):
            self.run_shop(('offer',30),('offer',30),*([('notice',30)]*60))
        self.assertTrue(self.journal.has_pending())
        self.native.click_client.assert_called_once()

    def test_unchanged_balance_with_unreadable_stock_is_not_receipt(self):
        with self.assertRaisesRegex(RuntimeError, '不重试'):
            self.run_shop(('offer',30),('offer',30),*([('offer',30)]*60))
        self.assertTrue(self.journal.has_pending())

    def test_preexisting_refusal_text_is_not_new_purchase_receipt(self):
        self.static_refusal = '无法购买'
        with self.assertRaisesRegex(RuntimeError, '不重试'):
            self.run_shop(('offer',30),('offer',30),*([('offer',30)]*60))
        self.assertTrue(self.journal.has_pending())
        self.native.click_client.assert_called_once()

    def test_new_refusal_is_distinct_from_static_other_product_text(self):
        self.static_refusal = '无法购买'
        self.refusal = '购买次数已达上限'
        self.assertEqual(self.run_shop(('offer',30),('offer',30),('notice',30),
                                       ('offer',30),('offer',30)), {})
        self.assertFalse(self.journal.has_pending())

    def test_missing_ocr_name_is_ignored(self):
        self.task.ocr.return_value = [SimpleNamespace(name=None), SimpleNamespace(), None]
        self.assertEqual(self.shop._refusal(self.frame,self.task), '')

    def test_generic_prompt_or_question_is_not_refusal(self):
        for text in ('提示', '购买成功', '是否确认购买？', '是否无法购买', '等级尚未达到上限'):
            self.task.ocr.return_value = [SimpleNamespace(name=text)]
            self.assertEqual(self.shop._refusal(self.frame,self.task), '', text)

    def test_same_offer_can_be_bought_twice_with_each_debit_verified(self):
        self.assertEqual(self.run_shop(
            ('offer',6),('offer',6),('banner',('同族1级','50','6')),
            ('banner',('同族2级','65','9')),('offer',3),('offer',3),
            ('offer',3),('offer',3),('banner',('同族2级','65','9')),
            ('banner',('同族3级','80','12')),('empty',0),('empty',0)), {'同族':(80,12)})
        self.assertEqual(self.native.click_client.call_count, 2)
        self.assertFalse(self.journal.has_pending())

    def test_complete_upgrade_with_unaffordable_copy_in_same_slot(self):
        def offers(frame, task, hit, clues, **kw):
            if clues >= 3 and self.phase == 'offer':
                return (self.shop.Offer('同族', (15, 3), clues, (0, 222), (894, 697),
                                        name=self.label[0], description=self.label[1]),)
            return ()

        self.extra_offers.side_effect = offers
        result = self.run_shop(('offer', 4), ('offer', 4), ('banner', ('同族1级', '50', '6')),
                               ('banner', ('同族2级', '65', '9')), *([('offer', 1)]*7))
        self.assertEqual(result, {'同族': (65, 9)})
        self.native.click_client.assert_called_once()
        self.assertFalse(self.journal.has_pending())

    def test_missed_banner_and_temporary_empty_scan_continue_to_next_purchase(self):
        # 第一格从 24 扣到 21，升级动画漏读。随后几帧按钮抖动、商品暂时漏识别。
        def extra(frame, task, hit, clues, **kwargs):
            if self.phase not in ('second', 'hover'):
                return ()
            x = 1432 if self.phase == 'second' else 1434
            return (self.shop.Offer('三方',(20,2),clues,(540,222),(x,697)),)
        self.extra_offers.side_effect = extra
        original_hit = self.hit
        def hit(name, *args, **kwargs):
            if self.phase in ('second','hover') and name == 'vine_shop_flush':
                return None
            return original_hit(name, *args, **kwargs)
        self.hit = hit
        levels = self.run_shop(('offer',24),('offer',24),('empty',21),('empty',21),
                               ('empty',21),('second',21),('empty',21),('second',21),('hover',21),
                               ('banner',('三方1级','40','3')),('banner',('三方2级','60','5')),
                               ('empty',18),('empty',18))
        self.assertEqual(levels, {'同族':(65,9), '三方':(60,5)})
        self.assertFalse(self.journal.has_pending())
        self.assertEqual([c.args[1] for c in self.native.click_client.call_args_list],
                         [(894,697), (1434,697)])

    def test_missing_animation_does_not_allow_wrong_debit_or_one_empty_frame(self):
        strategy = Strategy()
        with self.assertRaisesRegex(RuntimeError, '不重试'):
            self.run_shop(('offer',24),('offer',24),('empty',21),*([('empty',20)]*59), strategy=strategy)
        self.assertEqual(strategy.latest_levels, {})
        self.assertTrue(self.journal.has_pending())
        self.native.click_client.assert_called_once()

    def test_shop_continues_through_remaining_white_and_red_stock(self):
        # 截图：双料拉格买完后还有奸细、衰变、生息。三个库存商品分别核对入库。
        stock = [('奸细', 8, 'white', (0,0), 0), ('衰变', 3, 'red', (540,0), 0),
                 ('生息', 2, 'red', (540,222), 1)]
        points = [(894,475), (1432,475), (1432,697)]
        def offers(frame, task, hit, clues, **kw):
            first = {21:0, 13:1, 10:2}.get(clues, 3)
            return tuple(self.shop.Offer(name, (0,0), clues, slot, points[i], price, color, name, n)
                         for i,(name,price,color,slot,n) in enumerate(stock) if i >= first)
        self.extra_offers.side_effect = offers
        self.owned_count.side_effect = lambda f,t,color: {13:1, 10:1, 8:2}.get(self.balance)
        original_hit = self.hit
        def hit(name, x, y, *args, **kwargs):
            if name == 'vine_shop_empty' and self.phase == 'empty':
                slot = {21:(0,222),13:(0,0),10:(540,0),8:(540,222)}.get(self.balance)
                return (x+100,y+100) if slot == (x-592,y-300) else None
            return original_hit(name, x, y, *args, **kwargs)
        self.hit = hit
        self.run_shop(*([('offer',24)]*2 + [('empty',21)]*4 + [('empty',13)]*4
                        + [('empty',10)]*4 + [('empty',8)]*7))
        self.assertEqual([c.args[1] for c in self.native.click_client.call_args_list],
                         [(894,697), *points])
        self.assertFalse(self.journal.has_pending())

    def test_second_purchase_with_unverified_debit_keeps_pending(self):
        with self.assertRaisesRegex(RuntimeError, '不重试'):
            self.run_shop(('offer',6),('offer',6),('banner',('同族1级','50','6')),
                          ('banner',('同族2级','65','9')),('offer',3),('offer',3),
                          ('offer',3),('offer',3),('banner',('同族2级','65','9')),
                          ('banner',('同族3级','80','12')),('empty',1),('empty',1))
        self.assertEqual(self.native.click_client.call_count, 2)
        self.assertTrue(self.journal.has_pending())

    def test_cap_skips_only_that_product_then_upgrades_other_offer(self):
        def extra(frame, task, hit, clues, **kwargs):
            if self.phase == 'empty':
                return ()
            return (self.shop.Offer('三方',(20,2),clues,(540,222),(1434,697)),)
        self.extra_offers.side_effect = extra
        self.refusal = '无法购买'
        self.assertEqual(self.run_shop(
            ('offer',3),('offer',3),('notice',3),('offer',3),('offer',3),
            ('offer',3),('offer',3),('banner',('三方1级','30','3')),
            ('banner',('三方2级','50','5')),('empty',0),('empty',0)), {'三方':(50,5)})
        self.assertEqual(self.native.click_client.call_count, 2)
        self.assertFalse(self.journal.has_pending())

    def test_one_clue_can_buy_one_point_inventory_good(self):
        self.extra_offers.side_effect = lambda frame,task,hit,clues,**kw: (
            () if self.phase=='empty' else
            (self.shop.Offer('献礼',(0,0),clues,(0,222),(894,697),
                             price=1, category='red', owned=1),))
        self.owned_count.return_value = 2
        self.assertEqual(self.run_shop(('offer',1),('offer',1),('empty',0),('empty',0)), {})
        self.native.click_client.assert_called_once()
        self.assertFalse(self.journal.has_pending())

    def test_inventory_purchase_requires_count_increment(self):
        self.extra_offers.side_effect = lambda frame,task,hit,clues,**kw: (
            () if self.phase=='empty' else
            (self.shop.Offer('献礼',(0,0),clues,(0,222),(894,697),
                             price=1, category='red', owned=1),))
        self.owned_count.return_value = 1
        with self.assertRaisesRegex(RuntimeError, '不重试'):
            self.run_shop(('offer',1),('offer',1),*([('empty',0)]*60))
        self.native.click_client.assert_called_once()
        self.assertTrue(self.journal.has_pending())

    def test_already_full_inventory_notice_skips_before_click(self):
        self.extra_offers.side_effect = lambda frame,task,hit,clues,**kw: (
            self.shop.Offer('献礼',(0,0),clues,(0,222),(894,697),
                             price=1, category='red', owned=1),)
        self.full_notice.return_value = True
        self.assertEqual(self.run_shop(('offer',1),('offer',1)), {})
        self.native.click_client.assert_not_called()
        self.assertFalse(self.journal.has_pending())

    def test_privilege_sets_nine_only_after_verified_inventory_receipt(self):
        self.price = ('4','购买')
        self.extra_offers.side_effect = lambda frame,task,hit,clues,**kw: (
            () if self.phase=='empty' else
            (self.shop.Offer('特权',(0,0),clues,(0,222),(894,697),
                             price=7, category='white', owned=3, effect='hand_limit'),))
        self.owned_count.return_value = 4
        self.task.vine_hand_count = 8
        self.assertEqual(self.run_shop(('offer',7),('offer',7),('empty',0),('empty',0)), {})
        self.native.click_client.assert_called_once()
        self.assertEqual(self.task.vine_hand_count, 9)
        self.assertFalse(self.journal.has_pending())

    def test_empty_slot_uses_4k_threshold(self):
        seen = {}

        def hit(name, x, y, r, b, threshold=.9):
            seen[name] = threshold
            if name == 'vine_notice':
                return None
            if name in self.marks:
                return (1, 1)
            if self.phase == 'empty' and name == 'vine_shop_empty' and (x, y) in ((592, 522), (1132, 522)):
                return (x + 100, 623) if threshold <= .78 else None
            if name == 'vine_shop_buy' and self.phase == 'empty':
                return None
            return {('vine_shop_flush', 582, 492): (740, 542), ('vine_shop_cost3', 786, 672): (823, 697),
                    ('vine_shop_buy', 851, 672): (894, 697)}.get((name, x, y))

        self.phase = 'offer'
        self.assertTrue(self.shop._shop(self.frame, hit))
        self.assertFalse(self.shop._shop(self.frame, lambda name, *a, **kw: None if name == 'vine_shop' else hit(name, *a, **kw)))

        offer = self.shop.Offer('同族', (15, 3), 30, (0, 222), (894, 697), name='同心拉格')
        stream = iter([('empty', 27), ('empty', 27)])

        def read():
            self.phase, self.balance = next(stream)
            return self.frame, hit

        bought, updated = self.shop._buy_one(self.task, self.native, self.lease, self.journal, read, lambda: None, offer, set())
        self.assertTrue(bought)
        self.assertEqual(updated, {'同族': (65, 9)})
        self.assertEqual(seen.get('vine_shop_empty'), .78)
        self.native.click_client.assert_called_once()


class VineShopSameFrameCacheTest(unittest.TestCase):
    def setUp(self):
        from src.daily_flow.modules import vine_shop, vine_shop_goods
        self.shop, self.goods = vine_shop, vine_shop_goods
        self.active = vine_shop._frame_cache
        self.assertIsNone(self.active.get())
        self.addCleanup(vine_shop._clear_cache)

    @contextmanager
    def scene(self, sale=False):
        # 复用换货测试的按钮、账本图标、悬停复核和临时交易日志。
        from tests.test_vine_refresh import EsShopTests, ShopCase
        case = EsShopTests() if sale else ShopCase()
        try:
            case.setUp()
            case.enterContext(patch.object(self.goods, 'source_size', return_value=(1920, 1080)))
            if sale:
                case.full_shop()
            else:
                case.names = ['同心拉格', '特权', '印章', '']
                case.task.vine_hand_count = 8
                case.task.ocr = lambda **kw: []
                case.task.config[self.shop.REFRESH_OPTION] = False
                for (x, y), color in zip(self.goods.SLOTS, ((30, 140, 170), 180, (50, 40, 150))):
                    case.frame[290+y:470+y, 449+x:463+x] = color
            case.calls = Counter()
            case.epoch = 0

            def words(frame, task, *box):
                case.calls[case.epoch, 'ocr', box] += 1
                if not sale:
                    if box[0] == 246:
                        return ('知情者1/5',)
                    if box[0] == 1534:
                        return ('火漆印章1/2',)
                    for name, (x, y) in zip(case.names, self.goods.SLOTS):
                        if box[:2] == (821+x, 460+y):
                            return ('7' if name == '特权' else '3', '购买')
                        if box[:2] == (589+x, 285+y):
                            return name, {'同心拉格': '提升同族等级,+15传闻+3可信度',
                                          '特权': '手牌上限+1', '印章': '花色效果'}.get(name, '')
                return case.words(frame, task, *box)

            def hit(key, x, y, r, b, **kw):
                case.calls[case.epoch, key, (x, y, r, b), tuple(sorted(kw.items()))] += 1
                for name, (dx, dy) in zip(case.names, self.goods.SLOTS):
                    if name == '同心拉格':
                        if key == 'vine_shop_flush' and (x, y) == (582+dx, 270+dy):
                            return 740+dx, 320+dy
                        if key == 'vine_shop_cost3' and (x, y) == (786+dx, 450+dy):
                            return 823+dx, 475+dy
                return case.hit(key, x, y, r, b, **kw)

            def read():
                self.assertIsNone(self.active.get())
                case.epoch += 1
                return case.frame, hit

            for module in (self.shop, self.goods):
                case.enterContext(patch.object(module, '_read', new=words))
            case.read = read
            yield case
        finally:
            case.doCleanups()

    def test_four_slots_reuse_only_primitives(self):
        import cv2
        shop = self.shop
        with self.scene() as case, patch.object(cv2, 'matchTemplate', wraps=cv2.matchTemplate) as match:
            frame, hit = shop._ShopRead(case.read)()
            task = case.task
            with patch.object(shop, '_extra_offers', wraps=shop._extra_offers) as extra:
                normal = shop._all_offers(frame, task, hit)
                full = shop._all_offers(frame, task, hit, include_full=True)
                self.assertEqual([o.category for o in normal], ['upgrade', 'white', 'red'])
                self.assertEqual(normal, full)
                self.assertEqual(extra.call_count, 2)
                self.assertEqual(shop._offer(frame, task, hit, {(normal[0].kind, (0, 0))}), normal[1])
                extra.return_value = ()
                self.assertEqual(shop._all_offers(frame, task, hit), normal[:1])
            view = shop._refresh_view(frame, task, hit)
            self.assertEqual(view.names, tuple(case.names))
            self.assertEqual(shop._refresh_view(frame, task, hit), view)
            self.assertEqual(match.call_count, 1)
            self.assertEqual(set(case.calls.values()), {1})
            queries = {key[1] for key in case.calls}
            self.assertTrue({'vine_shop', 'vine_next', 'vine_refresh', 'vine_shop_ledger', 'vine_notice',
                             'vine_shop_buy', 'vine_shop_flush', 'vine_shop_four', 'vine_shop_straight_flush',
                             'vine_shop_cost3', 'vine_shop_empty'} <= queries)
            for box in ((331, 39, 410, 94), (821, 460, 937, 496), (589, 285, 945, 376),
                        (589, 285, 945, 430), (246, 208, 405, 255), (1534, 413, 1698, 460),
                        (660, 366, 1260, 750), (470, 218, 558, 615), shop.REFRESH_TEXT):
                self.assertEqual(case.calls[1, 'ocr', box], 1)
            frame[946:990, 576:616] = 0
            self.assertIsNone(shop._refresh_view(frame, task, hit))
            self.assertEqual(match.call_count, 2)

    def _script(self, scenario, cached):
        from src.daily_flow.modules import vine_wait
        shop = self.shop
        with self.scene(sale=scenario == 'sale') as case:
            if not cached:
                case.enterContext(patch.object(shop._FrameCache, 'lookup',
                                               new=lambda cache, box, key, compute, anchors=(): compute()))
            waits, confirmations = [], []
            case.task.sleep = waits.append
            case.enterContext(patch.object(vine_wait, 'monotonic', new=lambda: sum(waits)))
            confirm = case.journal.confirm

            def record(token, evidence):
                confirm(token, evidence)
                confirmations.append(evidence)

            click = case.native.click_client

            def dispatch(key, point, guard):
                if key in ('vine_upgrade', 'vine_refresh'):
                    self.assertIsNone(self.active.get())
                click(key, point, guard)

            case.journal.confirm = record
            case.native.click_client = dispatch

            if scenario != 'sale':
                case.names = [''] * 4
                if scenario in ('buy', 'twice', 'miss'):
                    case.names[0] = '同心拉格'
                    if scenario == 'twice':
                        case.names[1] = '同心拉格'
                        case.frame[290:470, 989:1003] = (30, 140, 170)

                    def pay():
                        if scenario == 'miss' and len(case.sent) == 1:
                            return
                        case.names[1 if case.sent[-1][1][0] == 1434 else 0] = ''
                        case.balance -= 3
                    case.after = pay
                if scenario in ('refresh', 'reroll'):
                    case.task.config[shop.REFRESH_OPTION] = True
                    case.balance = 7 if scenario == 'refresh' else 30
            strategy = case.strategy
            updated = shop.handle_shop(case.task, case.native, case.lease, case.journal, case.read,
                                       lambda: None, strategy=strategy,
                                       on_verified=lambda: case.verified.append(case.balance))
            self.assertIsNone(self.active.get())
            self.assertFalse(case.journal.has_pending())
            if cached:
                self.assertEqual(set(case.calls.values()), {1}, case.calls.most_common(3))
                self.assertEqual(sum(key[1] == 'vine_next' for key in case.calls), case.epoch)
            else:
                self.assertGreater(max(case.calls.values()), 1)
            state = (strategy.money, strategy.latest_levels, strategy.knowers,
                     strategy.refreshes, strategy.sold, strategy.stock)
            ocr = sum(n for key, n in case.calls.items() if key[1] == 'ocr')
            hits = sum(case.calls.values()) - ocr
            return (updated, case.sent, confirmations, case.verified, state, waits, case.epoch), (ocr, hits)

    def test_scripts_match_uncached_decisions_receipts_and_timing(self):
        for scenario, actions, verified in (
                ('empty', [], []), ('buy', ['upgrade'], [27]), ('twice', ['upgrade']*2, [27, 24]),
                ('sale', ['inspect_knower', 'sell', 'upgrade'], [13, 3]),
                ('refresh', ['refresh'], [3]), ('reroll', ['refresh']*2, [26, 21]),
                ('miss', ['upgrade']*2, [27])):
            with self.subTest(scenario=scenario):
                baseline, before = self._script(scenario, False)
                result, after = self._script(scenario, True)
                self.assertEqual(result, baseline)
                self.assertLessEqual(after[0], before[0])
                self.assertLess(after[1], before[1])
                if scenario != 'empty':
                    self.assertLess(after[0], before[0])
                self.assertEqual([key for key, point in result[1]], ['vine_'+a for a in actions])
                self.assertEqual(result[3], verified)
                if scenario == 'empty':
                    self.assertEqual(result[-2:], ([.20]*4, 5))

    def test_sale_callback_without_read_cannot_see_previous_scan(self):
        from src.daily_flow.modules import vine_sale
        with self.scene(sale=True) as case:
            def cancel(task, native, lease, journal, read, guard, **kwargs):
                self.assertIsNone(self.active.get())
                self.assertIsInstance(read, self.shop._ShopRead)
                case.missing.add('vine_next')
                self.assertFalse(kwargs['shop'](case.frame, case.hit))
                case.balance = 9
                self.assertEqual(kwargs['clues'](case.frame, task), 9)
            with patch.object(vine_sale, 'execute_sale', side_effect=cancel) as sale:
                self.assertEqual(self.shop.handle_shop(case.task, case.native, case.lease, case.journal,
                                                       case.read, lambda: None, strategy=case.strategy), {})
                sale.assert_called_once()
                self.assertFalse(case.sent)
                self.assertIsNone(self.active.get())

    def test_each_read_replaces_epoch_even_for_identical_objects(self):
        import numpy as np
        shop = self.shop
        class _Frame(str):
            shape = (1080, 1920, 3)

        for frame in (_Frame('shop'), SimpleNamespace(shape=_Frame.shape), np.zeros(_Frame.shape, np.uint8)):
            with self.subTest(frame=type(frame).__name__):
                state = SimpleNamespace(balance=1)
                raw = Mock(side_effect=lambda *a: state.balance)
                task = SimpleNamespace()

                def read():
                    self.assertIsNone(self.active.get())
                    if state.balance == 3:
                        return None, None
                    if state.balance == 4:
                        raise RuntimeError('blocked')
                    return frame, raw
                sample = shop._ShopRead(read)
                with patch.object(shop, '_read', side_effect=lambda *a: (str(state.balance),)) as words:
                    for n in (1, 2):
                        state.balance = n
                        image, hit = sample()
                        self.assertIs(image, frame)
                        self.assertIs(hit.raw, raw)
                        for _ in range(2):
                            self.assertEqual(shop._clues(image, task), n)
                            self.assertEqual(hit('a', 1, 2, 3, 4), n)
                        self.assertEqual((raw.call_count, words.call_count), (n, n))
                    state.balance = 3
                    self.assertEqual(sample(), (None, None))
                    self.assertIsNone(self.active.get())
                    state.balance = 2
                    sample()
                    state.balance = 4
                    with self.assertRaisesRegex(RuntimeError, 'blocked'):
                        sample()
                    self.assertIsNone(self.active.get())

    def test_new_arrays_and_old_wrappers_do_not_keep_previous_epoch(self):
        import numpy as np
        shop = self.shop
        raw = Mock(return_value=None)
        sample = shop._ShopRead(lambda: (np.zeros((1080, 1920, 3), np.uint8), raw))
        task = SimpleNamespace()
        with patch.object(shop, '_read', return_value=('8',)) as words:
            frame, old_hit = sample()
            old = weakref.ref(frame)
            old_cache = weakref.ref(self.active.get())
            owner = Mock()
            old_task = weakref.ref(owner)
            shop._clues(frame, owner)
            old_hit('shop', 1, 2, 3, 4)
            words.reset_mock()
            del frame, owner
            frame, hit = sample()
            gc.collect()
            self.assertIsNone(old())
            self.assertIsNone(old_cache())
            self.assertIsNone(old_task())
            shop._clues(frame, task)
            shop._clues(frame.copy(), task)  # 内容相同也不能借用当前帧
            shop._clues(frame, task)
            self.assertEqual(words.call_count, 2)
            hit('shop', 1, 2, 3, 4)
            old_hit('shop', 1, 2, 3, 4)
            hit('shop', 1, 2, 3, 4)
            self.assertEqual(raw.call_count, 3)

    def test_numpy_mutations_recheck_only_changed_regions(self):
        import numpy as np
        shop, goods = self.shop, self.goods
        frame = np.zeros((1080, 1920, 3), np.uint8)
        task = SimpleNamespace()
        raw = Mock(side_effect=lambda name, x, y, r, b: int(frame[y, x, 0]))
        _, hit = shop._ShopRead(lambda: (frame, raw))()
        def read(image, task, x, y, r, b):
            return (str(image[y, x, 0]),)
        with patch.object(shop, '_read', side_effect=read) as words, \
             patch.object(goods, '_border', wraps=goods._border) as border:
            for _ in range(2):
                self.assertEqual(shop._clues(frame, task), 0)
                self.assertEqual(hit('a', 5, 6, 7, 8), 0)
                self.assertIsNone(goods._category(frame, 0, 0))
            frame[39, 331, 0] = 9
            self.assertEqual(shop._clues(frame, task), 9)
            self.assertEqual(hit('a', 5, 6, 7, 8), 0)
            frame[6, 5, 0] = 8
            frame[290:470, 449:463] = 180
            for _ in range(2):
                self.assertEqual(shop._clues(frame, task), 9)
                self.assertEqual(hit('a', 5, 6, 7, 8), 8)
                self.assertEqual(goods._category(frame, 0, 0), 'white')
            self.assertEqual((words.call_count, raw.call_count, border.call_count), (2, 2, 2))

        icon = np.zeros((30, 57, 3), np.uint8)
        icon[4:25, 7:17] = 200
        icon[7:12, 17:52] = 255
        box = (851, 450, 938, 500)
        def mark():
            return goods._small_mark(frame, 'shop_buy', (865, 460), icon.shape, box)
        with patch.object(goods, 'source_size', return_value=(1280, 720)) as size, \
             patch.object(goods, 'template_image', return_value=icon) as template:
            self.assertIsNone(mark())
            self.assertIsNone(mark())
            frame[460:490, 865:922] = icon
            self.assertEqual(mark(), (894, 475))
            self.assertEqual(mark(), (894, 475))
            self.assertEqual(template.call_count, 2)
            size.return_value = (1920, 1080)
            self.assertIsNone(mark())
            size.return_value = (1280, 720)
            with patch.object(goods, 'template_image', return_value=None):
                self.assertIsNone(mark())

    def test_lettering_fallback_tracks_each_line_and_edge_pixels(self):
        with self.scene() as case:
            case.missing.update(('vine_shop', 'vine_shop_empty'))
            frame, hit = self.shop._ShopRead(case.read)()
            with patch.object(self.goods, 'lettering_confirmed', return_value=True) as title, \
                 patch.object(self.shop, 'lettering_confirmed', return_value=False) as empty:
                for _ in range(2):
                    self.assertTrue(self.shop.shop_page(frame, hit))
                    self.assertFalse(self.shop._empty(frame, hit, 0, 0))
                self.assertEqual((title.call_count, empty.call_count), (1, 1))
                frame[192, 342] = 1
                frame[429, 640] = 1
                title.return_value, empty.return_value = False, True
                self.assertIsNone(self.shop.shop_page(frame, hit))
                self.assertTrue(self.shop._empty(frame, hit, 0, 0))
                self.assertEqual((title.call_count, empty.call_count), (2, 2))

    def test_reader_task_engine_and_hand_rules_are_independent(self):
        shop, goods = self.shop, self.goods
        with self.scene() as case:
            frame, hit = shop._ShopRead(case.read)()
            task = case.task
            for count, wanted in ((None, False), (8, True), (9, False)):
                task.vine_hand_count = count
                offers = shop._all_offers(frame, task, hit)
                self.assertEqual(any(o.effect == 'hand_limit' for o in offers), wanted)
            self.assertEqual(set(case.calls.values()), {1})
            with patch.object(shop, '_read', return_value=('9',)) as reader, \
                 patch.object(goods, '_read', return_value=('5', '购买')) as other:
                for _ in range(2):
                    self.assertEqual(shop._clues(frame, task), 9)
                    self.assertEqual(goods.buy_price(frame, task, 0, 0), 5)
                    self.assertEqual(shop._region(shop._read, frame, task, 821, 460, 937, 496), ('9',))
                self.assertEqual((reader.call_count, other.call_count), (2, 1))
                reader.return_value = ('6',)
                same_fields = SimpleNamespace(**vars(task))
                self.assertEqual(shop._clues(frame, same_fields), 6)
                self.assertEqual(shop._clues(frame, task), 9)
                task.ocr = lambda **kw: []
                self.assertEqual(shop._clues(frame, task), 6)
            task.ocr = Mock(return_value=[])
            for _ in range(2):
                shop._refusal_texts(frame, task)
            self.assertEqual(task.ocr.call_count, 2)

    def test_exceptions_none_unhashable_and_invalid_bounds(self):
        import numpy as np
        shop = self.shop
        raw = Mock(side_effect=[RuntimeError('hit'), None], return_value=(1, 1))
        frame, hit = shop._ShopRead(lambda: (np.zeros((8, 8, 3), np.uint8), raw))()
        with self.assertRaisesRegex(RuntimeError, 'hit'):
            hit('a', 0, 1, 2, 3, threshold=.8, scale=1)
        for _ in range(2):
            self.assertIsNone(hit('a', 0, 1, 2, 3, scale=1, threshold=.8))
        self.assertEqual(raw.call_count, 2)
        raw.side_effect = None
        for _ in range(2):
            hit('a', 0, 1, 2, 3, scale=1, threshold=.9)
            hit('a', x=0, y=1, r=2, b=3)
        self.assertEqual(raw.call_count, 4)
        for args in ((), (0, 1, 9, 3), (-1, 1, 2, 3), (0, 1, 0, 3), (0, 1, 2., 3), (0, 1, 2, 3, [])):
            raw.reset_mock()
            for _ in range(2):
                hit('a', *args)
            self.assertEqual(raw.call_count, 2)
        task = SimpleNamespace()
        with patch.object(shop, '_read', side_effect=[RuntimeError('ocr'), ('3',)]) as reader:
            with self.assertRaisesRegex(RuntimeError, 'ocr'):
                shop._region(reader, frame, task, 0, 1, 2, 3)
            for _ in range(2):
                self.assertEqual(shop._region(reader, frame, task, 0, 1, 2, 3), ('3',))
            self.assertEqual(reader.call_count, 2)

    def test_direct_calls_release_cache_on_return_and_error(self):
        with self.scene() as case:
            for inspect in (self.shop._all_offers, self.shop._refresh_view):
                for _ in range(2):
                    frame, hit = case.read()
                    self.assertTrue(inspect(frame, case.task, hit))
                    self.assertIsNone(self.active.get())
                with self.assertRaisesRegex(RuntimeError, 'ambiguous'):
                    inspect(frame, case.task, Mock(side_effect=RuntimeError('ambiguous')))
                self.assertIsNone(self.active.get())
            self.assertEqual(set(case.calls.values()), {1})

    def test_transaction_frames_collect_on_success_and_exception(self):
        import numpy as np
        shop = self.shop
        task = SimpleNamespace(config={shop.OPTION: True}, sleep=lambda delay: None)
        lease = SimpleNamespace(assert_valid=lambda: None)
        journal = Mock(spec=['assert_clear', 'begin', 'confirm', 'mark_uncertain'])
        native = SimpleNamespace(click_client=lambda key, point, guard: guard())
        offer = shop.Offer('同族', (15, 3), 3, (0, 0), (894, 475))
        for buy in (False, True):
            for fail in (False, True):
                with self.subTest(buy=buy, fail=fail):
                    frames = []
                    def hit(key, *args, **kwargs):
                        if fail:
                            raise RuntimeError('ambiguous')
                        if buy and key != 'vine_notice':
                            return (1, 1) if key != 'vine_shop_buy' else None
                    def read():
                        self.assertIsNone(self.active.get())
                        frame = np.zeros((1080, 1920, 3), np.uint8)
                        frames.append(weakref.ref(frame))
                        return frame, hit
                    def run():
                        args = task, native, lease, journal, read, lambda: None
                        if buy:
                            return shop._buy_one(*args, offer, set())
                        return shop.handle_shop(*args)
                    with patch.object(shop, '_read', new=lambda *a: ('0',)):
                        if fail:
                            with self.assertRaises(shop.VineShopUncertain if buy else RuntimeError):
                                run()
                        else:
                            self.assertEqual(run(), (True, {}) if buy else {})
                    self.assertIsNone(self.active.get())
                    self.assertEqual(len(frames), 1 if fail else 2 if buy else 5)
                    gc.collect()
                    self.assertTrue(all(f() is None for f in frames))

    def test_none_hit_preserved_bgra_alpha_mutation_and_refresh_changed_cleanup(self):
        import numpy as np
        shop = self.shop
        bgra = np.zeros((1080, 1920, 4), np.uint8)
        frame, hit = shop._ShopRead(lambda: (bgra, None))()
        self.assertIs(frame, bgra)
        self.assertIsNone(hit)
        self.assertIsNone(shop._cached_hit(self.active.get(), None))
        raw = Mock(side_effect=lambda name, x, y, r, b: int(bgra[y, x, 3]))
        frame, hit = shop._ShopRead(lambda: (bgra, raw))()
        self.assertEqual(hit('a', 5, 6, 7, 8), 0)
        self.assertEqual(hit('a', 5, 6, 7, 8), 0)
        bgra[6, 5, 3] = 255
        self.assertEqual(hit('a', 5, 6, 7, 8), 255)
        self.assertEqual(raw.call_count, 2)
        shop._clear_cache()
        with self.scene() as case:
            case.task.config[shop.REFRESH_OPTION] = True
            sample = shop._ShopRead(case.read)
            frame, hit = sample()
            view = shop._refresh_view(frame, case.task, hit)
            self.assertIsNotNone(view)
            case.price = '5'
            self.assertIsNone(shop._refresh(case.task, case.native, case.journal, sample, lambda: None, view))
            self.assertIsNone(self.active.get())

    def test_nested_one_frame_and_reentrant_read_never_restore_invalidated_cache(self):
        import numpy as np
        shop = self.shop
        for mode in ('new_read', 'clear', 'none_read', 'error_read', 'read_then_error'):
            with self.subTest(mode=mode):
                shop._clear_cache()
                frame_a = np.zeros((1080, 1920, 3), np.uint8)
                frame_b = np.zeros((1080, 1920, 3), np.uint8)
                state = SimpleNamespace(balance=7, mode=mode)
                raw = Mock(side_effect=lambda *a, **kw: (1, 1) if state.balance == 7 else (2, 2))
                task = SimpleNamespace()

                def inner_read():
                    if state.mode == 'none_read':
                        return None, None
                    if state.mode == 'error_read':
                        raise RuntimeError('read failed')
                    return frame_b, raw

                sample_a = shop._ShopRead(lambda: (frame_a, raw))
                sample_b = shop._ShopRead(inner_read)

                def nested_hit(name, *a, **kw):
                    state.balance = 2
                    if mode == 'clear':
                        shop._clear_cache()
                    elif mode == 'read_then_error':
                        sample_b()
                        raise RuntimeError('after read')
                    else:
                        sample_b()
                    return None

                with patch.object(shop, '_read', side_effect=lambda *a: (str(state.balance),)):
                    img_a, hit_a = sample_a()
                    old_cache = self.active.get()
                    self.assertEqual(shop._clues(img_a, task), 7)
                    self.assertEqual(hit_a('x', 1, 2, 3, 4), (1, 1))
                    if mode in ('error_read', 'read_then_error'):
                        with self.assertRaises(RuntimeError):
                            shop._all_offers(frame_a.copy(), task, nested_hit)
                    else:
                        shop._all_offers(frame_a.copy(), task, nested_hit)
                    self.assertTrue(old_cache.closed)
                    self.assertIsNot(self.active.get(), old_cache)
                    self.assertEqual(shop._clues(img_a, task), 2)
                    self.assertEqual(hit_a('x', 1, 2, 3, 4), (2, 2))

        # Re-entrant read() returning None or raising must not leave inner cache active.
        for outcome in ('none', 'raise'):
            with self.subTest(reentrant=outcome):
                shop._clear_cache()
                inner = shop._ShopRead(lambda: (np.zeros((1080, 1920, 3), np.uint8), Mock(return_value=None)))

                def outer_read():
                    inner()
                    if outcome == 'raise':
                        raise RuntimeError('outer fail')
                    return None, None

                outer = shop._ShopRead(outer_read)
                if outcome == 'raise':
                    with self.assertRaisesRegex(RuntimeError, 'outer fail'):
                        outer()
                else:
                    self.assertEqual(outer(), (None, None))
                self.assertIsNone(self.active.get())

        # Standalone direct calls (_all_offers / _refresh_view) must clean up any inner _ShopRead cache
        # on both normal and exception exit, release the inner frame, and never affect subsequent calls.
        for inspect in (shop._all_offers, shop._refresh_view):
            for fail in (False, True):
                with self.subTest(standalone=inspect.__name__, fail=fail):
                    shop._clear_cache()
                    a = np.zeros((1080, 1920, 3), np.uint8)
                    b = a.copy()
                    b_ref = weakref.ref(b)

                    def nested(*args, **kw):
                        shop._ShopRead(lambda: (b, None))()
                        if fail:
                            raise RuntimeError('nested boom')
                        return None

                    if fail:
                        with self.assertRaisesRegex(RuntimeError, 'nested boom'):
                            inspect(a, None, nested)
                    else:
                        inspect(a, None, nested)
                    self.assertIsNone(self.active.get())
                    probe = Mock(return_value=None)
                    inspect(b, None, probe)
                    inspect(b, None, probe)
                    self.assertEqual(probe.call_count, 2)
                    del b, nested
                    gc.collect()
                    self.assertIsNone(b_ref())

        # Copied contexts holding a closed previous cache or a finished transaction scope must still clean up.
        from contextvars import copy_context
        for source in ('closed_cache', 'finished_tx'):
            for inspect in (shop._all_offers, shop._refresh_view):
                for fail in (False, True):
                    with self.subTest(copied_source=source, inspect=inspect.__name__, fail=fail):
                        shop._clear_cache()
                        a = np.zeros((1080, 1920, 3), np.uint8)
                        b = a.copy()
                        b_ref = weakref.ref(b)
                        saved = []
                        if source == 'closed_cache':
                            inspect(a, None, lambda *x, **k: saved.append(copy_context()) and None)
                        else:
                            task_tx = SimpleNamespace(config={shop.OPTION: True}, sleep=lambda s: None)
                            lease_tx = SimpleNamespace(assert_valid=lambda: None)
                            journal_tx = Mock(spec=['assert_clear'])
                            def tx_read():
                                saved.append(copy_context())
                                return None, None
                            shop.handle_shop(task_tx, None, lease_tx, journal_tx, tx_read, lambda: None)
                        ctx = saved[0]
                        def nested_ctx(*args, **kw):
                            shop._ShopRead(lambda: (b, None))()
                            if fail:
                                raise RuntimeError('ctx boom')
                            return None
                        if fail:
                            with self.assertRaisesRegex(RuntimeError, 'ctx boom'):
                                ctx.run(inspect, a, None, nested_ctx)
                        else:
                            ctx.run(inspect, a, None, nested_ctx)
                        self.assertIsNone(ctx.run(self.active.get))
                        probe = Mock(return_value=None)
                        ctx.run(inspect, b, None, probe)
                        ctx.run(inspect, b, None, probe)
                        self.assertEqual(probe.call_count, 2)
                        del b, nested_ctx, ctx, saved
                        gc.collect()
                        self.assertIsNone(b_ref())

    def test_click_boundaries_clear_cache_for_refresh_and_sale(self):
        shop = self.shop
        # 1) Refresh click boundary: hover input_guard samples, then cache MUST be cleared before & after press.
        with self.scene() as case:
            case.task.config[shop.REFRESH_OPTION] = True
            seen_after_click = []

            def click(key, point, guard):
                case.native.point = None
                guard()
                self.assertIsNone(self.active.get())
                case.native.point = point
                guard()
                self.assertIsNone(self.active.get())
                case.sent.append((key, point))
                case.after()
                seen_after_click.append((self.active.get(), shop._clues(case.frame, case.task)))

            case.native.click_client = click
            sample = shop._ShopRead(case.read)
            frame, hit = sample()
            view = shop._refresh_view(frame, case.task, hit)
            self.assertEqual(shop._refresh(case.task, case.native, case.journal, sample, lambda: None, view), 26)
            self.assertEqual(seen_after_click, [(None, 26)])
            self.assertIsNone(self.active.get())

        # 2) Sale internal clicks (vine_inspect_knower, vine_sell): cache cleared before & after each click.
        with self.scene(sale=True) as case:
            seen_sale_clicks = []
            orig_click = case.native.click_client

            def sale_click(key, point, guard):
                orig_click(key, point, guard)
                seen_sale_clicks.append((key, self.active.get(), shop._clues(case.frame, case.task),
                                         self.goods.stock(case.frame, case.task, 'white')))

            case.native.click_client = sale_click
            shop.handle_shop(case.task, case.native, case.lease, case.journal, case.read,
                             lambda: None, strategy=case.strategy)
            by_key = {k: (active, bal, stk) for k, active, bal, stk in seen_sale_clicks}
            self.assertIn('vine_sell', by_key)
            self.assertIsNone(by_key['vine_sell'][0])
            self.assertEqual(by_key['vine_sell'][1], 13)
            self.assertEqual(by_key['vine_sell'][2], (4, 5))
            self.assertIsNone(self.active.get())

    def test_equal_hash_callables_typed_keys_mutable_returns_and_dynamic_ocr(self):
        import numpy as np
        shop, goods = self.shop, self.goods

        class EqualCallable:
            def __init__(self, result):
                self.result = result
                self.calls = 0

            def __hash__(self):
                return 42

            def __eq__(self, other):
                return isinstance(other, EqualCallable)

            def __call__(self, *a, **kw):
                self.calls += 1
                return self.result

        frame = np.zeros((1080, 1920, 3), np.uint8)
        hit_a, hit_b = EqualCallable((894, 475)), EqualCallable(None)
        self.assertEqual(hit_a, hit_b)
        self.assertEqual(hash(hit_a), hash(hit_b))
        sample = shop._ShopRead(lambda: (frame, hit_a))
        img, wrapped_a = sample()
        wrapped_b = shop._cached_hit(self.active.get(), hit_b)
        self.assertEqual(wrapped_a('k', 1, 2, 3, 4), (894, 475))
        self.assertIsNone(wrapped_b('k', 1, 2, 3, 4))
        self.assertEqual((hit_a.calls, hit_b.calls), (1, 1))

        ocr_a, ocr_b = EqualCallable([SimpleNamespace(name='7')]), EqualCallable([SimpleNamespace(name='2')])
        task = SimpleNamespace(ocr=ocr_a)
        with patch.object(shop, '_read', side_effect=lambda f, t, *b: tuple(w.name for w in t.ocr())):
            self.assertEqual(shop._clues(img, task), 7)
            task.ocr = ocr_b
            self.assertEqual(shop._clues(img, task), 2)
            self.assertEqual((ocr_a.calls, ocr_b.calls), (1, 1))

        # Typed keys: 1, True, 1.0 must not collide.
        seen_thresholds = []
        raw_t = Mock(side_effect=lambda name, *a, **kw: (seen_thresholds.append(type(kw['threshold'])), (1, 1))[1])
        img, hit_t = shop._ShopRead(lambda: (frame, raw_t))()
        for thr in (1, True, 1.0):
            hit_t('k', 1, 2, 3, 4, threshold=thr)
        self.assertEqual(seen_thresholds, [int, bool, float])

        # Mutable return values (list) must not be cached / poisoned.
        raw_list = Mock(side_effect=lambda *a, **kw: ['2'])
        img, hit_l = shop._ShopRead(lambda: (frame, raw_list))()
        first = hit_l('k', 1, 2, 3, 4)
        first[0] = '9'
        self.assertEqual(hit_l('k', 1, 2, 3, 4), ['2'])
        self.assertEqual(raw_list.call_count, 2)

        # Dynamic @property task.ocr must not be evaluated extra times or return stale results.
        class DynTask:
            def __init__(self):
                self.reads = 0

            @property
            def ocr(self):
                self.reads += 1
                return lambda **kw: [SimpleNamespace(name=str(self.reads))]

        dyn = DynTask()
        img, _ = shop._ShopRead(lambda: (frame, None))()
        with patch.object(shop, '_read', side_effect=lambda f, t, *b: tuple(w.name for w in t.ocr())):
            self.assertEqual(shop._clues(img, dyn), 1)
            self.assertEqual(shop._clues(img, dyn), 2)
            self.assertEqual(dyn.reads, 2)

        # Mid-compute ROI mutation must not commit an inconsistent cache entry (fixed task object).
        mut_frame = np.zeros((1080, 1920, 3), np.uint8)
        mut_task = SimpleNamespace()
        img, _ = shop._ShopRead(lambda: (mut_frame, None))()
        def mutating_reader(f, t, x, y, r, b):
            f[y, x, 0] = 5
            return ('5',)
        with patch.object(shop, '_read', side_effect=mutating_reader) as r_mut:
            self.assertEqual(shop._clues(img, mut_task), 5)
            self.assertEqual(shop._clues(img, mut_task), 5)
            self.assertEqual(r_mut.call_count, 2)

        # In-place dtype change invalidates cache (fixed task object).
        import warnings
        dtype_frame = np.zeros((1080, 1920, 3), np.uint8)
        dtype_task = SimpleNamespace()
        img, _ = shop._ShopRead(lambda: (dtype_frame, None))()
        with patch.object(shop, '_read', side_effect=lambda f, *a: ('1' if f.dtype == np.uint8 else '2',)) as r_dt:
            self.assertEqual(shop._clues(img, dtype_task), 1)
            with warnings.catch_warnings():
                warnings.simplefilter('ignore', DeprecationWarning)
                dtype_frame.dtype = np.int8
            self.assertEqual(shop._clues(img, dtype_task), 2)
            self.assertEqual(r_dt.call_count, 2)

        # Patching inner helpers (_border / _match_mark / _ledger_score) after warming cache.
        img, _ = shop._ShopRead(lambda: (frame, None))()
        self.assertIsNone(goods._category(img, 0, 0))
        with patch.object(goods, '_border', return_value='white') as patched_border:
            self.assertEqual(goods._category(img, 0, 0), 'white')
            patched_border.assert_called_once()

    def test_ocr_wrapper_subclasses_binding_switch_scalars_and_reentrant_hash(self):
        from contextvars import copy_context
        import numpy as np
        shop = self.shop

        # 1) staticmethod subclasses with equal hash/eq sharing base function must NOT collide.
        def base(**kw):
            pass

        class EqualStaticOCR(staticmethod):
            def __init__(self, n):
                super().__init__(base)
                self.n = n
                self.calls = 0

            def __hash__(self):
                return 42

            def __eq__(self, other):
                return isinstance(other, EqualStaticOCR)

            def __call__(self, **kw):
                self.calls += 1
                return [SimpleNamespace(name=self.n)]

        ocr_s1, ocr_s2 = EqualStaticOCR('7'), EqualStaticOCR('2')
        t = SimpleNamespace(ocr=ocr_s1)
        f, _ = shop._ShopRead(lambda: (np.zeros((1080, 1920, 3), np.uint8), None))()
        with patch.object(shop, '_read', new=lambda fr, tk, *b: tuple(w.name for w in tk.ocr())):
            self.assertEqual(shop._clues(f, t), 7)
            t.ocr = ocr_s2
            self.assertEqual(shop._clues(f, t), 2)
            self.assertEqual((ocr_s1.calls, ocr_s2.calls), (1, 1))

        # 2) Switching same Python function from bound class method to unbound instance attribute.
        def dual(*args, **kw):
            return [SimpleNamespace(name='7' if args else '2')]

        class BoundTask:
            ocr = dual

        bt = BoundTask()
        f, _ = shop._ShopRead(lambda: (np.zeros((1080, 1920, 3), np.uint8), None))()
        with patch.object(shop, '_read', new=lambda fr, tk, *b: tuple(w.name for w in tk.ocr())):
            self.assertEqual(shop._clues(f, bt), 7)
            bt.ocr = dual
            self.assertEqual(shop._clues(f, bt), 2)

        # 3) @classmethod+@property dynamic OCR and callable with custom __getattr__.
        class ClsPropTask:
            n = 0

            @classmethod
            @property
            def ocr(cls):
                cls.n += 1
                val = str(cls.n)
                return lambda **kw: [SimpleNamespace(name=val)]

        class GuardedAttrOCR:
            def __call__(self, **kw):
                return [SimpleNamespace(name='5')]

            def __getattr__(self, name):
                raise RuntimeError('extra ' + name)

        cp = ClsPropTask()
        ga = SimpleNamespace(ocr=GuardedAttrOCR())
        f, _ = shop._ShopRead(lambda: (np.zeros((1080, 1920, 3), np.uint8), None))()
        with patch.object(shop, '_read', new=lambda fr, tk, *b: tuple(w.name for w in tk.ocr())):
            self.assertEqual(shop._clues(f, cp), 1)
            self.assertEqual(shop._clues(f, cp), 2)
            self.assertEqual(shop._clues(f, ga), 5)
            self.assertEqual(shop._clues(f, ga), 5)

        # 4) Mutable np.void and Mock(spec=np.float32) must NOT be cached.
        dt = np.dtype([('x', np.int32)])
        raw_void = Mock(side_effect=lambda *a, **kw: np.array([(1,)], dtype=dt)[0])
        f, hit_v = shop._ShopRead(lambda: (np.zeros((16, 16, 3), np.uint8), raw_void))()
        v1 = hit_v('v', 1, 2, 3, 4)
        v1['x'] = 99
        self.assertEqual(int(hit_v('v', 1, 2, 3, 4)['x']), 1)
        self.assertEqual(raw_void.call_count, 2)

        raw_spec = Mock(side_effect=lambda *a, **kw: Mock(spec=np.float32))
        f, hit_s = shop._ShopRead(lambda: (np.zeros((16, 16, 3), np.uint8), raw_spec))()
        s1 = hit_s('s', 1, 2, 3, 4)
        s2 = hit_s('s', 1, 2, 3, 4)
        self.assertIsNot(s1, s2)
        self.assertEqual(raw_spec.call_count, 2)

        # 5) Nested invalidation closes parent cache immediately (even before _one_frame returns).
        frame_a = np.zeros((1080, 1920, 3), np.uint8)
        frame_b = np.zeros((1080, 1920, 3), np.uint8)
        bal = [7]
        task_n = SimpleNamespace()
        sample_a = shop._ShopRead(lambda: (frame_a, Mock(return_value=None)))
        sample_b = shop._ShopRead(lambda: (frame_b, Mock(return_value=None)))
        mid_nested = []
        with patch.object(shop, '_read', new=lambda *a: (str(bal[0]),)):
            img_a, _ = sample_a()
            self.assertEqual(shop._clues(img_a, task_n), 7)
            copied = copy_context()

            def nested_hit(*a, **kw):
                bal[0] = 2
                sample_b()
                # Check copied context BEFORE _one_frame exits: parent must already be closed.
                mid_nested.append(copied.run(shop._clues, img_a, task_n))
                return None

            shop._all_offers(frame_a.copy(), task_n, nested_hit)
        self.assertEqual(mid_nested, [2])

        # 6) Re-entrant __hash__ closing cache during entries[key] = ... must leave entries empty.
        class ClosingKey:
            def __init__(self):
                self.n = 0

            def __hash__(self):
                self.n += 1
                if self.n == 2:
                    shop._clear_cache()
                return 7

            def __eq__(self, other):
                return self is other

        ck_frame = np.zeros((16, 16, 3), np.uint8)
        ck_raw = lambda *a, **kw: (1, 1)
        f, hit_ck = shop._ShopRead(lambda: (ck_frame, ck_raw))()
        cache_ck = self.active.get()
        hit_ck(ClosingKey(), 1, 2, 3, 4)  # untrusted key type bypassed before dict touch
        self.assertEqual(len(cache_ck.entries), 0)
        cache_ck.lookup((1, 2, 3, 4), ClosingKey(), lambda: (1, 1))
        self.assertTrue(cache_ck.closed)
        self.assertEqual(len(cache_ck.entries), 0)

        # 7) Custom __dict__ property (MappingProxyType), __set__=None data descriptor, and metaclass-spoofed list.
        from types import MappingProxyType
        def dual_price(*args, **kw):
            return [SimpleNamespace(name=('3' if args else '11') + '购买')]

        class ProxyBase:
            ocr = dual_price

        class ProxyTask(ProxyBase):
            @property
            def __dict__(self):
                return MappingProxyType(super().__dict__)

        pt = ProxyTask()
        p_img = np.zeros((1080, 1920, 3), np.uint8)
        shop._ShopRead(lambda: (p_img, None))()
        self.assertEqual(self.goods.buy_price(p_img, pt, 0, 0), 3)
        pt.ocr = dual_price
        self.assertEqual(self.goods.buy_price(p_img, pt, 0, 0), 11)

        class NoneSetDesc:
            __set__ = None

            def __init__(self):
                self.val = '7'

            def __get__(self, obj, owner=None):
                v = self.val
                return lambda **kw: [SimpleNamespace(name=v)]

        desc = NoneSetDesc()

        class DescTask:
            ocr = desc

        dt_task = DescTask()
        dt_task.__dict__['ocr'] = lambda **kw: [SimpleNamespace(name='9')]
        shop._ShopRead(lambda: (p_img, None))()
        self.assertEqual(shop._clues(p_img, dt_task), 7)
        desc.val = '2'
        self.assertEqual(shop._clues(p_img, dt_task), 2)

        class SpoofMeta(type):
            def __eq__(cls, other):
                return other is np.float32 or super().__eq__(other)

        class SpoofList(list, metaclass=SpoofMeta):
            pass

        raw_spoof = Mock(side_effect=lambda *a, **kw: SpoofList([1]))
        f, hit_sp = shop._ShopRead(lambda: (np.zeros((16, 16, 3), np.uint8), raw_spoof))()
        sp1 = hit_sp('sp', 1, 2, 3, 4)
        sp1[0] = 99
        self.assertEqual(hit_sp('sp', 1, 2, 3, 4), [1])
        self.assertEqual(raw_spoof.call_count, 2)

        # 8) R4 repros: slot aliased as __dict__, metaclass hiding descriptor __dict__, float subclass param spoof.
        def mk_ocr(n):
            return lambda **kw: [SimpleNamespace(name=str(n) + ('购买' if kw['frame'].shape[1] == 232 else ''))]

        class SlotBase:
            __slots__ = ('state',)

        class SlotAliasTask(SlotBase):
            __dict__ = SlotBase.state

        class HideDictMeta(type):
            @property
            def __dict__(cls):
                return super().__dict__

        class HiddenDesc(metaclass=HideDictMeta):
            __set__ = None

            def __get__(self, obj, owner):
                return obj.state

        class HiddenDescTask:
            ocr = HiddenDesc()

        a_task, h_task = SlotAliasTask(), HiddenDescTask()
        a_task.state = {}
        h_task.__dict__['ocr'] = mk_ocr(9)
        for obj, attr in ((a_task, 'ocr'), (h_task, 'state')):
            setattr(obj, attr, mk_ocr(7))
            shop._ShopRead(lambda: (p_img, None))()
            self.assertEqual((self.goods.buy_price(p_img, obj, 0, 0), shop._clues(p_img, obj)), (7, 7))
            setattr(obj, attr, mk_ocr(2))
            self.assertEqual((self.goods.buy_price(p_img, obj, 0, 0), shop._clues(p_img, obj)), (2, 2))
            shop._clear_cache()

        class FloatParamMeta(type):
            def __hash__(cls):
                return hash(float)

            def __eq__(cls, other):
                return other is float or super().__eq__(other)

        class ParamFloat(float, metaclass=FloatParamMeta):
            pass

        raw_pf = Mock(side_effect=lambda name, *a, **kw: (1, 1) if type(kw['threshold']) is float else None)
        f, hit_pf = shop._ShopRead(lambda: (np.zeros((16, 16, 3), np.uint8), raw_pf))()
        self.assertEqual(hit_pf('k', 1, 2, 3, 4, threshold=0.8), (1, 1))
        self.assertIsNone(hit_pf('k', 1, 2, 3, 4, threshold=ParamFloat(0.8)))
        self.assertEqual(raw_pf.call_count, 2)

    def test_copied_context_and_frame_capturing_closure_release_frames(self):
        from contextvars import copy_context
        import numpy as np
        shop = self.shop
        state = SimpleNamespace(balance=3)
        task = SimpleNamespace()

        def make_read():
            frame = np.zeros((1080, 1920, 3), np.uint8)
            # Closure captures `frame`, matching activities.matcher(frame).
            def hit(name, x, y, r, b, **kw):
                return int(frame[y, x, 0]) + state.balance
            return frame, hit

        sample = shop._ShopRead(make_read)
        with patch.object(shop, '_read', new=lambda *a: (str(state.balance),)):
            frame, hit = sample()
            frame_ref = weakref.ref(frame)
            closure_ref = weakref.ref(hit.raw)
            self.assertEqual(shop._clues(frame, task), 3)
            copied = copy_context()
            state.balance = 8
            # Advancing sample closes old cache, clearing copied context's reference & stale hits.
            same_frame_ref = frame
            frame, hit = sample()
            self.assertEqual(copied.run(shop._clues, same_frame_ref, task), 8)
            del same_frame_ref
            gc.collect()
            self.assertIsNone(frame_ref())
            self.assertIsNone(closure_ref())
            shop._clear_cache()
            last_ref = weakref.ref(frame)
            last_closure_ref = weakref.ref(hit.raw)
            del frame, hit
            gc.collect()
            self.assertIsNone(last_ref())
            self.assertIsNone(last_closure_ref())

    def test_copied_context_resampling_and_exception_cleanup_release_all_frames(self):
        from contextvars import copy_context
        import numpy as np
        shop = self.shop

        canvas = np.zeros((1080, 1920, 3), dtype=np.uint8)
        state = SimpleNamespace(balance=7)
        task = SimpleNamespace(ocr=lambda **kw: ())
        sample = shop._ShopRead(lambda: (canvas, lambda *a, **k: None))

        # 1. Standalone sampler (no tx): copied context actively resampling & caching MUST be closed by main _clear_cache() + GC'd.
        with patch.object(shop, '_read', new=lambda *a: (str(state.balance),)):
            f1, _ = sample()
            self.assertEqual(shop._clues(f1, task), 7)
            copied = copy_context()
            state.balance = 2
            copied.run(lambda: (sample(), shop._clues(canvas, task)))
            self.assertEqual(copied.run(shop._clues, canvas, task), 2)
            # Main explicit clear must close copied context's cache too!
            shop._clear_cache()
            state.balance = 1
            self.assertTrue(copied.run(lambda: shop._frame_cache.get().closed))
            self.assertEqual(copied.run(shop._clues, canvas, task), 1)
            self.assertEqual(shop._clues(canvas, task), 1)

        # 1b. Standalone sampler GC + _SaleNative click (before, pre-guard, inside-guard, post-guard, guard-error) without outer tx.
        for phase in ('before_click', 'pre_guard', 'in_guard', 'post_guard', 'guard_error'):
            with self.subTest(sale_phase=phase):
                f_refs = []
                s_bal = SimpleNamespace(v=7)

                def make_standalone():
                    arr = np.zeros((1080, 1920, 3), dtype=np.uint8)
                    f_refs.append(weakref.ref(arr))
                    return arr, lambda *a, **k: None

                standalone_sample = shop._ShopRead(make_standalone)
                with patch.object(shop, '_read', new=lambda *a: (str(s_bal.v),)):
                    fa, _ = standalone_sample()
                    self.assertEqual(shop._clues(fa, task), 7)
                    c_sale = copy_context()

                    def resample_in_copy():
                        c_sale.run(lambda: (standalone_sample(), shop._clues(shop._frame_cache.get().frame, task)))

                    if phase == 'before_click':
                        resample_in_copy()

                    def fake_click(k, p, g):
                        if phase == 'pre_guard':
                            resample_in_copy()
                        g()
                        if phase == 'post_guard':
                            resample_in_copy()

                    def fake_guard():
                        if phase in ('in_guard', 'guard_error'):
                            resample_in_copy()
                        if phase == 'guard_error':
                            raise RuntimeError('guard_abort')

                    sale_native = shop._SaleNative(SimpleNamespace(click_client=fake_click))
                    if phase == 'guard_error':
                        with self.assertRaisesRegex(RuntimeError, 'guard_abort'):
                            sale_native.click_client('vine_sale', (1, 1), fake_guard)
                    else:
                        sale_native.click_client('vine_sale', (1, 1), fake_guard)
                    s_bal.v = 2
                    self.assertTrue(c_sale.run(lambda: shop._frame_cache.get().closed))
                    self.assertIsNone(c_sale.run(lambda: shop._frame_cache.get().frame))
                    self.assertEqual(c_sale.run(shop._clues, fa, task), 2)
                    self.assertEqual(shop._clues(fa, task), 2)
                    del fa, c_sale
                    gc.collect()
                    self.assertEqual([r() is not None for r in f_refs], [False, False])

        # 1c. Nested _one_frame under standalone sampler (no tx) inherits shared scope across copied context.
        with patch.object(shop, '_read', new=lambda *a: (str(state.balance),)):
            state.balance = 7
            f_out, _ = sample()
            other = np.zeros((1080, 1920, 3), dtype=np.uint8)
            c_nest = []

            def nested_hit(*args, **kwargs):
                c = copy_context()
                c_nest.append(c)
                c.run(lambda: (sample(), shop._clues(canvas, task)))
                return None

            shop._all_offers(other, task, nested_hit)
            shop._clear_cache()
            state.balance = 2
            self.assertTrue(c_nest[0].run(lambda: shop._frame_cache.get().closed))
            self.assertEqual(c_nest[0].run(shop._clues, canvas, task), 2)

        # 2. Standalone _all_offers / _refresh_view spawning a copied context MUST close & GC its frame on normal & error exit.
        for label, raise_err in (('offers_ok', False), ('offers_err', True), ('refresh_err', True)):
            held_refs = []
            local_canvas = np.zeros((1080, 1920, 3), dtype=np.uint8)

            def trigger(*args, **kwargs):
                extra = np.zeros((1080, 1920, 3), dtype=np.uint8)
                held_refs.append(weakref.ref(extra))
                inner_sample = shop._ShopRead(lambda e=extra: (e, lambda *a, **k: None))
                copy_context().run(inner_sample)
                if raise_err:
                    raise RuntimeError(label)
                return None

            with self.subTest(case=label):
                if label.startswith('offers'):
                    if raise_err:
                        with self.assertRaisesRegex(RuntimeError, label):
                            shop._all_offers(local_canvas, task, trigger)
                    else:
                        self.assertEqual(shop._all_offers(local_canvas, task, trigger), ())
                else:
                    with self.assertRaisesRegex(RuntimeError, label):
                        shop._refresh_view(local_canvas, task, trigger)
                del local_canvas
                gc.collect()
                self.assertTrue(held_refs)
                self.assertIsNone(held_refs[0]())

        # 3. _refresh input_guard RefreshChanged clears hover-recheck cache across copied contexts.
        refresh_canvas = np.zeros((1080, 1920, 3), dtype=np.uint8)
        bal = SimpleNamespace(v=30)
        hover_ctx = []
        raw_sample = shop._ShopRead(lambda: (refresh_canvas, lambda *a, **k: None))

        class CancelNative:
            point = (700, 960)

            def click_client(self, key, point, guard):
                guard()

        view = shop.Refresh(30, 4, (700, 960), ('', '', '', ''), (0, 5))

        def hover_refresh_view(f, t, h):
            c = copy_context()
            hover_ctx.append(c)
            # Copied context actively resamples and caches 30 before RefreshChanged aborts!
            c.run(lambda: (raw_sample(), shop._clues(refresh_canvas, task)))
            return None

        with patch.object(shop, '_read', new=lambda *a: (str(bal.v),)), \
             patch.object(shop, '_refresh_view', side_effect=hover_refresh_view):
            res = shop._refresh(
                SimpleNamespace(config={shop.OPTION: True, shop.REFRESH_OPTION: True}),
                CancelNative(),
                SimpleNamespace(begin=lambda p: None),
                raw_sample,
                lambda: None,
                view,
            )
            self.assertIsNone(res)
            bal.v = 26
            self.assertTrue(hover_ctx)
            self.assertTrue(hover_ctx[0].run(lambda: shop._frame_cache.get().closed))
            self.assertEqual(hover_ctx[0].run(shop._clues, refresh_canvas, task), 26)

        # 4. Transaction exit closes caches created inside copied contexts and releases frames for GC.
        tx_refs = []
        tx_ctxs = []

        @shop._with_samples
        def fake_tx(task, native, lease, journal, read, guard):
            read()
            c = copy_context()
            tx_ctxs.append(c)
            c.run(read)
            return True

        def make_frame():
            arr = np.zeros((1080, 1920, 3), dtype=np.uint8)
            tx_refs.append(weakref.ref(arr))
            return arr, lambda *a, **k: None

        self.assertTrue(fake_tx(task, None, None, None, make_frame, lambda: None))
        gc.collect()
        self.assertTrue(all(r() is None for r in tx_refs))
        self.assertTrue(tx_ctxs[0].run(lambda: shop._frame_cache.get().closed))

    def test_cached_hit_rejects_str_subclass_kwarg_names(self):
        import numpy as np
        shop = self.shop

        class K(str):
            pass

        calls = []

        def raw_hit(name, *args, **kwargs):
            calls.append(tuple(type(k) for k in kwargs))
            return (1, 1) if all(type(k) is str for k in kwargs) else None

        frame = np.zeros((1080, 1920, 3), dtype=np.uint8)
        cache = shop._FrameCache(frame)
        shop._frame_cache.set(cache)
        try:
            wrapped = shop._cached_hit(cache, raw_hit)
            self.assertEqual(wrapped('vine_shop_buy', 0, 0, 10, 10, threshold=0.8), (1, 1))
            self.assertIsNone(wrapped('vine_shop_buy', 0, 0, 10, 10, **{K('threshold'): 0.8}))
            self.assertEqual(len(calls), 2)
        finally:
            shop._clear_cache()


class VineShopPendingScopeTest(unittest.TestCase):
    def test_old_shop_record_unblocks_other_modules_but_never_replays_same_shop(self):
        from src.daily_flow.contracts import ActionPlan
        from src.daily_flow.journal import ActionJournal, PendingOperationError
        from pathlib import Path
        from tempfile import TemporaryDirectory
        import json

        with TemporaryDirectory() as td:
            root=Path(td)
            p=root/'pending.json'
            a=ActionJournal(p,root/'estate.txt')
            record={'module_id':'vine','action_id':'shop_upgrade','target_key':'vine_upgrade',
                    'expected_effect':'升级','created_at':'2026-12-19T20:00:00+08:00',
                    'expected_page':'shop','token':'vine:shop_upgrade:123','uncertain':'结果未知'}
            p.write_text(json.dumps(record),encoding='utf8')
            self.assertFalse(a.has_pending())
            self.assertFalse(p.exists())
            shop=a.vine_shop()
            self.assertTrue(shop.has_pending())
            self.assertEqual(json.loads(shop.path.read_text(encoding='utf8')),record)
            with self.assertRaises(PendingOperationError):
                shop.begin(ActionPlan('vine','shop_upgrade','shop','vine_upgrade','不复点',mutating=True))
            t=a.begin(ActionPlan('training','training_reward','double','training_confirm','精力',mutating=True))
            self.assertTrue(a.has_pending())
            a.confirm(t,'settled')
            self.assertTrue(shop.archive_vine_shop_after_new_game(shop.vine_shop_record_id()))
            self.assertFalse(shop.has_pending())
            archived=list((root/'vine-shop-history').glob('*.json'))
            self.assertEqual(len(archived),1)
            self.assertEqual(json.loads(archived[0].read_text(encoding='utf8')),record)

    def test_reward_record_and_malformed_record_still_block_globally(self):
        from src.daily_flow.contracts import ActionPlan
        from src.daily_flow.journal import ActionJournal
        from pathlib import Path
        from tempfile import TemporaryDirectory
        with TemporaryDirectory() as td:
            p=Path(td)/'pending.json'
            a=ActionJournal(p,Path(td)/'estate.txt')
            a.begin(ActionPlan('vine','reward','result','vine_claim','行程',mutating=True))
            self.assertTrue(a.has_pending())
            self.assertTrue(a.vine_shop().has_pending())
            p.write_text('{',encoding='utf8')
            self.assertTrue(a.has_pending())
