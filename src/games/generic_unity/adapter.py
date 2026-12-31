"""通用 AnimeStudio / Unity 适配器：直接复用 AnimeStudio 原生 GameType 自动识别多款游戏并通用归组。"""

from __future__ import annotations

import re
from pathlib import Path

from core.fs_utils import is_reparse, walk_package_files
from core.contracts import AssetEntity, GameDetectResult, LibrarySnapshot, SectionSpec, safe_name
from games.base import GameAdapter, action_words, describe_actions
from . import catalog as rules


UNITY_BUNDLE_EXTS = {".block", ".asb", ".blk", ".bundle", ".unity3d", ".ab", ".assets", ".assetbundle"}

# 目录名 -> (展示名称, AnimeStudio 原生 GameType, 优先扫描子目录)
KNOWN_ANIMESTUDIO_PROFILES: tuple[tuple[str, str, str, tuple[str, ...]], ...] = (
    ("GenshinImpact_Data", "原神", "GI", ("StreamingAssets", "Persistent")),
    ("YuanShen_Data", "原神", "GI", ("StreamingAssets", "Persistent")),
    ("BH3_Data", "崩坏3", "BH3", ("StreamingAssets", "Persistent")),
    ("TOT_Data", "未定事件簿", "TOT", ("StreamingAssets", "Persistent")),
    ("ArknightsEndfield_Data", "明日方舟：终末地", "ArknightsEndfield", ("StreamingAssets", "Persistent")),
    ("LoveAndDeepspace_Data", "恋与深空", "LoveAndDeepspace", ("StreamingAssets", "Persistent")),
)

WEAPON_RE = re.compile(r"(?:^|_)weapon\d*(?:_|$)", re.I)
ANIMATION_RE = re.compile(r"^(.+)_(?:ani|anim|animation)_(.+)$", re.I)
MOTION_RE = re.compile(
    r"^(?:(.+)_)?((?:idle|standby|walk|run|jump|attack|hit|death|skill|dash|sprint|talk|dialog(?:ue)?|emote)\d*(?:_.*)?)$", re.I,
)


def _match_known_profile(root: Path):
    root_low = root.name.lower()
    for data_name, display_name, game_type, subdirs in KNOWN_ANIMESTUDIO_PROFILES:
        if root_low == data_name.lower():
            return root, display_name, game_type, subdirs
        child = root / data_name
        if child.is_dir() and not is_reparse(child):
            return child, display_name, game_type, subdirs
    return None


def _read_config_version(root: Path, data_dir: Path | None) -> str:
    base = root.parent if (data_dir is not None and root == data_dir) else root
    try:
        with (base / "config.ini").open(encoding="utf-8-sig", errors="replace") as f:
            for line in f:
                key, _, value = line.strip().partition("=")
                if key.lower() == "game_version":
                    return value.strip()
    except OSError:
        pass
    return ""


def _pick_generic_idle(clips: list[dict]) -> str:
    best_id = ""
    best_score = 999
    bad_re = re.compile(r"(?:^|_)(?:floater|ac|facial|blink|weapon|camera|afk)(?:$|_)", re.I)
    for item in clips:
        tail = item["short_name"].casefold()
        if not action_words(item["short_name"]) & {"idle", "standby"}:
            continue
        if bad_re.search(tail):
            continue
        if tail == "idle" or "idle_loop" in tail or tail.endswith("_idle"):
            score = 1
        elif "idle_show" in tail or "stand_idle" in tail or "standby" in tail:
            score = 2
        else:
            score = 4
        if score < best_score:
            best_score = score
            best_id = item["id"]
    return best_id


