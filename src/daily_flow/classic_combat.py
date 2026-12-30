"""经典模式化解/闪避预警适配层：为 combat.Player 子类提供音画预警注入。

通过继承 combat.Player 接入，不修改 combat.py 的公共核心边界。
"""
from __future__ import annotations

from time import monotonic

from src.daily_flow.classic_alert import (
    STRATEGY_AUTO,
    STRATEGY_BOTH,
    STRATEGY_SOUND,
    STRATEGY_VISUAL,
    ClassicAlertDetector,
)
from src.daily_flow.modules import combat, fight_icon

ALERT_MODE_OPT = '经典预警方式'
ALERT_LABELS = {
    '音画自动（有音效优先音效，否则光效）': STRATEGY_AUTO,
    '仅视觉光效（金光化解 / 红光闪避）': STRATEGY_VISUAL,
    '仅进程音频（需 configs/sounds/*.wav）': STRATEGY_SOUND,
    '音画同时确认（最低误触）': STRATEGY_BOTH,
}
DEFAULT_ALERT_LABEL = next(iter(ALERT_LABELS))

SIGNAL_HOLD = 0.14   # 经典预警保持时长，保证通过 combat.Decision 的连续两帧确认
MAX_SIGNAL_HOLD = 0.35  # bounded extension for slow but distinct frames
PARRY_DELAY = 0.08   # 化解起手金光后的轻微缓冲，更贴合实际判定窗


def alert_strategy_from_config(config: dict) -> str:
    label = config.get(ALERT_MODE_OPT, DEFAULT_ALERT_LABEL)
    return ALERT_LABELS.get(label, STRATEGY_AUTO)


def pid_from_native(native) -> int:
    """从游戏窗口句柄获取进程 PID，供 WASAPI 进程级音频捕获使用。"""
    hwnd = getattr(native, 'target', 0) or getattr(getattr(native, 'hwnd_window', None), 'hwnd', 0)
    if not hwnd:
        return 0
    try:
        import win32process
        _, pid = win32process.GetWindowThreadProcessId(int(hwnd))
        return int(pid)
    except Exception:
        return 0


class ClassicPlayer(combat.Player):
    """在经典模式下通过十字光束与进程提示音补充化解（右键）/闪避（Shift）判定。"""

    def __init__(
        self,
        prompts=None,
        *,
        untimed: bool = False,
        detector: ClassicAlertDetector | None = None,
        force_classic: bool = False,
        axis_handles_finish: bool = False,
        signal_hold: float = SIGNAL_HOLD,
        parry_delay: float = PARRY_DELAY,
    ):
        super().__init__(prompts, untimed=untimed)
        self.detector = detector or ClassicAlertDetector()
        self.force_classic = force_classic
        self.axis_handles_finish = axis_handles_finish
        self.signal_hold = signal_hold
        self.parry_delay = parry_delay
        self.simple_seen = False
        self._hold_kind = ''
        self._hold_start = -1e9
        self.last_alert_source = ''
        self._hold_first_frame = None

    def _clear_hold(self):
        self._hold_kind = ''
        self._hold_start = -1e9
        self._hold_first_frame = None

    def reset_recognition(self):
        super().reset_recognition()
        self._clear_hold()
        self.last_alert_source = ''
        if hasattr(self, 'detector'):
            self.detector.reset()

    def options(self, task):
        base = dict(super().options(task))
        if self.axis_handles_finish:
            base[combat.FINISH] = False
        return base

    def step(self, frame, task, hit, now=None):
        state = super().step(frame, task, hit, now)
        if state.get('page') != 'combat':
            self._clear_hold()
            return state
        stamp = monotonic() if now is None else now
        if not self.force_classic and fight_icon.simple_mode(frame):
            self.simple_seen = True

        # 经典模式下（未见简化模式标识时），在中央文字提示未命中时补充音画预警
        if not (self.force_classic or not self.simple_seen):
            self._clear_hold()
            return state

        parry_on, dodge_on = self._switches(task)
        if not (parry_on or dodge_on):
            self._clear_hold()
            return state
        if (self._hold_kind == 'parry' and not parry_on
                or self._hold_kind == 'dodge' and not dodge_on):
            self._clear_hold()

        if state.get('parry') or state.get('dodge'):
            self._clear_hold()
            return state

        # Audio capture timestamps use real monotonic time, not the combat task clock.
        reading = self.detector.observe(frame, monotonic())
        if reading.parry and parry_on:
            self._hold_kind = 'parry'
            self._hold_start = stamp + self.parry_delay
            self._hold_first_frame = None
            self.last_alert_source = reading.source
            if hasattr(task, 'info_set'):
                task.info_set('经典预警', f'化解({reading.source})')
        elif reading.dodge and dodge_on:
            self._hold_kind = 'dodge'
            self._hold_start = stamp
            self.last_alert_source = reading.source
            if hasattr(task, 'info_set'):
                task.info_set('经典预警', f'闪避({reading.source})')

        if not self._hold_kind or stamp < self._hold_start:
            return state
        # Continue on the next distinct frame even if capture takes 160 ms.
        # Bound both the total signal age and the frame gap; never emit a
        # second confirmation on the same timestamp, or across a stale gap.
        deadline = self._hold_start + min(combat.PROMPT_STALE, max(self.signal_hold, MAX_SIGNAL_HOLD))
        if stamp > deadline or (self._hold_first_frame is not None
                                 and not 0 < stamp - self._hold_first_frame <= combat.PROMPT_STALE):
            self._clear_hold()
            return state
        updated = dict(state)
        updated[self._hold_kind] = True
        if self._hold_first_frame is None:
            self._hold_first_frame = stamp
        else:
            self._clear_hold()
        return updated
