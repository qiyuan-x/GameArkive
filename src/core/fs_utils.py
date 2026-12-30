"""只读包遍历：跳过符号链接、目录联接及其他重解析点。"""

import os
import stat
from pathlib import Path


def _linked(info: os.stat_result) -> bool:
    return stat.S_ISLNK(info.st_mode) or bool(getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT)


def is_reparse(path: Path) -> bool:
    return _linked(path.lstat())


def walk_package_files(base: Path, exts: set[str], min_bytes: int = 1024,
                       file_stats: dict | None = None, *, recursive: bool = True) -> list[Path]:
    found = []
    pending = [base]
    while pending:
        folder = pending.pop()
        try:
            if is_reparse(folder):
                continue
            with os.scandir(folder) as listing:
                for entry in listing:
                    try:
                        info = entry.stat(follow_symlinks=False)
                    except OSError:
                        continue
                    if _linked(info):
                        continue
                    if recursive and stat.S_ISDIR(info.st_mode):
                        pending.append(Path(entry.path))
                    elif stat.S_ISREG(info.st_mode) and info.st_size >= min_bytes:
                        path = Path(entry.path)
                        if path.suffix.lower() in exts:
                            found.append(path)
                            if file_stats is not None:
                                file_stats[path] = [info.st_size, info.st_mtime_ns]
        except OSError:
            continue
    return sorted(found)
