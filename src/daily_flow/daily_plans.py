"""一键日常的本地方案。旧窗口的方案只在首次打开时导入，配置里的授权不随方案走。"""
from datetime import datetime
import hashlib
import json
from pathlib import Path

from src.atomic_io import atomic_write_bytes
from src.daily_flow import daily_order, daily_presets as presets

BASE = '日常'
_DAMAGED = '日常方案文件损坏或版本不兼容，已保留原文件'
_RECOVERY_ERROR = '日常设置未恢复，请打开「日常」检查。'
_HEALED = '方案文件坏了，原文件已留底。请核对一遍勾选和消耗设置'


class Damaged(ValueError):
    pass


def _same(a, b):
    """True 和 1 不算一样，授权要看得准。"""
    return type(a) is type(b) and a == b


def _snapshot(values, lent, cleared):
    """values 是借用前的原值，lent 是借出去的值。两样都记，才分得出玩家中途改过哪几项。"""
    # 校验整组原值，避免缺项或布尔值损坏后仍按授权处理。
    raw = json.dumps([values, lent, cleared], sort_keys=True, allow_nan=False).encode()
    return dict(values=values, lent=lent, cleared=cleared, checksum=hashlib.sha256(raw).hexdigest())


def _validate_snapshot(saved):
    if not isinstance(saved, dict):
        raise ValueError
    values, lent, cleared = saved.get('values'), saved.get('lent'), saved.get('cleared')
    if (not isinstance(values, dict) or not isinstance(lent, dict) or values.keys() != lent.keys()
            or type(cleared) is not bool or saved != _snapshot(values, lent, cleared)):
        raise ValueError
    training, options = presets.training, presets.training_options
    flags = {*daily_order.DEFAULT, *presets.TOPUP.values(), presets.REPORT, presets.cp.GOAL, presets.cp.ONLY}
    allowed = {*flags, daily_order.KEY, training.BUDGET, training.RESERVE, training.RATE,
               training.TARGET, presets.TIMEOUT, *options.GROUPS}
    if values.keys() - allowed or any(type(values[k]) is not bool for k in flags & values.keys()):
        raise ValueError
    order = values.get(daily_order.KEY, [])
    if not isinstance(order, list) or any(k not in daily_order.DEFAULT for k in order):
        raise ValueError
    for group in values.keys() & options.GROUPS.keys():
        if values[group] not in (options.CHOOSE, *options.GROUPS[group]):
            raise ValueError
    presets.capture(values)


def _read(path, loose=False):
    """loose：借用前的原值坏了就丢掉它，方案照样读出来。"""
    try:
        with path.open('rb') as stream:
            raw = stream.read(presets.MAX_SIZE + 1)
    except FileNotFoundError:
        return None
    except OSError as exc:
        raise ValueError('无法读取日常方案，请检查文件权限') from exc
    try:
        if len(raw) > presets.MAX_SIZE:
            raise ValueError
        state = json.loads(raw.decode('utf-8-sig'), object_pairs_hook=presets._unique)
        if not isinstance(state, dict):
            raise ValueError
        state.setdefault('base', BASE)
        state.setdefault('temporary', False)
        if set(state) - {'original'} != {'version', 'active', 'timer', 'plans', 'base', 'temporary'}:
            raise ValueError
        if 'original' in state:
            try:
                if state['temporary'] is not True:
                    raise ValueError
                _validate_snapshot(state['original'])
            except (TypeError, ValueError, RecursionError):
                if not loose:
                    raise
                del state['original']
        plans = state['plans']
        if (type(state['version']) is not int or state['version'] != 1
                or not isinstance(plans, dict) or state['base'] not in plans
                or type(state['temporary']) is not bool
                or state['active'] not in plans
                or state['timer'] is not None and presets._name(state['timer']) != state['timer']
                or len({n.casefold() for n in plans}) != len(plans)):
            raise ValueError
        for name, data in plans.items():
            if presets._name(name) != name:
                raise ValueError
            presets.validate(data)
        return state
    except (TypeError, ValueError, RecursionError) as exc:
        raise Damaged(_DAMAGED) from exc


