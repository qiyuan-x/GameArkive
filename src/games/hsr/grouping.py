"""角色、NPC 和敌人的模型分组、排序与实体装配。"""

from __future__ import annotations

import re

from core.contracts import AssetEntity, link_scene_model, safe_name, stable_id
from . import catalog as rules
from .metadata import (
    canonical_code, display_info, enemy_info, enemy_variant, form_name, npc_info, skin_name,
    variant_label,
)
from .motions import _build_hsr_showcase, _pick_hsr_idle


WEAPON_RE = re.compile(r"(?:_|:)(?:weapon\d*|chainsaw|hearsesword)(?:_|$)", re.I)
ATTACHMENT_RE = re.compile(
    r"_(?:SundayHand|PolluxHand|DawnsEyeRing|FireProwlerMobius|Limb|Trail|IntensifierBuff\d*|"
    r"Skin:(?:Hand|_ADV_DrivenBridge))(?:_|$)", re.I,
)


def _character_part(raw: str, entry: dict) -> tuple[str, dict]:
    # 同一实体的不同骨架可以共用 00/01 编号，不能共用动作或体型。
    code = canonical_code(raw)
    if code == "Sam":
        return "Firefly", {**entry, "motion_base": "sam"}
    if code in ("Firefly", "Cyrene"):
        return code, {**entry, "motion_base": raw.casefold()}
    return code, entry


def _enemy_kind(name: str) -> str:
    if WEAPON_RE.search(name):
        return "weapon"
    return "attachment" if ATTACHMENT_RE.search(name) else "actor"


def _link_scenes(section, candidates, models):
    roots = [models[entry["id"]] for _, _, tag, entry in candidates if tag == "main"]
    if section == "characters":
        by_variant = {(m["motion_base"], m["variant_key"]): m for m in roots}
        for m in models.values():
            root = by_variant.get((m["motion_base"], m["variant_key"]))
            if root and m["scene_key"] == "render":
                link_scene_model(root, m)
    elif section == "enemies":
        actors = {m["name"].casefold(): m for m in roots if not m["static_only"]}
        for m in models.values():
            name = m["name"].casefold()
            suffix = re.search(r"_(dl_model|model|model_lod)$", name)
            if not suffix or m["static_only"]:
                continue
            root = actors.get(name[:suffix.start()])
            if not root or root["motion_base"] != m["motion_base"] or root["variant_key"] != m["variant_key"]:
                continue
            m["scene_key"] = "lod" if suffix[1] == "model_lod" else "model"
            m["scene_label"] = {"model": "模型", "dl_model": "DL 模型", "model_lod": "低模"}[suffix[1]]
            link_scene_model(root, m)


def group_models(model_groups, clip_groups):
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
            yield sec_id, gkey, deduped, sec_clips.get(gkey, [])


def build_entity(adapter, catalog, version, sec_id, gkey, deduped, actions, clip_list_for_idle) -> AssetEntity:
    # 4.8 欢愉根预制体只有空的蒙皮指针。仅复用同性别真实基础网格，保留物理名称和定位。
    if gkey in ("PlayerBoy", "PlayerGirl") and sec_id == "characters" and not any(
            v == "40" for _, v, _, _ in deduped) and any(a["variant"] == "40" for a in actions.values()):
        source = next((m for _, v, tag, m in deduped if v == "00" and tag in ("bare", "main")), None)
        if source:
            shared = {**source, "id": stable_id((source["id"], "40")), "shared_model_id": source["id"]}
            deduped.append((3, "40", "shared", shared))

    primary_ent = deduped[0][3]
    # 同一外观既有带道具的 _Model 又有独立角色本体时，默认展示本体，保留两份物理入口。
    if sec_id == "characters" and deduped[0][2] == "alt" and primary_ent["name"].endswith("_Model"):
        primary_ent = next((m for _, _, tag, m in deduped
                            if tag == "bare" and m["name"] == primary_ent["name"] + "_Chara"), primary_ent)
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
            if tag == "alt" and ent["name"] + "_Chara" == primary_ent["name"]:
                v_label += " · 含道具网格"
        else:
            if sec_id == "enemies":
                kind = _enemy_kind(ent["name"])
                if kind == "actor":
                    form = enemy_variant(gkey, var)
            v_label = ent.get("variant_label") or form or ("默认外观" if idx == 0 else var or ent["name"])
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

    _link_scenes(sec_id, deduped, formatted_models)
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
        action_groups=adapter.action_groups(),
        default_model_id=primary_ent["id"],
        idle_action_id=formatted_models[primary_ent["id"]]["idle_action_id"],
        search_aliases=("萨姆", "Sam") if sec_id == "characters" and gkey == "Firefly" else (),
        showcase=showcase,
    )
    return entity
