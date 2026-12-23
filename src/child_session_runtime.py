"""Host-side adapter that lets ok-sp tasks drive the game in a Windows child session.

Every frame and input is forwarded to the project agent inside the child session.
This module never sends input from the host desktop. Before every action it asks
the agent for fresh window, foreground, pointer and manual-key state; unknown or
conflicting state raises RuntimeError before input is dispatched. The agent also
re-checks foreground/occlusion/manual keys under the same host call and refuses
with a not-sent error rather than reactivating a window.
"""
from __future__ import annotations

from contextlib import ExitStack
from dataclasses import dataclass
import os
import threading
import time

from src.config import GAME_CLASS, GAME_EXE
from src.daily_flow.camera_turn import hotel_turn_delta
from src.daily_flow.journal import LEGACY_ESTATE_PENDING_PATH as LOCK
from src.estate_run import BONUS, ESC, INCOME, TARGETS, button
from src.resolution import client_point, supported_size, unsupported_reason

REWARD_AREAS = {
    "training_tab": (547, 200, 775, 276),
    "settings_menu": (1519, 281, 1600, 359),
    "settings_settings": (1194, 31, 1256, 96),
    "settings_classic": (1544, 510, 1715, 587),
    "settings_fold": (1544, 510, 1715, 587),
    "settings_pick_simple": (1550, 680, 1715, 737),
    "settings_simple": (1793, 15, 1896, 111),
    "roam_entry": (501, 445, 619, 515), "roam_tab": (279, 201, 484, 277),
    "roam_claim": (1470, 342, 1601, 781), "footprint_claim": (291, 308, 365, 722),
    "pass_entry": (1395, 392, 1535, 516),
    "pass_tasks_tab": (850, 27, 931, 103), "pass_track_tab": (760, 25, 836, 102),
    "pass_track_claim": (1314, 950, 1498, 1025), "pass_tasks_claim": (1314, 950, 1498, 1025),
}

F10_VK = 0x79
_KEY_VK = {"space": 32, "w": 87, "a": 65, "d": 68, "s": 83, "q": 81, "e": 69, "f": 70,
           "shift": 16, "lshift": 160, "rshift": 161, "ctrl": 17, "alt": 18, "esc": 27}
_BUTTON_VK = {"left": 1, "right": 2, "middle": 4, "mouse4": 5, "mouse5": 6, "xbutton1": 5, "xbutton2": 6}
_MOUSE_NAMES = ("left", "right", "middle", "mouse4", "mouse5", "xbutton1", "xbutton2")


def _norm_key(key):
    if not isinstance(key, str):
        raise RuntimeError("不支持的按键")
    value = key.strip().lower()
    if value not in _KEY_VK and value not in _MOUSE_NAMES:
        raise RuntimeError(f"不支持的按键: {key}")
    return value


def _vk(key):
    key = _norm_key(key)
    return _KEY_VK.get(key, _BUTTON_VK.get(key, 0))


def _f10_pressed():
    """Host-side emergency stop, also covering RDP view-only input."""
    try:
        import win32api
        return bool(int(win32api.GetAsyncKeyState(F10_VK)) & 0x8000)
    except Exception:
        # If host key state cannot be read, never fake a stop key that is not there.
        return False


def _key_vks(key):
    if key == "shift":
        return {16, 160}
    if key == "ctrl":
        return {17, 162}
    if key == "alt":
        return {18, 164}
    return {_KEY_VK[key]}


@dataclass(frozen=True)
class WindowIdentity:
    hwnd: int
    pid: int
    agent_pid: int
    session: int
    exe: str
    title: str
    cls: str
    elevated: bool


