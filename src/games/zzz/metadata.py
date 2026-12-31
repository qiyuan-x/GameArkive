"""《绝区零》（ZZZ）独立栏目映射查询与分类规则：7 栏严格对应 7 份 mappings/*.json，支持 data/mappings/zzz/*.json 热更新覆盖。"""

from __future__ import annotations

import re
from typing import Any

from games.base import action_words, basic_action_group
from games.mapping_store import load_mapping


GAME_ID = "zzz"

NOISE_CODES = {
    "face", "hair", "body", "head", "hand", "hands", "leg", "legs", "eye", "eyes",
    "ear", "ears", "mouth", "brow", "eyebrow", "eyebrows", "shadow", "hairshadow",
    "outline", "weapon", "prop", "props", "effect", "effects", "fx", "vfx", "camera",
    "light", "root", "common", "shared", "generic", "default", "collider", "hitbox",
    "dummy", "empty", "temp", "test", "mask", "cloth", "clothes", "skirt", "wing",
    "wings", "tail", "cinema", "ui",
}

AUX_IGNORED_KEYS = [
    "effect", "eff", "vfx", "fx", "ui", "scene", "env", "common", "shader", "particle",
    "default", "cube", "sphere", "plane", "quad", "cylinder", "capsule", "light", "camera",
    "mesh", "prefab", "sm", "sk", "mi", "mat", "tex", "prop", "terrain", "building", "road",
    "tree", "grass", "rock", "water", "sky", "cloud", "shadow", "collider", "volume",
    "audio", "sound", "bone", "bip", "root", "dummy", "helper", "lod", "decals", "decal",
    "city", "street", "floor", "wall", "door", "window", "chair", "table", "box", "crate",
    "separatemesh", "combinedmesh", "body", "face", "hair", "device", "npc", "destruction",
]

ACTION_GROUPS = ("待机", "战斗", "移动", "剧情", "展示", "其他", "全部")

_SKIN_TOKEN_RE = re.compile(r"^Skin\d+$", re.I)
_INDEX_CACHE: dict[str, tuple[tuple, Any]] = {}


def _agents_index() -> dict[str, Any]:
    sig_a, data_a = load_mapping(GAME_ID, "agents")
    sig_p, data_p = load_mapping(GAME_ID, "protagonists")
    sig = (sig_a, sig_p)
    cached = _INDEX_CACHE.get("agents_and_protagonists")
    if cached is not None and cached[0] == sig:
        return cached[1]

    agents: dict[str, tuple[str, str, str]] = {}
    protagonists: dict[str, tuple[str, str, str]] = {}
    roles: dict[str, tuple[str, str, str]] = {}
    roles_by_lower: dict[str, str] = {}
    role_by_id: dict[str, str] = {}
    role_by_icon: dict[str, str] = {}
    default_idles: dict[str, str] = {}

    def _ingest(raw_dict: dict, target: dict[str, tuple[str, str, str]]) -> None:
        for code, entry in (raw_dict or {}).items():
            if not isinstance(entry, dict):
                continue
            short = str(entry.get("short") or "").strip()
            en = str(entry.get("en") or "").strip()
            full = str(entry.get("full") or short).strip()
            if not short:
                continue
            target[code] = (short, en, full)
            roles[code] = (short, en, full)
            roles_by_lower[code.casefold()] = code
            num_id = str(entry.get("id") or "").strip()
            if num_id:
                role_by_id[num_id] = code
            icon = str(entry.get("icon") or "").strip()
            if icon:
                role_by_icon[icon] = code
            idle_pref = str(entry.get("default_idle") or "").strip()
            if idle_pref:
                default_idles[code.casefold()] = idle_pref

    _ingest(data_a.get("items") or {}, agents)
    _ingest(data_p.get("items") or {}, protagonists)

    aux_aliases: dict[str, tuple[str, ...]] = {}
    for k, v in (data_a.get("aux_aliases") or {}).items():
        if isinstance(v, list):
            aux_aliases[k.casefold()] = tuple(str(x).strip().lower() for x in v if str(x).strip())

    skins: dict[tuple[str, str], str] = {}
    for src in (data_a, data_p):
        for k, v in (src.get("skins") or {}).items():
            if ":" in k and isinstance(v, str) and v.strip():
                rc, sk = k.split(":", 1)
                skins[(rc.strip().casefold(), sk.strip().casefold())] = v.strip()

    skin_suffixes = tuple(str(x).strip() for x in (data_a.get("skin_suffixes") or []) if str(x).strip())
    protagonist_keys = {k.casefold() for k in protagonists}

    idx = {
        "agents": agents,
        "protagonists": protagonists,
        "roles": roles,
        "roles_by_lower": roles_by_lower,
        "role_by_id": role_by_id,
        "role_by_icon": role_by_icon,
        "image_roles": data_a.get("image_roles", {}),
        "default_idles": default_idles,
        "aux_aliases": aux_aliases,
        "skins": skins,
        "forms": data_a.get("forms", {}),
        "motion_bases": data_a.get("motion_bases", {}),
        "idle_bases": {**data_a.get("idle_bases", {}), **data_p.get("idle_bases", {})},
        "layer_names": data_a.get("layer_names", {}),
        "skin_suffixes": skin_suffixes,
        "protagonist_keys": protagonist_keys,
    }
    _INDEX_CACHE["agents_and_protagonists"] = (sig, idx)
    return idx


