"""目录校验、索引快照和旧库兼容。"""

from __future__ import annotations

import json
import re
from contextlib import contextmanager
from pathlib import Path
from threading import RLock
from uuid import uuid4

from games import get_adapter
from games.unity_catalog import legacy_view
from games.mapping_store import clear_mapping_cache
from .catalog import CATALOG_SCHEMA, INDEX_SCHEMA, compatible
from .search_service import SearchService
from .thumb_store import ThumbStore
from .contracts import AssetEntity, LibrarySnapshot, read_json, stable_id, stamp, write_json
from .fs_utils import is_reparse


class IndexStore(SearchService, ThumbStore):
    def _library_io(self, library_id):
        # 只在取锁引用时持有全局锁。发布、删除、冷读和同库写入使用同一把可重入锁。
        with self._lock:
            return self._io_locks.setdefault(library_id, RLock())

    def _index_key(self, lib):
        path = self.bridge.library_catalog_dir(lib["id"]) / "catalog.json"
        try:
            source = tuple(stamp(path))
        except FileNotFoundError:
            source = None
        return self._snapshot_key(lib, source, get_adapter(lib.get("adapter", "")).effective_salt())

    @staticmethod
    def _snapshot_key(lib, source, salt):
        return (lib["id"], lib.get("path"), lib.get("catalog"), source, INDEX_SCHEMA, lib.get("adapter"), salt)

    def _sample_entity(self, root: Path) -> AssetEntity | None:
        if not root.is_dir():
            return None
        fbx_files = sorted(p for p in root.glob("*.fbx") if p.is_file())
        if not fbx_files:
            return None
        # 预览缓存目录里也可能有 anim_ 开头的纯轨道 FBX，不能当作静态模型。
        first = next((f for f in fbx_files if not f.stem.startswith("anim_")), fbx_files[0])
        models = {
            "default": {
                "id": "default",
                "name": first.stem,
                "label": "默认外观",
                "variant": "",
                "variant_key": "",
                "variant_label": "默认外观",
                "scene_key": "default",
                "scene_label": "常规",
                "is_weapon": False,
                "path": first,
            }
        }
        actions = {
            f.stem: {
                "id": f.stem,
                "name": f.stem,
                "label": f.stem,
                "variant": "",
                "group": self._adapter.classify_action(f.stem),
                "duration": None,
                "path": f,
            }
            for f in fbx_files
        }
        idle_id = next((f.stem for f in fbx_files if "idle" in f.stem.lower()), "")
        return AssetEntity(
            id="sample:local",
            section=self._adapter.default_section_id(),
            name=root.name,
            english_name=root.name,
            code=root.name,
            full_name=root.name,
            has_localized_name=False,
            version="本地样例",
            models=models,
            actions=actions,
            sample=root,
            thumb_key=f"sample_{stable_id(str(root))}",
            action_groups=self._adapter.action_groups(),
            idle_action_id=idle_id,
        )

    def _locate_catalog_paths(self, library_id: str, read_only=False) -> tuple[Path | None, Path | None]:
        if not library_id:
            return None, None
        lib_cat_dir = self.bridge.library_catalog_dir(library_id)
        backup = lib_cat_dir.with_name("catalog.previous")
        if not read_only and not lib_cat_dir.exists() and backup.is_dir() and not is_reparse(backup):
            backup.rename(lib_cat_dir)
        cat_file = lib_cat_dir / "catalog.json"
        if cat_file.is_file():
            return cat_file, lib_cat_dir / "library_index.json"
        return None, None

    @staticmethod
    def _resolve_catalog_adapter(catalog_meta: dict, active: dict | None):
        adapter_id = str(catalog_meta.get("adapter") or (active.get("adapter") if active else "") or "generic_unity")
        return get_adapter(adapter_id)

    @staticmethod
    def _extract_native_meta(raw_catalog: dict, library_id: str) -> dict:
        meta = {k: raw_catalog[k] for k in (
            "id", "root", "profile", "version", "scopes", "adapter", "catalog_schema", "built_by",
            "reader_abi", "supported_formats", "engine", "parent_revision", "previous_revisions",
            "sidecars", "revision", "scan_schema", "aliases",
        ) if k in raw_catalog}
        if raw_catalog.get("failed_sources"):
            meta["incomplete"] = True
        meta.setdefault("scan_schema", 0)
        meta.setdefault("revision", "")
        meta["library_id"] = library_id
        return meta

    def _current_reader(self, native):
        # 读取器缺失不妨碍离线浏览。私有 ABI 不匹配时不能沿用旧表。
        try:
            info = self.bridge.view_reader or self.bridge.reader_metadata()
        except (OSError, RuntimeError, ValueError):
            return native
        if native.get("catalog_schema") != CATALOG_SCHEMA:
            # 旧清单仍需重扫，但本次新生成的预览必须使用当前读取器的产物 ABI。
            return {**native, "reader_abi": info["reader_abi"], "supported_formats": info["supported_formats"]}
        if not compatible(native, info):
            return {**native, "needs_rescan": True}
        # needs_rescan 是针对当前内核的判断；切回兼容版本后不能沿用上一代的结论。
        current = {**native, "reader_abi": info["reader_abi"], "supported_formats": info["supported_formats"]}
        current.pop("needs_rescan", None)
        return current

    @staticmethod
    def _catalog_matches(active: dict, catalog: dict) -> bool:
        return (
            bool(catalog.get("root") and catalog.get("id"))
            and Path(catalog["root"]) == Path(active["path"])
            and catalog.get("adapter", active["adapter"]) == active["adapter"]
            and (not catalog.get("library_id") or catalog["library_id"] == active["id"])
            and (not active.get("catalog") or catalog["id"] == active["catalog"])
        )

    def _try_load_persisted_index(
        self,
        index_file: Path | None,
        catalog_file: Path | None,
        active: dict | None,
    ) -> tuple[dict, object, LibrarySnapshot] | None:
        if index_file is None or catalog_file is None or not index_file.is_file():
            return None
        try:
            cat_stamp = stamp(catalog_file)
            # 本项目写出的版本号在首字段，旧版不需要先反序列化整份索引。
            with index_file.open("rb") as stream:
                header = re.match(rb'\{"schema_version":(\d+),', stream.peek(64)[:64])
                if header and int(header[1]) != INDEX_SCHEMA:
                    return None
                payload = json.load(stream)
            if int(payload.get("schema_version", 0)) != INDEX_SCHEMA:
                return None
            if payload.get("source_stamp") != cat_stamp:
                return None
            adapter = get_adapter(str(payload.get("adapter_id") or ""))
            if payload.get("adapter_salt") != adapter.effective_salt():
                return None
            if active and active.get("adapter") and active["adapter"] != "generic_unity" and adapter.id != active["adapter"]:
                return None
            native_meta = payload.get("native_meta")
            if (not isinstance(native_meta, dict) or native_meta.get("catalog_schema") != CATALOG_SCHEMA
                    or not native_meta.get("id") or not native_meta.get("root")):
                return None
            if active and not self._catalog_matches(active, native_meta):
                return None
            if active and active.get("id"):
                native_meta["library_id"] = active["id"]
            native_meta = self._current_reader(native_meta)
            snap = LibrarySnapshot.from_index_dict(payload.get("snapshot") or {}, native=native_meta)
            if active:
                snap.index_key = self._snapshot_key(active, tuple(cat_stamp), payload["adapter_salt"])
            return native_meta, adapter, snap
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            return None

    def _save_persisted_index(
        self,
        index_file: Path | None,
        catalog_file: Path | None,
        native_meta: dict,
        adapter,
        snap: LibrarySnapshot,
        salt: str,
    ) -> None:
        if index_file is None or catalog_file is None or not catalog_file.is_file():
            return
        index_file.parent.mkdir(parents=True, exist_ok=True)
        with self._publish_views(index_file, catalog_file, native_meta, adapter, snap, salt):
            pass

    @contextmanager
    def _publish_views(self, index_file, catalog_file, native_meta, adapter, snap, salt):
        nonce = uuid4().hex
        temp = index_file.with_suffix(f".{nonce}.pending")
        cards = index_file.with_name("cards.json")
        card_temp = cards.with_suffix(f".{nonce}.pending")
        saved = []
        try:
            write_json(temp, {
                "schema_version": INDEX_SCHEMA,
                "source_stamp": stamp(catalog_file),
                "adapter_id": adapter.id,
                "adapter_salt": salt,
                "native_meta": native_meta,
                "snapshot": snap.to_index_dict(),
            })
            self._save_card_index(card_temp, catalog_file, temp, native_meta, adapter, snap, salt)
            try:
                for pending, target in ((temp, index_file), (card_temp, cards)):
                    backup = target.with_suffix(f".{nonce}.rollback")
                    if target.is_file():
                        target.replace(backup)
                    saved.append((target, backup))
                    pending.replace(target)
                yield
            except BaseException:
                for target, backup in reversed(saved):
                    if backup.exists():
                        backup.replace(target)
                    else:
                        target.unlink(missing_ok=True)
                raise
            for _, backup in saved:
                backup.unlink(missing_ok=True)
        finally:
            temp.unlink(missing_ok=True)
            card_temp.unlink(missing_ok=True)

    def _load_snapshot(self, active: dict | None, staged: Path | None = None, *, read_only=False):
        """只准备候选快照，不修改正在使用的游戏库。"""
        if not active:
            return None, get_adapter(""), LibrarySnapshot()
        with self._library_io(active["id"]):
            return self._read_snapshot(active, staged, read_only)

    def _read_snapshot(self, active, staged, read_only):
        lib_id = active["id"]
        if staged:
            catalog_file, index_file = staged / "catalog.json", staged / "library_index.json"
        else:
            catalog_file, index_file = self._locate_catalog_paths(lib_id, read_only)
            persisted = self._try_load_persisted_index(index_file, catalog_file, active)
            if persisted is not None:
                return persisted
        source = tuple(stamp(catalog_file)) if catalog_file else None
        raw = read_json(catalog_file) if staged else self.bridge.load_catalog(lib_id)
        if not raw or not self._catalog_matches(active, raw):
            return None, get_adapter(active["adapter"]), LibrarySnapshot()
        adapter = self._resolve_catalog_adapter(raw, active)
        if raw.get("catalog_schema") not in (None, CATALOG_SCHEMA):
            raise ValueError("资源清单版本不受支持。")
        native = self._current_reader(self._extract_native_meta(raw, lib_id))
        if "catalog_schema" not in raw:
            native["legacy_files"] = self.bridge.legacy_stamps(native)
            raw = legacy_view(raw)
        elif (raw["engine"] != adapter.engine or raw["adapter_id"] != adapter.id
              or raw["catalog_id"] != native["id"]):
            raise ValueError("资源清单与游戏库不匹配。")
        snap, salt = self._group_snapshot(raw, native, adapter, catalog_file, source)
        snap.index_key = self._snapshot_key(active, source, salt)
        try:
            if not read_only and native.get("catalog_schema") == CATALOG_SCHEMA:
                self._save_persisted_index(index_file, catalog_file, native, adapter, snap, salt)
        except OSError:
            # 已有库在只读时仍可浏览，新扫描必须完整落盘后才能提交。
            if staged:
                raise
        return native, adapter, snap

    @staticmethod
    def _group_snapshot(raw, native, adapter, catalog_file, source):
        # 映射指纹与分组必须来自同一版本；不能把 1.5 秒内的旧名称写入新快照。
        salt = adapter.effective_salt()
        clear_mapping_cache()
        snap = adapter.build_library(raw)
        if salt != adapter.effective_salt() or (source and tuple(stamp(catalog_file)) != source):
            raise RuntimeError("分组期间清单或映射表已变化，请重新加载游戏库。")
        for entity in snap.entities.values():
            entity.native = native
        return snap, salt

    def stage_views(self, adapter, raw, folder):
        """低层扫描直接发布也必须有完整的同代读模型。"""
        path = folder / "catalog.json"
        native = self._extract_native_meta(raw, raw["library_id"])
        snap, salt = self._group_snapshot(raw, native, adapter, path, tuple(stamp(path)))
        self._save_persisted_index(folder / "library_index.json", path, native, adapter, snap, salt)

    @contextmanager
    def _sync_views(self, target, loaded, staged):
        native, adapter, snap = loaded
        if staged or native.get("catalog_schema") != CATALOG_SCHEMA:
            yield
            return
        if snap.index_key != self._index_key(target):
            raise RuntimeError("分组期间清单或映射发生变化。")
        if self._load_card_index(target, snap.index_key) is not None:
            yield
            return
        folder = self.bridge.library_catalog_dir(target["id"])
        with self._publish_views(folder / "library_index.json", folder / "catalog.json",
                                 native, adapter, snap, snap.index_key[-1]):
            yield

    def _install_snapshot(self, loaded) -> None:
        self._catalog, self._adapter, snap = loaded
        self._invalidate_projections()
        self._active_key = snap.index_key
        self._last_preview = None
        self._thumb_meta = self._load_thumb_meta()
        self._entities = snap.entities
        self._sections = snap.sections
        self._media_by_id = snap.media_by_id
        if self.fixture_sample:
            sample = self._sample_entity(self.fixture_sample)
            if sample:
                self._entities[sample.id] = sample
                self._sections.setdefault(sample.section, []).insert(0, sample)
