"""カテゴリ・商品をMySQLから読み取り、出品を保存するアダプター。"""

import logging
from collections.abc import Iterable, Sequence
from dataclasses import asdict, replace
from datetime import UTC, datetime
from uuid import UUID

from sqlalchemy import RowMapping, text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncEngine

from ..application.account_items import AccountItemCursor, ItemCollection
from ..application.catalog import (
    CatalogUnavailable, CategoryNotFound, ItemAccessDenied, ItemAudioChange, ItemCommitUncertain, ItemCursor,
    ItemDetail, ItemNotFound, ItemSummary, normalize_search_text,
)
from ..domain.models import Category, Item
from .gcs_item_images import public_item_image_url, public_item_object_url


logger = logging.getLogger(__name__)


def item_summary_from_row(row: RowMapping, image_bucket: str) -> ItemSummary:
    return ItemSummary(
        id=UUID(row["id"]),
        title=row["title"],
        category=Category(row["category_id"], row["category_code"], row["category_name"]),
        price=row["price"],
        item_condition=row["item_condition"],
        shipping_fee_payer=row["shipping_fee_payer"],
        status=row["status"],
        # MySQLのDATETIMEはタイムゾーンを持たないため、保存時のUTCを明示する。
        created_at=row["created_at"].replace(tzinfo=UTC),
        cover_image_url=public_item_image_url(image_bucket, row["cover_image_key"]),
    )


