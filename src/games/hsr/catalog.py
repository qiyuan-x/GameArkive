"""本游戏的图鉴栏目与扫描规则。"""

from core.contracts import SectionSpec


# 按本游戏的骨骼路径识别躯干轨，避免其他游戏的同名轨道参与判定。
CORE_BODY_PATHS = (
    "Main/Root_M",
    "Main/Root_M/Hip_M",
    "Main/Root_M/Spine1_M",
    "Main/Root_M/Chest_M",
    "Root_M",
    "Root_M/Hip_M",
    "Root_M/Spine1_M",
)


def sections() -> list[SectionSpec]:
    return [
        SectionSpec("characters", "角色", "开拓者与星穹铁道角色", default_selected=True, supports_playable_filter=True),
        SectionSpec("npcs", "非玩家角色", "剧情与场景人物", supports_playable_filter=True),
        SectionSpec("enemies", "敌对物种", "怪物与首领", supports_playable_filter=True),
        SectionSpec("lightcones", "光锥", "卡面及跃迁素材", "media_2d",
                    media_groups=("全部", "五星", "四星", "三星", "未定")),
        SectionSpec("relics", "遗器", "按套装和部位浏览", "media_2d",
                    media_groups=("全部", "隧洞遗器", "位面饰品")),
        SectionSpec("images", "其他图像", "角色立绘、跃迁素材与界面图像", "media_2d",
                    media_groups=("全部", "立绘", "头像", "跃迁背景", "跃迁前景", "卡片", "界面", "其他")),
    ]


def build_scan_spec(picked: set[str], game_type: str) -> dict:
    rules = []
    common_excl = r"(?:_Lod[1-9]|_Effect|_FX|_Collider|_HitBox|_Shadow|_Camera|_Root|_Bone|Bip\d+|_Facial|_Blink|_Logic|_Skill_.*(?:Plane|Ice|Fx|Eff))(?:_|$)"
    if "characters" in picked:
        rules.append({
            "scope": "characters",
            "types": ["GameObject", "AnimationClip"],
            "include": r"^(?:Avatar_[A-Za-z]|NPC_Avatar_.*_Render$)",
            "exclude": common_excl,
        })
    if "npcs" in picked:
        rules.append({
            "scope": "npcs",
            "types": ["GameObject", "AnimationClip"],
            "include": r"^NPC_(?!Avatar_)",
            "exclude": common_excl,
        })
    if "enemies" in picked:
        rules.append({
            "scope": "enemies",
            "types": ["GameObject", "AnimationClip"],
            "include": r"^Monster_",
            "exclude": common_excl,
        })
    if "lightcones" in picked:
        rules.append({
            "scope": "lightcones",
            "types": ["Texture2D", "Sprite"],
            "include": r"^(?:2[0-4]\d{3}$|GachaBg_LightCone_|GachaImg_LightCone_|SubTabIcon_LightCone_|TabIcon_LightCone_)",
        })
    if "relics" in picked:
        rules.append({
            "scope": "relics",
            "types": ["Texture2D", "Sprite"],
            "include": r"^IconRelic_(?:1\d{2}_[1-4]|3\d{2}_[56])$",
        })
    if "images" in picked:
        rules.append({
            "scope": "images",
            "types": ["Texture2D", "Sprite"],
            "include": r"^(?:AvatarIcon|SpriteOutput|UI_Avatar|UI_Item|UI_Gacha|Card|Portrait|Gacha(?!Bg_LightCone_|Img_LightCone_))",
        })
    return {
        "game_type": game_type,
        "core_body_paths": CORE_BODY_PATHS,
        "rules": rules,
        "aux_mesh": {"enabled": False},
    }
