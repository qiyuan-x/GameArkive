"""桌面窗口管理、Windows 高 DPI 居中启动、本地回环预览 HTTP 服务与 pywebview API。"""

from __future__ import annotations

import ctypes
import mimetypes
import os
import secrets
import shutil
import subprocess
import sys
import threading
from ctypes import wintypes
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import quote, unquote, urlsplit

from core.contracts import IMAGE_EXT, scoped
from core.library_service import LibraryService


def bundle_dir() -> Path:
    if getattr(sys, "frozen", False):
        meipass = getattr(sys, "_MEIPASS", None)
        if meipass:
            candidate = Path(meipass) / "gui"
            if candidate.is_dir():
                return candidate
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent


def runtime_home() -> Path:
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parents[2]


def enable_high_dpi() -> None:
    if sys.platform != "win32":
        return
    try:
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("GameArkive.DesktopApp")
    except (AttributeError, OSError):
        pass
    try:
        ctypes.windll.user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))
        return
    except (AttributeError, OSError):
        pass
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)
        return
    except (AttributeError, OSError):
        pass
    try:
        ctypes.windll.user32.SetProcessDPIAware()
    except (AttributeError, OSError):
        pass


def _apply_win32_window_icon(title: str, ico_path: Path) -> None:
    if sys.platform != "win32" or not ico_path.is_file():
        return
    try:
        user32 = ctypes.windll.user32
        hwnd = user32.FindWindowW(None, title)
        if not hwnd:
            return
        # IMAGE_ICON = 1, LR_LOADFROMFILE = 0x10, LR_DEFAULTSIZE = 0x40
        h_big = user32.LoadImageW(None, str(ico_path), 1, 0, 0, 0x00000010 | 0x00000040)
        h_small = user32.LoadImageW(None, str(ico_path), 1, 16, 16, 0x00000010)
        # WM_SETICON = 0x0080 (ICON_SMALL = 0, ICON_BIG = 1)
        if h_big:
            user32.SendMessageW(hwnd, 0x0080, 1, h_big)
        if h_small or h_big:
            user32.SendMessageW(hwnd, 0x0080, 0, h_small or h_big)
    except (AttributeError, OSError):
        pass


def compute_centered_window(target_w=1400, target_h=880, min_w=920, min_h=620):
    if sys.platform != "win32":
        return target_w, target_h, None, None
    try:
        class RECT(ctypes.Structure):
            _fields_ = [
                ("left", wintypes.LONG),
                ("top", wintypes.LONG),
                ("right", wintypes.LONG),
                ("bottom", wintypes.LONG),
            ]

        class MONITORINFO(ctypes.Structure):
            _fields_ = [
                ("cbSize", wintypes.DWORD),
                ("rcMonitor", RECT),
                ("rcWork", RECT),
                ("dwFlags", wintypes.DWORD),
            ]

        monitor = ctypes.windll.user32.MonitorFromPoint(wintypes.POINT(0, 0), 1)
        info = MONITORINFO()
        info.cbSize = ctypes.sizeof(MONITORINFO)
        if not ctypes.windll.user32.GetMonitorInfoW(monitor, ctypes.byref(info)):
            return target_w, target_h, None, None

        dpi_x = wintypes.UINT(96)
        dpi_y = wintypes.UINT(96)
        try:
            ctypes.windll.shcore.GetDpiForMonitor(monitor, 0, ctypes.byref(dpi_x), ctypes.byref(dpi_y))
        except (AttributeError, OSError):
            pass
        scale = max(dpi_x.value / 96.0, 1.0)

        work_left = info.rcWork.left / scale
        work_top = info.rcWork.top / scale
        work_w = (info.rcWork.right - info.rcWork.left) / scale
        work_h = (info.rcWork.bottom - info.rcWork.top) / scale

        width = int(max(min(target_w, work_w * 0.90), min(min_w, work_w * 0.95)))
        height = int(max(min(target_h, work_h * 0.88), min(min_h, work_h * 0.92)))
        x = int(work_left + max(0, (work_w - width) / 2))
        y = int(work_top + max(0, (work_h - height) / 2))
        return width, height, x, y
    except OSError:
        return target_w, target_h, None, None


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


