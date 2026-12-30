"""大世界地图定位资源清单结构、校验与安全加载（#389）。

本模块负责：
- 资源清单常量、错误类型、数据模型（ResourceReference / TileEntry / RegionSpec / MapResourceManifest / LoadedMapResource / ResourceStatus）
- 清单解析、目录完整性校验（路径越界/符号链接/PNG 尺寸/SHA-256）与灰度大地图拼装加载。
"""
from contextlib import contextmanager
from dataclasses import dataclass
import hashlib
import json
from pathlib import Path
import re
import struct

from src.daily_flow.modules.exploration.geo import MapGrid
from src.daily_flow.modules.exploration import pack as dev_pack
from src.daily_flow.modules.exploration.route import (
    COORD_SYSTEM_MAP_PX,
    FORBIDDEN_MAP_ASSET_KEYS,
    GROUND_FLOOR,
    MapResourceRef,
    Route,
    unique_json_pairs,
    validate_clean_identifier,
    validate_clean_text,
    validate_finite_float,
    validate_non_negative_int,
)

RESOURCE_MANIFEST_VERSION = 1
SUPPORTED_MANIFEST_VERSIONS = (1,)
DEFAULT_COORD_VERSION = dev_pack.SUPPORTED_VERSION
RESOURCE_REF_FIELDS = frozenset({
    'resource_id',
    'coord_version',
    'coord_system',
    'map_id',
    'region_id',
    'floor',
    'units_per_px',
})

MANIFEST_NAME = 'manifest.json'
INDEX_NAME = 'index.json'
PACKS_DIR = 'packs'

MAX_MANIFEST_BYTES = 4 * 1024 * 1024
MAX_TILE_PNG_BYTES = 32 * 1024 * 1024
MAX_MAP_PIXELS = 100_000_000
MAX_TILES = 4096

_SHA256_RE = re.compile(r'^[0-9a-f]{64}$')


class ResourceError(ValueError):
    """地图定位资源检测、校验、导入或加载错误（文字不含本机绝对路径）。

    code:
    - missing: 未安装或找不到地图资源
    - incomplete: 缺少清单或分块图片
    - corrupt: 摘要不匹配、PNG 损坏、尺寸不符或 JSON 异常
    - unsafe: 路径越界、符号链接逃逸、非法文件名或包含本机路径
    - version: 清单版本、坐标版本、坐标系或比例不兼容
    - region: 请求的地图分区不存在或尚未通过核验标为支持
    - floor: 非地面楼层
    - invalid: 字段格式无效
    - unreadable: 文件读写权限或 I/O 失败
    """

    def __init__(self, code: str, message: str, fix_hint: str = ''):
        super().__init__(message)
        self.code = code
        self.fix_hint = fix_hint


@contextmanager
def _io_guard(what: str):
    try:
        yield
    except (OSError, RuntimeError):
        raise ResourceError(
            'unreadable',
            f'{what} 无法访问，请检查文件权限和磁盘是否完好',
            '确认地图资源目录未被占用且当前账号有读写权限，或移除后重新导入。',
        ) from None


def _invalidate_tracker(tracker, reason: str = 'external') -> None:
    """资源失效或切换时立即作废定位器旧位置，绝不沿用失效位置继续移动。"""
    if tracker is not None and hasattr(tracker, 'lose'):
        tracker.lose(reason)


def _finite_number(value, what: str) -> float:
    return validate_finite_float(value, what, error_cls=ResourceError)


def _positive_int(value, what: str, limit: int = 100_000) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or not 0 < value <= limit:
        raise ResourceError('invalid', f'{what} 须为不超过 {limit} 的正整数')
    return value


def _non_negative_int(value, what: str) -> int:
    return validate_non_negative_int(value, what, error_cls=ResourceError)


def _clean_text(value, what: str, *, required: bool = False, max_len: int = 200) -> str:
    return validate_clean_text(value, what, required=required, max_len=max_len, error_cls=ResourceError)


def _clean_identifier(value, what: str, *, max_len: int = 128) -> str:
    return validate_clean_identifier(value, what, max_len=max_len, error_cls=ResourceError)


