"""把逻辑请求绑定到一个已发布的库代；只缓存最近一份已核验的读取器状态。"""

from __future__ import annotations

from .catalog import compatible, source_stamps
from .contracts import read_json, scoped, stamp
from .reader_protocol import verify_files
from games import unity_binding


class ReaderBinding:
    _binding = None

    def _resolve_binding(self, native):
        folder = self.library_catalog_dir(native["library_id"])
        path = folder / "catalog.json"
        try:
            key = (folder, stamp(path), tuple((row["path"], stamp(scoped(folder, row["path"])))
                                              for row in native.get("sidecars", ())))
        except OSError as exc:
            raise RuntimeError("STALE_GENERATION: 资源清单或定位表已变化。") from exc
        binding = self._binding
        if not binding or binding[0] != key:
            raw = read_json(path)
            if raw.get("catalog_schema") == 3:
                if raw["engine"] == "unity":
                    private = unity_binding.read_private(folder, raw)
                else:
                    verify_files(folder, raw["sidecars"])
                    private = None
                rows = raw["entries"]
            else:
                rows, private = unity_binding.legacy_binding(raw, native["library_id"])
            entries = {row["id"]: row for row in rows}
            if len(entries) != len(rows):
                raise ValueError("资源身份不唯一。")
            if raw.get("catalog_schema") == 3:
                raw["files"] = source_stamps(raw)
                raw["members"] = {group["set_id"]: group["members"] for group in raw["container_sets"]}
            raw.pop("entries", None)
            binding = (key, raw, entries, private)
            self._binding = binding
        _, raw, entries, private = binding
        if (any(raw.get(k) != native.get(k) for k in ("id", "root", "profile", "engine", "catalog_schema"))
                or raw.get("revision", "") != native.get("revision", "")
                or raw.get("library_id", native["library_id"]) != native["library_id"]
                or raw.get("sidecars") != native.get("sidecars")):
            raise RuntimeError("STALE_GENERATION: 资源清单代次不匹配。")
        if raw.get("catalog_schema") == 3 and (
                not compatible(raw, native) or self.view_reader and not compatible(raw, self.view_reader)):
            raise RuntimeError("STALE_GENERATION: 定位 ABI 已变化，请更新游戏库。")
        return folder, raw, entries, private

    def prepare_export(self, catalog, model, clip=None, aux_refs=(), *, operation, folder, include_expressions=False):
        root = self.validate_game_root(catalog["root"])
        library = self.library_catalog_dir(catalog["library_id"])
        profile = catalog.get("profile") or "Normal"
        if catalog.get("catalog_schema") == 3 or "entry_ref" in model:
            library, raw, entries, private = self._resolve_binding(catalog)

            def resolve(item, kind):
                if not item:
                    return None
                row = entries.get(item.get("entry_ref"))
                if not row or row["kind"] != kind or row["content_stamp"] != item.get("content_stamp"):
                    raise RuntimeError("STALE_GENERATION: 资源引用与当前索引不匹配。")
                for member in raw.get("members", {}).get(row["unit_ref"], ()):
                    if stamp(scoped(root, member["relative"])) != [member["size"], int(member["mtime_ns"])]:
                        raise RuntimeError("STALE_SOURCE: 游戏文件已变化，请更新游戏库。")
                return row["locator_ref"]

            main = resolve(model, "image" if operation == "image" else "model")
            action = resolve(clip, "motion")
            base = resolve(clip.get("base_clip"), "motion") if clip else None
            extras = [resolve(item, "motion") for item in clip.get("extra_clips", ())] if clip else []
            if raw.get("engine", "unity") != "unity":
                return root, library / "catalog.json", profile, {}
            payload = unity_binding.payload(root, raw, private, model, clip, aux_refs, operation, folder,
                                            include_expressions, main, action, base, extras)
        else:
            # 旧 Python 调用方尚可能直接给出未持久化的 Unity 记录。
            payload = unity_binding.legacy_payload(root, catalog, model, clip, aux_refs, operation,
                                                   folder, include_expressions)
        return root, unity_binding.map_path(library, catalog), profile, payload

    save_shapes = staticmethod(unity_binding.save_shapes)
