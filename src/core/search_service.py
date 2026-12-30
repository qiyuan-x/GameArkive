"""栏目筛选与跨库检索。"""

from __future__ import annotations


class SearchService:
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
    def _entity_matches(card: dict, term: str) -> bool:
        return term in " ".join((
            card["name"], card["english_name"], card["full_name"], card["code"],
            *card["model_names"], *card["variants"], *card.get("search_aliases", ()),
        )).casefold()

    @staticmethod
    def _media_matches(item: dict, term: str) -> bool:
        parts = [str(p.get("raw_name") or p.get("name") or "") for p in (item.get("parts") or ())]
        fields = (
            item.get("name", ""), item.get("raw_name", ""), item.get("english_name", ""),
            item.get("subtitle", ""), item.get("number", ""), item.get("path_name", ""),
            *parts,
        )
        return any(term in str(v).casefold() for v in fields if v)

    def section_items(self, section: str | None = None, limit: int | None = None, query: str = "") -> list[dict]:
        with self._lock:
            sec_id = section or self._adapter.default_section_id()
            spec = self._adapter.section_spec(sec_id)
            items = self._sections.get(sec_id, ())
            if spec and spec.view_mode == "media_2d":
                if query:
                    term = query.strip().casefold()
                    return [self._media_card(item) for item in items if self._media_matches(item, term)]
                return [self._media_card(item) for item in items[:limit]]
            if query:
                term = query.strip().casefold()
                cards = (e.card() for e in items)
                return [c for c in cards if self._entity_matches(c, term)]
            return [e.card() for e in items[:limit]]

    def search_indexed(self, query: str, limit_per_section: int = 80) -> list[dict]:
        """跨所有已建索引的游戏库检索 3D 与 2D 条目，直接读取持久化索引表，不触发磁盘扫描。"""
        term = str(query or "").strip().casefold()
        if not term:
            return []
        max_items = max(1, int(limit_per_section))
        with self._lock:
            active = self._active_lib()
            active_id = active["id"] if active else ""
            libs = list(self._configured["libraries"])

            def _search_snapshot(lib_id: str, game_name: str, version: str, adapter, sec_map: dict, thumb_meta: dict) -> list[dict]:
                blocks: list[dict] = []
                for spec in adapter.sections():
                    raw_items = sec_map.get(spec.id, ())
                    if not raw_items:
                        continue
                    matched_cards: list[dict] = []
                    total_hits = 0
                    if spec.view_mode == "media_2d":
                        for item in raw_items:
                            if not self._media_matches(item, term):
                                continue
                            total_hits += 1
                            if len(matched_cards) < max_items:
                                card = self._media_card(item)
                                card["library_id"] = lib_id
                                matched_cards.append(card)
                    else:
                        for entity in raw_items:
                            card = entity.card()
                            if not self._entity_matches(card, term):
                                continue
                            total_hits += 1
                            if len(matched_cards) < max_items:
                                card["library_id"] = lib_id
                                card["_thumb_info"] = self._thumb_info_for_entity(entity, lib_id, thumb_meta, adapter)
                                matched_cards.append(card)
                    if matched_cards:
                        blocks.append({
                            "library_id": lib_id,
                            "game_name": game_name,
                            "adapter": adapter.id,
                            "version": version,
                            "section": spec.to_dict(),
                            "total": total_hits,
                            "items": matched_cards,
                        })
                return blocks

            results: list[dict] = []
            # 当前激活库排在最前，其余已建立索引的库紧随其后
            ordered_libs = sorted(libs, key=lambda x: (0 if x.get("id") == active_id else 1))
            for lib in ordered_libs:
                lib_id = lib.get("id") or ""
                if not lib.get("path"):
                    continue
                if lib_id == active_id and self._catalog is not None:
                    version = self._catalog.get("version", "") or lib.get("version", "")
                    results.extend(_search_snapshot(
                        lib_id, lib.get("name") or self._adapter.name, version,
                        self._adapter, self._sections, self._thumb_meta,
                    ))
                    continue
                if not lib.get("catalog"):
                    continue
                native, adapter, snap = self._load_snapshot(lib)
                if not native:
                    continue
                tmeta = self._load_thumb_meta(lib_id)
                version = native.get("version", "") or lib.get("version", "")
                results.extend(_search_snapshot(
                    lib_id, lib.get("name") or adapter.name, version,
                    adapter, snap.sections, tmeta,
                ))
            return results
