"""工坊采集路线。只交换轨迹数据，导入不会自动启用或执行。"""
import json
import re
import stat
from hashlib import sha256
from math import dist, isfinite
from pathlib import Path

from src.daily_flow.modules import gather_route as routes
from src.atomic_io import atomic_write_bytes
from src import workshop
from src import workshop_route_data as shared
from src.workshop_cloud import ROUTE_LIMIT, ROUTE_TYPE, _read_json, parse

KIND, SCHEMA = ROUTE_TYPE
LEGACY = 1
MAX = 32*1024*1024
KEYS = {'move_forward':'W', 'move_backward':'S', 'move_left':'A', 'move_right':'D',
        'jump':'空格', 'sprint':'Shift'}
FIELDS = ('version','origin','points','checks','material','destination','target_id','target_xyz',
          'complete','start_world_xyz','end_world_xyz','atlas_heading','duration_ms',
          'window_resolution','events','trajectory','line_number')


class RouteUnavailable(ValueError):
    """只包含本地生成的提示，可直接展示。"""


def title(data):
    return f"{data['material']} · 第{data['line_number']}号线"


KEPT = '旧路线编号.json'


def _kept_numbers():
    """删路线之前记下的旧编号：{第几格: [文件摘要, 编号]}。"""
    try:
        found = json.loads((routes.ROOT/KEPT).read_text(encoding='utf-8'))
    except (OSError, ValueError, RecursionError):
        return {}
    return found if isinstance(found, dict) else {}


def _raw(slot):
    return (routes.folder(slot)/'轨迹.json').read_bytes()


def keep_numbers():
    """没写编号的旧录制，编号靠排在前面有几条来数。删掉一条之前先记下现在各是几号，剩下的就不会串成另一条。原文件不改。"""
    kept = {str(slot): [sha256(raw).hexdigest(), data['line_number']] for slot, data in local(with_slot=True)
            if 'line_number' not in json.loads(raw := _raw(slot))}
    if kept:
        atomic_write_bytes(routes.ROOT/KEPT, json.dumps(kept, ensure_ascii=False).encode('utf-8'))


def _kept(slot, kept):
    try:
        digest, number = kept[str(slot)]
        return number if type(number) is int and digest == sha256(_raw(slot)).hexdigest() else None
    except (KeyError, TypeError, ValueError, OSError):
        return None


def local(*, with_slot=False):
    counts, kept = {}, _kept_numbers()
    for slot in range(1,100):
        if not (routes.folder(slot)/'轨迹.json').is_file():
            continue
        try:
            data = routes.load(slot,'轨迹')
            name = data.get('material')
            if not isinstance(name,str) or not name or not data.get('destination'):
                continue
            number = data.setdefault('line_number', _kept(slot, kept) or counts.get(name,0)+1)
            if type(number) is not int or not 1 <= number <= 99999:
                continue
            counts[name] = max(counts.get(name,0),number)
            yield (slot, data) if with_slot else data
        except (OSError,ValueError,RuntimeError,TypeError,KeyError,AttributeError,RecursionError):
            continue


def next_number(name):
    return 1+max((d['line_number'] for d in local() if d['material']==name),default=0)


def catalog():
    from src.daily_flow.modules import atlas_points, harvest_materials
    return set(harvest_materials.breakthrough_materials()),set(atlas_points.selectable())


def _catalog_for(data):
    if data.get('material') == shared.GENERIC:
        from src.daily_flow.modules import atlas_points
        return {shared.GENERIC}, set(atlas_points.selectable())
    return catalog()


def check_shared(data):
    shared.validate(data)
    from src.daily_flow.modules import atlas_points, atlas_icons
    try:
        materials, ports = _catalog_for(data)
        entry = atlas_points.selectable().get(data['destination'])
    except (OSError, ValueError, RuntimeError, KeyError) as exc:
        raise RouteUnavailable('请先在「跑图 → 地图资料」中导入本机地图并重启助手') from exc
    if data['material'] not in materials or data['destination'] not in ports or not entry:
        raise RouteUnavailable('本机地图中找不到这条路线的材料或传送点')
    if dist(data['start_world_xy'], atlas_points.landing_xy(entry)) > 600:
        raise RouteUnavailable('路线起点与传送点不一致')
    if not atlas_icons.has_template(atlas_points.ROOT, entry):
        raise RouteUnavailable('本机缺少这条路线的传送点图标，请补齐地图资料')
    return data