def _clean_rel_file(value, what: str) -> str:
    text = _clean_text(value, what, required=True, max_len=180)
    if '\\' in text or text.startswith('/') or ':' in text:
        raise ResourceError('unsafe', f'{what} 须为资源包内的相对路径')
    parts = text.split('/')
    if any(part in ('', '.', '..') for part in parts):
        raise ResourceError('unsafe', f'{what} 包含路径越界片段，已拒绝')
    if not text.lower().endswith('.png'):
        raise ResourceError('invalid', f'{what} 仅支持 PNG 图片文件')
    return '/'.join(parts)


def _unique_keys(pairs):
    return unique_json_pairs(
        pairs,
        error_cls=ResourceError,
        code='corrupt',
        prefix='清单存在重复键：',
        fix_hint='请重新生成或重新导入完整的地图资源包。',
    )


def _png_size(head: bytes, what: str) -> tuple[int, int]:
    if len(head) < 24 or head[:8] != b'\x89PNG\r\n\x1a\n' or head[12:16] != b'IHDR':
        raise ResourceError('corrupt', f'{what} 不是有效的 PNG 图片', '请检查图片文件是否损坏并重新导入资源包。')
    return struct.unpack('>II', head[16:24])


def _read_regular_bytes(root: Path, path: Path, what: str, limit: int) -> bytes:
    with _io_guard(what):
        if path.is_symlink():
            raise ResourceError('unsafe', f'{what} 为符号链接，已拒绝读取', '请移除异常链接并使用常规文件导入。')
        resolved = path.resolve()
        if not resolved.is_relative_to(root):
            raise ResourceError('unsafe', f'{what} 指向资源目录之外，已拒绝读取', '请检查资源清单中的文件路径。')
        if not path.exists():
            raise ResourceError('incomplete', f'缺少地图资源文件：{what}', '请补齐缺失文件或重新导入完整地图资源包。')
        if not path.is_file():
            raise ResourceError('unsafe', f'{what} 不是普通文件，已拒绝读取')
        with path.open('rb') as stream:
            data = stream.read(limit + 1)
    if len(data) > limit:
        raise ResourceError('corrupt', f'{what} 超过大小上限，已拒绝')
    return data


