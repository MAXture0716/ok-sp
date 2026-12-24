"""自动悬赏：在万事公契栏接一个悬赏 → 做前置目标（打，或者问话找线索）→ 打悬赏目标 → 接下一个。

没有固定路线：目标在哪由游戏自己在地图上标出，快速移动过去后，照画面里的星标走到跟前再宣战或对话。
游戏一次只能接一个悬赏，所以做不了时停在那里，说清卡在哪一步；不放弃悬赏，也不花任何东西。"""
from dataclasses import dataclass
from math import atan2, degrees
from time import monotonic

from src.daily_flow.frame_gate import FrameGate
from src.daily_flow.key_runtime import check_key_runtime
from src.daily_flow.modules import bounty_ui as ui, story
from src.daily_flow.modules.combat import run_combat
from src.daily_flow.modules.marker_vision import BOUNTY, FOCAL
from src.daily_flow.modules.marker_walk import ARRIVED, DEGREES, Eyes, walk_to
from src.daily_flow.modules.pc_ui import read_pc
from src.daily_flow.modules.reward_ui import HOME, MENU
from src.resolution import supported_size

LIMIT, WAIT, SKIP = '最多做几个悬赏', '等告示板补新悬赏', '跳过这些悬赏'
DEFAULTS = {LIMIT: 0, WAIT: True, SKIP: ''}
DESCRIPTIONS = {LIMIT: '0 表示不限，一直做到告示板上没有为止。',
                WAIT: '接走一个后约 5 分钟补新的；关闭则做完板上现有的就停。',
                SKIP: '写名字里的几个字就行，用逗号分隔。'}
PROGRESS, DONE = '悬赏进度', '悬赏完成'

SECOND = '主菜单第二页'
AGAIN = 'again'
OPEN, SHUT = 'open', 'shut'
NONE, HELD = 'none', 'held'
STAGES = 6          # 一个悬赏最多做几个目标：前置加悬赏目标
APPROACHES = 2      # 没走到跟前时，最多重新传送几次
NEAR = 6            # 离目标这么多米以内才去看「宣战」「对话」，省下读字的时间
FIGHT_LOST = 8.     # 战斗画面消失多少秒算打完，和常驻自动战斗相同（大招演出约 6 秒）
FIGHT = 900         # 同一个目标最多打多少秒
TALK, TALK_LOST = 120, 2.   # 一段对话最多跳多少秒；剧情按钮消失多少秒算说完，和自动剧情相同
VIEWS = 's'*6 + 'w'*9       # 观察人物时镜头怎么找：从脸往下到脚，再往上回到脸
CLUE_CLICKS = 30    # 找线索最多点几下
BOARD_STEPS = 16    # 走向告示板最多几小步
RETRY = 1.5         # 点了多久没反应就看看要不要再点


@dataclass(frozen=True)
class Plan:
    limit: int
    wait: bool
    skip: tuple[str, ...]


def settings(config):
    """整理设置。数字超出范围时按最近的算，跳过名单按逗号或顿号拆开。"""
    values = {key: config.get(key, default) for key, default in DEFAULTS.items()}
    skip = str(values[SKIP] or '')
    for mark in '，、；;':
        skip = skip.replace(mark, ',')
    limit = values[LIMIT] if type(values[LIMIT]) is int else 0
    return Plan(max(0, limit), values[WAIT] is not False, tuple(filter(None, (word.strip() for word in skip.split(',')))))


