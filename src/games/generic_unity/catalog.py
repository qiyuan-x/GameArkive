"""本游戏的图鉴栏目与扫描规则。"""

from core.contracts import SectionSpec

NOISE_GO_EXCLUDE = (
    r"^(?:Main Camera|Directional Light|Canvas|EventSystem|Bip\d+|Bone_|Root$|Camera|Light|"
    r"Audio|FX_|Eff_|VFX_|Particle|Collider|HitBox|Shadow|Dummy|Loc_|Skn_|Ctr_|UI_)"
)


def sections() -> list[SectionSpec]:
    return [
        SectionSpec("models", "3D 模型", "GameObject 网格与动画", "entity_3d", default_selected=True, supports_playable_filter=False),
        SectionSpec("textures", "2D 图片", "Texture2D 与 Sprite", "media_2d", default_selected=False, media_groups=("全部", "Texture2D", "Sprite")),
    ]


def build_scan_spec(picked: set[str], game_type: str) -> dict:
    rules = []
    if "models" in picked:
        if game_type in ("GI", "BH3"):
            rules.append({
                "scope": "models",
                "types": ["GameObject", "AnimationClip"],
                "include": r"^(?:Avatar|NPC|Monster|Weapon|Char)_",
                "exclude": r"(?:_Lod[1-9]|_Effect|_FX|_Collider|_HitBox|_Shadow|_Camera|_Root|_Bone|Bip\d+|_Facial|_Blink)(?:_|$)",
            })
        else:
            rules.append({
                "scope": "models",
                "types": ["GameObject", "AnimationClip"],
                "include": "*",
                "exclude": NOISE_GO_EXCLUDE,
            })
    if "textures" in picked:
        if game_type in ("GI", "BH3"):
            rules.append({
                "scope": "textures",
                "types": ["Texture2D", "Sprite"],
                "include": r"^(?:AvatarIcon|SpriteOutput|UI_Avatar|UI_Item|UI_Gacha|Card|Portrait|Gacha)",
            })
        else:
            rules.append({
                "scope": "textures",
                "types": ["Texture2D", "Sprite"],
                "include": "*",
            })
    return {
        "game_type": game_type,
        "rules": rules,
        "aux_mesh": {"enabled": False},
    }
