"""本游戏的图鉴栏目与扫描规则。"""

import re

from core.contracts import SectionSpec
from .metadata import AUX_IGNORED_KEYS

WENGINE_RE = re.compile(r"^Weapon_([SAB]_(?:Common_)?\d+)(_Model)?$", re.I)


# 3.4.0 邦布待机实测路径。Unity 路径区分大小写，不能用共用的 Root 或武器根判定躯干。
_BANGBOO_ROOTS = (
    "Root/Bangboo_Root",
    "Root/BangBoo_Root",
    "Root/Bip_Root",
    "Root/Body_Root",
    "Root/Biped_Root",
    "Root/Cryboo_Root/Bangboo_Root",
    "Root/Root_Box/Root_Bang",
    "Root/Weapon_Root/Wp_Turn_Root/Bangboo_Root",
)

CORE_BODY_PATHS = (
    "Bip001",
    "Bip001/Bip001 Pelvis",
    "Bip001/Bip001_Pelvis",
    "Bip001/Bip001 Pelvis/Bip001 Spine",
    "Bip001/Bip001_Pelvis/Bip001_Spine",
    "Bone_Root/Bip001",
    "Bone_Root/Bip001/Bip001 Pelvis",
    "Bone_Root/Bip001/Bip001_Pelvis",
    "Bone_Root/Bip001/Bip001 Pelvis/Bip001 Spine",
    "Bone_Root/Bip001/Bip001_Pelvis/Bip001_Spine",
    "Bip002",
    "Bip002/Bip002 Pelvis",
    "Bip002/Bip002_Pelvis",
    "Bone_Root/Bip002",
    "Bone_Root/Bip002/Bip002 Pelvis",
    "Bone_Root/Bip002/Bip002_Pelvis",
    "Bip003",
    "Bone_Root/Bip003",
    "Bip001/Skin_Pelvis",
    "Bip001/Skin_Pelvis/Skin_Spine",
    "Bone_Root/Bip001/Skin_Pelvis",
    "Skn_Root/Par_Pelvis",
    "Skn_Root/Par_Pelvis/Par_Spine",
    *(f"{root}/Bip001{suffix}" for root in _BANGBOO_ROOTS
      for suffix in ("", "/Skin_Pelvis", "/Skin_Pelvis/Skin_Spine")),
    "Root/Weapon_Root/Wp_Turn_Root/Bangboo_Root/Bip001/Bip001 Pelvis",
    "Root/Weapon_Root/Wp_Turn_Root/Bangboo_Root/Bip001/Bip001 Pelvis/Bip001 Spine",
)


def sections() -> list[SectionSpec]:
    return [
        SectionSpec("agents", "代理人", "绝区零代理人", default_selected=True, supports_playable_filter=True),
        SectionSpec("npcs", "主角与 NPC", "铃、哲及城镇剧情人物", supports_playable_filter=True),
        SectionSpec("bangboos", "邦布", "邦布伙伴", supports_playable_filter=True),
        SectionSpec("enemies", "敌人", "以骸与首领", supports_playable_filter=True),
        SectionSpec("wengines", "音擎", "音擎模型"),
        SectionSpec("drives", "驱动盘", "驱动盘套装图标", "media_2d"),
        SectionSpec("props", "道具与其他模型", "场景道具、模型部件和未收录模型"),
        SectionSpec("images", "其他图像", "代理人立绘、影画与界面图像", "media_2d",
                    media_groups=("全部", "立绘", "调频图", "影画", "头像", "信物", "觉醒", "名片", "活动图", "背景", "界面", "其他")),
    ]


def build_scan_spec(picked: set[str], game_type: str) -> dict:
    rules = []
    if picked & {"agents", "npcs"}:
        rules.append({
            "scope": "agents",
            "types": ["GameObject", "AnimationClip"],
            "include": r"^Avatar_(?:Female|Male|Other)_",
        })
    if "bangboos" in picked:
        rules.append({
            "scope": "bangboos",
            "types": ["GameObject", "AnimationClip"],
            "include": r"^(?:NPC_)?Bangboo_[A-Za-z]",
        })
    if picked & {"npcs", "props", "bangboos"}:
        rules.append({
            "scope": "npcs",
            "types": ["GameObject", "AnimationClip"],
            "include": r"^NPC_(?!Bangboo(?:_|$))[A-Za-z]",
        })
    if "enemies" in picked:
        rules.append({
            "scope": "enemies",
            "types": ["GameObject", "AnimationClip"],
            "include": r"^(?:Monster|Avatar_Monster)_[A-Z0-9]",
        })
    if "wengines" in picked:
        rules.append({
            "scope": "wengines",
            "types": ["GameObject"],
            "include": WENGINE_RE.pattern,
        })
    if "drives" in picked:
        rules.append({
            "scope": "drives",
            "types": ["Texture2D", "Sprite"],
            "include": r"^Suit[A-Za-z&]+$",
        })
    if "images" in picked:
        rules.append({
            "scope": "images",
            "types": ["Texture2D", "Sprite"],
            "include": r"^(?:IconRole|NameCard|Mindscape|Portrait|CharacterSheet|AvatarIcon|BigIcon|RoleIcon|RolePortrait|UI_IconRole|UI_NameCard|UI_Mindscape)",
        })

    want_3d = bool(picked & {"agents", "npcs", "bangboos", "wengines", "enemies", "props"})
    return {
        "game_type": game_type,
        "core_body_paths": CORE_BODY_PATHS,
        "rules": rules,
        "aux_mesh": {
            "enabled": want_3d,
            "strip_prefixes": ["SeparateMesh_", "CombinedMesh_"],
            "skip_lod_prefixes": ["SeparateMesh_"],
            "lod_pattern": r"_LOD(?:[1-9](?:$|_)|$)",
            "key_patterns": [
                r"^(?:Avatar|NPC)_(?:Female|Male|Other)_(?:Size\d+_)?([A-Za-z][A-Za-z0-9]*)",
                r"^NPC_(?!Bangboo)([A-Za-z][A-Za-z0-9]*)",
                r"^(?:NPC_)?Bangboo_([A-Za-z][A-Za-z0-9]*)",
                r"^(Weapon_[SAB]_(?:Common_)?\d+)(?:_|$)",
                r"^(Monster_[A-Za-z0-9]+)",
                r"^([A-Za-z][A-Za-z0-9]{2,})_[A-Za-z0-9]",
            ],
            "ignored_keys": AUX_IGNORED_KEYS,
        },
    }