class BountyRun:
    """一轮悬赏。每一步都等到画面确认才走下一步；等不到就抛出，由任务报告停在哪里。"""

    def __init__(self, task, native, lease, journal, plan):
        self.task, self.native, self.lease, self.journal, self.plan = task, native, lease, journal, plan
        self.gate, self.done = FrameGate(), []

    # ---- 共用 ----
    def guard(self):
        self.lease.assert_valid()
        check_key_runtime(self.task)
        self.task.check_exit_policy()
        self.native.check()
        window = self.task.executor.method.hwnd_window
        if (not supported_size(self.native.size) or window is not self.native.hwnd_window
                or window.hwnd != self.native.target):
            raise RuntimeError('自动悬赏时窗口或客户区变化')

    def frame(self):
        self.guard()
        return self.gate.accept(self.task.next_frame(), self.task.executor, client_size=self.native.size)

    def wait(self, check, seconds, missing=None):
        """连续两帧结果相同才算数，读得再慢也至少看两帧。超时返回 None；给了 missing 就抛出。"""
        end, previous, seen = monotonic() + seconds, None, 0
        while seen < 2 or monotonic() < end:
            value, seen = check(self.frame()), seen + 1
            if value and value == previous:
                return value
            previous = value
            self.task.sleep(.1)
        if missing:
            raise RuntimeError(missing)
        return None

    def act(self, action, still, check, missing, *, seconds=12.):
        """做一次动作并等结果 check。刚切页时游戏会吞掉点击：过一会儿原来的画面 still 还在就再做一次，
        已经不在就只等，免得点到下一页上。"""
        end = monotonic() + seconds
        action()
        while monotonic() < end:
            value = self.wait(check, RETRY)
            if value:
                return value
            if self.wait(still, .5):
                action()
        raise RuntimeError(missing)

    def click(self, name, point):
        self.native.click_client('bounty_' + name, point, self.guard)

    def say(self, text):
        self.task.info_set(PROGRESS, text)

    def turned_to(self, name):
        return lambda frame: ui.title(frame, self.task) == name

    def world(self, frame):
        return read_pc(frame, self.task, self.task.executor.feature_set, 'detective').page == HOME

    def place(self, frame):
        """现在在哪：缉录、告示板、大世界、主菜单第一页或第二页，其他画面为 None。"""
        name = ui.title(frame, self.task)
        if name:
            return name
        page = read_pc(frame, self.task, self.task.executor.feature_set, 'detective').page
        if page in (HOME, MENU):
            return page
        return SECOND if ui.menu_entry(frame, self.task) else None

    def where(self):
        return self.wait(self.place, 15, '没有认出大世界、主菜单、万事公契栏或悬赏缉录，请回到大世界再启动')

    def leave(self):
        """从缉录、告示板或主菜单第二页退回大世界。检查战斗设置、接着跑别的任务都要从那里开始。"""
        while (here := self.where()) not in (HOME, MENU):
            self.act(lambda: self.native.send_reward_esc(self.guard), lambda frame: self.place(frame) == here,
                     lambda frame: self.place(frame) not in (None, here), '没有退回大世界')

    # ---- 缉录 ----
    def open_case(self):
        """从大世界、主菜单、告示板或缉录页本身走到缉录页。"""
        task = self.task
        place = self.where()
        if place == ui.CASE:
            return
        if place == ui.BOARD:
            self.act(lambda: self.click('case', ui.CASE_BUTTON), self.turned_to(ui.BOARD), self.turned_to(ui.CASE),
                     '没有从告示板打开悬赏缉录')
            return
        if place == HOME:
            place = self.act(lambda: self.native.send_reward_esc(self.guard), self.world,
                             lambda frame: at if (at := self.place(frame)) in (MENU, SECOND) else None, '没有打开主菜单')
        entry = lambda frame: ui.menu_entry(frame, task)
        point = (self.act(lambda: self.click('next', ui.MENU_NEXT), lambda frame: self.place(frame) == MENU, entry,
                          '主菜单第二页没找到「悬赏缉录」')
                 if place == MENU else self.wait(entry, 5, '主菜单第二页没找到「悬赏缉录」'))
        self.act(lambda: self.click('case', point), entry, self.turned_to(ui.CASE), '没有打开悬赏缉录')

    def sheet(self, frame):
        """缉录页右侧的目标说明：OPEN 开着，SHUT 没开；不在缉录页时为 None。"""
        if ui.title(frame, self.task) != ui.CASE:
            return None
        return OPEN if ui.panel(frame, self.task) else SHUT

    def close_panel(self):
        """目标说明开着就关掉。它的返回键和整页的关闭键在同一个位置，所以看到说明才点。"""
        if self.wait(self.sheet, 6, '没有认出悬赏缉录页') == OPEN:
            self.act(lambda: self.click('back', ui.PANEL_BACK), lambda frame: self.sheet(frame) == OPEN,
                     lambda frame: self.sheet(frame) == SHUT, '目标说明没有关闭')

    def look_at(self, point):
        """点一个头像，返回右侧的目标说明。"""
        return self.act(lambda: self.click('portrait', point), lambda frame: self.sheet(frame) == SHUT,
                        lambda frame: ui.panel(frame, self.task), '没有打开目标说明')

    def choose(self):
        """点开下一个目标，停在它的说明上。悬赏目标解锁了就选它，否则挑一个没做的前置，先挑要打的。"""
        task = self.task
        named = lambda frame: bool(ui.target(frame, task))
        self.close_panel()
        found = self.wait(lambda frame: ui.leads(frame, task), 4) or ()     # 头像都摆好了，页面才算打开完
        known = self.wait(named, 1.5)   # 有的悬赏目标起初是个问号，没有名字
        if known:
            panel = self.look_at(ui.BIG)
            if panel.ready:
                return panel
            self.close_panel()
        left, talk = [point for point, complete in found if not complete], None
        for point in left:
            panel = self.look_at(point)
            if panel.ready and not panel.fight:     # 敌人预览可能晚一点才显示
                panel = self.wait(lambda frame: (seen := ui.panel(frame, task)) and seen.fight and seen, 1.5) or panel
            if panel.ready and (panel.fight or point == left[-1]):
                return panel
            talk = point if panel.ready else talk
            self.close_panel()
        if talk:
            return self.look_at(talk)
        if left or known or not found:
            raise RuntimeError('悬赏目标还没解锁，也没有能追踪的前置目标')
        # 问号目标的线索找齐了：点一下才揭晓，同时多出新的前置。
        self.act(lambda: self.click('portrait', ui.BIG), lambda frame: not named(frame), named, '线索找齐了，但没有揭晓悬赏目标')
        return self.choose()

    # ---- 路上 ----
    def travel(self, name, still):
        """点 still 找到的按钮打开地图，再点「快速移动」；附近没有时点「前往」去最近的思维图钉。回到大世界后返回。"""
        task = self.task

        def offered(frame):
            return next(((name, point) for name in (ui.TRAVEL, ui.GOTO) if (point := ui.button(frame, task, name))), None)
        opener = self.wait(still, 5, '目标说明里没有「追踪调查」' if name == 'track' else '悬赏缉录里没有「前往万事公契栏」')
        way, point = self.act(lambda: self.click(name, opener), still, offered, '地图上没有「快速移动」或「前往」')
        if way == ui.GOTO:
            asked = lambda frame: ui.confirm(frame, task)
            confirm = self.act(lambda: self.click('goto', point), offered, asked, '点了「前往」没有出现确认框')
            self.act(lambda: self.click('confirm', confirm), asked, lambda frame: asked(frame) is None, '点了「确认」没有反应')
        else:
            self.act(lambda: self.click('travel', point), offered, lambda frame: offered(frame) is None, '点了「快速移动」没有反应')
        self.wait(self.world, 60, '传送后没有回到大世界')

    def approach(self, panel):
        """照星标走到能宣战或对话的地方，返回走路的结果。有的目标会自己扑上来，开打了也算走到。"""
        def near(sight):
            if sight.metres is not None and sight.metres > NEAR:
                return False
            if panel.fight:
                return ui.challenge(sight.picture, self.task) or self.fighting(sight.picture)
            return ui.prompt(sight.picture, self.task, ui.TALK)
        return walk_to(self.native, Eyes(self.frame, self.task, BOUNTY), self.guard, arrived=near)

    def reach(self, panel):
        """传送并走到目标跟前。没走到就重新传送一次；还不行就停下。"""
        for left in reversed(range(APPROACHES)):
            self.say(f'去找「{panel.name}」')
            self.travel('track', lambda frame: ui.button(frame, self.task, ui.TRACK))
            end = self.approach(panel)
            if end.action == ARRIVED:
                return panel
            if not left:
                raise RuntimeError(f'没走到「{panel.name}」跟前：{end.reason}')
            self.say(f'{end.reason}，重新传送再试')
            self.open_case()
            panel = self.choose()

    # ---- 打 ----
    def settle(self, result):
        """从结算页回到缉录页，返回结算上写的结果，如「悬赏目标已达成」。"""
        kind, point = result
        self.act(lambda: self.click('settled', point), lambda frame: ui.outcome(frame, self.task), self.turned_to(ui.CASE),
                 '没有从结算回到悬赏缉录')
        return kind

    def fighting(self, frame):
        return ui.remaining(frame, self.task) is not None

    def fight(self, panel):
        """宣战并打完。对方已经动手时不用再宣战。"""
        task = self.task
        self.say(f'和「{panel.name}」打')
        if not self.wait(self.fighting, 0):
            self.act(lambda: self.click('challenge', ui.GROUND), lambda frame: ui.challenge(frame, task), self.fighting,
                     f'对「{panel.name}」宣战后没有开打')
        end = monotonic() + FIGHT

        def settled(frame):
            return ui.outcome(frame, task) or (AGAIN if ui.remaining(frame, task) else None)
        while True:
            run_combat(task, self.native, self.lease, self.journal, untimed=True, lost_after=FIGHT_LOST)
            result = self.wait(settled, 25)
            if result is None:
                raise RuntimeError(f'和「{panel.name}」打完后没看到结算，请看看停在哪里')
            if result[0] == ui.BEATEN:
                self.act(lambda: self.click('revive', result[1]), lambda frame: ui.outcome(frame, task), self.world,
                         '战斗失败后点了「复苏」没有反应', seconds=60)
                raise RuntimeError(f'没打过「{panel.name}」，已复苏回到大世界，悬赏还留着')
            if result != AGAIN:
                break
            if monotonic() >= end:
                raise RuntimeError(f'「{panel.name}」打了太久还没打完')
        return self.settle(result)

    # ---- 问话 ----
    def ask(self, panel):
        """对话并跳过剧情；接着要观察这个人时，把线索找齐。"""
        task, name = self.task, panel.name
        self.say(f'问「{name}」')
        self.act(lambda: self.native.activity_keys(('f',), .06, self.guard), lambda frame: ui.prompt(frame, task, ui.TALK),
                 lambda frame: story.skip_button(frame)[0] >= story.SKIP_SCORE, f'没和「{name}」说上话')
        self.skip_talk()
        after = self.wait(lambda frame: ui.outcome(frame, task) or ui.clues(frame, task), 15,
                          f'和「{name}」说完话后没看到结果，请手动做完这一步再启动')
        return self.settle(self.observe(name) if type(after) is str else after)

    def skip_talk(self):
        """把这段剧情跳过去：有选项就按 F 选当前项，其余点右上角的「跳过」。"""
        def state(frame):
            point = story.summary_skip(frame, self.task)
            if point:
                return 'confirm', point
            score, point = story.skip_button(frame)
            if score < story.SKIP_SCORE:
                return None
            return ('option', None) if story.option_key(frame)[0] >= story.OPTION_SCORE else ('skip', point)
        end = monotonic() + TALK
        while found := self.wait(state, TALK_LOST):
            if monotonic() > end:
                raise RuntimeError('对话一直没有结束，请手动看完再启动')
            action, point = found
            if action == 'option':
                self.native.activity_keys(('f',), .06, self.guard)
            else:
                self.click(action, point)
            self.task.sleep(.5)

    def observe(self, name):
        """在人身上找齐线索并结束观察，返回结算。每条线索处有个白色眼睛图标，画面里没有就上下移镜头；
        图标会随光标轻轻晃，没点中就照新位置再点。"""
        task, views, clicks = self.task, iter(VIEWS), 0
        self.say(f'在「{name}」身上找线索')
        while (count := self.wait(lambda frame: ui.clues(frame, task), 8, f'看不出「{name}」身上还差几条线索')) != ui.FINISH:
            spots = ui.eyes(self.frame())
            view = None if spots else next(views, None)
            clicks += bool(spots)
            if clicks > CLUE_CLICKS or not (spots or view):
                raise RuntimeError(f'「{name}」身上的线索没找齐（{count}），请手动找完再启动')
            if spots:
                self.click('clue', spots[0])
            else:
                self.native.activity_keys((view,), .4, self.guard, release_when=lambda: False)
            task.sleep(.4)
        finish = lambda frame: ui.button(frame, task, ui.FINISH)
        point = self.wait(finish, 5, '没找到「结束观察」')
        return self.act(lambda: self.click('finish', point), finish, lambda frame: ui.outcome(frame, task), '点了「结束观察」没有反应')

    def solve(self):
        """把手上这个悬赏做完，返回它的名字。"""
        for _ in range(STAGES):
            panel = self.reach(self.choose())
            if (self.fight if panel.fight else self.ask)(panel) == ui.CAUGHT:
                return panel.name
        raise RuntimeError(f'这个悬赏做了 {STAGES} 个目标还没完成，请手动看看')

    # ---- 告示板 ----
    def open_board(self):
        """从大世界里告示板附近走到跟前并打开。快速移动的落点正对告示板，偏了就照板上方的名字对准。"""
        task = self.task
        for _ in range(BOARD_STEPS):
            frame = self.frame()
            if ui.prompt(frame, task, ui.BOARD):
                self.act(lambda: self.native.activity_keys(('f',), .06, self.guard),
                         lambda frame: ui.prompt(frame, task, ui.BOARD), self.turned_to(ui.BOARD), '按 F 没有打开万事公契栏')
                return
            label = ui.board_label(frame, task)
            off = degrees(atan2(label[0]-960, FOCAL)) if label else 0
            if abs(off) > 15:
                self.native.hotel_turn_step(max(-600, min(600, round(off*.9/DEGREES))), self.guard)
            else:
                self.native.activity_keys(('w',), .3, self.guard, release_when=lambda: False)
            task.sleep(.3)
        raise RuntimeError('没走到万事公契栏跟前')

    def wanted(self, name):
        return bool(name) and not any(word in name for word in self.plan.skip)

    def pick(self):
        """板上第一个要做的是第几格；没有时按设置等新的。等不到或不等时返回 None。"""
        names = lambda slots: tuple(slot.name or '' for slot in slots)

        def dealt(frame):
            """海报是一张张翻出来的，每格都有名字或刷新时间才算摆好。"""
            slots = ui.slots(frame, self.task)
            return names(slots) if slots and all(slot.name or slot.wait is not None for slot in slots) else None
        while True:
            found = self.wait(dealt, 5) or self.wait(lambda frame: names(ui.slots(frame, self.task)), 3, '没有读出万事公契栏上的悬赏')
            index = next((i for i, name in enumerate(found) if self.wanted(name)), None)
            if index is not None:
                return index, found[index]
            waits = [slot.wait for slot in ui.slots(self.frame(), self.task) if slot.wait is not None]
            if not waits or not self.plan.wait:
                return None
            self.rest(min(waits) + 2)

    def rest(self, seconds):
        """停在告示板上等补新的，每秒检查一次能不能继续。"""
        end = monotonic() + min(seconds, 360)
        while (left := end - monotonic()) > 0:
            self.guard()
            self.say(f'等告示板补新悬赏，约 {left:.0f} 秒')
            self.task.sleep(1)

    def take(self):
        """去告示板接一个，返回名字，停在缉录页；没有可接的返回 None。"""
        task = self.task
        self.say('去万事公契栏')
        self.travel('board', lambda frame: ui.vacant(frame, task))
        self.open_board()
        chosen = self.pick()
        if chosen is None:
            return None
        index, name = chosen
        self.say(f'接下「{name}」')
        offer = lambda frame: ui.accept(frame, task)
        accept = self.act(lambda: self.click('poster', ui.POSTERS[index]), self.turned_to(ui.BOARD), offer,
                          f'没有打开「{name}」的悬赏令')
        self.act(lambda: self.click('accept', accept), offer,
                 lambda frame: (slots := ui.slots(frame, task)) and slots[index].name is None, f'没有确认接到「{name}」')
        self.open_case()
        return name

    def run(self):
        """做到没有可接的，或到了设定的个数。返回本次的结果说明。"""
        task, plan = self.task, self.plan
        while True:
            self.open_case()
            held = self.wait(lambda frame: NONE if ui.vacant(frame, task) else HELD if ui.target(frame, task) or ui.leads(frame, task) else None, 6,
                             '悬赏缉录里没读出现在的悬赏')
            if held == NONE:
                if plan.limit and len(self.done) >= plan.limit:
                    return self.finish('已做到设定的个数')
                if self.take() is None:
                    return self.finish('万事公契栏上没有可接的悬赏了')
            self.done.append(self.solve())
            task.info_set(DONE, f'{len(self.done)} 个：' + '、'.join(self.done))

    def finish(self, reason):
        """退回大世界，返回本次的结果说明。"""
        self.leave()
        return f'{reason}，本次完成 {len(self.done)} 个悬赏'
