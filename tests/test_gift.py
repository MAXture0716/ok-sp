"""每日送礼：合成画面和假页面，不连接游戏。"""
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

try:
    import numpy as np
    from src.daily_flow.modules import gift, gift_plan as rules, gift_ui as ui
except ModuleNotFoundError as error:
    if error.name not in ('numpy', 'cv2'):
        raise
    np = None
from src.daily_flow.actions import ActionGateway
from src.daily_flow.contracts import ModuleResult, ModuleStatus
from src.daily_flow.journal import NoPendingJournal
from src.daily_flow.modules.roam import RoamModule
from src.daily_flow.orchestrator import DailyOrchestrator
from tests.test_daily_flow_estate import load_task


def card(liked=True, usable=True):
    return ui.Card((111, 892), liked, usable)


@unittest.skipIf(np is None, '需要 NumPy 和 OpenCV')
class GiftPageTests(unittest.TestCase):
    def draw(self, *kinds):
        frame = np.full((1080, 1920, 3), 30, np.uint8)
        for i, kind in enumerate(kinds):
            x = ui.CARD_X + ui.CARD_STEP*i
            frame[927:932, x+12:x+66] = (40, 60, 64) if '灰' in kind else (70, 150, 190)
            if '爱' in kind:
                frame[866:884, x+14:x+38] = (110, 110, 245)
        return frame

    def test_cards_stop_at_the_first_empty_slot(self):
        found = ui.cards(self.draw('爱', '', '灰'))
        self.assertEqual([(c.liked, c.usable) for c in found], [(True, True), (False, True), (False, False)])
        self.assertEqual([c.point[0] for c in found], [111, 206, 301])
        self.assertEqual(ui.cards(self.draw()), ())

    def test_choose_only_takes_liked_gifts_unless_allowed(self):
        page = ui.GiftPage(3, 12, (card(False), card(True, False)))
        self.assertEqual(ui.choices(page, False), [])
        self.assertEqual(ui.choices(page, True), [page.cards[0]])
        self.assertEqual(ui.choices(ui.GiftPage(3, 12, (card(True, False),)), True), [])

    def test_selected_row_needs_both_gold_lines(self):
        frame = np.full((1080, 1920, 3), 40, np.uint8)
        frame[570:573, 1030:1250] = (90, 160, 210)
        self.assertFalse(ui.row_selected(frame, 600))
        frame[625:628, 1030:1250] = (90, 160, 210)
        self.assertTrue(ui.row_selected(frame, 600))

    def test_prompt_must_name_the_same_person(self):
        def read(text):
            return lambda frame, task, area, **_: ([(text, (0, 0))] if area == ui.PROMPT_AREA else [('确认', (1130, 644))])
        for text, expected in (('是否返回事务所，向甲赠送礼物？', (1130, 644)), ('是否返回事务所，向乙赠送礼物？', None),
                               ('是否购买礼物？', None)):
            with patch.object(ui, 'read', read(text)):
                self.assertEqual(ui.prompt(None, None, '甲'), expected)

    def test_gift_page_needs_title_and_both_counts(self):
        texts = {ui.TITLE_AREA: '赠送礼物', ui.LEFT_AREA: '2/3(+0)', ui.TODAY_AREA: '今日可赠送：11'}
        read = lambda frame, task, area, **_: [(texts[area], (0, 0))] if texts[area] else []
        with patch.object(ui, 'read', read):
            page = ui.gift_page(self.draw('爱'), None)
            self.assertEqual((page.left, page.today, len(page.cards)), (2, 11, 1))
            for area, bad in ((ui.TITLE_AREA, '侧写'), (ui.LEFT_AREA, '2'), (ui.LEFT_AREA, '4/3'),
                              (ui.TODAY_AREA, '')):
                with patch.dict(texts, {area: bad}):
                    self.assertIsNone(ui.gift_page(self.draw('爱'), None))


