"""大世界地图定位资源的合成测试包生成与本机资料包离线导出（#389）。"""
import hashlib
import json
from pathlib import Path
import struct
import zlib

from src.daily_flow.modules.exploration import pack as dev_pack
from src.daily_flow.modules.exploration.resource_schema import (
    DEFAULT_COORD_VERSION,
    MANIFEST_NAME,
    MapResourceManifest,
    RegionSpec,
    ResourceError,
    TileEntry,
)


def _encode_gray_png_pure(width: int, height: int, pixels: bytes) -> bytes:
    """无 OpenCV 时使用的纯 Python 8 位灰度 PNG 编码器，仅用于合成离线测试资源。"""
    def chunk(tag: bytes, payload: bytes) -> bytes:
        body = tag + payload
        return struct.pack('>I', len(payload)) + body + struct.pack('>I', zlib.crc32(body) & 0xFFFFFFFF)

    ihdr = struct.pack('>IIBBBBB', width, height, 8, 0, 0, 0, 0)
    rows = bytearray()
    for y in range(height):
        rows.append(0)
        rows.extend(pixels[y * width:(y + 1) * width])
    return b'\x89PNG\r\n\x1a\n' + chunk(b'IHDR', ihdr) + chunk(b'IDAT', zlib.compress(bytes(rows), 6)) + chunk(b'IEND', b'')


