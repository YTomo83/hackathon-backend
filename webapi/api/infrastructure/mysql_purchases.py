"""商品行をロックし、購入記録と売却状態を一緒に保存する。"""

import logging
from datetime import UTC, datetime
from uuid import UUID

from sqlalchemy import RowMapping, text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncEngine

from ..application.catalog import ItemNotFound
from ..application.purchases import ItemSold, OwnItem, Purchase, PurchaseUnavailable


logger = logging.getLogger(__name__)


def purchase_from_row(row: RowMapping, item_id: UUID, item: RowMapping) -> Purchase:
    return Purchase(
        id=row["id"],
        item_id=item_id,
        item_title=item["title"],
        price_at_purchase=row["price_at_purchase"],
        purchased_at=row["purchased_at"].replace(tzinfo=UTC),
        shipping_fee_payer=item["shipping_fee_payer"],
    )


class MySQLPurchaseRepository:
    def __init__(self, engine: AsyncEngine):
        self.engine = engine

    async def confirm(self, item_id: UUID, buyer_id: UUID) -> tuple[Purchase, bool]:
        parameters = {"item_id": str(item_id), "buyer_id": str(buyer_id)}
        try:
            async with self.engine.begin() as connection:
                result = await connection.execute(text("""
                    SELECT seller_id, title, price, status, shipping_fee_payer
                    FROM items WHERE id = :item_id FOR UPDATE
                """), parameters)
                item = result.mappings().one_or_none()
                if item is None:
                    raise ItemNotFound
                if item["seller_id"] == parameters["buyer_id"]:
                    raise OwnItem

                if item["status"] == "sold":
                    # 商品ロックを先に取得した後、確定済みの記録を読み取る。
                    result = await connection.execute(text("""
                        SELECT id, price_at_purchase, purchased_at FROM purchases
                        WHERE item_id = :item_id AND buyer_id = :buyer_id
                    """), parameters)
                    purchase = result.mappings().one_or_none()
                    if purchase is None:
                        raise ItemSold
                    return purchase_from_row(purchase, item_id, item), False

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
                return Purchase(
                    id=result.lastrowid,
                    item_id=item_id,
                    item_title=item["title"],
                    price_at_purchase=item["price"],
                    purchased_at=purchased_at,
                    shipping_fee_payer=item["shipping_fee_payer"],
                ), True
        except SQLAlchemyError as error:
            logger.warning("Purchase write unavailable: %s", type(error).__name__)
            raise PurchaseUnavailable from error

    async def find_for_buyer(self, purchase_id: int, buyer_id: UUID) -> Purchase | None:
        try:
            async with self.engine.connect() as connection:
                result = await connection.execute(text("""
                    SELECT p.id, p.item_id, p.price_at_purchase, p.purchased_at,
                           i.title, i.shipping_fee_payer
                    FROM purchases AS p JOIN items AS i ON i.id = p.item_id
                    WHERE p.id = :id AND p.buyer_id = :buyer_id
                """), {"id": purchase_id, "buyer_id": str(buyer_id)})
                row = result.mappings().one_or_none()
                return purchase_from_row(row, UUID(row["item_id"]), row) if row else None
        except SQLAlchemyError as error:
            logger.warning("Purchase read unavailable: %s", type(error).__name__)
            raise PurchaseUnavailable from error
