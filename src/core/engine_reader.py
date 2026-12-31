"""认证后的 JSON-Line v2 读取器。每个实例只允许一个在途请求。"""

from __future__ import annotations

import ctypes
import os
import shutil
import subprocess
import sys
import threading
from contextlib import ExitStack, contextmanager
from pathlib import Path
from typing import Callable

from .kernel_files import pin_payload
from .kernel_registry import KernelHandle
from .reader_protocol import (
    BUSY, CANCELLED, INVALID_REQUEST, INVALID_RESPONSE, PROTOCOL_VERSION, READER_EXIT, RUNTIME_MISSING,
    STALE_GENERATION, TIMEOUT, UNTRUSTED, ReaderProtocolError, encode_request, read_response, verify_files,
)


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


class _CommandError(ReaderProtocolError):
    """有完整响应的业务错误不破坏当前会话。"""


def _command(entry: Path, env: dict) -> list[str]:
    if entry.suffix.lower() == ".py":  # 仅显式启用脚本的开发注册表可签发此入口。
        return [sys.executable, "-B", "-I", str(entry), "--stdio"]
    if entry.suffix.lower() == ".dll":
        root = env.get("DOTNET_ROOT_X64") or env.get("DOTNET_ROOT")
        host = Path(root) / "dotnet.exe" if root else shutil.which("dotnet")
        if not host or not Path(host).is_file():
            raise ReaderProtocolError(RUNTIME_MISSING, "找不到读取器运行时。")
        return [str(Path(host).resolve()), str(entry), "--stdio"]
    return [str(entry), "--stdio"]


def _drain(stream):
    # 上游日志不作为协议错误消息透传，也不在内存中累积。
    with stream:
        while stream.read(65536):
            pass


def _export_formats(op: str, formats, intent=None):
    # export 是可交付格式的汇总，不是任一操作的授权列表。
    if op not in ("export_model", "export_motion", "export_image", "export_textures"):
        return ()
    available = formats.get(op.removeprefix("export_"), ())
    if intent == "export":
        return tuple(fmt for fmt in available if fmt in formats.get("export", ()))
    return available


def _artifact(result: dict, request: dict, formats) -> None:
    artifact = result.get("artifact")
    if not isinstance(artifact, dict) or not isinstance(artifact.get("format"), str) or not artifact["format"]:
        raise ReaderProtocolError(INVALID_RESPONSE, "读取器未声明产物格式。")
    allowed = _export_formats(request["op"], formats, request.get("intent"))
    if artifact["format"] not in allowed or request.get("format", artifact["format"]) != artifact["format"]:
        raise ReaderProtocolError(INVALID_RESPONSE, "读取器产物格式与请求不符。")
    files = artifact.get("files")
    verify_files(Path(request["out"]), files)
    names = {f["path"] for f in files}
    main = artifact.get("main")
    if main is None and request["op"] != "export_textures":
        raise ReaderProtocolError(INVALID_RESPONSE, "读取器未声明主文件。")
    for name in (main, artifact.get("manifest")):
        if name is not None and (not isinstance(name, str) or name not in names):
            raise ReaderProtocolError(INVALID_RESPONSE, "产物引用了清单外的文件。")


