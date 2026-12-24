"""精力消耗计划：离线配置、校验与试算；不读游戏、不发输入。

这一层只描述用户的选择。预计场数不是实际消耗；执行器接入前，选择任何新计划
都必须在发送输入前停止，不能借用旧版的宽泛授权代替本计划的明确授权。
"""
from __future__ import annotations

from dataclasses import dataclass
import json
from typing import Any

from src.daily_flow.modules.training_catalog import GROUPS

# 与 training_run.RATE 的两种取值保持一致；本规划层保持轻量，可脱离 Qt/游戏依赖离线测试。
RATE_KEY = '领取倍率'
SINGLE = '单倍（30精力）'
DOUBLE = '双倍（60精力）'


MODE_NONE = '未选择'
MODE_COUNT = '次数消耗'
MODE_ALL = '全部消耗'
MODES = (MODE_NONE, MODE_COUNT, MODE_ALL)

TRAIN_MODE_KEY = '历练精力消耗'
TRAIN_COUNT_PLAN_KEY = '_历练次数消耗清单'
TRAIN_ALL_PLAN_KEY = '_历练全部消耗清单'
EDIT_TRAIN_PLAN_KEY = '设置历练目标'
TRAIN_PREVIEW_KEY = '查看历练试算'

WEEK_MODE_KEY = '周本精力消耗'
WEEK_COUNT_PLAN_KEY = '_周本次数消耗清单'
WEEK_PREVIEW_KEY = '查看周本试算'
WEEK_COUNT_KEYS = {dungeon: f'{dungeon}次数' for dungeon in ('永恒与瞬息', '告别与焚毁')}
WEEKLY_DUNGEONS = tuple(WEEK_COUNT_KEYS)

RATE_OPTIONS = (SINGLE, DOUBLE)
WEEKLY_COST = 60
WEEKLY_MAX_COUNT = 3  # 两个周本次数合计的每周硬上限
DAILY_UNIT = 30
MAX_PLANNED_COUNT = 99
MAX_DAILY_BUDGET = 9990

# 日常历练可直接选择的副本；重案回顾是周本，不混入日常历练清单。
TRAINING_GROUPS = tuple((group, tuple(names)) for group, names in GROUPS.items() if group != '重案回顾')
TRAIN_TARGETS = tuple(name for _, names in TRAINING_GROUPS for name in names)


@dataclass(frozen=True)
class Plan:
    ok: bool
    title: str
    lines: tuple[str, ...] = ()
    error: str = ''
    allocations: tuple[tuple[str, int], ...] = ()
    schedule: tuple[str, ...] = ()

    @property
    def text(self) -> str:
        if not self.ok:
            return self.error
        return '\n'.join((self.title, *self.lines))


def _whole(value: Any) -> int | None:
    return value if type(value) is int else None


def _yes(title, *lines, allocations=(), schedule=()):
    return Plan(True, title, tuple(lines), allocations=tuple(allocations), schedule=tuple(schedule))


def _no(message):
    return Plan(False, '', error=message)


def training_category(target: str) -> str:
    for group, names in TRAINING_GROUPS:
        if target in names:
            return group
    return ''


def training_targets_in(category: str) -> tuple[str, ...]:
    return dict(TRAINING_GROUPS).get(category, ())


def _read_list(value):
    try:
        raw = json.loads(value) if isinstance(value, str) else value
    except (TypeError, ValueError):
        return None
    return raw if isinstance(raw, list) else None


def training_count_entries_from_config(config) -> tuple[tuple[str, int], ...] | None:
    """每次配置：副本及该副本的预计消耗精力。"""
    raw = _read_list(config.get(TRAIN_COUNT_PLAN_KEY, '[]'))
    if raw is None:
        return None
    entries = []
    for item in raw:
        if not isinstance(item, dict) or set(item) != {'target', 'energy'}:
            return None
        name, energy = item.get('target'), _whole(item.get('energy'))
        if name not in TRAIN_TARGETS or energy is None:
            return None
        entries.append((name, energy))
    return tuple(entries)


