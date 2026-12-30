# -*- coding: utf-8 -*-
"""安全护栏模块：前台校验、F7/F10 急停、人工接管、互斥锁与异常全量释键。"""
from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Callable, Dict, List, Optional, Set, Tuple


class SafetyViolation(RuntimeError):
    """安全约束被触发（失焦、F10、人工接管、互斥冲突等）。"""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


class SafetyState(str, Enum):
    IDLE = "idle"
    RECORDING = "recording"
    RECORDING_PAUSED = "recording_paused"
    REPLAYING = "replaying"
    REPLAY_PAUSED = "replay_paused"
    EMERGENCY_STOPPED = "emergency_stopped"


@dataclass
class KeyReleaseSink:
    """抽象按键输出端口；开发测试阶段仅使用模拟 sink，不发送真实 Windows 输入。"""
    on_press: Optional[Callable[[str], None]] = None
    on_release: Optional[Callable[[str], None]] = None
    held_keys: Set[str] = field(default_factory=set)
    release_log: List[str] = field(default_factory=list)
    press_log: List[str] = field(default_factory=list)

    def press(self, key: str) -> None:
        k = key.lower()
        if k in self.held_keys:
            return
        self.held_keys.add(k)
        self.press_log.append(k)
        if self.on_press:
            self.on_press(k)

    def release(self, key: str) -> None:
        k = key.lower()
        if k not in self.held_keys:
            return
        self.held_keys.discard(k)
        self.release_log.append(k)
        if self.on_release:
            self.on_release(k)

    def release_all(self) -> List[str]:
        """即使某一个按键释放抛错，也继续释放其余所有按键。"""
        released: List[str] = []
        errors: List[Tuple[str, Exception]] = []
        for k in sorted(list(self.held_keys)):
            try:
                self.held_keys.discard(k)
                self.release_log.append(k)
                if self.on_release:
                    self.on_release(k)
                released.append(k)
            except Exception as exc:  # pragma: no cover - defensive
                errors.append((k, exc))
        if errors:
            # 仍然保留释放结果信息，向上层抛出最后一个错误
            k, exc = errors[-1]
            raise SafetyViolation("KEY_RELEASE_ERROR", f"释放按键 {k} 失败: {exc}") from exc
        return released


