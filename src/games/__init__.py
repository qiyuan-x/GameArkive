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
    for adapter in _ADAPTERS:
        result = adapter.detect(root)
        if result is not None:
            return adapter, result
    fallback = _BY_ID["generic_unity"]
    return fallback, GameDetectResult(
        adapter_id=fallback.id,
        game_name=root.name or fallback.name,
        bridge_game_type=fallback.bridge_game_type,
        root=root,
        version="",
    )