@unittest.skipIf(np is None, '需要 NumPy 和 OpenCV')
class ShopPageTests(unittest.TestCase):
    """假 OCR：按画面坐标给文字，读哪一块就只看见哪一块里的。"""

    def task(self, *words):
        def read(frame, task, area, **_):
            x0, y0, x1, y1 = area
            return [(text, (x, y)) for text, x, y in words if x0 <= x < x1 and y0 <= y < y1]
        return patch.object(ui, 'read', read)

    def test_goods_join_two_line_names_and_ignore_the_coin_icon(self):
        title = ('内幕交换', 157, 78)
        with self.task(title, ('010000', 148, 394), ('永生花束', 146, 465), ('©2000', 545, 697),
                       ('《科学前沿（合订', 550, 762), ('本）》', 545, 780), ('没有价格', 744, 465)):
            self.assertEqual(ui.goods(None, None), ((rules.Good('永生花束', 10000), (146, 284)),
                                                    (rules.Good('科学前沿合订本', 2000), (545, 587))))
        with self.task(('010000', 148, 394), ('永生花束', 146, 465)):
            self.assertEqual(ui.goods(None, None), ())  # 不在内幕交换

    def test_stock_needs_the_name_and_the_count(self):
        page = [('道具详情', 543, 246), ('大耳兔奶糖', 908, 311), ('当前拥有数量', 646, 596), ('12', 646, 630)]
        with self.task(*page):
            self.assertEqual(ui.stock(None, None), ui.Stock('大耳兔奶糖', 12))
        for missing in range(4):
            with self.task(*page[:missing], *page[missing+1:]):
                self.assertIsNone(ui.stock(None, None))

    def test_order_reads_name_count_total_and_confirm(self):
        page = [('道具详情', 543, 290), ('永生花束', 897, 352), ('兑换数量：3', 911, 591), ('30000', 1356, 591),
                ('确认', 1130, 764)]
        with self.task(*page):
            self.assertEqual(ui.order(None, None), ui.Order('永生花束', 3, 30000, (1130, 764)))
        for missing in range(5):
            with self.task(*page[:missing], *page[missing+1:]):
                self.assertIsNone(ui.order(None, None))

    def test_maxed_people_have_no_progress(self):
        with self.task(('(400/1200)', 685, 440)):
            self.assertEqual(ui.progress(None, None), (400, 1200))
        with self.task():
            self.assertIsNone(ui.progress(None, None))


def person(*cards_, left=3, today=12, owned=None, level=(1, 300)):
    """一个人：送礼页的格子、今天还能收几件，和背包里喜欢的礼物件数。"""
    return SimpleNamespace(page=ui.GiftPage(left, today, cards_), owned=sum(c.liked for c in cards_) if owned is None else owned,
                           level=level)