def _simple_items_index(category: str) -> dict[str, dict[str, Any]]:
    sig, data = load_mapping(GAME_ID, category)
    cached = _INDEX_CACHE.get(category)
    if cached is not None and cached[0] == sig:
        return cached[1]
    raw_items = data.get("items") or {}
    by_lower: dict[str, dict[str, Any]] = {}
    for k, v in raw_items.items():
        if isinstance(v, dict):
            by_lower[str(k).strip().casefold()] = v
        elif isinstance(v, str) and v.strip():
            by_lower[str(k).strip().casefold()] = {"cn": v.strip()}
    _INDEX_CACHE[category] = (sig, by_lower)
    return by_lower


def aux_aliases_for(code: str) -> tuple[str, ...]:
    return _agents_index()["aux_aliases"].get((code or "").casefold(), ())


def canonical_code(code: str) -> str:
    return _agents_index()["roles_by_lower"].get((code or "").casefold(), code or "")


def is_skin_token(token: str) -> bool:
    if not token:
        return False
    lowered = token.casefold()
    if any(s.casefold() == lowered for s in _agents_index()["skin_suffixes"]):
        return True
    return bool(_SKIN_TOKEN_RE.match(token))


def split_role_and_skin(raw_code: str, known_bases=None) -> tuple[str, str]:
    """将带皮肤后缀的代号拆分为 (主角色代号, 皮肤变体)，保护 SilverAnby 等独立角色。"""
    if not raw_code:
        return "", ""
    idx = _agents_index()
    roles_by_lower = idx["roles_by_lower"]
    skin_suffixes = idx["skin_suffixes"]
    lowered = raw_code.casefold()
    if lowered in roles_by_lower:
        return roles_by_lower[lowered], ""

    known_lower = {k.casefold(): k for k in (known_bases or ())}
    if lowered.endswith("000") and len(raw_code) > 3:
        stem_lower = lowered[:-3]
        if stem_lower in roles_by_lower:
            return roles_by_lower[stem_lower], ""
        if stem_lower in known_lower:
            return known_lower[stem_lower], ""

    for suffix in skin_suffixes:
        if len(raw_code) <= len(suffix):
            continue
        if lowered.endswith(suffix.casefold()):
            prefix = raw_code[: len(raw_code) - len(suffix)]
            prefix_lower = prefix.casefold()
            if prefix_lower in roles_by_lower:
                return roles_by_lower[prefix_lower], suffix
            if prefix_lower in known_lower:
                return known_lower[prefix_lower], suffix

    match = re.match(r"^([A-Za-z][A-Za-z0-9]*?)(Skin\d+)$", raw_code, re.I)
    if match:
        prefix, skin = match.groups()
        prefix_lower = prefix.casefold()
        if prefix_lower in roles_by_lower:
            return roles_by_lower[prefix_lower], skin
        if prefix_lower in known_lower:
            return known_lower[prefix_lower], skin

    if known_lower:
        candidates = sorted(known_lower.items(), key=lambda kv: len(kv[0]), reverse=True)
        for base_lower, base_real in candidates:
            if len(base_lower) < 4 or len(lowered) <= len(base_lower):
                continue
            if lowered.startswith(base_lower):
                tail = raw_code[len(base_lower):]
                if tail and tail[0].isupper() and len(tail) >= 3:
                    return base_real, tail

    return raw_code, ""


