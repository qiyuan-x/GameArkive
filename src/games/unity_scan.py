"""Unity 增量合并：只提交确认成功的源，保留失败源的条目、依赖和源戳。"""

from collections import Counter

from core.contracts import read_json, stable_id
from .unity_catalog import MAP, _decimal, scan_input, write_catalog


MESH_SCHEMA = 1
SCAN_SCHEMA = 2


def delta_inputs(folder, temp, removed):
    listing = temp / "removed.txt"
    listing.write_text("\n".join(removed), "utf-8")
    return folder / MAP, listing


def _scan_outcomes(raw: dict, requested: list[str]) -> tuple[dict, set[str]]:
    rows = raw.get("source_states")
    if not isinstance(rows, list):
        raise RuntimeError("SOURCE_INCOMPLETE: 缺少逐源状态，请重新编译 Bridge。")
    counts = Counter(item["Source"].replace("\\", "/") for item in raw.get("AssetEntries", []))
    outcomes = {}
    failed = set()
    for row in rows:
        source = row["source"].replace("\\", "/")
        status = row["status"]
        if source in outcomes:
            raise RuntimeError(f"SOURCE_INCOMPLETE: 重复的资源包状态：{source}")
        row["source"] = source
        outcomes[source] = row
        if status in ("failed", "partial"):
            failed.add(source)
        elif (status != ("ok" if counts[source] else "ok_empty") or row.get("error")
              or row.get("serialized_files", 0) <= 0 or row.get("matched") != counts[source]):
            raise RuntimeError(f"SOURCE_INCOMPLETE: 资源包解析状态不一致：{source}")
    reported = {s.replace("\\", "/") for s in raw.get("FailedSources", [])}
    if outcomes.keys() != set(requested) or not reported.issubset(failed) or not counts.keys() <= outcomes.keys():
        raise RuntimeError("SOURCE_INCOMPLETE: 扫描状态与请求或失败清单不一致。")
    return outcomes, failed


