"""把逻辑请求绑定到一个已发布的库代；只缓存最近一份已核验的读取器状态。"""

from __future__ import annotations

from .catalog import compatible, source_stamps
from .contracts import read_json, scoped, stamp
from .reader_protocol import HASH_MISMATCH, ReaderProtocolError, checked_stamps, verify_files
from games import unity_binding


class ReaderBinding:
    _binding = None
    _sidecar_check = None

    def sidecars_ready(self, native, *, update=False):
        """状态查询按文件身份和戳缓存摘要检查；显式更新始终复核，坏表不能参与增量。"""
        try:
            folder = self.library_catalog_dir(native["library_id"])
            files = native["sidecars"]
            stamps = checked_stamps(folder, files)
            key = (folder, native["revision"], files, stamps)
            known = self._sidecar_check
            if not update and known and known[0] == key:
                return known[1]
            valid = bool(files) and None not in stamps
            if valid:
                try:
                    verify_files(folder, files)
                except ReaderProtocolError as exc:
                    if exc.code != HASH_MISMATCH:
                        raise
                    valid = False
            self._sidecar_check = key, valid
            if not valid:
                self._binding = None
            return valid
        except (OSError, ValueError, KeyError, TypeError, ReaderProtocolError):
            if update:
                raise
            return False

    def _resolve_binding(self, native):
        folder = self.library_catalog_dir(native["library_id"])
        path = folder / "catalog.json"
        try:
            sidecars = checked_stamps(folder, native["sidecars"]) if native.get("catalog_schema") == 3 else ()
            if None in sidecars:
                raise RuntimeError("STALE_GENERATION: 缺少定位表，请更新游戏库。")
            key = (folder, stamp(path), sidecars)
        except OSError as exc:
            raise RuntimeError("STALE_GENERATION: 资源清单或定位表已变化。") from exc
        binding = self._binding
        if not binding or binding[0] != key:
            raw = read_json(path)
            if raw.get("catalog_schema") == 3:
                try:
                    if raw["engine"] == "unity":
                        private = unity_binding.read_private(folder, raw)
                    else:
                        verify_files(folder, raw["sidecars"])
                        private = None
                except (OSError, ValueError, ReaderProtocolError):
                    # 即便时间戳被还原，新发现的摘要错误也必须使状态缓存失效。
                    self._sidecar_check = None
                    raise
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
        if (self.view_reader and catalog.get("reader_abi")
                and catalog["reader_abi"] != self.view_reader["reader_abi"]):
            # 未经业务层重新绑定的旧快照不能给新内核的输出打上旧缓存键。
            raise RuntimeError("STALE_GENERATION: 读取 ABI 已变化，请刷新或更新游戏库。")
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
