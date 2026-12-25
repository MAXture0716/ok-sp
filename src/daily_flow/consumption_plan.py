"""精力消耗授权、多副本计划与离线试算。

这一层只描述用户的选择，不读游戏、不发输入。真正的执行器仍须在每场
结算后重新核对游戏里的次数与精力，不能把这里的预计值当成已花费。
"""
from __future__ import annotations

from dataclasses import dataclass
import json
from typing import Any

from src.daily_flow.modules import weekly_review
from src.daily_flow.modules.training_catalog import GROUPS
from src.daily_flow.modules.training_run import DOUBLE, SINGLE


MODE_NONE = '未选择'
MODE_COUNT = '次数消耗'
MODE_ALL = '全部消耗'
MODES = (MODE_NONE, MODE_COUNT, MODE_ALL)

TRAIN_MODE_KEY = '历练精力消耗'
WEEK_MODE_KEY = '周本精力消耗'
RATE_KEY = '领取倍率'
LEGACY_EXPECTED_KEY = '预计消耗'
LEGACY_WEEK_EXPECTED_KEY = '周本预计消耗'
LEGACY_TRAIN_PLAN_KEY = '_历练刷取清单'
LEGACY_PLAN_KEY = '_周本刷取清单'
TRAIN_COUNT_PLAN_KEY = '_历练次数消耗清单'
TRAIN_ALL_PLAN_KEY = '_历练全部消耗清单'
EDIT_TRAIN_PLAN_KEY = '设置历练目标'
TRAIN_PREVIEW_KEY = '查看历练试算'
WEEK_COUNT_PLAN_KEY = '_周本次数消耗清单'
WEEK_COUNT_EDIT_KEY = '设置周本次数'
# 上一版单目标字段只用于迁移清理，不再出现在界面或新配置里。
WEEK_COUNT_TARGET_KEY = '周本次数目标'
WEEK_COUNT_VALUE_KEY = '周本次数'
WEEK_PREVIEW_KEY = '查看周本试算'

RATE_AUTO = '自动选择'
RATE_OPTIONS = (RATE_AUTO, SINGLE, DOUBLE)

# 实测面板：周本一次固定 60 精力；日常历练每场 30（双倍 60）。
WEEKLY_COST = 60
WEEKLY_MAX_COUNT = 3  # 本周可收取次数硬上限；两个周本填写的次数合计不得超过它
DAILY_UNIT = 30
MAX_PLANNED_COUNT = 99
MAX_DAILY_BUDGET = 9990

# 日常历练可直接选择的副本（不含尚未适配的重案回顾编队目标）。
TRAINING_GROUPS = tuple((group, tuple(names)) for group, names in GROUPS.items() if group != '重案回顾')
TRAIN_TARGETS = tuple(name for _, names in TRAINING_GROUPS for name in names)
WEEK_COUNT_KEYS = {dungeon: f'{dungeon}次数' for dungeon in weekly_review.DUNGEONS}


@dataclass(frozen=True)
class Plan:
    ok: bool
    title: str
    lines: tuple[str, ...] = ()
    error: str = ''
    allocations: tuple[tuple[str, int], ...] = ()

    @property
    def text(self) -> str:
        if not self.ok:
            return self.error
        return '\n'.join((self.title, *self.lines))


def _whole(value: Any) -> int | None:
    return value if type(value) is int else None


def _yes(title, *lines, allocations=()):
    return Plan(True, title, tuple(lines), allocations=tuple(allocations))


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
        if not isinstance(item, dict):
            return None
        name, energy = item.get('target'), _whole(item.get('energy'))
        if name not in TRAIN_TARGETS or energy is None:
            return None
        entries.append((name, energy))
    return tuple(entries)


