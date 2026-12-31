"""本地回环 HTTP 服务与预览资源注册。"""

from __future__ import annotations

import mimetypes
import os
import secrets
import shutil
import stat
import threading
from collections import Counter
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import quote, unquote, urlsplit

from core.contracts import IMAGE_EXT, scoped
from core.fs_utils import _linked


def _version(info):
    if _linked(info) or not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
        raise ValueError("预览资源必须为独立普通文件。")
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns


def _stamp(path):
    if path.resolve(strict=True) != path:
        raise ValueError("预览资源路径被重定向。")
    return _version(path.lstat())


class _PreviewHTTPServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True
    request_queue_size = 128


class PreviewSite:
    """本地回环 HTTP 服务。每个令牌只授权当前版本的显式成员。"""

    def __init__(self, web_dir: Path | str):
        self.web = Path(web_dir).resolve()
        self.assets: dict = {}
        self.tokens: dict = {}
        self.images: dict = {}
        self.image_tokens: dict = {}
        self.lock = threading.Lock()
        self._serving = Counter()
        site = self

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                self._send()

            def do_HEAD(self):
                self._send()

            def _send(self):
                self.lease = None
                try:
                    self._serve()
                finally:
                    if self.lease:
                        with site.lock:
                            site._serving[self.lease] -= 1
                            if not site._serving[self.lease]:
                                del site._serving[self.lease]

            def _lookup(self, files, token, name):
                with site.lock:
                    main, members = files[token]
                    version = members[name]
                    target = main.parent / name
                    self.lease = target
                    site._serving[target] += 1
                if _stamp(main) != members[main.name] or (name != main.name and _stamp(target) != version):
                    raise ValueError("预览已更新")
                return target, version

            def _serve(self):
                try:
                    path = urlsplit(self.path).path
                    version = None
                    if path.startswith(("/asset/", "/image/")):
                        _, kind, token, filename = path.split("/", 3)
                        files = site.assets if kind == "asset" else site.images
                        target, version = self._lookup(files, token, unquote(filename, errors="strict"))
                    else:
                        target = scoped(site.web, unquote(path.lstrip("/")) or "index.html")
                    if not target.is_file():
                        raise FileNotFoundError(target)
                    handle = target.open("rb")
                except (OSError, KeyError, ValueError):
                    self.send_error(404)
                    return

                with handle:
                    try:
                        info = os.fstat(handle.fileno())
                        if version is not None and _version(info) != version:
                            raise ValueError("预览已更新")
                    except (ValueError, OSError):
                        self.send_error(404)
                        return
                    ext = target.suffix.lower()
                    if ext in (".js", ".mjs"):
                        media = "text/javascript; charset=utf-8"
                    elif ext == ".webp":
                        media = "image/webp"
                    elif ext == ".glb":
                        media = "model/gltf-binary"
                    else:
                        media = mimetypes.guess_type(target.name)[0] or "application/octet-stream"
                    self.send_response(200)
                    self.send_header("Content-Type", media)
                    self.send_header("Content-Length", str(info.st_size))
                    self.send_header("X-Content-Type-Options", "nosniff")
                    is_media = path.startswith(("/asset/", "/image/"))
                    self.send_header("Cache-Control", "private, no-cache" if is_media else "no-store")
                    self.send_header(
                        "Content-Security-Policy",
                        "default-src 'self'; script-src 'self' 'unsafe-inline'; "
                        "style-src 'self' 'unsafe-inline'; img-src 'self' data: blob:; "
                        "connect-src 'self'; object-src 'none'; frame-ancestors 'none'",
                    )
                    self.end_headers()
                    if self.command == "GET":
                        try:
                            shutil.copyfileobj(handle, self.wfile, 128 * 1024)
                        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, OSError):
                            pass

            def log_message(self, *_):
                pass

        self.server = _PreviewHTTPServer(("127.0.0.1", 0), Handler)
        self.worker = threading.Thread(target=self.server.serve_forever, daemon=True)

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.server.server_address[1]}/"

    def start(self) -> None:
        self.worker.start()

    def close(self) -> None:
        self.server.shutdown()
        self.server.server_close()

    def register(self, file_path: Path | str, members=()) -> tuple[str, str]:
        resolved = Path(file_path).absolute()
        if resolved.suffix.lower() not in {".fbx", ".motion", ".glb"}:
            raise ValueError("仅支持预览模型和动作轨道。")
        token = self._register(resolved, self.tokens, self.assets, members)
        return token, f"/asset/{token}/{quote(resolved.name)}"

    def register_image(self, img_path: Path | str, cache_bust: int | None = None) -> str:
        resolved = Path(img_path).absolute()
        if resolved.suffix.lower() not in IMAGE_EXT:
            raise ValueError("不支持的图片格式。")
        token = self._register(resolved, self.image_tokens, self.images)
        suffix = f"?v={cache_bust}" if cache_bust else ""
        return f"/image/{token}/{quote(resolved.name)}{suffix}"

    def _register(self, path, tokens, files, members=()):
        with self.lock:
            versions = {path.name: _stamp(path)}
            for name in members:
                if (path.suffix.lower() != ".fbx" or not isinstance(name, str)
                        or name != Path(name).name or ":" in name or Path(name).suffix.lower() not in IMAGE_EXT):
                    raise ValueError("非法贴图成员。")
                versions[name] = _stamp(path.parent / name)
            grants = tokens.setdefault(path, [])
            if grants:
                previous = files[grants[-1]][1]
                if previous == versions:
                    return grants[-1]
                # 补图只增加成员时，仍在加载的视口/封面保留原权限，不向旧令牌追加新图。
                # 任何成员被移除、替换或主文件强刷，均撤销该路径的全部旧授权。
                if not previous.items() < versions.items():
                    for old in grants:
                        del files[old]
                    grants.clear()
            token = secrets.token_urlsafe(18)
            grants.append(token)
            files[token] = (path, versions)
            return token

    def revoke_all(self) -> None:
        """切换后拒绝重用旧 URL；已打开文件的请求仍按原租约结束。"""
        with self.lock:
            self.assets.clear()
            self.tokens.clear()
            self.images.clear()
            self.image_tokens.clear()

    def forget_folder(self, folder: Path) -> bool:
        with self.lock:
            for tokens, files in ((self.tokens, self.assets), (self.image_tokens, self.images)):
                for path in list(tokens):
                    if path.is_relative_to(folder):
                        for token in tokens.pop(path):
                            files.pop(token, None)
            return not any(path.is_relative_to(folder) for path in self._serving)

    def texture_url(self, token: str, filename: str) -> str:
        return f"/asset/{token}/{quote(filename)}"