@dataclass(frozen=True)
class ResourceReference:
    """路线文件或工坊纯数据作品引用的轻量地图资源标识（不含底图和本机路径）。"""
    resource_id: str
    coord_version: str = DEFAULT_COORD_VERSION
    region_id: str = 'default_region'
    floor: str = GROUND_FLOOR
    map_id: str = 'main'
    coord_system: str = COORD_SYSTEM_MAP_PX
    units_per_px: float | None = None

    def __post_init__(self):
        object.__setattr__(self, 'resource_id', _clean_identifier(self.resource_id, '资源标识 resource_id'))
        object.__setattr__(self, 'coord_version', _clean_identifier(self.coord_version, '坐标版本 coord_version'))
        object.__setattr__(self, 'region_id', _clean_identifier(self.region_id, '区域标识 region_id'))
        object.__setattr__(self, 'floor', _clean_identifier(self.floor, '楼层 floor'))
        object.__setattr__(self, 'map_id', _clean_identifier(self.map_id, '地图标识 map_id'))
        object.__setattr__(self, 'coord_system', _clean_identifier(self.coord_system, '坐标系 coord_system'))
        if self.units_per_px is not None:
            val = _finite_number(self.units_per_px, '比例 units_per_px')
            if val <= 0:
                raise ResourceError('invalid', '比例 units_per_px 须为正数')
            object.__setattr__(self, 'units_per_px', val)

    def to_dict(self) -> dict:
        out = {
            'resource_id': self.resource_id,
            'coord_version': self.coord_version,
            'coord_system': self.coord_system,
            'map_id': self.map_id,
            'region_id': self.region_id,
            'floor': self.floor,
        }
        if self.units_per_px is not None:
            out['units_per_px'] = self.units_per_px
        return out

    @classmethod
    def from_route_ref(cls, ref: MapResourceRef) -> 'ResourceReference':
        if not isinstance(ref, MapResourceRef):
            raise ResourceError('invalid', '路线资源引用须为 MapResourceRef 对象')
        return cls(
            resource_id=ref.resource_id,
            coord_version=ref.coord_version,
            region_id=ref.region_id,
            floor=ref.floor,
            map_id=ref.map_id,
            coord_system=ref.coord_system,
            units_per_px=ref.units_per_px,
        )

    @classmethod
    def from_dict(cls, data: dict) -> 'ResourceReference':
        if not isinstance(data, dict):
            raise ResourceError('invalid', '路线资源引用须为对象')
        if any(str(k).casefold() in FORBIDDEN_MAP_ASSET_KEYS for k in data):
            raise ResourceError('invalid', '路线只允许引用地图资源标识，不得内嵌底图数据')
        # 兼容直接传入路线顶层字典（含 resource 字段）或直接传入 resource 对象
        if 'resource' in data:
            raw = data['resource']
            if isinstance(raw, cls):
                return raw
            if isinstance(raw, MapResourceRef):
                return cls.from_route_ref(raw)
            if not isinstance(raw, dict):
                raise ResourceError('invalid', '路线文件缺少有效的地图资源引用 resource')
        else:
            raw = data
        if any(str(k).casefold() in FORBIDDEN_MAP_ASSET_KEYS for k in raw):
            raise ResourceError('invalid', '路线只允许引用地图资源标识，不得内嵌底图数据')
        for req in ('resource_id', 'coord_version', 'region_id'):
            if req not in raw:
                raise ResourceError('invalid', f'路线资源引用缺少必填字段：{req}')
        return cls(
            resource_id=raw['resource_id'],
            coord_version=raw['coord_version'],
            region_id=raw['region_id'],
            floor=raw.get('floor', GROUND_FLOOR),
            map_id=raw.get('map_id', 'main'),
            coord_system=raw.get('coord_system', COORD_SYSTEM_MAP_PX),
            units_per_px=raw.get('units_per_px'),
        )

    @classmethod
    def from_any(cls, value: 'ResourceReference | MapResourceRef | Route | dict') -> 'ResourceReference':
        if isinstance(value, cls):
            return value
        if isinstance(value, MapResourceRef):
            return cls.from_route_ref(value)
        if isinstance(value, Route):
            return cls.from_route_ref(value.resource)
        return cls.from_dict(value)


@dataclass(frozen=True)
class TileEntry:
    row: int
    col: int
    tile_id: int
    file: str
    sha256: str
    width: int
    height: int

    def __post_init__(self):
        object.__setattr__(self, 'row', _non_negative_int(self.row, '分块行 row'))
        object.__setattr__(self, 'col', _non_negative_int(self.col, '分块列 col'))
        object.__setattr__(self, 'tile_id', _non_negative_int(self.tile_id, '分块编号 tile_id'))
        object.__setattr__(self, 'file', _clean_rel_file(self.file, '分块文件路径 file'))
        digest = _clean_text(self.sha256, '分块摘要 sha256', required=True, max_len=64).lower()
        if not _SHA256_RE.fullmatch(digest):
            raise ResourceError('invalid', f'分块 {self.tile_id} 的 sha256 摘要格式无效')
        object.__setattr__(self, 'sha256', digest)
        object.__setattr__(self, 'width', _positive_int(self.width, '分块宽度 width'))
        object.__setattr__(self, 'height', _positive_int(self.height, '分块高度 height'))


@dataclass(frozen=True)
class RegionSpec:
    """单个地图分区的元数据。未实测核对的区域必须保持 supported=False。"""
    region_id: str
    name: str
    tile_ids: tuple[int, ...]
    supported: bool = False
    verified_note: str = ''

    def __post_init__(self):
        object.__setattr__(self, 'region_id', _clean_identifier(self.region_id, '区域标识 region_id'))
        object.__setattr__(self, 'name', _clean_text(self.name, '区域名称', required=True, max_len=80))
        if not isinstance(self.supported, bool):
            raise ResourceError('invalid', '区域 supported 标记须为布尔值')
        ids = tuple(_non_negative_int(tid, '区域分块编号') for tid in self.tile_ids)
        if not ids:
            raise ResourceError('invalid', f'区域 {self.region_id} 至少须包含一个分块编号')
        object.__setattr__(self, 'tile_ids', ids)
        object.__setattr__(self, 'verified_note', _clean_text(self.verified_note, '验证说明', required=False, max_len=200))


