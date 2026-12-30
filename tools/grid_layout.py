"""只读核对本机分包中的电网布局。默认只取宝箱、机关表，不解压到磁盘或启动任务。

python -I tools/grid_layout.py 导航分包.zip [--positions] [--gates]
默认只显示数量。--positions 显示本机候选坐标。--gates 另读大世界分包核对电门。
"""
import argparse
import csv
import io
import json
import math
import sys
import zlib
from collections import Counter, defaultdict
from dataclasses import asdict
from hashlib import sha256
from pathlib import Path
from zipfile import BadZipFile, ZipFile

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from src.daily_flow.modules.exploration.gate_layout import Frame, match
from src.daily_flow.modules.exploration.grid_layout import locate, unlock_pair

_MIB = 1024 * 1024


def _one(archive, prefix, suffix, limit):
    entry, = [i for i in archive.infolist() if i.filename.startswith(prefix) and i.filename.endswith(suffix)]
    if entry.file_size > limit:
        raise ValueError('分包或表格超过上限')
    return entry


def _part(archive, number, limit=32 * _MIB):
    manifest = archive.read(_one(archive, 'SHA256SUMS.txt', 'SHA256SUMS.txt', 65536)).decode('utf-8-sig')
    entry = _one(archive, f'分包/{number}_', '.zip', limit)
    digest, = [line.split()[0] for line in manifest.splitlines()
               if len(line.split(maxsplit=1)) == 2 and line.split(maxsplit=1)[1] == entry.filename]
    data = archive.read(entry)
    if sha256(data).hexdigest() != digest.lower():
        raise ValueError('分包校验未通过')
    return ZipFile(io.BytesIO(data))


def _unique(pairs):
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError('资料包含重复字段')
    return obj


def _load(archive):
    with _part(archive, '12') as chest:
        entry = _one(chest, '12_宝箱与探索点/configs/p_worldcollectobjtable__', '.json', 8 * _MIB)
        records = json.loads(chest.read(entry), object_pairs_hook=_unique)['Rows']
    with _part(archive, '13') as puzzles:
        entries = [e for e in puzzles.infolist()
                   if e.filename.startswith('13_解谜与机关/json/puzzle_container/') and e.filename.endswith('.json')]
        if (not entries or len(entries) > 4096 or sum(e.file_size for e in entries) > 64 * _MIB
                or any(e.file_size > 2 * _MIB for e in entries)):
            raise ValueError('机关资料缺失或超过上限')
        by_id = defaultdict(list)
        for entry in entries:
            data = json.loads(puzzles.read(entry), object_pairs_hook=_unique)
            for item in data['Exports']:
                if item['Type'] == 'SPPuzzleContainer':
                    properties = item['Properties']
                    number = properties.get('InstanceID')
                    if type(number) is int and number > 0:
                        by_id[number].append(properties)
    if not by_id or not isinstance(records, dict) or not records:
        raise ValueError('未找到收集点或机关容器')
    return records.values(), by_id


def _frames(archive):
    # 只读取大世界这一款静态门框。其他变体没有核实轴向和门洞宽度。
    suffix = ".SM_Int_Gen_Puzzle_PoweredDoor_A_Metal_01'"
    with _part(archive, '01', 256 * _MIB) as main:
        table = _one(main, '01_大世界地图/全库场景组件_', '.csv', 512 * _MIB)
        with main.open(table) as raw, io.TextIOWrapper(raw, encoding='utf-8-sig', newline='') as stream:
            reader = csv.DictReader(stream)
            if not reader.fieldnames or len(set(reader.fieldnames)) != len(reader.fieldnames):
                raise ValueError('重复列或无表头')
            result = []
            for row in reader:
                if ('/SP_OW_Main/' not in row['虚拟路径'] or row['组件类型'] != 'StaticMeshComponent'
                        or not row['网格引用'].endswith(suffix)):
                    continue
                x, y, z, w = (float(row['World_Rot'+axis]) for axis in 'XYZW')
                scale = [float(row['World_Scale'+axis]) for axis in 'XYZ']
                center = tuple(float(row['World_Translate'+axis]) for axis in 'XYZ')
                if not (all(math.isfinite(n) for n in center) and all(abs(n-1) < 1e-5 for n in scale)
                        and math.hypot(x, y) < 1e-6 and abs(math.hypot(z, w)-1) < 1e-5):
                    raise ValueError('未支持的门框变换')
                result.append(Frame(center, math.degrees(2*math.atan2(z, w))))
                if len(result) > 1024:
                    raise ValueError('门框数量超限')
            return result


def _gates(by_id, frames):
    # 两份机关数据若对到同一扇门，两份都不选。
    matches = defaultdict(list)
    for number, copies in by_id.items():
        if len(copies) == 1 and (gate := match(copies[0], frames)):
            frame, = (f for f in frames if math.dist(gate.gate, f.center) < 15)
            matches[frame].append((number, gate))
    return {rows[0][0]: asdict(rows[0][1]) for rows in matches.values() if len(rows) == 1}


def inspect(path, *, positions=False, gates=False):
    with ZipFile(path) as archive:
        records, by_id = _load(archive)
        if gates:
            frames = _frames(archive)
    links = [r for r in records if r.get('CollectUnlockType') == 2]
    counts = Counter()
    candidates = {}
    for record in links:
        pair = unlock_pair(record)
        if not pair:
            counts['无效参数'] += 1
            continue
        number, target = pair
        matches = by_id.get(number, [])
        if len(matches) != 1:
            counts['容器有多个版本' if matches else '缺少容器'] += 1
            continue
        objects = matches[0].get('PuzzleObjects', [])
        if sum(1 for obj in objects if obj.get('PuzzleObjectID') == target) != 1:
            counts['关联对象不唯一或缺失'] += 1
            continue
        # 世界单位的资料关联阈值，与角色到达半径无关。
        layout = locate(record, matches[0], frame_tolerance=50)
        if layout is None:
            counts['其他类型或几何待核实'] += 1
        else:
            counts['电网布局候选'] += 1
            candidates.setdefault(number, []).append(asdict(layout))
    result = {'带机关参数的记录': len(links), '核对结果': dict(counts)}
    if positions:
        result['本机候选坐标'] = candidates
    if gates:
        doors = _gates(by_id, frames)
        result['同款门框'] = len(frames)
        result['电门布局候选'] = len(doors)
        if positions:
            result['本机电门坐标'] = doors
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('package', type=Path)
    parser.add_argument('--positions', action='store_true')
    parser.add_argument('--gates', action='store_true', help='另读大世界分包，核对单核心电门')
    args = parser.parse_args()
    try:
        summary = inspect(args.package, positions=args.positions, gates=args.gates)
    except (OSError, BadZipFile, zlib.error, csv.Error, ValueError, TypeError, KeyError,
            AttributeError, RuntimeError, OverflowError):
        parser.error('无法核对本机资料，请检查分包版本、格式和完整性')
    print(json.dumps(summary, ensure_ascii=False, indent=2, allow_nan=False))


if __name__ == '__main__':
    main()