def is_noise_role(code: str, action_count: int = 0) -> bool:
    if action_count > 0:
        return False
    lowered = (code or "").strip().casefold()
    if not lowered or len(lowered) <= 1:
        return True
    if lowered in NOISE_CODES:
        return True
    return lowered.startswith(("uav", "fx_", "eff_", "vfx_", "prop_", "cam_", "weapon_"))


def is_protagonist(code: str) -> bool:
    return (code or "").casefold() in _agents_index()["protagonist_keys"]


def display_info(code: str) -> tuple[str, str, str, bool]:
    """查询代理人/主角官方名称，返回 (中文短名, 官方英文名, 中文全名, 是否命中官方映射)。"""
    idx = _agents_index()
    roles = idx["roles"]
    base = canonical_code(code)
    if base in roles:
        short_cn, official_en, full_cn = roles[base]
        return short_cn, official_en, full_cn, True

    split_base, _ = split_role_and_skin(code)
    if split_base in roles:
        short_cn, official_en, full_cn = roles[split_base]
        return short_cn, official_en, full_cn, True

    return code, "", code, False


def npc_info(code: str) -> tuple[str, str, bool]:
    """查询独立 NPC 映射表（npcs.json）。"""
    items = _simple_items_index("npcs")
    entry = items.get((code or "").strip().casefold())
    if entry and str(entry.get("cn") or "").strip():
        return str(entry["cn"]).strip(), str(entry.get("en") or code).strip(), True
    npc_base = re.sub("NPC$", "", code, flags=re.I)
    if npc_base != code:
        cn, en, _, known = display_info(npc_base)
        if known:
            return cn, en, True
    for resolve in (bangboo_info, enemy_info):
        cn, en, known = resolve(code)
        if known:
            return cn, en, True
    return code, "", False


def is_scene_prop(code: str) -> bool:
    return _simple_items_index("props").get(code.casefold(), {}).get("source") == "npcs"


def prop_info(code: str, fallback: tuple[str, str, bool]) -> tuple[str, str, bool]:
    entry = _simple_items_index("props").get(code.casefold(), {})
    if entry.get("cn"):
        return entry["cn"], entry.get("en", code), True
    return fallback


def bangboo_info(code: str) -> tuple[str, str, bool]:
    """查询独立邦布映射表（bangboos.json），自动去尾部数字编号（如 Amillion001 -> Amillion）。"""
    items = _simple_items_index("bangboos")
    raw = (code or "").strip()
    entry = items.get(raw.casefold())
    if not entry:
        base = re.sub(r"\d+$", "", raw)
        if base:
            entry = items.get(base.casefold())
    if entry and str(entry.get("cn") or "").strip():
        return str(entry["cn"]).strip(), str(entry.get("en") or raw).strip(), True
    return raw, "", False


def wengine_info(code: str, fallback_title: str = "", fallback_en: str = "") -> tuple[str, str, bool]:
    """查询独立音擎映射表（wengines.json）。"""
    items = _simple_items_index("wengines")
    entry = items.get((code or "").strip().casefold())
    if entry and str(entry.get("cn") or "").strip():
        cn = str(entry["cn"]).strip()
        owner = str(entry.get("owner") or "").strip()
        en = str(entry.get("en") or fallback_en).strip()
        title = f"{cn} · {owner}" if owner else cn
        return title, en, True
    return (fallback_title or code), fallback_en, False