class EngineReader:
    """短命查询和常驻会话复用同一传输；扫描使用单独实例，互不阻塞。"""

    STARTUP_TIMEOUT = 30
    REQUEST_TIMEOUT = 180
    INDEX_TIMEOUT = 3600

    def __init__(self, handle: KernelHandle | Callable[[], KernelHandle], *, env=None, cwd=None):
        self._handle = handle
        self._env = env
        self._cwd = cwd
        self._proc = self._log_thread = None
        self._payload = ExitStack()
        self._session = self._generation = None
        self._formats = {}
        self.last_capabilities = None
        self._next_id = 0
        self._cond = threading.Condition()
        self._busy = self._shutdown = self._cancelled = False
        self._fg_waiting = 0

    def _check_open(self):
        if self._shutdown or self._cancelled:
            raise ReaderProtocolError(CANCELLED, "读取器已关闭。" if self._shutdown else "读取操作已取消。")

    @contextmanager
    def _slot(self, background=False):
        with self._cond:
            if not background:
                self._fg_waiting += 1
            try:
                while self._busy or (background and self._fg_waiting):
                    self._check_open()
                    self._cond.wait()
                self._check_open()
                self._busy = True
            finally:
                if not background:
                    self._fg_waiting -= 1
        try:
            yield
        except _CommandError:
            raise
        except BaseException:
            self._dispose()
            self._check_open()
            raise
        finally:
            with self._cond:
                if self._shutdown or self._cancelled:
                    self._dispose()
                self._busy = self._cancelled = False
                self._cond.notify_all()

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
        except OSError as exc:
            raise ReaderProtocolError(READER_EXIT, "读取器管道已断开。") from exc
        finally:
            timer.cancel()
            timer.join()
            self._check_open()
            if expired.is_set():
                raise ReaderProtocolError(TIMEOUT, f"读取器超过 {seconds} 秒未完成，已停止。请重试。", True)

    def _start(self, *, final=False):
        if self._proc:
            raise ReaderProtocolError(BUSY, "请先关闭当前读取会话。")
        handle = self._handle() if callable(self._handle) else self._handle
        env = self._env() if callable(self._env) else self._env
        command = _command(handle.entry_path, env if env is not None else os.environ)
        try:
            self._payload.enter_context(pin_payload(handle))
        except OSError as exc:
            raise ReaderProtocolError(UNTRUSTED, "无法锁定读取器文件，请检查安装目录。") from exc
        with self._cond:
            self._check_open()
            try:
                self._proc = subprocess.Popen(
                    command, cwd=self._cwd, env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                )
            except OSError as exc:
                raise ReaderProtocolError(RUNTIME_MISSING, "读取器启动失败。") from exc
            _BRIDGE_JOB.assign(self._proc)
            self._cond.notify_all()
        self._log_thread = threading.Thread(target=_drain, args=(self._proc.stderr,), daemon=True)
        self._log_thread.start()
        capabilities = self._exchange(
            {"op": "capabilities", "protocol_version": PROTOCOL_VERSION}, timeout=self.STARTUP_TIMEOUT, final=final,
        )
        handle.manifest.validate_capabilities(capabilities)
        self.last_capabilities = capabilities
        self._formats = handle.manifest.supported_formats
        return capabilities

    def _exchange(self, request, on_progress=None, *, timeout=None, final=False):
        proc = self._proc
        self._next_id += 1
        request = {k: str(v) if isinstance(v, Path) else v for k, v in request.items()}
        request["id"] = str(self._next_id)
        line = encode_request(request)
        with self._deadline(timeout or self.REQUEST_TIMEOUT):
            proc.stdin.write(line)
            proc.stdin.flush()
            if final:
                proc.stdin.close()
            result = read_response(proc.stdout, request, on_progress)
            if final:
                if proc.stdout.read(1):
                    raise ReaderProtocolError(INVALID_RESPONSE, "终态后存在额外数据。")
                if proc.wait():
                    raise ReaderProtocolError(READER_EXIT, f"读取器异常退出：{proc.returncode}。")
            if not result["ok"]:
                raise _CommandError(result["code"], result["message"], result["retryable"])
            return result

    def _short(self, request=None, on_progress=None, timeout=None):
        with self._slot():
            if self._session is not None:
                raise _CommandError(BUSY, "请先关闭当前读取会话。")
            try:
                caps = self._start(final=request is None)
                if request is None:
                    return caps
                result = self._exchange(request, on_progress, timeout=timeout, final=True)
                if request["op"] == "probe" and (
                    result.get("engine") != caps["engine"] or "profile" not in result
                    or result["profile"] not in [None, *caps["profiles"]]
                    or not result.get("confidence") or not isinstance(result.get("evidence"), list)
                ):
                    raise ReaderProtocolError(INVALID_RESPONSE, "探测结果与读取器声明不符。")
                return result
            finally:
                self._dispose()

    def capabilities(self) -> dict:
        return self._short()

    def selftest(self, **fields) -> dict:
        return self._short(dict(fields, op="selftest"), timeout=self.STARTUP_TIMEOUT)

    def probe(self, source, profile_hint=None) -> dict:
        return self._short(dict(op="probe", source=str(source), profile_hint=profile_hint))

    def index(self, source, *, profile, out, generation=1, on_progress=None, **options) -> dict:
        request = dict(options, op="index", source=str(source), profile=profile, out=str(out), generation=generation)
        result = self._short(request, on_progress, self.INDEX_TIMEOUT)
        candidate = result.get("candidate")
        if (result.get("status") not in ("ok", "partial", "failed") or not isinstance(candidate, str)
                or not isinstance(result.get("failed_sources"), list) or "diagnostics" not in result):
            raise ReaderProtocolError(INVALID_RESPONSE, "索引结果不完整。")
        path = Path(candidate)
        if not path.is_absolute():
            path = Path(out) / path
        path = path.absolute()
        if (not path.is_relative_to(Path(out).absolute()) or ".." in path.parts
                or not path.is_file() or path.resolve() != path):
            raise ReaderProtocolError(INVALID_RESPONSE, "候选索引缺失或越界。")
        result["candidate"] = str(path)
        return result

    def _spawn(self, source, catalog, profile, generation=1):
        try:
            self._start()
            result = self._exchange(dict(op="serve", source=str(source), profile=profile,
                                         catalog=str(catalog) if catalog else None, generation=generation),
                                    timeout=self.STARTUP_TIMEOUT)
            session = result.get("session")
            if not isinstance(session, str) or not session.strip():
                raise ReaderProtocolError(INVALID_RESPONSE, "读取器未返回会话标识。")
            self._session, self._generation = session, generation
            return result
        except BaseException:
            self._dispose()
            raise

    def serve(self, source, *, profile, catalog=None, generation=1) -> dict:
        with self._slot():
            if self._session is not None:
                raise _CommandError(BUSY, "已有活动读取会话。")
            return self._spawn(source, catalog, profile, generation)

    def _send_locked(self, payload, on_progress=None):
        if self._session is None:
            raise ReaderProtocolError(STALE_GENERATION, "没有活动读取会话。")
        generation = payload.get("generation", self._generation)
        if (payload.get("session", self._session) != self._session
                or type(generation) is not int or generation != self._generation):
            raise _CommandError(STALE_GENERATION, "请求的会话或代次不符。")
        request = dict(payload, session=self._session, generation=self._generation)
        op = request.get("op")
        if not isinstance(op, str):
            raise _CommandError(INVALID_REQUEST, "缺少读取器操作。")
        if op == "reload" and (type(request.get("next_generation")) is not int
                               or request["next_generation"] <= self._generation):
            raise _CommandError(STALE_GENERATION, "新代次必须递增。")
        if op.startswith("export_"):
            if not request.get("out"):
                raise _CommandError(INVALID_REQUEST, "导出需要工作目录。")
            allowed = _export_formats(op, self._formats, request.get("intent"))
            if not allowed or ("format" in request and request["format"] not in allowed):
                raise _CommandError(INVALID_REQUEST, "读取器未声明该操作或格式。")
        result = self._exchange(request, on_progress, timeout=2 if op == "quit" else None, final=op == "quit")
        if op.startswith("export_"):
            _artifact(result, request, self._formats)
        if op == "reload":
            self._generation = result["generation"]
        if op == "quit":
            self._dispose()
        return result

    def request(self, op, *, on_progress=None, background=False, **fields) -> dict:
        with self._slot(background):
            return self._send_locked(dict(fields, op=op), on_progress)

    def reload(self, catalog, next_generation=None) -> dict:
        with self._slot():
            return self._reload_locked(catalog, next_generation)

    def _reload_locked(self, catalog, next_generation=None):
        if next_generation is None:
            next_generation = (self._generation or 0) + 1
        return self._send_locked(dict(op="reload", catalog=str(catalog) if catalog else None,
                                      next_generation=next_generation))

    def quit(self) -> dict:
        with self._slot():
            return self._send_locked({"op": "quit"})

    def _dispose(self):
        try:
            self._stop_process()
        finally:
            self._payload.close()

    def _stop_process(self):
        proc, self._proc = self._proc, None
        self._session = self._generation = None
        if not proc:
            return
        if proc.poll() is None:
            proc.kill()
        proc.wait()
        for stream in (proc.stdin, proc.stdout):
            try:
                stream.close()
            except OSError:
                pass
        if self._log_thread:
            self._log_thread.join(timeout=1)
            self._log_thread = None

    def _close_locked(self):
        try:
            if self._session is not None and self._proc.poll() is None:
                self._send_locked({"op": "quit"})
        except ReaderProtocolError:
            pass
        finally:
            self._dispose()

    def reset(self):
        with self._slot():
            self._close_locked()

    def cancel(self):
        with self._cond:
            if not self._busy:
                self._dispose()
                return
            self._cancelled = True
            proc = self._proc
            if proc is not None:
                proc.kill()
            self._cond.notify_all()

    def shutdown(self):
        with self._cond:
            if self._shutdown:
                return
            self._shutdown = True
            self._cond.notify_all()
            if self._busy:
                self.cancel()
                self._cond.wait_for(lambda: not self._busy, timeout=3)
            else:
                self._close_locked()