@unittest.skipIf(np is None, '需要 NumPy 和 OpenCV')
class GiftRunTests(unittest.TestCase):
    def play(self, people, coins=0, **config):
        """people: {名字: person}，按角色列表的顺序。每个格子一件；一枚币买一件喜欢的。"""
        run = gift.GiftRun(Mock(), Mock(), Mock(), Mock(), rules.settings(config))
        names, self.visited, self.asked, now, place = list(people), [], [], [], ['世界']

        def go(to, *allowed):
            self.assertIn(place[0], allowed)
            place[0] = to

        def pick(accept, target=None):
            go('同谋页', '同谋页')
            now[:] = [next((name for name in names if accept(name)), None)]
            return now[0]

        def likes(name):
            go('道具说明', '同谋页')
            return [ui.Stock('喜欢的', people[name].owned)]

        def restock(liked, need):
            nonlocal coins
            go('同谋页', '道具说明')
            self.asked.append((now[0], need))
            got = min(need, coins)
            coins -= got
            them = people[now[0]]
            them.page = ui.GiftPage(them.page.left, them.page.today, (card(),)*got + them.page.cards)
            return got, '' if got == need else '钱不够'

        def visit(name):
            go('送礼页', '同谋页')
            self.visited.append(name)
            return people[name].page

        def give(name, page, cards, want):
            self.assertEqual(place, ['送礼页'])
            count, rest = min(want, len(cards)), list(page.cards)
            run.given[name] = run.given.get(name, 0) + count
            for sent in cards[:count]:
                rest.remove(sent)
            people[name].page = ui.GiftPage(page.left-count, page.today-count, tuple(rest))
            return people[name].page
        run.pick, run.likes, run.restock, run.visit, run.give = pick, likes, restock, visit, give
        run.wait = lambda check, seconds, missing=None: people[now[0]].level
        run.open_companions = lambda: go('同谋页', '世界', '同谋页')
        run.close_likes = lambda name: go('同谋页', '道具说明')
        run.leave = lambda: go('世界', '同谋页', '送礼页')
        note = run.run()
        self.assertEqual(place, ['世界'])
        return run.given, note

    def pick(self, names, accept, target=None, cells=None):
        """角色列表：点哪一格就显示谁，空格子没有变化。返回 (选中的人, 点过的格子)。"""
        run = gift.GiftRun(Mock(), Mock(), Mock(), Mock(), rules.settings({}))
        run.cells, shown, clicked, clock = dict(cells or {}), [None], [], iter(range(10_000))

        def click(name, point):
            if name == 'person':
                clicked.append(ui.CELLS.index(point))
                shown[0] = names[clicked[-1]] if clicked[-1] < len(names) else shown[0]
        run.frame, run.click = Mock(), click
        with patch.object(ui, 'roster', lambda *_: (1, 1)), patch.object(ui, 'roster_name', lambda *_: shown[0]), \
                patch.object(ui, 'companion', lambda *_: shown[0]), patch.object(gift, 'monotonic', lambda: next(clock)/10):
            return run.pick(accept, target), list(dict.fromkeys(clicked))

    def test_pick_goes_down_the_list_and_remembers_the_cell(self):
        names = ['甲', '乙', '丙']
        self.assertEqual(self.pick(names, lambda name: name != '甲'), ('乙', [0, 1]))
        self.assertEqual(self.pick(names, lambda name: name == '丙', '丙', {'丙': 2}), ('丙', [2]))
        self.assertEqual(self.pick(names, lambda name: name == '丙', '丙', {'丙': 1}), ('丙', [1, 0, 2]))
        self.assertEqual(self.pick(names, lambda name: name == '丁', '丁'), (None, [0, 1, 2, 3]))

    def test_default_buys_what_is_missing_and_gives_three(self):
        given, _ = self.play({'甲': person(card()), '乙': person()}, coins=99)
        self.assertEqual((given, self.asked, self.visited), ({'甲': 3}, [('甲', 2)], ['甲', '甲']))

    def test_buys_only_what_can_still_be_given_today(self):
        for left, today, bought in ((3, 12, 3), (1, 10, 1), (3, 2, 2), (0, 9, 0), (3, 0, 0)):
            given, note = self.play({'甲': person(left=left, today=today)}, coins=99)
            with self.subTest(left=left, today=today):
                self.assertEqual(self.asked, [('甲', bought)] if bought else [])
                self.assertEqual(given, {'甲': bought} if bought else {})
        self.assertIn('今天总共能送的次数已用完', note)

    def test_running_again_the_same_day_buys_nothing(self):
        people = {'甲': person(), '乙': person()}
        self.play(people, coins=99)
        given, note = self.play(people, coins=99)
        self.assertEqual((given, self.asked, self.visited), ({}, [], ['甲']))
        self.assertIn('甲今天已送过', note)

    def test_enough_in_the_bag_or_buying_off_never_opens_the_shop(self):
        given, _ = self.play({'甲': person(card(), card(), card())}, coins=99)
        self.assertEqual((given, self.asked, self.visited), ({'甲': 3}, [], ['甲']))
        given, _ = self.play({'甲': person(card())}, coins=99, **{rules.BUY: False})
        self.assertEqual((given, self.asked), ({'甲': 1}, []))

    def test_people_without_gifts_are_skipped_without_a_trip(self):
        given, note = self.play({'甲': person(card(False)), '乙': person(card(), card())}, **{rules.BUY: False})
        self.assertEqual((given, self.visited), ({'乙': 2}, ['乙']))
        self.assertIn('甲没有喜欢的礼物', note)

    def test_stops_shopping_once_the_money_runs_out(self):
        given, note = self.play({'甲': person(), '乙': person(), '丙': person(card())}, coins=0)
        self.assertEqual((given, self.asked, self.visited), ({'丙': 1}, [('甲', 3)], ['甲', '丙']))
        self.assertIn('钱不够', note)

    def test_any_gift_still_visits(self):
        given, _ = self.play({'甲': person(card(False))}, **{rules.BUY: False, rules.ANY: True})
        self.assertEqual(given, {'甲': 1})
        for coins, others in ((99, 0), (1, 2), (0, 2)):  # 要买时先买喜欢的，买不够才拿不喜欢的凑
            given, _ = self.play({'甲': person(card(False), card(False))}, coins=coins, **{rules.ANY: True})
            self.assertEqual((given, self.asked), ({'甲': 3 if coins else 2}, [('甲', 3)]))

    def test_chosen_people_in_the_chosen_order(self):
        people = {name: person(card(), card(), card()) for name in '甲乙丙'}
        given, note = self.play(people, **{rules.ONLY: ['丙', '丁', '甲'], rules.SKIP: ['甲']})
        self.assertEqual((given, self.visited), ({'丙': 3}, ['丙']))
        self.assertIn('角色列表里没有丁', note)
        self.play(people, **{rules.ONLY: ['丙', '甲']})
        self.assertEqual(self.visited, ['丙', '甲'])

    def test_skipped_and_maxed_people_do_not_use_up_the_quota(self):
        people = {'甲': person(card()), '乙': person(card(), level=None), '丙': person(card()), '丁': person(card())}
        given, note = self.play(people, **{rules.SKIP: ['甲'], rules.BUY: False})
        self.assertEqual(given, {'丙': 1})
        self.assertIn('乙没有默契进度，按已满级跳过', note)

    def test_gifts_given_by_hand_count(self):
        given, _ = self.play({'甲': person(card(), card(), card(), left=2, today=11)}, **{rules.EACH: 2})
        self.assertEqual(given, {'甲': 1})
        given, note = self.play({'甲': person(card(), left=0, today=9), '乙': person(card())})
        self.assertEqual((given, self.visited), ({}, ['甲']))
        self.assertIn('今天已送过', note)

    def test_stops_when_the_day_is_used_up_or_nobody_is_left(self):
        given, _ = self.play({'甲': person(card(), card(), today=1), '乙': person(card())}, **{rules.PEOPLE: 2, rules.BUY: False})
        self.assertEqual((given, self.visited), ({'甲': 1}, ['甲']))
        _, note = self.play({'甲': person(card(False))}, **{rules.PEOPLE: 4, rules.BUY: False})
        self.assertIn('没有更多人', note)


