"""《崩坏：星穹铁道》图鉴、其他资源及双轨动画适配。"""

from __future__ import annotations

import os
import re
import stat
from pathlib import Path

from core.bridge_client import is_reparse
from core.contracts import AssetEntity, GameDetectResult, LibrarySnapshot, SectionSpec, safe_name
from games.base import GameAdapter
from games.mapping_store import mapping_fingerprint
from games.media import index_images, keep_image, media_item
from . import catalog as rules
from .media import build_lightcones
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

# 特殊具名 NPC：NPC_Special_Pam_00_Render / NPC_Special_ClockBoy_00_Render / NPC_Special_Chimera_01_Render（完整单预制体带网格与动画）
# 注：NPC_Full_*_Render 属于运行时动态拼装空壳（无直接子网格），因此过滤不建空卡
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

IDLE_BAD_TAIL_RE = re.compile(
    r"(?:^|_)(?:facial|blink|weapon|camera|story|sit|sleep|stun|hit|die|dead|skill|attack|atk|"
    r"end|start|bs|as|stop|turn|break|alert|ready|fade)(?:$|_)|tostandby|loopto",
    re.I,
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


def _norm_adv_tail(tail: str) -> str:
    s = (tail or "").casefold()
    if s.startswith("common_"):
        s = s[7:]
    return s.replace("_", "")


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
    """
    自动挑选全骨骼默认站立待机：
    - 若 Adv_Ani_StandBy 已绑定共用体型主骨架 base_clip（双轨合并 282 轨全骨骼），优先选为大世界自然站姿；
    - 否则优先单文件自带全骨骼的 Ani_StandBy / Ani_TeamStandBy，绝不让未合并的物理装饰轨把角色卡在 A-Pose！
    """
    best_id = ""
    best_score = 999
    pref = (preferred_variant or "").strip()
    for item in clips:
        low = (item.get("name") or "").casefold()
        is_adv = "_adv_ani_" in low
        has_base = bool(item.get("base_clip"))
        tail = low.split("_ani_", 1)[-1] if "_ani_" in low else low
        if "standby" not in tail and "idle" not in tail:
            continue
        if IDLE_BAD_TAIL_RE.search(tail):
            continue
        var = (item.get("variant") or "").strip()
        if var and var != pref:
            continue
        var_pen = 0 if var == pref else 15
        # 未合并主骨架的纯装饰轨 Adv_Ani 给高惩罚，仅在全员无全骨骼待机时兜底
        adv_unmerged_pen = 30 if (is_adv and not has_base) else 0
        if tail == "standby" and is_adv and has_base:
            score = 1 + var_pen
        elif tail in ("standby", "standby_01", "idle", "idle_loop", "common_idle") and not is_adv:
            score = 2 + var_pen
        elif tail in ("teamstandby",) and not is_adv:
            score = 3 + var_pen
        elif tail in ("mazestandby", "maze_standby", "standby_loop"):
            score = 4 + var_pen + adv_unmerged_pen
        elif tail in ("common_idleshow", "idle_show_01", "idleshow"):
            score = 5 + var_pen + adv_unmerged_pen
        elif "standby" in tail:
            score = 6 + var_pen + adv_unmerged_pen
        else:
            score = 8 + var_pen + adv_unmerged_pen
        if score < best_score:
            best_score = score
            best_id = item["id"]
    return best_id


def _build_hsr_showcase(clips: list[dict], formatted_models: dict[str, dict]) -> dict | None:
    """组装星穹铁道角色官方展示动作集（待机 / 展示 1 / 展示 2 / 入队）。"""
    all_vks = {m.get("variant_key", "") for m in formatted_models.values()} or {""}
    by_variant: dict[str, dict] = {}
    used_tabs: set[str] = set()

    def _pick_by_tails(vk: str, exact_tails: tuple[str, ...]) -> str:
        cands = []
        for item in clips:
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

    for vk in sorted(all_vks):
        states: dict[str, str] = {}
        standby_id = _pick_by_tails(vk, ("standby", "standby_01", "idle", "idle_loop")) or _pick_hsr_idle(clips, vk)
        if standby_id:
            states["hsr_standby"] = standby_id
        show1_id = _pick_by_tails(vk, ("idle_show_01", "idleshow_01", "common_idleshow", "idleshow"))
        if show1_id and show1_id != standby_id:
            states["hsr_show1"] = show1_id
        show2_id = _pick_by_tails(vk, ("idle_show_02", "idleshow_02"))
        if show2_id and show2_id != show1_id:
            states["hsr_show2"] = show2_id
        team_id = _pick_by_tails(vk, ("teamstandby",))
        if team_id and team_id != standby_id:
            states["hsr_team"] = team_id

        if len(states) >= 2:
            by_variant[vk] = {"states": states, "transitions": {}}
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
    executable_names = ("StarRail.exe",)
    default_shader = "toon"
    catalog_salt = "v2"

    def effective_salt(self) -> str:
        return f"{self.catalog_salt}:{mapping_fingerprint(self.id)}"

    def sections(self) -> list[SectionSpec]:
        return rules.sections()

    def action_groups(self) -> tuple[str, ...]:
        return ACTION_GROUPS

    def classify_texture(self, name: str) -> str:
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

    def _walk_packages(self, base: Path, file_stats: dict | None) -> list[Path]:
        found: list[Path] = []
        if not base.is_dir() or is_reparse(base):
            return found
        for dirpath, dirnames, filenames in os.walk(base):
            cur = Path(dirpath)
            dirnames[:] = [d for d in dirnames if not is_reparse(cur / d)]
            for fname in filenames:
                if Path(fname).suffix.lower() not in HSR_BUNDLE_EXTS:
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
        data_dir = _hsr_data_dir(root)
        if data_dir is None:
            raise ValueError("未找到 StarRail_Data 目录，请选择《崩坏：星穹铁道》安装目录。")
        sources: list[Path] = []
        for sub in HSR_SUBDIRS:
            sources.extend(self._walk_packages(data_dir / sub, file_stats))
        if not sources:
            sources.extend(self._walk_packages(data_dir, file_stats))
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
        # 共用体型大世界主骨架动作：(body_type_lower, tail_lower) -> entry
        shared_adv_clips: dict[tuple[str, str], dict] = {}
        shared_adv_norm: dict[tuple[str, str], dict] = {}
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
                        shared_adv_clips.setdefault((bt, tail.casefold()), entry)
                        nk = _norm_adv_tail(tail)
                        shared_adv_norm.setdefault((bt, nk), entry)
                        nk_no_num = re.sub(r"\d{2}$", "", nk)
                        if nk_no_num and nk_no_num != nk:
                            shared_adv_norm.setdefault((bt, nk_no_num), entry)
                    continue

                m_ac = AVATAR_CLIP_RE.match(name)
                if m_ac:
                    raw_code, c_var, _, c_tail = m_ac.group(1), m_ac.group(2), m_ac.group(3), m_ac.group(4)
                    if not _is_bad_hsr_clip(name, c_tail):
                        if AVATAR_MONSTER_PREFIX_RE.match(raw_code):
                            clip_groups["enemies"].setdefault(raw_code, []).append((c_var, entry))
                        elif not AVATAR_NON_CHAR_RE.search(raw_code):
                            code = canonical_code(raw_code)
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
                code = canonical_code(m_ren.group(2))
                var = m_ren.group(3)
                if not is_noise_code(code):
                    detected_body_type.setdefault(code, bt.casefold())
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
                code = canonical_code(raw_code)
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
                    roots = {var for _, var, tag, _ in deduped if tag in ("main", "render")}
                    deduped = [m for m in deduped if m[2] != "alt" or m[1] not in roots]
                    # 有些时装仅有 _Model_Chara，不能因默认外观有完整预制体就丢弃该时装。
                    deduped = [m for m in deduped if m[2] != "bare" or not roots
                               or (m[1] not in roots and skin_name(gkey, m[1]))]
                elif any(p <= 1 for p, _, _, _ in deduped):
                    deduped = [x for x in deduped if x[0] < 3]

                deduped.sort(key=lambda x: (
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

                # 角色体型（用于给 _Adv_Ani_ 动作自动挂载 54 轨共用体型主骨架 base_clip）
                body_type = (detected_body_type.get(gkey) or role_body_type(gkey)).casefold() if sec_id == "characters" else ""

                actions: dict[str, dict] = {}
                clip_list_for_idle: list[dict] = []
                for c_var, c_ent in sorted(unique_clips, key=lambda x: x[1]["name"].casefold()):
                    cname = c_ent["name"]
                    low_cn = cname.casefold()
                    base_clip_ref = None
                    if body_type and "_adv_ani_" in low_cn:
                        adv_tail = low_cn.split("_adv_ani_", 1)[1]
                        nk = _norm_adv_tail(adv_tail)
                        base_ent = (
                            shared_adv_clips.get((body_type, adv_tail))
                            or shared_adv_norm.get((body_type, nk))
                            or shared_adv_norm.get((body_type, re.sub(r"\d{2}$", "", nk)))
                        )
                        if base_ent:
                            base_clip_ref = {
                                "source": base_ent["source"],
                                "path_id": base_ent["path_id"],
                                "offset": int(base_ent.get("offset", -1)),
                            }

                    # 若带有客观签名且既无角色自身主骨骼、又未配对到共用主骨架，则剔除无动画装饰残片
                    if sec_id in ("characters", "npcs") and c_ent.get("duration") is not None:
                        if int(c_ent.get("core_bones", 0)) == 0 and base_clip_ref is None:
                            continue

                    act = {
                        **c_ent,
                        "label": action_label(cname),
                        "variant": "" if c_var in ("", "00") else c_var,
                        "variant_key": "" if c_var in ("", "00") else c_var.casefold(),
                        "group": action_category(cname),
                    }
                    if base_clip_ref:
                        act["base_clip"] = base_clip_ref
                    actions[c_ent["id"]] = act
                    clip_list_for_idle.append(act)

                primary_prio, primary_var, _, primary_ent = deduped[0]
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
                for idx, (prio, var, tag, ent) in enumerate(deduped[:16]):
                    skin = ""
                    form = ""
                    if sec_id == "characters":
                        skin = skin_name(gkey, var)
                        form = form_name(gkey, var)
                        has_main = any(p == 0 and v == var for p, v, _, _ in deduped)
                        v_label = variant_label(gkey, var, tag if tag == "bare" or has_main else "")
                    else:
                        if sec_id == "enemies":
                            form = enemy_variant(gkey, var)
                        v_label = form or ("默认外观" if idx == 0 else var or ent["name"])
                    formatted_models[ent["id"]] = {
                        **ent,
                        "variant": "" if var in ("", "00") else var,
                        "variant_key": "" if var in ("", "00") else var.casefold(),
                        "variant_label": v_label,
                        "skin_name": skin,
                        "form_name": form,
                        "scene_key": "render" if tag == "render" else "default",
                        "scene_label": "剧情渲染" if tag == "render" else "常规",
                        "is_weapon": False,
                        "label": ent["name"],
                        "idle_action_id": _pick_hsr_idle(clip_list_for_idle, "" if var in ("", "00") else var),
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
                    idle_action_id=_pick_hsr_idle(clip_list_for_idle, "" if primary_var in ("", "00") else primary_var),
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
        return LibrarySnapshot(entities=entities, sections=sections)