@dataclass(frozen=True)
class MapResourceManifest:
    """标准地图定位资源清单（manifest.json）。"""
    resource_id: str
    name: str
    source: str
    license: str
    redistributable: bool
    coord_version: str
    tile_size: tuple[int, int]
    grid_rows: int
    grid_cols: int
    center_world: tuple[float, float]
    units_per_px: float
    tiles: tuple[TileEntry, ...]
    regions: dict[str, RegionSpec]
    manifest_version: int = RESOURCE_MANIFEST_VERSION
    coord_system: str = COORD_SYSTEM_MAP_PX
    map_id: str = 'main'
    floor: str = GROUND_FLOOR

    def __post_init__(self):
        if isinstance(self.manifest_version, bool) or not isinstance(self.manifest_version, int):
            raise ResourceError('version', '资源清单缺少有效的 manifest_version')
        if self.manifest_version not in SUPPORTED_MANIFEST_VERSIONS:
            raise ResourceError(
                'version',
                f'资源清单版本为 v{self.manifest_version}，当前仅支持 v{RESOURCE_MANIFEST_VERSION}',
                '请更新助手或重新导入适配当前版本的地图资源包。',
            )
        object.__setattr__(self, 'resource_id', _clean_identifier(self.resource_id, '资源标识 resource_id'))
        object.__setattr__(self, 'name', _clean_text(self.name, '资源名称', required=True, max_len=100))
        object.__setattr__(self, 'source', _clean_text(self.source, '资源来源 source', required=True, max_len=120))
        object.__setattr__(self, 'license', _clean_text(self.license, '许可说明 license', required=True, max_len=120))
        if not isinstance(self.redistributable, bool):
            raise ResourceError('invalid', 'redistributable 须为布尔值')
        object.__setattr__(self, 'coord_version', _clean_identifier(self.coord_version, '坐标版本 coord_version'))
        object.__setattr__(self, 'coord_system', _clean_identifier(self.coord_system, '坐标系 coord_system'))
        object.__setattr__(self, 'map_id', _clean_identifier(self.map_id, '地图标识 map_id'))
        object.__setattr__(self, 'floor', _clean_identifier(self.floor, '楼层 floor'))

        if not isinstance(self.tile_size, (tuple, list)) or len(self.tile_size) != 2:
            raise ResourceError('invalid', 'tile_size 须为 [宽, 高]')
        tw = _positive_int(self.tile_size[0], 'tile_size 宽')
        th = _positive_int(self.tile_size[1], 'tile_size 高')
        object.__setattr__(self, 'tile_size', (tw, th))
        object.__setattr__(self, 'grid_rows', _positive_int(self.grid_rows, 'grid_rows'))
        object.__setattr__(self, 'grid_cols', _positive_int(self.grid_cols, 'grid_cols'))

        if not isinstance(self.center_world, (tuple, list)) or len(self.center_world) != 2:
            raise ResourceError('invalid', 'center_world 须为 [cx, cy]')
        cx = _finite_number(self.center_world[0], 'center_world.x')
        cy = _finite_number(self.center_world[1], 'center_world.y')
        object.__setattr__(self, 'center_world', (cx, cy))

        units = _finite_number(self.units_per_px, 'units_per_px')
        if units <= 0:
            raise ResourceError('invalid', 'units_per_px 须为正数')
        object.__setattr__(self, 'units_per_px', units)

        tiles = tuple(self.tiles)
        if not tiles or len(tiles) > MAX_TILES:
            raise ResourceError('invalid', '分块列表为空或超出上限')
        cells = set()
        tile_ids = set()
        for t in tiles:
            if not isinstance(t, TileEntry):
                raise ResourceError('invalid', 'tiles 包含无效分块项')
            if (t.width, t.height) != (tw, th):
                raise ResourceError('version', f'分块 {t.tile_id} 尺寸与 tile_size 不符')
            cell = (t.row, t.col)
            if cell in cells:
                raise ResourceError('invalid', f'分块格子 {cell} 重复')
            if t.tile_id in tile_ids:
                raise ResourceError('invalid', f'分块编号 {t.tile_id} 重复')
            cells.add(cell)
            tile_ids.add(t.tile_id)
        object.__setattr__(self, 'tiles', tiles)

        if not isinstance(self.regions, dict) or not self.regions:
            raise ResourceError('invalid', '资源清单至少须定义一个地图分区')
        clean_regions: dict[str, RegionSpec] = {}
        for key, spec in self.regions.items():
            if not isinstance(spec, RegionSpec) or spec.region_id != key:
                raise ResourceError('invalid', f'分区配置键 {key} 与 region_id 不一致')
            missing_tids = [tid for tid in spec.tile_ids if tid not in tile_ids]
            if missing_tids:
                raise ResourceError('incomplete', f'分区 {spec.region_id} 引用了清单中不存在的分块：{missing_tids}')
            clean_regions[key] = spec
        object.__setattr__(self, 'regions', clean_regions)

        # 用 MapGrid 校验分块矩形铺满与网格边界
        grid = self.to_grid()
        if grid.size[0] * grid.size[1] > MAX_MAP_PIXELS:
            raise ResourceError('invalid', '地图总像素超过上限，已拒绝')

    def to_grid(self) -> MapGrid:
        tile_map = {(t.row, t.col): t.tile_id for t in self.tiles}
        try:
            return MapGrid(
                tile_size=self.tile_size,
                grid_rows=self.grid_rows,
                grid_cols=self.grid_cols,
                center_world=self.center_world,
                units_per_px=self.units_per_px,
                tiles=tile_map,
            )
        except ValueError as error:
            raise ResourceError('invalid', f'地图网格参数无效：{error}') from None

    @property
    def supported_regions(self) -> tuple[str, ...]:
        return tuple(sorted(rid for rid, spec in self.regions.items() if spec.supported))

    def to_dict(self) -> dict:
        return {
            'manifest_version': self.manifest_version,
            'resource_id': self.resource_id,
            'name': self.name,
            'source': self.source,
            'license': self.license,
            'redistributable': self.redistributable,
            'coord_version': self.coord_version,
            'coord_system': self.coord_system,
            'map_id': self.map_id,
            'floor': self.floor,
            'grid': {
                'tile_size': [self.tile_size[0], self.tile_size[1]],
                'grid_rows': self.grid_rows,
                'grid_cols': self.grid_cols,
                'center_world': [self.center_world[0], self.center_world[1]],
                'units_per_px': self.units_per_px,
            },
            'tiles': [
                {
                    'row': t.row,
                    'col': t.col,
                    'tile_id': t.tile_id,
                    'file': t.file,
                    'sha256': t.sha256,
                    'width': t.width,
                    'height': t.height,
                }
                for t in self.tiles
            ],
            'regions': {
                rid: {
                    'name': spec.name,
                    'tile_ids': list(spec.tile_ids),
                    'supported': spec.supported,
                    'verified_note': spec.verified_note,
                }
                for rid, spec in sorted(self.regions.items())
            },
        }

    @classmethod
    def from_dict(cls, data: dict) -> 'MapResourceManifest':
        if not isinstance(data, dict):
            raise ResourceError('corrupt', '资源清单顶层须为 JSON 对象')
        grid = data.get('grid')
        if not isinstance(grid, dict):
            raise ResourceError('invalid', '资源清单缺少 grid 参数')
        raw_tiles = data.get('tiles')
        if not isinstance(raw_tiles, list):
            raise ResourceError('invalid', '资源清单缺少 tiles 列表')
        tiles = []
        for idx, item in enumerate(raw_tiles):
            if not isinstance(item, dict):
                raise ResourceError('invalid', f'tiles[{idx}] 须为对象')
            for req in ('row', 'col', 'tile_id', 'file', 'sha256', 'width', 'height'):
                if req not in item:
                    raise ResourceError('invalid', f'tiles[{idx}] 缺少必填字段：{req}')
            tiles.append(TileEntry(
                row=item['row'],
                col=item['col'],
                tile_id=item['tile_id'],
                file=item['file'],
                sha256=item['sha256'],
                width=item['width'],
                height=item['height'],
            ))
        raw_regions = data.get('regions')
        if not isinstance(raw_regions, dict):
            raise ResourceError('invalid', '资源清单缺少 regions 定义')
        regions = {}
        for rid, rdata in raw_regions.items():
            if not isinstance(rdata, dict):
                raise ResourceError('invalid', f'分区 {rid} 配置须为对象')
            if 'name' not in rdata or 'tile_ids' not in rdata or not isinstance(rdata['tile_ids'], list):
                raise ResourceError('invalid', f'分区 {rid} 缺少 name 或 tile_ids')
            regions[rid] = RegionSpec(
                region_id=rid,
                name=rdata['name'],
                tile_ids=tuple(rdata['tile_ids']),
                supported=rdata.get('supported', False),
                verified_note=rdata.get('verified_note', ''),
            )
        return cls(
            manifest_version=data.get('manifest_version'),
            resource_id=data.get('resource_id'),
            name=data.get('name'),
            source=data.get('source'),
            license=data.get('license'),
            redistributable=data.get('redistributable', False),
            coord_version=data.get('coord_version'),
            coord_system=data.get('coord_system', COORD_SYSTEM_MAP_PX),
            map_id=data.get('map_id', 'main'),
            floor=data.get('floor', GROUND_FLOOR),
            tile_size=tuple(grid.get('tile_size', ())),
            grid_rows=grid.get('grid_rows'),
            grid_cols=grid.get('grid_cols'),
            center_world=tuple(grid.get('center_world', ())),
            units_per_px=grid.get('units_per_px'),
            tiles=tuple(tiles),
            regions=regions,
        )