class Api:
    """暴露给前端的 pywebview 接口。"""

    def __init__(self, library: LibraryService, site: PreviewSite, webview_module):
        self._library = library
        self._site = site
        self._webview = webview_module
        self._window = None
        self._allowed_reveal_roots: set[Path] = set()
        default_dir = self._library.configuration().get("default_export_dir")
        if default_dir:
            try:
                p = Path(default_dir).resolve()
                if p.is_dir():
                    self._allowed_reveal_roots.add(p)
            except OSError:
                pass

    def _pick_folder(self, initial_dir: str | None = None) -> str:
        kwargs = {"allow_multiple": False}
        if initial_dir:
            try:
                p = Path(initial_dir).resolve()
                if p.is_dir():
                    kwargs["directory"] = str(p)
            except OSError:
                pass
        selected = self._window.create_file_dialog(self._webview.FileDialog.FOLDER, **kwargs)
        return str(selected[0]) if selected else ""

    def _resolve_export_target(self, target_dir: str | None, prompt_folder: bool) -> str:
        if target_dir:
            return str(target_dir)
        default_dir = self._library.configuration().get("default_export_dir", "")
        if default_dir and Path(default_dir).is_dir():
            return default_dir
        return self._pick_folder(None)

    def _remember_reveal_root(self, folder_path: str) -> None:
        try:
            self._allowed_reveal_roots.add(Path(folder_path).resolve())
        except OSError:
            pass

    def _attach_library_icons(self, cfg: dict | None) -> dict | None:
        if isinstance(cfg, dict) and isinstance(cfg.get("libraries"), list):
            for lib in cfg["libraries"]:
                if not isinstance(lib, dict):
                    continue
                icon_path = self._library.library_icon_path(lib.get("id", ""))
                if icon_path and icon_path.is_file():
                    try:
                        lib["icon_url"] = self._site.register_image(icon_path)
                    except (OSError, ValueError):
                        lib["icon_url"] = ""
                else:
                    lib["icon_url"] = ""
        return cfg

    def configuration(self):
        return self._attach_library_icons(self._library.configuration())

    def switch_library(self, library_id):
        return self._attach_library_icons(self._library.switch_library(library_id))

    def remove_library(self, library_id):
        config = self._library.remove_library(library_id)
        self._site.forget_folder(self._library.bridge.library_dir(library_id))
        return self._attach_library_icons(config)

    def set_sidebar_collapsed(self, collapsed):
        return self._attach_library_icons(self._library.set_sidebar_collapsed(bool(collapsed)))

    def detect_directory(self, folder):
        return self._library.detect_directory(folder)

    def _apply_thumb_info(self, item: dict, info: dict) -> dict:
        item["thumb_url"] = self._site.register_image(info["path"], info["updated_at"]) if info["path"] else ""
        item["thumb_ready"] = info["ready"]
        item["thumb_stale"] = info["stale"]
        item["thumb_has_textures"] = info["has_textures"]
        item["thumb_degraded"] = info.get("degraded", False)
        return item

    def _with_thumbs(self, items):
        if items and "model_count" in items[0]:
            for item in items:
                self._apply_thumb_info(item, self._library.thumb_info(item["id"]))
        return items

    def section_items(self, section=None):
        return self._with_thumbs(self._library.section_items(section))

    def search_indexed(self, query="", limit_per_section=80):
        blocks = self._library.search_indexed(query, limit_per_section=limit_per_section)
        for blk in blocks:
            for item in blk.get("items", []):
                info = item.pop("_thumb_info", None)
                if info is not None and "model_count" in item:
                    self._apply_thumb_info(item, info)
        return blocks

    def overview_sections(self, limit=6, query=""):
        """空查询先截取再读封面，搜索则匹配该游戏所有 3D 实体。"""
        cfg = self._library.configuration()
        out = []
        for sec in cfg.get("sections", []):
            if sec.get("view_mode") != "entity_3d":
                continue
            items = self._library.section_items(sec["id"], limit=max(1, int(limit)), query=query)
            if not items:
                continue
            out.append({
                "section": sec,
                "total": cfg["counts"][sec["id"]],
                "items": self._with_thumbs(items),
            })
        return out

    def entity_detail(self, entity_id):
        return self._library.entity_detail(entity_id)

    def preview(self, entity_id, model_id=None, action_id=None, all_textures=False, force_refresh=False, background=False):
        fbx_file, action_name, textures = self._library.preview(
            entity_id,
            model_id,
            action_id,
            all_textures=bool(all_textures),
            force_refresh=bool(force_refresh),
            background=bool(background),
        )
        token, fbx_url = self._site.register(fbx_file)
        tex_items = [{**tex, "url": self._site.texture_url(token, tex["name"])} for tex in textures]
        manifest = self._library.bridge.texture_manifest(fbx_file) or {}
        complete, pending = self._library.bridge.full_textures_state(
            fbx_file.parent, manifest.get("revision", ""), manifest.get("material_version", 0))
        error = self._library.bridge.texture_error(fbx_file.parent)
        return {
            "url": fbx_url,
            **self._library.bridge.extraction_info(fbx_file),
            "action": action_name,
            "textures": tex_items,
            "has_textures": len(tex_items) > 0,
            "textures_complete": complete,
            "textures_pending": pending,
            "texture_error": error,
        }

    def model_textures(self, entity_id, model_id=None):
        fbx_file, textures, complete, pending = self._library.model_textures(entity_id, model_id)
        if fbx_file is None:
            return {"textures": [], "complete": complete, "pending": pending, "status": {}, "diagnostics": {}}
        token, _ = self._site.register(fbx_file)
        tex_items = [{**tex, "url": self._site.texture_url(token, tex["name"])} for tex in textures]
        return {
            "textures": tex_items,
            "complete": complete,
            "pending": pending,
            **self._library.bridge.extraction_info(fbx_file),
            "error": self._library.bridge.texture_error(fbx_file.parent),
        }

    def preview_animation(self, entity_id, model_id, action_id, background=False, include_expressions=False):
        file, action_name, _ = self._library.preview(
            entity_id, model_id, action_id,
            background=bool(background),
            motion_only=True,
            include_expressions=bool(include_expressions),
        )
        _, url = self._site.register(file)
        return {"url": url, "action": action_name, **self._library.bridge.extraction_info(file)}

    def preview_companion_idle(self, entity_id, model_id, companion_code, background=False, match_action_name=""):
        res = self._library.preview_companion_idle(
            entity_id,
            model_id,
            companion_code,
            background=bool(background),
            match_action_name=match_action_name or "",
        )
        if not res:
            return {"found": False}
        fbx_file, action_name = res
        _, fbx_url = self._site.register(fbx_file)
        return {
            "found": True,
            "url": fbx_url,
            "action": action_name,
        }

    def preview_progress(self):
        return self._library.bridge.preview_progress

    def save_thumb(self, entity_id, data_url, has_textures=True, degraded=False):
        info = self._library.save_3d_thumb(entity_id, data_url, has_textures=bool(has_textures), degraded=bool(degraded))
        return {
            "url": self._site.register_image(info["path"], info["updated_at"]),
            "ready": info["ready"],
            "stale": info["stale"],
            "has_textures": info["has_textures"],
            "degraded": info.get("degraded", False),
            "updated_at": info["updated_at"],
        }

    def invalidate_thumb(self, entity_id, clear_model_cache=True):
        return self._library.invalidate_entity_thumb(entity_id, clear_model_cache=bool(clear_model_cache))

    def invalidate_section_thumbs(self, section, mode="stale", clear_model_cache=True):
        return self._library.invalidate_section_thumbs(section, mode=mode, clear_model_cache=bool(clear_model_cache))

    def preview_media(self, media_id, library_id=None):
        png_path, item = self._library.preview_media(media_id, library_id=library_id)
        return {
            "id": item["id"],
            "library_id": library_id,
            "name": item["name"],
            "raw_name": item.get("raw_name", ""),
            "group": item["group"],
            "bytes": png_path.stat().st_size,
            "url": self._site.register_image(png_path),
        }

    def export_fbx(self, entity_id, model_id, action_id=None, target_dir=None, prompt_folder=True, anim_only=False):
        dest = self._resolve_export_target(target_dir, bool(prompt_folder))
        if not dest:
            return {"cancelled": True}
        res = self._library.export_fbx(
            entity_id,
            model_id,
            dest,
            action_id=action_id,
            include_textures=not bool(anim_only),
            anim_only=bool(anim_only),
        )
        self._remember_reveal_root(res["export_root"])
        return res

    def export_textures(self, entity_id, model_id, filename=None, target_dir=None, prompt_folder=True):
        dest = self._resolve_export_target(target_dir, bool(prompt_folder))
        if not dest:
            return {"cancelled": True}
        res = self._library.export_textures(entity_id, model_id, dest, filename=filename)
        self._remember_reveal_root(res["export_root"])
        return res

    def export_media(self, media_id, target_dir=None, prompt_folder=True, library_id=None):
        dest = self._resolve_export_target(target_dir, bool(prompt_folder))
        if not dest:
            return {"cancelled": True}
        res = self._library.export_media(media_id, dest, library_id=library_id)
        self._remember_reveal_root(res["export_root"])
        return res

    def choose_folder(self, initial_dir=None):
        return self._pick_folder(initial_dir)

    def choose_export_folder(self):
        default_dir = self._library.configuration().get("default_export_dir", "")
        chosen = self._pick_folder(default_dir or None)
        if not chosen:
            return ""
        saved = self._library.set_default_export_dir(chosen)
        self._remember_reveal_root(saved)
        return saved

    def clear_default_export_folder(self):
        return self._library.set_default_export_dir("")

    def set_theme(self, theme):
        return self._attach_library_icons(self._library.set_theme(theme))

    def sync_directory(self, folder=None, scopes=None, adapter_id=None):
        return self._attach_library_icons(self._library.sync_directory(folder, scopes, adapter_id=adapter_id))

    def cancel_sync(self):
        return {"cancelled": self._library.bridge.cancel()}

    def scan_progress(self):
        return self._library.bridge.progress

    def cache_usage(self):
        return self._library.cache_usage()

    def clear_cache(self, all_libraries=False):
        config = self._library.clear_cache(all_libraries is True)
        if all_libraries is True:
            self._site.forget_folder(self._library.bridge.libraries_root)
            self._site.forget_folder(self._library.bridge.thumbs)
        return self._attach_library_icons(config)

    def open_cache_dir(self):
        cfg = self._library.configuration()
        cache_dir = Path(cfg.get("cache_dir") or self._library.bridge.libraries_root)
        cache_dir.mkdir(parents=True, exist_ok=True)
        os.startfile(cache_dir)
        return str(cache_dir)

    def reveal_file(self, target_path):
        target = Path(target_path).resolve()
        if not any(target == root or target.is_relative_to(root) for root in self._allowed_reveal_roots):
            raise ValueError("只能定位本次导出过的目录或文件。")
        if target.is_file():
            subprocess.Popen(["explorer", "/select,", str(target)])
        elif target.is_dir():
            os.startfile(target)
        return str(target)


