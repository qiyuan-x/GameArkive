"""本地回环 HTTP 服务与预览资源注册。"""

from __future__ import annotations

import mimetypes
import os
import secrets
import shutil
import threading
from collections import Counter
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import quote, unquote, urlsplit

from core.contracts import IMAGE_EXT, scoped


class _PreviewHTTPServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True
    request_queue_size = 128


class PreviewSite:
    """本地回环 HTTP 服务，提供 web 静态资源及已注册的 FBX / 贴图 / 封面与 2D 图片。"""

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

            def _lookup(self, files, token):
                with site.lock:
                    path, version = files[token]
                    self.lease = path
                    site._serving[path] += 1
                info = path.stat()
                if (info.st_size, info.st_mtime_ns) != version:
                    raise ValueError("预览已更新")
                return path

            def _serve(self):
                path = urlsplit(self.path).path
                try:
                    if path.startswith("/asset/"):
                        _, _, token, filename = path.split("/", 3)
                        main_file = self._lookup(site.assets, token)
                        name = unquote(filename)
                        if name == main_file.name:
                            target = main_file
                        elif Path(name).suffix.lower() in IMAGE_EXT and name == Path(name).name:
                            target = scoped(main_file.parent.resolve(), name)
                        else:
                            raise ValueError("非法预览路径")
                    elif path.startswith("/image/"):
                        _, _, token, filename = path.split("/", 3)
                        img_file = self._lookup(site.images, token)
                        if unquote(filename) != img_file.name:
                            raise ValueError("非法图片路径")
                        target = img_file
                    else:
                        target = scoped(site.web, unquote(path.lstrip("/")) or "index.html")
                    if not target.is_file():
                        raise FileNotFoundError(target)
                    handle = target.open("rb")
                except (OSError, KeyError, ValueError):
                    self.send_error(404)
                    return

                with handle:
                    ext = target.suffix.lower()
                    if ext in (".js", ".mjs"):
                        media = "text/javascript; charset=utf-8"
                    elif ext == ".webp":
                        media = "image/webp"
                    else:
                        media = mimetypes.guess_type(target.name)[0] or "application/octet-stream"
                    self.send_response(200)
                    self.send_header("Content-Type", media)
                    self.send_header("Content-Length", str(os.fstat(handle.fileno()).st_size))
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

    def register(self, file_path: Path | str) -> tuple[str, str]:
        resolved = Path(file_path).resolve(strict=True)
        if resolved.suffix.lower() not in {".fbx", ".motion"}:
            raise ValueError("仅支持预览模型和动作轨道。")
        token = self._register(resolved, self.tokens, self.assets)
        return token, f"/asset/{token}/{quote(resolved.name)}"

    def register_image(self, img_path: Path | str, cache_bust: int | None = None) -> str:
        resolved = Path(img_path).resolve(strict=True)
        if resolved.suffix.lower() not in IMAGE_EXT:
            raise ValueError("不支持的图片格式。")
        token = self._register(resolved, self.image_tokens, self.images)
        suffix = f"?v={cache_bust}" if cache_bust else ""
        return f"/image/{token}/{quote(resolved.name)}{suffix}"

    def _register(self, path, tokens, files):
        with self.lock:
            info = path.stat()
            version = info.st_size, info.st_mtime_ns
            old = tokens.get(path)
            if old:
                if files[old][1] == version:
                    return old
                del files[old]
            token = secrets.token_urlsafe(18)
            tokens[path] = token
            files[token] = (path, version)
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
                        files.pop(tokens.pop(path), None)
            return not any(path.is_relative_to(folder) for path in self._serving)

    def texture_url(self, token: str, filename: str) -> str:
        return f"/asset/{token}/{quote(filename)}"
