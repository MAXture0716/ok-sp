"""一键日常实际运行时的断点进度落盘器（Part of #376）。

边界与约定：
- 复用 daily_resume.py（#408）的 from_daily_report / CheckpointStore / BudgetSnapshot / compute_config_digest，
  不另写预算、脱敏或待核规则，不重复实现任务队列。
- 纯流程层独立模块，不导入 OK、Qt、pywin32、任务入口或界面代码，与开放中的 #435 / #448 / #449 零冲突。
- 仅在真正取得执行运行权后才允许写入；未取得运行权、并发重复启动、过期轮次回调和原子写失败绝不覆盖有效旧断点。
- 与「保存执行报告」开关解耦；绝不落盘原始说明、账号明文、UID、完整配置、截图或本机绝对路径；绝不清除或归档待核记录。
- 账号、刷新周期或共享预算缺少可靠依据时保持未知状态（不可续跑、阻断消费、不自动恢复输入）。
"""
from __future__ import annotations

from collections.abc import Mapping
from dataclasses import replace
from math import isfinite
from pathlib import Path
from threading import Lock
from typing import Callable, Iterable

from src.daily_flow import daily_order
from src.daily_flow.contracts import ModuleResult, ModuleStatus
from src.daily_flow.daily_resume import (
    BudgetSnapshot,
    CheckpointError,
    CheckpointStore,
    DEFAULT_CHECKPOINT_PATH,
    DailyCheckpoint,
    compute_config_digest,
    from_daily_report,
)
from src.daily_flow.journal import (
    ActionJournal,
    DEFAULT_PENDING_PATH,
    LEGACY_ESTATE_PENDING_PATH,
    affects,
    blocks_all_inputs,
    list_pending_records,
)
from src.daily_flow.report import DailyReport
from src.daily_flow.window_retry import INTERRUPTIONS

SHARED_BUDGET_ENABLED_KEY = '跨任务共享预算'
SHARED_BUDGET_LIMIT_KEYS = (
    '共享精力上限',
    '共享精力预留',
    '共享空闲行程上限',
    '共享空闲行程预留',
)

# 基础日常与历练配置摘要白名单键（不含账号、UID、凭据或自由文本）
DIGEST_OPTION_KEYS = (
    '自动历练', '历练目标', '日常筹备', '潜质探索', '行装整顿', '手法积累', '重案回顾',
    '领取倍率', '本轮精力预算（0仅单场）', '预留精力（0不预留）', '体力药上限（每次运行，0不用）',
    '保存执行报告', '总超时（秒）',
)

# 主任务消费授权与跨任务共享预算白名单键（对齐 gift_plan / training_run / #435 reward_budget）
SPENDING_DIGEST_OPTION_KEYS = (
    '允许消耗精力领奖',
    '每日送礼', '每天送几个人', '每人送几件', '礼物不够就去买', '先买哪种',
    '古董币至少留多少', '最多花多少古董币', '只送给这些人', '不送这些人', '不喜欢的也送',
    '跨任务共享预算', '共享精力上限', '共享精力预留', '共享空闲行程上限', '共享空闲行程预留',
)

# 已选追加玩法中影响消费、领奖、印章与倍率的按模块白名单键（未勾选玩法的设置不纳入本轮摘要）
EXTRA_SPENDING_KEYS_BY_MODULE: dict[str, tuple[str, ...]] = {
    'extra_hotel': ('刷取次数', '自动领取宝箱奖励', '领奖倍率', '四层速刷', '自动点会员特权'),
    'extra_coffee': ('领取次数',),
    'extra_idle': ('消耗模式', '部分领取次数'),
    'extra_vine': ('领取次数',),
    'extra_street': ('领取次数', '抓几个就停'),
}

# 追加玩法白名单总键集合（向后兼容旧常量导入）
EXTRA_SPEND_KEYS = tuple(dict.fromkeys(
    key for keys in EXTRA_SPENDING_KEYS_BY_MODULE.values() for key in keys
))

_ACTIVE_RUN_LOCK = Lock()
_ACTIVE_RUN_TOKEN: object | None = None


