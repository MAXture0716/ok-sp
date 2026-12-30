"""从本地解包表关联传送入口。图标投影与传送落地坐标分开，运行时还要看地图状态。"""
import csv
import json
from functools import lru_cache
from math import dist, hypot, isfinite
from pathlib import Path
import re
import stat

from src.daily_flow.modules.exploration import pack

ROOT = Path(__file__).resolve().parents[3] / 'configs' / 'gather_resources' / ('版本_' + pack.SUPPORTED_VERSION)
KINDS = {'pin': '图钉', 'dungeon': '历练', 'facility': '设施', 'race': '赛道', 'duct': '风道', 'base': '未确认基座'}
NO_TARGET = '请选择目标地点'


CSV_LIMIT = 64 * 1024 * 1024


def checked_file(root, path, limit):
    # 导入后的本机资源仍只读包内普通文件。
    root, path = Path(root), Path(path)
    relative = path.relative_to(root)
    current = root
    for part in ('', *relative.parts[:-1]):
        current /= part
        info = current.lstat()
        if not stat.S_ISDIR(info.st_mode) or getattr(info, 'st_file_attributes', 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
            raise ValueError('地图资料目录不是普通目录')
    info = path.lstat()
    if (not stat.S_ISREG(info.st_mode)
            or getattr(info, 'st_file_attributes', 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
            or not path.resolve().is_relative_to(root.resolve()) or info.st_size > limit):
        raise ValueError('地图资料不是包内普通文件或超过大小上限')
    return path


def checked_csv(root, path):
    return checked_file(root, path, CSV_LIMIT)


def table_path(root, section, stem):
    paths = sorted(root.glob(section+'_*/配置表/'+stem+'__*.csv'))
    if len(paths) != 1:
        raise ValueError('缺少或重复地图表 '+stem)
    return checked_csv(root, paths[0])


def text_path(root):
    paths = [checked_csv(root, p) for p in root.glob('92_*/*/c_zh__*.csv')]
    if not paths:
        raise ValueError('缺少中文物品名称')
    sizes = [(p, p.stat().st_size) for p in paths]
    largest = max(size for _,size in sizes)
    selected = [p for p,size in sizes if size == largest]
    if len(selected) != 1:
        raise ValueError('中文名称表无法唯一确定')
    return selected[0]


def rows(path, *, required=()):
    with path.open(encoding='utf-8-sig', newline='') as f:
        reader = csv.DictReader(f, strict=True)
        header = reader.fieldnames or []
        if (len(set(header)) != len(header) or '' in header
                or not {'Key', *required}.issubset(header)):
            raise ValueError('地图资料表列名缺失或重复')
        seen = set()
        for raw in reader:
            if None in raw or None in raw.values():
                raise ValueError('地图资料表行列不完整')
            row = {k: v.strip('"') for k, v in raw.items()}
            if not row['Key'].strip() or row['Key'] in seen:
                raise ValueError('地图资料表主键缺失或重复')
            seen.add(row['Key'])
            yield row


def pos(raw):
    _, x, y, z = json.loads(raw)
    return float(x), float(y), float(z)


def _pin_offset(raw):
    """只取图钉的相对落点（厘米）。旧表无偏移时仍按入口坐标核验。"""
    match = re.match(r'^Pos=\(X=([-+0-9.eE]+),Y=([-+0-9.eE]+),Z=([-+0-9.eE]+)\)(?:;|$)', raw or '')
    if match:
        try:
            dx, dy, dz = map(float, match.groups())
        except ValueError:
            return 0., 0.
        if hypot(dx, dy) <= 1500 and isfinite(dz):
            return dx, dy
    return 0., 0.


def landing_xy(entry):
    """图标投影保持原坐标，只有落地核验和路线起点用校正值。"""
    return entry.get('landing_xy') or (entry['x'], entry['y'])


@lru_cache(maxsize=2)
def load_points(root=ROOT):
    root = Path(root)
    grid = pack.load_pack(root).grid

    def table(section, stem):
        return {r['Key']: r for r in rows(table_path(root, section, stem))}

    regions = table('10', 'c_mapregioninfo_sp')
    zones = table('99', 'c_subregiondata')
    marks = table('10', 'c_maplandmark')
    icons = table('10', 'c_mapicontable')
    npc = table('13', 'p_functionalnpctable_main')
    info = table('13', 'c_functionalnpcinfo')
    destinations = {}
    shared = {}
    for r in info.values():
        if r['TransmitID'] in npc:
            destinations[r['TransmitID']] = ('facility', r['NameID'], r['IconID'], None)
    for r in table('05', 'c_worlddungeonnpctable').values():
        if r['TeleportPointID'] in npc:
            meta = info[r['UnLockInfoID']]
            code = r['TeleportPointID']
            if code in destinations and destinations[code][0] == 'facility':
                shared[code] = destinations[code]
            destinations[code] = ('dungeon', meta['NameID'], meta['IconID'], None)
    for r in table('02', 'c_horseracetrack').values():
        destinations[r['TeleportPointID']] = ('race', r['TrackName'], '51', None)
    for r in table('99', 'p_ductinstanceobject').values():
        if r['TeleportPointID'] in npc:
            destinations[r['TeleportPointID']] = ('duct', '1840300169', '55', r)
    text = text_path(root)
    names = {r['Key']: r['TransInfo'] for r in rows(text)}
    result = []
    for code, r in npc.items():
        region = r['MapID']
        if region not in regions or r['Type'] != '106':
            continue
        x, y, z = pos(r['Position'])
        click = x, y, z
        if r['TemplateID'] == '241406001' and r['NPCInfoID'] == '13':
            kind, key, icon, duct = 'pin', info['13']['NameID'], '8', None
        elif r['TemplateID'] == '241406002':
            kind, key, icon, duct = destinations.get(code, ('base', '', '', None))
        else:
            continue
        if duct and duct['SubRegionID'] in regions:
            click, region = pos(duct['Location']), duct['SubRegionID']
        u, v = grid.world_to_map(*click[:2])
        cell = grid.map_to_tile(u, v)
        if not cell or grid.tiles[cell[:2]] not in json.loads(regions[region]['TileIDList']):
            raise ValueError('传送入口超出分区 '+code)
        name = names.get(key, '')
        area = names[zones[region]['NameID']]
        nearby = min((a for a in marks.values() if a['MapID'] == region),
                     key=lambda a: dist(click[:2], pos(a['Position'])[:2]))
        ax, ay, _ = pos(nearby['Position'])
        direction = ('东' if click[0] > ax else '西')+('南' if click[1] > ay else '北')
        landmark = names[nearby['TextID']]+direction
        label = landmark if kind in ('pin', 'base') else name
        title = f'{KINDS[kind]} · {area} · {label} · {code}'
        result.append(dict(id=code, code=code, title=title, area=area, region=region, name=name, kind=kind, landmark=landmark,
                           icon=icons.get(icon, {}).get('IconPath', '').split('.')[-1], u=u, v=v, x=x, y=y, z=z))
        if kind == 'pin':
            dx, dy = _pin_offset(r.get('ExtraInfo'))
            if dx or dy:
                result[-1]['landing_xy'] = (x+dx, y+dy)
        if code in shared:
            # 回忆录酒馆和资金筹集指向同一传送基座，界面与核验仍分开。
            extra, name_id, icon_id, _ = shared[code]
            extra_name = names[name_id]
            result.append(dict(result[-1], id=code+'-shop', name=extra_name, kind=extra,
                               title=f'{KINDS[extra]} · {area} · {extra_name} · {code}',
                               icon=icons[icon_id]['IconPath'].split('.')[-1]))
    return sorted(result, key=lambda a: (list(KINDS).index(a['kind']), a['region'], a['id']))


def selectable(root=ROOT):
    return {p['title']: p for p in load_points(root) if p['kind'] != 'base' and p['name'] and p['icon']}
