"""通用数据契约与安全工具，供 core、games 适配器与 gui 共享（无游戏硬编码）。"""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass, field
from pathlib import Path


IMAGE_EXT = {".png", ".jpg", ".jpeg", ".bmp", ".tga", ".webp"}


def safe_name(name: str) -> str:
    cleaned = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", str(name or ""))[:72].strip(" .") or "unnamed"
    forbidden = {
        "CON", "PRN", "AUX", "NUL",
        *(f"COM{i}" for i in range(1, 10)),
        *(f"LPT{i}" for i in range(1, 10)),
    }
    return "_" + cleaned if cleaned.split(".")[0].upper() in forbidden else cleaned


def scoped(root: Path | str, relative: str | Path) -> Path:
    root_resolved = Path(root).resolve()
    path = Path(relative)
    if path.is_absolute() or path.drive or ".." in path.parts:
        raise ValueError(f"无效相对路径：{relative}")
    full = (root_resolved / path).resolve()
    if full == root_resolved or not full.is_relative_to(root_resolved):
        raise ValueError(f"路径越出目录：{relative}")
    return full


def read_json(path: Path) -> dict:
    return json.loads(path.read_text("utf-8-sig"))


def write_json(path: Path, data: dict) -> None:
    path.write_text(json.dumps(data, ensure_ascii=False, separators=(",", ":")), "utf-8")


def stamp(path: Path) -> list[int]:
    info = path.stat()
    return [info.st_size, info.st_mtime_ns]


def stable_id(value) -> str:
    return hashlib.sha256(repr(value).encode("utf-8")).hexdigest()[:18]


@dataclass(frozen=True)
class SectionSpec:
    """声明一个可扫描/可浏览的资源板块，前端侧栏和设置勾选项完全由它驱动。"""

    id: str
    label: str
    description: str = ""
    view_mode: str = "entity_3d"  # "entity_3d" | "media_2d"
    default_selected: bool = False
    supports_playable_filter: bool = False
    media_groups: tuple[str, ...] = ()
    nav_group: str = ""

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "label": self.label,
            "description": self.description,
            "view_mode": self.view_mode,
            "default_selected": self.default_selected,
            "supports_playable_filter": self.supports_playable_filter,
            "media_groups": list(self.media_groups),
            "nav_group": self.nav_group,
        }


@dataclass(frozen=True)
class GameDetectResult:
    """目录探测结果。"""

    adapter_id: str
    game_name: str
    bridge_game_type: str
    root: Path
    version: str = ""


def action_role(action: dict) -> str:
    return action.get("action_role") or ("showcase_transition" if action.get("is_showcase") else "common")


def link_scene_model(primary: dict, alternate: dict) -> None:
    """只折叠导航。保留首个场景的稳定键，同场景其它来源用模型 ID 区分。"""
    scenes = primary.setdefault("scene_models", {primary["scene_key"]: primary["id"]})
    key = alternate["scene_key"]
    if key in scenes:
        key = f'{key}:{alternate["id"]}'
    scenes[key] = alternate["id"]
    alternate["is_scene_alt"] = True
    alternate["parent_variant_key"] = primary["variant_key"]