def checked(data):
    if not isinstance(data, dict):
        raise ValueError('采集路线格式无效')
    if 'map_version' in data:
        return check_shared(data)
    from src.daily_flow.modules import gather_track
    materials,ports = _catalog_for(data)
    try:
        d = {k:data[k] for k in FIELDS if k in data}
        if d['material'] not in materials or d['destination'] not in ports:
            raise ValueError('本地地图找不到材料或传送入口')
        if type(d['line_number']) is not int or not 1 <= d['line_number'] <= 99999:
            raise ValueError('路线名称无效')
        if type(d['version']) is not int or not isinstance(d['checks'],list):
            raise ValueError('路线格式无效')
        routes.validate(d)
        gather_track.Tracker(d['origin'])
        for check in d['checks']:
            gather_track.Tracker(check['anchor'])
        if d['version']==2:
            if d['complete'] is not True or not 0 <= d['duration_ms'] <= 3601000:
                raise ValueError('录制时长无效')
            if 'atlas_heading' in d and not isfinite(d['atlas_heading']):
                raise ValueError('起始朝向无效')
            for e in d['events']:
                if e['action'] not in (*KEYS,'wait','camera_turn'):
                    raise ValueError('包含不支持的动作')
                if e['type']=='press' and not 0 <= e['duration_ms'] <= 3601000:
                    raise ValueError('按键时长无效')
        return d
    except (KeyError,TypeError,AttributeError,OverflowError,IndexError,RecursionError,RuntimeError) as exc:
        raise ValueError('路线数据不完整或无效') from exc


def encode(data):
    return json.dumps(data,ensure_ascii=False,sort_keys=True,allow_nan=False,separators=(',',':')).encode()


def local_route(data):
    """只将验证过的手动录制转换为回放用纯数据，保留原录制文件。"""
    if data.get('version') != 2 or data.get('target_id') is not None or data.get('target_xyz') is not None:
        raise RouteUnavailable('请用「录制新路线」手动录制后再跑图。')
    route = shared.portable(data)
    share_package(route)
    return route


def identity(data):
    return sha256(encode(data)).hexdigest()


def package(data):
    if 'map_version' in data:
        return share_package(data)
    raw = encode(dict(kind=KIND,schema=LEGACY,data=checked(data)))
    if len(raw)>MAX:
        raise ValueError('路线文件超过 32 MB')
    return raw


def share_package(data):
    value = check_shared(data) if 'map_version' in data else check_shared(shared.portable(checked(data)))
    raw = encode(dict(kind=KIND, schema=SCHEMA, data=value))
    if len(raw) > ROUTE_LIMIT:
        raise ValueError('分享文件超过 2 MiB，请分段录制')
    return raw


def share_code(value):
    text = str(value).strip().upper().removeprefix('SP-')
    if not re.fullmatch('[1-9][0-9]{0,11}', text):
        raise RouteUnavailable('请输入有效分享码，例如 SP-123')
    return 'SP-' + text


def next_version(current):
    parts = list(workshop.version(current))
    for i in (2, 1, 0):
        if parts[i] < 999999:
            parts[i] += 1
            return '.'.join(map(str, parts))
        parts[i] = 0
    raise RouteUnavailable('版本号已到上限，无法继续更新')


def original(client, code):
    """必须是本账号的同码路线。退回和已下架版本也占用版本号。"""
    if not client.token:
        raise RouteUnavailable('请先到创意工坊登录 GitHub')
    code = share_code(code)
    doc = client.request('works/' + code[3:])
    try:
        rows = doc['versions']
        if (not isinstance(rows, list) or not rows or not doc['user']['login']
                or any(row.get('mine') != 1 for row in rows)):
            raise ValueError
        works = tuple(map(parse, rows))
        if any(w.code != code or w.id != works[0].id or w.kind != KIND
               or w.author != doc['user']['login'] or not re.fullmatch('route-[a-f0-9]{16}', w.id)
               for w in works):
            raise ValueError
    except (KeyError, TypeError, AttributeError, ValueError, OverflowError):
        raise RouteUnavailable('只能更新当前账号在此工坊投稿的采集路线，请核对分享码') from None
    if any(item.status == 'pending' for item in works):
        raise RouteUnavailable('这个分享码已有待审版本，请先查看我的投稿')
    return max(works, key=lambda item: workshop.version(item.version))


