"""認証済みユーザーの購入確定と購入結果取得API。"""

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Path, Request, Response
from fastapi.exceptions import RequestValidationError
from pydantic import AwareDatetime, BaseModel

from ..application.catalog import ItemNotFound
from ..application.purchases import (
    ItemNotInCart, ItemSold, OwnItem, Purchase, PurchaseNotFound, Purchases, PurchaseUnavailable,
)
from ..domain.models import ShippingFeePayer
from .errors import ErrorResponse, error_response
from .users import AuthenticatedRoute, CurrentUser, unauthenticated_response


class PurchaseRoute(AuthenticatedRoute):
    def get_route_handler(self):
        handler = super().get_route_handler()

        async def handle(request: Request):
            try:
                return await handler(request)
            except RequestValidationError:
                return error_response(422, "VALIDATION_ERROR", "IDの形式を確認してください。")
            except ItemNotFound:
                return error_response(404, "ITEM_NOT_FOUND", "商品が見つかりません。")
            except OwnItem:
                return error_response(403, "OWN_ITEM", "自分の出品は購入できません。")
            except ItemSold:
                return error_response(409, "ITEM_SOLD", "この商品は売り切れです。")
            except ItemNotInCart:
                return error_response(409, "ITEM_NOT_IN_CART", "商品をカートに追加してから購入してください。")
            except PurchaseNotFound:
                return error_response(404, "PURCHASE_NOT_FOUND", "購入情報が見つかりません。")
            except PurchaseUnavailable:
                return error_response(503, "DATABASE_UNAVAILABLE", "購入情報を保存または取得できません。")

        return handle


class PurchaseResponse(BaseModel):
    id: str
    item_id: UUID
    item_title: str
    price_at_purchase: int
    purchased_at: AwareDatetime
    shipping_fee_payer: ShippingFeePayer
    cover_image_url: str | None = None

    @classmethod
    def from_purchase(cls, purchase: Purchase):
        return cls(
            id=str(purchase.id),
            item_id=purchase.item_id,
            item_title=purchase.item_title,
            price_at_purchase=purchase.price_at_purchase,
            purchased_at=purchase.purchased_at,
            shipping_fee_payer=purchase.shipping_fee_payer,
            cover_image_url=purchase.cover_image_url,
        )


def get_purchases(request: Request) -> Purchases:
    return request.app.state.purchases


router = APIRouter(route_class=PurchaseRoute)
PurchaseUseCases = Annotated[Purchases, Depends(get_purchases)]
# 文字列のまま検証して、符号や小数点付きの表記を受け付けない。
PurchaseId = Annotated[str, Path(pattern=r"^[1-9][0-9]{0,19}$")]
common_responses = {401: unauthenticated_response, 422: {"model": ErrorResponse}, 503: {"model": ErrorResponse}}


@router.post(
    "/items/{item_id}/purchase", status_code=201, response_model=PurchaseResponse,
    responses={**common_responses, 200: {"model": PurchaseResponse}, 403: {"model": ErrorResponse},
               404: {"model": ErrorResponse},
               409: {"model": ErrorResponse, "description": "売り切れ、または本人のカートに商品がない"}},
)
async def confirm_purchase(item_id: UUID, user: CurrentUser, purchases: PurchaseUseCases, response: Response):
    purchase, created = await purchases.confirm(item_id, user.id)
    if not created:
        response.status_code = 200
    response.headers["Cache-Control"] = "no-store"
    return PurchaseResponse.from_purchase(purchase)


@router.get(
    "/purchases/{purchase_id}", response_model=PurchaseResponse,
    responses={**common_responses, 404: {"model": ErrorResponse}},
)
async def get_purchase(purchase_id: PurchaseId, user: CurrentUser, purchases: PurchaseUseCases, response: Response):
    number = int(purchase_id)
    if number > 2**64 - 1:
        return error_response(422, "VALIDATION_ERROR", "IDの形式を確認してください。")
    purchase = await purchases.get(number, user.id)
    response.headers["Cache-Control"] = "no-store"
    return PurchaseResponse.from_purchase(purchase)