def enemy_info(code: str) -> tuple[str, str, bool]:
    """查询独立敌人映射表（enemies.json）。"""
    items = _simple_items_index("enemies")
    entry = items.get((code or "").strip().casefold())
    if entry and str(entry.get("cn") or "").strip():
        cn = str(entry["cn"]).strip()
        en = str(entry.get("en") or code).strip()
        return cn, en, True
    return code, "", False


def enemy_parent_names(code: str) -> tuple[str, ...]:
    # 仅按完整后缀找一次父族。不递归剥词，也不视为图鉴名命中。
    match = re.fullmatch(r"(.+?)(?:GreyPro|Pro)", code, re.I)
    if not match:
        return ()
    cn, en, known = enemy_info(match[1])
    return (cn, en) if known else ()


def default_idle_override(section: str, code: str) -> str:
    """支持在各自独立映射表（agents/protagonists/npcs/bangboos/enemies.json）中按需设置 default_idle 覆盖默认站姿。"""
    key = (code or "").strip().casefold()
    if not key:
        return ""
    if section in ("enemies", "npcs", "bangboos"):
        entry = _simple_items_index(section).get(key)
        return str(entry.get("default_idle") or "").strip() if isinstance(entry, dict) else ""
    return _agents_index()["default_idles"].get(key, "")


def drive_info(name: str) -> dict:
    return _simple_items_index("drives").get(name.strip().casefold(), {})


_ICON_RE = re.compile(
    r"IconRole(Circle|Select|General|PieceBig|PieceSmall|Piece|Awaken_)?(\d{2,4}|Belle?|Wise)(?:_(.*))?", re.I,
)
_ROLE_ART_RE = re.compile(r"(Mindscape|NameCard|Portrait|RolePortrait)_([A-Za-z0-9]+)(?:_(.*))?", re.I)


def image_category(name: str) -> str:
    low = name.strip().casefold().removeprefix("ui_")
    if low.startswith("mindscape_"):
        return "背景" if "_bg_" in low else "影画"
    if low.endswith("empty") or re.fullmatch(r"iconrolecircle(?:02|03|04|06|07|08|19)", low):
        return "界面"
    if low.startswith(("namecard", "iconrolegeneral")):
        return "名片"
    if re.fullmatch(r"iconrole\d+(?:_\d+)?_gacha(?:_[a-z]+)?", low):
        return "调频图"
    if low.endswith(("_package", "_bundle")):
        return "活动图"
    # 只允许已知的立绘后缀，不能靠 IconRole 前缀或图片尺寸猜测。
    if re.fullmatch(r"iconrole(?:\d{2}|\d{4})(?:_\d+)?(?:_form\d+|_f|_big)?", low):
        return "立绘"
    if low.startswith(("portrait_", "roleportrait_")):
        return "立绘"
    if re.match(r"iconrolepiece(?:small|big)?\d", low):
        return "信物"
    if re.match(r"iconroleawaken_\d", low):
        return "觉醒"
    if re.match(r"(?:iconrole(?:circle|select|twins_?)|roleicon|avataricon)\d", low):
        return "头像"
    if low.startswith(("iconrole", "roleicon", "avataricon")):
        return "界面"
    return "其他"


def image_info(raw_name: str) -> tuple[str, str, bool]:
    name = raw_name.strip()
    group = image_category(name)
    entry = _simple_items_index("images").get(name.casefold(), {})
    if entry.get("cn"):
        return entry["cn"], entry.get("group") or group, True

    clean = re.sub("^UI_", "", name, flags=re.I)
    match = _ICON_RE.fullmatch(clean) or _ROLE_ART_RE.fullmatch(clean)
    if not match:
        return name, group, False
    _, token, _ = match.groups("")
    idx = _agents_index()
    # 图标编号与代理人 ID 是两套编号，保留前导零，不按数值推算。
    if token.isdigit():
        code = idx["role_by_id"].get(token) or idx["role_by_icon"].get(token)
    else:
        code = canonical_code("Belle" if token.lower() == "bell" else token)
    role = idx["roles"].get(code)
    if role:
        return role[0], group, True
    companion = idx["image_roles"].get(token)
    if companion:
        cn, _, known = npc_info(companion)
        if known:
            return cn, group, True
    return name, group, False


