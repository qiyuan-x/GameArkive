"""《绝区零》图鉴、其他资源及模型分组适配。"""

from __future__ import annotations

import re
from pathlib import Path

from core.fs_utils import is_reparse, walk_package_files
from core.contracts import AssetEntity, GameDetectResult, LibrarySnapshot, SectionSpec, safe_name
from games.base import GameAdapter, describe_actions, source_order
from games.mapping_store import load_mapping, mapping_fingerprint
from games.media import index_images, keep_image, media_item
from . import catalog as rules
from .materials import DIFFUSE_SLOTS, NON_DIFFUSE_PATTERNS, MATERIAL_PROPERTIES, MATERIAL_VERSION, TEXTURE_SLOTS
from .motions import attach_default_tracks, companion_action
from .metadata import (
    ACTION_GROUPS,
    action_category,
    action_label,
    aux_aliases_for,
    bangboo_info,
    canonical_code,
    default_idle_override,
    display_info,
    drive_info,
    enemy_info,
    idle_base_tail,
    image_info,
    is_noise_role,
    is_protagonist,
    is_scene_prop,
    is_skin_token,
    layer_names,
    model_scene_info,
    motion_base,
    npc_info,
    prop_info,
    skin_name,
    split_role_and_skin,
    variant_label,
    wengine_info,
)


ZZZ_DATA = "ZenlessZoneZero_Data"
ACTOR_RE = re.compile(
    r"^(Avatar|NPC)_(?:Female|Male|Monster|Other)_(?:Size\d+_)?([A-Za-z][A-Za-z0-9]*)(.*)$",
    re.I,
)

# 具名 NPC：NPC_Asha_InStore / NPC_Coco / NPC_BigDaddy_UI / NPC_Bringer_UI（排除纯数字路人、广告牌、活动板与邦布）
NAMED_NPC_RE = re.compile(
    r"^NPC_(?!Bangboo(?:_|$)|Female_|Male_|Other_|Monster_|Child_Size)"
    r"(?:Special_)?([A-Za-z][A-Za-z0-9]*)(?:_(.*))?$", re.I,
)
NPC_NOISE_CODE_RE = re.compile(
    r"^(?:Banner|ArcadeBoard|Activity|Domain|Cashier|Board|Sign|Trigger|Volume|Point|Camera|Light|FX|Eff|Prop|Dummy|Test|Temp|Data)",
    re.I,
)
NPC_TAIL_NOISE_RE = re.compile(
    r"(?:^|_)(?:ani|cam|camera|lod[1-9]|effect|fx|vfx|collider|hitbox|shadow|mask|outline|root|bone|bip\d+|dummy|temp)(?:_|$)|\s*\(\d+\)$|\s+variant$",
    re.I,
)

# 邦布：Bangboo_Amillion001 / NPC_Bangboo_Amillion / Bangboo_AgentGulliver_UI
BANGBOO_RE = re.compile(r"^(?:NPC_)?Bangboo_([A-Za-z][A-Za-z0-9]*)(?:_(.*))?$", re.I)
NPC_BANGBOO_CODES = ("miyaboo", "soukaboo", "asaboo")
# 老索引没有识别这些骨架。仅放行已验证的本体命名，不放行 Funnel、Trap、Horse 等独立副轨。
LEGACY_BODY_CLIP_RE = re.compile(
    r"^(?:(?:NPC_)?Bangboo_(?:[A-Za-z0-9]+|RedMoccus_Summon)|NPC_Special_(?:Woof|Hello(?:_NPC)?))_Ani_",
    re.I,
)
BANGBOO_NOISE_TAIL_RE = re.compile(
    r"(?:^|_)(?:ani|cam|camera|lod[1-9]|effect|fx|vfx|collider|hitbox|shadow|mask|outline|root|bone|bip\d+|dummy|temp|pinball|bookemon|rab)(?:_|$)|\s*\(\d+\)$|\s+variant$",
    re.I,
)


def _normalize_variant(variant: str) -> str:
    if not variant or variant.casefold() in ("origin", "default", "original", "000"):
        return ""
    return variant


ATTACHMENT_TAIL_RE = re.compile(r"^(?:weapon|cockpit|floater)\d*$", re.I)


def _is_attachment_node(name: str, raw_code: str = "", variant: str = "", suffix: str = "") -> bool:
    if ATTACHMENT_TAIL_RE.match(variant or ""):
        return True
    low_code = (raw_code or "").casefold()
    if any(low_code.endswith(tok) and len(low_code) > len(tok) for tok in ("weapon", "cockpit", "floater")):
        return True
    tail = (suffix or "").strip("_").split("_", 1)[0]
    if ATTACHMENT_TAIL_RE.match(tail):
        return True
    return bool(re.search(r"(?:^|_)(?:weapon|cockpit|floater)\d*(?:_|$)", name or "", re.I))


IDLE_STRICT_BAD_RE = re.compile(
    r"(?:^|_)(?:floater|ac|facial|blink|weapon|drone|camera|cam|story|afk|ventcrawl|crawl|"
    r"headwind|comfort|sit|sleep|galgame|gal|beach|fishing|surfing|airstate|born|teleport|"
    r"range|shoot|special|speciai|photo|weak|end|start|bs|as|stop|attack|atk|hit|dead|death|"
    r"stun|release|overdrive|charge|debuff)(?:$|_)",
    re.I,
)

IDLE_RELAXED_BAD_RE = re.compile(
    r"(?:^|_)(?:floater|ac|facial|blink|weapon|drone|camera|cam|story|afk|sit|sleep|"
    r"galgame|gal|end|start|bs|as|stop|attack|atk|hit|dead|death|stun|release|overdrive|"
    r"charge|debuff|born|teleport)(?:$|_)",
    re.I,
)

BAD_CLIP_TAIL_RE = re.compile(
    r"(?:^|_)(?:camera|cam|fx|eff|vfx|light|floater|drone|ac|facial|blink|lip|"
    r"shader|mat|timeline|prop|weapon|temp|empty|zero|tpose|apose|bindpose|additive|"
    r"weapontransform|switchweapon)(?:$|_)|(?:looking|standing|touching)pose$",
    re.I,
)
_NON_ASCII_RE = re.compile(r"[^\x00-\x7f]")
_UI_SHOWCASE_TRANS_RE = re.compile(r"^ui_([de]|s0?[12]?)to([de]|s0?[12]?)(?:_|$)", re.I)


