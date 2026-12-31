"""保留原有预览/补图接口；进程、协议及调度统一由 EngineReader 管理。"""

from __future__ import annotations

import atexit
from pathlib import Path
from typing import TYPE_CHECKING

from .engine_reader import EngineReader, _BRIDGE_JOB

if TYPE_CHECKING:
    from .bridge_client import BridgeClient


def _export_request(payload: dict) -> dict:
    """旧调用方可以继续传 cmd，但不把旧协议命令发给读取器。"""
    body = payload.copy()
    cmd = body.pop("cmd", None)
    if cmd == "export_fbx":
        body["op"] = "export_motion" if body.get("anim_only") else "export_model"
        if body["op"] == "export_motion":
            body["format"] = "grm1" if body.get("motion_only") else "fbx-animation"
    elif cmd:
        body["op"] = "export_textures" if cmd == "export_textures_only" else cmd
    if "output" in body:
        body["out"] = str(Path(body["output"]).parent)
    if "output_dir" in body:
        body["out"] = body.pop("output_dir")
    return body


class BridgeDaemon(EngineReader):
    def __init__(self, client: BridgeClient):
        super().__init__(client.kernel_handle, env=client.reader_environment, cwd=client.data / "temp")
        self.gate = client.gate
        self._source = self._catalog = self._profile = None
        self._verified_map = None
        atexit.register(self.shutdown)

    def _connect(self, source, catalog, profile, *, refresh=False):
        if (self._proc is None or self._proc.poll() is not None
                or (self._source, self._profile) != (source, profile)):
            self._close_locked()
            self._spawn(source, catalog, profile)
            self._source, self._profile, self._catalog = source, profile, catalog
        elif refresh or catalog != self._catalog:
            self._reload_locked(catalog)
            self._catalog = catalog

    def require_map(self, root, mapping, profile, stamps):
        # 同路径换表必须 reload；同一已验证会话的缓存查询不应被后台补图阻塞。
        def verified():
            proc = self._proc
            return (proc is not None and proc.poll() is None
                    and self._verified_map == (self._session, self._generation, stamps))

        with self.gate.lease():
            if not verified():
                with self._slot():
                    if not verified():
                        self._connect(str(root), str(mapping), profile, refresh=True)
                        self._verified_map = self._session, self._generation, stamps

    def request(
        self,
        game_root: Path | str,
        map_bin: Path | str | None,
        game_type: str,
        payload: dict,
        on_progress=None,
        background: bool = False,
    ) -> dict:
        source, profile = str(game_root), game_type or "Normal"
        catalog = str(map_bin) if map_bin and Path(map_bin).is_file() else None

        def progress(frame):
            if on_progress:
                on_progress(frame.get("stage") or "", int(frame.get("pct") or 0))

        with self.gate.lease(), self._slot(background):
            self._connect(source, catalog, profile)
            body = _export_request(payload)
            result = self._send_locked(body, progress)
            # 旧预览缓存按请求的临时文件名原子发布，不能接受换名或未声明的产物。
            if "output" in body and result["artifact"]["main"] != Path(body["output"]).name:
                raise RuntimeError("读取器未生成指定的主文件。")
            return result

    def shutdown(self) -> None:
        super().shutdown()
        atexit.unregister(self.shutdown)

    def close(self) -> None:
        self.shutdown()
