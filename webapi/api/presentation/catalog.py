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
    AudioStorageUnavailable,
    BrowseCatalog,
    CatalogUnavailable,
    CategoryNotFound,
    EditItemAudio,
    ImageStorageUnavailable,
    ItemAccessDenied,
    ItemAudio,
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
from .item_audio import (
    MAX_ITEM_AUDIO_BYTES, MAX_ITEM_AUDIO_MIB, AudioValidationUnavailable, InvalidItemAudio, validate_item_audio,
)
from .item_images import MAX_ITEM_IMAGES, MAX_ITEM_IMAGE_BYTES, MAX_ITEM_IMAGE_MIB, InvalidItemImage, encode_item_image
from .users import AuthenticatedRoute, CurrentUser, unauthenticated_response


MAX_ITEM_JSON_BYTES = 64 * 1024
# 各ファイルに加え、商品情報とmultipartのヘッダーを収める余裕を確保する。
MAX_ITEM_MULTIPART_WITHOUT_AUDIO_BYTES = MAX_ITEM_IMAGES * MAX_ITEM_IMAGE_BYTES + 1024 * 1024
MAX_ITEM_MULTIPART_BYTES = MAX_ITEM_MULTIPART_WITHOUT_AUDIO_BYTES + MAX_ITEM_AUDIO_BYTES
MAX_AUDIO_MULTIPART_BYTES = MAX_ITEM_AUDIO_BYTES + 1024 * 1024
# デコード中は圧縮前の画素をメモリに置くため、同時処理数を制限する。
image_encoding_limit = CapacityLimiter(2)
audio_validation_limit = CapacityLimiter(2)


class ItemBodyTooLarge(MultiPartException):
    def __init__(self, message: str, field: str | None = None):
        super().__init__(message)
        self.field = field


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
    audio_url: str | None = None


class ItemAudioResponse(BaseModel):
    audio_url: str | None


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
    def __init__(self, request: Request, *, audio_only: bool = False):
        self.complete = False
        self.received_bytes = 0
        self.max_body_bytes = MAX_AUDIO_MULTIPART_BYTES if audio_only else MAX_ITEM_MULTIPART_BYTES
        super().__init__(
            request.headers, self.complete_body(request),
            max_files=1 if audio_only else MAX_ITEM_IMAGES + 1,
            max_fields=0 if audio_only else 1,
            max_part_size=MAX_ITEM_JSON_BYTES,
        )

    def on_end(self) -> None:
        super().on_end()
        self.complete = True

    async def complete_body(self, request: Request) -> AsyncGenerator[bytes, None]:
        async for chunk in limited_body(request, self.max_body_bytes):
            self.received_bytes += len(chunk)
            yield chunk
        # 終端が欠けたままパーサーが項目を返す場合も、出品全体を拒否する。
        if not self.complete:
            raise MultiPartException("出品データの送信が途中で中断されました。")


async def read_item_audio(part: object) -> ItemAudio:
    if not isinstance(part, UploadFile):
        raise InvalidItemAudio("音声ファイルを選んでください。")
    data = await part.read(MAX_ITEM_AUDIO_BYTES + 1)
    if len(data) > MAX_ITEM_AUDIO_BYTES:
        raise ItemBodyTooLarge(f"音源は{MAX_ITEM_AUDIO_MIB} MiBまでです。", field="audio")
    return await to_thread.run_sync(validate_item_audio, data, limiter=audio_validation_limit)


async def parse_item_form(request: Request) -> tuple[CreateItemRequest, tuple[bytes, ...], ItemAudio | None]:
    parser = ItemMultipartParser(request)
    form = await parser.parse()
    try:
        item = form.get("item")
        if not isinstance(item, str):
            raise MultiPartException("商品情報を指定してください。")
        payload = CreateItemRequest.model_validate_json(item)

        audio_parts = form.getlist("audio")
        if len(audio_parts) > 1:
            raise InvalidItemAudio("音源は1ファイルまで添付できます。")
        if not audio_parts and parser.received_bytes > MAX_ITEM_MULTIPART_WITHOUT_AUDIO_BYTES:
            raise ItemBodyTooLarge("送信データの容量が上限を超えています。")

        if len(form.getlist("images")) > MAX_ITEM_IMAGES:
            raise InvalidItemImage(f"写真は最大{MAX_ITEM_IMAGES}枚です。")
        images = []
        audio = None
        for name, part in form.multi_items():
            if name == "item" and isinstance(part, str):
                continue
            if name == "audio":
                audio = await read_item_audio(part)
                continue
            if name != "images" or not isinstance(part, UploadFile):
                raise MultiPartException("出品データの項目を確認してください。")
            data = await part.read(MAX_ITEM_IMAGE_BYTES + 1)
            if len(data) > MAX_ITEM_IMAGE_BYTES:
                raise ItemBodyTooLarge(f"写真は1枚あたり{MAX_ITEM_IMAGE_MIB} MiBまでです。")
            images.append(await to_thread.run_sync(encode_item_image, data, limiter=image_encoding_limit))
        return payload, tuple(images), audio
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
                fields = [ErrorField(field=error.field, message=error.message)] if error.field else None
                return error_response(413, "PAYLOAD_TOO_LARGE", error.message, fields=fields)
            except (MultiPartException, FormParserError):
                if request.method == "PUT":
                    return validation_error([ErrorField(field="audio", message="音声ファイルを1件送ってください。")])
                return validation_error([ErrorField(
                    field="images", message="送信内容を確認してください。写真は最大3枚、音源は1ファイルです。",
                )])
            except InvalidItemImage as error:
                return validation_error([ErrorField(field="images", message=str(error))])
            except InvalidItemAudio as error:
                return validation_error([ErrorField(field="audio", message=str(error))])
            except AudioValidationUnavailable:
                return error_response(503, "AUDIO_VALIDATION_UNAVAILABLE", "現在、音源を確認できません。")
            except ImageStorageUnavailable:
                return error_response(503, "IMAGE_STORAGE_UNAVAILABLE", "写真を保存できませんでした。")
            except AudioStorageUnavailable:
                return error_response(503, "AUDIO_STORAGE_UNAVAILABLE", "音源を保存または削除できませんでした。")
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
            except ItemAccessDenied:
                return error_response(403, "ITEM_ACCESS_DENIED", "出品者本人だけが音源を編集できます。")
            except ItemCommitUncertain:
                if request.method in ("PUT", "DELETE"):
                    return error_response(
                        503, "ITEM_AUDIO_UPDATE_UNCERTAIN", "更新結果を確認できませんでした。商品詳細を再読み込みしてください。",
                    )
                return error_response(
                    503, "ITEM_PUBLISH_UNCERTAIN", "保存結果を確認できませんでした。商品一覧でご確認ください。",
                )
            except CatalogUnavailable:
                message = {
                    "POST": "出品を保存できません。",
                    "PUT": "音源を保存できませんでした。",
                    "DELETE": "音源を削除できませんでした。",
                }.get(request.method, "商品情報を取得できません。")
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


