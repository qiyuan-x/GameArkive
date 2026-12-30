"""本地回环 HTTP 服务与预览资源注册。"""

from __future__ import annotations

import mimetypes
import os
import secrets
import shutil
import threading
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
        site = self

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                self._send()

            def do_HEAD(self):
                self._send()

            def _send(self):
                path = urlsplit(self.path).path
                try:
                    if path.startswith("/asset/"):
                        _, _, token, filename = path.split("/", 3)
                        with site.lock:
                            main_file, _ = site.assets[token]
                        name = unquote(filename)
                        if name == main_file.name:
                            target = main_file
                        elif Path(name).suffix.lower() in IMAGE_EXT and name == Path(name).name:
                            target = scoped(main_file.parent.resolve(), name)
                        else:
                            raise ValueError("非法预览路径")
                    elif path.startswith("/image/"):
                        _, _, token, filename = path.split("/", 3)
                        with site.lock:
                            img_file = site.images[token]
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
                    self.send_header("Cache-Control", "private, max-age=3600" if is_media else "no-store")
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
        info = resolved.stat()
        key = (resolved, info.st_size, info.st_mtime_ns)
        with self.lock:
            token = self.tokens.get(key)
            if token is None:
                token = secrets.token_urlsafe(18)
                self.tokens[key] = token
                self.assets[token] = (resolved, key[1:])
        return token, f"/asset/{token}/{quote(resolved.name)}"

    def register_image(self, img_path: Path | str, cache_bust: int | None = None) -> str:
        resolved = Path(img_path).resolve(strict=True)
        if resolved.suffix.lower() not in IMAGE_EXT:
            raise ValueError("不支持的图片格式。")
        info = resolved.stat()
        key = (resolved, info.st_size, info.st_mtime_ns)
        with self.lock:
            token = self.image_tokens.get(key)
            if token is None:
                token = secrets.token_urlsafe(18)
                self.image_tokens[key] = token
                self.images[token] = resolved
        suffix = f"?v={cache_bust}" if cache_bust else ""
        return f"/image/{token}/{quote(resolved.name)}{suffix}"

    def forget_folder(self, folder: Path) -> None:
        # 目录可能被再次扫描并复用，不让旧预览地址指向新文件。
        with self.lock:
            for tokens, files in ((self.tokens, self.assets), (self.image_tokens, self.images)):
                for key in list(tokens):
                    if key[0].is_relative_to(folder):
                        files.pop(tokens.pop(key), None)

    def texture_url(self, token: str, filename: str) -> str:
        return f"/asset/{token}/{quote(filename)}"
