# -*- coding: utf-8 -*-
"""JSON V2 路线数据结构、校验、原子写入/备份与 V1 无损兼容模块。

核心原则：
1. 严格不凭空生成不存在的 Z 坐标或操作事件：
   - 实时小地图无法取得 Z 时一律写入 null，并标注 z_source="unavailable"。
   - 从 V1 平面轨迹导入时，events=[]、special_actions=[]，绝不推测跳跃/攀爬。
2. 原子写入 + .bak 备份；未完成录制禁止覆盖已有路线文件。
"""
from __future__ import annotations

import copy
import json
import math
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from .keymap import WHITELIST_ACTIONS, default_profile

ROUTE_V2_VERSION = 2
MAX_ROUTE_BYTES = 32 * 1024 * 1024  # 与 gather_route.py 保持一致
MAX_POINTS = 20000
MAX_STEP_GAP_M = 6.0


class RouteValidationError(ValueError):
    """路线 JSON 格式、连续性或安全校验失败。"""


def _is_finite_num(value: Any) -> bool:
    return type(value) in (int, float) and math.isfinite(value) and abs(value) < 1e7


def _is_xy(vec: Any) -> bool:
    return isinstance(vec, list) and len(vec) == 2 and _is_finite_num(vec[0]) and _is_finite_num(vec[1])


def _is_xyz_nullable(vec: Any) -> bool:
    if vec is None:
        return True
    if not isinstance(vec, list) or len(vec) != 3:
        return False
    return _is_finite_num(vec[0]) and _is_finite_num(vec[1]) and (vec[2] is None or _is_finite_num(vec[2]))


def _parse_destination_id(destination: Optional[str]) -> Optional[str]:
    """从现有 V1 destination 字符串（如 '图钉 · 桥前区 · 桥前街西北 · 11142401'）提取 ID。"""
    if not isinstance(destination, str) or not destination.strip():
        return None
    parts = [p.strip() for p in destination.split("·") if p.strip()]
    if parts and parts[-1].isdigit():
        return parts[-1]
    return None


def build_empty_v2_route(
    *,
    route_id: Optional[int] = None,
    material: Optional[str] = None,
    target_id: Optional[str] = None,
    target_xyz: Optional[List[Optional[float]]] = None,
    destination: Optional[str] = None,
    destination_id: Optional[str] = None,
    window_resolution: Tuple[int, int] = (1920, 1080),
    dpi_scale: float = 1.0,
    minimap_config: Optional[dict] = None,
    keybinds: Optional[dict] = None,
) -> dict:
    """构建符合 V2 规范的空路线骨架（仅元数据，不包含虚假轨迹或动作）。"""
    return {
        "version": ROUTE_V2_VERSION,
        "schema_name": "ok-sp-motion-route-v2",
        "complete": False,
        "created_at": datetime.now(timezone.utc).isoformat(),
        "route_id": route_id,
        "material": material,
        "target_id": str(target_id) if target_id is not None else None,
        "target_xyz": list(target_xyz) if target_xyz is not None else None,
        "target_xyz_source": "world_table" if target_xyz is not None else "unavailable",
        "destination": destination,
        "destination_id": destination_id or _parse_destination_id(destination),
        "start_world_xyz": None,
        "start_world_xyz_source": "unavailable",
        "end_world_xyz": None,
        "end_world_xyz_source": "unavailable",
        "duration_ms": 0,
        "window_resolution": [int(window_resolution[0]), int(window_resolution[1])],
        "dpi_scale": float(dpi_scale),
        "minimap_config": minimap_config or {
            "mode": "camera_up",    # camera_up | north_up
            "scale_m_per_px": None,
            "zoom": 1.0,
            "coord_system": "local_origin_right_front_cw_deg",
        },
        "keybinds": keybinds if keybinds is not None else default_profile().to_dict(),
        # 兼容 V1 gather_track.Tracker 的起点与校验点
        "origin": None,
        "points": [],
        "checks": [],
        # V2 核心扩展字段
        "trajectory": [],
        "events": [],
        "special_actions": [],
        "checkpoints": [],
        "confidence_summary": {
            "mean": None,
            "min": None,
            "low_confidence_count": 0,
            "blackout_count": 0,
            "source": "minimap_tracker",
        },
        "anomalies": [],
        "v1_import": None,
    }


