"""进程内的单一窗口租约，供任务输入、切换与待核记录归档共用。"""
from contextlib import ExitStack
from threading import Lock, get_ident


class LeaseBusy(RuntimeError):
    pass


class WindowLeaseManager:
    """进程内非阻塞单飞租约；多个任务同时运行也只有一个能操作窗口。"""

    def __init__(self):
        self._lock = Lock()
        self._owner = None
        self._thread = None
        self._cleanup = ExitStack()

    def acquire(self) -> 'WindowLease':
        if not self._lock.acquire(blocking=False):
            raise LeaseBusy('已有任务正在操作游戏窗口，本次未执行。')
        owner = object()
        self._owner = owner
        self._thread = get_ident()
        return WindowLease(self, owner)

    @property
    def held(self) -> bool:
        """是否有任务正在操作游戏窗口。只读，供界面和切换保护判断。"""
        return self._lock.locked()

    def before_release(self, callback) -> bool:
        """只给当前线程持有的租约注册收尾操作，执行时窗口仍独占。"""
        if self._thread != get_ident():
            return False
        self._cleanup.callback(callback)
        return True

    def _release(self, owner) -> None:
        if self._owner is owner:
            self._thread = None
            try:
                self._cleanup.close()
            finally:
                self._owner = None
                self._lock.release()


class WindowLease:
    def __init__(self, manager: WindowLeaseManager, owner):
        self._manager = manager
        self._owner = owner
        self._active = True

    def assert_valid(self) -> None:
        if not self._active:
            raise RuntimeError('窗口操作租约已失效，禁止输入。')

    def release(self) -> None:
        if self._active:
            self._active = False
            self._manager._release(self._owner)

    def __enter__(self) -> 'WindowLease':
        self.assert_valid()
        return self

    def __exit__(self, exc_type, exc, traceback) -> None:
        self.release()


_DEFAULT_LEASE_MANAGER = WindowLeaseManager()


def default_lease_manager() -> WindowLeaseManager:
    return _DEFAULT_LEASE_MANAGER


def acquire_window_lease(manager: WindowLeaseManager | None = None) -> WindowLease:
    return (manager or default_lease_manager()).acquire()
