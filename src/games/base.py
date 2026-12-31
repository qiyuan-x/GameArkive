"""可插拔游戏适配器协议：新增游戏只需实现一个 GameAdapter 子类并注册。"""

from __future__ import annotations

import re
import stat
from abc import ABC, abstractmethod
from collections import Counter
from pathlib import Path

from .unity_catalog import business_rows, source_order
from core.fs_utils import is_reparse, safe_entries, safe_subdir, walk_package_files
from core.contracts import AssetEntity, GameDetectResult, LibrarySnapshot, SectionSpec


def game_version(root: Path, data_dir: Path | None) -> str:
    ini = (root.parent if root == data_dir else root) / "config.ini"
    try:
        if not is_reparse(ini):
            with ini.open(encoding="utf-8-sig", errors="replace") as config:
                for line in config:
                    key, _, value = line.strip().partition("=")
                    if key.lower() == "game_version":
                        return value.strip()
    except OSError:
        pass
    return ""


def _chunk_payload(folder: Path, *, nested=False) -> bool:
    # 启动器还会留下零字节占位文件与配套的 LevelDB 目录。
    for entry, info in safe_entries(folder):
        name = entry.name.casefold()
        if stat.S_ISDIR(info.st_mode):
            if not nested and not name.endswith("_db") and _chunk_payload(Path(entry.path), nested=True):
                return True
        elif stat.S_ISREG(info.st_mode) and info.st_size:
            if name in {"current", "lock", "log", "log.old"} or name.startswith("manifest-"):
                continue
            if not name.endswith((".ldb", ".log", ".json", ".ini", ".tmp", ".part")):
                return True
    return False


def _predownload_notice(root: Path) -> str:
    for entry, info in safe_entries(root):
        name = entry.name.casefold()
        if stat.S_ISDIR(info.st_mode):
            found = name == "ldiff" or (name == "chunk" and _chunk_payload(Path(entry.path)))
        else:
            found = stat.S_ISREG(info.st_mode) and (
                name.endswith(".hdiff") or ("_hdiff_" in name and name.endswith(".zip")))
        if found:
            return "检测到未合并的预下载差分包。目前仅读取已合并资源，请待官方启动器更新完成后再刷新。"
    return ""


_AUX_ACTION = re.compile(
    r"_(?:end|start|bs|as|stop|turn(?:left|right)?|hit_[lh]|hitfly|hitshake|temp)(?:$|_)", re.I
)

_ACTION_TOKEN = re.compile(r"[A-Za-z]+")
_CAMEL_BOUNDARY = re.compile(r"(?<=[a-z])(?=[A-Z])|(?<=[A-Z])(?=[A-Z][a-z])")
_BATTLE = {"attack", "atk", "hit", "skill", "counter", "death", "die", "dead", "stun", "revive", "hurt"}
_MOVE = {"walk", "run", "sprint", "dash", "jump", "climb", "turn", "move", "dodge", "evade", "sidestep", "backstep"}
_STORY = {"story", "talk", "talking", "dialog", "dialogue", "emote", "cutscene", "smile", "think", "thinking", "chat"}
_IDLE = {"idle", "standby", "wait", "rest", "relax", "afk"}


def action_words(tail: str) -> set[str]:
    """保留复合词根，同时按编号、分隔符和驼峰边界拆词。"""
    words = set()
    for token in _ACTION_TOKEN.findall(tail):
        words.add(token.casefold())
        parts = [part.casefold() for part in _CAMEL_BOUNDARY.split(token)]
        words.update(parts)
        # SideStepLeft、AirSwitchOut 等复合词族仍需要相邻的两个词根。
        words.update(a + b for a, b in zip(parts, parts[1:]))
    return words


def basic_action_group(words: set[str]) -> str:
    if words & _BATTLE:
        return "战斗"
    if words & _MOVE:
        return "移动"
    if words & _STORY:
        return "剧情"
    if words & _IDLE:
        return "待机"
    return "其他"


