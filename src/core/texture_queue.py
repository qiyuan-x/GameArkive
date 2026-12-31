"""后台贴图补全队列和缓存终态。"""

from __future__ import annotations

import tempfile
import threading
from collections import deque
from contextlib import ExitStack, contextmanager
from pathlib import Path

from . import artifact_store as store
from .contracts import read_json, scoped, write_json
from .kernel_gate import kernel_task
from .reader_protocol import BUSY, ReaderProtocolError


class TextureQueue:
    @contextmanager
    def pause_textures(self):
        """关入口后撤销排队任务；已开始的补图持有独立租约，随其余任务一起排空。"""
        with self._tex_cond:
            self._tex_paused = True
            self._tex_queue.clear()
            self._tex_queued_keys.clear()
            self._tex_cond.notify_all()
        try:
            yield
        finally:
            with self._tex_cond:
                self._tex_paused = False
                self._tex_errors.clear()
                self._tex_cond.notify_all()

    @kernel_task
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
        key = str(folder.resolve())
        with self._tex_cond:
            return self._tex_errors.get(key, "")

    @staticmethod
    def texture_terminal(folder: Path, revision=None, material_version=None, key=None) -> dict:
        try:
            if not store.valid_batch(folder, ".full_textures", key):
                return {}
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
    def _stage_terminal(output, catalog, model, options, result, files, artifact=None, aux_refs=(), missing=()):
        revision = catalog.get("revision", "")
        version = options.get("material_version", 0)
        status = result["status"] if isinstance(result.get("status"), dict) else {}
        counts = store.diagnostics(catalog, model, result, missing)
        if (missing or counts.get("unresolved_refs") or counts.get("dependency_truncated")
                or status.get("material") in ("partial", "unresolved")):
            state = "unresolved"
        elif (not files or not counts.get("materials") or status.get("material") != "ok"
              or status.get("texture") != "complete"):
            state = "degraded"
        else:
            state = "complete"
        temp = output / ".full_textures"
        if temp.exists() or temp.is_symlink():
            raise ValueError("读取器输出与贴图终态重名。")
        write_json(temp, {"status": state, "revision": revision, "material_version": version,
                          "files": files, "extraction": status, "diagnostics": counts})
        return store.batch(output, temp.name, store.digest([options, aux_refs]), "textures",
                           textures=files, artifact=artifact)

    def texture_context(self, catalog, model, aux_refs):
        # 热命中和真正开始后台任务时均检查依赖；缺件降级不能复用或覆盖完整批次。
        folder = self.model_cache_folder(catalog, model)
        request = self.prepare_export(catalog, model, aux_refs=aux_refs, operation="textures", folder=folder)
        missing = request[3].pop("_missing_dependencies", [])
        if missing:
            folder = self._artifact_dir(store.owner(catalog, model, missing=missing))
        return folder, request, missing

    def _current_textures(self, folder, catalog, options, aux_refs):
        return self.texture_terminal(folder, catalog.get("revision", ""), options.get("material_version", 0),
                                     store.digest([options, aux_refs]))

    @kernel_task
    def ensure_full_textures(self, catalog: dict, model: dict, aux_refs: tuple = (), **options) -> None:
        folder, _, _ = self.texture_context(catalog, model, aux_refs)
        key = str(folder.resolve())
        self._enqueue_textures(folder, catalog, model, aux_refs, options)
        with self._tex_cond:
            # 导出当前模型优先于其他尚未开始的后台补图。
            for job in self._tex_queue:
                if job[0] == key:
                    self._tex_queue.remove(job)
                    self._tex_queue.appendleft(job)
                    break
            self._tex_cond.wait_for(lambda: key not in self._tex_queued_keys and key != self._tex_active_key)
            paused = self._tex_paused or self._tex_stop
            error = self._tex_errors.get(key, "贴图补全未完成，请重试。")
        if not self._current_textures(folder, catalog, options, aux_refs):
            if paused:
                raise ReaderProtocolError(BUSY, "补图任务已取消，请稍后重试。", True)
            raise RuntimeError(error)

    def full_textures_state(self, folder: Path, revision=None, material_version=None) -> tuple[bool, bool]:
        key = str(folder.resolve())
        terminal = self.texture_terminal(folder, revision, material_version)
        with self._tex_cond:
            pending = not terminal and (key in self._tex_queued_keys or self._tex_active_key == key)
        return terminal.get("status") == "complete", pending

    @kernel_task
    def enqueue_full_textures(self, catalog: dict, model: dict, aux_refs: tuple = (), **options) -> bool:
        """完整和降级终态都不重复入队；解码或写盘失败不写终态。"""
        if not catalog or not model:
            return False
        folder, _, _ = self.texture_context(catalog, model, aux_refs)
        return self._enqueue_textures(folder, catalog, model, aux_refs, options)

    def _enqueue_textures(self, folder, catalog, model, aux_refs, options):
        if self._current_textures(folder, catalog, options, aux_refs):
            return False
        key = str(folder.resolve())
        with self._tex_cond:
            if self._tex_stop or self._tex_paused:
                return False
            if key in self._tex_queued_keys or self._tex_active_key == key:
                return True
            self._tex_errors.pop(key, None)
            self._tex_queued_keys.add(key)
            self._tex_queue.append((key, catalog, model, tuple(aux_refs or ()), options))
            if self._tex_worker is None or not self._tex_worker.is_alive():
                self._tex_worker = threading.Thread(target=self._tex_worker_loop, name="bg-textures", daemon=True)
                self._tex_worker.start()
            self._tex_cond.notify_all()
            return True

    def _tex_worker_loop(self) -> None:
        while True:
            with ExitStack() as job:
                with self._tex_cond:
                    self._tex_cond.wait_for(lambda: self._tex_stop or self._tex_queue)
                    if self._tex_stop:
                        return
                    key, catalog, model, aux_refs, options = self._tex_queue.popleft()
                    self._tex_queued_keys.discard(key)
                    # 领取和取租约不可分离；否则被唤醒的旧任务可能等切换完成才真正开始。
                    try:
                        job.enter_context(self.gate.lease())
                    except ReaderProtocolError:
                        self._tex_cond.notify_all()
                        continue
                    self._tex_active_key = key
                try:
                    self._run_full_textures_job(catalog, model, aux_refs, options)
                except Exception as exc:
                    with self._tex_cond:
                        self._tex_errors[key] = f"贴图补全失败：{exc}"
                finally:
                    with self._tex_cond:
                        self._tex_active_key = None
                        self._tex_cond.notify_all()

    def _run_full_textures_job(self, catalog: dict, model: dict, aux_refs: tuple, options: dict) -> None:
        folder, request, missing = self.texture_context(catalog, model, aux_refs)
        if self._current_textures(folder, catalog, options, aux_refs):
            return
        folder.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=folder) as tmp:
            batch = self._decode_textures(Path(tmp), catalog, model, options, aux_refs, request, missing)
            store.publish(folder, store.owner(catalog, model, missing=missing), batch)

    def _decode_textures(self, output, catalog, model, options, aux_refs, request, missing):
        game_path, reader_file, profile, private = request
        formats = catalog.get("supported_formats", {}).get("textures") or ["png"]
        res = self.daemon.request(
            game_path, reader_file, profile,
            {
                **options, **private, "format": formats[0],
                "cmd": "export_textures_only", "entry_ref": store.reference(model),
                "output_dir": str(output), "low_priority": True,
            },
            background=True,
        )
        failed = int(res.get("failed", 0))
        if failed and not store.diagnostics(catalog, model, res).get("unresolved_refs"):
            raise RuntimeError(f"{failed} 张贴图未能解码。")
        files = res.get("files")
        if "artifact" in res:
            files = [row["path"] for row in res["artifact"]["files"]]
        if files is None:
            raise RuntimeError("读取器未声明贴图产物。")
        if len(files) + failed != int(res.get("total", len(files) + failed)):
            raise RuntimeError("部分贴图未写入缓存。")
        return self._stage_terminal(output, catalog, model, options, res, files, res.get("artifact"),
                                     aux_refs, missing)
