"""代理人与主角的模型、皮肤和动作装配。"""

from __future__ import annotations

import re

from core.contracts import AssetEntity, safe_name
from .motions import attach_default_tracks
from .metadata import (
    ACTION_GROUPS, action_label, aux_aliases_for, canonical_code, default_idle_override,
    display_info, form_name, idle_base_tail, is_noise_role, is_protagonist, is_skin_token, layer_names,
    model_scene_info, motion_base, npc_info, skin_name, split_role_and_skin, variant_label,
)
from .clip_rules import _clip_tail, _normalize_variant, _pick_idle_action_id
from .showcase import _build_zzz_showcase


ACTOR_RE = re.compile(
    r"^(Avatar|NPC)_(?:Female|Male|Monster|Other)_(?:Size\d+_)?([A-Za-z][A-Za-z0-9]*)(.*)$",
    re.I,
)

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


def merge_actor_skins(raw_actors: dict) -> dict:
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
    return merged_actors


def add_actors(adapter, catalog, version, merged_actors, entities, sections) -> None:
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
        aux_cabs = adapter._collect_aux_cabs(catalog, grp["aux_keys"])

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
            model_aux = adapter._collect_aux_cabs(catalog, m_keys) or aux_cabs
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
                "form_name": form_name(var_raw, code),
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
