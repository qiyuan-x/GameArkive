"""动作过滤、外观键和默认待机评分。"""

from __future__ import annotations

import re


IDLE_STRICT_BAD_RE = re.compile(
    r"(?:^|_)(?:floater|ac|facial|blink|weapon|drone|camera|cam|story|afk|ventcrawl|crawl|"
    r"headwind|comfort|sit|sleep|galgame|gal|beach|fishing|surfing|airstate|born|teleport|"
    r"range|shoot|special|speciai|photo|weak|end|start|bs|as|stop|attack|atk|hit|dead|death|"
    r"stun|release|overdrive|charge|debuff)(?:$|_)",
    re.I,
)

IDLE_RELAXED_BAD_RE = re.compile(
    r"(?:^|_)(?:floater|ac|facial|blink|weapon|drone|camera|cam|story|afk|sit|sleep|"
    r"galgame|gal|end|start|bs|as|stop|attack|atk|hit|dead|death|stun|release|overdrive|"
    r"charge|debuff|born|teleport)(?:$|_)",
    re.I,
)

BAD_CLIP_TAIL_RE = re.compile(
    r"(?:^|_)(?:camera|cam|fx|eff|vfx|light|floater|drone|ac|facial|blink|lip|"
    r"shader|mat|timeline|prop|weapon|temp|empty|zero|tpose|apose|bindpose|additive|"
    r"weapontransform|switchweapon)(?:$|_)|(?:looking|standing|touching)pose$",
    re.I,
)
_NON_ASCII_RE = re.compile(r"[^\x00-\x7f]")


def _normalize_variant(variant: str) -> str:
    if not variant or variant.casefold() in ("origin", "default", "original", "000"):
        return ""
    return variant


def _clip_tail(name: str) -> str:
    parts = re.split(r"_ani_", name or "", maxsplit=1, flags=re.I)
    return parts[1] if len(parts) == 2 else (name or "")


def _is_bad_clip(name: str) -> bool:
    if not name or _NON_ASCII_RE.search(name):
        return True
    return bool(BAD_CLIP_TAIL_RE.search(_clip_tail(name)))


def _clip_has_valid_motion(entry: dict) -> bool:
    """利用底层提取的客观动作签名剔除静态参考 Pose（dur<=0.05s / frames<=3）与空动作。"""
    dur = entry.get("duration")
    if dur is None:
        return True
    if float(dur) <= 0.05:
        return False
    if int(entry.get("frames", 0)) <= 3 or int(entry.get("tracks", 0)) <= 0:
        return False
    return True


def _pick_idle_action_id(clips: list[dict], preferred_variant: str = "", explicit_idle: str = "", base_key: str = "") -> str:
    pref_key = _normalize_variant(preferred_variant).casefold()

    def variant(item: dict) -> str:
        return _normalize_variant(item.get("variant", "")).casefold()

    # 只允许当前外观和同骨架的基础动作，不能回退到另一个形态。
    clips = [c for c in clips if variant(c) in (pref_key, base_key)]
    if explicit_idle:
        want = explicit_idle.strip().casefold().replace(" ", "_")
        for item in sorted(clips, key=lambda c: variant(c) != pref_key):
            raw = item["name"].casefold()
            if raw == want or _clip_tail(raw).replace(" ", "_") == want:
                return item["id"]

    def _var_penalty(item: dict) -> int:
        return 0 if variant(item) == pref_key else 1

    best_id = ""
    best_score, best_penalty = 999, 999
    for item in clips:
        tail = _clip_tail(item.get("name") or "").casefold().replace(" ", "_")
        if "idle" not in tail and not re.match(r"^(?:p1_)?stand\d*(?:_loop)?$", tail):
            continue
        if IDLE_STRICT_BAD_RE.search(tail):
            continue
        var_pen = _var_penalty(item)
        if tail == "idle_loop":
            score = 1 + var_pen
        elif tail == "idle":
            score = 2 + var_pen
        elif tail in (
            "base_idle", "normal_idle", "p1_idle_loop", "p1_idle",
            "idle_01", "idle01", "idle_01_loop", "idle01_loop",
            "mc_idle_loop", "maincity_idle_loop", "maincity_idle",
            "mc_stand_idle01_loop", "maincity_stand_idle", "maincity_stand_idle01", "maincity_idle01",
        ):
            score = 3 + var_pen
        elif tail.startswith("idle_loop") or tail.endswith("_idle_loop") or re.match(r"^idle_.*_loop$", tail):
            score = 4 + var_pen
        elif tail.startswith(("mc_stand_idle", "maincity_stand_idle")) or re.match(r"^(?:p1_)?stand0*(?:_loop)?$", tail):
            score = 5 + var_pen
        elif tail.endswith("_idle"):
            score = 6 + var_pen
        else:
            score = 8 + var_pen
        if (score, var_pen) < (best_score, best_penalty):
            best_score, best_penalty = score, var_pen
            best_id = item["id"]

    if best_id:
        return best_id

    for item in clips:
        tail = _clip_tail(item.get("name") or "").casefold().replace(" ", "_")
        if IDLE_RELAXED_BAD_RE.search(tail):
            continue
        var_pen = _var_penalty(item)
        if "idle" in tail and "loop" in tail:
            score = 10 + var_pen
        elif "idle" in tail:
            score = 12 + var_pen
        elif re.match(r"^(?:alert|stand|wait|patrol).*_loop$", tail):
            score = 14 + var_pen
        else:
            continue
        if (score, var_pen) < (best_score, best_penalty):
            best_score, best_penalty = score, var_pen
            best_id = item["id"]

    return best_id
