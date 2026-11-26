"""ユーザーと出品商品のドメインモデル。"""

from dataclasses import dataclass, field
from datetime import datetime
from typing import Literal
from uuid import UUID, uuid4


@dataclass(frozen=True, slots=True, kw_only=True)
class User:
    firebase_uid: str
    id: UUID = field(default_factory=uuid4)
    created_at: datetime | None = None


@dataclass(frozen=True, slots=True, kw_only=True)
class Item:
    seller_id: UUID
    category_id: int
    title: str
    description: str
    price: int
    item_condition: Literal["new", "like_new", "good", "fair", "for_parts"]
    ship_from_prefecture_code: int
    shipping_days_max: Literal[2, 4, 7]
    shipping_fee_payer: Literal["seller", "buyer"]
    shipping_method: Literal["small_packet", "parcel", "large_item_delivery", "other"]
    id: UUID = field(default_factory=uuid4)
    status: Literal["listed", "sold"] = "listed"
    created_at: datetime | None = None