def model_scene_info(asset_name: str, is_weapon: bool = False) -> tuple[str, str]:
    if is_weapon:
        return "weapon", "音擎"
    lowered = (asset_name or "").casefold()
    if lowered.endswith("_ui"):
        return "ui", "界面"
    if lowered.endswith("_maincity"):
        return "maincity", "主城"
    if lowered.endswith("_battle"):
        return "combat", "战斗"
    if lowered.endswith("_root"):
        return "root", "根模型"
    suffix = lowered.rsplit("_", 1)[-1]
    labels = {"inlevel": "关卡", "npc": "NPC", "autobattle": "自动战斗", "avatar": "角色"}
    if suffix in labels:
        return suffix, labels[suffix]
    if re.fullmatch(r"lod\d+", suffix):
        return "lod", suffix.upper()
    return "combat", "常规"


def layer_names(code: str) -> dict[str, str]:
    """图层的角色别名和资源表共用名称，同行角色仍使用自己的 NPC 名。"""
    cn, _, _, known = display_info(code)
    if not known:
        return {}
    custom_layers = _agents_index()["layer_names"]
    names = {code.casefold(): custom_layers.get(code.casefold(), cn)}
    for alias in aux_aliases_for(code):
        other = _simple_items_index("npcs").get(alias, {})
        names[alias] = custom_layers.get(alias) or other.get("cn") or cn
    return names


def idle_base_tail(code: str, variant: str, tail: str) -> str:
    return _agents_index()["idle_bases"].get(f"{code}:{variant}:{tail}".casefold(), tail)


def motion_base(role_code: str, variant: str) -> str:
    return _agents_index()["motion_bases"].get(f"{role_code}:{variant}".casefold(), "")


def skin_name(variant: str, role_code: str) -> str:
    return _agents_index()["skins"].get((role_code.casefold(), variant.casefold()), "")


def form_name(variant: str, role_code: str) -> str:
    return _agents_index()["forms"].get(f"{role_code}:{variant}".casefold(), "")


def variant_label(variant: str, role_code: str = "") -> str:
    if not variant or variant.casefold() in ("origin", "default", "original"):
        return "默认外观"
    return skin_name(variant, role_code) or form_name(variant, role_code) or variant


def action_category(name: str) -> str:
    tail = re.split("_ani_", name or "", maxsplit=1, flags=re.I)[-1]
    tail = re.sub(r"^P\d+_", "", tail, flags=re.I)
    namespace = tail.partition("_")[0].casefold()
    words = action_words(tail)
    if namespace == "ui":
        return "展示"
    if namespace == "galgame":
        return "待机" if "idle" in words else "剧情"
    if namespace == "gal" or words & {
        "gacha", "mainpage", "showcase", "charsel", "select", "menu", "signalsearch", "photo",
        "pose", "sit", "lean", "listen", "confront", "confrontation", "detail", "equipment",
    }:
        return "展示"
    if words & {
        "parry", "burst", "finish", "switchin", "switchout", "combat", "qte", "assist", "hitfly",
        "shoot", "charge", "debuff", "reflectbullet", "reflectbullect", "mattk", "countered",
    } or (namespace == "autobattle" and "grab" in words):
        return "战斗"
    if words & {"turnback", "dashing"}:
        return "移动"
    if words & {"happy", "angry", "sad", "shy", "surprised", "perform"} or (
            namespace == "maincity" and words & {"positive", "hesitate"}):
        return "剧情"
    group = basic_action_group(words)
    return "待机" if group == "其他" and "stand" in words else group


def action_label(raw_name: str, role_code: str = "", variant: str = "") -> str:
    return raw_name
