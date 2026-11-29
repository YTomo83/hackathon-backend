"""マイページの本人限定一覧と閲覧履歴API。"""

from dataclasses import asdict
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Request, Response
from fastapi.exceptions import RequestValidationError
from pydantic import AwareDatetime, BaseModel, ConfigDict

from ..application.account_items import AccountItemCursor, AccountItems, ItemCollection
from ..application.catalog import CatalogUnavailable, ItemNotFound
from .catalog import ItemsResponse
from .cursors import (
    CursorQuery, InvalidCursor, PageLimit, decode_cursor_payload, encode_cursor_payload, valid_cursor_timestamp,
)
from .errors import ErrorResponse, error_response
from .users import AuthenticatedRoute, CurrentUser, unauthenticated_response


class AccountCursorPayload(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    activity_at: AwareDatetime
    item_id: UUID
    collection: ItemCollection


class AccountItemRoute(AuthenticatedRoute):
    def get_route_handler(self):
        handler = super().get_route_handler()

        async def handle(request: Request):
            try:
                return await handler(request)
            except InvalidCursor:
                return error_response(422, "VALIDATION_ERROR", "同じ一覧で取得したカーソルを指定してください。")
            except RequestValidationError:
                return error_response(422, "VALIDATION_ERROR", "一覧の指定または商品IDを確認してください。")
            except ItemNotFound:
                return error_response(404, "ITEM_NOT_FOUND", "商品が見つかりません。")
            except CatalogUnavailable:
                message = "閲覧履歴を保存できませんでした。" if request.method == "POST" else "商品一覧を取得できませんでした。"
                return error_response(503, "DATABASE_UNAVAILABLE", message)

        return handle


def get_account_items(request: Request) -> AccountItems:
    return request.app.state.account_items


AccountItemsUseCases = Annotated[AccountItems, Depends(get_account_items)]
router = APIRouter(
    prefix="/users/me",
    tags=["account items"],
    route_class=AccountItemRoute,
    responses={401: unauthenticated_response, 422: {"model": ErrorResponse}, 503: {"model": ErrorResponse}},
)


@router.get(
    "/items/{collection}", response_model=ItemsResponse,
    summary="本人の閲覧履歴・購入記録・出品を新しい順に取得する",
)
async def list_account_items(
    collection: ItemCollection, user: CurrentUser, account_items: AccountItemsUseCases, response: Response,
    limit: PageLimit = 20, cursor: CursorQuery = None,
):
    page_cursor = None
    if cursor is not None:
        payload = decode_cursor_payload(cursor, AccountCursorPayload)
        if payload.collection != collection or not valid_cursor_timestamp(payload.activity_at):
            raise InvalidCursor
        page_cursor = AccountItemCursor(payload.activity_at, payload.item_id, payload.collection)

    page = await account_items.list_items(user.id, collection, limit, page_cursor)
    next_cursor = None
    if page.next_cursor is not None:
        next_cursor = encode_cursor_payload(AccountCursorPayload(**asdict(page.next_cursor)))
    response.headers["Cache-Control"] = "no-store"
    return {"items": page.items, "next_cursor": next_cursor}


@router.post(
    "/item-views/{item_id}", status_code=204, responses={404: {"model": ErrorResponse}},
    summary="本人が商品を最後に閲覧した日時を記録する",
)
async def record_item_view(item_id: UUID, user: CurrentUser, account_items: AccountItemsUseCases):
    await account_items.record_view(user.id, item_id)
    return Response(status_code=204)