def describe_actions(entity: AssetEntity, *, adventure_prefix: str = "") -> None:
    """使用 Ani 命名的适配器共用的动作列表规则。"""
    loops = {key for variant in (entity.showcase or {}).get("by_variant", {}).values()
             for key in variant.get("states", {}).values()}
    names = {key: re.split("_ani_", action["name"], maxsplit=1, flags=re.I)[-1]
             for key, action in entity.actions.items()}
    counts = Counter(n.casefold() for n in names.values())
    for key, action in entity.actions.items():
        short = names[key]
        if counts[short.casefold()] > 1:
            prefix = action.get("variant", "")
            if adventure_prefix and adventure_prefix in action["name"].casefold():
                prefix = "Adv"
            if prefix and not short.casefold().startswith(prefix.casefold() + "_"):
                short = f"{prefix}_{short}"
        action.setdefault("short_name", short)
        if action.get("is_showcase"):
            role = "showcase_transition"
        elif key in loops:
            role = "showcase_loop"
        elif _AUX_ACTION.search(action["name"]):
            role = "aux"
        else:
            role = "common"
        action.setdefault("action_role", role)


class GameAdapter(ABC):
    engine = ""
    id: str = ""
    name: str = ""
    bridge_game_type: str = "Normal"
    executable_names: tuple[str, ...] = ()
    scan_scope_deps: dict[str, tuple[str, ...]] = {}
    preview_diffuse_slots: tuple[str, ...] = ()
    preview_non_diffuse_patterns: tuple[str, ...] = ()
    preview_texture_slots: tuple[str, ...] = ()
    preview_material_properties: tuple[str, ...] = ()
    default_shader: str = "textured"  # "textured" | "toon"
    catalog_salt: str = "v1"

    def preview_material_version(self, model: dict) -> int:
        """仅在材质清单格式变化时按需重建对应的模型预览。"""
        return 0

    def preview_options(self, model: dict) -> dict:
        return {
            "material_version": self.preview_material_version(model),
            "texture_slots": self.preview_texture_slots,
            "material_properties": self.preview_material_properties,
            "diffuse_slots": self.preview_diffuse_slots,
            "non_diffuse_patterns": self.preview_non_diffuse_patterns,
        }

    def entity_detail(self, entity: AssetEntity) -> dict:
        return entity.detail()

    def effective_salt(self) -> str:
        """返回用于持久化分组索引校验的盐值（含映射表文件指纹，映射热更新后自动重建索引）。"""
        return self.catalog_salt

    def data_directory(self, root: Path) -> Path | None:
        """返回已识别的安装数据目录；无标准安装结构时返回 None。"""
        return None

    def predownload_notice(self, root: Path) -> str:
        if root == self.data_directory(root):
            return _predownload_notice(root.parent) or _predownload_notice(root)
        return _predownload_notice(root)

    @abstractmethod
    def detect(self, root: Path) -> GameDetectResult | None:
        """检测给定目录是否匹配本游戏；不匹配返回 None。"""

    @abstractmethod
    def discover_packages(self, root: Path, file_stats: dict | None = None) -> list[Path]:
        """返回需扫描的本地只读资源包路径列表。"""

    @abstractmethod
    def sections(self) -> list[SectionSpec]:
        """返回本游戏的资源板块清单（驱动前端侧栏与扫描范围勾选）。"""

    @abstractmethod
    def build_scan_spec(self, scopes: list[str], game_type: str | None = None) -> dict:
        """生成传给通用 C# Bridge 的规则驱动 ScanSpec JSON。"""

    def build_library(self, catalog: dict) -> LibrarySnapshot:
        """无游戏专属策略时，按标准条目和栏目生成模型及图片视图。"""
        snap = LibrarySnapshot()
        for row in catalog["entries"]:
            spec = self.section_spec(row["scope"])
            if not spec:
                continue
            key, name = row["id"], row["name"]
            item = {k: row[k] for k in ("id", "name", "kind", "content_stamp")}
            item["entry_ref"] = key
            if row["kind"] == "image" and spec.view_mode == "media_2d":
                item.update(group=spec.label, raw_name=name)
                snap.media_by_id[key] = item
            elif row["kind"] == "model" and spec.view_mode == "entity_3d":
                item = AssetEntity(f'{catalog["id"]}:{spec.id}:{key}', spec.id, name, "", name, name,
                                   False, catalog["version"], {key: item}, {}, thumb_key=f"model_{key}")
                snap.entities[item.id] = item
            else:
                continue
            snap.sections.setdefault(spec.id, []).append(item)
        return snap

    def default_section_id(self) -> str:
        secs = self.sections()
        return secs[0].id if secs else "models"

    def section_spec(self, section_id: str) -> SectionSpec | None:
        for sec in self.sections():
            if sec.id == section_id:
                return sec
        return None

    def normalize_scopes(self, scopes: list[str] | None) -> list[str]:
        valid = [s.id for s in self.sections()]
        defaults = [s.id for s in self.sections() if s.default_selected] or valid[:1]
        if not scopes:
            return defaults
        picked = [s for s in valid if s in set(scopes)]
        return picked or defaults

    def scan_scopes_for(self, sections: list[str] | None) -> list[str]:
        valid = [s.id for s in self.sections()]
        selected = set(sections or valid)
        pending = list(selected)
        while pending:
            for dep in self.scan_scope_deps.get(pending.pop(), ()):
                if dep not in selected:
                    selected.add(dep)
                    pending.append(dep)
        scopes = [s for s in valid if s in selected]
        if not scopes:
            raise ValueError("未指定有效的扫描栏目。")
        return scopes

    def accept_scanned_entry(self, name: str, kind: str, scope: str) -> bool:
        return True

    def expand_aux_keys(self, raw_key: str) -> set[str]:
        cleaned = (raw_key or "").strip().lower()
        return {cleaned} if cleaned else set()

    def action_groups(self) -> tuple[str, ...]:
        return ("全部", "待机", "战斗", "移动", "剧情", "其他")

    def classify_texture(self, name: str) -> str:
        """通用贴图后缀，传入小写文件名。已绑定主色的贴图无需推测。"""
        if name.startswith("eff_") or any(tag in name for tag in ("matcap", "valueslut", "ramp")):
            return "effect"
        if "lightmap" in name:
            return "light"
        if "facemap" in name or "expressionmap" in name or name.endswith(("_m.png", "_a.png", "_t.png", "_mask.png")):
            return "mask"
        if name.endswith(("_n.png", "_nm.png", "_nrm.png", "_normal.png")):
            return "normal"
        if name.endswith(("_d.png", "_diff.png", "_diffuse.png", "_albedo.png", "_basecolor.png", "_color.png")):
            return "basecolor"
        return "other"

    def classify_action(self, raw_name: str) -> str:
        tail = re.split(r"_(?:ani|anim|animation)_", raw_name, maxsplit=1, flags=re.I)[-1]
        return basic_action_group(action_words(tail))

    def companion_action(self, entity: AssetEntity, model: dict, entities: dict[str, AssetEntity],
                         code: str, action_name: str) -> tuple[dict, bool] | None:
        """返回同行者的动作及是否需要表情轨。默认不组合同名角色。"""
        return None

    def rebase_bone_for_clip(self, clip_name: str) -> str | None:
        return None


