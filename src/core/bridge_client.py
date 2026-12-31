"""读取器生命周期和分库路径。扫描、预览和补图共享同一个客户端实例。"""

from __future__ import annotations

import os
import re
import shutil
import stat
import sys
import tempfile
import threading
from collections import deque
from copy import deepcopy
from pathlib import Path
from weakref import WeakValueDictionary

# 保留旧模块的工具函数、缓存版本和扫描常量导入路径。
from .catalog import reader_info
from .reader_binding import ReaderBinding
from .bridge_daemon import BridgeDaemon, _BRIDGE_JOB
from .contracts import IMAGE_EXT, read_json, scoped, stable_id, stamp, write_json
from .engine_reader import EngineReader
from .fs_utils import _linked, is_reparse
from .kernel_files import local_folder, reader_env
from .kernel_gate import KernelGate, kernel_task
from .kernel_registry import KernelHandle, KernelRegistry
from .reader_protocol import READER_UNAVAILABLE, ReaderProtocolError
from .unity_selftest import selftest_unity
from .preview_cache import PREVIEW_CACHE_SCHEMA, TEXTURE_LABELS, PreviewCache
from .scan_runner import MESH_SCHEMA, PHASE_RE, PROGRESS_RE, SCAN_SCHEMA, ScanRunner, _recent_rate
from .texture_queue import TextureQueue


def _dir_bytes(path: Path) -> int:
    total = 0
    try:
        if is_reparse(path):
            return 0
        with os.scandir(path) as entries:
            for entry in entries:
                try:
                    info = entry.stat(follow_symlinks=False)
                    if _linked(info):
                        continue
                    if stat.S_ISDIR(info.st_mode):
                        total += _dir_bytes(Path(entry.path))
                    elif stat.S_ISREG(info.st_mode):
                        total += info.st_size
                except OSError:
                    continue
    except OSError:
        pass
    return total