def _upgrade(config, legacy):
    try:
        old = presets.Store(legacy).load()
    except OSError as exc:
        raise ValueError('无法读取原有日常方案，请检查文件权限') from exc
    plans = {BASE: presets.capture(config)}
    for name, data in old.items():
        if name == BASE:
            i = 1
            while (name := f'日常（旧{i}）') in old:
                i += 1
        plans[name] = data
    return dict(version=1, base=BASE, temporary=False, active=BASE, timer=BASE, plans=plans)


def _write(path, before, after):
    def check():
        if _read(path) != before:
            raise ValueError('方案列表已经变化，请重新打开')
    try:
        presets.write_json(path, after, check)
    except OSError as exc:
        raise ValueError('日常方案保存失败，请检查磁盘空间和权限') from exc


def _patch(task, data, saved=None):
    config = task.config
    if saved:
        # 上次借着定时方案时断掉了。和正常归还一样只还借走的几项，玩家中途改过的都留着，撤销的授权不会被打开。
        original = {k: v for k, v in saved['values'].items() if _same(config.get(k), saved['lent'][k])}
        mine = saved['values'].keys() - original.keys()
        # 清空后单跑可能只改了内存。磁盘仍是借用前的整组原值时，不能把未写入的勾选当成玩家取消。
        if saved['cleared'] and all(_same(config.get(k), v) for k, v in saved['values'].items()):
            mine.clear()
        config = {**config, **original}
    if saved and not saved['cleared']:
        patch = original
    else:
        available = {i for i, key in daily_order.KEYS.items() if key in config}
        if getattr(task, 'executor', None) is not None:
            from src.daily_flow import extras
            for i, key in daily_order.EXTRAS.items():
                if i in data['enabled'] and extras.task_of(task, key) is None:
                    available.discard(i)
        patch = presets.changes(config, data, available)
        if saved:
            # 借用前勾选是清空的：再把勾选放回方案里的样子。清空只动勾选，别的设置不跟着改。
            patch = {**original, **{k: v for k, v in patch.items() if k in daily_order.DEFAULT and k not in mine}}
    validate = getattr(task.config, 'validate', None)
    if validate and not all(validate(k, v) for k, v in patch.items()):
        raise ValueError('方案设置未通过检查，未切换')
    return patch


def _path(task):
    return Path(task.config.config_file).with_name('daily_plans.json')


def recover(task):
    """启动只处理上次中断的方案，不提前创建或迁移方案文件。"""
    if not getattr(task.config, 'config_file', None):
        return
    try:
        Plans(task, recover_only=True)
    except (ValueError, OSError):
        task._plan_error = _RECOVERY_ERROR


def open_plans(task):
    """打开「日常」时用，返回方案和要说的话。文件坏了就改名留底：认得出的方案都留着，
    丢掉的授权不替玩家打开；都认不出才从现在的勾选重来。"""
    try:
        return Plans(task), None
    except Damaged:
        path = _path(task)
    try:
        state = _read(path, loose=True)
    except Damaged:
        state = None
    try:
        path.replace(path.with_name(f'daily_plans.{datetime.now():%Y%m%d-%H%M%S}.bad'))
        if state:
            presets.write_json(path, state)
    except OSError as exc:
        raise ValueError('无法修好日常方案，请检查文件权限') from exc
    return Plans(task), _HEALED


def borrow_timer(task):
    """定时借用期间，OK 写任意设置都可能把整份临时配置落盘。"""
    if getattr(task, '_single_daily_card', False) is True:
        raise ValueError('单次运行结束后才能启动定时方案')
    plans = getattr(task, '_daily_plans', None)
    config = task.config
    file = getattr(config, 'config_file', None)
    if plans is None:
        if not file or not _path(task).exists():
            return None, ''
        plans = Plans(task)
    if _read(plans.path) != plans._state:
        raise ValueError('方案列表已经变化，请重新打开')
    plans.touched()
    state = plans._state
    name = plans.timer
    missing = state['timer'] not in state['plans']
    message = f'原定时方案已不存在，改用「{name}」。' if missing else f'使用方案「{name}」。'
    patch = _patch(task, plans._get(name))
    return _borrow(plans, patch), message


