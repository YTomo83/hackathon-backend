"""カートをMySQLに保存し、商品情報と合わせて読み取る。"""

import logging
from datetime import UTC
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncEngine

from ..application.cart import CartItem, CartUnavailable
from ..application.catalog import ItemNotFound
from ..application.purchases import ItemSold, OwnItem
from .mysql_catalog import item_summary_from_row


logger = logging.getLogger(__name__)


class MySQLCartRepository:
    def __init__(self, engine: AsyncEngine, image_bucket: str = ""):
        self.engine = engine
        self.image_bucket = image_bucket

    async def list_items(self, user_id: UUID) -> list[CartItem]:
        try:
            async with self.engine.connect() as connection:
                result = await connection.execute(text("""
                    SELECT i.id, i.title, i.category_id, c.code AS category_code,
                           c.name AS category_name, i.price, i.item_condition,
                           i.shipping_fee_payer, i.status, i.created_at, ci.added_at,
                           cover.object_key AS cover_image_key
                    FROM cart_items AS ci
                    JOIN items AS i ON i.id = ci.item_id
                    JOIN categories AS c ON c.id = i.category_id
                    LEFT JOIN item_images AS cover ON cover.item_id = i.id AND cover.`position` = 1
                    WHERE ci.user_id = :user_id
                    ORDER BY ci.added_at DESC, ci.item_id DESC
                """), {"user_id": str(user_id)})
                return [
                    CartItem(item_summary_from_row(row, self.image_bucket), row["added_at"].replace(tzinfo=UTC))
                    for row in result.mappings()
                ]
        except SQLAlchemyError as error:
            logger.warning("Cart read unavailable: %s", type(error).__name__)
            raise CartUnavailable from error

    async def add_item(self, user_id: UUID, item_id: UUID) -> None:
        parameters = {"user_id": str(user_id), "item_id": str(item_id)}
        try:
            async with self.engine.begin() as connection:
                # 購入確定と同じ商品行をロックし、販売状態の確認から追加までを直列化する。
                result = await connection.execute(text("""
                    SELECT seller_id, status FROM items WHERE id = :item_id FOR UPDATE
                """), parameters)
                item = result.mappings().one_or_none()
                if item is None:
                    raise ItemNotFound
                if item["seller_id"] == parameters["user_id"]:
                    raise OwnItem
                if item["status"] == "sold":
                    raise ItemSold

                # 再送では最初に追加した日時を保持する。
                await connection.execute(text("""
                    INSERT INTO cart_items (user_id, item_id, added_at)
                    VALUES (:user_id, :item_id, UTC_TIMESTAMP(6))
                    ON DUPLICATE KEY UPDATE added_at = added_at
                """), parameters)
        except SQLAlchemyError as error:
            logger.warning("Cart add unavailable: %s", type(error).__name__)
            raise CartUnavailable from error

    async def remove_item(self, user_id: UUID, item_id: UUID) -> None:
        try:
            async with self.engine.begin() as connection:
                await connection.execute(text("""
                    DELETE FROM cart_items WHERE user_id = :user_id AND item_id = :item_id
                """), {"user_id": str(user_id), "item_id": str(item_id)})
        except SQLAlchemyError as error:
            logger.warning("Cart removal unavailable: %s", type(error).__name__)
            raise CartUnavailable from error
