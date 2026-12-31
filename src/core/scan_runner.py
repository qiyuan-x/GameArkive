"""扫描进程、增量合并和目录发布。"""

from __future__ import annotations

import json
import os
import re
import tempfile
import threading
import time
from collections import deque
from contextlib import ExitStack, contextmanager
from pathlib import Path

from games import unity_scan
from .catalog import compatible, source_stamps, standard_candidate
from .reader_protocol import verify_files
from .contracts import read_json, stable_id, stamp, write_json
from .engine_reader import EngineReader
from .fs_utils import is_reparse
from .index_store import IndexStore


PROGRESS_RE = re.compile(rb"^PROGRESS\s+(\d+)/(\d+)\s+(\d+)")
PHASE_RE = re.compile(rb"^PHASE\s+(\S+)")
SCAN_SCHEMA = 2
MESH_SCHEMA = unity_scan.MESH_SCHEMA


def _verify_removed(root: Path, source: str) -> None:
    """目录遍历可能跳过不可读项。只有明确缺失才允许删除旧映射。"""
    relative = Path(source)
    error = f"SOURCE_INCOMPLETE: 无法确认资源包已删除：{source}"
    if relative.anchor or ".." in relative.parts:
        raise RuntimeError(error)
    path = root
    try:
        for part in relative.parts:
            path /= part
            if is_reparse(path):
                break
    except FileNotFoundError:
        return
    except OSError as exc:
        raise RuntimeError(error) from exc
    raise RuntimeError(error)


def _recent_rate(samples: deque, now: float, done: int) -> float:
    """按最近约三秒的完成量显示吞吐；慢包耗时也计入窗口。"""
    if not samples or now > samples[-1][0]:
        samples.append((now, done))
    while len(samples) > 2 and samples[1][0] <= now - 3:
        samples.popleft()
    start, count = samples[0]
    return round((done - count) / (now - start), 1) if now > start else 0.0


