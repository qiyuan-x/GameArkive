"""Unity 新旧清单边界。仅此处读写私有定位；分组只使用优先级和逻辑引用。"""

from __future__ import annotations

from pathlib import Path

from core.catalog import digest, file_record, finalize, source_stamps, write_candidate
from core.contracts import read_json, write_json
from core.reader_protocol import verify_files


KINDS = {"GameObject": "model", "AnimationClip": "motion", "Sprite": "image", "Texture2D": "image"}
HINTS = ("width", "height", "duration", "tracks", "core_bones", "frames", "mesh_keys",
         "needs_mesh", "mesh_status", "comps")
LOCATORS = "reader/locators.json"
MAP = "reader/Maps/catalog.bin"


def source_order(row):
    if "priority" in row:
        return (row["priority"],)
    source = row.get("source", "").replace("\\", "/")
    return ("Persistent/" not in source, source, int(row.get("offset", -1)),
            row.get("cab", ""), str(row.get("path_id", "")), row.get("id", ""))


def is_patch(row):
    return row["patch"] if "patch" in row else "Persistent/" in row.get("source", "")


def group_ref(row):
    return row.get("group_ref") or (row["source"], row.get("cab", ""))


def mesh_group(row):
    return row.get("group_ref") or (row["source"], int(row["offset"]))


def mesh_groups(catalog):
    return catalog.get("mesh_groups", catalog.get("aux_cabs")) or {}


def track_ref(row):
    if "entry_ref" in row:
        return {k: row[k] for k in ("entry_ref", "content_stamp")}
    return {k: row[k] for k in ("source", "cab", "path_id", "offset") if k in row}


def _decimal(value):
    if type(value) not in (str, int) or not -(2**63) <= int(value) < 2**63:
        raise ValueError("无效的 Unity Int64 定位。")
    return str(int(value))


def _location(item):
    return dict(source=item["source"], cab=item.get("cab") or "", offset=_decimal(item.get("offset", -1)))


def _convert(raw):
    library = raw["library_id"]
    files = raw.get("files", {})
    locators, groups, aux, entries = {}, {}, {}, []
    for priority, item in enumerate(sorted(raw["entries"], key=source_order)):
        ref = item["id"]
        loc = _location(item)
        loc["path_id"] = _decimal(item["path_id"])
        unit = digest((library, loc["source"]))
        locator = digest(("asset", library, ref))
        hints = {k: item[k] for k in HINTS if k in item}
        hints.update(native_type=item["kind"], patch=is_patch(item), group_ref=digest(group_ref(item)))
        stamp = digest((unit, files.get(loc["source"]), ref, loc))
        entries.append(dict(id=ref, name=item["name"], kind=KINDS.get(item["kind"], "unknown"),
                            scope=item.get("scope", "default"), unit_ref=unit, locator_ref=locator,
                            content_stamp=stamp, priority=priority, hints=hints, refs=[], quality="ok"))
        locators[locator] = loc

    # 旧网格关系有多组共用同一位置。按原排序去重，不把 CAB/偏移放进游戏分组。
    for key, values in sorted(raw.get("aux_cabs", {}).items()):
        refs = []
        for item in values:
            loc = _location(item)
            loc["rank"] = item.get("rank", 1)
            ref = digest(("aux", library, loc))
            locators[ref] = loc
            refs.append(ref)
        aux[key] = sorted(refs)
    ranks = {ref: i for i, ref in enumerate(sorted({r for refs in aux.values() for r in refs},
                                                   key=lambda r: (source_order(locators[r]), r)))}
    for key, refs in aux.items():
        groups[key] = [{"ref": ref, "priority": ranks[ref], "rank": locators[ref]["rank"],
                        "group_ref": digest((locators[ref]["source"], locators[ref]["offset"]))} for ref in refs]
    return entries, groups, {"library_id": library, "locators": locators, "aux_cabs": aux}


def write_catalog(raw, staged: Path, *, built_by, reader_abi, supported_formats=None) -> dict:
    entries, groups, private = _convert(raw)
    meta = {k: raw[k] for k in ("id", "library_id", "root", "adapter", "profile", "version", "scopes",
                                "rules_id", "mesh_schema", "previous_revisions", "aliases") if k in raw}
    meta.update(engine="unity", built_by=built_by, reader_abi=reader_abi, supported_formats=supported_formats or {},
                scan_schema=raw.get("scan_schema", 0))
    outcomes = {s["source"]: s for s in raw.get("source_states", [])}
    failed = sorted(raw.get("failed_sources", []))
    (staged / "reader").mkdir()
    (staged / "Maps").rename(staged / "reader/Maps")
    write_json(staged / LOCATORS, private)
    catalog = finalize(meta, raw["files"], outcomes, entries, [file_record(staged, p) for p in (LOCATORS, MAP)],
                       diagnostics=[{"code": "SOURCE_INCOMPLETE", "ref": digest((meta["library_id"], s))}
                                    for s in failed], mesh_groups=groups, failed_sources=failed)
    write_candidate(staged, catalog)
    return catalog


def read_private(folder, catalog):
    if {row["path"] for row in catalog["sidecars"]} != {LOCATORS, MAP}:
        raise ValueError("Unity 私有索引不完整。")
    verify_files(folder, catalog["sidecars"])
    table = read_json(folder / LOCATORS)
    if table["library_id"] != catalog["library_id"]:
        raise ValueError("Unity 定位表不属于当前库。")
    return table


def scan_input(folder, catalog):
    """仅 Unity 增量扫描需要还原物理记录。"""
    if catalog.get("catalog_schema") != 3:
        return catalog
    private = read_private(folder, catalog)
    locs = private["locators"]
    rows = []
    for entry in catalog["entries"]:
        hints = entry["hints"]
        rows.append(dict(id=entry["id"], kind=hints["native_type"], name=entry["name"], scope=entry["scope"],
                         **{k: hints[k] for k in HINTS if k in hints}, **locs[entry["locator_ref"]]))
    aux = {key: [locs[ref] for ref in refs] for key, refs in private["aux_cabs"].items()}
    states = [dict(source=g["members"][0]["relative"], status=catalog["units"][g["set_id"]]["status"])
              for g in catalog["container_sets"]]
    return {**catalog, "entries": rows, "files": source_stamps(catalog), "aux_cabs": aux, "source_states": states}


def legacy_view(raw):
    # 旧库不会落盘，也不提升其扫描覆盖声明。
    entries, groups, _ = _convert(raw)
    return {"id": raw["id"], "version": raw.get("version", ""), "profile": raw.get("profile", ""),
            "entries": entries, "mesh_groups": groups}


def business_rows(catalog):
    for entry in catalog["entries"]:
        if "locator_ref" not in entry:
            yield entry
            continue
        hints = entry["hints"]
        yield {**hints, "id": entry["id"], "entry_ref": entry["id"], "kind": hints["native_type"],
               "name": entry["name"], "scope": entry["scope"], "priority": entry["priority"],
               "content_stamp": entry["content_stamp"]}