class MySQLCatalogRepository:
    def __init__(self, engine: AsyncEngine, image_bucket: str = ""):
        self.engine = engine
        self.image_bucket = image_bucket

    async def _read(
        self, statement: str, parameters: dict[str, object] | None = None
    ) -> Sequence[RowMapping]:
        try:
            async with self.engine.connect() as connection:
                result = await connection.execute(text(statement), parameters)
                return result.mappings().all()
        except SQLAlchemyError as error:
            logger.warning("Catalog storage unavailable: %s", type(error).__name__)
            raise CatalogUnavailable from error

    async def list_categories(self) -> list[Category]:
        rows = await self._read("SELECT id, code, name FROM categories ORDER BY id ASC")
        return [Category(row["id"], row["code"], row["name"]) for row in rows]

    async def list_categories_with_listings(self) -> list[Category]:
        rows = await self._read("""
            SELECT c.id, c.code, c.name
            FROM categories AS c
            WHERE EXISTS (
                SELECT 1 FROM items AS i WHERE i.category_id = c.id AND i.status = 'listed'
            )
        """)
        return [Category(row["id"], row["code"], row["name"]) for row in rows]

    async def recent_viewed_category_codes(self, user_id: UUID, limit: int) -> list[str]:
        rows = await self._read("""
            SELECT c.code
            FROM item_views AS v
            JOIN items AS i ON i.id = v.item_id
            JOIN categories AS c ON c.id = i.category_id
            WHERE v.user_id = :user_id
            ORDER BY v.viewed_at DESC, v.item_id DESC
            LIMIT :limit
        """, {"user_id": str(user_id), "limit": limit})
        return [row["code"] for row in reversed(rows)]

    async def category_exists(self, category_id: int) -> bool:
        rows = await self._read(
            "SELECT id FROM categories WHERE id = :category_id", {"category_id": category_id}
        )
        return bool(rows)

    async def find_item_category_code(self, item_id: UUID) -> str | None:
        rows = await self._read("""
            SELECT c.code
            FROM items AS i JOIN categories AS c ON c.id = i.category_id
            WHERE i.id = :item_id
        """, {"item_id": str(item_id)})
        return rows[0]["code"] if rows else None

    async def list_latest_listed_items_by_category(
        self, category_codes: tuple[str, ...],
    ) -> dict[str, ItemSummary]:
        if not category_codes:
            return {}

        parameters = {f"category_code_{index}": code for index, code in enumerate(category_codes)}
        placeholders = ", ".join(f":{key}" for key in parameters)
        # カテゴリごとに出品中の最新1点を選んでから、カードに使う写真を結合する。
        rows = await self._read(f"""
            WITH ranked_items AS (
                SELECT i.id,
                       ROW_NUMBER() OVER (
                           PARTITION BY i.category_id ORDER BY i.created_at DESC, i.id DESC
                       ) AS item_rank
                FROM items AS i JOIN categories AS c ON c.id = i.category_id
                WHERE i.status = 'listed' AND c.code IN ({placeholders})
            )
            SELECT i.id, i.title, i.category_id, c.code AS category_code,
                   c.name AS category_name, i.price, i.item_condition,
                   i.shipping_fee_payer, i.status, i.created_at, cover.object_key AS cover_image_key
            FROM ranked_items AS ranked
            JOIN items AS i ON i.id = ranked.id
            JOIN categories AS c ON c.id = i.category_id
            LEFT JOIN item_images AS cover ON cover.item_id = i.id AND cover.`position` = 1
            WHERE ranked.item_rank = 1
        """, parameters)
        return {row["category_code"]: item_summary_from_row(row, self.image_bucket) for row in rows}

    async def list_listed_items(
        self, category_id: int | None, limit: int, cursor: ItemCursor | None,
        *, search_terms: tuple[str, ...] = (), followed_by: UUID | None = None,
    ) -> list[ItemSummary]:
        # SQLに加えるのは固定の条件式だけ。リクエストの値はパラメーターで渡す。
        conditions = ["i.status = 'listed'"]
        parameters: dict[str, object] = {"limit": limit}
        if category_id is not None:
            conditions.append("i.category_id = :category_id")
            parameters["category_id"] = category_id
        if followed_by is not None:
            conditions.append("""EXISTS (
                SELECT 1 FROM user_follows AS f
                WHERE f.follower_id = :follower_id AND f.followee_id = i.seller_id
            )""")
            parameters["follower_id"] = str(followed_by)
        if cursor is not None:
            # 一覧の並びと同じ2列で、前ページの最終行より後ろだけを取得する。
            conditions.append("(i.created_at < :created_at OR (i.created_at = :created_at AND i.id < :id))")
            parameters["created_at"] = cursor.created_at.replace(tzinfo=None)
            parameters["id"] = str(cursor.item_id)

        for index, term in enumerate(search_terms):
            key = f"search_term_{index}"
            # 正規化後の文字列を、そのまま部分一致で比較する。
            needle = f"CAST(:{key} AS BINARY)"
            conditions.append(f"(LOCATE({needle}, i.search_title) > 0 OR LOCATE({needle}, c.search_name) > 0)")
            parameters[key] = term

        where = " AND ".join(conditions)
        rows = await self._read(f"""
            SELECT i.id, i.title, i.category_id, c.code AS category_code,
                   c.name AS category_name, i.price, i.item_condition,
                   i.shipping_fee_payer, i.status, i.created_at, cover.object_key AS cover_image_key
            FROM items AS i JOIN categories AS c ON c.id = i.category_id
            LEFT JOIN item_images AS cover ON cover.item_id = i.id AND cover.`position` = 1
            WHERE {where}
            ORDER BY i.created_at DESC, i.id DESC
            LIMIT :limit
        """, parameters)
        return [item_summary_from_row(row, self.image_bucket) for row in rows]

    async def list_account_items(
        self, user_id: UUID, collection: ItemCollection, limit: int, cursor: AccountItemCursor | None
    ) -> list[tuple[ItemSummary, datetime]]:
        # 差し込むSQLの断片は一覧種別ごとの固定値。利用者とカーソルはバインドする。
        price = "i.price"
        match collection:
            case "history":
                join = "JOIN item_views AS v ON v.item_id = i.id"
                owner, activity_at, item_id = "v.user_id", "v.viewed_at", "v.item_id"
            case "purchases":
                join = "JOIN purchases AS p ON p.item_id = i.id"
                owner, activity_at, item_id = "p.buyer_id", "p.purchased_at", "p.item_id"
                price = "p.price_at_purchase"
            case "listings":
                join = ""
                owner, activity_at, item_id = "i.seller_id", "i.created_at", "i.id"

        conditions = [f"{owner} = :user_id"]
        parameters: dict[str, object] = {"user_id": str(user_id), "limit": limit}
        if cursor is not None:
            conditions.append(f"({activity_at} < :at OR ({activity_at} = :at AND {item_id} < :item_id))")
            parameters["at"] = cursor.activity_at.replace(tzinfo=None)
            parameters["item_id"] = str(cursor.item_id)
        where = " AND ".join(conditions)

        rows = await self._read(f"""
            SELECT i.id, i.title, i.category_id, c.code AS category_code, c.name AS category_name,
                   {price} AS price, i.item_condition, i.shipping_fee_payer, i.status, i.created_at,
                   {activity_at} AS activity_at, cover.object_key AS cover_image_key
            FROM items AS i {join} JOIN categories AS c ON c.id = i.category_id
            LEFT JOIN item_images AS cover ON cover.item_id = i.id AND cover.`position` = 1
            WHERE {where}
            ORDER BY {activity_at} DESC, {item_id} DESC
            LIMIT :limit
        """, parameters)
        return [(item_summary_from_row(row, self.image_bucket), row["activity_at"].replace(tzinfo=UTC)) for row in rows]

    async def record_view(self, user_id: UUID, item_id: UUID) -> None:
        parameters = {"user_id": str(user_id), "item_id": str(item_id)}
        try:
            async with self.engine.begin() as connection:
                result = await connection.execute(
                    text("SELECT id FROM items WHERE id = :item_id FOR SHARE"), parameters,
                )
                if result.scalar_one_or_none() is None:
                    raise ItemNotFound
                await connection.execute(text("""
                    INSERT INTO item_views (user_id, item_id, viewed_at)
                    VALUES (:user_id, :item_id, UTC_TIMESTAMP(6))
                    ON DUPLICATE KEY UPDATE viewed_at = GREATEST(viewed_at, UTC_TIMESTAMP(6))
                """), parameters)
        except SQLAlchemyError as error:
            logger.warning("Item view storage unavailable: %s", type(error).__name__)
            raise CatalogUnavailable from error

    async def find_item(self, item_id: UUID) -> ItemDetail | None:
        rows = await self._read("""
            SELECT i.id, i.seller_id, seller.nickname AS seller_nickname, i.category_id, c.code AS category_code,
                   c.name AS category_name, i.title, i.description, i.price,
                   i.item_condition, i.ship_from_prefecture_code, i.shipping_days_max,
                   i.shipping_fee_payer, i.shipping_method, i.status, i.created_at,
                   photo.object_key, photo.`position` AS photo_position, i.audio_object_key
            FROM items AS i JOIN categories AS c ON c.id = i.category_id
            LEFT JOIN users AS seller ON seller.id = i.seller_id
            LEFT JOIN item_images AS photo ON photo.item_id = i.id
            WHERE i.id = :id
            ORDER BY photo.`position`
        """, {"id": str(item_id)})
        if not rows:
            return None

        row = rows[0]
        cover_key = row["object_key"] if row["photo_position"] == 1 else None
        return ItemDetail(
            item=Item(
                id=UUID(row["id"]),
                seller_id=UUID(row["seller_id"]),
                category_id=row["category_id"],
                title=row["title"],
                description=row["description"],
                price=row["price"],
                item_condition=row["item_condition"],
                ship_from_prefecture_code=row["ship_from_prefecture_code"],
                shipping_days_max=row["shipping_days_max"],
                shipping_fee_payer=row["shipping_fee_payer"],
                shipping_method=row["shipping_method"],
                status=row["status"],
                created_at=row["created_at"].replace(tzinfo=UTC),
            ),
            category=Category(row["category_id"], row["category_code"], row["category_name"]),
            image_urls=self._image_urls(photo["object_key"] for photo in rows),
            cover_image_url=public_item_image_url(self.image_bucket, cover_key),
            seller_nickname=row["seller_nickname"],
            audio_url=public_item_object_url(self.image_bucket, row["audio_object_key"]),
        )

    def _image_urls(self, object_keys: Iterable[str | None]) -> tuple[str, ...]:
        return tuple(url for key in object_keys if (url := public_item_image_url(self.image_bucket, key)) is not None)

    async def insert_item(
        self, item: Item, image_keys: tuple[str, ...] = (), *, audio_key: str | None = None
    ) -> ItemDetail:
        detail = None
        try:
            async with self.engine.begin() as connection:
                # 商品を保存するまで、選択されたカテゴリの削除や変更を防ぐ。
                result = await connection.execute(
                    text("SELECT id, code, name FROM categories WHERE id = :category_id FOR SHARE"),
                    {"category_id": item.category_id},
                )
                category = result.mappings().one_or_none()
                if category is None:
                    raise CategoryNotFound

                created_at = datetime.now(UTC)
                await connection.execute(
                    text("""
                        INSERT INTO items (
                            id, seller_id, category_id, title, search_title, description, price, item_condition,
                            ship_from_prefecture_code, shipping_days_max, shipping_fee_payer,
                            shipping_method, status, created_at, audio_object_key
                        ) VALUES (
                            :id, :seller_id, :category_id, :title, :search_title, :description, :price, :item_condition,
                            :ship_from_prefecture_code, :shipping_days_max, :shipping_fee_payer,
                            :shipping_method, :status, :created_at, :audio_key
                        )
                    """),
                    {
                        **asdict(item),
                        "id": str(item.id),
                        "seller_id": str(item.seller_id),
                        "search_title": normalize_search_text(item.title),
                        "created_at": created_at.replace(tzinfo=None),
                        "audio_key": audio_key,
                    },
                )
                if image_keys:
                    await connection.execute(text("""
                        INSERT INTO item_images (item_id, `position`, object_key, created_at)
                        VALUES (:item_id, :position, :object_key, :created_at)
                    """), [
                        {
                            "item_id": str(item.id),
                            "position": position,
                            "object_key": object_key,
                            "created_at": created_at.replace(tzinfo=None),
                        }
                        for position, object_key in enumerate(image_keys, start=1)
                    ])
                image_urls = self._image_urls(image_keys)
                detail = ItemDetail(
                    item=replace(item, created_at=created_at),
                    category=Category(category["id"], category["code"], category["name"]),
                    image_urls=image_urls,
                    cover_image_url=image_urls[0] if image_urls else None,
                    audio_url=public_item_object_url(self.image_bucket, audio_key),
                )
            return detail
        except SQLAlchemyError as error:
            logger.warning("Catalog write unavailable: %s", type(error).__name__)
            if (image_keys or audio_key is not None) and detail is not None:
                # COMMITの応答を失った場合、別接続のロック読み取りで元の処理の確定を待つ。
                try:
                    rows = await self._read(
                        "SELECT id FROM items WHERE id = :id FOR SHARE", {"id": str(item.id)}
                    )
                except CatalogUnavailable as read_error:
                    raise ItemCommitUncertain from read_error
                if rows:
                    return detail
            raise CatalogUnavailable from error

    async def require_owner(self, item_id: UUID, seller_id: UUID) -> None:
        rows = await self._read("SELECT seller_id FROM items WHERE id = :id", {"id": str(item_id)})
        self._check_owner(rows[0] if rows else None, seller_id)

    @staticmethod
    def _check_owner(row: RowMapping | None, seller_id: UUID) -> None:
        if row is None:
            raise ItemNotFound
        if UUID(row["seller_id"]) != seller_id:
            raise ItemAccessDenied

    async def set_item_audio(
        self, item_id: UUID, seller_id: UUID, audio_key: str | None
    ) -> ItemAudioChange:
        parameters = {"id": str(item_id)}
        change = None
        try:
            async with self.engine.begin() as connection:
                result = await connection.execute(text("""
                    SELECT seller_id, audio_object_key FROM items WHERE id = :id FOR UPDATE
                """), parameters)
                row = result.mappings().one_or_none()
                self._check_owner(row, seller_id)
                previous_key = row["audio_object_key"]
                if previous_key != audio_key:
                    await connection.execute(text("""
                        UPDATE items SET audio_object_key = :audio_key WHERE id = :id
                    """), {**parameters, "audio_key": audio_key})
                change = ItemAudioChange(previous_key, public_item_object_url(self.image_bucket, audio_key))
            return change
        except SQLAlchemyError as error:
            logger.warning("Item audio write unavailable: %s", type(error).__name__)
            if change is not None:
                # ロックした再照会で、コミット応答を失った場合の保存結果を確認する。
                try:
                    rows = await self._read(
                        "SELECT audio_object_key FROM items WHERE id = :id FOR SHARE", parameters,
                    )
                except CatalogUnavailable as read_error:
                    raise ItemCommitUncertain from read_error
                if rows and rows[0]["audio_object_key"] == audio_key:
                    return change
            raise CatalogUnavailable from error
