"""商品をロックし、購入記録・売却状態・カートを一緒に更新する。"""

import logging
from datetime import UTC, datetime
from uuid import UUID

from sqlalchemy import RowMapping, text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncEngine

from ..application.catalog import ItemNotFound
from ..application.purchases import ItemNotInCart, ItemSold, OwnItem, Purchase, PurchaseUnavailable
from .gcs_item_images import public_item_image_url


logger = logging.getLogger(__name__)


def purchase_from_row(row: RowMapping, item_id: UUID, item: RowMapping, image_bucket: str) -> Purchase:
    return Purchase(
        id=row["id"],
        item_id=item_id,
        item_title=item["title"],
        price_at_purchase=row["price_at_purchase"],
        purchased_at=row["purchased_at"].replace(tzinfo=UTC),
        shipping_fee_payer=item["shipping_fee_payer"],
        cover_image_url=public_item_image_url(image_bucket, item["cover_image_key"]),
    )


class MySQLPurchaseRepository:
    def __init__(self, engine: AsyncEngine, image_bucket: str = ""):
        self.engine = engine
        self.image_bucket = image_bucket

    async def confirm(self, item_id: UUID, buyer_id: UUID) -> tuple[Purchase, bool]:
        parameters = {"item_id": str(item_id), "buyer_id": str(buyer_id)}
        try:
            async with self.engine.begin() as connection:
                result = await connection.execute(text("""
                    SELECT i.seller_id, i.title, i.price, i.status, i.shipping_fee_payer,
                           (SELECT object_key FROM item_images WHERE item_id = i.id AND `position` = 1) AS cover_image_key
                    FROM items AS i WHERE i.id = :item_id FOR UPDATE
                """), parameters)
                item = result.mappings().one_or_none()
                if item is None:
                    raise ItemNotFound
                if item["seller_id"] == parameters["buyer_id"]:
                    raise OwnItem

                if item["status"] == "sold":
                    # 購入済みの再送は、カートから削除済みでも同じ結果を返す。
                    result = await connection.execute(text("""
                        SELECT id, price_at_purchase, purchased_at FROM purchases
                        WHERE item_id = :item_id AND buyer_id = :buyer_id
                    """), parameters)
                    purchase = result.mappings().one_or_none()
                    if purchase is None:
                        raise ItemSold
                    return purchase_from_row(purchase, item_id, item, self.image_bucket), False

                # 商品の次にカート行をロックし、確定の途中で取り除かれないようにする。
                cart_entry = await connection.execute(text("""
                    SELECT item_id FROM cart_items
                    WHERE user_id = :buyer_id AND item_id = :item_id FOR UPDATE
                """), parameters)
                if cart_entry.scalar_one_or_none() is None:
                    raise ItemNotInCart

                purchased_at = datetime.now(UTC)
                result = await connection.execute(text("""
                    INSERT INTO purchases (item_id, buyer_id, price_at_purchase, purchased_at)
                    VALUES (:item_id, :buyer_id, :price_at_purchase, :purchased_at)
                """), {
                    **parameters,
                    "price_at_purchase": item["price"],
                    "purchased_at": purchased_at.replace(tzinfo=None),
                })
                await connection.execute(
                    text("UPDATE items SET status = 'sold' WHERE id = :item_id"), parameters
                )
                await connection.execute(text("""
                    DELETE FROM cart_items WHERE user_id = :buyer_id AND item_id = :item_id
                """), parameters)
                return Purchase(
                    id=result.lastrowid,
                    item_id=item_id,
                    item_title=item["title"],
                    price_at_purchase=item["price"],
                    purchased_at=purchased_at,
                    shipping_fee_payer=item["shipping_fee_payer"],
                    cover_image_url=public_item_image_url(self.image_bucket, item["cover_image_key"]),
                ), True
        except SQLAlchemyError as error:
            logger.warning("Purchase write unavailable: %s", type(error).__name__)
            raise PurchaseUnavailable from error

    async def find_for_buyer(self, purchase_id: int, buyer_id: UUID) -> Purchase | None:
        try:
            async with self.engine.connect() as connection:
                result = await connection.execute(text("""
                    SELECT p.id, p.item_id, p.price_at_purchase, p.purchased_at,
                           i.title, i.shipping_fee_payer, cover.object_key AS cover_image_key
                    FROM purchases AS p JOIN items AS i ON i.id = p.item_id
                    LEFT JOIN item_images AS cover ON cover.item_id = i.id AND cover.`position` = 1
                    WHERE p.id = :id AND p.buyer_id = :buyer_id
                """), {"id": purchase_id, "buyer_id": str(buyer_id)})
                row = result.mappings().one_or_none()
                return purchase_from_row(row, UUID(row["item_id"]), row, self.image_bucket) if row else None
        except SQLAlchemyError as error:
            logger.warning("Purchase read unavailable: %s", type(error).__name__)
            raise PurchaseUnavailable from error
