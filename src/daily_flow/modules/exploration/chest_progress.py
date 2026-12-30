"""#191 单个本地存档的巡宝进度。选择路线、定位、移动和 #189 操作由持租约的协调器提供。"""
from contextlib import contextmanager
from dataclasses import asdict
from enum import Enum
from hashlib import sha256
import json
import os
import re

from src.atomic_io import atomic_write_bytes
from src.daily_flow.journal import ActionJournal, PendingOperationError
from src.daily_flow.journal_parse import ID, LONG_DIGITS
from src.daily_flow.modules.exploration.chest_open import Outcome, RECEIVED, UNKNOWN
from src.daily_flow.modules.exploration.route import (
    GROUND_FLOOR, MapResourceRef, Route, RouteStop, unique_json_pairs,
)


class Status(str, Enum):
    UNTRIED = 'untried'           # 未尝试
    MISSED = 'missed'             # 未达，含走位中断
    BLOCKED = 'blocked'           # 明确受阻
    UNSUPPORTED = 'unsupported'   # 未核准的箱型或楼层
    SKIPPED = 'skipped'           # 未操作或人工核对后跳过
    ALREADY_OPEN = 'already_open'
    PENDING = 'pending'           # 可能交互过，须人工核验
    CONFIRMED = 'confirmed'       # #189 确认开箱并到账


MAX_WALKS = 2  # 每站含首次，跨重启累计。交互没有重试次数。
_MAX_BYTES = 4 * 1024 * 1024


class ProgressError(RuntimeError):
    """无法安全使用当前巡宝进度，保留原档。"""


@contextmanager
def _write_lock(path):
    """同档写者始终锁住独立的空文件，避免 JSON 替换或删除锁文件导致锁定对象变化。"""
    lock = path.with_suffix('.lock')
    lock.parent.mkdir(parents=True, exist_ok=True)
    if lock.is_symlink():
        raise ProgressError('进度写锁不能是符号链接')
    with lock.open('a+b', buffering=0) as stream:
        try:
            if os.name == 'nt':
                import msvcrt
                stream.seek(0)
                msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as error:
            raise ProgressError('无法取得进度写锁，保留原档并停止') from error
        yield  # 正常返回、异常或进程退出均由系统随句柄关闭释放锁


def _encode(data):
    return json.dumps(data, sort_keys=True, separators=(',', ':'), allow_nan=False).encode('ascii')


def _digest(data):
    return sha256(_encode(data)).hexdigest()


def _result(outcome, target, done):
    if isinstance(outcome, Outcome) and outcome.target_id == target and outcome.pending is False:
        if (outcome.pressed is True and outcome.opened is True and outcome.reward == RECEIVED
                and done == {target}):
            return Status.CONFIRMED
        if (outcome.pressed is False and outcome.opened is False and outcome.reward == UNKNOWN
                and not done):
            # #189 暂无独立的已开枚举。文案不符只记跳过，均不计入本次成功。
            return Status.ALREADY_OPEN if outcome.reason == '目标已开，未操作' else Status.SKIPPED
    return Status.PENDING


