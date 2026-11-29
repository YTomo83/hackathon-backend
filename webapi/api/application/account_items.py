"""本人の閲覧・購入・出品一覧と閲覧日時の記録。"""

from dataclasses import dataclass
from datetime import datetime
from typing import Literal, Protocol
from uuid import UUID

from .catalog import ItemSummary


ItemCollection = Literal["history", "purchases", "listings"]


@dataclass(frozen=True, slots=True)
class AccountItemCursor:
    activity_at: datetime
    item_id: UUID
    collection: ItemCollection


@dataclass(frozen=True, slots=True)
class AccountItemPage:
    items: list[ItemSummary]
    next_cursor: AccountItemCursor | None


class AccountItemRepository(Protocol):
    async def list_account_items(
        self, user_id: UUID, collection: ItemCollection, limit: int, cursor: AccountItemCursor | None
    ) -> list[tuple[ItemSummary, datetime]]: ...

    async def record_view(self, user_id: UUID, item_id: UUID) -> None: ...


class AccountItems:
    def __init__(self, repository: AccountItemRepository):
        self.repository = repository

    async def list_items(
        self, user_id: UUID, collection: ItemCollection, limit: int, cursor: AccountItemCursor | None
    ) -> AccountItemPage:
        rows = await self.repository.list_account_items(user_id, collection, limit + 1, cursor)
        next_cursor = None
        if len(rows) > limit:
            last, activity_at = rows[limit - 1]
            next_cursor = AccountItemCursor(activity_at, last.id, collection)
        return AccountItemPage([item for item, _ in rows[:limit]], next_cursor)

    async def record_view(self, user_id: UUID, item_id: UUID) -> None:
        await self.repository.record_view(user_id, item_id)
