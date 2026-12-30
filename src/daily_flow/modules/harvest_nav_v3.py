"""v3 运行时寻路：分级通行、高度校准与显式垂直连接图（零 SciPy；仅 Python + NumPy）。

坐标约定（与 v2 一致）：
- 输入 start_xyz / target_xyz = UE cm (x, y, z)
- 返回 path_xyz = cm；路径 profile 距离单位 m、高度单位 m、净空单位 m
- 地图栅格 3072x2048，1 px = 0.78125 m；全图 (u,v) = 6144x4096 像素
- portal graph 节点坐标为 xyz_cm / xyz_m 双写（见 data/stairs_v3.json schema）

分级通行：
- tier=0 hard：water / airwall / 无覆盖的 building_roof / 无有限高度
- tier=1 caution：有有限高度（height_conf>=0.35、local_z_spread<=3m、slope<=28°、代理净空>=0.55m）的低置信 unknown/shadow/foliage/flowerbed/prop 及证据覆盖格
- tier=2 strict：v1∪v2 可走（slope<=32°、净空严格或 v1>=0.45m）
- tier=3 recorded_corridor：录制路线 03-09 还原的 2.5m 半径验证走廊（端点 z 插值/目标 z 校准）
"""
from __future__ import annotations
import heapq, json, math, time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterable, Optional
import numpy as np

V3_ROOT = Path(__file__).resolve().parents[3] / 'configs' / 'gather_resources' / 'AGY_三维地图与寻路研究' / 'v3'
DEFAULT_DATA_DIR = V3_ROOT / "data"

TIER_HARD, TIER_CAUTION, TIER_STRICT, TIER_CORRIDOR = 0, 1, 2, 3
TIER_NAMES = {0: "hard_blocked", 1: "caution", 2: "strict", 3: "recorded_corridor"}
_OBS_NAMES = {0: "none", 1: "unknown", 2: "water", 3: "building_roof", 4: "airwall_boundary", 5: "tree_foliage", 6: "flowerbed_hedge", 7: "bridge_railing", 8: "prop_edge_or_curb", 9: "slope_or_cliff"}


@dataclass
class NavV3Config:
    """所有物理阈值仍为暂定值；这是离线原型，未实机标定。"""
    max_step_up_m: float = 0.45          # 常规台阶/缓坡单步允许上高
    max_step_drop_m: float = 0.65        # 常规下高
    max_walkable_slope_deg: float = 32.0
    stair_slope_deg: float = 55.0        # 楼梯/坡道（显式 vertical edge）允许的等效坡角
    caution_slope_deg: float = 32.0
    max_snap_m: float = 6.0              # v2 3.5m 过严；v3 放宽到 6m（谨慎）
    max_snap_dz_m: float = 4.0           # 起终点 HUD 高度差容忍；超限走 portal / 谨慎调整
    pickup_radius_m: float = 1.6
    max_pickup_dz_m: float = 2.5
    max_floor_diff_m: float = 4.5        # 保留语义：高差>此值且无 explicit vertical edge → 不作步行
    agent_radius_m: float = 0.45
    safety_margin_m: float = 0.30
    max_expansions: int = 180000
    allow_caution: bool = True
    allow_unverified_portals_long: bool = False
    grid_preferred_max_m: float = 2500.0  # 超出则 portal graph 先找最近 portal
    caution_cost: float = 1.9
    corridor_cost: float = 1.8

    @property
    def required_clearance_m(self) -> float:
        return self.agent_radius_m + self.safety_margin_m


