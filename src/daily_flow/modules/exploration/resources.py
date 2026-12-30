"""大世界地图定位资源的清单、校验、加载与本机管理（#389）。

职责边界：
- 本模块对外提供稳定公共入口与本机资源库管理（MapResourceManager）；清单结构与目录校验拆分在
  resource_schema.py，路线兼容与参考点核对拆分在 resource_compat.py，合成包与本机资料包导出
  拆分在 resource_export.py。
- 定位算法归 #188（locate.py / replay.py），路线录制与编辑归 #388，路线执行归 #190，工坊分发归 #387。
- 旅馆没有小地图，不依赖本模块；未安装地图资源时，其他所有日常与玩法任务照常运行。
- 禁止写死开发机路径；未获许可的游戏底图、解包表、第三方点位和个人路径不得入库或随包分发。
"""
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import tempfile

from src.daily_flow.modules.exploration.resource_compat import (
    CompatibilityReport,
    check_resource_compatibility,
    check_route_compatibility,
    verify_reference_points,
)
from src.daily_flow.modules.exploration.resource_export import (
    export_pack_from_dev_pack,
    write_synthetic_resource_pack,
)
from src.daily_flow.modules.exploration.resource_schema import (
    COORD_SYSTEM_MAP_PX,
    DEFAULT_COORD_VERSION,
    GROUND_FLOOR,
    INDEX_NAME,
    MANIFEST_NAME,
    MAX_MANIFEST_BYTES,
    MAX_MAP_PIXELS,
    MAX_TILE_PNG_BYTES,
    MAX_TILES,
    PACKS_DIR,
    RESOURCE_MANIFEST_VERSION,
    RESOURCE_REF_FIELDS,
    SUPPORTED_MANIFEST_VERSIONS,
    LoadedMapResource,
    MapResourceManifest,
    RegionSpec,
    ResourceError,
    ResourceReference,
    ResourceStatus,
    TileEntry,
    _invalidate_tracker,
    _io_guard,
    _read_regular_bytes,
    _unique_keys,
    load_manifest,
    load_resource_ground,
    verify_resource_dir,
)
from src.daily_flow.modules.exploration.route import (
    MapResourceRef,
    Route,
    atomic_write_bytes,
)

__all__ = (
    'COORD_SYSTEM_MAP_PX',
    'DEFAULT_COORD_VERSION',
    'GROUND_FLOOR',
    'INDEX_NAME',
    'MANIFEST_NAME',
    'MAX_MANIFEST_BYTES',
    'MAX_MAP_PIXELS',
    'MAX_TILE_PNG_BYTES',
    'MAX_TILES',
    'PACKS_DIR',
    'RESOURCE_MANIFEST_VERSION',
    'RESOURCE_REF_FIELDS',
    'SUPPORTED_MANIFEST_VERSIONS',
    'CompatibilityReport',
    'LoadedMapResource',
    'MapResourceManager',
    'MapResourceManifest',
    'RegionSpec',
    'ResourceError',
    'ResourceReference',
    'ResourceStatus',
    'TileEntry',
    'check_resource_compatibility',
    'check_route_compatibility',
    'export_pack_from_dev_pack',
    'load_manifest',
    'load_resource_ground',
    'verify_reference_points',
    'verify_resource_dir',
    'write_synthetic_resource_pack',
)

_SAFE_SLUG_RE = re.compile(r'^[A-Za-z0-9._-]+$')


def _safe_dir_slug(resource_id: str) -> str:
    slug = re.sub(r'[^A-Za-z0-9._-]+', '_', resource_id).strip('._-')
    digest = hashlib.sha256(resource_id.encode('utf-8')).hexdigest()[:8]
    base = (slug[:48] or 'pack')
    return f'{base}_{digest}'


