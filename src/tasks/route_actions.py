"""刷怪和采集共用的路线页操作。只把本次意图交给 OK，运行时重新查路线。"""
from dataclasses import dataclass, field
from hashlib import sha256
import json
from math import dist

from src.atomic_io import atomic_write_json
from src.daily_flow.modules.street_way import SPEED

OWN, BUILTIN, INSTALLED = '自己录的', '自带的', '工坊装的'


def identity(value):
    return sha256(json.dumps(value, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


@dataclass
class Row:
    key: str
    name: str
    area: str
    source: str
    data: dict = field(repr=False)
    monster: str = ''
    patrol: str = field(default='', repr=False)
    aliases: tuple = ()
    checked: bool = False
    duration: float = 0

    @property
    def points(self):
        if 'points' in self.data:
            return self.data['points']
        return [p['位置'] for p in self.data['轨迹']]

    @property
    def recorded_seconds(self):
        return self.duration or self.data.get('录制秒数') or self.data.get('duration_ms', 0)/1000

    @property
    def seconds(self):
        if self.recorded_seconds:
            return self.recorded_seconds
        points = self.points
        return sum(map(dist, points, points[1:]))/SPEED


def resolve(rows, keys):
    by_key = {row.key: row for row in rows}
    if not keys or any(not isinstance(k, str) or k not in by_key for k in keys) or len(set(keys)) != len(keys):
        raise ValueError('请选择有效且不重复的路线，路线有变化时请刷新')
    return [by_key[k] for k in keys]


@dataclass(frozen=True)
class Request:
    keys: tuple = ()
    rounds: int = 1
    record: bool = False
    start: str = ''


class RouteActions:
    _request = None
    _saved = False

    def _names(self):
        path = self.route_file.with_suffix('.names.json')
        try:
            names = json.loads(path.read_text(encoding='utf-8'))
            if not isinstance(names, dict) or not all(isinstance(v, str) for v in names.values()):
                raise ValueError
        except FileNotFoundError:
            names = {}
        except (ValueError, RecursionError) as error:
            raise ValueError('路线名称文件损坏，已保留原文件') from error
        return path, names

    def route_option(self, key, default=''):
        return self._names()[1].get('@'+key, default)

    def set_route_option(self, key, value):
        path, names = self._names()
        if names.get('@'+key) != value:
            names['@'+key] = value
            atomic_write_json(path, names)

    def _labels(self, rows):
        _, names = self._names()
        for row in rows:
            if row.source == OWN and row.key in names:
                row.name = names[row.key]
        return rows

    def _idle_routes(self):
        from src.daily_preset_dialog import busy
        if busy(self) or getattr(self.executor, 'exclusive_owner', None) is not None:
            raise ValueError('请先结束正在运行或排队的任务')

    def _own(self, key):
        self._idle_routes()
        row, = resolve(self.route_rows(), [key])
        if row.source != OWN:
            raise ValueError('只能修改自己录的路线')
        return row

    def rename_route(self, key, name):
        self._own(key)
        name = name.strip()
        if not name:
            raise ValueError('路线名不能为空')
        if any(r.key != key and r.name == name for r in self.route_rows()):
            raise ValueError('已经有同名路线了')
        if not name.isprintable() or any(c in name for c in '<>'):
            raise ValueError('请填写单行路线名称')
        path, names = self._names()
        names[key] = name
        atomic_write_json(path, names)

    def delete_route(self, key):
        row = self._own(key)
        path, names = self._names()
        self._remove(row)
        if names.pop(key, None) is not None:
            atomic_write_json(path, names)

    def run_only(self, keys, parent=None):
        keys = (keys,) if isinstance(keys, str) else tuple(keys)
        resolve(self.route_rows(), keys)
        self._launch(Request(keys), parent)

    def _launch(self, request, parent):
        from ok.core.events import communicate
        from ok.ui.qt.tasks.tasks_page import start_task, task_active
        self._idle_routes()

        connected = True

        def clear_cancelled(task):
            nonlocal connected
            if connected and task is self and not self.enabled and not task_active(self) and not self.running:
                connected = False
                if self._request is request:
                    self._request = None
                communicate.task.disconnect(clear_cancelled)

        # 原生启动可能等待游戏、取消或失败。只有进入 run 才算消费了这次选择。
        self._saved = False
        self._request = request
        communicate.task.connect(clear_cancelled)
        try:
            start_task(self, parent)
        finally:
            clear_cancelled(self)

    def _run_request(self, run, switch, progress):
        request = self._request
        recording = request.record if request else self.config.get(switch) is True
        self._saved = False
        self.route_error = ''
        try:
            return run()
        except Exception as error:
            self.route_error = str(error)
            raise
        finally:
            self._request = None
            if recording:
                self.config[switch] = False
                if not self._saved:
                    self.info_set(progress, '这次没有录成，路线没存下来')


def json_rows():
    """跑图保存纯数据摘要，旧采集保存本地录制摘要，同一路线只列一次。"""
    from src import workshop_routes as lib
    seen = set()
    for key, source, data in lib.library():
        aliases = (key,)
        duration = data.get('duration_ms', 0)/1000
        if source == '本地':
            try:
                portable = lib.local_route(data)
            except (ValueError, OSError, TypeError, KeyError, OverflowError, RecursionError):
                pass  # 旧版 JSON 仍可按本机地标回放
            else:
                aliases = (key, lib.identity(portable))
                data = portable
        if seen.intersection(aliases):
            continue
        seen.update(aliases)
        parts = data['destination'].split(' · ')
        area = parts[1] if len(parts) >= 3 else parts[0]
        yield Row('json:'+key, '', area, OWN if source == '本地' else INSTALLED, data, aliases=aliases, duration=duration)


def remove_local_json(key, aliases=()):
    from src import workshop_routes as lib
    for slot, data in lib.local(with_slot=True):
        try:
            matches = lib.identity(lib.checked(data)) == key
        except ValueError:
            continue
        if matches:
            path = lib.routes.folder(slot)/'轨迹.json'
            if path.is_symlink() or path.parent.is_symlink() or path.parent.resolve().parent != lib.routes.ROOT.resolve():
                raise ValueError('路线目录异常，未删除')
            backup = path.with_name(f'已删除-{key}.bak')
            if backup.exists():
                raise ValueError('已有同名备份，未删除')
            lib.keep_numbers()
            path.rename(backup)
            try:
                gone = set(aliases or (key,)) - {k for row in json_rows() for k in row.aliases}
                lib.forget_choices(gone)
            except (OSError, ValueError):
                if not path.exists():
                    backup.rename(path)
                raise
            return gone
    raise ValueError('本地路线已变化，请刷新')
