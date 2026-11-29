"""ユーザーと出品商品のドメインモデル。"""

from dataclasses import dataclass, field
from datetime import datetime
from typing import Literal
from uuid import UUID, uuid4


ItemCondition = Literal["new", "like_new", "good", "fair", "for_parts"]
ShippingDaysMax = Literal[2, 4, 7]
ShippingFeePayer = Literal["seller", "buyer"]
ShippingMethod = Literal["small_packet", "parcel", "large_item_delivery", "other"]
ItemStatus = Literal["listed", "sold"]
MAX_CATEGORY_ID = 2**32 - 1  # categories.id は MySQL の INT UNSIGNED。
MAX_ITEM_PRICE = 2**32 - 1  # items.price は MySQL の INT UNSIGNED。


@dataclass(frozen=True, slots=True, kw_only=True)
class User:
    firebase_uid: str
    id: UUID = field(default_factory=uuid4)
    created_at: datetime | None = None
    nickname: str | None = None
    bio: str | None = None


@dataclass(frozen=True, slots=True)
class Category:
    id: int
    code: str
    name: str


@dataclass(frozen=True, slots=True, kw_only=True)
class ItemDraft:
    category_id: int
    title: str
    description: str
    price: int
    item_condition: ItemCondition
    ship_from_prefecture_code: int
    shipping_days_max: ShippingDaysMax
    shipping_fee_payer: ShippingFeePayer
    shipping_method: ShippingMethod


@dataclass(frozen=True, slots=True, kw_only=True)
class Item(ItemDraft):
    seller_id: UUID
    id: UUID = field(default_factory=uuid4)
    status: ItemStatus = "listed"
    created_at: datetime | None = None
