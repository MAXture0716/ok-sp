"""向已确认的 Windows 游戏客户区派发前台输入。"""
from contextlib import nullcontext
from dataclasses import dataclass
import os
from pathlib import Path
import threading
import time

import psutil
import pywintypes
import win32api
import win32con
import win32gui
import win32process
import win32security
from ok.device.capture_methods.windows_graphics import WindowsGraphicsCaptureMethod
from ok.device.interaction_methods.pynput import PynputInteraction

from src.config import GAME_CLASS, GAME_EXE, host_input_ready
from src.daily_flow.camera_turn import check_run, check_view_turn, turn
from src.daily_flow.window_retry import INTERRUPTIONS, blocked, hard_stop
from src.daily_flow.journal import LEGACY_ESTATE_PENDING_PATH as LOCK
from src.resolution import client_point, scale_point, supported_size, unsupported_reason


# 失焦时仍按着这些键或鼠标，视为用户主动操作（如 Alt+Tab、点别处），不自动继续。
# 不含骑术、咖啡自己按住的 W/A/D/Shift/空格。
MANUAL_KEYS = (1, 2, 4, 17, 18, 27, 91, 92)

# 周本战后白光扫描：一次按住右键连续走完整圈。旧实机 helper 已证明 1 单位
# 的小步、按时钟配速 1166.67 单位/秒能让识别线程并行取帧而画面仍连续平滑；
# 不能拆成“转一段、停下等识别、再转下一段”。鼠标到右边界前微松回中，是同一
# 连续转动里的回中动作，不等待识别。
WEEKLY_SCAN_SPEED = 1166.67
WEEKLY_SCAN_MAX_UNITS = 18000
WEEKLY_SCAN_START_X = 40
WEEKLY_SCAN_RECENTER_X = 1880

# 历练星芒对中：无右键，只发相对水平移动；由独立鼠标线程按真实时间均匀配速，
# 识别线程并行取帧，不能在每次观察时停下镜头等待截图/识别。鼠标每次到边前
# 回中后继续同一方向，单次事件很小，不产生逐次点转的顿挫。
# 第一轮引路搜索：实机 2000/秒、1600/秒都偏快，再降到 1200/秒。
TRAINING_AIM_SPEED = 1200.0
TRAINING_AIM_FINE_SPEED = 200.0
TRAINING_AIM_STEP_MAX = 20


def _weekly_scan_rotate(*, guard, max_units, start_pos, recenter_x, stop_event,
                        state, emit, cursor_pos, move_cursor, clock=time.perf_counter,
                        yield_thread=time.sleep):
    """连续右键扫描的纯输入循环；由 LiveInput 的鼠标线程调用，便于单测。"""
    down = False
    try:
        emit(win32con.MOUSEEVENTF_RIGHTDOWN, 0, 0, 0, 0)
        down = True
        last_emit = clock()
        while state['moved'] < max_units and not stop_event.is_set():
            now = clock()
            due = int((now - last_emit) * WEEKLY_SCAN_SPEED)
            if due < 1:
                # 不固定 sleep；让识别线程取得 GIL，下一轮按真实流逝时间补齐。
                yield_thread(0)
                continue
            guard()
            step = min(due, 20, max_units - state['moved'])
            emit(win32con.MOUSEEVENTF_MOVE, step, 0, 0, 0)
            state['moved'] += step
            last_emit += step / WEEKLY_SCAN_SPEED
            if cursor_pos()[0] >= recenter_x:
                # 与旧实机 helper 相同：回中不等待，识别线程仍在并行取帧。
                emit(win32con.MOUSEEVENTF_RIGHTUP, 0, 0, 0, 0)
                down = False
                move_cursor(start_pos)
                if tuple(cursor_pos()) != tuple(start_pos):
                    raise RuntimeError('周本连续扫描鼠标回中失败，已停止转动')
                guard()
                if stop_event.is_set():
                    break
                emit(win32con.MOUSEEVENTF_RIGHTDOWN, 0, 0, 0, 0)
                down = True
    finally:
        if down:
            emit(win32con.MOUSEEVENTF_RIGHTUP, 0, 0, 0, 0)


def _training_aim_rotate(*, guard, sign, speed, max_units, start_pos, recenter_x,
                         stop_event, state, emit, cursor_pos, move_cursor,
                         clock=time.perf_counter, yield_thread=time.sleep):
    """连续无右键瞄准的纯输入循环；由 LiveInput 的鼠标线程调用，便于单测。

    只发送 MOUSEEVENTF_MOVE 的小步水平相对位移，不按下/释放任何鼠标键。
    到达该方向的回中指定位后，把鼠标瞬移回起点（不产生相对位移）再继续，
    镜头不会因为回中而改变方向。每个事件前执行 guard。
    """
    if sign not in (-1, 1) or speed <= 0 or max_units <= 0:
        raise RuntimeError('历练连续对中循环参数无效')
    last_emit = clock()
    while state['moved'] < max_units and not stop_event.is_set():
        now = clock()
        due = int((now - last_emit) * speed)
        if due < 1:
            yield_thread(0)
            continue
        guard()
        step = min(due, TRAINING_AIM_STEP_MAX, max_units - state['moved'])
        emit(win32con.MOUSEEVENTF_MOVE, sign * step, 0, 0, 0)
        state['moved'] += step
        last_emit += step / speed
        x = cursor_pos()[0]
        if (sign > 0 and x >= recenter_x) or (sign < 0 and x <= recenter_x):
            move_cursor(start_pos)
            if tuple(cursor_pos()) != tuple(start_pos):
                raise RuntimeError('历练连续对中鼠标回中失败，已停止转动')
            guard()


class _PostDevice:
    """将 ok-script PostMessageInteraction 包装成 pynput 风格的 press/release 设备（后台战斗不移动物理光标）。"""

    def __init__(self, post, is_mouse=False, get_pos=None, lock=None):
        self._post = post
        self._is_mouse = is_mouse
        self._get_pos = get_pos
        self._lock = lock

    def _activate(self):
        # SilverPalace (UnrealWindow) 在失焦后台需先收到 WM_ACTIVATE(WA_ACTIVE) 才会处理后续输入。
        try:
            self._post.try_activate(force=True)
        except Exception:
            pass

    def press(self, code):
        with (self._lock if self._lock is not None else nullcontext()):
            self._activate()
            if self._is_mouse:
                x, y = self._get_pos() if self._get_pos is not None else (-1, -1)
                self._post.mouse_down(x, y, key=code)
            else:
                self._post.send_key_down(code, activate=False)

    def release(self, code):
        with (self._lock if self._lock is not None else nullcontext()):
            self._activate()
            if self._is_mouse:
                self._post.mouse_up(key=code)
            else:
                self._post.send_key_up(code)


