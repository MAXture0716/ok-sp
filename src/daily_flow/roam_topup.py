"""城中漫游按足迹缺口智能补满规划与逐步核验控制器（#377）。

职责与边界：
- 复用 daily_plan.py 的快照/缺口/到账核验与 extras.py（#366）的任务接力，不另起任务队列。
- 默认关闭；优先免费可完成任务，先领已完成任务和可领礼盒，再按新画面算缺口。
- 每次只执行下一步并重读进度，预测分值绝不当作到账；达 100 立即停止补做，不取消用户已安排的任务。
- 涉及精力或空闲行程消耗的候选默认关闭，待 #374 共享预算接口确定并由用户显式授权后方可接入。
- 不自动购买、不扩大权限、不拉入希尔伯特旅馆、不在顶层导入 OK/Qt/Windows。
"""
from dataclasses import dataclass
from itertools import combinations
from typing import Callable, Iterable

from src.daily_flow import daily_order, extras, reward_budget
from src.daily_flow.contracts import ModuleStatus
from src.daily_flow.daily_plan import (
    TIERS,
    Candidate,
    Snapshot,
    plan_daily,
    verify_claim,
)

ENABLED_KEY = '足迹自动补满'
ALLOW_SPEND_KEY = '足迹补满允许消耗资源'
TARGET_POINTS = max(TIERS)

# 首批支持的补足候选映射：仅限已有实现、进度可核实的任务，不含旅馆与购买项。
FREE_TOPUP_TASKS = {
    'estate': '城市地产',
    'mail': '邮件',
    'gift': '每日送礼',
    'extra_bounty': '自动悬赏',
    'extra_street': '自动刷狼人',
}
ALWAYS_FREE_TASKS = frozenset({'estate', 'mail', 'extra_bounty'})
CONDITIONAL_FREE_TASKS = frozenset({'gift', 'extra_street'})
PAID_TOPUP_TASKS = {
    'training': '自动历练',
    'extra_coffee': '咖啡工坊',
    'extra_vine': '红藤秘弈',
    'extra_idle': '速清空闲行程',
}
SUPPORTED_TOPUP_TASKS = {**FREE_TOPUP_TASKS, **PAID_TOPUP_TASKS}
EXCLUDED_TASKS = frozenset({'extra_hotel', '希尔伯特旅馆'})
_LABEL_TO_CAP = {label: cap for cap, label in SUPPORTED_TOPUP_TASKS.items()}

_TASK_ORDER = {
    key: idx
    for idx, key in enumerate((*daily_order.MODULES.keys(), *daily_order.EXTRAS.keys()))
}
_MAX_COMBINATION_CANDIDATES = 16


@dataclass(frozen=True)
class TopupStep:
    """单次待执行或建议的动作。"""
    kind: str  # 'claim' | 'gift' | 'task'
    key: str
    expected_points: int
    free: bool = True
    cost: tuple[tuple[str, int], ...] = ()
    task_label: str = ''
    capability: str = ''
    cost_state: str = 'confirmed_free'  # 'confirmed_free' | 'paid' | 'unknown_cost'


@dataclass(frozen=True)
class TopupAdvice:
    """只读缺口试算与下一步建议（只读结果，不代表已执行或已到账）。"""
    status: str  # 'claim_ready' | 'gift_ready' | 'target_reached' | 'recommend_free' | 'recommend_paid' | 'partial_free' | 'insufficient' | 'blocked_pending' | 'unconfirmed'
    current_points: int
    deficit: int
    next_step: TopupStep | None
    suggested_order: tuple[TopupStep, ...] = ()
    ready_gifts: tuple[int, ...] = ()
    remaining_deficit_after_suggestion: int = 0
    skipped_reasons: tuple[tuple[str, str], ...] = ()
    note: str = ''


