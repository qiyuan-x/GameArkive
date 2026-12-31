"""读取器 v2：帧格式、内核清单与文件校验。"""

from __future__ import annotations

import hashlib
import json
import os
import re
import stat
from dataclasses import dataclass, fields
from pathlib import Path, PureWindowsPath
from types import MappingProxyType
from typing import Mapping

from .fs_utils import _linked


PROTOCOL_VERSION = 2
MAX_FRAME_BYTES = 1 << 20
MAX_KERNEL_FILES = 128
MAX_KERNEL_FILE = 64 << 20
MAX_KERNEL_TOTAL = 128 << 20
MAX_MANIFEST = 256 << 10

UNTRUSTED = "UNTRUSTED"
HASH_MISMATCH = "HASH_MISMATCH"
PROTOCOL_MISMATCH = "PROTOCOL_MISMATCH"
RUNTIME_MISSING = "RUNTIME_MISSING"
SELFTEST_FAILED = "SELFTEST_FAILED"
PROFILE_MISMATCH = "PROFILE_MISMATCH"
SOURCE_INCOMPLETE = "SOURCE_INCOMPLETE"
STALE_SOURCE = "STALE_SOURCE"
RIG_MISMATCH = "RIG_MISMATCH"
BUSY = "BUSY"
CANCELLED = "CANCELLED"
TIMEOUT = "TIMEOUT"
STALE_GENERATION = "STALE_GENERATION"
INVALID_REQUEST = "INVALID_REQUEST"
INVALID_RESPONSE = "INVALID_RESPONSE"
READER_ERROR = "READER_ERROR"
READER_EXIT = "READER_EXIT"
READER_UNAVAILABLE = "READER_UNAVAILABLE"


class ReaderProtocolError(RuntimeError):
    def __init__(self, code: str, message: str, retryable: bool = False):
        super().__init__(message)
        self.code = code
        self.message = message
        self.retryable = retryable


def _text(value) -> bool:
    return isinstance(value, str) and bool(value.strip())


def _unique_object(pairs):
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError("重复 JSON 字段")
    return obj


def _invalid_number(value):
    raise ValueError(value)


def _json_object(raw: bytes, code: str) -> dict:
    try:
        obj = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique_object, parse_constant=_invalid_number)
    except (ValueError, RecursionError) as exc:
        raise ReaderProtocolError(code, "JSON 格式或编码错误。") from exc
    if not isinstance(obj, dict):
        raise ReaderProtocolError(code, "需要 JSON 对象。")
    return obj


