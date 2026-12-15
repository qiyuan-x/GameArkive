"""按游戏编号组织光锥卡面、跃迁分层和页签。"""

from games.media import keep_image, media_item
from .metadata import LIGHTCONE_RE, lightcone_data, lightcone_info


def build_lightcones(entries: dict, images: dict) -> list[dict]:
    grouped = {}
    for entry in entries.values():
        name = entry["name"]
        match = LIGHTCONE_RE.fullmatch(name)
        number = match[2]
        grouped.setdefault(number, []).append(entry)

    rows = []
    for number, assets in grouped.items():
        data = lightcone_data(number)
        # 普通道具、活动横幅也使用五位数字。新编号须有命名图层或完整竖版卡面。
        if not data and all(a["name"].isdigit() for a in assets):
            art = assets[0]
            if not (art.get("height", 0) >= 1000 and 0.68 <= art.get("width", 0) / art["height"] <= 0.76):
                keep_image(images, art)
                continue
        parts = []
        for entry in assets:
            name, label, localized = lightcone_info(entry["name"])
            parts.append(media_item(entry, name, label, localized, part_label=label))
        parts.sort(key=lambda item: (
            item["group"] != "卡面", "图标" in item["group"],
            -(item["width"] * item["height"]), item["raw_name"],
        ))
        primary = parts[0]
        rarity = int(data.get("rarity") or 0)
        rows.append({
            **primary, "name": data.get("cn") or primary["name"],
            "number": number, "english_name": data.get("en", ""),
            "group": {5: "五星", 4: "四星", 3: "三星"}.get(rarity, "未定"),
            "rarity": rarity, "path_name": data.get("path", ""), "parts": parts[1:],
        })
    return sorted(rows, key=lambda item: (-item["rarity"], item["number"]))
