"""Windows 本机内核：共享读锁、隔离工作目录和当前用户的离线授权记录。"""

from __future__ import annotations

import ctypes
import os
import sys
from contextlib import ExitStack, contextmanager
from pathlib import Path

from .reader_protocol import BUSY, RUNTIME_MISSING, UNTRUSTED, ReaderProtocolError, _regular, _root


def reader_env(temp: Path, runtime: Path | None = None) -> dict[str, str]:
    """仅传递运行必需项。TEMP、工作目录和 Job Object 不是安全沙箱。"""
    system = os.environ["SystemRoot"]
    dotnet = runtime or Path(os.environ["ProgramFiles"]) / "dotnet"
    if runtime is None and not (dotnet / "dotnet.exe").is_file():
        raise ReaderProtocolError(RUNTIME_MISSING, "请安装 x64 .NET 运行时。")
    return {
        "SystemRoot": system, "WINDIR": system, "PATH": str(Path(system) / "System32"),
        "TEMP": str(temp), "TMP": str(temp), "DOTNET_CLI_HOME": str(temp),
        "DOTNET_BUNDLE_EXTRACT_BASE_DIR": str(temp), "DOTNET_EnableDiagnostics": "0",
        "DOTNET_ROOT": str(dotnet), "DOTNET_ROOT_X64": str(dotnet), "DOTNET_ROLL_FORWARD": "Major",
    }


def check_volume(path: Path, *, install=False):
    k32 = ctypes.windll.kernel32
    if len(path.drive) != 2 or k32.GetDriveTypeW(path.anchor) not in (2, 3):
        raise ReaderProtocolError(UNTRUSTED, "请选择本机磁盘上的内核。")
    if install:
        system = ctypes.create_unicode_buffer(32)
        if (not k32.GetVolumeInformationW(path.anchor, None, 0, None, None, None, system, len(system))
                or system.value != "NTFS"):
            raise ReaderProtocolError(UNTRUSTED, "仅支持在本机 NTFS 磁盘切换内核。")


def local_folder(path: Path) -> Path:
    """不能先 mkdir(parents=True) 再检查，否则可能已经穿过了目录联接。"""
    if not path.is_absolute() or len(path.drive) != 2 or ".." in path.parts:
        raise ReaderProtocolError(UNTRUSTED, "内核工作区必须位于本机目录。")
    for folder in [*reversed(path.parents), path]:
        if not os.path.lexists(folder):
            folder.mkdir(exist_ok=True)
        _regular(folder, directory=True)
    return path


@contextmanager
def pin(path: Path, *, directory=False, create=False, exclusive=False):
    """打开现有实体，不跟随末级重解析点；禁止改名，载荷文件还禁止写入。"""
    import _winapi

    # FILE_FLAG_OPEN_REPARSE_POINT | FILE_FLAG_BACKUP_SEMANTICS (目录)
    flags = 0x00200000 | (0x02000000 if directory else 0)
    share = 0 if exclusive else (3 if directory else 1)  # READ | WRITE 或 READ
    handle = _winapi.CreateFile(str(path), 0 if directory else 0x80000000, share,
                                0, 4 if create else 3, flags, 0)
    try:
        _regular(path, directory=directory)
        yield
    finally:
        _winapi.CloseHandle(handle)


@contextmanager
def pin_payload(handle):
    """从校验前到子进程退出一直持有包目录及清单成员的读句柄。"""
    with ExitStack() as locks:
        if sys.platform == "win32":
            root = _root(handle.root)
            folders = {root, *root.parents}
            files = [root / "kernel.json", *(root / row["path"] for row in handle.manifest.files)]
            for path in files:
                folders.update(path.parents)
            for folder in sorted(folders, key=lambda p: len(p.parts)):
                if folder != folder.parent:
                    locks.enter_context(pin(folder, directory=True))
            for path in files:
                locks.enter_context(pin(path))
        handle.verify()
        yield


class InstallationLock:
    """每个使用者长持共享句柄；登记和升级共用独占入口，升级不等待其他窗口。"""

    def __init__(self, root: Path):
        check_volume(root, install=True)
        self.root = local_folder(root)
        self._users = ExitStack()
        with self._transaction():
            self._register()

    def _register(self):
        self._users.enter_context(pin(self.root / ".users", create=True))

    @contextmanager
    def _transaction(self):
        with ExitStack() as stack:
            try:
                _root(self.root)
                stack.enter_context(pin(self.root / ".update", create=True, exclusive=True))
            except OSError as exc:
                raise ReaderProtocolError(BUSY, "其他窗口正在切换内核，请稍后重试。", True) from exc
            yield

    @contextmanager
    def exclusive(self):
        with self._transaction():
            self._users.close()
            try:
                with ExitStack() as stack:
                    try:
                        stack.enter_context(pin(self.root / ".users", create=True, exclusive=True))
                    except OSError as exc:
                        raise ReaderProtocolError(BUSY, "请先关闭同目录下的其他应用窗口。", True) from exc
                    yield
            finally:
                self._register()

    def close(self):
        self._users.close()


def protect(data: bytes, *, decode=False) -> bytes:
    """DPAPI 保护用户已确认的身份，不能用可编辑的 active.json 重新授权。"""
    class Blob(ctypes.Structure):
        _fields_ = [("length", ctypes.c_ulong), ("data", ctypes.c_void_p)]

    buffer = ctypes.create_string_buffer(data)
    src, dst = Blob(len(data), ctypes.addressof(buffer)), Blob()
    api = ctypes.windll.crypt32
    call = api.CryptUnprotectData if decode else api.CryptProtectData
    if not call(ctypes.byref(src), None, None, None, None, 1, ctypes.byref(dst)):
        raise ReaderProtocolError(UNTRUSTED, "无法验证本机授权，请重新核对摘要后导入。")
    try:
        return ctypes.string_at(dst.data, dst.length)
    finally:
        ctypes.windll.kernel32.LocalFree(ctypes.c_void_p(dst.data))
