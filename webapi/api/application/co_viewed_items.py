"""商品詳細に表示する、同じセッションで閲覧されやすい機材を選ぶ。"""

from collections.abc import Mapping
from typing import Protocol
from uuid import UUID

from .catalog import ItemNotFound, ItemSummary


class CoViewedItemRepository(Protocol):
    async def find_item_category_code(self, item_id: UUID) -> str | None: ...

    async def list_latest_listed_items_by_category(
        self, category_codes: tuple[str, ...],
    ) -> dict[str, ItemSummary]: ...


class CoViewedItems:
    def __init__(
        self, repository: CoViewedItemRepository, rules: Mapping[str, tuple[str, ...]],
    ):
        self.repository = repository
        self.rules = rules

    async def list_items(self, item_id: UUID) -> list[ItemSummary]:
        category_code = await self.repository.find_item_category_code(item_id)
        if category_code is None:
            raise ItemNotFound

        related_codes = self.rules.get(category_code, ())
        if not related_codes:
            return []

        items = await self.repository.list_latest_listed_items_by_category(related_codes)
        return [items[code] for code in related_codes if code in items][:3]
