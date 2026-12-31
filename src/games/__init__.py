"""游戏适配器注册表：优先匹配专属游戏适配器，未命中时回落至通用 Unity 适配器。"""

from __future__ import annotations

from pathlib import Path

from core.contracts import GameDetectResult
from .base import GameAdapter
from .generic_unity.adapter import GenericUnityAdapter
from .hsr.adapter import HsrAdapter
from .zzz.adapter import ZzzAdapter


_ADAPTERS: list[GameAdapter] = [
    ZzzAdapter(),
    HsrAdapter(),
    GenericUnityAdapter(),
]

_BY_ID: dict[str, GameAdapter] = {a.id: a for a in _ADAPTERS}


def list_adapters() -> list[GameAdapter]:
    return list(_ADAPTERS)


def get_adapter(adapter_id: str) -> GameAdapter:
    return _BY_ID.get((adapter_id or "").strip().lower(), _BY_ID["generic_unity"])


def resolve_adapter_for_directory(root: Path) -> tuple[GameAdapter, GameDetectResult]:
    # 安装树优先。散装块必须能唯一确定游戏，不能按注册顺序混库。
    for adapter in _ADAPTERS:
        if adapter.data_directory(root) and (result := adapter.detect(root)):
            return adapter, result
    fallback = _BY_ID["generic_unity"]
    matches = [(adapter, result) for adapter in _ADAPTERS
               if adapter is not fallback and (result := adapter.detect(root))]
    if len(matches) > 1:
        raise ValueError("检测到多种游戏的资源块，请分开存放并分别添加独立快照。")
    if matches:
        return matches[0]
    return fallback, fallback.detect(root) or GameDetectResult(
        fallback.id, root.name or fallback.name, fallback.bridge_game_type, root)
