"""处理已核准的单个觅闻锁箱。调用方负责到达、唯一目标关联、进入转盘和最终同箱复核。"""
from contextlib import suppress
import re

from src.daily_flow.actions import check_task_runtime
from src.daily_flow.contracts import ActionPlan
from src.daily_flow.frame_gate import FrameGate
from src.daily_flow.journal_parse import ID, LONG_DIGITS
from src.daily_flow.key_runtime import check_key_runtime

from .lockbox_read import Dials, Payout, read


def next_turn(panel: Dials, answer: str) -> tuple[str, Dials] | None:
    """返回唯一下一键和按一次后预期的完整盘面。首位的零必须保留。"""
    if (not isinstance(answer, str) or not re.fullmatch('[0-9]{4}', answer)
            or not isinstance(panel, Dials) or not isinstance(panel.digits, str)
            or not re.fullmatch('[0-9]{4}', panel.digits)
            or type(panel.selected) is not int or not 0 <= panel.selected < 4):
        raise ValueError('需要已核准的四位游戏线索、四个盘面数字和唯一选中位')
    digits, i = panel.digits, panel.selected
    if digits == answer:
        return None
    if digits[i] == answer[i]:
        if digits[:i] != answer[:i]:
            return 'a', Dials(digits, i-1)
        return 'd', Dials(digits, i+1)
    difference = (int(answer[i]) - int(digits[i])) % 10
    change = 1 if difference <= 5 else -1
    new = str((int(digits[i]) + change) % 10)
    return ('w' if change == 1 else 's'), Dials(digits[:i] + new + digits[i+1:], i)


class _Driver:
    def __init__(self, native, guard):
        self.native = native
        self.guard = guard

    def send(self, key, boxes):
        if key not in ('w', 's', 'a', 'd'):
            raise ValueError('非转盘按键')
        self.guard()
        self.native.run((key,), .08, lambda: self.guard(holding=True), lambda: False)
        self.guard()  # 已松键，先复核接管与现场许可，再等待转盘变化


def solve(task, gateway, lease, native, *, target_id, answer, check, opened):
    """只在已打开且已和本机点位绑定的转盘上运行。无 F、点击、自动重试或固定按键序列。

    check() 在读图、按键前和松键后检查接管、目标关联和现场许可，异常直接中断。
    持键中由原生驱动和非阻塞任务检查处理 F10、暂停、取消、失焦、租约和超时。
    opened(frame, target_id) 必须从奖励消失后的现场独立验证同一箱已打开，未知返回 False。
    只有末次转动符合答案、连续新帧奖励一致、随后同箱复核通过才返回 Payout。
    """
    if (not isinstance(target_id, str) or not target_id or not ID.fullmatch('dial-' + target_id)
            or LONG_DIGITS.search(target_id) or not callable(check) or not callable(opened)
            or not isinstance(answer, str) or not re.fullmatch('[0-9]{4}', answer)):
        raise ValueError('锁箱目标、线索或核验条件无效')
    root = gateway.journal
    gateway.journal = root.for_module('exploration')
    try:
        return _solve(task, gateway, lease, native, target_id, answer, check, opened)
    finally:
        gateway.journal = root


def _solve(task, gateway, lease, native, target_id, answer, check, opened):
    gate = FrameGate()
    gateway.journal.assert_clear()
    until = gateway.clock() + 90

    def guard(*, holding=False):
        lease.assert_valid()
        if holding:
            check_key_runtime(task)
        else:
            check_task_runtime(task)
        native.check()
        if not holding:  # 调用方也可能等待暂停结束，持键时不能进入
            check()
        if gateway.expired() or gateway.clock() >= until:
            raise RuntimeError('转盘任务超时')

    def capture():
        guard()
        frame = gate.accept(task.next_frame(), task.executor, client_size=native.size)
        value = read(frame, task.executor.ocr_lib('default'))
        guard()
        return frame, value

    def pair():
        _, one = capture()
        task.sleep(.12)
        _, two = capture()
        if not isinstance(one, Dials) or one != two:
            raise RuntimeError('连续两帧没有读到相同的四位转盘，停止操作')
        return one

    def result(expected):
        payout, hits, seen_open = None, 0, 0
        for _ in range(36):
            task.sleep(.18)
            frame, value = capture()
            if isinstance(value, Dials):
                if value != expected or payout:
                    raise RuntimeError('末次转动后的盘面异常')
            elif isinstance(value, Payout):
                if payout and payout != value:
                    raise RuntimeError('两次锁箱奖励读数冲突')
                payout, hits, seen_open = value, hits+1, 0
            elif hits >= 2:
                seen_open = seen_open+1 if opened(frame, target_id) is True else 0
                guard()
                if seen_open == 2:
                    return payout
            else:
                hits = 0
        raise RuntimeError('已转到末位，未确认同箱开启与新奖励')

    driver = _Driver(native, guard)
    current = pair()
    for _ in range(26):  # 四轮最多各转五次，跨越三列再返回至多六次
        turn = next_turn(current, answer)
        if not turn:
            raise RuntimeError('入场时已是答案，没有本次开箱证据')
        key, expected = turn
        final = expected.digits == answer
        effect = '核对同一锁箱和新奖励' if final else '核对单次转盘变化'
        plan = ActionPlan('exploration', 'dial-' + target_id, Dials.page, key, effect,
                          timeout=1., mutating=True, closes=())
        token = gateway.dispatch(plan, lease, driver=driver, observe_fresh=lambda: (capture()[1], ()),
                                 target_ok=lambda panel, _: panel == current).token
        try:
            task.sleep(.45)
            if final:
                payout = result(expected)
                guard()
                gateway.journal.confirm(token, '末位后新奖励连续一致，同一锁箱已打开')
                return payout
            current = pair()
            if current != expected:
                raise RuntimeError('转盘未按预期只变化一步，不重按')
            gateway.journal.confirm(token, '仅确认转盘单步变化，尚未开箱')
        except Exception as error:
            with suppress(Exception):
                gateway.journal.mark_uncertain(token, f'转盘核验中断 {type(error).__name__}')
            raise
    raise RuntimeError('到达转盘步数上限')