def training_all_targets_from_config(config) -> tuple[str, ...] | None:
    """全部消耗配置只有「分类-副本」，没有逐目标次数。"""
    raw = _read_list(config.get(TRAIN_ALL_PLAN_KEY, '[]'))
    if raw is None:
        return None
    targets = []
    for item in raw:
        # 全部消耗只授权副本，不授权次数；旧原型残留的 count 不能静默带入。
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


def validate_training_count_entries(entries, rate=RATE_AUTO) -> str | None:
    entries = tuple(entries)
    if rate not in RATE_OPTIONS:
        return f'未知的领取倍率：{rate!r}'
    if not entries:
        return '尚未设置副本。请在历练清单内点「添加副本」，逐行选择分类、副本并填写预计消耗。'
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
        return '尚未选择副本。请在历练清单内点「添加副本」，逐行选择分类和副本。'
    seen = set()
    for target in targets:
        if target not in TRAIN_TARGETS:
            return f'未知的日常历练副本：{target!r}'
        if target in seen:
            return f'副本「{target}」重复；全部消耗的同一副本只需选一行。'
        seen.add(target)
    return None


def training_auto_charges(energy: int) -> tuple[int, ...]:
    """自动倍率下，按每次领奖页实读余额会实际扣除的精力序列。

    余额≥60时游戏选双倍并扣60；余额30–59只能选单倍扣30；低于30停止。
    因此不能再按 ``energy // 30`` 预估场数：例如102会先扣60再扣30，只剩12。
    """
    if type(energy) is not int or energy < 0:
        raise ValueError('实际精力必须是非负整数')
    charges = []
    left = energy
    while left >= 30:
        charge = 60 if left >= 60 else 30
        charges.append(charge)
        left -= charge
    return tuple(charges)


