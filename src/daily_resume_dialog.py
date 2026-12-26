"""一键日常与结果页的断点恢复预览（#376）。

边界与约定：
- 只复用 daily_resume.py 的断点读取、预览与离线决策逻辑，不重复实现预算或方案系统。
- 保留 #375 的日常方案按钮与运行中切换保护（复用 daily_preset_dialog.busy），保留 #143 待核验限制（不提供清锁或归档）。
- 打开助手、重启或查看结果页绝不自动开跑、不发送任何游戏输入。
- 缺少实时预算、账号、刷新周期或待核验记录来源依据时，明确显示原因并禁止执行消费操作。
"""
from collections.abc import Mapping
from dataclasses import dataclass
from html import escape
from pathlib import Path
from typing import Iterable

from src.daily_flow import daily_checkpoint_runtime as checkpoint_runtime, daily_resume as resume
from src.daily_flow.journal import (
    ActionJournal,
    DEFAULT_PENDING_PATH,
    LEGACY_ESTATE_PENDING_PATH,
    list_pending_records,
)

# 与保存端共用同一套配置摘要白名单键（含消费授权、共享预算与已选追加玩法）
_DIGEST_OPTION_KEYS = (
    *checkpoint_runtime.DIGEST_OPTION_KEYS,
    *checkpoint_runtime.SPENDING_DIGEST_OPTION_KEYS,
)
# 预览端保守消费模块集合：除 daily_resume.SPENDING_MODULES 外，亦对旅馆宝箱领奖与送礼购礼保持缺预算拦截
_PREVIEW_SPENDING_MODULES = frozenset(resume.SPENDING_MODULES) | frozenset(('extra_hotel', 'gift'))


def checkpoint_path_for(task=None, *, config_folder: Path | str | None = None) -> Path:
    """确定当前任务或配置目录对应的断点文件路径（默认 configs/daily-resume.json）。"""
    config = getattr(task, 'config', None) if task is not None else None
    cfg_file = getattr(config, 'config_file', None)
    return checkpoint_runtime.checkpoint_path_for(cfg_file, config_folder=config_folder)


def journal_for(checkpoint_path: Path) -> ActionJournal:
    """返回与断点文件同配置目录的实时待核验记录源（同步隔离旧地产待核路径）。"""
    folder = Path(checkpoint_path).parent
    return ActionJournal(
        folder / DEFAULT_PENDING_PATH.name,
        legacy_path=folder / LEGACY_ESTATE_PENDING_PATH.name,
    )


def current_order_and_digest(
    config: Mapping | None,
    *,
    task=None,
    extra_configs: Mapping[str, Mapping] | None = None,
    fallback_order: Iterable[str] = (),
    include_spending_keys: bool = True,
) -> tuple[tuple[str, ...], str]:
    """与断点保存端共用同一套顺序与消费设置摘要计算逻辑。"""
    return checkpoint_runtime.plan_order_and_digest(
        config,
        daily=task,
        extra_configs=extra_configs,
        fallback_order=fallback_order,
        include_spending_keys=include_spending_keys,
    )


@dataclass(frozen=True)
class ResumeOverviewModel:
    """供一键日常恢复预览弹窗和结果页共用的只读视图模型。"""
    has_checkpoint: bool
    can_resume: bool
    can_execute_spending: bool
    reason_code: str
    headline: str
    runnable_titles: tuple[str, ...] = ()
    done_titles: tuple[str, ...] = ()
    pending_titles: tuple[str, ...] = ()
    budget_blocked_titles: tuple[str, ...] = ()
    recheck_titles: tuple[str, ...] = ()
    missing_evidences: tuple[str, ...] = ()
    live_pending_files: tuple[str, ...] = ()
    stop_reason: str = ''
    saved_at: str = ''
    requires_explicit_confirm: bool = True
    auto_start: bool = False
    effective_budget: resume.BudgetSnapshot | None = None