def _safe_digest_value(value: object) -> tuple[bool, object]:
    """仅提取可稳定序列化且不含复杂对象的白名单配置值（只参与单向哈希，绝不落盘原文）。"""
    if value is None or isinstance(value, (bool, int, str)):
        return True, value
    if isinstance(value, float):
        return (True, value) if isfinite(value) else (False, None)
    if isinstance(value, (list, tuple)):
        items = []
        for item in value:
            if item is None or isinstance(item, (bool, int, str)):
                items.append(item)
            elif isinstance(item, float) and isfinite(item):
                items.append(item)
        return True, items
    return False, None


def checkpoint_path_for(config_file: Path | str | None = None, *, config_folder: Path | str | None = None) -> Path:
    """根据配置目录或配置文件路径解析同目录断点文件路径（默认 configs/daily-resume.json）。"""
    if config_folder is not None:
        return Path(config_folder) / DEFAULT_CHECKPOINT_PATH.name
    if config_file:
        return Path(config_file).with_name(DEFAULT_CHECKPOINT_PATH.name)
    return DEFAULT_CHECKPOINT_PATH


def extra_spending_options(
    daily,
    config: Mapping | None,
    *,
    extra_configs: Mapping[str, Mapping] | None = None,
    ordered_ids: Iterable[str] | None = None,
) -> dict[str, object]:
    """只读采集当前已勾选追加玩法的消费/领奖设置白名单值，不落盘完整配置或自由文本。

    仅采集已勾选追加玩法自身对应的白名单键；未勾选玩法的设置变化不影响本轮摘要。
    显式传入 extra_configs 时优先覆盖对应模块，其余已勾选模块从 daily.executor.onetime_tasks 读取。
    """
    if not isinstance(config, Mapping):
        return {}
    from src.daily_flow import extras  # 局部导入，避免包级循环依赖

    selected_ids: list[str] = []
    if ordered_ids is not None:
        for mod_id in ordered_ids:
            if mod_id in daily_order.EXTRAS and mod_id not in selected_ids:
                selected_ids.append(mod_id)
    else:
        for label in extras.chosen(config):
            mod_id = extras.IDS.get(label)
            if mod_id and mod_id not in selected_ids:
                selected_ids.append(mod_id)
        for mod_id, label in daily_order.EXTRAS.items():
            if config.get(label) is True and mod_id not in selected_ids:
                selected_ids.append(mod_id)

    if not selected_ids:
        return {}

    executor = getattr(daily, 'executor', None) if daily is not None else None
    has_tasks = bool(getattr(executor, 'onetime_tasks', None))
    collected: dict[str, object] = {}

    for mod_id in sorted(selected_ids):
        allowed_keys = EXTRA_SPENDING_KEYS_BY_MODULE.get(mod_id, ())
        if not allowed_keys:
            continue
        other_cfg = None
        if isinstance(extra_configs, Mapping) and mod_id in extra_configs:
            candidate = extra_configs.get(mod_id)
            if isinstance(candidate, Mapping):
                other_cfg = candidate
        elif has_tasks:
            label = daily_order.EXTRAS.get(mod_id)
            if label and label in extras.TASKS:
                other = extras.task_of(daily, label)
                candidate = getattr(other, 'config', None)
                if isinstance(candidate, Mapping):
                    other_cfg = candidate
        if not isinstance(other_cfg, Mapping):
            continue
        for key in allowed_keys:
            if key not in other_cfg:
                continue
            ok, safe_val = _safe_digest_value(other_cfg.get(key))
            if ok:
                collected[f'extra:{mod_id}:{key}'] = safe_val
    return collected


