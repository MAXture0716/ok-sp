"""正在跑的任务，和最近一次是怎么停下的。只留在内存里，说明用 ok-sp 自己写的那一句，不另作判断。"""
import time

LAUNCHER = 'LauncherTask'
NOT_IN = '没有进入游戏，任务没有开始。'
SAME = 3  # 打不开游戏时，OK 先给出原因，紧接着又发一条「已停止」。后面这条不盖掉原因


class Runs:
    def __init__(self):
        self._seen, self._ends, self._last, self._failed_at = None, {}, None, 0
        self._before, self._blocked = None, ()  # 开始启动时画面上已有的提醒，和这次启动被什么挡住

    @staticmethod
    def _tasks():
        from ok import og
        return list(getattr(og.executor, 'onetime_tasks', None) or ())

    def running(self):
        from ok import og
        task = getattr(og.executor, 'current_task', None)
        return task if task is not None and task.running and task in self._tasks() and type(task).__name__ != LAUNCHER else None

    def launching(self):
        """正在打开游戏或登录。不看 OK 的启动通知：等游戏窗口时取消，有的入口不发「结束」。"""
        from ok import og
        return any(og.app.start_controller.is_task_pending(task) or type(task).__name__ == LAUNCHER and task.enabled for task in self._tasks())

    def told(self, message, title=None, error=False, *_more):
        """OK 在任务出错或被停下时发的通知。登录没有成功时，OK 会把排着的任务都取消。"""
        if not error and message != 'Stopped':
            return
        task = next((one for one in self._tasks() if one.name == title), None)
        if task is None:
            return
        if type(task).__name__ == LAUNCHER:
            if error:
                self.failed(str(message))
            else:
                self._look()
                self._not_in()
        else:
            self._ends[task] = task.start_time, str(message or '任务出错，停了下来。') if error else None

    def failed(self, *reasons):
        """游戏没有打开，任务根本没跑起来。几句话之间的「｜」和「结论」里的一样，网页按它分行。"""
        from src.daily_flow.failure import redact
        self._failed_at = time.time()
        self._last = None, 0, self._failed_at, '｜'.join(redact(one, 200) for one in reasons)

    def _look(self):
        """游戏尺寸不对时，ok-sp 只在画面上方提醒，时间到了就收起来，不另外报错。启动的时候记下它的原话。"""
        from src import log_overlay
        lines = log_overlay.alerting()
        if self._before is None:
            self._before = lines
        if lines and lines is not self._before:
            self._blocked = tuple(text for _, text in lines) if lines[0][0] == log_overlay.BAD else ()

    def _not_in(self):
        """没有进入游戏就停下了。刚记下的原因不盖掉。"""
        from src.startup_resize import AGAIN
        if time.time() - self._failed_at > SAME:
            asked = any(AGAIN in text for text in self._blocked)  # 等到了时间。自己取消的，不能再说「改好会自动继续」
            self.failed(*(self._blocked if asked else (*self._blocked[:1], NOT_IN)))

    def _follow_launch(self):
        launching = self.launching()
        if launching or self._before is not None:
            self._look()
        if not launching:
            if self._blocked:
                self._not_in()
            self._before, self._blocked = None, ()

    def tick(self):
        """约半秒一次。打开「手机远程」以前跑完的不算。"""
        self._follow_launch()
        tasks = self._tasks()
        if self._seen is None:
            self._seen = {task: task.start_time for task in tasks if not task.running}
        for task in sorted(tasks, key=lambda one: one.start_time or 0):
            # 刚开始的那一瞬间，开始时间已经写了，running 还没有。这时它仍是启用的。
            if task.start_time and not task.running and not task.enabled and self._seen.get(task) != task.start_time:
                self._seen[task] = task.start_time
                if type(task).__name__ != LAUNCHER:
                    self._last = task, task.start_time, time.time(), None

    def last(self):
        """(任务或 None, 停下的时刻, 说明)；还没有时为 None。"""
        if self._last is None:
            return None
        task, started, at, reason = self._last
        if task is None:
            return None, at, reason
        when, error = self._ends.get(task, (0, ''))
        return task, at, ending(task, '' if when != started else error)


def ending(task, error=''):
    """电脑上「结论」那一行。没写出来就出错停下的，用错误本身。error 为 None 表示被停下。"""
    from src.daily_flow.failure import redact
    from src.daily_flow.report import HEADLINE
    info = dict(getattr(task, 'info', None) or {})
    said = str(info.get(HEADLINE) or info.get('结果') or '')
    if '｜' in said:
        return said
    if error:
        return redact(error, 200)
    return '停下了。' + said if error is None else said or '做完了。'
