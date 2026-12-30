# -*- coding: utf-8 -*-
"""逻辑动作与物理键位映射模块（含白名单与实机验证状态标注）。

依据说明：
- verified_local: 已在 ok-sp-local/app 源码（walk_intent.py / estate_live.py / player_input.py /
  axis_keys.py / GatherTask.py）中核实。
- public_guide_pending_live: 公开 PC 操作指南常见默认键位，但未在本地客户端配置中实测核实，
  实机前不得强行假设（例如攀爬绝不能默认死绑空格键）。
- unknown_pending_live: 尚未找到可靠依据，仅保留可映射逻辑槽位。
"""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Dict, FrozenSet, Iterable, List, Optional, Tuple


# Windows Virtual-Key 码表（仅用于白名单动作，不覆盖文本输入）
VK_CODES: Dict[str, int] = {
    "w": 0x57,
    "a": 0x41,
    "s": 0x53,
    "d": 0x44,
    "space": 0x20,
    "shift": 0x10,
    "lshift": 0xA0,
    "ctrl": 0x11,
    "lctrl": 0xA2,
    "alt": 0x12,
    "e": 0x45,
    "f": 0x46,
    "q": 0x51,
    "c": 0x43,
    "x": 0x58,
    "r": 0x52,
    "m": 0x4D,
    "f7": 0x76,
    "f10": 0x79,
    "lmb": 0x01,
    "rmb": 0x02,
    "mmb": 0x04,
}

# 修饰键组合拦截：按住 Ctrl/Alt/Win 时视为系统/其他软件快捷键，严禁录制
BLOCKED_MODIFIER_KEYS: FrozenSet[str] = frozenset({"ctrl", "lctrl", "rctrl", "alt", "lalt", "ralt", "lwin", "rwin"})

# 仅允许录制与移动/采集强相关的逻辑动作（严禁聊天、密码、数字输入等）
@dataclass(frozen=True)
class ActionSpec:
    action: str
    category: str                  # move | traversal | interact | camera | mouse
    default_key: Optional[str]     # 默认物理键位（未知时为 None）
    verification_status: str       # verified_local | public_guide_pending_live | unknown_pending_live
    is_special: bool = False       # 是否属于特殊动作（触发状态机）
    allow_hold: bool = True
    notes: str = ""


LOGICAL_ACTIONS: Dict[str, ActionSpec] = {
    # 基础移动（verified_local: camera_turn.py / gather_walk.py / estate_live.py）
    "move_forward": ActionSpec("move_forward", "move", "w", "verified_local", notes="向前移动"),
    "move_backward": ActionSpec("move_backward", "move", "s", "verified_local", notes="向后移动"),
    "move_left": ActionSpec("move_left", "move", "a", "verified_local", notes="向左横移"),
    "move_right": ActionSpec("move_right", "move", "d", "verified_local", notes="向右横移"),

    # 跳跃 / 冲刺 / 疾跑（verified_local: walk_intent.py / player_input.py / estate_live.py）
    "jump": ActionSpec("jump", "traversal", "space", "verified_local", is_special=True,
                       notes="ok-sp-local walk_intent.py 与 estate_live.py 均确认为 space"),
    "sprint": ActionSpec("sprint", "move", "shift", "verified_local", is_special=False,
                         notes="player_input.py 与 estate_live.py 确认为 shift 长按冲刺/疾跑"),
    "dash": ActionSpec("dash", "traversal", "shift", "verified_local", is_special=True,
                       notes="短按 Shift 闪避/冲刺；与 sprint 同键但按持续时间区分"),

    # 攀爬 / 翻越 / 钩索 / 滑翔 / 下落（绝不假设攀爬就是空格！）
    "climb_trigger": ActionSpec(
        "climb_trigger", "traversal", None, "unknown_pending_live", is_special=True,
        notes="主动触发攀爬键位未在本地源码核实；请实机绑定或确认是否为自动触发/E/Space"
    ),
    "climb_hold": ActionSpec(
        "climb_hold", "traversal", None, "unknown_pending_live", is_special=True,
        notes="攀爬保持方向键或攀爬键；实机前保持 None，避免误绑 Space"
    ),
    "vault": ActionSpec(
        "vault", "traversal", None, "public_guide_pending_live", is_special=True,
        notes="公开指南称低矮地形多为接近时自动翻越，或配合移动/跳跃触发；待实机验证"
    ),
    "grapple": ActionSpec(
        "grapple", "traversal", "e", "public_guide_pending_live", is_special=True, allow_hold=False,
        notes="公开指南称墙面/钩索点靠近后按 E；axis_keys.py 中 E 也用于战斗技能，待实机核实"
    ),
    "glide": ActionSpec(
        "glide", "traversal", "f", "public_guide_pending_live", is_special=True,
        notes="公开指南称上升气流或骑乘飞行态按 F/特定键；待实机核实，注意与采集交互 F 区分"
    ),
    "descend": ActionSpec(
        "descend", "traversal", None, "unknown_pending_live", is_special=True,
        notes="主动下落/脱离攀爬键位未知（部分 UE 游戏为 C/Ctrl/X），待实机验证"
    ),

    # 交互（verified_local: estate_live.py）
    "interact": ActionSpec("interact", "interact", "f", "verified_local", is_special=True, allow_hold=True,
                           notes="estate_live.py 确认 f 为交互/拾取/QTE"),

    # 鼠标移动/视角与相关按键
    "mouse_primary": ActionSpec("mouse_primary", "mouse", "lmb", "verified_local", allow_hold=True,
                                notes="左键（axis_keys.py 核实）"),
    "mouse_secondary": ActionSpec("mouse_secondary", "mouse", "rmb", "verified_local", allow_hold=True,
                                  notes="右键（estate_live.py 视角观察核实）"),
    "camera_turn": ActionSpec("camera_turn", "camera", None, "verified_local", allow_hold=False,
                              notes="视角水平/垂直变化；V2 优先记录朝向变化角度而非原始鼠标像素"),

    # 显式等待/停止事件（逻辑标记，不映射物理键）
    "wait": ActionSpec("wait", "move", None, "verified_local", allow_hold=False,
                       notes="人物停止与等待事件"),
}