def write_synthetic_resource_pack(
    target_dir: Path | str,
    *,
    resource_id: str = 'synth:linhe_ground_v1',
    name: str = '合成离线测试底图',
    coord_version: str = DEFAULT_COORD_VERSION,
    region_id: str = 'linhe',
    region_name: str = '合成临河区',
    supported: bool = True,
    seed: int = 1,
    tile_size: tuple[int, int] = (128, 128),
    rows: int = 2,
    cols: int = 2,
    units_per_px: float = 39.0625,
    center_world: tuple[float, float] = (1000.0, 2000.0),
) -> Path:
    """生成 100% 代码合成、无任何游戏素材的标准测试地图资源包。"""
    out = Path(target_dir)
    tiles_dir = out / 'tiles'
    tiles_dir.mkdir(parents=True, exist_ok=True)
    tw, th = tile_size
    full_w, full_h = tw * cols, th * rows

    try:
        import cv2
        from src.daily_flow.modules.exploration.replay import synthetic_map

        ground = synthetic_map(seed=seed, width=full_w, height=full_h)
        use_cv2 = True
    except Exception:
        ground = None
        use_cv2 = False

    entries: list[TileEntry] = []
    tile_ids: list[int] = []
    for r in range(rows):
        for c in range(cols):
            tid = 1000 + r * 10 + c
            tile_ids.append(tid)
            rel = f'tiles/tile_{tid}.png'
            if use_cv2:
                patch = ground[r * th:(r + 1) * th, c * tw:(c + 1) * tw]
                ok, buf = cv2.imencode('.png', patch)
                if not ok:
                    raise ResourceError('invalid', '合成 PNG 编码失败')
                png_bytes = buf.tobytes()
            else:
                raw = bytes(((x * 7 + y * 13 + tid * 31 + seed * 17) & 0xFF) for y in range(th) for x in range(tw))
                png_bytes = _encode_gray_png_pure(tw, th, raw)
            (out / rel).write_bytes(png_bytes)
            entries.append(TileEntry(
                row=r,
                col=c,
                tile_id=tid,
                file=rel,
                sha256=hashlib.sha256(png_bytes).hexdigest(),
                width=tw,
                height=th,
            ))

    manifest = MapResourceManifest(
        resource_id=resource_id,
        name=name,
        source='synthetic_test',
        license='synthetic_test_only',
        redistributable=True,
        coord_version=coord_version,
        tile_size=tile_size,
        grid_rows=rows,
        grid_cols=cols,
        center_world=center_world,
        units_per_px=units_per_px,
        tiles=tuple(entries),
        regions={
            region_id: RegionSpec(
                region_id=region_id,
                name=region_name,
                tile_ids=tuple(tile_ids),
                supported=supported,
                verified_note='纯合成离线测试样例，不代表游戏实机精度',
            ),
        },
    )
    (out / MANIFEST_NAME).write_text(json.dumps(manifest.to_dict(), ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    return out


def export_pack_from_dev_pack(
    dev_pack_root: Path | str,
    output_dir: Path | str,
    *,
    resource_id: str | None = None,
    name: str = '本机转换大世界灰度底图',
    region_ids: tuple[str, ...] | None = None,
    supported_regions: tuple[str, ...] = (),
    expected_version: str | None = DEFAULT_COORD_VERSION,
) -> Path:
    """只读读取用户本机资料包并导出为紧凑的标准灰度定位资源包（不修改原资料包，不记录本机路径）。

    默认所有区域 supported=False，只有调用方明确传入经实测核对的 supported_regions 才标为支持。
    """
    import cv2
    import numpy as np

    try:
        loaded = dev_pack.load_pack(dev_pack_root, expected_version=expected_version)
    except dev_pack.PackError as error:
        code_map = {'missing': 'missing', 'incomplete': 'incomplete', 'version': 'version',
                    'unsafe': 'unsafe', 'unreadable': 'unreadable'}
        raise ResourceError(code_map.get(error.code, 'invalid'), str(error)) from None

    tables_dir = dev_pack._folder(loaded.root, dev_pack.TABLES)
    raw_regions = dev_pack._rows(loaded.root, tables_dir, 'c_mapregioninfo_sp')
    all_regions: dict[str, tuple[int, ...]] = {}
    for key, row in raw_regions.items():
        ids = row.get('TileIDList')
        if isinstance(ids, list):
            tids = tuple(i for i in ids if type(i) is int)
            if tids:
                all_regions[str(key)] = tids

    selected_rids = tuple(all_regions.keys()) if region_ids is None else tuple(str(r) for r in region_ids)
    if not selected_rids:
        raise ResourceError('invalid', '未指定任何可导出的地图分区')
    for rid in selected_rids:
        if rid not in all_regions:
            raise ResourceError('region', f'资料包中不存在分区：{rid}')

    needed_tids = {tid for rid in selected_rids for tid in all_regions[rid]}
    id_to_cell = {tid: cell for cell, tid in loaded.grid.tiles.items()}
    missing_cells = [tid for tid in needed_tids if tid not in id_to_cell]
    if missing_cells:
        raise ResourceError('incomplete', f'资料包分块表缺少分区引用的分块：{missing_cells}')

    # 计算覆盖所选分区的最小矩形（满足 MapGrid 矩形铺满约定）
    picked_cells = [id_to_cell[tid] for tid in needed_tids]
    r0, r1 = min(r for r, _ in picked_cells), max(r for r, _ in picked_cells)
    c0, c1 = min(c for _, c in picked_cells), max(c for _, c in picked_cells)
    rect_cells = [(r, c) for r in range(r0, r1 + 1) for c in range(c0, c1 + 1)]
    for cell in rect_cells:
        if cell not in loaded.grid.tiles:
            raise ResourceError('incomplete', f'所选分区的最小外接矩形在格子 {cell} 处缺少底图分块')

    out = Path(output_dir)
    tiles_dir = out / 'tiles'
    tiles_dir.mkdir(parents=True, exist_ok=True)
    tw, th = loaded.grid.tile_size

    tile_entries: list[TileEntry] = []
    for cell in rect_cells:
        tid = loaded.grid.tiles[cell]
        src_path = loaded.images[cell]
        raw_bytes = dev_pack._bytes(loaded.root, src_path, f'tile_{tid}', dev_pack.MAX_PNG_BYTES)
        gray = cv2.imdecode(np.frombuffer(raw_bytes, np.uint8), cv2.IMREAD_GRAYSCALE)
        if gray is None or gray.shape != (th, tw):
            raise ResourceError('corrupt', f'分块 {tid} 无法解码为有效灰度图')
        ok, encoded = cv2.imencode('.png', gray, [int(cv2.IMWRITE_PNG_COMPRESSION), 9])
        if not ok:
            raise ResourceError('invalid', f'分块 {tid} 编码失败')
        png_bytes = encoded.tobytes()
        rel = f'tiles/tile_{tid}.png'
        (out / rel).write_bytes(png_bytes)
        tile_entries.append(TileEntry(
            row=cell[0],
            col=cell[1],
            tile_id=tid,
            file=rel,
            sha256=hashlib.sha256(png_bytes).hexdigest(),
            width=tw,
            height=th,
        ))

    supported_set = set(supported_regions)
    regions = {
        rid: RegionSpec(
            region_id=rid,
            name=f'分区 {rid}',
            tile_ids=all_regions[rid],
            supported=rid in supported_set,
            verified_note='已完成本机参考点与回放核对' if rid in supported_set else '仅完成静态转换，未实测前不可标为支持',
        )
        for rid in selected_rids
    }
    version = loaded.version or 'unknown'
    rid_final = resource_id or f'local:silverpalace_ground_{version}'
    manifest = MapResourceManifest(
        resource_id=rid_final,
        name=name,
        source='local_dev_pack_export',
        license='local_personal_use_only',
        redistributable=False,
        coord_version=version,
        tile_size=(tw, th),
        grid_rows=loaded.grid.grid_rows,
        grid_cols=loaded.grid.grid_cols,
        center_world=loaded.grid.center_world,
        units_per_px=loaded.grid.units_per_px,
        tiles=tuple(tile_entries),
        regions=regions,
    )
    (out / MANIFEST_NAME).write_text(json.dumps(manifest.to_dict(), ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    return out