@dataclass(frozen=True)
class TopupReport:
    """补足流程结束后的汇总，严格区分只读试算、已执行与已核验。"""
    outcome: str  # 'dry_run' | 'completed' | 'partial' | 'uncertain' | 'unconfirmed' | 'stopped' | 'disabled'
    start_points: int
    end_points: int
    remaining_deficit: int
    claimed_rows: tuple[str, ...] = ()
    claimed_tiers: tuple[int, ...] = ()
    suggested_order: tuple[str, ...] = ()
    executed_tasks: tuple[str, ...] = ()
    verified_steps: int = 0
    stop_reason: str = ''
    skipped_reasons: tuple[tuple[str, str], ...] = ()

    def summary(self) -> str:
        tiers = '、'.join(str(t) for t in self.claimed_tiers) if self.claimed_tiers else '无'
        execs = '、'.join(self.executed_tasks) if self.executed_tasks else '无'
        return (
            f'足迹补满（{self.outcome}）：{self.start_points} → {self.end_points}（仍缺 {self.remaining_deficit}）｜'
            f'已核验礼盒：{tiers}｜已执行补做：{execs}｜说明：{self.stop_reason}'
        )


def _cost_totals(candidates: Iterable[Candidate]) -> dict[str, int] | None:
    sums: dict[str, int] = {}
    for cand in candidates:
        for kind, amount in cand.cost:
            if not kind or type(amount) is not int or amount < 0:
                return None
            sums[kind] = sums.get(kind, 0) + amount
    return sums


def _rank_key(cand: Candidate) -> tuple:
    is_paid = 1 if cand.cost else 0
    order = _TASK_ORDER.get(cand.capabilities, 999)
    return (is_paid, -cand.points, order, cand.key)


def _task_label(cand: Candidate) -> str:
    return SUPPORTED_TOPUP_TASKS.get(cand.capabilities, cand.key)


def _lookup_task_config(capability: str, task_configs: dict | None) -> dict | None:
    if not isinstance(task_configs, dict):
        return None
    label = SUPPORTED_TOPUP_TASKS.get(capability, '')
    for key in (capability, label):
        if key and isinstance(task_configs.get(key), dict):
            return task_configs[key]
    return None


def classify_task_cost(
    capability: str,
    cand_cost: tuple[tuple[str, int], ...] = (),
    task_configs: dict | None = None,
) -> tuple[str, str]:
    """区分已确认免费（confirmed_free）、明确付费（paid）与费用未知（unknown_cost）。

    绝不把缺少成本字段的付费任务或本机已开启付费开关的条件任务放进免费池。
    """
    if capability not in SUPPORTED_TOPUP_TASKS:
        return 'unknown_cost', '未在已核对的支持补足任务清单内，费用未知，禁止当作免费执行'

    cfg = _lookup_task_config(capability, task_configs)
    label = SUPPORTED_TOPUP_TASKS[capability]

    if capability == 'extra_idle':
        if cfg is None:
            return 'unknown_cost', '速清空闲行程缺少本机设置，费用未知，不得当作免费执行'
        mode = cfg.get('消耗模式', '全部')
        if mode == '全部' or reward_budget.idle_limit(cfg) > 0:
            return 'paid', '速清空闲行程会消耗全部或部分空闲行程，关消费时禁止执行'
        return 'unknown_cost', '速清空闲行程费用未确认，不得当作免费任务'

    if capability in PAID_TOPUP_TASKS:
        if cand_cost:
            return 'paid', f'{label} 涉及资源消耗'
        return 'unknown_cost', f'{label} 属于资源消耗类任务且缺少费用字段，按费用未知拦截'

    if capability == 'extra_street':
        if cand_cost:
            return 'paid', '自动刷狼人候选带有资源消耗'
        if cfg is None:
            return 'unknown_cost', '未读取自动刷狼人本机设置，无法确认领取次数是否为 0（费用未知）'
        claims = cfg.get('领取次数', 0)
        if type(claims) is int and claims == 0:
            return 'confirmed_free', ''
        return 'paid', '自动刷狼人已开启付费领奖（领取次数 > 0），关消费时禁止执行'

    if capability == 'gift':
        if cand_cost:
            return 'paid', '每日送礼候选带有资源消耗'
        if cfg is None:
            return 'unknown_cost', '未读取每日送礼本机设置，无法确认是否关闭自动购买（费用未知）'
        buy = cfg.get('礼物不够就去买', True)
        if buy is False:
            return 'confirmed_free', ''
        return 'paid', '每日送礼已开启自动购买（礼物不够就去买），关消费时禁止执行'

    if capability in ALWAYS_FREE_TASKS:
        if cand_cost:
            return 'paid', f'{label} 候选带有资源消耗'
        return 'confirmed_free', ''

    return 'unknown_cost', f'{label} 费用未知'