def from_v1_route(v1_data: dict, *, route_id: Optional[int] = None, source_path: Optional[str] = None) -> dict:
    """将已有 JSON V1 路线无损包装为 V2 结构。

    绝不推测或伪造缺失的跳跃、攀爬、翻墙、冲刺或视角操作。
    """
    if not isinstance(v1_data, dict) or v1_data.get("version") != 1:
        raise RouteValidationError("不是合法的 V1 路线对象（需要 version == 1）")
    points = v1_data.get("points")
    if not isinstance(points, list) or len(points) < 2 or not all(_is_xy(p) for p in points):
        raise RouteValidationError("V1 路线 points 无效或点数不足")

    route = build_empty_v2_route(
        route_id=route_id,
        material=v1_data.get("material"),
        target_id=v1_data.get("target_id"),
        target_xyz=v1_data.get("target_xyz"),
        destination=v1_data.get("destination"),
        destination_id=_parse_destination_id(v1_data.get("destination")),
    )
    route["complete"] = True
    route["origin"] = copy.deepcopy(v1_data.get("origin"))
    route["points"] = copy.deepcopy(points)
    route["checks"] = copy.deepcopy(v1_data.get("checks", []))

    # 同步为 V2 trajectory，但无时间戳/无Z/无动作事件，明确注明来源
    checkpoints = []
    check_by_idx = {}
    for chk in route["checks"]:
        idx = chk.get("index")
        if type(idx) is int and 0 <= idx < len(points):
            check_by_idx[idx] = chk
            checkpoints.append({
                "index": idx,
                "position": [points[idx][0], points[idx][1]],
                "z": None,
                "z_source": "unavailable",
                "heading": float(chk["pose"][2]) if isinstance(chk.get("pose"), list) and len(chk["pose"]) >= 3 else None,
                "anchor": copy.deepcopy(chk.get("anchor")),
                "source": "v1_check_anchor",
            })
    route["checkpoints"] = checkpoints

    trajectory = []
    for i, pt in enumerate(points):
        heading = None
        if i in check_by_idx and isinstance(check_by_idx[i].get("pose"), list) and len(check_by_idx[i]["pose"]) >= 3:
            heading = float(check_by_idx[i]["pose"][2])
        trajectory.append({
            "time_ms": None,
            "x": float(pt[0]),
            "y": float(pt[1]),
            "z": None,
            "z_source": "unavailable",
            "heading": heading,
            "confidence": None,
            "source": "v1_points_only",
        })
    route["trajectory"] = trajectory
    route["events"] = []
    route["special_actions"] = []
    route["duration_ms"] = None
    route["v1_import"] = {
        "original_version": 1,
        "source_path": source_path,
        "point_count": len(points),
        "check_count": len(checkpoints),
        "note": "从 V1 平面轨迹无损导入；不含时间戳与操作事件，未推测任何跳跃/攀爬/翻墙动作。",
    }
    return route


