"""本地设置与已配置的游戏库。"""

from __future__ import annotations

from pathlib import Path

from games import get_adapter, resolve_adapter_for_directory
from . import __version__
from .bridge_client import SCAN_SCHEMA
from .catalog import CATALOG_SCHEMA
from .contracts import read_json, stable_id, write_json
from .thumb_store import THUMB_SCHEMA_VERSION


class ConfigStore:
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
        self._settings_error = ""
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
            if not isinstance(data, dict):
                raise ValueError("配置根节点必须为对象")
            if not isinstance(data.get("libraries", []), list):
                raise ValueError("游戏库列表格式错误")
            theme = data.get("theme", "dark")
            if theme not in ("light", "dark"):
                theme = "dark"

            libraries = []
            for raw_lib in data.get("libraries") or []:
                if not isinstance(raw_lib, dict) or not isinstance(raw_lib.get("adapter", ""), str):
                    raise ValueError("游戏库配置格式错误")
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
        except (ValueError, OSError, TypeError) as exc:
            self._settings_error = f"settings.json 读取失败，请修复后重启：{exc}"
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
        if self._settings_error:
            raise ValueError(self._settings_error)
        self.settings_file.parent.mkdir(parents=True, exist_ok=True)
        temp = self.settings_file.with_suffix(".pending")
        try:
            write_json(temp, config if config is not None else self._configured)
            temp.replace(self.settings_file)
        finally:
            temp.unlink(missing_ok=True)

    def kernel_status(self) -> dict:
        with self._lock:
            if self._switch_status:
                return {**self._switch_status, "reader_abi": dict(self._switch_status["reader_abi"])}
            catalog = self._catalog
            current = not catalog or (
                catalog.get("catalog_schema") == CATALOG_SCHEMA and catalog.get("scan_schema") == SCAN_SCHEMA
                and not catalog.get("needs_rescan") and self.bridge.sidecars_ready(catalog))
            return {
                **self.bridge.kernel_status(),
                "reader_abi": dict((self.bridge.view_reader or {}).get("reader_abi", {})),
                # 旧库可按原定位只读预览，但不能直接参与增量扫描。
                "compatible": current or self.bridge.legacy_ready(catalog),
                "needs_rescan": not current or bool(catalog and catalog.get("incomplete")),
            }

    def configuration(self) -> dict:
        with self._lock:
            kernel = self.kernel_status()
            active = self._active_lib()
            has_active = active is not None and bool(active.get("path"))
            sections = [s.to_dict() for s in self._adapter.sections()] if has_active or self.fixture_sample else []
            counts = {s["id"]: len(self._sections.get(s["id"], ())) for s in sections}
            version = ((self._catalog.get("version", "") if self._catalog else "") or active.get("version", "")) if has_active else ""
            return {
                "settings_error": self._settings_error,
                "app_version": __version__,
                "needs_rescan": kernel["needs_rescan"],
                "kernel": kernel,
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
                "reader_ready": kernel["ready"],
                "thumb_schema_version": THUMB_SCHEMA_VERSION,
            }

    def _save_preference(self, key, value):
        with self._lock:
            config = {**self._configured, key: value}
            self._save_config(config)
            self._configured = config

    def set_sidebar_collapsed(self, collapsed: bool) -> dict:
        self._save_preference("sidebar_collapsed", bool(collapsed))
        return {"sidebar_collapsed": bool(collapsed)}

    def set_theme(self, theme: str) -> dict:
        if theme not in ("light", "dark"):
            raise ValueError("不支持的主题。")
        self._save_preference("theme", theme)
        return {"theme": theme}

    def set_default_export_dir(self, folder: str) -> str:
        raw = str(folder or "").strip()
        if not raw:
            self._save_preference("default_export_dir", "")
            return ""
        target = self._validate_export_dir(raw)
        self._save_preference("default_export_dir", str(target))
        return str(target)