def _to_step(cand: Candidate, cost_state: str = 'confirmed_free') -> TopupStep:
    return TopupStep(
        kind='claim' if cand.claimable else 'task',
        key=cand.key,
        expected_points=cand.points,
        free=cost_state == 'confirmed_free',
        cost=cand.cost,
        task_label=_task_label(cand),
        capability=cand.capabilities,
        cost_state=cost_state,
    )


def _pick_best_combo(
    candidates: list[Candidate],
    deficit: int,
    balances: dict[str, int],
) -> tuple[Candidate, ...] | None:
    """在合法候选中选择优先无消耗、步数最少且能覆盖缺口的组合。"""
    if not candidates or deficit <= 0:
        return None
    if len(candidates) > _MAX_COMBINATION_CANDIDATES:
        return None
    best = None
    best_score = None
    for size in range(1, len(candidates) + 1):
        for combo in combinations(candidates, size):
            total_pts = sum(c.points for c in combo)
            if total_pts < deficit:
                continue
            totals = _cost_totals(combo)
            if totals is None or any(n > balances.get(kind, -1) for kind, n in totals.items()):
                continue
            paid_count = sum(1 for c in combo if c.cost)
            total_cost = sum(totals.values())
            score = (paid_count, len(combo), total_cost, total_pts - deficit,
                     tuple(_TASK_ORDER.get(c.capabilities, 999) for c in combo))
            if best_score is None or score < best_score:
                best_score = score
                best = combo
    return best


