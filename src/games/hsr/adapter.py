"""星穹铁道扫描规则、目录分流与图鉴装配。"""

from __future__ import annotations

import re
from pathlib import Path

from core.fs_utils import is_reparse, walk_package_files
from core.contracts import AssetEntity, GameDetectResult, LibrarySnapshot, SectionSpec, safe_name, stable_id
from games.base import GameAdapter, describe_actions
from games.mapping_store import mapping_fingerprint
from games.media import index_images, keep_image, media_item
from . import catalog as rules
from .media import build_lightcones
from . import materials
# 旧调用方也从 adapter 导入元数据与分组辅助函数。
from .metadata import (
    LIGHTCONE_RE, ACTION_GROUPS, action_category, action_label, canonical_code, display_info,
    enemy_info, enemy_variant, form_name, image_info, is_noise_code, relic_info, relic_set,
    npc_info, role_body_type, skin_name, variant_label,
)
from .grouping import ATTACHMENT_RE, WEAPON_RE, _character_part, _enemy_kind, build_entity, group_models
from .motions import (
    AVATAR_CLIP_RE, BAD_CLIP_TAIL_RE, MONSTER_CLIP_RE, NPC_CLIP_RE, SHARED_BODY_ADV_CLIP_RE, _NON_ASCII_RE,
    _adv_base, _build_hsr_showcase, _hsr_clip_has_valid_motion, _is_bad_hsr_clip, _pick_hsr_idle, assemble_actions,
)


HSR_DATA = "StarRail_Data"
HSR_BUNDLE_EXTS = {".block", ".asb", ".bundle", ".unity3d", ".ab"}
HSR_SUBDIRS = ("StreamingAssets", "Persistent")

AVATAR_ASSET_RE = re.compile(r"^Avatar_([A-Za-z][A-Za-z0-9_]*?)_(\d{2})(?:_(.*))?$", re.I)

NPC_AVATAR_RENDER_RE = re.compile(
    r"^NPC_Avatar_(Lady|Maid|Girl|Boy|Lad|Male|Miss|Man|Kid|Special)_([A-Za-z][A-Za-z0-9_]*?)_(\d{2})_Render$",
    re.I,
)

# Full 的网格在 _Model，不取同名 _Render 外壳。
NPC_FULL_MODEL_RE = re.compile(r"^NPC_Full_W\d+_[A-Za-z]+_([A-Za-z0-9]+)_Model$", re.I)
# Special 则使用带网格与动画的 _Render。
NPC_SPECIAL_RENDER_RE = re.compile(
    r"^NPC_Special_([A-Za-z][A-Za-z0-9]*)_(\d{2})(?:_(\d{2}))?_Render$",
    re.I,
)

# 其他独立具名 NPC（排除 W0..W6 通用路人部件与噪声）
NPC_GENERIC_RE = re.compile(r"^NPC_(?!Avatar_|Full_|Special_|W\d+_)([A-Za-z][A-Za-z0-9]*(?:_[A-Za-z0-9]+){0,2}?)(?:_(\d{2}))?(?:_(.*))?$", re.I)

MONSTER_RE = re.compile(r"^Monster_(?:([A-Za-z0-9]+)_)?([A-Za-z][A-Za-z0-9_]*?)_(\d{2})(?:_(.*))?$", re.I)

AVATAR_MONSTER_PREFIX_RE = re.compile(
    r"^(?:AetherDivide|BKM|ActivitySummon|AvatarChange|SwordTraining|W\d+)_",
    re.I,
)

AVATAR_NON_CHAR_RE = re.compile(
    r"(?:Effect$|_Tail$|^GridFight_|^RtBattle_|^TB$|(?:^|_)Weapon(?:$|_)|(?:^|_)Swords?(?:$|_)|(?:^|_)Book(?:$|_)|(?:^|_)Card(?:$|_))",
    re.I,
)

BAD_MODEL_TAIL_RE = re.compile(
    r"(?:^|_)(?:ani|adv_ani|logic|effect|fx|vfx|collider|hitbox|shadow|camera|root|bone|bip\d+|"
    r"facial|blink|idleshow|skill|shaper_model|model_others|model_special|lod[1-9])(?:$|_)",
    re.I,
)