def get_edit_item_audio(request: Request) -> EditItemAudio:
    return request.app.state.edit_item_audio


AudioEditor = Annotated[EditItemAudio, Depends(get_edit_item_audio)]


def item_detail_data(detail: ItemDetail):
    return {
        **asdict(detail.item), "category": detail.category,
        "cover_image_url": detail.cover_image_url, "image_urls": detail.image_urls,
        "seller_nickname": detail.seller_nickname, "audio_url": detail.audio_url,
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
        413: {"model": ErrorResponse, "description": "写真・音源・リクエストのいずれかが容量上限を超えた"},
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
                "audio": {
                    "type": "string", "format": "binary",
                    "description": f"演奏音源（任意、MP3またはM4AのAAC音声、最大{MAX_ITEM_AUDIO_MIB} MiB）。",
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
    audio = None
    if media_type == "multipart/form-data":
        payload, images, audio = await parse_item_form(request)
    elif media_type in ("", "application/json") or (
        media_type.startswith("application/") and media_type.endswith("+json")
    ):
        body = bytearray()
        async for chunk in limited_body(request, MAX_ITEM_JSON_BYTES):
            body.extend(chunk)
        payload = CreateItemRequest.model_validate_json(body)
    else:
        return error_response(415, "UNSUPPORTED_MEDIA_TYPE", "出品データの送信形式に対応していません。")

    detail = await publish_item.execute(user.id, ItemDraft(**payload.model_dump()), images, audio=audio)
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
async def get_item(item_id: UUID, catalog: Catalog, response: Response):
    detail = await catalog.get_item(item_id)
    response.headers["Cache-Control"] = "no-store"
    return item_detail_data(detail)


item_audio_responses = {
    401: unauthenticated_response,
    403: {"model": ErrorResponse, "description": "出品者本人ではない"},
    404: {"model": ErrorResponse, "description": "商品が見つからない"},
    422: validation_response,
}


@router.put(
    "/items/{item_id}/audio",
    response_model=ItemAudioResponse,
    responses={
        **item_audio_responses,
        413: {"model": ErrorResponse, "description": "容量上限を超えた"},
        415: {"model": ErrorResponse, "description": "未対応のリクエスト形式"},
    },
    summary="出品者が演奏音源を追加・差し替えする",
    openapi_extra={"requestBody": {"required": True, "content": {"multipart/form-data": {"schema": {
        "type": "object", "required": ["audio"], "properties": {"audio": {"type": "string", "format": "binary"}},
    }}}}},
)
async def put_item_audio(item_id: UUID, request: Request, user: CurrentUser, editor: AudioEditor):
    await editor.require_owner(item_id, user.id)
    media_type = request.headers.get("content-type", "").partition(";")[0].strip().lower()
    if media_type != "multipart/form-data":
        return error_response(415, "UNSUPPORTED_MEDIA_TYPE", "音源はファイルとして送信してください。")

    form = await ItemMultipartParser(request, audio_only=True).parse()
    try:
        audio = await read_item_audio(form.get("audio"))
    finally:
        await form.close()
    return {"audio_url": await editor.execute(item_id, user.id, audio)}


@router.delete(
    "/items/{item_id}/audio",
    response_model=ItemAudioResponse,
    responses=item_audio_responses,
    summary="出品者が演奏音源を削除する",
)
async def delete_item_audio(item_id: UUID, user: CurrentUser, editor: AudioEditor):
    await editor.require_owner(item_id, user.id)
    return {"audio_url": await editor.execute(item_id, user.id, None)}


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
