"""手机和网页看到的全部内容：一份完整的状态，变了才再发一次。"""
import json
import secrets
import threading
import time

from src.phone.runs import LAUNCHER
from src.phone.server import text_of

DAILY = 'DailyUnifiedTask'
QUIET = {'Log', 'Error', 'Warning', '结论', '结果', '任务结果', '执行报告', '结果统计'}


def _text(value):
    return '、'.join(map(str, value)) if isinstance(value, (list, tuple, set)) else str(value)


def _info(task):
    from src.daily_flow.report import RESULT_PREFIX
    return [[str(key), _text(value)[:300]] for key, value in dict(getattr(task, 'info', None) or {}).items()
            if key not in QUIET and not str(key).startswith(RESULT_PREFIX) and value not in (None, '')]


def _lines():
    """日志小窗里的短句，最近几条。"""
    from src import log_overlay
    with log_overlay._lock:
        return [{'at': time.strftime('%H:%M:%S', time.localtime(at)), 'tone': grade, 'text': text}
                for at, grade, text in list(log_overlay._lines)[-8:]]


def _steps(task):
    """一键日常做到第几项，和电脑任务页上的一样。"""
    from src.daily_flow import daily_order
    if type(task).__name__ != DAILY:
        return []
    return [{'name': key, 'state': state, 'text': text, 'seconds': int(seconds)}
            for key, (state, text, seconds) in daily_order.progress(task).items()]


def game_open():
    from ok import og
    method = og.device_manager.capture_method
    try:
        return method is not None and bool(method.connected())
    except Exception:  # 窗口正在关闭
        return False


def build(service):
    from ok import og
    executor, controller = og.executor, og.app.start_controller
    run, last, launching = service.runs.running(), service.runs.last(), service.runs.launching()
    waiting = [task for task in list(executor.onetime_tasks) if task is not run and type(task).__name__ != LAUNCHER
               and (task.enabled or controller.is_task_pending(task))]
    order = list(executor.onetime_task_queue)
    waiting.sort(key=lambda task: order.index(task) if task in order else -1)
    return {
        'pc': {'name': service.name, 'version': str(og.config.get('version')), 'locked': service.locked},
        'game': 'open' if game_open() else 'closed', 'launching': launching, 'launch': service.launch if launching else None,
        'run': None if run is None else {
            'name': str(run.name), 'paused': bool(run.paused or executor.paused), 'startedAt': text_of(run.start_time),
            'info': _info(run), 'lines': _lines(), 'steps': _steps(run)},
        'queue': [str(task.name) for task in waiting], 'needs': service.needs,
        'last': None if last is None else {
            'name': str(last[0].name) if last[0] is not None else '打开游戏', 'endedAt': text_of(last[1]),
            'text': last[2], 'steps': _steps(last[0])},
    }


class StateFeed:
    """给状态编号，让设备等下一次变化。"""

    def __init__(self, make, again=.4):
        self._make, self._again = make, again
        self._changed, self._building = threading.Condition(), threading.Lock()
        self._start, self._number, self._json, self._state, self._made_at = secrets.token_hex(4), 0, None, None, 0

    def wake(self):
        with self._changed:
            self._made_at = 0
            self._changed.notify_all()

    def current(self):
        with self._building:
            if self._state is None or time.monotonic() - self._made_at > self._again:
                state = self._make()
                text = json.dumps(state, ensure_ascii=False, sort_keys=True, default=str)
                if text != self._json:
                    self._json, self._state = text, state
                    self._number += 1
                self._made_at = time.monotonic()
            return f'{self._start}.{self._number}', self._state

    def wait(self, after, patience, over):
        """和 after 不同就马上返回 (编号, 状态)；到时间还没变化，或者 over() 说不用等了，状态是 None。"""
        end = time.monotonic() + patience
        while True:
            rev, state = self.current()
            if rev != after:
                return rev, state
            left = end - time.monotonic()
            if left <= 0 or over():
                return rev, None
            with self._changed:
                self._changed.wait(min(left, self._again))