class ScanRunner:
    @contextmanager
    def scan_session(self):
        with self.gate.lease():
            yield from self._scan_session()

    def _scan_session(self):
        owner = threading.get_ident()
        with self._proc_lock:
            if self._closed:
                raise RuntimeError("读取器已关闭。")
            nested = self._scan_owner == owner
            if self._scan_owner is not None and not nested:
                raise RuntimeError("已有扫描任务。")
            if not nested:
                self._scan_id += 1
                self._scan_owner = owner
                self._cancelled = self._committing = False
                self.progress = {"phase": "checking"}
            task_id = self._scan_id
        try:
            self.check_cancelled()
            yield task_id
        finally:
            if not nested:
                with self._proc_lock:
                    self._scan_owner = None
                    self._committing = False
                    self.progress = {}

    def _begin_publish(self):
        with self._proc_lock:
            if self._cancelled or self._closed:
                raise RuntimeError("已取消扫描。")
            self._committing = self._scan_owner is not None

    def cancel(self, task_id=None) -> bool:
        with self._proc_lock:
            if self._scan_owner is None or self._committing or (task_id is not None and task_id != self._scan_id):
                return False
            self._cancelled = True
            reader = self._active_scan
        if reader is not None:
            reader.cancel()
            return True
        return bool(self.progress)

    def check_cancelled(self) -> None:
        with self._proc_lock:
            if self._cancelled or self._closed:
                raise RuntimeError("已取消扫描。")

    def _run_scan_bridge(self, args: list, cwd: Path, log: Path) -> dict:
        env = self.reader_environment()
        # 大批量反序列化会分配许多短命对象。仅扫描子进程使用分堆回收，不影响常驻预览。
        cores = os.cpu_count() or 1
        if cores >= 4:
            env.setdefault("DOTNET_gcServer", "1")
            env.setdefault("DOTNET_GCHeapCount", str(min(4, cores // 2)))

        samples = deque()

        def progress(frame):
            stage = frame.get("stage")
            if stage != "index":
                self.progress = {"phase": stage}
                return
            done, total = frame["done"], frame["total"]
            rate = _recent_rate(samples, time.monotonic(), done)
            self.progress = {
                "phase": "reading", "done": done, "total": total, "matched": frame.get("matched", 0),
                "rate": rate, "eta": int((total - done) / rate) if rate > 0 and total > done else 0,
            }

        def resolve():
            self.check_cancelled()
            handle = self.kernel_handle()
            if handle.manifest_sha256 != self.view_reader["built_by"]["manifest_sha256"]:
                raise RuntimeError("STALE_GENERATION: 扫描期间读取器已变化。")
            return handle

        # 保留旧扫描桩的位置参数；子进程只接收协议字段。
        _, source, selection, out, spec, *delta = args
        reader = EngineReader(resolve, env=env, cwd=cwd)
        with self._proc_lock:
            if self._closed or self._cancelled:
                raise RuntimeError("已取消扫描。")
            self._active_scan = reader
        try:
            profile = read_json(spec)["game_type"]
            if self.view_reader["engine"] != "unity":
                probe = reader.probe(source, profile)
                if probe["profile"] != profile or probe["confidence"] != "confirmed":
                    raise RuntimeError("PROFILE_MISMATCH: 读取器未确认来源。")
            result = reader.index(
                source, profile=profile, out=out, generation=self._scan_id,
                selection=str(selection), spec=str(spec), previous=str(delta[0]) if delta else None,
                removed=str(delta[1]) if delta else None, on_progress=progress,
            )
            if Path(result["candidate"]) != cwd / "catalog.json":
                if self.view_reader["engine"] == "unity":
                    raise RuntimeError("读取器未返回指定候选索引。")
                Path(result["candidate"]).replace(cwd / "catalog.json")
            write_json(log, {"status": result["status"], "diagnostics": result["diagnostics"]})
            return result
        finally:
            with self._proc_lock:
                self._active_scan = None
            self.check_cancelled()

    @contextmanager
    def publish_catalog(self, library_id: str, staged: Path):
        """目录整体切换；配置写入失败时还原清单、读模型和私有表。"""
        with self.gate.lease():
            yield from self._publish_catalog(library_id, staged)

    def _publish_catalog(self, library_id, staged):
        if not staged.is_dir():
            self._begin_publish()
            yield
            return
        catalog = read_json(staged / "catalog.json")
        if catalog.get("library_id") != library_id or catalog.get("catalog_schema") != 3:
            raise ValueError("扫描结果不完整。")
        if self.view_reader and catalog.get("built_by") != self.view_reader["built_by"]:
            raise RuntimeError("STALE_GENERATION: 扫描结果来自旧内核，请重新扫描。")
        verify_files(staged, catalog["sidecars"])
        cards = read_json(staged / "cards.json")
        if (cards["source_stamp"] != stamp(staged / "catalog.json")
                or cards["index_stamp"] != stamp(staged / "library_index.json")
                or cards["catalog"]["library_id"] != library_id
                or cards["catalog"]["revision"] != catalog["revision"]):
            raise ValueError("候选读模型与清单不属于同一代。")
        live = self.library_catalog_dir(library_id)
        backup = live.with_name("catalog.previous")
        if backup.exists() and is_reparse(backup):
            raise ValueError("旧索引目录被重定向。")
        self.stop_library_jobs()
        self._begin_publish()
        live.parent.mkdir(parents=True, exist_ok=True)
        if backup.is_dir() and not live.is_dir():
            backup.rename(live)
        # 每次成功重命名才登记其反向操作。配置提交成功前不销毁上两代。
        with tempfile.TemporaryDirectory(dir=live.parent, prefix="retire-", ignore_cleanup_errors=True) as tmp:
            with ExitStack() as rollback:
                if backup.is_dir():
                    retired = Path(tmp) / "catalog"
                    backup.rename(retired)
                    rollback.callback(retired.rename, backup)
                if live.is_dir():
                    live.rename(backup)
                    rollback.callback(backup.rename, live)
                staged.rename(live)
                rollback.callback(live.rename, staged)
                yield
                rollback.pop_all()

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
        with self.scan_session():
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
            info = self.reader_metadata()
            self.view_reader = info
            if info["engine"] != adapter.engine:
                raise RuntimeError("PROFILE_MISMATCH: 游戏适配器与读取器引擎不匹配。")
            unity = adapter.engine == "unity"

            candidate = None
            if saved_catalog.is_file():
                candidate = read_json(saved_catalog)
            if candidate and (candidate.get("root") != str(game_path) or candidate.get("adapter") != adapter.id
                              or candidate.get("library_id", lib_id) != lib_id):
                raise ValueError("已有清单与当前游戏库不匹配。")
            removed_rel = []
            if candidate:
                old_files = source_stamps(candidate) if candidate.get("catalog_schema") == 3 else candidate.get("files", {})
                removed_rel = [rel for rel in old_files if rel not in states]
                for rel in removed_rel:
                    _verify_removed(game_path, rel)
            upgrade = bool(candidate and (candidate.get("scan_schema") != SCAN_SCHEMA or candidate.get("catalog_schema") != 3))
            if candidate and candidate.get("profile") == bridge_game_type:
                uid = candidate["id"]
            if upgrade:
                scopes_clean = adapter.scan_scopes_for(None)
            spec = adapter.build_scan_spec(scopes_clean, game_type=bridge_game_type)
            spec["game_type"] = bridge_game_type
            rules_id = stable_id((salt, json.dumps(spec, sort_keys=True)))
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
            if (not upgrade and candidate and compatible(candidate, info)
                    and candidate.get("root") == str(game_path)
                    and candidate.get("profile") == bridge_game_type and candidate.get("adapter") == adapter.id
                    and candidate.get("library_id", lib_id) == lib_id and candidate.get("rules_id") == rules_id
                    and self.sidecars_ready(candidate, update=True)):
                cached = candidate

            self.check_cancelled()
            cached_scopes = set(cached.get("scopes", [])) if cached else set()
            scopes_covered = cached is not None and set(scopes_clean).issubset(cached_scopes)

            if cached is not None and scopes_covered:
                retry = set(cached.get("failed_sources", []))
                # 升级旧库时只复查含模型候选的包，复用动作、贴图和其他包的索引。
                upgrade_mesh = unity and cached.get("mesh_schema") != MESH_SCHEMA
                if upgrade_mesh:
                    model_units = {item["unit_ref"] for item in cached["entries"] if item["kind"] == "model"}
                    retry.update(group["members"][0]["relative"] for group in cached["container_sets"]
                                 if group["set_id"] in model_units)
                if old_files == states and not retry and cached.get("version", "") == version:
                    return {**base_result, "count": len(cached.get("entries", [])), "cached": True, "incremental": False}
                changed_rel = [rel for rel, st in states.items() if rel in retry or old_files.get(rel) != st]
                use_incremental = unity and ((upgrade_mesh and len(changed_rel) < len(states))
                                             or len(changed_rel) <= max(50, len(states) // 2))
                scan_scopes = adapter.normalize_scopes(list(cached_scopes | set(scopes_clean)))
            else:
                changed_rel = list(states.keys())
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
                    bridge_args.extend(unity_scan.delta_inputs(folder, temp, removed_rel))

                self.progress = {"phase": "reading", "done": 0, "total": len(to_scan_paths), "matched": 0, "rate": 0, "eta": 0}
                self.check_cancelled()
                scan = self._run_scan_bridge(bridge_args, temp, temp / "scan.log")
                self.check_cancelled()

                raw_out = temp / "catalog.json"
                if not raw_out.is_file():
                    raise ValueError("读取器未生成资源清单。")

                self.progress = {"phase": "grouping"}
                # 解析过程中发生更新时不能把新条目绑定到旧戳；也不能确认刚恢复的删除。
                fresh = {}
                current = adapter.discover_packages(game_path, fresh)
                actual = {p.relative_to(game_path).as_posix(): fresh.get(p) or stamp(p) for p in current}
                if actual != states:
                    raise RuntimeError("STALE_SOURCE: 扫描期间资源包发生变化，请重试。")
                for rel in removed_rel:
                    _verify_removed(game_path, rel)
                history = []
                if candidate and candidate.get("revision"):
                    history = list(dict.fromkeys([candidate["revision"], *candidate.get("previous_revisions", [])]))[:8]
                meta = dict(info, id=uid, library_id=lib_id, root=str(game_path), adapter=adapter.id,
                            profile=bridge_game_type, version=version, scopes=scan_scopes, rules_id=rules_id,
                            previous_revisions=history, scan_schema=SCAN_SCHEMA)
                ready = staging if staging is not None else temp / "ready"
                ready.mkdir()
                if unity:
                    result = unity_scan.merge_candidate(
                        adapter, meta, states, candidate, cached, folder, temp, ready, scan,
                        use_incremental, to_scan_rel, removed_rel, self.check_cancelled)
                else:
                    if scan["status"] != "ok" or scan["failed_sources"]:
                        raise RuntimeError("SOURCE_INCOMPLETE: 原索引未改动。")
                    result = standard_candidate(read_json(raw_out), meta, states, ready,
                                                previous_nonempty=bool(candidate and candidate.get("entries")))
                self.check_cancelled()
                if (temp / "scan.log").is_file():
                    (temp / "scan.log").rename(ready / "scan.log")
                if staging is None:
                    IndexStore().stage_views(adapter, result, ready)
                    with self.publish_catalog(lib_id, ready):
                        pass

            return {
                **base_result,
                "scopes": scan_scopes,
                "count": len(result["entries"]),
                "scanned": len(to_scan_paths),
                "failed": len(result.get("failed_sources", [])),
                "cached": False,
                "incremental": use_incremental,
            }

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