@unittest.skipIf(np is None, '需要 NumPy 和 OpenCV')
class BuyTests(unittest.TestCase):
    GOOD = rules.Good('永生花束', 10000) if np is not None else None

    def buy(self, orders, coins_after, received=True, count=2):
        """orders: 兑换窗口依次读到的内容。"""
        journal = Mock(begin=Mock(return_value='t'), assert_clear=Mock())
        run = gift.GiftRun(Mock(), Mock(), Mock(), SimpleNamespace(journal=journal, expired=lambda: False), rules.settings({}))
        run.frame, run.click, shown = Mock(), Mock(), iter(orders)
        clock = iter(range(10_000))
        latest = [None]

        def click(name, point):
            if name in ('good', 'more'):
                latest[0] = next(shown, latest[0])
        run.click.side_effect = click
        with patch.object(ui, 'order', lambda *_: latest[0]), patch.object(ui, 'received', lambda *_: received), \
                patch.object(ui, 'coins', lambda *_: coins_after), patch.object(gift, 'monotonic', lambda: next(clock)/10):
            try:
                return run.buy(self.GOOD, count, (1, 2), 50000), run, journal
            except RuntimeError as error:
                return error, run, journal

    def clicks(self, run):
        return [call.args[0] for call in run.click.call_args_list]

    def test_bought_only_when_the_balance_drops_by_the_total(self):
        orders = [ui.Order('永生花束', 1, 10000, (3, 4)), ui.Order('永生花束', 2, 20000, (3, 4))]
        left, run, journal = self.buy(orders, 30000)
        self.assertEqual((left, run.spent, run.bought, run.actions), (30000, 20000, {'永生花束': 2}, 1))
        self.assertEqual(self.clicks(run), ['good', 'more', 'buy', 'blank'])
        journal.confirm.assert_called_once()

    def test_wrong_window_never_reaches_confirm(self):
        first = ui.Order('永生花束', 1, 10000, (3, 4))
        for orders in ([ui.Order('魔术扑克', 1, 10000, (3, 4))], [ui.Order('永生花束', 1, 2000, (3, 4))],
                       [first, ui.Order('永生花束', 3, 30000, (3, 4))], [first, ui.Order('永生花束', 2, 25000, (3, 4))]):
            error, run, journal = self.buy(orders, 30000)
            self.assertIsInstance(error, RuntimeError)
            self.assertNotIn('buy', self.clicks(run))
            journal.begin.assert_not_called()

    def test_unclear_purchase_is_kept_and_never_repeated(self):
        order = [ui.Order('永生花束', 1, 10000, (3, 4))]
        for coins_after, received in ((50000, True), (39999, True), (40000, False)):
            error, run, journal = self.buy(order, coins_after, received, count=1)
            self.assertIsInstance(error, RuntimeError)
            self.assertEqual((self.clicks(run).count('buy'), run.spent), (1, 0))
            journal.mark_uncertain.assert_called_once()
            journal.confirm.assert_not_called()