def inspect_resume(
    store: resume.CheckpointStore,
    *,
    current_order: Iterable[str] | None = None,
    current_config_digest: str | None = None,
    current_config: Mapping | None = None,
    current_cycle_key: str = '',
    current_account_digest: str = '',
    current_budget=None,
    journal: ActionJournal | None = None,
    live_pending_records=None,
    free_override_modules: Iterable[str] = (),
    in_progress: bool = False,
) -> ResumeOverviewModel:
    """只读读取断点进度并计算恢复预览，不修改文件、不启动任务、不自动开跑。

    缺少预算、账号、周期或待核验依据时：明确列出缺失项，并严禁执行任何消费操作。
    """
    load_error = None
    checkpoint = None
    try:
        checkpoint = store.load()
    except resume.CheckpointError as exc:
        load_error = exc

    pending_verified = False
    resolved_records = None
    pending_read_error = ''
    if live_pending_records is not None:
        pending_verified = True
        resolved_records = tuple(live_pending_records)
    elif journal is not None:
        try:
            resolved_records = tuple(list_pending_records(journal))
            pending_verified = True
        except (OSError, ValueError) as exc:
            pending_read_error = f'待核验记录无法读取（{type(exc).__name__}）'
            pending_verified = False
    else:
        pending_read_error = '缺少实时待核验记录来源'

    if load_error is not None:
        return ResumeOverviewModel(
            has_checkpoint=True,
            can_resume=False,
            can_execute_spending=False,
            reason_code='corrupt',
            headline=f'断点进度文件无法读取（{load_error}），已停止沿用旧进度，不会自动开跑。',
            missing_evidences=(pending_read_error,) if pending_read_error else (),
        )

    if checkpoint is None:
        return ResumeOverviewModel(
            has_checkpoint=False,
            can_resume=False,
            can_execute_spending=False,
            reason_code='missing',
            headline='当前没有上轮中断进度。',
            missing_evidences=(pending_read_error,) if pending_read_error else (),
        )

    missing_evidences = []
    if not current_cycle_key:
        missing_evidences.append('缺少当前刷新周期依据（无法核对是否跨日/跨周）')
    if not current_account_digest:
        missing_evidences.append('缺少当前账号依据（无法核对是否切换账号）')
    if not pending_verified:
        missing_evidences.append(pending_read_error or '缺少实时待核验记录依据（不能按无锁处理）')

    budget_obj = checkpoint_runtime.snapshot_shared_budget(
        current_budget,
        config=current_config,
        journal=journal if pending_verified and live_pending_records is None else None,
        live_pending_records=resolved_records if pending_verified else None,
        checkpoint_budget=checkpoint.budget,
    )
    budget_missing_for_spend = (
        budget_obj.enabled and (not budget_obj.confirmed or budget_obj.locked)
    )
    if budget_obj.source == 'restart_reset_blocked':
        missing_evidences.append('检测到重启后共享预算已用额度低于断点记录，已阻止清零重算与继续消费')
    elif budget_obj.source == 'checkpoint_preserved':
        missing_evidences.append('已保留断点中的共享预算已用/锁定记录，禁止清零或按关闭放行消费')
    elif budget_obj.source in ('budget_config_changed', 'budget_config_mismatch', 'invalid_budget_config'):
        missing_evidences.append('共享预算配置与实时账本不一致或开关无效，禁止执行消费操作')
    elif budget_missing_for_spend:
        missing_evidences.append('缺少实时剩余预算依据（或共享预算未核实/已锁定），禁止执行消费操作')

    order_to_check = tuple(current_order) if current_order is not None else checkpoint.order
    digest_to_check = current_config_digest if current_config_digest is not None else checkpoint.config_digest

    preview = resume.preview_resume(
        checkpoint,
        current_cycle_key=current_cycle_key,
        current_account_digest=current_account_digest,
        current_config_digest=digest_to_check,
        current_order=order_to_check,
        live_pending_records=resolved_records if pending_verified else None,
        in_progress=in_progress,
    )

    done_titles = tuple(i.title for i in preview.done)
    pending_titles = tuple(i.title for i in preview.pending)
    runnable_titles: list[str] = []
    budget_blocked_titles: list[str] = []
    recheck_titles: list[str] = []

    free_set = frozenset(free_override_modules)
    can_execute_spending = False

    if preview.can_resume:
        plan = resume.decide_resume(
            checkpoint,
            mode='resume',
            current_cycle_key=current_cycle_key,
            current_account_digest=current_account_digest,
            current_config_digest=digest_to_check,
            current_order=order_to_check,
            live_pending_records=resolved_records,
            current_budget=budget_obj,
            free_override_modules=free_set,
            in_progress=in_progress,
        )
        runnable_spend_count = 0
        for step in plan.steps:
            is_spend_mod = step.module_id in _PREVIEW_SPENDING_MODULES and step.module_id not in free_set
            extra_energy_state = (
                budget_obj.state_for('energy')
                if step.module_id == 'extra_hotel' and is_spend_mod
                else None
            )
            if step.action == 'skip_budget_exhausted':
                budget_blocked_titles.append(f'{step.title}（本轮额度已用尽）')
            elif step.action in ('run', 'run_remaining') and extra_energy_state == ('unconfirmed', None):
                budget_blocked_titles.append(step.title)
            elif step.action in ('run', 'run_remaining') and extra_energy_state == ('verified', 0):
                budget_blocked_titles.append(f'{step.title}（本轮额度已用尽）')
            elif step.action in ('run', 'run_remaining') and budget_missing_for_spend and is_spend_mod:
                budget_blocked_titles.append(step.title)
            elif step.action == 'run':
                runnable_titles.append(step.title)
                if is_spend_mod:
                    runnable_spend_count += 1
            elif step.action == 'run_remaining':
                runnable_titles.append(f'{step.title}（仅续剩余 {step.remaining_units} 次/步）')
                if is_spend_mod:
                    runnable_spend_count += 1
            elif step.action == 'block_pending':
                if step.title not in pending_titles:
                    pending_titles = (*pending_titles, step.title)
            elif step.action == 'block_unconfirmed_budget':
                budget_blocked_titles.append(step.title)
            elif step.action == 'recheck_partial':
                recheck_titles.append(step.title)
        has_any_spend_pending = runnable_spend_count > 0 or bool(budget_blocked_titles)
        can_execute_spending = (
            not budget_missing_for_spend
            and not pending_titles
            and pending_verified
            and bool(current_cycle_key)
            and bool(current_account_digest)
            and (runnable_spend_count > 0 or not has_any_spend_pending)
        )
    elif preview.reason_code == 'global_pending':
        # 整轮禁止时不能再列出免费候选。没有具体归属的保护记录单独说明。
        pending_titles = pending_titles or ('全局待核验记录',)
    else:
        # 即使因缺少周期/账号/待核验依据或方案变化而不能直接沿用旧进度，仍只读展示可继续候选与拦截项（绝不自动开跑）
        for item in (*preview.not_started, *preview.partial, *preview.failed):
            is_spend = item.module_id in _PREVIEW_SPENDING_MODULES and item.module_id not in free_set
            if item.state == 'partial' and item.remaining_units is None:
                recheck_titles.append(item.title)
            elif is_spend:
                budget_blocked_titles.append(item.title)
            elif pending_verified:
                if item.state == 'partial' and item.remaining_units is not None:
                    runnable_titles.append(f'{item.title}（剩余 {item.remaining_units} 次/步）')
                else:
                    runnable_titles.append(item.title)
            else:
                recheck_titles.append(item.title)

    return ResumeOverviewModel(
        has_checkpoint=True,
        can_resume=preview.can_resume,
        can_execute_spending=can_execute_spending,
        reason_code=preview.reason_code,
        headline=preview.message,
        runnable_titles=tuple(dict.fromkeys(runnable_titles)),
        done_titles=tuple(dict.fromkeys(done_titles)),
        pending_titles=tuple(dict.fromkeys(pending_titles)),
        budget_blocked_titles=tuple(dict.fromkeys(budget_blocked_titles)),
        recheck_titles=tuple(dict.fromkeys(recheck_titles)),
        missing_evidences=tuple(dict.fromkeys(missing_evidences)),
        live_pending_files=preview.live_pending_files,
        stop_reason=checkpoint.stop_reason,
        saved_at=checkpoint.saved_at,
        requires_explicit_confirm=True,
        auto_start=False,
        effective_budget=budget_obj,
    )


