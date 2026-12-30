"""材料目录的本机离线导入；不读取或复制代码、私人配置、AGY 路网或其他资料。"""
import csv
import os
from pathlib import Path
import shutil
import stat
import tempfile

from src.daily_flow.modules import atlas_points, harvest_materials
from src.daily_flow.modules.exploration import pack

CSV_LIMIT = atlas_points.CSV_LIMIT
TOTAL_LIMIT = 512 * 1024 * 1024
# 与传送表和采集目录读取方逐项对应；不扫描其他表，更不复制整个资料目录。
TABLES = (
    ('10', 'c_mapregioninfo_sp'), ('99', 'c_subregiondata'), ('10', 'c_maplandmark'),
    ('10', 'c_mapicontable'), ('13', 'p_functionalnpctable_main'), ('13', 'c_functionalnpcinfo'),
    ('05', 'c_worlddungeonnpctable'), ('02', 'c_horseracetrack'), ('99', 'p_ductinstanceobject'),
    ('20', 'p_collectiontable'), ('16', 'c_interactingobjectentrytable'),
    ('16', 'c_interactingactortypetable'), ('16', 'c_interactingobjecttypetable'),
    ('99', 'p_droptable_system'), ('09', 'c_itemuitable'), ('99', 'p_worldcollectobjtable'),
)


class GatherResourceError(ValueError):
    def __init__(self, code, message):
        super().__init__(message)
        self.code = code


