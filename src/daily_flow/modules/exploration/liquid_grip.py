"""只核实校准灯具时的一次液银抓取，目标由调用方从场景中独立确认。"""
from contextlib import suppress
from enum import Enum
from math import isfinite
from numbers import Real

import numpy as np

from src.daily_flow.actions import check_task_runtime, input_enabled
from src.daily_flow.contracts import ActionPlan
from src.daily_flow.frame_gate import FrameGate
from src.daily_flow.journal_parse import ID, LONG_DIGITS
from src.daily_flow.key_runtime import check_key_runtime, hold_keys, one_action
from src.daily_flow.modules import combat


class Grip(Enum):
    READY = 'prism_ready'
    HELD = 'prism_held'

    @property
    def page(self):
        return self.value


# 按任务栏和操作栏的实际换行切字。不能把通用「抓取」当成光釜的身份证明。
_TASK = ('校准故障灯具', '移动菲涅尔光釜，串联光线，完成校', '准', '按下重置')
_READY = ('抓取', '观察', '跳跃')
_HELD = ('拉近/推远', '投掷', '放下')


def _control_regions(frame):
    return [
        frame[765:802, 1746:1850], frame[812:842, 1746:1850],
        frame[888:923, 1733:1822], frame[938:969, 1748:1850], frame[980:1011, 1799:1850],
        frame[1021:1053, 1799:1850],
    ]


def _read_words(raw, count):
    if not isinstance(raw, (list, tuple)) or not raw or not isinstance(raw[0], (list, tuple)):
        return None
    if len(raw[0]) != count:
        return None
    words = []
    for row in raw[0]:
        if not isinstance(row, (list, tuple)) or len(row) != 2:
            return None
        word, score = row
        if (not isinstance(word, str) or not isinstance(score, Real) or isinstance(score, bool)
                or not 0 <= score <= 1 or not isfinite(score)):
            return None
        words.append(word.strip() if score >= .90 else '')
    return words


def _held_controls(words, rows):
    return tuple(words[3:]) == _HELD and not any(w in r[0] for r in rows[:3] for w in _READY)


def read(frame, ocr):
    """只认整套提示。另一组有残留、提示冲突或文字不全时均返回未知。"""
    if (not isinstance(frame, np.ndarray) or frame.shape != (1080, 1920, 3)
            or frame.dtype != np.uint8):
        return None
    crops = [
        frame[403:442, 87:254], frame[448:480, 89:461], frame[481:513, 89:123],
        frame[536:568, 114:227],
        *_control_regions(frame),
    ]
    raw = ocr.ocr(crops, det=False)
    words = _read_words(raw, len(crops))
    if words is None or tuple(words[:4]) != _TASK:
        return None
    ready = tuple(words[4:7])
    if ready == _READY and not any(w in r[0] for r in raw[0][7:] for w in _HELD):
        return Grip.READY
    if _held_controls(words[4:], raw[0][4:]):
        return Grip.HELD
    return None


def _background(native):
    if (getattr(native, 'is_background', False) is not True or getattr(native, 'is_child_session', False)
            or getattr(native, '_post', None) is None or not getattr(native, 'target', None)):
        return False
    import win32gui
    front = win32gui.GetForegroundWindow()
    return bool(front and front != native.target)


@one_action
def _press(native, guard, controller):
    hold_keys(controller, ('left',), .82, guard)


class _Driver:
    def __init__(self, native, guard, before_press):
        self.native = native
        self.guard = lambda: guard(holding=True)
        # 在网关最后一次取图之前等手动键松开，不能等待后沿用旧目标。
        self.controller = combat._controller(native, self.guard, on_attempt=before_press)

    def send(self, key, boxes):
        if key != 'left' or boxes:
            raise RuntimeError('只接受光釜抓取')
        _press(self.native, self.guard, self.controller)
        self.guard()


def grab(task, gateway, lease, native, *, target_id, identify, check):
    """一次后台抓取。调用方须在进入前拿到独占权、输入授权和已定位的光釜。

    identify(frame, target_id, state) 必须独立核对该处唯一光釜及对应的场景状态。
    check() 核对现场许可、用户接管等。任一核验不通过即结束，不自动再按左键。
    仅在松键后又连续看到同一光釜被握持才返回 Grip.HELD。未放下、未确认解谜。
    """
    if (not isinstance(target_id, str) or not target_id or not ID.fullmatch('grip-' + target_id)
            or LONG_DIGITS.search(target_id) or not callable(identify) or not callable(check)):
        raise ValueError('光釜目标或核验条件无效')
    root = gateway.journal
    gateway.journal = root.for_module('exploration')
    try:
        return _grab(task, gateway, lease, native, target_id, identify, check)
    finally:
        gateway.journal = root


def _grab(task, gateway, lease, native, target_id, identify, check):
    gateway.journal.assert_clear()
    gate = FrameGate()
    deadline = gateway.clock() + 12

    def guard(*, holding=False):
        lease.assert_valid()
        if holding:
            check_key_runtime(task)
        else:
            check_task_runtime(task)
            if check() is False:
                raise RuntimeError('液银抓取许可已撤销')
        if not input_enabled(task):
            raise RuntimeError('未获自动执行授权')
        if not _background(native):
            raise RuntimeError('只允许后台液银抓取')
        native.check()
        if gateway.expired() or gateway.clock() >= deadline:
            raise RuntimeError('光釜核验超时')

    def observe(*, final=False):
        guard()
        frame = gate.accept(task.next_frame(), task.executor, client_size=native.size)
        value = read(frame, task.executor.ocr_lib('default'))
        if value is None or identify(frame, target_id, value) is not True:
            raise RuntimeError('未核准唯一光釜及提示')
        guard(holding=final)
        return value

    def verify_pair(expected):
        for i in range(2):
            if i:
                task.sleep(.15)
            if observe() is not expected:
                raise RuntimeError('光釜握持状态与预期不符')

    if getattr(native, 'busy', False):
        raise RuntimeError('正在执行其他输入')
    verify_pair(Grip.READY)
    plan = ActionPlan('exploration', 'grip-' + target_id, Grip.READY.page, 'left',
                      '松键后核对同一光釜的握持状态', timeout=1., mutating=True, closes=())
    def before_press():
        # 网关写入待核验记录、选择鼠标后再查许可。可能阻塞的检查放在新帧之前。
        if observe(final=True) is not Grip.READY:
            raise RuntimeError('按下前光釜状态变化')
        if gateway.clock() >= press_deadline:
            raise RuntimeError('抓取动作超时，未按下')

    driver = _Driver(native, guard, before_press)
    press_deadline = gateway.clock() + plan.timeout
    token = gateway.dispatch(plan, lease, driver=driver,
                             observe_fresh=lambda: (observe(), ()),
                             target_ok=lambda value, _: value is Grip.READY).token
    try:
        guard()
        task.sleep(1.12)
        verify_pair(Grip.HELD)
        guard()
        gateway.journal.confirm(token, '已松键，同一光釜连续两帧处于握持状态')
        return Grip.HELD
    except Exception as error:
        with suppress(Exception):
            gateway.journal.mark_uncertain(token, f'光釜核验中断 {type(error).__name__}')
        raise
