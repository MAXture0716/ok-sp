"""大世界路线与地图定位资源的兼容性判定、移动门禁与参考点核对（#389）。"""
from dataclasses import dataclass
from math import hypot
import statistics

from src.daily_flow.modules.exploration.resource_schema import (
    COORD_SYSTEM_MAP_PX,
    GROUND_FLOOR,
    RESOURCE_REF_FIELDS,
    LoadedMapResource,
    RegionSpec,
    ResourceError,
    ResourceReference,
    _invalidate_tracker,
)
from src.daily_flow.modules.exploration.route import (
    MapResourceRef,
    Route,
    RouteError,
    diagnose_route,
    route_from_dict,
)


@dataclass(frozen=True)
class CompatibilityReport:
    """路线与当前已加载地图资源的兼容性及移动门禁判定结果。

    各判定维度相互独立：
    - compatible / resource_compatible: 资源引用与当前已加载地图资源是否兼容
    - can_view_route: 是否具备可解析并预览的路线本体
    - route_valid: 路线是否结构完整、连续无断口且坐标落在目标分区范围内
    - region_verified: 目标分区在当前地图资源中是否已实测核验标为支持
    - can_move: 是否允许移动（必须同时满足 resource_compatible、region_verified 与 route_valid）
    """
    compatible: bool
    can_move: bool
    can_view_route: bool
    code: str
    message: str
    fix_hint: str
    active_resource_id: str | None = None
    active_coord_version: str | None = None
    resource_compatible: bool = False
    route_valid: bool = False
    region_verified: bool = False


def _route_diag_hint(code: str) -> str:
    hints = {
        'empty_route': '请先在路线编辑器中录制至少一段连续有效的轨迹段后再核对。',
        'segment_too_short': '请重录点数不足的轨迹段，确保每段至少包含 2 个有效采样点。',
        'segment_interrupted': '请在路线编辑器中重录发生定位中断的轨迹段，消除断口。',
        'start_disconnected': '请调整起点或重录首段轨迹，使起点与首段连续衔接。',
        'internal_gap': '轨迹段内部存在超步长或跨轮次跳变缺口，请重录该段轨迹。',
        'segment_disconnected': '相邻轨迹段之间存在缺口，请在路线编辑器中重录以补齐衔接。',
        'schema_version': '请使用当前支持的路线格式版本重新保存或转换路线文件。',
        'floor_unsupported': '首版仅支持地面层路线，请确认路线楼层为 ground。',
        'coord_system': '请使用统一 map_px 坐标系的路线文件。',
    }
    return hints.get(code, '请在路线编辑器中修复路线诊断错误后再试。')


def _evaluate_route_structure(route: Route) -> tuple[bool, tuple[str, str, str] | None]:
    """复核路线自身格式、轨迹段与连续性（复用 #388 route.diagnose_route）。"""
    errors = [diag for diag in diagnose_route(route) if diag.severity == 'error']
    if not errors:
        return True, None
    first = errors[0]
    return False, (first.code, first.message, _route_diag_hint(first.code))


def _check_route_points_in_region(
    route: Route,
    loaded: LoadedMapResource,
    region: RegionSpec,
) -> tuple[str, str, str] | None:
    """确认路线起点与所有轨迹点均落在当前地图资源网格和目标分区覆盖范围内。"""
    region_tiles = set(region.tile_ids)
    coords = [('起点', route.start.u, route.start.v)]
    for seg in route.segments:
        label = seg.name or seg.segment_id
        for pt in seg.points:
            coords.append((f'轨迹段 {label}', pt.u, pt.v))
    for where, u, v in coords:
        hit = loaded.grid.map_to_tile(u, v)
        if hit is None:
            return (
                'route_out_of_region',
                f'{where} 坐标 ({u:.1f}, {v:.1f}) 超出当前地图资源边界，禁止自动移动',
                '请核对路线引用的地图资源版本与区域，避免跨图或错版本移动。',
            )
        tile_id = loaded.grid.tiles[hit[:2]]
        if tile_id not in region_tiles:
            return (
                'route_out_of_region',
                f'{where} 坐标 ({u:.1f}, {v:.1f}) 不在分区 {region.name}（{region.region_id}）覆盖范围内，禁止自动移动',
                '请确认路线所属分区与当前地图资源分区配置一致。',
            )
    return None


