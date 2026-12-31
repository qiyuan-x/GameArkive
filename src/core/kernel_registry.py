"""内核身份、离线授权和原子选择。业务排空与进程自检由宿主注入。"""

from __future__ import annotations

import json
import os
import re
import shutil
import sys
import tempfile
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from .kernel_files import InstallationLock, local_folder, pin, protect
from .kernel_package import staged_package
from .reader_protocol import (
    HASH_MISMATCH, PROTOCOL_MISMATCH, READER_UNAVAILABLE, UNTRUSTED,
    KernelManifest, ReaderProtocolError, valid_engine, _json_object, _regular, _root,
)
from .unity_selftest import validate_unity


@dataclass(frozen=True, slots=True)
class KernelHandle:
    root: Path
    manifest: KernelManifest
    source: Literal["bundled", "override", "installed"]
    _allow_python: bool = False

    @property
    def engine(self) -> str:
        return self.manifest.engine

    @property
    def kernel_id(self) -> str:
        return self.manifest.kernel_id

    @property
    def kernel_version(self) -> str:
        return self.manifest.kernel_version

    @property
    def manifest_sha256(self) -> str:
        return self.manifest.manifest_sha256

    @property
    def entry_path(self) -> Path:
        return self.root / self.manifest.entry

    def verify(self) -> None:
        """启动前重新检查，避免复用发现时已经过期的文件身份。"""
        current = KernelManifest.load(self.root, allow_python=self._allow_python)
        if current != self.manifest:
            raise ReaderProtocolError(HASH_MISMATCH, "读取器清单已变更，请重新加载。")


def _read(path):
    _root(path.parent)
    if _regular(path).st_size > 16384:
        raise ReaderProtocolError(UNTRUSTED, "内核授权或选择记录过大。")
    return path.read_bytes()


def _replace(path, raw):
    _root(path.parent)
    if os.path.lexists(path):
        _regular(path)
    temp = tempfile.NamedTemporaryFile(dir=path.parent, delete=False)
    tmp = Path(temp.name)
    try:
        with temp:
            temp.write(raw)
            temp.flush()
            os.fsync(temp.fileno())
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