class UnityAdapter(GameAdapter):
    engine = "unity"

    @staticmethod
    def ordered_entries(catalog: dict) -> list[dict]:
        entries = (e for e in business_rows(catalog) if e.get("mesh_status") != "empty")
        return sorted(entries, key=source_order)


class BlockGameAdapter(UnityAdapter):
    """标准安装树优先；独立快照只认指定短路径或直属的完整块。"""

    data_name: str
    block_path: str
    block_ext: str

    def data_directory(self, root: Path) -> Path | None:
        if root.name.casefold() == self.data_name.casefold():
            return root if root.is_dir() and not is_reparse(root) else None
        return safe_subdir(root, self.data_name)

    def _snapshot_folder(self, root: Path) -> Path | None:
        for folder in (safe_subdir(root, self.block_path), root):
            if folder is None:
                continue
            for entry, info in safe_entries(folder):
                if stat.S_ISREG(info.st_mode) and info.st_size and entry.name.lower().endswith(self.block_ext):
                    return folder
        return None

    def detect(self, root: Path) -> GameDetectResult | None:
        data = self.data_directory(root)
        if data is None and not self._snapshot_folder(root):
            return None
        base = root.parent if root == data else root
        version = game_version(root, data) if data else ""
        if not version and not (data and any((base / exe).is_file() for exe in self.executable_names)):
            version = "独立快照"
        return GameDetectResult(self.id, self.name, self.bridge_game_type, root, version)

    def snapshot_packages(self, root: Path, file_stats: dict | None) -> list[Path]:
        folder = self._snapshot_folder(root)
        if not folder:
            raise ValueError(f"未找到 {self.name} 的完整资源包，请选择安装目录或独立快照。")
        return walk_package_files(folder, {self.block_ext}, 1, file_stats, recursive=False)
