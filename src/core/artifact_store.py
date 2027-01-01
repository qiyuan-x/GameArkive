"""预览产物按读取器声明登记，缺少归属或完整性证据时不复用、不回收。"""

from __future__ import annotations

import stat
import tempfile
from contextlib import ExitStack
from pathlib import Path
from threading import RLock

from .catalog import digest, file_record as _file_record
from .contracts import read_json, write_json
from .fs_utils import _linked, is_reparse
from .reader_protocol import ReaderProtocolError, checked_stamps, verify_files
from .unity_selftest import FORMATS


PREVIEW_CACHE_SCHEMA = "v5"
MANIFEST = ".artifacts.json"
# 成员清单、补图终态与授权必须看到同一批次。读取快照时会嵌套查询清单。
publication_lock = RLock()


def supported_formats(catalog):
    # 未带能力字段的旧 Unity 调用方仍使用既有契约。显式声明缺失某类操作时不得回退。
    if "supported_formats" not in catalog and "catalog_schema" not in catalog and catalog.get("engine", "unity") == "unity":
        return FORMATS
    return catalog.get("supported_formats") or {}


def select_format(formats, kind, requested=None, *, export=False):
    """按操作协商。export 是额外交付限制，不能单独授权 model 或 motion。"""
    known = {"model": ("fbx", "glb"), "motion": ("fbx-animation" if export else "grm1",),
             "textures": ("png",), "image": ("png",)}
    for fmt in formats.get(kind, ()):
        if (fmt in known[kind] and (requested is None or requested == fmt)
                and (not export or fmt in formats.get("export", ()))):
            return fmt
    raise ValueError("当前内核不支持该操作或格式。")


def reference(row):
    return row.get("entry_ref") or row.get("id", "")


def dependency(row):
    # 老的未分配条目 ID 的附加轨只比较指纹，不把原始字段带入宿主清单。
    return [reference(row), row.get("content_stamp") or digest({k: str(v) for k, v in row.items()})] if row else None


def abi(catalog, *names):
    versions = catalog.get("reader_abi", {})
    result = {name: versions.get(name) for name in names}
    # SR 同代换表也可能改变主体网格。模型、补图、封面共用已有索引凭据，不重读包体。
    if "material" in names and catalog.get("engine", "unity") == "unity" and catalog.get("profile") == "SR":
        sources = catalog.get("legacy_files") or catalog.get("sidecars")
        if sources:
            result["material_sources"] = digest(sources)
    return result


def diagnostics(catalog, model, result, missing=()):
    values = result.get("diagnostics")
    if not isinstance(values, dict):
        values = {}
    if "entry_ref" in model and values.get("stale_index_sources"):
        refs = [digest((catalog["library_id"], source)) for source in values["stale_index_sources"]]
        values = {**values, "stale_index_sources": refs}
    if missing:
        refs = sorted(set(values.get("stale_index_sources", ())).union(missing))
        values = {**values, "stale_index_sources": refs, "missing_sources": values.get("missing_sources", 0) + len(missing)}
    return values


