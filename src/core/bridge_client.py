"""扫描与增量合并、预览缓存、贴图补全队列。"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from collections import deque
from collections.abc import Callable
from contextlib import contextmanager
from pathlib import Path
from weakref import WeakValueDictionary

from .fs_utils import is_reparse  # 保留旧导入路径
from .bridge_daemon import BridgeDaemon, _BRIDGE_JOB
from .contracts import IMAGE_EXT, read_json, scoped, stable_id, stamp, write_json


PROGRESS_RE = re.compile(rb"^PROGRESS\s+(\d+)/(\d+)\s+(\d+)")
PHASE_RE = re.compile(rb"^PHASE\s+(\S+)")
PREVIEW_CACHE_SCHEMA = "v4"
SCAN_SCHEMA = 2
MESH_SCHEMA = 1
TEXTURE_LABELS = {
    "basecolor": "BaseColor", "normal": "法线", "normal_light": "法线/光照",
    "light": "光照", "effect": "特效/查找表", "mask": "遮罩", "other": "其他",
}


def _recent_rate(samples: deque, now: float, done: int) -> float:
    """按最近约三秒的完成量显示吞吐；慢包耗时也计入窗口。"""
    if not samples or now > samples[-1][0]:
        samples.append((now, done))
    while len(samples) > 2 and samples[1][0] <= now - 3:
        samples.popleft()
    start, count = samples[0]
    return round((done - count) / (now - start), 1) if now > start else 0.0


def _dir_bytes(path: Path) -> int:
    total = 0
    if not path.exists():
        return 0
    for item in path.rglob("*"):
        if item.is_file():
            try:
                total += item.stat().st_size
            except OSError:
                pass
    return total


class BridgeClient:
    """通用资源读取与按游戏隔离缓存引擎（零游戏硬编码，底层直连 AnimeStudio 原生能力）。"""

    def __init__(self, home: Path, reader_dir: Path | None = None):
        self.home = Path(home).resolve()
        self.data = self._storage_path("data")
        self.libraries_root = self._storage_path("data/libraries")
        self.thumbs = self._storage_path("data/thumbs_sample")
        resources = Path(sys._MEIPASS) if getattr(sys, "frozen", False) else self.home
        self.reader_dir = Path(reader_dir).resolve() if reader_dir else resources / "readers" / "AnimeStudio"
        self.exe = self.reader_dir / "bin" / "GameArkive.Bridge.exe"
        self.runtime = resources / "runtime"
        self.progress: dict = {}
        self.preview_progress: dict = {"active": False, "stage": "", "pct": 0}
        self._proc_lock = threading.Lock()
        self._active_scan = None
        self._cancelled = False
        self.daemon = BridgeDaemon(self)
        self._inflight_lock = threading.Lock()
        self._folder_locks = WeakValueDictionary()
        self._tex_cond = threading.Condition(threading.Lock())
        self._tex_queue: deque[tuple[str, dict, dict, tuple, dict]] = deque()
        self._tex_queued_keys: set[str] = set()
        self._tex_active_key: str | None = None
        self._tex_errors: dict[str, str] = {}
        self._tex_stop = False
        self._tex_worker: threading.Thread | None = None

    def _safe_lib_id(self, library_id: str) -> str:
        clean = str(library_id or "").strip()
        if not clean or not re.fullmatch(r"[a-zA-Z0-9_-]+", clean):
            raise ValueError(f"无效游戏库标识：{library_id}")
        return clean

    def _storage_path(self, relative: str | Path) -> Path:
        # 即使链接仍指向工具内部，也不能把另一个库或导出目录当成缓存。
        path = scoped(self.home, relative)
        if path != self.home / relative:
            raise ValueError(f"缓存路径被重定向：{relative}")
        return path

    def library_dir(self, library_id: str) -> Path:
        return self._storage_path(Path("data/libraries") / self._safe_lib_id(library_id))

    def library_catalog_dir(self, library_id: str) -> Path:
        return self._storage_path(Path("data/libraries") / self._safe_lib_id(library_id) / "catalog")

    def library_preview_dir(self, library_id: str) -> Path:
        return self._storage_path(Path("data/libraries") / self._safe_lib_id(library_id) / "preview")

    def library_thumbs_dir(self, library_id: str) -> Path:
        return self._storage_path(Path("data/libraries") / self._safe_lib_id(library_id) / "thumbs")

    def catalog_maps_bin(self, catalog: dict) -> Path:
        lib_id = str(catalog.get("library_id") or "").strip()
        return self.library_catalog_dir(lib_id) / "Maps" / "catalog.bin"

    def close(self) -> None:
        self.cancel()
        with self._tex_cond:
            self._tex_stop = True
            self._tex_queue.clear()
            self._tex_queued_keys.clear()
            self._tex_cond.notify_all()
        if self._tex_worker:
            self._tex_worker.join()
        self.daemon.close()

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
        self.daemon.close()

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
                "model_source": model["source"],
                "model_id": model["path_id"],
                "model_offset": int(model.get("offset", -1)),
                "model_cab": str(model.get("cab") or ""),
                "aux_cabs": sorted_aux[:320],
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
        if files is None:
            files = sorted(p.name for p in folder.glob("*.png") if p.is_file())
        written = [name for name in files if scoped(folder, name).is_file()]
        if len(written) + failed < max(len(files), int(res.get("total", 0))):
            raise RuntimeError("部分贴图未写入缓存。")
        self._save_terminal(folder, revision, version, res, written)

    def reader_ready(self) -> bool:
        return self.exe.is_file()

    def validate_game_root(self, value: str | Path) -> Path:
        raw = str(value).strip().strip('"')
        if not raw:
            raise ValueError("请选择游戏安装目录。")
        game_path = Path(raw).resolve(strict=True)
        if not game_path.is_dir() or game_path == game_path.parent:
            raise ValueError("请选择具体的游戏安装目录，不要选择盘符根目录。")
        if self.home.is_relative_to(game_path) or game_path.is_relative_to(self.home):
            raise ValueError("游戏目录不能与工具目录互相包含。")
        return game_path

    def cancel(self) -> bool:
        with self._proc_lock:
            self._cancelled = True
            proc = self._active_scan
        if proc and proc.poll() is None:
            try:
                proc.terminate()
            except OSError:
                pass
            return True
        return bool(self.progress)

    def check_cancelled(self) -> None:
        with self._proc_lock:
            if self._cancelled:
                raise RuntimeError("已取消扫描。")

    def reader_environment(self) -> dict[str, str]:
        bundled_runtime = (self.runtime / "host" / "fxr").is_dir()
        if getattr(sys, "frozen", False) and (not self.exe.is_file() or not bundled_runtime):
            raise RuntimeError("内置读取器或运行时缺失，请重新解压完整的 GameArkive 发布包。")
        if not self.exe.is_file():
            raise RuntimeError(f"缺少读取器：{self.exe}，请先运行 scripts\\build_bridge.ps1。")
        temp_dir = self._storage_path("data/temp")
        temp_dir.mkdir(parents=True, exist_ok=True)
        env = os.environ.copy()
        env["TEMP"] = env["TMP"] = str(temp_dir)
        env["DOTNET_BUNDLE_EXTRACT_BASE_DIR"] = env["DOTNET_CLI_HOME"] = str(temp_dir)
        if bundled_runtime:
            env["DOTNET_ROOT"] = env["DOTNET_ROOT_X64"] = str(self.runtime)
            env["DOTNET_ROLL_FORWARD"] = "Major"

        return env

    def _run_scan_bridge(self, args: list, cwd: Path, log: Path) -> None:
        env = self.reader_environment()
        # 大批量反序列化会分配许多短命对象。仅扫描子进程使用分堆回收，不影响常驻预览。
        cores = os.cpu_count() or 1
        if cores >= 4:
            env.setdefault("DOTNET_gcServer", "1")
            env.setdefault("DOTNET_GCHeapCount", str(min(4, cores // 2)))

        samples = deque()
        with log.open("wb") as stream:
            with subprocess.Popen(
                [str(self.exe), *map(str, args)],
                cwd=cwd,
                env=env,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            ) as process:
                _BRIDGE_JOB.assign(process)
                with self._proc_lock:
                    self._active_scan = process
                    if self._cancelled:
                        process.terminate()
                try:
                    if process.stdout:
                        for line in process.stdout:
                            stream.write(line)
                            m_prog = PROGRESS_RE.match(line)
                            if m_prog:
                                done = int(m_prog[1])
                                total = int(m_prog[2])
                                matched = int(m_prog[3])
                                rate = _recent_rate(samples, time.monotonic(), done)
                                eta = int((total - done) / rate) if rate > 0 and total > done else 0
                                self.progress = {
                                    "phase": "reading",
                                    "done": done,
                                    "total": total,
                                    "matched": matched,
                                    "rate": rate,
                                    "eta": eta,
                                }
                                continue
                            m_phase = PHASE_RE.match(line)
                            if m_phase:
                                self.progress = {"phase": m_phase[1].decode("ascii", "ignore")}
                    status = process.wait()
                finally:
                    with self._proc_lock:
                        was_cancelled = self._cancelled
                        self._active_scan = None

        if was_cancelled:
            raise RuntimeError("已取消扫描。")
        if status:
            with log.open("rb") as stream:
                stream.seek(max(log.stat().st_size - 4000, 0))
                lines = stream.read().decode("utf-8", errors="replace").splitlines()
            hint = next((s for s in reversed(lines) if s.strip()), f"退出码 {status}")
            raise RuntimeError(f"扫描失败：{hint}")

    @contextmanager
    def publish_catalog(self, library_id: str, staged: Path):
        """整个目录一起切换；配置写入失败时还原旧清单、分组和 CABMap。"""
        if not staged.is_dir():
            self.check_cancelled()
            yield
            return
        if not (staged / "catalog.json").is_file() or not (staged / "Maps/catalog.bin").is_file():
            raise ValueError("扫描结果不完整。")
        live = self.library_catalog_dir(library_id)
        backup = live.with_name("catalog.previous")
        self.stop_library_jobs()
        self.check_cancelled()
        live.parent.mkdir(parents=True, exist_ok=True)
        if backup.is_dir():
            if not live.is_dir():
                backup.rename(live)
            else:
                shutil.rmtree(backup)
        if live.is_dir():
            live.rename(backup)
        try:
            staged.rename(live)
            yield
        except BaseException:
            if live.is_dir():
                live.rename(staged)
            if backup.is_dir():
                backup.rename(live)
            raise
        if backup.is_dir():
            shutil.rmtree(backup, ignore_errors=True)

    def scan_with_adapter(
        self,
        adapter,
        game_path: Path,
        scopes: list[str],
        known: dict | None = None,
        library_id: str | None = None,
        staging: Path | None = None,
    ) -> dict:
        """按适配器提供的包列表与扫描规则 JSON 执行多核按需扫描与增量合并，产物隔离存入 data/libraries/<library_id>/catalog/。"""
        with self._proc_lock:
            self._cancelled = False
            self.progress = {"phase": "checking"}
        try:
            scopes_clean = adapter.normalize_scopes(scopes)
            file_stats: dict[Path, list[int]] = {}
            sources = adapter.discover_packages(game_path, file_stats)
            self.check_cancelled()
            if not sources:
                raise ValueError(f"在目录中未找到 {adapter.name} 的可读资源包。")

            states = {p.relative_to(game_path).as_posix(): file_stats.get(p) or stamp(p) for p in sources}
            detect_info = adapter.detect(game_path)
            version = detect_info.version if detect_info else ""
            bridge_game_type = (detect_info.bridge_game_type if detect_info else "") or adapter.bridge_game_type
            salt = adapter.catalog_salt if bridge_game_type == adapter.bridge_game_type else f"{adapter.catalog_salt}:{bridge_game_type}"
            uid = stable_id((str(game_path).casefold(), salt))
            lib_id = self._safe_lib_id(library_id or stable_id((adapter.id, str(game_path).casefold())))
            folder = self.library_catalog_dir(lib_id)
            saved_catalog = folder / "catalog.json"
            saved_cab = folder / "Maps" / "catalog.bin"

            candidate = None
            if saved_catalog.is_file():
                try:
                    candidate = known if known and known.get("root") == str(game_path) and "entries" in known else read_json(saved_catalog)
                except (OSError, ValueError):
                    pass
            upgrade = bool(candidate and candidate.get("scan_schema") != SCAN_SCHEMA)
            if upgrade:
                scopes_clean = adapter.scan_scopes_for(None)
            spec = adapter.build_scan_spec(scopes_clean, game_type=bridge_game_type)
            spec["game_type"] = bridge_game_type
            rules_id = stable_id(json.dumps(spec, sort_keys=True))
            base_result = {
                "id": uid,
                "library_id": lib_id,
                "adapter": adapter.id,
                "packages": len(states),
                "version": version,
                "scopes": scopes_clean,
                "schema_upgraded": upgrade,
                "bytes": sum(v[0] for v in states.values()),
            }

            cached = None
            if (not upgrade and candidate and saved_cab.is_file()
                    and candidate.get("root") == str(game_path) and candidate.get("id") == uid
                    and candidate.get("profile") == bridge_game_type and candidate.get("adapter") == adapter.id
                    and candidate.get("library_id", lib_id) == lib_id and candidate.get("rules_id") == rules_id):
                cached = candidate

            cached_scopes = set(cached.get("scopes", [])) if cached else set()
            scopes_covered = cached is not None and set(scopes_clean).issubset(cached_scopes)

            if cached is not None and scopes_covered:
                old_files = cached.get("files", {})
                retry = set(cached.get("failed_sources", []))
                # 升级旧库时只复查含模型候选的包，复用动作、贴图和其他包的索引。
                upgrade_mesh = cached.get("mesh_schema") != MESH_SCHEMA
                if upgrade_mesh:
                    retry.update(item["source"] for item in cached["entries"] if item["kind"] == "GameObject")
                if old_files == states and not retry and cached.get("version", "") == version:
                    return {**base_result, "count": len(cached.get("entries", [])), "cached": True, "incremental": False}
                changed_rel = [rel for rel, st in states.items() if rel in retry or old_files.get(rel) != st]
                removed_rel = [rel for rel in old_files if rel not in states]
                use_incremental = (upgrade_mesh and len(changed_rel) < len(states)) or len(changed_rel) <= max(50, len(states) // 2)
                scan_scopes = adapter.normalize_scopes(list(cached_scopes | set(scopes_clean)))
            else:
                changed_rel = list(states.keys())
                removed_rel = []
                use_incremental = False
                scan_scopes = scopes_clean

            to_scan_rel = changed_rel if use_incremental else list(states.keys())
            to_scan_paths = [game_path / rel for rel in to_scan_rel]

            self.libraries_root.mkdir(parents=True, exist_ok=True)
            with tempfile.TemporaryDirectory(dir=self.libraries_root, prefix="scan-") as folder_tmp:
                temp = Path(folder_tmp)
                listing = temp / "sources.txt"
                listing.write_text("\n".join(map(str, to_scan_paths)), "utf-8")

                spec_file = temp / "scan_spec.json"
                write_json(spec_file, spec)

                bridge_args = ["index", game_path, listing, temp, spec_file]
                if use_incremental:
                    remove_file = temp / "removed.txt"
                    remove_file.write_text("\n".join(removed_rel), "utf-8")
                    bridge_args.extend([saved_cab, remove_file])

                self.progress = {"phase": "reading", "done": 0, "total": len(to_scan_paths), "matched": 0, "rate": 0, "eta": 0}
                self.check_cancelled()
                self._run_scan_bridge(bridge_args, temp, temp / "scan.log")

                raw_out = temp / "catalog.json"
                if not raw_out.is_file():
                    raise ValueError("读取器未生成资源清单。")

                self.progress = {"phase": "grouping"}
                raw_data = read_json(raw_out)
                if raw_data.get("MeshSchema") != MESH_SCHEMA or raw_data.get("ScanSchema") != SCAN_SCHEMA:
                    raise RuntimeError("读取器版本不匹配，请重新编译 Bridge 后更新游戏库。")
                failed = set(raw_data.get("FailedSources", []))
                if failed and (len(failed) == len(to_scan_rel) or (saved_catalog.exists() and not use_incremental)):
                    raise RuntimeError(f"{len(failed)} 个资源包无法读取，原索引未改动：{min(failed)}")
                for source in failed:
                    if cached and source in cached["files"]:
                        states[source] = cached["files"][source]
                    else:
                        states.pop(source, None)

                entries: dict[str, dict] = {}
                aux_cabs: dict[str, list[dict]] = {}

                if use_incremental and cached is not None:
                    dirty = (set(changed_rel) | set(removed_rel)) - failed
                    for old_item in cached.get("entries", []):
                        if old_item.get("source") not in dirty:
                            entries[old_item["id"]] = old_item
                    for aux_key, cab_list in cached.get("aux_cabs", {}).items():
                        kept = [c for c in cab_list if c.get("source") not in dirty]
                        if kept:
                            aux_cabs[aux_key] = kept

                for item in raw_data.get("AssetEntries", []):
                    name = item.get("Name")
                    if not name:
                        continue
                    kind = item["Type"]
                    scope = item.get("Scope", "default")
                    path_id = str(item["PathID"])
                    rel_src = str(item["Source"]).replace("\\", "/")
                    if rel_src not in states or rel_src in failed:
                        continue
                    if not adapter.accept_scanned_entry(name, kind, scope):
                        continue
                    cab = item.get("Cab") or ""
                    key = stable_id((uid, rel_src, cab, path_id, kind))
                    entries[key] = {
                        "id": key,
                        "source": rel_src,
                        "kind": kind,
                        "scope": scope,
                        "path_id": path_id,
                        "name": name,
                        "cab": cab,
                        "offset": int(item.get("Offset", -1)),
                        "comps": int(item.get("Comps", 0)),
                    }
                    if kind == "GameObject":
                        entries[key]["mesh_status"] = item.get("MeshStatus", "unknown")
                    if item.get("NeedsMesh"):
                        entries[key]["needs_mesh"] = True
                    if item.get("MeshKeys"):
                        entries[key]["mesh_keys"] = item["MeshKeys"]
                    if item.get("Width") and item.get("Height"):
                        entries[key].update(width=int(item["Width"]), height=int(item["Height"]))
                    if item.get("Duration") is not None:
                        entries[key].update(
                            duration=float(item["Duration"]),
                            tracks=int(item.get("Tracks", 0)),
                            core_bones=int(item.get("CoreBones", 0)),
                            frames=int(item.get("Frames", 0)),
                        )

                aux_seen = {
                    k: {(c["source"], c["offset"]) for c in v}
                    for k, v in aux_cabs.items()
                }
                for aux in raw_data.get("AuxCabs", []):
                    raw_key = str(aux.get("Key", "")).strip()
                    src = str(aux.get("Source", "")).replace("\\", "/")
                    off = int(aux.get("Offset", -1))
                    cab_name = str(aux.get("Cab", "")).strip()
                    rank = int(aux.get("Rank", 1))
                    if not raw_key or src not in states or src in failed or off < 0:
                        continue
                    for k in adapter.expand_aux_keys(raw_key):
                        seen_set = aux_seen.setdefault(k, set())
                        if (src, off) not in seen_set:
                            seen_set.add((src, off))
                            aux_cabs.setdefault(k, []).append({"source": src, "offset": off, "cab": cab_name, "rank": rank})

                result = {
                    "id": uid,
                    "library_id": lib_id,
                    "root": str(game_path),
                    "adapter": adapter.id,
                    "profile": bridge_game_type,
                    "rules_id": rules_id,
                    "scan_schema": SCAN_SCHEMA,
                    "mesh_schema": MESH_SCHEMA,
                    "failed_sources": sorted(failed),
                    "revision": stable_id((uid, SCAN_SCHEMA, rules_id, version, sorted(states.items()))),
                    "version": version,
                    "scopes": scan_scopes,
                    "files": states,
                    "entries": list(entries.values()),
                    "aux_cabs": aux_cabs,
                }
                self.check_cancelled()
                ready = staging if staging is not None else temp / "ready"
                ready.mkdir()
                write_json(ready / "catalog.json", result)
                (temp / "Maps").rename(ready / "Maps")
                if (temp / "scan.log").is_file():
                    (temp / "scan.log").rename(ready / "scan.log")
                if staging is None:
                    with self.publish_catalog(lib_id, ready):
                        pass

            return {
                **base_result,
                "scopes": scan_scopes,
                "count": len(entries),
                "scanned": len(to_scan_paths),
                "failed": len(failed),
                "cached": False,
                "incremental": use_incremental,
            }
        finally:
            self.progress = {}

    def load_catalog(self, library_id: str) -> dict | None:
        if not library_id:
            return None
        try:
            p = self.library_catalog_dir(library_id) / "catalog.json"
            if not p.is_file():
                return None
            data = read_json(p)
            if data.get("library_id", library_id) != library_id:
                return None
            data["library_id"] = library_id
            return data
        except (OSError, ValueError):
            return None

    def model_cache_folder(self, catalog: dict, model: dict) -> Path:
        lib_id = str(catalog.get("library_id") or "").strip()
        base_preview = self.library_preview_dir(lib_id)
        # 资源 ID 保持稳定，产物随本库的包集合版本失效（包括间接依赖）。
        version = catalog.get("revision") or catalog["id"]
        model_key = stable_id((PREVIEW_CACHE_SCHEMA, version, model["id"], catalog["files"][model["source"]]))
        return scoped(base_preview, model_key)

    def invalidate_model_cache(self, catalog: dict, model: dict) -> None:
        if not catalog or not model or model.get("source") not in catalog.get("files", {}):
            return
        folder = self.model_cache_folder(catalog, model)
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
                **options,
                "model_source": model["source"],
                "model_id": model["path_id"],
                "model_offset": int(model.get("offset", -1)),
                "model_cab": str(model.get("cab") or ""),
                "clip_source": clip["source"] if clip else "",
                "clip_id": clip["path_id"] if clip else "",
                "clip_offset": int(clip.get("offset", -1)) if clip else -1,
                "clip_cab": str(clip.get("cab") or "") if clip else "",
                "base_clip_cab": str(base_clip.get("cab") or "") if base_clip else "",
                "required_base_paths": model.get("core_body_paths", ()) if requires_base else (),
                "base_clip_source": base_clip["source"] if isinstance(base_clip, dict) else "",
                "base_clip_id": base_clip["path_id"] if isinstance(base_clip, dict) else "",
                "base_clip_offset": int(base_clip.get("offset", -1)) if isinstance(base_clip, dict) else -1,
                "extra_clips": [
                    {
                        "source": ec["source"],
                        "id": ec["path_id"],
                        "cab": ec.get("cab", ""),
                        "offset": int(ec.get("offset", -1)),
                    }
                    for ec in extra_clips
                ],
                "aux_cabs": sorted_aux[:320],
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
                "source": item["source"],
                "path_id": item["path_id"],
                "offset": int(item.get("offset", -1)),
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

    def cache_bytes(self) -> int:
        return sum(_dir_bytes(folder) for folder in self._cache_folders())

    def _cache_folders(self) -> tuple[Path, Path]:
        return self._storage_path("data/libraries"), self._storage_path("data/thumbs_sample")

    def remove_library_storage(self, library_id: str) -> None:
        """移除游戏库时彻底删除其独立存储目录（索引、CABMap、分组快照、模型预览缓存与封面）。"""
        self.stop_library_jobs(library_id)
        lib_dir = self.library_dir(library_id)
        if lib_dir.exists():
            shutil.rmtree(lib_dir)

    def clear_cache(self, library_id: str | None = None) -> None:
        self.stop_library_jobs(library_id)
        folders = self._cache_folders() if library_id is None else (
            self.library_preview_dir(library_id), self.library_thumbs_dir(library_id)
        )
        for folder in folders:
            if folder.exists():
                shutil.rmtree(folder)