def _borrow(plans, patch, *, single=False):
    """只在内存中应用本轮设置。磁盘保留原清单，另存恢复记录以防运行中改设置。"""
    task, state = plans.task, plans._state
    config = task.config
    file = getattr(config, 'config_file', None)
    original = dict(config)
    if file:
        file = Path(file)
        raw = file.read_bytes()
        presets.check_current_file(file, {k: v for k, v in original.items() if k != presets.ADVANCED})

    def restore():
        """只还借走的几项。借用期间玩家自己改过的都留着，撤销的授权不会被打开；内存和磁盘是同一份。"""
        plain = lambda values: {k: v for k, v in values.items() if k != presets.ADVANCED}
        current = plain(config)
        returned = {k: original[k] for k in patch if _same(config.get(k), patch[k])}
        after = {**current, **returned}
        if not single:
            # 定时任务只归还一次，即使磁盘不可写也先退出定时方案。
            dict.update(config, returned)
            task._timed_plan = False
        if file:
            untouched = file.read_bytes() == raw
            check = lambda: presets.check_current_file(file, plain(original) if untouched else current)
            if after != plain(original):
                presets.write_json(file, after, check)
            elif not untouched:
                atomic_write_bytes(file, raw, before_replace=check)
        if single:
            # 单跑可以重试。配置写成后才归还内存，失败时下次仍能按磁盘上的原状态核对。
            dict.update(config, returned)
        # 定时唤起后才创建的页面也要拿到归还后的状态。单跑的设置修改与恢复标记一起提交。
        active = task._daily_plans
        changes = dict(temporary=state['temporary'], original=None)
        if single and not active.cleared:
            changes['plans'] = {**active._state['plans'], active.active: presets.capture(config)}
        active._commit(**changes)
        task._single_daily_card = False

    if patch.keys() - original.keys():
        raise ValueError('日常设置不完整，请打开「日常」检查。')
    # 清空时把没借走的勾选也记上，断掉以后才分得出哪几个是玩家中途自己勾的
    lent = {**{k: original[k] for k in daily_order.DEFAULT if plans.cleared and k in original}, **patch}
    saved = _snapshot({k: original[k] for k in lent}, lent, plans.cleared)
    try:
        _validate_snapshot(saved)
    except (TypeError, ValueError) as exc:
        raise ValueError('日常设置有一项认不出，请打开「日常」检查。') from exc
    plans._commit(temporary=True, original=saved)
    task._single_daily_card = single
    task._timed_plan = not single
    dict.update(config, patch)
    return restore


def _borrowed(task):
    return getattr(task, '_timed_plan', False) is True or getattr(task, '_single_daily_card', False) is True


