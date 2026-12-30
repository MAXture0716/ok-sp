"""仅在等待玩家传送时检查游戏客户区左键按下位置，不保存鼠标轨迹。"""
from threading import Event, Thread
from time import monotonic


class TravelClick:
    def __init__(self, hwnd):
        self.hwnd = hwnd
        self.end = Event()
        self.last = self.button = None

    def __enter__(self):
        self.thread = Thread(target=self.watch, daemon=True)
        self.thread.start()
        return self

    def __exit__(self, *_):
        self.end.set()
        self.thread.join(.25)

    def watch(self):
        import win32gui as gui
        import win32api as api
        down = True
        while not self.end.wait(.012):
            pressed = bool(api.GetAsyncKeyState(1) & 0x8000)
            if pressed and not down and gui.GetForegroundWindow()==self.hwnd:
                try:
                    point = api.GetCursorPos()
                    if gui.WindowFromPoint(point)==self.hwnd:
                        x,y = gui.ScreenToClient(self.hwnd,point)
                        _,_,w,h = gui.GetClientRect(self.hwnd)
                        if w and h:
                            self.last = (monotonic(),x*1920/w,y*1080/h)
                except gui.error:
                    return
            down = pressed

    def observe(self, point, now):
        if point is not None:
            self.button = (now,*point)
        if not self.last or not self.button:
            return False
        t,x,y = self.last
        stamp,u,v = self.button
        if -0.12 <= t-stamp <= .23 and now-t <= .35 and abs(x-u)<=120 and abs(y-v)<=36:
            self.last = self.button = None
            return True
        return False
