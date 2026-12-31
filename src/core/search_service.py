"""栏目筛选与跨库检索。"""

from __future__ import annotations

from copy import deepcopy

from .card_index import CardIndex, IndexProjection


class SearchService(CardIndex):
    PROJECTION_LIMIT = 8
    PROJECTION_BYTES = 32 * 1024**2

    def _remember_projection(self, lid, view, promote):
        # 超预算的顺序检索只临时消费当前库，避免下次反向淘汰整个工作集。
        cache = self._projections
        cache.pop(lid, None)
        if view.nbytes > self.PROJECTION_BYTES:
            return
        total = sum(item.nbytes for item in cache.values()) + view.nbytes
        while len(cache) >= self.PROJECTION_LIMIT or total > self.PROJECTION_BYTES:
            if not promote:
                return
            # 指定库的媒体点查优先于顺扫；尽量保留活动库。
            active = self._configured["active_library"]
            victim = next((key for key in cache if key != active), next(iter(cache)))
            total -= cache.pop(victim).nbytes
        cache[lid] = view

    def _invalidate_projections(self):
        self._generation += 1
        self._projections.clear()

    def _search_libraries(self):
        with self._lock:
            active = self._configured["active_library"]
            libs = [lib for lib in self._configured["libraries"]
                    if lib.get("catalog") or (lib["id"] == active and self._catalog)]
            return self._generation, sorted(libs, key=lambda lib: lib["id"] != active)

    def _projection(self, lib, generation, *, promote=False):
        lid = lib["id"]
        with self._library_io(lid):
            key = self._index_key(lib)
            with self._lock:
                if generation != self._generation:
                    return None
                view = self._projections.get(lid)
                if view and view.key == key:
                    if promote:
                        self._projections.move_to_end(lid)
                    return view
                active = key == self._active_key
                if active:
                    native, adapter = self._catalog, self._adapter
                    sections, media = self._sections, self._media_by_id
            view = None if active else self._load_card_index(lib, key)
            if not active and view is None:
                native, adapter, snap = self._load_snapshot(lib, read_only=True)
                if not native:
                    return None
                sections, media = snap.sections, snap.media_by_id
            if view is None:
                view = self._build_projection(key, native, adapter, sections if lib.get("path") else {}, media)
            if key != self._index_key(lib):
                raise RuntimeError("索引或映射已变化，请重试。")
            with self._lock:
                if generation != self._generation:
                    return None
                self._remember_projection(lid, view, promote)
            return view

    def _build_projection(self, key, native, adapter, sections, media):
        blocks, fingerprints = [], {}
        for spec in adapter.sections():
            rows = []
            for item in sections.get(spec.id, ()):
                if spec.view_mode == "media_2d":
                    rows.append((self._media_text(item), item, None))
                else:
                    card = item.card()
                    rows.append((self._entity_text(card), card, item.thumb_key))
                    if item.thumb_key:
                        fingerprints[item.thumb_key] = self._thumb_fingerprint(item, adapter)
            if rows:
                blocks.append((spec, tuple(rows)))
        return IndexProjection.create(key, native, adapter, blocks, media, fingerprints)

    @staticmethod
    def _media_card(item: dict) -> dict:
        fields = ("id", "name", "group", "kind", "width", "height", "number", "rarity",
                  "path_name", "part_label", "english_name", "subtitle")
        card = {k: item[k] for k in fields if k in item}
        card["raw_name"] = item.get("raw_name", item["name"])
        if item.get("parts"):
            card["parts"] = [SearchService._media_card(p) for p in item["parts"]]
        return card

    @staticmethod
    def _entity_text(card: dict) -> str:
        return " ".join((
            card["name"], card["english_name"], card["full_name"], card["code"],
            *card["model_names"], *card["variants"], *card.get("search_aliases", ()),
        )).casefold()

    @staticmethod
    def _entity_matches(card, term):
        return term in SearchService._entity_text(card)

    @staticmethod
    def _media_text(item: dict) -> str:
        parts = [str(p.get("raw_name") or p.get("name") or "") for p in (item.get("parts") or ())]
        fields = (
            item.get("name", ""), item.get("raw_name", ""), item.get("english_name", ""),
            item.get("subtitle", ""), item.get("number", ""), item.get("path_name", ""),
            *parts,
        )
        return "\0".join(str(v).casefold() for v in fields if v)

    def section_items(self, section: str | None = None, limit: int | None = None, query: str = "") -> list[dict]:
        with self._lock:
            sec_id = section or self._adapter.default_section_id()
            spec = self._adapter.section_spec(sec_id)
            items = self._sections.get(sec_id, ())
        term = query.strip().casefold() if query else ""
        if spec and spec.view_mode == "media_2d":
            if query:
                return [self._media_card(item) for item in items if term in self._media_text(item)]
            return [self._media_card(item) for item in items[:limit]]
        if query:
            cards = (e.card() for e in items)
            return [c for c in cards if self._entity_matches(c, term)]
        return [e.card() for e in items[:limit]]

    def search_indexed(self, query: str, limit_per_section: int = 80) -> list[dict]:
        """跨所有已建索引的游戏库检索 3D 与 2D 条目，直接读取持久化索引表，不触发磁盘扫描。"""
        term = str(query or "").strip().casefold()
        if not term:
            return []
        max_items = max(1, int(limit_per_section))
        generation, libs = self._search_libraries()
        results = []
        for lib in libs:
            view = self._projection(lib, generation)
            if not view:
                continue
            lid = lib["id"]
            thumb_meta = None
            for spec, rows in view.sections:
                items, total = [], 0
                for text, summary, thumb_key in rows:
                    if term not in text:
                        continue
                    total += 1
                    if len(items) >= max_items:
                        continue
                    card = deepcopy(summary) if thumb_key is not None else self._media_card(summary)
                    card["library_id"] = lid
                    if thumb_key is not None:
                        if thumb_meta is None:
                            thumb_meta = self._load_thumb_meta(lid)
                            folder = self._active_thumbs_dir(lid)
                        card["_thumb_info"] = self._thumb_record(
                            folder, thumb_key, thumb_meta.get(thumb_key), view.fingerprints.get(thumb_key))
                    items.append(card)
                if items:
                    results.append({
                        "library_id": lid, "game_name": lib.get("name") or view.adapter.name,
                        "adapter": view.adapter.id, "version": view.catalog.get("version") or lib.get("version", ""),
                        "section": spec.to_dict(), "total": total, "items": items,
                    })
        with self._lock:
            return results if generation == self._generation else []