@unittest.skipIf(np is None, '需要 NumPy 和 OpenCV')
class GiveTests(unittest.TestCase):
    PAGE = (3, 12)

    def give(self, after, owned=(2, 5), want=3, stuck=False):
        """owned: 每个格子有几件。点一下「已选」加一；stuck 时点了没反应。"""
        journal = Mock(begin=Mock(return_value='t'), assert_clear=Mock())
        run = gift.GiftRun(Mock(), Mock(), Mock(), SimpleNamespace(journal=journal, expired=lambda: False),
                           rules.settings({}))
        cards = tuple(ui.Card((111 + 95*i, 892), True, True) for i in range(len(owned)))
        chosen, sent, clock = dict.fromkeys(cards, 0), [], iter(range(10_000))

        def click(name, point):
            if name == 'submit':
                sent.append(point)
            elif not stuck:
                chosen[next(c for c in cards if c.point == point)] += 1
        run.frame, run.click = Mock(), Mock(side_effect=click)
        before = ui.GiftPage(*self.PAGE, cards)
        with patch.object(ui, 'picked', lambda frame, task, c: ui.Picked(chosen[c], owned[cards.index(c)]) if chosen[c] else None), \
                patch.object(ui, 'read', lambda *_: [('清空选择', (1488, 988)), ('赠送', (1752, 988))]), \
                patch.object(ui, 'gift_page', lambda *_: after if sent else before), \
                patch.object(gift, 'monotonic', lambda: next(clock)/10):
            try:
                return run.give('甲', before, list(cards), want), run, journal, sent, list(chosen.values())
            except RuntimeError as error:
                return error, run, journal, sent, list(chosen.values())

    def test_all_gifts_go_in_one_submit(self):
        after, run, journal, sent, chosen = self.give(ui.GiftPage(0, 9, ()))
        self.assertEqual((after.today, run.given, run.actions, sent, chosen), (9, {'甲': 3}, 1, [(1752, 988)], [2, 1]))
        journal.confirm.assert_called_once()

    def test_gives_what_there_is(self):
        _, run, _, _, chosen = self.give(ui.GiftPage(2, 11, ()), owned=(1,))
        self.assertEqual((run.given, chosen), ({'甲': 1}, [1]))

    def test_unselected_gifts_are_never_sent(self):
        error, run, journal, sent, _ = self.give(None, stuck=True)
        self.assertEqual((str(error), sent, run.given), ('没能选中礼物', [], {}))
        journal.begin.assert_not_called()

    def test_unclear_result_is_kept_and_never_sent_again(self):
        for after in (None, ui.GiftPage(3, 9, ()), ui.GiftPage(1, 10, ()), ui.GiftPage(2, 11, ())):
            error, run, journal, sent, _ = self.give(after)
            self.assertIsInstance(error, RuntimeError)
            self.assertEqual((len(sent), run.given), (1, {}))
            journal.mark_uncertain.assert_called_once()
            journal.confirm.assert_not_called()


