"""State retained for one hotel task, independent of its eventual room count."""
from dataclasses import dataclass, field


@dataclass
class HotelRound:
    """一局的完成情况。每个宝箱房的胜利和领奖分开记，退出结算也确认后才算完成一轮。"""
    won: set = field(default_factory=set)        # 战后回到选门提示或通关结算的宝箱房
    claimed: dict = field(default_factory=dict)  # 房号 → 已核验扣掉的精力
    skipped: set = field(default_factory=set)    # 没开领奖，或确认房里没有宝箱
    short: str = ''                              # 精力不够、放弃了宝箱的说明；这一局不算按设置完成
    left: bool = False                           # 退出结算后已回到旅馆页面或大世界

    @property
    def complete(self):
        return self.left and bool(self.won) and all(
            room in self.claimed or room in self.skipped for room in self.won)


class HotelProgress:
    def __init__(self):
        self.room = None
        self.candidate = None
        self.conflict = False
        self.door_walked = False
        self.passed = False   # 看着走过了门，下一间的房号还没核对
        self.provisional = False
        self.sent = set()
        self.buff_groups = {}
        self.pending_card = None
        self.pending_names = None
        self.pending_choice = None

    def new_buff_group(self, kind, names):
        # 类别之间不共享已领记录。原页重现、换序或单个字误识别都不足以认定新组。
        old_groups = self.buff_groups.get(kind, ())
        return bool(names and old_groups and all(
            old and len(set(names) - set(old)) >= 2 for old in old_groups))

    def _reset_actions(self):
        self.sent.clear()
        self.buff_groups.clear()
        self.pending_card = None
        self.pending_names = self.pending_choice = None

    @property
    def next_room(self):
        """过门后该到的房间；没看着走过门、或已是末房时为 None。"""
        if self.passed and self.room and self.room[0] < self.room[1]:
            return self.room[0] + 1, self.room[1]
        return None

    def observe(self, raw):
        """连续两次读到同一个房号才算。刚看着走过门时，读到一次正好是下一间就算。"""
        stable = raw is not None and (raw == self.candidate or raw == self.next_room)
        self.candidate = raw
        if raw is not None and raw == self.room:
            self.passed = False                # 还读得到原来的房号，其实没过去
        if raw is None or raw == self.room or not stable:
            return False
        if self.room is not None:
            current, total = self.room
            if not self.door_walked or raw != (current + 1, total):
                self.conflict = True
                return False
        return self._enter(raw)

    def enter_next(self):
        """一进门就开打时左上角没有房号：走过了门又开打，就是下一间。打完读到的房号仍会核对。"""
        room = self.next_room
        return bool(room) and not self.provisional and self._enter(room)

    def _enter(self, room):
        self.room = room
        self.door_walked = self.passed = False
        # A battle/cards started provisionally after seeing the transition
        # belong to the newly verified room, not a second copy of that room.
        if not self.provisional:
            self._reset_actions()
        self.provisional = False
        return True

    def begin_provisional(self):
        if not self.provisional:
            self.provisional = True
            self._reset_actions()
