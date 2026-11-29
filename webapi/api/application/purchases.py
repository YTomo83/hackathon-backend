"""購入の確定と、購入者本人による結果の取得。"""

from dataclasses import dataclass
from datetime import datetime
from typing import Protocol
from uuid import UUID

from ..domain.models import ShippingFeePayer


class OwnItem(Exception):
    pass


class ItemSold(Exception):
    pass


class ItemNotInCart(Exception):
    pass


class PurchaseNotFound(Exception):
    pass


class PurchaseUnavailable(Exception):
    pass


@dataclass(frozen=True, slots=True)
class Purchase:
    id: int
    item_id: UUID
    item_title: str
    price_at_purchase: int
    purchased_at: datetime
    shipping_fee_payer: ShippingFeePayer
    cover_image_url: str | None = None


class PurchaseRepository(Protocol):
    async def confirm(self, item_id: UUID, buyer_id: UUID) -> tuple[Purchase, bool]: ...

    async def find_for_buyer(self, purchase_id: int, buyer_id: UUID) -> Purchase | None: ...


class Purchases:
    def __init__(self, repository: PurchaseRepository):
        self.repository = repository

    async def confirm(self, item_id: UUID, buyer_id: UUID) -> tuple[Purchase, bool]:
        return await self.repository.confirm(item_id, buyer_id)

    async def get(self, purchase_id: int, buyer_id: UUID) -> Purchase:
        purchase = await self.repository.find_for_buyer(purchase_id, buyer_id)
        if purchase is None:
            raise PurchaseNotFound
        return purchase