class AspectMismatch(RuntimeError):
    """身份已核实，但客户区不是 16:9。window 只供启动阶段调窗，不能用于输入。"""

    def __init__(self, window):
        super().__init__('地产自动操作需要完整的 16:9 客户区。')
        self.window = window


@dataclass(frozen=True)
class Window:
    hwnd: int
    pid: int
    started: float
    path: str
    title: str
    cls: str
    size: tuple

    @classmethod
    def identify(cls, hwnd):
        if not hwnd or not win32gui.IsWindow(hwnd) or not win32gui.IsWindowVisible(hwnd) or win32gui.IsIconic(hwnd):
            raise RuntimeError('所选窗口已关闭、隐藏或最小化。')
        pid = win32process.GetWindowThreadProcessId(hwnd)[1]
        title = win32gui.GetWindowText(hwnd)
        if pid == os.getpid() or not title or title.startswith('ok-sp 独立地产验收 '):
            raise RuntimeError('目标不是可绑定的游戏窗口。')
        process = psutil.Process(pid)
        size = win32gui.GetClientRect(hwnd)[2:]
        if not size[1]:
            raise RuntimeError('地产自动操作需要完整的 16:9 客户区。')
        window = cls(hwnd, pid, process.create_time(), process.exe(), title, win32gui.GetClassName(hwnd), size)
        if abs(size[0] / size[1] - 16/9) > .015:
            raise AspectMismatch(window)
        return window


_selected = None
_startup_target = None
_CANCELLED = object()


def approve_start(target):
    # 只由普通 GUI 的一次成功启动授权，独立诊断和 CLI 不走这里。
    global _selected, _startup_target
    _selected = None
    _startup_target = target


def _check_startup_target(target):
    global _startup_target
    approved = _startup_target
    if approved is None:
        return
    message = '启动后游戏客户端已变化，已停止任务。请重新点击开始。'
    if approved is _CANCELLED:
        raise hard_stop(message)
    if (target.hwnd, target.pid, target.started, os.path.normcase(target.path)) != (
            approved.hwnd, approved.pid, approved.started, os.path.normcase(approved.path)):
        # OK 此时已把待启动任务移入执行队列，拒绝后续任务复用这次授权。
        from ok import og
        _startup_target = _CANCELLED
        for task in tuple(getattr(og.executor, 'onetime_task_queue', ())):
            task.disable()
        raise hard_stop(message)


def integrity(pid):
    """只查 Windows 令牌完整性级别。PROCESS_QUERY_LIMITED_INFORMATION 和 TOKEN_QUERY。"""
    proc = win32api.OpenProcess(0x1000, False, pid)
    try:
        token = win32security.OpenProcessToken(proc, 8)
        try:
            sid = win32security.GetTokenInformation(token, win32security.TokenIntegrityLevel)[0]
            return sid.GetSubAuthority(sid.GetSubAuthorityCount() - 1)
        finally:
            token.Close()
    finally:
        proc.Close()


def bind(hwnd, title, path, pid):
    global _selected
    _selected = None
    target = Window.identify(hwnd)
    if ((target.title, target.path, target.pid) != (title, path, pid)
            or target.cls != GAME_CLASS or target.title.strip() != 'SilverPalace'
            or Path(target.path).name.casefold() != GAME_EXE.casefold()):
        raise RuntimeError('游戏窗口身份不匹配，请重试连接。')
    _selected = target


def refresh_binding(capture):
    """只在新任务开始时跟随 OK 已重连的窗口；首次可在 WGC 就绪后懒绑定。"""
    global _selected, _startup_target
    from ok.util import win32_window
    from src.config import game_window
    hwnd, title, _, path = game_window(win32_window.find_all_visible_windows(), win32gui.GetClassName)
    if _selected is not None and os.path.normcase(path) != os.path.normcase(_selected.path):
        raise RuntimeError('游戏安装路径已改变，请重新打开助手确认绑定')
    if capture.hwnd_window.hwnd != hwnd or getattr(capture, 'capture_hwnd', 0) not in (0, hwnd):
        raise RuntimeError('WGC 正在重连游戏窗口，请等画面稳定后重新运行任务')
    target = Window.identify(hwnd)
    _check_startup_target(target)
    if _selected is None:
        if (target.title != title or target.title.strip() != 'SilverPalace'
                or target.cls != GAME_CLASS or target.pid <= 0
                or os.path.normcase(target.path) != os.path.normcase(path)
                or Path(target.path).name.casefold() != GAME_EXE.casefold()
                or target.pid != win32process.GetWindowThreadProcessId(hwnd)[1]):
            raise RuntimeError('窗口身份不匹配，未绑定游戏，未发送输入。')
        _selected = target
        _startup_target = None
        return
    if (target.title != title or target.cls != GAME_CLASS or target.pid <= 0
            or os.path.normcase(target.path) != os.path.normcase(path)
            or target.pid != win32process.GetWindowThreadProcessId(hwnd)[1]):
        raise RuntimeError('窗口身份已变化，未发送输入')
    _selected = target


def window_ready():
    """只读检查绑定窗口能否继续输入；不切前台、不发送输入。返回未就绪原因或 None。"""
    if _selected is None:
        raise RuntimeError('游戏未绑定，未发送输入')
    if win32api.GetAsyncKeyState(0x79) & 0x8000:  # F10
        raise hard_stop('按下 F10，停止本次前台操作')
    try:
        target = Window.identify(_selected.hwnd)
    except RuntimeError as error:
        return str(error)  # 最小化或暂时不可见
    if target != _selected:
        raise RuntimeError('窗口、进程或客户区发生变化，已停止输入。')
    if win32gui.GetForegroundWindow() != _selected.hwnd:
        return '游戏窗口不在前台'
    point = INTERRUPTIONS.blocked_point
    if point is not None:
        pos = win32gui.ClientToScreen(_selected.hwnd, point)
        if win32gui.WindowFromPoint(pos) != _selected.hwnd:
            return '目标位置仍被其他窗口遮挡'
    return None