def format_resume_html(model: ResumeOverviewModel) -> str:
    """将只读恢复预览模型格式化为安全脱敏 HTML，供结果页与恢复预览弹窗共用。"""
    if not model.has_checkpoint:
        return ''
    parts = [f'<p><b>断点恢复预览（只读 · 不自动开跑）</b><br>{escape(model.headline)}']
    if model.saved_at:
        stop_text = f' · 上轮状态：{escape(model.stop_reason)}' if model.stop_reason else ''
        parts.append(f'<br><small>记录时间：{escape(model.saved_at)}{stop_text}</small>')
    if model.runnable_titles:
        label = '可继续项目' if model.can_resume else '待确认后可参考项目（未核清依据前不自动沿用）'
        parts.append(f'<br><b>{label}</b>：' + escape('、'.join(model.runnable_titles)))
    elif model.can_resume:
        parts.append('<br><b>可继续项目</b>：无（其余项目已完成或被拦截）')
    if model.done_titles:
        parts.append('<br><b>已完成（跳过不重做）</b>：' + escape('、'.join(model.done_titles)))
    if model.pending_titles:
        parts.append('<br><b>待核验阻断（不可重发）</b>：' + escape('、'.join(model.pending_titles)))
    if model.budget_blocked_titles:
        parts.append('<br><b>消费项已拦截（缺预算/依据）</b>：' + escape('、'.join(model.budget_blocked_titles)))
    if model.recheck_titles:
        parts.append('<br><b>需先核清状态</b>：' + escape('、'.join(model.recheck_titles)))
    if model.missing_evidences:
        parts.append('<br><small>依据核对：' + escape('；'.join(model.missing_evidences)) + '</small>')
    parts.append('<br><small>重启或中断后不会自动开跑；本预览不会清锁、归档待核验记录或启动任何消费操作。</small></p>')
    return ''.join(parts)


