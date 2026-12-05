"""カテゴリ・商品の公開閲覧と認証付きの出品API。"""

from base64 import urlsafe_b64encode
from collections.abc import AsyncGenerator
from dataclasses import asdict
from hashlib import sha256
from typing import Annotated
from uuid import UUID

from anyio import CapacityLimiter, to_thread
from fastapi import APIRouter, Depends, Query, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic import AwareDatetime, BaseModel, BeforeValidator, ConfigDict, Field, ValidationError
from python_multipart.exceptions import FormParserError
from starlette.datastructures import UploadFile
from starlette.formparsers import MultiPartException, MultiPartParser
from starlette.requests import ClientDisconnect

from ..application.catalog import (
    BrowseCatalog,
    CatalogUnavailable,
    CategoryNotFound,
    ImageStorageUnavailable,
    ItemCommitUncertain,
    ItemCursor,
    ItemDetail,
    ItemNotFound,
    PublishItem,
    normalize_search_text,
)
from ..application.co_viewed_items import CoViewedItems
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
from .cursors import (
    CursorQuery, InvalidCursor, PageLimit, decode_cursor_payload, encode_cursor_payload, valid_cursor_timestamp,
)
from .errors import ErrorField, ErrorResponse, error_response
from .item_images import MAX_ITEM_IMAGES, MAX_ITEM_IMAGE_BYTES, MAX_ITEM_IMAGE_MIB, InvalidItemImage, encode_item_image
from .users import AuthenticatedRoute, CurrentUser, unauthenticated_response


MAX_ITEM_JSON_BYTES = 64 * 1024
# 各写真に加え、商品情報とmultipartのヘッダーを収める余裕を確保する。
MAX_ITEM_MULTIPART_BYTES = MAX_ITEM_IMAGES * MAX_ITEM_IMAGE_BYTES + 1024 * 1024
# デコード中は圧縮前の画素をメモリに置くため、同時処理数を制限する。
image_encoding_limit = CapacityLimiter(2)


class ItemBodyTooLarge(MultiPartException):
    pass