@unittest.skipIf(np is None, '需要 NumPy 和 OpenCV')
class GiftModuleTests(unittest.TestCase):
    def run_module(self, pending=False, effect=None, given=None, **config):
        window = SimpleNamespace(visible_monitors=[])
        native = SimpleNamespace(hwnd_window=window)
        window.visible_monitors.append(native)
        task = SimpleNamespace(config=config, executor=SimpleNamespace(
            interaction=SimpleNamespace(foreground_input=lambda: native)))
        gateway = SimpleNamespace(journal=Mock(has_pending=lambda: pending, assert_clear=Mock()))
        with patch.object(gift, 'GiftRun') as cls:
            cls.return_value.given, cls.return_value.bought, cls.return_value.actions = given or {}, {}, len(given or {})
            cls.return_value.summary.return_value = '已送'
            cls.return_value.run.side_effect = effect or ['说明']
            result = gift.GiftModule().run(task, Mock(assert_valid=Mock()), gateway)
        return result, window, cls

    def test_result_states(self):
        result, window, _ = self.run_module(given={'甲': 3, '乙': 1})
        self.assertEqual((result.status, result.verified_actions, result.returned_home), (ModuleStatus.COMPLETED, 2, True))
        self.assertEqual(window.visible_monitors, [])
        self.assertEqual(self.run_module()[0].status, ModuleStatus.SKIPPED_NO_WORK)
        self.assertEqual(self.run_module(effect=RuntimeError('停'))[0].status, ModuleStatus.FAILED)
        self.assertEqual(self.run_module(effect=RuntimeError('停'), given={'甲': 1})[0].note, '停；已送')
        self.assertEqual(self.run_module(effect=RuntimeError('停'), pending=True)[0].status, ModuleStatus.UNCERTAIN)

    def test_a_stopped_round_goes_back_page_by_page(self):
        for places, back, pressed in (([gift.HOME], True, 0), ([None, 'companions', gift.MENU, gift.HOME], True, 3),
                                      ([None]*9, False, 8), ([None, RuntimeError('按住 F10')], False, 1)):
            run = gift.GiftRun(Mock(), Mock(), Mock(), Mock(), rules.settings({}))
            run.wait, run.back = Mock(side_effect=places), Mock()
            self.assertEqual((run.retreat(), run.back.call_count), (back, pressed))

    def test_bad_settings_send_nothing(self):
        for config in ({rules.PEOPLE: 0}, {rules.EACH: True}, {rules.ORDER: ''}):
            result, _, cls = self.run_module(**config)
            self.assertEqual(result.status, ModuleStatus.NOT_AUTHORIZED)
            cls.assert_not_called()


