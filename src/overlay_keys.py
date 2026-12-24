"""日志小窗的快捷键：长按 F10 开启或结束，F8 关闭或重新打开小窗。

只在游戏或助手窗口位于前台时响应；小窗关着时 F10 只用来停止，不开启任务。没有任务在跑时，开启的是最近用过的那项：某个任务，或实时辅助。
任务由自己的 F10 检查停下；这里只负责把实时辅助一起停掉，避免任务刚停又被接手。"""
import threading
import time

F8, F10 = 0x77, 0x79
HOLD = .6          # 长按秒数
SETTLE = 1.5       # 任务刚结束这段时间内开始的按下不算开启，避免本想结束却又启动一轮
DEFAULT_TASK = 'DailyUnifiedTask'
ASSIST = '实时辅助'


class KeyLogic:
    """纯判断：输入按键状态，返回 'start' / 'stop' / 'toggle' / None。"""

    def __init__(self):
        self.since = None       # 本次 F10 按下的时刻；按下时不能开启则为 False
        self.stopped = False    # 这次按下已经发过停止
        self.f8 = False
        self.busy_until = 0.

    def step(self, now, f10, f8, running, active):
        action = None
        if running:
            self.busy_until = now + SETTLE
        if f10:
            if self.since is None:
                self.since = now if active and now >= self.busy_until else False
            if running:
                self.since = False
                if not self.stopped:
                    self.stopped, action = True, 'stop'
        else:
            # 松开后才开启：任务一启动就会检查 F10，按着启动会立刻被停掉。
            if self.since and active and not running and now-self.since >= HOLD:
                action = 'start'
            self.since, self.stopped = None, False
        if f8 and not self.f8 and active:
            action = action or 'toggle'
        self.f8 = f8
        return action


def running_task():
    from ok import og
    executor = getattr(og, 'executor', None)
    task = getattr(executor, 'current_task', None)
    return task if task is not None and task in executor.onetime_tasks and task.enabled else None


def assists():
    """已开启的实时辅助。常驻任务里还有隐藏的取帧任务，不算。"""
    from ok import og
    return [t for t in getattr(getattr(og, 'executor', None), 'trigger_tasks', None) or ()
            if t.enabled and getattr(t, 'live_assist', False)]


def assisting():
    """实时辅助正在等待或接手。"""
    from ok import og
    executor = getattr(og, 'executor', None)
    return executor is not None and not executor.paused and bool(assists())


class Hotkeys:
    def __init__(self, toggle, enabled):
        self.toggle = toggle
        self.enabled = enabled  # 小窗是否打开
        self.last = None        # 最近用过的任务；None 表示实时辅助（没打开任何一项时用一键日常）
        self.stopping = False
        self.asked = 0.         # 上次要求开启的时刻，供小窗立刻显示「正在开启」
        self.logic = KeyLogic()

    def next_task(self):
        """长按 F10 会开启的任务；None 表示开启实时辅助。"""
        from ok import og
        if self.last is not None or assists():
            return self.last
        tasks = getattr(getattr(og, 'executor', None), 'onetime_tasks', None) or ()
        return next((t for t in tasks if type(t).__name__ == DEFAULT_TASK), None)

    def next_name(self):
        task = self.next_task()
        return ASSIST if task is None else task.name

    def start(self):
        from ok import og
        controller = og.app.start_controller
        if controller.starting or getattr(og.executor, 'exclusive_owner', None) is not None:
            return
        self.asked = time.monotonic()
        controller.start(self.next_task())

    def opening(self):
        """按过开启、但任务或实时辅助还没真正跑起来。"""
        return bool(self.asked) and time.monotonic()-self.asked < 10 and running_task() is None and not assisting()

    def stop_assists(self):
        from ok import og
        if self.stopping and running_task() is None:
            self.stopping = False
            if assists():
                og.executor.pause()

    def poll(self, active):
        import win32api
        import win32con
        down = [bool(win32api.GetAsyncKeyState(k) & 0x8000) for k in (F10, F8)]
        if any(win32api.GetAsyncKeyState(k) & 0x8000 for k in
               (win32con.VK_CONTROL, win32con.VK_MENU, win32con.VK_SHIFT, win32con.VK_LWIN)):
            down = [False, False]
            self.logic.since = None
        task = running_task()
        waiting = assisting()
        if task is not None:
            self.last = task
        elif waiting and not self.stopping:
            self.last = None
        action = self.logic.step(time.monotonic(), *down, task is not None or waiting, active())
        if action == 'stop' and (task is not None or active()):  # 切到别的程序时按 F10 不影响实时辅助
            self.stopping = True
        self.stop_assists()
        if action == 'start':
            if self.enabled():
                self.start()
        elif action == 'toggle':
            self.toggle()

    def run(self, active):
        def loop():
            while True:
                try:
                    self.poll(active)
                except Exception:
                    time.sleep(1)  # 快捷键不能影响任务
                time.sleep(.04)
        threading.Thread(target=loop, name='OverlayKeys', daemon=True).start()