class LiveInput(PynputInteraction):
    is_background = False
    _no_steal_focus = False
    _post = None
    _post_lock = None

    def __init__(self, capture, *, refresh=False, no_steal_focus=False, background=False):
        if _selected is None and not refresh:
            raise RuntimeError('游戏尚未绑定，未发送输入。请打开游戏窗口后重新运行任务，助手会自动识别并绑定。')
        if LOCK.exists():
            raise RuntimeError('上次领取结果未核实，已阻止重复操作。请先人工核账，见 README。')
        if not isinstance(capture, WindowsGraphicsCaptureMethod):
            raise RuntimeError('实机任务要求 WGC 截图，游戏窗口可能尚未连接成功，未发送输入。请确认游戏窗口可见且未最小化，然后重新运行任务。')
        if refresh:
            refresh_binding(capture)
        self.identity = _selected
        self.target = _selected.hwnd
        self.size = _selected.size
        self.is_background = bool(background)
        self._no_steal_focus = bool(no_steal_focus)
        self._post = None
        self._post_lock = threading.RLock()
        reason = unsupported_reason(self.size)
        if reason:
            raise RuntimeError(f'{reason}。未发送输入，也未改变分辨率。')
        self._training_scrolled = False
        self.pending = None
        self.check_window(capture.hwnd_window)
        try:
            if integrity(self.identity.pid) > integrity(os.getpid()):
                raise RuntimeError('游戏权限高于助手，未发送输入。请退出助手后以管理员身份运行。')
        except pywintypes.error as error:
            if error.winerror == 87:
                raise RuntimeError('游戏已重启，请等窗口重新连接后再启动任务') from error
            raise
        window = capture.hwnd_window
        try:
            super().__init__(capture, window, keep_on_top=False)
            self.point = None
            self._click_tol = 0
            if self.is_background:
                from ok.device.interaction_methods.post_message import PostMessageInteraction
                self._post = PostMessageInteraction(capture, window)
                self._post.mouse_pos = (self.size[0] // 2, self.size[1] // 2)
                self._post.bg_mouse_pos = (self.size[0] // 2, self.size[1] // 2)
            elif refresh and not self._no_steal_focus:
                self._wait_initial_foreground()
            self.check()
        except BaseException:
            # 构造未成功时，调用方拿不到实例来撤销注册。
            monitors = getattr(window, 'visible_monitors', ())
            if self._post is not None and self._post in monitors:
                monitors.remove(self._post)
            if self in monitors:
                monitors.remove(self)
            raise

    def on_destroy(self):
        monitors = getattr(self.hwnd_window, 'visible_monitors', ())
        if self._post is not None and self._post in monitors:
            monitors.remove(self._post)
        if self in monitors:
            monitors.remove(self)

    def _bg_lock(self):
        return self._post_lock if self._post_lock is not None else nullcontext()

    def _bg_pos(self):
        if self.point is not None:
            return tuple(self.point)
        return (self.size[0] // 2, self.size[1] // 2)

    def _key_controller(self, key):
        if self.is_background and self._post is not None:
            from ok.device.interaction_methods.keys import is_mouse_button
            k = str(key).lower()
            is_mouse = k in ('left', 'right', 'middle') or is_mouse_button(key)
            if is_mouse and not is_mouse_button(key):
                return _PostDevice(self._post, is_mouse=True, get_pos=self._bg_pos, lock=self._post_lock), k
            return _PostDevice(self._post, is_mouse=False, lock=self._post_lock), str(key)
        return super()._key_controller(key)

    def send_key(self, key, down_time=0.01):
        if self.is_background and self._post is not None:
            self.check()
            with self._bg_lock():
                try:
                    self._post.try_activate(force=True)
                except Exception:
                    pass
                self._post.send_key(key, down_time=down_time)
            return
        super().send_key(key, down_time=down_time)

    def send_key_down(self, key):
        if self.is_background and self._post is not None:
            self.check()
            with self._bg_lock():
                try:
                    self._post.try_activate(force=True)
                except Exception:
                    pass
                self._post.send_key_down(key, activate=False)
            return
        super().send_key_down(key)

    def send_key_up(self, key):
        if self.is_background and self._post is not None:
            with self._bg_lock():
                try:
                    self._post.try_activate(force=True)
                except Exception:
                    pass
                self._post.send_key_up(key)
            return
        super().send_key_up(key)

    def move(self, x, y):
        if self.is_background and self._post is not None:
            self.check()
            with self._bg_lock():
                self._post.move(int(x), int(y))
                self.point = (int(x), int(y))
            return
        super().move(x, y)

    def click(self, x=-1, y=-1, move_back=False, name=None, down_time=0.01, move=False, key="left"):
        if self.is_background and self._post is not None:
            self.check()
            with self._bg_lock():
                if x == -1 or y == -1:
                    x, y = self._bg_pos()
                try:
                    self._post.try_activate(force=True)
                except Exception:
                    pass
                # 后台模式绝不移动真实光标（SetCursorPos），避免干扰用户在其他窗口的操作。
                self._post.click(int(x), int(y), move_back=False, name=name, down_time=down_time, move=True, key=key)
            return
        super().click(x=x, y=y, move_back=move_back, name=name, down_time=down_time, move=move, key=key)

    def mouse_down(self, x=-1, y=-1, name=None, key="left"):
        if self.is_background and self._post is not None:
            self.check()
            with self._bg_lock():
                if x == -1 or y == -1:
                    x, y = self._bg_pos()
                try:
                    self._post.try_activate(force=True)
                except Exception:
                    pass
                self._post.mouse_down(int(x), int(y), name=name, key=key)
            return
        super().mouse_down(x=x, y=y, name=name, key=key)

    def mouse_up(self, key="left"):
        if self.is_background and self._post is not None:
            with self._bg_lock():
                try:
                    self._post.try_activate(force=True)
                except Exception:
                    pass
                self._post.mouse_up(key=key)
            return
        super().mouse_up(key=key)

    def scroll(self, x, y, scroll_amount):
        if self.is_background and self._post is not None:
            self.check()
            with self._bg_lock():
                self._post.scroll(int(x), int(y), scroll_amount)
            return
        super().scroll(x, y, scroll_amount)

    def _wait_initial_foreground(self):
        # 只有新任务的首次绑定允许请求一次前台。后续模块与执行中失焦均直接停止。
        self._check_binding()
        deadline = time.monotonic() + 1.5
        if win32gui.GetForegroundWindow() != self.target:
            try:
                win32gui.SetForegroundWindow(self.target)
            except pywintypes.error as exc:
                raise RuntimeError('Windows 未允许切到前台。请从助手窗口手动启动任务。') from exc
        since = None
        while True:
            self._check_binding()
            now = time.monotonic()
            if now >= deadline:
                raise RuntimeError('等待游戏窗口切换到前台超时，未发送输入。')
            if win32gui.GetForegroundWindow() != self.target:
                since = None
            elif since is None:
                since = now
            elif now - since >= .1:
                return
            time.sleep(min(.025, deadline-now))

    def check_window(self, window):
        if (window.hwnd != self.target or (window.top_hwnd or window.hwnd) != self.target
                or window.top_offset_x or window.top_offset_y or Window.identify(self.target) != self.identity):
            raise RuntimeError('窗口、进程或客户区发生变化，已停止输入。')

    def _check_binding(self):
        if win32api.GetAsyncKeyState(0x79) & 0x8000:  # F10
            raise hard_stop('按下 F10，停止本次前台操作')
        self.check_window(self.hwnd_window)
        from ok import og
        if not host_input_ready(getattr(og, 'device_manager', None)):
            from src.daily_flow.actions import refused
            raise refused('WGC 截图目标已切换，停止本次前台操作')
        if getattr(self.capture, 'capture_hwnd', 0) not in (0, self.target):
            raise RuntimeError('WGC 截图目标已切换，停止本次前台操作')

    def check(self):
        self._check_binding()
        if self.is_background:
            return
        if win32gui.GetForegroundWindow() != self.target:
            if any(win32api.GetAsyncKeyState(k) & 0x8000 for k in MANUAL_KEYS):
                raise hard_stop('窗口失焦时检测到手动按键或鼠标，停止输入。')
            # 弹窗或其他程序抢走前台：一键日常可在窗口恢复后从当前步骤继续。
            raise blocked('所选窗口不在前台，已停止输入。')

    def clickable(self):
        self.check()
        if self.is_background:
            return True
        if self._any_input_held():
            raise hard_stop('检测到按键或鼠标按下，停止输入。')
        if self.point is not None:
            target_screen = win32gui.ClientToScreen(self.target, self.point)
            get_abs = getattr(self.capture, 'get_abs_cords', None)
            if get_abs is not None and tuple(get_abs(*self.point)) != target_screen:
                raise RuntimeError('坐标不一致')
            pos = win32gui.GetCursorPos()
            tol = getattr(self, '_click_tol', 0)
            if max(abs(pos[0] - target_screen[0]), abs(pos[1] - target_screen[1])) > tol:
                raise hard_stop('光标偏移，停止点击。')
            if (win32gui.WindowFromPoint(pos) != self.target
                    or win32gui.WindowFromPoint(target_screen) != self.target):
                raise blocked('目标被遮挡，停止点击。', self.point)
        return True

    @staticmethod
    def _any_input_held(ours=None):
        """有鼠标键或功能键按着。ours 是程序自己正按着的那一个，不算。"""
        return any(win32api.GetAsyncKeyState(k) & 0x8000 for k in (1, 2, 4, 16, 17, 18, 27, 91, 92) if k != ours)

    def _wait_keys_clear(self, guard=None, *, retries=15, interval=.08):
        if self.is_background and win32gui.GetForegroundWindow() != self.target:
            self.check()
            return False
        waited = False
        for attempt in range(retries + 1):
            self.check()
            if waited and guard is not None:
                guard()
            if not self._any_input_held():
                return waited
            if attempt < retries:
                waited = True
                time.sleep(interval)
        raise hard_stop('检测到按键或鼠标持续按下，停止输入。')

    def _cursor_tol(self) -> int:
        return max(4, round(4 * self.size[0] / 1920))

    def _target_screen(self, client):
        target_screen = win32gui.ClientToScreen(self.target, client)
        if tuple(self.capture.get_abs_cords(*client)) != target_screen:
            raise RuntimeError('坐标不一致')
        if win32gui.WindowFromPoint(target_screen) != self.target:
            raise blocked('点击位置被遮挡，未点击。', client)
        return target_screen

    def _cursor_near(self, target_screen, tol):
        pos = win32gui.GetCursorPos()
        return (max(abs(pos[0] - target_screen[0]), abs(pos[1] - target_screen[1])) <= tol
                and win32gui.WindowFromPoint(pos) == self.target)

    def _settle_cursor(self, client, hover_wait, guard=None, *, max_attempts=6, retry_wait=.35):
        tol = self._cursor_tol()
        for attempt in range(max_attempts):
            self.point = None
            self._wait_keys_clear(guard)
            self._target_screen(client)
            self.move(*client)
            self.point = client
            time.sleep(hover_wait)
            self.check()
            target_screen = self._target_screen(client)
            if self._cursor_near(target_screen, tol) and not self._any_input_held():
                if guard is not None:
                    guard()
                self.check()
                target_screen = self._target_screen(client)
                if not self._any_input_held() and self._cursor_near(target_screen, tol):
                    return True
            self.point = None
            if attempt == max_attempts - 1 and self._any_input_held():
                raise hard_stop('检测到按键或鼠标按下，停止输入。')
            if attempt < max_attempts - 1:
                # 给用户手部晃动留出缓冲时间，期间持续响应 F10 与切窗。
                for _ in range(max(1, round(retry_wait / .05))):
                    time.sleep(.05)
                    self.check()
        raise hard_stop('连续多次尝试归位光标仍发生偏移，停止点击。')

    def send_reward_esc(self, guard):
        # New modules only; old send()/confirmed() behavior unchanged.
        self.point = None
        guard()
        self._wait_keys_clear(guard)
        self.send_key('esc', down_time=.06)

    def send_reward_point(self, action, point, guard):
        # Caller has validated a same-frame target and reserved its journal entry.
        reward_areas = {
            'training_tab': (547, 200, 775, 276),
            'settings_menu': (1519, 281, 1600, 359),
            'settings_settings': (1194, 31, 1256, 96),
            'settings_classic': (1544, 510, 1715, 587),
            'settings_fold': (1544, 510, 1715, 587),
            'settings_pick_simple': (1550, 680, 1715, 737),
            'settings_simple': (1793, 15, 1896, 111),
            'roam_entry': (501, 445, 619, 515), 'roam_tab': (279, 201, 484, 277),
            'roam_claim': (1470, 342, 1601, 781), 'footprint_claim': (291, 308, 365, 722),
            'pass_entry': (1395, 392, 1535, 516),
            'pass_tasks_tab': (850, 27, 931, 103), 'pass_track_tab': (760, 25, 836, 102),
            'pass_track_claim': (1314, 950, 1498, 1025), 'pass_tasks_claim': (1314, 950, 1498, 1025),
        }
        if action in reward_areas:
            l, t, r, b = reward_areas[action]
            if not (l <= point[0] < r and t <= point[1] < b):
                raise RuntimeError('日常目标超出允许区域')
        elif action not in {'events_entry', 'sign_entry', 'calendar_entry', 'mail_entry',
                            'signin_claim', 'mail_claim', 'reward_close_overlay',
                            'calendar_claim', 'mail_all'}:
            raise RuntimeError('不支持的日常输入')
        self.click_client(action, point, guard)

    def click_client(self, action, point, guard):
        x, y = point
        if not (0 <= x < 1920 and 0 <= y < 1080):
            raise RuntimeError('目标超出客户区')
        # guard 通过 point 判断是否已悬停。不得把上次的光标位置当作本次落位。
        self.point = None
        guard()
        self._wait_keys_clear(guard)
        w, h = self.size
        client = scale_point(point, self.size)
        if not (0 <= client[0] < w and 0 <= client[1] < h):
            raise RuntimeError('目标超出实际客户区')
        hover_wait = .045 if action == 'activity_hand' and y in (780, 938, 965) else .09
        down_time, retry_wait = .06, .35
        if action.startswith(('story_', 'map_')):
            # 剧情和地图按钮无悬停动画，缩短落位等待、按下时长和光标被晃动后的重试间隔，归位与按键检查照旧。
            hover_wait, down_time, retry_wait = .02, .04, .1
        self._settle_cursor(client, hover_wait, guard, retry_wait=retry_wait)
        self._click_tol = self._cursor_tol()
        try:
            self.click(name=action, down_time=down_time)
        finally:
            self._click_tol = 0

    def training_turn(self, direction, guard, *, divisor=1):
        # 鼠标单位，每个约 .0062 度，任何窗口大小都一样
        step = {'left': -1000, 'right': 1000, 'left_small': -1000, 'right_small': 1000,
                'left_edge': -3000, 'right_edge': 3000,
                'left_far': -3000, 'right_far': 3000}.get(direction)
        if step is None or divisor not in (1, 2, 4, 8, 16) or not supported_size(self.size):
            raise RuntimeError('历练视角方向、步长或尺寸不明')
        turn(self, round(step/divisor), guard)
        return 'turned'

    def center_cursor(self, units, guard):
        """转视角前把光标放到窗口正中，确认停稳、没有按着键，正中和落点都没有被别的窗口盖住；不成立就不转。

        等 .07 秒，两次横移隔得太近会被游戏当成甩鼠标而放大。"""
        x, y = self.size[0]//2, self.size[1]//2
        self._settle_cursor((x, y), .07, guard)
        self.point = None
        if win32gui.WindowFromPoint(win32gui.ClientToScreen(self.target, (x+units, y))) != self.target:
            raise RuntimeError('转向落点被其他窗口遮挡，未调整视角')

    def training_aim_sweep(self, direction, guard, observe, *, max_seconds=8.0, speed=None):
        """战后同方向连续修正到白光：无右键，鼠标线程与识别线程并行。

        输入线程按真实时间均匀发送小步水平相对位移；调用线程持续重读白光位置。
        观察者返回真值即刻停止；到时间或位移上限仍为 None 则返回最后观察结果。
        镜头连续移动，不在每次识别时停顿；不能把图标或背景亮斑当作白光来冲刺。
        ``speed`` 可让调用方在接近中线时切换到较慢的末段速度，减少取样延迟造成的过冲。
        """
        sign = {'left': -1, 'right': 1}.get(direction)
        if speed is not None and (isinstance(speed, bool) or not isinstance(speed, (int, float))
                                  or not 0 < speed <= 4000):
            raise RuntimeError('历练连续对中速度无效')
        if (sign is None or not callable(guard) or not callable(observe)
                or isinstance(max_seconds, bool)
                or not isinstance(max_seconds, (int, float))
                or not 0 < max_seconds <= 15 or not supported_size(self.size)):
            raise RuntimeError('历练连续对中参数或画面尺寸不明')
        w, h = self.size
        if w < 120:
            raise RuntimeError('历练画面过窄，未连续调整视角')
        self.point = None
        row = h // 2
        margin = max(1, round(40 * w / 1920))
        start_x = margin if sign > 0 else w - margin
        recenter_x = w - margin if sign > 0 else margin
        start = (start_x, row)
        start_screen = win32gui.ClientToScreen(self.target, start)
        recenter_screen_x = win32gui.ClientToScreen(self.target, (recenter_x, row))[0]
        guard()
        self._wait_keys_clear(guard)
        self.move(*start)
        time.sleep(.05)
        if (self.capture.hwnd_window is not self.hwnd_window
                or win32gui.WindowFromPoint(start_screen) != self.target):
            raise RuntimeError('历练连续对中起点被遮挡，未调整视角')
        if tuple(win32gui.GetCursorPos()) != tuple(start_screen):
            raise RuntimeError('历练连续对中鼠标未到起点，未调整视角')
        guard()
        speed = TRAINING_AIM_SPEED if speed is None else float(speed)
        max_units = max(1, int(round(speed * float(max_seconds))))
        stop_event = threading.Event()
        state = {'moved': 0}
        worker_error = [None]

        def rotate():
            try:
                _training_aim_rotate(
                    guard=guard, sign=sign, speed=speed, max_units=max_units,
                    start_pos=start_screen, recenter_x=recenter_screen_x,
                    stop_event=stop_event, state=state,
                    emit=win32api.mouse_event, cursor_pos=win32gui.GetCursorPos,
                    move_cursor=win32api.SetCursorPos)
            except BaseException as exc:
                worker_error[0] = exc
                stop_event.set()

        rotator = threading.Thread(target=rotate, name='ok-sp-training-smooth-aim', daemon=True)
        rotator.start()
        answer = None
        observer_error = None
        try:
            while rotator.is_alive() and not stop_event.is_set():
                answer = observe()
                if answer is not None:
                    stop_event.set()
                    break
        except BaseException as exc:
            observer_error = exc
        finally:
            stop_event.set()
            rotator.join(timeout=1.0)
        if rotator.is_alive():
            rotator.join(timeout=.5)
            raise RuntimeError('历练连续转向线程未按时停止，已停止输入')
        if worker_error[0] is not None:
            raise worker_error[0]
        if observer_error is not None:
            raise observer_error
        if answer is not None:
            return answer
        return observe()

    def weekly_scan_turn(self, guard, units=600):
        """周本战后转动视角：真正连续按住右键，每 6ms 发 20 单位。

        用户手动验证过的连续转动手感来自旧调试脚本：RightDown 后持续发相对
        位移，而不是 ``hotel_turn_step`` 那样拆成分片。这里复用同样的输入，
        但每次发事件前都调用 guard，并在 finally 中确保右键松开。默认 600
        单位是扫视一段；找光球偏轴时也按实测偏差传入更短的同向连续位移，
        让镜头一次平滑滑到位，而非按固定档位分段跳转。
        """
        if not supported_size(self.size):
            raise RuntimeError('周本平滑转向尺寸不明')
        if not isinstance(units, int) or not units or abs(units) > 900 or units % 20:
            raise RuntimeError('周本平滑转向步长无效')
        import win32api
        import win32con
        import win32gui
        w, h = self.size
        center = (w // 2, h // 2)
        self.point = None
        guard()
        self._wait_keys_clear(guard)
        self.move(*center)
        time.sleep(.05)
        dest = win32gui.ClientToScreen(self.target, center)
        if (self.capture.hwnd_window is not self.hwnd_window
                or win32gui.WindowFromPoint(dest) != self.target):
            raise RuntimeError('周本平滑转向起点被遮挡，未调整视角')
        if win32gui.GetCursorPos() != dest:
            raise RuntimeError('周本平滑转向鼠标未回中，未调整视角')
        guard()
        win32api.mouse_event(win32con.MOUSEEVENTF_RIGHTDOWN, 0, 0, 0, 0)
        try:
            for _ in range(abs(units) // 20):
                guard()
                win32api.mouse_event(win32con.MOUSEEVENTF_MOVE,
                                     20 if units > 0 else -20, 0, 0, 0)
                time.sleep(.006)
        finally:
            win32api.mouse_event(win32con.MOUSEEVENTF_RIGHTUP, 0, 0, 0, 0)
        guard()
        time.sleep(.12)
        return 'turned'

    def weekly_scan_for_glow(self, guard, observe, *, max_units=WEEKLY_SCAN_MAX_UNITS):
        """原地连续转一整圈找白光；取帧/识别在调用线程，鼠标在独立线程同步连续走。

        旧实机 helper 的做法：一次 RIGHTDOWN 后按时钟配速连续发相对位移，直到
        ``observe`` 返回非 None 或走满 ``max_units``；不能每转 600 单位就松手、
        等待识别再转下一段。每个事件前仍执行生产 guard，异常或完成都在 finally
        释放右键，鼠标线程的错误原样抛给调用方。回中只发生在鼠标抵达右边界时。
        """
        if not supported_size(self.size):
            raise RuntimeError('周本连续扫描尺寸不明')
        if (not callable(observe) or not isinstance(max_units, int)
                or not 0 < max_units <= WEEKLY_SCAN_MAX_UNITS):
            raise RuntimeError('周本连续扫描参数无效')
        w, h = self.size
        row = h // 2
        start = (round(WEEKLY_SCAN_START_X * w / 1920), row)
        right = round(WEEKLY_SCAN_RECENTER_X * w / 1920)
        start_screen = win32gui.ClientToScreen(self.target, start)
        recenter_screen_x = win32gui.ClientToScreen(self.target, (right, row))[0]
        self.point = None
        guard()
        self._wait_keys_clear(guard)
        self.move(*start)
        time.sleep(.05)
        if (self.capture.hwnd_window is not self.hwnd_window
                or win32gui.WindowFromPoint(start_screen) != self.target):
            raise RuntimeError('周本连续扫描起点被遮挡，未调整视角')
        if win32gui.GetCursorPos() != start_screen:
            raise RuntimeError('周本连续扫描鼠标未到起点，未调整视角')
        guard()
        stop_event = threading.Event()
        state = {'moved': 0}
        worker_error = [None]

        def rotate():
            try:
                _weekly_scan_rotate(
                    guard=guard, max_units=max_units, start_pos=start_screen,
                    recenter_x=recenter_screen_x, stop_event=stop_event, state=state,
                    emit=win32api.mouse_event, cursor_pos=win32gui.GetCursorPos,
                    move_cursor=win32api.SetCursorPos)
            except BaseException as exc:  # 原样交回调用线程，含 F10/失焦/输入错误
                worker_error[0] = exc
                stop_event.set()

        rotator = threading.Thread(target=rotate, name='ok-sp-weekly-smooth-scan', daemon=True)
        rotator.start()
        point = None
        observer_error = None
        try:
            while rotator.is_alive() and not stop_event.is_set():
                point = observe()
                if point is not None:
                    stop_event.set()
                    break
        except BaseException as exc:
            observer_error = exc
        finally:
            stop_event.set()
            rotator.join(timeout=1.0)
        if rotator.is_alive():
            # stop_event 已置位，再等待一个短窗口；仍不退出则强制松开并报告错误。
            rotator.join(timeout=.5)
            win32api.mouse_event(win32con.MOUSEEVENTF_RIGHTUP, 0, 0, 0, 0)
            raise RuntimeError('周本连续扫描线程未按时停止，已松开右键')
        if worker_error[0] is not None:
            raise worker_error[0]
        if observer_error is not None:
            raise observer_error
        return point

    def weekly_look_up(self, guard):
        """周本战后稍抬视角：两次共约 1400 像素；仍能看见地板和屋顶缺口，不把镜头抬到只见天花板。"""
        if not supported_size(self.size):
            raise RuntimeError('周本抬头尺寸不明')
        import win32api
        import win32con
        w, h = self.size
        step = round(700 * h / 1080)
        tol = max(5, round(10 * w / 1920))
        self.point = None
        for _ in range(2):
            guard()
            self._wait_keys_clear(guard)
            launch = (w // 2, round(h * .68))
            dest = win32gui.ClientToScreen(self.target, launch)
            if (self.capture.hwnd_window is not self.hwnd_window
                    or tuple(self.capture.get_abs_cords(*launch)) != dest
                    or win32gui.WindowFromPoint(dest) != self.target):
                raise RuntimeError('周本抬头回中坐标核对失败或被遮挡，未调整视角')
            self.move(*launch)
            time.sleep(.05)
            actual = win32gui.GetCursorPos()
            if any(abs(a - b) > tol for a, b in zip(actual, dest)):
                raise RuntimeError('周本抬头鼠标回中未确认，未调整视角')
            win32api.mouse_event(win32con.MOUSEEVENTF_MOVE, 0, -step, 0, 0)
            guard()
            time.sleep(.1)
        return 'looked_up'

    def hotel_turn_step(self, step, guard):
        """按相对步长分片平滑转动旅馆视角；每片<=60且间隔20ms落入引擎线性区，撞边先安全回位再续发。"""
        if type(step) is not int or step == 0 or abs(step) > 1600 or not supported_size(self.size):
            raise RuntimeError('旅馆视角步长或尺寸不明')
        import win32con
        w, h = self.size
        scaled, max_chunk = step*2, 120  # 一步两个鼠标单位；转多少度和窗口多大无关，不按宽度缩放
        sign = 1 if scaled > 0 else -1
        remaining = abs(scaled)
        chunks = []
        while remaining > 0:
            part = min(remaining, max_chunk)
            chunks.append(sign * part)
            remaining -= part
        self.point = None

        def near(first, second):
            return all(abs(x-y) <= 5 for x, y in zip(first, second))

        def inspect_cursor():
            guard()
            self.clickable()
            pos = win32gui.GetCursorPos()
            x, y = win32gui.ScreenToClient(self.target, pos)
            if not (0 <= x < w and 0 <= y < h):
                raise RuntimeError('鼠标已离开游戏客户区，未调整视角')
            if win32gui.WindowFromPoint(pos) != self.target:
                raise RuntimeError('鼠标所在位置被其他窗口遮挡，未调整视角')
            return pos, x

        for i, chunk in enumerate(chunks):
            pos, x = inspect_cursor()
            if not 0 <= x + chunk < w:
                launch = (w // 4 if chunk > 0 else (w * 3) // 4, h // 2)
                dest = win32gui.ClientToScreen(self.target, launch)
                if (self.capture.hwnd_window is not self.hwnd_window
                        or tuple(self.capture.get_abs_cords(*launch)) != dest):
                    raise RuntimeError('鼠标回中坐标核对失败，未调整视角')
                if not near(inspect_cursor()[0], pos) or win32gui.WindowFromPoint(dest) != self.target:
                    raise RuntimeError('鼠标位置变化或回中点被遮挡，未调整视角')
                self.move(*launch)
                pos, x = inspect_cursor()
                if not near(pos, dest):
                    raise RuntimeError('鼠标回中未确认，未继续调整视角')

            actual, actual_x = inspect_cursor()
            if not near(actual, pos):
                raise RuntimeError('校验期间鼠标位置变化超过 5 像素，未调整视角')
            if not 0 <= actual_x + chunk < w:
                return 'edge_retry'
            if win32gui.WindowFromPoint((actual[0] + chunk, actual[1])) != self.target:
                raise RuntimeError('转向落点被其他窗口遮挡，未调整视角')
            win32api.mouse_event(win32con.MOUSEEVENTF_MOVE, chunk, 0, 0, 0)
            guard()
            if i + 1 < len(chunks):
                time.sleep(.016)
        return 'turned'

    def view_turn(self, units, guard, *, observing=False):
        """发一次横移转视角，右正左负；按着方向键跑动时也能用。observing 表示程序正按住右键观察。

        转多少度跟移动量、镜头灵敏度成正比；玩家动过鼠标以后还会被游戏放大约 4.2 倍，见 turn_rate。
        连着转时两次之间至少隔 .05 秒，否则后面几次按没放大算，前后不一样。
        """
        check_view_turn(units, self.size)
        import win32con
        self.point = None
        guard()
        self.check()
        if self._any_input_held(win32con.VK_RBUTTON if observing else None):
            raise hard_stop('检测到按键或鼠标按下，停止输入。')
        middle = self.size[0]//2, self.size[1]//2
        home = win32gui.ClientToScreen(self.target, middle)
        if tuple(self.capture.get_abs_cords(*middle)) != home:
            raise RuntimeError('坐标不一致')
        if win32gui.WindowFromPoint(home) != self.target:
            raise blocked('游戏画面中央被遮挡，未转动视角。', middle)
        win32api.mouse_event(win32con.MOUSEEVENTF_MOVE, units, 0, 0, 0)
        win32api.SetCursorPos(home)  # 游戏只认横移量；光标放回游戏中央，不留在别的窗口上

    def hotel_steer(self, step, guard):
        """按住 W 走门期间的轻量单次水平纠偏（<=60），无 sleep 阻塞。"""
        if type(step) is not int or step == 0 or abs(step) > 60 or not supported_size(self.size):
            raise RuntimeError('旅馆行进微调步长或尺寸不明')
        return self.hotel_turn_step(step, guard)

    def training_scroll(self, point, guard):
        """仅下翻一次潜质探索列表。调用方重新识别卡片，本操作不点选。"""
        if self._training_scrolled:
            raise RuntimeError('本次已下翻历练列表，不重复滚动')
        if (not supported_size(self.size) or not isinstance(point, tuple) or len(point) != 2
                or not all(type(n) is int for n in point)
                or not (1120 <= point[0] < 1190 and 650 <= point[1] < 690)):
            raise RuntimeError('历练滚动位置超出已确认区域')
        self._scroll_once(point, guard, training=True)

    def hotel_scroll(self, guard, ticks, still_list):
        """城中大事左栏。每格检查标题和光标，整组后由任务重读目录。"""
        if type(ticks) is not int or not 1 <= ticks <= 3 or not callable(still_list):
            raise RuntimeError('旅馆滚动范围或目录复核无效')
        return self._scroll_once((190,740), guard, ticks=ticks, still_list=still_list)

    def option_scroll(self, guard):
        """大世界里的互动列表下移一项。"""
        return self._scroll_once((960, 540), guard)

    def goal_scroll(self, guard, ticks, still_list):
        """历练页「培养目标」列表。每格检查页面和光标，调用方重读列表，本操作不点选。"""
        if type(ticks) is not int or not 1 <= ticks <= 3 or not callable(still_list):
            raise RuntimeError('培养目标滚动范围或列表复核无效')
        return self._scroll_once((900,650), guard, ticks=ticks, still_list=still_list)

    def _scroll_once(self, point, guard, *, training=False, ticks=1, still_list=None):
        point = client_point(point, self.size)
        tol = self._cursor_tol()

        def check_binding():
            target_screen = win32gui.ClientToScreen(self.target, point)
            if (self.capture.hwnd_window is not self.hwnd_window
                    or tuple(self.capture.get_abs_cords(*point)) != target_screen
                    or win32gui.WindowFromPoint(target_screen) != self.target):
                raise RuntimeError('滚动窗口、坐标或遮挡状态变化')
            return target_screen

        self.point = None
        guard()
        check_binding()
        try:
            for i in range(ticks):
                if i == 0:
                    self._settle_cursor(point, .09)
                else:
                    time.sleep(.045)
                for _ in range(6):
                    if still_list and not still_list():
                        return i
                    guard()
                    waited = self._wait_keys_clear(guard)
                    target_screen = check_binding()
                    rehomed = False
                    if not self._cursor_near(target_screen, tol):
                        self._settle_cursor(point, .045)
                        rehomed = True
                    if waited or rehomed:
                        continue
                    break
                else:
                    raise hard_stop('滚动前状态持续变动，停止滚动。')
                if training:
                    self._training_scrolled = True
                self.point = point
                self._click_tol = tol
                try:
                    self.scroll(*point, -1)
                finally:
                    self._click_tol = 0
            return ticks
        finally:
            self._click_tol = 0
            self.point = None

    def activity_keys(self, keys, seconds, guard, release_when=None):
        if keys == ('space',):
            allowed = seconds in (.07, .95) or (seconds == 1.1 and release_when is not None)
        elif keys in (('f',), ('1',), ('2',), ('3',)):
            allowed = (seconds == .06 and release_when is None
                       or keys == ('f',) and seconds == 2.2 and callable(release_when))  # QTE 按住
        elif keys == ('esc',):
            allowed = seconds == .06 and release_when is None
        elif keys in (('a',), ('d',)):
            allowed = seconds == .12 and release_when is None
        elif keys == ('s',):
            allowed = 0 < seconds <= 1.2 and (release_when is None or callable(release_when))
        elif keys in (('w',), ('w', 'a'), ('w', 'd'), ('w', 'shift')) and release_when is not None:
            # 周本领奖需要一次持续按住 Shift+W 走到光球（上限 12 秒）；
            # 方向键本身仍由释放条件/超时兜底，不会无限按住。
            allowed = callable(release_when) and 0 < seconds <= 12.
        else:
            allowed = keys in (('w',), ('w', 'a'), ('w', 'd'), ('w', 'shift')) and 0 < seconds <= .12
        if not allowed:
            raise RuntimeError('不支持的操作')
        LiveInput._guarded_activity_keys(self, keys, seconds, guard, release_when)

    def run(self, keys, seconds, guard, release_when):
        """按住方向键跑到 release_when 成立或时间到；横着、斜着跑都不带动镜头。"""
        check_run(keys, seconds, release_when)
        self.point = None
        guard()
        self._wait_keys_clear(guard)
        if any(win32api.GetAsyncKeyState(k) & 0x8000 for k in (32, 65, 68, 70, 83, 87)):
            raise RuntimeError('检测到手动按键，停止活动输入')
        from src.daily_flow.key_runtime import hold_keys
        hold_keys(self._key_controller, keys, seconds, guard, release_when)

    def activity_tap_during_hold(self, key, guard, *, down_time=.06):
        """在本模块自己用 activity_keys 长按期间点按一个独立键。

        普通 activity_keys(('f',)) 会先走 _wait_keys_clear；它会把本模块仍按着的
        W/Shift 当成人为输入拒绝。实机手动操作（2026-12-22 21:39:43）确认：
        持续按住 W+Shift 时连续点 F 可以先出现领奖面板。这里使用同一套带回收的
        hold_keys，仍逐次执行 guard，但不要求先松开正在用于冲刺的 W/Shift。
        """
        if key not in ('f', '1', '2', '3') or down_time != .06:
            raise RuntimeError('不支持的并发活动点按')
        from src.daily_flow.key_runtime import hold_keys
        guard()
        hold_keys(self._key_controller, (key,), down_time, guard)

    def _guarded_activity_keys(self, keys, seconds, guard, release_when):
        self.point = None
        guard()
        self._wait_keys_clear(guard)
        manual = (32, 65, 68, 70, 87, 83) if keys == ('s',) else (32, 65, 68, 70, 87)
        if keys in (('1',), ('2',), ('3',), ('f',)):
            manual += (49, 50, 51, 16, 17, 18)
        if any(win32api.GetAsyncKeyState(k) & 0x8000 for k in manual):
            raise RuntimeError('检测到手动按键，停止活动输入')
        from src.daily_flow.key_runtime import hold_keys
        if keys in (('w','a'), ('w','d')) and release_when is not None:
            # W 先按后松。侧向只参与起步，异常路径两键独立释放。
            from contextlib import ExitStack
            with ExitStack() as held:
                keyboard,code = self._key_controller('w')
                guard()
                held.callback(keyboard.release,code)
                keyboard.press(code)
                end = time.monotonic()+seconds
                side = held.enter_context(ExitStack())
                keyboard,code = self._key_controller(keys[1])
                guard()
                side.callback(keyboard.release,code)
                keyboard.press(code)
                until = time.monotonic()+.065
                while time.monotonic()<end:
                    guard()
                    if time.monotonic()>=until:
                        side.close()
                    if release_when():
                        break
                    time.sleep(.005)
            return
        hold_keys(self._key_controller, keys, seconds, guard, release_when)