def _inspect_route_payload(
    reference: ResourceReference | MapResourceRef | Route | dict,
) -> tuple[Route | None, bool, bool, tuple[str, str, str] | None]:
    """分离解析路线本体，返回 (parsed_route, can_view_route, route_valid, route_issue)。"""
    missing_issue = (
        'missing_route',
        '仅提供地图资源引用，缺少有效路线段，禁止自动移动',
        '请提供包含完整起点与连续有效轨迹段的路线文件后再核对是否允许移动。',
    )
    if isinstance(reference, (ResourceReference, MapResourceRef)):
        return None, False, False, missing_issue
    if isinstance(reference, Route):
        route_valid, route_issue = _evaluate_route_structure(reference)
        return reference, True, route_valid, route_issue
    if not isinstance(reference, dict):
        return None, False, False, missing_issue

    keys = set(reference.keys())
    if keys <= RESOURCE_REF_FIELDS:
        return None, False, False, missing_issue

    # 仅带 schema_version / resource 等引用包装、完全缺少路线主体字段（start / segments）
    has_body_fields = bool(keys & {'segments', 'start', 'stops', 'route_id', 'name'})
    if not has_body_fields:
        if 'schema_version' in reference:
            ver = reference.get('schema_version')
            if isinstance(ver, bool) or not isinstance(ver, int) or ver != 1:
                return None, False, False, (
                    'route_version',
                    f'路线格式版本不受支持：{ver}',
                    '请更新软件或将路线转换为当前受支持的格式版本。',
                )
        # 仍走禁键校验，确保夹带进度或原始键鼠字段时明确按 route_invalid 拒绝
        try:
            route_from_dict(reference)
        except RouteError as err:
            if '进度' in str(err) or '键鼠' in str(err) or '底图' in str(err):
                return None, False, False, ('route_invalid', f'路线结构无效：{err}', '请移除禁止字段后重新导出路线。')
        return None, False, False, missing_issue

    try:
        parsed = route_from_dict(reference)
    except RouteError as err:
        code_map = {'version': 'route_version', 'unsafe': 'unsafe'}
        code = code_map.get(err.code, 'route_invalid')
        return None, False, False, (
            code,
            f'路线结构无效：{err}',
            '路线文件损坏或缺少必要字段，无法预览或移动，请检查并在路线编辑器中重新保存。',
        )
    route_valid, route_issue = _evaluate_route_structure(parsed)
    return parsed, True, route_valid, route_issue


def _check_reference_against_loaded(
    ref: ResourceReference,
    loaded: LoadedMapResource | None,
    *,
    error: ResourceError | None = None,
    require_supported_region: bool = True,
) -> tuple[bool, bool, str, str, str, str | None, str | None]:
    """统一验证顺序核对资源引用与本机资源，返回 (resource_ok, region_verified, code, msg, hint, active_id, active_ver)。"""
    if loaded is None:
        if error is not None:
            return (
                False,
                False,
                error.code,
                str(error),
                error.fix_hint or '请检查并重新导入有效的地图定位资源。',
                None,
                None,
            )
        return (
            False,
            False,
            'missing',
            '本机尚未安装地图定位资源，无法执行大世界定位或移动',
            '路线基础信息仍可查看；如需定位，请按 docs/map-resources.md 准备并导入地图资源包。',
            None,
            None,
        )

    m = loaded.manifest
    if ref.floor != GROUND_FLOOR or m.floor != GROUND_FLOOR:
        return (
            False,
            False,
            'floor',
            f'楼层不兼容：路线要求 {ref.floor}，当前地图资源为 {m.floor}（首版仅支持 {GROUND_FLOOR}）',
            '请确认路线和地图资源均属于地面层。',
            m.resource_id,
            m.coord_version,
        )
    if ref.coord_system != COORD_SYSTEM_MAP_PX or m.coord_system != COORD_SYSTEM_MAP_PX:
        return (
            False,
            False,
            'version',
            f'坐标系不兼容：路线为 {ref.coord_system}，地图资源为 {m.coord_system}',
            '请更新至统一 map_px 坐标系的路线和地图资源。',
            m.resource_id,
            m.coord_version,
        )
    if ref.resource_id != m.resource_id:
        return (
            False,
            False,
            'resource_mismatch',
            f'地图资源标识不匹配：路线引用 {ref.resource_id}，当前激活的是 {m.resource_id}',
            f'请导入并切换到资源 {ref.resource_id}，或改用适配 {m.resource_id} 的路线。',
            m.resource_id,
            m.coord_version,
        )
    if ref.coord_version != m.coord_version:
        return (
            False,
            False,
            'version',
            f'坐标版本不匹配：路线为 {ref.coord_version}，当前地图资源为 {m.coord_version}',
            '请导入匹配该坐标版本的地图资源，或等待路线作者更新到新版本。',
            m.resource_id,
            m.coord_version,
        )
    if ref.map_id != m.map_id:
        return (
            False,
            False,
            'version',
            f'地图标识不匹配：路线属于 {ref.map_id}，当前地图资源为 {m.map_id}',
            '请切换到对应主地图的定位资源包。',
            m.resource_id,
            m.coord_version,
        )
    if ref.units_per_px is not None and abs(ref.units_per_px - m.units_per_px) / m.units_per_px > 1e-4:
        return (
            False,
            False,
            'scale_mismatch',
            f'地图比例不匹配：路线为 {ref.units_per_px}，当前地图资源为 {m.units_per_px}',
            '坐标比例不一致会导致位置偏移，请核对地图资源版本并重新导入。',
            m.resource_id,
            m.coord_version,
        )
    region = m.regions.get(ref.region_id)
    if region is None:
        return (
            False,
            False,
            'region',
            f'当前地图资源不包含分区 {ref.region_id}',
            '请导入覆盖该分区的地图资源包。',
            m.resource_id,
            m.coord_version,
        )
    if require_supported_region and not region.supported:
        return (
            False,
            False,
            'unverified_region',
            f'分区 {region.name}（{ref.region_id}）尚未完成实测核对，未标为支持，已阻止自动移动',
            '当前仅允许查看路线基础信息；待该分区完成参考点与回放实测后方可启用移动。',
            m.resource_id,
            m.coord_version,
        )
    return (
        True,
        bool(region.supported),
        'ok',
        f'地图资源兼容（{m.resource_id} / {region.name} / {m.coord_version}）',
        '',
        m.resource_id,
        m.coord_version,
    )


