"""NPC、邦布、音擎和敌人装配。"""

from __future__ import annotations

from games.unity_catalog import is_patch

import re

from core.contracts import AssetEntity, link_scene_model, safe_name
from games.base import source_order
from . import catalog as rules
from .metadata import (
    ACTION_GROUPS, action_label, bangboo_info, default_idle_override, enemy_info, enemy_parent_names, is_protagonist,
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


_MONSTER_PART = re.compile(
    r"_(?:tou|datui|dabi|xiaobi|xiaotui|xiasheng|shangshen|arm|leg|cannon|face|hair|hairshadow|eyebrow)"
    r"(?:_[lr])?(?:_\d+)?(?:_lod\d+)?$", re.I,
)


def _component_kind(name: str, comps: int = 0) -> str:
    if re.search(r"_weapon\d*(?:_|$)", name, re.I):
        return "weapon"
    if (name.casefold().startswith("bangboo_eousskin_")
            or re.search(r"_(?:floater\d*|head|funnel|trap|horse|motorcycles)(?:_|$)", name, re.I)):
        return "attachment"
    if 0 < comps <= 3:
        owner = re.match(r"^(?:Avatar_)?Monster_[^_]+", name, re.I)
        if owner and _MONSTER_PART.search(name, owner.end()):
            return "attachment"
    return "actor"


_SCENES = {
    "npcs": {"ui", "inlevel"},
    "bangboos": {"ui", "npc", "autobattle"},
    "enemies": {"avatar", "ui", "npc", "maincity", "lod"},
}


def _link_scenes(section: str, models: dict) -> dict:
    by_name = {m["name"].casefold(): m for m in models.values()}
    for name, m in sorted(by_name.items(), key=lambda pair: len(pair[0])):
        if m["scene_key"] not in _SCENES.get(section, ()):
            continue
        root = by_name.get(name.rpartition("_")[0])
        if not root or root.get("is_scene_alt") or root.get("motion_base") != m.get("motion_base"):
            continue
        if m["scene_key"] == "lod":
            m.update(component_kind=root["component_kind"], static_only=root["static_only"],
                     is_weapon=root["is_weapon"], idle_action_id=root["idle_action_id"])
        elif root["component_kind"] != m["component_kind"]:
            continue
        link_scene_model(root, m)
    return next(m for m in models.values() if not m.get("is_scene_alt"))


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
            for item in sorted(g["clips"], key=lambda a: (a["name"].casefold(), not is_patch(a))):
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
            aux_refs = adapter._collect_mesh_refs(catalog, g["aux_keys"])
            formatted_models = adapter._simple_models(
                catalog, g["models"], code, prefix_re, g["aux_keys"], idle_id, is_prop)
            primary = _link_scenes(section, formatted_models)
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
                aux_refs=aux_refs,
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
            aux_refs=adapter._collect_mesh_refs(catalog, [f"weapon_{w_key}", *model.get("mesh_keys", ())]),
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


def _enemy_families(groups):
    """无共同根、无共用动作且多个子族各有根和编号时，才拆分上层命名空间。"""
    for key, group in groups.items():
        rows = group["models"] or group["fallback_models"]
        names = {m["name"].casefold() for m in rows}
        if group["models"]:
            # 只补回已有精确主根的场景候选，不放行其它噪声节点。
            rows = rows + [m for m in group["fallback_models"]
                           if re.search(r"_(?:UI|LOD\d+)$", m["name"], re.I)
                           and m["name"].casefold().rpartition("_")[0] in names]
        families, roots, numbered = {}, {}, set()
        if not group["clips"]:
            for m in rows:
                match = re.fullmatch(r"Monster_([^_]+_[A-Za-z][A-Za-z0-9]*)(?:_(\d+))?", m["name"], re.I)
                if not match:
                    families.clear()
                    break
                family = match[1].casefold()
                families.setdefault(family, []).append(m)
                if match[2]:
                    numbered.add(family)
                else:
                    roots[family] = match[1]
        if families and len(numbered) >= 2 and roots.keys() == families.keys():
            for family, members in families.items():
                yield family, {**group, "code": roots[family]}, members
        else:
            yield key, group, rows


def add_enemies(adapter, catalog, version, enemy_groups, entities, sections) -> None:
    for m_key, m_grp, raw_models in _enemy_families(enemy_groups):
        if not raw_models:
            continue
        code = m_grp["code"]

        clip_map = {}
        for item in sorted(m_grp["clips"], key=lambda a: (a["name"].casefold(), not is_patch(a))):
            clip_map.setdefault(item["name"].casefold(), item)
        clip_list = list(clip_map.values())
        enemy_idle_id = _pick_idle_action_id(clip_list, explicit_idle=default_idle_override("enemies", code))

        rid = f'{catalog["id"]}:zzz:enemies:{m_key}'
        enemy_keys = {f"monster_{m_key}", m_key}
        if "_" in m_key:
            parent = m_key.partition("_")[0]
            enemy_keys.update((parent, f"monster_{parent}"))
        mon_cn, mon_en, mon_loc = enemy_info(code)
        helper = re.fullmatch(r"S[ACE]?\d+|Show\d+|Base|Default|FocusPoint|Head|Core|Special|Boss", code, re.I)
        section = "props" if helper else "enemies"
        formatted_models = adapter._simple_models(
            catalog, raw_models, code, r"^(?:Avatar_)?Monster_", enemy_keys, enemy_idle_id, bool(helper))
        primary = _link_scenes(section, formatted_models)
        if helper:
            mon_cn, mon_en, mon_loc = prop_info(code, (mon_cn, mon_en, mon_loc))
        family = enemy_parent_names(code) if not mon_loc and not helper else ()
        entity = AssetEntity(
            id=rid,
            section=section,
            name=mon_cn,
            search_aliases=family,
            subtitle=f"派生自：{family[0]}" if family else "",
            english_name=mon_en,
            code=code,
            full_name=mon_cn if mon_loc else f"Monster_{code}",
            has_localized_name=mon_loc,
            version=version,
            models=formatted_models,
            actions={c["id"]: {**c, "label": action_label(c["name"], code)} for c in clip_list},
            aux_refs=adapter._collect_mesh_refs(catalog, enemy_keys),
            native=catalog,
            thumb_key=f"zzz_enemies_{safe_name(code).lower()}",
            action_groups=ACTION_GROUPS,
            default_model_id=primary["id"],
            idle_action_id=primary["idle_action_id"],
        )
        entities[rid] = entity
        sections[section].append(entity)
    sections["enemies"].sort(key=lambda r: (not r.has_localized_name, -len(r.actions), r.name.casefold()))
