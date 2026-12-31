"""封面元数据、指纹和失效清理。"""

from __future__ import annotations

import base64
import re
import time
from pathlib import Path
from uuid import uuid4

from .contracts import AssetEntity, read_json, stable_id, write_json
from .fs_utils import is_reparse


# v7: 原生标准渲染、全网格默认显示、Unity 表情 BlendShape 权重钳位修复
THUMB_SCHEMA_VERSION = 9


class ThumbStore:
    def _active_thumbs_dir(self, library_id: str | None = None) -> Path:
        if library_id:
            return self.bridge.library_thumbs_dir(library_id)
        active = self._active_lib()
        if active and active.get("id"):
            return self.bridge.library_thumbs_dir(active["id"])
        return self.bridge.thumbs

    def _thumb_meta_file(self, library_id: str | None = None) -> Path:
        return self._active_thumbs_dir(library_id) / "meta.json"

    def _load_thumb_meta(self, library_id: str | None = None) -> dict[str, dict]:
        meta_file = self._thumb_meta_file(library_id)
        try:
            if meta_file.is_file() and not is_reparse(meta_file):
                data = read_json(meta_file)
                if isinstance(data, dict):
                    return data
        except (ValueError, OSError):
            pass
        return {}

    def _save_thumb_meta(self) -> None:
        self._write_thumb_meta(self._active_thumbs_dir(), self._thumb_meta)

    @staticmethod
    def _write_thumb_meta(folder, meta):
        folder.mkdir(parents=True, exist_ok=True)
        temp = folder / f"meta.{uuid4().hex}.pending"
        try:
            write_json(temp, meta)
            temp.replace(folder / "meta.json")
        finally:
            temp.unlink(missing_ok=True)

    @staticmethod
    def _thumb_path(folder, key, filename):
        # 不解析 meta 提供的路径；只允许由实体键推导的单文件名。
        if (not isinstance(key, str) or not key or re.search(r'[<>:"/\\|?*\x00-\x1f]', key)
                or not isinstance(filename, str)
                or filename not in (f"3d_{key}.webp", f"3d_{key}.png", f"2d_{key}.webp", f"2d_{key}.png")):
            return None
        candidate = folder / filename
        try:
            if is_reparse(folder) or is_reparse(candidate):
                return None
        except FileNotFoundError:
            pass
        except OSError:
            return None
        return candidate

    @staticmethod
    def _thumb_fingerprint(entity: AssetEntity, adapter) -> dict:
        model = entity.default_model()
        idle_id = model.get("idle_action_id", entity.idle_action_id)
        idle = entity.actions.get(idle_id, {})
        base = idle.get("base_clip")
        return {
            "revision": (entity.native or {}).get("revision", ""),
            "material_version": adapter.preview_material_version(model),
            "model_id": model.get("id", ""),
            "idle_id": idle_id,
            "idle_base": [base.get(k, "") for k in ("source", "cab", "path_id")] if base else None,
            "idle_extras": idle.get("extra_clips"),
        }

    def _thumb_info_for_entity(
        self, entity: AssetEntity | None, library_id: str | None = None, thumb_meta: dict | None = None, adapter=None,
    ) -> dict:
        key = entity.thumb_key if entity else ""
        meta = (self._thumb_meta if thumb_meta is None else thumb_meta).get(key)
        if not key or not isinstance(meta, dict):
            return self._missing_thumb()
        return self._thumb_record(self._active_thumbs_dir(library_id), key, meta,
                                  self._thumb_fingerprint(entity, adapter or self._adapter))

    @staticmethod
    def _missing_thumb(stale=False):
        return {"path": None, "ready": False, "stale": stale, "has_textures": False, "updated_at": 0}

    def _thumb_record(self, folder, key, meta, expected):
        if not isinstance(meta, dict) or not expected:
            return self._missing_thumb()
        if any(meta.get(k) != v for k, v in expected.items()):
            return self._missing_thumb(True)
        candidate = self._thumb_path(folder, key, meta.get("file"))
        try:
            if (candidate and int(meta.get("version", 0)) >= THUMB_SCHEMA_VERSION
                    and candidate.is_file() and candidate.stat().st_size > 128):
                degraded = bool(meta.get("degraded"))
                ready = not degraded and bool(meta.get("has_textures", True))
                return {"path": candidate, "ready": ready, "stale": not (ready or degraded),
                        "degraded": degraded, "has_textures": ready, "updated_at": int(meta.get("updated_at", 0))}
        except (OSError, ValueError, TypeError, OverflowError):
            pass
        return self._missing_thumb()

    def thumb_context(self, entity_id, model_id=None):
        entity, model, _ = self._selection(entity_id, model_id)
        fingerprint = self._thumb_fingerprint(entity, self._adapter)
        return {"library_id": self._configured["active_library"], "revision": fingerprint["revision"],
                "model_id": model["id"], "thumb_fingerprint": stable_id((fingerprint, model["id"]))}

    def thumb_info(self, entity_id: str) -> dict:
        """返回实体的有效 3D 封面信息；低于当前 schema 版本（如旧黑图）视为待生成不展示。"""
        return self._thumb_info_for_entity(self._entities.get(entity_id))

    def save_3d_thumb(self, entity_id: str, data_url: str, has_textures: bool = True, degraded: bool = False,
                      library_id=None, revision=None, model_id=None, thumb_fingerprint=None) -> dict:
        if not isinstance(data_url, str):
            raise ValueError("缩略图数据无效。")
        if data_url.startswith("data:image/webp;base64,"):
            ext = ".webp"
        elif data_url.startswith("data:image/png;base64,"):
            ext = ".png"
        else:
            raise ValueError("缩略图数据格式仅支持 WebP 或 PNG。")

        raw = base64.b64decode(data_url.split(",", 1)[1], validate=True)
        if len(raw) < 128 or len(raw) > 4 * 1024 * 1024:
            raise ValueError("缩略图大小超出允许范围。")

        with self._asset_lock:
            entity = self._get(entity_id)
            if any(v is not None for v in (library_id, revision, model_id, thumb_fingerprint)):
                if self.thumb_context(entity_id, model_id) != {
                    "library_id": library_id, "revision": revision,
                    "model_id": model_id, "thumb_fingerprint": thumb_fingerprint,
                }:
                    raise ValueError("游戏库或模型已变化，已丢弃过期封面。")
            if not entity.thumb_key:
                raise ValueError("该条目不支持保存封面。")
            thumbs_dir = self._active_thumbs_dir()
            thumbs_dir.mkdir(parents=True, exist_ok=True)
            filename = f"3d_{entity.thumb_key}{ext}"
            target = self._thumb_path(thumbs_dir, entity.thumb_key, filename)
            if not target:
                raise ValueError("封面文件名或路径无效。")
            pending = thumbs_dir / f"{uuid4().hex}.pending"
            try:
                pending.write_bytes(raw)
                pending.replace(target)
            finally:
                pending.unlink(missing_ok=True)
            other_ext = ".png" if ext == ".webp" else ".webp"
            old_file = self._thumb_path(thumbs_dir, entity.thumb_key, f"3d_{entity.thumb_key}{other_ext}")
            if old_file:
                old_file.unlink(missing_ok=True)

            ts = int(time.time() * 1000)
            self._thumb_meta[entity.thumb_key] = {
                "file": filename,
                "version": THUMB_SCHEMA_VERSION,
                **self._thumb_fingerprint(entity, self._adapter),
                "has_textures": bool(has_textures and not degraded),
                "degraded": degraded,
                "updated_at": ts,
            }
            self._save_thumb_meta()
            return self.thumb_info(entity_id)

    def invalidate_entity_thumb(self, entity_id: str, clear_model_cache: bool = True) -> dict:
        with self._asset_lock:
            entity = self._get(entity_id)
            self._remove_thumb_files_locked(entity.thumb_key)
            if clear_model_cache and entity.native and entity.models:
                first_model = entity.default_model()
                self.bridge.invalidate_model_cache(entity.native, first_model)
            self._save_thumb_meta()
            return {"id": entity_id, "cleared": True}

    def invalidate_section_thumbs(self, section: str, mode: str = "stale", clear_model_cache: bool = True) -> dict:
        with self._asset_lock:
            items = self._sections.get(section, ())
            cleared_ids = []
            for entity in items:
                if not isinstance(entity, AssetEntity):
                    continue
                info = self.thumb_info(entity.id)
                if mode == "stale" and (info["ready"] or info.get("degraded")):
                    continue
                self._remove_thumb_files_locked(entity.thumb_key)
                if clear_model_cache and entity.native and entity.models:
                    first_model = entity.default_model()
                    self.bridge.invalidate_model_cache(entity.native, first_model)
                cleared_ids.append(entity.id)
            self._save_thumb_meta()
            return {"section": section, "mode": mode, "cleared_count": len(cleared_ids), "cleared_ids": cleared_ids}

    def _remove_thumb_files_locked(self, thumb_key: str) -> None:
        if not thumb_key:
            return
        thumbs_dir = self._active_thumbs_dir()
        self._thumb_meta.pop(thumb_key, None)
        for prefix in ("3d", "2d"):
            for ext in (".webp", ".png"):
                path = self._thumb_path(thumbs_dir, thumb_key, f"{prefix}_{thumb_key}{ext}")
                if path and path.is_file():
                    self.bridge.forget_folder(path)
                    path.unlink(missing_ok=True)