def check_resource_compatibility(
    reference: ResourceReference | MapResourceRef | Route | dict,
    loaded: LoadedMapResource | None,
    *,
    error: ResourceError | None = None,
    require_supported_region: bool = True,
    tracker=None,
) -> CompatibilityReport:
    """仅核对地图资源引用与当前已加载资源的兼容性，不授予移动许可。

    坏引用解析失败、资源不兼容、未核验区域或仅查询资源（无路线段）均会设置 can_move=False，
    并在传入 tracker 时作废旧定位。
    """
    try:
        ref = ResourceReference.from_any(reference)
    except ResourceError:
        _invalidate_tracker(tracker)
        raise

    res_ok, region_verified, code, msg, hint, active_id, active_ver = _check_reference_against_loaded(
        ref,
        loaded,
        error=error,
        require_supported_region=require_supported_region,
    )
    _invalidate_tracker(tracker)
    if not res_ok:
        return CompatibilityReport(
            compatible=False,
            can_move=False,
            can_view_route=False,
            code=code,
            message=msg,
            fix_hint=hint,
            active_resource_id=active_id,
            active_coord_version=active_ver,
            resource_compatible=False,
            route_valid=False,
            region_verified=False,
        )
    if not region_verified:
        region = loaded.manifest.regions[ref.region_id]
        return CompatibilityReport(
            compatible=True,
            can_move=False,
            can_view_route=False,
            code='unverified_region',
            message=f'诊断模式确认地图资源兼容，但分区 {region.name}（{ref.region_id}）尚未实测核对且未提供路线段，禁止自动移动',
            fix_hint='放宽区域限制仅用于离线坐标与分块诊断，不代表试走或移动授权。',
            active_resource_id=active_id,
            active_coord_version=active_ver,
            resource_compatible=True,
            route_valid=False,
            region_verified=False,
        )
    return CompatibilityReport(
        compatible=True,
        can_move=False,
        can_view_route=False,
        code='missing_route',
        message=f'{msg}；但仅提供了资源引用、缺少有效路线段，禁止自动移动',
        fix_hint='请提供包含完整起点与连续有效轨迹段的路线文件后再核对是否允许移动。',
        active_resource_id=active_id,
        active_coord_version=active_ver,
        resource_compatible=True,
        route_valid=False,
        region_verified=True,
    )