def plan_order_and_digest(
    config: Mapping | None,
    *,
    daily=None,
    extra_configs: Mapping[str, Mapping] | None = None,
    fallback_order: Iterable[str] = (),
    include_spending_keys: bool = True,
) -> tuple[tuple[str, ...], str]:
    """按 daily_order.arranged(config) 提取本轮有序模块标识及稳定配置摘要（保存端与预览端共用）。

    默认包含主任务消费授权、跨任务共享预算以及已选追加玩法的消费与倍率设置，
    确保任一消费授权变动都会改变摘要，旧授权不得静默沿用。
    """
    if not isinstance(config, Mapping):
        ordered = tuple(dict.fromkeys(str(m) for m in fallback_order if m))
        return ordered, compute_config_digest(ordered)

    arranged_labels = daily_order.arranged(config)
    label_to_id = {label: mod_id for mod_id, label in daily_order.KEYS.items()}
    ordered_ids: list[str] = []
    for label in arranged_labels:
        mod_id = label_to_id.get(label)
        if mod_id and config.get(label) is True and mod_id not in ordered_ids:
            ordered_ids.append(mod_id)
    for mod_id, label in daily_order.EXTRAS.items():
        if config.get(label) is True and mod_id not in ordered_ids:
            ordered_ids.append(mod_id)
    if not ordered_ids:
        for mod_id in fallback_order:
            text = str(mod_id)
            if text and text not in ordered_ids:
                ordered_ids.append(text)

    ordered = tuple(ordered_ids)
    keys = (*DIGEST_OPTION_KEYS, *SPENDING_DIGEST_OPTION_KEYS) if include_spending_keys else DIGEST_OPTION_KEYS
    options: dict[str, object] = {}
    for key in keys:
        if key not in config:
            continue
        ok, safe_val = _safe_digest_value(config.get(key))
        if ok:
            options[key] = safe_val
    if include_spending_keys:
        options.update(extra_spending_options(
            daily, config, extra_configs=extra_configs, ordered_ids=ordered,
        ))

    return ordered, compute_config_digest(ordered, options)


def stop_reason_for(
    report: DailyReport | None,
    *,
    exc: BaseException | None = None,
    hard_stop: str | None = None,
) -> str:
    """将退出异常、硬停原因或报告状态归类为固定短标识（绝不携带原始异常文本、路径或隐私信息）。"""
    if exc is not None:
        name = type(exc).__name__
        if name == 'FinishedException':
            return 'exiting'
        if name == 'TaskDisabledException':
            return 'task_disabled'
        return 'interrupted'
    stop_text = hard_stop if hard_stop is not None else INTERRUPTIONS.hard_stop
    if stop_text:
        return 'f10' if 'F10' in str(stop_text).upper() else 'manual_stop'
    if report is not None:
        if report.pending:
            return 'pending_locked'
        notes = getattr(report, 'notes', None) or ()
        if any('窗口未恢复' in str(n) or '窗口遮挡或失焦' in str(n) for n in notes):
            return 'window_not_recovered'
        if report.overall_status:
            status = str(report.overall_status)
            if status in ('completed', 'partial', 'timed_out', 'not_returned', 'failed', 'unconfirmed', 'uncertain',
                          'not_authorized', 'busy', 'no_work'):
                return status
    return 'interrupted'


def _snapshot_report(report: DailyReport, extra_modules: Iterable[ModuleResult] = ()) -> DailyReport:
    """构造供 from_daily_report 使用的最小快照。

    - 不落盘任何模块原始 note（避免 OCR 原文、未标注名字或本机路径进入断点）；
    - 区分「已点击」与「已核验」：若已产生动作（actions > 0）却零核验（verified_actions <= 0），
      即使状态为 COMPLETED 也降级为 UNCONFIRMED，绝不记成已完成；
    - 将 SKIPPED_PENDING 归入待核验态（UNCERTAIN -> pending），与 #448 一致；
    - 锁文件名只保留基名，不含本机目录路径。
    """
    existing_ids = {m.module_id for m in report.modules}
    sanitized: list[ModuleResult] = []
    for mod in (*extra_modules, *report.modules):
        if mod in extra_modules and mod.module_id in existing_ids:
            continue
        status = mod.status
        if status is ModuleStatus.SKIPPED_PENDING:
            status = ModuleStatus.UNCERTAIN
        elif status is ModuleStatus.COMPLETED and mod.actions > 0 and mod.verified_actions <= 0:
            status = ModuleStatus.UNCONFIRMED
        sanitized.append(replace(mod, status=status, note=''))
    safe_locks = {}
    for name in (report.locks or {}):
        base = Path(str(name)).name
        if base and base not in ('.', '..'):
            safe_locks[base] = ''
    return DailyReport(
        run_id=report.run_id,
        started_at=report.started_at,
        finished_at=report.finished_at,
        overall_status=report.overall_status,
        modules=sanitized,
        action_count=report.action_count,
        verified_count=report.verified_count,
        returned_home=report.returned_home,
        returned_menu=report.returned_menu,
        pending=report.pending,
        notes=[],
        locks=safe_locks,
    )


