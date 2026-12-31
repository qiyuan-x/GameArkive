"""模型和图片预览、缓存键与提取清单。"""

from __future__ import annotations

import shutil
import threading
from collections.abc import Callable
from pathlib import Path

from .contracts import IMAGE_EXT, read_json, scoped, stable_id, stamp, write_json


PREVIEW_CACHE_SCHEMA = "v4"
TEXTURE_LABELS = {
    "basecolor": "BaseColor", "normal": "法线", "normal_light": "法线/光照",
    "light": "光照", "effect": "特效/查找表", "mask": "遮罩", "other": "其他",
}


class PreviewCache:
    @staticmethod
    def preview_key(version, model_id, source_stamp):
        return stable_id((PREVIEW_CACHE_SCHEMA, version, model_id, source_stamp))

    def model_cache_folder(self, catalog: dict, model: dict) -> Path:
        lib_id = str(catalog.get("library_id") or "").strip()
        base_preview = self.library_preview_dir(lib_id)
        # 资源 ID 保持稳定，产物随本库的包集合版本失效（包括间接依赖）。
        version = catalog.get("revision") or catalog["id"]
        model_key = self.preview_key(version, model["id"], catalog["files"][model["source"]])
        return scoped(base_preview, model_key)

    def invalidate_model_cache(self, catalog: dict, model: dict) -> None:
        if not catalog or not model or model.get("source") not in catalog.get("files", {}):
            return
        folder = self.model_cache_folder(catalog, model)
        self.forget_folder(folder)
        if folder.exists():
            self.stop_library_jobs(catalog["library_id"])
            shutil.rmtree(folder)

    @staticmethod
    def texture_manifest(fbx: Path) -> dict | None:
        """只信任对应这个 FBX 的材质清单，旧缓存缺失时可按需重建。"""
        try:
            data = read_json(fbx.with_suffix(".textures.json"))
            names = data["diffuse_files"]
            if data["fbx_stamp"] == stamp(fbx) and isinstance(names, list) and all(
                isinstance(name, str) and Path(name).name == name and name.lower().endswith(".png")
                for name in names
            ):
                return data
        except (KeyError, OSError, TypeError, ValueError):
            pass
        return None

    @classmethod
    def extraction_info(cls, fbx: Path) -> dict:
        """补图共享材质状态，几何和绑定始终来自本次选中的 FBX/动作。"""
        manifest = cls.texture_manifest(fbx) or {}
        status = dict(manifest.get("status", {}))
        diagnostics = dict(manifest.get("diagnostics", {}))
        terminal = {} if manifest.get("anim_only") else cls.texture_terminal(
            fbx.parent, manifest.get("revision", ""), manifest.get("material_version", 0))
        for key in ("material", "texture"):
            if key in terminal.get("extraction", {}):
                status[key] = terminal["extraction"][key]
        counts = terminal.get("diagnostics", {})
        for key in ("materials", "unresolved_refs", "missing_sources", "dependency_truncated"):
            if key in counts:
                diagnostics[key] = counts[key]
        if counts.get("stale_index_sources"):
            diagnostics["stale_index_sources"] = sorted(
                set(diagnostics.get("stale_index_sources", ())) | set(counts["stale_index_sources"]))
        return {
            "materials": manifest.get("materials", {}),
            "status": status,
            "diagnostics": diagnostics,
            "degraded": terminal.get("status") in ("degraded", "unresolved"),
        }

    @classmethod
    def diffuse_manifest(cls, fbx: Path) -> list[str] | None:
        data = cls.texture_manifest(fbx)
        return data["diffuse_files"] if data is not None else None

    def preview_fbx(
        self,
        catalog: dict,
        model: dict,
        clip: dict | None = None,
        aux_cabs: tuple = (),
        all_textures: bool = False,
        force_refresh: bool = False,
        rebase_bone: str | None = None,
        background: bool = False,
        anim_only: bool = False,
        require_manifest: bool = False,
        material_version: int = 0,
        texture_slots: tuple[str, ...] = (),
        material_properties: tuple[str, ...] = (),
        diffuse_slots: tuple[str, ...] = (),
        non_diffuse_patterns: tuple[str, ...] = (),
        motion_only: bool = False,
        include_expressions: bool = False,
    ) -> Path:
        motion_only = bool(motion_only and clip)
        anim_only = anim_only or motion_only
        game_path = self.validate_game_root(catalog["root"])
        model_src = scoped(game_path, model["source"])
        if stamp(model_src) != catalog["files"].get(model["source"]):
            raise RuntimeError("游戏文件已变化，请在库管理中重新扫描。")
        base_clip = clip.get("base_clip") if clip else None
        requires_base = bool(clip and clip.get("requires_base_clip"))
        if requires_base and not base_clip:
            raise RuntimeError("缺少必需的基础动作，请更新游戏库。")
        extra_clips = [ec for ec in (clip.get("extra_clips") or ()) if isinstance(ec, dict)] if clip else []
        for dependency in (clip, base_clip, *extra_clips):
            if dependency and stamp(scoped(game_path, dependency["source"])) != catalog["files"].get(dependency["source"]):
                raise RuntimeError("游戏文件已变化，请在库管理中重新扫描。")

        folder = self.model_cache_folder(catalog, model)
        options = dict(material_version=material_version, texture_slots=texture_slots,
                       material_properties=material_properties, diffuse_slots=diffuse_slots,
                       non_diffuse_patterns=non_diffuse_patterns)
        fbx_name = "static.fbx"
        if clip:
            key = clip["id"]
            if base_clip or extra_clips:
                # 合并策略更新只使多片段缓存失效，不影响原始模型和单段动作。
                key_parts = ["merge-body-v1" if requires_base else "merge-v3", key]
                if base_clip:
                    key_parts.extend((base_clip["source"], base_clip.get("cab", ""), base_clip["path_id"]))
                for ec in extra_clips:
                    key_parts.extend((ec["source"], ec.get("cab", ""), ec["path_id"]))
                key = stable_id(tuple(key_parts))
            fbx_name = f"{'anim' if anim_only else 'clip'}_{key}.fbx"
            if motion_only:
                fbx_name = f"motion1_{'face' if include_expressions else 'rig'}_{key}.motion"
        target_fbx = folder / fbx_name

        def usable(path: Path) -> bool:
            if not path.is_file():
                return False
            if not motion_only:
                return path.stat().st_size > 128
            with path.open('rb') as stream:
                return stream.read(4) == b"GRM1"

        inflight_key = str(folder)

        with self._inflight_lock:
            key_lock = self._folder_locks.setdefault(inflight_key, threading.Lock())

        with key_lock:
            if force_refresh and not anim_only and folder.exists():
                self.invalidate_model_cache(catalog, model)

            if not force_refresh and usable(target_fbx):
                manifest = self.texture_manifest(target_fbx)
                current = (manifest is not None and "status" in manifest and "diagnostics" in manifest
                           and (not requires_base or manifest["status"].get("binding") == "ok")
                           and manifest.get("revision") == catalog.get("revision", "")
                           and (anim_only or manifest.get("material_version") == material_version)
                           and all((folder / name).is_file() for name in manifest["diffuse_files"]))
                if current:
                    if all_textures and not anim_only:
                        self.ensure_full_textures(catalog, model, aux_cabs, **options)
                    if not background:
                        self.preview_progress = {"active": False, "stage": "加载模型…", "pct": 70}
                    return target_fbx

            folder.mkdir(parents=True, exist_ok=True)
            maps_bin = self.catalog_maps_bin(catalog)
            sorted_aux = sorted(
                aux_cabs,
                key=lambda c: (int(c.get("rank", 1)), "Persistent/" not in c.get("source", "")),
            )
            # 同一模型的表情只依赖已解析的蒙皮网格；CAB 必须来自当前索引，不能使用缓存提供的路径。
            shape_file = folder / ".motion_shapes.json"
            known_shapes = False
            if motion_only and include_expressions and shape_file.is_file():
                try:
                    shapes = set(read_json(shape_file)["cabs"])
                except (OSError, ValueError, KeyError, TypeError):
                    shapes = set()
                needed = {}
                for entry in sorted_aux:
                    if entry.get("cab") in shapes:
                        needed.setdefault(entry["cab"], entry)
                if needed:
                    sorted_aux = list(needed.values())
                    known_shapes = True
            game_type = catalog.get("profile") or "Normal"
            pending = target_fbx.with_suffix(".pending" + target_fbx.suffix)
            payload = {
                "cmd": "export_fbx",
                "entry_ref": clip["id"] if anim_only and clip else model["id"],
                "model_ref": model["id"],
                **options,
                "model_source": model["source"],
                "model_id": str(model["path_id"]),
                "model_offset": str(model.get("offset", -1)),
                "model_cab": str(model.get("cab") or ""),
                "clip_source": clip["source"] if clip else "",
                "clip_id": str(clip["path_id"]) if clip else "",
                "clip_offset": str(clip.get("offset", -1)) if clip else "-1",
                "clip_cab": str(clip.get("cab") or "") if clip else "",
                "base_clip_cab": str(base_clip.get("cab") or "") if base_clip else "",
                "required_base_paths": model.get("core_body_paths", ()) if requires_base else (),
                "base_clip_source": base_clip["source"] if isinstance(base_clip, dict) else "",
                "base_clip_id": str(base_clip["path_id"]) if isinstance(base_clip, dict) else "",
                "base_clip_offset": str(base_clip.get("offset", -1)) if isinstance(base_clip, dict) else "-1",
                "extra_clips": [
                    {
                        "source": ec["source"],
                        "id": str(ec["path_id"]),
                        "cab": ec.get("cab", ""),
                        "offset": str(ec.get("offset", -1)),
                    }
                    for ec in extra_clips
                ],
                "aux_cabs": [dict(c, offset=str(c["offset"])) for c in sorted_aux[:320]],
                "aux_truncated": len(sorted_aux) > 320,
                "output": str(pending),
                "anim_only": bool(anim_only and clip),
                "motion_only": motion_only,
                "include_expressions": bool(motion_only and include_expressions),
                "known_shapes": known_shapes,
                "static_mesh": bool(model.get("static_mesh") and not clip),
                "skip_external_shaders": bool(model.get("skip_external_shaders")),
                "all_textures": bool(all_textures),
                "low_priority": bool(background),
                "rebase": bool(clip and rebase_bone),
                "rebase_bone": rebase_bone or "",
            }

            def _on_prog(stage: str, pct: int):
                if not background:
                    self.preview_progress = {"active": True, "stage": stage, "pct": pct}

            if not background:
                self.preview_progress = {"active": True, "stage": "读取模型…", "pct": 5}
            try:
                result = self.daemon.request(game_path, maps_bin, game_type, payload, on_progress=_on_prog, background=background)
                if requires_base and result.get("status", {}).get("binding") != "ok":
                    raise RuntimeError("必需的基础动作未绑定，无法播放。")
                if not usable(pending):
                    raise RuntimeError("未生成预览轨道，请更新读取器。" if motion_only else "未能生成可预览的模型。")
                if require_manifest and "diffuse_files" not in result:
                    raise RuntimeError("读取器未返回 FBX 材质清单，请重新编译 Bridge。")
                pending.replace(target_fbx)
                if not known_shapes and result.get("shape_cabs"):
                    write_json(shape_file, {"cabs": result["shape_cabs"]})
                if "diffuse_files" in result or "status" in result:
                    manifest = target_fbx.with_suffix(".textures.json")
                    temp = manifest.with_suffix(".pending")
                    write_json(temp, {
                        "fbx_stamp": stamp(target_fbx),
                        "diffuse_files": result.get("diffuse_files", []),
                        "status": result.get("status", {}),
                        "diagnostics": result.get("diagnostics", {}),
                        "revision": catalog.get("revision", ""),
                        "anim_only": anim_only,
                        "materials": result.get("materials", {}),
                        "material_version": material_version,
                    })
                    temp.replace(manifest)
                    status = result.get("status", {})
                    if (not anim_only and status.get("material") in ("none", "unresolved")
                            and result.get("diagnostics", {}).get("materials") == 0):
                        self._save_terminal(folder, catalog.get("revision", ""), material_version, result, [])
                if all_textures and not anim_only:
                    self.ensure_full_textures(catalog, model, aux_cabs, **options)
            finally:
                pending.unlink(missing_ok=True)
                target_fbx.with_suffix(".textures.pending").unlink(missing_ok=True)
                if not background:
                    self.preview_progress = {"active": False, "stage": "加载模型…", "pct": 70}

            return target_fbx

    def preview_image(self, catalog: dict, item: dict, out_png: Path | None = None) -> Path:
        game_path = self.validate_game_root(catalog["root"])
        src_path = scoped(game_path, item["source"])
        if stamp(src_path) != catalog["files"].get(item["source"]):
            raise RuntimeError("游戏文件已变化，请在库管理中重新扫描。")

        if out_png is None:
            lib_id = str(catalog.get("library_id") or "").strip()
            art_dir = scoped(self.library_preview_dir(lib_id), "media2d")
            art_dir.mkdir(parents=True, exist_ok=True)
            key = stable_id((item["id"], catalog["revision"])) if catalog.get("revision") else item["id"]
            out_png = art_dir / f"{key}.png"
        else:
            out_png = Path(out_png)
            out_png.parent.mkdir(parents=True, exist_ok=True)
        if out_png.is_file() and out_png.stat().st_size > 64:
            return out_png

        maps_bin = self.catalog_maps_bin(catalog)
        game_type = catalog.get("profile") or "Normal"
        pending = out_png.with_suffix(".part")
        try:
            self.daemon.request(game_path, maps_bin, game_type, {
                "cmd": "export_image",
                "entry_ref": item["id"],
                "source": item["source"],
                "path_id": str(item["path_id"]),
                "offset": str(item.get("offset", -1)),
                "cab": str(item.get("cab") or ""),
                "output": str(pending),
            })
            if not pending.is_file() or pending.stat().st_size <= 64:
                raise RuntimeError("2D 图片解码失败。")
            pending.replace(out_png)
        finally:
            pending.unlink(missing_ok=True)
        return out_png

    def list_preview_textures(self, fbx_path: Path, classify: Callable[[str], str]) -> list[dict]:
        folder = Path(fbx_path).resolve().parent
        if not folder.is_dir():
            return []
        textures = []
        bound = {name.casefold() for name in self.diffuse_manifest(fbx_path) or ()}
        for item in folder.iterdir():
            if not item.is_file() or item.suffix.lower() not in IMAGE_EXT:
                continue
            name = item.name.casefold()
            kind = "basecolor" if name in bound else classify(name)
            textures.append({
                "name": item.name,
                "bytes": item.stat().st_size,
                "kind": TEXTURE_LABELS[kind],
                "category": "basecolor" if kind == "basecolor" else "other",
                "is_effect": kind == "effect",
                "is_diffuse": kind == "basecolor",
            })
        textures.sort(key=lambda t: (not t["is_diffuse"], t["is_effect"], t["name"].casefold()))
        return textures