class KernelRegistry:
    def __init__(self, resources: Path | None = None, reader_dir: Path | None = None, *,
                 data_dir: Path | None = None, allow_python: bool = False):
        app = Path(resources or getattr(sys, "_MEIPASS", Path(__file__).resolve().parents[2]))
        self.bundled = Path(os.path.abspath(app / "readers"))
        self.reader_dir = Path(os.path.abspath(reader_dir)) if reader_dir is not None else None
        self.overrides = Path(os.path.abspath(data_dir or app / "data")) / "readers"
        self._allow_python = allow_python and self.reader_dir is not None and not getattr(sys, "frozen", False)
        self.active = None
        self.generation = 0
        self.message = ""
        self.repair_required = False
        self._lock = None
        self._opened = False

    def _discover(self, engine: str) -> KernelHandle:
        preferred = self.bundled / engine
        if os.path.lexists(preferred):
            # 已有标准目录但认证失败时，绝不能悄悄降级到其他包。
            return KernelHandle(preferred, KernelManifest.load(preferred), "bundled")
        if engine == "unity":
            # Unity 仅信任随应用交付的两个固定位置，不把其他备份目录提升为内置版。
            legacy = self.bundled / "AnimeStudio"
            return KernelHandle(legacy, KernelManifest.load(legacy), "bundled")
        # 过渡期允许目录名与 engine 不同，只按清单声明匹配。
        try:
            matches = [root for root in self.bundled.iterdir() if KernelManifest.declared_engine(root) == engine]
        except OSError as exc:
            raise ReaderProtocolError(READER_UNAVAILABLE, "找不到内置读取器目录。") from exc
        if len(matches) > 1:
            raise ReaderProtocolError(UNTRUSTED, "多个读取器声明相同引擎。")
        if not matches:
            raise ReaderProtocolError(READER_UNAVAILABLE, f"未安装读取器：{engine}")
        return KernelHandle(matches[0], KernelManifest.load(matches[0]), "bundled")

    def resolve(self, engine: str | None = None, required=()) -> KernelHandle:
        if engine is not None and not valid_engine(engine):
            raise ReaderProtocolError(UNTRUSTED, "引擎标识无效。")
        if self.reader_dir is not None:
            manifest = KernelManifest.load(self.reader_dir, allow_python=self._allow_python)
            handle = KernelHandle(self.reader_dir, manifest, "override", self._allow_python)
        elif engine == "unity" and self._opened:
            handle = self.active
            if handle is None:
                raise ReaderProtocolError(READER_UNAVAILABLE, self.message or "没有可用的提取内核。")
            handle.verify()
        elif engine:
            handle = self._discover(engine)
        else:
            raise ReaderProtocolError(READER_UNAVAILABLE, "未指定读取器引擎。")
        if engine is not None and handle.engine != engine:
            raise ReaderProtocolError(PROTOCOL_MISMATCH, "内核引擎与请求不符。")
        if not set(required).issubset(handle.manifest.features):
            raise ReaderProtocolError(PROTOCOL_MISMATCH, "读取器不支持所需特性。")
        return handle

    def close(self):
        if self._lock:
            self._lock.close()
            self._lock = None

    def _builtin(self):
        handle = self._discover("unity")
        validate_unity(handle)
        return handle

    @staticmethod
    def _selection(handle, generation, pending=False):
        return dict(kernel_id=handle.kernel_id, version=handle.kernel_version,
                    manifest_sha256=handle.manifest_sha256, builtin=handle.source == "bundled",
                    generation=generation, pending=pending)

    def _write(self, name, handle, generation, pending=False):
        raw = json.dumps(self._selection(handle, generation, pending), indent=2).encode("ascii")
        _replace(self.overrides / name, raw)

    def _authorization(self, handle):
        # 绑定用户、安装目录和确切清单，而非只保存可编辑的版本号或散列。
        return f"GameArkive/unity/v1\n{handle.root}\n{handle.manifest_sha256}".encode("utf-8")

    def _receipt(self, version):
        return self.overrides / f"{version}.auth"

    def _read_selection(self, path):
        doc = _json_object(_read(path), UNTRUSTED)
        version, generation = doc.get("version"), doc.get("generation")
        if (type(generation) is not int or not 0 <= generation < 2**52
                or not isinstance(version, str) or not re.fullmatch(r"[0-9]{1,5}(?:\.[0-9]{1,5}){2}", version)
                or type(doc.get("builtin")) is not bool):
            raise ReaderProtocolError(UNTRUSTED, "内核选择记录无效。")
        if doc.get("pending") is not False:
            raise ReaderProtocolError(UNTRUSTED, "内核切换未完成或选择记录无效。")
        if doc["builtin"]:
            handle = self._builtin()
        else:
            root = self.overrides / "unity" / version
            handle = KernelHandle(root, KernelManifest.load(root), "installed")
            if protect(_read(self._receipt(version)), decode=True) != self._authorization(handle):
                raise ReaderProtocolError(UNTRUSTED, "已安装内核未经用户授权。")
            validate_unity(handle)
        if doc != self._selection(handle, generation):
            raise ReaderProtocolError(HASH_MISMATCH, "内核与激活记录不一致。")
        return handle, generation

    def start(self, check):
        """冷启动只读选择；未完成提交的 pending 不获执行资格。"""
        if self.reader_dir is not None:
            return None
        self._opened = True
        if self.bundled.exists() or os.path.lexists(self.overrides):
            try:
                self._lock = InstallationLock(self.overrides)
            except (OSError, ReaderProtocolError) as exc:
                if isinstance(exc, ReaderProtocolError) and exc.retryable:
                    raise
                self.message = "内核数据目录不可用，已禁用离线切换。"
        if self._lock:
            for name in ("active.json", "active.previous.json"):
                path = self.overrides / name
                if not os.path.lexists(path):
                    continue
                try:
                    handle, generation = self._read_selection(path)
                    caps = check(handle)
                except (RuntimeError, ValueError, OSError):
                    self.repair_required = True
                    self.message = "上次选择未通过验证，已回退到可用内核。"
                    continue
                self.active = handle
                # 代次是当前运行期的栅栏。仅延续已验证记录，并为 JS 安全整数留出余量。
                self.generation = generation if generation < 2**48 else 0
                if name != "active.json":
                    self.repair_required = True
                    self.generation += 2  # 跳过未完成的候选代。
                    self.message = "上次选择失效，已恢复上一版内核。"
                return caps
        try:
            handle = self._builtin()
            caps = check(handle)
        except (RuntimeError, ValueError, OSError) as exc:
            self.message = f"内核不可用：{exc}"
            return None
        self.active = handle
        if self.message:
            self.generation += 1
        return caps

    def _installed(self, handle):
        root = self.overrides / "unity" / handle.kernel_version
        installed = KernelHandle(root, KernelManifest.load(root), "installed")
        if installed.manifest != handle.manifest:
            raise ReaderProtocolError(HASH_MISMATCH, "该版本已存在且内容不同，请使用新版本号。")
        validate_unity(installed)
        return installed

    @contextmanager
    def _candidate(self, source, digest, check):
        if source is None:
            yield self._builtin()
            return
        with staged_package(self.overrides, source, digest) as (root, manifest):
            candidate = KernelHandle(root, manifest, "installed")
            validate_unity(candidate)
            local_folder(self.overrides / "unity")
            with pin(self.overrides / "unity", directory=True):
                final = self.overrides / "unity" / candidate.kernel_version
                if os.path.lexists(final):
                    self._installed(candidate)  # 同版本冲突在启动暂存件前拒绝。
                baseline = self._builtin()
                if (baseline.kernel_version == candidate.kernel_version
                        and baseline.manifest_sha256 != candidate.manifest_sha256):
                    raise ReaderProtocolError(HASH_MISMATCH, "版本号与内置版冲突，请使用新版本号。")
                check(candidate)
                yield candidate

    def _save_previous(self, old):
        """pending 期间必须能回到 old；另记下被替换的可信上版，供可捕获失败恢复。"""
        name = "active.previous.json"
        path = self.overrides / name
        previous = None
        if os.path.lexists(path):
            try:
                previous, _ = self._read_selection(path)
            except (RuntimeError, ValueError, OSError):
                pass  # 无效备份不参与恢复，也不阻止修复。
        self._write(name, old, self.generation)
        return previous

    def switch(self, source, digest, *, drain, stop, check, adopt):
        """先认证并预检，排空后才动旧进程；在最终路径和提交后各做一次真实健康检查。"""
        if self._lock is None or (self.active is None and source is not None):
            raise ReaderProtocolError(READER_UNAVAILABLE, "未找到可用基线，不能切换内核。")
        with self._lock.exclusive(), pin(self.overrides, directory=True), ExitStack() as stage:
            candidate = stage.enter_context(self._candidate(source, digest, check))
            with drain():
                old = self.active or candidate  # 内置版修复后，可从不可用状态重新启用。
                try:
                    old.verify()
                except (OSError, ReaderProtocolError):
                    old = self._builtin()
                    check(old)
                created = None
                previous = None
                switched = False
                try:
                    stop()
                    target = candidate
                    if candidate.source == "installed":
                        root = self.overrides / "unity" / candidate.kernel_version
                        if not os.path.lexists(root):
                            candidate.root.rename(root)
                            created = root, root.lstat().st_ino
                        target = self._installed(candidate)
                    stage.close()
                    check(target)
                    previous = self._save_previous(old)
                    self._write("active.json", target, self.generation + 1, pending=True)
                    switched = True
                    self.generation += 1
                    self.active = target
                    caps = check(target)
                    if target.source == "installed":
                        _replace(self._receipt(target.kernel_version), protect(self._authorization(target)))
                    self._write("active.json", target, self.generation)
                    self.repair_required = False
                    adopt(target, caps)
                    self.message = ""
                except Exception:
                    self._recover(old, previous, switched, check, adopt)
                    if created:
                        root, identity = created
                        if _root(root).lstat().st_ino == identity:
                            shutil.rmtree(root)
                    raise

    def _recover(self, old, previous, switched, check, adopt):
        # 旧版也可能已在磁盘上损坏。即使失败发生在替换前，改变实际路由仍须推进代次。
        try:
            caps = check(old)
        except (OSError, RuntimeError, ValueError):
            try:
                old = self._builtin()
                caps = check(old)
            except (OSError, RuntimeError, ValueError):
                self.generation += 1
                self.active = None
                self.message = "原内核与内置版均无法通过自检，请检查安装文件。"
                adopt(None, None)
                return
        changed = switched or self.active != old
        self.active = old
        self.message = "切换未完成，已恢复可用内核。"
        if changed:
            self.generation += 1
            try:
                self._write("active.json", old, self.generation)
                self.repair_required = False
            except (OSError, ReaderProtocolError):
                self.repair_required = True
                self.message = "已恢复可用内核，选择记录写入失败，重启时将核验备份。"
        # active 仍为 pending 时，previous 是唯一的可靠落点，不能再覆盖它。
        if previous and previous != old and not self.repair_required:
            try:
                # 冷启回退会跳过候选代，不能让恢复前的旧代次再次生效。
                self._write("active.previous.json", previous, max(0, self.generation - 1))
            except (OSError, ReaderProtocolError):
                self.message = "已恢复可用内核，但未能还原原有备份记录。"
        adopt(old, caps)