@dataclass
class AssetEntity:
    """跨游戏统一的 3D 资产实体（角色 / NPC / 武器 / 怪物 / 场景物件等）。"""

    id: str
    section: str
    name: str                    # 卡片主标题（如官方中文名）
    english_name: str            # 卡片副标题（规范的官方英文名，若无则为空字符串）
    code: str                    # 内部代号（用于搜索与调试）
    full_name: str               # 完整展示名
    has_localized_name: bool
    version: str
    models: dict                 # model_id -> dict(id, name, label, variant, variant_key, variant_label, scene_key, scene_label, is_weapon, ...)
    actions: dict                # action_id -> dict(id, name, label, variant, group, duration, ...)
    aux_refs: tuple = ()
    native: dict | None = None
    sample: Path | None = None
    thumb_key: str = ""
    action_groups: tuple[str, ...] = ("全部",)
    idle_action_id: str = ""
    showcase: dict | None = None
    default_model_id: str = ""
    search_aliases: tuple[str, ...] = ()
    subtitle: str = ""

    def default_model(self) -> dict:
        if self.default_model_id in self.models:
            return self.models[self.default_model_id]
        return next((m for m in self.models.values() if not m.get("is_scene_alt")),
                    next(iter(self.models.values()), {}))

    def card(self) -> dict:
        primary_models = [m for m in self.models.values() if not m.get("is_scene_alt")] or list(self.models.values())
        variants = list(dict.fromkeys(
            m.get("variant_label") or ("专属武器" if m.get("is_weapon") else "默认外观")
            for m in primary_models
        ))
        first_model = self.default_model()
        native_name = first_model["name"] if first_model else self.code
        return {
            "id": self.id,
            "section": self.section,
            "name": self.name,
            "english_name": self.english_name,
            "full_name": self.full_name,
            "search_aliases": list(self.search_aliases),
            "code": self.code,
            "native_name": native_name,
            "subtitle": self.subtitle,
            "model_names": [m["name"] for m in self.models.values()],
            "has_cn": self.has_localized_name,
            "version": self.version,
            "variants": variants,
            "model_count": len(primary_models),
            "action_count": sum(action_role(a) != "showcase_transition" for a in self.actions.values()),
            "default_model_id": first_model["id"] if first_model else "",
            "idle_action_id": first_model.get("idle_action_id", self.idle_action_id),
        }

    def detail(self) -> dict:
        models_out = [
            {
                "id": item["id"],
                "name": item["name"],
                "variant": item.get("variant", ""),
                "variant_key": item.get("variant_key", ""),
                "variant_label": item.get("variant_label", "默认外观"),
                "skin_name": item.get("skin_name", ""),
                "form_name": item.get("form_name", ""),
                "layer_names": item.get("layer_names", {}),
                "motion_base": item.get("motion_base", ""),
                "scene_key": item.get("scene_key", "default"),
                "scene_label": item.get("scene_label", "常规"),
                "is_scene_alt": bool(item.get("is_scene_alt")),
                "parent_variant_key": item.get("parent_variant_key", ""),
                "scene_models": item.get("scene_models") or {},
                "is_weapon": bool(item.get("is_weapon")),
                "component_kind": item.get("component_kind", "actor"),
                "static_only": bool(item.get("static_only")),
                "idle_action_id": item.get("idle_action_id", "" if item.get("static_only") else self.idle_action_id),
                "mesh_status": item.get("mesh_status", "unknown"),
                "label": item.get("label") or item["name"],
            }
            for item in self.models.values()
        ]
        actions_out = [
            {
                "id": item["id"],
                "name": item["name"],
                "label": item.get("label") or item["name"],
                "variant": item.get("variant", ""),
                "variant_key": item.get("variant_key", ""),
                "has_base_clip": bool(item.get("base_clip")),
                "has_body": int(item.get("core_bones") or 0) > 0,
                "action_role": action_role(item),
                "short_name": item.get("short_name") or item["name"],
                "motion_base": item.get("motion_base", ""),
                "is_showcase": action_role(item) == "showcase_transition",
                "group": item.get("group", "其他"),
                "duration": item.get("duration"),
            }
            for item in self.actions.values()
        ]
        return {
            **self.card(),
            "models": models_out,
            "actions": actions_out,
            "action_groups": list(self.action_groups),
            "showcase": self.showcase or {},
        }

    def to_index_dict(self) -> dict:
        return {
            "id": self.id,
            "section": self.section,
            "name": self.name,
            "english_name": self.english_name,
            "code": self.code,
            "full_name": self.full_name,
            "search_aliases": list(self.search_aliases),
            "has_localized_name": bool(self.has_localized_name),
            "subtitle": self.subtitle,
            "version": self.version,
            "default_model_id": self.default_model().get("id", ""),
            "models": self.models,
            "actions": self.actions,
            "aux_refs": list(self.aux_refs),
            "thumb_key": self.thumb_key,
            "action_groups": list(self.action_groups),
            "idle_action_id": self.idle_action_id,
            "showcase": self.showcase or {},
        }

    @classmethod
    def from_index_dict(cls, data: dict, native: dict | None = None) -> "AssetEntity":
        return cls(
            id=str(data["id"]),
            section=str(data["section"]),
            name=str(data["name"]),
            english_name=str(data.get("english_name", "")),
            code=str(data.get("code", "")),
            full_name=str(data.get("full_name", data["name"])),
            has_localized_name=bool(data.get("has_localized_name", False)),
            version=str(data.get("version", "")),
            default_model_id=str(data.get("default_model_id") or ""),
            search_aliases=tuple(data.get("search_aliases") or ()),
            subtitle=str(data.get("subtitle") or ""),
            models=dict(data.get("models") or {}),
            actions=dict(data.get("actions") or {}),
            aux_refs=tuple(data.get("aux_refs", data.get("aux_cabs")) or ()),
            native=native,
            sample=None,
            thumb_key=str(data.get("thumb_key", "")),
            action_groups=tuple(data.get("action_groups") or ("全部",)),
            idle_action_id=str(data.get("idle_action_id", "")),
            showcase=dict(data.get("showcase") or {}) or None,
        )


