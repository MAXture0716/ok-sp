"""社区采集路线的版本和来源。只管理内容寻址的副本，不切换任务或选用状态。"""
from dataclasses import asdict, dataclass
from hashlib import sha256
import os
import re
import stat
from threading import RLock
from uuid import uuid4

from src import workshop, workshop_cloud as cloud, workshop_routes as library
from src.atomic_io import atomic_write_json
from src.daily_flow.modules import gather_route
from src.workshop_installed import RecordError

_lock = RLock()


@dataclass(frozen=True)
class Version:
    origin: str
    slug: str
    code: str
    version: str
    revision: int
    minimum: str
    size: int
    digest: str       # 工坊原始字节，可能有额外空格或不同的 JSON 字段顺序
    local_digest: str  # 本机规范化 JSON 的文件名
    key: str          # 路线库选用的 data 摘要
    title: str
    author: str
    owned: bool       # 第一次登记前已存在的手动导入文件不能随卸载移走

    def __post_init__(self):
        strings = (self.origin, self.slug, self.code, self.title, self.author, self.version, self.minimum)
        if (not all(isinstance(s, str) and s.strip() and len(s) <= 255 for s in strings)
                or not re.fullmatch(r'SP-[1-9][0-9]{0,11}', self.code)
                or not re.fullmatch(r'[a-z0-9][a-z0-9_-]{0,63}', self.slug)
                or type(self.revision) is not int or self.revision <= 0
                or type(self.size) is not int or not 0 < self.size <= cloud.ROUTE_LIMIT
                or type(self.owned) is not bool
                or not all(isinstance(h, str) and re.fullmatch('[0-9a-f]{64}', h)
                           for h in (self.digest, self.local_digest, self.key))):
            raise RecordError('路线安装记录无效，未改动本机文件')
        workshop.version(self.version)
        workshop.version(self.minimum)


def _index():
    return gather_route.ROOT / '工坊版本.json'


def _path(digest):
    return gather_route.ROOT / '工坊' / (digest + '.json')


