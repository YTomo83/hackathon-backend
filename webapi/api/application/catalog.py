"""カテゴリと商品の閲覧・出品に使うユースケース。"""

import logging
from dataclasses import asdict, dataclass
from datetime import datetime
from typing import Literal, Protocol
from unicodedata import normalize
from uuid import UUID, uuid4

from ..domain.models import Category, Item, ItemCondition, ItemDraft, ItemStatus, ShippingFeePayer
from .pagination import page_from_rows


logger = logging.getLogger(__name__)


class CatalogUnavailable(Exception):
    pass


class ItemCommitUncertain(CatalogUnavailable):
    pass


class ItemStorageUnavailable(Exception):
    pass


class ImageStorageUnavailable(ItemStorageUnavailable):
    pass


class AudioStorageUnavailable(ItemStorageUnavailable):
    pass


class CategoryNotFound(Exception):
    pass


class ItemNotFound(Exception):
    pass


class ItemAccessDenied(Exception):
    pass


@dataclass(frozen=True, slots=True)
class ItemAudio:
    data: bytes
    content_type: Literal["audio/mpeg", "audio/mp4"]

    def object_key(self, item_id: UUID) -> str:
        extension = "mp3" if self.content_type == "audio/mpeg" else "m4a"
        return f"items/{item_id}/audio/{uuid4()}.{extension}"


@dataclass(frozen=True, slots=True)
class ItemAudioChange:
    previous_key: str | None
    audio_url: str | None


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
    audio_url: str | None = None


@dataclass(frozen=True, slots=True)
class ItemCursor:
    created_at: datetime
    item_id: UUID
    category_id: int | None


@dataclass(frozen=True, slots=True)
class ItemPage:
    items: list[ItemSummary]
    next_cursor: ItemCursor | None


class CatalogReadRepository(Protocol):
    async def list_categories(self) -> list[Category]: ...

    async def category_exists(self, category_id: int) -> bool: ...

    async def list_listed_items(
        self, category_id: int | None, limit: int, cursor: ItemCursor | None,
        *, search_terms: tuple[str, ...] = (),
    ) -> list[ItemSummary]: ...

    async def find_item(self, item_id: UUID) -> ItemDetail | None: ...


class ItemPublishRepository(Protocol):
    async def category_exists(self, category_id: int) -> bool: ...

    async def insert_item(
        self, item: Item, image_keys: tuple[str, ...] = (), *, audio_key: str | None = None
    ) -> ItemDetail: ...


class ItemAudioRepository(Protocol):
    async def require_owner(self, item_id: UUID, seller_id: UUID) -> None: ...

    async def set_item_audio(
        self, item_id: UUID, seller_id: UUID, audio_key: str | None
    ) -> ItemAudioChange: ...


class ItemMediaStorage(Protocol):
    async def upload(self, object_key: str, data: bytes) -> None: ...

    async def upload_audio(self, object_key: str, audio: ItemAudio) -> None: ...

    async def delete(self, object_key: str) -> None: ...


async def delete_item_objects(storage: ItemMediaStorage, object_keys: list[str]) -> None:
    for key in object_keys:
        try:
            await storage.delete(key)
        except ItemStorageUnavailable:
            logger.warning("Item file cleanup failed: object_key=%s", key)


def normalize_search_text(text: str) -> str:
    return normalize("NFKC", text).lower()


class BrowseCatalog:
    def __init__(self, repository: CatalogReadRepository):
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

        items, next_cursor = page_from_rows(
            rows, limit, lambda last: ItemCursor(last.created_at, last.id, category_id),
        )
        return ItemPage(items, next_cursor)

    async def get_item(self, item_id: UUID) -> ItemDetail:
        # 売却済みの商品も、IDを指定すれば詳細を閲覧できる。
        detail = await self.repository.find_item(item_id)
        if detail is None:
            raise ItemNotFound
        return detail


class PublishItem:
    def __init__(self, repository: ItemPublishRepository, storage: ItemMediaStorage | None = None):
        self.repository = repository
        self.storage = storage

    async def execute(
        self, seller_id: UUID, draft: ItemDraft, images: tuple[bytes, ...] = (),
        *, audio: ItemAudio | None = None,
    ) -> ItemDetail:
        item = Item(seller_id=seller_id, **asdict(draft))
        if not images and audio is None:
            return await self.repository.insert_item(item)

        storage = self.storage
        if storage is None:
            if audio is not None:
                raise AudioStorageUnavailable
            raise ImageStorageUnavailable
        if not await self.repository.category_exists(item.category_id):
            raise CategoryNotFound

        attempted_keys = []
        audio_key = None
        try:
            for image in images:
                object_key = f"items/{item.id}/{uuid4()}.webp"
                # 書き込み後に応答だけを失う場合に備え、試行したキーも回収対象にする。
                attempted_keys.append(object_key)
                await storage.upload(object_key, image)
            image_keys = tuple(attempted_keys)
            if audio is not None:
                audio_key = audio.object_key(item.id)
                attempted_keys.append(audio_key)
                await storage.upload_audio(audio_key, audio)
            return await self.repository.insert_item(item, image_keys, audio_key=audio_key)
        except ItemCommitUncertain:
            # DBで保存結果を確認できるまで、成立した出品のファイルを消さない。
            logger.warning("Item file cleanup deferred: item_id=%s", item.id)
            raise
        except (ItemStorageUnavailable, CatalogUnavailable, CategoryNotFound):
            await delete_item_objects(storage, attempted_keys)
            raise


class EditItemAudio:
    def __init__(self, repository: ItemAudioRepository, storage: ItemMediaStorage | None):
        self.repository = repository
        self.storage = storage

    async def require_owner(self, item_id: UUID, seller_id: UUID) -> None:
        await self.repository.require_owner(item_id, seller_id)

    async def execute(self, item_id: UUID, seller_id: UUID, audio: ItemAudio | None) -> str | None:
        storage = self.storage
        if storage is None:
            raise AudioStorageUnavailable

        audio_key = None
        try:
            if audio is not None:
                audio_key = audio.object_key(item_id)
                await storage.upload_audio(audio_key, audio)
            change = await self.repository.set_item_audio(item_id, seller_id, audio_key)
        except ItemCommitUncertain:
            logger.warning("Item audio cleanup deferred: item_id=%s", item_id)
            raise
        except (ItemStorageUnavailable, CatalogUnavailable, ItemNotFound, ItemAccessDenied):
            if audio_key is not None:
                await delete_item_objects(storage, [audio_key])
            raise

        if change.previous_key is not None and change.previous_key != audio_key:
            await delete_item_objects(storage, [change.previous_key])
        return change.audio_url
