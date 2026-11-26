"""カテゴリと商品の閲覧・出品に使うユースケース。"""

from dataclasses import asdict, dataclass
from datetime import datetime
from typing import Protocol
from uuid import UUID

from ..domain.models import Category, Item, ItemCondition, ItemDraft, ItemStatus, ShippingFeePayer


class CatalogUnavailable(Exception):
    pass


class CategoryNotFound(Exception):
    pass


class ItemNotFound(Exception):
    pass


@dataclass(frozen=True, slots=True)
class ItemSummary:
    id: UUID
    title: str
    category: Category
    price: int
    item_condition: ItemCondition
    shipping_fee_payer: ShippingFeePayer
    status: ItemStatus
    created_at: datetime


@dataclass(frozen=True, slots=True)
class ItemDetail:
    item: Item
    category: Category


@dataclass(frozen=True, slots=True)
class ItemCursor:
    created_at: datetime
    item_id: UUID
    category_id: int | None


@dataclass(frozen=True, slots=True)
class ItemPage:
    items: list[ItemSummary]
    next_cursor: ItemCursor | None


class CatalogRepository(Protocol):
    async def list_categories(self) -> list[Category]: ...

    async def category_exists(self, category_id: int) -> bool: ...

    async def list_listed_items(
        self, category_id: int | None, limit: int, cursor: ItemCursor | None
    ) -> list[ItemSummary]: ...

    async def find_item(self, item_id: UUID) -> ItemDetail | None: ...

    async def insert_item(self, item: Item) -> ItemDetail: ...


class BrowseCatalog:
    def __init__(self, repository: CatalogRepository):
        self.repository = repository

    async def list_categories(self) -> list[Category]:
        return await self.repository.list_categories()

    async def list_items(
        self, category_id: int | None, limit: int, cursor: ItemCursor | None
    ) -> ItemPage:
        # 1件多く取得して、次のページがあるかを判定する。
        rows = await self.repository.list_listed_items(category_id, limit + 1, cursor)
        # 商品が空の場合だけ、存在しないカテゴリと出品0件のカテゴリを区別する。
        if not rows and category_id is not None:
            if not await self.repository.category_exists(category_id):
                raise CategoryNotFound

        items = rows[:limit]
        next_cursor = None
        if len(rows) > limit:
            last = items[-1]
            next_cursor = ItemCursor(last.created_at, last.id, category_id)
        return ItemPage(items, next_cursor)

    async def get_item(self, item_id: UUID) -> ItemDetail:
        # 売却済みの商品も、IDを指定すれば詳細を閲覧できる。
        detail = await self.repository.find_item(item_id)
        if detail is None:
            raise ItemNotFound
        return detail


class PublishItem:
    def __init__(self, repository: CatalogRepository):
        self.repository = repository

    async def execute(self, seller_id: UUID, draft: ItemDraft) -> ItemDetail:
        item = Item(seller_id=seller_id, **asdict(draft))
        return await self.repository.insert_item(item)
