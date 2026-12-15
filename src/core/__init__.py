"""跨游戏通用核心层：统一数据契约、Bridge 调度与资源库服务。"""

from pathlib import Path

__version__ = Path(__file__).with_name("VERSION").read_text(encoding="ascii").strip()
