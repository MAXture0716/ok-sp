"""输入与动作核验入口。窗口租约仍可从本模块导入。"""
from contextlib import contextmanager
import logging
from traceback import walk_tb
from typing import Any, Callable, Protocol, Sequence

from src.daily_flow.reconnect import monotonic
from src.daily_flow.contracts import ActionPlan, ActionReceipt
from src.daily_flow.journal import ActionJournal
from src.daily_flow.window_lease import (LeaseBusy, WindowLease, WindowLeaseManager,
                                         acquire_window_lease, default_lease_manager)
from src.daily_flow import click_policy
from src.daily_flow.window_retry import INTERRUPTIONS, WindowTemporarilyBlocked

# 这几种输入只在按下前核对焦点和遮挡，见 LiveInput。按住期间或松开后还会核对的输入不能加进来。
_CHECKED_BEFORE_PRESS = {'send_reward_esc', 'send_reward_point', 'click_client'}


def _refused_before_press(error: BaseException) -> bool:
    """驱动因窗口失焦或被遮挡拒绝了这一下，而且能证明还没按。

    只看异常类型不够：驱动可以在按住时或松开后再核对窗口，抛的也是这一种。所以还要求它出自上面几种输入，
    不是在处理另一个错误时抛出的，本步骤也没有 F10 或用户接管。
    """
    if type(error) is not WindowTemporarilyBlocked or error.__context__ or INTERRUPTIONS.hard_stop is not None:
        return False
    return any(frame.f_code.co_name in _CHECKED_BEFORE_PRESS for frame, _ in walk_tb(error.__traceback__))


@contextmanager
def task_input(task):
    """为当前操作取得输入驱动，结束时释放驱动并取消窗口监听。窗口租约由调用方管理。"""
    native = task.executor.interaction.foreground_input()
    try:
        yield native
    finally:
        destroy = getattr(native, 'on_destroy', None)
        try:
            if callable(destroy):
                destroy()
        finally:
            monitors = native.hwnd_window.visible_monitors
            if native in monitors:
                monitors.remove(native)


def refused(message: str, error: type = RuntimeError) -> Exception:
    """截图方式切换后，旧输入被拒绝时抛出的异常。

    常驻任务（TriggerTask）改用 OK 的停止异常：框架只结束这一次运行。用普通异常的话，框架会关掉它的开关并保存。
    """
    from ok import og
    executor = getattr(og, 'executor', None)
    triggers = getattr(executor, 'trigger_tasks', None)
    if isinstance(triggers, list) and executor.current_task in triggers:
        from ok.task.exceptions import TaskDisabledException
        return TaskDisabledException()
    return error(message)


def check_task_runtime(task: Any) -> None:
    """复用任务自身或 OK executor 的停止/禁用检查，框架异常原样向上传播。"""
    check = getattr(task, 'check_runtime', None)
    if callable(check):
        check()
        return
    executor = getattr(task, 'executor', None)
    if executor is None:
        return
    exit_event = getattr(executor, 'exit_event', None)
    if exit_event is not None and exit_event.is_set():
        from ok.task.exceptions import FinishedException
        raise FinishedException()
    check_enabled = getattr(executor, 'check_enabled', None)
    if callable(check_enabled):
        check_enabled()


def input_enabled(task):
    config = getattr(task, 'config', {})
    return config.get('自动执行授权', getattr(task, 'manual_daily', False)) is True


class InputDriver(Protocol):
    pending: str | None

    def send(self, action: str, boxes: Sequence[Any]) -> None:
        ...


