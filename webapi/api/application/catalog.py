"""カテゴリと商品の閲覧・出品に使うユースケース。"""

import logging
from dataclasses import asdict, dataclass
from datetime import datetime
from typing import Protocol
from unicodedata import normalize
from uuid import UUID, uuid4

from ..domain.models import Category, Item, ItemCondition, ItemDraft, ItemStatus, ShippingFeePayer


logger = logging.getLogger(__name__)


class CatalogUnavailable(Exception):
    pass


class ItemCommitUncertain(CatalogUnavailable):
    pass


class ImageStorageUnavailable(Exception):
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
    cover_image_url: str | None = None


@dataclass(frozen=True, slots=True)
class ItemDetail:
    item: Item
    category: Category
    image_urls: tuple[str, ...] = ()
    cover_image_url: str | None = None
    seller_nickname: str | None = None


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
        self, category_id: int | None, limit: int, cursor: ItemCursor | None,
        *, search_terms: tuple[str, ...] = (),
    ) -> list[ItemSummary]: ...

    async def find_item(self, item_id: UUID) -> ItemDetail | None: ...

    async def insert_item(self, item: Item, image_keys: tuple[str, ...] = ()) -> ItemDetail: ...


class ItemImageStorage(Protocol):
    async def upload(self, object_key: str, data: bytes) -> None: ...

    async def delete(self, object_key: str) -> None: ...


def normalize_search_text(text: str) -> str:
    return normalize("NFKC", text).lower()


class BrowseCatalog:
    def __init__(self, repository: CatalogRepository):
        self.repository = repository

    async def list_categories(self) -> list[Category]:
        return await self.repository.list_categories()

    async def list_items(
        self, category_id: int | None, limit: int, cursor: ItemCursor | None,
        *, search_terms: tuple[str, ...] = (),
    ) -> ItemPage:
        # 1件多く取得して、次のページがあるかを判定する。
        rows = await self.repository.list_listed_items(category_id, limit + 1, cursor, search_terms=search_terms)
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
    def __init__(self, repository: CatalogRepository, image_storage: ItemImageStorage | None = None):
        self.repository = repository
        self.image_storage = image_storage

    async def execute(
        self, seller_id: UUID, draft: ItemDraft, images: tuple[bytes, ...] = ()
    ) -> ItemDetail:
        item = Item(seller_id=seller_id, **asdict(draft))
        if not images:
            return await self.repository.insert_item(item)

        storage = self.image_storage
        if storage is None:
            raise ImageStorageUnavailable
        if not await self.repository.category_exists(item.category_id):
            raise CategoryNotFound

        attempted_keys = []
        try:
            for image in images:
                object_key = f"items/{item.id}/{uuid4()}.webp"
                # 書き込み後に応答だけを失う場合に備え、試行したキーも回収対象にする。
                attempted_keys.append(object_key)
                await storage.upload(object_key, image)
            return await self.repository.insert_item(item, tuple(attempted_keys))
        except ItemCommitUncertain:
            # DBで保存結果を確認できるまで、成立した出品の画像を消さない。
            logger.warning("Item image cleanup deferred: item_id=%s", item.id)
            raise
        except (ImageStorageUnavailable, CatalogUnavailable, CategoryNotFound):
            for object_key in attempted_keys:
                try:
                    await storage.delete(object_key)
                except ImageStorageUnavailable:
                    logger.warning("Item image cleanup failed: object_key=%s", object_key)
            raise
