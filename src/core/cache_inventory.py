"""只按可复算的历史键回收预览和封面；未知内容不参与删除。"""

import os
import re
import stat
from pathlib import Path

from .contracts import stable_id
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


def _model_files(folder):
    # 只处理平铺的产物。跳过含子目录、重定向、暂存文件或未知文件的整组。
    files = []
    with os.scandir(folder) as listing:
        for item in listing:
            info = item.stat(follow_symlinks=False)
            if (_linked(info) or not stat.S_ISREG(info.st_mode) or ".pending" in item.name
                    or not (item.name in (".full_textures", ".motion_shapes.json")
                            or item.name.endswith((".png", ".fbx", ".motion", ".textures.json")))):
                return None
            files.append((Path(item.path), info.st_size))
    return files


class CacheInventory:
    def _cache_candidates(self, lib, view):
        lid = lib["id"]
        current = view.catalog.get("revision")
        if not isinstance(current, str) or not re.fullmatch("[0-9a-f]{18}", current):
            return
        preview = self.bridge.library_preview_dir(lid)
        thumbs = self.bridge.library_thumbs_dir(lid)
        history = {rev for rev in view.catalog.get("previous_revisions", ())[:8]
                   if isinstance(rev, str) and re.fullmatch("[0-9a-f]{18}", rev)}
        for key, record in self._load_thumb_meta(lid).items():
            if key not in view.fingerprints or not isinstance(record, dict):
                continue
            revision = record.get("revision")
            if (not isinstance(revision, str) or not re.fullmatch("[0-9a-f]{18}", revision)
                    or not isinstance(record.get("version"), int) or not record.get("model_id")):
                continue
            path = self._thumb_path(thumbs, key, record.get("file"))
            if not path:
                continue
            if revision != current and len(history) < 8:
                history.add(revision)
            if path.is_file():
                yield revision != current, path, [(path, path.stat().st_size)]

        def keys(revision):
            models = {self.bridge.preview_key(revision, mid, stamp) for mid, stamp in view.models}
            images = {stable_id((mid, revision)) + ".png" for mid in view.media_by_id}
            return models, images

        live_models, live_images = keys(current)
        old_models, old_images = set(), set()
        for revision in history - {current}:
            models, images = keys(revision)
            old_models.update(models)
            old_images.update(images)

        for entry, info in _entries(preview):
            if not stat.S_ISDIR(info.st_mode):
                continue
            folder = Path(entry.path)
            if entry.name == "media2d":
                for item, attrs in _entries(folder):
                    if stat.S_ISREG(attrs.st_mode) and (item.name in old_images or item.name in live_images):
                        path = Path(item.path)
                        yield item.name not in live_images, path, [(path, attrs.st_size)]
            elif entry.name in old_models or entry.name in live_models:
                files = _model_files(folder)
                if files is not None:
                    yield entry.name not in live_models, folder, files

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
            for file, size in files:
                if is_reparse(file):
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