def _checkpoint_signature(cp: DailyCheckpoint) -> tuple:
    """不含 saved_at 的业务内容签名，用于避免重复写盘。"""
    budget = None if cp.budget is None else (
        cp.budget.enabled,
        cp.budget.confirmed,
        cp.budget.energy_used,
        cp.budget.energy_remaining,
        cp.budget.idle_trip_used,
        cp.budget.idle_trip_remaining,
        cp.budget.locked,
        cp.budget.source,
    )
    items = tuple((i.module_id, i.title, i.state, i.verified_actions, i.remaining_units) for i in cp.items)
    return (
        cp.run_id,
        cp.cycle_key,
        cp.account_digest,
        cp.config_digest,
        cp.order,
        items,
        budget,
        cp.pending_lock_files,
        cp.stop_reason,
    )


def _extract_partial_remaining(report: DailyReport) -> dict[str, int | None]:
    """仅当模块结果显式携带非负整数 remaining_units 时才读取；未知保持 None，绝不猜测。"""
    out: dict[str, int | None] = {}
    for mod in report.modules:
        if mod.status is ModuleStatus.PARTIAL:
            val = getattr(mod, 'remaining_units', None)
            if type(val) is int and val >= 0:
                out[mod.module_id] = val
    return out


def _extract_budget_config(config: Mapping | None) -> dict[str, object] | None:
    """只提取白名单中的共享预算开关、上限与预留键值，不持有完整配置。"""
    if not isinstance(config, Mapping):
        return None
    out: dict[str, object] = {}
    for key in (SHARED_BUDGET_ENABLED_KEY, *SHARED_BUDGET_LIMIT_KEYS):
        if key in config:
            out[key] = config.get(key)
    return out


def _journal_resource_locks(
    journal: ActionJournal | None = None,
    live_pending_records=None,
) -> tuple[bool, bool]:
    """只读检查实时待核记录对精力与空闲行程的锁定状态，不迁移或修改账本文件。"""
    records = None
    if live_pending_records is not None:
        records = tuple(live_pending_records)
    elif journal is not None:
        try:
            records = tuple(list_pending_records(journal))
        except (OSError, ValueError):
            return True, True
    if not records:
        return False, False
    energy_locked = False
    trip_locked = False
    for rec in records:
        if blocks_all_inputs(rec):
            return True, True
        kind = getattr(rec, 'kind', rec)
        if not isinstance(kind, str):
            return True, True
        if affects(kind, 'training') or affects(kind, 'hotel'):
            energy_locked = True
        if affects(kind, 'coffee') or affects(kind, 'vine') or affects(kind, 'street'):
            trip_locked = True
    return energy_locked, trip_locked


def _is_resource_account(obj) -> bool:
    return all(hasattr(obj, name) for name in ('spent', 'remaining', 'reserve', 'balance', 'pending', 'journal_locked'))


def _account_effective_remaining(account) -> tuple[int, int | None, bool]:
    """从真实 ResourceBudget 账户提取 (已用, 扣减预留后的有效剩余, 是否锁定)。"""
    raw_spent = getattr(account, 'spent', 0)
    used = raw_spent if type(raw_spent) is int and raw_spent >= 0 else 0
    account_locked = bool(getattr(account, 'pending', None) or getattr(account, 'journal_locked', False))
    if account_locked:
        return used, None, True
    raw_rem = getattr(account, 'remaining', None)
    if type(raw_rem) is not int or raw_rem < 0:
        return used, None, False
    if raw_rem == 0:
        return used, 0, False
    raw_reserve = getattr(account, 'reserve', 0)
    reserve = raw_reserve if type(raw_reserve) is int and raw_reserve >= 0 else 0
    balance = getattr(account, 'balance', None)
    if type(balance) is int and balance >= 0:
        return used, max(0, min(raw_rem, balance - reserve)), False
    if reserve == 0:
        return used, raw_rem, False
    # 设定了预留但尚未实读余额：保留已用额度，剩余额度置未知直到实读余额核对预留
    return used, None, False