def advise_topup(
    view: Snapshot,
    *,
    registered: Iterable[str],
    authorized: Iterable[str],
    enabled: Iterable[str],
    scheduled: Iterable[str] = (),
    attempted: Iterable[str] = (),
    allow_spend: bool = False,
    budget_checker: Callable[[Candidate], tuple[bool, str]] | None = None,
    task_configs: dict | None = None,
    pending: bool = False,
) -> TopupAdvice:
    """只读计算足迹缺口与下一步建议。先领已完成项和礼盒，再优先免费任务。"""
    deficit = max(0, TARGET_POINTS - view.points)
    ready_gifts = tuple(sorted(view.ready_gifts, reverse=True))

    if pending:
        return TopupAdvice(
            status='blocked_pending',
            current_points=view.points,
            deficit=deficit,
            next_step=None,
            ready_gifts=ready_gifts,
            remaining_deficit_after_suggestion=deficit,
            note='存在未核验记录，已停止补足与领奖。',
        )

    if not (view.day and view.known and view.foreground and view.returnable):
        return TopupAdvice(
            status='unconfirmed',
            current_points=view.points,
            deficit=deficit,
            next_step=None,
            ready_gifts=ready_gifts,
            remaining_deficit_after_suggestion=deficit,
            note='漫游画面未读清、失焦或无法安全返回，暂停补足。',
        )

    base = plan_daily(
        view,
        registered=registered,
        authorized=authorized,
        enabled=enabled,
        allow_spend=False,
        pending=False,
    )
    if base.reason == 'inconsistent_snapshot':
        return TopupAdvice(
            status='unconfirmed',
            current_points=view.points,
            deficit=deficit,
            next_step=None,
            ready_gifts=ready_gifts,
            remaining_deficit_after_suggestion=deficit,
            note='足迹快照数据不一致（存在重复候选或档位矛盾），暂停补足。',
        )

    # 1. 先领已完成的任务行
    if base.reason == 'claim_ready' and base.next_action is not None:
        cand = next(c for c in view.candidates if c.key == base.next_action)
        step = TopupStep('claim', cand.key, cand.points, free=True, task_label=cand.key)
        return TopupAdvice(
            status='claim_ready',
            current_points=view.points,
            deficit=deficit,
            next_step=step,
            suggested_order=(step,),
            ready_gifts=ready_gifts,
            remaining_deficit_after_suggestion=max(0, deficit - cand.points),
            note=f'先领取已完成任务 {cand.key}（+{cand.points} 足迹），领完后重读缺口。',
        )

    # 2. 再领已经亮起的足迹礼盒（即使足迹已满 100，礼盒未领时也只领礼盒）
    if base.reason == 'gift_ready' and base.next_action is not None:
        step = TopupStep('gift', base.next_action, 0, free=True, task_label=base.next_action)
        return TopupAdvice(
            status='gift_ready',
            current_points=view.points,
            deficit=deficit,
            next_step=step,
            suggested_order=(step,),
            ready_gifts=ready_gifts,
            remaining_deficit_after_suggestion=deficit,
            note=f'先领取已亮起足迹礼盒 {base.next_action}。',
        )

    # 3. 足迹已达 100 且无可领礼盒：立刻停止额外补做
    if deficit == 0 or view.checked_gifts == TIERS:
        return TopupAdvice(
            status='target_reached',
            current_points=view.points,
            deficit=0,
            next_step=None,
            ready_gifts=(),
            remaining_deficit_after_suggestion=0,
            note='足迹已达 100 且当前无可领礼盒，停止额外补做。',
        )

    # 4. 筛选可补做候选：仅限已注册、已授权、已启用、未排队、未尝试、非旅馆/非购买项
    reg_set, auth_set, en_set = set(registered), set(authorized), set(enabled)
    sched_set, tried_set = set(scheduled), set(attempted)
    balances = dict(view.balances)
    if len(balances) != len(view.balances):
        return TopupAdvice(
            status='unconfirmed',
            current_points=view.points,
            deficit=deficit,
            next_step=None,
            remaining_deficit_after_suggestion=deficit,
            note='资源余额字段重复，快照不一致。',
        )

    free_pool: list[Candidate] = []
    paid_pool: list[Candidate] = []
    skipped: list[tuple[str, str]] = []

    for cand in sorted((c for c in view.candidates if not c.claimable and c.points > 0), key=_rank_key):
        if cand.capabilities in EXCLUDED_TASKS or cand.key in EXCLUDED_TASKS:
            skipped.append((cand.key, '旅馆独立维护，不参与足迹补做'))
            continue
        if cand.key in tried_set or cand.capabilities in tried_set:
            skipped.append((cand.key, '本轮已尝试，不重复执行'))
            continue
        if cand.key in sched_set or cand.capabilities in sched_set or _task_label(cand) in sched_set:
            skipped.append((cand.key, '已在用户原计划队列中，不重复派发'))
            continue
        if cand.capabilities not in reg_set:
            skipped.append((cand.key, '未注册该任务实现'))
            continue
        if cand.capabilities not in en_set:
            skipped.append((cand.key, '用户未启用该任务'))
            continue
        if cand.capabilities not in auth_set:
            skipped.append((cand.key, '未获得该任务执行授权'))
            continue

        cost_state, cost_reason = classify_task_cost(cand.capabilities, cand.cost, task_configs)
        if cost_state == 'confirmed_free':
            free_pool.append(cand)
            continue
        if cost_state == 'unknown_cost':
            skipped.append((cand.key, cost_reason))
            continue

        # 涉及资源消耗（paid）：必须同时满足显式开关、明确费用与 #374 预算接口审批
        if not allow_spend:
            skipped.append((cand.key, f'消费补足默认关闭：{cost_reason}'))
            continue
        if not cand.cost:
            skipped.append((cand.key, f'费用未知（缺少具体消耗数值，无法核对预算）：{cost_reason}'))
            continue
        if budget_checker is None:
            skipped.append((cand.key, '尚未接入 #374 共享预算接口，暂不执行消费补足'))
            continue
        allowed, reason = budget_checker(cand)
        if not allowed:
            skipped.append((cand.key, reason or '共享预算不足或被锁定'))
            continue
        totals = _cost_totals((cand,))
        if totals is None or any(n > balances.get(kind, -1) for kind, n in totals.items()):
            skipped.append((cand.key, '最新余额不足'))
            continue
        paid_pool.append(cand)

    # 优先纯免费组合补满
    free_combo = _pick_best_combo(free_pool, deficit, balances)
    if free_combo is not None:
        steps = tuple(_to_step(c, 'confirmed_free') for c in free_combo)
        return TopupAdvice(
            status='recommend_free',
            current_points=view.points,
            deficit=deficit,
            next_step=steps[0],
            suggested_order=steps,
            ready_gifts=ready_gifts,
            remaining_deficit_after_suggestion=0,
            skipped_reasons=tuple(skipped),
            note=f'可仅用免费任务补足 {deficit} 点：{" → ".join(s.task_label for s in steps)}（只读估算，每步重读核验）。',
        )

    # 若显式允许且预算接口核准，再尝试免费+消费组合（仍优先最少消费）
    if paid_pool:
        mixed_combo = _pick_best_combo([*free_pool, *paid_pool], deficit, balances)
        if mixed_combo is not None:
            paid_keys = {c.key for c in paid_pool}
            steps = tuple(_to_step(c, 'paid' if c.key in paid_keys else 'confirmed_free') for c in mixed_combo)
            return TopupAdvice(
                status='recommend_paid',
                current_points=view.points,
                deficit=deficit,
                next_step=steps[0],
                suggested_order=steps,
                ready_gifts=ready_gifts,
                remaining_deficit_after_suggestion=0,
                skipped_reasons=tuple(skipped),
                note=f'需结合已授权预算任务补足 {deficit} 点：{" → ".join(s.task_label for s in steps)}。',
            )

    # 虽无法凑满 100，但若有可用免费项，列出只读建议与剩余缺口
    if free_pool:
        steps = tuple(_to_step(c, 'confirmed_free') for c in free_pool)
        gain = sum(c.points for c in free_pool)
        remain = max(0, deficit - gain)
        return TopupAdvice(
            status='partial_free',
            current_points=view.points,
            deficit=deficit,
            next_step=steps[0],
            suggested_order=steps,
            ready_gifts=ready_gifts,
            remaining_deficit_after_suggestion=remain,
            skipped_reasons=tuple(skipped),
            note=f'仅靠免费任务预计最多补 {gain} 点，仍差 {remain} 点。',
        )

    return TopupAdvice(
        status='insufficient',
        current_points=view.points,
        deficit=deficit,
        next_step=None,
        ready_gifts=ready_gifts,
        remaining_deficit_after_suggestion=deficit,
        skipped_reasons=tuple(skipped),
        note=f'没有可安全执行的补足候选，当前仍缺 {deficit} 点。',
    )