class ActionGateway:
    """所有模块动作的唯一提交点。

    observe_fresh 必须取得新画面并返回 (当前状态, 当前文字框)。
    target_ok 必须在同一帧确认目标唯一且属于计划中的页面。
    """

    def __init__(self, task: Any, journal: ActionJournal):
        self.task = task
        self.journal = journal
        self.deadline: float | None = None
        self.clock = monotonic
        self._closes: tuple[str | None, tuple[str, ...]] = None, ()  # 本次写下的记录和它声明的关闭动作

    def expired(self) -> bool:
        return self.deadline is not None and self.clock() >= self.deadline

    def _warn(self, text: str) -> None:
        # 日志失败不能覆盖原异常。
        try:
            log = getattr(self.task, 'log_warning', None)
            if callable(log):
                log(text, screenshot=False)
            else:
                logging.getLogger(__name__).warning(text)
        except Exception:
            pass

    def _withdraw_unsent(self, token: str) -> None:
        """撤销本次未发出的记录。失败时只写脱敏警告，不记 token、路径或记录正文。"""
        withdraw = getattr(self.journal, 'withdraw_unsent', None)
        if not callable(withdraw):
            return
        try:
            if withdraw(token):
                return
            reason = '校验不符'
        except OSError as error:
            reason = f'存储异常（{type(error).__name__}）'
        except Exception as error:
            reason = f'撤销异常（{type(error).__name__}）'
        self._warn(f'本次未发出的待核记录未撤销：{reason}，已保留，请人工核对。')

    def dispatch(self, plan: ActionPlan, lease: WindowLease, *, driver: InputDriver,
                 observe_fresh: Callable[[], tuple[Any, Sequence[Any]]],
                 target_ok: Callable[[Any, Sequence[Any]], bool],
                 driver_managed_pending: bool = False,
                 continuation_token: str | None = None) -> ActionReceipt:
        def check_pending():
            if continuation_token is None:
                self.journal.assert_clear()
            else:
                if (not continuation_token or plan.mutating or driver_managed_pending
                        or plan.expected_page != 'reward_overlay'
                        or plan.target_key not in (self._closes[1] if continuation_token == self._closes[0]
                                                   else ActionPlan.closes)):
                    raise RuntimeError('非法待核验续步')
                self.journal.check_overlay_close(continuation_token, plan.module_id)

        if not all(key in ActionPlan.closes or click_policy.fixed_area(key) for key in plan.closes):
            raise RuntimeError('关闭动作没有固定的点击范围，未发送。')
        lease.assert_valid()
        check_task_runtime(self.task)
        check_pending()
        if self.expired():
            raise RuntimeError('超过总超时，禁止新的输入。')
        if plan.timeout <= 0:
            raise RuntimeError('动作已超时，未发送。')
        action_deadline = self.clock() + plan.timeout
        if plan.mutating and getattr(driver, 'pending', None):
            raise RuntimeError('上一笔提交尚未核验，禁止新的输入。')
        view, boxes = observe_fresh()
        check_task_runtime(self.task)
        if getattr(view, 'page', None) != plan.expected_page or not target_ok(view, boxes):
            raise RuntimeError('动作前页面或目标变化，本次未发送。')
        lease.assert_valid()
        check_task_runtime(self.task)
        check_pending()
        if self.expired() or self.clock() >= action_deadline:
            raise RuntimeError('动作超时，未发送。')
        token = None
        if continuation_token is not None:
            self.journal.reserve_overlay_close(continuation_token, plan.module_id)
        elif plan.mutating and not driver_managed_pending:
            token = self.journal.begin(plan)
            self._closes = token, plan.closes
        try:
            lease.assert_valid()
            check_task_runtime(self.task)
            if self.expired() or self.clock() >= action_deadline:
                raise RuntimeError('动作超时，禁止新的输入。')
        except BaseException:
            # 尚未进入驱动：只撤销本次写入的记录，撤销不成就保留并警告；原异常照常抛出。
            if token:
                self._withdraw_unsent(token)
            raise
        try:
            driver.send(plan.target_key, boxes)
        except Exception as error:
            if token and _refused_before_press(error):
                self._withdraw_unsent(token)
            elif token or continuation_token:
                self.journal.mark_uncertain(token or continuation_token, f'发送异常：{type(error).__name__}')
            raise
        return ActionReceipt(
            action_id=plan.action_id,
            dispatched=True,
            verified=False,
            uncertain=False,
            message='等待新画面核验',
            token=token,
        )
