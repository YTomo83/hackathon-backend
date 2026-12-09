"""本人のフォロー状態とフォロー先の一覧API。"""

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Request, Response
from fastapi.exceptions import RequestValidationError
from pydantic import AwareDatetime, BaseModel, ConfigDict

from ..application.catalog import CatalogUnavailable, ItemCursor
from ..application.follows import FollowedUser, FollowedUserCursor, Follows, FollowsUnavailable, OwnFollow
from ..application.users import UserNotFound
from .catalog import ItemsResponse
from .cursors import (
    CursorQuery, InvalidCursor, PageLimit, decode_cursor_payload, encode_cursor_payload, valid_cursor_timestamp,
)
from .errors import ErrorResponse, error_response
from .users import AuthenticatedRoute, CurrentUser, unauthenticated_response


class FollowRoute(AuthenticatedRoute):
    def get_route_handler(self):
        handler = super().get_route_handler()

        async def handle(request: Request):
            try:
                return await handler(request)
            except InvalidCursor:
                return error_response(422, "VALIDATION_ERROR", "同じ一覧で取得したカーソルを指定してください。")
            except RequestValidationError:
                return error_response(422, "VALIDATION_ERROR", "ユーザーIDまたは一覧の指定を確認してください。")
            except OwnFollow:
                return error_response(403, "OWN_FOLLOW", "自分自身はフォローできません。")
            except UserNotFound:
                return error_response(404, "USER_NOT_FOUND", "ユーザーが見つかりません。")
            except (FollowsUnavailable, CatalogUnavailable):
                return error_response(503, "DATABASE_UNAVAILABLE", "フォロー情報を読み込みまたは更新できませんでした。")

        return handle


class FollowStatusResponse(BaseModel):
    following: bool


class FollowingUsersResponse(BaseModel):
    users: list[FollowedUser]
    next_cursor: str | None


class FollowingCursorPayload(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    owner_id: UUID


class UserCursorPayload(FollowingCursorPayload):
    followed_at: AwareDatetime
    user_id: UUID


class ItemCursorPayload(FollowingCursorPayload):
    created_at: AwareDatetime
    item_id: UUID


def get_follows(request: Request) -> Follows:
    return request.app.state.follows


FollowUseCases = Annotated[Follows, Depends(get_follows)]
router = APIRouter(
    prefix="/users/me",
    tags=["following"],
    route_class=FollowRoute,
    responses={401: unauthenticated_response, 422: {"model": ErrorResponse}, 503: {"model": ErrorResponse}},
)


@router.get(
    "/following/{user_id}", response_model=FollowStatusResponse, responses={404: {"model": ErrorResponse}},
    summary="本人が対象ユーザーをフォローしているか確認する",
)
async def get_follow_status(user_id: UUID, user: CurrentUser, follows: FollowUseCases, response: Response):
    following = await follows.is_following(user.id, user_id)
    response.headers["Cache-Control"] = "no-store"
    return {"following": following}


@router.put(
    "/following/{user_id}", status_code=204, responses={403: {"model": ErrorResponse}, 404: {"model": ErrorResponse}},
    summary="対象ユーザーをフォローする",
)
async def follow_user(user_id: UUID, user: CurrentUser, follows: FollowUseCases):
    await follows.follow(user.id, user_id)
    return Response(status_code=204)


@router.delete("/following/{user_id}", status_code=204, summary="対象ユーザーのフォローを解除する")
async def unfollow_user(user_id: UUID, user: CurrentUser, follows: FollowUseCases):
    await follows.unfollow(user.id, user_id)
    return Response(status_code=204)


@router.get("/following", response_model=FollowingUsersResponse, summary="本人がフォローしているユーザーを取得する")
async def list_following_users(
    user: CurrentUser, follows: FollowUseCases, response: Response, limit: PageLimit = 20, cursor: CursorQuery = None,
):
    page_cursor = None
    if cursor is not None:
        payload = decode_cursor_payload(cursor, UserCursorPayload)
        if payload.owner_id != user.id or not valid_cursor_timestamp(payload.followed_at):
            raise InvalidCursor
        page_cursor = FollowedUserCursor(payload.followed_at, payload.user_id)

    users, next_page = await follows.list_users(user.id, limit, page_cursor)
    next_cursor = None
    if next_page is not None:
        next_cursor = encode_cursor_payload(UserCursorPayload(
            owner_id=user.id, followed_at=next_page.followed_at, user_id=next_page.user_id,
        ))
    response.headers["Cache-Control"] = "no-store"
    return {"users": users, "next_cursor": next_cursor}


@router.get("/following-items", response_model=ItemsResponse, summary="フォロー先の販売中の商品を新着順に取得する")
async def list_following_items(
    user: CurrentUser, follows: FollowUseCases, response: Response, limit: PageLimit = 20, cursor: CursorQuery = None,
):
    page_cursor = None
    if cursor is not None:
        payload = decode_cursor_payload(cursor, ItemCursorPayload)
        if payload.owner_id != user.id or not valid_cursor_timestamp(payload.created_at):
            raise InvalidCursor
        page_cursor = ItemCursor(payload.created_at, payload.item_id, None)

    items, next_page = await follows.list_items(user.id, limit, page_cursor)
    next_cursor = None
    if next_page is not None:
        next_cursor = encode_cursor_payload(ItemCursorPayload(
            owner_id=user.id, created_at=next_page.created_at, item_id=next_page.item_id,
        ))
    response.headers["Cache-Control"] = "no-store"
    return {"items": items, "next_cursor": next_cursor}
