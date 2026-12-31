"""《崩坏：星穹铁道》（HSR）独立栏目映射查询与分类规则：5 栏严格对应 5 份 mappings/*.json，支持 data/mappings/hsr/*.json 热更新覆盖。"""

from __future__ import annotations

import re
from typing import Any

from games.base import action_words, basic_action_group
from games.mapping_store import load_mapping


GAME_ID = "hsr"

NOISE_CODES = {
    "avatar", "npc", "monster", "weapon", "model", "chara", "body", "face", "hair",
    "head", "hand", "eye", "eyes", "mouth", "shadow", "outline", "effect", "fx",
    "vfx", "camera", "light", "root", "bone", "bip", "common", "shared", "default",
    "dummy", "empty", "temp", "test", "mask", "prop", "props", "ui", "scene",
    "lady", "maid", "girl", "boy", "lad", "male", "miss", "man", "kid", "child",
    "old", "muscleman", "normal", "special", "full", "decoration", "servant",
    "w0", "w1", "w2", "w3", "w4", "w5", "w6",
}

ACTION_GROUPS = ("待机", "战斗", "秘技/终结技", "移动", "剧情", "展示", "其他", "全部")

_INDEX_CACHE: dict[str, tuple[tuple, Any]] = {}


def _char_index() -> dict[str, Any]:
    sig, data = load_mapping(GAME_ID, "characters")
    cached = _INDEX_CACHE.get("characters")
    if cached is not None and cached[0] == sig:
        return cached[1]

    roles: dict[str, tuple[str, str, str]] = {}
    roles_by_lower: dict[str, str] = {}
    body_types: dict[str, str] = {}
    for code, entry in (data.get("roles") or {}).items():
        if not isinstance(entry, dict):
            continue
        short = str(entry.get("short") or "").strip()
        en = str(entry.get("en") or "").strip()
        full = str(entry.get("full") or short).strip()
        if not short:
            continue
        roles[code] = (short, en, full)
        roles_by_lower[code.casefold()] = code
        bt = str(entry.get("body") or "").strip()
        if bt:
            body_types[code.casefold()] = bt

    aliases: dict[str, str] = {}
    for k, v in (data.get("aliases") or {}).items():
        if isinstance(v, str) and v.strip():
            aliases[k.strip().casefold()] = v.strip()

    variants: dict[tuple[str, str], str] = {}
    for k, v in (data.get("variants") or {}).items():
        if ":" in k and isinstance(v, str) and v.strip():
            rc, var = k.split(":", 1)
            variants[(rc.strip(), var.strip())] = v.strip()

    idx = {
        "roles": roles,
        "roles_by_lower": roles_by_lower,
        "aliases": aliases,
        "variants": variants,
        "skins": data.get("skins", {}),
        "body_types": body_types,
    }
    _INDEX_CACHE["characters"] = (sig, idx)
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


def canonical_code(raw_code: str) -> str:
    cleaned = (raw_code or "").strip("_ ")
    if not cleaned:
        return ""
    idx = _char_index()
    roles_by_lower = idx["roles_by_lower"]
    aliases = idx["aliases"]
    low = cleaned.casefold()
    if low in roles_by_lower:
        return roles_by_lower[low]
    if low in aliases:
        return aliases[low]
    compact = low.replace("_", "")
    if compact in roles_by_lower:
        return roles_by_lower[compact]
    if compact in aliases:
        return aliases[compact]
    return cleaned


def display_info(code: str) -> tuple[str, str, str, bool]:
    idx = _char_index()
    key = canonical_code(code)
    if key in idx["roles"]:
        short, en, full = idx["roles"][key]
        return short, en, full, True
    return key, "", key, False


def role_body_type(code: str) -> str:
    key = canonical_code(code)
    return _char_index()["body_types"].get(key.casefold(), "")


def npc_info(code: str) -> tuple[str, str, bool]:
    items = _simple_items_index("npcs")
    entry = items.get((code or "").strip().casefold())
    if entry and str(entry.get("cn") or "").strip():
        return str(entry["cn"]).strip(), str(entry.get("en") or code).strip(), True
    return code, "", False


def enemy_info(code: str) -> tuple[str, str, bool]:
    items = _simple_items_index("enemies")
    entry = items.get((code or "").strip().casefold())
    if entry and str(entry.get("cn") or "").strip():
        return str(entry["cn"]).strip(), str(entry.get("en") or "").strip(), True
    return code, "", False


LIGHTCONE_RE = re.compile(
    r"(?:(GachaBg|GachaImg|SubTabIcon|TabIcon)_(?:LightCone_)?)?(2[0-4]\d{3})(?:_(Bg|Back|Front|Avatar)(\d*))?", re.I,
)


def enemy_variant(code: str, variant: str) -> str:
    entry = _simple_items_index("enemies").get(code.casefold(), {})
    return entry.get("variants", {}).get(variant or "00", "")


def lightcone_data(number: str) -> dict:
    return _simple_items_index("lightcones").get(number, {})


