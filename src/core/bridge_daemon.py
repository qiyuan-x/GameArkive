"""单进程 Bridge：顺序请求、日志排空和进程生命周期。"""

from __future__ import annotations

import atexit
import ctypes
import json
import subprocess
import sys
import threading
from collections import deque
from contextlib import contextmanager
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .bridge_client import BridgeClient


class _WinJobObject:
    """通过 Windows Job Object 在主进程退出时回收关联的 Bridge 子进程。"""

    def __init__(self) -> None:
        self._handle = None
        if sys.platform != "win32":
            return
        try:
            import ctypes.wintypes as wt

            class _IO_COUNTERS(ctypes.Structure):
                _fields_ = [(name, ctypes.c_uint64) for name in (
                    "ReadOperationCount", "WriteOperationCount", "OtherOperationCount",
                    "ReadTransferCount", "WriteTransferCount", "OtherTransferCount",
                )]

            class _BASIC_LIMIT(ctypes.Structure):
                _fields_ = [
                    ("PerProcessUserTimeLimit", ctypes.c_int64),
                    ("PerJobUserTimeLimit", ctypes.c_int64),
                    ("LimitFlags", wt.DWORD),
                    ("MinimumWorkingSetSize", ctypes.c_size_t),
                    ("MaximumWorkingSetSize", ctypes.c_size_t),
                    ("ActiveProcessLimit", wt.DWORD),
                    ("Affinity", ctypes.c_size_t),
                    ("PriorityClass", wt.DWORD),
                    ("SchedulingClass", wt.DWORD),
                ]

            class _EXTENDED_LIMIT(ctypes.Structure):
                _fields_ = [
                    ("BasicLimitInformation", _BASIC_LIMIT),
                    ("IoInfo", _IO_COUNTERS),
                    ("ProcessMemoryLimit", ctypes.c_size_t),
                    ("JobMemoryLimit", ctypes.c_size_t),
                    ("PeakProcessMemoryUsed", ctypes.c_size_t),
                    ("PeakJobMemoryUsed", ctypes.c_size_t),
                ]

            k32 = ctypes.windll.kernel32
            k32.CreateJobObjectW.restype = wt.HANDLE
            k32.CreateJobObjectW.argtypes = [ctypes.c_void_p, wt.LPCWSTR]
            k32.SetInformationJobObject.restype = wt.BOOL
            k32.SetInformationJobObject.argtypes = [wt.HANDLE, ctypes.c_int, ctypes.c_void_p, wt.DWORD]
            k32.AssignProcessToJobObject.argtypes = [wt.HANDLE, wt.HANDLE]
            k32.AssignProcessToJobObject.restype = wt.BOOL
            k32.CloseHandle.argtypes = [wt.HANDLE]

            job = k32.CreateJobObjectW(None, None)
            if not job:
                return
            info = _EXTENDED_LIMIT()
            info.BasicLimitInformation.LimitFlags = 0x2000  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
            if k32.SetInformationJobObject(job, 9, ctypes.byref(info), ctypes.sizeof(info)):
                self._handle = job
            else:
                k32.CloseHandle(job)
        except Exception:
            self._handle = None

    def assign(self, proc: subprocess.Popen) -> None:
        if not self._handle or sys.platform != "win32":
            return
        try:
            proc_handle = getattr(proc, "_handle", None)
            if proc_handle:
                ctypes.windll.kernel32.AssignProcessToJobObject(self._handle, int(proc_handle))
        except Exception:
            pass


_BRIDGE_JOB = _WinJobObject()


class _BridgeCommandError(RuntimeError):
    """Bridge 进程正常返回的业务错误（非管道中断，无需重启进程重试）。"""