def publish(client, data, description, *, code='', version='', notes='', name=''):
    """明确确认后只提交路线 JSON。服务端审核后才能被其他玩家下载。"""
    if not client.token:
        raise ValueError('请先到创意工坊登录 GitHub')
    raw = share_package(data)
    if not isinstance(description, str) or not 1 <= len(description.strip()) <= 1600:
        raise ValueError('请填写路线说明，最多 1600 字')
    if not isinstance(notes, str) or len(notes.strip()) > 500:
        raise RouteUnavailable('更新说明最多 500 字')
    if not isinstance(version, str) or not isinstance(code, (int, str)) or type(code) is bool:
        raise RouteUnavailable('请核对分享码和版本号')
    prior = original(client, code) if code != '' else None
    if not isinstance(name, str):
        raise RouteUnavailable('请核对路线标题')
    name = name.strip() or (prior.name if prior else title(data))
    if not name.isprintable() or len(name) > 48 or '<' in name or '>' in name:
        raise RouteUnavailable('标题最多 48 个字，不能包含尖括号或控制字符')
    version = version.strip() or (next_version(prior.version) if prior else '1.0.0')
    if not re.fullmatch(r'(?:0|[1-9][0-9]{0,5})(?:\.(?:0|[1-9][0-9]{0,5})){2}', version):
        raise RouteUnavailable('请填写三段数字的版本号，例如 1.0.1')
    if prior and workshop.version(version) <= workshop.version(prior.version):
        raise RouteUnavailable('版本号必须高于原作的 ' + prior.version)
    quota = client.request('publish/quota')
    if (not isinstance(quota, dict) or type(quota.get('routeLimit')) is not int
            or quota['routeLimit'] < len(raw)):
        raise ValueError('当前工坊还不支持这份采集路线，请先导出 JSON')
    if type(quota.get('remaining')) is not int or quota['remaining'] < 0:
        raise ValueError('无法确认剩余投稿次数，未提交路线')
    if quota['remaining'] == 0:
        raise ValueError('本轮投稿次数已用完，请稍后再试')
    category = '跑图路线' if data['material'] == shared.GENERIC else '采集路线'
    info = dict(title=name, description=description.strip(), category=category,
                tags=data['material'], notes=notes.strip(), minimum='0.0.42', version=version,
                slug=prior.id if prior else 'route-'+sha256(raw).hexdigest()[:16])
    if prior:
        info['expected'] = prior.id
    response = client.request('publish', info, route_file=raw)
    code = response.get('code') if isinstance(response, dict) else None
    if (not isinstance(code, str) or not re.fullmatch(r'SP-[1-9][0-9]{0,11}', code)
            or prior and code != prior.code):
        raise ValueError('未收到有效分享码，请先查看我的投稿，勿重复提交')
    return code


def read(path):
    path = Path(path)
    if path.stat().st_size>MAX:
        raise ValueError('路线文件超过 32 MB')
    raw = path.read_bytes()
    if len(raw) > MAX:
        raise ValueError('路线文件超过 32 MB')
    doc = _read_json(raw.removeprefix(b'\xef\xbb\xbf'))
    if (isinstance(doc,dict) and 'kind' not in doc and 'schema' not in doc and
            'map_version' not in doc and 'points' in doc and type(doc.get('version')) is int
            and doc['version'] in (1, 2)):
        # 原始轨迹没有工坊外层。旧录制优先沿用原线路号，否则分配稳定的显示名。
        if 'line_number' not in doc:
            n = doc.get('route_id')
            if type(n) is not int or not 1 <= n <= 99999:
                match = re.fullmatch(r'路线([0-9]{1,5})',path.parent.name)
                n = int(match[1]) if match else 1
            doc['line_number'] = n
        return checked(doc)
    if (not isinstance(doc,dict) or set(doc) != {'kind','schema','data'} or doc.get('kind')!=KIND
            or type(doc.get('schema')) is not int or doc['schema'] not in (LEGACY, SCHEMA)):
        raise ValueError('请选择从工坊导出的采集路线 JSON')
    if doc['schema'] == SCHEMA:
        if len(raw) > ROUTE_LIMIT:
            raise ValueError('采集路线分享文件超过 2 MiB')
        return check_shared(doc['data'])
    if isinstance(doc['data'], dict) and 'map_version' in doc['data']:
        raise ValueError('路线类型和版本不符')
    return checked(doc.get('data'))


