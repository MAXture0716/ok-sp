"""把当前地图的普通采集模型按固定掉落归组。靠近只计到访，不代表已入账。"""
import csv
from functools import lru_cache
import json
from math import isfinite
from pathlib import Path

from src.daily_flow.modules import atlas_points
from src.daily_flow.modules.exploration import pack


def _table(root, folder, name, keys=None):
    path = atlas_points.table_path(Path(root), folder, name)
    return {r['Key']: r for r in atlas_points.rows(path) if keys is None or r['Key'] in keys}


def _labels(root, wanted):
    # 文本表有多份，和传送点使用相同的选取规则；只保留本次用到的词条。
    names = {}
    with atlas_points.text_path(Path(root)).open(encoding='utf-8-sig', newline='') as f:
        reader = csv.reader(f)
        header = next(reader, [])
        key, text = header.index('Key'), header.index('TransInfo')
        for row in reader:
            if len(row) > max(key, text) and row[key] in wanted:
                names[row[key]] = row[text].strip('"')
                if len(names) == len(wanted):
                    break
    return names


def _fixed(template, drops):
    """只接入单一固定掉落，不从模型文件名猜测物品。"""
    ids = json.loads(template['DropID'] or '[]')
    if not isinstance(ids, list) or len(ids) != 1:
        return None
    drop = drops.get(str(ids[0]))
    if not drop or drop['SubDrops']:
        return None
    fixed = json.loads(drop['FixedDrop'] or '[]')
    if not isinstance(fixed, list) or len(fixed) != 1:
        return None
    item, _, amount = str(fixed[0]).partition('=')
    if item.isdigit() and amount.isdigit() and int(amount) > 0:
        return item, int(amount)


def _sources(root, used):
    templates = _table(root, '20', 'p_collectiontable', used)
    entries = _table(root, '16', 'c_interactingobjectentrytable')
    actors = _table(root, '16', 'c_interactingactortypetable')
    states = _table(root, '16', 'c_interactingobjecttypetable')
    drops = _table(root, '99', 'p_droptable_system')
    sources = {}
    for key in sorted(templates, key=int):
        template = templates[key]
        entry = entries.get(template['UUID'])
        if not entry:
            continue
        path = actors.get(entry['InteractingActorTypeID'], {}).get('TargetActorPath', '')
        stem = path.rsplit('/', 1)[-1].split('.')[0]
        prefix = 'BP_InteractableActorCollectableNormal_'
        if not stem.startswith(prefix):
            continue
        model = stem[len(prefix):]
        loader = states.get(entry['StateLoaderTypeID'], {}).get('StateLoaderPath', '').split('.')[-1]
        fixed = _fixed(template, drops)
        if fixed:
            item, amount = fixed
        elif template['LiquidValue'] and not template['DropID']:
            # 液体值没有物品表的 ID，不将它伪装成货币或固定掉落。
            item, amount = None, None
        else:
            continue
        sources[key] = dict(template=key, model=model, loader=loader, item=item, amount=amount)
    items = _table(root, '09', 'c_itemuitable', {s['item'] for s in sources.values() if s['item']})
    names = _labels(root, {r['Name'] for r in items.values()})
    for source in sources.values():
        if source['item'] is None:
            source['name'] = source['model'].rstrip('0123456789') + '（液体模型，掉落未核实）'
        else:
            name = names.get(items.get(source['item'], {}).get('Name'))
            if not name:
                raise ValueError('未找到物品名称 ' + source['item'])
            source['name'] = name
    return sources


@lru_cache(maxsize=2)
def materials(root=atlas_points.ROOT):
    """物品菜单名称 → 可访问地图内的点位。u、v 为底图像素，x、y、z 保留表内世界单位。"""
    root = Path(root)
    grid = pack.load_pack(root).grid
    areas = {key: set(json.loads(row['TileIDList'])) for key, row in
             _table(root, '10', 'c_mapregioninfo_sp').items() if row['TileIDList']}
    points = [r for r in _table(root, '99', 'p_worldcollectobjtable').values() if r['BlockID'] in areas]
    sources = _sources(root, {p['TemplateID'] for p in points})
    result = {source['name']: [] for source in sources.values()}
    for row in points:
        source = sources.get(row['TemplateID'])
        if source is None:
            continue
        region = row['BlockID']
        x, y, z = (float(row[k]) for k in ('PosX', 'PosY', 'PosZ'))
        if not all(map(isfinite, (x, y, z))):
            raise ValueError('采集点坐标无效 ' + row['Key'])
        u, v = grid.world_to_map(x, y)
        cell = grid.map_to_tile(u, v)
        if not cell or grid.tiles[cell[:2]] not in areas[region]:
            raise ValueError('采集点超出分区 ' + row['Key'])
        result[source['name']].append(dict(source, id=row['Key'], region=region, x=x, y=y, z=z, u=u, v=v))
    return result


def breakthrough_materials(root=None):
    """突破模板中的普通采集掉落。完整目录仍用于邻点高度校验。"""
    # 当前地图已核对的角色突破采集物。按物品 ID 筛选，避免混入同名食品。
    ids = {'41030001', '41030002', '41030003', '41030004'}
    catalog = materials() if root is None else materials(Path(root))
    return {name: group for name, group in catalog.items()
            if group and all(p['item'] in ids for p in group)}


def require_catalog(*, map_only=False):
    """核对本机地图和传送入口。通用路线无需采集物目录。"""
    try:
        # 即使目录表已缓存，仍重新核对数据包是否存在、版本及分块是否匹配。
        pack.load_pack(atlas_points.ROOT)
        materials.cache_clear()
        atlas_points.load_points.cache_clear()
        names = () if map_only else tuple(breakthrough_materials())
        if not atlas_points.selectable() or (not map_only and not names):
            raise ValueError('没有有效材料或传送入口')
    except pack.PackError as error:
        # 复用公共地图包的脱敏错误，不泄露本机目录。
        raise ValueError(f'采集地图资料不可用：{error}。材料采集和录制未启动，仍可使用巡逻点路线。') from None
    except (OSError, ValueError, KeyError, IndexError, TypeError, StopIteration, AttributeError, OverflowError, RuntimeError, csv.Error):
        raise ValueError('采集地图资料不完整或无法读取，材料采集和录制未启动，仍可使用巡逻点路线。') from None
    return names
