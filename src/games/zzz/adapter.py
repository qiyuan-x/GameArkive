"""绝区零扫描规则、目录分流与图鉴装配。"""

from __future__ import annotations

import re
from pathlib import Path

from core.fs_utils import is_reparse, walk_package_files
from core.contracts import AssetEntity, GameDetectResult, LibrarySnapshot, SectionSpec, safe_name
from games.base import GameAdapter, describe_actions, source_order
from games.mapping_store import load_mapping, mapping_fingerprint
from games.media import index_images, keep_image, media_item
from . import catalog as rules
from .materials import (
    DIFFUSE_SLOTS, NON_DIFFUSE_PATTERNS, MATERIAL_PROPERTIES, MATERIAL_VERSION, TEXTURE_SLOTS,
)
from .motions import attach_default_tracks, companion_action
# 旧调用方也从 adapter 导入元数据与分组辅助函数。
from .metadata import (
    ACTION_GROUPS, action_category, action_label, aux_aliases_for, bangboo_info, canonical_code,
    default_idle_override, display_info, drive_info, enemy_info, idle_base_tail, image_info,
    is_noise_role, is_protagonist, is_scene_prop, is_skin_token, layer_names, model_scene_info,
    motion_base, npc_info, prop_info, skin_name, split_role_and_skin, variant_label, wengine_info,
)
from .actor_grouping import (
    ACTOR_RE, ATTACHMENT_TAIL_RE, _is_attachment_node, actor_info, add_actors, merge_actor_skins, parse_actor_entry,
)
from .clip_rules import (
    BAD_CLIP_TAIL_RE, IDLE_RELAXED_BAD_RE, IDLE_STRICT_BAD_RE, _NON_ASCII_RE,
    _clip_has_valid_motion, _clip_tail, _is_bad_clip, _normalize_variant, _pick_idle_action_id,
)
from .showcase import _UI_SHOWCASE_TRANS_RE, _build_zzz_showcase, _camera_profile, _map_ui_tab_token
from .world_grouping import (
    BANGBOO_NOISE_TAIL_RE, BANGBOO_RE, LEGACY_BODY_CLIP_RE, MONSTER_MODEL_NOISE_RE,
    NAMED_NPC_RE, NPC_BANGBOO_CODES, NPC_NOISE_CODE_RE, NPC_TAIL_NOISE_RE,
    _component_kind, _has_body_motion, _wengine_rank, add_enemies, add_npcs, add_wengines, group_wengines,
)


ZZZ_DATA = "ZenlessZoneZero_Data"

IMAGE_NOISE_RE = re.compile(
    r"^(?:Gacha|Mindscape_Bg|MindscapeEntrance|IconRoleSkill|IconRoleTalent|IconRoleSPPoint|"
    r"IconRole[AB](?:Big|Small)|RoleIconBG|IconRole$|IconRoleGeneral$|RoleIcon$)"
    r"|_(?:[MNAT]|Mask|Normal|LightMap|Blur)(?:_\d+)?$",
    re.I,
)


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
    catalog_salt = "v4"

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
            kind = _component_kind(item["name"], int(item.get("comps", 0)))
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

        merged_actors = merge_actor_skins(raw_actors)
        wengine_groups = group_wengines(wengine_entries)
        add_actors(self, catalog, version, merged_actors, entities, sections)
        add_npcs(self, catalog, version, npc_groups, bangboo_groups, entities, sections)
        add_wengines(self, catalog, version, wengine_groups, entities, sections)
        add_enemies(self, catalog, version, enemy_groups, entities, sections)

        for entry in drives_seen.values():
            info = drive_info(entry["name"])
            sections["drives"].append(media_item(entry, info["cn"], "驱动盘", True,
                                                 number=info.get("id", ""), english_name=info.get("en", "")))
        sections["drives"].sort(key=lambda item: item["number"])
        index_images(sections, image_seen, self.section_spec("images"), image_info)
        for entity in entities.values():
            describe_actions(entity)
        return LibrarySnapshot(entities=entities, sections=sections)