def make_extras_runner(
    daily,
    *,
    allow_spend: bool = False,
    budget_checker: Callable[[Candidate], tuple[bool, str]] | None = None,
):
    """复用 #366 extras.run_one 执行已适配的追加任务，并在派发前再次核查任务类型与本机实际配置。"""
    def _run(step: TopupStep) -> tuple[bool, bool, str]:
        label = step.task_label
        if label in EXCLUDED_TASKS or step.capability in EXCLUDED_TASKS:
            return False, False, '旅馆独立维护，禁止通过足迹补满派发'
        if label not in extras.TASKS:
            return False, False, f'{label} 未接入追加任务接力'
        task = extras.task_of(daily, label)
        if task is None:
            return False, False, f'未找到已注册的 {label} 任务实例'
        cap = step.capability or _LABEL_TO_CAP.get(label, '')
        live_cfg = getattr(task, 'config', None)
        live_map = {cap: live_cfg} if isinstance(live_cfg, dict) and cap else {}
        cost_state, reason = classify_task_cost(cap, step.cost, live_map)
        if cost_state == 'unknown_cost':
            return False, False, f'派发前拦截（费用未知）：{reason}'
        if cost_state == 'paid':
            if not allow_spend:
                return False, False, f'派发前拦截（已关闭消费）：{reason}'
            if not step.cost or budget_checker is None:
                return False, False, '派发前拦截：消费任务缺少费用或未接入 #374 共享预算核对'
            ok_budget, b_reason = budget_checker(Candidate(step.key, step.expected_points, cap, step.cost))
            if not ok_budget:
                return False, False, f'派发前拦截（预算未通过）：{b_reason}'
        mod_result, onward = extras.run_one(daily, label)
        if mod_result.status is ModuleStatus.UNCERTAIN or not onward:
            return False, True, mod_result.note or '任务结果待核验'
        ok = mod_result.status in (ModuleStatus.COMPLETED, ModuleStatus.PARTIAL)
        return ok, False, mod_result.note
    return _run