IMAGE_NOISE_RE = re.compile(
    r"^(?:GachaAvatarShow|GachaCardAdd|UI_Avatar_TargetHud|UI_Avatar_UltraMark|CardBg|CardCut|CardBord|SubTabIcon_LightCone_.*_Selected|TabIcon_LightCone_.*_Selected)",
    re.I,
)


def _hsr_data_dir(root: Path) -> Path | None:
    if root.name.lower() == HSR_DATA.lower():
        return root
    child = root / HSR_DATA
    return child if child.is_dir() and not is_reparse(child) else None


def _game_version(root: Path) -> str:
    base = root.parent if root.name.lower() == HSR_DATA.lower() else root
    try:
        with (base / "config.ini").open(encoding="utf-8-sig", errors="replace") as f:
            for line in f:
                key, _, value = line.strip().partition("=")
                if key.lower() == "game_version":
                    return value.strip()
    except OSError:
        pass
    return ""


class HsrAdapter(GameAdapter):
    id = "hsr"
    name = "崩坏：星穹铁道"
    bridge_game_type = "SR"
    scan_scope_deps = {"enemies": ("characters",), "images": ("lightcones",)}
    preview_diffuse_slots = materials.DIFFUSE_SLOTS
    preview_texture_slots = materials.TEXTURE_SLOTS
    preview_material_properties = materials.MATERIAL_PROPERTIES
    preview_non_diffuse_patterns = materials.NON_DIFFUSE_PATTERNS
    executable_names = ("StarRail.exe",)
    default_shader = "toon"
    catalog_salt = "v4"

    def preview_material_version(self, model: dict) -> int:
        return materials.MATERIAL_VERSION

    def effective_salt(self) -> str:
        return f"{self.catalog_salt}:{mapping_fingerprint(self.id)}"

    def sections(self) -> list[SectionSpec]:
        return rules.sections()

    def action_groups(self) -> tuple[str, ...]:
        return ACTION_GROUPS

    def classify_texture(self, name: str) -> str:
        name = name.casefold()
        if "ramp" in name:
            return "effect"
        channel = re.search(r"_(mask|normal)(?:_[alu]){0,2}\.png$", name)
        if channel:
            return channel[1]
        if "stocking" in name:
            return "mask"
        kind = super().classify_texture(name)
        if kind == "other" and re.search(r"_color(?:rgb)?(?:_[alu]){0,2}\.png$", name):
            return "basecolor"
        return kind

    def classify_action(self, raw_name: str) -> str:
        return action_category(raw_name)

    def detect(self, root: Path) -> GameDetectResult | None:
        if not root.is_dir():
            return None
        data_dir = _hsr_data_dir(root)
        if data_dir is None:
            return None
        return GameDetectResult(
            adapter_id=self.id,
            game_name=self.name,
            bridge_game_type=self.bridge_game_type,
            root=root,
            version=_game_version(root),
        )

    def discover_packages(self, root: Path, file_stats: dict | None = None) -> list[Path]:
        data_dir = _hsr_data_dir(root)
        if data_dir is None:
            raise ValueError("未找到 StarRail_Data 目录，请选择《崩坏：星穹铁道》安装目录。")
        sources: list[Path] = []
        for sub in HSR_SUBDIRS:
            sources.extend(walk_package_files(data_dir / sub, HSR_BUNDLE_EXTS, file_stats=file_stats))
        if not sources:
            sources.extend(walk_package_files(data_dir, HSR_BUNDLE_EXTS, file_stats=file_stats))
        return sorted(set(sources))

    def build_scan_spec(self, scopes: list[str], game_type: str | None = None) -> dict:
        return rules.build_scan_spec(set(self.normalize_scopes(scopes)), game_type or self.bridge_game_type)

    def build_library(self, catalog: dict) -> LibrarySnapshot:
        entities: dict[str, AssetEntity] = {}
        sections: dict[str, list] = {s.id: [] for s in self.sections()}
        version = catalog.get("version") or "SR"

        model_groups: dict[str, dict[str, list[tuple[int, str, str, dict]]]] = {
            "characters": {},
            "npcs": {},
            "enemies": {},
        }
        clip_groups: dict[str, dict[str, list[tuple[str, dict]]]] = {
            "characters": {},
            "npcs": {},
            "enemies": {},
        }
        shared_adv_clips: dict[tuple[str, str], list[dict]] = {}
        detected_body_type: dict[str, str] = {}
        lightcones_seen: dict[str, dict] = {}
        relics_seen: dict[str, dict] = {}
        images_seen: dict[str, dict] = {}

        for entry in self.ordered_entries(catalog):
            kind = entry.get("kind") or ""
            name = entry.get("name") or ""
            comps = int(entry.get("comps", 0))

            if kind in ("Texture2D", "Sprite"):
                if IMAGE_NOISE_RE.search(name):
                    continue
                if entry.get("scope") == "relics":
                    keep_image(relics_seen, entry)
                elif LIGHTCONE_RE.fullmatch(name):
                    keep_image(lightcones_seen, entry)
                else:
                    keep_image(images_seen, entry)
                continue

            if kind == "AnimationClip":
                if not _hsr_clip_has_valid_motion(entry):
                    continue
                # 0) 收集共用体型大世界主骨架动作（54 根躯干/四肢/头部骨骼）
                m_sb = SHARED_BODY_ADV_CLIP_RE.match(name)
                if m_sb:
                    bt, tail = m_sb.group(1).casefold(), m_sb.group(2)
                    if not _is_bad_hsr_clip(name, tail):
                        shared_adv_clips.setdefault((bt, tail.casefold()), []).append(entry)
                    continue

                m_ac = AVATAR_CLIP_RE.match(name)
                if m_ac:
                    raw_code, c_var, _, c_tail = m_ac.group(1), m_ac.group(2), m_ac.group(3), m_ac.group(4)
                    if not _is_bad_hsr_clip(name, c_tail):
                        if AVATAR_MONSTER_PREFIX_RE.match(raw_code):
                            clip_groups["enemies"].setdefault(raw_code, []).append((c_var, entry))
                        elif not AVATAR_NON_CHAR_RE.search(raw_code):
                            code, entry = _character_part(raw_code, entry)
                            if not is_noise_code(code):
                                clip_groups["characters"].setdefault(code, []).append((c_var, entry))
                    continue

                m_mc = MONSTER_CLIP_RE.match(name)
                if m_mc:
                    w_tag = (m_mc.group(1) or "").strip()
                    raw_mon = f"{w_tag}_{m_mc.group(2)}" if w_tag else m_mc.group(2)
                    c_var = m_mc.group(3) or "00"
                    c_tail = m_mc.group(5)
                    if not _is_bad_hsr_clip(name, c_tail):
                        clip_groups["enemies"].setdefault(raw_mon, []).append((c_var, entry))
                    continue

                m_nc = NPC_CLIP_RE.match(name)
                if m_nc:
                    npc_key = m_nc.group(1)
                    c_var = m_nc.group(2) or "00"
                    c_tail = m_nc.group(4)
                    if not is_noise_code(npc_key) and not _is_bad_hsr_clip(name, c_tail):
                        clip_groups["npcs"].setdefault(npc_key, []).append((c_var, entry))
                continue

            if kind != "GameObject" or comps < 2:
                continue

            # 1) 剧情渲染角色 Prefab：同时提取角色真实体型（Lady/Maid/Girl/Boy/Lad/Male/Miss/Kid）用于匹配共用大世界主骨架
            m_ren = NPC_AVATAR_RENDER_RE.match(name)
            if m_ren:
                bt = m_ren.group(1)
                code, entry = _character_part(m_ren.group(2), entry)
                var = m_ren.group(3)
                if not is_noise_code(code):
                    detected_body_type.setdefault(entry.get("motion_base") or code, bt.casefold())
                    model_groups["characters"].setdefault(code, []).append((1, var, "render", entry))
                continue

            # 2) 主角色 Prefab：Avatar_<Code>_<Var>
            m_av = AVATAR_ASSET_RE.match(name)
            if m_av:
                raw_code = m_av.group(1)
                var = m_av.group(2)
                tail = (m_av.group(3) or "").strip("_")
                if tail and BAD_MODEL_TAIL_RE.search(tail):
                    continue
                if AVATAR_MONSTER_PREFIX_RE.match(raw_code):
                    prio = 0 if not tail else 2
                    model_groups["enemies"].setdefault(raw_code, []).append((prio, var, "main" if prio == 0 else "alt", entry))
                    continue
                if AVATAR_NON_CHAR_RE.search(raw_code):
                    continue
                code, entry = _character_part(raw_code, entry)
                if is_noise_code(code):
                    continue
                if not tail:
                    model_groups["characters"].setdefault(code, []).append((0, var, "main", entry))
                elif tail.casefold() == "model_chara":
                    model_groups["characters"].setdefault(code, []).append((3, var, "bare", entry))
                else:
                    model_groups["characters"].setdefault(code, []).append((2, var, "alt", entry))
                continue

            # 3) 敌人与首领
            # 一阶段可可利亚的两把武器与本体同包，但名称不含世界与形态编号。
            if re.fullmatch(r"Monster_CocoliaP1_Weapon_[12]", name, re.I):
                model_groups["enemies"].setdefault("W1_CocoliaP1", []).append((2, "00", "alt", entry))
                continue
            m_mon = MONSTER_RE.match(name)
            if m_mon:
                tail = (m_mon.group(4) or "").strip("_")
                if tail and BAD_MODEL_TAIL_RE.search(tail):
                    continue
                w_tag = (m_mon.group(1) or "").strip()
                raw_mon = f"{w_tag}_{m_mon.group(2)}" if w_tag else m_mon.group(2)
                var = m_mon.group(3)
                prio = 0 if not tail else (3 if tail.casefold() == "model_chara" else 2)
                model_groups["enemies"].setdefault(raw_mon, []).append((prio, var, "main" if prio == 0 else "alt", entry))
                continue

            # 4) 特殊具名 NPC（NPC_Special_*_Render）与其他独立具名 NPC
            full = NPC_FULL_MODEL_RE.fullmatch(name)
            if full:
                if npc_info(full[1])[2] and entry.get("mesh_status") in (None, "confirmed", "external"):
                    model_groups["npcs"].setdefault(full[1], []).append((0, "00", "full", entry))
                continue

            m_nspec = NPC_SPECIAL_RENDER_RE.match(name)
            if m_nspec:
                npc_key = m_nspec.group(1)
                if not is_noise_code(npc_key) and npc_key.casefold() != "defaultblank":
                    var = f"{m_nspec.group(2)}_{m_nspec.group(3)}" if m_nspec.group(3) else m_nspec.group(2)
                    model_groups["npcs"].setdefault(npc_key, []).append((0, var, "render", entry))
                continue

            m_npc = NPC_GENERIC_RE.match(name)
            if m_npc:
                tail = (m_npc.group(3) or "").strip("_")
                if tail and BAD_MODEL_TAIL_RE.search(tail):
                    continue
                if tail.casefold() in ("batchanimation", "capsuleaotemplate"):
                    continue
                npc_key = m_npc.group(1)
                if is_noise_code(npc_key):
                    continue
                var = m_npc.group(2) or "00"
                prio = 0 if (not tail or tail.casefold() == "render") else 2
                model_groups["npcs"].setdefault(npc_key, []).append((prio, var, "render" if tail.casefold() == "render" else "main", entry))
                continue

        for sec_id, gkey, deduped, raw_clips in group_models(model_groups, clip_groups):
            actions, clip_list_for_idle = assemble_actions(
                sec_id, gkey, raw_clips, detected_body_type, shared_adv_clips)
            entity = build_entity(self, catalog, version, sec_id, gkey, deduped, actions, clip_list_for_idle)
            entities[entity.id] = entity
            sections[sec_id].append(entity)

        sections["characters"].sort(key=lambda r: (not r.has_localized_name, len(r.actions) == 0, -len(r.actions), r.name.casefold()))
        for sec_id in ("npcs", "enemies"):
            sections[sec_id].sort(key=lambda r: (not r.has_localized_name, len(r.actions) == 0, -len(r.actions), r.name.casefold()))

        sections["lightcones"] = build_lightcones(lightcones_seen, images_seen)
        for key, entry in sorted(relics_seen.items()):
            sections["relics"].append(media_item(entry, *relic_info(key), subtitle=relic_set(key)))
        index_images(sections, images_seen, self.section_spec("images"), image_info)
        for entity in entities.values():
            describe_actions(entity, adventure_prefix="_adv_ani_")
        return LibrarySnapshot(entities=entities, sections=sections)
