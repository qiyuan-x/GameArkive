"""同行者、独立形态的动作选择。"""

from core.contracts import AssetEntity


def _tail(name: str) -> str:
    return (name or "").strip().casefold().split("_ani_", 1)[-1]


def attach_default_tracks(clips: list[dict]) -> None:
    """在去重前将默认外观的独立服饰轨交给原动作。输入已按来源和轨道数择优排序。"""
    layers = {}
    for clip in clips:
        if clip.get("core_bones") != 0 or not clip.get("duration") or not clip.get("frames"):
            continue
        prefix, marker, tail = clip["name"].casefold().partition("_default_ani_")
        if marker and tail:
            key = (prefix + "_ani_" + tail, clip["duration"], clip["frames"])
            layers.setdefault(key, clip)
    if not layers:
        return

    for clip in clips:
        if int(clip.get("core_bones") or 0) <= 0:
            continue
        # 保留完整前缀（包括 Origin 和体型）。不把同名待机、另一套外观或完整动作当作附加层。
        key = (clip["name"].casefold(), clip.get("duration"), clip.get("frames"))
        layer = layers.get(key)
        if layer:
            clip["extra_clips"] = [{k: layer[k] for k in ("source", "cab", "path_id", "offset") if k in layer}]


def companion_action(entity: AssetEntity, model: dict, entities: dict[str, AssetEntity],
                     code: str, action_name: str) -> tuple[dict, bool] | None:
    code = (code or "").strip().casefold()
    if not code or entity.code.casefold() == code:
        return None

    # 机甲可能是同一角色的独立形态，而非另一条角色记录。
    outfit = next((m for m in entity.models.values() if m.get("motion_base")
                   and m["motion_base"] == m["variant_key"]
                   and entity.code.casefold() + m["variant_key"] == code), None)
    if outfit:
        companion = entity
    else:
        companion = next((e for e in entities.values() if not e.sample and e.code.casefold() == code), None)
        if not companion:
            return None
        outfit = next((m for m in companion.models.values() if not m.get("is_scene_alt")
                       and m.get("variant_key") == model.get("variant_key", "")), {})

    variant = outfit.get("variant_key", "")
    base = outfit.get("motion_base", "")
    tail = _tail(action_name)
    expressions = tail.removeprefix("p1_").removeprefix("p2_").startswith("ui_")
    actions = companion.actions
    matches = [a for a in actions.values() if tail and (a.get("variant_key") or "") in (base, variant)
               and _tail(a.get("name", "")) == tail]
    if matches:
        best = min(matches, key=lambda a: (
            (a.get("variant_key") or "") != variant,
            a.get("core_bones") is not None and int(a.get("core_bones") or 0) == 0,
            -int(a.get("tracks") or 0),
        ))
        return best, expressions
    # 展示动作缺少对应轨道时，不能在原点叠加战斗待机。
    if expressions:
        return None
    idle = actions.get(outfit.get("idle_action_id", companion.idle_action_id))
    return (idle, False) if idle else None