class SafetyGuard:
    """管理录制/回放互斥、前台检测、F10 急停、人工接管检测及异常释键。"""

    def __init__(
        self,
        *,
        is_foreground: Optional[Callable[[], bool]] = None,
        is_f10_pressed: Optional[Callable[[], bool]] = None,
        is_f7_pressed: Optional[Callable[[], bool]] = None,
        manual_takeover_detected: Optional[Callable[[], bool]] = None,
        key_sink: Optional[KeyReleaseSink] = None,
    ) -> None:
        self._is_foreground = is_foreground or (lambda: True)
        self._is_f10_pressed = is_f10_pressed or (lambda: False)
        self._is_f7_pressed = is_f7_pressed or (lambda: False)
        self._manual_takeover_detected = manual_takeover_detected or (lambda: False)
        self.key_sink = key_sink or KeyReleaseSink()
        self.state: SafetyState = SafetyState.IDLE
        self.last_reason: str = ""
        self.events: List[Dict[str, object]] = []

    def _log(self, code: str, message: str, time_ms: float = 0.0) -> None:
        self.last_reason = message
        self.events.append({"time_ms": round(float(time_ms), 2), "code": code, "message": message})

    def is_foreground(self) -> bool:
        try:
            return bool(self._is_foreground())
        except Exception:
            return False

    def is_f10_pressed(self) -> bool:
        try:
            return bool(self._is_f10_pressed())
        except Exception:
            return False

    def is_f7_pressed(self) -> bool:
        try:
            return bool(self._is_f7_pressed())
        except Exception:
            return False

    def manual_takeover(self) -> bool:
        try:
            return bool(self._manual_takeover_detected())
        except Exception:
            return False

    def acquire_recording(self, time_ms: float = 0.0) -> None:
        if self.state in (SafetyState.REPLAYING, SafetyState.REPLAY_PAUSED):
            raise SafetyViolation("MUTEX_CONFLICT", "回放运行中，禁止同时开启录制")
        if self.state in (SafetyState.RECORDING, SafetyState.RECORDING_PAUSED):
            raise SafetyViolation("ALREADY_RECORDING", "已在录制中")
        if not self.is_foreground():
            raise SafetyViolation("NOT_FOREGROUND", "游戏窗口不在前台，拒绝开始录制")
        if self.is_f10_pressed():
            raise SafetyViolation("F10_PRESSED", "检测到 F10 急停，拒绝开始录制")
        self.state = SafetyState.RECORDING
        self._log("RECORD_START", "开始录制", time_ms)

    def acquire_replay(self, time_ms: float = 0.0) -> None:
        if self.state in (SafetyState.RECORDING, SafetyState.RECORDING_PAUSED):
            raise SafetyViolation("MUTEX_CONFLICT", "录制运行中，禁止同时开启回放")
        if self.state in (SafetyState.REPLAYING, SafetyState.REPLAY_PAUSED):
            raise SafetyViolation("ALREADY_REPLAYING", "已在回放中")
        if not self.is_foreground():
            raise SafetyViolation("NOT_FOREGROUND", "游戏窗口不在前台，拒绝开始回放")
        if self.is_f10_pressed():
            raise SafetyViolation("F10_PRESSED", "检测到 F10 急停，拒绝开始回放")
        self.state = SafetyState.REPLAYING
        self._log("REPLAY_START", "开始回放", time_ms)

    def release_all_keys(self) -> List[str]:
        return self.key_sink.release_all()

    def check_recording_tick(self, time_ms: float = 0.0) -> SafetyState:
        """检查录制帧安全性：F10 急停，失焦立刻暂停录制并释放可能存在的按键。"""
        if self.is_f10_pressed():
            self.release_all_keys()
            self.state = SafetyState.EMERGENCY_STOPPED
            self._log("F10_STOP", "按下 F10，已停止录制并释放全部按键", time_ms)
            raise SafetyViolation("F10_STOP", self.last_reason)
        if not self.is_foreground():
            self.release_all_keys()
            if self.state == SafetyState.RECORDING:
                self.state = SafetyState.RECORDING_PAUSED
                self._log("FOCUS_LOST_PAUSE", "游戏切出前台，已暂停录制并释放全部按键", time_ms)
        elif self.state == SafetyState.RECORDING_PAUSED:
            self.state = SafetyState.RECORDING
            self._log("FOCUS_RESTORED", "游戏回到前台，恢复录制", time_ms)
        return self.state

    def check_replay_tick(self, time_ms: float = 0.0) -> None:
        """检查回放帧安全性：F10、失焦、人工接管均立即释放全部按键并中断输入。"""
        if self.is_f10_pressed():
            self.release_all_keys()
            self.state = SafetyState.EMERGENCY_STOPPED
            self._log("F10_STOP", "按下 F10，已紧急停止回放并释放全部按键", time_ms)
            raise SafetyViolation("F10_STOP", self.last_reason)
        if not self.is_foreground():
            self.release_all_keys()
            self.state = SafetyState.REPLAY_PAUSED
            self._log("FOCUS_LOST_STOP", "游戏失去前台，已立即停止回放输入并释放全部按键", time_ms)
            raise SafetyViolation("FOCUS_LOST_STOP", self.last_reason)
        if self.manual_takeover():
            self.release_all_keys()
            self.state = SafetyState.REPLAY_PAUSED
            self._log("MANUAL_TAKEOVER", "检测到用户手动操作，已让出控制权并释放全部按键", time_ms)
            raise SafetyViolation("MANUAL_TAKEOVER", self.last_reason)

    def reset_to_idle(self, time_ms: float = 0.0) -> List[str]:
        released = self.release_all_keys()
        self.state = SafetyState.IDLE
        self._log("RESET_IDLE", "已复位为空闲状态", time_ms)
        return released