WHITELIST_ACTIONS: FrozenSet[str] = frozenset(LOGICAL_ACTIONS.keys())
MOVE_ACTIONS: FrozenSet[str] = frozenset({"move_forward", "move_backward", "move_left", "move_right"})
SPECIAL_ACTION_NAMES: FrozenSet[str] = frozenset(
    name for name, spec in LOGICAL_ACTIONS.items() if spec.is_special
)

# 方向逻辑动作对应的相对镜头角度（度，顺时针，0=正前方）
DIRECTION_ANGLES: Dict[Tuple[str, ...], float] = {
    ("move_forward",): 0.0,
    ("move_forward", "move_right"): 45.0,
    ("move_right",): 90.0,
    ("move_backward", "move_right"): 135.0,
    ("move_backward",): 180.0,
    ("move_backward", "move_left"): -135.0,
    ("move_left",): -90.0,
    ("move_forward", "move_left"): -45.0,
}

# 录制与急停热键（与 GatherTask.py 保持一致）
HOTKEY_SAVE_OR_START = "f7"   # 0x76
HOTKEY_EMERGENCY_STOP = "f10" # 0x79


@dataclass
class KeyMapProfile:
    """玩家键位配置档案。保存逻辑动作 <-> 物理键的双向映射及兼容参数。"""
    profile_name: str = "silver_palace_default"
    game_version_note: str = "ok-sp-local v0.0.39 核对；攀爬/翻越/滑翔/下落待实机复核"
    bindings: Dict[str, Optional[str]] = field(default_factory=dict)
    verification: Dict[str, str] = field(default_factory=dict)
    camera_deg_per_unit: float = 0.0062   # 来自 turn_rate.py START (灵敏度5)
    camera_amp_factor: float = 1.0        # 手动鼠标后游戏可能放大至 ~4.2x，回放需闭环校正
    dpi_scale: float = 1.0
    mouse_sensitivity: float = 5.0
    climb_mode: str = "unknown"           # auto | active_key | hold_direction | unknown

    def __post_init__(self) -> None:
        if not self.bindings:
            self.bindings = {name: spec.default_key for name, spec in LOGICAL_ACTIONS.items()}
        if not self.verification:
            self.verification = {name: spec.verification_status for name, spec in LOGICAL_ACTIONS.items()}
        # 标准化为小写键名
        self.bindings = {
            k: (v.lower() if isinstance(v, str) and v.strip() else None)
            for k, v in self.bindings.items()
        }

    def physical_key_for(self, logical_action: str) -> Optional[str]:
        """获取逻辑动作在当前玩家电脑上对应的物理键位。"""
        if logical_action not in WHITELIST_ACTIONS:
            return None
        return self.bindings.get(logical_action)

    def vk_for(self, logical_action: str) -> Optional[int]:
        key = self.physical_key_for(logical_action)
        if not key:
            return None
        return VK_CODES.get(key)

    def logical_actions_for_key(self, physical_key: str) -> List[str]:
        """反查物理键对应的全部白名单逻辑动作（例如 shift 对应 sprint 与 dash）。"""
        key = physical_key.lower().strip()
        if not key or key in BLOCKED_MODIFIER_KEYS:
            return []
        return [act for act, bound in self.bindings.items() if bound == key and act in WHITELIST_ACTIONS]

    def resolve_primary_action(self, physical_key: str, *, hold_ms: Optional[float] = None) -> Optional[str]:
        """把物理键映射为最合适的单一逻辑动作。

        - 若同一物理键同时绑定 sprint 与 dash（默认均为 shift），根据持续时间区分：
          < 320ms 视作 dash，>= 320ms 视作 sprint；未传 hold_ms 时优先 sprint。
        - 若同一键绑定 interact 与 glide（待实机核实），默认优先 interact，需由上下文标记切换。
        """
        candidates = self.logical_actions_for_key(physical_key)
        if not candidates:
            return None
        if len(candidates) == 1:
            return candidates[0]
        if "dash" in candidates and "sprint" in candidates:
            if hold_ms is not None and hold_ms < 320.0:
                return "dash"
            return "sprint"
        if "interact" in candidates and "glide" in candidates:
            return "interact"
        return candidates[0]

    def is_whitelisted_key(self, physical_key: str) -> bool:
        return bool(self.logical_actions_for_key(physical_key))

    def bind(self, logical_action: str, physical_key: Optional[str], *, verified: bool = False) -> None:
        if logical_action not in WHITELIST_ACTIONS:
            raise ValueError(f"非白名单逻辑动作，拒绝绑定: {logical_action}")
        norm = physical_key.lower().strip() if isinstance(physical_key, str) and physical_key.strip() else None
        if norm in BLOCKED_MODIFIER_KEYS:
            raise ValueError(f"系统修饰键禁止作为录制动作绑定: {physical_key}")
        self.bindings[logical_action] = norm
        if verified:
            self.verification[logical_action] = "verified_live"

    def whitelisted_vk_map(self) -> Dict[int, str]:
        """返回 {vk_code: physical_key} 供轮询器只读采集使用。"""
        out: Dict[int, str] = {}
        for act, key in self.bindings.items():
            if act in WHITELIST_ACTIONS and key and key in VK_CODES:
                out[VK_CODES[key]] = key
        return out

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict) -> "KeyMapProfile":
        if not isinstance(data, dict):
            raise ValueError("键位配置格式必须为 dict")
        return cls(
            profile_name=str(data.get("profile_name", "custom")),
            game_version_note=str(data.get("game_version_note", "")),
            bindings=dict(data.get("bindings", {})),
            verification=dict(data.get("verification", {})),
            camera_deg_per_unit=float(data.get("camera_deg_per_unit", 0.0062)),
            camera_amp_factor=float(data.get("camera_amp_factor", 1.0)),
            dpi_scale=float(data.get("dpi_scale", 1.0)),
            mouse_sensitivity=float(data.get("mouse_sensitivity", 5.0)),
            climb_mode=str(data.get("climb_mode", "unknown")),
        )

    def remap_event_keys(self, event: dict) -> Optional[str]:
        """把 V2 事件中的逻辑动作映射为当前玩家物理键位。"""
        action = event.get("action")
        if action not in WHITELIST_ACTIONS:
            return None
        return self.physical_key_for(action)

    def unverified_actions(self) -> List[str]:
        """列出尚未通过实机核实的逻辑动作，便于提示 Codex 与用户。"""
        return [
            act for act, status in self.verification.items()
            if status not in ("verified_local", "verified_live")
        ]


def default_profile() -> KeyMapProfile:
    return KeyMapProfile()
