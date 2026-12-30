"""封面元数据、指纹和失效清理。"""

from __future__ import annotations

import base64
import time
from pathlib import Path

from .contracts import AssetEntity, read_json, write_json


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
            if meta_file.is_file():
                data = read_json(meta_file)
                if isinstance(data, dict):
                    return data
        except (ValueError, OSError):
            pass
        return {}

    def _save_thumb_meta(self) -> None:
        thumbs_dir = self._active_thumbs_dir()
        thumbs_dir.mkdir(parents=True, exist_ok=True)
        meta_file = thumbs_dir / "meta.json"
        temp = meta_file.with_suffix(".pending")
        write_json(temp, self._thumb_meta)
        temp.replace(meta_file)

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
        if not entity or not entity.thumb_key:
            return {"path": None, "ready": False, "stale": False, "has_textures": False, "updated_at": 0}
        meta_map = self._thumb_meta if thumb_meta is None else thumb_meta
        meta = meta_map.get(entity.thumb_key)
        if isinstance(meta, dict):
            filename = meta.get("file", "")
            version = int(meta.get("version", 0))
            candidate = self._active_thumbs_dir(library_id) / filename if filename else None
            expected = self._thumb_fingerprint(entity, adapter or self._adapter)
            if any(meta.get(key) != value for key, value in expected.items()):
                return {"path": None, "ready": False, "stale": True, "has_textures": False, "updated_at": 0}
            if version >= THUMB_SCHEMA_VERSION and candidate and candidate.is_file() and candidate.stat().st_size > 128:
                degraded = bool(meta.get("degraded"))
                has_tex = not degraded and bool(meta.get("has_textures", True))
                return {
                    "path": candidate,
                    "ready": has_tex,
                    "stale": not (has_tex or degraded),
                    "degraded": degraded,
                    "has_textures": has_tex,
                    "updated_at": int(meta.get("updated_at", 0)),
                }

        return {"path": None, "ready": False, "stale": False, "has_textures": False, "updated_at": 0}

    def thumb_info(self, entity_id: str) -> dict:
        """返回实体的有效 3D 封面信息；低于当前 schema 版本（如旧黑图）视为待生成不展示。"""
        return self._thumb_info_for_entity(self._entities.get(entity_id))

    def save_3d_thumb(self, entity_id: str, data_url: str, has_textures: bool = True, degraded: bool = False) -> dict:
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

        with self._lock:
            entity = self._get(entity_id)
            if not entity.thumb_key:
                raise ValueError("该条目不支持保存封面。")
            thumbs_dir = self._active_thumbs_dir()
            thumbs_dir.mkdir(parents=True, exist_ok=True)
            filename = f"3d_{entity.thumb_key}{ext}"
            target = thumbs_dir / filename
            pending = target.with_suffix(".pending")
            pending.write_bytes(raw)
            pending.replace(target)

            other_ext = ".png" if ext == ".webp" else ".webp"
            old_file = thumbs_dir / f"3d_{entity.thumb_key}{other_ext}"
            if old_file.is_file():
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
        with self._asset_lock, self._lock:
            entity = self._get(entity_id)
            self._remove_thumb_files_locked(entity.thumb_key)
            if clear_model_cache and entity.native and entity.models:
                first_model = entity.default_model()
                self.bridge.invalidate_model_cache(entity.native, first_model)
            self._save_thumb_meta()
            return {"id": entity_id, "cleared": True}

    def invalidate_section_thumbs(self, section: str, mode: str = "stale", clear_model_cache: bool = True) -> dict:
        with self._asset_lock, self._lock:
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
        meta = self._thumb_meta.pop(thumb_key, None)
        if isinstance(meta, dict) and meta.get("file"):
            (thumbs_dir / meta["file"]).unlink(missing_ok=True)
        for ext in (".webp", ".png"):
            (thumbs_dir / f"3d_{thumb_key}{ext}").unlink(missing_ok=True)
            (thumbs_dir / f"2d_{thumb_key}{ext}").unlink(missing_ok=True)
