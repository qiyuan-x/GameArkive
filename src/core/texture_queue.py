"""后台贴图补全队列和缓存终态。"""

from __future__ import annotations

import threading
from collections import deque
from pathlib import Path

from .contracts import read_json, scoped, stamp, write_json


class TextureQueue:
    def stop_library_jobs(self, library_id: str | None = None) -> None:
        """调用方阻止新请求，先撤掉排队任务，再等正在写盘的任务结束。"""
        root = self.library_dir(library_id) if library_id else self.libraries_root

        def matches(key):
            return key is not None and Path(key).is_relative_to(root)

        with self._tex_cond:
            self._tex_queue = deque(job for job in self._tex_queue if not matches(job[0]))
            self._tex_queued_keys = {job[0] for job in self._tex_queue}
            self._tex_cond.notify_all()
            self._tex_cond.wait_for(lambda: not matches(self._tex_active_key))
            self._tex_errors = {k: v for k, v in self._tex_errors.items() if not matches(k)}
        self.daemon.reset()

    def texture_error(self, folder: Path) -> str:
        with self._tex_cond:
            return self._tex_errors.get(str(folder.resolve()), "")

    @staticmethod
    def texture_terminal(folder: Path, revision=None, material_version=None) -> dict:
        try:
            record = read_json(folder / ".full_textures")
            files = record["files"]
            if (record["status"] not in ("complete", "degraded", "unresolved")
                    or revision is not None and record["revision"] != revision
                    or material_version is not None and record["material_version"] != material_version
                    or not isinstance(files, list) or (not files and record["status"] == "complete")
                    or not all(scoped(folder, name).is_file() for name in files)):
                return {}
            return record
        except (OSError, ValueError, KeyError, TypeError):
            return {}

    @staticmethod
    def _save_terminal(folder: Path, revision: str, version: int, result: dict, files: list) -> None:
        status = result.get("status") or {}
        counts = result.get("diagnostics") or {}
        if (counts.get("unresolved_refs") or counts.get("dependency_truncated")
                or status.get("material") in ("partial", "unresolved")):
            state = "unresolved"
        elif (not files or not counts.get("materials") or status.get("material") != "ok"
              or status.get("texture") != "complete"):
            state = "degraded"
        else:
            state = "complete"
        temp = folder / ".full_textures.part"
        try:
            write_json(temp, {"status": state, "revision": revision, "material_version": version,
                              "files": files, "extraction": status, "diagnostics": counts})
            temp.replace(folder / ".full_textures")
        finally:
            temp.unlink(missing_ok=True)

    def ensure_full_textures(self, catalog: dict, model: dict, aux_cabs: tuple = (), **options) -> None:
        folder = self.model_cache_folder(catalog, model)
        key = str(folder.resolve())
        self.enqueue_full_textures(catalog, model, aux_cabs, **options)
        with self._tex_cond:
            # 导出当前模型优先于其他尚未开始的后台补图。
            for job in self._tex_queue:
                if job[0] == key:
                    self._tex_queue.remove(job)
                    self._tex_queue.appendleft(job)
                    break
            self._tex_cond.wait_for(lambda: key not in self._tex_queued_keys and key != self._tex_active_key)
            if not self.texture_terminal(folder, catalog.get("revision", ""), options.get("material_version", 0)):
                raise RuntimeError(self._tex_errors.get(key, "贴图补全未完成，请重试。"))

    def full_textures_state(self, folder: Path, revision=None, material_version=None) -> tuple[bool, bool]:
        key = str(folder.resolve())
        terminal = self.texture_terminal(folder, revision, material_version)
        with self._tex_cond:
            pending = not terminal and (key in self._tex_queued_keys or self._tex_active_key == key)
        return terminal.get("status") == "complete", pending

    def enqueue_full_textures(self, catalog: dict, model: dict, aux_cabs: tuple = (), **options) -> bool:
        """完整和降级终态都不重复入队；解码或写盘失败不写终态。"""
        if not catalog or not model or model.get("source") not in catalog.get("files", {}):
            return False
        folder = self.model_cache_folder(catalog, model)
        if self.texture_terminal(folder, catalog.get("revision", ""), options.get("material_version", 0)):
            return False
        key = str(folder.resolve())
        with self._tex_cond:
            if self._tex_stop:
                return False
            if key in self._tex_queued_keys or self._tex_active_key == key:
                return True
            self._tex_errors.pop(key, None)
            self._tex_queued_keys.add(key)
            self._tex_queue.append((key, catalog, model, tuple(aux_cabs or ()), options))
            if self._tex_worker is None or not self._tex_worker.is_alive():
                self._tex_worker = threading.Thread(target=self._tex_worker_loop, name="bg-textures", daemon=True)
                self._tex_worker.start()
            self._tex_cond.notify_all()
            return True

    def _tex_worker_loop(self) -> None:
        while True:
            with self._tex_cond:
                while not self._tex_stop and not self._tex_queue:
                    self._tex_cond.wait()
                if self._tex_stop:
                    self._tex_active_key = None
                    return
                key, catalog, model, aux_cabs, options = self._tex_queue.popleft()
                self._tex_queued_keys.discard(key)
                self._tex_active_key = key
            try:
                self._run_full_textures_job(catalog, model, aux_cabs, options)
            except Exception as exc:
                with self._tex_cond:
                    self._tex_errors[key] = f"贴图补全失败：{exc}"
            finally:
                with self._tex_cond:
                    if self._tex_active_key == key:
                        self._tex_active_key = None
                    self._tex_cond.notify_all()

    def _run_full_textures_job(self, catalog: dict, model: dict, aux_cabs: tuple, options: dict) -> None:
        game_path = self.validate_game_root(catalog["root"])
        model_src = scoped(game_path, model["source"])
        if stamp(model_src) != catalog["files"].get(model["source"]):
            raise RuntimeError("游戏文件已变化，请在库管理中重新扫描。")
        folder = self.model_cache_folder(catalog, model)
        revision = catalog.get("revision", "")
        version = options.get("material_version", 0)
        if self.texture_terminal(folder, revision, version):
            return
        (folder / ".full_textures").unlink(missing_ok=True)
        folder.mkdir(parents=True, exist_ok=True)
        maps_bin = self.catalog_maps_bin(catalog)
        sorted_aux = sorted(
            aux_cabs,
            key=lambda c: (int(c.get("rank", 1)), "Persistent/" not in c.get("source", "")),
        )
        game_type = catalog.get("profile") or "Normal"
        res = self.daemon.request(
            game_path,
            maps_bin,
            game_type,
            {
                **options,
                "skip_external_shaders": bool(model.get("skip_external_shaders")),
                "cmd": "export_textures_only",
                "entry_ref": model["id"],
                "model_source": model["source"],
                "model_id": str(model["path_id"]),
                "model_offset": str(model.get("offset", -1)),
                "model_cab": str(model.get("cab") or ""),
                "aux_cabs": [dict(c, offset=str(c["offset"])) for c in sorted_aux[:320]],
                "aux_truncated": len(sorted_aux) > 320,
                "output_dir": str(folder),
                "low_priority": True,
            },
            background=True,
        )
        failed = int(res.get("failed", 0))
        if failed and not res.get("diagnostics", {}).get("unresolved_refs"):
            raise RuntimeError(f"{failed} 张贴图未能解码。")
        files = res.get("files")
        if "artifact" in res:
            files = [row["path"] for row in res["artifact"]["files"]]
        if files is None:
            files = sorted(p.name for p in folder.glob("*.png") if p.is_file())
        written = [name for name in files if scoped(folder, name).is_file()]
        if len(written) + failed < max(len(files), int(res.get("total", 0))):
            raise RuntimeError("部分贴图未写入缓存。")
        self._save_terminal(folder, revision, version, res, written)