def _checked(path, *, directory=False):
    info = path.lstat()
    if (not (stat.S_ISDIR if directory else stat.S_ISREG)(info.st_mode)
            or getattr(info, 'st_file_attributes', 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT):
        raise GatherResourceError('unsafe', '只接受普通本机目录和文件，不接受链接或重解析点')
    return info


def _checked_file(root, path, limit):
    relative = path.relative_to(root)
    parent = root
    for part in relative.parts[:-1]:
        parent /= part
        _checked(parent, directory=True)
    info = _checked(path)
    if not path.resolve().is_relative_to(root) or info.st_size > limit:
        raise GatherResourceError('unsafe', '资料文件越界或超过大小上限')
    return info.st_size


def _input_files(root, *, importing=False):
    # pack 已检查版本、几何参数、实际分块标识及 PNG 首部。
    _checked(root, directory=True)
    loaded = pack.load_pack(root)
    root = loaded.root
    selected = [(p, pack.MAX_JSON_BYTES) for p in loaded.map_tables]
    selected.extend((p, pack.MAX_PNG_BYTES) for p in loaded.images.values())
    duplicates = {}

    def select(name, matches):
        if not matches:
            raise GatherResourceError('incomplete', f'缺失采集资料表：{name}')
        if len(matches) > 1:
            if (not importing or name not in ('p_functionalnpctable_main', 'c_itemuitable', 'c_zh')
                    or len({p.parent for p in matches}) != 1):
                raise GatherResourceError('invalid', f'重复的采集资料表：{name}')
            # 文件名仅用于固定暂存顺序。所有候选通过等价校验后才可安装。
            matches.sort()
            duplicates[name] = matches
        selected.append((matches[0], CSV_LIMIT))

    for section, name in TABLES:
        select(name, list(root.glob(section + '_*/配置表/' + name + '__*.csv')))
    labels = list(root.glob('92_*/*/c_zh__*.csv'))
    if not labels:
        raise GatherResourceError('incomplete', '缺少中文名称表')
    # 沿用运行时的最大中文表规则，导入时另核对并列候选的完整内容。
    sizes = [(p, _checked_file(root, p, CSV_LIMIT)) for p in labels]
    largest = max(size for _, size in sizes)
    select('c_zh', [p for p, size in sizes if size == largest])
    total = sum(_checked_file(root, path, limit) for path, limit in selected)
    total += sum(_checked_file(root, p, CSV_LIMIT) for paths in duplicates.values() for p in paths[1:])
    if total > TOTAL_LIMIT:
        raise GatherResourceError('invalid', '采集资料超过总大小上限')
    return loaded, selected, duplicates, total


def _table_values(name, path, items):
    if name == 'c_zh':
        with path.open('rb') as stream:
            return stream.read(CSV_LIMIT + 1)
    if name == 'c_itemuitable':
        # 所有主键都要对应，只核对完整采集目录实际使用的名称。
        return {r['Key']: r['Name'] if r['Key'] in items else None
                for r in atlas_points.rows(path, required=('Name',))}
    # 传送入口的 ExtraInfo 可能包含落点偏移，旧表缺少这一列时按空值比较。
    fields = ('MapID', 'Position', 'TemplateID', 'NPCInfoID')
    return {r['Key']: tuple(r[k] for k in fields) + (r.get('ExtraInfo', ''),) if r['Type'] == '106' else r['Type']
            for r in atlas_points.rows(path, required=('Type', *fields))}


def _check_duplicates(root, staged, duplicates):
    items = set()
    if 'c_itemuitable' in duplicates:
        try:
            catalog = harvest_materials.materials(staged)
            items = {p['item'] for group in catalog.values() for p in group if p['item']}
        finally:
            harvest_materials.materials.cache_clear()
    for name, paths in duplicates.items():
        expected = _table_values(name, staged / paths[0].relative_to(root), items)
        for path in paths[1:]:
            _checked_file(root, path, CSV_LIMIT)
            if _table_values(name, path, items) != expected:
                raise GatherResourceError('invalid', f'采集资料表内容冲突：{name}')


def _icons(root, catalog_root, total):
    # 仅检查采集图标时加载 OpenCV，普通地图命令可在纯 Python 环境中使用。
    from src.daily_flow.modules import atlas_icons

    # 只选实际可选入口识别所用的精确名称，不复制整个图片目录（也不随包分发）。
    atlas_points.load_points.cache_clear()
    ports = atlas_points.selectable(catalog_root)
    names = {atlas_icons.template_name(port) for port in ports.values()} - {None}
    icons = {}
    for name in sorted(names):
        paths = atlas_icons.template_paths(root, name)
        if len(paths) > 1:
            raise GatherResourceError('invalid', '传送入口图标重复，无法确定使用哪一个')
        if paths:
            path = paths[0]
            total += _checked_file(root, path, atlas_icons.MAX_BYTES)
            if total > TOTAL_LIMIT:
                raise GatherResourceError('invalid', '采集资料超过总大小上限')
            icons[name] = path
    return icons


def _validate(root):
    from src.daily_flow.modules import atlas_icons

    loaded, _, _, total = _input_files(root)
    icons = _icons(loaded.root, loaded.root, total)
    # 解码真实待安装文件，读取所有当前消费的采集和传送数据，不把只有地图首部当做有效目录。
    pack.load_ground(loaded)
    for path in icons.values():
        try:
            atlas_icons.decode_template(loaded.root, path)
        except (ValueError, OSError):
            raise GatherResourceError('invalid', '传送入口图标损坏，未启用新资料') from None
    try:
        ports = atlas_points.selectable(loaded.root)
        catalog = harvest_materials.breakthrough_materials(loaded.root)
        if not ports or not catalog:
            raise ValueError('empty catalog')
    finally:
        atlas_points.load_points.cache_clear()
        harvest_materials.materials.cache_clear()
    ready = sum(atlas_icons.template_name(port) in icons for port in ports.values())
    return {'ports_with_icon_template': ready, 'ports_without_icon_template': len(ports) - ready,
            'icon_hint': ('部分或全部传送入口缺少图标模板；仅有坐标不能自动选择入口' if ready < len(ports)
                          else '已导入入口图标模板；仍须实时复核画面及落点'),
            'catalog_ready': True, 'version': loaded.version,
            'tile_count': len(loaded.images), 'materials': len(catalog), 'ports': len(ports)}


def _safe_error(error):
    if isinstance(error, GatherResourceError):
        return error
    if isinstance(error, pack.PackError):
        return GatherResourceError(error.code, str(error))
    return GatherResourceError('invalid', '采集资料不完整、无法校验或无法写入；未启用新资料')


def _target(store=None):
    base = atlas_points.ROOT.parent if store is None else Path(store).expanduser().absolute()
    # 默认保护目录的 configs 及 gather_resources 均不得是链接。
    if base == atlas_points.ROOT.parent and base.parent.exists():
        _checked(base.parent, directory=True)
    if base.exists() or base.is_symlink():
        _checked(base, directory=True)
    return base / atlas_points.ROOT.name


def status(store=None):
    try:
        target = _target(store)
        if not target.exists():
            raise GatherResourceError('missing', '未导入采集目录；可使用 import-gather 导入有权本机使用的资料')
        result = _validate(target)
        return {**result, 'local_only': True, 'navigation_included': False}
    except (GatherResourceError, pack.PackError, OSError, RuntimeError, ValueError, KeyError,
            IndexError, TypeError, OverflowError, AttributeError, StopIteration, csv.Error) as error:
        raise _safe_error(error) from None


def _copy_files(root, staged, files, total=0):
    for path, limit in files:
        _checked_file(root, path, limit)
        destination = staged / path.relative_to(root)
        destination.parent.mkdir(parents=True, exist_ok=True)
        with path.open('rb') as stream:
            content = stream.read(limit + 1)
        total += len(content)
        if len(content) > limit or total > TOTAL_LIMIT:
            raise GatherResourceError('invalid', '资料读取时超过大小上限')
        destination.write_bytes(content)
    return total


def install(source, store=None, *, replace=False, local_only=False):
    if local_only is not True:
        raise GatherResourceError('authorization', '仅导入自己有权本机使用的资料，请明确加 --local-only')
    stage = backup = None
    preserve = committed = False
    try:
        source = Path(source).expanduser().absolute()
        target = _target(store)
        if target.exists() or target.is_symlink():
            _checked(target, directory=True)
            if not replace:
                raise GatherResourceError('exists', '已有采集资料；如确需替换，请关闭助手后加 --replace')
        loaded, files, duplicates, total = _input_files(source, importing=True)
        installed = target.resolve()
        if loaded.root.is_relative_to(installed) or installed.is_relative_to(loaded.root):
            raise GatherResourceError('unsafe', '源目录与安装资料目录不能包含对方')
        target.parent.mkdir(parents=True, exist_ok=True)
        _checked(target.parent, directory=True)
        stage = Path(tempfile.mkdtemp(prefix='.gather-stage-', dir=target.parent))
        next_dir = stage / target.name
        next_dir.mkdir()
        copied = _copy_files(loaded.root, next_dir, files)
        _check_duplicates(loaded.root, next_dir, duplicates)
        # 用暂存目录里已核验的唯一一份表选择源图标，安装目录仍执行严格校验。
        from src.daily_flow.modules import atlas_icons
        icons = _icons(loaded.root, next_dir, total)
        _copy_files(loaded.root, next_dir, ((p, atlas_icons.MAX_BYTES) for p in icons.values()), copied)
        result = _validate(next_dir)
        if target.exists() or target.is_symlink():
            _checked(target, directory=True)
            if not replace:
                raise GatherResourceError('exists', '已有采集资料，未覆盖')
            backup = stage / 'previous'
            os.replace(target, backup)
        try:
            # 临时目录与目标在同一文件系统；未通过全部校验的目录绝不成为工作目录。
            os.replace(next_dir, target)
            committed = True
        except OSError:
            if backup is not None:
                try:
                    os.replace(backup, target)
                except OSError:
                    # 恢复若受外部程序占用阻塞，保留完整原目录而不删除。
                    preserve = True
                    raise GatherResourceError('restore', '旧资料仍保存在 gather_resources 的暂存目录；关闭占用程序后恢复') from None
            raise
        return {**result, 'imported': True, 'local_only': True, 'navigation_included': False}
    except (GatherResourceError, pack.PackError, OSError, RuntimeError, ValueError, KeyError,
            IndexError, TypeError, OverflowError, AttributeError, StopIteration, csv.Error) as error:
        raise _safe_error(error) from None
    finally:
        # 即使在替换瞬间被 Ctrl+C 中断，也绝不清理唯一的旧资料副本。
        if backup is not None and backup.exists() and not committed:
            preserve = True
        if stage is not None and not preserve:
            shutil.rmtree(stage, ignore_errors=True)