class ChildInputBase:
    """Shared guarded primitives; mixin is used by plain and estate drivers."""
    is_child_session = True

    def __init__(self, adapter, *, estate=False):
        self.adapter = adapter
        self.capture = adapter.capture
        self.hwnd_window = adapter.capture.hwnd_window
        if LOCK.exists():
            raise RuntimeError("上次领取结果未核实，已阻止重复操作。请先人工核账，见 README。")
        self._estate = estate
        self._lock = threading.RLock()
        self._held_keys = set()
        self._held_buttons = set()
        self._closed = False
        self._training_scrolled = False
        self.point = None
        self.pending = None
        probe = self._probe()
        self._validate_basic(probe)
        size = (int(probe["width"]), int(probe["height"]))
        reason = unsupported_reason(size)
        if reason:
            raise RuntimeError(f"子会话{reason}。")
        self.size = size
        self.identity = WindowIdentity(int(probe["hwnd"]), int(probe["game_pid"]),
                                      int(probe["agent_pid"]), int(probe["session"]),
                                      str(probe["game_exe"]), str(probe["title"]).strip(),
                                      str(probe["game_class"]), bool(probe["elevated"]))
        if (self.identity.exe.casefold() != GAME_EXE.casefold() or self.identity.cls != GAME_CLASS
                or self.identity.title != "SilverPalace" or self.identity.pid <= 0):
            raise RuntimeError("子会话窗口身份与白银之城不匹配，未发送输入。")
        self._validate_probe(probe)
        self.target = self.hwnd_window.hwnd
        self.hwnd_window.visible_monitors.append(self)
        try:
            # A fresh task checks foreground without activating or moving the cursor.
            self.check()
        except BaseException:
            if self in self.hwnd_window.visible_monitors:
                self.hwnd_window.visible_monitors.remove(self)
            self.release_all(suppress=True)
            raise

    # ---- agent access ----
    def _call(self, cmd, **kwargs):
        try:
            reply = self.adapter.client.call(cmd, **kwargs)
        except Exception as exc:
            raise RuntimeError(f"子会话命令 {cmd} 失败: {exc}") from exc
        if not isinstance(reply, dict) or reply.get("error"):
            raise RuntimeError(f"子会话命令 {cmd} 被拒绝: {reply}")
        return reply

    def _probe(self, x=None, y=None):
        kwargs = {}
        if x is not None and y is not None:
            kwargs = {"x": int(x), "y": int(y)}
        return self._call("ok_probe", **kwargs)

    def _validate_basic(self, probe):
        if not isinstance(probe, dict):
            raise RuntimeError("子会话状态未知，停止输入。")
        if probe.get("error") or probe.get("match_count") != 1 or not probe.get("exists"):
            raise RuntimeError("子会话游戏窗口不存在、隐藏、最小化或匹配不唯一，停止输入。")
        hwnd = int(probe.get("hwnd") or 0)
        if (not hwnd or probe.get("target_matches_spec") is not True
                or hwnd not in (probe.get("match_hwnds") or [])):
            raise RuntimeError("子会话游戏窗口身份不明，停止输入。")
        if not probe.get("visible") or probe.get("iconic"):
            raise RuntimeError("子会话游戏窗口不可见，停止输入。")
        if int(probe.get("session") or -1) <= 0 or int(probe.get("agent_pid") or 0) <= 0:
            raise RuntimeError("子会话状态不明，停止输入。")
        if not probe.get("elevated"):
            raise RuntimeError("子会话 agent 未以管理员权限运行，无法可靠操作游戏。")

    def _validate_probe(self, probe):
        self._validate_basic(probe)
        if int(probe.get("session") or -1) != self.identity.session or int(probe.get("agent_pid") or 0) != self.identity.agent_pid:
            raise RuntimeError("子会话或 agent 已切换，请重启任务。")
        if (int(probe.get("hwnd") or 0) != self.identity.hwnd
                or int(probe.get("game_pid") or 0) != self.identity.pid
                or str(probe.get("game_exe") or "").casefold() != self.identity.exe.casefold()
                or str(probe.get("game_class") or "") != self.identity.cls
                or str(probe.get("title") or "").strip() != self.identity.title
                or (int(probe.get("width") or 0), int(probe.get("height") or 0)) != self.size):
            raise RuntimeError("子会话窗口身份或客户区已变化，停止输入。")

    def _forbid_manual(self, probe, allowed_vk=()):
        if F10_VK in (probe.get("down") or []):
            raise RuntimeError("按下 F10，停止本次子会话操作")
        allowed = set(allowed_vk)
        for vk in probe.get("down") or []:
            if vk not in allowed:
                raise RuntimeError("检测到手动按键或鼠标操作，停止子会话输入")

    def _require_front(self, probe, *, check_blocked=True, held=None):
        self._validate_probe(probe)
        if probe.get("safety_stop"):
            raise RuntimeError("子会话 agent 已触发安全停止（F10、失焦或人工输入），请重新启动任务")
        if _f10_pressed():
            raise RuntimeError("按下 F10，停止本次子会话操作")
        if not probe.get("foreground"):
            raise RuntimeError("子会话游戏窗口不在前台，已停止输入。")
        allowed = set()
        for key in (self._held_keys if held is None else held):
            allowed |= _key_vks(key)
        for button in self._held_buttons:
            allowed.add(_BUTTON_VK[button])
        # F10 is always an independent stop.
        if F10_VK in (probe.get("down") or []):
            raise RuntimeError("按下 F10，停止本次子会话操作")
        if check_blocked:
            self._forbid_manual(probe, allowed)

    def _needs_pointer(self):
        # Before an absolute move the pointer may legitimately be outside the game.
        return self.point is not None or bool(self._held_buttons)

    def _require_pointer(self, probe):
        if not probe.get("cursor_inside") or not probe.get("cursor_on_game"):
            raise RuntimeError("子会话鼠标不在游戏客户区或位置被遮挡，停止输入。")
        if self.point is not None and not probe.get("cursor_at_point"):
            raise RuntimeError("子会话光标偏移或目标被遮挡，停止点击。")

    def check(self):
        with self._lock:
            if self._closed:
                raise RuntimeError("子会话输入驱动已关闭。")
            probe = self._probe()
            self._require_front(probe)
            if self._needs_pointer():
                self._require_pointer(probe)
            return True

    def clickable(self):
        with self._lock:
            if self._closed:
                raise RuntimeError("子会话输入驱动已关闭。")
            probe = self._probe()
            self._require_front(probe)
            if self._needs_pointer():
                self._require_pointer(probe)
            return True

    def release_all(self, suppress=False):
        errors = []
        with self._lock:
            for key in sorted(self._held_keys):
                try:
                    self.adapter.client.call("key_up", key=key)
                except Exception as exc:
                    errors.append(exc)
                else:
                    self._held_keys.discard(key)
            for button in sorted(self._held_buttons):
                try:
                    self.adapter.client.call("mouse_up", key=button)
                except Exception as exc:
                    errors.append(exc)
                else:
                    self._held_buttons.discard(button)
        if errors and not suppress:
            raise RuntimeError(f"子会话按键释放失败: {errors[0]}")
        return not errors

    def on_destroy(self):
        self._closed = True
        self.release_all(suppress=True)

    def _send_key_hold(self, key, done):
        key = _norm_key(key)
        if key in _BUTTON_VK:
            raise RuntimeError("鼠标按钮必须通过 mouse_down/mouse_up 发送")
        if key in self._held_keys:
            raise RuntimeError(f"按键 {key} 已按住，拒绝重复按下")
        with self._lock:
            self.check()
            self._held_keys.add(key)
            primary = None
            try:
                self._call("key_down", key=key)
                done()
            except BaseException as exc:
                primary = exc
                raise
            finally:
                try:
                    self._release_key_locked(key)
                except BaseException:
                    if primary is None:
                        raise

    def _release_key_locked(self, key):
        with self._lock:
            self._call("key_up", key=key)
            self._held_keys.discard(key)

    def send_key_down(self, key):
        key = _norm_key(key)
        if key in _BUTTON_VK:
            raise RuntimeError("鼠标按钮必须通过 mouse_down/mouse_up 发送")
        with self._lock:
            self.check()
            if key in self._held_keys:
                raise RuntimeError(f"按键 {key} 已按住，拒绝重复按下")
            self._held_keys.add(key)
            try:
                self._call("key_down", key=key)
            except BaseException:
                try:
                    self._release_key_locked(key)
                except Exception:
                    pass
                raise

    def send_key_up(self, key):
        key = _norm_key(key)
        if key in self._held_keys:
            self._release_key_locked(key)

    def back(self):
        self._press_key("esc", .06)

    def _press_key(self, key, down_time=.06):
        def hold():
            time.sleep(max(0, float(down_time)))
        self._send_key_hold(key, hold)

    def send_key(self, key, down_time=.06):
        self._press_key(key, down_time)

    def _button(self, key):
        if key not in _MOUSE_NAMES:
            raise RuntimeError(f"不支持的鼠标按钮: {key}")
        return {"xbutton1": "mouse4", "xbutton2": "mouse5"}.get(key, key)

    def _press_button(self, key, done, *, x=-1, y=-1):
        key = self._button(key)
        if key in self._held_buttons:
            raise RuntimeError(f"鼠标按钮 {key} 已按住，拒绝重复按下")
        with self._lock:
            self.check()
            if key in self._held_buttons:
                raise RuntimeError(f"鼠标按钮 {key} 已按住，拒绝重复按下")
            self._held_buttons.add(key)
            primary = None
            try:
                self._call("mouse_down", key=key, x=int(x), y=int(y))
                done()
            except BaseException as exc:
                primary = exc
                raise
            finally:
                try:
                    self._call("mouse_up", key=key)
                    self._held_buttons.discard(key)
                except BaseException:
                    if primary is None:
                        raise

    def _click_at(self, x, y, name=None, down_time=.06, key="left"):
        key = self._button(key)
        with self._lock:
            self.check()
            self._call("move", x=int(x), y=int(y))
            self.point = (int(x), int(y))
            time.sleep(.09)
            probe = self._probe(x, y)
            self._require_front(probe)
            if not probe.get("cursor_at_point") or not probe.get("point_clear") or not probe.get("cursor_on_game"):
                raise RuntimeError("子会话点击目标未确认或已被遮挡，停止点击。")
            self._call("click", x=int(x), y=int(y), key=key, down_time=float(down_time))
        return True

    def move(self, x, y):
        with self._lock:
            self.check()
            self._call("move", x=int(x), y=int(y))
            self.point = (int(x), int(y))

    def scroll(self, x, y, scroll_amount):
        with self._lock:
            self.check()
            self._call("scroll", x=int(x), y=int(y), amount=int(scroll_amount))

    def swipe(self, from_x, from_y, to_x, to_y, duration, settle_time=0):
        with self._lock:
            self.check()
            self._call("swipe", from_x=int(from_x), from_y=int(from_y), to_x=int(to_x), to_y=int(to_y),
                       duration=float(duration) / 1000, settle_time=float(settle_time or 0))

    def mouse_down(self, x=-1, y=-1, name=None, key="left"):
        key = self._button(key)
        with self._lock:
            self.check()
            if key in self._held_buttons:
                raise RuntimeError(f"鼠标按钮 {key} 已按住，拒绝重复按下")
            self._held_buttons.add(key)
            try:
                self._call("mouse_down", key=key, x=int(x), y=int(y))
            except BaseException:
                try:
                    self._call("mouse_up", key=key)
                    self._held_buttons.discard(key)
                except Exception:
                    pass
                raise

    def mouse_up(self, key="left"):
        key = self._button(key)
        with self._lock:
            if key in self._held_buttons:
                self._call("mouse_up", key=key)
                self._held_buttons.discard(key)

    def input_text(self, text):
        with self._lock:
            self.check()
            self._call("input_text", text=str(text))

    # ---- controls used by ok-sp tasks ----
    def _reward_areas(self, action):
        if action in REWARD_AREAS:
            l, t, r, b = REWARD_AREAS[action]
            return lambda x, y: l <= x < r and t <= y < b
        if action in {"events_entry", "sign_entry", "calendar_entry", "mail_entry",
                      "signin_claim", "mail_claim", "reward_close_overlay",
                      "calendar_claim", "mail_all"}:
            return lambda x, y: 0 <= x < 1920 and 0 <= y < 1080
        return None

    def send_reward_esc(self, guard):
        self.point = None
        guard()
        self.clickable()
        self._press_key("esc", .06)

    def send_reward_point(self, action, point, guard):
        allowed = self._reward_areas(action)
        if allowed is None:
            raise RuntimeError("不支持的日常输入")
        x, y = point
        if not allowed(x, y):
            raise RuntimeError("日常目标超出允许区域")
        self.click_client(action, point, guard)

    def click_client(self, action, point, guard):
        x, y = point
        if not (0 <= x < 1920 and 0 <= y < 1080):
            raise RuntimeError("目标超出客户区")
        self.point = None
        guard()
        self.clickable()
        w, h = self.size
        client = round(x * w / 1920), round(y * h / 1080)
        if not (0 <= client[0] < w and 0 <= client[1] < h):
            raise RuntimeError("目标超出实际客户区")
        with self._lock:
            self.check()
            self._call("move", x=client[0], y=client[1])
            self.point = client
            time.sleep(.045 if action == "activity_hand" and y in (780, 938, 965) else .09)
            guard()
            self.clickable()
            probe = self._probe(client[0], client[1])
            self._require_front(probe)
            if not (probe.get("cursor_at_point") and probe.get("point_clear") and probe.get("cursor_on_game")):
                raise RuntimeError("子会话点击目标未确认或被遮挡，停止点击。")
            self._call("click", x=client[0], y=client[1], key="left", down_time=.06)
        return True

    def _turn_relative(self, step, guard):
        if not supported_size(self.size):
            raise RuntimeError("视角调整尺寸不明")
        w, h = self.size
        step = round(step * w / 1920)
        self.point = None
        with self._lock:
            guard()
            self.clickable()
            probe = self._probe()
            self._require_front(probe)
            cursor = probe.get("cursor_client")
            if cursor is None or not probe.get("cursor_inside") or not probe.get("cursor_on_game"):
                raise RuntimeError("子会话鼠标不在游戏客户区，未调整视角")
            x = int(cursor[0])
            if not 0 <= x + step < w:
                launch = ((w - step) // 2 if abs(step) >= w // 2 else w // 2, h // 2)
                guard()
                self._call("move", x=int(launch[0]), y=int(launch[1]))
                time.sleep(.05)
                guard()
                after = self._probe(int(launch[0]), int(launch[1]))
                self._require_front(after)
                if (after.get("cursor_client") is None
                        or any(abs(int(a) - int(b)) > 5 for a, b in zip(after["cursor_client"][:2], launch))):
                    raise RuntimeError("子会话鼠标回中未确认，未调整视角")
                if not after.get("point_clear") or not after.get("cursor_at_point") or not after.get("cursor_on_game"):
                    raise RuntimeError("子会话鼠标回中被遮挡，未调整视角")
                return "recentered"
            if not 0 <= x + step < w:
                return "edge_retry"
            guard()
            probe = self._probe(int(x + step), int(cursor[1]))
            self._require_front(probe)
            if not probe.get("point_clear"):
                raise RuntimeError("子会话转向落点被遮挡，未调整视角")
            self._call("move_relative", dx=int(step), dy=0)
            guard()
            return "turned"

    def training_turn(self, direction, guard, *, divisor=1):
        step = {"left": -500, "right": 500, "left_small": -500, "right_small": 500,
                "left_edge": -1500, "right_edge": 1500,
                "left_far": -1500, "right_far": 1500}.get(direction)
        if step is None or divisor not in (1, 2, 4, 8, 16) or not supported_size(self.size):
            raise RuntimeError("历练视角方向、步长或尺寸不明")
        return self._turn_relative(round(step / divisor), guard)

    def hotel_turn(self, direction, guard):
        return self._turn_relative(hotel_turn_delta(direction), guard)

    def _scroll_once(self, point, guard, *, training=False, ticks=1, still_list=None):
        point = client_point(point, self.size)
        with self._lock:
            def check():
                guard()
                self.clickable()
                probe = self._probe(int(point[0]), int(point[1]))
                self._require_front(probe)
                if not probe.get("point_clear") or not probe.get("cursor_on_game"):
                    raise RuntimeError("子会话滚动目标被遮挡或状态变化")
                return probe
            self.point = None
            check()
            self._call("move", x=int(point[0]), y=int(point[1]))
            self.point = point
            try:
                for i in range(ticks):
                    time.sleep(.045 if i else .09)
                    if still_list and not still_list():
                        return i
                    check()
                    if training:
                        self._training_scrolled = True
                    self._call("scroll", x=int(point[0]), y=int(point[1]), amount=-1)
                return ticks
            finally:
                self.point = None

    def training_scroll(self, point, guard):
        if self._training_scrolled:
            raise RuntimeError("本次已下翻历练列表，不重复滚动")
        if (not supported_size(self.size) or not isinstance(point, tuple) or len(point) != 2
                or not all(type(n) is int for n in point)
                or not (1120 <= point[0] < 1190 and 650 <= point[1] < 690)):
            raise RuntimeError("历练滚动位置超出已确认区域")
        self._scroll_once(point, guard, training=True)

    def hotel_scroll(self, guard, ticks, still_list):
        if type(ticks) is not int or not 1 <= ticks <= 3 or not callable(still_list):
            raise RuntimeError("旅馆滚动范围或目录复核无效")
        return self._scroll_once((190, 740), guard, ticks=ticks, still_list=still_list)

    def _controller(self, key):
        """Return (device, code) with pynput-like press/release used by combat."""
        key = _norm_key(key)
        driver = self
        mouse = key in _BUTTON_VK
        button = {"xbutton1": "mouse4", "xbutton2": "mouse5"}.get(key, key)

        class _Device:
            def press(self, code):
                with driver._lock:
                    driver.clickable()
                    if mouse:
                        probe = driver._probe()
                        driver._require_front(probe)
                        driver._require_pointer(probe)
                        if button in driver._held_buttons:
                            raise RuntimeError(f"鼠标按钮 {button} 已按住，拒绝重复按下")
                        driver._held_buttons.add(button)
                        try:
                            driver._call("mouse_down", key=button, x=-1, y=-1)
                        except BaseException:
                            try:
                                driver._call("mouse_up", key=button)
                            except Exception:
                                pass
                            raise
                    else:
                        if key in driver._held_keys:
                            raise RuntimeError(f"按键 {key} 已按住，拒绝重复按下")
                        driver._held_keys.add(key)
                        try:
                            driver._call("key_down", key=key)
                        except BaseException:
                            try:
                                driver._release_key_locked(key)
                            except Exception:
                                pass
                            raise

            def release(self, code):
                with driver._lock:
                    if mouse:
                        if button in driver._held_buttons:
                            driver._call("mouse_up", key=button)
                            driver._held_buttons.discard(button)
                    elif key in driver._held_keys:
                        driver._release_key_locked(key)

        return _Device(), key

    def _key_controller(self, key):
        return self._controller(key)

    def get_mouse_button(self, key):
        return self._button(key)

    def manual_keys_pressed(self):
        with self._lock:
            probe = self._probe()
            self._require_front(probe, check_blocked=True)
            return set(probe.get("down") or [])

    def hotel_reverse_step(self, guard):
        self._guarded_activity_keys(('s',), .12, guard, None)

    def activity_keys(self, keys, seconds, guard, release_when=None):
        if keys == ("space",):
            allowed = seconds in (.07, .95) or (seconds == 1.1 and release_when is not None)
        elif keys == ("f",):
            allowed = seconds == .06 and release_when is None
        elif keys in (("a",), ("d",)):
            allowed = seconds == .12 and release_when is None
        elif keys in (("w",), ("w", "shift")) and release_when is not None:
            allowed = callable(release_when) and 0 < seconds <= 6.
        else:
            allowed = keys in (("w",), ("w", "a"), ("w", "d"), ("w", "shift")) and 0 < seconds <= .12
        if not allowed:
            raise RuntimeError("不支持的操作")
        self._guarded_activity_keys(keys, seconds, guard, release_when)

    def _guarded_activity_keys(self, keys, seconds, guard, release_when):
        self.point = None
        guard()
        self.clickable()
        self._hold_keys(tuple(_norm_key(k) for k in keys), seconds, guard, release_when)

    def _hold_keys(self, keys, seconds, guard, release_when=None):
        from time import monotonic
        with ExitStack() as held:
            for key in keys:
                guard()
                probe = self._probe()
                self._require_front(probe)
                with self._lock:
                    if key in self._held_keys:
                        raise RuntimeError(f"按键 {key} 已按住")
                    self._held_keys.add(key)
                    held.callback(self._release_key_locked, key)
                    self._call("key_down", key=key)
            end = monotonic() + float(seconds)
            while monotonic() < end:
                guard()
                with self._lock:
                    probe = self._probe()
                    self._require_front(probe)
                    if not probe.get("cursor_inside") or not probe.get("cursor_on_game"):
                        raise RuntimeError("子会话鼠标不在游戏客户区或位置被遮挡，停止输入。")
                if release_when and release_when():
                    break
                time.sleep(min(.005 if release_when else .025, max(0, end - monotonic())))


class ChildInput(ChildInputBase):
    pass


class ChildEstateInput(ChildInputBase):
    """Estate-only driver: same journal/lock contract as src.estate_input.EstateInput."""

    def send(self, action, boxes):
        with self._lock:
            self.check()
            self.point = None
            if action == ESC:
                self._press_key("esc", .06)
                return
            point = button(action, boxes)
            if point is None:
                raise RuntimeError("缺少唯一的目标按钮，未点击。")
            x, y = point
            w, h = self.size
            client = round(x * w / 1920), round(y * h / 1080)
            self.check()
            self._call("move", x=client[0], y=client[1])
            self.point = client
            time.sleep(.09)
            self.clickable()
            probe = self._probe(client[0], client[1])
            self._require_front(probe)
            if not (probe.get("cursor_at_point") and probe.get("point_clear") and probe.get("cursor_on_game")):
                raise RuntimeError("子会话地产目标被遮挡或位置变化，未点击。")
            if action in (BONUS, INCOME):
                if self.pending is not None:
                    raise RuntimeError('上一笔提交尚未核验，未点击。')
                # Must be on disk before the press. Any failure leaves the pending marker.
                LOCK.parent.mkdir(exist_ok=True)
                with LOCK.open("x", encoding="utf8") as f:
                    self.pending = action
                    f.write(time.strftime("%Y-%m-%d %H:%M:%S ") + action)
                    f.flush()
                    os.fsync(f.fileno())
            try:
                self._call("click", x=client[0], y=client[1], key="left", down_time=.06)
            except Exception:
                if action not in (BONUS, INCOME):
                    self.point = None
                raise
            return True

    def confirmed(self, action):
        if self.pending != action:
            raise RuntimeError("提交与回执不匹配。")
        LOCK.unlink()
        self.pending = None


class ChildSessionAdapter:
    """The object installed as the win interaction for ChildSession."""

    def __init__(self, capture, hwnd_window=None, client=None):
        self._client = client
        self.hwnd_window = hwnd_window if hwnd_window is not None else getattr(capture, "hwnd_window", None)
        self._capture = capture
        self._fresh_task = False
        self._drivers = []
        self._lock = threading.RLock()
        # A title click is one-shot per game process: record it when sent, not
        # only when the following transition has been observed. Otherwise a
        # timeout would allow a second click on the same PID.
        self._ok_title_clicked_pid = None
        self._ok_title_entered_pid = None

    @property
    def capture(self):
        return self._capture

    @capture.setter
    def capture(self, value):
        self._capture = value
        window = getattr(value, "hwnd_window", None)
        if window is not None:
            self.hwnd_window = window

    @property
    def client(self):
        if self._client is None:
            self._client = getattr(self.capture, "client", None)
        if self._client is None:
            from ok.child_session.client import AgentClient
            from ok.child_session.host import project_dir
            self._client = AgentClient(project_dir())
        return self._client

    def on_run(self):
        # Only the executor thread may mark a fresh target for the next task.
        from ok import og
        try:
            if og.executor is not None and og.executor.is_executor_thread():
                self._fresh_task = True
                # Clear the previous task's F10/lost-focus latch; if F10 is still
                # down, the fresh driver check rejects it immediately.
                try:
                    self.client.call("ok_clear_stop")
                except Exception:
                    pass
        except Exception:
            pass

    def _new(self, estate=False):
        self._fresh_task = False
        self.hwnd_window = getattr(self.capture, "hwnd_window", self.hwnd_window)
        driver = ChildEstateInput(self, estate=True) if estate else ChildInput(self)
        with self._lock:
            monitors = getattr(self.hwnd_window, "visible_monitors", ())
            self._drivers = [item for item in self._drivers if item in monitors]
            self._drivers.append(driver)
        return driver

    def foreground_input(self):
        return self._new(False)

    def estate_input(self):
        return self._new(True)

    def should_capture(self):
        return True

    def on_destroy(self):
        with self._lock:
            drivers = list(self._drivers)
            self._drivers.clear()
        for driver in drivers:
            try:
                driver.on_destroy()
            except Exception:
                pass
            monitors = getattr(driver.hwnd_window, "visible_monitors", ())
            if driver in monitors:
                try:
                    monitors.remove(driver)
                except Exception:
                    pass
        if hasattr(self, "_client") and self._client is not None:
            try:
                self._client.close()
            except Exception:
                pass

    def bring_to_front(self):
        # Never silently reactivate. The upstream tab/start controller may call this on its own.
        return bool(self.hwnd_window and self.hwnd_window.is_foreground())


_INSTALLED = False
LAUNCHER_NAMES = ("Launcher.exe", "SilverPalaceLauncherCN.exe")
LAUNCHER_ENV = "OK_SP_CHILD_LAUNCHER_PATH"
CHILD_START_TIMEOUT = 180


def find_launcher(game_path, env=None):
    """Locate the official launcher near the configured game executable.

    The client binary requires the launcher's short-lived -Key token; launching
    it directly is not equivalent. An explicit path can be supplied through
    OK_SP_CHILD_LAUNCHER_PATH; otherwise only a bounded ancestor scan runs.
    """
    source = os.environ if env is None else env
    override = (source.get(LAUNCHER_ENV) or "").strip()
    allowed = {name.casefold() for name in LAUNCHER_NAMES}
    if override:
        if not os.path.isfile(override) or os.path.basename(override).casefold() not in allowed:
            raise RuntimeError(
                f"{LAUNCHER_ENV} 必须是存在的官方启动器完整路径（" + " / ".join(LAUNCHER_NAMES) + "）")
        return os.path.abspath(override)
    if not game_path:
        return None
    folder = os.path.dirname(os.path.abspath(game_path))
    for _ in range(6):
        for name in LAUNCHER_NAMES:
            candidate = os.path.join(folder, name)
            if os.path.isfile(candidate):
                return candidate
        try:
            with os.scandir(folder) as entries:
                for entry in entries:
                    if entry.is_dir():
                        candidate = os.path.join(entry.path, "SilverPalaceLauncherCN.exe")
                        if os.path.isfile(candidate):
                            return candidate
        except OSError:
            pass
        parent = os.path.dirname(folder)
        if parent == folder:
            break
        folder = parent
    return None


def _emit_start_error(controller, message):
    if getattr(controller, "_ok_silent_start", False):
        return
    try:
        from ok.core.events import communicate
        translate = getattr(controller, "tr", None)
        communicate.starting_emulator.emit(True, translate(message) if callable(translate) else message, 0)
    except Exception:
        pass


def _finite_float(value, default):
    try:
        number = float(value)
    except (TypeError, ValueError):
        return default
    return number if number == number and number not in (float("inf"), float("-inf")) else default


def _wait_for_launcher(client, deadline, exit_event, cancelled):
    """Return the latest launcher info once its Start button is usable."""
    last = None
    while time.monotonic() < deadline:
        if exit_event.is_set() or cancelled():
            return None
        try:
            info = client.call("launcher_info") or {}
        except Exception as exc:
            last = {"ok": False, "launcher_found": False, "reason": str(exc)}
            info = last
        else:
            last = info
        if info.get("ambiguous"):
            # Ambiguity is not a transient "not ready" state: stop immediately
            # rather than waiting the full startup timeout or choosing a window.
            return info
        if info.get("launcher_found") and info.get("startable"):
            return info
        time.sleep(0.5)
    return last


def start_game_via_launcher(controller, client, device):
    """Start the game through the official launcher's guarded Start button.

    The launcher supplies the per-launch token and manages the client process.
    This only runs after the agent confirms the exact Chinese launcher window,
    its Start control and foreground/pointer/key state. The user's launcher is
    reused when already open instead of spawning duplicates.
    """
    from ok import og
    from ok.core.events import communicate
    from ok.util.logger import Logger
    logger = Logger.get_logger(__name__)
    exit_event = getattr(controller, "exit_event", None) or threading.Event()
    if exit_event.is_set() or controller._cancelled():
        return False
    timeout = _finite_float(getattr(controller, "start_timeout", CHILD_START_TIMEOUT),
                            CHILD_START_TIMEOUT)
    deadline = time.monotonic() + max(timeout, CHILD_START_TIMEOUT)
    game_path = og.device_manager.get_exe_path(device)
    launcher = find_launcher(game_path)
    if not launcher:
        _emit_start_error(controller, f"未找到白银之城官方启动器，请先打开启动器（或设置 {LAUNCHER_ENV}）")
        return False
    try:
        info = client.call("launcher_info") or {}
    except Exception as exc:
        logger.error(f"child session launcher_info failed: {exc}")
        _emit_start_error(controller, f"无法读取白银之城启动器：{exc}")
        return False
    if info.get("ambiguous"):
        _emit_start_error(controller, f"检测到多个白银之城启动器窗口，请先只保留一个：{info.get('reason') or '启动器目标不唯一'}")
        return False
    if not info.get("launcher_found"):
        logger.info(f"starting official launcher in child session: {launcher}")
        try:
            client.call("launch", path=launcher, args="", cwd=os.path.dirname(launcher))
        except Exception as exc:
            logger.error(f"child session launcher launch failed: {exc}")
            _emit_start_error(controller, f"启动白银之城启动器失败：{exc}")
            return False
        info = _wait_for_launcher(client, deadline, exit_event, controller._cancelled)
        if info and info.get("ambiguous"):
            _emit_start_error(controller, f"检测到多个白银之城启动器窗口，请先只保留一个：{info.get('reason') or '启动器目标不唯一'}")
            return False
        if not info or not info.get("launcher_found") or not info.get("startable"):
            status = (info or {}).get("status") or (info or {}).get("reason") or "启动器未就绪"
            _emit_start_error(controller, f"白银之城启动器未就绪：{status}")
            return False
    if info.get("launcher_found") and not info.get("startable"):
        status = info.get("status") or ""
        if "运行中" not in status and "running" not in status.casefold():
            info = _wait_for_launcher(client, deadline, exit_event, controller._cancelled)
            if info and info.get("ambiguous"):
                _emit_start_error(controller, f"检测到多个白银之城启动器窗口，请先只保留一个：{info.get('reason') or '启动器目标不唯一'}")
                return False
            if not info or not info.get("startable"):
                status = (info or {}).get("status") or (info or {}).get("reason") or "启动按钮不可用"
                _emit_start_error(controller, f"白银之城启动器尚未就绪：{status}")
                return False
    if info.get("ambiguous"):
        _emit_start_error(controller, f"检测到多个白银之城启动器窗口，请先只保留一个：{info.get('reason') or '启动器目标不唯一'}")
        return False
    if info and info.get("startable"):
        try:
            started = client.call("launcher_start") or {}
        except Exception as exc:
            logger.error(f"child session launcher_start failed: {exc}")
            _emit_start_error(controller, f"启动游戏失败：{exc}")
            return False
        if started.get("ambiguous"):
            reason = started.get("reason") or "启动器目标不唯一"
            logger.warning(f"child session launcher_start ambiguous: {reason}")
            _emit_start_error(controller, f"检测到多个白银之城启动器窗口，请先只保留一个：{reason}")
            return False
        if not started.get("invoked"):
            reason = started.get("reason") or "启动器未接受启动操作"
            logger.warning(f"child session launcher_start not invoked: {reason}")
            _emit_start_error(controller, f"启动游戏失败：{reason}")
            return False
        logger.info(f"child session launcher_start invoked point={started.get('point')}")
    remaining = max(1, int(deadline - time.monotonic()))
    if not getattr(controller, "_ok_silent_start", False):
        communicate.starting_emulator.emit(False, None, remaining)
    if not controller._wait_until_started_window_stable():
        return False
    return True


class _AutoLaunchController:
    """StartController-shaped facade for auto-starting the game after connect."""

    def __init__(self, tab, session_id, client):
        self.tab = tab
        self.session_id = session_id
        self.client = client
        self.start_timeout = CHILD_START_TIMEOUT
        self.exit_event = threading.Event()
        self._ok_silent_start = True

    def tr(self, message):
        return message

    def _cancelled(self):
        if getattr(self.tab, "_disposed", False):
            return True
        if not getattr(getattr(self.tab, "view", None), "is_connected", False):
            return True
        from ok.child_session import win_api
        return win_api.child_session_id() != self.session_id

    def _wait_until_started_window_stable(self):
        stable = None
        since = None
        deadline = time.monotonic() + self.start_timeout
        while time.monotonic() < deadline:
            if self._cancelled():
                return False
            try:
                info = self.client.call("window_info") or {}
            except Exception:
                info = {}
            width, height = int(info.get("width") or 0), int(info.get("height") or 0)
            if info.get("exists") and width >= 100 and height >= 100:
                now = time.monotonic()
                size = (width, height)
                if size != stable or since is None:
                    stable, since = size, now
                elif now - since >= 5.0:
                    return True
            else:
                stable, since = None, None
            time.sleep(0.25)
        return False


def _run_auto_launch_game(tab, session_id, client, device, game_path):
    from ok.util.logger import Logger
    logger = Logger.get_logger(__name__)
    try:
        controller = _AutoLaunchController(tab, session_id, client)
        ok = start_game_via_launcher(controller, client, device)
        logger.info(f"child session auto game start session={session_id} ok={ok} path={game_path}")
    except Exception as exc:
        logger.warning(f"child session auto game start session={session_id} failed: {exc}")
    finally:
        if getattr(tab, "_ok_autostart_thread", None) is threading.current_thread():
            tab._ok_autostart_running = False


def maybe_auto_start_child_game(tab, status):
    """Start the game once per ready child session after the user starts the child session or task.

    Merely opening ok-sp with --child-session must not sign in a child session.
    A user who explicitly connects the Child Session page (or explicitly starts
    a foreground task, which asks the Child Session page to connect) expects the
    game to run there too. Once the agent is ready and no game window exists,
    start the official launcher through the same guarded foreground-button flow.
    Never launches while an explicit StartController launch is in progress, nor
    twice for one session. Set auto_start_game=false to require the top bar
    Start button as well.
    """
    from ok import og
    from ok.util.logger import Logger
    logger = Logger.get_logger(__name__)
    if not isinstance(status, dict):
        return False
    if getattr(tab, "_disposed", False) or getattr(tab, "_starting", False):
        return False
    if getattr(tab, "_status", None) is not status:
        return False
    if not getattr(getattr(tab, "view", None), "is_connected", False):
        return False
    if not getattr(tab, "_agent_ready", False):
        return False
    settings = getattr(tab, "settings", None)
    auto_game = settings.get("auto_start_game", True) if settings is not None and hasattr(settings, "get") else True
    if auto_game is False:
        return False
    task_consent = bool(getattr(tab, "_ok_explicit_task_start", False))
    user_generation = getattr(tab, "_ok_consent_generation", None)
    manual_consent = bool(getattr(tab, "_ok_user_connect", False)
                          and user_generation == getattr(tab, "_launch_generation", None))
    if not manual_consent and not task_consent:
        return False
    tab._ok_explicit_task_start = False
    session_id = status.get("session")
    info = status.get("agent")
    if session_id is None or not isinstance(info, dict) or info.get("exists"):
        return False
    if getattr(tab, "_ok_autostart_session", None) == session_id:
        return False
    if getattr(tab, "_ok_autostart_running", False):
        return False
    controller = getattr(getattr(og, "app", None), "start_controller", None)
    if controller is not None and getattr(controller, "starting", False):
        return False
    device_manager = getattr(tab, "device_manager", None) or getattr(og, "device_manager", None)
    if device_manager is None:
        return False
    try:
        device = device_manager.get_preferred_device()
        game_path = device_manager.get_exe_path(device) if device is not None else None
    except Exception as exc:
        logger.warning(f"child session auto game start path lookup failed: {exc}")
        return False
    if not game_path:
        logger.warning(f"child session {session_id} ready but game exe path is not configured")
        return False
    client = device_manager.child_session_client()
    tab._ok_autostart_session = session_id
    tab._ok_autostart_running = True
    thread = threading.Thread(
        target=lambda: _run_auto_launch_game(tab, session_id, client, device, game_path),
        name=f"ChildSessionAutoGame-{session_id}",
        daemon=True,
    )
    tab._ok_autostart_thread = thread
    thread.start()
    return True


TITLE_OCR_THRESHOLD = 0.8
TITLE_ENTRY_CENTER = (960, 660)
TITLE_LOAD_TIMEOUT = 120.0
TITLE_PENDING_TIMEOUT_MESSAGE = '此前已发送过进入游戏的点击，但等待后仍未确认进入大世界或主菜单；本次没有重复点击，也不会开始任务。请确认游戏已经进入后再运行任务。'
TITLE_PENDING_UNKNOWN_PID_MESSAGE = '此前已发送过进入游戏的点击，但无法确认当前游戏进程；本次没有重复点击，也不会开始任务。请稍后重新运行任务。'
TITLE_BUTTON_TEXT = ('公告', '设置', '登出', '退出', '修复', '注销')
TITLE_ENTRY_TASKS = ('src.tasks.DailyUnifiedTask', 'src.tasks.ActivityTask',
                     'src.tasks.CombatTask', 'src.tasks.TrainingTask',
                     'src.tasks.HotelTask', 'src.tasks.AutoEstateTask')


def _task_needs_title_entry(task):
    """Only foreground game tasks; read-only preview/diagnostic tasks never click."""
    cls = type(task)
    if cls.__name__ == 'AutoEstateTask':
        return False
    return getattr(cls, '__module__', '') in TITLE_ENTRY_TASKS


def _title_entry_snapshot(frame, task):
    """Recognize the game's click-to-enter title/announcement screen from pixels only."""
    if frame is None or getattr(frame, 'shape', (0, 0))[:2] != (1080, 1920):
        return False
    import numpy as np
    if getattr(frame, 'ndim', 0) != 3 or frame.shape[2] < 3:
        return False
    pixels = frame[..., :3]
    # A black/loading/cutscene frame has no title UI; never click it.
    if float(np.std(pixels)) < 8.0 or float(np.mean(pixels)) < 8.0:
        return False
    from src.daily_flow.template_match import Feature, unique_hit
    features = getattr(getattr(task, 'executor', None), 'feature_set', None)
    if features is not None:
        # Any already-known gameplay page (HUD/menu/dialog) wins; never click there.
        for key, box in (('hud_h', (310, 25, 365, 88)), ('hud_esc', (1780, 77, 1895, 135)),
                         ('menu_anchor', (250, 255, 475, 355)),
                         ('menu_label', (490, 568, 632, 644)),
                         ('hud_tab', (1780, 1008, 1895, 1069)),
                         ('obtained', (874, 182, 1046, 284)),
                         ('close_text', (814, 932, 1106, 1030))):
            spec = Feature('sp_auto_' + key, tuple(value / size for value, size in
                                                     zip(box, (1920, 1080, 1920, 1080))))
            try:
                if unique_hit(pixels, features, spec, 0.82):
                    return False
            except Exception:
                # A broken/ambiguous gameplay guard must not fall through to a click.
                return False
    from ok.task.exceptions import FinishedException, TaskDisabledException
    try:
        boxes = task.ocr(frame=pixels, threshold=TITLE_OCR_THRESHOLD, log=False, screenshot=False)
    except (FinishedException, TaskDisabledException):
        raise
    except Exception:
        return False
    texts = []
    for item in boxes or ():
        name = getattr(item, 'name', None)
        if isinstance(name, str) and name.strip():
            texts.append(name.strip())
    if not texts:
        return False
    diagnostics = sum(1 for text in texts if any(token in text for token in ('批准文号', '出版物号', '著作权人', '适龄提示')))
    title = sum(1 for text in texts if '白银之城' in text)
    right_edge = 0
    for item in boxes or ():
        name = getattr(item, 'name', '').strip() if isinstance(getattr(item, 'name', None), str) else ''
        left = int(getattr(item, 'x', 0) or 0)
        width = int(getattr(item, 'width', 0) or 0)
        if any(name.startswith(label) for label in TITLE_BUTTON_TEXT):
            if left >= 1700 or left + width >= 1750:
                right_edge += 1
    # Real title OCR: 5 right-edge menu labels plus 2 legal lines and the title.
    # Requiring the right-edge menu makes a loading/splash logo insufficient.
    return right_edge >= 2 and diagnostics >= 1 and (title >= 1 or right_edge >= 3)


def _task_start_page(frame, task):
    """Return the page the project tasks accept as a starting point, else None."""
    features = getattr(getattr(task, 'executor', None), 'feature_set', None)
    if features is None:
        return None
    from ok.task.exceptions import FinishedException, TaskDisabledException
    try:
        from src.daily_flow.modules.pc_ui import read_pc
        view = read_pc(frame, task, features, 'roam')
    except (FinishedException, TaskDisabledException):
        raise
    except Exception:
        return None
    from src.daily_flow.modules.reward_ui import HOME, MENU
    return view.page if view.page in (HOME, MENU) else None


def _wait_after_title_click(adapter, task, timeout=TITLE_LOAD_TIMEOUT, error_message=None):
    """Wait until the title has left and two consecutive frames agree on a task start page."""
    deadline = time.monotonic() + timeout
    previous = last_frame = None
    expected_pid = getattr(adapter, '_ok_title_clicked_pid', None)
    expected_hwnd = getattr(adapter, '_ok_title_clicked_hwnd', None)
    while time.monotonic() < deadline:
        if _f10_pressed():
            raise RuntimeError('按下 F10，停止等待进入游戏。')
        if getattr(adapter, '_disposed', False):
            raise RuntimeError('子会话连接已关闭，停止等待进入游戏。')
        from ok.task.exceptions import FinishedException, TaskDisabledException
        try:
            frame = task.next_frame()
            if frame is None or frame is last_frame:
                previous = None
                time.sleep(.4)
                continue
            last_frame = frame
            if _title_entry_snapshot(frame, task):
                previous = None
                time.sleep(.4)
                continue
            page = _task_start_page(frame, task)
        except (FinishedException, TaskDisabledException):
            raise
        except Exception:
            page = None
        if page in ('home', 'menu') and page == previous:
            if expected_pid:
                probe = adapter.client.call('ok_probe')
                if (not isinstance(probe, dict) or probe.get('game_pid') != expected_pid
                        or (expected_hwnd and probe.get('hwnd') != expected_hwnd)):
                    raise RuntimeError('等待期间子会话游戏窗口已变化，任务未启动。')
                if probe.get('safety_stop') or F10_VK in (probe.get('down') or ()) or _f10_pressed():
                    raise RuntimeError('子会话已安全停止，任务未启动。')
            return page
        previous = page
        time.sleep(.4)
    raise RuntimeError(error_message or '已从子会话标题画面点击进入，但未在限定时间内确认大世界或主菜单；任务已停止，避免在加载画面盲点。')


def ensure_title_entered(adapter, task=None, *, wait=True):
    """Enter the game once from its title screen, then wait for a task start page.

    No input is sent unless OCR positively identifies the title/announcement
    screen. The click is the normal guarded ChildInput click: window identity,
    foreground, uncovered cursor landing point, F10 and manual input are all
    checked before and after moving the pointer. Non-title frames return False
    without sending any input so the task can continue its usual reader.
    """
    if task is None or not _task_needs_title_entry(task):
        return False
    from ok.util.logger import Logger
    logger = Logger.get_logger(__name__)
    driver = None
    clicked_pid = getattr(adapter, '_ok_title_clicked_pid', None)
    entered_pid = getattr(adapter, '_ok_title_entered_pid', None)
    if clicked_pid:
        # A click was already sent by an earlier task on this adapter. Check
        # the current game PID before touching frames or sending any input.
        probe = None
        try:
            probe = adapter.client.call('ok_probe')
        except Exception:
            pass
        pid = int((probe or {}).get('game_pid') or 0) if isinstance(probe, dict) else 0
        if pid > 0 and entered_pid == pid:
            # Entry for this game process is already confirmed: run the task.
            return False
        if pid > 0 and clicked_pid == pid:
            # Same process as the already-clicked title: never click again and
            # never let the task start against loading/title frames. Wait for a
            # confirmed start page; if that times out, raise a clear error so
            # the task does not run.
            logger.info(f'child session title entry already clicked pid={pid}; waiting for confirmed start page')
            adapter._ok_title_entered_pid = None
            page = _wait_after_title_click(adapter, task,
                                           error_message=TITLE_PENDING_TIMEOUT_MESSAGE)
            adapter._ok_title_entered_pid = pid
            logger.info(f'child session title entry confirmed after earlier click page={page}')
            return True
        if pid <= 0:
            # Unconfirmed prior click and the game process cannot be verified.
            # Do not guess, click again, or start a task in an unknown state.
            adapter._ok_title_entered_pid = None
            raise RuntimeError(TITLE_PENDING_UNKNOWN_PID_MESSAGE)
        # A different game process is running (the game was restarted). Treat
        # it like a fresh launch: only a positively recognized title screen gets
        # the one allowed guarded click below.
    frame = task.next_frame()
    if not _title_entry_snapshot(frame, task):
        return False
    executor = getattr(task, 'executor', None)
    if executor is not None and getattr(executor, 'blocked_by_pause', lambda: False)():
        return False
    try:
        probe = adapter.client.call('ok_probe')
    except Exception:
        probe = None
    pid = int((probe or {}).get('game_pid') or 0) if isinstance(probe, dict) else 0
    if pid > 0 and entered_pid == pid:
        return False
    if pid > 0 and clicked_pid == pid:
        # Defensive: state changed while reading the frame. Re-enter the pending
        # wait path without sending another click.
        adapter._ok_title_entered_pid = None
        page = _wait_after_title_click(adapter, task, error_message=TITLE_PENDING_TIMEOUT_MESSAGE)
        adapter._ok_title_entered_pid = pid
        return True
    try:
        driver = adapter._new(False)
        driver.click_client('title_entry', TITLE_ENTRY_CENTER, lambda: True)
        pid = driver.identity.pid
        # click_client has dispatched the click. Mark the process immediately so
        # a later task on the same PID cannot click the title again after a
        # transition timeout. Confirmation is tracked separately below.
        if pid > 0:
            adapter._ok_title_clicked_pid = pid
            adapter._ok_title_clicked_hwnd = driver.target
        logger.info('child session title screen entered with guarded center click')
    except Exception as exc:
        if driver is not None:
            try:
                driver.release_all(suppress=True)
            except Exception:
                pass
        raise RuntimeError(f'子会话标题画面点击失败：{exc}') from exc
    finally:
        if driver is not None:
            try:
                driver.on_destroy()
            except Exception:
                pass
            monitors = getattr(driver.hwnd_window, 'visible_monitors', ())
            if driver in monitors:
                monitors.remove(driver)
            with adapter._lock:
                if driver in adapter._drivers:
                    adapter._drivers.remove(driver)
    adapter._ok_title_entered_pid = None
    if wait:
        page = _wait_after_title_click(adapter, task)
        logger.info(f'child session entered task start page={page}')
        if pid > 0:
            adapter._ok_title_entered_pid = pid
    return True


def maybe_enter_title_for_executor(executor):
    """Runs before a one-time task requests its first frame, on the executor thread."""
    task = getattr(executor, 'current_task', None)
    interaction = getattr(executor, 'interaction', None)
    if task is None or not isinstance(interaction, ChildSessionAdapter):
        return False
    return ensure_title_entered(interaction, task)


def _wrap_prepare_task_for_run(original):
    def _prepare_task_for_run(self, is_trigger_task):
        result = original(self, is_trigger_task)
        if not is_trigger_task:
            maybe_enter_title_for_executor(self)
        return result
    _prepare_task_for_run.__wrapped__ = original
    return _prepare_task_for_run


def _wrap_start_child_session(original):
    """Wrap upstream child-session start with the launcher-aware path."""
    def start_child_session(self, device, initial_refresh_done=False):
        from ok import og
        previous_timeout = getattr(self, "start_timeout", None)
        if isinstance(previous_timeout, (int, float)) and previous_timeout < CHILD_START_TIMEOUT:
            self.start_timeout = CHILD_START_TIMEOUT
        try:
            client = og.device_manager.child_session_client()
            if client.try_call("ping") is not None:
                og.device_manager.do_refresh(True)
                window = og.device_manager.hwnd_window
                if window is None or not window.exists:
                    if not start_game_via_launcher(self, client, device):
                        return False
            return original(self, device, initial_refresh_done)
        finally:
            if previous_timeout is not None:
                self.start_timeout = previous_timeout
    start_child_session.__wrapped__ = original
    return start_child_session


def agent_script():
    return os.path.realpath(os.path.join(os.path.dirname(os.path.abspath(__file__)), "child_session_agent.py"))


def install():
    """Install project child-session hooks in-process (no upstream files are changed)."""
    global _INSTALLED
    if _INSTALLED:
        return
    from ok.child_session import host
    from ok.device import DeviceManager as device_manager_module
    from ok.device.capture_methods import child_session as capture_module

    host.agent_script = agent_script
    from ok.child_session.host import project_dir as child_project_dir
    from src.child_session_paths import configure as configure_child_state
    configure_child_state(child_project_dir())

    original_info = capture_module.ChildSessionWindow.info

    def info(self, refresh=False):
        result = original_info(self, refresh)
        if not hasattr(self, "visible_monitors"):
            self.visible_monitors = []
        return result

    capture_module.ChildSessionWindow.info = info
    original_window_init = capture_module.ChildSessionWindow.__init__

    def window_init(self, *args, **kwargs):
        self.visible_monitors = []
        original_window_init(self, *args, **kwargs)

    capture_module.ChildSessionWindow.__init__ = window_init

    def get_frame_for_probe(self, timeout):
        """Read one fresh frame for a held-key release check; errors/timeouts return None."""
        try:
            # The RPC uses the agent socket timeout (15s). Returning the newest frame
            # is safer than a short host-side deadline that would always expire first.
            frame = self.client.frame()
        except Exception:
            return None
        if frame is None or getattr(frame, "shape", (0, 0))[0] <= 10 or getattr(frame, "shape", (0, 0))[1] <= 10:
            return None
        return frame[:, :, :3] if getattr(frame, "ndim", 0) == 3 and frame.shape[2] == 4 else frame

    capture_module.ChildSessionCaptureMethod.get_frame_for_probe = get_frame_for_probe
    # get_frame() canonicalizes dimensions on the base class; keep probe frames consistent.
    original_get = capture_module.ChildSessionCaptureMethod.get_frame
    def get_frame(self, busy_wait=0):
        frame = original_get(self, busy_wait)
        if frame is not None:
            self._size = (frame.shape[1], frame.shape[0])
        return frame

    capture_module.ChildSessionCaptureMethod.get_frame = get_frame

    from ok.core.start_controller import StartController
    StartController._start_child_session = _wrap_start_child_session(
        StartController._start_child_session)

    try:
        from ok.ui.qt.child_session.child_session_tab import ChildSessionTab
    except Exception:
        ChildSessionTab = None
    if ChildSessionTab is not None:
        original_apply_status = ChildSessionTab._apply_status
        original_start_session = ChildSessionTab.start_session
        original_toggle_session = ChildSessionTab.toggle_session
        original_maybe_auto_start = getattr(ChildSessionTab, "_maybe_auto_start", None)
        original_on_start_requested = ChildSessionTab._on_start_requested
        original_start_requested = getattr(original_start_session, "__wrapped__", None)

        def start_session_manual(self, *args, **kwargs):
            # Explicit Start/retry-password click (or an explicit task-start signal
            # which asks this page to connect) is user intent; the game may then
            # start once the agent is ready. Record the new launch generation after
            # upstream increments it, so stale consent cannot outlive a disconnect.
            self._ok_user_connect = True
            try:
                result = original_start_session(self, *args, **kwargs)
            except BaseException:
                self._ok_user_connect = False
                self._ok_consent_generation = None
                raise
            self._ok_consent_generation = getattr(self, "_launch_generation", None)
            return result

        def maybe_auto_start_disabled(self, *args, **kwargs):
            # Opening ok-sp with --child-session must not sign in a Windows child
            # session. Upstream called this from refresh/timer/parent-change; the
            # explicit Start button and task-start signal call start_session directly.
            self._auto_start_checked = True
            return None

        def on_start_requested_wrapper(self, *args, **kwargs):
            # Starting a foreground task is explicit user intent; note it before
            # the page connects. This signal is not emitted by startup or refresh.
            self._ok_explicit_task_start = True
            try:
                return original_on_start_requested(self, *args, **kwargs)
            except BaseException:
                self._ok_explicit_task_start = False
                raise

        def apply_status_and_auto_start(self, status):
            result = original_apply_status(self, status)
            try:
                maybe_auto_start_child_game(self, status)
            except Exception as exc:
                from ok.util.logger import Logger
                Logger.get_logger(__name__).warning(
                    f"child session auto game start hook failed: {exc}")
            return result

        def toggle_session_manual(self, *args, **kwargs):
            # Stop through upstream as before; clear consent because the session
            # generation changes. Starting delegates back to start_session_manual
            # through self.start_session(), which records fresh consent.
            if getattr(self, "view", None) is not None and (getattr(self.view, "is_connected", False) or getattr(self, "_starting", False)):
                self._ok_user_connect = False
                self._ok_explicit_task_start = False
                self._ok_consent_generation = None
            return original_toggle_session(self, *args, **kwargs)

        def on_disconnected_reset(self, *args, **kwargs):
            # A failed manual login must be retried only if the user asks; do not
            # auto-enter a new Windows session unprompted.
            self._ok_user_connect = False
            self._ok_explicit_task_start = False
            self._ok_consent_generation = None
            return original_on_disconnected(self, *args, **kwargs)

        original_on_disconnected = ChildSessionTab._on_disconnected
        ChildSessionTab.start_session = start_session_manual
        ChildSessionTab.toggle_session = toggle_session_manual
        if original_maybe_auto_start is not None:
            ChildSessionTab._maybe_auto_start = maybe_auto_start_disabled
        ChildSessionTab._on_start_requested = on_start_requested_wrapper
        ChildSessionTab._apply_status = apply_status_and_auto_start
        ChildSessionTab._on_disconnected = on_disconnected_reset

    from ok.task.TaskExecutor import TaskExecutor
    TaskExecutor._prepare_task_for_run = _wrap_prepare_task_for_run(
        TaskExecutor._prepare_task_for_run)
    device_manager_module.ChildSessionInteraction = ChildSessionAdapter
    _INSTALLED = True


def prepare_device_manager(device_manager):
    """Force this opt-in app run onto ChildSession capture + project adapter."""
    install()
    dm = device_manager
    dm.win_interaction_class = ChildSessionAdapter
    # Keep these temporary so opening the app normally later does not inherit the mode.
    dm._temp_capture = "ChildSession"
    dm._temp_interaction = "ChildSession"
    if getattr(dm, "interaction", None) is not None and not isinstance(dm.interaction, ChildSessionAdapter):
        dm.interaction = ChildSessionAdapter(dm.capture_method or dm.hwnd_window, dm.hwnd_window)
    configured = dm.child_session_config or {}
    game_path = configured.get("game_path") or os.getenv("OK_SP_CHILD_GAME_PATH", "").strip()
    if game_path:
        if not os.path.isfile(game_path) or os.path.basename(game_path).casefold() != GAME_EXE.casefold():
            raise RuntimeError("OK_SP_CHILD_GAME_PATH 必须是存在的 " + GAME_EXE + " 完整路径")
        original = dm.get_exe_path
        def with_fallback(device):
            return original(device) or game_path
        dm.get_exe_path = with_fallback