def clear_checkpoint_only(store: resume.CheckpointStore, task=None) -> None:
    """明确确认后仅清除旧断点文件（准备开始新一轮），绝不触碰任何待核验记录文件。"""
    if task is not None:
        from src.daily_preset_dialog import busy
        if busy(task):
            raise ValueError('启动、运行、暂停或排队时不能修改或清除断点进度')
    store.clear()


def show_resume_preview(
    desk,
    *,
    store: resume.CheckpointStore | None = None,
    journal: ActionJournal | None = None,
    current_cycle_key: str = '',
    current_account_digest: str = '',
    current_budget=None,
):
    """新版一键日常的断点恢复预览对话框。

    复用 #375 的运行中保护，仅提供只读预览与明确确认（清除旧进度准备新一轮 / 确认预览），
    不自动开跑、不发送游戏输入、不清除待核验记录、缺少依据时禁止执行消费操作。
    """
    from PySide6.QtCore import Qt
    from PySide6.QtWidgets import QCheckBox, QTextBrowser
    from ok.ui.qt.kit import Dialog, Label
    from src.daily_preset_dialog import busy

    task = desk.task
    if busy(task):
        desk.hint('请先结束任务，再查看或处理断点进度')
        return None
    desk.close_sheet(True)

    cp_path = checkpoint_path_for(task) if store is None else store.path
    active_store = store or resume.CheckpointStore(cp_path)
    active_journal = journal or journal_for(cp_path)
    task_config = getattr(task, 'config', None)
    order, digest = current_order_and_digest(task_config, task=task)

    model = inspect_resume(
        active_store,
        current_order=order,
        current_config_digest=digest,
        current_config=task_config,
        current_cycle_key=current_cycle_key,
        current_account_digest=current_account_digest,
        current_budget=current_budget,
        journal=active_journal,
        in_progress=False,
    )

    class ResumeDialog(Dialog):
        def __init__(self):
            ok_text = '清除旧进度（准备新一轮）' if model.has_checkpoint else '确定'
            super().__init__(desk, '断点恢复预览', ok_text=ok_text, cancel_text='关闭', width=600)
            self.setObjectName('dailyResumePreview')
            self.model = model
            self.summary = QTextBrowser()
            self.summary.setAccessibleName('断点恢复预览')
            self.summary.setOpenLinks(False)
            self.summary.setFixedHeight(max(140, min(280, self.window().height() - 320)))
            if model.has_checkpoint:
                self.summary.setHtml(format_resume_html(model))
            else:
                self.summary.setPlainText(
                    '当前没有已保存的上轮中断进度。\n'
                    '发生中断或重启后，可在此查看已完成项、待核验限制和可继续项目；系统绝不会自动开跑。'
                )
            self.body.addWidget(self.summary)

            self.confirm_box = QCheckBox('我已核对以上进度、待核验限制及依据（此操作仅清除旧进度文件，不自动开跑、不解除待核验锁）')
            self.confirm_box.toggled.connect(self._sync_ok)
            self.confirm_box.setVisible(model.has_checkpoint)
            self.body.addWidget(self.confirm_box)

            self.status = Label(
                '说明：当前为只读预览与显式确认阶段，绝不会自动启动任务；待核验记录须在左侧「待核验记录」逐笔处理。',
                'secondary',
                word_wrap=True,
            )
            self.status.setTextFormat(Qt.PlainText)
            self.body.addWidget(self.status)
            self._sync_ok()

        def _sync_ok(self):
            if not self.model.has_checkpoint:
                self.ok_button.setEnabled(True)
            else:
                self.ok_button.setEnabled(self.confirm_box.isChecked())

        def validate(self):
            if not self.model.has_checkpoint:
                return True
            if not self.confirm_box.isChecked():
                return False
            try:
                clear_checkpoint_only(active_store, task=task)
                return True
            except (ValueError, resume.CheckpointError, OSError) as exc:
                self.status.setText(f'操作未完成：{exc}')
                self._fit()
                return False

    dialog = ResumeDialog()
    try:
        accepted = dialog.exec()
        if accepted and model.has_checkpoint:
            desk.hint('已清除上轮断点进度（待核验记录保持原样，未自动开跑）')
        return model
    finally:
        dialog.deleteLater()