def _has_active_usage(budget: BudgetSnapshot | None) -> bool:
    """判断预算快照是否包含已启用且不可被静默清零的已用额度、耗尽状态或锁定。"""
    return bool(
        budget is not None
        and budget.enabled
        and (
            budget.energy_used > 0
            or budget.idle_trip_used > 0
            or budget.locked
            or budget.energy_remaining == 0
            or budget.idle_trip_remaining == 0
        )
    )


def _preserve_checkpoint_usage(
    checkpoint_budget: BudgetSnapshot | None,
    *extra_budgets: BudgetSnapshot | None,
    locked: bool = False,
    source: str = 'unconnected',
) -> BudgetSnapshot:
    """在缺少实时预算或发生配置冲突时保留各方已用与已耗尽状态，绝不清零。"""
    active = [b for b in (checkpoint_budget, *extra_budgets) if b is not None and b.enabled]
    if not active:
        return BudgetSnapshot(enabled=True, confirmed=False, locked=locked, source=source)
    return BudgetSnapshot(
        enabled=True,
        confirmed=False,
        energy_used=max(b.energy_used for b in active),
        energy_remaining=0 if any(b.energy_remaining == 0 for b in active) else None,
        idle_trip_used=max(b.idle_trip_used for b in active),
        idle_trip_remaining=0 if any(b.idle_trip_remaining == 0 for b in active) else None,
        locked=locked or any(b.locked for b in active),
        source=source,
    )


def _tighten_remaining(live_rem: int | None, cp_rem: int | None) -> int | None:
    if cp_rem == 0 or live_rem == 0:
        return 0
    if live_rem is None:
        return None
    if cp_rem is None:
        return live_rem
    return min(live_rem, cp_rem)


