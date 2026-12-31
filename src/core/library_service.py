"""多库生命周期、适配器路由、预览与导出。"""

from __future__ import annotations

import tempfile
from collections import OrderedDict
from contextlib import ExitStack, contextmanager
from pathlib import Path
from threading import Lock, RLock
from weakref import WeakValueDictionary

from games import get_adapter, resolve_adapter_for_directory
from games.mapping_store import clear_mapping_cache, set_user_mappings_root
from . import __version__, artifact_store as store
from .bridge_client import BridgeClient, SCAN_SCHEMA
from .config_store import ConfigStore
from .cache_inventory import CacheInventory
from .contracts import AssetEntity, LibrarySnapshot, read_json, safe_name, scoped, stable_id, stamp, write_json
from .export_files import ExportFiles
from .fs_utils import safe_entries
from .index_store import INDEX_SCHEMA, IndexStore
from .pe_icon import ensure_game_icon
from .reader_protocol import BUSY, STALE_GENERATION, ReaderProtocolError
from .thumb_store import THUMB_SCHEMA_VERSION


class LibraryService(ConfigStore, IndexStore, CacheInventory):
    """通用多游戏资源库服务（按游戏隔离缓存、分组结果持久化秒切、移除自动清盘）。"""

    DRAIN_TIMEOUT = 10

    def __init__(self, home: Path | str, reader_dir: Path | str | None = None, sample_dir: Path | str | None = None):
        self.home = Path(home).resolve()
        self.bridge = BridgeClient(self.home, Path(reader_dir) if reader_dir else None)
        set_user_mappings_root(self.bridge.data / "mappings")
        self.settings_file = self.bridge.data / "settings.json"
        self.fixture_sample = Path(sample_dir).resolve() if sample_dir is not None else None

        self._lock = RLock()
        self._scan_lock = Lock()
        self._kernel_update = Lock()
        self._switch_status = None
        self.on_kernel_changed = lambda: None
        self._io_locks = WeakValueDictionary()
        self._generation = 0
        self._projections = OrderedDict()
        # 文件操作与换库互斥；预览、导出期间仍可查询配置和进度。
        self._asset_lock = RLock()
        self._catalog: dict | None = None
        self._last_preview: Path | None = None
        self._adapter = get_adapter("")
        self._entities: dict[str, AssetEntity] = {}
        self._sections: dict[str, list] = {}
        self._media_by_id: dict[str, dict] = {}
        self._thumb_meta: dict[str, dict] = {}
        try:
            self._configured = self._load_config()
            self.refresh()
        except BaseException:
            self.bridge.close()
            raise

    def close(self) -> None:
        with self._kernel_update:
            self.bridge.close()

    @contextmanager
    def kernel_lease(self, generation=None):
        with self.bridge.gate.lease():
            if generation is not None and (type(generation) is not int or generation != self.bridge.registry.generation):
                raise ReaderProtocolError(STALE_GENERATION, "提取内核已更换，请刷新后重试。", True)
            yield

    @contextmanager
    def _drain_kernel(self):
        bridge = self.bridge
        with bridge.gate.exclusive(), bridge.pause_textures():
            bridge.cancel()  # 已进入发布阶段的扫描不可取消，等待整个事务退出。
            bridge.gate.wait_idle(self.DRAIN_TIMEOUT)
            with self._library_change():
                generation = bridge.registry.generation
                # 指针替换与首轮健康检查之间的临时状态不能暴露给配置查询。
                with self._lock:
                    self._switch_status = self.kernel_status()
                try:
                    yield
                finally:
                    changed = generation != bridge.registry.generation
                    with self._lock:
                        self._switch_status = None
                        if changed:
                            # 切后回滚也进入新代。仅调整内存投影，不重写配置、索引和旧产物。
                            self._invalidate_projections()
                            self._last_preview = None
                            bridge._binding = bridge._sidecar_check = None
                            if self._catalog:
                                self._catalog = self._current_reader(self._catalog)
                                for entity in self._entities.values():
                                    if not entity.sample:
                                        entity.native = self._catalog
                    if changed:
                        self.on_kernel_changed()

    def _switch_kernel(self, path, digest):
        if not self._kernel_update.acquire(blocking=False):
            raise ReaderProtocolError(BUSY, "正在切换提取内核，请稍后重试。", True)
        try:
            if self.bridge._closed:
                raise ReaderProtocolError(BUSY, "读取器已关闭。", True)
            self.bridge.switch_kernel(path, digest, self._drain_kernel)
            return self.kernel_status()
        finally:
            self._kernel_update.release()

    def import_kernel(self, path: str, expected_sha256: str) -> dict:
        if not path:
            raise ValueError("请选择离线内核包。")
        return self._switch_kernel(path, expected_sha256)

    def restore_builtin(self) -> dict:
        return self._switch_kernel(None, "")

    @contextmanager
    def _library_change(self):
        with self.kernel_lease():
            if not self._scan_lock.acquire(blocking=False):
                raise RuntimeError("正在更新游戏库，请等待完成或取消扫描。")
            try:
                yield
            finally:
                self._scan_lock.release()

    def library_icon_path(self, library_id: str) -> Path | None:
        with self._lock:
            lib = next((x for x in self._configured["libraries"] if x.get("id") == library_id), None)
        if not lib or not lib.get("path"):
            return None
        try:
            out_png = self.bridge.library_dir(library_id) / "game_icon.png"
            names = get_adapter(lib.get("adapter", "")).executable_names
            return ensure_game_icon(Path(lib["path"]), names, out_png)
        except (OSError, ValueError):
            return None

    def switch_library(self, library_id: str) -> dict:
        with self._library_change():
            target = next((x for x in self._configured["libraries"] if x["id"] == library_id), None)
            if target is None:
                raise ValueError("未找到目标游戏库。")
            loaded = self._load_snapshot(target)
            with self._asset_lock:
                self.bridge.stop_library_jobs()
                with self._lock:
                    self._commit_selection(self._configured["libraries"], target, loaded)
            return self.configuration()

    def remove_library(self, library_id: str) -> dict:
        with self._library_change():
            libs = [x for x in self._configured["libraries"] if x["id"] != library_id]
            if len(libs) == len(self._configured["libraries"]):
                raise ValueError("未找到目标游戏库。")
            target = next((x for x in libs if x["id"] == self._configured["active_library"]), libs[0] if libs else None)
            loaded = self._load_snapshot(target)
            with self._asset_lock, self._library_io(library_id):
                with self._lock:
                    self._commit_selection(libs, target, loaded)
                self.bridge.remove_library_storage(library_id)
            return self.configuration()

    def detect_directory(self, folder: str) -> dict:
        game_path = self.bridge.validate_game_root(folder)
        if not any(safe_entries(game_path)):
            raise ValueError("未找到资源包，请选择游戏安装目录或独立完整快照。")
        adapter, info = resolve_adapter_for_directory(game_path)
        return {
            "path": str(game_path),
            "adapter": adapter.id,
            "game_name": info.game_name,
            "bridge_game_type": info.bridge_game_type,
            "version": info.version,
            "predownload_notice": adapter.predownload_notice(game_path),
            "sections": [s.to_dict() for s in adapter.sections()],
        }

    def clear_cache(self, all_libraries: bool = False) -> dict:
        with self._library_change(), self._asset_lock, ExitStack() as stack:
            active = self._active_lib()
            for lib in self._configured["libraries"]:
                if all_libraries or lib is active:
                    stack.enter_context(self._library_io(lib["id"]))
            if all_libraries:
                with self._lock:
                    self._commit_selection([], None, self._load_snapshot(None))
                self.bridge.clear_cache()
            elif active:
                self.bridge.clear_cache(active["id"])
                with self._lock:
                    self._thumb_meta = {}
                    self._invalidate_projections()
            return self.configuration()

    def sync_directory(self, folder: str | None = None, scopes: list[str] | None = None, adapter_id: str | None = None) -> dict:
        with self._library_change(), self.bridge.scan_session():
            active = self._active_lib()
            raw = folder if folder is not None else (active["path"] if active else "")
            if not raw:
                raise ValueError("请先选择游戏安装目录。")
            game_path = self.bridge.validate_game_root(raw)
            if adapter_id:
                adapter = get_adapter(adapter_id)
                detect_info = adapter.detect(game_path)
                if detect_info is None:
                    raise ValueError(f"所选目录不符合 {adapter.name} 的目录结构。")
            else:
                adapter, detect_info = resolve_adapter_for_directory(game_path)

            scan_scopes = adapter.scan_scopes_for(scopes)
            game_str = str(game_path)
            target = self._default_library_entry(adapter.id, game_str, scopes=scan_scopes,
                                                 name=detect_info.game_name, version=detect_info.version)
            libraries = list(self._configured["libraries"])
            for idx, existing in enumerate(libraries):
                if existing["id"] == target["id"] or existing["path"].casefold() == game_str.casefold():
                    target["id"] = existing["id"]
                    target["version"] = target["version"] or existing.get("version", "")
                    libraries[idx] = target
                    break
            else:
                libraries.append(target)

            library_id = target["id"]
            root = self.bridge.libraries_root
            root.mkdir(parents=True, exist_ok=True)
            with tempfile.TemporaryDirectory(dir=root, prefix="update-") as tmp:
                staging = Path(tmp) / "catalog"
                report = self.bridge.scan_with_adapter(
                    adapter, game_path, scan_scopes, library_id=library_id, staging=staging,
                )
                self.bridge.check_cancelled()
                target["catalog"] = report["id"]
                target["version"] = report.get("version") or target["version"]
                target["scopes"] = report.get("scopes", scan_scopes)
                self.bridge.progress = {"phase": "grouping"}
                try:
                    staged = staging.is_dir()
                    loaded = self._load_snapshot(target, staging if staged else None, read_only=not staged)
                    if loaded[0] is None or loaded[0]["id"] != report["id"]:
                        raise ValueError("新索引与扫描结果不一致，未切换游戏库。")
                    with self._asset_lock, self._library_io(library_id):
                        self.bridge.check_cancelled()
                        if not staging.is_dir() and active and active["id"] != library_id:
                            self.bridge.stop_library_jobs()
                        with self.bridge.publish_catalog(library_id, staging), self._sync_views(target, loaded, staged):
                            with self._lock:
                                self._commit_selection(libraries, target, loaded)
                        if not report.get("cached"):
                            self.bridge.forget_folder(self.bridge.library_dir(library_id))
                        counts = {s.id: len(self._sections.get(s.id, ())) for s in self._adapter.sections()}
                finally:
                    self.bridge.progress = {}
            return {**report, "library_id": library_id, "game_name": target["name"], "counts": counts,
                    "path": game_str, "predownload_notice": adapter.predownload_notice(game_path)}

    def _commit_selection(self, libraries, active, loaded) -> None:
        config = {**self._configured, "libraries": libraries, "active_library": active["id"] if active else ""}
        self._save_config(config)
        self._configured = config
        self._install_snapshot(loaded)

    def refresh(self) -> list[dict]:
        with self._library_change():
            loaded = self._load_snapshot(self._active_lib())
            with self._asset_lock, self._lock:
                self._install_snapshot(loaded)
            return self.section_items(self._adapter.default_section_id())

    def entity_detail(self, entity_id: str) -> dict:
        return self._adapter.entity_detail(self._get(entity_id))

    # ==================== 预览与用户自选目录导出 ====================

    def _get(self, entity_id: str) -> AssetEntity:
        if entity_id not in self._entities:
            raise ValueError("该条目不存在，请返回列表刷新。")
        return self._entities[entity_id]

    def supported_formats(self, entity_id):
        entity = self._get(entity_id)
        if entity.sample:
            # 既有本地样例是独立 FBX 文件，不是读取器输出的 GRM1 或纯动画 FBX。
            return {"model": ["fbx"], "motion": ["fbx"], "textures": ["png"], "export": ["fbx", "png"]}
        return store.supported_formats(entity.native or {})

    def export_format(self, entity_id, fmt):
        if fmt not in ("fbx", "glb", "fbx-animation"):
            raise ValueError("不支持的模型或动画导出格式。")
        kind = "motion" if fmt == "fbx-animation" else "model"
        return store.select_format(self.supported_formats(entity_id), kind, fmt, export=True)

    def _selection(self, entity_id: str, model_id: str | None = None, action_id: str | None = None):
        entity = self._get(entity_id)
        chosen_model_id = model_id or entity.default_model().get("id")
        if not chosen_model_id or chosen_model_id not in entity.models:
            raise ValueError("未找到选中的模型外观。")
        model = entity.models[chosen_model_id]
        if action_id:
            if model.get("static_only"):
                raise ValueError("独立部件不支持人物动作。")
            if action_id not in entity.actions:
                raise ValueError("未找到选中的动作。")
            action = entity.actions[action_id]
            if action.get("motion_base") and action["motion_base"] != model.get("motion_base"):
                raise ValueError("该动作与所选模型的骨架不匹配。")
        else:
            action = None
        return entity, model, action

    def preview(
        self,
        entity_id: str,
        model_id: str | None = None,
        action_id: str | None = None,
        all_textures: bool = False,
        force_refresh: bool = False,
        background: bool = False,
        anim_only: bool = False,
        require_manifest: bool = False,
        motion_only: bool = False,
        include_expressions: bool = False,
        *, model_format: str | None = None, list_textures: bool = True,
    ) -> tuple[Path, str | None, list[dict]]:
        anim_only = anim_only or (motion_only and action_id is not None)
        with self.kernel_lease(), self._asset_lock:
            entity, model, action = self._selection(entity_id, model_id, action_id)
            adapter = self._adapter
            formats = self.supported_formats(entity_id)
            fmt = store.select_format(formats, "model", model_format)
            if motion_only and not action:
                raise ValueError("请先选择一个动作。")
            if entity.sample:
                file_path = (action or model)["path"]
                if not file_path.is_file():
                    raise FileNotFoundError(f"找不到模型文件：{file_path}")
            else:
                rebase_bone = adapter.rebase_bone_for_clip(action["name"]) if action and fmt == "fbx" else None
                file_path = self.bridge.preview_fbx(
                    entity.native,
                    model,
                    action,
                    aux_refs=model.get("aux_refs") or entity.aux_refs,
                    all_textures=all_textures,
                    force_refresh=force_refresh,
                    rebase_bone=rebase_bone,
                    background=background,
                    require_manifest=require_manifest,
                    **(adapter.preview_options(model) if fmt == "fbx" else {}),
                    model_format=None if anim_only else fmt,
                    anim_only=bool(anim_only and action),
                    motion_only=motion_only,
                    include_expressions=include_expressions,
                )
            # 导出与预览使用不同的主文件。导出不能改变工作室后续补图的绑定。
            if not anim_only and not background and not require_manifest:
                self._last_preview = file_path
            if (not entity.sample and not anim_only and fmt == "fbx" and "png" in formats.get("textures", ())
                    and not all_textures and not background and not require_manifest):
                # 前台秒开 BaseColor 后，立即入队低占用后台断点补全剩余贴图（法线/遮罩/光照/MatCap）
                self.bridge.enqueue_full_textures(
                    entity.native,
                    model,
                    aux_refs=model.get("aux_refs") or entity.aux_refs,
                    **self._adapter.preview_options(model),
                )
            # 桌面调用在签发地址时再读清单，不能把入队前的贴图列表与入队后的终态拼接。
            textures = self.preview_textures(file_path) if list_textures and not anim_only and fmt == "fbx" else []
            return file_path, (action["label"] if action else None), textures

    def preview_textures(self, file_path):
        return self.bridge.list_preview_textures(file_path, self._adapter.classify_texture)

    def model_textures(self, entity_id: str, model_id: str | None = None, *,
                       list_textures: bool = True) -> tuple[Path | None, list[dict], bool, bool]:
        """查询当前模型缓存目录中的已落盘贴图列表，以及后台补全完成状态 (complete, pending)。"""
        with self.kernel_lease(), self._asset_lock:
            entity, model, _ = self._selection(entity_id, model_id, None)
            formats = self.supported_formats(entity_id)
            if store.select_format(formats, "model") == "glb" or "png" not in formats.get("textures", ()):
                return None, [], True, False
            if entity.sample:
                fbx_file = model["path"]
                return fbx_file, self.preview_textures(fbx_file) if list_textures else [], True, False
            folder, _, _ = self.bridge.texture_context(entity.native, model, model.get("aux_refs") or entity.aux_refs)
            complete, pending = self.bridge.full_textures_state(
                folder, entity.native.get("revision", ""), self._adapter.preview_material_version(model))
            if not complete and not pending and folder.is_dir() and not self.bridge.texture_error(folder):
                # 若上次中途退出导致未写完整标记，重进查看器时自动续传剩余贴图
                pending = self.bridge.enqueue_full_textures(
                    entity.native,
                    model,
                    aux_refs=model.get("aux_refs") or entity.aux_refs,
                    **self._adapter.preview_options(model),
                )
            fbx_file = self._last_preview
            if not fbx_file or fbx_file.parent != folder or not fbx_file.is_file():
                fbx_file = self.bridge.cached_model(folder)
            if fbx_file is None:
                return None, [], complete, pending
            return fbx_file, self.preview_textures(fbx_file) if list_textures else [], complete, pending

    def preview_companion_idle(
        self,
        entity_id: str,
        model_id: str,
        companion_code: str,
        background: bool = False,
        match_action_name: str = "",
    ) -> tuple[Path, str] | None:
        """由当前游戏决定是否有同行者，以及适用的动作和表情。"""
        with self.kernel_lease(), self._asset_lock:
            entity, model, _ = self._selection(entity_id, model_id, None)
            if entity.sample or not entity.native:
                return None
            adapter = self._adapter
            selection = adapter.companion_action(entity, model, self._entities, companion_code, match_action_name)
            if selection is None:
                return None
            action, include_expressions = selection
            fbx_path = self.bridge.preview_fbx(
                entity.native,
                model,
                action,
                aux_refs=model.get("aux_refs") or entity.aux_refs,
                all_textures=False,
                force_refresh=False,
                rebase_bone=adapter.rebase_bone_for_clip(action["name"]),
                background=bool(background),
                motion_only=True,
                include_expressions=include_expressions,
            )
            return fbx_path, action["label"]

    def _resolve_media(self, media_id: str, library_id: str | None = None) -> tuple[dict, dict]:
        generation, libs = self._search_libraries()
        for lib in libs:
            if library_id and lib["id"] != library_id:
                continue
            view = self._projection(lib, generation, promote=bool(library_id))
            if view and media_id in view.media_by_id:
                with self._lock:
                    if self._generation == generation:
                        return view.catalog, view.media_by_id[media_id]
                break
        raise ValueError("未找到该 2D 图片。")

    @contextmanager
    def _media_file(self, media_id, library_id, *, export=False):
        with self._lock:
            generation = self._generation
        catalog, item = self._resolve_media(media_id, library_id)
        formats = store.supported_formats(catalog)
        fmt = store.select_format(formats, "image", export=export)
        with self._library_io(catalog["library_id"]):
            with self._lock:
                if generation != self._generation:
                    raise ValueError("游戏库已变更，请刷新。")
            yield self.bridge.preview_image(catalog, item), {**item, "can_export": fmt in formats.get("export", ())}

    def preview_media(self, media_id: str, library_id: str | None = None) -> tuple[Path, dict]:
        with self.kernel_lease(), self._media_file(media_id, library_id) as result:
            return result

    def _export_files(self, target_dir: str | Path) -> ExportFiles:
        return ExportFiles(target_dir, self.bridge.data, self._configured["libraries"])

    def _validate_export_dir(self, target_dir: str | Path) -> Path:
        dest = self._export_files(target_dir).root
        dest.mkdir(parents=True, exist_ok=True)
        return dest

    def export_fbx(
        self,
        entity_id: str,
        model_id: str,
        target_dir: str | Path,
        action_id: str | None = None,
        include_textures: bool = True,
        anim_only: bool = False,
    ) -> dict:
        # 兼容使用默认产物的旧 Python 调用方。桌面接口显式指定目标格式。
        with self.kernel_lease(), self._asset_lock:
            fmt = store.select_format(self.supported_formats(entity_id),
                                      "motion" if anim_only else "model", export=True)
            return self.export_model(entity_id, model_id, fmt, target_dir, action_id, include_textures)

    def export_model(self, entity_id, model_id, fmt, target_dir, action_id=None, include_textures=True):
        with self.kernel_lease(), self._asset_lock:
            self.export_format(entity_id, fmt)
            anim_only = fmt == "fbx-animation"
            dest = self._export_files(target_dir)
            entity, model, action = self._selection(entity_id, model_id, action_id)
            if anim_only and not action:
                raise ValueError("请先选择一个动作后再导出骨骼动画。")
            dest.folder(entity.name)
            with_textures = include_textures and fmt == "fbx"
            source, _, textures = self.preview(
                entity_id, model_id, action_id, anim_only=anim_only,
                require_manifest=not entity.sample, model_format=None if anim_only else fmt,
            )
            if action:
                base = safe_name(source.stem if entity.sample else action["name"])
                stem = f"{base}_anim" if anim_only else base
            else:
                skin = model.get("variant_label") or ("武器" if model.get("is_weapon") else "默认外观")
                stem = safe_name(f"{entity.name}_{skin}")

            images = []
            if with_textures:
                names = self.bridge.diffuse_manifest(source)
                if names is None and entity.sample:
                    names = [t["name"] for t in textures if t["is_diffuse"]] or [
                        t["name"] for t in textures if not t["is_effect"]
                    ]
                if names is None:
                    raise RuntimeError("读取器未返回 FBX 材质清单，请重新编译 Bridge。")
                images = [scoped(source.parent, name) for name in names]
            return {**dest.model(entity.name, stem, source, images, fmt), "anim_only": bool(anim_only)}

    def export_textures(
        self,
        entity_id: str,
        model_id: str,
        target_dir: str | Path,
        filename: str | None = None,
    ) -> dict:
        with self.kernel_lease(), self._asset_lock:
            store.select_format(self.supported_formats(entity_id), "textures", export=True)
            dest = self._export_files(target_dir)
            entity, model, _ = self._selection(entity_id, model_id)
            dest.folder(entity.name)
            if entity.sample:
                source = model["path"]
            else:
                folder, _, _ = self.bridge.texture_context(entity.native, model, model.get("aux_refs") or entity.aux_refs)
                if filename is None or not scoped(folder, filename).is_file():
                    self.bridge.ensure_full_textures(entity.native, model, model.get("aux_refs") or entity.aux_refs,
                                                     **self._adapter.preview_options(model))
                source = self.bridge.cached_model(folder) or folder / "static.fbx"
            textures = self.bridge.list_preview_textures(source, self._adapter.classify_texture)
            if filename is not None:
                textures = [t for t in textures if t["name"] == filename]
                if not textures:
                    raise FileNotFoundError(f"找不到贴图：{filename}")
            if not textures:
                raise ValueError("当前模型没有可导出的贴图。")
            return dest.textures(entity.name, source.parent, textures, filename is not None)

    def export_media(self, media_id: str, target_dir: str | Path, library_id: str | None = None) -> dict:
        with self.kernel_lease(), self._media_file(media_id, library_id, export=True) as (png_path, item):
            dest = self._export_files(target_dir)
            folder = dest.folder(item["group"] or "2D")
            target = dest.unique(folder, safe_name(item["name"]), ".png")
            dest.copy([(png_path, target)])
            return {
                "path": str(target), "folder": str(folder),
                "export_root": str(dest.root), "name": target.name,
            }