class MapResourceManager:
    """面向普通玩家便携版的地图定位资源本地库管理（支持干净目录导入、重启复用、失败回退与移除）。"""

    def __init__(self, store_root: Path | str | None = None):
        default = Path(__file__).resolve().parents[4] / 'configs' / 'map_resources'
        self.root = Path(default if store_root is None else store_root)

    def _index_path(self) -> Path:
        return self.root / INDEX_NAME

    def _packs_dir(self) -> Path:
        return self.root / PACKS_DIR

    def _read_index(self) -> dict:
        idx_path = self._index_path()
        if not idx_path.exists():
            return {'index_version': 1, 'active': None, 'packs': {}}
        with _io_guard('资源索引'):
            root = self.root.resolve()
        raw = _read_regular_bytes(root, idx_path, INDEX_NAME, MAX_MANIFEST_BYTES)
        try:
            data = json.loads(raw.decode('utf-8-sig'), object_pairs_hook=_unique_keys)
        except ResourceError:
            raise
        except (ValueError, UnicodeDecodeError):
            raise ResourceError('corrupt', 'index.json 损坏，请移除异常索引后重新导入地图资源') from None
        if not isinstance(data, dict) or not isinstance(data.get('packs'), dict):
            raise ResourceError('corrupt', 'index.json 结构损坏，请重新导入地图资源')
        return {'index_version': 1, 'active': data.get('active'), 'packs': dict(data['packs'])}

    def _write_index(self, data: dict) -> None:
        with _io_guard('资源索引'):
            self.root.mkdir(parents=True, exist_ok=True)
            payload = (json.dumps(data, ensure_ascii=False, indent=2) + '\n').encode('utf-8')
            atomic_write_bytes(self._index_path(), payload, prefix='.idx_')

    def _pack_path(self, slug: str) -> Path:
        if not isinstance(slug, str) or not _SAFE_SLUG_RE.fullmatch(slug):
            raise ResourceError('unsafe', '资源目录名异常，已拒绝访问')
        packs_root = self._packs_dir().resolve()
        target = (packs_root / slug).resolve()
        if not target.is_relative_to(packs_root):
            raise ResourceError('unsafe', '资源目录路径越界，已拒绝访问')
        return target

    def list_installed(self) -> tuple[str, ...]:
        if not self.root.exists():
            return ()
        try:
            data = self._read_index()
        except ResourceError:
            return ()
        return tuple(sorted(data['packs'].keys()))

    def active_id(self) -> str | None:
        if not self.root.exists():
            return None
        try:
            return self._read_index().get('active')
        except ResourceError:
            return None

    def status(self, *, expected_coord_version: str | None = None) -> ResourceStatus:
        """自动检测当前地图定位资源是否存在、完整且有效。"""
        if not self.root.exists() or not self._index_path().exists():
            return ResourceStatus(
                ready=False,
                code='missing',
                message='未安装大世界地图定位资源（旅馆和其他日常任务不受影响）',
                fix_hint='如需使用大世界定位或路线，请按 docs/map-resources.md 准备并导入地图资源包。',
            )
        try:
            data = self._read_index()
        except ResourceError as error:
            return ResourceStatus(False, error.code, str(error), error.fix_hint)
        installed = tuple(sorted(data['packs'].keys()))
        active = data.get('active')
        if not active or active not in data['packs']:
            return ResourceStatus(
                ready=False,
                code='missing',
                message='当前未激活任何地图定位资源',
                fix_hint='请导入地图资源包或选择已安装的资源激活。',
                installed_ids=installed,
            )
        try:
            loaded = self.load_active(expected_coord_version=expected_coord_version)
        except ResourceError as error:
            return ResourceStatus(
                ready=False,
                code=error.code,
                message=str(error),
                fix_hint=error.fix_hint or '请移除损坏或不兼容的资源并重新导入。',
                active_resource_id=active,
                installed_ids=installed,
            )
        return ResourceStatus(
            ready=True,
            code='ok',
            message=f'地图定位资源已就绪：{loaded.manifest.name}（{loaded.manifest.resource_id}）',
            fix_hint='',
            active_resource_id=loaded.manifest.resource_id,
            coord_version=loaded.manifest.coord_version,
            supported_regions=loaded.manifest.supported_regions,
            installed_ids=installed,
        )

    def import_pack(
        self,
        source_dir: Path | str,
        *,
        activate: bool = True,
        expected_coord_version: str | None = None,
        tracker=None,
    ) -> LoadedMapResource:
        """从外部目录校验并导入地图资源包；任何校验失败自动回滚，保留原有正常资源。"""
        verified = verify_resource_dir(source_dir, expected_coord_version=expected_coord_version)
        rid = verified.manifest.resource_id
        slug = _safe_dir_slug(rid)

        with _io_guard('地图资源库'):
            self.root.mkdir(parents=True, exist_ok=True)
            packs_root = self._packs_dir()
            packs_root.mkdir(parents=True, exist_ok=True)

        stage_dir = Path(tempfile.mkdtemp(prefix='.stage_', dir=str(packs_root)))
        backup_dir = None
        final_dir = packs_root / slug
        replaced_final = False
        idx_path = self._index_path()
        old_index_bytes = None
        index_captured = False
        try:
            # 只复制清单与清单声明的常规分块文件，拒绝携带多余文件或脚本
            (stage_dir / MANIFEST_NAME).write_bytes((verified.root / MANIFEST_NAME).read_bytes())
            for entry in verified.manifest.tiles:
                src_tile = verified.tile_paths[(entry.row, entry.col)]
                dst_tile = stage_dir.joinpath(*entry.file.split('/'))
                dst_tile.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(src_tile, dst_tile)

            # 在落盘前对暂存目录再做一次全量摘要与路径校验
            staged_verified = verify_resource_dir(stage_dir, expected_coord_version=expected_coord_version)

            index = self._read_index()
            old_index_bytes = idx_path.read_bytes() if idx_path.exists() else None
            index_captured = True

            if final_dir.exists():
                backup_dir = Path(tempfile.mkdtemp(prefix='.backup_', dir=str(packs_root)))
                backup_dir.rmdir()
                os.replace(final_dir, backup_dir)
            os.replace(stage_dir, final_dir)
            stage_dir = None
            replaced_final = True

            index['packs'][rid] = {
                'slug': slug,
                'name': staged_verified.manifest.name,
                'coord_version': staged_verified.manifest.coord_version,
            }
            if activate or not index.get('active'):
                index['active'] = rid
            self._write_index(index)
            result = verify_resource_dir(final_dir, expected_coord_version=expected_coord_version)
            if backup_dir is not None and backup_dir.exists():
                shutil.rmtree(backup_dir, ignore_errors=True)
            _invalidate_tracker(tracker)
            return result
        except BaseException:
            if stage_dir is not None and stage_dir.exists():
                shutil.rmtree(stage_dir, ignore_errors=True)
            if replaced_final:
                failed_dir = None
                if final_dir.exists():
                    try:
                        failed_dir = Path(tempfile.mkdtemp(prefix='.failed_', dir=str(packs_root)))
                        failed_dir.rmdir()
                        os.replace(final_dir, failed_dir)
                    except OSError:
                        failed_dir = None
                        shutil.rmtree(final_dir, ignore_errors=True)
                if backup_dir is not None and backup_dir.exists() and not final_dir.exists():
                    try:
                        os.replace(backup_dir, final_dir)
                    except OSError:
                        pass
                if failed_dir is not None and failed_dir.exists():
                    shutil.rmtree(failed_dir, ignore_errors=True)
            elif backup_dir is not None and backup_dir.exists() and not final_dir.exists():
                try:
                    os.replace(backup_dir, final_dir)
                except OSError:
                    pass
            if index_captured:
                try:
                    if old_index_bytes is not None:
                        if not idx_path.exists() or idx_path.read_bytes() != old_index_bytes:
                            atomic_write_bytes(idx_path, old_index_bytes, prefix='.idx_rb_')
                    elif idx_path.exists():
                        idx_path.unlink(missing_ok=True)
                except OSError:
                    pass
            raise

    def import_from_dev_pack(
        self,
        dev_pack_root: Path | str,
        *,
        resource_id: str | None = None,
        name: str = '本机转换大世界灰度底图',
        region_ids: tuple[str, ...] | None = None,
        supported_regions: tuple[str, ...] = (),
        expected_version: str | None = DEFAULT_COORD_VERSION,
        activate: bool = True,
        tracker=None,
    ) -> LoadedMapResource:
        """离线把用户本机资料包转换为标准紧凑资源包并导入。"""
        with tempfile.TemporaryDirectory() as tmp:
            exported = export_pack_from_dev_pack(
                dev_pack_root,
                Path(tmp) / 'export',
                resource_id=resource_id,
                name=name,
                region_ids=region_ids,
                supported_regions=supported_regions,
                expected_version=expected_version,
            )
            return self.import_pack(exported, activate=activate, expected_coord_version=expected_version, tracker=tracker)

    def set_active(self, resource_id: str, *, tracker=None) -> LoadedMapResource:
        index = self._read_index()
        if resource_id not in index['packs']:
            raise ResourceError('missing', f'未找到已安装的地图资源：{resource_id}', '请先导入该资源包。')
        slug = index['packs'][resource_id]['slug']
        loaded = verify_resource_dir(self._pack_path(slug), tracker=tracker)
        index['active'] = resource_id
        self._write_index(index)
        _invalidate_tracker(tracker)
        return loaded

    def load_active(
        self,
        *,
        region_id: str | None = None,
        expected_coord_version: str | None = None,
        require_supported_region: bool = False,
        tracker=None,
    ) -> LoadedMapResource:
        """加载并实时校验当前激活的地图定位资源；异常时作废 tracker 旧位置。"""
        try:
            index = self._read_index()
            active = index.get('active')
            if not active or active not in index['packs']:
                raise ResourceError(
                    'missing',
                    '尚未安装或激活大世界地图定位资源',
                    '请按 docs/map-resources.md 导入地图资源包；未安装地图不影响其他任务。',
                )
            slug = index['packs'][active]['slug']
            loaded = verify_resource_dir(
                self._pack_path(slug),
                expected_coord_version=expected_coord_version,
                tracker=tracker,
            )
            if loaded.manifest.resource_id != active:
                raise ResourceError('corrupt', '索引记录的资源标识与清单内容不一致', '请移除后重新导入该资源包。')
            if region_id is not None:
                region = loaded.manifest.regions.get(region_id)
                if region is None:
                    raise ResourceError('region', f'当前地图资源不包含分区 {region_id}', '请导入覆盖该分区的地图资源。')
                if require_supported_region and not region.supported:
                    raise ResourceError(
                        'region',
                        f'分区 {region.name}（{region_id}）尚未完成实测核对，暂不支持自动定位移动',
                        '当前仅可查看路线信息，待该分区实测通过后再启用。',
                    )
            return loaded
        except ResourceError:
            _invalidate_tracker(tracker)
            raise

    def check_resource(
        self,
        reference: ResourceReference | MapResourceRef | Route | dict,
        *,
        require_supported_region: bool = True,
        tracker=None,
    ) -> CompatibilityReport:
        """仅检查地图资源引用与本机当前激活资源的兼容性（不授权移动）。"""
        try:
            ResourceReference.from_any(reference)
        except ResourceError:
            _invalidate_tracker(tracker)
            raise
        try:
            loaded = self.load_active()
            err = None
        except ResourceError as error:
            loaded = None
            err = error
        except BaseException:
            _invalidate_tracker(tracker)
            raise
        return check_resource_compatibility(
            reference,
            loaded,
            error=err,
            require_supported_region=require_supported_region,
            tracker=tracker,
        )

    def check_route(
        self,
        reference: ResourceReference | MapResourceRef | Route | dict,
        *,
        require_supported_region: bool = True,
        tracker=None,
    ) -> CompatibilityReport:
        """检查一条路线（或资源引用）与本机当前激活资源的兼容性及移动门禁。"""
        try:
            ResourceReference.from_any(reference)
        except ResourceError:
            _invalidate_tracker(tracker)
            raise
        try:
            loaded = self.load_active()
            err = None
        except ResourceError as error:
            loaded = None
            err = error
        except BaseException:
            _invalidate_tracker(tracker)
            raise
        return check_route_compatibility(
            reference,
            loaded,
            error=err,
            require_supported_region=require_supported_region,
            tracker=tracker,
        )

    def remove(self, resource_id: str, *, tracker=None) -> bool:
        """移除已安装的地图资源；若为当前激活资源，同步清除激活并作废旧定位。"""
        if not self._index_path().exists():
            return False
        index = self._read_index()
        entry = index['packs'].pop(resource_id, None)
        if entry is None:
            return False
        pack_dir = self._pack_path(entry['slug'])
        if index.get('active') == resource_id:
            index['active'] = None
            _invalidate_tracker(tracker)
        self._write_index(index)
        if pack_dir.exists():
            with _io_guard('移除地图资源'):
                shutil.rmtree(pack_dir)
        return True