class BridgeDaemon:
    """常驻单进程 Bridge 管理器：复用 AnimeStudio 原生 CABMap，前台请求优先抢占，后台任务自动让路。"""

    STARTUP_TIMEOUT = 30
    REQUEST_TIMEOUT = 180

    def __init__(self, client: BridgeClient):
        self._client = client
        self._cond = threading.Condition(threading.Lock())
        self._busy = False
        self._fg_waiting = 0
        self._proc = None
        self._game_root = None
        self._map_bin = None
        self._game_type = None
        self._errors = deque(maxlen=8)
        self._log_thread = None
        self._closing = False
        self._shutdown = False
        atexit.register(self.shutdown)

    @staticmethod
    def _drain_log(stream, errors):
        # 用有限长度的 readline，即使底层没有输出换行也不会填满管道。
        with stream:
            while chunk := stream.readline(4096):
                errors.append(chunk.strip()[-300:])

    @contextmanager
    def _deadline(self, seconds):
        proc = self._proc
        expired = threading.Event()

        def abort():
            expired.set()
            try:
                proc.kill()
            except OSError:
                pass

        timer = threading.Timer(seconds, abort)
        timer.daemon = True
        timer.start()
        try:
            yield
        finally:
            timer.cancel()
            timer.join()
            if expired.is_set():
                self._close_locked()
                raise _BridgeCommandError(f"读取器超过 {seconds} 秒未完成，已停止。请重试。")

    def _check_open(self):
        if self._shutdown or self._client._closed:
            raise RuntimeError("读取器已关闭。")

    def _start_process(self, game_root, map_bin, game_type, env):
        proc = subprocess.Popen(
            [str(self._client.exe), "serve", str(game_root), str(map_bin) if map_bin else "-", game_type or "Normal"],
            cwd=self._client.data / "temp",
            env=env,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        _BRIDGE_JOB.assign(proc)
        self._proc = proc
        return proc

    def _spawn(self, game_root: str, map_bin: str | None, game_type: str) -> None:
        env = self._client.reader_environment()
        with self._cond:
            self._check_open()
            proc = self._start_process(game_root, map_bin, game_type, env)
        self._errors = deque(maxlen=8)
        self._log_thread = threading.Thread(
            target=self._drain_log, args=(proc.stderr, self._errors), name="bridge-log", daemon=True,
        )
        self._log_thread.start()
        try:
            with self._deadline(self.STARTUP_TIMEOUT):
                ready = json.loads(proc.stdout.readline())
                if not ready.get("ready"):
                    raise ValueError(str(ready))
        except (OSError, ValueError, AttributeError) as exc:
            self._close_locked()
            raise RuntimeError(f"常驻读取器启动失败：{' | '.join(self._errors) or exc}") from exc
        self._game_root = str(game_root)
        self._map_bin = str(map_bin) if map_bin else None
        self._game_type = game_type or "Normal"

    def request(
        self,
        game_root: Path | str,
        map_bin: Path | str | None,
        game_type: str,
        payload: dict,
        on_progress=None,
        background: bool = False,
    ) -> dict:
        with self._cond:
            if not background:
                self._fg_waiting += 1
            try:
                while self._closing or self._busy or (background and self._fg_waiting > 0):
                    self._check_open()
                    self._cond.wait()
                self._check_open()
                self._busy = True
            finally:
                if not background:
                    self._fg_waiting -= 1
        try:
            map_str = str(map_bin) if (map_bin and Path(map_bin).is_file()) else None
            gt = game_type or "Normal"
            need_restart = (
                self._proc is None
                or self._proc.poll() is not None
                or self._game_root != str(game_root)
                or self._game_type != gt
            )
            if need_restart:
                self._close_locked()
                self._check_open()
                self._spawn(str(game_root), map_str, gt)
            elif self._map_bin != map_str:
                self._send_locked({"cmd": "reload_map", "map": map_str or "-"})
                self._map_bin = map_str

            body = {"game_type": gt, **payload}
            try:
                return self._send_locked(body, on_progress=on_progress)
            except _BridgeCommandError:
                raise
            except (OSError, RuntimeError, ValueError):
                self._close_locked()
                self._check_open()
                self._spawn(str(game_root), map_str, gt)
                return self._send_locked(body, on_progress=on_progress)
        finally:
            with self._cond:
                self._busy = False
                if self._shutdown:
                    self._close_locked()
                self._cond.notify_all()

    def _send_locked(self, payload: dict, on_progress=None) -> dict:
        if self._proc is None or self._proc.stdin is None or self._proc.stdout is None:
            raise RuntimeError("读取器未运行。")
        with self._deadline(self.REQUEST_TIMEOUT):
            return self._exchange(payload, on_progress)

    def _exchange(self, payload, on_progress):
        self._proc.stdin.write(json.dumps(payload, ensure_ascii=False) + "\n")
        self._proc.stdin.flush()
        while True:
            line = self._proc.stdout.readline()
            if not line:
                raise RuntimeError("读取器进程意外退出。" + " | ".join(self._errors.copy()))
            data = json.loads(line)
            if data.get("progress"):
                if on_progress:
                    on_progress(data.get("stage") or "", int(data.get("pct") or 0))
                continue
            if not data.get("ok"):
                raise _BridgeCommandError(data.get("error") or "读取器处理失败。")
            return data

    def _close_locked(self) -> None:
        proc = self._proc
        self._proc = None
        self._game_root = None
        self._map_bin = None
        self._game_type = None
        if proc is None:
            return
        try:
            if proc.poll() is None and proc.stdin:
                proc.stdin.write('{"cmd":"quit"}\n')
                proc.stdin.flush()
                proc.wait(timeout=2)
        except Exception:
            try:
                proc.terminate()
                proc.wait(timeout=1)
            except Exception:
                try:
                    proc.kill()
                    proc.wait(timeout=2)
                except Exception:
                    pass
        finally:
            if self._log_thread:
                self._log_thread.join(timeout=1)
                self._log_thread = None
            for stream in (proc.stdin, proc.stdout):
                if stream:
                    try:
                        stream.close()
                    except OSError:
                        pass

    def shutdown(self) -> None:
        with self._cond:
            self._shutdown = True
            self._cond.notify_all()
            proc = self._proc
            if self._busy and proc:
                try:
                    proc.kill()
                except OSError:
                    pass
            if self._cond.wait_for(lambda: not self._busy, timeout=3):
                self._close_locked()
        atexit.unregister(self.shutdown)

    def close(self) -> None:
        self.shutdown()

    def reset(self) -> None:
        with self._cond:
            self._closing = True
            try:
                self._cond.wait_for(lambda: not self._busy)
                self._close_locked()
            finally:
                self._closing = False
                self._cond.notify_all()
