"""ok-sp v4 运行时寻路原型（不依赖任何手动录制路线；Python + NumPy + OpenCV，无 SciPy）。

坐标约定（与 v2/v3 一致）：
- start_xyz / target_xyz = UE cm (x,y,z)；path_xyz = cm；profile/distance 单位 m
- 栅格 3072x2048，1 格 = 0.78125m；全图 (u,v) = 6144x4096 像素

分级通行（v4，无 corridor）：
- tier=0 hard：water / airwall / building_roof / 无有限高度
- tier=1 caution：有有限高度且靠近严格可走区的低置信区（受控坡度/置信/净空）
- tier=2 strict：v2 原始可走区（净空>=0.75m、坡度<=32°），不使用任何录制走廊

API 兼容 v3：world_to_map / map_to_world / world_to_grid / grid_to_world / get_cell_info /
get_ground_height / is_walkable / classify_resource / find_path / find_collect_path /
get_best_teleport / _snap_to_walkable_safe / _generate_approach_candidates。
v4 额外支持输入像素 uv（find_path_uv / find_collect_path_uv）与起点落点修正。
"""
from __future__ import annotations

import heapq
import json
import math
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable, Optional

import numpy as np

V4_ROOT = Path(__file__).resolve().parents[3] / 'configs' / 'gather_resources' / 'AGY_三维地图与寻路研究' / 'v4'
DEFAULT_DATA_DIR = V4_ROOT / "data"

TIER_HARD, TIER_CAUTION, TIER_STRICT, TIER_CORRIDOR = 0, 1, 2, 3
TIER_NAMES = {0: "hard_blocked", 1: "caution", 2: "strict"}
_OBS_NAMES = {0: "none", 1: "unknown", 2: "water", 3: "building_roof", 4: "airwall_boundary",
              5: "tree_foliage", 6: "flowerbed_hedge", 7: "bridge_railing", 8: "prop_edge_or_curb", 9: "slope_or_cliff"}
_CLASS_NAMES = {0: "unknown", 1: "water", 2: "building_roof", 3: "road_street", 4: "plaza_open",
                5: "shadow_caution", 6: "foliage_tree", 7: "flowerbed_hedge", 8: "bridge", 9: "prop_or_curb",
                10: "airwall", 11: "bridge_railing"}


@dataclass
class NavV4Config:
    """所有物理阈值仍为暂定值；离线原型，未实机标定。"""
    max_step_up_m: float = 0.45
    max_step_drop_m: float = 0.65
    max_walkable_slope_deg: float = 32.0
    caution_slope_deg: float = 32.0
    max_snap_m: float = 12.0
    max_snap_dz_m: float = 4.0
    pickup_radius_m: float = 1.6
    max_pickup_dz_m: float = 2.5
    max_floor_diff_m: float = 4.5
    agent_radius_m: float = 0.45
    safety_margin_m: float = 0.30
    max_expansions: int = 180000
    allow_caution: bool = True
    caution_cost: float = 1.9
    # v4: teleport/landing start candidate search
    start_search_radius_m: float = 18.0
    start_projection_z_m: float = 5.0   # 落点 z 与地面差超过此值时，仅返回带风险标记的入口平面投影
    start_projection_enabled: bool = True
    # v4: approach candidates around resource
    approach_extra_m: float = 0.35
    approach_candidates_max: int = 240
    allow_unverified_portals_long: bool = False
    grid_preferred_max_m: float = 2500.0
    # v4.1：层感知垂直接口；默认全部关闭，必须显式允许多层/动作回调才可穿越
    allow_vertical_layer_traversal: bool = False
    vertical_layer_max_m: float = 25.0

    @property
    def required_clearance_m(self) -> float:
        return self.agent_radius_m + self.safety_margin_m


class NavV4Failure(Exception):
    def __init__(self, code: str, message: str = ""):
        super().__init__(message or code)
        self.code = code


