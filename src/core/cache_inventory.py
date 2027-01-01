"""只回收归属、完整性和失效状态均可证明的产物。"""

import os
import stat
from pathlib import Path

from . import artifact_store as store
from .catalog import CATALOG_SCHEMA
from .fs_utils import _linked, is_reparse


def _entries(folder):
    try:
        if is_reparse(folder):
            return
        with os.scandir(folder) as listing:
            for entry in listing:
                info = entry.stat(follow_symlinks=False)
                if not _linked(info):
                    yield entry, info
    except FileNotFoundError:
        return


class CacheInventory:
    def _cache_candidates(self, lib, view):
        lid = lib["id"]
        catalog = view.catalog
        current = catalog.get("revision")
        if not current or catalog.get("library_id") != lid:
            return
        history = set(catalog.get("previous_revisions", ())) - {current}
        retained = set(catalog.get("retained_revisions", ()))
        retained.add(catalog.get("parent_revision"))
        # 离线快照仍可浏览，但旧表里的 ABI 或缺失的定位凭据不能证明同代产物失效。
        reader = self.bridge.view_reader
        if "legacy_files" in catalog and not self.bridge.legacy_ready(catalog):
            retained.add(current)
        elif catalog.get("catalog_schema") == CATALOG_SCHEMA and (
                not reader or catalog.get("needs_rescan") or catalog.get("reader_abi") != reader["reader_abi"]):
            retained.add(current)
        thumbs = self.bridge.library_thumbs_dir(lid)
        meta = self._load_thumb_meta(lid)
        saved = list(meta.items())
        if isinstance(meta.get("_history"), dict):
            saved.extend((r.get("thumb_key"), r) for r in meta["_history"].values() if isinstance(r, dict))
        for key, record in saved:
            if not isinstance(record, dict) or record.get("library_id") != lid:
                continue
            path = self._owned_thumb(thumbs, key, record)
            revision = record.get("revision")
            if path and (revision == current or revision in history):
                expected = view.fingerprints.get(key)
                stale = revision in history or (expected and any(record.get(k) != v for k, v in expected.items()))
                yield bool(stale and revision not in retained), path, [(path, path.stat().st_size)]

        for entry, info in _entries(self.bridge.library_preview_dir(lid)):
            if not stat.S_ISDIR(info.st_mode):
                continue
            folder = Path(entry.path)
            data = store.manifest(folder)
            revision = data.get("revision")
            if (data.get("library_id") != lid or data.get("kind") not in ("image", "model", "motion")
                    or revision != current and revision not in history):
                continue
            # 旧 v4 目录、未声明文件、链接、未知代次都不是回收证据。
            files = store.owned_files(folder, data)
            if files:
                abi = data["abi"]
                obsolete = revision in history or abi != store.abi(catalog, *abi)
                yield obsolete and revision not in retained, folder, files

    def _cache_inventory(self, library_id=None, *, prune=False):
        generation, libs = self._search_libraries()
        if library_id is not None and not any(lib["id"] == library_id for lib in libs):
            raise ValueError("未找到目标游戏库。")
        active = stale = 0
        for lib in libs:
            if library_id is not None and lib["id"] != library_id:
                continue
            with self._library_io(lib["id"]):
                try:
                    view = self._projection(lib, generation)
                    if not view:
                        continue
                    with self._lock:
                        active_catalog = self._catalog
                    if (active_catalog and active_catalog.get("library_id") == lib["id"]
                            and active_catalog.get("revision") != view.catalog.get("revision")):
                        continue
                    with self.bridge._tex_cond:
                        busy = self.bridge._tex_queued_keys | {self.bridge._tex_active_key}
                    for historical, path, files in self._cache_candidates(lib, view):
                        size = sum(length for _, length in files)
                        if not historical:
                            active += size
                        elif str(path) not in busy:
                            stale += self._delete_candidate(path, files) if prune else size
                except (OSError, ValueError, KeyError, TypeError, RuntimeError):
                    if prune:
                        raise
                    # 占用仍计入总量；损坏或缺失的库不推测失效键。
        return active, stale

    def _delete_candidate(self, path, files):
        if self.bridge.forget_folder(path) is False:
            return 0
        removed = 0
        try:
            if is_reparse(path.parent) or is_reparse(path):
                return 0
            if path.is_dir():
                confirmed = store.owned_files(path, store.manifest(path), verify=True)
                if not confirmed or set(confirmed) != set(files):
                    return 0
            for file, size in sorted(files, key=lambda pair: pair[0].name == store.MANIFEST):
                if is_reparse(file) or file.stat().st_nlink != 1:
                    break
                file.unlink()
                removed += size
            if path.is_dir():
                path.rmdir()
        except OSError:
            # 文件可能正被其他程序打开，保留到下次再处理。
            pass
        return removed

    def cache_usage(self) -> dict:
        total = self.bridge.cache_bytes()
        active, stale = self._cache_inventory()
        return {"bytes": total, "total_bytes": total, "active_bytes": active,
                "reclaimable_bytes": stale, "webview_bytes": self.bridge.webview_bytes()}

    def prune_stale_cache(self, library_id=None) -> dict:
        with self._library_change(), self._asset_lock:
            _, removed = self._cache_inventory(library_id, prune=True)
        return {**self.cache_usage(), "removed_bytes": removed}
