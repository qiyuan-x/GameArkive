"""《崩坏：星穹铁道》图鉴、其他资源及双轨动画适配。"""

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
from .metadata import (
    LIGHTCONE_RE,
    ACTION_GROUPS,
    action_category,
    action_label,
    canonical_code,
    display_info,
    enemy_info,
    enemy_variant,
    form_name,
    image_info,
    is_noise_code,
    relic_info,
    relic_set,
    npc_info,
    role_body_type,
    skin_name,
    variant_label,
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

WEAPON_RE = re.compile(r"(?:_|:)(?:weapon\d*|chainsaw|hearsesword)(?:_|$)", re.I)
ATTACHMENT_RE = re.compile(
    r"_(?:SundayHand|PolluxHand|DawnsEyeRing|FireProwlerMobius|Limb|Trail|IntensifierBuff\d*|"
    r"Skin:(?:Hand|_ADV_DrivenBridge))(?:_|$)", re.I,
)

BAD_CLIP_TAIL_RE = re.compile(
    r"(?:^|_)(?:camera|cam|fx|eff|vfx|facial|blink|lip|shader|mat|timeline|rimglow|light|"
    r"empty|zero|tpose|apose|bindpose|additive)(?:$|_)",
    re.I,
)
_NON_ASCII_RE = re.compile(r"[^\x00-\x7f]")

# 共用体型大世界主骨架动作（54 根躯干/四肢/头部骨骼）：Avatar_Lady_Adv_Ani_StandBy / Avatar_Maid_Adv_Ani_Walk
SHARED_BODY_ADV_CLIP_RE = re.compile(
    r"^Avatar_(Lady|Maid|Miss|Girl|Boy|Lad|Male|Kid)_Adv_Ani_(.+)$",
    re.I,
)
AVATAR_CLIP_RE = re.compile(r"^Avatar_([A-Za-z][A-Za-z0-9_]*?)_(\d{2})_(?:(Adv)_)?Ani_(.+)$", re.I)
MONSTER_CLIP_RE = re.compile(r"^Monster_(?:([A-Za-z0-9]+)_)?([A-Za-z][A-Za-z0-9_]*?)(?:_(\d{2}))?_(?:(Adv)_)?Ani_(.+)$", re.I)
NPC_CLIP_RE = re.compile(r"^NPC_(?!Avatar_)([A-Za-z][A-Za-z0-9]*(?:_[A-Za-z0-9]+){0,2}?)(?:_(\d{2}))?_(?:(Adv)_)?Ani_(.+)$", re.I)

IMAGE_NOISE_RE = re.compile(
    r"^(?:GachaAvatarShow|GachaCardAdd|UI_Avatar_TargetHud|UI_Avatar_UltraMark|CardBg|CardCut|CardBord|SubTabIcon_LightCone_.*_Selected|TabIcon_LightCone_.*_Selected)",
    re.I,
)


def _is_bad_hsr_clip(raw_name: str, tail: str) -> bool:
    if not raw_name or _NON_ASCII_RE.search(raw_name):
        return True
    return bool(BAD_CLIP_TAIL_RE.search(tail))


def _hsr_clip_has_valid_motion(entry: dict) -> bool:
    dur = entry.get("duration")
    if dur is None:
        return True
    if float(dur) <= 0.05:
        return False
    if int(entry.get("frames", 0)) <= 3 or int(entry.get("tracks", 0)) <= 0:
        return False
    return True


def _character_part(raw: str, entry: dict) -> tuple[str, dict]:
    # 同一实体的不同骨架可以共用 00/01 编号，不能共用动作或体型。
    code = canonical_code(raw)
    if code == "Sam":
        return "Firefly", {**entry, "motion_base": "sam"}
    if code in ("Firefly", "Cyrene"):
        return code, {**entry, "motion_base": raw.casefold()}
    return code, entry


def _adv_base(clip: dict, candidates: list[dict]) -> dict | None:
    # 实包 BeHit 有约 4 帧（60 Hz）的固定差；两段时长各自取整到毫秒。
    duration = clip.get("duration")
    if duration is None and "core_bones" not in clip:
        # 无签名的老索引只允许同体型、同名的老基础片。
        return next((c for c in candidates if c.get("duration") is None and "core_bones" not in c), None)
    if duration is None:
        return None
    valid = (c for c in candidates if c.get("core_bones", 0) > 0 and c.get("duration") is not None
             and abs(c["duration"] - duration) <= 0.068)
    return min(valid, key=lambda c: abs(c["duration"] - duration), default=None)


def _enemy_kind(name: str) -> str:
    if WEAPON_RE.search(name):
        return "weapon"
    return "attachment" if ATTACHMENT_RE.search(name) else "actor"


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


def _pick_hsr_idle(clips: list[dict], preferred_variant: str = "") -> str:
    # 完整尾名白名单：攻击、坐姿转场等复合动作不能因含 StandBy 而入选。
    ranks = ("standby", "standby_01", "idle", "idle_loop", "common_idle", "elfstandby",
             "teamstandby", "mazestandby", "maze_standby", "standby_loop", "specialstandby",
             "mazeidle01", "common_idleshow", "idle_show_01", "idleshow", "idleshow01")
    candidates = []
    for item in clips:
        variant = item["variant_key"]
        if variant and variant != preferred_variant:
            continue
        name = item["name"].casefold()
        tail = name.split("_ani_", 1)[-1]
        if tail in ranks:
            candidates.append((variant != preferred_variant, ranks.index(tail),
                               "_adv_ani_" not in name, item["id"]))
    return min(candidates)[-1] if candidates else ""


def _build_hsr_showcase(clips: list[dict], formatted_models: dict[str, dict]) -> dict | None:
    """组装星穹铁道角色官方展示动作集（待机 / 展示 1 / 展示 2 / 入队）。"""
    variants = {(m["motion_base"], m["variant_key"]) for m in formatted_models.values()}
    by_variant: dict[str, dict] = {}
    used_tabs: set[str] = set()

    def _pick_by_tails(rig_clips: list[dict], vk: str, exact_tails: tuple[str, ...]) -> str:
        cands = []
        for item in rig_clips:
            item_vk = item.get("variant_key", "")
            if item_vk and item_vk != vk:
                continue
            low = (item.get("name") or "").casefold()
            tail = low.split("_ani_", 1)[-1] if "_ani_" in low else low
            if tail not in exact_tails:
                continue
            var_pen = 0 if item_vk == vk else 10
            tail_rank = exact_tails.index(tail)
            adv_pen = 20 if ("_adv_ani_" in low and not item.get("base_clip")) else 0
            cands.append((var_pen, adv_pen, tail_rank, item["id"]))
        cands.sort()
        return cands[0][3] if cands else ""

    for rig, vk in sorted(variants):
        rig_clips = [c for c in clips if c["motion_base"] == rig]
        states: dict[str, str] = {}
        standby_id = _pick_by_tails(rig_clips, vk, ("standby", "standby_01", "idle", "idle_loop")) or _pick_hsr_idle(rig_clips, vk)
        if standby_id:
            states["hsr_standby"] = standby_id
        show1_id = _pick_by_tails(rig_clips, vk, ("idle_show_01", "idleshow_01", "common_idleshow", "idleshow"))
        if show1_id and show1_id != standby_id:
            states["hsr_show1"] = show1_id
        show2_id = _pick_by_tails(rig_clips, vk, ("idle_show_02", "idleshow_02"))
        if show2_id and show2_id != show1_id:
            states["hsr_show2"] = show2_id
        team_id = _pick_by_tails(rig_clips, vk, ("teamstandby",))
        if team_id and team_id != standby_id:
            states["hsr_team"] = team_id

        if len(states) >= 2:
            key = f"{rig}:{vk}" if rig else vk
            by_variant[key] = {"states": states, "transitions": {}}
            used_tabs.update(states.keys())

    if not by_variant:
        return None
    tab_defs = [
        ("hsr_standby", "待机"),
        ("hsr_show1", "展示 1"),
        ("hsr_show2", "展示 2"),
        ("hsr_team", "入队"),
    ]
    tabs = [{"id": tid, "label": lbl} for tid, lbl in tab_defs if tid in used_tabs]
    return {"tabs": tabs, "by_variant": by_variant}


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
    catalog_salt = "v3"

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

        # 汇总 3D 板块（角色 / NPC / 敌人）
        for sec_id in ("characters", "npcs", "enemies"):
            # 分组、动作和实体 ID 使用同一个大小写规则，保留主组的显示名。
            raw_groups = model_groups[sec_id]
            names = {}
            groups = {}
            sec_clips = {}
            for key in sorted(raw_groups, key=lambda k: (-len(raw_groups[k]), k)):
                code = names.setdefault(key.casefold(), key)
                groups.setdefault(code, []).extend(raw_groups[key])
            for key, clips in clip_groups[sec_id].items():
                code = names.get(key.casefold())
                if code is not None:
                    sec_clips.setdefault(code, []).extend(clips)

            for gkey, candidates in sorted(groups.items()):
                by_name: dict[str, tuple[int, str, str, dict]] = {}
                for prio, var, tag, ent in candidates:
                    nk = ent["name"].casefold()
                    prev = by_name.get(nk)
                    if prev is None or (prio, -int(ent.get("comps", 0))) < (prev[0], -int(prev[3].get("comps", 0))):
                        by_name[nk] = (prio, var, tag, ent)

                deduped = list(by_name.values())
                if sec_id == "characters":
                    # 同一外观已有完整预制体时，不再列出技能道具、镜像和特效节点。
                    roots: dict[str, set[str]] = {}
                    for _, var, tag, m in deduped:
                        if tag in ("main", "render"):
                            roots.setdefault(m.get("motion_base", ""), set()).add(var)
                    kept = []
                    for candidate in deduped:
                        _, var, tag, m = candidate
                        variants = roots.get(m.get("motion_base", ""), set())
                        if tag in ("alt", "bare") and var in variants:
                            continue
                        if tag == "bare" and variants and not (skin_name(gkey, var) or form_name(gkey, var)):
                            continue
                        kept.append(candidate)
                    deduped = kept
                elif any(p <= 1 for p, _, _, _ in deduped):
                    deduped = [x for x in deduped if x[0] < 3]

                deduped.sort(key=lambda x: (
                    x[3].get("motion_base") == "sam",
                    sec_id == "enemies" and _enemy_kind(x[3]["name"]) != "actor",
                    sec_id == "characters" and x[2] != "main",
                    x[1] != "00",
                    x[1],
                    x[0],
                    -int(x[3].get("comps", 0)),
                    x[3]["name"].casefold(),
                ))
                if not deduped:
                    continue

                raw_clips = sec_clips.get(gkey, [])
                clip_dedup: dict[str, tuple[str, dict]] = {}
                for c_var, c_ent in raw_clips:
                    clip_dedup.setdefault(c_ent["name"].casefold(), (c_var, c_ent))
                unique_clips = list(clip_dedup.values())

                fallback_body = role_body_type(gkey).casefold() if sec_id == "characters" else ""

                actions: dict[str, dict] = {}
                clip_list_for_idle: list[dict] = []
                for c_var, c_ent in sorted(unique_clips, key=lambda x: x[1]["name"].casefold()):
                    cname = c_ent["name"]
                    low_cn = cname.casefold()
                    rig = c_ent.get("motion_base", "")
                    base = None
                    if sec_id == "characters" and not c_ent.get("core_bones") and "_adv_ani_" in low_cn:
                        body_type = detected_body_type.get(
                            rig or gkey, fallback_body if not rig or rig == gkey.casefold() else "")
                        tail = low_cn.split("_adv_ani_", 1)[1]
                        base = _adv_base(c_ent, shared_adv_clips.get((body_type, tail), []))

                    if sec_id in ("characters", "npcs") and not c_ent.get("core_bones") and not base:
                        if c_ent.get("duration") is not None or "core_bones" in c_ent:
                            continue

                    act = {
                        **c_ent,
                        "label": action_label(cname),
                        "variant": "" if c_var in ("", "00") else c_var,
                        "variant_key": "" if c_var in ("", "00") else c_var.casefold(),
                        "motion_base": rig,
                        "group": action_category(cname),
                    }
                    if base:
                        act["base_clip"] = {
                            "source": base["source"], "cab": base.get("cab", ""),
                            "path_id": base["path_id"], "offset": int(base.get("offset", -1)),
                        }
                        act["requires_base_clip"] = True
                    actions[c_ent["id"]] = act
                    clip_list_for_idle.append(act)

                # 4.8 欢愉根预制体只有空的蒙皮指针。仅复用同性别真实基础网格，保留物理名称和定位。
                if gkey in ("PlayerBoy", "PlayerGirl") and sec_id == "characters" and not any(
                        v == "40" for _, v, _, _ in deduped) and any(a["variant"] == "40" for a in actions.values()):
                    source = next((m for _, v, tag, m in deduped if v == "00" and tag in ("bare", "main")), None)
                    if source:
                        shared = {**source, "id": stable_id((source["id"], "40")), "shared_model_id": source["id"]}
                        deduped.append((3, "40", "shared", shared))

                primary_ent = deduped[0][3]
                if sec_id == "characters":
                    short, en, full, localized = display_info(gkey)
                elif sec_id == "npcs":
                    short, en, localized = npc_info(gkey)
                    full = short
                elif sec_id == "enemies":
                    short, en, localized = enemy_info(gkey)
                    full = short
                else:
                    short = gkey or primary_ent["name"]
                    en, full, localized = "", short, False

                formatted_models: dict[str, dict] = {}
                for idx, (_, var, tag, ent) in enumerate(deduped):
                    rig = ent.get("motion_base", "")
                    variant = "" if var == "00" else var
                    skin = form = ""
                    kind = "actor"
                    if sec_id == "characters":
                        code = "Sam" if rig == "sam" else gkey
                        skin = skin_name(code, var)
                        form = form_name(code, var)
                        if tag == "shared":
                            form += "（共用基础模型）"
                        kind = "mech" if rig == "sam" else "form" if form else "actor"
                        v_label = form if tag == "shared" else variant_label(code, var, tag)
                    else:
                        if sec_id == "enemies":
                            kind = _enemy_kind(ent["name"])
                            if kind == "actor":
                                form = enemy_variant(gkey, var)
                        v_label = form or ("默认外观" if idx == 0 else var or ent["name"])
                        if kind != "actor":
                            v_label = ent["name"]
                    static = kind in ("weapon", "attachment") or tag == "full"
                    idle = "" if static else _pick_hsr_idle(
                        [a for a in clip_list_for_idle if a["motion_base"] == rig], variant)
                    formatted_models[ent["id"]] = {
                        **ent,
                        "variant": variant,
                        "variant_key": variant.casefold(),
                        "motion_base": rig,
                        "component_kind": kind,
                        "static_only": static,
                        # 静态 NPC 和部件不为读取 Shader 名加载整个共享程序包；仍解析材质和贴图。
                        "skip_external_shaders": static,
                        "core_body_paths": rules.CORE_BODY_PATHS if sec_id == "characters" else (),
                        "variant_label": v_label,
                        "skin_name": skin,
                        "form_name": form,
                        "scene_key": "render" if tag == "render" else "default",
                        "scene_label": "剧情渲染" if tag == "render" else "常规",
                        "is_weapon": kind == "weapon",
                        "label": ent["name"],
                        "idle_action_id": idle,
                    }

                showcase = _build_hsr_showcase(clip_list_for_idle, formatted_models) if sec_id == "characters" else None
                rid = f'{catalog["id"]}:hsr:{sec_id}:{safe_name(gkey).lower()}'
                entity = AssetEntity(
                    id=rid,
                    section=sec_id,
                    name=short,
                    english_name=en,
                    code=gkey,
                    full_name=full,
                    has_localized_name=localized,
                    version=version,
                    models=formatted_models,
                    actions=actions,
                    native=catalog,
                    thumb_key=f"hsr_{sec_id}_{safe_name(gkey).lower()}",
                    action_groups=self.action_groups(),
                    default_model_id=primary_ent["id"],
                    idle_action_id=formatted_models[primary_ent["id"]]["idle_action_id"],
                    search_aliases=("萨姆", "Sam") if sec_id == "characters" and gkey == "Firefly" else (),
                    showcase=showcase,
                )
                entities[rid] = entity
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