@dataclass
class LibrarySnapshot:
    """适配器从 catalog 构建的统一视图快照。"""

    entities: dict[str, AssetEntity] = field(default_factory=dict)
    sections: dict[str, list] = field(default_factory=dict)
    media_by_id: dict[str, dict] = field(default_factory=dict)
    index_key: tuple | None = field(default=None, repr=False, compare=False)

    def __post_init__(self):
        # 子图不作为独立图鉴卡片，但仍须支持按原资源 ID 预览及导出。
        for rows in self.sections.values():
            for row in rows:
                if isinstance(row, dict) and row.get("id"):
                    self.media_by_id[row["id"]] = row
                    for part in row.get("parts", ()):
                        self.media_by_id[part["id"]] = part

    def to_index_dict(self) -> dict:
        section_entities: dict[str, list[str]] = {}
        section_media: dict[str, list[dict]] = {}
        for sec_id, items in self.sections.items():
            eids: list[str] = []
            media: list[dict] = []
            for item in items:
                if isinstance(item, AssetEntity):
                    eids.append(item.id)
                elif isinstance(item, dict):
                    media.append(item)
            if eids:
                if len(eids) != len(set(eids)) or not all(eid in self.entities for eid in eids):
                    raise ValueError(f"栏目 {sec_id} 存在重复或缺失的实体 ID。")
                section_entities[sec_id] = eids
            if media:
                section_media[sec_id] = media
        return {
            "entities": [e.to_index_dict() for e in self.entities.values()],
            "section_entities": section_entities,
            "section_media": section_media,
        }

    @classmethod
    def from_index_dict(cls, data: dict, native: dict | None = None) -> "LibrarySnapshot":
        entities: dict[str, AssetEntity] = {}
        for raw in data.get("entities", []):
            ent = AssetEntity.from_index_dict(raw, native=native)
            entities[ent.id] = ent

        sections: dict[str, list] = {}
        for sec_id, eids in (data.get("section_entities") or {}).items():
            if len(eids) != len(set(eids)):
                raise ValueError(f"栏目 {sec_id} 存在重复的实体 ID。")
            sections[sec_id] = [entities[eid] for eid in eids]

        for sec_id, rows in (data.get("section_media") or {}).items():
            sections.setdefault(sec_id, []).extend(rows)
        return cls(entities=entities, sections=sections)
