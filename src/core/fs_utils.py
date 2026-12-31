"""只读包遍历：跳过符号链接、目录联接及其他重解析点。"""

import os
import stat
from pathlib import Path


def _linked(info: os.stat_result) -> bool:
    return stat.S_ISLNK(info.st_mode) or bool(getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT)


def is_reparse(path: Path) -> bool:
    return _linked(path.lstat())


def safe_entries(folder: Path):
    """浅层枚举，元信息来自目录项，不跟随链接或目录联接。"""
    try:
        if is_reparse(folder):
            return
        with os.scandir(folder) as listing:
            for entry in listing:
                try:
                    info = entry.stat(follow_symlinks=False)
                except OSError:
                    continue
                if not _linked(info):
                    yield entry, info
    except OSError:
        return


def safe_subdir(root: Path, relative: str) -> Path | None:
    """逐级检查，不能经由中间联接访问外部的 Blocks 或 Windows。"""
    for part in Path(relative).parts:
        root = root / part
        if not root.is_dir() or is_reparse(root):
            return None
    return root


def walk_package_files(base: Path, exts: set[str], min_bytes: int = 1024,
                       file_stats: dict | None = None, *, recursive: bool = True) -> list[Path]:
    found = []
    pending = [base]
    while pending:
        for entry, info in safe_entries(pending.pop()):
            if recursive and stat.S_ISDIR(info.st_mode):
                if entry.name.casefold() not in ("chunk", "ldiff"):
                    pending.append(Path(entry.path))
            elif stat.S_ISREG(info.st_mode) and info.st_size >= min_bytes:
                path = Path(entry.path)
                if path.suffix.lower() in exts:
                    found.append(path)
                    if file_stats is not None:
                        file_stats[path] = [info.st_size, info.st_mtime_ns]
    return sorted(found)
