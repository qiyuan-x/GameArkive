"""跨游戏通用资源库服务：多游戏库管理、适配器路由、3D 正视图封面缓存与选目录导出。"""

from __future__ import annotations

import base64
import tempfile
import time
from contextlib import contextmanager
from pathlib import Path
from threading import Lock, RLock

from games import get_adapter, resolve_adapter_for_directory
from games.mapping_store import clear_mapping_cache, set_user_mappings_root
from . import __version__
from .bridge_client import BridgeClient, SCAN_SCHEMA
from .export_files import ExportFiles
from .pe_icon import ensure_game_icon
from .contracts import AssetEntity, LibrarySnapshot, read_json, safe_name, scoped, stable_id, stamp, write_json


# v7: 原生标准渲染、全网格默认显示、Unity 表情 BlendShape 权重钳位修复
THUMB_SCHEMA_VERSION = 9
INDEX_SCHEMA = 11


class LibraryService:
    """通用多游戏资源库服务（按游戏隔离缓存、分组结果持久化秒切、移除自动清盘）。"""

    def __init__(self, home: Path | str, reader_dir: Path | str | None = None, sample_dir: Path | str | None = None):
        self.home = Path(home).resolve()
        self.bridge = BridgeClient(self.home, Path(reader_dir) if reader_dir else None)
        set_user_mappings_root(self.bridge.data / "mappings")
        self.settings_file = self.bridge.data / "settings.json"
        self.fixture_sample = Path(sample_dir).resolve() if sample_dir is not None else None

        self._lock = RLock()
        self._scan_lock = Lock()
        # 文件操作与换库互斥；预览、导出期间仍可查询配置和进度。
        self._asset_lock = RLock()
        self._catalog: dict | None = None
        self._last_preview: Path | None = None
        self._adapter = get_adapter("")
        self._entities: dict[str, AssetEntity] = {}
        self._sections: dict[str, list] = {}
        self._media_by_id: dict[str, dict] = {}
        self._thumb_meta: dict[str, dict] = {}
        self._configured = self._load_config()
        self.refresh()

    def close(self) -> None:
        self.bridge.close()

    def _default_library_entry(self, adapter_id: str, path: str = "", catalog: str = "", scopes=None, name: str = "", version: str = "") -> dict:
        adapter = get_adapter(adapter_id)
        entry_id = stable_id((adapter.id, path.casefold())) if path else f"default-{adapter.id}"
        return {
            "id": entry_id,
            "adapter": adapter.id,
            "name": name or adapter.name,
            "path": path,
            "catalog": catalog,
            "scopes": adapter.normalize_scopes(scopes),
            "version": version,
        }

    def _load_config(self) -> dict:
        default = {
            "theme": "dark",
            "sidebar_collapsed": False,
            "default_export_dir": "",
            "active_library": "",
            "libraries": [],
        }
        try:
            if not self.settings_file.is_file():
                return default
            data = read_json(self.settings_file)
            theme = data.get("theme", "dark")
            if theme not in ("light", "dark"):
                theme = "dark"

            libraries = []
            for raw_lib in data.get("libraries") or []:
                if not isinstance(raw_lib, dict):
                    continue
                lib_path = str(raw_lib.get("path") or "").strip()
                if not lib_path:
                    continue
                adapter_id = raw_lib.get("adapter")
                adapter = get_adapter(adapter_id) if adapter_id else resolve_adapter_for_directory(Path(lib_path))[0]
                lib_id = str(raw_lib.get("id") or stable_id((adapter.id, lib_path.casefold())))
                libraries.append({
                    "id": lib_id,
                    "adapter": adapter.id,
                    "name": str(raw_lib.get("name") or adapter.name),
                    "path": lib_path,
                    "catalog": str(raw_lib.get("catalog") or ""),
                    "scopes": raw_lib.get("scopes") or [s.id for s in adapter.sections()],
                    "version": str(raw_lib.get("version") or ""),
                })

            active_id = str(data.get("active_library") or (libraries[0]["id"] if libraries else ""))
            if libraries and not any(x["id"] == active_id for x in libraries):
                active_id = libraries[0]["id"]
            elif not libraries:
                active_id = ""

            export_dir = str(data.get("default_export_dir") or "").strip()
            return {
                "theme": theme,
                "sidebar_collapsed": bool(data.get("sidebar_collapsed", False)),
                "default_export_dir": export_dir,
                "active_library": active_id,
                "libraries": libraries,
            }
        except (ValueError, OSError):
            return default

    def _active_lib(self) -> dict | None:
        libs = self._configured["libraries"]
        if not libs:
            return None
        active_id = self._configured["active_library"]
        for item in libs:
            if item["id"] == active_id:
                return item
        return libs[0]

    def _save_config(self, config: dict | None = None) -> None:
        self.settings_file.parent.mkdir(parents=True, exist_ok=True)
        temp = self.settings_file.with_suffix(".pending")
        try:
            write_json(temp, config if config is not None else self._configured)
            temp.replace(self.settings_file)
        finally:
            temp.unlink(missing_ok=True)

    @contextmanager
    def _library_change(self):
        if not self._scan_lock.acquire(blocking=False):
            raise RuntimeError("正在更新游戏库，请等待完成或取消扫描。")
        try:
            yield
        finally:
            self._scan_lock.release()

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

    def configuration(self) -> dict:
        with self._lock:
            active = self._active_lib()
            has_active = active is not None and bool(active.get("path"))
            sections = [s.to_dict() for s in self._adapter.sections()] if has_active or self.fixture_sample else []
            counts = {s["id"]: len(self._sections.get(s["id"], ())) for s in sections}
            version = ((self._catalog.get("version", "") if self._catalog else "") or active.get("version", "")) if has_active else ""
            return {
                "app_version": __version__,
                "needs_rescan": bool(self._catalog and self._catalog.get("scan_schema") != SCAN_SCHEMA),
                "path": active["path"] if has_active else "",
                "theme": self._configured["theme"],
                "sidebar_collapsed": bool(self._configured.get("sidebar_collapsed", False)),
                "active_library": active["id"] if has_active else "",
                "libraries": [
                    {
                        "id": lib["id"],
                        "adapter": lib["adapter"],
                        "name": lib["name"],
                        "path": lib["path"],
                        "version": lib.get("version", ""),
                        "has_catalog": bool(lib.get("catalog")),
                    }
                    for lib in self._configured["libraries"]
                    if lib.get("path")
                ],
                "adapter": self._adapter.id if has_active else "",
                "game_name": (active.get("name") or self._adapter.name) if has_active else "",
                "bridge_game_type": ((self._catalog.get("profile") if self._catalog else "") or self._adapter.bridge_game_type) if has_active else "",
                "default_shader": "toon" if self.fixture_sample else self._adapter.default_shader,
                "sections": sections,
                "scanned_scopes": self._catalog.get("scopes", []) if (has_active and self._catalog) else [],
                "version": version,
                "counts": counts,
                "default_export_dir": self._configured["default_export_dir"],
                "cache_dir": str(self.bridge.libraries_root),
                "reader_ready": self.bridge.reader_ready(),
                "thumb_schema_version": THUMB_SCHEMA_VERSION,
            }

    def cache_usage(self) -> dict:
        return {"bytes": self.bridge.cache_bytes()}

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
        with self._library_change(), self._asset_lock, self._lock:
            target = next((x for x in self._configured["libraries"] if x["id"] == library_id), None)
            if target is None:
                raise ValueError("未找到目标游戏库。")
            loaded = self._load_snapshot(target)
            self.bridge.stop_library_jobs()
            self._commit_selection(self._configured["libraries"], target, loaded)
            return self.configuration()

    def remove_library(self, library_id: str) -> dict:
        with self._library_change(), self._asset_lock, self._lock:
            libs = [x for x in self._configured["libraries"] if x["id"] != library_id]
            if len(libs) == len(self._configured["libraries"]):
                raise ValueError("未找到目标游戏库。")
            target = next((x for x in libs if x["id"] == self._configured["active_library"]), libs[0] if libs else None)
            loaded = self._load_snapshot(target)
            self._commit_selection(libs, target, loaded)
            self.bridge.remove_library_storage(library_id)
            return self.configuration()

    def set_sidebar_collapsed(self, collapsed: bool) -> dict:
        with self._lock:
            self._configured["sidebar_collapsed"] = bool(collapsed)
            self._save_config()
        return {"sidebar_collapsed": self._configured["sidebar_collapsed"]}

    def detect_directory(self, folder: str) -> dict:
        game_path = self.bridge.validate_game_root(folder)
        adapter, info = resolve_adapter_for_directory(game_path)
        return {
            "path": str(game_path),
            "adapter": adapter.id,
            "game_name": info.game_name,
            "bridge_game_type": info.bridge_game_type,
            "version": info.version,
            "sections": [s.to_dict() for s in adapter.sections()],
        }

    def set_theme(self, theme: str) -> dict:
        if theme not in ("light", "dark"):
            raise ValueError("不支持的主题。")
        with self._lock:
            self._configured["theme"] = theme
            self._save_config()
        return {"theme": theme}

    def set_default_export_dir(self, folder: str) -> str:
        raw = str(folder or "").strip()
        if not raw:
            with self._lock:
                self._configured["default_export_dir"] = ""
                self._save_config()
            return ""
        target = self._validate_export_dir(raw)
        with self._lock:
            self._configured["default_export_dir"] = str(target)
            self._save_config()
        return str(target)

    def clear_cache(self, all_libraries: bool = False) -> dict:
        with self._library_change(), self._asset_lock, self._lock:
            active = self._active_lib()
            if all_libraries:
                self.bridge.clear_cache()
                # 清除全部库的目录记录与内存快照；偏好设置和用户映射不属于游戏库数据。
                self._commit_selection([], None, self._load_snapshot(None))
            elif active:
                self.bridge.clear_cache(active["id"])
                self._thumb_meta = {}
            return self.configuration()

    def sync_directory(self, folder: str | None = None, scopes: list[str] | None = None, adapter_id: str | None = None) -> dict:
        with self._library_change():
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
                target["catalog"] = report["id"]
                target["version"] = report.get("version") or target["version"]
                target["scopes"] = report.get("scopes", scan_scopes)
                self.bridge.progress = {"phase": "grouping"}
                try:
                    loaded = self._load_snapshot(target, staging if staging.is_dir() else None)
                    if loaded[0] is None or loaded[0]["id"] != report["id"]:
                        raise ValueError("新索引与扫描结果不一致，未切换游戏库。")
                    with self._asset_lock, self._lock:
                        self.bridge.check_cancelled()
                        if not staging.is_dir() and active and active["id"] != library_id:
                            self.bridge.stop_library_jobs()
                        with self.bridge.publish_catalog(library_id, staging):
                            self._commit_selection(libraries, target, loaded)
                        counts = {s.id: len(self._sections.get(s.id, ())) for s in self._adapter.sections()}
                finally:
                    self.bridge.progress = {}
            return {**report, "library_id": library_id, "game_name": target["name"], "counts": counts, "path": game_str}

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

    def _locate_catalog_paths(self, library_id: str) -> tuple[Path | None, Path | None]:
        if not library_id:
            return None, None
        lib_cat_dir = self.bridge.library_catalog_dir(library_id)
        backup = lib_cat_dir.with_name("catalog.previous")
        if not lib_cat_dir.exists() and backup.is_dir():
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
        meta = {
            "id": raw_catalog["id"],
            "library_id": library_id or str(raw_catalog.get("library_id") or ""),
            "root": raw_catalog["root"],
            "scan_schema": raw_catalog.get("scan_schema", 0),
            "revision": raw_catalog.get("revision", ""),
            "adapter": raw_catalog.get("adapter", ""),
            "profile": raw_catalog.get("profile", ""),
            "version": raw_catalog.get("version", ""),
            "scopes": list(raw_catalog.get("scopes") or []),
            "files": raw_catalog.get("files") or {},
        }
        return meta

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
            payload = read_json(index_file)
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
            if not isinstance(native_meta, dict) or not native_meta.get("id") or not native_meta.get("root"):
                return None
            if active and not self._catalog_matches(active, native_meta):
                return None
            if active and active.get("id"):
                native_meta["library_id"] = active["id"]
            snap = LibrarySnapshot.from_index_dict(payload.get("snapshot") or {}, native=native_meta)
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
        temp = index_file.with_suffix(".pending")
        try:
            write_json(temp, {
                "schema_version": INDEX_SCHEMA,
                "source_stamp": stamp(catalog_file),
                "adapter_id": adapter.id,
                "adapter_salt": salt,
                "native_meta": native_meta,
                "snapshot": snap.to_index_dict(),
            })
            temp.replace(index_file)
        finally:
            temp.unlink(missing_ok=True)

    def _load_snapshot(self, active: dict | None, staged: Path | None = None):
        """只准备候选快照，不修改正在使用的游戏库。"""
        if not active:
            return None, get_adapter(""), LibrarySnapshot()
        lib_id = active["id"]
        if staged:
            catalog_file, index_file = staged / "catalog.json", staged / "library_index.json"
        else:
            catalog_file, index_file = self._locate_catalog_paths(lib_id)
            persisted = self._try_load_persisted_index(index_file, catalog_file, active)
            if persisted is not None:
                return persisted
        raw = read_json(catalog_file) if staged else self.bridge.load_catalog(lib_id)
        if not raw or not self._catalog_matches(active, raw):
            return None, get_adapter(active["adapter"]), LibrarySnapshot()
        adapter = self._resolve_catalog_adapter(raw, active)
        native = self._extract_native_meta(raw, lib_id)
        # 映射指纹与分组必须来自同一版本；不能把 1.5 秒内的旧名称写入新快照。
        salt = adapter.effective_salt()
        clear_mapping_cache()
        snap = adapter.build_library(raw)
        if salt != adapter.effective_salt():
            raise RuntimeError("分组期间映射表已变化，请重新加载游戏库。")
        for entity in snap.entities.values():
            entity.native = native
        try:
            if native["scan_schema"] == SCAN_SCHEMA:
                self._save_persisted_index(index_file, catalog_file, native, adapter, snap, salt)
        except OSError:
            # 已有库在只读时仍可浏览，新扫描必须完整落盘后才能提交。
            if staged:
                raise
        return native, adapter, snap

    def _install_snapshot(self, loaded) -> None:
        self._catalog, self._adapter, snap = loaded
        self._thumb_meta = self._load_thumb_meta()
        self._entities = snap.entities
        self._sections = snap.sections
        self._media_by_id = snap.media_by_id
        if self.fixture_sample:
            sample = self._sample_entity(self.fixture_sample)
            if sample:
                self._entities[sample.id] = sample
                self._sections.setdefault(sample.section, []).insert(0, sample)

    def _commit_selection(self, libraries, active, loaded) -> None:
        config = {**self._configured, "libraries": libraries, "active_library": active["id"] if active else ""}
        self._save_config(config)
        self._configured = config
        self._install_snapshot(loaded)

    def refresh(self) -> list[dict]:
        with self._asset_lock, self._lock:
            self._install_snapshot(self._load_snapshot(self._active_lib()))
            return self.section_items(self._adapter.default_section_id())

    @staticmethod
    def _media_card(item: dict) -> dict:
        fields = ("id", "name", "group", "kind", "width", "height", "number", "rarity",
                  "path_name", "part_label", "english_name", "subtitle")
        card = {k: item[k] for k in fields if k in item}
        card["raw_name"] = item.get("raw_name", item["name"])
        if item.get("parts"):
            card["parts"] = [LibraryService._media_card(p) for p in item["parts"]]
        return card

    @staticmethod
    def _entity_matches(card: dict, term: str) -> bool:
        return term in " ".join((
            card["name"], card["english_name"], card["full_name"], card["code"],
            *card["model_names"], *card["variants"], *card.get("search_aliases", ()),
        )).casefold()

    @staticmethod
    def _media_matches(item: dict, term: str) -> bool:
        parts = [str(p.get("raw_name") or p.get("name") or "") for p in (item.get("parts") or ())]
        fields = (
            item.get("name", ""), item.get("raw_name", ""), item.get("english_name", ""),
            item.get("subtitle", ""), item.get("number", ""), item.get("path_name", ""),
            *parts,
        )
        return any(term in str(v).casefold() for v in fields if v)

    def section_items(self, section: str | None = None, limit: int | None = None, query: str = "") -> list[dict]:
        with self._lock:
            sec_id = section or self._adapter.default_section_id()
            spec = self._adapter.section_spec(sec_id)
            items = self._sections.get(sec_id, ())
            if spec and spec.view_mode == "media_2d":
                if query:
                    term = query.strip().casefold()
                    return [self._media_card(item) for item in items if self._media_matches(item, term)]
                return [self._media_card(item) for item in items[:limit]]
            if query:
                term = query.strip().casefold()
                cards = (e.card() for e in items)
                return [c for c in cards if self._entity_matches(c, term)]
            return [e.card() for e in items[:limit]]

    def search_indexed(self, query: str, limit_per_section: int = 80) -> list[dict]:
        """跨所有已建索引的游戏库检索 3D 与 2D 条目，直接读取持久化索引表，不触发磁盘扫描。"""
        term = str(query or "").strip().casefold()
        if not term:
            return []
        max_items = max(1, int(limit_per_section))
        with self._lock:
            active = self._active_lib()
            active_id = active["id"] if active else ""
            libs = list(self._configured["libraries"])

            def _search_snapshot(lib_id: str, game_name: str, version: str, adapter, sec_map: dict, thumb_meta: dict) -> list[dict]:
                blocks: list[dict] = []
                for spec in adapter.sections():
                    raw_items = sec_map.get(spec.id, ())
                    if not raw_items:
                        continue
                    matched_cards: list[dict] = []
                    total_hits = 0
                    if spec.view_mode == "media_2d":
                        for item in raw_items:
                            if not self._media_matches(item, term):
                                continue
                            total_hits += 1
                            if len(matched_cards) < max_items:
                                card = self._media_card(item)
                                card["library_id"] = lib_id
                                matched_cards.append(card)
                    else:
                        for entity in raw_items:
                            card = entity.card()
                            if not self._entity_matches(card, term):
                                continue
                            total_hits += 1
                            if len(matched_cards) < max_items:
                                card["library_id"] = lib_id
                                card["_thumb_info"] = self._thumb_info_for_entity(entity, lib_id, thumb_meta, adapter)
                                matched_cards.append(card)
                    if matched_cards:
                        blocks.append({
                            "library_id": lib_id,
                            "game_name": game_name,
                            "adapter": adapter.id,
                            "version": version,
                            "section": spec.to_dict(),
                            "total": total_hits,
                            "items": matched_cards,
                        })
                return blocks

            results: list[dict] = []
            # 当前激活库排在最前，其余已建立索引的库紧随其后
            ordered_libs = sorted(libs, key=lambda x: (0 if x.get("id") == active_id else 1))
            for lib in ordered_libs:
                lib_id = lib.get("id") or ""
                if not lib.get("path"):
                    continue
                if lib_id == active_id and self._catalog is not None:
                    version = self._catalog.get("version", "") or lib.get("version", "")
                    results.extend(_search_snapshot(
                        lib_id, lib.get("name") or self._adapter.name, version,
                        self._adapter, self._sections, self._thumb_meta,
                    ))
                    continue
                if not lib.get("catalog"):
                    continue
                native, adapter, snap = self._load_snapshot(lib)
                if not native:
                    continue
                tmeta = self._load_thumb_meta(lib_id)
                version = native.get("version", "") or lib.get("version", "")
                results.extend(_search_snapshot(
                    lib_id, lib.get("name") or adapter.name, version,
                    adapter, snap.sections, tmeta,
                ))
            return results

    def entity_detail(self, entity_id: str) -> dict:
        return self._adapter.entity_detail(self._get(entity_id))

    # ==================== 3D 全身正视图封面缓存与手动刷新 ====================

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

    # ==================== 预览与用户自选目录导出 ====================

    def _get(self, entity_id: str) -> AssetEntity:
        if entity_id not in self._entities:
            raise ValueError("该条目不存在，请返回列表刷新。")
        return self._entities[entity_id]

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
    ) -> tuple[Path, str | None, list[dict]]:
        anim_only = anim_only or (motion_only and action_id is not None)
        with self._asset_lock:
            entity, model, action = self._selection(entity_id, model_id, action_id)
            adapter = self._adapter
            if entity.sample:
                file_path = (action or model)["path"]
                if not file_path.is_file():
                    raise FileNotFoundError(f"找不到模型文件：{file_path}")
            else:
                rebase_bone = adapter.rebase_bone_for_clip(action["name"]) if action else None
                file_path = self.bridge.preview_fbx(
                    entity.native,
                    model,
                    action,
                    aux_cabs=model.get("aux_cabs") or entity.aux_cabs,
                    all_textures=all_textures,
                    force_refresh=force_refresh,
                    rebase_bone=rebase_bone,
                    background=background,
                    require_manifest=require_manifest,
                    **adapter.preview_options(model),
                    anim_only=bool(anim_only and action),
                    motion_only=motion_only,
                    include_expressions=include_expressions,
                )
            if not anim_only and not background:
                self._last_preview = file_path
            textures = [] if (anim_only and action) else self.bridge.list_preview_textures(file_path, self._adapter.classify_texture)
            if not entity.sample and not anim_only and not all_textures and not background and not require_manifest:
                # 前台秒开 BaseColor 后，立即入队低占用后台断点补全剩余贴图（法线/遮罩/光照/MatCap）
                self.bridge.enqueue_full_textures(
                    entity.native,
                    model,
                    aux_cabs=model.get("aux_cabs") or entity.aux_cabs,
                    **self._adapter.preview_options(model),
                )
            return file_path, (action["label"] if action else None), textures

    def model_textures(self, entity_id: str, model_id: str | None = None) -> tuple[Path | None, list[dict], bool, bool]:
        """查询当前模型缓存目录中的已落盘贴图列表，以及后台补全完成状态 (complete, pending)。"""
        with self._asset_lock:
            entity, model, _ = self._selection(entity_id, model_id, None)
            if entity.sample:
                fbx_file = model["path"]
                return fbx_file, self.bridge.list_preview_textures(fbx_file, self._adapter.classify_texture), True, False
            folder = self.bridge.model_cache_folder(entity.native, model)
            complete, pending = self.bridge.full_textures_state(
                folder, entity.native.get("revision", ""), self._adapter.preview_material_version(model))
            if not complete and not pending and folder.is_dir() and not self.bridge.texture_error(folder):
                # 若上次中途退出导致未写完整标记，重进查看器时自动续传剩余贴图
                pending = self.bridge.enqueue_full_textures(
                    entity.native,
                    model,
                    aux_cabs=model.get("aux_cabs") or entity.aux_cabs,
                    **self._adapter.preview_options(model),
                )
            fbx_file = self._last_preview
            if not fbx_file or fbx_file.parent != folder or not fbx_file.is_file():
                fbx_file = next((p for p in sorted(folder.glob("*.fbx")) if not p.name.startswith("anim_")
                                 and not p.name.endswith(".pending.fbx")), None)
            if fbx_file is None:
                return None, [], complete, pending
            return fbx_file, self.bridge.list_preview_textures(fbx_file, self._adapter.classify_texture), complete, pending

    def preview_companion_idle(
        self,
        entity_id: str,
        model_id: str,
        companion_code: str,
        background: bool = False,
        match_action_name: str = "",
    ) -> tuple[Path, str] | None:
        """由当前游戏决定是否有同行者，以及适用的动作和表情。"""
        with self._asset_lock:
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
                aux_cabs=model.get("aux_cabs") or entity.aux_cabs,
                all_textures=False,
                force_refresh=False,
                rebase_bone=adapter.rebase_bone_for_clip(action["name"]),
                background=bool(background),
                motion_only=True,
                include_expressions=include_expressions,
            )
            return fbx_path, action["label"]

    def _resolve_media(self, media_id: str, library_id: str | None = None) -> tuple[dict, dict]:
        if (self._catalog and (not library_id or self._catalog.get("library_id") == library_id)
                and media_id in self._media_by_id):
            return self._catalog, self._media_by_id[media_id]
        for lib in self._configured["libraries"]:
            if library_id and lib.get("id") != library_id:
                continue
            if not lib.get("catalog"):
                continue
            native, _, snap = self._load_snapshot(lib)
            if native and media_id in snap.media_by_id:
                return native, snap.media_by_id[media_id]
        raise ValueError("未找到该 2D 图片。")

    def preview_media(self, media_id: str, library_id: str | None = None) -> tuple[Path, dict]:
        with self._asset_lock:
            catalog, item = self._resolve_media(media_id, library_id)
            png_path = self.bridge.preview_image(catalog, item)
            return png_path, item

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
        with self._asset_lock:
            dest = self._export_files(target_dir)
            entity, model, action = self._selection(entity_id, model_id, action_id)
            if anim_only and not action:
                raise ValueError("请先选择一个动作后再导出骨骼动画。")
            dest.folder(entity.name)
            with_textures = include_textures and not anim_only
            source, _, textures = self.preview(
                entity_id, model_id, action_id, anim_only=anim_only,
                require_manifest=with_textures and not entity.sample,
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
            return {**dest.model(entity.name, stem, source, images), "anim_only": bool(anim_only)}

    def export_textures(
        self,
        entity_id: str,
        model_id: str,
        target_dir: str | Path,
        filename: str | None = None,
    ) -> dict:
        with self._asset_lock:
            dest = self._export_files(target_dir)
            entity, model, _ = self._selection(entity_id, model_id)
            dest.folder(entity.name)
            if entity.sample:
                source = model["path"]
            else:
                folder = self.bridge.model_cache_folder(entity.native, model)
                if filename is None or not scoped(folder, filename).is_file():
                    self.bridge.ensure_full_textures(entity.native, model, model.get("aux_cabs") or entity.aux_cabs,
                                                     **self._adapter.preview_options(model))
                source = next((f for f in sorted(folder.glob("*.fbx")) if not f.name.startswith("anim_")),
                              folder / "static.fbx")
            textures = self.bridge.list_preview_textures(source, self._adapter.classify_texture)
            if filename is not None:
                textures = [t for t in textures if t["name"] == filename]
                if not textures:
                    raise FileNotFoundError(f"找不到贴图：{filename}")
            if not textures:
                raise ValueError("当前模型没有可导出的贴图。")
            return dest.textures(entity.name, source.parent, textures, filename is not None)

    def export_media(self, media_id: str, target_dir: str | Path, library_id: str | None = None) -> dict:
        with self._asset_lock:
            dest = self._export_files(target_dir)
            png_path, item = self.preview_media(media_id, library_id=library_id)
            folder = dest.folder(item["group"] or "2D")
            target = dest.unique(folder, safe_name(item["name"]), ".png")
            dest.copy([(png_path, target)])
            return {
                "path": str(target), "folder": str(folder),
                "export_root": str(dest.root), "name": target.name,
            }