def _clip_tail(name: str) -> str:
    parts = re.split(r"_ani_", name or "", maxsplit=1, flags=re.I)
    return parts[1] if len(parts) == 2 else (name or "")


def _is_bad_clip(name: str) -> bool:
    if not name or _NON_ASCII_RE.search(name):
        return True
    return bool(BAD_CLIP_TAIL_RE.search(_clip_tail(name)))


def _clip_has_valid_motion(entry: dict) -> bool:
    """利用底层提取的客观动作签名剔除静态参考 Pose（dur<=0.05s / frames<=3）与空动作。"""
    dur = entry.get("duration")
    if dur is None:
        return True
    if float(dur) <= 0.05:
        return False
    if int(entry.get("frames", 0)) <= 3 or int(entry.get("tracks", 0)) <= 0:
        return False
    return True


def _component_kind(name: str) -> str:
    if re.search(r"_weapon\d*(?:_|$)", name, re.I):
        return "weapon"
    if (name.casefold().startswith("bangboo_eousskin_")
            or re.search(r"_(?:floater\d*|head|funnel|trap|horse|motorcycles)(?:_|$)", name, re.I)):
        return "attachment"
    return "actor"


def _has_body_motion(clip: dict) -> bool:
    prefix, marker, _ = clip["name"].casefold().partition("_ani_")
    if _component_kind(prefix) != "actor":
        return False
    if clip.get("duration") is None:
        return clip.get("core_bones") != 0
    if int(clip.get("core_bones") or 0) > 0:
        return True
    # 已通过时长、帧数和轨道数校验。老索引按本体命名兜底，不伪造 core_bones。
    return bool(LEGACY_BODY_CLIP_RE.match(clip["name"]) or
                (marker and prefix.removeprefix("npc_") in NPC_BANGBOO_CODES))


def _map_ui_tab_token(tok: str) -> str | None:
    t = tok.lower()
    if t == "d":
        return "detail"
    if t == "e":
        return "equip"
    if t in ("s", "s1", "s01"):
        return "skill1"
    if t in ("s2", "s02"):
        return "skill2"
    return None


def _camera_profile(role: dict, variant: dict, poses: dict) -> dict:
    profile = {"model": variant.get("model", role.get("model", "ui"))}
    for shot, pose in poses.items():
        # 共用循环时镜头 4 继承镜头 2，仍可单独覆盖；独立循环不借用机位。
        params = {}
        for source in (role, variant):
            for name in dict.fromkeys((pose, shot)):
                if isinstance(source.get(name), dict):
                    params.update(source[name])
        profile[shot] = params
    return profile


def _build_zzz_showcase(clip_list: list[dict], formatted_models: dict[str, dict], code: str) -> dict | None:
    by_var_raw: dict[str, dict] = {}
    all_keys = {m.get("variant_key", "") for m in formatted_models.values() if not m.get("static_only")}
    if not all_keys:
        all_keys = {""}

    for clip in clip_list:
        tail = _clip_tail(clip.get("name", "")).lower()
        # 第一形态的 UI 轨带 P1_ 前缀，不借用其他形态的动作。
        tail = tail.removeprefix("p1_")
        if not tail.startswith("ui_"):
            continue
        vk = clip.get("variant_key", "")
        slot = by_var_raw.setdefault(vk, {"states": {}, "transitions": {}})
        m_trans = _UI_SHOWCASE_TRANS_RE.match(tail)
        if m_trans:
            f_tab = _map_ui_tab_token(m_trans.group(1))
            t_tab = _map_ui_tab_token(m_trans.group(2))
            if f_tab and t_tab:
                clip["is_showcase"] = True
                slot["transitions"].setdefault(f"{f_tab}->{t_tab}", clip["id"])
            continue
        select = re.match(r"^ui_(?:characterselect|charsel)(?:_(.*))?$", tail)
        if select:
            # 旧版 01 是进场，02 才是循环；Loop_02/03 也可能是单人补充片段。
            suffix = select.group(1) or ""
            if suffix in ("01", "1") or suffix.startswith("start"):
                clip["is_showcase"] = True
                if suffix == "start" or "entry" not in slot["states"]:
                    slot["states"]["entry"] = clip["id"]
            else:
                rank = 0 if suffix == "loop" else 1 if suffix in ("02", "2") else 2
                if rank < slot.get("select_rank", 3):
                    slot["states"]["select"] = clip["id"]
                    slot["select_rank"] = rank
        elif re.match(r"^ui_detail(?:_|$)", tail):
            slot["states"].setdefault("detail", clip["id"])
        elif re.match(r"^ui_skill_?0*2(?:_|$)", tail):
            slot["states"].setdefault("skill2", clip["id"])
        elif re.match(r"^ui_skilll?(?:_?0*1)?(?:_|$)", tail):
            slot["states"].setdefault("skill1", clip["id"])
        elif re.match(r"^ui_equipmentl?(?:_|$)", tail):
            slot["states"].setdefault("equip", clip["id"])

    if not by_var_raw:
        return None

    by_variant: dict[str, dict] = {}
    used_tabs: set[str] = set()
    for vk in sorted(all_keys | set(by_var_raw)):
        base_vk = motion_base(code, vk)
        merged_states: dict[str, str] = {}
        merged_trans: dict[str, str] = {}
        for cand_vk in (base_vk, vk):
            src = by_var_raw.get(cand_vk)
            if src:
                merged_states.update(src["states"])
                merged_trans.update(src["transitions"])
        # 镜头编号与动作名分离。两条进技能的路线可以使用同一循环，但不能共用转场。
        poses = {key: key for key in merged_states if key != "entry"}
        if "skill1" in poses and "equip->skill1" in merged_trans:
            poses.setdefault("skill2", "skill1")
        if len(poses) >= 2:
            by_variant[vk] = {"states": merged_states, "transitions": merged_trans, "poses": poses}
            used_tabs.update(poses)

    if not by_variant:
        return None

    tab_defs = [("select", "出战"), ("detail", "镜头1"), ("skill1", "镜头2"),
                ("equip", "镜头3"), ("skill2", "镜头4")]
    tabs = [{"id": key, "label": label} for key, label in tab_defs if key in used_tabs]
    return {"tabs": tabs, "by_variant": by_variant}