def run_topup_loop(
    read_snapshot: Callable[[], Snapshot],
    *,
    registered: Iterable[str],
    authorized: Iterable[str],
    enabled: Iterable[str],
    scheduled: Iterable[str] = (),
    allow_spend: bool = False,
    budget_checker: Callable[[Candidate], tuple[bool, str]] | None = None,
    task_configs: dict | None = None,
    run_claim: Callable[[TopupStep], tuple[bool, bool]] | None = None,
    run_task: Callable[[TopupStep], tuple[bool, bool, str]] | None = None,
    takeover_check: Callable[[], bool] | None = None,
    dry_run: bool = True,
    max_steps: int = 12,
    pending_check: Callable[[], bool] | None = None,
) -> TopupReport:
    """逐步执行与重读核验循环。默认 dry_run=True（仅只读建议，不发送任何操作）。

    回调约定：
    - run_claim(step) -> (dispatched, uncertain_pending)
    - run_task(step) -> (progressed_ok, uncertain_pending, note)
    """
    initial = read_snapshot()
    start_points = initial.points
    initial_advice = advise_topup(
        initial,
        registered=registered,
        authorized=authorized,
        enabled=enabled,
        scheduled=scheduled,
        allow_spend=allow_spend,
        budget_checker=budget_checker,
        task_configs=task_configs,
        pending=bool(pending_check and pending_check()),
    )
    suggested_names = tuple(s.key for s in initial_advice.suggested_order)

    if dry_run:
        return TopupReport(
            outcome='dry_run',
            start_points=start_points,
            end_points=initial.points,
            remaining_deficit=initial_advice.deficit,
            suggested_order=suggested_names,
            stop_reason=initial_advice.note,
            skipped_reasons=initial_advice.skipped_reasons,
        )

    current = initial
    attempted: set[str] = set()
    claimed_rows: list[str] = []
    claimed_tiers: list[int] = []
    executed_tasks: list[str] = []
    verified_steps = 0
    last_skipped = initial_advice.skipped_reasons

    for _ in range(max(1, max_steps)):
        if takeover_check and takeover_check():
            return TopupReport(
                outcome='stopped',
                start_points=start_points,
                end_points=current.points,
                remaining_deficit=max(0, TARGET_POINTS - current.points),
                claimed_rows=tuple(claimed_rows),
                claimed_tiers=tuple(claimed_tiers),
                suggested_order=suggested_names,
                executed_tasks=tuple(executed_tasks),
                verified_steps=verified_steps,
                stop_reason='检测到人工接管或停止请求，已退出补足。',
                skipped_reasons=last_skipped,
            )

        advice = advise_topup(
            current,
            registered=registered,
            authorized=authorized,
            enabled=enabled,
            scheduled=scheduled,
            attempted=attempted,
            allow_spend=allow_spend,
            budget_checker=budget_checker,
            task_configs=task_configs,
            pending=bool(pending_check and pending_check()),
        )
        last_skipped = advice.skipped_reasons

        if advice.status == 'target_reached':
            return TopupReport(
                outcome='completed',
                start_points=start_points,
                end_points=current.points,
                remaining_deficit=0,
                claimed_rows=tuple(claimed_rows),
                claimed_tiers=tuple(claimed_tiers),
                suggested_order=suggested_names,
                executed_tasks=tuple(executed_tasks),
                verified_steps=verified_steps,
                stop_reason=advice.note,
                skipped_reasons=last_skipped,
            )

        if advice.status in ('blocked_pending', 'unconfirmed', 'insufficient') or advice.next_step is None:
            outcome = (
                'uncertain' if advice.status == 'blocked_pending'
                else 'unconfirmed' if advice.status == 'unconfirmed'
                else 'partial' if verified_steps or executed_tasks else 'partial'
            )
            return TopupReport(
                outcome=outcome,
                start_points=start_points,
                end_points=current.points,
                remaining_deficit=advice.deficit,
                claimed_rows=tuple(claimed_rows),
                claimed_tiers=tuple(claimed_tiers),
                suggested_order=suggested_names,
                executed_tasks=tuple(executed_tasks),
                verified_steps=verified_steps,
                stop_reason=advice.note,
                skipped_reasons=last_skipped,
            )

        step = advice.next_step
        if step.kind in ('claim', 'gift'):
            if run_claim is None:
                return TopupReport(
                    outcome='partial',
                    start_points=start_points,
                    end_points=current.points,
                    remaining_deficit=advice.deficit,
                    claimed_rows=tuple(claimed_rows),
                    claimed_tiers=tuple(claimed_tiers),
                    suggested_order=suggested_names,
                    executed_tasks=tuple(executed_tasks),
                    verified_steps=verified_steps,
                    stop_reason='未提供领奖执行器，停止操作。',
                    skipped_reasons=last_skipped,
                )
            dispatched, pending_now = run_claim(step)
            if pending_now:
                return TopupReport(
                    outcome='uncertain',
                    start_points=start_points,
                    end_points=current.points,
                    remaining_deficit=advice.deficit,
                    claimed_rows=tuple(claimed_rows),
                    claimed_tiers=tuple(claimed_tiers),
                    suggested_order=suggested_names,
                    executed_tasks=tuple(executed_tasks),
                    verified_steps=verified_steps,
                    stop_reason=f'领取 {step.key} 结果待核验，已停止不重试。',
                    skipped_reasons=last_skipped,
                )
            if not dispatched:
                return TopupReport(
                    outcome='unconfirmed',
                    start_points=start_points,
                    end_points=current.points,
                    remaining_deficit=advice.deficit,
                    claimed_rows=tuple(claimed_rows),
                    claimed_tiers=tuple(claimed_tiers),
                    suggested_order=suggested_names,
                    executed_tasks=tuple(executed_tasks),
                    verified_steps=verified_steps,
                    stop_reason=f'未能派发领取 {step.key}，已停止。',
                    skipped_reasons=last_skipped,
                )
            after = read_snapshot()
            if not verify_claim(current, after, step.key):
                return TopupReport(
                    outcome='uncertain',
                    start_points=start_points,
                    end_points=after.points if after.known else current.points,
                    remaining_deficit=max(0, TARGET_POINTS - (after.points if after.known else current.points)),
                    claimed_rows=tuple(claimed_rows),
                    claimed_tiers=tuple(claimed_tiers),
                    suggested_order=suggested_names,
                    executed_tasks=tuple(executed_tasks),
                    verified_steps=verified_steps,
                    stop_reason=f'领取 {step.key} 后新画面未核验到账，已停止不重试。',
                    skipped_reasons=last_skipped,
                )
            verified_steps += 1
            if step.kind == 'gift':
                claimed_tiers.append(int(step.key.split(':')[1]))
            else:
                claimed_rows.append(step.key)
            current = after
            continue

        # step.kind == 'task'：每次只跑一个候选任务并重读新快照
        if step.key in attempted:
            return TopupReport(
                outcome='partial',
                start_points=start_points,
                end_points=current.points,
                remaining_deficit=advice.deficit,
                claimed_rows=tuple(claimed_rows),
                claimed_tiers=tuple(claimed_tiers),
                suggested_order=suggested_names,
                executed_tasks=tuple(executed_tasks),
                verified_steps=verified_steps,
                stop_reason=f'检测到重复候选 {step.key}，已停止循环。',
                skipped_reasons=last_skipped,
            )
        if run_task is None:
            return TopupReport(
                outcome='partial',
                start_points=start_points,
                end_points=current.points,
                remaining_deficit=advice.deficit,
                claimed_rows=tuple(claimed_rows),
                claimed_tiers=tuple(claimed_tiers),
                suggested_order=suggested_names,
                executed_tasks=tuple(executed_tasks),
                verified_steps=verified_steps,
                stop_reason='未提供任务接力执行器，仅输出只读建议。',
                skipped_reasons=last_skipped,
            )
        # 派发前再次核查费用状态与本机配置，杜绝免费入口误触发消费
        cap = step.capability or _LABEL_TO_CAP.get(step.task_label, '')
        cost_state, cost_reason = classify_task_cost(cap, step.cost, task_configs)
        if cost_state == 'unknown_cost' or (cost_state == 'paid' and not allow_spend):
            attempted.add(step.key)
            last_skipped = (*last_skipped, (step.key, cost_reason))
            continue
        attempted.add(step.key)
        ok, pending_now, task_note = run_task(step)
        executed_tasks.append(step.task_label)
        if pending_now:
            return TopupReport(
                outcome='uncertain',
                start_points=start_points,
                end_points=current.points,
                remaining_deficit=advice.deficit,
                claimed_rows=tuple(claimed_rows),
                claimed_tiers=tuple(claimed_tiers),
                suggested_order=suggested_names,
                executed_tasks=tuple(executed_tasks),
                verified_steps=verified_steps,
                stop_reason=f'任务 {step.task_label} 存在待核验记录（{task_note}），已停止补足。',
                skipped_reasons=last_skipped,
            )
        after = read_snapshot()
        if not (after.known and after.foreground and after.returnable):
            return TopupReport(
                outcome='unconfirmed',
                start_points=start_points,
                end_points=current.points,
                remaining_deficit=advice.deficit,
                claimed_rows=tuple(claimed_rows),
                claimed_tiers=tuple(claimed_tiers),
                suggested_order=suggested_names,
                executed_tasks=tuple(executed_tasks),
                verified_steps=verified_steps,
                stop_reason=f'执行 {step.task_label} 后重读漫游画面失败，已停止。',
                skipped_reasons=last_skipped,
            )
        new_claimable = {c.key for c in after.candidates if c.claimable} - {c.key for c in current.candidates if c.claimable}
        progressed = (after.points > current.points or bool(new_claimable)
                      or bool(after.ready_gifts - current.ready_gifts))
        current = after
        if not ok or not progressed:
            # 进度未变时不循环点击同一任务；如仍有其他未尝试免费项可继续评估，否则在下一轮明确退出
            continue

    return TopupReport(
        outcome='partial',
        start_points=start_points,
        end_points=current.points,
        remaining_deficit=max(0, TARGET_POINTS - current.points),
        claimed_rows=tuple(claimed_rows),
        claimed_tiers=tuple(claimed_tiers),
        suggested_order=suggested_names,
        executed_tasks=tuple(executed_tasks),
        verified_steps=verified_steps,
        stop_reason=f'已达到单轮步数上限（{max_steps} 步），停止补足。',
        skipped_reasons=last_skipped,
    )
