"""Windows 高 DPI 与居中窗口启动。"""

from __future__ import annotations

import ctypes
import os
import sys
from ctypes import wintypes
from pathlib import Path

from core.contracts import IMAGE_EXT, scoped
from core.library_service import LibraryService
from .desktop_api import Api
from .preview_http import PreviewSite, _PreviewHTTPServer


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
        try:
            library.close()
        finally:
            site.close()