def _wengine_rank(item: dict) -> tuple:
    # 完整预制体优先。只有两个组件的同名节点通常是蒙皮子节点，其骨架在 _Model。
    components = int(item.get("comps", 0))
    model = item["name"].lower().endswith("_model")
    return (0 if not model and components >= 3 else 1 if model else 2,
            -components, source_order(item))


MONSTER_MODEL_NOISE_RE = re.compile(
    r"(?:_(?:ani|cam|camera|lod[1-9]|body_\d+|scrap|break\d*|frag|parts|part\d*|spotlight|funnel\d*|"
    r"weapon\d*|transform|structure|ui|model|effect|fx|vfx|collider|hitbox|shadow|mask|outline|"
    r"skill|prop|root|bone|bip\d+|dummy|temp)(?:_|$)|\s*\(\d+\)$|\s+variant$)",
    re.I,
)

IMAGE_NOISE_RE = re.compile(
    r"^(?:Gacha|Mindscape_Bg|MindscapeEntrance|IconRoleSkill|IconRoleTalent|IconRoleSPPoint|"
    r"IconRole[AB](?:Big|Small)|RoleIconBG|IconRole$|IconRoleGeneral$|RoleIcon$)"
    r"|_(?:[MNAT]|Mask|Normal|LightMap|Blur)(?:_\d+)?$",
    re.I,
)


def _pick_idle_action_id(clips: list[dict], preferred_variant: str = "", explicit_idle: str = "", base_key: str = "") -> str:
    pref_key = _normalize_variant(preferred_variant).casefold()

    def variant(item: dict) -> str:
        return _normalize_variant(item.get("variant", "")).casefold()

    # 只允许当前外观和同骨架的基础动作，不能回退到另一个形态。
    clips = [c for c in clips if variant(c) in (pref_key, base_key)]
    if explicit_idle:
        want = explicit_idle.strip().casefold().replace(" ", "_")
        for item in sorted(clips, key=lambda c: variant(c) != pref_key):
            raw = item["name"].casefold()
            if raw == want or _clip_tail(raw).replace(" ", "_") == want:
                return item["id"]

    def _var_penalty(item: dict) -> int:
        return 0 if variant(item) == pref_key else 1

    best_id = ""
    best_score, best_penalty = 999, 999
    for item in clips:
        tail = _clip_tail(item.get("name") or "").casefold().replace(" ", "_")
        if "idle" not in tail and not re.match(r"^(?:p1_)?stand\d*(?:_loop)?$", tail):
            continue
        if IDLE_STRICT_BAD_RE.search(tail):
            continue
        var_pen = _var_penalty(item)
        if tail == "idle_loop":
            score = 1 + var_pen
        elif tail == "idle":
            score = 2 + var_pen
        elif tail in (
            "base_idle", "normal_idle", "p1_idle_loop", "p1_idle",
            "idle_01", "idle01", "idle_01_loop", "idle01_loop",
            "mc_idle_loop", "maincity_idle_loop", "maincity_idle",
            "mc_stand_idle01_loop", "maincity_stand_idle", "maincity_stand_idle01", "maincity_idle01",
        ):
            score = 3 + var_pen
        elif tail.startswith("idle_loop") or tail.endswith("_idle_loop") or re.match(r"^idle_.*_loop$", tail):
            score = 4 + var_pen
        elif tail.startswith(("mc_stand_idle", "maincity_stand_idle")) or re.match(r"^(?:p1_)?stand0*(?:_loop)?$", tail):
            score = 5 + var_pen
        elif tail.endswith("_idle"):
            score = 6 + var_pen
        else:
            score = 8 + var_pen
        if (score, var_pen) < (best_score, best_penalty):
            best_score, best_penalty = score, var_pen
            best_id = item["id"]

    if best_id:
        return best_id

    for item in clips:
        tail = _clip_tail(item.get("name") or "").casefold().replace(" ", "_")
        if IDLE_RELAXED_BAD_RE.search(tail):
            continue
        var_pen = _var_penalty(item)
        if "idle" in tail and "loop" in tail:
            score = 10 + var_pen
        elif "idle" in tail:
            score = 12 + var_pen
        elif re.match(r"^(?:alert|stand|wait|patrol).*_loop$", tail):
            score = 14 + var_pen
        else:
            continue
        if (score, var_pen) < (best_score, best_penalty):
            best_score, best_penalty = score, var_pen
            best_id = item["id"]

    return best_id


def parse_actor_entry(name: str):
    """提取 ZZZ 代理人/主角资产的 (前缀类型, 角色代号, 外观变体, 尾段, 是否附属部件, 是否为精确模型根节点)。"""
    match = ACTOR_RE.match(name or "")
    if not match:
        return None
    prefix, raw_role, suffix = match.groups()
    role, variant = split_role_and_skin(raw_role)
    token = suffix.strip("_").split("_", 1)[0]
    if token and is_skin_token(variant + token):
        variant += token
        suffix = suffix[len(token) + 1:]
    is_attachment = _is_attachment_node(name, raw_role, variant, suffix)
    is_exact_model = (not is_attachment) and (suffix.lower() in ("", "_maincity", "_ui", "_root", "_battle"))
    return prefix.upper(), role, variant, suffix, is_attachment, is_exact_model


def actor_info(name: str):
    """提取 ZZZ 代理人/主角资产的 (前缀类型, 角色代号, 外观变体, 是否为精确模型根节点)。"""
    parsed = parse_actor_entry(name)
    if not parsed:
        return None
    prefix, role, variant, _suffix, _attach, is_exact_model = parsed
    return prefix, role, variant, is_exact_model


def _zzz_data_dir(game: Path) -> Path | None:
    if game.name.lower() == ZZZ_DATA.lower():
        return game
    child = game / ZZZ_DATA
    return child if child.is_dir() and not is_reparse(child) else None


def _game_version(game: Path) -> str:
    root = game.parent if game.name.lower() == ZZZ_DATA.lower() else game
    try:
        with (root / "config.ini").open(encoding="utf-8-sig", errors="replace") as config:
            for line in config:
                key, _, value = line.strip().partition("=")
                if key.lower() == "game_version":
                    return value.strip()
    except OSError:
        pass
    return ""