def snapshot_shared_budget(
    shared,
    *,
    config: Mapping | None = None,
    journal: ActionJournal | None = None,
    live_pending_records=None,
    checkpoint_budget: BudgetSnapshot | None = None,
) -> BudgetSnapshot:
    """将真实 #374 SharedBudget / 既有快照 / Mapping 与配置、实时账本和断点记录统一合并为三态 BudgetSnapshot。

    规则：
    1. SharedBudget.start(config) 在关闭时返回 None，绝不仅凭 shared is None 判定已关闭；
       只有配置中显式存在 '跨任务共享预算': False（且未传入启用中的共享预算、未丢弃断点已用/锁定/耗尽）才返回 disabled。
    2. 所有输入类型（None / BudgetSnapshot / Mapping / SharedBudget / 兼容对象）遇到显式开关矛盾或断点已用快照时，
       一律走同一套「保留已用且锁定」保护规则，绝不返回 disabled 清零已用额度或按独立授权放行。
    3. 真实 SharedBudget 结合预留（reserve）、最近实读余额（balance）与实时账本待核锁定计算有效剩余。
    4. 与断点合并时，重启后传入 None 或新建空白 SharedBudget（used < checkpoint.used）绝不把已用额度清零，
       也不允许反弹已耗尽（0）额度或误开新一轮。
    """
    cfg_flag: bool | None = None
    if isinstance(config, Mapping) and SHARED_BUDGET_ENABLED_KEY in config:
        raw_flag = config.get(SHARED_BUDGET_ENABLED_KEY)
        if type(raw_flag) is not bool:
            return _preserve_checkpoint_usage(checkpoint_budget, locked=True, source='invalid_budget_config')
        cfg_flag = raw_flag

    if shared is None:
        if cfg_flag is False:
            if _has_active_usage(checkpoint_budget):
                return _preserve_checkpoint_usage(checkpoint_budget, locked=True, source='checkpoint_preserved')
            return BudgetSnapshot.disabled()
        return _preserve_checkpoint_usage(checkpoint_budget, locked=False, source='unconnected')

    if isinstance(shared, BudgetSnapshot):
        snap = shared
    elif isinstance(shared, Mapping):
        snap = BudgetSnapshot.from_dict(dict(shared))
    else:
        # 真实 #374 SharedBudget（或兼容对象）
        check_fn = getattr(shared, 'check', None)
        if (callable(check_fn) and cfg_flag is True
                and isinstance(config, Mapping) and SHARED_BUDGET_ENABLED_KEY in config):
            try:
                check_fn(config)
            except (RuntimeError, ValueError):
                energy_acc = getattr(shared, 'energy', None)
                trip_acc = getattr(shared, 'idle_trip', None)
                e_used = int(getattr(energy_acc, 'spent', getattr(shared, 'energy_used', 0)) or 0)
                t_used = int(getattr(trip_acc, 'spent', getattr(shared, 'idle_trip_used', 0)) or 0)
                live_partial = BudgetSnapshot(
                    enabled=True, confirmed=False,
                    energy_used=max(0, e_used), idle_trip_used=max(0, t_used),
                    locked=True, source='budget_config_changed',
                )
                return _preserve_checkpoint_usage(
                    checkpoint_budget, live_partial, locked=True, source='budget_config_changed',
                )

        if getattr(shared, 'enabled', True) is False:
            snap = BudgetSnapshot.disabled()
        else:
            energy_acc = getattr(shared, 'energy', None)
            trip_acc = getattr(shared, 'idle_trip', None)
            if _is_resource_account(energy_acc) and _is_resource_account(trip_acc):
                e_used, e_rem, e_locked = _account_effective_remaining(energy_acc)
                t_used, t_rem, t_locked = _account_effective_remaining(trip_acc)
                e_j_locked, t_j_locked = _journal_resource_locks(journal, live_pending_records)
                if e_j_locked:
                    e_locked, e_rem = True, None
                if t_j_locked:
                    t_locked, t_rem = True, None
                any_locked = e_locked or t_locked or bool(getattr(shared, 'locked', False))
                confirmed = (not any_locked) and (e_rem is not None or t_rem is not None)
                snap = BudgetSnapshot(
                    enabled=True,
                    confirmed=confirmed,
                    energy_used=e_used,
                    energy_remaining=e_rem,
                    idle_trip_used=t_used,
                    idle_trip_remaining=t_rem,
                    locked=any_locked,
                    source='shared_budget_374',
                )
            else:
                snap = BudgetSnapshot.from_shared_budget(shared)

    # 统一三态冲突与断点保护门禁（覆盖 BudgetSnapshot / Mapping / SharedBudget / 兼容对象）
    if not snap.enabled:
        if cfg_flag is True:
            return _preserve_checkpoint_usage(checkpoint_budget, locked=True, source='budget_config_mismatch')
        if _has_active_usage(checkpoint_budget):
            return _preserve_checkpoint_usage(checkpoint_budget, locked=True, source='checkpoint_preserved')
        return BudgetSnapshot.disabled()

    if cfg_flag is False:
        return _preserve_checkpoint_usage(checkpoint_budget, snap, locked=True, source='budget_config_mismatch')

    if journal is not None or live_pending_records is not None:
        e_j_locked, t_j_locked = _journal_resource_locks(journal, live_pending_records)
        if e_j_locked or t_j_locked:
            snap = BudgetSnapshot(
                enabled=True,
                confirmed=False,
                energy_used=snap.energy_used,
                energy_remaining=None if e_j_locked else snap.energy_remaining,
                idle_trip_used=snap.idle_trip_used,
                idle_trip_remaining=None if t_j_locked else snap.idle_trip_remaining,
                locked=True,
                source=snap.source,
            )

    if checkpoint_budget is not None and checkpoint_budget.enabled:
        if snap.energy_used < checkpoint_budget.energy_used or snap.idle_trip_used < checkpoint_budget.idle_trip_used:
            return BudgetSnapshot(
                enabled=True,
                confirmed=False,
                energy_used=max(snap.energy_used, checkpoint_budget.energy_used),
                energy_remaining=0 if checkpoint_budget.energy_remaining == 0 else None,
                idle_trip_used=max(snap.idle_trip_used, checkpoint_budget.idle_trip_used),
                idle_trip_remaining=0 if checkpoint_budget.idle_trip_remaining == 0 else None,
                locked=True,
                source='restart_reset_blocked',
            )
        tight_e = _tighten_remaining(snap.energy_remaining, checkpoint_budget.energy_remaining)
        tight_t = _tighten_remaining(snap.idle_trip_remaining, checkpoint_budget.idle_trip_remaining)
        still_locked = snap.locked or (checkpoint_budget.locked and journal is None and live_pending_records is None)
        snap = BudgetSnapshot(
            enabled=True,
            confirmed=snap.confirmed and not still_locked and (tight_e is not None or tight_t is not None),
            energy_used=snap.energy_used,
            energy_remaining=None if still_locked else tight_e,
            idle_trip_used=snap.idle_trip_used,
            idle_trip_remaining=None if still_locked else tight_t,
            locked=still_locked,
            source=snap.source,
        )

    return snap