def save(data):
    raw = package(data)
    path = routes.ROOT/'工坊'/(sha256(raw).hexdigest()+'.json')
    if path.exists():
        if path.stat().st_size != len(raw) or path.read_bytes() != raw:
            raise ValueError('本地已有同名路线但内容不同，未覆盖')
    else:
        routes._save(path,raw)
    return title(data)


def save_shared(data):
    shared.validate(data)
    return save(data)


def library():
    seen = set()
    for source,items in [('本地',local()), ('社区',sorted((routes.ROOT/'工坊').glob('*.json')))]:
        for item in items:
            try:
                d = checked(item) if source=='本地' else read(item)
                key = identity(d)
                if key not in seen:
                    seen.add(key)
                    yield key,source,d
            except (ValueError,OSError,RecursionError):
                continue


def _choice_bytes(path, *, writing=False):
    """只有明确不存在才按首次使用处理。文件在读取中消失也要停下。"""
    try:
        info = path.lstat()
    except FileNotFoundError:
        return None
    if not stat.S_ISREG(info.st_mode):
        raise RouteUnavailable('「工坊选用.json」不是普通文件，请检查路线目录。')
    if writing and not info.st_mode & 0o222:
        raise RouteUnavailable('「工坊选用.json」为只读，未更改选用路线。')
    return path.read_bytes()


def _valid_choice(name, key):
    return (isinstance(name, str) and bool(name) and name == name.strip() and name.isprintable()
            and isinstance(key, str) and re.fullmatch('[0-9a-f]{64}', key) is not None)


def _read_choices(path):
    try:
        raw = _choice_bytes(path)
    except OSError:
        raise RouteUnavailable('无法读取「工坊选用.json」，请检查文件和访问权限。') from None
    if raw is None:
        return {}, None
    try:
        data = _read_json(raw)
        if isinstance(data, dict) and all(_valid_choice(name, key) for name, key in data.items()):
            return data, raw
    except (ValueError, RecursionError):
        pass
    raise RouteUnavailable('「工坊选用.json」已损坏或格式不支持，请先备份并修复选用记录。')


def choices(*, strict=False):
    """只供路线库显示。读不出选用标记时仍可浏览、导入和预览。"""
    try:
        return _read_choices(routes.ROOT/'工坊选用.json')[0]
    except RouteUnavailable:
        if strict:
            raise
        return {}


def select(material, key):
    path = routes.ROOT/'工坊选用.json'
    use, original = _read_choices(path)
    if key is None:
        if material not in use:
            return
        del use[material]
    elif _valid_choice(material, key):
        if use.get(material) == key:
            return
        use[material] = key
    else:
        raise RouteUnavailable('材料或路线编号无效，未更改选用路线。')
    _save_choices(path, use, original)


def forget_choices(gone):
    """仅清掉在本地和工坊都已不存在的路线，保留其他材料的选用。"""
    if not gone:
        return
    path = routes.ROOT/'工坊选用.json'
    use, original = _read_choices(path)
    kept = {name: key for name, key in use.items() if key not in gone}
    if kept != use:
        _save_choices(path, kept, original)


def _save_choices(path, use, original):
    def unchanged():
        if _choice_bytes(path, writing=True) != original:
            raise RouteUnavailable('「工坊选用.json」已变动，请重新打开路线库。')

    try:
        atomic_write_bytes(path, encode(use), before_replace=unchanged)
    except OSError:
        raise RouteUnavailable('无法保存「工坊选用.json」，请检查磁盘空间和文件权限。') from None