class Plans:
    """页面和定时共用。方案和两个选择一起替换，仅在临时操作中断时回填配置。"""

    def __init__(self, task, path=None, *, recover_only=False):
        self.task = task
        if path is None:
            path = _path(task)
        self.path = Path(path)
        self._cleared = False
        self._state = _read(self.path)
        if recover_only and not (self._state and self._state['temporary']):
            return
        if self._state is None:
            state = _upgrade(task.config, self.path.with_name('daily_presets.json'))
            _write(self.path, None, state)
            self._state = state
        elif _borrowed(task):
            self._cleared = task._daily_plans.cleared
        elif self._state['temporary']:
            self._apply(_patch(task, self._get(self.active), self._state.get('original')))
        else:
            self.touched()  # 旧版本、其他页面或玩家直接改过配置
        task._daily_plans = self
        task._plan_error = None

    @property
    def base(self):
        return self._state['base']

    @property
    def names(self):
        return [self.base, *(n for n in self._state['plans'] if n != self.base)]

    @property
    def active(self):
        return self._state['active']

    @property
    def cleared(self):
        return self._cleared

    def _get(self, name):
        if name not in self._state['plans']:
            raise ValueError('找不到这个日常方案')
        return self._state['plans'][name]

    def _name(self, name, old=None):
        name = presets._name(name)
        if any(n != old and n.casefold() == name.casefold() for n in self.names):
            raise ValueError('已有同名方案，请换一个名字')
        return name

    def _commit(self, **changes):
        state = {**self._state, **changes}
        if not state['temporary'] or state.get('original') is None:
            state.pop('original', None)
        if state != self._state:
            _write(self.path, self._state, state)
            self._state = state

    def count(self, name):
        return len(self._get(name)['enabled'])

    def _apply(self, patch, *, clear=False, **changes):
        if _borrowed(self.task):
            raise ValueError('当前任务结束后才能更换方案')
        config = self.task.config
        path = getattr(config, 'config_file', None)
        before = self._state
        self._commit(temporary=True, **changes)
        if path and patch:
            original = {k: v for k, v in config.items() if k != presets.ADVANCED}
            try:
                presets.write_json(Path(path), {**original, **patch},
                                   lambda: presets.check_current_file(Path(path), original))
            except (ValueError, OSError) as exc:
                if self._state != before:
                    self._commit(**before)
                if isinstance(exc, ValueError):
                    raise
                raise ValueError('无法保存日常设置，未切换方案') from exc
        dict.update(config, patch)
        self._cleared = clear
        if not clear:
            self._commit(temporary=False)

    def switch(self, name):
        self._apply(_patch(self.task, self._get(name)), active=name)

    def clear(self):
        if self.cleared:
            return
        # 清空只改勾选，和标记一起存下最新方案即可。
        config = self.task.config
        self._apply({k: False for k in daily_order.DEFAULT if config.get(k) is True}, clear=True,
                    plans={**self._state['plans'], self.active: presets.capture(config)})

    def restore(self):
        self.switch(self.active)

    def borrow_selection(self, key):
        """单跑只临时借用勾选。中途退出时，沿用定时方案的恢复记录。"""
        config = self.task.config
        before = {k: config[k] for k in daily_order.DEFAULT if k in config}
        if key not in before or any(type(v) is not bool for v in before.values()):
            raise ValueError('日常勾选异常，请检查后重试')
        if _borrowed(self.task):
            raise ValueError('当前任务结束后才能单次运行')
        selected = {k: k == key for k in before}
        validate = getattr(config, 'validate', None)
        if validate and not all(validate(k, v) for k, v in selected.items() if before[k] != v):
            raise ValueError('勾选未通过检查，未启动任务')
        return _borrow(self, selected, single=True)

    def touched(self):
        if not self.cleared and not _borrowed(self.task):
            self._commit(plans={**self._state['plans'], self.active: presets.capture(self.task.config)})

    def add(self, name):
        name = self._name(name)
        self._apply({}, plans={**self._state['plans'], name: presets.capture(self.task.config)}, active=name)

    def rename(self, name, new):
        self._get(name)
        new = self._name(new, name)
        self._commit(plans={new if k == name else k: v for k, v in self._state['plans'].items()},
                     base=new if self.base == name else self.base,
                     active=new if self.active == name else self.active,
                     timer=new if self._state['timer'] == name else self._state['timer'])

    def delete(self, name):
        if name == self.base:
            raise ValueError(f'不能删除「{self.base}」')
        self._get(name)
        changes = dict(plans={k: v for k, v in self._state['plans'].items() if k != name},
                       timer=None if self.timer == name else self._state['timer'])
        if self.active == name:
            self._apply(_patch(self.task, self._get(self.base)), active=self.base, **changes)
        else:
            self._commit(**changes)

    @property
    def timer(self):
        return self._state['timer'] if self._state['timer'] in self._state['plans'] else self.base

    def set_timer(self, name):
        self._get(name)
        self._commit(timer=name)
