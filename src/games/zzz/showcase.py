"""展示动作、转场和养成镜头配置。"""

from __future__ import annotations

import re

from .metadata import motion_base
from .clip_rules import _clip_tail


_UI_SHOWCASE_TRANS_RE = re.compile(r"^ui_([de]|s0?[12]?)to([de]|s0?[12]?)(?:_|$)", re.I)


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
