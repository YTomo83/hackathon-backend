"""カテゴリ・商品の公開閲覧と認証付きの出品API。"""

from base64 import b64decode, urlsafe_b64encode
from binascii import Error as Base64Error
from dataclasses import asdict
from datetime import timedelta
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Query, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic import AwareDatetime, BaseModel, BeforeValidator, ConfigDict, Field, ValidationError

from ..application.catalog import (
    BrowseCatalog,
    CatalogUnavailable,
    CategoryNotFound,
    ItemCursor,
    ItemDetail,
    ItemNotFound,
    PublishItem,
)
from ..domain.models import (
    MAX_CATEGORY_ID,
    MAX_ITEM_PRICE,
    Category,
    ItemCondition,
    ItemDraft,
    ItemStatus,
    ShippingDaysMax,
    ShippingFeePayer,
    ShippingMethod,
)
from .errors import ErrorField, ErrorResponse, error_response
from .users import AuthenticatedRoute, CurrentUser, unauthenticated_response


class InvalidCursor(Exception):
    pass


class CursorPayload(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    created_at: AwareDatetime
    item_id: UUID
    category_id: Annotated[int, Field(ge=1, le=MAX_CATEGORY_ID)] | None


def encode_cursor(cursor: ItemCursor | None) -> str | None:
    if cursor is None:
        return None
    payload = CursorPayload(**asdict(cursor))
    # URLに載せられる形式にする。Reactは文字列をそのまま次のリクエストに渡す。
    return urlsafe_b64encode(payload.model_dump_json().encode()).decode().rstrip("=")


def decode_cursor(token: str, category_id: int | None) -> ItemCursor:
    try:
        padded_token = token + "=" * (-len(token) % 4)
        payload = CursorPayload.model_validate_json(
            b64decode(padded_token, altchars=b"-_", validate=True)
        )
    except (Base64Error, ValidationError) as error:
        raise InvalidCursor from error

    # MySQLのDATETIMEで扱えるUTCの日時と、同じカテゴリ条件だけを受け付ける。
    if (
        payload.created_at.year < 1000
        or payload.created_at.utcoffset() != timedelta(0)
        or payload.category_id != category_id
    ):
        raise InvalidCursor
    return ItemCursor(payload.created_at, payload.item_id, payload.category_id)


class CategoriesResponse(BaseModel):
    categories: list[Category]


class ItemSummaryResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    title: str
    category: Category
    price: int
    item_condition: ItemCondition
    shipping_fee_payer: ShippingFeePayer
    status: ItemStatus
    created_at: AwareDatetime


class ItemsResponse(BaseModel):
    items: list[ItemSummaryResponse]
    next_cursor: str | None


class ItemDetailResponse(ItemSummaryResponse):
    seller_id: UUID
    description: str
    ship_from_prefecture_code: int
    shipping_days_max: ShippingDaysMax
    shipping_method: ShippingMethod


def validate_shipping_days_type(value: object) -> object:
    # int の Literal は 2.0 と 2 を等しい値として扱うため、JSON整数に限定する。
    if type(value) is not int:
        raise ValueError("発送までの日数は整数で指定してください。")
    return value


class CreateItemRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, str_strip_whitespace=True)

    title: Annotated[str, Field(min_length=1, max_length=120)]
    category_id: Annotated[int, Field(ge=1, le=MAX_CATEGORY_ID)]
    description: Annotated[str, Field(min_length=1, max_length=4000)]
    price: Annotated[int, Field(ge=1, le=MAX_ITEM_PRICE)]
    item_condition: ItemCondition
    ship_from_prefecture_code: Annotated[int, Field(ge=1, le=47)]
    shipping_days_max: Annotated[ShippingDaysMax, BeforeValidator(validate_shipping_days_type)]
    shipping_fee_payer: ShippingFeePayer
    shipping_method: ShippingMethod


item_field_messages = {
    "title": "商品名は1〜120文字で入力してください。",
    "category_id": "カテゴリを選択してください。",
    "description": "商品の説明は1〜4,000文字で入力してください。",
    "price": f"販売価格は1〜{MAX_ITEM_PRICE:,}円の整数で入力してください。",
    "item_condition": "商品の状態を選択してください。",
    "ship_from_prefecture_code": "発送元の都道府県を選択してください。",
    "shipping_days_max": "発送までの日数を選択してください。",
    "shipping_fee_payer": "配送料の負担を選択してください。",
    "shipping_method": "配送方法を選択してください。",
}


