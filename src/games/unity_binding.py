"""Unity 出口：定位、源戳、动作层、辅助网格及私有 Reader 参数。"""

from uuid import uuid4

from core.fs_utils import is_reparse
from core.contracts import read_json, scoped, stamp, write_json
from .unity_catalog import MAP, _convert, read_private


def legacy_binding(raw, library_id):
    rows, _, private = _convert({**raw, "library_id": library_id})
    return rows, private


def map_path(folder, catalog):
    return folder / (MAP if catalog.get("catalog_schema") == 3 else "Maps/catalog.bin")


def payload(root, raw, private, model, clip, aux_refs, operation, folder, expressions,
            main, action, base, extras):
    loc = private["locators"]
    aux = [loc[ref] for ref in aux_refs]
    if any("path_id" in row for row in aux):
        raise ValueError("无效网格引用。")
    return _payload(root, raw, loc[main], loc.get(action), loc.get(base), [loc[key] for key in extras],
                    aux, model, clip, operation, folder, expressions)


def legacy_payload(root, catalog, model, clip, aux, operation, folder, expressions):
    return _payload(root, catalog, model, clip, clip.get("base_clip") if clip else None,
                    clip.get("extra_clips", ()) if clip else (), aux, model, clip, operation, folder, expressions)


def _payload(root, catalog, main, action, base, extras, aux, model, clip, operation, folder, expressions):
    for row in (main, action, base, *extras):
        if row and stamp(scoped(root, row["source"])) != catalog["files"].get(row["source"]):
            raise RuntimeError("游戏文件已变化，请在库管理中重新扫描。")
    if operation == "image":
        return dict(source=main["source"], path_id=str(main["path_id"]),
                    offset=str(main.get("offset", -1)), cab=main.get("cab", ""))

    ordered = sorted(aux, key=lambda c: (int(c.get("rank", 1)), "Persistent/" not in c.get("source", "")))
    known = False
    if expressions:
        try:
            path = folder / ".motion_shapes.json"
            shapes = set() if is_reparse(path) else set(read_json(path)["cabs"])
        except (OSError, ValueError, KeyError, TypeError):
            shapes = set()
        needed = {}
        for entry in ordered:
            if entry.get("cab") in shapes:
                needed.setdefault(entry["cab"], entry)
        if needed:
            ordered = list(needed.values())
            known = True

    result = dict(aux_cabs=[dict(c, offset=str(c["offset"])) for c in ordered[:320]],
                  aux_truncated=len(ordered) > 320, skip_external_shaders=bool(model.get("skip_external_shaders")))
    for name, row in (("model", main), ("clip", action), ("base_clip", base)):
        if operation == "textures" and name != "model":
            continue
        result.update({name + "_source": row["source"] if row else "",
                       name + "_id": str(row["path_id"]) if row else "",
                       name + "_cab": row.get("cab", "") if row else "",
                       name + "_offset": str(row.get("offset", -1)) if row else "-1"})
    if operation != "textures":
        result.update(
            known_shapes=known, static_mesh=bool(model.get("static_mesh") and not clip),
            required_base_paths=model.get("core_body_paths", ()) if clip and clip.get("requires_base_clip") else (),
            extra_clips=[dict(source=e["source"], id=str(e["path_id"]), cab=e.get("cab", ""),
                              offset=str(e.get("offset", -1))) for e in extras],
        )
    return result


def save_shapes(folder, result):
    if result.get("shape_cabs"):
        path = folder / ".motion_shapes.json"
        pending = folder / f"{uuid4().hex}.pending"
        try:
            write_json(pending, {"cabs": result["shape_cabs"]})
            pending.replace(path)
        finally:
            pending.unlink(missing_ok=True)
        return path.name
    return None