def validate_route_v2(route: dict, *, require_complete: bool = False) -> None:
    """校验 V2 路线数据完整性与安全性（不修改输入）。"""
    if not isinstance(route, dict):
        raise RouteValidationError("路线数据必须为 dict")
    if route.get("version") != ROUTE_V2_VERSION:
        raise RouteValidationError(f"仅支持 V2 校验，当前 version={route.get('version')!r}")
    if require_complete and not route.get("complete", False):
        raise RouteValidationError("录制尚未完成（complete=False），禁止覆盖或回放")

    res = route.get("window_resolution")
    if not (isinstance(res, list) and len(res) == 2 and all(type(x) is int and x > 0 for x in res)):
        raise RouteValidationError("window_resolution 必须为正整数 [width, height]")

    for key in ("target_xyz", "start_world_xyz", "end_world_xyz"):
        if not _is_xyz_nullable(route.get(key)):
            raise RouteValidationError(f"{key} 必须是 null 或 [x, y, z|null]")

    duration = route.get("duration_ms")
    if duration is not None and (not _is_finite_num(duration) or duration < 0):
        raise RouteValidationError("duration_ms 必须为非负数字或 null")

    points = route.get("points", [])
    if not isinstance(points, list) or len(points) > MAX_POINTS or not all(_is_xy(p) for p in points):
        raise RouteValidationError("points 格式无效或超出长度上限")

    # 连续性检查仅针对非 V2 跳跃/攀爬黑洞外的普通点；V2 允许有 special_action 覆盖的间隙
    traj = route.get("trajectory", [])
    if not isinstance(traj, list):
        raise RouteValidationError("trajectory 必须为 list")
    for idx, item in enumerate(traj):
        if not isinstance(item, dict) or not _is_finite_num(item.get("x")) or not _is_finite_num(item.get("y")):
            raise RouteValidationError(f"trajectory[{idx}] 缺少有效 x/y")
        z = item.get("z")
        if z is not None and not _is_finite_num(z):
            raise RouteValidationError(f"trajectory[{idx}].z 必须为数字或 null")
        conf = item.get("confidence")
        if conf is not None and (not _is_finite_num(conf) or not 0.0 <= conf <= 1.0):
            raise RouteValidationError(f"trajectory[{idx}].confidence 应在 [0, 1] 或 null")

    events = route.get("events", [])
    if not isinstance(events, list):
        raise RouteValidationError("events 必须为 list")
    prev_t = -1.0
    for idx, ev in enumerate(events):
        if not isinstance(ev, dict):
            raise RouteValidationError(f"events[{idx}] 必须为 dict")
        act = ev.get("action")
        if act not in WHITELIST_ACTIONS:
            raise RouteValidationError(f"events[{idx}] 包含非白名单动作: {act!r}")
        t = ev.get("time_ms")
        if not _is_finite_num(t) or t < 0:
            raise RouteValidationError(f"events[{idx}].time_ms 无效")
        if t < prev_t:
            raise RouteValidationError(f"events[{idx}].time_ms 非单调递增 ({t} < {prev_t})")
        prev_t = float(t)
        ev_type = ev.get("type")
        if ev_type not in ("press", "release", "move", "wait", "tap"):
            raise RouteValidationError(f"events[{idx}].type 无效: {ev_type!r}")
        pos = ev.get("position")
        if pos is not None and not _is_xy(pos):
            raise RouteValidationError(f"events[{idx}].position 必须为 [x, y] 或 null")

    specials = route.get("special_actions", [])
    if not isinstance(specials, list):
        raise RouteValidationError("special_actions 必须为 list")
    for idx, sa in enumerate(specials):
        if not isinstance(sa, dict):
            raise RouteValidationError(f"special_actions[{idx}] 必须为 dict")
        if not sa.get("kind") or not isinstance(sa.get("steps", []), list):
            raise RouteValidationError(f"special_actions[{idx}] 缺少 kind 或 steps")
        for s_idx, step in enumerate(sa.get("steps", [])):
            if step.get("action") not in WHITELIST_ACTIONS:
                raise RouteValidationError(f"special_actions[{idx}].steps[{s_idx}] 非白名单动作: {step.get('action')!r}")

    # 如果是纯 V1 导入，保留原始连续性提示但不强行修改数据
    if route.get("v1_import") is None and len(points) >= 2:
        for a, b in zip(points, points[1:]):
            if math.dist(a, b) > MAX_STEP_GAP_M:
                # 仅在完全没有 special_actions 覆盖的情况下报错
                if not specials:
                    raise RouteValidationError(
                        f"轨迹存在超过 {MAX_STEP_GAP_M}m 的断点且无特殊动作说明: {a} -> {b}"
                    )