@unittest.skipIf(np is None, '需要 NumPy 和 OpenCV')
class DailyRoundTests(unittest.TestCase):
    """真的任务设置、模块列表和总调度，只替换送礼与足迹各自的操作。"""

    def play(self, stop=None, home=True, **config):
        task, _ = load_task()
        native = SimpleNamespace(hwnd_window=SimpleNamespace(visible_monitors=[]))
        task.executor.interaction = SimpleNamespace(foreground_input=Mock(return_value=native))
        task.config.update({'自动执行授权': True, '城市地产': False, '邮件': False, '侦探行令': False, **config})
        order = []

        def roam(*_, **__):
            order.append('roam')
            return ModuleResult('roam', ModuleStatus.COMPLETED, returned_home=True)

        def give():
            order.append('gift')
            if stop:
                raise RuntimeError(stop)
            return '说明'
        with patch.object(gift, 'GiftRun') as cls, patch.object(RoamModule, 'run', roam):
            cls.return_value.configure_mock(given={}, bought={}, actions=0)
            cls.return_value.run.side_effect, cls.return_value.retreat.return_value = give, home
            DailyOrchestrator(task, task.build_modules(), ActionGateway(task, NoPendingJournal())).run()
        return order, cls, task.executor.interaction.foreground_input

    def test_switched_off_by_default_nothing_is_opened_or_bought(self):
        for config in ({}, {rules.ENABLED: False}):
            order, cls, native = self.play(**config)
            self.assertEqual(order, ['roam'])
            cls.assert_not_called()
            native.assert_not_called()

    def test_switched_on_it_runs_before_the_footprints(self):
        self.assertEqual(self.play(**{rules.ENABLED: True})[0], ['gift', 'roam'])

    def test_nothing_is_pressed_after_a_stop_signal_even_once_the_key_is_up(self):
        """停手信号只响一下：之后窗口、按键和 F10 都正常，不拦住的话会一路按 Esc 退回去。"""
        from src.daily_flow.window_retry import INTERRUPTIONS, UNCLEAR_INPUT, blocked, hard_stop
        self.addCleanup(INTERRUPTIONS.clear)
        cases = [(lambda: RuntimeError('没有打开角色列表'), 8, ['gift']),    # 对照：普通失败会退回，按满 8 次仍没回到大世界
                 (lambda: hard_stop('光标偏移，停止点击。'), 0, ['gift']),
                 (lambda: hard_stop('按下 F10，停止本次前台操作'), 0, ['gift']),
                 (lambda: hard_stop(UNCLEAR_INPUT), 0, ['gift']),
                 (lambda: blocked('窗口被遮挡'), 0, ['gift', 'gift', 'roam'])]     # 遮挡恢复后由总调度从这一项继续
        for signal, pressed, expected in cases:
            with self.subTest(str(signal())):
                order, native = self.interrupted(signal)
                self.assertEqual(order, expected)
                self.assertEqual(native.send_reward_esc.call_count, pressed)

    def interrupted(self, signal):
        """第一次送礼时收到 signal，之后一切正常。退回用的是真的 GiftRun。"""
        task, _ = load_task()
        native = Mock(hwnd_window=SimpleNamespace(visible_monitors=[]))
        task.executor.interaction = SimpleNamespace(foreground_input=lambda: native)
        task.wait_window_ready = lambda *_: True
        task.config.update({'自动执行授权': True, '城市地产': False, '邮件': False, '侦探行令': False, rules.ENABLED: True})
        order, signals = [], [signal]

        def give(_run):
            order.append('gift')
            if signals:
                raise signals.pop()()
            return '说明'

        def roam(*_, **__):
            order.append('roam')
            return ModuleResult('roam', ModuleStatus.COMPLETED, returned_home=True)
        with patch.object(gift.GiftRun, 'run', give), patch.object(gift.GiftRun, 'wait', lambda *_: None), \
                patch.object(RoamModule, 'run', roam):
            DailyOrchestrator(task, task.build_modules(), ActionGateway(task, NoPendingJournal())).run()
        return order, native

    def test_a_failed_gift_does_not_cost_the_footprints(self):
        self.assertEqual(self.play('没有打开角色列表', **{rules.ENABLED: True})[0], ['gift', 'roam'])
        self.assertEqual(self.play('没有打开角色列表', home=False, **{rules.ENABLED: True})[0], ['gift'])


if __name__ == '__main__':
    unittest.main()
