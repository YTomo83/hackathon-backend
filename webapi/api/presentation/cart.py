"""認証済みユーザーのカートAPI。"""

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Request, Response
from fastapi.exceptions import RequestValidationError
from pydantic import AwareDatetime, BaseModel, ConfigDict

from ..application.cart import Cart, CartItem, CartUnavailable
from ..application.catalog import ItemNotFound
from ..application.purchases import ItemSold, OwnItem
from .catalog import ItemSummaryResponse
from .errors import ErrorResponse, error_response
from .users import AuthenticatedRoute, CurrentUser, unauthenticated_response


class CartRoute(AuthenticatedRoute):
    def get_route_handler(self):
        handler = super().get_route_handler()

        async def handle(request: Request):
            try:
                return await handler(request)
            except RequestValidationError:
                return error_response(422, "VALIDATION_ERROR", "商品IDを確認してください。")
            except ItemNotFound:
                return error_response(404, "ITEM_NOT_FOUND", "商品が見つかりません。")
            except OwnItem:
                return error_response(403, "OWN_ITEM", "自分の出品はカートに追加できません。")
            except ItemSold:
                return error_response(409, "ITEM_SOLD", "この商品は売り切れです。")
            except CartUnavailable:
                return error_response(503, "DATABASE_UNAVAILABLE", "カートを読み込みまたは更新できませんでした。")

        return handle


class CartItemResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    item: ItemSummaryResponse
    added_at: AwareDatetime


class CartResponse(BaseModel):
    items: list[CartItemResponse]


def get_cart(request: Request) -> Cart:
    return request.app.state.cart


CartUseCases = Annotated[Cart, Depends(get_cart)]
router = APIRouter(
    prefix="/cart",
    tags=["cart"],
    route_class=CartRoute,
    responses={401: unauthenticated_response, 503: {"model": ErrorResponse}},
)


@router.get("", response_model=CartResponse, summary="本人のカートを追加日時の新しい順に取得する")
async def list_cart_items(user: CurrentUser, cart: CartUseCases, response: Response) -> dict[str, list[CartItem]]:
    items = await cart.list_items(user.id)
    response.headers["Cache-Control"] = "no-store"
    return {"items": items}


@router.put(
    "/items/{item_id}", status_code=204, summary="本人のカートに商品を追加する",
    responses={code: {"model": ErrorResponse} for code in (403, 404, 409, 422)},
)
async def add_cart_item(item_id: UUID, user: CurrentUser, cart: CartUseCases) -> Response:
    await cart.add_item(user.id, item_id)
    return Response(status_code=204)


@router.delete(
    "/items/{item_id}", status_code=204, summary="本人のカートから商品を削除する",
    responses={422: {"model": ErrorResponse}},
)
async def remove_cart_item(item_id: UUID, user: CurrentUser, cart: CartUseCases) -> Response:
    await cart.remove_item(user.id, item_id)
    return Response(status_code=204)
