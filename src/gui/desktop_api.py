"""pywebview 桌面 API。"""

from __future__ import annotations

import os
import subprocess
from functools import wraps
from pathlib import Path

from core.artifact_store import publication_lock, select_format, supported_formats
from core.library_service import LibraryService
from .preview_http import PreviewSite


def _kernel_task(method):
    """覆盖从桌面请求进入到注册最后一个 HTTP 令牌的整个区间。"""
    @wraps(method)
    def run(self, *args, **kwargs):
        # pywebview 只传位置参数。前端在可选业务参数之前附带请求发起时的代次。
        generation = None
        if args and isinstance(args[0], dict) and "kernel_generation" in args[0]:
            generation = args[0]["kernel_generation"]
            args = args[1:]
        with self._library.kernel_lease(generation):
            return method(self, *args, **kwargs)
    return run


class Api:
    """暴露给前端的 pywebview 接口。"""

    def __init__(self, library: LibraryService, site: PreviewSite, webview_module):
        self._library = library
        self._site = site
        if site is not None:
            self._library.bridge.forget_folder = site.forget_folder
            self._library.on_kernel_changed = site.revoke_all
        self._webview = webview_module
        self._window = None
        self._allowed_reveal_roots: set[Path] = set()
        default_dir = self._library.configuration().get("default_export_dir")
        if default_dir:
            try:
                p = Path(default_dir).resolve()
                if p.is_dir():
                    self._allowed_reveal_roots.add(p)
            except OSError:
                pass

    def _pick_folder(self, initial_dir: str | None = None) -> str:
        kwargs = {"allow_multiple": False}
        if initial_dir:
            try:
                p = Path(initial_dir).resolve()
                if p.is_dir():
                    kwargs["directory"] = str(p)
            except OSError:
                pass
        selected = self._window.create_file_dialog(self._webview.FileDialog.FOLDER, **kwargs)
        return str(selected[0]) if selected else ""

    def _resolve_export_target(self, target_dir: str | None, prompt_folder: bool) -> str:
        if target_dir:
            return str(target_dir)
        default_dir = self._library.configuration().get("default_export_dir", "")
        if default_dir and Path(default_dir).is_dir():
            return default_dir
        return self._pick_folder(None)

    def _remember_reveal_root(self, folder_path: str) -> None:
        try:
            self._allowed_reveal_roots.add(Path(folder_path).resolve())
        except OSError:
            pass

    def _attach_library_icons(self, cfg: dict | None) -> dict | None:
        if isinstance(cfg, dict) and isinstance(cfg.get("libraries"), list):
            for lib in cfg["libraries"]:
                if not isinstance(lib, dict):
                    continue
                icon_path = self._library.library_icon_path(lib.get("id", ""))
                if icon_path and icon_path.is_file():
                    try:
                        lib["icon_url"] = self._site.register_image(icon_path)
                    except (OSError, ValueError):
                        lib["icon_url"] = ""
                else:
                    lib["icon_url"] = ""
        return cfg

    def configuration(self):
        return self._attach_library_icons(self._library.configuration())

    def choose_kernel_zip(self):
        paths = self._window.create_file_dialog(
            self._webview.FileDialog.OPEN, allow_multiple=False, file_types=("内核包 (*.zip)",),
        )
        return str(paths[0]) if paths else ""

    def import_kernel(self, path, expected_sha256):
        return self._library.import_kernel(path, expected_sha256)

    def restore_builtin(self):
        return self._library.restore_builtin()

    @_kernel_task
    def switch_library(self, library_id):
        return self._attach_library_icons(self._library.switch_library(library_id))

    @_kernel_task
    def remove_library(self, library_id):
        config = self._library.remove_library(library_id)
        return self._attach_library_icons(config)

    def set_sidebar_collapsed(self, collapsed):
        return self._attach_library_icons(self._library.set_sidebar_collapsed(bool(collapsed)))

    def detect_directory(self, folder):
        return self._library.detect_directory(folder)

    def _apply_thumb_info(self, item: dict, info: dict) -> dict:
        try:
            item["thumb_url"] = self._site.register_image(info["path"], info["updated_at"]) if info["path"] else ""
        except (OSError, ValueError):
            # 搜索结束后封面可能刚被单卡刷新或清理。
            item["thumb_url"] = ""
            info = {"ready": False, "stale": True, "has_textures": False}
        item["thumb_ready"] = info["ready"]
        item["thumb_stale"] = info["stale"]
        item["thumb_has_textures"] = info["has_textures"]
        item["thumb_degraded"] = info.get("degraded", False)
        return item

    def _with_thumbs(self, items):
        if items and "model_count" in items[0]:
            for item in items:
                self._apply_thumb_info(item, self._library.thumb_info(item["id"]))
        return items

    @_kernel_task
    def section_items(self, section=None):
        return self._with_thumbs(self._library.section_items(section))

    @_kernel_task
    def search_indexed(self, query="", limit_per_section=80):
        blocks = self._library.search_indexed(query, limit_per_section=limit_per_section)
        for blk in blocks:
            for item in blk.get("items", []):
                info = item.pop("_thumb_info", None)
                if info is not None and "model_count" in item:
                    self._apply_thumb_info(item, info)
        return blocks

    @_kernel_task
    def overview_sections(self, limit=6, query=""):
        """空查询先截取再读封面，搜索则匹配该游戏所有 3D 实体。"""
        cfg = self._library.configuration()
        out = []
        for sec in cfg.get("sections", []):
            if sec.get("view_mode") != "entity_3d":
                continue
            items = self._library.section_items(sec["id"], limit=max(1, int(limit)), query=query)
            if not items:
                continue
            out.append({
                "section": sec,
                "total": cfg["counts"][sec["id"]],
                "items": self._with_thumbs(items),
            })
        return out

    @_kernel_task
    def entity_detail(self, entity_id):
        return {**self._library.entity_detail(entity_id),
                "supported_formats": self._library.supported_formats(entity_id)}

    def _register_model(self, file, textures):
        if not file.is_relative_to(self._library.bridge.libraries_root):
            # 本地 FBX 样例无受管产物清单，HTTP 仅开放材质清单明确引用的图片。
            manifest = self._library.bridge.texture_manifest(file) or {}
            names = set(manifest.get("diffuse_files", ()))
            for material in manifest.get("materials", {}).values():
                names.update(slot["file"] for slot in material.get("_slots", {}).values() if "file" in slot)
            textures = [tex for tex in textures if tex["name"] in names]
        token, url = self._site.register(file, members=[tex["name"] for tex in textures])
        return url, [{**tex, "url": self._site.texture_url(token, tex["name"])} for tex in textures]

    def _model_snapshot(self, file, fmt):
        # 解码、入队和等待须在锁外完成。补图与前台共享目录，此处仅读取并签发同一批次。
        bridge = self._library.bridge
        with publication_lock:
            textures = self._library.preview_textures(file) if fmt == "fbx" else []
            url, items = self._register_model(file, textures)
            if fmt == "glb" or not file.is_relative_to(bridge.libraries_root):
                complete, pending, error = True, False, ""
            else:
                manifest = bridge.texture_manifest(file) or {}
                complete, pending = bridge.full_textures_state(
                    file.parent, manifest.get("revision", ""), manifest.get("material_version", 0))
                error = bridge.texture_error(file.parent)
            return dict(url=url, textures=items, complete=complete, pending=pending, error=error,
                        **bridge.extraction_info(file))

    @_kernel_task
    def preview(self, entity_id, model_id=None, action_id=None, all_textures=False, force_refresh=False, background=False):
        with self._library._asset_lock:
            context = self._library.thumb_context(entity_id, model_id)
            formats = self._library.supported_formats(entity_id)
            fmt = select_format(formats, "model")
            file, action_name, _ = self._library.preview(
                entity_id, model_id, action_id, all_textures=bool(all_textures),
                force_refresh=bool(force_refresh), background=bool(background), list_textures=False,
            )
            result = self._model_snapshot(file, fmt)
            if fmt == "glb" and action_id:
                action = self._library._get(entity_id).actions[action_id]
                if "clip_index" in action:
                    result["clip_index"] = action["clip_index"]
        result.update(format=fmt, supported_formats=formats, thumb_context=context, action=action_name,
                      has_textures=bool(result["textures"]), textures_complete=result.pop("complete"),
                      textures_pending=result.pop("pending"), texture_error=result.pop("error"))
        return result

    @_kernel_task
    def model_textures(self, entity_id, model_id=None):
        with self._library._asset_lock:
            fbx_file, _, complete, pending = self._library.model_textures(entity_id, model_id, list_textures=False)
            if fbx_file is None:
                return {"textures": [], "complete": complete, "pending": pending, "status": {}, "diagnostics": {}}
            return self._model_snapshot(fbx_file, "fbx")

    @_kernel_task
    def preview_animation(self, entity_id, model_id, action_id, background=False, include_expressions=False):
        with self._library._asset_lock:
            file, action_name, _ = self._library.preview(
                entity_id, model_id, action_id,
                background=bool(background),
                motion_only=True,
                include_expressions=bool(include_expressions),
            )
            fmt = "fbx" if self._library._get(entity_id).sample else "grm1"
            _, url = self._site.register(file)
        return {"url": url, "format": fmt, "action": action_name, **self._library.bridge.extraction_info(file)}

    @_kernel_task
    def preview_companion_idle(self, entity_id, model_id, companion_code, background=False, match_action_name=""):
        res = self._library.preview_companion_idle(
            entity_id,
            model_id,
            companion_code,
            background=bool(background),
            match_action_name=match_action_name or "",
        )
        if not res:
            return {"found": False}
        fbx_file, action_name = res
        _, fbx_url = self._site.register(fbx_file)
        return {
            "found": True,
            "url": fbx_url,
            "format": "grm1",
            "action": action_name,
        }

    def preview_progress(self):
        return self._library.bridge.preview_progress

    @_kernel_task
    def save_thumb(self, entity_id, data_url, has_textures=True, degraded=False, context=None):
        if (not isinstance(context, dict) or set(context) != {
            "library_id", "revision", "model_id", "thumb_fingerprint"
        } or not all(isinstance(v, str) for v in context.values())):
            raise ValueError("封面版本信息无效。")
        info = self._library.save_3d_thumb(entity_id, data_url, has_textures=bool(has_textures),
                                           degraded=bool(degraded), **context)
        return {
            "url": self._site.register_image(info["path"], info["updated_at"]),
            "ready": info["ready"],
            "stale": info["stale"],
            "has_textures": info["has_textures"],
            "degraded": info.get("degraded", False),
            "updated_at": info["updated_at"],
        }

    @_kernel_task
    def invalidate_thumb(self, entity_id, clear_model_cache=True):
        return self._library.invalidate_entity_thumb(entity_id, clear_model_cache=bool(clear_model_cache))

    @_kernel_task
    def invalidate_section_thumbs(self, section, mode="stale", clear_model_cache=True):
        return self._library.invalidate_section_thumbs(section, mode=mode, clear_model_cache=bool(clear_model_cache))

    @_kernel_task
    def preview_media(self, media_id, library_id=None):
        png_path, item = self._library.preview_media(media_id, library_id=library_id)
        return {
            "id": item["id"],
            "library_id": library_id,
            "name": item["name"],
            "raw_name": item.get("raw_name", ""),
            "group": item["group"],
            "can_export": item.get("can_export", False),
            "bytes": png_path.stat().st_size,
            "url": self._site.register_image(png_path),
        }

    @_kernel_task
    def export_fbx(self, entity_id, model_id, action_id=None, target_dir=None, prompt_folder=True, anim_only=False):
        return self.export_model(entity_id, model_id, "fbx-animation" if anim_only else "fbx",
                                 action_id, target_dir, prompt_folder)

    @_kernel_task
    def export_model(self, entity_id, model_id, fmt, action_id=None, target_dir=None, prompt_folder=True):
        self._library.export_format(entity_id, fmt)
        dest = self._resolve_export_target(target_dir, bool(prompt_folder))
        if not dest:
            return {"cancelled": True}
        res = self._library.export_model(entity_id, model_id, fmt, dest, action_id)
        self._remember_reveal_root(res["export_root"])
        return res

    @_kernel_task
    def export_textures(self, entity_id, model_id, filename=None, target_dir=None, prompt_folder=True):
        select_format(self._library.supported_formats(entity_id), "textures", export=True)
        dest = self._resolve_export_target(target_dir, bool(prompt_folder))
        if not dest:
            return {"cancelled": True}
        res = self._library.export_textures(entity_id, model_id, dest, filename=filename)
        self._remember_reveal_root(res["export_root"])
        return res

    @_kernel_task
    def export_media(self, media_id, target_dir=None, prompt_folder=True, library_id=None):
        catalog, _ = self._library._resolve_media(media_id, library_id)
        select_format(supported_formats(catalog), "image", export=True)
        dest = self._resolve_export_target(target_dir, bool(prompt_folder))
        if not dest:
            return {"cancelled": True}
        res = self._library.export_media(media_id, dest, library_id=library_id)
        self._remember_reveal_root(res["export_root"])
        return res

    def choose_folder(self, initial_dir=None):
        return self._pick_folder(initial_dir)

    def choose_export_folder(self):
        default_dir = self._library.configuration().get("default_export_dir", "")
        chosen = self._pick_folder(default_dir or None)
        if not chosen:
            return ""
        saved = self._library.set_default_export_dir(chosen)
        self._remember_reveal_root(saved)
        return saved

    def clear_default_export_folder(self):
        return self._library.set_default_export_dir("")

    def set_theme(self, theme):
        return self._attach_library_icons(self._library.set_theme(theme))

    @_kernel_task
    def sync_directory(self, folder=None, scopes=None, adapter_id=None):
        result = self._library.sync_directory(folder, scopes, adapter_id=adapter_id)
        return self._attach_library_icons(result)

    def cancel_sync(self, task_id=None):
        return {"cancelled": self._library.bridge.cancel(task_id)}

    def scan_progress(self):
        bridge = self._library.bridge
        with bridge._proc_lock:
            return {**bridge.progress, "task_id": bridge._scan_id} if bridge.progress else {}

    def cache_usage(self):
        return self._library.cache_usage()

    @_kernel_task
    def prune_stale_cache(self, library_id=None):
        return self._library.prune_stale_cache(library_id)

    @_kernel_task
    def clear_cache(self, all_libraries=False):
        config = self._library.clear_cache(all_libraries is True)
        return self._attach_library_icons(config)

    def open_cache_dir(self):
        cfg = self._library.configuration()
        cache_dir = Path(cfg.get("cache_dir") or self._library.bridge.libraries_root)
        cache_dir.mkdir(parents=True, exist_ok=True)
        os.startfile(cache_dir)
        return str(cache_dir)

    def reveal_file(self, target_path):
        target = Path(target_path).resolve()
        if not any(target == root or target.is_relative_to(root) for root in self._allowed_reveal_roots):
            raise ValueError("只能定位本次导出过的目录或文件。")
        if target.is_file():
            subprocess.Popen(["explorer", "/select,", str(target)])
        elif target.is_dir():
            os.startfile(target)
        return str(target)