def _plain(path):
    """不通过符号链接、目录联接或其他重解析点读写路线和备份。"""
    if os.path.lexists(path):
        info = path.lstat()
        if stat.S_ISLNK(info.st_mode) or getattr(info, 'st_file_attributes', 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
            raise RecordError('路线目录或文件为链接，未继续操作')


def _load():
    path = _index()
    for part in (gather_route.ROOT, path, path.parent / '工坊'):
        _plain(part)
    if not path.exists():
        return []
    try:
        rows = cloud._read_json(path.read_bytes())
        if not isinstance(rows, list):
            raise ValueError
        result = [Version(**row) for row in rows]
        works, codes, copies, revisions, versions = {}, {}, {}, set(), set()
        for r in result:
            key = r.origin, r.code
            if (works.setdefault(key, r.slug) != r.slug or codes.setdefault((r.origin, r.slug), r.code) != r.code
                    or copies.setdefault(r.local_digest, (r.key, r.owned)) != (r.key, r.owned)
                    or (r.origin, r.revision) in revisions or (key, r.version) in versions):
                raise ValueError
            revisions.add((r.origin, r.revision))
            versions.add((key, r.version))
        return result
    except (TypeError, ValueError, RecursionError) as error:
        raise RecordError('路线安装记录损坏，请保留原件并核对，未修改记录') from error


def _store(rows):
    atomic_write_json(_index(), [asdict(row) for row in rows], allow_nan=False)


def records(client):
    with _lock:
        return tuple(row for row in _load() if row.origin == client.origin)


def titles():
    """仅用本机安装记录显示作者给出的标题。选择和执行始终以文件摘要为准。"""
    try:
        origin = cloud.workshop_origin()
        with _lock:
            names = {}
            for row in _load():
                if row.origin != origin:
                    continue
                label = f'{row.title} · {row.code} · v{row.version}'
                names[row.key] = '多份作品或版本共用此路线' if row.key in names else label
            return names
    except (OSError, ValueError):
        return {}


def _verified(row, *, require_map=True):
    path = _path(row.local_digest)
    _plain(path)
    if not path.is_file() or path.stat().st_size > cloud.ROUTE_LIMIT:
        raise RecordError('路线副本缺失或过大，未继续操作')
    raw = path.read_bytes()
    if sha256(raw).hexdigest() != row.local_digest:
        raise RecordError('路线副本已被修改，未覆盖或移动')
    doc = cloud._read_json(raw)
    if not isinstance(doc, dict) or not isinstance(doc.get('data'), dict):
        raise RecordError('本地路线格式损坏')
    data = doc['data']
    if (library.identity(data) != row.key or set(doc) != {'kind', 'schema', 'data'}
            or (doc['kind'], doc['schema']) != cloud.ROUTE_TYPE
            or library.encode(doc) != raw):
        raise RecordError('路线副本与安装记录不一致')
    if require_map:
        library.check_shared(data)
    return data


def local(client, record):
    """从界面选定的快照重新核对本地文件，不依赖在线目录。"""
    with _lock:
        if record not in records(client):
            raise RecordError('安装记录或工坊地址已变化，请刷新')
        return _verified(record)


def _supported(item):
    return (item.status == 'published' and (item.kind, item.schema) == cloud.ROUTE_TYPE
            and item.compatible and 0 < item.size <= cloud.ROUTE_LIMIT)


def public(client, code):
    """只查询当前服务中此分享码可用的公开路线版本。"""
    code = library.share_code(code)
    items = client.versions(int(code[3:]))
    if (any(x.code != code or x.kind != library.KIND for x in items)
            or len({x.id for x in items}) > 1
            or len({x.revision for x in items}) != len(items)
            or len({workshop.version(x.version) for x in items}) != len(items)):
        raise RecordError('工坊版本信息不一致')
    return tuple(sorted(filter(_supported, items), key=lambda x: workshop.version(x.version), reverse=True))


def _match(row, item):
    return (row.code, row.slug, row.revision, row.version, row.digest, row.size, row.minimum) == (
        item.code, item.id, item.revision, item.version, item.sha256, item.size, item.minimum)


def _existing(rows, client, item):
    for row in rows:
        if row.origin != client.origin:
            continue
        if (row.code == item.code) != (row.slug == item.id):
            raise RecordError('同一工坊的分享码与作品标识不匹配')
        if row.revision == item.revision or (row.code == item.code and row.version == item.version):
            if not _match(row, item):
                raise RecordError('同一版本的来源或内容已变化，未覆盖本地副本')
            return row


def download(client, item):
    """确认时重查选中的公开版本；已有同版通过验证后复用本机副本。"""
    if not _supported(item):
        raise RecordError('此版本不是可用的公开采集路线')
    current = next((x for x in public(client, item.code) if x.revision == item.revision), None)
    if current is None or any(getattr(current, key) != getattr(item, key) for key in
                              ('id', 'version', 'minimum', 'size', 'sha256')):
        raise RecordError('此版本已下架或发生变化，请重新选择')
    with _lock:
        existing = _existing(_load(), client, current)
        if existing:
            return _verified(existing)
    return library.check_shared(client.data(current))


def remember(client, item, data):
    """保存同一客户端已复核并下载的路线。这里不访问网络，关闭窗口时调用方可放弃保存。"""
    if not _supported(item):
        raise RecordError('仅可保存已发布的采集路线')
    raw = library.share_package(data)
    digest, key = sha256(raw).hexdigest(), library.identity(data)
    with _lock:
        rows = _load()
        previous = _existing(rows, client, item)
        if previous:
            if previous.local_digest != digest or previous.key != key:
                raise RecordError('同一版本的本地内容不同，未覆盖')
            return _verified(previous)
        path = _path(digest)
        _plain(path)
        shared = next((r for r in rows if r.local_digest == digest), None)
        if shared:
            _verified(shared)
        row = Version(client.origin, item.id, item.code, item.version, item.revision, item.minimum, item.size,
                      item.sha256, digest, key, item.name, item.author, shared.owned if shared else not path.exists())
        library.save_shared(data)
        _store([row, *rows])
    return data


def install(client, item):
    return remember(client, item, download(client, item))


def uninstall(client, record, *, guard):
    """guard 在界面线程复查任务空闲并返回任务中的勾选摘要。返回备份位置或 None。"""
    with _lock:
        rows = _load()
        if record.origin != client.origin or record not in rows:
            raise RecordError('安装记录或工坊地址已变化，请刷新')
        # 地图曾卸载或换版不影响移走字节、来源和摘要都与安装时一致的旧副本。
        _verified(record, require_map=False)
        rows.remove(record)
        selected = guard()
        active = library.choices(strict=True).values()
        if not all(isinstance(key, str) for key in active):
            raise RecordError('本机选用记录损坏，暂不卸载')
        if record.key in active or record.key in selected:
            raise RecordError('请先取消启用，并在跑图和自动采集里取消勾选，再卸载此版本')
        # 多个作品和版本可能只占用一个文件；手动导入的文件也不归工坊删除。
        if not record.owned or any(r.local_digest == record.local_digest for r in rows):
            _store(rows)
            return None
        folder = gather_route.ROOT / '工坊备份'
        _plain(folder)
        backup = folder / (uuid4().hex + '.json')
        folder.mkdir(parents=True, exist_ok=True)
        _store(rows)
        try:
            _path(record.local_digest).rename(backup)
        except OSError:
            _store([record, *rows])
            raise
        return backup