class BridgeClient(ScanRunner, PreviewCache, TextureQueue, ReaderBinding):
    """兼容现有游戏库、扫描与预览调用的读取器外观。"""

    def __init__(self, home: Path, reader_dir: Path | None = None):
        self.home = Path(home).resolve()
        self.data = self._storage_path("data")
        self.libraries_root = self._storage_path("data/libraries")
        self.thumbs = self._storage_path("data/thumbs_sample")
        resources = Path(sys._MEIPASS) if getattr(sys, "frozen", False) else self.home
        self.registry = KernelRegistry(resources, reader_dir=reader_dir, data_dir=self.data)
        self.gate = KernelGate()
        self._engine = None if reader_dir is not None else "unity"
        self._cap_lock = threading.Lock()
        self._cap_key = self._capabilities = None
        self._published = (None, 0)
        self.view_reader = None
        # 仅保留旧工具查询路径的属性；启动始终使用注册表认证后的入口。
        self.reader_dir = self.registry.reader_dir or resources / "readers" / "AnimeStudio"
        self.exe = self.reader_dir / "bin" / "GameArkive.Bridge.exe"
        self.runtime = resources / "runtime"
        self.progress: dict = {}
        self.preview_progress: dict = {"active": False, "stage": "", "pct": 0}
        self._proc_lock = threading.Lock()
        self._active_scan = None
        self._cancelled = False
        self._closed = False
        self._scan_id = 0
        self._scan_owner = None
        self._committing = False
        self.forget_folder = lambda path: None
        self.daemon = BridgeDaemon(self)
        self._inflight_lock = threading.Lock()
        self._folder_locks = WeakValueDictionary()
        self._tex_cond = threading.Condition(threading.Lock())
        self._tex_queue: deque[tuple[str, dict, dict, tuple, dict]] = deque()
        self._tex_queued_keys: set[str] = set()
        self._tex_active_key: str | None = None
        self._tex_errors: dict[str, str] = {}
        self._tex_stop = False
        self._tex_paused = False
        self._tex_worker: threading.Thread | None = None
        try:
            caps = self.registry.start(self._check_kernel)
        except Exception:
            self.close()
            raise
        self._adopt_kernel(self.registry.active, caps)

    def _safe_lib_id(self, library_id: str) -> str:
        clean = str(library_id or "").strip()
        if not clean or not re.fullmatch(r"[a-zA-Z0-9_-]+", clean):
            raise ValueError(f"无效游戏库标识：{library_id}")
        return clean

    def _storage_path(self, relative: str | Path) -> Path:
        # 即使链接仍指向工具内部，也不能把另一个库或导出目录当成缓存。
        path = scoped(self.home, relative)
        if path != self.home / relative:
            raise ValueError(f"缓存路径被重定向：{relative}")
        return path

    def library_dir(self, library_id: str) -> Path:
        return self._storage_path(Path("data/libraries") / self._safe_lib_id(library_id))

    def library_catalog_dir(self, library_id: str) -> Path:
        return self._storage_path(Path("data/libraries") / self._safe_lib_id(library_id) / "catalog")

    def library_preview_dir(self, library_id: str) -> Path:
        return self._storage_path(Path("data/libraries") / self._safe_lib_id(library_id) / "preview")

    def library_thumbs_dir(self, library_id: str) -> Path:
        return self._storage_path(Path("data/libraries") / self._safe_lib_id(library_id) / "thumbs")

    @kernel_task
    def reader_metadata(self):
        # 仅供读模型使用；启动和每次显式扫描仍须经注册表认证。
        self.view_reader = reader_info(self.kernel_handle().manifest)
        return self.view_reader

    def close(self) -> None:
        self.gate.close()
        with self._proc_lock:
            self._closed = True
        self.cancel()
        with self._tex_cond:
            self._tex_stop = True
            self._tex_queue.clear()
            self._tex_queued_keys.clear()
            self._tex_cond.notify_all()
        self.daemon.shutdown()
        if self._tex_worker:
            self._tex_worker.join(timeout=3)
        self.gate.when_idle(self.registry.close)

    def _check_kernel(self, handle):
        temp = local_folder(self.data / "temp")
        with tempfile.TemporaryDirectory(dir=temp, prefix="health-") as work:
            cwd = Path(work)
            return selftest_unity(handle, cwd=cwd, env=self.reader_environment(cwd))

    def _adopt_kernel(self, handle, caps):
        self._cap_key = (handle.root, handle.manifest_sha256) if handle else None
        self._capabilities = caps
        self.view_reader = reader_info(handle.manifest) if handle else None
        self._published = (handle, self.registry.generation)

    def switch_kernel(self, path, expected_sha256, drain):
        try:
            self.registry.switch(path, expected_sha256, drain=drain, stop=self.daemon.reset,
                                 check=self._check_kernel, adopt=self._adopt_kernel)
        except OSError as exc:
            raise ReaderProtocolError(READER_UNAVAILABLE, "内核文件不可用，请检查磁盘空间、占用和访问权限。") from exc
        return self.kernel_status()

    def kernel_handle(self) -> KernelHandle:
        try:
            return self.registry.resolve(self._engine)
        except ReaderProtocolError:
            if self.registry.active is not None:
                self._cap_key = None
                self.registry.message = "当前内核未通过校验，请恢复内置版或检查安装文件。"
            raise

    def kernel_status(self):
        # 排空期间配置仍可读，不能把尚未通过提交后自检的候选展示为活动版。
        handle, generation = self._published
        return {"version": handle.kernel_version if handle else "", "builtin": not handle or handle.source == "bundled",
                "generation": generation, "message": self.registry.message,
                "repair_required": self.registry.repair_required,
                "ready": bool(handle and self._cap_key == (handle.root, handle.manifest_sha256)) and not self._closed}

    @kernel_task
    def capabilities(self) -> dict:
        with self._cap_lock:
            handle = self.kernel_handle()
            key = (handle.root, handle.manifest_sha256)
            if self._cap_key != key:
                reader = EngineReader(handle, env=self.reader_environment, cwd=self.data / "temp")
                self._capabilities = reader.capabilities()
                self._cap_key = key
            return deepcopy(self._capabilities)

    def reader_ready(self) -> bool:
        try:
            return not self._closed and bool(self.capabilities())
        except (OSError, RuntimeError, ValueError):
            return False

    def validate_game_root(self, value: str | Path) -> Path:
        raw = str(value).strip().strip('"')
        if not raw:
            raise ValueError("请选择游戏安装目录或独立资源快照。")
        if is_reparse(Path(raw)):
            raise ValueError("请选择实际资源目录，不能使用重解析点。")
        game_path = Path(raw).resolve(strict=True)
        if not game_path.is_dir() or game_path == game_path.parent:
            raise ValueError("请选择具体的游戏安装目录，不要选择盘符根目录。")
        if self.home.is_relative_to(game_path) or game_path.is_relative_to(self.home):
            raise ValueError("游戏目录不能与工具目录互相包含。")
        if any(part.casefold() in {"chunk", "ldiff"} for part in game_path.parts):
            raise ValueError("不能直接读取预下载碎片，请选择已合并的完整资源快照或游戏安装目录。")
        return game_path

    def reader_environment(self, temp: Path | None = None) -> dict[str, str]:
        bundled_runtime = (self.runtime / "host" / "fxr").is_dir()
        if getattr(sys, "frozen", False) and not bundled_runtime:
            raise RuntimeError("内置运行时缺失，请重新解压完整的 GameArkive 发布包。")
        temp_dir = temp or self._storage_path("data/temp")
        local_folder(temp_dir)
        if self.registry._allow_python:  # 显式的开发测试 Reader 允许夹具故障注入。
            return dict(os.environ, TEMP=str(temp_dir), TMP=str(temp_dir))
        return reader_env(temp_dir, self.runtime if bundled_runtime else None)

    def cache_bytes(self) -> int:
        return sum(_dir_bytes(folder) for folder in self._cache_folders())

    def webview_bytes(self):
        return _dir_bytes(self.data / "webview")

    def _cache_folders(self) -> tuple[Path, Path]:
        return self._storage_path("data/libraries"), self._storage_path("data/thumbs_sample")

    def remove_library_storage(self, library_id: str) -> None:
        """移除游戏库时彻底删除其独立存储目录（索引、CABMap、分组快照、模型预览缓存与封面）。"""
        self.stop_library_jobs(library_id)
        lib_dir = self.library_dir(library_id)
        self.forget_folder(lib_dir)
        if lib_dir.exists():
            shutil.rmtree(lib_dir)

    def clear_cache(self, library_id: str | None = None) -> None:
        self.stop_library_jobs(library_id)
        folders = self._cache_folders() if library_id is None else (
            self.library_preview_dir(library_id), self.library_thumbs_dir(library_id)
        )
        for folder in folders:
            self.forget_folder(folder)
            if folder.exists():
                shutil.rmtree(folder)
