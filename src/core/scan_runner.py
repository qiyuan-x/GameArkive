"""扫描进程、增量合并和目录发布。"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import tempfile
import threading
import time
from collections import Counter, deque
from contextlib import contextmanager
from pathlib import Path

from .bridge_daemon import _BRIDGE_JOB
from .contracts import read_json, stable_id, stamp, write_json
from .fs_utils import is_reparse


PROGRESS_RE = re.compile(rb"^PROGRESS\s+(\d+)/(\d+)\s+(\d+)")
PHASE_RE = re.compile(rb"^PHASE\s+(\S+)")
SCAN_SCHEMA = 2
MESH_SCHEMA = 1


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


def _scan_outcomes(raw: dict, requested: list[str]) -> tuple[dict, set[str]]:
    rows = raw.get("source_states")
    if not isinstance(rows, list):
        raise RuntimeError("SOURCE_INCOMPLETE: 缺少逐源状态，请重新编译 Bridge。")
    counts = Counter(item["Source"].replace("\\", "/") for item in raw.get("AssetEntries", []))
    outcomes = {}
    failed = set()
    for row in rows:
        source = row["source"].replace("\\", "/")
        status = row["status"]
        if source in outcomes:
            raise RuntimeError(f"SOURCE_INCOMPLETE: 重复的资源包状态：{source}")
        row["source"] = source
        outcomes[source] = row
        if status in ("failed", "partial"):
            failed.add(source)
        elif (status != ("ok" if counts[source] else "ok_empty") or row.get("error")
              or row.get("serialized_files", 0) <= 0 or row.get("matched") != counts[source]):
            raise RuntimeError(f"SOURCE_INCOMPLETE: 资源包解析状态不一致：{source}")
    reported = {s.replace("\\", "/") for s in raw.get("FailedSources", [])}
    if outcomes.keys() != set(requested) or not reported.issubset(failed):
        raise RuntimeError("SOURCE_INCOMPLETE: 扫描状态与请求或失败清单不一致。")
    return outcomes, failed


def _offset(value: str | int) -> str | int:
    # 保留旧版安全范围内的数字；新协议和超出安全范围的旧数字都用十进制字符串。
    return value if type(value) is int and abs(value) < 2**53 else str(int(value))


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
            if self._cancelled or self._closed:
                raise RuntimeError("已取消扫描。")

    def _run_scan_bridge(self, args: list, cwd: Path, log: Path) -> None:
        env = self.reader_environment()
        # 大批量反序列化会分配许多短命对象。仅扫描子进程使用分堆回收，不影响常驻预览。
        cores = os.cpu_count() or 1
        if cores >= 4:
            env.setdefault("DOTNET_gcServer", "1")
            env.setdefault("DOTNET_GCHeapCount", str(min(4, cores // 2)))

        samples = deque()
        with log.open("wb") as stream:
            with self._proc_lock:
                if self._closed or self._cancelled:
                    raise RuntimeError("已取消扫描。")
                process = subprocess.Popen(
                    [str(self.exe), *map(str, args)],
                    cwd=cwd,
                    env=env,
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.STDOUT,
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                )
                _BRIDGE_JOB.assign(process)
                self._active_scan = process
            with process:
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
            self._begin_publish()
            yield
            return
        if not (staged / "catalog.json").is_file() or not (staged / "Maps/catalog.bin").is_file():
            raise ValueError("扫描结果不完整。")
        live = self.library_catalog_dir(library_id)
        backup = live.with_name("catalog.previous")
        if backup.exists() and is_reparse(backup):
            raise ValueError("旧索引目录被重定向。")
        self.stop_library_jobs()
        self._begin_publish()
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
            saved_cab = folder / "Maps" / "catalog.bin"

            candidate = None
            if saved_catalog.is_file():
                try:
                    candidate = known if known and known.get("root") == str(game_path) and "entries" in known else read_json(saved_catalog)
                except (OSError, ValueError):
                    pass
            removed_rel = []
            if candidate and candidate.get("root") == str(game_path) and candidate.get("adapter") == adapter.id:
                removed_rel = [rel for rel in candidate.get("files", {}) if rel not in states]
                for rel in removed_rel:
                    _verify_removed(game_path, rel)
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

            self.check_cancelled()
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
                use_incremental = (upgrade_mesh and len(changed_rel) < len(states)) or len(changed_rel) <= max(50, len(states) // 2)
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
                    remove_file = temp / "removed.txt"
                    remove_file.write_text("\n".join(removed_rel), "utf-8")
                    bridge_args.extend([saved_cab, remove_file])

                self.progress = {"phase": "reading", "done": 0, "total": len(to_scan_paths), "matched": 0, "rate": 0, "eta": 0}
                self.check_cancelled()
                self._run_scan_bridge(bridge_args, temp, temp / "scan.log")
                self.check_cancelled()

                raw_out = temp / "catalog.json"
                if not raw_out.is_file():
                    raise ValueError("读取器未生成资源清单。")

                self.progress = {"phase": "grouping"}
                raw_data = read_json(raw_out)
                if raw_data.get("MeshSchema") != MESH_SCHEMA or raw_data.get("ScanSchema") != SCAN_SCHEMA:
                    raise RuntimeError("读取器版本不匹配，请重新编译 Bridge 后更新游戏库。")
                outcomes, failed = _scan_outcomes(raw_data, to_scan_rel)
                complete = outcomes.keys() - failed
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
                    dirty = complete.union(removed_rel)
                    for row in cached.get("source_states", []):
                        if row["source"] in states:
                            outcomes.setdefault(row["source"], row)
                    for old_item in cached.get("entries", []):
                        if old_item.get("source") not in dirty:
                            entries[old_item["id"]] = old_item
                    for aux_key, cab_list in cached.get("aux_cabs", {}).items():
                        kept = [c for c in cab_list if c.get("source") not in dirty]
                        if kept:
                            aux_cabs[aux_key] = kept

                for pos, item in enumerate(raw_data.get("AssetEntries", [])):
                    if pos % 1024 == 0:
                        self.check_cancelled()
                    rel_src = str(item["Source"]).replace("\\", "/")
                    if rel_src not in complete:
                        continue
                    name = item.get("Name")
                    if not name:
                        continue
                    kind = item["Type"]
                    scope = item.get("Scope", "default")
                    path_id = str(item["PathID"])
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
                        "offset": _offset(item.get("Offset", -1)),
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
                    k: {(c["source"], int(c["offset"])) for c in v}
                    for k, v in aux_cabs.items()
                }
                for pos, aux in enumerate(raw_data.get("AuxCabs", [])):
                    if pos % 1024 == 0:
                        self.check_cancelled()
                    raw_key = str(aux.get("Key", "")).strip()
                    src = str(aux.get("Source", "")).replace("\\", "/")
                    if not raw_key or src not in complete:
                        continue
                    off = _offset(aux.get("Offset", -1))
                    location = (src, int(off))
                    if location[1] < 0:
                        continue
                    cab_name = str(aux.get("Cab", "")).strip()
                    rank = int(aux.get("Rank", 1))
                    for k in adapter.expand_aux_keys(raw_key):
                        seen_set = aux_seen.setdefault(k, set())
                        if location not in seen_set:
                            seen_set.add(location)
                            aux_cabs.setdefault(k, []).append({"source": src, "offset": off, "cab": cab_name, "rank": rank})

                history = []
                if candidate and candidate.get("root") == str(game_path) and candidate.get("revision"):
                    history = list(dict.fromkeys([candidate["revision"], *candidate.get("previous_revisions", [])]))[:8]
                result = {
                    "id": uid,
                    "previous_revisions": history,
                    "library_id": lib_id,
                    "root": str(game_path),
                    "adapter": adapter.id,
                    "profile": bridge_game_type,
                    "rules_id": rules_id,
                    "scan_schema": SCAN_SCHEMA,
                    "mesh_schema": MESH_SCHEMA,
                    "source_states": list(outcomes.values()),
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