class RuntimeCheckpointRecorder:
    """管理一轮一键日常的断点保存生命周期。

    保障：
    1. 并发重复启动时 try_begin() 返回 False，不触碰旧断点；
    2. 未取得运行权（activated=False）时拒绝写入，避免 not_authorized / LeaseBusy / 预检待核阻断覆盖有效旧断点；
    3. 轮次结束或被新轮次替代后拒绝过期回调回写；
    4. 相同进度签名不重复写盘；
    5. 写入失败仅上报告警，不抛出破坏主流程，原子写保障不覆盖原有有效旧断点；
    6. 缺少可靠账号、刷新周期或共享预算依据时保留未知状态，绝不伪造值。
    """

    def __init__(
        self,
        store: CheckpointStore,
        order: Iterable[str],
        config_digest: str,
        *,
        cycle_key: str = '',
        account_digest: str = '',
        budget_supplier: Callable[[], object] | None = None,
        budget_config: Mapping | None = None,
        journal_supplier: Callable[[], ActionJournal | None] | None = None,
        extra_modules_supplier: Callable[[], Iterable[ModuleResult]] | None = None,
        on_error: Callable[[Exception], None] | None = None,
    ):
        self.store = store
        self.order = tuple(dict.fromkeys(str(m) for m in order if m))
        self.config_digest = str(config_digest)
        self.cycle_key = str(cycle_key or '')
        self.account_digest = str(account_digest or '')
        self._budget_supplier = budget_supplier
        self._budget_config = _extract_budget_config(budget_config)
        self._journal_supplier = journal_supplier
        self._extra_modules_supplier = extra_modules_supplier
        self._on_error = on_error
        self._token = object()
        self._owns_run = False
        self._activated = False
        self._closed = False
        self._last_signature: tuple | None = None
        self._last_budget: BudgetSnapshot | None = None
        self.save_count = 0

    @property
    def activated(self) -> bool:
        return self._activated

    @property
    def closed(self) -> bool:
        return self._closed

    def try_begin(self) -> bool:
        """非阻塞获取一键日常轮次权；已有运行中的一键日常时返回 False。"""
        global _ACTIVE_RUN_TOKEN
        if self._closed or self._owns_run:
            return False
        if not _ACTIVE_RUN_LOCK.acquire(blocking=False):
            return False
        self._owns_run = True
        _ACTIVE_RUN_TOKEN = self._token
        return True

    def activate(self) -> None:
        """确认本轮已真正取得执行运行权后，才开放断点写入。"""
        if self._owns_run and not self._closed and _ACTIVE_RUN_TOKEN is self._token:
            self._activated = True

    def on_progress(
        self,
        report: DailyReport,
        *,
        activated: bool = False,
        stop_reason: str = '',
        exc: BaseException | None = None,
    ) -> bool:
        """供编排器与追加任务调用的进度回调。"""
        if activated:
            self.activate()
        return self.save(report, stop_reason=stop_reason, exc=exc)

    def _current_budget(self) -> BudgetSnapshot:
        raw = self._budget_supplier() if callable(self._budget_supplier) else None
        journal = self._journal_supplier() if callable(self._journal_supplier) else None
        return snapshot_shared_budget(
            raw,
            config=self._budget_config,
            journal=journal,
            checkpoint_budget=self._last_budget,
        )

    def save(
        self,
        report: DailyReport | None,
        *,
        stop_reason: str = '',
        exc: BaseException | None = None,
    ) -> bool:
        """原子保存当前最少必要进度。未授权、已关闭、无变化或保存失败时安全返回 False。"""
        if (
            not self._owns_run
            or self._closed
            or _ACTIVE_RUN_TOKEN is not self._token
            or not self._activated
            or report is None
            or not self.order
        ):
            return False
        try:
            extra_mods = tuple(self._extra_modules_supplier()) if callable(self._extra_modules_supplier) else ()
            snapshot = _snapshot_report(report, extra_modules=extra_mods)
            reason = stop_reason or stop_reason_for(report, exc=exc)
            checkpoint = from_daily_report(
                snapshot,
                self.order,
                cycle_key=self.cycle_key,
                account_digest=self.account_digest,
                config_digest=self.config_digest,
                budget=self._current_budget(),
                partial_remaining=_extract_partial_remaining(report),
                stop_reason=reason,
            )
            sig = _checkpoint_signature(checkpoint)
            if sig == self._last_signature:
                return False
            self.store.save(checkpoint)
            self._last_signature = sig
            self._last_budget = checkpoint.budget
            self.save_count += 1
            return True
        except (CheckpointError, OSError, ValueError) as error:
            if callable(self._on_error):
                self._on_error(error)
            return False

    def close(self) -> None:
        """结束本轮并释放轮次权，此后任何过期回调都不会再回写断点。"""
        global _ACTIVE_RUN_TOKEN
        self._closed = True
        if self._owns_run:
            self._owns_run = False
            if _ACTIVE_RUN_TOKEN is self._token:
                _ACTIVE_RUN_TOKEN = None
            _ACTIVE_RUN_LOCK.release()


