"""动作有效性、双轨配对、待机评分与展示动作。"""

from __future__ import annotations

import re

from .metadata import action_category, action_label, role_body_type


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


def assemble_actions(sec_id, gkey, raw_clips, detected_body_type, shared_adv_clips) -> tuple[dict, list]:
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
            "group": action_category(cname, sec_id),
        }
        if base:
            act["base_clip"] = {
                "source": base["source"], "cab": base.get("cab", ""),
                "path_id": base["path_id"], "offset": int(base.get("offset", -1)),
            }
            act["requires_base_clip"] = True
        actions[c_ent["id"]] = act
        clip_list_for_idle.append(act)
    # 只在同实体有效动作中配对，保留前缀中的骨架、编号和 Adv 命名空间。
    by_name = {a["name"]: a for a in actions.values()}
    for name in by_name:
        if not name.endswith("Loop"):
            continue
        stem = name[:-4]
        if stem and not stem.endswith("_") and stem + "AS" in by_name and stem + "BS" in by_name:
            for suffix in ("AS", "BS"):
                by_name[stem + suffix]["action_role"] = "aux"
    return actions, clip_list_for_idle