def encode_request(frame: dict) -> bytes:
    if not isinstance(frame, dict) or not _text(frame.get("id")) or not _text(frame.get("op")):
        raise ReaderProtocolError(INVALID_REQUEST, "请求缺少有效 id 或 op。")
    try:
        line = json.dumps(frame, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode("utf-8") + b"\n"
    except (TypeError, ValueError, RecursionError) as exc:
        raise ReaderProtocolError(INVALID_REQUEST, "无法编码读取器请求。") from exc
    if len(line) > MAX_FRAME_BYTES:
        raise ReaderProtocolError(INVALID_REQUEST, "请求帧超过 1 MiB。")
    return line


def parse_response(line: bytes, request_id: str, *, session=None, generation=None) -> dict:
    if not line:
        raise ReaderProtocolError(READER_EXIT, "读取器在返回结果前退出。")
    if len(line) > MAX_FRAME_BYTES or not line.endswith(b"\n") or b"\n" in line[:-1]:
        raise ReaderProtocolError(INVALID_RESPONSE, "响应帧超长或未正确分行。")
    frame = _json_object(line, INVALID_RESPONSE)
    if not _text(request_id) or frame.get("id") != request_id:
        raise ReaderProtocolError(INVALID_RESPONSE, "响应 id 重复或与请求不符。")
    kind = frame.get("type")
    if kind not in ("progress", "result") or (kind == "result" and type(frame.get("ok")) is not bool):
        raise ReaderProtocolError(INVALID_RESPONSE, "响应类型或结果状态无效。")
    failed = kind == "result" and not frame["ok"]
    if failed and not (_text(frame.get("code")) and _text(frame.get("message")) and type(frame.get("retryable")) is bool):
        raise ReaderProtocolError(INVALID_RESPONSE, "读取器错误缺少诊断字段。")
    # 拒绝会话建立前的请求时，内核可能还没有可返回的会话号。
    for key, expected in (("session", session), ("generation", generation)):
        if expected is None or (failed and key not in frame):
            continue
        if type(frame.get(key)) is not type(expected) or frame[key] != expected:
            raise ReaderProtocolError(STALE_GENERATION, "响应会话或代次不符。")
    return frame


def read_response(stream, request: dict, on_progress=None) -> dict:
    """一次只读一个有界数据块；同批到达的重复终态不能留给下一请求。"""
    pending = bytearray()
    generation = request.get("generation")
    reload = request["op"] == "reload"
    while True:
        chunk = stream.read1(min(65536, MAX_FRAME_BYTES - len(pending)))
        if not chunk:
            raise ReaderProtocolError(READER_EXIT, "读取器退出，缺少完整终态。")
        pending.extend(chunk)
        while (end := pending.find(b"\n")) >= 0:
            line = bytes(pending[:end + 1])
            del pending[:end + 1]
            frame = parse_response(line, request["id"], session=request.get("session"),
                                   generation=None if reload else generation)
            if reload:
                expected = request["next_generation"] if frame.get("ok") else generation
                if type(frame.get("generation")) is not int or frame["generation"] != expected:
                    raise ReaderProtocolError(STALE_GENERATION, "未确认目标代次。")
            if frame["type"] == "result":
                if pending:
                    raise ReaderProtocolError(INVALID_RESPONSE, "终态后存在额外数据。")
                return frame
            if on_progress:
                on_progress(frame)
        if len(pending) >= MAX_FRAME_BYTES:
            raise ReaderProtocolError(INVALID_RESPONSE, "读取器响应行过长。")


def _relative_path(name: str) -> Path:
    if not _text(name) or re.search(r'[\\:*?"<>|\x00-\x1f]', name):
        raise ReaderProtocolError(UNTRUSTED, "文件路径无效。")
    for part in name.split("/"):
        if not part or part.endswith((".", " ")) or PureWindowsPath(part).is_reserved():
            raise ReaderProtocolError(UNTRUSTED, "禁止路径越界、别名或设备名。")
    return Path(name)


def _regular(path: Path, *, directory=False):
    info = path.lstat()
    check = stat.S_ISDIR if directory else stat.S_ISREG
    if _linked(info) or not check(info.st_mode) or (not directory and info.st_nlink != 1):
        raise ReaderProtocolError(UNTRUSTED, "禁止链接、重解析点或特殊文件。")
    return info


def _root(path: Path) -> Path:
    # resolve() 会抹掉联接信息；从盘符逐级检查到包根目录。
    root = Path(os.path.abspath(path))
    for parent in reversed(root.parents):
        _regular(parent, directory=True)
    _regular(root, directory=True)
    return root


def _checked_file(root: Path, rel: Path):
    for parent in reversed(rel.parents):
        if parent.parts:
            _regular(root / parent, directory=True)
    return _regular(root / rel)


def checked_stamps(root: Path, files: list) -> tuple:
    """命中缓存也逐级拒绝链接。缺失可重建，但不能隐藏其余成员的越界路径。"""
    root = _root(root)
    stamps = []
    for row in files:
        rel = _relative_path(row["path"])
        try:
            info = _checked_file(root, rel)
        except FileNotFoundError:
            stamps.append(None)
        else:
            stamps.append((info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns))
    return tuple(stamps)


def verify_files(root: Path, files: list) -> None:
    """校验清单中的普通文件。产物目录可含其他批次文件，内核包另做全集检查。"""
    if not isinstance(files, list):
        raise ReaderProtocolError(UNTRUSTED, "文件清单不是数组。")
    seen = set()
    try:
        root = _root(root)
        for row in files:
            if not isinstance(row, dict):
                raise ReaderProtocolError(UNTRUSTED, "文件清单条目无效。")
            name, size, digest = row.get("path"), row.get("size"), row.get("sha256")
            rel = _relative_path(name)
            if (name.casefold() in seen or type(size) is not int or size < 0
                    or not isinstance(digest, str) or not re.fullmatch("[0-9a-fA-F]{64}", digest)):
                raise ReaderProtocolError(UNTRUSTED, "文件清单重复或大小、摘要无效。")
            seen.add(name.casefold())
            path = root / rel
            if _checked_file(root, rel).st_size != size:
                raise ReaderProtocolError(HASH_MISMATCH, f"文件长度不符：{name}")
            with path.open("rb") as stream:
                actual = hashlib.file_digest(stream, "sha256").hexdigest()
            if actual != digest.lower():
                raise ReaderProtocolError(HASH_MISMATCH, f"文件摘要不符：{name}")
    except OSError as exc:
        raise ReaderProtocolError(UNTRUSTED, "清单文件缺失或不可读。") from exc


def _payload_files(root: Path, declared: set[str]) -> set[str]:
    directories = {parent.as_posix() for name in declared for parent in Path(name).parents}
    pending = [root]
    found = set()
    while pending:
        folder = pending.pop()
        _regular(folder, directory=True)
        with os.scandir(folder) as entries:
            for entry in entries:
                path = Path(entry.path)
                name = path.relative_to(root).as_posix()
                info = entry.stat(follow_symlinks=False)
                if _linked(info):
                    raise ReaderProtocolError(UNTRUSTED, "内核包含重解析点。")
                if stat.S_ISDIR(info.st_mode) and name in directories:
                    pending.append(path)
                elif stat.S_ISREG(info.st_mode) and (name == "kernel.json" or name in declared):
                    found.add(name)
                else:
                    raise ReaderProtocolError(UNTRUSTED, "内核包含清单外的文件或目录。")
    found.discard("kernel.json")  # 只排除根清单，子目录内的同名文件也是载荷。
    return found


def _strings(values) -> bool:
    return isinstance(values, list) and all(map(_text, values)) and len(set(values)) == len(values)


def _freeze(value):
    if isinstance(value, dict):
        return MappingProxyType({k: _freeze(v) for k, v in value.items()})
    if isinstance(value, list):
        return tuple(map(_freeze, value))
    return value


def valid_engine(name: str) -> bool:
    return _text(name) and bool(re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]*", name)) and not PureWindowsPath(name).is_reserved()


def _validate_metadata(data: dict) -> None:
    if (type(data.get("protocol_version")) is not int or data["protocol_version"] != PROTOCOL_VERSION
            or type(data.get("protocol_minor")) is not int or data["protocol_minor"] < 0):
        raise ReaderProtocolError(PROTOCOL_MISMATCH, "内核协议版本不兼容。")
    if not valid_engine(data.get("engine")) or not all(_text(data.get(key)) for key in (
            "kernel_id", "kernel_version", "upstream_version")):
        raise ReaderProtocolError(UNTRUSTED, "内核标识或版本无效。")
    formats, abi = data.get("supported_formats"), data.get("reader_abi")
    if (not isinstance(formats, dict) or not formats or not _strings(data.get("features"))
            or not all(_text(k) and _strings(v) for k, v in formats.items())):
        raise ReaderProtocolError(UNTRUSTED, "内核格式或特性列表无效。")
    if (not isinstance(abi, dict) or not abi
            or not all(_text(k) and (_text(v) or (type(v) is int and v >= 0)) for k, v in abi.items())):
        raise ReaderProtocolError(UNTRUSTED, "内核 ABI 无效。")


def _runtime_matches(declared, actual) -> bool:
    if not _text(actual):
        return False
    if isinstance(declared, str):
        return declared == actual
    target = re.fullmatch(r"net([0-9]{1,3})\.([0-9]{1,3})", declared.get("tfm", ""))
    if not target:
        return True  # 其他宿主不套用 .NET 版本规则。
    version = re.fullmatch(r"([0-9]{1,3})\.([0-9]{1,3})(?:\.[0-9]+){0,2}", actual)
    if not version:
        return False
    minimum = tuple(map(int, target.groups()))
    current = tuple(map(int, version.groups()))
    major_roll = declared.get("roll_forward") in ("Major", "LatestMajor")
    return current >= minimum and (major_roll or current[0] == minimum[0])


def _document(root: Path):
    path = _root(root) / "kernel.json"
    if _regular(path).st_size > MAX_MANIFEST:
        raise ReaderProtocolError(UNTRUSTED, "内核清单过大。")
    raw = path.read_bytes()
    return raw, _json_object(raw, UNTRUSTED)


@dataclass(frozen=True, slots=True)
class KernelManifest:
    manifest_sha256: str
    manifest_version: int
    engine: str
    kernel_id: str
    kernel_version: str
    upstream_version: str
    protocol_version: int
    protocol_minor: int
    rid: str
    entry: str
    runtime: str | Mapping
    supported_formats: Mapping[str, tuple[str, ...]]
    features: tuple[str, ...]
    reader_abi: Mapping[str, str | int]
    files: tuple[Mapping, ...]
    licenses: tuple[str, ...]

    @staticmethod
    def declared_engine(root: Path) -> str | None:
        """只用于发现候选目录，不代表已认证。"""
        try:
            return _document(root)[1].get("engine")
        except (OSError, ReaderProtocolError):
            return None

    @classmethod
    def load(cls, root: Path, *, allow_python=False) -> KernelManifest:
        try:
            root = Path(os.path.abspath(root))
            raw, data = _document(root)
            _validate_metadata(data)
            if (type(data.get("manifest_version")) is not int or data["manifest_version"] != 1
                    or data.get("rid") != "win-x64" or not _strings(data.get("licenses"))):
                raise ReaderProtocolError(UNTRUSTED, "清单版本、平台或许可列表无效。")
            runtime = data.get("runtime")
            if not (_text(runtime) or (isinstance(runtime, dict) and runtime
                                      and all(_text(k) and _text(v) for k, v in runtime.items()))):
                raise ReaderProtocolError(UNTRUSTED, "缺少运行时声明。")
            entry = _relative_path(data.get("entry"))
            extensions = (".exe", ".dll", ".py") if allow_python else (".exe", ".dll")
            if entry.parts[0] != "bin" or entry.suffix.lower() not in extensions:
                raise ReaderProtocolError(UNTRUSTED, "不支持的内核入口。")
            files = data.get("files")
            if (not isinstance(files, list) or len(files) > MAX_KERNEL_FILES
                    or any(not isinstance(row, dict) or type(row.get("size")) is not int
                           or not 0 <= row["size"] <= MAX_KERNEL_FILE for row in files)
                    or sum(row["size"] for row in files) > MAX_KERNEL_TOTAL):
                raise ReaderProtocolError(UNTRUSTED, "内核文件清单无效或超限。")
            verify_files(root, files)
            declared = {row["path"] for row in data["files"]}
            if data["entry"] not in declared or not declared.issuperset(data["licenses"]):
                raise ReaderProtocolError(UNTRUSTED, "入口或许可文件未列入摘要清单。")
            if declared != _payload_files(root, declared):
                raise ReaderProtocolError(UNTRUSTED, "内核目录与文件清单不符。")
            return cls(hashlib.sha256(raw).hexdigest(), **{
                f.name: _freeze(data[f.name]) for f in fields(cls) if f.name != "manifest_sha256"
            })
        except OSError as exc:
            raise ReaderProtocolError(UNTRUSTED, "内核目录或清单缺失、不可读。") from exc

    def validate_capabilities(self, result: dict) -> None:
        try:
            _validate_metadata(result)
        except ReaderProtocolError as exc:
            raise ReaderProtocolError(PROTOCOL_MISMATCH, "握手缺少有效内核信息。") from exc
        for name in ("protocol_version", "protocol_minor", "engine", "kernel_id", "kernel_version",
                     "upstream_version", "supported_formats", "features", "reader_abi"):
            if _freeze(result[name]) != getattr(self, name):
                raise ReaderProtocolError(PROTOCOL_MISMATCH, f"内核握手与清单不符：{name}")
        # 运行时对象声明部署约束；握手返回实际运行时版本。
        if not _runtime_matches(self.runtime, result.get("runtime")):
            raise ReaderProtocolError(PROTOCOL_MISMATCH, "内核运行时与声明不符。")
        if not _strings(result.get("profiles")) or not result["profiles"]:
            raise ReaderProtocolError(PROTOCOL_MISMATCH, "内核 profiles 缺失或重复。")
        bindings = result.get("bindings", {})
        if not isinstance(bindings, dict) or not all(value is True for value in bindings.values()):
            raise ReaderProtocolError(SELFTEST_FAILED, "内核绑定检查失败。")