def merge_candidate(adapter, meta, states, candidate, cached, folder, temp, ready, scan,
                    use_incremental, to_scan_rel, removed_rel, check_cancelled):
    uid = meta["id"]
    raw_data = read_json(temp / "catalog.json")
    cached = scan_input(folder, cached) if cached else None
    prior = cached or candidate
    aliases = dict(prior.get("aliases", {})) if prior else {}
    old_keys = {}
    legacy = prior and "catalog_schema" not in prior
    if cached or legacy:
        for row in prior["entries"]:
            identity = (row["source"], row.get("cab", ""), str(row["path_id"]), row["kind"])
            if identity in old_keys and old_keys[identity] != row["id"]:
                raise ValueError("SOURCE_INCOMPLETE: 旧身份对应多个对象。")
            old_keys[identity] = row["id"]
    if legacy:
        # 更早的四元组没有 CAB。只有新扫描恰好命中一个候选时才能继承旧 ID。
        missing = {(src, pid, kind): key for (src, cab, pid, kind), key in old_keys.items() if not cab}
        rebound = set()
        for row in raw_data.get("AssetEntries", ()):
            identity = (row["Source"].replace("\\", "/"), str(row["PathID"]), row["Type"])
            if identity in missing:
                if identity in rebound:
                    raise ValueError("SOURCE_INCOMPLETE: 旧条目缺少唯一的定位。")
                rebound.add(identity)
                source, pid, kind = identity
                old_keys[source, row.get("Cab") or "", pid, kind] = missing[identity]
    if raw_data.get("MeshSchema") != MESH_SCHEMA or raw_data.get("ScanSchema") != SCAN_SCHEMA:
        raise RuntimeError("读取器版本不匹配，请重新编译 Bridge 后更新游戏库。")
    outcomes, failed = _scan_outcomes(raw_data, to_scan_rel)
    if scan is not None:
        status = "ok" if not failed else "failed" if len(failed) == len(to_scan_rel) else "partial"
        if scan["status"] != status or sorted(scan["failed_sources"]) != sorted(failed):
            raise RuntimeError("SOURCE_INCOMPLETE: 读取器终态与候选索引不一致。")
    complete = outcomes.keys() - failed
    if failed and (len(failed) == len(to_scan_rel) or (candidate is not None and not use_incremental)):
        raise RuntimeError(f"{len(failed)} 个资源包无法读取，原索引未改动：{min(failed)}")
    for source in failed:
        if cached and source in cached["files"]:
            states[source] = cached["files"][source]
        else:
            states.pop(source, None)

    entries: dict[str, dict] = {}
    aux_cabs: dict[str, list[dict]] = {}

    if use_incremental and cached is not None:
        dirty = complete.union(removed_rel)
        for row in cached.get("source_states", []):
            if row["source"] in states:
                outcomes.setdefault(row["source"], row)
        for old_item in cached.get("entries", []):
            if old_item.get("source") not in dirty:
                entries[old_item["id"]] = old_item
        for aux_key, cab_list in cached.get("aux_cabs", {}).items():
            kept = [c for c in cab_list if c.get("source") not in dirty]
            if kept:
                aux_cabs[aux_key] = kept

    for pos, item in enumerate(raw_data.get("AssetEntries", [])):
        if pos % 1024 == 0:
            check_cancelled()
        rel_src = str(item["Source"]).replace("\\", "/")
        if rel_src not in complete:
            continue
        name = item.get("Name")
        if not name:
            continue
        kind = item["Type"]
        scope = item.get("Scope", "default")
        path_id = _decimal(item["PathID"])
        if not adapter.accept_scanned_entry(name, kind, scope):
            continue
        cab = item.get("Cab") or ""
        identity = (rel_src, cab, path_id, kind)
        canonical = stable_id((uid, *identity))
        key = old_keys.get(identity, aliases.get(canonical, canonical))
        if key != canonical:
            aliases[canonical] = key
        if key in entries or canonical in aliases and aliases[canonical] != key:
            raise ValueError("SOURCE_INCOMPLETE: 同一个对象身份出现多次。")
        entries[key] = {
            "id": key,
            "source": rel_src,
            "kind": kind,
            "scope": scope,
            "path_id": path_id,
            "name": name,
            "cab": cab,
            "offset": str(item.get("Offset", -1)),
            "comps": int(item.get("Comps", 0)),
        }
        if kind == "GameObject":
            entries[key]["mesh_status"] = item.get("MeshStatus", "unknown")
        if item.get("NeedsMesh"):
            entries[key]["needs_mesh"] = True
        if item.get("MeshKeys"):
            entries[key]["mesh_keys"] = item["MeshKeys"]
        if item.get("Width") and item.get("Height"):
            entries[key].update(width=int(item["Width"]), height=int(item["Height"]))
        if item.get("Duration") is not None:
            entries[key].update(
                duration=float(item["Duration"]),
                tracks=int(item.get("Tracks", 0)),
                core_bones=int(item.get("CoreBones", 0)),
                frames=int(item.get("Frames", 0)),
            )

    aux_seen = {
        k: {(c["source"], int(c["offset"])) for c in v}
        for k, v in aux_cabs.items()
    }
    for pos, aux in enumerate(raw_data.get("AuxCabs", [])):
        if pos % 1024 == 0:
            check_cancelled()
        raw_key = str(aux.get("Key", "")).strip()
        src = str(aux.get("Source", "")).replace("\\", "/")
        if not raw_key or src not in complete:
            continue
        off = str(aux.get("Offset", -1))
        location = (src, int(off))
        if location[1] < 0:
            continue
        cab_name = str(aux.get("Cab", "")).strip()
        rank = int(aux.get("Rank", 1))
        for k in adapter.expand_aux_keys(raw_key):
            seen_set = aux_seen.setdefault(k, set())
            if location not in seen_set:
                seen_set.add(location)
                aux_cabs.setdefault(k, []).append({"source": src, "offset": off, "cab": cab_name, "rank": rank})

    if not entries and candidate and candidate.get("entries"):
        raise RuntimeError("SOURCE_INCOMPLETE: 结果意外为空，保留原索引。")
    result = {
        **meta, "mesh_schema": MESH_SCHEMA, "source_states": list(outcomes.values()),
        "failed_sources": sorted(failed), "files": states, "entries": list(entries.values()),
        "aliases": {k: v for k, v in aliases.items() if v in entries}, "aux_cabs": aux_cabs,
    }
    (temp / "Maps").rename(ready / "Maps")
    return write_catalog(result, ready, built_by=meta["built_by"], reader_abi=meta["reader_abi"],
                         supported_formats=meta["supported_formats"])