def split_training_runs(targets, energy: int) -> tuple[tuple[str, int], ...]:
    """把自动倍率下实际能支付的全部场次按所选顺序尽量平分。

    场次由 ``training_auto_charges`` 决定（双倍60、单倍30交替取决于余额），
    余下不足30的精力不计；除不尽的场次从前往后各多一场。
    """
    targets = tuple(targets)
    if not targets or len(set(targets)) != len(targets):
        raise ValueError('分配目标不能为空或重复')
    if type(energy) is not int or energy < 0:
        raise ValueError('实际精力必须是非负整数')
    total, extra = divmod(energy // 30, len(targets))
    return tuple((target, total + (1 if index < extra else 0)) for index, target in enumerate(targets))


def round_robin_training_runs(targets, energy: int) -> tuple[str, ...]:
    """把所有可支付场次按选择顺序轮流排给各副本，余数也在首轮依次分配。

    例如精力95、选择[英雄的道路, 护卫的刚韧] → A,B,A；
    不是先让A连续打两场再换B。
    """
    allocations = split_training_runs(targets, energy)
    remaining = [count for _target, count in allocations]
    schedule = []
    while any(remaining):
        for index, (target, _count) in enumerate(allocations):
            if remaining[index]:
                schedule.append(target)
                remaining[index] -= 1
    return tuple(schedule)


def grouped_training_runs(targets, energy: int) -> tuple[str, ...]:
    """把每份「单倍等效次数」按 2 次并 1 次双倍折算后的实际场次分组。

    先按 ``energy // 30`` 平分给副本；某副本得到 n 份，则打 n//2 次双倍，
    n 为奇数再补 1 次单倍（n=2→1次双倍；n=3→1次双倍+1次单倍；n=5→2次双倍+1次单倍）。
    例如精力170→5份，选[A,B] → A得3份(双倍+单倍)、B得2份(双倍) → A,A,B。
    不在一键日常里逐场来回切副本，也不在每场之间重新检查操作模式。
    """
    schedule = []
    for target, units in split_training_runs(targets, energy):
        count = (units + 1) // 2
        if count:
            schedule.extend([target] * count)
    return tuple(schedule)


def training_plan(config, energy: int | None = None) -> Plan:
    """预览或按已知实际精力计算。全部消耗只在提供 energy 时给出具体场数。"""
    mode = config.get(TRAIN_MODE_KEY, MODE_NONE)
    if mode == MODE_NONE:
        return _no('尚未选择历练的消耗方式。请选择「次数消耗」或「全部消耗」；未选择时不会自动历练。')

    if mode == MODE_COUNT:
        rate = config.get(RATE_KEY, RATE_AUTO)
        entries = training_count_entries_from_config(config)
        problem = validate_training_count_entries(entries if entries is not None else (), rate)
        if problem:
            return _no(problem if entries is not None else '次数消耗清单格式无效，请在设置页内重新填写。')
        lines, allocations = [], []
        for index, (target, budget) in enumerate(entries, 1):
            if rate == SINGLE:
                runs, detail = budget // 30, f'单倍 {budget // 30} 场'
            elif rate == DOUBLE:
                runs, detail = budget // 60, f'双倍 {budget // 60} 场'
            else:
                doubles, rem = divmod(budget, 60)
                singles = bool(rem)
                runs = doubles + int(singles)
                parts = [piece for piece in ((f'双倍 {doubles} 场' if doubles else ''),
                                             ('单倍 1 场' if singles else '')) if piece]
                detail = ' + '.join(parts)
            allocations.append((target, runs))
            lines.append(f'{index}. {training_category(target)} · {target}：预计 {budget} 精力 → {detail}')
        total_energy, total_runs = sum(x[1] for x in entries), sum(x[1] for x in allocations)
        lines.append(f'合计 {len(entries)} 个副本，预计消耗 {total_energy} 精力、共 {total_runs} 场。')
        if rate == RATE_AUTO:
            lines.append('每场按当时余额重新选择能支付的倍率；实际场次以逐场结算为准。')
        else:
            lines.append('按所选固定倍率逐场核验；实际场次以逐场结算为准。')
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
            '进入历练、开始任务时读取当时实际精力，先算单倍等效次数：每30精力记1次，不足30不计。',
            f'把单倍等效次数按以上顺序尽量平分给 {len(targets)} 个副本；每个副本拿到 n 次后：偶数 n → 领 n/2 次双倍；奇数 n → 领 (n-1)/2 次双倍 + 1 次单倍。',
            '同副本场次连续成组执行；每场仍按实读余额核对扣费，结果不明即停。',
            '当前仅展示分配规则；实际执行仍须逐场核对精力、入场次数和结算结果。',
        ]
        return _yes(f'全部消耗 · 已选 {len(targets)} 个副本', *lines)
    if type(energy) is not int or energy < 0:
        return _no('实际精力必须是非负整数。')
    units = split_training_runs(targets, energy)
    allocations = tuple((target, (count + 1) // 2) for target, count in units)
    total_units = sum(count for _, count in units)
    total_runs = sum(count for _, count in allocations)
    lines = []
    for index, ((target, count), (_name, count_units)) in enumerate(zip(allocations, units), 1):
        if count_units == 0:
            detail = '0 场'
        elif count_units % 2 == 0:
            detail = f'×{count} 场（{count_units // 2} 次双倍）'
        else:
            detail = f'×{count} 场（{count_units // 2} 次双倍 + 1 次单倍）'
        lines.append(f'{index}. {training_category(target)} · {target} {detail}')
    base, extra = divmod(total_units, len(targets))
    if total_units == 0:
        lines.append(f'当前精力 {energy}，不足 30，本次不执行任何场次。')
    else:
        lines.append(f'当前精力 {energy} → {total_units} 份单倍等效次数 → 共 {total_runs} 场（不足 30 的 {energy % 30} 精力不计）。')
        if len(targets) == 1:
            lines.append(f'全部 {total_units} 份次数分给唯一选中的副本；按奇偶折算为双倍/单倍场次。')
        elif extra:
            lines.append(f'按所选顺序平分次数：前 {extra} 个副本各 {base + 1} 份，其余各 {base} 份。')
        else:
            lines.append(f'按所选顺序平分次数：每个副本各 {base} 份。')
    lines.append('这是按开始任务时精力计算的计划；逐场结算后核对消耗、次数与结果，不足或结果不明即停。')
    return _yes(f'全部消耗 · 当前精力 {energy} → {total_runs} 场 · {len(targets)} 个副本', *lines,
                allocations=allocations)


def execution_reason_for_training(config) -> str | None:
    """新计划尚未接多副本执行器时一律拒绝，避免旧单目标循环忽略清单。"""
    plan = training_plan(config)
    if not plan.ok:
        return plan.error
    if config.get(TRAIN_MODE_KEY) in (MODE_COUNT, MODE_ALL):
        return None  # 两种模式都已接入一键日常：次数消耗逐副本按预算执行；全部消耗按实读精力轮转扣费。
    return '未知的历练消耗方式。'


def _weekly_counts(config) -> tuple[tuple[str, int], ...] | None:
    entries = []
    for dungeon, key in WEEK_COUNT_KEYS.items():
        count = _whole(config.get(key, 0))
        if count is None or not 0 <= count <= WEEKLY_MAX_COUNT:
            return None
        entries.append((dungeon, count))
    return tuple(entries)


def weekly_plan(config) -> Plan:
    """周本试算：次数消耗逐行选择周本与次数；全部消耗直接读两个次数。"""
    mode = config.get(WEEK_MODE_KEY, MODE_NONE)
    if mode == MODE_NONE:
        return _no('尚未选择周本的消耗方式。请选择「次数消耗」或「全部消耗」；未选择时不会打周本。')
    dungeons = tuple(weekly_review.DUNGEONS)
    if mode == MODE_COUNT:
        legacy = weekly_count_entries_from_config(config)
        if legacy is None:
            return _no('周本次数配置格式无效，请在设置页重新填写两个周本的次数。')
        # 新界面直接编辑两个内嵌次数；保留旧逐行清单的只读兼容供试算迁移。
        entries = legacy or tuple((dungeon, count) for dungeon, count in (_weekly_counts(config) or ()) if count > 0)
        problem = validate_weekly_count_entries(entries if entries is not None else ())
        if problem:
            return _no(problem if entries is not None else '周本次数配置格式无效，请在设置页重新填写两个周本的次数。')
        total = sum(count for _, count in entries)
        lines = [f'{index}. {target} ×{count} 次（最多 {count * WEEKLY_COST} 精力）'
                 for index, (target, count) in enumerate(entries, 1)]
        lines += [
            f'合计 {total} 次，每次固定 {WEEKLY_COST} 精力，计划最多消耗 {total * WEEKLY_COST} 精力。',
            '按以上顺序执行；每个周本达到所填次数、本周可用次数用尽或余额不足即停，'
            '不自动增加次数或改打未选择的周本。',
        ]
        return _yes(f'次数消耗 · {len(entries)} 个周本 · 共 {total} 次 · 最多 {total * WEEKLY_COST} 精力', *lines,
                    allocations=entries)
    if mode != MODE_ALL:
        return _no(f'未知的消耗方式：{mode!r}')
    if len(dungeons) != 2:
        return _no('周本列表与预期不符，停止试算。')
    entries = _weekly_counts(config)
    if entries is None:
        return _no(f'每周最多 {WEEKLY_MAX_COUNT} 次；「{dungeons[0]}次数」和「{dungeons[1]}次数」须为 0–{WEEKLY_MAX_COUNT} 的整数。')
    problem = validate_weekly_count_entries(tuple((dungeon, count) for dungeon, count in entries if count > 0))
    if problem:
        return _no(problem)
    total = sum(count for _, count in entries)
    lines = [f'{dungeon}：{count} 次（最多 {count * WEEKLY_COST} 精力）' for dungeon, count in entries]
    lines.append(f'合计 {total} 次，计划最多消耗 {total * WEEKLY_COST} 精力。')
    lines.append('按以上顺序执行；每个周本达到所填次数、本周可用次数用尽或余额不足即停止，不自行把次数加到另一个周本。')
    return _yes('全部消耗 · 每周刷取次数', *lines, allocations=tuple(entries))


def weekly_count_entries_from_config(config) -> tuple[tuple[str, int], ...] | None:
    """次数消耗：按顺序保存的 (周本, 次数) 行。"""
    raw = _read_list(config.get(WEEK_COUNT_PLAN_KEY, '[]'))
    if raw is None:
        return None
    entries = []
    for item in raw:
        if not isinstance(item, dict) or set(item) != {'target', 'count'}:
            return None
        target, count = item.get('target'), _whole(item.get('count'))
        if target not in weekly_review.DUNGEONS or count is None or not 1 <= count <= MAX_PLANNED_COUNT:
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
        return '尚未选择周本。请直接在设置页填写「永恒与瞬息次数」「告别与焚毁次数」；填 0 表示不打。'
    seen = set()
    for target, count in entries:
        if target not in weekly_review.DUNGEONS:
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


def execution_reason_for_weekly(config) -> str | None:
    """周本新授权已接入 WeeklyPlanModule；只返回未通过计划校验的原因。"""
    plan = weekly_plan(config)
    if not plan.ok:
        return plan.error
    return None


def migrate_plan_keys(raw, config):
    """丢弃旧原型字段，避免旧清单或旧预算被误当成新的多副本授权。"""
    notes = []
    old = raw.get(LEGACY_PLAN_KEY, config.get(LEGACY_PLAN_KEY))
    if old is not None:
        try:
            items = json.loads(old) if isinstance(old, str) else old
        except (TypeError, ValueError):
            items = None
        if isinstance(items, list):
            for item in items:
                if not isinstance(item, dict):
                    continue
                dungeon, count = item.get('dungeon'), _whole(item.get('count'))
                key = WEEK_COUNT_KEYS.get(dungeon)
                if key and count is not None and 0 <= count <= WEEKLY_MAX_COUNT and key not in raw:
                    dict.__setitem__(config, key, count)
                    notes.append(f'已将周本旧清单的「{dungeon}」次数 {count} 搬到「{key}」')

    old_train_mode = raw.get(TRAIN_MODE_KEY, config.get(TRAIN_MODE_KEY))
    old_weekly_mode = raw.get(WEEK_MODE_KEY, config.get(WEEK_MODE_KEY))
    obsolete = (LEGACY_EXPECTED_KEY, LEGACY_WEEK_EXPECTED_KEY, LEGACY_TRAIN_PLAN_KEY, '编辑历练刷取清单')
    had_old = any(key in raw for key in obsolete) or any(key in raw for key in (TRAIN_COUNT_PLAN_KEY, TRAIN_ALL_PLAN_KEY, WEEK_COUNT_PLAN_KEY))
    if old_train_mode != MODE_NONE and TRAIN_COUNT_PLAN_KEY not in raw and TRAIN_ALL_PLAN_KEY not in raw:
        dict.__setitem__(config, TRAIN_MODE_KEY, MODE_NONE)
        notes.append('旧版历练预算/次数清单格式已变更，已恢复为「未选择」，请重新设置副本')
    if old_weekly_mode == MODE_COUNT and WEEK_COUNT_PLAN_KEY not in raw:
        dict.__setitem__(config, WEEK_MODE_KEY, MODE_NONE)
        notes.append('旧版单目标周本次数设置已取消，已恢复为「未选择」，请重新选择各周本和次数')
    for key in (*obsolete, LEGACY_PLAN_KEY, '分配方式', '编辑刷取清单',
                WEEK_COUNT_TARGET_KEY, WEEK_COUNT_VALUE_KEY):
        raw.pop(key, None)
        config.pop(key, None)
    return notes