@dataclass(frozen=True)
class LoadedMapResource:
    """校验通过后的已加载地图定位资源句柄。"""
    root: Path
    manifest: MapResourceManifest
    grid: MapGrid
    tile_paths: dict[tuple[int, int], Path]
    tile_digests: dict[tuple[int, int], str]


@dataclass(frozen=True)
class ResourceStatus:
    """本机地图定位资源库当前状态摘要（面向玩家与界面提示）。"""
    ready: bool
    code: str
    message: str
    fix_hint: str
    active_resource_id: str | None = None
    coord_version: str | None = None
    supported_regions: tuple[str, ...] = ()
    installed_ids: tuple[str, ...] = ()


def load_manifest(root: Path | str) -> MapResourceManifest:
    """仅读取并校验资源目录中的 manifest.json（不校验图片字节）。"""
    try:
        base = Path(root).expanduser()
        exists = base.is_dir()
    except (TypeError, ValueError, OSError, RuntimeError):
        exists = False
    if not exists:
        raise ResourceError(
            'missing',
            '找不到地图资源目录',
            '请先准备有效的地图定位资源目录并通过「导入」加载；不装地图不影响旅馆和其他日常任务。',
        )
    with _io_guard('地图资源目录'):
        resolved = base.resolve()
    raw = _read_regular_bytes(resolved, resolved / MANIFEST_NAME, MANIFEST_NAME, MAX_MANIFEST_BYTES)
    try:
        parsed = json.loads(raw.decode('utf-8-sig'), object_pairs_hook=_unique_keys)
    except ResourceError:
        raise
    except (ValueError, UnicodeDecodeError, RecursionError):
        raise ResourceError('corrupt', 'manifest.json 不是有效的 UTF-8 JSON', '请重新导入完整的地图资源包。') from None
    return MapResourceManifest.from_dict(parsed)


