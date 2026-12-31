"""只读发现并认证内置内核；不处理游戏内容或启动子进程。"""

from __future__ import annotations

import os
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from .reader_protocol import (
    HASH_MISMATCH, PROTOCOL_MISMATCH, READER_UNAVAILABLE, UNTRUSTED,
    KernelManifest, ReaderProtocolError, valid_engine,
)


@dataclass(frozen=True, slots=True)
class KernelHandle:
    root: Path
    manifest: KernelManifest
    source: Literal["bundled", "override"]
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


class KernelRegistry:
    def __init__(self, resources: Path | None = None, reader_dir: Path | None = None, *,
                 data_dir: Path | None = None, allow_python: bool = False):
        app = Path(resources or getattr(sys, "_MEIPASS", Path(__file__).resolve().parents[2]))
        self.bundled = Path(os.path.abspath(app / "readers"))
        self.reader_dir = Path(os.path.abspath(reader_dir)) if reader_dir is not None else None
        # A4 才读取用户显式激活的版本；不扫描或自动启动数据目录内的程序。
        self.overrides = (Path(data_dir) if data_dir else app / "data") / "readers"
        self._allow_python = allow_python and self.reader_dir is not None and not getattr(sys, "frozen", False)

    def _discover(self, engine: str) -> KernelHandle:
        preferred = self.bundled / engine
        if os.path.lexists(preferred):
            # 已有标准目录但认证失败时，绝不能悄悄降级到其他包。
            return KernelHandle(preferred, KernelManifest.load(preferred), "bundled")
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
        elif engine:
            handle = self._discover(engine)
        else:
            raise ReaderProtocolError(READER_UNAVAILABLE, "未指定读取器引擎。")
        if engine is not None and handle.engine != engine:
            raise ReaderProtocolError(PROTOCOL_MISMATCH, "内核引擎与请求不符。")
        if not set(required).issubset(handle.manifest.features):
            raise ReaderProtocolError(PROTOCOL_MISMATCH, "读取器不支持所需特性。")
        return handle