def check_route_compatibility(
    reference: ResourceReference | MapResourceRef | Route | dict,
    loaded: LoadedMapResource | None,
    *,
    error: ResourceError | None = None,
    require_supported_region: bool = True,
    tracker=None,
) -> CompatibilityReport:
    """分开判定资源兼容、路线可预览、路线结构有效、分区已核验与允许移动。

    统一验证顺序：
    1. 解析并校验资源引用（坏引用立即作废 tracker 旧定位并抛 ResourceError）。
    2. 解析路线本体并检查路线结构与连续性（复用 #388 route.py，得出 can_view_route 与 route_valid）。
    3. 按楼层 → 坐标系 → 资源标识 → 坐标版本 → 地图标识 → 比例 → 分区 → 分区核验顺序检查资源兼容性。
    4. 仅当资源兼容、分区已实测核验支持（region.supported=True）且路线完整连续无越界时，
       才返回 can_move=True；否则一律 can_move=False 并作废 tracker 旧定位。
       诊断模式（require_supported_region=False）放宽区域核验仅影响离线兼容诊断，绝不放行移动。
    """
    try:
        ref = ResourceReference.from_any(reference)
    except ResourceError:
        _invalidate_tracker(tracker)
        raise

    parsed_route, can_view_route, route_valid, route_issue = _inspect_route_payload(reference)
    res_ok, region_verified, res_code, res_msg, res_hint, active_id, active_ver = _check_reference_against_loaded(
        ref,
        loaded,
        error=error,
        require_supported_region=require_supported_region,
    )
    if not res_ok:
        _invalidate_tracker(tracker)
        return CompatibilityReport(
            compatible=False,
            can_move=False,
            can_view_route=can_view_route,
            code=res_code,
            message=res_msg,
            fix_hint=res_hint,
            active_resource_id=active_id,
            active_coord_version=active_ver,
            resource_compatible=False,
            route_valid=route_valid,
            region_verified=False,
        )

    m = loaded.manifest
    region = m.regions[ref.region_id]
    if parsed_route is not None and route_valid:
        bounds_issue = _check_route_points_in_region(parsed_route, loaded, region)
        if bounds_issue is not None:
            route_valid = False
            route_issue = bounds_issue

    if not route_valid:
        _invalidate_tracker(tracker)
        r_code, r_msg, r_hint = route_issue or (
            'route_invalid',
            '路线结构无效，禁止自动移动',
            '请检查路线并在路线编辑器中修复后再试。',
        )
        if not region_verified:
            r_msg = f'{r_msg}；同时分区 {region.name}（{ref.region_id}）尚未实测核对，诊断模式不会放行移动'
            r_hint = f'{r_hint} 放宽区域限制仅用于离线诊断，不等于移动授权。'
        return CompatibilityReport(
            compatible=True,
            can_move=False,
            can_view_route=can_view_route,
            code=r_code,
            message=r_msg,
            fix_hint=r_hint,
            active_resource_id=m.resource_id,
            active_coord_version=m.coord_version,
            resource_compatible=True,
            route_valid=False,
            region_verified=region_verified,
        )

    if not region_verified:
        _invalidate_tracker(tracker)
        return CompatibilityReport(
            compatible=True,
            can_move=False,
            can_view_route=can_view_route,
            code='unverified_region',
            message=f'诊断模式确认地图资源与路线结构兼容，但分区 {region.name}（{ref.region_id}）尚未完成实测核对，严禁自动移动',
            fix_hint='诊断模式放宽区域限制不等于试走或移动授权；待该分区完成实测核对并标为支持后方可启用移动。',
            active_resource_id=m.resource_id,
            active_coord_version=m.coord_version,
            resource_compatible=True,
            route_valid=True,
            region_verified=False,
        )

    return CompatibilityReport(
        compatible=True,
        can_move=True,
        can_view_route=True,
        code='ok',
        message=f'地图资源与完整路线兼容且分区已核验（{m.resource_id} / {region.name} / {m.coord_version}）',
        fix_hint='',
        active_resource_id=m.resource_id,
        active_coord_version=m.coord_version,
        resource_compatible=True,
        route_valid=True,
        region_verified=True,
    )


def verify_reference_points(
    resource: LoadedMapResource,
    points,
    *,
    tolerance_px: float = 1.0,
) -> dict:
    """用已知参考点核对世界坐标 → 地图像素 → 区域分块一致性。

    每条参考点支持 dict（world_x, world_y, expected_u, expected_v, region_id）或五元组。
    """
    errors: list[float] = []
    in_region = 0
    within_tol = 0
    total = 0
    grid = resource.grid
    for item in points:
        total += 1
        if isinstance(item, dict):
            wx, wy = float(item['world_x']), float(item['world_y'])
            eu, ev = float(item['expected_u']), float(item['expected_v'])
            rid = item.get('region_id')
        else:
            wx, wy, eu, ev, rid = item
        u, v = grid.world_to_map(wx, wy)
        err = hypot(u - eu, v - ev)
        errors.append(err)
        if err <= tolerance_px:
            within_tol += 1
        tile = grid.map_to_tile(u, v)
        if tile is not None:
            tile_id = grid.tiles[tile[:2]]
            if rid is None or (rid in resource.manifest.regions and tile_id in resource.manifest.regions[rid].tile_ids):
                in_region += 1
    return {
        'total': total,
        'in_region': in_region,
        'within_tolerance': within_tol,
        'max_error_px': round(max(errors), 4) if errors else 0.0,
        'median_error_px': round(float(statistics.median(errors)), 4) if errors else 0.0,
        'passed': total > 0 and in_region == total and within_tol == total,
    }
