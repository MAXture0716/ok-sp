"""自动悬赏：读画面的规则，以及用一个小状态机代替游戏走完整流程。不启动游戏，不发真实输入。"""
from contextlib import ExitStack
from types import SimpleNamespace as NS
import unittest
from unittest.mock import Mock, patch

try:
    import cv2
    import numpy as np
    from src.daily_flow import stop_outcome
    from src.daily_flow.failure import Kind, known_cause
    from src.daily_flow.modules import bounty, bounty_ui as ui
    from src.daily_flow.modules.marker_walk import ARRIVED
    from src.daily_flow.modules.reward_ui import HOME, MENU
except ModuleNotFoundError as error:
    if error.name not in ('numpy', 'cv2'):
        raise
    bounty = None


@unittest.skipIf(bounty is None, '需要 NumPy 与 OpenCV')
class ReadingTests(unittest.TestCase):
    """画面用坐标当像素值，替身 OCR 由此知道读的是哪一块。words：[(文字, x, y)]。"""

    def setUp(self):
        y, x = np.mgrid[0:1080, 0:1920]
        self.frame = np.dstack((x, y, x)).astype(np.uint16)
        self.words = []
        self.task = NS(ocr=self.ocr)

    def ocr(self, *, frame, threshold, log, screenshot):
        high, wide = frame.shape[:2]
        scale = round(wide / (int(frame[0, -1, 0]) - int(frame[0, 0, 0]) + 1))
        left, top = (int(value) - size//2/scale for value, size in zip(frame[high//2, wide//2], (wide, high)))  # 转平时中心不动
        return [NS(name=text, x=(x-left)*scale-10, y=(y-top)*scale-5, width=20, height=10)
                for text, x, y in self.words if 0 <= (x-left)*scale < wide and 0 <= (y-top)*scale < high]

    def test_page_names_and_entries(self):
        self.assertIsNone(ui.title(self.frame, self.task))
        self.words = [('悬赏缉录', 180, 64), ('前往万事公契栏', 961, 569)]
        self.assertEqual(ui.title(self.frame, self.task), ui.CASE)
        self.assertEqual(ui.vacant(self.frame, self.task), (961, 569))
        self.words = [('回悬赏缉录', 448, 470)]  # 图标有时被读成一个字粘在前面
        self.assertEqual(ui.menu_entry(self.frame, self.task), (448, 470))

    def test_a_name_split_at_the_quotes_is_joined_and_foreign_text_is_left_out(self):
        self.words = [('“狼来了”', 1040, 610), ('非法债主', 860, 612), ('icense', 960, 600)]
        self.assertEqual(ui.target(self.frame, self.task), '非法债主“狼来了”')
        self.words = [('安保部员', 860, 612), ('员“铁心多莉”', 1040, 610)]  # 交界的字两段里都有
        self.assertEqual(ui.target(self.frame, self.task), '安保部员“铁心多莉”')

    def test_panel_tells_locked_targets_and_talk_leads_apart(self):
        self.assertIsNone(ui.panel(self.frame, self.task))
        self.words = [('催债打手', 1500, 60), ('未发现悬赏目标', 1621, 988)]
        self.assertEqual(ui.panel(self.frame, self.task), ui.Panel('催债打手', False, False))
        self.words = [('催债打手', 1500, 60), ('追踪调查', 1621, 988)]
        self.assertEqual(ui.panel(self.frame, self.task), ui.Panel('催债打手', True, False))
        for y in (300, 436):  # A 级悬赏多一段「额外效果」，敌人预览会往下移
            self.words[2:] = [('敌人预览', 1420, y)]
            self.assertEqual(ui.panel(self.frame, self.task), ui.Panel('催债打手', True, True))

    def test_only_the_travel_question_is_confirmed(self):
        self.words = [('确认', 1131, 640), ('是否返回登录界面', 960, 530)]
        self.assertIsNone(ui.confirm(self.frame, self.task))
        self.words = [('确认', 1131, 640), ('是否快速移动到距离最近的思维', 960, 510), ('图钉处并追踪目标？', 960, 545)]
        self.assertEqual(ui.confirm(self.frame, self.task), (1131, 640))

    def test_board_slots(self):
        self.words = [('哈曼特', 540, 675), ('银刃', 1400, 675), ('刷新时间00:04:07', 945, 795)]
        self.assertEqual(ui.slots(self.frame, self.task), ())  # 不在告示板上
        self.words.append(('万事公契栏', 190, 64))
        self.assertEqual(ui.slots(self.frame, self.task), (ui.Slot('哈曼特'), ui.Slot(None, 247), ui.Slot('银刃')))

    def test_a_bounty_called_three_question_marks_is_not_an_empty_slot(self):
        self.words = [('万事公契栏', 190, 64), ('？？？', 540, 675), ('？？？', 945, 675), ('???', 1400, 675), ('刷新时间00:04:59', 1400, 795)]
        self.assertEqual(ui.slots(self.frame, self.task), (ui.Slot(None), ui.Slot(None), ui.Slot(None, 299)))  # 海报还没翻完
        for x0, y0, x1, y1 in ui.RANK_AREAS[1:]:
            self.frame[y0+40:y1-40, x0+50:x1-50] = 70, 70, 210     # 红色的等级字母
        self.assertEqual(ui.slots(self.frame, self.task), (ui.Slot(None), ui.Slot(ui.SECRET), ui.Slot(None, 299)))

    def test_tilted_names_are_levelled_before_reading(self):
        """框架会丢掉太斜的字：告示板第一格的名字往右上斜约 14 度，以前一直读不到。"""
        x0, y0, x1, y1 = ui.SLOT_AREAS[0]
        x, y, seen = (x0+x1)//2, (y0+y1)//2, []
        frame = np.zeros((1080, 1920, 3), np.uint8)
        cv2.line(frame, (x-100, y+25), (x+100, y-25), (255, 255, 255), 3)
        ui.read(frame, NS(ocr=lambda frame, **_: seen.append(frame)), ui.SLOT_AREAS[0], tilt=ui.TILTS[0])
        self.assertEqual(seen[0].shape, (y1-y0, x1-x0, 3))
        rows = np.nonzero(seen[0][..., 0] > 128)[0]
        self.assertGreater(len(rows), 300)
        self.assertLess(np.ptp(rows), 8)

    def test_prompt_and_clue_counter(self):
        self.words = [('对话', 1079, 562)]
        self.assertEqual(ui.prompt(self.frame, self.task, ui.TALK), (1079, 562))
        self.assertIsNone(ui.prompt(self.frame, self.task, ui.BOARD))
        self.assertIsNone(ui.clues(self.frame, self.task))
        self.words = [('点击收集线索', 1600, 165), ('1/3', 1780, 165)]
        self.assertEqual(ui.clues(self.frame, self.task), '1/3')
        self.words = [('点击收集线索3/3', 1600, 165)]     # 按钮要过一会儿才出现
        self.assertIsNone(ui.clues(self.frame, self.task))
        self.words = [('继续观察', 1417, 989), ('结束观察', 1726, 988)]
        self.assertEqual(ui.clues(self.frame, self.task), ui.FINISH)

    def test_clue_icons_are_found_on_any_clothes(self):
        def icon(frame, x, y, cloth):   # 白色眼眶，里面透出衣服，中间一颗横的菱形
            t = np.linspace(-1, 1, 65)
            for wide, high, color in ((31, 16, 250), (23, 14, cloth)):
                lid = [np.stack((x+t*wide, y+side*high*(1+np.cos(np.pi*t))/2), 1)[::side] for side in (-1, 1)]
                cv2.fillPoly(frame, [np.round(np.concatenate(lid)*16).astype(np.int32)], (color,)*3, cv2.LINE_AA, 4)
            cv2.fillPoly(frame, [np.array([(x-11, y), (x, y-4), (x+11, y), (x, y+4)])], (250,)*3, cv2.LINE_AA)
        for cloth in (15, 90, 170):
            with self.subTest(cloth):
                frame = np.random.default_rng(1).normal(cloth, 6, (1080, 1920, 3)).clip(0, 255).astype(np.uint8)
                cv2.circle(frame, (500, 300), 25, (250,)*3, 4, cv2.LINE_AA)     # 别的白色圆圈和字不算
                cv2.putText(frame, 'WANTED', (400, 700), cv2.FONT_HERSHEY_SIMPLEX, 1.5, (250,)*3, 4, cv2.LINE_AA)
                self.assertEqual(ui.eyes(frame), [])
                places = [(740, 579), (1317, 1040), (1363, 570)]
                for place in places:
                    icon(frame, *place, cloth)
                found = ui.eyes(frame)
                self.assertEqual(len(found), 3, found)
                for (x, y), (ex, ey) in zip(found, places):
                    self.assertLessEqual(abs(x-ex) + abs(y-ey), 3)

    def test_challenge_objective_and_result(self):
        self.assertFalse(ui.challenge(self.frame, self.task))
        self.assertIsNone(ui.remaining(self.frame, self.task))
        self.words = [('宣战', 1830, 785), ('击败所有敌人：1/3', 190, 270)]
        self.assertTrue(ui.challenge(self.frame, self.task))
        self.assertEqual(ui.remaining(self.frame, self.task), 2)
        self.words = [('悬赏目标已达成', 960, 290), ('查看其他悬赏', 960, 985)]
        self.assertIsNone(ui.outcome(self.frame, self.task))  # 没有「挑战成功」不算
        self.words.append(('挑战成功', 960, 240))
        self.assertEqual(ui.outcome(self.frame, self.task), (ui.CAUGHT, (960, 985)))
        for name in (ui.FOUND, ui.SOLVED):
            self.words = [('挑战成功', 960, 240), (name, 960, 290), ('前往', 960, 985)]
            self.assertEqual(ui.outcome(self.frame, self.task), (name, (960, 985)))
        self.words = [('战斗失败', 958, 242), ('提示', 959, 310), ('复苏', 960, 989)]
        self.assertEqual(ui.outcome(self.frame, self.task), (ui.BEATEN, (960, 989)))

    def test_leads_are_the_circles_around_the_target_with_finished_ones_last(self):
        frame = np.full((1080, 1920, 3), 60, np.uint8)
        for point in ((770, 789), (1168, 786), (966, 640)):  # 最后一个离中间太近，是大头像的花边
            cv2.circle(frame, point, 80, (235, 235, 235), 5, cv2.LINE_AA)
        near = lambda area, point: area[0] < point[0] < area[2] and area[1] < point[1] < area[3]
        with patch.object(ui, 'read', lambda _frame, _task, area: [('Completed', (0, 0))] if near(area, (770, 789)) else []):
            found = ui.leads(frame, None)
        self.assertEqual([complete for _, complete in found], [False, True])
        for (x, y), (ex, ey) in zip((point for point, _ in found), ((1168, 786), (770, 789))):
            self.assertLess(abs(x-ex) + abs(y-ey), 8)


def case(name, *leads, secret=False):
    """接在手上的悬赏。leads 是没做的前置：fight 打、watch 问完话还要找线索、talk 问完话就行。
    做完一个前置就能追踪悬赏目标；secret 的目标起初是问号，前置都做完再点一下才揭晓，并换一批前置。"""
    return NS(name=name, leads=[NS(kind=kind, complete=False) for kind in leads], secret=secret)


class Game:
    """状态机代替游戏。lost 里的点击第一次会被吞掉，和切页时一样。"""

    def __init__(self, board=(), held=None, *, anchored=True, lost=(), walks=()):
        self.page, self.now, self.near = 'world', 0., None
        self.board, self.held = [NS(name=name, wait=None) for name in board], held
        self.anchored, self.lost, self.walks = anchored, set(lost), list(walks)
        self.panel, self.map, self.steps, self.log, self.fights = None, None, 0, [], 0
        self.rounds, self.dealt, self.lag = 1, 0., .05
        self.lines, self.view = [], 0
        self.clues = [1, 3, 3]      # 三条线索各在镜头往下移几次后才看得到
        self.left = []
        self.fierce = False         # 目标会自己扑上来，走近就开打
        self.beaten = False         # 打不过

    # ---- 画面 ----
    def place(self):
        return {'world': HOME, 'menu': MENU, 'case': ui.CASE, 'panel': ui.CASE, 'board': ui.BOARD}.get(self.page)

    def spots(self):
        """前置目标的位置和做完了没有，没做完的在前。"""
        return sorted((((600 + 180*i, 789), lead.complete) for i, lead in enumerate(self.held.leads)), key=lambda lead: lead[1])

    def kind(self, lead):
        return 'fight' if lead == 'big' else self.held.leads[lead].kind

    def look(self):
        if self.page != 'panel':
            return None
        if self.panel == 'big':
            ready = not self.held.leads or any(lead.complete for lead in self.held.leads)
            return ui.Panel(self.held.name, ready, True)
        return ui.Panel(f'前置{self.panel}', True, self.kind(self.panel) == 'fight')

    def at(self, *kinds):
        return self.page == 'world' and self.near not in (None, 'board') and self.kind(self.near) in kinds

    def line(self, kind):
        return self.page == 'talk' and self.lines[0] == kind

    def slots(self):
        for slot in self.board:
            if slot.name is None and slot.wait is not None and self.now >= slot.wait:
                slot.name, slot.wait = '补上的新悬赏', None
        if self.now < self.dealt:  # 海报还没翻完
            return tuple(ui.Slot(None, None) for _ in self.board)
        return tuple(ui.Slot(slot.name, None if slot.wait is None else round(slot.wait - self.now)) for slot in self.board)

    # ---- 输入 ----
    def click(self, name, point, guard):
        guard()
        self.log.append(name)
        if name in self.lost:
            self.lost.discard(name)
            return
        getattr(self, 'on_' + name.removeprefix('bounty_'))(point)

    def on_next(self, _): self.page = 'second'
    def on_case(self, _): self.page = 'case'
    def on_back(self, _): self.page = 'case' if self.page == 'panel' else 'board'  # 没开说明时，同一处是整页的关闭键

    def on_portrait(self, point):
        if self.page == 'panel':  # 说明开着时点头像只会把它关掉
            self.page = 'case'
        elif point == ui.BIG and self.held.secret:
            if all(lead.complete for lead in self.held.leads):
                self.held = case(self.held.name, 'fight', 'fight')
        else:
            self.page, self.panel = 'panel', 'big' if point == ui.BIG else (point[0]-600)//180

    def on_board(self, _): self.page, self.map = 'map', 'board'
    def on_track(self, _): self.page, self.map = 'map', self.panel
    def on_travel(self, _): self.page, self.near, self.steps = 'world', self.map, 0
    def on_goto(self, _): self.page = 'asked'
    def on_confirm(self, _):
        if self.page == 'talk':
            self.speak('confirm')
        else:
            self.page, self.near, self.steps = 'world', self.map, 0

    def on_poster(self, point): self.page, self.panel = 'poster', ui.POSTERS.index(point)

    def on_accept(self, _):
        slot = self.board[self.panel]
        self.held = case('玩耍杰克', 'watch', secret=True) if slot.name == ui.SECRET else case(slot.name, 'fight')
        slot.name, slot.wait, self.page = None, self.now + 300, 'board'

    def on_challenge(self, _): self.page = 'fight'

    def on_settled(self, _):
        self.page = 'case'
        if self.near == 'big':
            self.held = None
        else:
            self.held.leads[self.near].complete = True

    def on_revive(self, _): self.page = 'world'
    def on_skip(self, _): self.speak('skip')
    def on_finish(self, _): self.page = 'result'

    def on_clue(self, point):
        self.left.remove(self.clues.index(self.view) if self.clues.index(self.view) in self.left else point[0])

    def speak(self, how):
        """剧情往下走一句；说完后按前置的种类接着观察或结算。"""
        assert self.lines.pop(0) == how, how
        if not self.lines:
            self.page = 'watch' if self.kind(self.near) == 'watch' else 'result'
            self.left, self.view = list(range(len(self.clues))), 0

    def keys(self, keys, seconds, guard, release_when=None):
        guard()
        self.log.append(keys[0])
        if self.page == 'watch':
            self.view = max(0, min(6, self.view + {'s': 1, 'w': -1}[keys[0]]))
        elif self.page == 'talk':
            self.speak('option')
        elif keys == ('w',):
            self.steps += 1
        elif keys == ('f',) and self.near == 'board':
            self.page, self.dealt = 'board', self.now + 1.5
        elif keys == ('f',):
            self.page, self.lines = 'talk', ['option', 'skip', 'confirm']

    def esc(self, guard):
        guard()
        self.log.append('esc')
        self.page = {'world': 'menu', 'panel': 'case', 'case': 'second'}.get(self.page, 'world')

    # ---- 走路和战斗 ----
    def walk(self, native, see, guard, *, arrived):
        guard()
        assert not arrived(NS(metres=30, picture=self))
        if self.fierce and self.kind(self.near) == 'fight' and not self.walks:
            self.page = 'fight'
            assert arrived(NS(metres=None, picture=self))   # 开打后星标没了，读不到距离
        else:
            assert arrived(NS(metres=3, picture=self))
        return self.walks.pop(0) if self.walks else NS(action=ARRIVED, reason='')

    def combat(self, task, native, lease, journal, **options):
        assert options == {'untimed': True, 'lost_after': bounty.FIGHT_LOST}, options
        self.fights += 1
        if self.fights >= self.rounds:
            self.page = 'result'

    def readers(self):
        on = lambda *pages: self.page in pages
        return {
            'title': lambda f, t: place if (place := self.place()) in (ui.CASE, ui.BOARD) else None,
            'menu_entry': lambda f, t: (448, 470) if on('second') else None,
            'vacant': lambda f, t: (961, 569) if on('case') and self.held is None else None,
            'target': lambda f, t: self.held.name if on('case', 'panel') and self.held and not self.held.secret else None,
            'leads': lambda f, t: self.spots() if on('case') and self.held else [],
            'panel': lambda f, t: self.look(),
            'button': lambda f, t, name: (1621, 988) if (
                name == ui.TRACK and on('panel') or name == (ui.TRAVEL if self.anchored else ui.GOTO) and on('map')
                or name == ui.FINISH and on('watch') and not self.left) else None,
            'confirm': lambda f, t: (1131, 640) if on('asked') else None,
            'slots': lambda f, t: self.slots() if on('board') else (),
            'accept': lambda f, t: (1097, 714) if on('poster') else None,
            'prompt': lambda f, t, name: (1088, 563) if (
                on('world') and self.near == 'board' and self.steps >= 2 if name == ui.BOARD else self.at('talk', 'watch')) else None,
            'board_label': lambda f, t: None,
            'challenge': lambda f, t: self.at('fight'),
            'remaining': lambda f, t: 1 if on('fight') else None,
            'outcome': lambda f, t: ((ui.BEATEN if self.beaten else ui.CAUGHT if self.near == 'big' else
                                      ui.FOUND if self.kind(self.near) == 'fight' else ui.SOLVED), (960, 985)) if on('result') else None,
            'clues': lambda f, t: (f'{len(self.clues)-len(self.left)}/{len(self.clues)}' if self.left else ui.FINISH) if on('watch') else None,
            'eyes': lambda f: [(i, 500) for i in self.left if self.clues[i] == self.view] if on('watch') else [],
        }

    def talking(self):
        """剧情里的三种按钮。"""
        return {'skip_button': lambda f: (.9, (1842, 77)) if self.page == 'talk' else (.3, None),
                'option_key': lambda f: (.9 if self.line('option') else .3, None),
                'summary_skip': lambda f, t: (1254, 845) if self.line('confirm') else None}


@unittest.skipIf(bounty is None, '需要 NumPy 与 OpenCV')
class FlowTests(unittest.TestCase):
    def play(self, game, start=lambda run: run.run(), **config):
        def sleep(seconds):
            game.now += seconds
        self.info = {}
        task = NS(config=config, sleep=sleep, info_set=self.info.__setitem__, check_exit_policy=lambda: None,
                  executor=NS(feature_set=None))
        native = NS(click_client=game.click, activity_keys=game.keys, send_reward_esc=game.esc,
                    hotel_turn_step=lambda step, guard: None)

        def frame(run):
            run.guard()
            game.now += game.lag
            return game
        page = lambda *_: NS(page=game.place() if game.page in ('world', 'menu') else None)
        stubs = [(bounty, dict(monotonic=lambda: game.now, read_pc=page, walk_to=game.walk, Eyes=Mock(), run_combat=game.combat)),
                 (bounty.BountyRun, dict(frame=frame, guard=lambda run: None)), (ui, game.readers()), (bounty.story, game.talking())]
        with ExitStack() as patches:
            for owner, names in stubs:
                for name, stub in names.items():
                    patches.enter_context(patch.object(owner, name, stub))
            return start(bounty.BountyRun(task, native, NS(), NS(), bounty.settings(config)))

    def test_takes_every_bounty_on_the_board_then_ends(self):
        game = Game(['哈曼特', '银刃'])
        self.assertEqual(self.play(game, **{bounty.WAIT: False}), '万事公契栏上没有可接的悬赏了，本次完成 2 个悬赏')
        self.assertEqual(game.fights, 4)  # 每个悬赏先打一个前置，再打目标
        self.assertEqual(self.info[bounty.DONE], '2 个：哈曼特、银刃')
        self.assertEqual(game.page, 'world')

    def test_goes_back_to_the_world_before_the_settings_check(self):
        for page in ('panel', 'case', 'board', 'second'):
            with self.subTest(page):
                game = Game(held=case('狼来了', 'fight'))
                game.page, game.panel = page, 'big'
                self.play(game, bounty.BountyRun.leave)
                self.assertEqual(game.page, 'world')
                self.assertEqual(set(game.log), {'esc'})
        for page in ('world', 'menu'):
            with self.subTest(page):
                game = Game()
                game.page = page
                self.play(game, bounty.BountyRun.leave)
                self.assertEqual(game.log, [])

    def test_goes_on_with_the_bounty_already_held(self):
        game = Game(held=case('狼来了'))
        self.assertEqual(self.play(game, **{bounty.LIMIT: 1}), '已做到设定的个数，本次完成 1 个悬赏')
        self.assertNotIn('bounty_accept', game.log)
        self.assertEqual(game.fights, 1)

    def test_without_an_anchor_nearby_it_goes_to_the_nearest_one(self):
        game = Game(held=case('狼来了', 'fight'), anchored=False)
        self.play(game, **{bounty.LIMIT: 1})
        self.assertEqual(game.log.count('bounty_goto'), 2)
        self.assertEqual(game.log.count('bounty_confirm'), 2)
        self.assertNotIn('bounty_travel', game.log)

    def test_swallowed_clicks_are_repeated(self):
        names = ('next', 'case', 'portrait', 'back', 'track', 'travel', 'challenge', 'settled', 'board', 'poster', 'accept')
        game = Game(['哈曼特'], lost={'bounty_' + name for name in names})
        self.assertIn('完成 1 个悬赏', self.play(game, **{bounty.LIMIT: 1}))
        self.assertEqual(game.lost, set())

    def test_slow_reading_changes_nothing(self):
        game = Game(['哈曼特'], lost={'bounty_portrait', 'bounty_accept'})
        game.lag = .7
        self.assertIn('完成 1 个悬赏', self.play(game, **{bounty.LIMIT: 1}))
        self.assertEqual(game.log.count('bounty_back'), 1)  # 悬赏目标还没解锁，看完它的说明关掉一次

    def test_waits_for_a_new_one_only_when_asked(self):
        game = Game(['哈曼特'])
        self.assertIn('完成 2 个悬赏', self.play(game, **{bounty.LIMIT: 2}))
        self.assertGreater(game.now, 250)
        self.assertEqual(self.info[bounty.DONE], '2 个：哈曼特、补上的新悬赏')

    def test_skipped_names_are_left_on_the_board(self):
        game = Game(['哈曼特', '劫匪头目“银刃”'])
        self.assertIn('完成 1 个悬赏', self.play(game, **{bounty.WAIT: False, bounty.SKIP: '哈曼特'}))
        self.assertEqual([slot.name for slot in game.board], ['哈曼特', None])

    def test_fight_leads_come_before_talk_leads(self):
        game = Game(held=case('狼来了', 'watch', 'fight', 'talk'))
        self.assertIn('完成 1 个悬赏', self.play(game, **{bounty.LIMIT: 1}))
        self.assertEqual((game.fights, game.log.count('f')), (2, 0))

    def test_talk_leads_are_questioned(self):
        game = Game(held=case('狼来了', 'talk'))
        self.assertIn('完成 1 个悬赏', self.play(game, **{bounty.LIMIT: 1}))
        self.assertEqual((game.fights, game.log.count('f')), (1, 2))  # 开口一次，选项一次

    def test_an_unnamed_target_is_revealed_by_finding_clues(self):
        """告示板上写着三个问号的悬赏：问话、找齐三条线索、揭晓名字，再打前置和目标。"""
        for lost in ((), {'bounty_clue', 'bounty_skip', 'bounty_confirm', 'bounty_finish', 'bounty_settled', 'bounty_portrait'}):
            with self.subTest(lost):
                game = Game([ui.SECRET], lost=lost)
                self.assertIn('完成 1 个悬赏', self.play(game, **{bounty.LIMIT: 1}))
                self.assertEqual(self.info[bounty.DONE], '1 个：玩耍杰克')
                self.assertEqual((game.fights, game.log.count('bounty_clue')), (2, 4 if lost else 3))
                self.assertFalse(game.lost)

    def test_clues_that_stay_out_of_sight_stop_the_run(self):
        game = Game(held=case('狼来了', 'watch'))
        game.clues = [1, 3, 99]
        with self.assertRaisesRegex(RuntimeError, r'「前置0」身上的线索没找齐（2/3），请手动找完再启动') as caught:
            self.play(game)
        self.assertEqual(known_cause(str(caught.exception)).kind, Kind.PARTIAL)
        self.assertNotIn('bounty_finish', game.log)

    def test_a_talk_that_never_ends_stops_the_run(self):
        game = Game(held=case('狼来了', 'talk'))
        game.speak = lambda how: None
        with self.assertRaisesRegex(RuntimeError, '对话一直没有结束') as caught:
            self.play(game)
        self.assertEqual(known_cause(str(caught.exception)).kind, Kind.PARTIAL)
        self.assertLess(game.now, 200)

    def test_walks_again_once_and_then_stops_with_the_reason(self):
        lost = NS(action='lost', reason='看不到目标标记超过 4 秒，已松键停下')
        self.assertIn('完成 1 个悬赏', self.play(Game(held=case('狼来了'), walks=[lost]), **{bounty.LIMIT: 1}))
        game = Game(held=case('狼来了'), walks=[lost, lost])
        with self.assertRaisesRegex(RuntimeError, '没走到「狼来了」跟前：看不到目标标记超过 4 秒'):
            self.play(game)
        self.assertNotIn('bounty_challenge', game.log)

    def test_a_target_that_attacks_first_is_fought_without_a_challenge(self):
        game = Game(held=case('赤背蛛', 'talk'))
        game.fierce = True
        self.assertIn('完成 1 个悬赏', self.play(game, **{bounty.LIMIT: 1}))
        self.assertEqual(game.fights, 1)
        self.assertNotIn('bounty_challenge', game.log)

    def test_a_lost_fight_goes_back_to_the_world_and_says_so(self):
        game = Game(held=case('赤背蛛'), lost={'bounty_revive'})
        game.beaten = True
        with self.assertRaisesRegex(RuntimeError, '没打过「赤背蛛」，已复苏回到大世界，悬赏还留着') as caught:
            self.play(game)
        self.assertEqual(known_cause(str(caught.exception)).kind, Kind.PARTIAL)
        self.assertEqual((game.page, game.fights, game.held.name), ('world', 1, '赤背蛛'))

    def test_a_fight_that_is_not_over_goes_on(self):
        game = Game(held=case('狼来了'))
        game.rounds = 3
        self.assertIn('完成 1 个悬赏', self.play(game, **{bounty.LIMIT: 1}))
        self.assertEqual(game.fights, 3)

    def test_an_unknown_screen_gets_no_input(self):
        game = Game()
        game.page = 'login'
        with self.assertRaisesRegex(RuntimeError, '没有认出大世界'):
            self.play(game)
        self.assertEqual(game.log, [])


@unittest.skipIf(bounty is None, '需要 NumPy 与 OpenCV')
class SettingsAndResultTests(unittest.TestCase):
    def test_settings_are_tidied(self):
        self.assertEqual(bounty.settings({}), bounty.Plan(0, True, ()))
        self.assertEqual(bounty.settings({bounty.LIMIT: -3, bounty.WAIT: False, bounty.SKIP: '哈曼特，银刃、 狼来了;'}),
                         bounty.Plan(0, False, ('哈曼特', '银刃', '狼来了')))

    def test_result_says_which_ones_are_done(self):
        run = NS(fresh=lambda: [], start=(), blocked_at_start=lambda name: False, stop=None)
        found = stop_outcome.bounty_result('自动悬赏', '已做到设定的个数，本次完成 1 个悬赏', {bounty.DONE: '1 个：狼来了'}, run)
        self.assertEqual((found.kind, found.retries), (Kind.VERIFIED, '完成 1 个：狼来了'))
        found = stop_outcome.bounty_result('自动悬赏', '万事公契栏上没有可接的悬赏了，本次完成 0 个悬赏', {}, run)
        self.assertEqual(found.kind, Kind.FINISHED)


if __name__ == '__main__':
    unittest.main()
