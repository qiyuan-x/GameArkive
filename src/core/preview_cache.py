"""模型和图片预览、缓存键与提取清单。"""

from __future__ import annotations

import struct
import tempfile
import threading
from collections.abc import Callable
from pathlib import Path

from . import artifact_store as store
from .artifact_store import PREVIEW_CACHE_SCHEMA
from .contracts import IMAGE_EXT, read_json, scoped, stamp, write_json
from .fs_utils import is_reparse
from .kernel_gate import kernel_task
from .reader_protocol import ReaderProtocolError, verify_files


TEXTURE_LABELS = {
    "basecolor": "BaseColor", "normal": "法线", "normal_light": "法线/光照",
    "light": "光照", "effect": "特效/查找表", "mask": "遮罩", "other": "其他",
}


class PreviewCache:
    def _artifact_dir(self, identity):
        base = self.library_preview_dir(identity["library_id"])
        path = base / store.digest(identity)
        if scoped(base, path.name) != path:
            raise ValueError("预览目录被重定向。")
        return path

    def model_cache_folder(self, catalog: dict, model: dict) -> Path:
        return self._artifact_dir(store.owner(catalog, model))

    @staticmethod
    def cached_model(folder: Path) -> Path | None:
        for name, group in store.manifest(folder).get("artifacts", {}).items():
            if group.get("role") == "model" and store.valid_batch(folder, name):
                return folder / name
        return None

    @kernel_task
    def invalidate_model_cache(self, catalog: dict, model: dict) -> None:
        if not catalog or not model:
            return
        folder = self.model_cache_folder(catalog, model)
        if folder.exists() and self.forget_folder(folder) is not False:
            self.stop_library_jobs(catalog["library_id"])
            files = store.owned_files(folder, store.manifest(folder), verify=True)
            if files:
                for path, _ in files:
                    path.unlink()
                folder.rmdir()

    @staticmethod
    def texture_manifest(fbx: Path) -> dict | None:
        """只信任对应这个 FBX 的材质清单，旧缓存缺失时可按需重建。"""
        try:
            path = fbx.with_suffix(".textures.json")
            if is_reparse(path) or path.stat().st_nlink != 1:
                return None
            data = read_json(path)
            names = data["diffuse_files"]
            if data["fbx_stamp"] == stamp(fbx) and isinstance(names, list) and all(
                isinstance(name, str) and Path(name).name == name and name not in ("", ".", "..")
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
        terminal = {} if manifest.get("anim_only") or manifest.get("format") == "glb" else cls.texture_terminal(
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
            "degraded": bool(manifest.get("missing_dependencies")) or terminal.get("status") in ("degraded", "unresolved"),
        }

    @classmethod
    def diffuse_manifest(cls, fbx: Path) -> list[str] | None:
        data = cls.texture_manifest(fbx)
        return data["diffuse_files"] if data is not None else None

    @kernel_task
    def preview_fbx(
        self,
        catalog: dict,
        model: dict,
        clip: dict | None = None,
        aux_refs: tuple = (),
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
        *, aux_cabs=None, model_format=None,
    ) -> Path:
        if aux_cabs is not None:  # 兼容旧调用方的命名参数。
            aux_refs = aux_cabs
        motion_only = bool(motion_only and clip)
        anim_only = bool((anim_only or motion_only) and clip)
        base_clip = clip.get("base_clip") if clip else None
        requires_base = bool(clip and clip.get("requires_base_clip"))
        if requires_base and not base_clip:
            raise RuntimeError("缺少必需的基础动作，请更新游戏库。")
        extras = (clip or {}).get("extra_clips") or ()
        layers = ([{"role": "base", "ref": store.reference(base_clip), "required": requires_base}]
                  if base_clip else [])
        layers.extend({"role": "extra", "ref": store.reference(row)} for row in extras)
        operation = "motion" if anim_only else "model"
        intent = "export" if require_manifest or (anim_only and not motion_only) else "preview"
        fmt = store.select_format(store.supported_formats(catalog), operation, model_format, export=intent == "export")
        identity = store.owner(catalog, model, fmt=None if anim_only else fmt)
        if anim_only:
            identity.update(kind="motion", abi=store.abi(catalog, "model", "motion"), format=fmt)
        if fmt == "glb":
            # 自包含模型不需要补齐 Unity 外部贴图。
            all_textures = False
        folder = self._artifact_dir(identity)
        game_path, reader_file, profile, private = self.prepare_export(
            catalog, model, clip, aux_refs, operation=operation, folder=folder,
            include_expressions=bool(motion_only and include_expressions))
        missing = private.pop("_missing_dependencies", [])
        if missing:
            identity["missing_dependencies"] = missing
            folder = self._artifact_dir(identity)
        if anim_only and not (motion_only and include_expressions):
            aux_refs = ()
        options = dict(material_version=material_version, texture_slots=texture_slots,
                       material_properties=material_properties, diffuse_slots=diffuse_slots,
                       non_diffuse_patterns=non_diffuse_patterns)
        extension = {"fbx": "fbx", "glb": "glb", "grm1": "motion", "fbx-animation": "fbx"}[fmt]
        key = store.digest((
            identity, operation, fmt, intent, options if not anim_only else None, model.get("rig_id"),
            model.get("static_mesh"), model.get("skip_external_shaders"), aux_refs,
            (store.abi(catalog, "motion"), store.dependency(clip), store.dependency(base_clip),
             [store.dependency(row) for row in extras], requires_base, model.get("core_body_paths"),
             include_expressions, rebase_bone) if clip else None,
        ))
        stem = ("anim_" if anim_only else "clip_" if clip else "static_") + key
        target_fbx = folder / f"{stem}.{extension}"

        def usable(path: Path) -> bool:
            if not path.is_file():
                return False
            if fmt == "glb":
                with path.open("rb") as stream:
                    header = stream.read(20)
                if len(header) != 20:
                    return False
                magic, version, size, length, kind = struct.unpack("<4sIII4s", header)
                return (magic == b"glTF" and version == 2 and size == path.stat().st_size
                        and kind == b"JSON" and 0 < length <= size - 20 and length % 4 == 0)
            if not motion_only:
                return path.stat().st_size > 128
            with path.open('rb') as stream:
                return stream.read(4) == b"GRM1"

        inflight_key = str(folder)

        with self._inflight_lock:
            key_lock = self._folder_locks.setdefault(inflight_key, threading.Lock())

        with key_lock:
            if not force_refresh and store.valid_batch(folder, target_fbx.name, key) and usable(target_fbx):
                manifest = self.texture_manifest(target_fbx)
                current = (manifest is not None and manifest.get("format") == fmt
                           and "status" in manifest and "diagnostics" in manifest
                           and (not requires_base or manifest["status"].get("binding") == "ok")
                           and manifest.get("revision") == catalog.get("revision", "")
                           and (anim_only or manifest.get("material_version") == material_version)
                           and all((folder / name).is_file() for name in manifest["diffuse_files"]))
                if current:
                    if all_textures and not anim_only:
                        self.ensure_full_textures(catalog, model, aux_refs, **options)
                    if not background:
                        self.preview_progress = {"active": False, "stage": "加载模型…", "pct": 70}
                    return target_fbx

            folder.mkdir(parents=True, exist_ok=True)
            payload = {
                "cmd": "export_fbx", "format": fmt,
                "entry_ref": store.reference(clip if anim_only else model),
                "model_ref": store.reference(model),
                "action_ref": store.reference(clip) if clip else None,
                "layers": layers, "rig_id": model.get("rig_id"), "intent": intent,
                **options, **private,
                "anim_only": bool(anim_only and clip),
                "motion_only": motion_only,
                "include_expressions": bool(motion_only and include_expressions),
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
                with tempfile.TemporaryDirectory(dir=folder) as tmp:
                    output = Path(tmp)
                    pending = output / target_fbx.name
                    payload["output"] = str(pending)
                    result = self.daemon.request(game_path, reader_file, profile, payload,
                                                 on_progress=_on_prog, background=background)
                    status = result["status"] if isinstance(result.get("status"), dict) else {}
                    diagnostics = store.diagnostics(catalog, model, result, missing)
                    if requires_base and status.get("binding") != "ok":
                        raise RuntimeError("必需的基础动作未绑定，无法播放。")
                    if not usable(pending):
                        raise RuntimeError("未生成预览轨道，请更新读取器。" if motion_only else "未能生成可预览的模型。")
                    if require_manifest and fmt == "fbx" and "diffuse_files" not in result:
                        raise RuntimeError("读取器未返回 FBX 材质清单，请重新编译 Bridge。")
                    artifact = result.get("artifact")
                    diffuse = result.get("diffuse_files", [])
                    textures = [row["path"] for row in artifact["files"]
                                if row["path"] not in (artifact["main"], artifact.get("manifest"))] if artifact else diffuse
                    if any(name not in textures or Path(name).name != name for name in diffuse):
                        raise ValueError("材质引用了清单外的贴图。")
                    shape = self.save_shapes(output, result)
                    manifest = pending.with_suffix(".textures.json")
                    if manifest.exists() or manifest.is_symlink():
                        raise ValueError("读取器输出与材质清单重名。")
                    write_json(manifest, {
                        "fbx_stamp": stamp(pending), "diffuse_files": diffuse,
                        "status": status, "diagnostics": diagnostics,
                        "revision": catalog.get("revision", ""), "format": fmt,
                        "anim_only": anim_only, "missing_dependencies": missing,
                        "materials": result.get("materials", {}),
                        "material_version": material_version,
                    })
                    companions = [manifest.name] + ([shape] if shape else [])
                    batches = [store.batch(output, target_fbx.name, key, operation, textures=textures,
                                           companions=companions, shared=[shape] if shape else [], artifact=artifact)]
                    if (fmt == "fbx" and status.get("material") in ("none", "unresolved")
                            and diagnostics.get("materials") == 0):
                        batches.append(self._stage_terminal(output, catalog, model, options, result, [],
                                                            aux_refs=aux_refs, missing=missing))
                    elif all_textures and not anim_only and (force_refresh or not self._current_textures(
                            folder, catalog, options, aux_refs)):
                        # 同步要求完整贴图时，模型和补图都成功后才替换旧批次。
                        destination, request, absent = self.texture_context(catalog, model, aux_refs)
                        if destination != folder:
                            raise RuntimeError("STALE_SOURCE: 读取模型期间依赖发生变化。")
                        full = output / "full"
                        full.mkdir()
                        batches.append(self._decode_textures(full, catalog, model, options, aux_refs, request, absent))
                    discard = (".full_textures",) if force_refresh and not anim_only else ()
                    store.publish(folder, identity, *batches, discard=discard)
            finally:
                if not background:
                    self.preview_progress = {"active": False, "stage": "加载模型…", "pct": 70}

            return target_fbx

    @kernel_task
    def preview_image(self, catalog: dict, item: dict, out_png: Path | None = None) -> Path:
        identity = store.owner(catalog, item, "image")
        folder = self._artifact_dir(identity)
        game_path, reader_file, profile, private = self.prepare_export(
            catalog, item, operation="image", folder=folder)
        cache = out_png is None
        out_png = folder / "image.png" if cache else Path(out_png)
        out_png.parent.mkdir(parents=True, exist_ok=True)
        key = store.digest(identity)
        if cache and store.valid_batch(folder, out_png.name, key):
            return out_png
        with tempfile.TemporaryDirectory(dir=out_png.parent) as tmp:
            pending = Path(tmp) / out_png.name
            result = self.daemon.request(game_path, reader_file, profile, {
                "cmd": "export_image", "format": identity["format"], "entry_ref": store.reference(item),
                **private, "output": str(pending),
            })
            if not pending.is_file() or pending.stat().st_size <= 64:
                raise RuntimeError("2D 图片解码失败。")
            if cache:
                artifact = result.get("artifact")
                batch = store.batch(Path(tmp), out_png.name, key, "image", artifact=artifact)
                store.publish(folder, identity, batch)
            else:
                pending.replace(out_png)
        return out_png

    def list_preview_textures(self, fbx_path: Path, classify: Callable[[str], str]) -> list[dict]:
        folder = Path(fbx_path).resolve().parent
        if not folder.is_dir():
            return []
        textures = []
        bound = {name.casefold() for name in self.diffuse_manifest(fbx_path) or ()}
        if folder.is_relative_to(self.libraries_root):
            # 已管理产物只展示、导出已登记的贴图。用户自选的离线样例没有读取器清单。
            records = {}
            for name, group in store.manifest(folder).get("artifacts", {}).items():
                if name != fbx_path.name and group["role"] != "textures":
                    continue
                names = set(group["textures"])
                records.update({row["path"]: row for row in group["files"] if row["path"] in names})
            try:
                verify_files(folder, list(records.values()))
            except ReaderProtocolError:
                return []
            images = (folder / name for name in records)
        else:
            images = (p for p in folder.iterdir() if p.is_file() and not is_reparse(p)
                      and p.suffix.lower() in IMAGE_EXT)
        for item in images:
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
