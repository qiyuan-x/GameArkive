"""通用 AnimeStudio / Unity 适配器：直接复用 AnimeStudio 原生 GameType 自动识别多款游戏并通用归组。"""

from __future__ import annotations

import os
import re
import stat
from pathlib import Path

from core.bridge_client import is_reparse
from core.contracts import AssetEntity, GameDetectResult, LibrarySnapshot, SectionSpec, safe_name
from games.base import GameAdapter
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

ACTOR_GROUP_RE = re.compile(r"^(Avatar|NPC|Monster|Weapon|Char|Hero)_([A-Za-z0-9]+)(?:_(\d{2}))?", re.I)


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
        low = (item.get("name") or "").casefold()
        tail = low.split("_ani_", 1)[-1] if "_ani_" in low else low
        if "idle" not in tail and "standby" not in tail:
            continue
        if bad_re.search(tail):
            continue
        if "idle_loop" in tail or tail.endswith("_idle"):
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
    catalog_salt = "unity-generic-v3"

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

    def _walk_packages(self, base: Path, file_stats: dict | None) -> list[Path]:
        found: list[Path] = []
        if not base.is_dir() or is_reparse(base):
            return found
        for dirpath, dirnames, filenames in os.walk(base):
            cur = Path(dirpath)
            dirnames[:] = [d for d in dirnames if not is_reparse(cur / d)]
            for fname in filenames:
                if Path(fname).suffix.lower() not in UNITY_BUNDLE_EXTS:
                    continue
                fp = cur / fname
                try:
                    info = fp.stat(follow_symlinks=False)
                    if getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT or stat.S_ISLNK(info.st_mode):
                        continue
                    if not stat.S_ISREG(info.st_mode) or info.st_size < 1024:
                        continue
                    found.append(fp)
                    if file_stats is not None:
                        file_stats[fp] = [info.st_size, info.st_mtime_ns]
                except OSError:
                    continue
        return found

    def discover_packages(self, root: Path, file_stats: dict | None = None) -> list[Path]:
        sources: list[Path] = []
        matched = _match_known_profile(root)
        if matched is not None:
            data_dir, _, _, subdirs = matched
            for sub in subdirs:
                sources.extend(self._walk_packages(data_dir / sub, file_stats))
            if not sources:
                sources.extend(self._walk_packages(data_dir, file_stats))
        else:
            sources.extend(self._walk_packages(root, file_stats))
        sources = sorted(set(sources))
        return sources

    def build_scan_spec(self, scopes: list[str], game_type: str | None = None) -> dict:
        return rules.build_scan_spec(set(self.normalize_scopes(scopes)), game_type or self.bridge_game_type)

    def build_library(self, catalog: dict) -> LibrarySnapshot:
        entities: dict[str, AssetEntity] = {}
        sections: dict[str, list] = {s.id: [] for s in self.sections()}
        version = catalog.get("version") or catalog.get("profile") or "Unity"

        models_by_group: dict[str, list[dict]] = {}
        clips_by_group: dict[str, list] = {}

        def _actor_key(asset_name: str) -> str:
            m = ACTOR_GROUP_RE.match(asset_name)
            if not m:
                return ""
            return f"{m.group(1)}_{m.group(2)}".casefold()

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
                # 跳过星铁技能道具碎片（如 Skill_XXX_Model、Model_Effect），保留主体角色/怪物/武器模型
                low = entry["name"].casefold()
                if re.search(r"(?:_effect|_skill_.*_model|_idleshow_.*_model|_lod[1-9](?:_|$))", low):
                    continue
                gkey = _actor_key(entry["name"]) or entry["name"].casefold()
                models_by_group.setdefault(gkey, []).append(entry)
            elif kind == "AnimationClip":
                gkey = _actor_key(entry["name"])
                if gkey:
                    clips_by_group.setdefault(gkey, []).append(entry)

        for gkey, cand_models in sorted(models_by_group.items()):
            # 优先保留主体模型（如 *_Model_Chara），按名称去重并优先高组件数
            dedup_models: dict[str, dict] = {}
            for item in cand_models:
                mk = item["name"].casefold()
                prev = dedup_models.get(mk)
                if prev is None or int(item.get("comps", 0)) > int(prev.get("comps", 0)):
                    dedup_models[mk] = item

            ordered = sorted(
                dedup_models.values(),
                key=lambda x: (
                    not x["name"].casefold().endswith("_model_chara"),
                    "_model_others" in x["name"].casefold() or "_model_special" in x["name"].casefold(),
                    -int(x.get("comps", 0)),
                    len(x["name"]),
                    x["name"].casefold(),
                ),
            )
            primary = ordered[0]
            name = primary["name"]
            # 严禁按 Avatar/Monster/NPC 等大类前缀全库广播动作，仅严格匹配同分组键，防止 N×M 动作引用爆炸
            matched_clips = clips_by_group.get(gkey, [])
            # 去重同名动画
            clip_dedup = {}
            for c in matched_clips:
                clip_dedup.setdefault(c["name"].casefold(), c)
            unique_clips = list(clip_dedup.values())

            formatted_models = {}
            for idx, item in enumerate(ordered[:12]):
                mname = item["name"]
                v_label = "默认外观" if idx == 0 else mname.replace(gkey, "", 1).strip("_") or f"外观 {idx + 1}"
                formatted_models[item["id"]] = {
                    **item,
                    "variant": "" if idx == 0 else v_label,
                    "variant_key": "" if idx == 0 else v_label.casefold(),
                    "variant_label": v_label,
                    "scene_key": "default",
                    "scene_label": "常规",
                    "is_weapon": False,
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
                    c["id"]: {**c, "label": c["name"], "variant": "", "group": "其他", "duration": None}
                    for c in unique_clips
                },
                native=catalog,
                thumb_key=f"unity_models_{safe_name(primary['id']).lower()}",
                action_groups=self.action_groups(),
                idle_action_id=_pick_generic_idle(unique_clips),
            )
            entities[rid] = entity
            sections["models"].append(entity)

        sections["models"].sort(key=lambda r: (
            not r.name.lower().startswith("avatar_"),
            len(r.actions) == 0,
            -len(r.actions),
            r.name.casefold(),
        ))
        sections["textures"].sort(key=lambda x: x["name"].casefold())
        return LibrarySnapshot(entities=entities, sections=sections)