def launch(home=None, reader_dir=None, sample_dir=None, hidden=False, check=None):
    enable_high_dpi()
    # 防止本机系统代理（如 Clash/v2ray）偶发拦截 WebView2 对 127.0.0.1 本地静态模块（ES Module）的并发请求
    extra_args = os.environ.get("WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS", "")
    if "--proxy-bypass-list=" not in extra_args:
        bypass = "--proxy-bypass-list=127.0.0.1;localhost"
        os.environ["WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS"] = f"{extra_args} {bypass}".strip()

    app_home = Path(home).resolve() if home else runtime_home()
    storage = app_home / "data" / "webview"
    storage.mkdir(parents=True, exist_ok=True)
    os.environ["WEBVIEW2_USER_DATA_FOLDER"] = str(storage)
    import webview

    library = LibraryService(app_home, reader_dir=reader_dir, sample_dir=sample_dir)

    site = PreviewSite(bundle_dir() / "web")
    site.start()
    try:
        api = Api(library, site, webview)
        width, height, x, y = compute_centered_window()
        cfg = library.configuration()
        theme = cfg.get("theme", "dark")
        bg_color = "#0e0f12" if theme == "dark" else "#f5f7fb"
        win_title = "GameArkive"
        ico_path = bundle_dir() / "assets" / "app.ico"
        window = webview.create_window(
            win_title,
            site.url,
            js_api=api,
            width=width,
            height=height,
            x=x,
            y=y,
            min_size=(min(920, width), min(620, height)),
            resizable=True,
            hidden=hidden,
            background_color=bg_color,
        )
        window.events.shown += lambda: _apply_win32_window_icon(win_title, ico_path)
        api._window = window
        if check:
            webview.start(check, args=(window,), gui="edgechromium", private_mode=False, storage_path=str(storage))
        else:
            webview.start(gui="edgechromium", private_mode=False, storage_path=str(storage))
    finally:
        library.close()
        site.close()