def owner(catalog, row, kind="model", *, missing=(), fmt=None):
    image = kind == "image"
    fmt = select_format(supported_formats(catalog), kind, fmt)
    revision = catalog.get("revision") or catalog.get("id")
    if not revision:
        revision = digest([str(catalog["root"]), catalog.get("files", {}), dependency(row)])
    return {
        **({"missing_dependencies": missing} if missing else {}),
        "schema": PREVIEW_CACHE_SCHEMA, "library_id": catalog["library_id"], "engine": catalog.get("engine", ""),
        "profile": catalog.get("profile", ""), "kind": kind, "format": fmt,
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
    with publication_lock:
        return _manifest(folder)


def _manifest(folder: Path) -> dict:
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


def batch(output, name, key, role, *, textures=(), companions=(), shared=(), artifact=None):
    """在独立输出目录准备一个完整批次，不从正式目录补齐缺件。"""
    if any(Path(item).name != item or item in ("", ".", "..", MANIFEST)
           for item in (name, *companions, *textures)):
        raise ValueError("产物清单包含非法成员。")
    files = list(artifact["files"]) if artifact else []
    if not artifact:
        files.extend(file_record(output / item) for item in textures)
    declared = {row["path"] for row in files}
    if artifact and role != "textures" and (artifact["main"] != name or name not in declared):
        raise ValueError("读取器未声明指定主文件。")
    if (not set(textures) <= declared or declared.intersection(companions)
            or name in textures or any(t.casefold() == ".full_textures" for t in textures)):
        raise ValueError("产物清单与伴随文件不符。")
    for item in (name, *companions):
        if item not in declared:
            files.append(file_record(output / item))
    if any(Path(row["path"]).name != row["path"] or row["path"].casefold() == MANIFEST for row in files):
        raise ValueError("产物清单包含非法成员。")
    verify_files(output, files)
    return output, name, dict(key=key, role=role, textures=list(textures), shared=list(shared), files=files)


def publish(folder, identity, *batches, discard=()):
    """只在目标检查、替换与最后登记清单时串行，失败逆序恢复。"""
    if digest(identity) != folder.name:
        raise ValueError("缓存归属不一致。")
    sources, incoming = {}, {}
    with tempfile.TemporaryDirectory(dir=folder) as tmp, publication_lock:
        backup = Path(tmp)
        groups = _manifest(folder).get("artifacts", {})
        known = {row["path"]: row for group in groups.values() for row in group["files"]}
        old_textures = {item for group in groups.values() for item in group["textures"]}
        new_textures = {item for _, _, group in batches for item in group["textures"]}
        for name in discard:
            groups.pop(name, None)
        for output, name, new in batches:
            # 只有同类贴图或显式共享的伴随文件允许跨批次重名。
            records = {row["path"]: row for row in new["files"]}
            for other, group in groups.items():
                if name == other:
                    continue
                overlap = records.keys() & {row["path"] for row in group["files"]}
                for field in ("textures", "shared"):
                    overlap -= set(group.get(field, ())) & set(new[field])
                if overlap:
                    raise ValueError("产物与其他批次的独占文件重名。")
            groups[name] = new
            incoming.update(records)
            sources.update({item: output / item for item in records})
        # 同一模型的材质、动作批次可共享贴图和表情表。共享成员只有一份实际内容。
        for group in groups.values():
            group["files"] = [incoming.get(row["path"], row) for row in group["files"]]
        keep = {row["path"] for group in groups.values() for row in group["files"]}
        retired = known.keys() - keep
        names = [*incoming, *sorted(retired), MANIFEST]
        if (len({name.casefold() for name in names}) != len(names)
                or any(Path(name).name != name for name in names)):
            raise ValueError("产物清单包含重复或非法成员。")
        stamps = checked_stamps(folder, [{"path": name} for name in names])
        unchanged = set()
        for name, info in zip(names, stamps):
            if info is None:
                continue
            if not known or (name != MANIFEST and name not in known):
                raise ValueError("缓存目录存在未声明的同名文件，已保留原文件。")
            if name in retired:
                verify_files(folder, [known[name]])
            # 补图、不同动作和导出可能重复写同一张图。只复用已登记且磁盘内容仍匹配的贴图，
            # 避免无意义的替换使已签发的文件身份失效。主文件和终态仍按原规则提交。
            elif (name in old_textures and name in new_textures and known[name] == incoming[name]
                  and file_record(folder / name) == incoming[name]):
                unchanged.add(name)

        record = dict(identity, artifacts=groups)
        pending = backup / "manifest.pending"
        write_json(pending, dict(record, checksum=digest(record)))
        with ExitStack() as rollback:
            for i, (name, info) in enumerate(zip(names, stamps)):
                if name in unchanged:
                    continue
                target = folder / name
                if info is not None:
                    saved = backup / str(i)
                    target.replace(saved)
                    rollback.callback(saved.replace, target)
                if name not in retired:
                    source = pending if name == MANIFEST else sources[name]
                    source.replace(target)
                    if info is None:
                        rollback.callback(target.unlink, missing_ok=True)
            rollback.pop_all()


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
