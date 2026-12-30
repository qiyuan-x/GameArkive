"""NPC、邦布、音擎和敌人装配。"""

from __future__ import annotations

import re

from core.contracts import AssetEntity, safe_name
from games.base import source_order
from . import catalog as rules
from .metadata import (
    ACTION_GROUPS, action_label, bangboo_info, default_idle_override, enemy_info, is_protagonist,
    is_scene_prop, npc_info, prop_info, wengine_info,
)
from .clip_rules import _pick_idle_action_id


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


MONSTER_MODEL_NOISE_RE = re.compile(
    r"(?:_(?:ani|cam|camera|lod[1-9]|body_\d+|scrap|break\d*|frag|parts|part\d*|spotlight|funnel\d*|"
    r"weapon\d*|transform|structure|ui|model|effect|fx|vfx|collider|hitbox|shadow|mask|outline|"
    r"skill|prop|root|bone|bip\d+|dummy|temp)(?:_|$)|\s*\(\d+\)$|\s+variant$)",
    re.I,
)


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


def _wengine_rank(item: dict) -> tuple:
    # 完整预制体优先。只有两个组件的同名节点通常是蒙皮子节点，其骨架在 _Model。
    components = int(item.get("comps", 0))
    model = item["name"].lower().endswith("_model")
    return (0 if not model and components >= 3 else 1 if model else 2,
            -components, source_order(item))


def group_wengines(wengine_entries: list) -> dict:
    wengine_groups: dict[str, dict] = {}
    for item in wengine_entries:
        match = rules.WENGINE_RE.fullmatch(item["name"])
        if not match or int(item.get("comps", 0)) < 2:
            continue
        key = match[1].casefold()
        if key not in wengine_groups or _wengine_rank(item) < _wengine_rank(wengine_groups[key]):
            wengine_groups[key] = item
    return wengine_groups


def add_npcs(adapter, catalog, version, npc_groups, bangboo_groups, entities, sections) -> None:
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
            aux_cabs = adapter._collect_aux_cabs(catalog, g["aux_keys"])
            formatted_models = adapter._simple_models(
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


def add_wengines(adapter, catalog, version, wengine_groups, entities, sections) -> None:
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
            aux_cabs=adapter._collect_aux_cabs(catalog, [f"weapon_{w_key}", *model.get("mesh_keys", ())]),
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


def add_enemies(adapter, catalog, version, enemy_groups, entities, sections) -> None:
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
        formatted_models = adapter._simple_models(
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
            aux_cabs=adapter._collect_aux_cabs(catalog, enemy_keys),
            native=catalog,
            thumb_key=f"zzz_enemies_{safe_name(code).lower()}",
            action_groups=ACTION_GROUPS,
            default_model_id=primary["id"],
            idle_action_id=primary["idle_action_id"],
        )
        entities[rid] = entity
        sections[section].append(entity)
    sections["enemies"].sort(key=lambda r: (not r.has_localized_name, -len(r.actions), r.name.casefold()))
