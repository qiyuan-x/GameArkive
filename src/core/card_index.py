"""和分组详情同代的轻卡片。媒体路由与栏目行共用数据，不持有动作或完整包表。"""

from __future__ import annotations

import hashlib
import json
import sys
from dataclasses import dataclass
from types import MappingProxyType

from games import get_adapter
from .contracts import read_json, stamp, write_json
from .fs_utils import is_reparse
from .catalog import INDEX_SCHEMA


CARD_SCHEMA = 1
CATALOG_FIELDS = (
    "id", "library_id", "engine", "adapter", "profile", "version", "root",
    "catalog_schema", "scan_schema", "revision", "parent_revision", "previous_revisions", "retained_revisions",
    "built_by", "reader_abi", "supported_formats", "sidecars", "needs_rescan", "legacy_files",
)


def _checksum(payload):
    raw = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode()
    return hashlib.sha256(raw).hexdigest()


def _size(data, seen):
    """按 Python 对象估算驻留量；同一张媒体卡和路由只计一次。"""
    if id(data) in seen:
        return 0
    seen.add(id(data))
    size = sys.getsizeof(data)
    if isinstance(data, dict):
        size += sum(_size(k, seen) + _size(v, seen) for k, v in data.items())
    elif isinstance(data, (list, tuple)):
        size += sum(_size(item, seen) for item in data)
    return size


@dataclass(frozen=True)
class IndexProjection:
    key: tuple
    catalog: dict
    adapter: object
    sections: tuple
    media_by_id: dict
    fingerprints: dict
    nbytes: int

    @classmethod
    def create(cls, key, native, adapter, blocks, media, fingerprints):
        catalog = {k: native[k] for k in CATALOG_FIELDS if k in native}
        blocks = tuple(blocks)
        size = _size((catalog, blocks, media, fingerprints), set()) if key else 0
        return cls(key, MappingProxyType(catalog), adapter, blocks, MappingProxyType(media),
                   MappingProxyType(fingerprints), size)


class CardIndex:
    def _save_card_index(self, path, catalog_file, index_file, native, adapter, snap, salt):
        view = self._build_projection(None, native, adapter, snap.sections, snap.media_by_id)
        payload = {
            "schema_version": CARD_SCHEMA,
            "index_schema": INDEX_SCHEMA,
            "source_stamp": stamp(catalog_file),
            "index_stamp": stamp(index_file),
            "adapter_salt": salt,
            "catalog": dict(view.catalog),
            "sections": [(spec.id, rows) for spec, rows in view.sections],
            "fingerprints": dict(view.fingerprints),
        }
        write_json(path, {**payload, "sha256": _checksum(payload)})

    def _load_card_index(self, lib, key):
        folder = self.bridge.library_catalog_dir(lib["id"])
        path, index = folder / "cards.json", folder / "library_index.json"
        try:
            if is_reparse(path) or is_reparse(index):
                return None
            payload = read_json(path)
            native = payload["catalog"]
            expected = payload.pop("sha256")
            if (payload["schema_version"] != CARD_SCHEMA or payload["index_schema"] != INDEX_SCHEMA
                    or tuple(payload["source_stamp"]) != key[3]
                    or payload["index_stamp"] != stamp(index) or payload["adapter_salt"] != key[-1]
                    or native["library_id"] != lib["id"] or not self._catalog_matches(lib, native)
                    or expected != _checksum(payload)):
                return None
            current = self._current_reader(native)
            if (current.get("reader_abi") != native.get("reader_abi")
                    or current.get("supported_formats") != native.get("supported_formats")):
                return None
            adapter = get_adapter(native["adapter"])
            specs = {spec.id: spec for spec in adapter.sections()}
            blocks, media = [], {}
            for section, rows in payload["sections"]:
                spec = specs[section]
                if spec.view_mode == "media_2d":
                    for _, item, _ in rows:
                        media[item["id"]] = item
                        for part in item.get("parts", ()):
                            media[part["id"]] = part
                blocks.append((spec, tuple(rows)))
            return IndexProjection.create(key, current, adapter, blocks, media, payload["fingerprints"])
        except (OSError, ValueError, KeyError, TypeError, AttributeError, RecursionError):
            # 缺失、损坏或不匹配只回退，检索不修盘。
            return None