def create_recorder_for_task(
    task,
    config: Mapping | None,
    *,
    fallback_order: Iterable[str] = (),
    extra_configs: Mapping[str, Mapping] | None = None,
    store: CheckpointStore | None = None,
    journal: ActionJournal | None = None,
    cycle_key: str = '',
    account_digest: str = '',
    include_spending_keys: bool = True,
) -> RuntimeCheckpointRecorder:
    """按任务配置构造与同配置目录绑定的运行时断点记录器，缺可靠依据时保持未知。"""
    active_store = store or getattr(task, 'checkpoint_store', None)
    if active_store is None:
        cfg_file = getattr(getattr(task, 'config', None), 'config_file', None)
        active_store = CheckpointStore(checkpoint_path_for(cfg_file))
    order, digest = plan_order_and_digest(
        config,
        daily=task,
        extra_configs=extra_configs,
        fallback_order=fallback_order,
        include_spending_keys=include_spending_keys,
    )

    def _warn(err: Exception) -> None:
        log_warning = getattr(task, 'log_warning', None)
        if callable(log_warning):
            log_warning(f'断点进度写入失败（已保留原有记录）：{type(err).__name__}', screenshot=False)

    def _resolve_journal() -> ActionJournal | None:
        if journal is not None:
            return journal
        attached = getattr(task, 'checkpoint_journal', None)
        if attached is not None:
            return attached
        folder = active_store.path.parent
        return ActionJournal(
            folder / DEFAULT_PENDING_PATH.name,
            legacy_path=folder / LEGACY_ESTATE_PENDING_PATH.name,
        )

    return RuntimeCheckpointRecorder(
        active_store,
        order,
        digest,
        cycle_key=cycle_key,
        account_digest=account_digest,
        budget_supplier=lambda: getattr(task, 'shared_budget', None),
        budget_config=config,
        journal_supplier=_resolve_journal,
        extra_modules_supplier=lambda: getattr(task, '_build_skips', ()),
        on_error=_warn,
    )