def lightcone_info(raw_name: str) -> tuple[str, str, bool]:
    name = raw_name.strip()
    match = LIGHTCONE_RE.fullmatch(name)
    if not match:
        return name, "其他", False
    kind, number, tail, index = match.groups("")
    part = {"gachabg": "跃迁背景", "gachaimg": "跃迁立绘", "subtabicon": "页签图标", "tabicon": "图标"}
    layers = {"front": "跃迁前景", "back": "跃迁后景", "bg": "背景图层", "avatar": "跃迁立绘"}
    label = layers.get(tail.casefold()) or part.get(kind.casefold(), "卡面")
    if index:
        label += " " + index
    items = _simple_items_index("lightcones")
    exact = items.get(name.casefold(), {}).get("cn")
    cn = exact or items.get(number, {}).get("cn")
    return cn or name, label, bool(cn)


def relic_info(name: str) -> tuple[str, str, bool]:
    entry = _simple_items_index("relics").get(name.casefold(), {})
    slot = int(name[-1])
    group = "隧洞遗器" if slot <= 4 else "位面饰品"
    return entry.get("cn") or name, group, bool(entry.get("cn"))


def relic_set(name: str) -> str:
    return _simple_items_index("relics").get(name.casefold(), {}).get("set", "")


ROLE_UI_RE = re.compile(r"UI_(?:Avatar_(\d{4})_Grad_\d+|Gacha_(\d{4})_Deco)", re.I)


def image_info(raw_name: str) -> tuple[str, str, bool]:
    name = raw_name.strip()
    group = image_category(name)
    entry = _simple_items_index("images").get(name.casefold(), {})
    if entry.get("cn"):
        return entry["cn"], entry.get("group") or group, True
    match = re.fullmatch(r"(?:GachaImg(?:_Novice|_Standard)?|GachaBg|Card|CardFigure)_(\d{4})(?:_[a-z]+\d*)?", name, re.I)
    role_id = match[1] if match else None
    if not role_id and (ui := ROLE_UI_RE.fullmatch(name)):
        role_id = ui[1] or ui[2]
        group = "界面"
    if role_id:
        _, data = load_mapping(GAME_ID, "images")
        role = data.get("roles", {}).get(role_id)
        if role:
            return role, group, True
    return name, group, False


def form_name(code: str, variant: str) -> str:
    return _char_index()["variants"].get((canonical_code(code), variant), "")


def skin_name(code: str, variant: str) -> str:
    return _char_index()["skins"].get(f"{canonical_code(code)}:{variant}", "")


def variant_label(code: str, variant: str, kind_tag: str = "") -> str:
    key = canonical_code(code)
    var = (variant or "00").strip()
    base = form_name(key, var) or skin_name(key, var)
    if not base:
        base = "默认外观" if var in ("", "00") else var
    if kind_tag == "render":
        return f"{base} · 剧情渲染"
    if kind_tag == "bare":
        return f"{base} · 纯网格"
    return base


def is_noise_code(code: str) -> bool:
    low = (code or "").strip().casefold()
    if not low or low.isdigit():
        return True
    return low in NOISE_CODES


_ADV_POSES = {
    "akimbo", "strikechest", "puthand", "forerake", "worry", "shrug", "covermouth",
    "lookatphone", "watchphone", "useheadphone", "scratchhead", "backhands", "handclap",
    "lookback", "hairflip", "happy", "sad", "angry", "bow", "bye", "praise", "laugh",
}


def action_category(raw_name: str, section: str = "") -> str:
    name = raw_name or ""
    adv = "_adv_ani_" in name.casefold()
    enemy = section == "enemies" or name.casefold().startswith("monster_")
    tail = re.split("_ani_", name, maxsplit=1, flags=re.I)[-1]
    words = action_words(re.sub(r"(?<=[a-zA-Z0-9])(?:AS|BS|Loop)(?=_|$)", "", tail))
    if words & {"ultra", "ultimate", "mazeskill", "technique", "exrank"} or re.search(
            r"(?:^|_)skill03(?!\d)", tail, re.I):
        return "战斗" if enemy else "秘技/终结技"
    group = basic_action_group(words)
    if group == "战斗" or words & {"break", "passive", "battle", "limbo"}:
        return "战斗"
    if words & {"standby", "idleshow", "resting"}:
        return "待机"
    if group != "其他":
        return group
    if words & {"stop", "goback"}:
        return "移动"
    if words & {"ui", "team", "gacha", "lobby", "detail", "photo", "pose"}:
        return "展示"
    if words & {"mazedetect", "mazealert"}:
        return "战斗"
    if words & {"hold", "sit", "nod", "wave"} or (adv and words & _ADV_POSES):
        return "剧情"
    return "其他"


def action_label(raw_name: str) -> str:
    return raw_name


def image_category(raw_name: str) -> str:
    name = raw_name.strip().lower()
    if re.fullmatch(r"gachaimg_\d{4}_avatar", name) or name.startswith(("portrait", "splash")):
        return "立绘"
    if re.fullmatch(r"gachabg_\d{4}|gachaimg_\d{4}_(?:bg|back)\d*", name):
        return "跃迁背景"
    if re.fullmatch(r"gachaimg_\d{4}_front\d*", name):
        return "跃迁前景"
    if name.startswith(("avataricon", "ui_avatar")):
        return "头像"
    if name.startswith(("card_", "cardpic_", "cardfigure_")):
        return "卡片"
    if name.startswith(("gacha", "card", "ui_")):
        return "界面"
    return "其他"
