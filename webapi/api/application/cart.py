"""本人のカートを読み取り、商品を追加・削除する。"""

from dataclasses import dataclass
from datetime import datetime
from typing import Protocol
from uuid import UUID

from .catalog import ItemSummary


class CartUnavailable(Exception):
    pass


@dataclass(frozen=True, slots=True)
class CartItem:
    item: ItemSummary
    added_at: datetime


class CartRepository(Protocol):
    async def list_items(self, user_id: UUID) -> list[CartItem]: ...

    async def add_item(self, user_id: UUID, item_id: UUID) -> None: ...

    async def remove_item(self, user_id: UUID, item_id: UUID) -> None: ...


class Cart:
    def __init__(self, repository: CartRepository):
        self.repository = repository

    async def list_items(self, user_id: UUID) -> list[CartItem]:
        return await self.repository.list_items(user_id)

    async def add_item(self, user_id: UUID, item_id: UUID) -> None:
        await self.repository.add_item(user_id, item_id)

    async def remove_item(self, user_id: UUID, item_id: UUID) -> None:
        await self.repository.remove_item(user_id, item_id)