def training_all_targets_from_config(config) -> tuple[str, ...] | None:
    """全部消耗配置只保存「分类-副本」，没有预算、次数或精力字段。"""
    raw = _read_list(config.get(TRAIN_ALL_PLAN_KEY, '[]'))
    if raw is None:
        return None
    targets = []
    for item in raw:
        if (not isinstance(item, dict) or set(item) != {'target'}
                or item.get('target') not in TRAIN_TARGETS):
            return None
        targets.append(item['target'])
    return tuple(targets)


def training_count_to_config(entries) -> str:
    rows = []
    for target, energy in entries:
        if type(energy) is not int:
            raise ValueError('预计消耗必须是整数')
        rows.append({'target': target, 'energy': energy})
    return json.dumps(rows, ensure_ascii=False, separators=(',', ':'))


def training_all_to_config(targets) -> str:
    return json.dumps([{'target': target} for target in targets], ensure_ascii=False, separators=(',', ':'))


def validate_training_count_entries(entries, rate=SINGLE) -> str | None:
    entries = tuple(entries)
    if rate not in RATE_OPTIONS:
        return f'未知的领取倍率：{rate!r}'
    if not entries:
        return '尚未设置副本。请点「添加副本」，逐行选择分类、副本并填写预计消耗。'
    seen = set()
    for target, energy in entries:
        if target not in TRAIN_TARGETS:
            return f'未知的日常历练副本：{target!r}'
        if target in seen:
            return f'副本「{target}」重复；同一副本的预计消耗合并写在一行即可。'
        seen.add(target)
        if type(energy) is not int or not DAILY_UNIT <= energy <= MAX_DAILY_BUDGET or energy % DAILY_UNIT:
            return f'「{target}」的预计消耗须为 {DAILY_UNIT}–{MAX_DAILY_BUDGET} 之间、{DAILY_UNIT} 的倍数。'
        if rate == DOUBLE and energy % 60:
            return f'「{target}」固定双倍每场 60 精力，预计消耗须为 60 的倍数。'
    return None


def validate_training_all_targets(targets) -> str | None:
    targets = tuple(targets)
    if not targets:
        return '尚未选择副本。请点「添加副本」，逐行选择分类和副本。'
    seen = set()
    for target in targets:
        if target not in TRAIN_TARGETS:
            return f'未知的日常历练副本：{target!r}'
        if target in seen:
            return f'副本「{target}」重复；全部消耗的同一副本只需选一行。'
        seen.add(target)
    return None


def total_training_runs(energy: int) -> int:
    """全部消耗：按进入任务时实读精力，每场按 30 计，向下取整。"""
    if type(energy) is not int or energy < 0:
        raise ValueError('实际精力必须是非负整数')
    return energy // DAILY_UNIT


def split_training_runs(targets, energy: int) -> tuple[tuple[str, int], ...]:
    """把全部可打场次尽量平分；余数从前往后每个副本先多 1 场。"""
    targets = tuple(targets)
    if not targets or len(set(targets)) != len(targets):
        raise ValueError('分配目标不能为空或重复')
    total, extra = divmod(total_training_runs(energy), len(targets))
    return tuple((target, total + (1 if index < extra else 0)) for index, target in enumerate(targets))


def round_robin_training_runs(targets, energy: int) -> tuple[str, ...]:
    """按所选顺序轮流排场次，例如精力 95、两目标 → A,B,A。"""
    remaining = [count for _target, count in split_training_runs(targets, energy)]
    schedule = []
    while any(remaining):
        for index, (target, _count) in enumerate(split_training_runs(targets, energy)):
            if remaining[index]:
                schedule.append(target)
                remaining[index] -= 1
    return tuple(schedule)


