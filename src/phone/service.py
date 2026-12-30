"""总开关、网络服务的开和关，以及现在是不是在等人。这里没有任何改动电脑或游戏的操作。"""
import errno
import logging
import socket
import threading
import time

from src.phone import addresses, picture
from src.phone.pairing import DEVICES, Pairing
from src.phone.runs import Runs
from src.phone.server import PhoneServer, problem, text_of
from src.phone.state import StateFeed, build, game_open

log = logging.getLogger('ok')
ON = '打开'
NAME, PORT = '手机远程', 5183
TICK, LOOK = .5, 5
RETRIES = 24  # 有地址没能打开时，每隔 LOOK 秒再试一次，最多这么多次，约 2 分钟
SLOW_LAUNCH = 25  # 打开游戏超过这么多秒，多半在等人登录或更新
LAUNCH_TITLE = '白银之城启动'


class PhoneService:
    def __init__(self, exit_event, config=None, find=addresses.find, allowed=addresses.allowed, port=PORT):
        from ok import Config
        self.exit_event, self.name = exit_event, socket.gethostname()
        self.config = config if config is not None else Config(NAME, {ON: False, DEVICES: []})
        self.pairing, self.runs = Pairing(self.config), Runs()
        self.launch, self.launched_at = None, None
        self.needs, self.locked = None, False
        self._find, self._allowed, self._port = find, allowed, port
        self.server, self.status, self._places, self._failed, self._tries = None, '', None, [], 0
        self._thread, self._starting, self._wake = None, threading.Lock(), threading.Event()
        self.feed = StateFeed(lambda: build(self))

    # ---- 总开关 ----
    @property
    def on(self):
        return self.config.get(ON) is True

    def set_on(self, on):
        self.config[ON] = bool(on)
        self.apply()

    def apply(self):
        """关着的时候，连线程都没有。"""
        self._wake.set()
        with self._starting:
            if self._goes_on() and self._thread is None:
                self._thread = threading.Thread(target=self._run, name='PhoneService', daemon=True)
                self._thread.start()

    def _goes_on(self):
        return self.on and not self.exit_event.is_set()

    def _run(self):
        while True:
            self._work()
            with self._starting:  # 收尾的时候又打开了，就接着做
                if not self._goes_on():
                    self._thread = None
                    return

    def _work(self):
        from ok.core.events import communicate
        self.runs = Runs()
        signals = ((communicate.starting_emulator, self._on_starting), (communicate.notification, self._on_notification))
        for signal, act in signals:
            signal.connect(act)
        looked = self._places = None
        try:
            while self._goes_on():
                self._wake.clear()
                try:
                    if looked is None or time.monotonic() - looked > LOOK:
                        looked = time.monotonic()
                        self._follow_addresses()
                    self._tick()
                except Exception as error:
                    log.error('手机远程跟踪运行时出错：%s', type(error).__name__)
                self._wake.wait(TICK)
        finally:
            for signal, act in signals:
                signal.disconnect(act)
            self._close()
            self.status = ''

    def _follow_addresses(self):
        """Tailscale 断开再连上、换了帐号，地址都会变。没能打开的地址，过一会儿再试，次数有限。"""
        places = self._find()
        if places != self._places:
            self._places, self._tries = places, 0
            self._open()
        elif self._failed and self._tries < RETRIES:
            self._tries += 1
            # 先单独试一下，打得开才重开服务，正连着的网页不会白白断开。
            again = [(kind, address, problem(address, self._port)) for kind, address, _ in self._failed]
            if any(error is None for *_, error in again):
                self._open()
            else:
                self._failed = again
        else:
            return
        self.status = self._how()

    def _open(self):
        self._close()
        try:
            self.server = PhoneServer(self, self.pairing, self._places, self._port, self._allowed)
            self._failed = self.server.failed
        except OSError as error:
            self._failed = [(kind, address, error) for kind, address in self._places]

    def _how(self):
        """真正打开了哪些地址。没打开的写明原因，和还会不会再试。"""
        said = [f'{kind} {address} 没能打开：{why(error, self._port)}。' for kind, address, error in self._failed]
        if said:
            said.append('正在重试。' if self._tries < RETRIES else f'试了 {RETRIES} 次，不再重试。关掉再打开上面的开关，可以重新试。')
        if not any(kind == addresses.TAILSCALE for kind, _ in self._places):
            said.append('Tailscale 没有连接，现在只有这台电脑能打开。')
        return '\n'.join(said)

    def _close(self):
        server, self.server = self.server, None
        if server is not None:
            server.close()

    # ---- 跟着运行 ----
    def _on_starting(self, done, error=None, *_more):
        if done and error:
            self.runs.failed(str(error))
        self.feed.wake()

    def _on_notification(self, message, title=None, error=False, *_more):
        if title == LAUNCH_TITLE and not error:
            self.launch = str(message)
        self.runs.told(message, title, error)

    def _tick(self):
        from ok import og
        from src.config import child_selected
        self.runs.tick()
        if not self.runs.launching():
            self.launch, self.launched_at = None, None
        elif self.launched_at is None:
            self.launched_at = time.monotonic()
        # 子会话有自己的桌面，外面锁屏不影响里面的游戏。
        self.locked = screen_locked() and not child_selected(og.device_manager)
        self.needs = self._need()

    def _need(self):
        """现在是不是停下来等人。任务自己在画面上提醒的，用它的原话。"""
        from src import log_overlay
        running, launching = self.runs.running() is not None, self.launched_at is not None
        if self.locked and (running or launching):
            return {'title': '电脑锁屏或者断开了远程桌面', 'text': '这时候点不了游戏。解锁或者重新连上，才能继续。'}
        lines = log_overlay.alerting()
        # 标红的是游戏尺寸不对，多半还没有任务在跑。标黄的是任务在等人，任务停了就不算。
        if any(grade == log_overlay.BAD or running and (grade == log_overlay.WARN or log_overlay.ASK in text) for grade, text in lines):
            return {'title': lines[0][1], 'text': '。'.join(text for _, text in lines[1:])}
        if launching and time.monotonic() - self.launched_at > SLOW_LAUNCH:
            if game_open():
                return {'title': '还没进入游戏', 'text': '可能要在电脑上登录，或者关掉挡住画面的窗口。'}
            return {'title': '游戏还没打开', 'text': self.launch or '可能要在电脑上登录、更新，或者关掉挡住启动器的窗口。'}
        return None

    # ---- server 要用的 ----
    def picture(self):
        """at 是截到这张画面的时刻，不是发出去的时刻。不知道时是 None。"""
        at, image = picture.current(self.runs.running() is not None or self.runs.launching())
        return {'at': None if at is None else text_of(at), 'image': image}


def why(error, port):
    code = getattr(error, 'winerror', None) or error.errno
    if code in (errno.EADDRINUSE, errno.EACCES, 10048, 10013):
        return f'端口 {port} 被别的程序占用了'
    return '这个地址还没准备好' if code in (errno.EADDRNOTAVAIL, 10049) else f'系统返回错误 {code}'


def screen_locked():
    """锁屏，或者远程桌面断开时，打不开正在接收输入的桌面。只读，不影响任何东西。"""
    import ctypes
    try:
        user32 = ctypes.windll.user32
        user32.OpenInputDesktop.restype = ctypes.c_void_p
        desktop = user32.OpenInputDesktop(0, False, 0x0100)
    except (AttributeError, OSError):
        return False
    if not desktop:
        return True
    user32.CloseDesktop(ctypes.c_void_p(desktop))
    return False
