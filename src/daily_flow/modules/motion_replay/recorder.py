# -*- coding: utf-8 -*-
"""白名单操作录制器与可选 Windows 正常输入轮询器。

安全边界：
- 仅记录白名单内的游戏移动/采集逻辑动作，禁止聊天文本、密码、Ctrl/Alt/Win 组合及其他软件输入。
- 游戏窗口切出前台时立即暂停记录并释放按键状态，记录 anomaly。
- 不注入游戏、不读取游戏进程内存、不修改游戏文件。
"""
from __future__ import annotations

import math
import time
from typing import Any, Callable, Dict, List, Optional, Tuple

from .keymap import (
    BLOCKED_MODIFIER_KEYS,
    SPECIAL_ACTION_NAMES,
    WHITELIST_ACTIONS,
    KeyMapProfile,
    default_profile,
)
from .safety import SafetyGuard, SafetyState, SafetyViolation
from .schema import build_empty_v2_route, validate_route_v2


class ActionRecorder:
    """将实时人物位姿与白名单操作事件合成为兼容 V2 路线数据。"""

    def __init__(
        self,
        *,
        profile: Optional[KeyMapProfile] = None,
        safety: Optional[SafetyGuard] = None,
        clock_ms: Optional[Callable[[], float]] = None,
        traj_min_step_m: float = 0.25,
        traj_max_interval_ms: float = 200.0,
    ) -> None:
        self.profile = profile or default_profile()
        self.safety = safety or SafetyGuard()
        self._clock_ms = clock_ms or (lambda: time.monotonic() * 1000.0)
        self.traj_min_step_m = float(traj_min_step_m)
        self.traj_max_interval_ms = float(traj_max_interval_ms)

        self._active = False
        self._route: Optional[dict] = None
        self._start_ms: float = 0.0
        self._last_pose: Optional[Dict[str, Any]] = None
        self._last_traj_ms: float = -1e9
        self._last_event_ms: float = 0.0
        self._pressed_at: Dict[str, Tuple[float, Dict[str, Any]]] = {}  # action -> (time_ms, event_ref)
        self._combo_counter: int = 0
        self._active_special: Optional[Dict[str, Any]] = None
        self._idle_started_ms: Optional[float] = None
        self._last_valid_pose_ms: Optional[float] = None
        self._blackout_open = False

    @property
    def is_recording(self) -> bool:
        return self._active

    def start(
        self,
        *,
        route_id: Optional[int] = None,
        material: Optional[str] = None,
        target_id: Optional[str] = None,
        target_xyz: Optional[List[Optional[float]]] = None,
        destination: Optional[str] = None,
        window_resolution: Tuple[int, int] = (1920, 1080),
        dpi_scale: Optional[float] = None,
        minimap_config: Optional[dict] = None,
        origin_anchor: Optional[dict] = None,
    ) -> dict:
        now_ms = self._clock_ms()
        self.safety.acquire_recording(now_ms)
        self._route = build_empty_v2_route(
            route_id=route_id,
            material=material,
            target_id=target_id,
            target_xyz=target_xyz,
            destination=destination,
            window_resolution=window_resolution,
            dpi_scale=self.profile.dpi_scale if dpi_scale is None else dpi_scale,
            minimap_config=minimap_config,
            keybinds=self.profile.to_dict(),
        )
        if origin_anchor is not None:
            self._route["origin"] = origin_anchor
        self._start_ms = now_ms
        self._last_event_ms = 0.0
        self._last_traj_ms = -1e9
        self._last_pose = None
        self._pressed_at.clear()
        self._combo_counter = 0
        self._active_special = None
        self._idle_started_ms = None
        self._last_valid_pose_ms = None
        self._blackout_open = False
        self._active = True
        return self._route

    def _rel_ms(self, now_ms: Optional[float] = None) -> float:
        t = self._clock_ms() if now_ms is None else float(now_ms)
        return max(0.0, t - self._start_ms)

    def _add_anomaly(self, kind: str, message: str, rel_ms: float) -> None:
        if self._route is None:
            return
        self._route["anomalies"].append({
            "time_ms": round(rel_ms, 2),
            "kind": kind,
            "message": message,
        })

    def _pose_snapshot(self, pose: Optional[Dict[str, Any]]) -> Dict[str, Any]:
        if pose is None:
            return {"x": None, "y": None, "z": None, "z_source": "unavailable", "heading": None, "confidence": 0.0}
        z = pose.get("z")
        return {
            "x": round(float(pose["x"]), 4) if isinstance(pose.get("x"), (int, float)) else None,
            "y": round(float(pose["y"]), 4) if isinstance(pose.get("y"), (int, float)) else None,
            "z": round(float(z), 4) if isinstance(z, (int, float)) else None,
            "z_source": str(pose.get("z_source", "sensor" if isinstance(z, (int, float)) else "unavailable")),
            "heading": round(float(pose["heading"]), 2) if isinstance(pose.get("heading"), (int, float)) else None,
            "confidence": round(float(pose.get("confidence", 1.0)), 4) if isinstance(pose.get("confidence"), (int, float)) else None,
        }

    def update_pose(self, pose: Optional[Dict[str, Any]], *, time_ms: Optional[float] = None) -> bool:
        """更新当前人物位姿（来自小地图/全局定位），必要时写入轨迹点。"""
        if not self._active or self._route is None:
            return False
        abs_now = self._clock_ms() if time_ms is None else float(time_ms)
        rel_ms = self._rel_ms(abs_now)

        prev_state = self.safety.state
        cur_state = self.safety.check_recording_tick(rel_ms)
        if cur_state == SafetyState.RECORDING_PAUSED:
            if prev_state != SafetyState.RECORDING_PAUSED:
                self._flush_pressed_on_pause(rel_ms, "focus_lost")
                self._add_anomaly("focus_lost_pause", "切出游戏前台，已暂停记录并释放按住状态", rel_ms)
            return False
        if prev_state == SafetyState.RECORDING_PAUSED and cur_state == SafetyState.RECORDING:
            self._add_anomaly("focus_restored", "游戏回到前台，恢复记录", rel_ms)

        if pose is None or not (isinstance(pose.get("x"), (int, float)) and isinstance(pose.get("y"), (int, float))):
            if not self._blackout_open:
                self._blackout_open = True
                self._route["confidence_summary"]["blackout_count"] += 1
                self._add_anomaly("localization_blackout", "定位暂时失效（攀爬/遮挡/失焦）", rel_ms)
            return False

        if self._blackout_open:
            self._blackout_open = False
            self._add_anomaly("localization_recovered", "定位已恢复", rel_ms)

        x, y = float(pose["x"]), float(pose["y"])
        z = float(pose["z"]) if isinstance(pose.get("z"), (int, float)) else None
        z_source = str(pose.get("z_source", "sensor" if z is not None else "unavailable"))
        heading = float(pose["heading"]) if isinstance(pose.get("heading"), (int, float)) else None
        confidence = float(pose["confidence"]) if isinstance(pose.get("confidence"), (int, float)) else None

        snap = {
            "time_ms": round(rel_ms, 2),
            "x": round(x, 4),
            "y": round(y, 4),
            "z": round(z, 4) if z is not None else None,
            "z_source": z_source,
            "heading": round(heading, 2) if heading is not None else None,
            "confidence": round(confidence, 4) if confidence is not None else None,
            "source": str(pose.get("source", "minimap_tracker")),
        }

        if self._route["start_world_xyz"] is None:
            self._route["start_world_xyz"] = [snap["x"], snap["y"], snap["z"]]
            self._route["start_world_xyz_source"] = z_source if z is not None else "xy_from_minimap_z_unavailable"

        # 人物停止/等待检测（无按住动作且位姿几乎静止超过 500ms）
        if self._last_pose is not None:
            moved = math.dist((self._last_pose["x"], self._last_pose["y"]), (x, y))
            if not self._pressed_at and moved < 0.08:
                if self._idle_started_ms is None:
                    self._idle_started_ms = rel_ms
            else:
                if self._idle_started_ms is not None and rel_ms - self._idle_started_ms >= 500.0:
                    self._record_wait_event(self._idle_started_ms, rel_ms, snap)
                self._idle_started_ms = None

        self._last_pose = snap
        self._last_valid_pose_ms = rel_ms

        # 若有进行中的特殊动作，持续检查是否已结束（无按住特殊键且距开始 > 350ms）
        self._maybe_finalize_special(rel_ms)

        traj = self._route["trajectory"]
        should_append = False
        if not traj:
            should_append = True
        else:
            prev = traj[-1]
            step_d = math.dist((prev["x"], prev["y"]), (x, y))
            if step_d >= self.traj_min_step_m or (rel_ms - self._last_traj_ms) >= self.traj_max_interval_ms:
                should_append = True

        if should_append:
            traj.append(snap)
            self._last_traj_ms = rel_ms
            # 同步 V1 平面 points（间距 >= 1.35m 或首点）
            pts = self._route["points"]
            if not pts or math.dist(pts[-1], [snap["x"], snap["y"]]) >= 1.35:
                pts.append([round(x, 3), round(y, 3)])
            # 如果自带地形 anchor 则同时记入 checkpoints/checks
            if isinstance(pose.get("anchor"), dict):
                idx = max(0, len(pts) - 1)
                self._route["checkpoints"].append({
                    "index": idx,
                    "position": [round(x, 3), round(y, 3)],
                    "z": snap["z"],
                    "z_source": z_source,
                    "heading": snap["heading"],
                    "anchor": pose["anchor"],
                    "source": "minimap_checkpoint",
                })
                self._route["checks"].append({
                    "index": idx,
                    "pose": [round(x, 3), round(y, 3), snap["heading"] if snap["heading"] is not None else 0.0],
                    "anchor": pose["anchor"],
                })
            return True
        return False

    def _record_wait_event(self, start_ms: float, end_ms: float, pose_snap: Dict[str, Any]) -> None:
        if self._route is None:
            return
        dur = round(max(0.0, end_ms - start_ms), 2)
        ev = {
            "time_ms": round(start_ms, 2),
            "action": "wait",
            "type": "wait",
            "duration_ms": dur,
            "interval_ms": round(max(0.0, start_ms - self._last_event_ms), 2),
            "position": [pose_snap["x"], pose_snap["y"]],
            "z": pose_snap["z"],
            "heading": pose_snap["heading"],
            "confidence": pose_snap["confidence"],
            "combo_id": None,
            "physical_key": None,
        }
        # 保证时间单调：仅在 >= 上一条事件时间时插入，否则调整到 last_event_ms
        if self._route["events"] and ev["time_ms"] < self._route["events"][-1]["time_ms"]:
            ev["time_ms"] = self._route["events"][-1]["time_ms"]
        self._route["events"].append(ev)
        self._last_event_ms = ev["time_ms"]

    def _flush_pressed_on_pause(self, rel_ms: float, reason: str) -> None:
        for act in list(self._pressed_at.keys()):
            start_t, press_ev = self._pressed_at.pop(act)
            dur = round(max(0.0, rel_ms - start_t), 2)
            press_ev["duration_ms"] = dur
            if self._route is not None:
                self._route["events"].append({
                    "time_ms": round(rel_ms, 2),
                    "action": act,
                    "type": "release",
                    "duration_ms": dur,
                    "interval_ms": round(max(0.0, rel_ms - self._last_event_ms), 2),
                    "position": [self._last_pose["x"], self._last_pose["y"]] if self._last_pose else None,
                    "z": self._last_pose["z"] if self._last_pose else None,
                    "heading": self._last_pose["heading"] if self._last_pose else None,
                    "confidence": self._last_pose["confidence"] if self._last_pose else None,
                    "combo_id": press_ev.get("combo_id"),
                    "physical_key": press_ev.get("physical_key"),
                    "auto_released_reason": reason,
                })
                self._last_event_ms = rel_ms
        self._maybe_finalize_special(rel_ms, force=True)

    def record_action(self, event: Dict[str, Any], *, time_ms: Optional[float] = None) -> Optional[Dict[str, Any]]:
        """记录一条白名单操作事件。非白名单键/修饰键组合/失焦态一律丢弃。

        支持传入:
        - action: 逻辑动作名（推荐）；若只传 physical_key，则通过 KeyMapProfile 转换
        - type: 'press' | 'release' | 'move' | 'tap' | 'wait'
        - modifiers: 可选，若包含 ctrl/alt/win 则整条忽略
        - delta_yaw / delta_pitch: 可选，用于 camera_turn 事件（优先保存角度变化）
        - special_kind / trigger_mode: 可选，显式标记特殊动作（如 climb / vault / sprint_jump_vault）
        """
        if not self._active or self._route is None:
            return None
        abs_now = self._clock_ms() if time_ms is None else float(time_ms)
        rel_ms = self._rel_ms(abs_now)

        # 前台与 F10 安全检查
        cur_state = self.safety.check_recording_tick(rel_ms)
        if cur_state != SafetyState.RECORDING:
            self._flush_pressed_on_pause(rel_ms, "focus_lost")
            return None

        # 拦截任何系统修饰键组合（如 Ctrl+C, Alt+Tab, Win+R），防止录到其他软件/密码快捷键
        modifiers = event.get("modifiers") or ()
        if any(str(m).lower() in BLOCKED_MODIFIER_KEYS for m in modifiers):
            return None

        raw_key = event.get("physical_key") or event.get("key")
        if raw_key and str(raw_key).lower() in BLOCKED_MODIFIER_KEYS:
            return None

        action = event.get("action")
        if not action and raw_key:
            hold_ms = event.get("duration_ms")
            action = self.profile.resolve_primary_action(str(raw_key), hold_ms=hold_ms)

        if action not in WHITELIST_ACTIONS:
            # 严禁记录非白名单按键（聊天字母、数字密码、符号等）
            return None

        ev_type = str(event.get("type", "tap")).lower()
        if ev_type not in ("press", "release", "move", "tap", "wait"):
            return None

        # 忽略重复 press（按住时的系统连发）
        if ev_type == "press" and action in self._pressed_at:
            return None
        # 忽略无配对的孤立 release
        if ev_type == "release" and action not in self._pressed_at:
            return None

        # 组合动作编号：同时按住多个键时共享 combo_id
        combo_id: Optional[int] = None
        if ev_type == "press":
            if self._pressed_at:
                first_ev = next(iter(self._pressed_at.values()))[1]
                combo_id = first_ev.get("combo_id")
                if combo_id is None:
                    self._combo_counter += 1
                    combo_id = self._combo_counter
                    first_ev["combo_id"] = combo_id
            else:
                self._combo_counter += 1
                combo_id = self._combo_counter
        elif ev_type == "release":
            combo_id = self._pressed_at[action][1].get("combo_id")

        pose_snap = self._pose_snapshot(event.get("pose") or self._last_pose)
        interval_ms = round(max(0.0, rel_ms - self._last_event_ms), 2)
        if self._route["events"] and rel_ms < self._route["events"][-1]["time_ms"]:
            rel_ms = self._route["events"][-1]["time_ms"]

        rec: Dict[str, Any] = {
            "time_ms": round(rel_ms, 2),
            "action": action,
            "type": ev_type,
            "duration_ms": round(float(event["duration_ms"]), 2) if isinstance(event.get("duration_ms"), (int, float)) else None,
            "interval_ms": interval_ms,
            "position": [pose_snap["x"], pose_snap["y"]] if pose_snap["x"] is not None else None,
            "z": pose_snap["z"],
            "heading": pose_snap["heading"],
            "confidence": pose_snap["confidence"],
            "combo_id": combo_id,
            "physical_key": str(raw_key).lower() if raw_key else self.profile.physical_key_for(action),
        }

        if action == "camera_turn":
            if isinstance(event.get("delta_yaw"), (int, float)):
                rec["delta_yaw"] = round(float(event["delta_yaw"]), 3)
            if isinstance(event.get("delta_pitch"), (int, float)):
                rec["delta_pitch"] = round(float(event["delta_pitch"]), 3)
            if isinstance(event.get("mouse_delta"), (list, tuple)) and len(event["mouse_delta"]) == 2:
                rec["mouse_delta_raw_ref"] = [float(event["mouse_delta"][0]), float(event["mouse_delta"][1])]

        self._route["events"].append(rec)
        self._last_event_ms = rel_ms

        if ev_type == "press":
            self._pressed_at[action] = (rel_ms, rec)
        elif ev_type == "release":
            start_t, press_ev = self._pressed_at.pop(action)
            dur = round(max(0.0, rel_ms - start_t), 2)
            press_ev["duration_ms"] = dur
            rec["duration_ms"] = dur

        # 特殊动作（攀爬/翻越/跳跃/冲刺跳/滑翔/钩索/交互）自动切片
        special_kind = event.get("special_kind")
        if (action in SPECIAL_ACTION_NAMES or special_kind) and ev_type in ("press", "tap"):
            self._attach_to_special(rec, pose_snap, special_kind=special_kind,
                                    trigger_mode=event.get("trigger_mode"))
        elif self._active_special is not None and ev_type in ("press", "release", "tap"):
            start_s = self._active_special["start_ms"]
            self._active_special["steps"].append({
                "action": action,
                "type": ev_type,
                "offset_ms": round(max(0.0, rel_ms - start_s), 2),
            })

        self._maybe_finalize_special(rel_ms)
        return rec

    def _attach_to_special(
        self,
        rec: Dict[str, Any],
        pose_snap: Dict[str, Any],
        *,
        special_kind: Optional[str] = None,
        trigger_mode: Optional[str] = None,
    ) -> None:
        rel_ms = rec["time_ms"]
        if self._active_special is None:
            kind = special_kind or rec["action"]
            # 若冲刺中按跳跃，升级标记为冲刺跳翻墙候选
            if kind == "jump" and "sprint" in self._pressed_at:
                kind = "sprint_jump"
            self._active_special = {
                "id": f"sa_{len(self._route['special_actions']) + 1:03d}",
                "kind": kind,
                "trigger_mode": trigger_mode or ("auto" if kind == "vault" else "active_key"),
                "start_ms": rel_ms,
                "end_ms": None,
                "pre_pose": pose_snap,
                "post_pose": None,
                "expected_delta_xy": None,
                "expected_heading": pose_snap["heading"],
                "steps": [],
                "minimap_blackout_ok": kind in ("climb", "jump_climb", "sprint_jump_vault", "vault", "grapple"),
                "notes": "",
            }
            # 如果此刻按着前进或冲刺，作为上下文前置动作带上
            for held_act in sorted(self._pressed_at.keys()):
                if held_act != rec["action"] and held_act in ("move_forward", "sprint"):
                    self._active_special["steps"].append({
                        "action": held_act,
                        "type": "press",
                        "offset_ms": 0.0,
                    })
        else:
            # 连续组合升级：例如 jump 后立即触发 climb
            if self._active_special["kind"] == "jump" and (special_kind in ("climb", "jump_climb") or rec["action"] == "climb_trigger"):
                self._active_special["kind"] = "jump_climb"
                self._active_special["minimap_blackout_ok"] = True

        offset = round(max(0.0, rel_ms - self._active_special["start_ms"]), 2)
        self._active_special["steps"].append({
            "action": rec["action"],
            "type": rec["type"],
            "offset_ms": offset,
        })

    def _maybe_finalize_special(self, rel_ms: float, *, force: bool = False) -> None:
        if self._active_special is None or self._route is None:
            return
        sa = self._active_special
        held_special = [a for a in self._pressed_at if a in SPECIAL_ACTION_NAMES]
        elapsed = rel_ms - sa["start_ms"]
        if not force and (held_special or elapsed < 450.0):
            return
        sa["end_ms"] = round(rel_ms, 2)
        sa["duration_ms"] = round(max(0.0, sa["end_ms"] - sa["start_ms"]), 2)
        post = self._pose_snapshot(self._last_pose)
        sa["post_pose"] = post
        pre = sa.get("pre_pose") or {}
        if (isinstance(pre.get("x"), (int, float)) and isinstance(pre.get("y"), (int, float))
                and isinstance(post.get("x"), (int, float)) and isinstance(post.get("y"), (int, float))):
            sa["expected_delta_xy"] = [round(post["x"] - pre["x"], 4), round(post["y"] - pre["y"], 4)]
        if post.get("heading") is not None:
            sa["expected_heading"] = post["heading"]
        self._route["special_actions"].append(sa)
        self._active_special = None

    def stop(self, *, complete: bool = True, time_ms: Optional[float] = None) -> dict:
        """结束录制，生成最终 V2 路线对象并复位安全锁。"""
        if not self._active or self._route is None:
            raise SafetyViolation("NOT_RECORDING", "当前未处于录制状态")
        rel_ms = self._rel_ms(time_ms)
        self._flush_pressed_on_pause(rel_ms, "recording_stopped")
        self._active = False
        self.safety.reset_to_idle(rel_ms)

        route = self._route
        route["duration_ms"] = round(rel_ms, 2)
        route["complete"] = bool(complete)
        if self._last_pose is not None:
            route["end_world_xyz"] = [self._last_pose["x"], self._last_pose["y"], self._last_pose["z"]]
            route["end_world_xyz_source"] = (
                self._last_pose["z_source"] if self._last_pose["z"] is not None else "xy_from_minimap_z_unavailable"
            )

        confs = [p["confidence"] for p in route["trajectory"] if isinstance(p.get("confidence"), (int, float))]
        if confs:
            route["confidence_summary"]["mean"] = round(sum(confs) / len(confs), 4)
            route["confidence_summary"]["min"] = round(min(confs), 4)
            route["confidence_summary"]["low_confidence_count"] = sum(1 for c in confs if c < 0.6)

        # 补充安全模块记录的异常事件
        for sev in self.safety.events:
            if sev["code"] in ("F10_STOP", "FOCUS_LOST_PAUSE"):
                if not any(a["kind"] == sev["code"].lower() and a["time_ms"] == sev["time_ms"] for a in route["anomalies"]):
                    route["anomalies"].append({
                        "time_ms": sev["time_ms"],
                        "kind": sev["code"].lower(),
                        "message": sev["message"],
                    })

        validate_route_v2(route, require_complete=False)
        self._route = None
        return route