def training_plan(config, energy: int | None = None) -> Plan:
    """离线试算。全部消耗只有在给出实读精力时才计算具体场数与顺序。"""
    mode = config.get(TRAIN_MODE_KEY, MODE_NONE)
    if mode == MODE_NONE:
        return _no('尚未选择历练的消耗方式。请选择「次数消耗」或「全部消耗」；未选择时不会自动历练。')
    if mode == MODE_COUNT:
        rate = config.get(RATE_KEY, SINGLE)
        entries = training_count_entries_from_config(config)
        problem = validate_training_count_entries(entries if entries is not None else (), rate)
        if problem:
            return _no(problem if entries is not None else '次数消耗清单格式无效，请在设置页内重新填写。')
        lines, allocations = [], []
        for index, (target, budget) in enumerate(entries, 1):
            if rate == SINGLE:
                runs, detail = budget // 30, f'单倍 {budget // 30} 场'
            else:
                runs, detail = budget // 60, f'双倍 {budget // 60} 场'
            allocations.append((target, runs))
            lines.append(f'{index}. {training_category(target)} · {target}：预计 {budget} 精力 → {detail}')
        total_energy = sum(energy for _, energy in entries)
        total_runs = sum(runs for _, runs in allocations)
        lines.append(f'合计 {len(entries)} 个副本，预计消耗 {total_energy} 精力、共 {total_runs} 场。')
        lines.append('按所选固定倍率逐场核验；实际场次与消耗以逐场结算为准。')
        lines.append('余额不足、次数耗尽或上次结果不明即停；未执行的部分不计入消耗。')
        return _yes(f'次数消耗 · {len(entries)} 个副本 · 预计 {total_energy} 精力', *lines,
                    allocations=allocations)
    if mode != MODE_ALL:
        return _no(f'未知的消耗方式：{mode!r}')
    targets = training_all_targets_from_config(config)
    problem = validate_training_all_targets(targets if targets is not None else ())
    if problem:
        return _no(problem if targets is not None else '全部消耗清单格式无效，请在设置页内重新选择副本。')
    rows = [f'{index}. {training_category(target)} · {target}' for index, target in enumerate(targets, 1)]
    if energy is None:
        lines = rows + [
            '进入历练时读取实际精力：按每场 30 计算可打场数（向下取整），余额不足 30 不执行。',
            f'将所有场次按以上顺序轮流分给 {len(targets)} 个副本；除不尽的场次从前往后各多 1 场。',
            '当前仅展示配置和分配规则；实际执行仍须逐场核对精力、剩余次数与结算结果。',
        ]
        return _yes(f'全部消耗 · 已选 {len(targets)} 个副本', *lines)
    if type(energy) is not int or energy < 0:
        return _no('实际精力必须是非负整数。')
    allocations = split_training_runs(targets, energy)
    schedule = round_robin_training_runs(targets, energy)
    total_runs = len(schedule)
    lines = [f'{index}. {training_category(target)} · {target} ×{count} 场'
             for index, (target, count) in enumerate(allocations, 1)]
    base, extra = divmod(total_runs, len(targets))
    if total_runs == 0:
        lines.append(f'当前精力 {energy}，不足 30，本次不执行任何场次。')
    else:
        lines.append(f'当前精力 {energy} → {total_runs} 场（不足 30 的 {energy % 30} 精力不计）。')
        lines.append('执行顺序：' + ' → '.join(schedule))
        if len(targets) == 1:
            lines.append(f'全部 {total_runs} 场分给唯一选中的副本。')
        elif extra:
            lines.append(f'按所选顺序平分：前 {extra} 个副本各 {base + 1} 场，其余各 {base} 场。')
        else:
            lines.append(f'按所选顺序平分：每个副本各 {base} 场。')
    lines.append('这是按实际精力计算的计划；逐场核对消耗、剩余次数和结果，不足或结果不明即停。')
    return _yes(f'全部消耗 · 当前精力 {energy} → {total_runs} 场 · {len(targets)} 个副本', *lines,
                allocations=allocations, schedule=schedule)


def execution_reason_for_training(config) -> str | None:
    """只有全部消耗已接入新执行器；次数消耗继续明确拒绝，避免回退到旧循环。"""
    plan = training_plan(config)
    if not plan.ok:
        return plan.error
    if config.get(TRAIN_MODE_KEY) == MODE_ALL:
        return None
    return '历练的新消耗计划目前仅支持配置与试算，尚未接入执行器；未发送任何输入。'


def _weekly_direct_counts(config) -> tuple[tuple[str, int], ...] | None:
    entries = []
    for dungeon in WEEKLY_DUNGEONS:
        count = _whole(config.get(WEEK_COUNT_KEYS[dungeon], 0))
        if count is None or not 0 <= count <= WEEKLY_MAX_COUNT:
            return None
        entries.append((dungeon, count))
    return tuple(entries)