class FloorPortalGraph:
    """显式垂直连接图：portal node + vertical edge。"""
    def __init__(self, raw: dict, meta: dict):
        self.meta = meta
        self.nodes = {n["id"]: dict(n) for n in raw.get("nodes", [])}
        self.edges = []
        self.adj = {k: [] for k in self.nodes}
        for e in raw.get("edges", []):
            if e["a"] in self.nodes and e["b"] in self.nodes:
                self.edges.append(e)
                self.adj[e["a"]].append(e)
                self.adj[e["b"]].append(e)
        self.schema = raw.get("schema", "oksp-nav-v3-portal-graph-1")

    def geometry_edge_ok(self, e: dict, nav: "SilverMapNavV3") -> bool:
        """显式垂直边的几何校验：若 check_geometry=True，则要求两端连线采样点上没有被 water/airwall 硬阻断；
        并检查两端点本身是可走或位于显式竖井/传送门允许范围。防止伪造/错误楼梯边跨越水墙。"""
        if not e.get("check_geometry", False):
            return True
        na, nb = self.nodes[e["a"]], self.nodes[e["b"]]
        ax, ay, _ = na["xyz_cm"]; bx, by, _ = nb["xyz_cm"]
        steps = max(1, int(math.ceil(math.hypot(bx - ax, by - ay) / 30.0)))
        for s in range(steps + 1):
            t = s / steps
            x = ax + (bx - ax) * t; y = ay + (by - ay) * t
            gx, gy = nav.world_to_grid(x, y)
            if not nav._in_bounds(gx, gy):
                return False
            if int(nav.obstacle_type[gy, gx]) in (2, 4):  # water/airwall
                return False
        return True

    def _edge_allowed(self, e: dict, from_id: str, cfg: NavV3Config) -> bool:
        if e.get("geometry_rejected"):
            return False
        if e.get("verified"):
            return True
        if not cfg.allow_unverified_portals_long:
            # 原型：运行时默认不使用未验证 portal 做长距离自动规划；仅供评估/显式调用
            return False
        # 方向/门禁：direction both/up/down；有门禁字段 gated 时需 verified 才允许
        d = e.get("direction", "both")
        if d == "up" and from_id != e["a"]:
            return False
        if d == "down" and from_id != e["b"]:
            return False
        if e.get("gated") and not e.get("verified"):
            return False
        return True

    def dijkstra(self, from_ids, to_ids, cfg: Optional[NavV3Config] = None, allow_unverified: Optional[bool] = None):
        cfg = cfg or NavV3Config()
        if allow_unverified is not None:
            old = cfg.allow_unverified_portals_long
            cfg = NavV3Config(**{**cfg.__dict__, "allow_unverified_portals_long": allow_unverified})
        from_ids = set(from_ids); to_ids = set(to_ids)
        if not from_ids or not to_ids:
            return None
        dist = {i: 0.0 for i in from_ids}
        prev = {}
        pq = [(0.0, i) for i in from_ids]
        seen = set()
        while pq:
            d, u = heapq.heappop(pq)
            if u in seen: continue
            seen.add(u)
            if u in to_ids:
                path = [u]
                while path[-1] in prev:
                    path.append(prev[path[-1]])
                path.reverse()
                return {"cost": d, "node_ids": path, "edges": [prev.get(("e", x)) for x in path[1:]]}
            for e in self.adj.get(u, []):
                if not self._edge_allowed(e, u, cfg):
                    continue
                v = e["b"] if e["a"] == u else e["a"]
                nd = d + float(e.get("cost", 2.0))
                if nd < dist.get(v, math.inf):
                    dist[v] = nd
                    prev[v] = u
                    prev[("e", v)] = e
                    heapq.heappush(pq, (nd, v))
        return None


