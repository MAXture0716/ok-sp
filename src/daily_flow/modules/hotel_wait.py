"""旅馆过门后核对房号、等玩家松手和保留进度重进。输入仍由旅馆主流程执行。"""
from typing import NamedTuple

from src.daily_flow.modules import hotel_door, hotel_entry, hotel_special
from src.daily_flow.modules.hotel_walk import GONE, PASSED


NEXT_DOOR = '走向下一扇门', 'door'
MAX_PASSES = 3  # 在同一间房最多走几趟
MAX_ROOM_REENTERS = 1
LOAD_SECONDS = 90.  # 退出、保留进度或续订后要读图，实测 15~33 秒
HAND_SECONDS = 180.
HANDS_OFF = 1.  # 走路时常松一下再按，等松手这么久才接着来
TAKEN_OVER = '检测到手动按键，停止活动输入。'


class Decision(NamedTuple):
    delay: float = 0
    stop: str = ''
    status: str = ''
    action: tuple | str | None = None
    resume: bool = False
    timeout: bool = False


def stop(message):
    return Decision(stop=message)


class DoorWait:
    def __init__(self, run):
        self.run = run
        self.passes = self.reenters = 0
        self.halted = None  # 一时读不到房号而停下的那一趟
        self.by_hand = None  # 等不到玩家进门时的停止说明
        self.pressed = 0.
        self.outside = 0
        self.reenter_room = self.phase = None

    def walked(self, action):
        # 只读不到房号还不算换房。再见原房号就接着走，读到下一间或开打才算。
        self.run.passed = action in (PASSED, GONE)
        self.run.next_seen = action == PASSED
        if action != GONE:
            self.halted = None

    def can_walk(self):
        return self.passes < MAX_PASSES or self.halted is not None

    def observe(self, raw, battle):
        """沿用房号的两帧核对。走门时见过下一间算一帧，进门就开打时先按下一间记。"""
        run = self.run
        if not (run.observe(raw) or battle == 'on' and raw is None and run.enter_next()):
            return False
        self.passes = self.reenters = 0
        self.halted = None
        if self.by_hand:
            self.by_hand = TAKEN_OVER  # 已进门，只等松手
        return True

    def wait_by_hand(self, message):
        self.by_hand = message
        self.run.door_walked, self.run.passed = True, False

    def step(self, clock, raw, changed, loading, pressing, outside):
        """先查冲突。手动走门时先记按键时间，再读退出画面，识别耗时也算进等待。"""
        if self.run.conflict:
            return stop('房号或总数与已确认进度不符，未继续输入。')
        if not self.by_hand:
            # 选牌、补给、末房等有自己的超时说明，仍交回主流程按原顺序核对。
            return Decision(timeout=clock()-changed > (75 if loading else 30))
        if pressing():
            self.pressed = clock()
        self.hands_off = clock()-self.pressed >= HANDS_OFF
        self.outside = self.outside+1 if raw is None and outside() else 0
        if self.by_hand == TAKEN_OVER and self.hands_off:
            return Decision(resume=True)
        if clock()-changed >= HAND_SECONDS or self.outside >= 2:
            return stop(self.by_hand)
        return Decision(.12)

    def waiting(self, action):
        # 松手后仍在原房时可以接战斗或弹窗，不能再去找门。
        return self.by_hand and (not self.hands_off or not action or action == NEXT_DOOR)

    def timeout_reason(self, raw):
        if self.passes:
            return '走门后没有进入下一间'
        if raw is not None:
            return '在这间房里等不到下一步'

    def begin_reentry(self, clock, authorized, reason):
        room = self.run.room
        if (self.phase or not room or not authorized or room[0] >= room[1]
                or self.reenters >= MAX_ROOM_REENTERS):
            return ''
        self.reenters += 1
        self.reenter_room = room
        self.phase = 'esc_sent'
        self.esc_count = 1
        self.deadline = clock() + LOAD_SECONDS
        self.last_action = clock()
        return f'{reason}，已按 Esc 准备保留进度并续订重进（第 {self.reenters}/{MAX_ROOM_REENTERS} 次）'

    def _click(self, now, button, phase):
        self.phase = phase
        self.button, self.retries, self.misses = button, 0, 0
        self.deadline = now + LOAD_SECONDS
        if phase == 'saved':
            return Decision(.45, status='已点击「保留进度」，等待返回旅馆界面', action=button)
        # 暂停前可能已过门。还没确认下一间时，交给 observe 核对一次。
        self.run.door_walked = self.run.room == self.reenter_room
        return Decision(.60, status='已点击「续订客房」，等待回到房间', action=button)

    def _retry(self, frame, task, expected, elapsed):
        if self.button:
            button = (hotel_special.pause_save_action(frame, task) if self.phase == 'saved'
                      else hotel_entry.renew_action(frame, task, expected=expected))
            self.misses = 0 if button == self.button else self.misses+1
            if self.misses >= 2:  # 那一页变过了，回执再慢也只等，不再点
                self.button = None
            elif not self.misses and self.retries < 3 and elapsed >= 2.:
                self.retries += 1
                return Decision(.18, status=f'「{button[0]}」没点上，再点一次', action=button)
        return Decision(.18)

    def reenter(self, clock, frame, task, raw, home, expected):
        if clock() > self.deadline:
            return stop('保留进度重进超时，已停止输入。')
        now = clock()
        elapsed = now-self.last_action
        if self.phase == 'esc_sent':
            save = hotel_special.pause_save_action(frame, task)
            if save and elapsed >= .6:
                return self._click(now, save, 'saved')
            if elapsed < 3.5:
                return Decision(.15)
            if self.esc_count >= 2:
                return stop('未检测到暂停菜单，无法保留进度重进，已停止输入。')
            self.esc_count += 1
            self.last_action = now
            return Decision(.35, action='esc')

        shown = hotel_entry.page_level(frame, task)
        if shown not in (None, home):
            return stop(f'保留的是「{home}」的进度，打开的却是「{shown}」，没有续订。')
        if self.phase == 'saved':
            renew = hotel_entry.renew_action(frame, task, expected=expected)
            if renew and elapsed >= .6:
                return self._click(now, renew, 'renew_sent')
            lobby = hotel_entry.lobby_level(frame, task, home)
            if lobby and elapsed >= .8:
                return Decision(.45, action=lobby)
        else:
            if raw and self.run.conflict:
                current, total = self.reenter_room
                return stop(f'续订后应在 {current}/{total} 或 {current+1}/{total}，实际房号为 {raw[0]}/{raw[1]}，已停止输入。')
            if raw == self.run.room and (hotel_door.room_prompt(frame, task, progress=raw)
                                         or hotel_entry.room_start(frame, task)
                                         or hotel_entry.start_waiting(frame, task, True)
                                         or hotel_special.event_waiting(frame, task)):
                self.phase = self.reenter_room = None
                self.run.door_walked = self.run.passed = False
                self.passes = 0
                return Decision(.25, status=f'已重新进入 {raw[0]}/{raw[1]}，重新开始寻路', resume=True)
        return self._retry(frame, task, expected, elapsed)
