"""Catalog v3：逻辑条目、单元指纹和候选代校验。"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

from .contracts import write_json
from .reader_protocol import verify_files


CATALOG_SCHEMA = 3
INDEX_SCHEMA = 12
INDEX_ABI = ("index", "locator", "sidecar")
KINDS = {"model", "motion", "image", "material", "skeleton", "unknown"}


def digest(value) -> str:
    raw = json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:32]


def file_record(folder: Path, name: str) -> dict:
    path = folder / name
    with path.open("rb") as stream:
        checksum = hashlib.file_digest(stream, "sha256").hexdigest()
    return {"path": name, "size": path.stat().st_size, "sha256": checksum}


def reader_info(manifest) -> dict:
    return {
        "engine": manifest.engine,
        "built_by": {key: getattr(manifest, key) for key in (
            "kernel_id", "kernel_version", "upstream_version", "manifest_sha256")},
        "reader_abi": dict(manifest.reader_abi),
        "supported_formats": {k: list(v) for k, v in manifest.supported_formats.items()},
    }


def compatible(catalog, current):
    abi = catalog.get("reader_abi", {})
    return (catalog.get("engine") == current["engine"] and "index" in abi and "locator" in abi
            and all(abi.get(key) == current["reader_abi"].get(key) for key in INDEX_ABI))


def containers(meta, states, outcomes):
    """当前内核以单文件为提交单元。保留成员顺序，不读取包体。"""
    sets, units = [], {}
    for relative, (size, mtime) in sorted(states.items()):
        ref = digest((meta["library_id"], relative))
        member = dict(relative=relative, role="primary", size=size, mtime_ns=str(mtime),
                      index_digest=None, content_evidence="size+mtime_ns", order=0)
        group = dict(set_id=ref, engine=meta["engine"], profile=meta["profile"], policy_version=1,
                     members=[member], global_stamp="", registry_stamps=[], mapping_stamp="")
        group["fingerprint"] = digest(group)
        sets.append(group)
        status = outcomes.get(relative, {}).get("status", "unknown")
        units[ref] = dict(set_id=ref, seen=True, complete=status in ("ok", "ok_empty"), status=status,
                          content_stamp=group["fingerprint"], dependency_quality="unknown")
    return sets, units


def source_stamps(catalog):
    return {member["relative"]: [member["size"], int(member["mtime_ns"])]
            for group in catalog["container_sets"] for member in group["members"]}


def finalize(meta, states, outcomes, entries, sidecars, *, diagnostics, **extra):
    sets, units = containers(meta, states, outcomes)
    rows = []
    ids, locators = set(), set()
    for entry in entries:
        key, locator = entry["id"], entry["locator_ref"]
        if (not isinstance(key, str) or not key or key in ids or not isinstance(locator, str)
                or not locator or locator in locators or entry["kind"] not in KINDS
                or entry["unit_ref"] not in units or not entry["content_stamp"]):
            raise ValueError("SOURCE_INCOMPLETE: 条目身份重复、引用无效或定位不明确。")
        ids.add(key)
        locators.add(locator)
        rows.append(entry)
    rows.sort(key=lambda row: (row["priority"], row["id"]))
    # 新失败源不推进源戳，但仍在 outcomes 中，不能把其余空单元当成全库确认。
    if not rows and (not units or states.keys() != outcomes.keys()
                     or any(u["status"] != "ok_empty" for u in units.values())):
        raise RuntimeError("SOURCE_INCOMPLETE: 未发现任何资源，保留原索引。")
    result = {
        **meta, "catalog_schema": CATALOG_SCHEMA, "catalog_id": meta["id"], "adapter_id": meta["adapter"],
        "parent_revision": next(iter(meta.get("previous_revisions", [])), None),
        "selection_hash": meta.get("rules_id", ""), "container_sets": sets, "units": units,
        "entries": rows, "diagnostics": diagnostics, "sidecars": sidecars, **extra,
    }
    # 不把构建版本、历史、产物 ABI 或非确定性的二进制布局混入内容身份。
    result["revision"] = digest([
        meta["id"], meta["library_id"], meta["adapter"], meta["profile"], meta.get("version"),
        meta["scopes"], result["selection_hash"], [meta["reader_abi"].get(k) for k in INDEX_ABI],
        units, rows, diagnostics, extra,
    ])
    return result


def write_candidate(folder, catalog):
    verify_files(folder, catalog["sidecars"])
    write_json(folder / "catalog.json", catalog)


def standard_candidate(candidate, meta, states, folder, *, previous_nonempty: bool):
    """协议 v2 的非 Unity 读取器提交完整候选；不尝试合并其私有表。"""
    statuses = candidate["units"]
    if (not isinstance(statuses, dict) or statuses.keys() != states.keys()
            or any(s.get("status") not in ("ok", "ok_empty") for s in statuses.values())):
        raise RuntimeError("SOURCE_INCOMPLETE: 读取器未确认全部提交单元。")
    sets, units = containers(meta, states, statuses)
    refs = {group["members"][0]["relative"]: group["set_id"] for group in sets}
    entries = []
    for row in candidate["entries"]:
        source = row["unit_ref"]
        ref = refs[source]
        if statuses[source]["status"] != "ok":
            raise RuntimeError("SOURCE_INCOMPLETE: 空单元含条目。")
        entries.append(dict(id=row["id"], name=row["name"], kind=row["kind"], scope=row["scope"],
                            locator_ref=row["locator_ref"], unit_ref=ref, priority=row.get("priority", 0),
                            content_stamp=units[ref]["content_stamp"], hints=row.get("hints", {}),
                            refs=row.get("refs", []), quality=row.get("quality", "ok")))
    populated = {row["unit_ref"] for row in candidate["entries"]}
    if populated != {name for name, state in statuses.items() if state["status"] == "ok"}:
        raise RuntimeError("SOURCE_INCOMPLETE: 成功单元和条目不符。")
    if previous_nonempty and not entries:
        raise RuntimeError("SOURCE_INCOMPLETE: 结果意外为空，保留原索引。")
    table = candidate["locators"]
    if set(table) != {e["locator_ref"] for e in entries}:
        raise ValueError("读取器定位表与条目不符。")
    (folder / "reader").mkdir()
    write_json(folder / "reader/locators.json", {"library_id": meta["library_id"], "locators": table})
    result = finalize(meta, states, statuses, entries, [file_record(folder, "reader/locators.json")],
                      diagnostics=candidate.get("diagnostics", []), locator_stamp=digest(table))
    write_candidate(folder, result)
    return result
