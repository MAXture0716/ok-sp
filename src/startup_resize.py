"""启动阶段的调窗判断（#144）。不导入 Windows 或 OK，调窗与取帧由 src.windows 执行。

顺序：确认不是启动初期的临时窗口 → 核实身份 → 调窗 → 句柄、客户区和连续新帧尺寸一致 → 才允许开始任务。
游戏接受后又自己改回时，重新核实并只再调一次；游戏拒绝时不重复调整，只等待尺寸变好。
没有 --resize 且自动调窗关闭时不改变窗口，只说明原因。
"""
from src.daily_flow.frame_gate import FrameGate
from src.resolution import supported_size, unsupported_reason

CONFIRM_FRAMES = 2      # 调窗后须连续取得的新帧数
CONFIRM_SECONDS = 10.0  # 等待客户区与截图一致的时限，另加窗口稳定时间
STARTUP_SECONDS = 30.0  # 进程启动不足此时长时，窗口可能仍是会被替换的临时窗口
MAX_RESIZES = 2         # 首次调整，加游戏自己改回后的一次

READY, RESIZE, BLOCKED = 'ready', 'resize', 'blocked'
KEEP_HINT = ('自动调窗已关闭，未改动游戏窗口。请在游戏内改为 1280×720 至 3840×2160 的 16:9 无黑边窗口，'
             '或在「基本设置」开启「自动调整游戏分辨率」。等待期间改好会自动继续，超时后请重新点击开始。')


def requested_size(og):
    """--resize 指定的客户区尺寸；未指定时为 None。"""
    args = getattr(getattr(og, 'ok', None), 'args', None) or {}
    return args.get('resize') or None


def auto_resize_enabled(og):
    """OK「基本设置」中的自动调窗开关。读不到时按关闭处理。"""
    config = getattr(og, 'global_config', None)
    return config is not None and config.get_config('Basic Options').get('Auto Resize Game Window') is True


def release_enforced_size(window):
    """取消 OK 的尺寸保持。启动阶段不使用它：后台线程不核实窗口身份。

    OK 3.0.26 的 HwndWindow.enforce_size 没有对应的取消接口，只能清空它的字段。"""
    if getattr(window, '_enforced_size', None) is not None:
        window._enforced_size = None


def _text(size):
    return f'{size[0]}×{size[1]}'


class StartupResize:
    """一次开始点击中的调窗状态。requested 为 --resize 尺寸，auto_enabled 返回自动调窗是否开启。

    launched 为 True 表示游戏由本次启动打开：没有调窗也须取得连续新帧（#211）。"""

    def __init__(self, requested=None, auto_enabled=lambda: False, launched=False):
        if requested is not None:
            requested = tuple(requested)
            reason = unsupported_reason(requested)
            if reason:
                raise RuntimeError(f'--resize 指定的尺寸不受支持：{reason}。未改动游戏窗口，未运行任务。')
        self.requested = requested
        self.auto_enabled = auto_enabled
        self.launched = launched
        self.resizes = 0
        self.reason = ''
        self._reached = False  # 最近一次调窗后，客户区达到过目标
        self._deadline = None
        # 连续新帧数，只对 _counted 这一个窗口和客户区有效。_gate 始终保留上一帧，拒绝重复画面。
        self._gate, self._fresh, self._counted = FrameGate(), 0, None

    def _not_confirmed(self, reason):
        self._fresh = 0
        self.reason = reason
        return False

    def interrupted(self, reason='窗口或客户区仍在变化'):
        """窗口、客户区或截图状态有变化，或取帧中断：已计的帧作废，须重新连续取得。"""
        if self.resizes or self.launched:
            self._not_confirmed(reason)

    def accepts(self, size):
        """--resize 只接受指定尺寸；其余情况接受任何受支持的尺寸。"""
        return size == self.requested if self.requested is not None else supported_size(size)

    def _start_deadline(self, now, stable_for):
        if self.resizes and self._deadline is None:
            self._deadline = now + stable_for + CONFIRM_SECONDS

    def plan(self, size, now, stable_for):
        """按已核实窗口的客户区决定下一步；BLOCKED 时原因见 reason。"""
        if self.accepts(size):
            if self.requested is not None and not self.resizes:
                return RESIZE  # 尺寸已符合时原生接口不动窗口，只开启尺寸保持
            self._start_deadline(now, stable_for)
            return READY
        if self.resizes:
            if self._reached and self.resizes < MAX_RESIZES:
                return RESIZE
            wanted = f'，目标 {_text(self.requested)}' if self.requested is not None else ''
            self._not_confirmed(f'调窗后客户区仍为 {_text(size)}{wanted}。可能是屏幕放不下或游戏拒绝，请在游戏内调整分辨率')
            if self.requested is None:
                self._deadline = None  # 自动调窗在正常启动时限内继续等待
            else:
                self._start_deadline(now, stable_for)
            return BLOCKED
        if self.requested is not None or self.auto_enabled():
            return RESIZE
        self.reason = f'{unsupported_reason(size)}。{KEEP_HINT}'
        return BLOCKED

    def unsettled(self, size, stable, settle, age):
        """首次调整或提示前，窗口须稳定 settle 秒且进程已过启动初期。系统时钟异常时只看稳定时间。"""
        if self.resizes or self.accepts(size):
            return False
        return stable < settle or 0 <= age < STARTUP_SECONDS

    def window_agrees(self, window, target):
        """OK 记录的句柄和客户区与刚核实的窗口一致。不一致时原生调窗会按旧尺寸判断。"""
        if (window.hwnd, window.width, window.height) == (target.hwnd, *target.size):
            return True
        return self._not_confirmed('窗口信息尚未更新，请保持游戏窗口完整显示在主屏幕上')

    def resized(self, size, now, stable_for):
        """记录一次调窗后重新核实的客户区。不采用原生返回值：它只比较外框，不看客户区。"""
        self.resizes += 1
        self._reached = self.accepts(size)
        self._fresh = 0
        self._deadline = now + stable_for + CONFIRM_SECONDS

    def confirm(self, window, target, grab):
        """调过窗或由本次启动打开游戏时，每次取一张新帧核对，连续 CONFIRM_FRAMES 张一致才返回 True。"""
        if not self.resizes and not self.launched:
            return True
        if target != self._counted:
            self._fresh, self._counted = 0, target
        if not self.window_agrees(window, target):
            return False
        try:
            frame = grab()
        except Exception:  # OK 的 CaptureException 直接继承 Exception；与取不到画面同样处理
            frame = None
        try:
            self._gate.accept(frame, client_size=target.size)
        except RuntimeError as exc:
            return self._not_confirmed(str(exc))
        self._fresh += 1
        self.reason = '等待调窗后的画面稳定' if self.resizes else '等待游戏画面稳定'
        if self._fresh < CONFIRM_FRAMES:
            return False
        self._deadline = None  # 已确认；若之后又中断，重新计时
        return True

    def check_deadline(self, now):
        """超过时限仍未确认时停止，不带着旧尺寸继续。"""
        if self._deadline is not None and now >= self._deadline:
            raise RuntimeError(f'调窗后未能确认窗口与截图尺寸一致，未运行任务。{self.reason}')