class SilverMapNavV3:
    def __init__(self, root: Optional[Path] = None, default_config: Optional[NavV3Config] = None, use_portals: bool = False):
        root = Path(root) if root else V3_ROOT
        data = root / "data"
        self.data_dir = data
        self.meta = json.loads((data / "grid_meta_v3.json").read_text(encoding="utf-8"))
        w = np.load(data / "walkable_map_v3.npz")
        h = np.load(data / "height_map_v3.npz")
        self.walkable_tier = w["walkable_tier"].astype(np.uint8)
        self.cost_map = w["cost_map"].astype(np.float32)
        self.clearance_m = w["clearance_m"].astype(np.float32)
        self.region_id = w["region_id"].astype(np.int32)
        self.corridor_route_id = w["corridor_route_id"].astype(np.int16)
        self.obstacle_type = w["obstacle_type"].astype(np.uint8)
        self.class_map = w["class_map"].astype(np.uint8)
        self.roof_override_mask = w["roof_override_mask"].astype(np.uint8)
        self.height_m = h["height_m"].astype(np.float32)
        self.slope_deg = h["slope_deg"].astype(np.float32)
        self.height_conf = h["height_conf"].astype(np.float32)
        self.local_z_spread_m = h["local_z_spread_m"].astype(np.float32)
        self.height_calibrated = h["height_calibrated"].astype(np.uint8)
        self.grid_h, self.grid_w = self.height_m.shape
        self.ds = int(self.meta["downsample"]); self.upp = float(self.meta["units_per_px"]); self.mpp = float(self.meta["grid_meters_per_px"])
        self.cu, self.cv = map(float, self.meta["center_px"]); self.cx, self.cy = map(float, self.meta["center_world"])
        self.default_config = default_config or NavV3Config()
        self.calibration = json.loads((data / "calibration_v3.json").read_text(encoding="utf-8"))
        self.routes = json.loads((data / "routes_reconstructed_v3.json").read_text(encoding="utf-8"))
        self.stairs_raw = json.loads((data / "stairs_v3.json").read_text(encoding="utf-8"))
        self.portal_graph = FloorPortalGraph(self.stairs_raw, self.meta)
        # teleports 从 v2 anchors 读（只读依赖，接入时由宿主传 teleports）
        anchors_path = root.parent / "v2" / "data" / "anchors_v2.json"
        self.teleports = json.loads(anchors_path.read_text(encoding="utf-8")).get("teleports", []) if anchors_path.exists() else []
        self._portal_cache = {}

    # ---------- 坐标 ----------
    def world_to_map(self, x, y):
        return (self.cu + (x - self.cx) / self.upp, self.cv + (y - self.cy) / self.upp)
    def map_to_world(self, u, v):
        return (self.cx + (u - self.cu) * self.upp, self.cy + (v - self.cv) * self.upp)
    def world_to_grid(self, x, y):
        u, v = self.world_to_map(x, y)
        return int(round(u / self.ds)), int(round(v / self.ds))
    def grid_to_world(self, gx, gy):
        return self.map_to_world(gx * self.ds, gy * self.ds)
    def _in_bounds(self, gx, gy):
        return 0 <= gx < self.grid_w and 0 <= gy < self.grid_h
    def grid_to_uv(self, gx, gy):
        return gx * self.ds, gy * self.ds

    # ---------- 基础查询 ----------
    def get_ground_height(self, x, y):
        gx, gy = self.world_to_grid(x, y)
        if not self._in_bounds(gx, gy):
            return {"z": None, "z_m": None, "source": "out_of_bounds"}
        hm = float(self.height_m[gy, gx])
        if not math.isfinite(hm):
            return {"z": None, "z_m": None, "source": "no_height_v3"}
        return {"z": round(hm * 100, 2), "z_m": round(hm, 2), "confidence": round(float(self.height_conf[gy, gx]), 3),
                "slope_deg": None if not math.isfinite(self.slope_deg[gy, gx]) else round(float(self.slope_deg[gy, gx]), 2),
                "nearest_anchor_m": None, "source": "road_anchor_v2_calibrated_v3", "multi_level": bool(self.meta.get("multi_level", False))}

    def get_cell_info(self, x, y):
        gx, gy = self.world_to_grid(x, y)
        if not self._in_bounds(gx, gy):
            return {"in_bounds": False, "gx": gx, "gy": gy, "height_m": None, "slope_deg": None, "cost": math.inf, "clearance_m": 0.0, "surface": "out_of_bounds", "obstacle_type": "out_of_bounds", "tier": 0, "tier_name": "hard_blocked", "region_id": 0, "corridor_route_id": 0}
        hm = float(self.height_m[gy, gx]); sl = float(self.slope_deg[gy, gx]); tier = int(self.walkable_tier[gy, gx])
        from_class = {0: "unknown", 1: "water", 2: "building_roof", 3: "road_street", 4: "plaza_open", 5: "shadow_caution", 6: "foliage_tree", 7: "flowerbed_hedge", 8: "bridge", 9: "prop_or_curb", 10: "airwall", 11: "bridge_railing"}
        return {"in_bounds": True, "gx": gx, "gy": gy, "u": gx * self.ds, "v": gy * self.ds,
                "height_m": None if not math.isfinite(hm) else round(hm, 2),
                "slope_deg": None if not math.isfinite(sl) else round(sl, 2),
                "cost": float(self.cost_map[gy, gx]), "clearance_m": round(float(self.clearance_m[gy, gx]), 2),
                "surface": from_class.get(int(self.class_map[gy, gx]), "unknown"),
                "obstacle_type": _OBS_NAMES.get(int(self.obstacle_type[gy, gx]), "unknown"),
                "height_conf": round(float(self.height_conf[gy, gx]), 3),
                "local_z_spread_m": None if not math.isfinite(self.local_z_spread_m[gy, gx]) else round(float(self.local_z_spread_m[gy, gx]), 2),
                "tier": tier, "tier_name": TIER_NAMES.get(tier, "unknown"),
                "region_id": int(self.region_id[gy, gx]), "corridor_route_id": int(self.corridor_route_id[gy, gx]),
                "roof_overridden": bool(self.roof_override_mask[gy, gx]), "height_calibrated": bool(self.height_calibrated[gy, gx])}

    def is_walkable(self, x, y, z=None, config: Optional[NavV3Config] = None):
        cfg = config or self.default_config
        info = self.get_cell_info(x, y)
        if not info["in_bounds"]: return {**info, "walkable": False, "reason": "out_of_bounds"}
        if info["tier"] == TIER_HARD:
            if info["height_m"] is None: return {**info, "walkable": False, "reason": "height_data_missing"}
            return {**info, "walkable": False, "reason": f"blocked_by_{info['obstacle_type']}"}
        if info["slope_deg"] is not None and info["slope_deg"] > cfg.max_walkable_slope_deg:
            return {**info, "walkable": False, "reason": "slope_too_steep"}
        if info["tier"] == TIER_CAUTION and not cfg.allow_caution:
            return {**info, "walkable": False, "reason": "caution_disallowed"}
        return {**info, "walkable": True, "reason": "ok_strict" if info["tier"] == 2 else ("ok_corridor" if info["tier"] == 3 else "ok_caution")}

    # ---------- 资源楼层分类（不直接作为硬失败） ----------
    def classify_resource(self, x, y, z):
        gh = self.get_ground_height(x, y)
        if gh["z_m"] is None:
            return {"label": "unknown", "z_m": round(z / 100, 2), "z_ground_m": None, "dz_m": None, "confidence": "low", "reason": "no_height_v3"}
        dz = z / 100.0 - gh["z_m"]
        if dz < -6.0:
            label = "underground"
        elif dz > 8.0:
            label = "roof" if dz >= 14.0 else "natural_high_ground"
        else:
            label = "ground"
        return {"label": label, "z_m": round(z / 100, 2), "z_ground_m": gh["z_m"], "dz_m": round(dz, 2),
                "confidence": "high" if abs(dz) <= 2.0 else "medium", "reason": f"z_vs_ground_dz={dz:+.1f}m"}

    def find_portal_route(self, start_xyz, target_xyz, cfg=None):
        """显式 vertical graph 路线：返回 portal 节点序列（仅当 allow_unverified_portals_long 或 verified 时）。"""
        cfg = cfg or self.default_config
        # 几何校验：跨 water/airwall 的带 check_geometry 的边禁用
        for e in self.portal_graph.edges:
            if e.get("check_geometry") and not self.portal_graph.geometry_edge_ok(e, self):
                e["geometry_rejected"] = True
        sgx, sgy = self.world_to_grid(start_xyz[0], start_xyz[1]); tgx, tgy = self.world_to_grid(target_xyz[0], target_xyz[1])
        def nearest_nodes(x, y, z_cm, max_m=60.0, k=1):
            out = []
            for nid, n in self.portal_graph.nodes.items():
                nx, ny, nz = n["xyz_cm"]
                d = math.hypot((nx - x) / 100.0, (ny - y) / 100.0)
                if d <= max_m:
                    # 同层优先：z 差每 1m 视作 0.5m 额外距离，避免起点匹配到高台节点造成 0 边平凡路径
                    out.append((d + 0.5 * abs(nz - z_cm) / 100.0, nid, n))
            return [x[1] for x in sorted(out, key=lambda t: t[0])[:k]]
        from_ids = nearest_nodes(start_xyz[0], start_xyz[1], start_xyz[2]); to_ids = nearest_nodes(target_xyz[0], target_xyz[1], target_xyz[2])
        if not from_ids or not to_ids: return None
        return self.portal_graph.dijkstra(from_ids, to_ids, cfg)

    # ---------- 吸附 ----------
    def _snap_to_walkable_safe(self, x, y, z_cm=None, cfg=None, allow_corridor=True, allow_caution=True):
        cfg = cfg or self.default_config
        gx0, gy0 = self.world_to_grid(x, y)
        if not self._in_bounds(gx0, gy0): return None
        max_r = int(math.ceil(cfg.max_snap_m / self.mpp))
        xa, xb = max(0, gx0 - max_r), min(self.grid_w, gx0 + max_r + 1)
        ya, yb = max(0, gy0 - max_r), min(self.grid_h, gy0 + max_r + 1)
        X = np.arange(xa, xb); Y = np.arange(ya, yb)
        XX, YY = np.meshgrid(X, Y)
        ok = self.walkable_tier[ya:yb, xa:xb] > 0
        if not allow_caution: ok &= self.walkable_tier[ya:yb, xa:xb] >= TIER_STRICT
        if not allow_corridor: ok &= self.walkable_tier[ya:yb, xa:xb] != TIER_CORRIDOR
        hm = self.height_m[ya:yb, xa:xb]
        ok &= np.isfinite(hm)
        d2 = (XX - gx0) ** 2 + (YY - gy0) ** 2
        d2 = np.where(ok, d2, np.inf)
        order = np.argsort(d2.ravel())
        best = None
        for idx in order[:96]:
            if not math.isfinite(float(d2.ravel()[idx])): break
            dm = math.sqrt(float(d2.ravel()[idx])) * self.mpp
            if dm > cfg.max_snap_m: break
            cx, cy = int(XX.ravel()[idx]), int(YY.ravel()[idx])
            if z_cm is not None:
                # 可走地面/录制走廊不能证明玩家与该格同层；跨层须另有已验证入口。
                dz = abs(z_cm / 100.0 - float(self.height_m[cy, cx]))
                if not math.isfinite(dz) or dz > min(cfg.max_snap_dz_m, cfg.max_floor_diff_m):
                    continue
            # 对角/轴连接检查：从原点到候选做栅格线，不能穿越 water/airwall；若穿过，降低净化
            # 用简单的直线采样（每 mpp/2）
            steps = max(1, int(math.ceil(math.hypot(cx - gx0, cy - gy0) * 2)))
            wall = False
            for s in range(1, steps + 1):
                px = int(round(gx0 + (cx - gx0) * s / steps)); py = int(round(gy0 + (cy - gy0) * s / steps))
                if self.obstacle_type[py, px] in (2, 4):  # water/airwall
                    wall = True; break
            if wall: continue
            best = (cx, cy, dm, "snapped"); break
        return best

    # ---------- A* ----------
    def _step_ok(self, cx, cy, nx, ny, cfg):
        if not (0 <= nx < self.grid_w and 0 <= ny < self.grid_h): return False, 0.0, 0.0
        t1 = int(self.walkable_tier[cy, cx]); t2 = int(self.walkable_tier[ny, nx])
        if t2 == 0 or t1 == 0: return False, 0.0, 0.0
        z1 = float(self.height_m[cy, cx]); z2 = float(self.height_m[ny, nx])
        if not (math.isfinite(z1) and math.isfinite(z2)): return False, 0.0, 0.0
        dz = z2 - z1; step = math.hypot(nx - cx, ny - cy) * self.mpp
        slope = math.degrees(math.atan2(abs(dz), max(step, 1e-6)))
        # 录制验证走廊 / 显式楼梯带（tier3）内的相邻格高度已按路线弧长或楼梯坡度线性插值；
        # 不因离散栅格的单步 dz 误杀（仍要求 |dz| <= max_floor_diff，防止真的跨楼层/断崖）。
        if t1 == TIER_CORRIDOR and t2 == TIER_CORRIDOR:
            if abs(dz) > cfg.max_floor_diff_m:
                return False, dz, slope
            return True, dz, slope
        # 楼梯/陡坡只通过 explicit portal edge；栅格间只允许 max_step/max_slope
        if abs(dz) > cfg.max_floor_diff_m: return False, dz, slope
        if dz > cfg.max_step_up_m and slope > cfg.max_walkable_slope_deg: return False, dz, slope
        if -dz > cfg.max_step_drop_m and slope > cfg.max_walkable_slope_deg: return False, dz, slope
        if slope > cfg.max_walkable_slope_deg: return False, dz, slope
        # 谨慎格静态坡度检查
        if t2 == TIER_CAUTION and float(self.slope_deg[ny, nx]) > cfg.caution_slope_deg: return False, dz, slope
        # 对角防穿墙：两侧正交邻格 tier>0 且高度/坡度连续
        if nx != cx and ny != cy:
            for mx, my in ((cx, ny), (nx, cy)):
                if self.walkable_tier[my, mx] == 0: return False, dz, slope
                zm = float(self.height_m[my, mx])
                if not math.isfinite(zm) or abs(zm - z1) > cfg.max_floor_diff_m or abs(z2 - zm) > cfg.max_floor_diff_m:
                    return False, dz, slope
        return True, dz, slope

    def _astar_grid(self, start_g, goal_candidates, cfg, dyn_cost=None, bbox_pad=None):
        """多目标 A*；goal_candidates = {cell_id: penalty}。返回 (path, expanded)。"""
        t0 = time.time()
        gx0, gy0 = start_g
        goals = set(goal_candidates)
        # bounds：限制到起止 bbox 外扩 180m，避免长任务全图扩展
        if bbox_pad is None: bbox_pad = int(180.0 / self.mpp)
        gxs = [g % self.grid_w for g in goals] + [gx0]
        gys = [g // self.grid_w for g in goals] + [gy0]
        x0, x1 = max(0, min(gxs) - bbox_pad), min(self.grid_w - 1, max(gxs) + bbox_pad)
        y0, y1 = max(0, min(gys) - bbox_pad), min(self.grid_h - 1, max(gys) + bbox_pad)
        start_id = gy0 * self.grid_w + gx0
        g_score = {start_id: 0.0}
        parent = {}
        closed = set()
        # heuristic: 到最近 goal 的欧氏距离（m）
        goal_cells = [(g % self.grid_w, g // self.grid_w) for g in goals]
        def h(cx, cy):
            return min(math.hypot(cx - tx, cy - ty) for tx, ty in goal_cells) * self.mpp
        pq = [(h(gx0, gy0), 0.0, start_id)]
        expanded = 0
        neighbors = ((1,0,1.0),(-1,0,1.0),(0,1,1.0),(0,-1,1.0),(1,1,1.4142),(1,-1,1.4142),(-1,1,1.4142),(-1,-1,1.4142))
        while pq and expanded < cfg.max_expansions:
            _, gc, cur = heapq.heappop(pq)
            if cur in closed: continue
            closed.add(cur); expanded += 1
            if cur in goals:
                path = [cur]
                while path[-1] in parent: path.append(parent[path[-1]])
                path.reverse()
                coords = [(c % self.grid_w, c // self.grid_w) for c in path]
                return coords, expanded
            cx, cy = cur % self.grid_w, cur // self.grid_w
            for dx, dy, sl in neighbors:
                nx, ny = cx + dx, cy + dy
                if nx < x0 or nx > x1 or ny < y0 or ny > y1: continue
                ok, dz, slope = self._step_ok(cx, cy, nx, ny, cfg)
                if not ok: continue
                nid = ny * self.grid_w + nx
                if nid in closed: continue
                t2 = int(self.walkable_tier[ny, nx])
                base = self.cost_map[ny, nx]
                if t2 == TIER_CAUTION: base += cfg.caution_cost
                elif t2 == TIER_CORRIDOR: base += cfg.corridor_cost
                base += 0.5 * (slope / max(cfg.max_walkable_slope_deg, 1.0)) ** 2
                if dyn_cost is not None: base += float(dyn_cost[ny, nx])
                ng = gc + sl * self.mpp * base
                if ng < g_score.get(nid, math.inf):
                    g_score[nid] = ng; parent[nid] = cur
                    heapq.heappush(pq, (ng + h(nx, ny), ng, nid))
        return None, expanded

    def find_path(self, start_xyz, target_xyz, config: Optional[NavV3Config] = None, allow_portal: bool = False):
        cfg = config or self.default_config
        sx, sy, sz = map(float, start_xyz); tx, ty, tz = map(float, target_xyz)
        t0 = time.time()
        def fail(reason, **kw):
            out = {"ok": False, "reason": reason, "path_xyz": [], "path_uv": [], "profile": [], "distance_m": None, "snapped_start_m": None, "snapped_target_m": None, "expanded_nodes": 0, "failure_stage": reason, "risks": [reason], "elapsed_ms": round((time.time() - t0) * 1000, 1)}
            out.update(kw); return out
        s_snap = self._snap_to_walkable_safe(sx, sy, sz, cfg)
        if s_snap is None: return fail("start_snap_failed", start_snap_detail=self._snap_diagnose(sx, sy, sz, cfg))
        t_snap = self._snap_to_walkable_safe(tx, ty, tz, cfg)
        if t_snap is None:
            if allow_portal:
                pg = self.find_portal_route((sx, sy, sz), (tx, ty, tz), cfg)
                if pg: return {"ok": True, "reason": "portal_graph_ok", "stage": "portal", "portal": pg, "path_xyz": [list(start_xyz), list(target_xyz)], "distance_m": round(math.dist(start_xyz, target_xyz) / 100.0, 2), "risks": ["unverified_portal_candidate"], "snapped_start_m": round(s_snap[2], 2), "snapped_target_m": None, "expanded_nodes": 0, "elapsed_ms": round((time.time() - t0) * 1000, 1)}
            return fail("target_snap_failed", target_snap_detail=self._snap_diagnose(tx, ty, tz, cfg))
        sgx, sgy = s_snap[0], s_snap[1]; tgx, tgy = t_snap[0], t_snap[1]
        sr = int(self.region_id[sgy, sgx]); tr = int(self.region_id[tgy, tgx])
        # region 仅严格快速检查：若不同且不允许 portal，返回 disconnected 信息（原型直接走二段 A* 也很快会失败）
        if sr != 0 and tr != 0 and sr != tr:
            if allow_portal:
                pg = self.find_portal_route((sx, sy, sz), (tx, ty, tz), cfg)
                if pg: return {"ok": True, "reason": "portal_graph_ok", "stage": "portal", "portal": pg, "path_xyz": [list(start_xyz), list(target_xyz)], "distance_m": round(math.dist(start_xyz, target_xyz) / 100.0, 2), "snapped_start_m": round(s_snap[2], 2), "snapped_target_m": round(t_snap[2], 2), "expanded_nodes": 0, "risks": ["unverified_portal_candidate"], "elapsed_ms": round((time.time() - t0) * 1000, 1)}
            return fail("disconnected_walkable_region", snapped_start_m=round(s_snap[2], 2), snapped_target_m=round(t_snap[2], 2), source_tier=int(self.walkable_tier[sgy, sgx]), target_tier=int(self.walkable_tier[tgy, tx if False else tgx]))
        goal_map = {tgy * self.grid_w + tgx: 0.0}
        raw, expanded = self._astar_grid((sgx, sgy), goal_map, cfg)
        if raw is None:
            if allow_portal:
                pg = self.find_portal_route((sx, sy, sz), (tx, ty, tz), cfg)
                if pg: return {"ok": True, "reason": "portal_graph_ok", "stage": "portal", "portal": pg, "path_xyz": [list(start_xyz), list(target_xyz)], "distance_m": round(math.dist(start_xyz, target_xyz) / 100.0, 2), "risks": ["unverified_portal_candidate"], "snapped_start_m": round(s_snap[2], 2), "snapped_target_m": round(t_snap[2], 2), "expanded_nodes": expanded, "elapsed_ms": round((time.time() - t0) * 1000, 1)}
            return fail("no_walkable_path_found" if expanded < cfg.max_expansions else "search_limit_exceeded", expanded_nodes=expanded)
        # 路径抽稀：直线段在每个格仍满足 _step_ok（复用 v2 思路简化为逐格检查，不做大跳过以避免穿墙）
        path_g = raw
        path_xyz = []; path_uv = []; profile = []
        cum = 0.0; prev = None
        for gx, gy in path_g:
            if prev is not None: cum += math.hypot(gx - prev[0], gy - prev[1]) * self.mpp
            prev = (gx, gy)
            wx, wy = self.grid_to_world(gx, gy); hm = float(self.height_m[gy, gx])
            path_xyz.append([round(wx, 1), round(wy, 1), round(hm * 100, 1) if math.isfinite(hm) else round(sz, 1)])
            path_uv.append([gx * self.ds, gy * self.ds])
            profile.append([round(cum, 2), round(hm, 2) if math.isfinite(hm) else None, round(float(self.clearance_m[gy, gx]), 2)])
        walk = s_snap[2] + cum + t_snap[2]
        return {"ok": True, "reason": "ok", "path_xyz": path_xyz, "path_uv": path_uv, "profile": profile, "distance_m": round(walk, 2), "grid_distance_m": round(cum, 2), "snapped_start_m": round(s_snap[2], 2), "snapped_target_m": round(t_snap[2], 2), "expanded_nodes": expanded, "risks": ([f"caution_cells:{int(np.sum(self.walkable_tier[np.array([g[1] for g in path_g]), np.array([g[0] for g in path_g])] == TIER_CAUTION))}"] if any(self.walkable_tier[gy, gx] == TIER_CAUTION for gx, gy in path_g) else []), "elapsed_ms": round((time.time() - t0) * 1000, 1)}

    def _snap_diagnose(self, x, y, z_cm, cfg):
        gx, gy = self.world_to_grid(x, y)
        if not self._in_bounds(gx, gy): return {"in_bounds": False}
        info = self.get_cell_info(x, y)
        out = {"cell_height_m": info["height_m"], "tier": info["tier"], "obstacle_type": info["obstacle_type"], "dz_to_height_m": None if info["height_m"] is None else round(z_cm / 100.0 - info["height_m"], 2)}
        # 找最近合法格（不限制高度差）
        best = None
        for r in (1, 2, 4, 8, 16):
            ok = self.walkable_tier[max(0, gy-r):gy+r+1, max(0, gx-r):gx+r+1] > 0
            if ok.any():
                best = {"search_radius_px": r, "search_radius_m": round(r * self.mpp, 2), "count": int(ok.sum())}
                break
        out["nearest_any_tier_radius"] = best
        return out

    # ---------- 采集接近点 ----------
    def _generate_approach_candidates(self, rx, ry, rz, pickup_radius_m, cfg):
        rz_m = rz / 100.0
        rgx, rgy = self.world_to_grid(rx, ry)
        cands = {}
        radii = sorted(set([0.0, 0.5, 1.0, pickup_radius_m * 0.5, pickup_radius_m, pickup_radius_m + 0.3]))
        n_ang = 24
        for rad in radii:
            n = 1 if rad == 0 else n_ang
            for k in range(n):
                a = 2 * math.pi * k / n
                wx = rx + math.cos(a) * rad * 100.0; wy = ry + math.sin(a) * rad * 100.0
                gx, gy = self.world_to_grid(wx, wy)
                if not self._in_bounds(gx, gy) or (gx, gy) in cands: continue
                if float(self.walkable_tier[gy, gx]) == 0: continue
                zh = float(self.height_m[gy, gx])
                if not math.isfinite(zh) or abs(zh - rz_m) > cfg.max_pickup_dz_m: continue
                if rad > pickup_radius_m + 0.35 and rad > 0: continue
                dist_res = math.hypot(wx - rx, wy - ry) / 100.0
                if dist_res > pickup_radius_m + 0.35: continue
                score = 0.25 * dist_res - 0.12 * min(float(self.clearance_m[gy, gx]), 3.0) + (0.3 if self.walkable_tier[gy, gx] == TIER_CAUTION else 0.0)
                cands[(gx, gy)] = (dist_res, score)
        return [(gx, gy, d, p) for (gx, gy), (d, p) in cands.items()]

    def find_collect_path(self, start_xyz, resource_xyz, pickup_radius=None, config=None, extra_blocked_points=None, allow_portal=False):
        cfg = config or self.default_config
        pr = float(cfg.pickup_radius_m if pickup_radius is None else pickup_radius)
        sx, sy, sz = map(float, start_xyz); rx, ry, rz = map(float, resource_xyz)
        t0 = time.time(); straight = math.dist((sx, sy, sz), (rx, ry, rz)) / 100.0
        def fail(reason, **kw):
            out = {"ok": False, "reason": reason, "failure_stage": reason, "path_xyz": [], "path_uv": [], "profile": [], "distance_m": None, "straight_3d_m": round(straight, 2), "snapped_start_m": None, "snapped_target_m": None, "approach_xyz": None, "candidate_count": 0, "risks": [reason], "expanded_nodes": 0, "elapsed_ms": round((time.time() - t0) * 1000, 1), "pickup_radius_m": round(pr, 2)}
            out.update(kw); return out
        # floor label 只做信息，不直接拒绝；先看是否有同层/谨慎可走路径
        s_cfg = NavV3Config(**{**cfg.__dict__, "max_snap_dz_m": cfg.max_snap_dz_m})
        s_snap = self._snap_to_walkable_safe(sx, sy, sz, s_cfg)
        if s_snap is None:
            if allow_portal:
                pg = self.find_portal_route((sx, sy, sz), (rx, ry, rz), cfg)
                if pg: return {"ok": True, "reason": "portal_graph_ok", "stage": "portal", "portal": pg, "path_xyz": [list(start_xyz), list(resource_xyz)], "distance_m": round(straight, 2), "straight_3d_m": round(straight, 2), "risks": ["unverified_portal_candidate"], "snapped_start_m": None, "snapped_target_m": None, "expanded_nodes": 0, "elapsed_ms": round((time.time() - t0) * 1000, 1)}
            return fail("start_snap_failed", start_snap_detail=self._snap_diagnose(sx, sy, sz, cfg))
        cands = self._generate_approach_candidates(rx, ry, rz, pr, cfg)
        if not cands:
            return fail("no_walkable_approach_within_radius", resource_class=self.classify_resource(rx, ry, rz)["label"], resource_cell=self.get_cell_info(rx, ry))
        # 候选优先同 region，其次谨慎；若都不行但允许 portal 就走 portal（由调用方控制）
        sr = int(self.region_id[s_snap[1], s_snap[0]])
        same = [(gx, gy, d, p) for gx, gy, d, p in cands if int(self.region_id[gy, gx]) == sr]
        use = same if same else cands
        goal_map = {gy * self.grid_w + gx: p for gx, gy, d, p in use}
        raw, expanded = self._astar_grid((s_snap[0], s_snap[1]), goal_map, cfg)
        if raw is None:
            if allow_portal:
                pg = self.find_portal_route((sx, sy, sz), (rx, ry, rz), cfg)
                if pg: return {"ok": True, "reason": "portal_graph_ok", "stage": "portal", "portal": pg, "path_xyz": [list(start_xyz), list(resource_xyz)], "distance_m": round(straight, 2), "straight_3d_m": round(straight, 2), "risks": ["unverified_portal_candidate"], "snapped_start_m": round(s_snap[2], 2), "snapped_target_m": None, "expanded_nodes": expanded, "elapsed_ms": round((time.time() - t0) * 1000, 1)}
            return fail("no_walkable_path_found" if expanded < cfg.max_expansions else "search_limit_exceeded", expanded_nodes=expanded, snapped_start_m=round(s_snap[2], 2), candidate_count=len(use), candidate_cells=len(cands))
        path_xyz = []; path_uv = []; profile = []; cum = 0.0; prev = None
        for gx, gy in raw:
            if prev is not None: cum += math.hypot(gx - prev[0], gy - prev[1]) * self.mpp
            prev = (gx, gy)
            wx, wy = self.grid_to_world(gx, gy); hm = float(self.height_m[gy, gx])
            path_xyz.append([round(wx, 1), round(wy, 1), round(hm * 100, 1)])
            path_uv.append([gx * self.ds, gy * self.ds])
            profile.append([round(cum, 2), round(hm, 2), round(float(self.clearance_m[gy, gx]), 2)])
        ax, ay, az = path_xyz[-1]
        dist_res = math.hypot(ax - rx, ay - ry) / 100.0
        tiers_path = [int(self.walkable_tier[gy, gx]) for gx, gy in raw]
        risks = []
        nca = tiers_path.count(TIER_CAUTION); nco = tiers_path.count(TIER_CORRIDOR)
        if nca: risks.append(f"caution_cells:{nca}")
        if nco: risks.append(f"recorded_corridor_cells:{nco}")
        if dist_res > pr + 0.35: risks.append(f"approach_outside_pickup:{dist_res:.2f}m")
        total_m = s_snap[2] + cum + max(0.0, dist_res)
        return {"ok": True, "reason": "ok", "path_xyz": path_xyz, "path_uv": path_uv, "profile": profile, "distance_m": round(total_m, 2), "walk_distance_m": round(total_m, 2), "straight_3d_m": round(straight, 2), "straight_2d_m": round(math.hypot(rx - sx, ry - sy) / 100.0, 2), "delta_z_m": round((rz - sz) / 100.0, 2), "snapped_start_m": round(s_snap[2], 2), "snapped_target_m": None, "approach_xyz": [round(ax, 1), round(ay, 1), round(az, 1)], "approach_dist_to_resource_m": round(dist_res, 2), "candidate_count": len(use), "expanded_nodes": expanded, "risks": risks, "path_tier_counts": {"strict": tiers_path.count(TIER_STRICT), "caution": nca, "corridor": nco}, "resource_class": self.classify_resource(rx, ry, rz), "pickup_radius_m": round(pr, 2), "elapsed_ms": round((time.time() - t0) * 1000, 1)}

    def get_best_teleport(self, resource_xyz, teleports=None, max_radius_m=100.0, pickup_radius=None, config=None, allow_portal=False):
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
            res = self.find_collect_path((tp["x"], tp["y"], tp["z"]), (rx, ry, rz), pickup_radius=pickup_radius, config=cfg, allow_portal=allow_portal)
            item = {"tp_id": str(tp["id"]), "kind": tp.get("kind"), "area": tp.get("area"), "landmark": tp.get("landmark"), "dist_3d_m": round(d, 2), "result": res}
            results.append(item)
            if res["ok"]:
                item["within_50m"] = d <= 50.0
                if best is None or res["distance_m"] < best["result"]["distance_m"]:
                    best = item
        return {"found": best is not None, "best": best, "total_teleports": len(teleports), "candidates_within_radius": len(cands), "total_evaluated": len(results), "results": results}


def _selftest():
    nav = SilverMapNavV3()
    print("loaded v3:", nav.walkable_tier.shape, "walkable", int((nav.walkable_tier > 0).sum()))
    print("portal nodes/edges:", len(nav.portal_graph.nodes), len(nav.portal_graph.edges))


if __name__ == "__main__":
    _selftest()
