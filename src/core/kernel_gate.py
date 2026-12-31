"""内核任务按线程持有租约。切换只等最外层操作，不阻断已开始的嵌套调用。"""

from contextlib import contextmanager
from functools import wraps
from threading import Condition, get_ident

from .reader_protocol import BUSY, ReaderProtocolError


class KernelGate:
    def __init__(self):
        self._cond = Condition()
        self._users = set()
        self._owner = None
        self._closed = False
        self._on_idle = None

    @contextmanager
    def lease(self):
        thread = get_ident()
        with self._cond:
            outer = thread not in self._users
            if self._closed or (outer and self._owner not in (None, thread)):
                raise ReaderProtocolError(BUSY, "提取内核正在切换或已关闭，请稍后重试。", True)
            if outer:
                self._users.add(thread)
        try:
            yield
        finally:
            if outer:
                callback = None
                with self._cond:
                    self._users.remove(thread)
                    if not self._users:
                        self._cond.notify_all()
                        callback, self._on_idle = self._on_idle, None
                if callback:
                    callback()

    @contextmanager
    def exclusive(self):
        # 先关入口，外部清队列、唤醒等待者后再 wait_idle。期间不持有条件锁。
        with self._cond:
            if self._closed or self._owner is not None or get_ident() in self._users:
                raise ReaderProtocolError(BUSY, "当前任务无法切换内核，请稍后重试。", True)
            self._owner = get_ident()
        try:
            yield
        finally:
            with self._cond:
                self._owner = None

    def wait_idle(self, timeout):
        with self._cond:
            if not self._cond.wait_for(lambda: not self._users, timeout):
                raise ReaderProtocolError(BUSY, "仍有读取任务未完成，已保留原内核，请稍后重试。", True)

    def close(self):
        with self._cond:
            self._closed = True

    def when_idle(self, callback):
        """关闭时最后一个导出任务可能尚未完成，跨进程锁留到它结束再释放。"""
        with self._cond:
            if self._users:
                self._on_idle = callback
                return
        callback()


def kernel_task(method):
    @wraps(method)
    def run(self, *args, **kwargs):
        with self.gate.lease():
            return method(self, *args, **kwargs)
    return run
