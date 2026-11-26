"""カテゴリ・商品をMySQLから読み取り、出品を保存するアダプター。"""

import logging
from collections.abc import Sequence
from dataclasses import asdict, replace
from datetime import UTC, datetime
from uuid import UUID

from sqlalchemy import RowMapping, text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncEngine

from ..application.catalog import CatalogUnavailable, CategoryNotFound, ItemCursor, ItemDetail, ItemSummary
from ..domain.models import Category, Item


logger = logging.getLogger(__name__)


class MySQLCatalogRepository:
    def __init__(self, engine: AsyncEngine):
        self.engine = engine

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

    async def category_exists(self, category_id: int) -> bool:
        rows = await self._read(
            "SELECT id FROM categories WHERE id = :category_id", {"category_id": category_id}
        )
        return bool(rows)

    async def list_listed_items(
        self, category_id: int | None, limit: int, cursor: ItemCursor | None
    ) -> list[ItemSummary]:
        # SQLに加えるのは固定の条件式だけ。リクエストの値はパラメーターで渡す。
        conditions = ["i.status = 'listed'"]
        parameters: dict[str, object] = {"limit": limit}
        if category_id is not None:
            conditions.append("i.category_id = :category_id")
            parameters["category_id"] = category_id
        if cursor is not None:
            # 一覧の並びと同じ2列で、前ページの最終行より後ろだけを取得する。
            conditions.append("(i.created_at < :created_at OR (i.created_at = :created_at AND i.id < :id))")
            parameters["created_at"] = cursor.created_at.replace(tzinfo=None)
            parameters["id"] = str(cursor.item_id)

        where = " AND ".join(conditions)
        rows = await self._read(f"""
            SELECT i.id, i.title, i.category_id, c.code AS category_code,
                   c.name AS category_name, i.price, i.item_condition,
                   i.shipping_fee_payer, i.status, i.created_at
            FROM items AS i JOIN categories AS c ON c.id = i.category_id
            WHERE {where}
            ORDER BY i.created_at DESC, i.id DESC
            LIMIT :limit
        """, parameters)
        return [
            ItemSummary(
                id=UUID(row["id"]),
                title=row["title"],
                category=Category(row["category_id"], row["category_code"], row["category_name"]),
                price=row["price"],
                item_condition=row["item_condition"],
                shipping_fee_payer=row["shipping_fee_payer"],
                status=row["status"],
                # MySQLのDATETIMEはタイムゾーンを持たないため、保存時のUTCを明示する。
                created_at=row["created_at"].replace(tzinfo=UTC),
            )
            for row in rows
        ]

    async def find_item(self, item_id: UUID) -> ItemDetail | None:
        rows = await self._read("""
            SELECT i.id, i.seller_id, i.category_id, c.code AS category_code,
                   c.name AS category_name, i.title, i.description, i.price,
                   i.item_condition, i.ship_from_prefecture_code, i.shipping_days_max,
                   i.shipping_fee_payer, i.shipping_method, i.status, i.created_at
            FROM items AS i JOIN categories AS c ON c.id = i.category_id
            WHERE i.id = :id
        """, {"id": str(item_id)})
        if not rows:
            return None

        row = rows[0]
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
        )

    async def insert_item(self, item: Item) -> ItemDetail:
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
                            id, seller_id, category_id, title, description, price, item_condition,
                            ship_from_prefecture_code, shipping_days_max, shipping_fee_payer,
                            shipping_method, status, created_at
                        ) VALUES (
                            :id, :seller_id, :category_id, :title, :description, :price, :item_condition,
                            :ship_from_prefecture_code, :shipping_days_max, :shipping_fee_payer,
                            :shipping_method, :status, :created_at
                        )
                    """),
                    {
                        **asdict(item),
                        "id": str(item.id),
                        "seller_id": str(item.seller_id),
                        "created_at": created_at.replace(tzinfo=None),
                    },
                )
                return ItemDetail(
                    item=replace(item, created_at=created_at),
                    category=Category(category["id"], category["code"], category["name"]),
                )
        except SQLAlchemyError as error:
            logger.warning("Catalog write unavailable: %s", type(error).__name__)
            raise CatalogUnavailable from error