class SilverMapNavV4:
    def __init__(self, root: Optional[Path] = None, default_config: Optional[NavV4Config] = None):
        root = Path(root) if root else V4_ROOT
        data = root / "data"
        self.data_dir = data
        self.root = root
        self.meta = json.loads((data / "grid_meta_v4.json").read_text(encoding="utf-8"))
        w = np.load(data / "walkable_map_v4.npz")
        h = np.load(data / "height_map_v4.npz")
        self.walkable_tier = w["walkable_tier"].astype(np.uint8)
        self.cost_map = w["cost_map"].astype(np.float32)
        self.clearance_m = w["clearance_m"].astype(np.float32)
        self.region_id = w["region_id"].astype(np.int32)
        self.obstacle_type = w["obstacle_type"].astype(np.uint8)
        self.class_map = w["class_map"].astype(np.uint8)
        self.layer_id = w["layer_id"].astype(np.int8) if "layer_id" in w.files else np.full(self.walkable_tier.shape, -99, np.int8)
        self.strict_mask = w["strict_mask"].astype(np.uint8)
        self.caution_mask = w["caution_mask"].astype(np.uint8)
        self.hard_mask = w["hard_mask"].astype(np.uint8)
        self.height_m = h["height_m"].astype(np.float32)
        self.slope_deg = h["slope_deg"].astype(np.float32)
        self.height_conf = h["height_conf"].astype(np.float32)
        self.height_conf_code = h["height_conf_code"].astype(np.uint8)
        self.local_z_spread_m = h["local_z_spread_m"].astype(np.float32)
        self.height_calibrated = h["height_calibrated"].astype(np.uint8) if "height_calibrated" in h.files else np.zeros(self.walkable_tier.shape, np.uint8)
        self.grid_h, self.grid_w = self.height_m.shape
        self.ds = int(self.meta["downsample"]); self.upp = float(self.meta["units_per_px"]); self.mpp = float(self.meta["grid_meters_per_px"])
        self.cu, self.cv = map(float, self.meta["center_px"]); self.cx, self.cy = map(float, self.meta["center_world"])
        self.default_config = default_config or NavV4Config()
        self.calibration = json.loads((data / "calibration_v4.json").read_text(encoding="utf-8"))
        self.tp_ref = json.loads((data / "teleport_reference_v4.json").read_text(encoding="utf-8")) if (data / "teleport_reference_v4.json").exists() else {"teleports": []}
        self.stairs_raw = json.loads((data / "vertical_candidates_v4.json").read_text(encoding="utf-8")) if (data / "vertical_candidates_v4.json").exists() else {"nodes": [], "edges": []}
        anchors_path = root.parent / "v2" / "data" / "anchors_v2.json"
        self.teleports = json.loads(anchors_path.read_text(encoding="utf-8-sig")).get("teleports", []) if anchors_path.exists() else []
        self._tp_ref_by_id = {str(t["tp_id"]): t for t in self.tp_ref.get("teleports", [])}
        self._snap_cache = {}
        self._neighbor_cache = {}

    # ---------- 坐标 ----------
    def world_to_map(self, x, y):
        return self.cu + (x - self.cx) / self.upp, self.cv + (y - self.cy) / self.upp

    def map_to_world(self, u, v):
        return self.cx + (u - self.cu) * self.upp, self.cy + (v - self.cv) * self.upp

    def world_to_grid(self, x, y):
        u, v = self.world_to_map(x, y)
        return int(round(u / self.ds)), int(round(v / self.ds))

    def grid_to_world(self, gx, gy):
        return self.map_to_world(gx * self.ds, gy * self.ds)

    def uv_to_grid(self, u, v):
        return int(round(float(u) / self.ds)), int(round(float(v) / self.ds))

    def grid_to_uv(self, gx, gy):
        return gx * self.ds, gy * self.ds

    def _in_bounds(self, gx, gy):
        return 0 <= gx < self.grid_w and 0 <= gy < self.grid_h

    def xyz_from_uv(self, u, v, z=None):
        x, y = self.map_to_world(u, v)
        if z is None:
            gx, gy = self.uv_to_grid(u, v)
            if self._in_bounds(gx, gy) and math.isfinite(float(self.height_m[gy, gx])):
                z = float(self.height_m[gy, gx]) * 100.0
            else:
                z = 0.0
        return [x, y, float(z)]

    def uv_from_xyz(self, xyz):
        return list(self.world_to_map(float(xyz[0]), float(xyz[1])))

    # ---------- 基础查询 ----------
    def get_cell_info(self, x, y):
        gx, gy = self.world_to_grid(x, y)
        if not self._in_bounds(gx, gy):
            return {"in_bounds": False, "gx": gx, "gy": gy, "height_m": None, "slope_deg": None, "cost": math.inf,
                    "clearance_m": 0.0, "surface": "out_of_bounds", "obstacle_type": "out_of_bounds", "tier": 0,
                    "tier_name": "hard_blocked", "region_id": 0}
        hm = float(self.height_m[gy, gx]); sl = float(self.slope_deg[gy, gx]); tier = int(self.walkable_tier[gy, gx])
        return {"in_bounds": True, "gx": gx, "gy": gy, "u": gx * self.ds, "v": gy * self.ds,
                "height_m": None if not math.isfinite(hm) else round(hm, 2),
                "slope_deg": None if not math.isfinite(sl) else round(sl, 2),
                "cost": float(self.cost_map[gy, gx]), "clearance_m": round(float(self.clearance_m[gy, gx]), 2),
                "surface": _CLASS_NAMES.get(int(self.class_map[gy, gx]), "unknown"),
                "obstacle_type": _OBS_NAMES.get(int(self.obstacle_type[gy, gx]), "unknown"),
                "height_conf": round(float(self.height_conf[gy, gx]), 3),
                "local_z_spread_m": None if not math.isfinite(float(self.local_z_spread_m[gy, gx])) else round(float(self.local_z_spread_m[gy, gx]), 2),
                "tier": tier, "tier_name": TIER_NAMES.get(tier, "unknown"),
                "region_id": int(self.region_id[gy, gx])}

    def get_ground_height(self, x, y):
        gx, gy = self.world_to_grid(x, y)
        if not self._in_bounds(gx, gy):
            return {"z": None, "z_m": None, "source": "out_of_bounds"}
        hm = float(self.height_m[gy, gx])
        if not math.isfinite(hm):
            return {"z": None, "z_m": None, "source": "no_height_v4"}
        return {"z": round(hm * 100, 2), "z_m": round(hm, 2), "confidence": round(float(self.height_conf[gy, gx]), 3),
                "slope_deg": None if not math.isfinite(float(self.slope_deg[gy, gx])) else round(float(self.slope_deg[gy, gx]), 2),
                "multi_level": bool(self.meta.get("multi_level", False)), "source": "v4_ground_height"}

    def is_walkable(self, x, y, z=None, config: Optional[NavV4Config] = None):
        cfg = config or self.default_config
        info = self.get_cell_info(x, y)
        if not info["in_bounds"]:
            return {**info, "walkable": False, "reason": "out_of_bounds"}
        if info["tier"] == TIER_HARD:
            if info["height_m"] is None:
                return {**info, "walkable": False, "reason": "height_data_missing"}
            return {**info, "walkable": False, "reason": f"blocked_by_{info['obstacle_type']}"}
        if info["slope_deg"] is not None and info["slope_deg"] > cfg.max_walkable_slope_deg:
            return {**info, "walkable": False, "reason": "slope_too_steep"}
        if info["tier"] == TIER_CAUTION and not cfg.allow_caution:
            return {**info, "walkable": False, "reason": "caution_disallowed"}
        if z is not None and info["height_m"] is not None and abs(z / 100.0 - info["height_m"]) > cfg.max_pickup_dz_m:
            return {**info, "walkable": True, "reason": "ok_but_z_differs", "dz_m": round(z / 100.0 - info["height_m"], 2)}
        return {**info, "walkable": True, "reason": "ok_strict" if info["tier"] == TIER_STRICT else "ok_caution"}

    def classify_resource(self, x, y, z):
        gh = self.get_ground_height(x, y)
        if gh["z_m"] is None:
            return {"label": "unknown", "z_m": round(z / 100, 2), "z_ground_m": None, "dz_m": None, "confidence": "low", "reason": "no_height_v4"}
        dz = z / 100.0 - gh["z_m"]
        if dz < -6.0:
            label = "underground"
        elif dz > 8.0:
            label = "roof" if dz >= 14.0 else "natural_high_ground"
        else:
            label = "ground"
        return {"label": label, "z_m": round(z / 100, 2), "z_ground_m": gh["z_m"], "dz_m": round(dz, 2),
                "confidence": "high" if abs(dz) <= 2.0 else "medium", "reason": f"z_vs_ground_dz={dz:+.1f}m"}

    # ---------- 起点/落点候选 ----------
    def _snap_candidates(self, x, y, z_cm=None, cfg=None, allow_corridor=True, allow_caution=True, max_snap_m=None, max_candidates=512):
        """返回按距离排序的可走候选列表 [(gx,gy,dist_m,tier,height_m,z_ok,score)]。
        不要求表坐标本身可走；最多搜索 max_snap_m 半径。"""
        cfg = cfg or self.default_config
        gx0, gy0 = self.world_to_grid(x, y)
        if not self._in_bounds(gx0, gy0):
            return []
        max_snap_m = float(cfg.max_snap_m if max_snap_m is None else max_snap_m)
        max_r = int(math.ceil(max_snap_m / self.mpp))
        xa, xb = max(0, gx0 - max_r), min(self.grid_w, gx0 + max_r + 1)
        ya, yb = max(0, gy0 - max_r), min(self.grid_h, gy0 + max_r + 1)
        sub_t = self.walkable_tier[ya:yb, xa:xb]
        ok = sub_t > 0
        if not allow_caution:
            ok &= sub_t >= TIER_STRICT
        if not allow_corridor:
            ok &= sub_t != TIER_CORRIDOR
        hm = self.height_m[ya:yb, xa:xb]
        ok &= np.isfinite(hm)
        if z_cm is not None:
            dz_abs = np.abs(hm - z_cm / 100.0)
            # 超过 max_floor_diff 的格子不作为同层吸附；保留给入口投影逻辑
            ok &= dz_abs <= cfg.max_floor_diff_m
        ys, xs = np.nonzero(ok)
        if len(xs) == 0:
            return []
        gx = xs + xa; gy = ys + ya
        dm = np.hypot(gx - gx0, gy - gy0) * self.mpp
        keep = dm <= max_snap_m + 1e-6
        gx, gy, dm = gx[keep], gy[keep], dm[keep]
        # 限制候选数：先按距离，再按打分（z 一致/严格优先）
        if len(gx) > max_candidates:
            idx = np.argsort(dm)[:max_candidates]
            gx, gy, dm = gx[idx], gy[idx], dm[idx]
        hh = self.height_m[gy, gx]; tt = self.walkable_tier[gy, gx]
        dz = np.abs(hh - z_cm / 100.0) if z_cm is not None else np.zeros_like(hh)
        # 分数：距离优先，但同层/严格/净空对排名有影响；z 偏差惩罚较小（HUD 高度有误差）
        score = dm + 0.35 * dz + np.where(tt == TIER_CAUTION, 0.25, 0.0)
        order = np.lexsort((gy, gx, score))
        return [(int(gx[i]), int(gy[i]), float(dm[i]), int(tt[i]), float(hh[i]), bool(dz[i] <= cfg.max_snap_dz_m), float(score[i])) for i in order]

    def _snap_to_walkable_safe(self, x, y, z_cm=None, cfg=None, allow_corridor=True, allow_caution=True, max_snap_m=None):
        """兼容 v3 返回格式 (gx, gy, dist_m, 'snapped')。使用全部候选排序，不再只看前96个。"""
        cfg = cfg or self.default_config
        cands = self._snap_candidates(x, y, z_cm, cfg, allow_corridor=allow_corridor, allow_caution=allow_caution, max_snap_m=max_snap_m)
        if not cands:
            return None
        # 必须满足 z 容差（同层）；超高差格留给入口投影，不冒充步行起点
        for c in cands:
            if c[5]:
                return (c[0], c[1], c[2], "snapped")
        return None

    def _snap_diagnose(self, x, y, z_cm, cfg, max_snap_m=None):
        gx, gy = self.world_to_grid(x, y)
        if not self._in_bounds(gx, gy):
            return {"in_bounds": False, "reason": "out_of_bounds"}
        info = self.get_cell_info(x, y)
        out = {"cell_height_m": info["height_m"], "tier": info["tier"], "obstacle_type": info["obstacle_type"],
               "dz_to_height_m": None if info["height_m"] is None else round(z_cm / 100.0 - info["height_m"], 2)}
        cands = self._snap_candidates(x, y, None, cfg, max_snap_m=max_snap_m, max_candidates=20000)
        out["nearest_any_tier"] = None
        if cands:
            c = min(cands, key=lambda t: t[2])
            out["nearest_any_tier"] = {"distance_m": round(c[2], 2), "height_m": round(c[4], 2), "tier": c[3],
                                       "dz_to_z_m": round(z_cm / 100.0 - c[4], 2)}
        out["nearest_same_level"] = None
        if cands:
            same = sorted(cands, key=lambda t: (t[2] + 0.35 * abs(t[4] - z_cm / 100.0)))
            c = same[0]
            out["nearest_same_level"] = {"distance_m": round(c[2], 2), "height_m": round(c[4], 2), "tier": c[3],
                                         "dz_to_z_m": round(z_cm / 100.0 - c[4], 2), "z_consistent": c[5]}
        return out

    def _project_start(self, sx, sy, sz, cfg, max_snap_m=None):
        """落点 z 与附近地面不一致时，只返回“入口平面投影”作为带风险的起点候选，不把高台当同层。"""
        cands = self._snap_candidates(sx, sy, None, cfg, allow_caution=cfg.allow_caution, max_snap_m=max_snap_m or cfg.start_search_radius_m, max_candidates=4096)
        if not cands:
            return None
        # 取距落点最近、且与落点 z 高差 <= start_projection_z_m 的格；若没有，取最近可走格（标记高差）
        z_m = sz / 100.0
        within = sorted([c for c in cands if abs(c[4] - z_m) <= cfg.start_projection_z_m], key=lambda c: c[2])
        if within:
            c = within[0]
            return {"gx": c[0], "gy": c[1], "distance_m": round(c[2], 2), "tier": c[3], "height_m": round(c[4], 2),
                    "dz_m": round(z_m - c[4], 2), "risk": "start_z_projected_nearby_ground"}
        c = min(cands, key=lambda c: c[2])
        return {"gx": c[0], "gy": c[1], "distance_m": round(c[2], 2), "tier": c[3], "height_m": round(c[4], 2),
                "dz_m": round(z_m - c[4], 2), "risk": "start_z_projected_off_level"}

    # ---------- 路径步进 ----------
    def _step_ok(self, cx, cy, nx, ny, cfg):
        if not (0 <= nx < self.grid_w and 0 <= ny < self.grid_h):
            return False, 0.0, 0.0
        t1 = int(self.walkable_tier[cy, cx]); t2 = int(self.walkable_tier[ny, nx])
        if t2 == 0 or t1 == 0:
            return False, 0.0, 0.0
        if not cfg.allow_caution and (t1 == TIER_CAUTION or t2 == TIER_CAUTION):
            return False, 0.0, 0.0
        z1 = float(self.height_m[cy, cx]); z2 = float(self.height_m[ny, nx])
        if not (math.isfinite(z1) and math.isfinite(z2)):
            return False, 0.0, 0.0
        dz = z2 - z1; step = math.hypot(nx - cx, ny - cy) * self.mpp
        slope = math.degrees(math.atan2(abs(dz), max(step, 1e-6)))
        if abs(dz) > cfg.max_floor_diff_m:
            return False, dz, slope
        if slope > cfg.max_walkable_slope_deg:
            return False, dz, slope
        if dz > cfg.max_step_up_m:
            return False, dz, slope
        if -dz > cfg.max_step_drop_m:
            return False, dz, slope
        # 对角步内部要跨过两侧像素；高度必须与转角路径连续，不能从 0.5m 台阶对角“贴边跨过”
        # （单看两端 dz 只有约0.5m且坡度<32°会漏判；这里用逐像素插值校验，保证不越过陡坎/高差台）。
        if nx != cx and ny != cy:
            steps = int(max(abs(nx - cx), abs(ny - cy)))
            prev_z = z1
            for k in range(1, steps + 1):
                fx = cx + (dx_interp := (nx - cx) * k / steps)
                fy = cy + (dy_interp := (ny - cy) * k / steps)
                # 双线性插值当前像素高度（连续、保守；最近邻会让台阶变成突变）
                ix, iy = int(math.floor(fx)), int(math.floor(fy))
                tx, ty = fx - ix, fy - iy
                x2, y2 = min(ix + 1, self.grid_w - 1), min(iy + 1, self.grid_h - 1)
                z00 = float(self.height_m[iy, ix]); z10 = float(self.height_m[iy, x2])
                z01 = float(self.height_m[y2, ix]); z11 = float(self.height_m[y2, x2])
                if not all(math.isfinite(v) for v in (z00, z10, z01, z11)):
                    return False, dz, slope
                zf = (z00 * (1 - tx) + z10 * tx) * (1 - ty) + (z01 * (1 - tx) + z11 * tx) * ty
                seg = math.hypot(nx - cx, ny - cy) * self.mpp / steps
                ddz = zf - prev_z
                if ddz > cfg.max_step_up_m * 0.7 or -ddz > cfg.max_step_drop_m * 0.7:
                    return False, dz, slope
                if math.degrees(math.atan2(abs(ddz), max(seg, 1e-6))) > cfg.max_walkable_slope_deg:
                    return False, dz, slope
                prev_z = zf
        # 谨慎格自身登记坡度（粗网格坡度），防止从高置信区滑入陡坎谨慎格
        if t2 == TIER_CAUTION and math.isfinite(float(self.slope_deg[ny, nx])) and float(self.slope_deg[ny, nx]) > cfg.caution_slope_deg:
            return False, dz, slope
        # 硬阻挡在栅格里已为0；对角还要检查两个侧邻格，避免贴角穿墙/跨水
        if nx != cx and ny != cy:
            for mx, my in ((cx, ny), (nx, cy)):
                if self.walkable_tier[my, mx] == 0:
                    return False, dz, slope
                zm = float(self.height_m[my, mx])
                if not math.isfinite(zm) or abs(zm - z1) > cfg.max_floor_diff_m or abs(z2 - zm) > cfg.max_floor_diff_m:
                    return False, dz, slope
        return True, dz, slope

    def _build_neighbors(self, cfg):
        """惰性生成按 cell 的有序邻居；当前版本直接计算，保持与 cfg 一致。"""
        return None

    def _astar_grid(self, start_g, goal_candidates, cfg, bbox_pad_m=None):
        t0 = time.time()
        gx0, gy0 = start_g
        # 兼容 {cell_id: ...} 映射与 {cell_id} 集合两种传参；之前把 dict key 误当 set 元素，导致所有路径都失败。
        goals = set(goal_candidates.keys()) if isinstance(goal_candidates, dict) else set(goal_candidates)
        if bbox_pad_m is None:
            bbox_pad_m = 220.0
        pad = int(math.ceil(bbox_pad_m / self.mpp))
        gxs = [g % self.grid_w for g in goals] + [gx0]
        gys = [g // self.grid_w for g in goals] + [gy0]
        x0, x1 = max(0, min(gxs) - pad), min(self.grid_w - 1, max(gxs) + pad)
        y0, y1 = max(0, min(gys) - pad), min(self.grid_h - 1, max(gys) + pad)
        start_id = gy0 * self.grid_w + gx0
        if start_id in goals:
            return [(gx0, gy0)], 1
        g_score = {start_id: 0.0}
        parent = {}
        closed = set()
        goal_cells = [(g % self.grid_w, g // self.grid_w) for g in goals]
        def h(cx, cy):
            best = math.inf
            for tx, ty in goal_cells:
                d = math.hypot(cx - tx, cy - ty)
                if d < best:
                    best = d
            return best * self.mpp
        # 启发式保持 admissible：只乘最低基础代价 1.0，避免因加权不一致漏解。
        # 多目标时 h 取到最近目标欧氏距离；目标集合很大时先用单目标最近点即可。
        pq = [(h(gx0, gy0), 0.0, start_id)]
        expanded = 0
        neighbors = ((1, 0, 1.0), (-1, 0, 1.0), (0, 1, 1.0), (0, -1, 1.0),
                     (1, 1, 1.41421356), (1, -1, 1.41421356), (-1, 1, 1.41421356), (-1, -1, 1.41421356))
        tier = self.walkable_tier; costmap = self.cost_map; mpp = self.mpp
        while pq and expanded < cfg.max_expansions:
            _, gc, cur = heapq.heappop(pq)
            if cur in closed:
                continue
            closed.add(cur)
            expanded += 1
            if cur in goals:
                path = [cur]
                while path[-1] in parent:
                    path.append(parent[path[-1]])
                path.reverse()
                return [(c % self.grid_w, c // self.grid_w) for c in path], expanded
            cx, cy = cur % self.grid_w, cur // self.grid_w
            for dx, dy, sl in neighbors:
                nx, ny = cx + dx, cy + dy
                if nx < x0 or nx > x1 or ny < y0 or ny > y1:
                    continue
                ok, dz, slope = self._step_ok(cx, cy, nx, ny, cfg)
                if not ok:
                    continue
                nid = ny * self.grid_w + nx
                if nid in closed:
                    continue
                base = float(costmap[ny, nx])
                if not math.isfinite(base):
                    base = 99.0
                if tier[ny, nx] == TIER_CAUTION:
                    base += cfg.caution_cost
                base += 0.35 * (slope / max(cfg.max_walkable_slope_deg, 1.0)) ** 2
                ng = gc + sl * mpp * base
                if ng < g_score.get(nid, math.inf):
                    g_score[nid] = ng
                    parent[nid] = cur
                    heapq.heappush(pq, (ng + h(nx, ny), ng, nid))
        return None, expanded

    def _diag_failure(self, start_g, goal_candidates, cfg, expanded):
        if expanded >= cfg.max_expansions:
            return "search_limit_exceeded"
        # 同 region 内的失败优先报告坡度/高差；跨 region 报告不连通
        sgx, sgy = start_g
        sr = int(self.region_id[sgy, sgx])
        goals = [(g % self.grid_w, g // self.grid_w) for g in goal_candidates]
        if goals and all(int(self.region_id[gy, gx]) != sr for gx, gy in goals):
            return "disconnected_walkable_region"
        # 局部检查是否有高差>max_floor_diff的相邻格（垂直连接缺口）
        max_diff = 0.0
        for gx, gy in goals[:1]:
            # 在目标周围 3m 内找可走/硬阻挡间的最大相邻高差
            for dy in range(-4, 5):
                for dx in range(-4, 5):
                    xx, yy = gx + dx, gy + dy
                    if not self._in_bounds(xx, yy):
                        continue
                    z0 = float(self.height_m[yy, xx])
                    if not math.isfinite(z0):
                        continue
                    for ddx, ddy in ((1, 0), (0, 1)):
                        xxx, yyy = xx + ddx, yy + ddy
                        if self._in_bounds(xxx, yyy):
                            z1 = float(self.height_m[yyy, xxx])
                            if math.isfinite(z1):
                                max_diff = max(max_diff, abs(z1 - z0))
        if max_diff > cfg.max_floor_diff_m:
            return "vertical_gap_or_cliff"
        return "no_walkable_path_found"

    # ---------- 路径输出 ----------
    def _pack_path(self, raw, s_snap, t_snap, cfg, t0, expanded, risks, **extra):
        path_xyz, path_uv, profile = [], [], []
        cum = 0.0; prev = None
        tier = self.walkable_tier
        caution_n = 0
        for gx, gy in raw:
            if prev is not None:
                cum += math.hypot(gx - prev[0], gy - prev[1]) * self.mpp
            prev = (gx, gy)
            wx, wy = self.grid_to_world(gx, gy)
            hm = float(self.height_m[gy, gx])
            if int(tier[gy, gx]) == TIER_CAUTION:
                caution_n += 1
            path_xyz.append([round(wx, 1), round(wy, 1), round(hm * 100, 1)])
            path_uv.append([gx * self.ds, gy * self.ds])
            profile.append([round(cum, 2), round(hm, 2), round(float(self.clearance_m[gy, gx]), 2)])
        if caution_n:
            risks = list(risks) + [f"caution_cells:{caution_n}"]
        out = {"ok": True, "reason": "ok", "path_xyz": path_xyz, "path_uv": path_uv, "profile": profile,
               "distance_m": round(s_snap[2] + cum + (t_snap[2] if t_snap else 0.0), 2),
               "grid_distance_m": round(cum, 2),
               "snapped_start_m": round(s_snap[2], 2),
               "snapped_target_m": round(t_snap[2], 2) if t_snap else None,
               "expanded_nodes": expanded, "risks": risks, "elapsed_ms": round((time.time() - t0) * 1000, 1),
               "path_tier_counts": {"strict": sum(1 for gx, gy in raw if int(tier[gy, gx]) == TIER_STRICT),
                                    "caution": caution_n, "corridor": 0}}
        out.update(extra)
        return out

    def find_path(self, start_xyz, target_xyz, config: Optional[NavV4Config] = None, allow_portal: bool = False):
        cfg = config or self.default_config
        sx, sy, sz = map(float, start_xyz); tx, ty, tz = map(float, target_xyz)
        t0 = time.time()
        def fail(reason, **kw):
            out = {"ok": False, "reason": reason, "path_xyz": [], "path_uv": [], "profile": [], "distance_m": None,
                   "straight_3d_m": round(math.dist((sx, sy, sz), (tx, ty, tz)) / 100.0, 2),
                   "snapped_start_m": None, "snapped_target_m": None, "expanded_nodes": 0, "failure_stage": reason,
                   "risks": [reason], "path_tier_counts": {"strict": 0, "caution": 0, "corridor": 0},
                   "elapsed_ms": round((time.time() - t0) * 1000, 1)}
            out.update(kw); return out
        risks = []
        s_snap = self._snap_to_walkable_safe(sx, sy, sz, cfg, max_snap_m=None)
        if s_snap is None:
            proj = self._project_start(sx, sy, sz, cfg, max_snap_m=cfg.start_search_radius_m) if cfg.start_projection_enabled else None
            if proj is None:
                return fail("start_snap_failed", start_snap_detail=self._snap_diagnose(sx, sy, sz, cfg))
            s_snap = (proj["gx"], proj["gy"], proj["distance_m"], "projected")
            t_snap = self._snap_to_walkable_safe(tx, ty, tz, cfg)
            if t_snap is None:
                return fail("target_snap_failed", snapped_start_m=round(proj["distance_m"], 2),
                            start_projection=proj, start_snap_detail=self._snap_diagnose(sx, sy, sz, cfg),
                            target_snap_detail=self._snap_diagnose(tx, ty, tz, cfg))
            raw, expanded = self._astar_grid((s_snap[0], s_snap[1]), {t_snap[1] * self.grid_w + t_snap[0]}, cfg)
            if raw is None:
                return fail(self._diag_failure((s_snap[0], s_snap[1]), {t_snap[1] * self.grid_w + t_snap[0]}, cfg, expanded),
                            expanded_nodes=expanded, start_projection=proj, snapped_start_m=round(proj["distance_m"], 2),
                            snapped_target_m=round(t_snap[2], 2))
            risks.append(proj["risk"])
            return self._pack_path(raw, (s_snap[0], s_snap[1], proj["distance_m"], "projected"), t_snap, cfg, t0, expanded, risks,
                                   start_projection=proj, start_used_xyz_cm=[round(float(self.grid_to_world(s_snap[0], s_snap[1])[0]), 1),
                                                                               round(float(self.grid_to_world(s_snap[0], s_snap[1])[1]), 1),
                                                                               round(float(self.height_m[s_snap[1], s_snap[0]]) * 100, 1)])
        t_snap = self._snap_to_walkable_safe(tx, ty, tz, cfg)
        if t_snap is None:
            return fail("target_snap_failed", snapped_start_m=round(s_snap[2], 2),
                        start_snap_detail=self._snap_diagnose(sx, sy, sz, cfg),
                        target_snap_detail=self._snap_diagnose(tx, ty, tz, cfg))
        goal_map = {t_snap[1] * self.grid_w + t_snap[0]}
        raw, expanded = self._astar_grid((s_snap[0], s_snap[1]), goal_map, cfg)
        if raw is None:
            return fail(self._diag_failure((s_snap[0], s_snap[1]), goal_map, cfg, expanded), expanded_nodes=expanded,
                        snapped_start_m=round(s_snap[2], 2), snapped_target_m=round(t_snap[2], 2))
        return self._pack_path(raw, s_snap, t_snap, cfg, t0, expanded, risks)

    # ---------- 采集接近候选 ----------
    def _generate_approach_candidates(self, rx, ry, rz, pickup_radius_m, cfg, max_extra_m=None):
        """在资源点周围 pickup_radius+0.35m 内找可走接近格；按高差、距离、净空、谨慎层评分。"""
        rz_m = rz / 100.0
        rgx, rgy = self.world_to_grid(rx, ry)
        extra = cfg.approach_extra_m if max_extra_m is None else float(max_extra_m)
        outer = float(pickup_radius_m) + extra
        rmax = int(math.ceil(outer / self.mpp)) + 1
        xa, xb = max(0, rgx - rmax), min(self.grid_w, rgx + rmax + 1)
        ya, yb = max(0, rgy - rmax), min(self.grid_h, rgy + rmax + 1)
        sub_t = self.walkable_tier[ya:yb, xa:xb]
        sub_h = self.height_m[ya:yb, xa:xb]
        ok = (sub_t > 0) & np.isfinite(sub_h)
        if not cfg.allow_caution:
            ok &= sub_t >= TIER_STRICT
        if not ok.any():
            return []
        ys, xs = np.nonzero(ok)
        gxs = xs + xa; gys = ys + ya
        wx, wy = self.map_to_world(gxs * self.ds, gys * self.ds)
        # 使用连续像素距离（世界实际距离），避免格心量化把 1.6m 拉进 0.35m 余量
        dx = wx - rx; dy = wy - ry
        dist = np.hypot(dx, dy) / 100.0
        dz = np.abs(sub_h[ys, xs] - rz_m)
        keep = (dist <= outer + 1e-6) & (dz <= cfg.max_pickup_dz_m)
        if not keep.any():
            return []
        gxs, gys, dist, dz = gxs[keep], gys[keep], dist[keep], dz[keep]
        tiers = sub_t[ys[keep], xs[keep]]
        # 若严格候选充足，优先只用严格候选；否则把谨慎候选作为备选（风险仍会被记录）
        strict_sel = tiers == TIER_STRICT
        clr = self.clearance_m[gys, gxs]
        # 评分（越小越好）：高差优先于净空，距离优先于谨慎层
        score = 0.25 * dist + 0.55 * dz - 0.08 * np.minimum(clr, 3.0) + np.where(tiers == TIER_CAUTION, 0.45, 0.0)
        order = np.lexsort((gxs, gys, score))
        limit = int(cfg.approach_candidates_max)
        out = []
        # 先保留所有严格候选，最多 limit；再补谨慎候选（按评分）
        strict_order = [i for i in order if strict_sel[i]][:limit]
        sel = list(strict_order)
        if len(sel) < limit:
            for i in order:
                if not strict_sel[i]:
                    sel.append(i)
                    if len(sel) >= limit:
                        break
        for i in sel:
            gx, gy = int(gxs[i]), int(gys[i])
            out.append((gx, gy, float(dist[i]), float(score[i])))
        return out

    def find_collect_path(self, start_xyz, resource_xyz, pickup_radius=None, config=None, extra_blocked_points=None,
                          allow_portal=False):
        cfg = config or self.default_config
        pr = float(cfg.pickup_radius_m if pickup_radius is None else pickup_radius)
        sx, sy, sz = map(float, start_xyz); rx, ry, rz = map(float, resource_xyz)
        t0 = time.time(); straight = math.dist((sx, sy, sz), (rx, ry, rz)) / 100.0
        def fail(reason, **kw):
            out = {"ok": False, "reason": reason, "failure_stage": reason, "path_xyz": [], "path_uv": [], "profile": [],
                   "distance_m": None, "walk_distance_m": None, "straight_3d_m": round(straight, 2),
                   "snapped_start_m": None, "snapped_target_m": None, "approach_xyz": None, "candidate_count": 0,
                   "risks": [reason], "expanded_nodes": 0, "elapsed_ms": round((time.time() - t0) * 1000, 1),
                   "pickup_radius_m": round(pr, 2), "path_tier_counts": {"strict": 0, "caution": 0, "corridor": 0}}
            out.update(kw); return out
        risks = []
        s_snap = self._snap_to_walkable_safe(sx, sy, sz, cfg)
        start_projection = None
        if s_snap is None:
            if cfg.start_projection_enabled:
                start_projection = self._project_start(sx, sy, sz, cfg, max_snap_m=cfg.start_search_radius_m)
            if start_projection is None:
                return fail("start_snap_failed", start_snap_detail=self._snap_diagnose(sx, sy, sz, cfg))
            s_snap = (start_projection["gx"], start_projection["gy"], start_projection["distance_m"], "projected")
            risks.append(start_projection["risk"])
        cands = self._generate_approach_candidates(rx, ry, rz, pr, cfg)
        if not cands:
            return fail("no_walkable_approach_within_radius",
                        resource_class=self.classify_resource(rx, ry, rz)["label"],
                        resource_cell=self.get_cell_info(rx, ry),
                        snapped_start_m=round(s_snap[2], 2), start_projection=start_projection,
                        candidate_count=0)
        # 优先同 region 的候选；若同 region 无候选，则把全候选交给 A*（A* 会报告连通性）
        sr = int(self.region_id[s_snap[1], s_snap[0]])
        same = [(gx, gy, d, p) for gx, gy, d, p in cands if int(self.region_id[gy, gx]) == sr]
        use = same if same else cands
        # 多目标 A*：目标是接近候选；启发式取到最近候选距离（admissible，因基础代价>=1）
        goal_map = {gy * self.grid_w + gx: p for gx, gy, d, p in use}
        raw, expanded = self._astar_grid((s_snap[0], s_snap[1]), goal_map, cfg)
        if raw is None:
            reason = self._diag_failure((s_snap[0], s_snap[1]), goal_map, cfg, expanded)
            return fail(reason, expanded_nodes=expanded, snapped_start_m=round(s_snap[2], 2),
                        candidate_count=len(use), candidate_cells=len(cands), start_projection=start_projection)
        path_xyz, path_uv, profile = [], [], []
        cum = 0.0; prev = None; nca = 0; nst = 0
        for gx, gy in raw:
            if prev is not None:
                cum += math.hypot(gx - prev[0], gy - prev[1]) * self.mpp
            prev = (gx, gy)
            wx, wy = self.grid_to_world(gx, gy); hm = float(self.height_m[gy, gx])
            tier = int(self.walkable_tier[gy, gx])
            if tier == TIER_CAUTION:
                nca += 1
            else:
                nst += 1
            path_xyz.append([round(wx, 1), round(wy, 1), round(hm * 100, 1)])
            path_uv.append([gx * self.ds, gy * self.ds])
            profile.append([round(cum, 2), round(hm, 2), round(float(self.clearance_m[gy, gx]), 2)])
        ax, ay, az = path_xyz[-1]
        dist_res = math.hypot(ax - rx, ay - ry) / 100.0
        dz_res = abs(az / 100.0 - rz / 100.0)
        if nca:
            risks.append(f"caution_cells:{nca}")
        if dist_res > pr + 0.35 + 1e-6:
            risks.append(f"approach_outside_pickup:{dist_res:.2f}m")
        if dz_res > cfg.max_pickup_dz_m + 1e-6:
            risks.append(f"approach_dz_too_high:{dz_res:.2f}m")
        total_m = s_snap[2] + cum + max(0.0, dist_res)
        return {"ok": True, "reason": "ok", "path_xyz": path_xyz, "path_uv": path_uv, "profile": profile,
                "distance_m": round(total_m, 2), "walk_distance_m": round(total_m, 2),
                "straight_3d_m": round(straight, 2), "straight_2d_m": round(math.hypot(rx - sx, ry - sy) / 100.0, 2),
                "delta_z_m": round((rz - sz) / 100.0, 2),
                "snapped_start_m": round(s_snap[2], 2), "snapped_target_m": round(dist_res, 2),
                "approach_xyz": [round(ax, 1), round(ay, 1), round(az, 1)],
                "approach_dist_to_resource_m": round(dist_res, 2), "approach_dz_m": round(dz_res, 2),
                "candidate_count": len(use), "expanded_nodes": expanded, "risks": risks,
                "path_tier_counts": {"strict": nst, "caution": nca, "corridor": 0},
                "resource_class": self.classify_resource(rx, ry, rz), "pickup_radius_m": round(pr, 2),
                "elapsed_ms": round((time.time() - t0) * 1000, 1),
                "start_projection": start_projection,
                "start_used_xyz_cm": [round(float(self.grid_to_world(s_snap[0], s_snap[1])[0]), 1),
                                      round(float(self.grid_to_world(s_snap[0], s_snap[1])[1]), 1),
                                      round(float(self.height_m[s_snap[1], s_snap[0]]) * 100, 1)]}

    def get_best_teleport(self, resource_xyz, teleports=None, max_radius_m=100.0, pickup_radius=None,
                          config=None, allow_portal=False):
        cfg = config or self.default_config
        teleports = self.teleports if teleports is None else teleports
        rx, ry, rz = map(float, resource_xyz)
        cands = []
        for tp in teleports:
            d = math.dist((tp["x"], tp["y"], tp["z"]), (rx, ry, rz)) / 100.0
            if d <= max_radius_m + 1e-6:
                cands.append((d, tp))
        cands.sort(key=lambda x: x[0])
        results = []; best = None
        for d, tp in cands:
            res = self.find_collect_path((tp["x"], tp["y"], tp["z"]), (rx, ry, rz), pickup_radius=pickup_radius,
                                         config=cfg, allow_portal=allow_portal)
            item = {"tp_id": str(tp["id"]), "kind": tp.get("kind"), "area": tp.get("area"),
                    "landmark": tp.get("landmark"), "dist_3d_m": round(d, 2), "result": res}
            results.append(item)
            if res["ok"]:
                item["within_50m"] = d <= 50.0
                if best is None or res["distance_m"] < best["result"]["distance_m"]:
                    best = item
        return {"found": best is not None, "best": best, "total_teleports": len(teleports),
                "candidates_within_radius": len(cands), "total_evaluated": len(results), "results": results}

    # ---------- v4：像素 uv 入口 ----------
    def find_path_uv(self, start_uv, target_uv, start_z_cm=None, target_z_cm=None, config=None, allow_portal=False):
        su, sv = map(float, start_uv); tu, tv = map(float, target_uv)
        if start_z_cm is None:
            gx, gy = self.uv_to_grid(su, sv)
            start_z_cm = float(self.height_m[gy, gx]) * 100.0 if self._in_bounds(gx, gy) and math.isfinite(float(self.height_m[gy, gx])) else 0.0
        if target_z_cm is None:
            gx, gy = self.uv_to_grid(tu, tv)
            target_z_cm = float(self.height_m[gy, gx]) * 100.0 if self._in_bounds(gx, gy) and math.isfinite(float(self.height_m[gy, gx])) else 0.0
        res = self.find_path(self.xyz_from_uv(su, sv, start_z_cm), self.xyz_from_uv(tu, tv, target_z_cm), config=config, allow_portal=allow_portal)
        res["input_start_uv"] = [su, sv]; res["input_target_uv"] = [tu, tv]
        return res

    def find_collect_path_uv(self, start_uv, resource_uv, start_z_cm=None, resource_z_cm=None, pickup_radius=None, config=None):
        su, sv = map(float, start_uv); ru, rv = map(float, resource_uv)
        if start_z_cm is None:
            gx, gy = self.uv_to_grid(su, sv)
            start_z_cm = float(self.height_m[gy, gx]) * 100.0 if self._in_bounds(gx, gy) and math.isfinite(float(self.height_m[gy, gx])) else 0.0
        if resource_z_cm is None:
            gx, gy = self.uv_to_grid(ru, rv)
            resource_z_cm = float(self.height_m[gy, gx]) * 100.0 if self._in_bounds(gx, gy) and math.isfinite(float(self.height_m[gy, gx])) else 0.0
        res = self.find_collect_path(self.xyz_from_uv(su, sv, start_z_cm), self.xyz_from_uv(ru, rv, resource_z_cm),
                                     pickup_radius=pickup_radius, config=config)
        res["input_start_uv"] = [su, sv]; res["input_resource_uv"] = [ru, rv]
        return res

    # ---------- v3 兼容：显式垂直门接口（默认全部未验证/禁用） ----------
    def find_portal_route(self, start_xyz, target_xyz, cfg=None):
        """显式层间路径接口（默认禁用；只返回未验证候选，不驱动游戏）。

        返回按层候选链：{ok, verified: False, requires_action, layers:[...], edges:[...]}。
        调用方必须为每条边提供动作执行器并实机验证后才能移动；任何未验证候选都不会自动变成可行走。
        """
        cfg = cfg or self.default_config
        if not cfg.allow_vertical_layer_traversal and not cfg.allow_unverified_portals_long:
            return None
        return self._vertical_layer_route(start_xyz, target_xyz, cfg)

    def _vertical_layer_route(self, start_xyz, target_xyz, cfg):
        """构造层候选与未验证边链。层数据来自 data/vertical_layers_v4.json（不修改地表高度图）。"""
        data_path = self.data_dir / "vertical_layers_v4.json"
        if not data_path.exists():
            return None
        vl = json.loads(data_path.read_text(encoding="utf-8"))
        sx, sy, sz = map(float, start_xyz); tx, ty, tz = map(float, target_xyz)
        z_m = tz / 100.0
        # 找到目标 marker 附近的层候选节点/原始点；无匹配时返回 None
        near = []
        def dist_m(p):
            return math.hypot(float(p[0]) - tx, float(p[1]) - ty) / 100.0
        for c in vl.get("candidates", []):
            for end in ("a_xyz_cm", "b_xyz_cm"):
                p = c.get(end)
                if p and dist_m(p) <= cfg.vertical_layer_max_m and abs(float(p[2]) / 100.0 - z_m) <= 8.0:
                    near.append({"edge_id": c["id"], "end": end, "point_xyz_cm": p, "vertical_type": c.get("vertical_type"),
                                 "verified": False, "auto_executable": c.get("auto_executable"),
                                 "required_action": c.get("required_action"), "distance_to_target_m": round(dist_m(p), 2),
                                 "dz_to_target_m": round(float(p[2]) / 100.0 - z_m, 2),
                                 "note": c.get("note")})
        if not near:
            return None
        near.sort(key=lambda n: (n["distance_to_target_m"], n["dz_to_target_m"]))
        return {"ok": False, "verified": False, "requires_action": True, "reason": "vertical_candidates_unverified_not_executable",
                "note": "候选层/边只能交给动作执行器；未实机验证不得驱动角色",
                "target_xyz_cm": [tx, ty, tz],
                "candidate_edges": near[:8],
                "all_candidates_unverified": True}


def _selftest():
    nav = SilverMapNavV4()
    print("loaded v4:", nav.walkable_tier.shape, "walkable", int((nav.walkable_tier > 0).sum()))
    print("strict/caution:", int((nav.walkable_tier == TIER_STRICT).sum()), int((nav.walkable_tier == TIER_CAUTION).sum()))
    print("vertical candidates:", len(nav.stairs_raw.get("nodes", [])), len(nav.stairs_raw.get("edges", [])))


if __name__ == "__main__":
    _selftest()
