"""两个适配器共用的本地图像选择和索引。"""


def keep_image(images: dict, entry: dict) -> None:
    """同名时优先可直接导出的纹理，再比较像素数；同规格保留适配器的来源优先级。"""
    def rank(row):
        return row["kind"] == "Texture2D", (row.get("width") or 0) * (row.get("height") or 0)

    key = entry["name"].strip().casefold()
    if key not in images or rank(entry) > rank(images[key]):
        images[key] = entry


def media_item(entry: dict, name: str, group: str, localized: bool, **details) -> dict:
    return {
        "id": entry["id"], "name": name, "raw_name": entry["name"],
        "group": group, "localized": localized, "kind": entry["kind"],
        "source": entry["source"], "path_id": entry["path_id"], "cab": entry.get("cab", ""),
        "offset": int(entry.get("offset", -1)),
        "width": entry.get("width", 0), "height": entry.get("height", 0),
        **details,
    }


def index_images(sections: dict, entries: dict, spec, describe) -> None:
    order = {group: i for i, group in enumerate(spec.media_groups)}
    rows = sections[spec.id]
    for entry in entries.values():
        rows.append(media_item(entry, *describe(entry["name"])))
    rows.sort(key=lambda row: (order.get(row["group"], len(order)), not row["localized"], row["name"].casefold()))