class GenericUnityAdapter(GameAdapter):
    id = "generic_unity"
    name = "通用 Unity 游戏"
    bridge_game_type = "Normal"
    default_shader = "textured"
    catalog_salt = "unity-generic-v5"

    def sections(self) -> list[SectionSpec]:
        return rules.sections()

    def detect(self, root: Path) -> GameDetectResult | None:
        if not root.is_dir():
            return None
        matched = _match_known_profile(root)
        if matched is not None:
            data_dir, display_name, game_type, _ = matched
            return GameDetectResult(
                adapter_id=self.id,
                game_name=display_name,
                bridge_game_type=game_type,
                root=root,
                version=_read_config_version(root, data_dir),
            )
        return GameDetectResult(
            adapter_id=self.id,
            game_name=root.name or self.name,
            bridge_game_type=self.bridge_game_type,
            root=root,
            version=_read_config_version(root, None),
        )

    def discover_packages(self, root: Path, file_stats: dict | None = None) -> list[Path]:
        sources: list[Path] = []
        matched = _match_known_profile(root)
        if matched is not None:
            data_dir, _, _, subdirs = matched
            for sub in subdirs:
                sources.extend(walk_package_files(data_dir / sub, UNITY_BUNDLE_EXTS, file_stats=file_stats))
            if not sources:
                sources.extend(walk_package_files(data_dir, UNITY_BUNDLE_EXTS, file_stats=file_stats))
        else:
            sources.extend(walk_package_files(root, UNITY_BUNDLE_EXTS, file_stats=file_stats))
        sources = sorted(set(sources))
        return sources

    def build_scan_spec(self, scopes: list[str], game_type: str | None = None) -> dict:
        return rules.build_scan_spec(set(self.normalize_scopes(scopes)), game_type or self.bridge_game_type)

    def build_library(self, catalog: dict) -> LibrarySnapshot:
        entities: dict[str, AssetEntity] = {}
        sections: dict[str, list] = {s.id: [] for s in self.sections()}
        version = catalog.get("version") or catalog.get("profile") or "Unity"

        models: dict[str, dict] = {}
        clips: list[dict] = []
        actors_by_source: dict[tuple, set[str]] = {}

        for entry in self.ordered_entries(catalog):
            kind = entry["kind"]
            scope = entry.get("scope", "models")
            if scope == "textures" and kind in ("Texture2D", "Sprite"):
                item = {
                    "id": entry["id"],
                    "name": entry["name"],
                    "group": kind,
                    "kind": kind,
                    "source": entry["source"],
                    "path_id": entry["path_id"],
                    "offset": int(entry.get("offset", -1)),
                }
                sections["textures"].append(item)
                continue
            if kind == "GameObject" and int(entry.get("comps", 0)) >= 2:
                low = entry["name"].casefold()
                if not low or re.search(r"_lod[1-9](?:_|$)", low):
                    continue
                if low not in models or int(entry["comps"]) > int(models[low]["comps"]):
                    models[low] = entry
                if not WEAPON_RE.search(low):
                    source = (entry["source"], entry.get("cab", ""))
                    actors_by_source.setdefault(source, set()).add(low)
            elif kind == "AnimationClip":
                clips.append(entry)

        # 使用完整模型名作身份；只将明确带 Weapon 标记的部件归入已存在的本体。
        models_by_group: dict[str, list[dict]] = {}
        for key, item in models.items():
            weapon = WEAPON_RE.search(key)
            stem = key[:weapon.start()] if weapon else key
            group = stem if stem in models else key
            models_by_group.setdefault(group, []).append({**item, "is_weapon": bool(weapon)})

        clips_by_group: dict[str, dict[str, dict]] = {}
        for clip in clips:
            match = ANIMATION_RE.match(clip["name"]) or MOTION_RE.match(clip["name"])
            if not match:
                continue
            owner, short = match.groups()
            if owner and (owner.casefold() in models or owner.casefold() not in ("anim", "ani", "animation")):
                key = owner.casefold()
            else:
                # 无主语的 Idle、Walk 等仅在同一源文件和 CAB 内有唯一候选时关联。
                candidates = actors_by_source.get((clip["source"], clip.get("cab", "")), ())
                if len(candidates) != 1:
                    continue
                key = next(iter(candidates))
            if key in models and not WEAPON_RE.search(key):
                clips_by_group.setdefault(key, {}).setdefault(clip["name"].casefold(), {**clip, "short_name": short})

        for gkey, cand_models in models_by_group.items():
            primary = models[gkey]
            name = primary["name"]
            unique_clips = list(clips_by_group.get(gkey, {}).values())
            idle_id = _pick_generic_idle(unique_clips)

            formatted_models = {}
            for item in sorted(cand_models, key=lambda m: (m["is_weapon"], m["name"].casefold())):
                mname = item["name"]
                is_weapon = item["is_weapon"]
                variant = mname[len(name):].lstrip("_")
                formatted_models[item["id"]] = {
                    **item,
                    "variant": variant,
                    "variant_key": variant.casefold(),
                    "variant_label": variant or ("武器" if is_weapon else "默认外观"),
                    "scene_key": "weapon" if is_weapon else "default",
                    "scene_label": "武器" if is_weapon else "常规",
                    "component_kind": "weapon" if is_weapon else "actor",
                    "static_only": is_weapon,
                    "idle_action_id": "" if is_weapon else idle_id,
                    "label": mname,
                }

            rid = f'{catalog["id"]}:models:{primary["id"]}'
            entity = AssetEntity(
                id=rid,
                section="models",
                name=name,
                english_name="",
                code=gkey,
                full_name=name,
                has_localized_name=False,
                version=version,
                models=formatted_models,
                actions={
                    c["id"]: {**c, "label": c["name"], "variant": "", "group": self.classify_action(c["short_name"])}
                    for c in unique_clips
                },
                native=catalog,
                thumb_key=f"unity_models_{safe_name(primary['id']).lower()}",
                action_groups=self.action_groups(),
                default_model_id=primary["id"],
                idle_action_id=idle_id,
            )
            describe_actions(entity)
            entities[rid] = entity
            sections["models"].append(entity)

        sections["models"].sort(key=lambda r: (
            len(r.actions) == 0,
            -len(r.actions),
            r.name.casefold(),
        ))
        sections["textures"].sort(key=lambda x: x["name"].casefold())
        return LibrarySnapshot(entities=entities, sections=sections)
