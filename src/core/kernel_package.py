"""离线包只在私有暂存区展开。输入路径、目录项和实际解压长度分别校验。"""

from __future__ import annotations

import hashlib
import os
import re
import stat
import struct
import tempfile
import zipfile
import zlib
from contextlib import contextmanager
from pathlib import Path

from .kernel_files import check_volume, local_folder, pin
from .reader_protocol import (
    MAX_KERNEL_FILE as MAX_FILE, MAX_KERNEL_FILES as MAX_FILES, MAX_KERNEL_TOTAL as MAX_TOTAL, MAX_MANIFEST,
    HASH_MISMATCH, UNTRUSTED, KernelManifest, ReaderProtocolError, _regular, _relative_path, _root,
)

MAX_RATIO = 250
_DIRECTORIES = {"bin", "bin/x64", "licenses", "fixtures"}


def _require(ok, message="内核包含不安全的路径、链接或重复项。"):
    if not ok:
        raise ReaderProtocolError(UNTRUSTED, message)


def _check_digest(actual, expected):
    if actual != expected:
        raise ReaderProtocolError(HASH_MISMATCH, "SHA-256 不匹配，请核对独立渠道提供的摘要。")


def _copy(stream, target, size):
    h = hashlib.sha256()
    with target.open("xb") as dst:
        while chunk := stream.read(1 << 20):
            size -= len(chunk)
            _require(size >= 0, "实际展开大小超出声明。")
            h.update(chunk)
            dst.write(chunk)
    _require(size == 0, "文件内容不完整。")
    return h.hexdigest()


class _Members:
    def __init__(self, root):
        self.root = root
        self.seen = set()
        self.total = 0

    def add(self, name, size, is_dir):
        rel = _relative_path(name)
        # A4 自家发行包只包含这些目录与普通 ASCII 文件名，拒绝短名 ~、大小写别名等。
        _require(name.casefold() not in self.seen and len(name) <= 160)
        self.seen.add(name.casefold())
        self.total += size
        limit = MAX_MANIFEST if name == "kernel.json" else MAX_FILE
        _require(len(self.seen) <= MAX_FILES and 0 <= size <= limit and self.total <= MAX_TOTAL,
                 "内核文件过多或超过允许大小。")
        if is_dir:
            _require(name in _DIRECTORIES and not size)
        else:
            _require(rel.parent.as_posix() in _DIRECTORIES | {"."}
                     and re.fullmatch(r"[a-zA-Z0-9_-][a-zA-Z0-9_.-]*", rel.name))
        target = self.root / rel
        local_folder(target if is_dir else target.parent)
        return target


def _unzip(path, members, expected):
    # 自家包无需 ZIP64、注释或分卷。读取中央目录前先限制其长度，避免海量空记录占用内存。
    with path.open("rb") as stream:
        _check_digest(hashlib.file_digest(stream, "sha256").hexdigest(), expected)
        _require(path.stat().st_size >= 22, "ZIP 文件不完整。")
        stream.seek(-22, os.SEEK_END)
        magic, disk, start, n, total, length, offset, comment = struct.unpack("<4s4H2IH", stream.read(22))
        _require(magic == b"PK\x05\x06" and not (disk or start or comment)
                 and 0 < n == total <= MAX_FILES and length <= 65536
                 and offset + length + 22 == stream.tell(), "ZIP 目录无效、过大或格式不受支持。")
        if stream.tell() >= 42:
            stream.seek(-42, os.SEEK_END)
            _require(stream.read(4) != b"PK\x06\x07", "不支持 ZIP64。")
        manifest_digest = None
        with zipfile.ZipFile(stream) as archive:
            _require(len(archive.filelist) == n)
            for item in archive.infolist():
                folder = item.is_dir()
                mode = stat.S_IFMT(item.external_attr >> 16)
                _require(item.orig_filename == item.filename and not item.flag_bits & 1
                         and item.compress_type in (zipfile.ZIP_DEFLATED, zipfile.ZIP_STORED)
                         and not item.external_attr & stat.FILE_ATTRIBUTE_REPARSE_POINT
                         and (folder or not item.external_attr & stat.FILE_ATTRIBUTE_DIRECTORY)
                         and mode in (0, stat.S_IFDIR if folder else stat.S_IFREG))
                _require(item.file_size <= MAX_RATIO * max(item.compress_size, 1), "内核压缩比过高。")
                target = members.add(item.filename.removesuffix("/"), item.file_size, folder)
                with archive.open(item) as src:
                    if not folder:
                        digest = _copy(src, target, item.file_size)
                        if item.filename == "kernel.json":
                            manifest_digest = digest
        _require(manifest_digest, "ZIP 中缺少 kernel.json。")
        return manifest_digest


def _directory(root, members, expected):
    manifest = root / "kernel.json"
    with pin(manifest):
        _require(manifest.stat().st_size <= MAX_MANIFEST)
        _check_digest(hashlib.sha256(manifest.read_bytes()).hexdigest(), expected)

    def visit(folder):
        with pin(folder, directory=True), os.scandir(folder) as entries:
            for entry in entries:
                path = Path(entry.path)
                directory = entry.is_dir(follow_symlinks=False)
                info = _regular(path, directory=directory)
                target = members.add(path.relative_to(root).as_posix(), 0 if directory else info.st_size, directory)
                if directory:
                    visit(path)
                else:
                    with pin(path), path.open("rb") as src:
                        _copy(src, target, info.st_size)
    visit(root)


@contextmanager
def staged_package(base: Path, source: str, expected: str):
    _require(isinstance(expected, str) and re.fullmatch("[0-9a-fA-F]{64}", expected.strip()),
             "请输入从独立可信渠道取得的 64 位 SHA-256。")
    expected = expected.strip().lower()
    path = Path(source)
    _require(path.is_absolute() and len(path.drive) == 2 and all(
        not p.endswith((".", " ")) and ":" not in p and "~" not in p for p in path.parts[1:]),
        "请选择本机的内核 ZIP 文件或完整目录。")
    check_volume(path)
    stage = local_folder(base / ".stage")
    _require(not stage.is_relative_to(path), "不能从暂存区的上级目录导入。")
    with pin(stage, directory=True), tempfile.TemporaryDirectory(dir=stage) as nonce:
        work = Path(nonce)
        root = local_folder(work / "kernel")
        members = _Members(root)
        try:
            _root(path.parent)
            if stat.S_ISDIR(path.lstat().st_mode):
                _directory(_root(path), members, expected)
                manifest_digest = expected
            else:
                _require(path.suffix.lower() == ".zip", "请选择 ZIP 文件或完整目录。")
                archive = work / "package.zip"
                with pin(path), path.open("rb") as src:
                    size = path.stat().st_size
                    _require(size <= MAX_TOTAL, "内核压缩包过大。")
                    _copy(src, archive, size)
                with pin(archive):
                    manifest_digest = _unzip(archive, members, expected)
            manifest = KernelManifest.load(root)
            _check_digest(manifest.manifest_sha256, manifest_digest)
        except (zipfile.BadZipFile, zlib.error, EOFError, UnicodeError, NotImplementedError, struct.error) as exc:
            raise ReaderProtocolError(UNTRUSTED, "内核 ZIP 已损坏或格式不支持。") from exc
        yield root, manifest