def verify_resource_dir(
    root: Path | str,
    *,
    expected_coord_version: str | None = None,
    tracker=None,
) -> LoadedMapResource:
    """完整校验地图资源目录：清单、路径安全、PNG 尺寸、SHA-256 摘要与网格结构。"""
    try:
        manifest = load_manifest(root)
        if manifest.coord_system != COORD_SYSTEM_MAP_PX:
            raise ResourceError(
                'version',
                f'不支持的坐标系：{manifest.coord_system}（当前仅支持 {COORD_SYSTEM_MAP_PX}）',
                '请使用 map_px 坐标系的标准地图资源包。',
            )
        if manifest.floor != GROUND_FLOOR:
            raise ResourceError(
                'floor',
                f'首版大世界定位仅支持地面层（{GROUND_FLOOR}），当前资源为 {manifest.floor}',
                '请切换地面层地图资源。',
            )
        if expected_coord_version is not None and manifest.coord_version != expected_coord_version:
            raise ResourceError(
                'version',
                f'地图资源坐标版本为 {manifest.coord_version}，当前需要 {expected_coord_version}',
                '请导入与当前坐标版本一致的地图资源包。',
            )
        with _io_guard('地图资源目录'):
            resolved = Path(root).expanduser().resolve()
        grid = manifest.to_grid()
        tile_paths: dict[tuple[int, int], Path] = {}
        tile_digests: dict[tuple[int, int], str] = {}
        for entry in manifest.tiles:
            tile_path = resolved.joinpath(*entry.file.split('/'))
            data = _read_regular_bytes(resolved, tile_path, entry.file, MAX_TILE_PNG_BYTES)
            if _png_size(data[:24], entry.file) != (entry.width, entry.height):
                raise ResourceError(
                    'corrupt',
                    f'分块图片 {entry.file} 尺寸与清单不符',
                    '资源包可能已损坏或混入其他版本，请移除后重新导入。',
                )
            actual = hashlib.sha256(data).hexdigest()
            if actual != entry.sha256:
                raise ResourceError(
                    'corrupt',
                    f'分块图片 {entry.file} 摘要校验失败（文件已损坏或被改动）',
                    '请移除损坏的地图资源并重新导入完整资源包。',
                )
            tile_paths[(entry.row, entry.col)] = tile_path
            tile_digests[(entry.row, entry.col)] = actual
        return LoadedMapResource(resolved, manifest, grid, tile_paths, tile_digests)
    except ResourceError:
        _invalidate_tracker(tracker)
        raise


