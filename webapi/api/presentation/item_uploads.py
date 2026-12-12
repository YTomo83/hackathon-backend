"""出品と演奏音源のリクエスト本文を読み取り、検証する。"""

from typing import Annotated

from anyio import CapacityLimiter, to_thread
from fastapi import Request
from pydantic import BaseModel, BeforeValidator, ConfigDict, Field
from starlette.datastructures import UploadFile
from starlette.formparsers import MultiPartException

from ..application.catalog import ItemAudio
from ..domain.models import (
    MAX_CATEGORY_ID, MAX_ITEM_PRICE, ItemCondition, ShippingDaysMax, ShippingFeePayer, ShippingMethod,
)
from .item_audio import MAX_ITEM_AUDIO_BYTES, MAX_ITEM_AUDIO_MIB, InvalidItemAudio, validate_item_audio
from .item_images import MAX_ITEM_IMAGES, MAX_ITEM_IMAGE_BYTES, MAX_ITEM_IMAGE_MIB, InvalidItemImage, prepare_item_image
from .request_body import ItemBodyTooLarge, LimitedMultipartParser, limited_body, read_limited_upload


MAX_ITEM_JSON_BYTES = 64 * 1024
# 各ファイルに加え、商品情報とmultipartのヘッダーを収める余裕を確保する。
MAX_ITEM_MULTIPART_WITHOUT_AUDIO_BYTES = MAX_ITEM_IMAGES * MAX_ITEM_IMAGE_BYTES + 1024 * 1024
MAX_ITEM_MULTIPART_BYTES = MAX_ITEM_MULTIPART_WITHOUT_AUDIO_BYTES + MAX_ITEM_AUDIO_BYTES
MAX_AUDIO_MULTIPART_BYTES = MAX_ITEM_AUDIO_BYTES + 1024 * 1024
audio_validation_limit = CapacityLimiter(2)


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


async def parse_item_json(request: Request) -> CreateItemRequest:
    body = bytearray()
    async for chunk in limited_body(request, MAX_ITEM_JSON_BYTES):
        body.extend(chunk)
    return CreateItemRequest.model_validate_json(body)


async def read_item_audio(part: object) -> ItemAudio:
    if not isinstance(part, UploadFile):
        raise InvalidItemAudio("音声ファイルを選んでください。")
    data = await read_limited_upload(
        part, MAX_ITEM_AUDIO_BYTES, message=f"音源は{MAX_ITEM_AUDIO_MIB} MiBまでです。", field="audio",
    )
    return await to_thread.run_sync(validate_item_audio, data, limiter=audio_validation_limit)


async def parse_item_form(request: Request) -> tuple[CreateItemRequest, tuple[bytes, ...], ItemAudio | None]:
    parser = LimitedMultipartParser(
        request, max_body_bytes=MAX_ITEM_MULTIPART_BYTES,
        max_files=MAX_ITEM_IMAGES + 1, max_fields=1, max_part_size=MAX_ITEM_JSON_BYTES,
    )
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
            data = await read_limited_upload(
                part, MAX_ITEM_IMAGE_BYTES, message=f"写真は1枚あたり{MAX_ITEM_IMAGE_MIB} MiBまでです。",
            )
            images.append(await prepare_item_image(data))
        return payload, tuple(images), audio
    finally:
        await form.close()


async def parse_item_audio_form(request: Request) -> ItemAudio:
    parser = LimitedMultipartParser(
        request, max_body_bytes=MAX_AUDIO_MULTIPART_BYTES,
        max_files=1, max_fields=0, max_part_size=MAX_ITEM_JSON_BYTES,
    )
    form = await parser.parse()
    try:
        return await read_item_audio(form.get("audio"))
    finally:
        await form.close()
