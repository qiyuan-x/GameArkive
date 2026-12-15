"""通用游戏名称映射加载器：支持「内置 src/games/<game>/mappings/*.json」+「用户 data/mappings/<game>/*.json」双层合并与自动热更新。"""

from __future__ import annotations

import hashlib
import json
import os
import sys
import time
from pathlib import Path
from threading import RLock
from typing import Any


# 磁盘热更新探测最小间隔（秒）：避免高频分组循环中触发数十万次 os.stat() 拖慢整理索引
_STAT_CHECK_INTERVAL_SEC = 1.5

_GAMES_DIR = Path(__file__).resolve().parent
_DEFAULT_USER_ROOT = (
    (Path(sys.executable).resolve().parent / "data" / "mappings")
    if getattr(sys, "frozen", False)
    else (_GAMES_DIR.parents[1] / "data" / "mappings")
)

_LOCK = RLock()
# (game_id, category) -> (last_check_monotonic, sig_tuple, merged_dict)
_CACHE: dict[tuple[str, str], tuple[float, tuple, dict[str, Any]]] = {}
_USER_ROOT_OVERRIDE: Path | None = None


def set_user_mappings_root(path: Path | str | None) -> None:
    """设置用户热更新覆盖目录（默认 <app_home>/data/mappings）；切换后自动失效缓存。"""
    global _USER_ROOT_OVERRIDE
    with _LOCK:
        _USER_ROOT_OVERRIDE = Path(path).resolve() if path is not None else None
        _CACHE.clear()


def user_mappings_root() -> Path:
    with _LOCK:
        return _USER_ROOT_OVERRIDE if _USER_ROOT_OVERRIDE is not None else _DEFAULT_USER_ROOT


def builtin_mappings_dir(game_id: str) -> Path:
    clean = (game_id or "").strip().lower()
    if getattr(sys, "frozen", False):
        meipass = getattr(sys, "_MEIPASS", None)
        if meipass:
            cand = Path(meipass) / "games" / clean / "mappings"
            if cand.is_dir():
                return cand
    return _GAMES_DIR / clean / "mappings"


def user_mappings_dir(game_id: str) -> Path:
    clean = (game_id or "").strip().lower()
    return user_mappings_root() / clean


def _file_stamp(path: Path) -> tuple[str, int, int] | None:
    try:
        st = os.stat(path)
        return (str(path), st.st_size, st.st_mtime_ns)
    except OSError:
        return None


def _read_json_dict(path: Path) -> dict[str, Any]:
    try:
        data = json.loads(path.read_text("utf-8-sig"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _deep_merge(base: dict[str, Any], override: dict[str, Any]) -> dict[str, Any]:
    merged: dict[str, Any] = dict(base)
    for k, v in override.items():
        if isinstance(k, str) and k.startswith("_"):
            continue
        if isinstance(v, dict) and isinstance(merged.get(k), dict):
            merged[k] = _deep_merge(merged[k], v)
        else:
            merged[k] = v
    return merged


def _strip_meta(data: dict[str, Any]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for k, v in data.items():
        if isinstance(k, str) and k.startswith("_"):
            continue
        if isinstance(v, dict):
            out[k] = _strip_meta(v)
        else:
            out[k] = v
    return out


def _category_paths(game_id: str, category: str) -> tuple[Path, Path]:
    fname = f"{category}.json"
    return builtin_mappings_dir(game_id) / fname, user_mappings_dir(game_id) / fname


def load_mapping(game_id: str, category: str, force_stat: bool = False) -> tuple[tuple, dict[str, Any]]:
    """
    读取指定游戏与独立栏目的合并后映射（内置层 + data/mappings/<game>/<category>.json 用户覆盖层）。
    - 短时间内（1.5s）直接命中内存缓存，零系统调用，保证数十万条目整理毫秒级完成；
    - 超过间隔或显式 force_stat=True 时重新 stat 校验，磁盘 JSON 有改动自动热重载。
    """
    g = (game_id or "").strip().lower()
    c = (category or "").strip().lower()
    key = (g, c)
    now = time.monotonic()

    cached = _CACHE.get(key)
    if cached is not None and not force_stat and (now - cached[0]) < _STAT_CHECK_INTERVAL_SEC:
        return cached[1], cached[2]

    with _LOCK:
        cached = _CACHE.get(key)
        if cached is not None and not force_stat and (now - cached[0]) < _STAT_CHECK_INTERVAL_SEC:
            return cached[1], cached[2]

        b_path, u_path = _category_paths(g, c)
        sig = (_file_stamp(b_path), _file_stamp(u_path))
        if cached is not None and cached[1] == sig:
            _CACHE[key] = (now, sig, cached[2])
            return sig, cached[2]

        base = _strip_meta(_read_json_dict(b_path))
        override = _strip_meta(_read_json_dict(u_path))
        merged = _deep_merge(base, override) if override else base
        _CACHE[key] = (now, sig, merged)
        return sig, merged


def mapping_fingerprint(game_id: str, categories: tuple[str, ...] | None = None, *,
                        exclude: tuple[str, ...] = ()) -> str:
    """返回该游戏全部映射文件（内置 + 用户覆盖）的轻量指纹，用于在 JSON 改动后自动触发索引重建。"""
    g = (game_id or "").strip().lower()
    parts: list[str] = []
    if categories:
        for c in categories:
            b_path, u_path = _category_paths(g, c)
            for p in (b_path, u_path):
                st = _file_stamp(p)
                if st is not None:
                    parts.append(f"{c}:{p.name}:{st[1]}:{st[2]}")
    else:
        for base_dir in (builtin_mappings_dir(g), user_mappings_dir(g)):
            if not base_dir.is_dir():
                continue
            for p in sorted(base_dir.glob("*.json")):
                if p.stem in exclude:
                    continue
                st = _file_stamp(p)
                if st is not None:
                    parts.append(f"{base_dir.name}:{p.name}:{st[1]}:{st[2]}")
    if not parts:
        return "empty"
    return hashlib.sha256("|".join(parts).encode("utf-8")).hexdigest()[:12]


def clear_mapping_cache() -> None:
    with _LOCK:
        _CACHE.clear()
