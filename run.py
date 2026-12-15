"""游戏资源库启动入口（调试/日常运行：python run.py）。"""

import os
import sys
import traceback
from pathlib import Path

sys.dont_write_bytecode = True


ROOT = Path(__file__).resolve().parent
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from gui.app_window import launch, runtime_home  # noqa: E402


def main():
    try:
        if getattr(sys, "frozen", False):
            import tempfile

            temp = runtime_home() / "data" / "temp"
            temp.mkdir(parents=True, exist_ok=True)
            os.environ["TEMP"] = os.environ["TMP"] = tempfile.tempdir = str(temp)
        launch()
    except Exception:
        data_dir = runtime_home() / "data"
        try:
            data_dir.mkdir(parents=True, exist_ok=True)
            (data_dir / "error.log").write_text(traceback.format_exc(), encoding="utf-8")
        except OSError:
            pass
        if getattr(sys, "frozen", False):
            import ctypes

            ctypes.windll.user32.MessageBoxW(
                None, f"启动失败，请检查解压目录是否可写及 WebView2 是否可用。\n日志：{data_dir / 'error.log'}",
                "GameArkive", 0x10,
            )
        else:
            traceback.print_exc()
        sys.exit(1)


if __name__ == "__main__":
    main()