class ZzzAdapter(GameAdapter):
    id = "zzz"
    name = "绝区零"
    bridge_game_type = "ZZZ"
    executable_names = ("ZenlessZoneZero.exe",)
    scan_scope_deps = {"npcs": ("agents",), "bangboos": ("npcs",), "props": ("npcs", "bangboos", "enemies")}
    preview_diffuse_slots = DIFFUSE_SLOTS
    preview_non_diffuse_patterns = NON_DIFFUSE_PATTERNS
    preview_texture_slots = TEXTURE_SLOTS
    preview_material_properties = MATERIAL_PROPERTIES
    default_shader = "toon"
    catalog_salt = "v3"

    def companion_action(self, entity: AssetEntity, model: dict, entities: dict[str, AssetEntity],
                         code: str, action_name: str) -> tuple[dict, bool] | None:
        return companion_action(entity, model, entities, code, action_name)

    def preview_material_version(self, model: dict) -> int:
        # NPC、邦布等也可能使用相同材质槽。旧清单在打开对应模型时才更新。
        return MATERIAL_VERSION

    def effective_salt(self) -> str:
        fingerprint = mapping_fingerprint(self.id, exclude=("agent_cameras",))
        return f"{self.catalog_salt}:shots-v2:layers-v1:{fingerprint}"

    def entity_detail(self, entity: AssetEntity) -> dict:
        detail = entity.detail()
        if entity.section != "agents" or not entity.showcase:
            return detail

        # 只在打开角色时读取机位，不写入资源索引。用户仅需覆盖有差异的字段。
        _, cameras = load_mapping(self.id, "agent_cameras", force_stat=True)
        role = cameras.get(entity.code)
        if not isinstance(role, dict):
            return detail
        variants = role.get("variants")
        entries = {}
        for key, entry in entity.showcase["by_variant"].items():
            variant = variants.get(key) if isinstance(variants, dict) else None
            profile = _camera_profile(role, variant if isinstance(variant, dict) else {}, entry["poses"])
            entries[key] = {**entry, "camera": profile}
        detail["showcase"] = {**entity.showcase, "by_variant": entries}
        return detail

    def sections(self) -> list[SectionSpec]:
        return rules.sections()

    def action_groups(self) -> tuple[str, ...]:
        return ACTION_GROUPS

    def classify_texture(self, name: str) -> str:
        if name == "eye_e.png":
            return "effect"
        if name.endswith("_n.png"):
            return "normal_light"
        return super().classify_texture(name)

    def classify_action(self, raw_name: str) -> str:
        return action_category(raw_name)

    def rebase_bone_for_clip(self, clip_name: str) -> str | None:
        if "_Ani_UI_MainPage_" in (clip_name or ""):
            return "Bip001"
        return None

    def detect(self, root: Path) -> GameDetectResult | None:
        data_dir = _zzz_data_dir(root)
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
        data_dir = _zzz_data_dir(root)
        if data_dir is None:
            raise ValueError("未找到 ZenlessZoneZero_Data 目录，请选择《绝区零》安装目录。")

        sources: list[Path] = []
        for sub in ("StreamingAssets/Blocks", "Persistent/Blocks"):
            block_dir = data_dir / sub
            if block_dir.parent.is_dir() and not is_reparse(block_dir.parent):
                sources.extend(walk_package_files(block_dir, {".blk"}, 0, file_stats, recursive=False))

        sources.sort()
        return sources

    def build_scan_spec(self, scopes: list[str], game_type: str | None = None) -> dict:
        return rules.build_scan_spec(set(self.normalize_scopes(scopes)), game_type or self.bridge_game_type)

    def accept_scanned_entry(self, name: str, kind: str, scope: str) -> bool:
        if kind == "GameObject" and scope == "wengines":
            return rules.WENGINE_RE.fullmatch(name) is not None
        if kind == "GameObject" and scope == "agents":
            info = actor_info(name)
            return bool(info and info[3])
        if kind == "GameObject" and scope == "npcs":
            if NPC_TAIL_NOISE_RE.search(name):
                return False
            if ACTOR_RE.match(name):
                info = actor_info(name)
                return bool(info and info[3])
            m = NAMED_NPC_RE.match(name)
            return bool(m and not NPC_NOISE_CODE_RE.match(m.group(1)))
        if kind == "GameObject" and scope == "bangboos":
            return bool(BANGBOO_RE.match(name) and not BANGBOO_NOISE_TAIL_RE.search(name))
        return True

    def expand_aux_keys(self, raw_key: str) -> set[str]:
        keys = set()
        if raw_key:
            keys.add(raw_key.lower())
            base_role, _ = split_role_and_skin(raw_key)
            if base_role:
                keys.add(base_role.lower())
        return keys.difference(rules.AUX_IGNORED_KEYS)

    def _collect_aux_cabs(self, catalog: dict, keys) -> tuple:
        aux_map = catalog.get("aux_cabs") or {}
        if not aux_map:
            return ()
        result = []
        seen = set()
        for key in sorted(keys):
            k_low = (key or "").lower()
            if not k_low or k_low in rules.AUX_IGNORED_KEYS:
                continue
            for item in aux_map.get(k_low, ()):
                pair = (item["source"], int(item["offset"]))
                if pair not in seen:
                    seen.add(pair)
                    result.append(item)
        result.sort(key=lambda c: (int(c.get("rank", 1)), source_order(c)))
        return tuple(result)

    def _simple_models(self, catalog: dict, candidates: list[dict], code: str, prefix: str,
                       aux_keys: set[str], idle_id: str, is_prop: bool) -> dict[str, dict]:
        """先区分本体与独立部件，再按名称择优；不按数量丢弃外观。"""
        stem = re.compile(prefix + re.escape(code) + r"_?", re.I)

        def rank(item: dict) -> tuple:
            name = item["name"].casefold()
            tail = stem.sub("", name)
            return (
                item["static_only"], name.endswith(("_ld", "_lod")),
                tail not in ("", "001"), name.startswith("npc_bangboo_"),
                tail not in ("avatar", "npc"), name.endswith("_ui"),
                -int(item.get("comps", 0)), "Persistent/" not in item["source"], len(name), name,
            )

        classified = []
        for item in candidates:
            kind = _component_kind(item["name"])
            if is_prop and kind == "actor":
                kind = "prop"
            classified.append({**item, "component_kind": kind, "is_weapon": kind == "weapon",
                               "static_only": kind != "actor"})

        models = {}
        seen = set()
        for item in sorted(classified, key=rank):
            name = item["name"]
            if name.casefold() in seen:
                continue
            seen.add(name.casefold())
            tail = stem.sub("", name).strip("_")
            scene_key, scene_label = model_scene_info(name)
            models[item["id"]] = {
                **item,
                "variant": item.get("variant", ""),
                "variant_key": tail.casefold(),
                "variant_label": tail or ("默认外观" if not models else name),
                "scene_key": scene_key,
                "scene_label": scene_label,
                "idle_action_id": "" if item["static_only"] else idle_id,
                "aux_cabs": self._collect_aux_cabs(catalog, aux_keys.union(item.get("mesh_keys", ()))),
                "label": name,
            }
        return models

    def build_library(self, catalog: dict) -> LibrarySnapshot:
        entities: dict[str, AssetEntity] = {}
        sections: dict[str, list] = {s.id: [] for s in self.sections()}
        version = f'v{catalog["version"]}' if catalog.get("version") else "ZZZ"

        raw_actors: dict[str, dict] = {}
        npc_groups: dict[str, dict] = {}
        bangboo_groups: dict[str, dict] = {}
        wengine_entries = []
        enemy_groups: dict[str, dict] = {}
        image_seen: dict[str, dict] = {}
        drives_seen: dict[str, dict] = {}

        # 分离网格可能与模型不同名。先核实依赖，再做去重和外观选择。
        # 只有骨架（rank 1）或低模（rank 2）不能补全空引用；跨包直连或未知布局不走此筛选。
        mesh_keys = {k for k, refs in catalog.get("aux_cabs", {}).items()
                     if k not in rules.AUX_IGNORED_KEYS and any(ref.get("rank") == 0 for ref in refs)}
        for entry in self.ordered_entries(catalog):
            if entry.get("needs_mesh") and mesh_keys.isdisjoint(entry.get("mesh_keys", ())):
                continue
            scope = entry.get("scope", "agents")
            kind = entry["kind"]
            name = entry["name"]

            if kind in ("Texture2D", "Sprite"):
                if scope == "drives" and drive_info(name):
                    keep_image(drives_seen, entry)
                elif scope == "images" and not IMAGE_NOISE_RE.search(name):
                    keep_image(image_seen, entry)
                continue

            if scope == "wengines" and kind == "GameObject":
                wengine_entries.append(entry)
                continue

            if scope == "enemies":
                m_match = re.match(r"^(?:Avatar_)?Monster_([A-Za-z0-9]+)", name, re.I)
                if not m_match:
                    continue
                m_code = m_match.group(1)
                if m_code.isdigit():
                    continue
                m_key = m_code.casefold()
                grp = enemy_groups.setdefault(m_key, {"code": m_code, "models": [], "fallback_models": [], "clips": []})
                if kind == "GameObject":
                    if not MONSTER_MODEL_NOISE_RE.search(name):
                        grp["models"].append(entry)
                    elif int(entry.get("comps", 0)) >= 4 and "_ani_" not in name.casefold() and "_cam_" not in name.casefold():
                        grp["fallback_models"].append(entry)
                elif kind == "AnimationClip":
                    if not _is_bad_clip(name) and _clip_has_valid_motion(entry):
                        grp["clips"].append({**entry, "variant": "", "group": action_category(name)})
                continue

            if scope == "bangboos":
                m_bb = BANGBOO_RE.match(name)
                if not m_bb:
                    continue
                raw_bb = m_bb.group(1)
                bb_code = re.sub(r"001$", "", raw_bb) or raw_bb
                # 三个编号是同一士兵的动作组（均匹配 42 条骨轨），不能通用地剥掉数字。
                if kind == "AnimationClip" and re.fullmatch(r"CharleySolider[123]", raw_bb, re.I):
                    bb_code = raw_bb[:-1]
                bb_key = bb_code.casefold()
                grp = bangboo_groups.setdefault(bb_key, {"code": bb_code, "models": [], "clips": [], "aux_keys": {bb_key, raw_bb.lower(), f"bangboo_{bb_key}"}})
                if kind == "GameObject":
                    if int(entry.get("comps", 0)) >= 4 and not BANGBOO_NOISE_TAIL_RE.search(name):
                        grp["models"].append(entry)
                elif kind == "AnimationClip":
                    if not _is_bad_clip(name) and _clip_has_valid_motion(entry):
                        grp["clips"].append({**entry, "variant": "", "group": action_category(name)})
                continue

            if scope == "npcs":
                # 1) 具名 NPC（如 NPC_Asha_InStore / NPC_Coco / NPC_BigDaddy）
                m_npc = NAMED_NPC_RE.match(name)
                if m_npc:
                    n_code = m_npc.group(1)
                    # Cat 至 Cat06 共用 NPC_Cat_Type01 骨架，Size01/02 仅能匹配 Root。
                    if re.fullmatch(r"NPC_Special_Cat\d*(?:_.*)?", name, re.I):
                        n_code = "Cat"
                    elif n_code.casefold() == "cat" and (m_npc.group(2) or "").lower().startswith("size"):
                        continue
                    if NPC_NOISE_CODE_RE.match(n_code) or is_noise_role(n_code):
                        continue
                    n_key = n_code.casefold()
                    grp = npc_groups.setdefault(n_key, {"code": n_code, "models": [], "clips": [], "aux_keys": {n_key, f"npc_{n_key}"}})
                    if kind == "GameObject":
                        if int(entry.get("comps", 0)) >= 5 and not NPC_TAIL_NOISE_RE.search(name):
                            grp["models"].append(entry)
                    elif kind == "AnimationClip":
                        if not _is_bad_clip(name) and _clip_has_valid_motion(entry):
                            grp["clips"].append({**entry, "variant": "", "group": action_category(name)})
                    continue

                # 2) NPC_Female/Male_SizeXX_<Name>
                found_npc = parse_actor_entry(name)
                if found_npc:
                    _, n_code, n_var, _suf, is_attach, exact_model = found_npc
                    if is_noise_role(n_code):
                        continue
                    n_key = n_code.casefold()
                    grp = npc_groups.setdefault(n_key, {"code": n_code, "models": [], "clips": [], "aux_keys": {n_key}})
                    if kind == "GameObject" and exact_model and int(entry.get("comps", 0)) >= 5:
                        grp["models"].append({**entry, "variant": n_var})
                    elif kind == "AnimationClip" and not is_attach and not _is_bad_clip(name) and _clip_has_valid_motion(entry):
                        grp["clips"].append({**entry, "variant": n_var, "group": action_category(name)})
                continue

            # 代理人与主角（Avatar_Female/Male/Other_*）
            found = parse_actor_entry(name)
            if not found:
                continue
            _, role_code, variant, _suf, is_attach, exact_model = found
            role_code = canonical_code(role_code)
            key = role_code.casefold()
            grp = raw_actors.setdefault(key, {"code": role_code, "models": [], "clips": [], "attach_clips": []})
            if kind == "GameObject" and exact_model:
                grp["models"].append({**entry, "variant": variant})
            elif kind == "AnimationClip" and _clip_has_valid_motion(entry):
                if is_attach:
                    grp["attach_clips"].append({**entry, "variant": variant})
                elif not _is_bad_clip(name):
                    grp["clips"].append({**entry, "variant": variant, "group": action_category(name)})

        # 部分邦布的动画和 UI 在 NPC 栏。只有实际存在同名邦布模型时才归并。
        for key in NPC_BANGBOO_CODES:
            bangboo = bangboo_groups.get(key)
            if not bangboo or not bangboo["models"] or key not in npc_groups:
                continue
            npc = npc_groups.pop(key)
            bangboo["models"].extend(npc["models"])
            bangboo["clips"].extend(npc["clips"])
            bangboo["aux_keys"].update(npc["aux_keys"])

        # 皮肤归并到代理人 / 主角
        known_bases = [g["code"] for g in raw_actors.values() if g["models"] or g["clips"]]
        merged_actors: dict[str, dict] = {}
        for grp in raw_actors.values():
            base_code, extra_skin = split_role_and_skin(grp["code"], known_bases)
            target_code = canonical_code(base_code)
            target_key = target_code.casefold()
            target = merged_actors.setdefault(target_key, {
                "code": target_code,
                "models": [],
                "clips": [],
                "attach_clips": [],
                "aux_keys": {target_code.lower()},
            })
            target["aux_keys"].add(grp["code"].lower())
            for item in grp["models"]:
                v = item["variant"] or extra_skin
                if _is_attachment_node(item["name"], grp["code"], v):
                    continue
                if v:
                    target["aux_keys"].add((target_code + v).lower())
                target["models"].append({**item, "variant": v})
            for item in grp["clips"]:
                target["clips"].append({**item, "variant": item["variant"] or extra_skin})
            for item in grp.get("attach_clips", ()):
                target["attach_clips"].append({**item, "variant": item["variant"] or extra_skin})

        # 音擎归类
        wengine_groups: dict[str, dict] = {}
        for item in wengine_entries:
            match = rules.WENGINE_RE.fullmatch(item["name"])
            if not match or int(item.get("comps", 0)) < 2:
                continue
            key = match[1].casefold()
            if key not in wengine_groups or _wengine_rank(item) < _wengine_rank(wengine_groups[key]):
                wengine_groups[key] = item

        # 1) 生成代理人（agents）与主角（并入 npcs）实体
        for grp in merged_actors.values():
            if not grp["models"] or is_noise_role(grp["code"], len(grp["clips"])):
                continue
            code = grp["code"]
            protagonist = is_protagonist(code)
            section = "npcs" if protagonist else "agents"

            def _model_rank(a: dict):
                low_name = a["name"].casefold()
                is_ui = low_name.endswith("_ui")
                is_mc = low_name.endswith("_maincity")
                comps = int(a.get("comps", 0))
                is_stub = comps < 8
                scene_pref = 0 if (not is_ui and (is_mc if protagonist else not is_mc)) else (1 if not is_ui else 2)
                return (
                    _normalize_variant(a["variant"]) != "",
                    is_stub,
                    scene_pref,
                    -comps,
                    "Persistent/" not in a["source"],
                    len(a["name"]),
                    a["name"].casefold(),
                )

            models_sorted = sorted(grp["models"], key=_model_rank)
            best_by_variant: dict[str, dict] = {}
            scene_alts_by_variant: dict[str, dict[str, dict]] = {}
            for item in models_sorted:
                if "gal_ui" in item["name"].casefold():
                    continue
                v_key = _normalize_variant(item.get("variant", "")).casefold()
                if v_key not in best_by_variant:
                    best_by_variant[v_key] = item
                    s_key, _ = model_scene_info(item["name"], is_weapon=False)
                    scene_alts_by_variant.setdefault(v_key, {})[s_key] = item
                elif int(item.get("comps", 0)) >= 8:
                    s_key, _ = model_scene_info(item["name"], is_weapon=False)
                    if s_key in ("ui", "maincity", "combat") and s_key not in scene_alts_by_variant.setdefault(v_key, {}):
                        scene_alts_by_variant[v_key][s_key] = item
            if not best_by_variant and models_sorted:
                best_by_variant[""] = models_sorted[0]

            model_map = {item["name"].casefold(): item for item in best_by_variant.values()}
            scene_alt_items: dict[str, tuple[str, dict]] = {}
            for v_key, smap in scene_alts_by_variant.items():
                primary_item = best_by_variant.get(v_key)
                if not primary_item:
                    continue
                for s_key, s_item in smap.items():
                    if s_item["id"] != primary_item["id"] and s_item["name"].casefold() not in model_map:
                        scene_alt_items[s_item["id"]] = (v_key, s_item)

            clips_sorted = sorted(
                grp["clips"],
                key=lambda a: (
                    _normalize_variant(a["variant"]) != "",
                    a.get("core_bones") is not None and int(a.get("core_bones") or 0) == 0,
                    -int(a.get("tracks") or 0),
                    "Persistent/" not in a["source"],
                    a["name"].casefold(),
                ),
            )
            attach_default_tracks(clips_sorted)
            clip_map = {}
            seen_norm_clip = set()
            for item in clips_sorted:
                low_c = item["name"].casefold()
                norm_c = re.sub(r"(?:_(?:default|case|origin))+_ani_", "_ani_", low_c)
                if norm_c in seen_norm_clip:
                    continue
                seen_norm_clip.add(norm_c)
                clip_map.setdefault((item["variant"].casefold(), low_c), item)

            short_cn, official_en, full_cn, has_cn = display_info(code)
            # 同行者保留独立模型和动作库，不能作为额外可操作代理人计数。
            if code.casefold() in {"campuslead", "lindverne", "misty", "utaneyofiel"}:
                section = "npcs"
                short_cn, official_en, has_cn = npc_info(code)
                full_cn = short_cn
            rid = f'{catalog["id"]}:zzz:{section}:{code.casefold()}'
            code_aliases = aux_aliases_for(code)
            base_aux_keys = {code.lower(), *code_aliases}
            for alias in code_aliases:
                grp["aux_keys"].add(alias)
            aux_cabs = self._collect_aux_cabs(catalog, grp["aux_keys"])

            # 全分组双轨主骨架索引：不仅覆盖待机，同时覆盖战斗/移动/剧情/展示等全部外观附加动作
            raw_clip_list = list(clip_map.values())
            explicit_idle = default_idle_override(section, code)
            body_clips: dict[tuple[str, str], dict] = {}
            for clip in raw_clip_list:
                key = _normalize_variant(clip["variant"]).casefold()
                clip["variant_key"] = key
                has_body = clip.get("core_bones") is None or int(clip.get("core_bones", 0)) > 0
                if key == motion_base(code, key) and has_body:
                    tail = _clip_tail(clip["name"]).casefold()
                    body_clips.setdefault((key, tail), clip)

            for clip in raw_clip_list:
                key = clip["variant_key"]
                base = motion_base(code, key)
                if not key or base == key:
                    continue
                # 带有独立完整主骨架的皮肤（例如 EllenOnCampus）无需绑定原皮 base_clip
                if clip.get("core_bones") is not None and int(clip.get("core_bones", 0)) > 0:
                    continue
                if clip.get("duration") is None and clip["group"] != "待机":
                    continue
                raw_tail = _clip_tail(clip["name"]).casefold()
                mapped_tail = idle_base_tail(code, key, raw_tail)
                body = body_clips.get((base, mapped_tail)) or body_clips.get((base, raw_tail))
                if body:
                    clip["base_clip"] = {k: body[k] for k in ("source", "cab", "path_id", "offset") if k in body}

            # 过滤纯无主躯干的孤立动作残片（例如 Seed_Ani_Idle_Loop_01 或无 base_clip 的纯物理碎片）
            clip_list = [
                clip for clip in raw_clip_list
                if clip.get("duration") is None
                or int(clip.get("core_bones", 0)) > 0
                or clip.get("base_clip")
            ]

            names_by_layer = layer_names(code)
            formatted_models = {}

            def _build_formatted_model(m: dict, is_scene_alt: bool = False, parent_vk: str = "") -> dict:
                var_raw = m.get("variant", "")
                var_key = _normalize_variant(var_raw).casefold()
                base_key = motion_base(code, var_key)
                skin = skin_name(var_raw, code)
                part_kind = "actor"
                if var_key == "weapon":
                    part_kind = "weapon"
                elif var_key in {"cockpit", "floater"}:
                    part_kind = "attachment"
                elif var_key.startswith("robot"):
                    part_kind = "mech"
                elif base_key and not skin:
                    part_kind = "form"
                static = part_kind in ("attachment", "weapon")
                var_lbl = variant_label(var_raw, code)
                scene_key, scene_lbl = model_scene_info(m["name"], is_weapon=False)
                m_keys = base_aux_keys.union(m.get("mesh_keys", ()))
                if var_raw:
                    m_keys.add((code + var_raw).lower())
                    m_keys.add(f"{code}_{var_raw}".lower())
                    m_keys.update(alias + var_raw.lower() for alias in code_aliases)
                model_aux = self._collect_aux_cabs(catalog, m_keys) or aux_cabs
                s_map = {} if is_scene_alt else {
                    sk: s_it["id"] for sk, s_it in scene_alts_by_variant.get(var_key, {}).items()
                }
                return {
                    **m,
                    "variant_key": var_key,
                    "variant_label": var_lbl,
                    "scene_key": scene_key,
                    "scene_label": scene_lbl,
                    "is_scene_alt": is_scene_alt,
                    "parent_variant_key": parent_vk if is_scene_alt else var_key,
                    "scene_models": s_map,
                    "is_weapon": var_key == "weapon",
                    "component_kind": part_kind,
                    "static_only": static,
                    "motion_base": base_key,
                    "idle_action_id": "" if static else _pick_idle_action_id(
                        clip_list, var_raw, explicit_idle, base_key),
                    "aux_cabs": model_aux,
                    "skin_name": skin,
                    "layer_names": names_by_layer,
                    "label": m["name"],
                }

            for m in model_map.values():
                var_raw = m.get("variant", "")
                var_key = _normalize_variant(var_raw).casefold()
                # 席德的两个空壳没有独立骨架，座舱和浮游装置在本体网格中切换。
                if code.casefold() == "seed" and "" in best_by_variant and var_key in {"cockpit", "floater"}:
                    continue
                formatted_models[m["id"]] = _build_formatted_model(m, is_scene_alt=False)

            for alt_id, (parent_vk, alt_m) in scene_alt_items.items():
                if code.casefold() == "seed" and "" in best_by_variant and parent_vk in {"cockpit", "floater"}:
                    continue
                formatted_models[alt_id] = _build_formatted_model(alt_m, is_scene_alt=True, parent_vk=parent_vk)

            showcase = _build_zzz_showcase(clip_list, formatted_models, code)

            actions_dict = {
                c["id"]: {
                    **c,
                    "label": action_label(c["name"], code, c["variant"]),
                }
                for c in clip_list
            }
            first_model = next(iter(formatted_models.values()))
            entity = AssetEntity(
                id=rid,
                section=section,
                name=full_cn,
                english_name=official_en,
                code=code,
                full_name=full_cn,
                has_localized_name=has_cn,
                version=version,
                models=formatted_models,
                actions=actions_dict,
                aux_cabs=aux_cabs,
                native=catalog,
                thumb_key=f"zzz_{section}_{safe_name(code).lower()}",
                action_groups=ACTION_GROUPS,
                default_model_id=first_model["id"],
                idle_action_id=first_model["idle_action_id"],
                showcase=showcase,
            )
            entities[rid] = entity
            sections[section].append(entity)

        sections["agents"].sort(key=lambda r: (len(r.actions) == 0, not r.has_localized_name, -len(r.actions), r.name.casefold()))

        # 2) 生成独立 NPC（npcs）与独立邦布（bangboos）实体
        for sec_id, groups_dict, name_fn, prefix_re in (
            ("npcs", npc_groups, npc_info, r"^NPC_(?:Special_)?"),
            ("bangboos", bangboo_groups, bangboo_info, r"^(?:(?:NPC_)?Bangboo_|NPC_)"),
        ):
            for gkey, g in groups_dict.items():
                if not g["models"]:
                    continue
                code = g["code"]

                clip_map = {}
                for item in sorted(g["clips"], key=lambda a: (a["name"].casefold(), "Persistent/" not in a["source"])):
                    if not _has_body_motion(item):
                        continue
                    clip_map.setdefault(item["name"].casefold(), item)
                clip_list = list(clip_map.values())
                idle_id = _pick_idle_action_id(clip_list, explicit_idle=default_idle_override(sec_id, code))

                cn_name, en_name, localized = name_fn(code)
                is_prop = (sec_id == "npcs" and is_scene_prop(code)) or (
                    sec_id == "bangboos" and code.lower() in {"size01", "size02"})
                section = "props" if is_prop else sec_id
                if is_prop:
                    cn_name, en_name, localized = prop_info(code, (cn_name, en_name, localized))
                rid = f'{catalog["id"]}:zzz:{sec_id}:{gkey}'
                aux_cabs = self._collect_aux_cabs(catalog, g["aux_keys"])
                formatted_models = self._simple_models(
                    catalog, g["models"], code, prefix_re, g["aux_keys"], idle_id, is_prop)
                primary = next(iter(formatted_models.values()))
                entity = AssetEntity(
                    id=rid,
                    section=section,
                    name=cn_name,
                    english_name=en_name,
                    code=code,
                    full_name=cn_name,
                    has_localized_name=localized,
                    version=version,
                    models=formatted_models,
                    actions={c["id"]: {**c, "label": action_label(c["name"], code)} for c in clip_list},
                    aux_cabs=aux_cabs,
                    native=catalog,
                    thumb_key=f"zzz_{sec_id}_{safe_name(code).lower()}",
                    action_groups=ACTION_GROUPS,
                    default_model_id=primary["id"],
                    idle_action_id=primary["idle_action_id"],
                )
                entities[rid] = entity
                sections[section].append(entity)
            if sec_id == "npcs":
                sections[sec_id].sort(
                    key=lambda r: (0 if is_protagonist(r.code) else 1, len(r.actions) == 0, not r.has_localized_name, -len(r.actions), r.name.casefold())
                )
            else:
                sections[sec_id].sort(key=lambda r: (not r.has_localized_name, -len(r.actions), r.name.casefold()))

        # 3) 生成音擎（wengines）实体
        wengine_pairs = []
        for w_key, model in wengine_groups.items():
            code = rules.WENGINE_RE.fullmatch(model["name"])[1]
            title, sub_en, has_cn = wengine_info(code, fallback_title=model["name"])
            tier_rank = {"S": 0, "A": 1, "B": 2}[code[0].upper()]
            rid = f'{catalog["id"]}:zzz:wengines:{w_key}'
            formatted_models = {model["id"]: {
                **model, "variant": "", "variant_key": "__weapon__", "variant_label": title,
                "scene_key": "weapon", "scene_label": "音擎",
                "is_weapon": True, "static_mesh": True, "label": title,
                "component_kind": "weapon", "static_only": True, "idle_action_id": "",
            }}
            entity = AssetEntity(
                id=rid,
                section="wengines",
                name=title,
                english_name=sub_en,
                code=code,
                full_name=title,
                has_localized_name=has_cn,
                version=version,
                models=formatted_models,
                actions={},
                aux_cabs=self._collect_aux_cabs(catalog, [f"weapon_{w_key}", *model.get("mesh_keys", ())]),
                native=catalog,
                thumb_key=f"zzz_wengines_{safe_name(w_key).lower()}",
                action_groups=ACTION_GROUPS,
                default_model_id=model["id"],
                idle_action_id="",
            )
            entities[rid] = entity
            wengine_pairs.append((tier_rank, entity))
        wengine_pairs.sort(key=lambda pair: (not pair[1].has_localized_name, pair[0], pair[1].name.casefold()))
        sections["wengines"] = [ent for _, ent in wengine_pairs]

        # 4) 生成敌人（enemies）实体
        for m_key, m_grp in enemy_groups.items():
            raw_models = m_grp["models"] or m_grp["fallback_models"]
            if not raw_models:
                continue
            code = m_grp["code"]

            clip_map = {}
            for item in sorted(m_grp["clips"], key=lambda a: (a["name"].casefold(), "Persistent/" not in a["source"])):
                clip_map.setdefault(item["name"].casefold(), item)
            clip_list = list(clip_map.values())
            enemy_idle_id = _pick_idle_action_id(clip_list, explicit_idle=default_idle_override("enemies", code))

            rid = f'{catalog["id"]}:zzz:enemies:{m_key}'
            enemy_keys = {f"monster_{m_key}", m_key}
            mon_cn, mon_en, mon_loc = enemy_info(code)
            helper = re.fullmatch(r"S[ACE]?\d+|Show\d+|Base|Default|FocusPoint|Head|Core|Special|Boss", code, re.I)
            section = "props" if helper else "enemies"
            formatted_models = self._simple_models(
                catalog, raw_models, code, r"^(?:Avatar_)?Monster_", enemy_keys, enemy_idle_id, bool(helper))
            primary = next(iter(formatted_models.values()))
            if helper:
                mon_cn, mon_en, mon_loc = prop_info(code, (mon_cn, mon_en, mon_loc))
            entity = AssetEntity(
                id=rid,
                section=section,
                name=mon_cn,
                english_name=mon_en,
                code=code,
                full_name=mon_cn if mon_loc else f"Monster_{code}",
                has_localized_name=mon_loc,
                version=version,
                models=formatted_models,
                actions={c["id"]: {**c, "label": action_label(c["name"], code)} for c in clip_list},
                aux_cabs=self._collect_aux_cabs(catalog, enemy_keys),
                native=catalog,
                thumb_key=f"zzz_enemies_{safe_name(code).lower()}",
                action_groups=ACTION_GROUPS,
                default_model_id=primary["id"],
                idle_action_id=primary["idle_action_id"],
            )
            entities[rid] = entity
            sections[section].append(entity)
        sections["enemies"].sort(key=lambda r: (not r.has_localized_name, -len(r.actions), r.name.casefold()))

        for entry in drives_seen.values():
            info = drive_info(entry["name"])
            sections["drives"].append(media_item(entry, info["cn"], "驱动盘", True,
                                                 number=info.get("id", ""), english_name=info.get("en", "")))
        sections["drives"].sort(key=lambda item: item["number"])
        index_images(sections, image_seen, self.section_spec("images"), image_info)
        for entity in entities.values():
            describe_actions(entity)
        return LibrarySnapshot(entities=entities, sections=sections)