def load_resource_ground(resource: LoadedMapResource, *, tracker=None):
    """复核摘要与尺寸后解码拼装灰度大地图，直接供 #188 locate.Matcher 消费。"""
    import cv2
    import numpy as np

    width, height = resource.grid.size
    tw, th = resource.grid.tile_size
    ground = np.empty((height, width), dtype=np.uint8)
    try:
        for entry in resource.manifest.tiles:
            path = resource.tile_paths[(entry.row, entry.col)]
            data = _read_regular_bytes(resource.root, path, entry.file, MAX_TILE_PNG_BYTES)
            if hashlib.sha256(data).hexdigest() != resource.tile_digests[(entry.row, entry.col)]:
                raise ResourceError(
                    'corrupt',
                    f'分块 {entry.file} 在加载后发生改动，已停止使用',
                    '请移除并重新导入地图资源包。',
                )
            if _png_size(data[:24], entry.file) != (tw, th):
                raise ResourceError('corrupt', f'分块 {entry.file} 尺寸异常，已停止使用')
            tile = cv2.imdecode(np.frombuffer(data, np.uint8), cv2.IMREAD_GRAYSCALE)
            if tile is None or tile.shape != (th, tw):
                raise ResourceError('corrupt', f'分块 {entry.file} 无法解码为有效灰度图')
            u, v = resource.grid.tile_to_map(entry.row, entry.col)
            ground[int(v):int(v) + th, int(u):int(u) + tw] = tile
        return ground
    except ResourceError:
        _invalidate_tracker(tracker)
        raise
