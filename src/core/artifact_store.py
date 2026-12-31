"""预览产物按读取器声明登记，缺少归属或完整性证据时不复用、不回收。"""

from __future__ import annotations

import stat
from pathlib import Path
from threading import Lock
from uuid import uuid4

from .catalog import digest, file_record as _file_record
from .contracts import read_json, write_json
from .fs_utils import _linked, is_reparse
from .reader_protocol import ReaderProtocolError, verify_files


PREVIEW_CACHE_SCHEMA = "v5"
MANIFEST = ".artifacts.json"
# 前台生成与后台补图共用目录，只串行化很短的清单读改写。
_publish = Lock()


def reference(row):
    return row.get("entry_ref") or row.get("id", "")


def dependency(row):
    # 老的未分配条目 ID 的附加轨只比较指纹，不把原始字段带入宿主清单。
    return [reference(row), row.get("content_stamp") or digest({k: str(v) for k, v in row.items()})] if row else None


def abi(catalog, *names):
    versions = catalog.get("reader_abi", {})
    return {name: versions.get(name) for name in names}


def diagnostics(catalog, model, result):
    values = result.get("diagnostics")
    if not isinstance(values, dict):
        return {}
    if "entry_ref" in model and values.get("stale_index_sources"):
        refs = [digest((catalog["library_id"], source)) for source in values["stale_index_sources"]]
        return {**values, "stale_index_sources": refs}
    return values


def owner(catalog, row, kind="model"):
    image = kind == "image"
    formats = catalog.get("supported_formats", {}).get(kind) or ["png" if image else "fbx"]
    revision = catalog.get("revision") or catalog.get("id")
    if not revision:
        revision = digest([str(catalog["root"]), catalog.get("files", {}), dependency(row)])
    return {
        "schema": PREVIEW_CACHE_SCHEMA, "library_id": catalog["library_id"], "engine": catalog.get("engine", ""),
        "profile": catalog.get("profile", ""), "kind": kind, "format": formats[0],
        "entry_ref": reference(row), "content_stamp": row.get("content_stamp", ""),
        # 当前 Unity 未证明完整的间接依赖闭包，按库代次保守失效。
        "revision": revision,
        "abi": abi(catalog, "image", "texture") if image else abi(catalog, "model", "texture", "material"),
    }


def file_record(path: Path) -> dict:
    info = path.lstat()
    if not stat.S_ISREG(info.st_mode) or _linked(info) or info.st_nlink != 1:
        raise ValueError("产物不是独立普通文件。")
    return _file_record(path.parent, path.name)


def manifest(folder: Path) -> dict:
    try:
        path = folder / MANIFEST
        if is_reparse(folder) or is_reparse(path) or path.stat().st_nlink != 1:
            return {}
        data = read_json(path)
        checksum = data.pop("checksum")
        identity = {k: v for k, v in data.items() if k != "artifacts"}
        if (data.get("schema") == PREVIEW_CACHE_SCHEMA and digest(identity) == folder.name
                and digest(data) == checksum and isinstance(data["abi"], dict)
                and isinstance(data["artifacts"], dict) and data["artifacts"]):
            return data
    except (OSError, ValueError, TypeError, KeyError, AttributeError, RecursionError):
        pass
    return {}


def valid_batch(folder: Path, name: str, key=None) -> bool:
    try:
        group = manifest(folder)["artifacts"][name]
        if key is not None and group["key"] != key:
            return False
        if name not in {row["path"] for row in group["files"]}:
            return False
        verify_files(folder, group["files"])
        return True
    except (KeyError, TypeError, ReaderProtocolError):
        return False


def publish(folder, output, names):
    """输出已在独立目录验证。目的端只准新增，或替换清单明确拥有的普通文件。"""
    data = manifest(folder)
    known = {row["path"] for group in data.get("artifacts", {}).values() for row in group["files"]}
    if not data and (folder / MANIFEST).exists():
        raise ValueError("缓存清单损坏，保留原目录。")
    replacements = []
    for name in dict.fromkeys(names):
        if Path(name).name != name or name in ("", ".", "..", MANIFEST):
            raise ValueError("产物清单包含非法成员。")
        path = folder / name
        try:
            info = path.lstat()
        except FileNotFoundError:
            pass
        else:
            if name not in known or _linked(info) or not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                raise ValueError("缓存目录存在未声明的同名文件，已保留原文件。")
        replacements.append((output / name, path))
    for source, target in replacements:
        source.replace(target)


def register(folder, identity, name, key, role, *, textures=(), companions=(), artifact=None):
    """Reader 已校验过原始输出；登记最终文件名及宿主生成的伴随文件。"""
    files = []
    for row in (artifact or {}).get("files", ()):
        if row["path"] == artifact.get("main") and role != "textures":
            row = {**row, "path": name}
        files.append(row)
    # 兼容没有 v2 帧的进程内调用方，只接受显式返回的成员。
    if any(Path(item).name != item or item in ("", ".", "..", MANIFEST)
           for item in (name, *companions, *textures)):
        raise ValueError("产物清单包含非法成员。")
    if not artifact:
        files.extend(file_record(folder / item) for item in textures)
    declared = {row["path"] for row in files}
    for item in (name, *companions):
        if item not in declared:
            files.append(file_record(folder / item))
    if any(Path(row["path"]).name != row["path"] or row["path"] == MANIFEST for row in files):
        raise ValueError("产物清单包含非法成员。")
    with _publish:
        groups = manifest(folder).get("artifacts", {})
        groups[name] = dict(key=key, role=role, textures=list(textures), files=files)
        pending = folder / f"{uuid4().hex}.pending"
        try:
            record = dict(identity, artifacts=groups)
            write_json(pending, dict(record, checksum=digest(record)))
            pending.replace(folder / MANIFEST)
        finally:
            pending.unlink(missing_ok=True)


def owned_files(folder, data, *, verify=False):
    """未知文件、链接、缺件、记录冲突均保留整组。回收时还要核对摘要。"""
    try:
        rows = {}
        for name, group in data["artifacts"].items():
            if not group["key"] or group["role"] not in ("model", "motion", "textures", "image"):
                return None
            if name not in {row["path"] for row in group["files"]}:
                return None
            for row in group["files"]:
                path = row["path"]
                if path in rows and rows[path] != row:
                    return None
                rows[path] = row
        files = []
        for path in folder.iterdir():
            info = path.lstat()
            if _linked(info) or not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                return None
            if path.name != MANIFEST and (path.name not in rows or rows[path.name]["size"] != info.st_size):
                return None
            files.append((path, info.st_size))
        if len(files) != len(rows) + 1:
            return None
        if verify:
            verify_files(folder, list(rows.values()))
        return files
    except (OSError, TypeError, KeyError, ReaderProtocolError):
        return None