def selected(material):
    # None 会让自动采集转入地图规划，读取失败必须明确告知并停止。
    use, _ = _read_choices(routes.ROOT/'工坊选用.json')
    key = use.get(material)
    if key is None:
        return None
    for digest,_,data in library():
        if digest==key and data['material']==material:
            return data
    raise ValueError('已选路线变更或不可用，请到创意工坊重新选择')


def for_material(material):
    """列出该材料的全部路线（本地、社区），供多选使用。"""
    return sorted(((digest, source, data) for digest, source, data in library()
                   if data['material'] == material and isinstance(material, str)),
                  key=lambda v: (v[2]['line_number'], v[1], v[0]))


def chosen(material, keys):
    """按配置里的摘要顺序返回所选路线，只认属于所选材料的项。"""
    wanted = list(dict.fromkeys(k for k in (keys or ()) if isinstance(k, str)))
    if not wanted:
        return []
    found = {digest: data for digest, _, data in for_material(material)}
    return [found[key] for key in wanted if key in found]


def replace_selection(material, keys, existing):
    """只替换当前材料的勾选，其他材料保留。"""
    current = {digest for digest, _, _ in for_material(material)}
    kept = [key for key in (existing or ()) if key not in current]
    return kept + list(dict.fromkeys(key for key in keys if isinstance(key, str)))


def preview(data):
    d = checked(data)
    metres = sum(dist(a,b) for a,b in zip(d['points'],d['points'][1:]))
    destination = d['destination'].rsplit(' · ',1)[0]
    lines = [title(d), '起点  '+destination, f"路程  {metres:.1f} 米    {len(d['points'])} 个轨迹点"]
    if 'map_version' in d:
        lines += [f"地图版本  {d['map_version']}", '只含路线与动作，按本机地图定位',
                  f"跳跃 {sum(a[1]=='jump' for a in d['actions'])} 次 · 冲刺 {sum(a[1]=='sprint' for a in d['actions'])} 次"]
    elif d['version']==1:
        lines.append('旧版轨迹，未记录时长和按键')
    else:
        lines.append(f"用时  {d['duration_ms']/1000:.1f} 秒")
        lines.append('')
        for e in d['events']:
            if e['type']=='press' and e['action'] in KEYS:
                direction = ''
                if (type(e.get('heading')) in (int,float) and isfinite(e['heading'])
                        and 'atlas_heading' in d and e['action'].startswith('move_')):
                    angle = (e['heading']+d['atlas_heading']+
                             {'move_forward':0,'move_right':90,'move_backward':180,'move_left':270}[e['action']])
                    facing = ('北','东北','东','东南','南','西南','西','西北')[round(angle/45)%8]
                    direction = f'    起步向{facing}'
                lines.append(f"{e['time_ms']/1000:6.2f} 秒    {KEYS[e['action']]}    按住 {e['duration_ms']/1000:.2f} 秒{direction}")
            if len(lines)>150:
                lines.append('更多按键见路线文件')
                break
    return '\n'.join(lines)


def preview_shared(data):
    shared.validate(data)
    return preview(data)


def online(client, code=''):
    if code:
        items = (client.by_code(int(code)),)
    else:
        items,_ = client.listing()
    return [item for item in items if item.kind == KIND and item.schema in (LEGACY, SCHEMA)
            and client.supports_preview(item) and item.status=='published' and item.compatible
            and 0 < item.size <= (ROUTE_LIMIT if item.schema == SCHEMA else workshop.LIMIT)]


def download(client,item):
    if item.kind != KIND or item.schema not in (LEGACY, SCHEMA):
        raise ValueError('该作品不是采集路线')
    # Client.data 核验发布状态、文件大小、摘要和外层类型。
    if item.schema == SCHEMA:
        from src.workshop_installed import download as exact_download
        data = exact_download(client, item)
    else:
        data = client.data(item)
    return check_shared(data) if item.schema == SCHEMA else checked(data)