class CursorPayload(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    created_at: AwareDatetime
    item_id: UUID
    category_id: Annotated[int, Field(ge=1, le=MAX_CATEGORY_ID)] | None
    search_key: Annotated[str, Field(pattern=r"^[A-Za-z0-9_-]{43}$")] | None = None


def encode_cursor(cursor: ItemCursor | None, search_key: str | None) -> str | None:
    if cursor is None:
        return None
    payload = CursorPayload(**asdict(cursor), search_key=search_key)
    return encode_cursor_payload(payload, exclude_defaults=True)


def decode_cursor(token: str, category_id: int | None, search_key: str | None) -> ItemCursor:
    payload = decode_cursor_payload(token, CursorPayload)
    if (
        not valid_cursor_timestamp(payload.created_at)
        or payload.category_id != category_id
        or payload.search_key != search_key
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
    cover_image_url: str | None = None


class ItemsResponse(BaseModel):
    items: list[ItemSummaryResponse]
    next_cursor: str | None


class CoViewedItemsResponse(BaseModel):
    items: list[ItemSummaryResponse]


class ItemDetailResponse(ItemSummaryResponse):
    seller_id: UUID
    seller_nickname: str | None = None
    description: str
    ship_from_prefecture_code: int
    shipping_days_max: ShippingDaysMax
    shipping_method: ShippingMethod
    image_urls: tuple[str, ...] = ()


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
    "item": "商品情報のJSON形式を確認してください。",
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


async def limited_body(request: Request, max_bytes: int) -> AsyncGenerator[bytes, None]:
    content_length = request.headers.get("content-length", "")
    if content_length.isascii() and content_length.isdecimal():
        digits = content_length.lstrip("0")
        if digits and (len(digits) > len(str(max_bytes)) or int(digits) > max_bytes):
            raise ItemBodyTooLarge("送信データの容量が上限を超えています。")
    received = 0
    try:
        async for chunk in request.stream():
            received += len(chunk)
            if received > max_bytes:
                raise ItemBodyTooLarge("送信データの容量が上限を超えています。")
            yield chunk
    except ClientDisconnect as error:
        raise MultiPartException("送信が途中で中断されました。") from error


class ItemMultipartParser(MultiPartParser):
    def __init__(self, request: Request):
        self.complete = False
        super().__init__(
            request.headers, self.complete_body(request),
            max_files=MAX_ITEM_IMAGES, max_fields=1, max_part_size=MAX_ITEM_JSON_BYTES,
        )

    def on_end(self) -> None:
        super().on_end()
        self.complete = True

    async def complete_body(self, request: Request) -> AsyncGenerator[bytes, None]:
        async for chunk in limited_body(request, MAX_ITEM_MULTIPART_BYTES):
            yield chunk
        # 終端が欠けたままパーサーが項目を返す場合も、出品全体を拒否する。
        if not self.complete:
            raise MultiPartException("商品や写真の送信が途中で中断されました。")


async def parse_item_form(request: Request) -> tuple[CreateItemRequest, tuple[bytes, ...]]:
    form = await ItemMultipartParser(request).parse()
    try:
        item = form.get("item")
        if not isinstance(item, str):
            raise MultiPartException("商品情報を指定してください。")
        payload = CreateItemRequest.model_validate_json(item)
        images = []
        for name, part in form.multi_items():
            if name == "item" and isinstance(part, str):
                continue
            if name != "images" or not isinstance(part, UploadFile):
                raise MultiPartException("送信された写真の項目を確認してください。")
            data = await part.read(MAX_ITEM_IMAGE_BYTES + 1)
            if len(data) > MAX_ITEM_IMAGE_BYTES:
                raise ItemBodyTooLarge(f"写真は1枚あたり{MAX_ITEM_IMAGE_MIB} MiBまでです。")
            images.append(await to_thread.run_sync(encode_item_image, data, limiter=image_encoding_limit))
        return payload, tuple(images)
    finally:
        await form.close()


class CatalogRoute(AuthenticatedRoute):
    def get_route_handler(self):
        handler = super().get_route_handler()

        async def handle(request: Request):
            # FastAPIの入力検証も、カタログAPI内では設計書のエラー形式に揃える。
            try:
                return await handler(request)
            except (RequestValidationError, ValidationError) as error:
                if request.method == "POST":
                    fields = dict.fromkeys(str(issue["loc"][-1]) if issue["loc"] else "item" for issue in error.errors())
                    return validation_error([
                        ErrorField(field=field, message=item_field_messages[field])
                        for field in fields if field in item_field_messages
                    ])
                return validation_error([
                    ErrorField(field=str(issue["loc"][-1]), message=issue["msg"])
                    for issue in error.errors()
                ])
            except ItemBodyTooLarge as error:
                return error_response(413, "PAYLOAD_TOO_LARGE", error.message)
            except (MultiPartException, FormParserError):
                return validation_error([ErrorField(
                    field="images", message="商品情報と写真を確認してください。写真は最大3枚です。",
                )])
            except InvalidItemImage as error:
                return validation_error([ErrorField(field="images", message=str(error))])
            except ImageStorageUnavailable:
                return error_response(503, "IMAGE_STORAGE_UNAVAILABLE", "写真を保存できませんでした。")
            except InvalidCursor:
                return validation_error([
                    ErrorField(field="cursor", message="同じ検索語とカテゴリで取得したカーソルを指定してください。")
                ])
            except CategoryNotFound:
                return validation_error([
                    ErrorField(field="category_id", message="指定されたカテゴリが見つかりません。")
                ])
            except ItemNotFound:
                return error_response(404, "ITEM_NOT_FOUND", "商品が見つかりません。")
            except ItemCommitUncertain:
                return error_response(
                    503, "ITEM_PUBLISH_UNCERTAIN", "保存結果を確認できませんでした。商品一覧でご確認ください。",
                )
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


def get_co_viewed_items(request: Request) -> CoViewedItems:
    return request.app.state.co_viewed_items


CoViewed = Annotated[CoViewedItems, Depends(get_co_viewed_items)]


def get_publish_item(request: Request) -> PublishItem:
    return request.app.state.publish_item


def item_detail_data(detail: ItemDetail):
    return {
        **asdict(detail.item), "category": detail.category,
        "cover_image_url": detail.cover_image_url, "image_urls": detail.image_urls,
        "seller_nickname": detail.seller_nickname,
    }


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
    limit: PageLimit = 20,
    cursor: CursorQuery = None,
    q: Annotated[str | None, Query(max_length=200, description="商品名・カテゴリ名の検索語")] = None,
):
    search_terms = tuple(normalize_search_text(q).split()) if q else ()
    search_key = None
    if search_terms:
        # 長い検索語もカーソルの長さ上限に収まるよう、固定長のハッシュを持たせる。
        digest = sha256(" ".join(search_terms).encode()).digest()
        search_key = urlsafe_b64encode(digest).decode("ascii").rstrip("=")
    page_cursor = decode_cursor(cursor, category_id, search_key) if cursor is not None else None
    page = await catalog.list_items(category_id, limit, page_cursor, search_terms=search_terms)
    return {"items": page.items, "next_cursor": encode_cursor(page.next_cursor, search_key)}


@router.post(
    "/items",
    response_model=ItemDetailResponse,
    status_code=201,
    responses={
        401: unauthenticated_response,
        413: {"model": ErrorResponse, "description": "写真またはリクエストが容量上限を超えた"},
        415: {"model": ErrorResponse, "description": "未対応のリクエスト形式"},
        422: validation_response,
    },
    summary="確認済みの商品を出品する",
    openapi_extra={"requestBody": {"required": True, "content": {
        "application/json": {"schema": CreateItemRequest.model_json_schema()},
        "multipart/form-data": {"schema": {
            "type": "object",
            "required": ["item"],
            "properties": {
                "item": {"type": "string", "description": "application/jsonと同じ商品情報のJSON文字列"},
                "images": {
                    "type": "array",
                    "maxItems": MAX_ITEM_IMAGES,
                    "items": {"type": "string", "format": "binary"},
                },
            },
        }},
    }}},
)
async def create_item(
    request: Request,
    user: CurrentUser,
    publish_item: Annotated[PublishItem, Depends(get_publish_item)],
):
    media_type = request.headers.get("content-type", "").partition(";")[0].strip().lower()
    images = ()
    if media_type == "multipart/form-data":
        payload, images = await parse_item_form(request)
    elif media_type in ("", "application/json") or (
        media_type.startswith("application/") and media_type.endswith("+json")
    ):
        body = bytearray()
        async for chunk in limited_body(request, MAX_ITEM_JSON_BYTES):
            body.extend(chunk)
        payload = CreateItemRequest.model_validate_json(body)
    else:
        return error_response(415, "UNSUPPORTED_MEDIA_TYPE", "出品データの送信形式に対応していません。")

    detail = await publish_item.execute(user.id, ItemDraft(**payload.model_dump()), images)
    return {**item_detail_data(detail), "seller_nickname": user.nickname}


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


@router.get(
    "/items/{item_id}/co-viewed",
    response_model=CoViewedItemsResponse,
    responses={
        404: {"model": ErrorResponse, "description": "商品が見つからない"},
        422: validation_response,
    },
    summary="一緒に閲覧されやすいカテゴリの出品中商品を取得する",
)
async def get_item_co_viewed(item_id: UUID, co_viewed: CoViewed, response: Response):
    items = await co_viewed.list_items(item_id)
    response.headers["Cache-Control"] = "no-store"
    return {"items": items}