def validation_error(fields: list[ErrorField]) -> JSONResponse:
    return error_response(422, "VALIDATION_ERROR", "入力内容を確認してください。", fields=fields)


class CatalogRoute(AuthenticatedRoute):
    def get_route_handler(self):
        handler = super().get_route_handler()

        async def handle(request: Request):
            # FastAPIの入力検証も、カタログAPI内では設計書のエラー形式に揃える。
            try:
                return await handler(request)
            except RequestValidationError as error:
                if request.method == "POST":
                    fields = dict.fromkeys(str(issue["loc"][-1]) for issue in error.errors())
                    return validation_error([
                        ErrorField(field=field, message=item_field_messages[field])
                        for field in fields if field in item_field_messages
                    ])
                return validation_error([
                    ErrorField(field=str(issue["loc"][-1]), message=issue["msg"])
                    for issue in error.errors()
                ])
            except InvalidCursor:
                return validation_error([
                    ErrorField(field="cursor", message="同じカテゴリ条件で取得したカーソルを指定してください。")
                ])
            except CategoryNotFound:
                return validation_error([
                    ErrorField(field="category_id", message="指定されたカテゴリが見つかりません。")
                ])
            except ItemNotFound:
                return error_response(404, "ITEM_NOT_FOUND", "商品が見つかりません。")
            except CatalogUnavailable:
                message = "出品を保存できません。" if request.method == "POST" else "商品情報を取得できません。"
                return error_response(503, "DATABASE_UNAVAILABLE", message)

        return handle


router = APIRouter(
    tags=["catalog"],
    route_class=CatalogRoute,
    responses={503: {"model": ErrorResponse, "description": "商品情報を処理できない"}},
)
validation_response = {"model": ErrorResponse, "description": "入力が不正"}


def get_catalog(request: Request) -> BrowseCatalog:
    return request.app.state.browse_catalog


Catalog = Annotated[BrowseCatalog, Depends(get_catalog)]


def get_publish_item(request: Request) -> PublishItem:
    return request.app.state.publish_item


def item_detail_data(detail: ItemDetail):
    return {**asdict(detail.item), "category": detail.category}


@router.get("/categories", response_model=CategoriesResponse, summary="カテゴリ一覧を取得する")
async def list_categories(catalog: Catalog):
    return {"categories": await catalog.list_categories()}


@router.get(
    "/items",
    response_model=ItemsResponse,
    responses={422: validation_response},
    summary="出品中の商品を新着順で取得する",
)
async def list_items(
    catalog: Catalog,
    category_id: Annotated[int | None, Query(ge=1, le=MAX_CATEGORY_ID)] = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
    cursor: Annotated[str | None, Query(min_length=1, max_length=256, pattern=r"^[A-Za-z0-9_-]+$")] = None,
):
    page_cursor = decode_cursor(cursor, category_id) if cursor is not None else None
    page = await catalog.list_items(category_id, limit, page_cursor)
    return {"items": page.items, "next_cursor": encode_cursor(page.next_cursor)}


@router.post(
    "/items",
    response_model=ItemDetailResponse,
    status_code=201,
    responses={401: unauthenticated_response, 422: validation_response},
    summary="確認済みの商品を出品する",
)
async def create_item(
    payload: CreateItemRequest,
    user: CurrentUser,
    publish_item: Annotated[PublishItem, Depends(get_publish_item)],
):
    detail = await publish_item.execute(user.id, ItemDraft(**payload.model_dump()))
    return item_detail_data(detail)


@router.get(
    "/items/{item_id}",
    response_model=ItemDetailResponse,
    responses={
        404: {"model": ErrorResponse, "description": "商品が見つからない"},
        422: validation_response,
    },
    summary="売却済みを含む商品詳細を取得する",
)
async def get_item(item_id: UUID, catalog: Catalog):
    detail = await catalog.get_item(item_id)
    return item_detail_data(detail)
