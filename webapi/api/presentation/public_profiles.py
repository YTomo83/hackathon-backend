"""出品者の公開プロフィールと出品一覧。"""

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.routing import APIRoute
from pydantic import AwareDatetime, BaseModel, ConfigDict

from ..application.account_items import AccountItemCursor
from ..application.catalog import CatalogUnavailable
from ..application.users import GetPublicProfile, PublicProfile, UserNotFound, UserRepositoryUnavailable
from .account_items import AccountItemsUseCases
from .catalog import ItemsResponse
from .cursors import (
    CursorQuery, InvalidCursor, PageLimit, decode_cursor_payload, encode_cursor_payload, valid_cursor_timestamp,
)
from .errors import ErrorResponse, error_response


class ListingCursorPayload(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    seller_id: UUID
    created_at: AwareDatetime
    item_id: UUID


class PublicProfileRoute(APIRoute):
    def get_route_handler(self):
        handler = super().get_route_handler()

        async def handle(request: Request):
            try:
                return await handler(request)
            except InvalidCursor:
                return error_response(422, "VALIDATION_ERROR", "同じ出品者の一覧で取得したカーソルを指定してください。")
            except RequestValidationError:
                return error_response(422, "VALIDATION_ERROR", "ユーザーIDまたは一覧の指定を確認してください。")
            except UserNotFound:
                return error_response(404, "USER_NOT_FOUND", "ユーザーが見つかりません。")
            except UserRepositoryUnavailable:
                return error_response(503, "DATABASE_UNAVAILABLE", "プロフィールを取得できませんでした。")
            except CatalogUnavailable:
                return error_response(503, "DATABASE_UNAVAILABLE", "出品一覧を取得できませんでした。")

        return handle


def get_public_profile_use_case(request: Request) -> GetPublicProfile:
    return request.app.state.get_public_profile


PublicProfileUseCase = Annotated[GetPublicProfile, Depends(get_public_profile_use_case)]
router = APIRouter(
    prefix="/users",
    tags=["public profiles"],
    route_class=PublicProfileRoute,
    responses={404: {"model": ErrorResponse}, 422: {"model": ErrorResponse}, 503: {"model": ErrorResponse}},
)


@router.get("/{user_id}", response_model=PublicProfile, summary="公開プロフィールを取得する")
async def get_public_profile(user_id: UUID, profiles: PublicProfileUseCase, response: Response):
    profile = await profiles.execute(user_id)
    response.headers["Cache-Control"] = "no-store"
    return profile


@router.get("/{user_id}/listings", response_model=ItemsResponse, summary="出品者の商品を新しい順に取得する")
async def list_public_listings(
    user_id: UUID, profiles: PublicProfileUseCase, account_items: AccountItemsUseCases, response: Response,
    limit: PageLimit = 20, cursor: CursorQuery = None,
):
    page_cursor = None
    if cursor is not None:
        payload = decode_cursor_payload(cursor, ListingCursorPayload)
        if payload.seller_id != user_id or not valid_cursor_timestamp(payload.created_at):
            raise InvalidCursor
        page_cursor = AccountItemCursor(payload.created_at, payload.item_id, "listings")

    await profiles.execute(user_id)
    page = await account_items.list_items(user_id, "listings", limit, page_cursor)
    next_cursor = None
    if page.next_cursor is not None:
        next_cursor = encode_cursor_payload(ListingCursorPayload(
            seller_id=user_id, created_at=page.next_cursor.activity_at, item_id=page.next_cursor.item_id,
        ))
    response.headers["Cache-Control"] = "no-store"
    return {"items": page.items, "next_cursor": next_cursor}