class ChestProgress:
    """传入本档完整路线集和已核准的普通箱 stop_id 集合。按区域筛选时不改变构造参数。"""

    def __init__(self, routes: tuple[Route, ...], *, profile: str, map_digest: str,
                 ordinary: set[str], journal: ActionJournal):
        if not isinstance(profile, str) or not ID.fullmatch(profile) or LONG_DIGITS.search(profile):
            raise ValueError('请使用稳定的本地存档代号')
        if not isinstance(map_digest, str) or not re.fullmatch('[0-9a-f]{64}', map_digest):
            raise ValueError('需要地图数据包的 SHA-256 摘要')
        if not isinstance(ordinary, (set, frozenset)):
            raise ValueError('需要已核准的地面普通箱编号集合')
        self._journal = journal.for_module('exploration')
        self._path = self._journal.path.with_name(f'chest-progress-{_digest(profile)}.json')
        self._targets = {}
        routes = tuple(routes)
        if len({r.route_id for r in routes}) != len(routes):
            raise ValueError('路线编号重复')
        for route in routes:
            for stop in route.stops:
                if stop.action != 'chest_interact':
                    continue
                target = stop.stop_id
                if target in self._targets:
                    raise ValueError('跨路线宝箱编号重复')
                if target in ordinary:
                    action = f'open-{target}'
                    if not ID.fullmatch(action) or LONG_DIGITS.search(action):
                        raise ValueError('普通箱编号无法用于开箱核验')
                    if route.resource.floor != GROUND_FLOOR:
                        raise ValueError('普通箱只支持地面层')
                self._targets[target] = route, stop
        if not ordinary <= self._targets.keys():
            raise ValueError('普通箱集合包含未知点位')
        self._ordinary = frozenset(ordinary)
        self._scope = _digest([1, profile, map_digest, sorted(ordinary),
                               sorted((r.route_id, _digest(asdict(r))) for r in routes)])
        self._raw = self._read()
        self._rows = self._restore() if self._raw is not None else {}
        self._new = set()

    def _read(self):
        if self._path.is_symlink():
            raise ProgressError('进度文件不能是符号链接')
        try:
            with self._path.open('rb') as f:
                raw = f.read(_MAX_BYTES + 1)
        except FileNotFoundError:
            return None
        if len(raw) > _MAX_BYTES:
            raise ProgressError('进度文件过大')
        return raw

    def _restore(self):
        try:
            data = json.loads(self._raw.decode('ascii'), object_pairs_hook=unique_json_pairs)
            if not isinstance(data, dict) or set(data) != {'scope', 'rows', 'digest'}:
                raise ValueError
            if data['scope'] != self._scope:
                raise ProgressError('存档、地图或路线版本不一致，请核对原档')
            rows = data['rows']
            if not isinstance(rows, dict) or data['digest'] != _digest([self._scope, rows]):
                raise ValueError
            result = {}
            for target, row in rows.items():
                if target not in self._ordinary or not isinstance(row, list):
                    raise ValueError
                state, count = row
                state = Status(state)
                if (state in (Status.UNTRIED, Status.UNSUPPORTED)
                        or type(count) is not int or not 1 <= count <= MAX_WALKS):
                    raise ValueError
                result[target] = state, count
            if sum(state == Status.PENDING for state, _ in result.values()) > 1:
                raise ValueError
            return result
        except (ValueError, TypeError, RecursionError) as error:
            raise ProgressError('进度文件损坏，保留原档并停止') from error

    def _fresh(self):
        if self._read() != self._raw:
            raise ProgressError('进度已在其他位置改变，请重新载入')

    def _save(self, target, state, count):
        with _write_lock(self._path):
            rows = {**self._rows, target: (state, count)}
            raw = _encode(dict(scope=self._scope, rows=rows, digest=_digest([self._scope, rows])))
            if len(raw) > _MAX_BYTES:
                raise ProgressError('进度文件过大')
            atomic_write_bytes(self._path, raw, fsync=True, before_replace=self._fresh)
            self._raw, self._rows = raw, rows
        return state

    @property
    def confirmed_this_run(self) -> frozenset[str]:
        return frozenset(self._new)

    def report(self, region_id: str | None = None) -> dict[Status, list[str]]:
        """报告含历史确认。未达次数耗尽也不会推断道路受阻。"""
        self._fresh()
        groups = {state: [] for state in Status}
        for target, (route, _) in self._targets.items():
            if region_id is None or region_id == route.resource.region_id:
                state = Status.UNTRIED if target in self._ordinary else Status.UNSUPPORTED
                groups[self._rows.get(target, (state, 0))[0]].append(target)
        return groups

    def filters(self):
        """供下一站选择器使用。任一区有待核验时，整轮暂停。"""
        self._fresh()
        blocked, excluded = set(), set()
        pending = self._journal.has_pending()
        for target, (route, stop) in self._targets.items():
            state, count = self._rows.get(target, (Status.UNTRIED, 0))
            if state == Status.PENDING:
                pending = True
            if state == Status.BLOCKED and stop.segment_id is not None:
                blocked.add((route.route_id, stop.segment_id))
            if (target not in self._ordinary or count >= MAX_WALKS
                    or state not in (Status.UNTRIED, Status.MISSED)):
                excluded.add((route.route_id, target))
        return dict(blocked=blocked, excluded=excluded, pending_review=pending)

    def skip_after_review(self, target: str, *, reviewed: bool):
        """人工处理原待核验记录后才能跳过此站。保留原账本，不补计成功。"""
        self._fresh()
        self._journal.assert_clear()
        if reviewed is not True or target not in self._rows or self._rows[target][0] != Status.PENDING:
            raise ProgressError('须人工核对同一待确认点位')
        return self._save(target, Status.SKIPPED, self._rows[target][1])

    def visit(self, route_id: str, target: str, *, locate, walk, open_once, check) -> Status:
        """只处理协调器已选定、已验证可走的一站。停止、超时、失焦和存档异常原样上抛。

        locate() 用新帧核对区域和资源。walk(route, stop) 只能走位，返回实到的 RouteStop、
        Status.BLOCKED 或 None。open_once 绑定同一网关的 #189，仅留 target_id、done 待传。
        check() 须在停止或超时时抛错。协调器和各回调内部仍须遵守租约与松键保护。
        """
        check()
        filters = self.filters()
        if filters['pending_review']:
            raise PendingOperationError('巡宝存在待核验操作，停止续跑')
        if target not in self._targets:
            raise ProgressError('未找到本档宝箱')
        route, stop = self._targets[target]
        if (route.route_id != route_id or (route_id, target) in filters['excluded']
                or (route_id, stop.segment_id) in filters['blocked']):
            raise ProgressError('此站不在当前可尝试范围')

        def relocate():
            resource = locate()
            check()
            self._fresh()
            self._journal.assert_clear()
            if not isinstance(resource, MapResourceRef) or resource != route.resource:
                raise ProgressError('未在新定位中确认当前路线资源及区域')

        relocate()
        count = self._rows.get(target, (None, 0))[1] + 1
        self._save(target, Status.MISSED, count)  # 即使走位中断也计入次数
        check()
        arrival = walk(route, stop)
        check()
        if arrival is Status.BLOCKED:
            return self._save(target, Status.BLOCKED, count)
        if arrival is None:
            self._fresh()
            return Status.MISSED
        if not isinstance(arrival, RouteStop) or arrival != stop:
            raise ProgressError('未确认到达指定停靠点')
        relocate()
        # 覆盖调用 #189 前至其确认后、本地进度落盘前的中断窗口。
        self._save(target, Status.PENDING, count)
        check()
        done = set()
        outcome = open_once(target_id=target, done=done)
        state = _result(outcome, target, done)
        if state == Status.PENDING or self._journal.has_pending():
            return Status.PENDING
        self._save(target, state, count)
        if state == Status.CONFIRMED:
            self._new.add(target)
        return state