def weekly_count_entries_from_config(config) -> tuple[tuple[str, int], ...] | None:
    """旧版逐行选择列表的只读兼容；新界面在两个模式都直接编辑两个内嵌次数。"""
    raw = _read_list(config.get(WEEK_COUNT_PLAN_KEY, '[]'))
    if raw is None:
        return None
    entries = []
    for item in raw:
        if not isinstance(item, dict) or set(item) != {'target', 'count'}:
            return None
        target, count = item.get('target'), _whole(item.get('count'))
        if target not in WEEKLY_DUNGEONS or count is None or not 1 <= count <= MAX_PLANNED_COUNT:
            return None
        entries.append((target, count))
    return tuple(entries)


def weekly_count_to_config(entries) -> str:
    rows = []
    for target, count in entries:
        if type(count) is not int:
            raise ValueError('周本次数必须是整数')
        rows.append({'target': target, 'count': count})
    return json.dumps(rows, ensure_ascii=False, separators=(',', ':'))


def validate_weekly_count_entries(entries) -> str | None:
    entries = tuple(entries)
    if not entries:
        return '尚未选择周本。请直接填写两个周本的次数；填 0 表示不打对应周本。'
    seen = set()
    for target, count in entries:
        if target not in WEEKLY_DUNGEONS:
            return f'未知的周本：{target!r}'
        if target in seen:
            return f'周本「{target}」重复；同一周本的次数合并写在一行即可。'
        seen.add(target)
        if type(count) is not int or not 1 <= count <= WEEKLY_MAX_COUNT:
            return f'「{target}」的次数须为 1–{WEEKLY_MAX_COUNT} 的整数。'
    total = sum(count for _, count in entries)
    if total > WEEKLY_MAX_COUNT:
        return f'每周可收取次数上限为 {WEEKLY_MAX_COUNT} 次，当前合计填写 {total} 次；请减少次数后再试算。'
    return None


def weekly_plan(config) -> Plan:
    """周本试算：每次固定 60 精力，两个周本次数合计最多 3 次，不互相补足。"""
    mode = config.get(WEEK_MODE_KEY, MODE_NONE)
    if mode == MODE_NONE:
        return _no('尚未选择周本的消耗方式。请选择「次数消耗」或「全部消耗」；未选择时不会打周本。')
    if mode not in (MODE_COUNT, MODE_ALL):
        return _no(f'未知的消耗方式：{mode!r}')
    direct = _weekly_direct_counts(config)
    if direct is None:
        return _no(f'每周最多 {WEEKLY_MAX_COUNT} 次；「{WEEKLY_DUNGEONS[0]}次数」和「{WEEKLY_DUNGEONS[1]}次数」须为 0–{WEEKLY_MAX_COUNT} 的整数。')
    legacy = weekly_count_entries_from_config(config)
    if legacy is None:
        return _no('周本次数配置格式无效，请在设置页重新填写两个周本的次数。')
    if mode == MODE_COUNT:
        if legacy:
            entries = legacy
        else:
            entries = tuple((dungeon, count) for dungeon, count in direct if count > 0)
    else:
        entries = tuple((dungeon, count) for dungeon, count in direct if count > 0)
    problem = validate_weekly_count_entries(entries)
    if problem:
        return _no(problem)
    total = sum(count for _, count in entries)
    lines = [f'{index}. {target} ×{count} 次（最多 {count * WEEKLY_COST} 精力）'
             for index, (target, count) in enumerate(entries, 1)]
    lines += [
        f'合计 {total} 次，每次固定 {WEEKLY_COST} 精力，计划最多消耗 {total * WEEKLY_COST} 精力。',
        '按以上顺序执行；每个周本达到所填次数、本周可用次数用尽或余额不足即停，'
        '不自动增加次数或改打未选择的周本。',
    ]
    title = (f'次数消耗 · {len(entries)} 个周本 · 共 {total} 次 · 最多 {total * WEEKLY_COST} 精力'
             if mode == MODE_COUNT else '全部消耗 · 每周刷取次数')
    return _yes(title, *lines, allocations=entries)


def execution_reason_for_weekly(config) -> str | None:
    plan = weekly_plan(config)
    if not plan.ok:
        return plan.error
    return '周本的新消耗计划目前仅支持配置与试算，尚未接入执行器；未发送任何输入。'
