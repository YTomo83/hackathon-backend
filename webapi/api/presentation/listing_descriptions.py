"""認証済みの出品者に、写真と商品名から生成した説明文を返す。"""

from fastapi import APIRouter, Request, Response
from python_multipart.exceptions import FormParserError
from starlette.datastructures import UploadFile
from starlette.formparsers import MultiPartException

from ..infrastructure.gemini_listing_descriptions import (
    GeminiListingDescriptions, InvalidListingDescription, ListingDescription, ListingDescriptionTimedOut,
    ListingDescriptionUnavailable,
)
from .errors import ErrorField, ErrorResponse, error_response
from .item_images import MAX_ITEM_IMAGE_BYTES, MAX_ITEM_IMAGE_MIB, InvalidItemImage, prepare_item_image
from .request_body import ItemBodyTooLarge, LimitedMultipartParser
from .users import AuthenticatedRoute, CurrentUser, unauthenticated_response, unavailable_response


MAX_TITLE_LENGTH = 120
MAX_FORM_BYTES = MAX_ITEM_IMAGE_BYTES + 64 * 1024

router = APIRouter(prefix="/ai", tags=["ai"], route_class=AuthenticatedRoute)


@router.post(
    "/listing-description",
    response_model=ListingDescription,
    summary="写真と商品名から商品の説明文を生成する",
    responses={
        401: unauthenticated_response,
        413: {"model": ErrorResponse, "description": "容量上限を超えた"},
        415: {"model": ErrorResponse, "description": "未対応のリクエスト形式"},
        422: {"model": ErrorResponse, "description": "商品名または写真が無効"},
        502: {"model": ErrorResponse, "description": "使用できる説明文が返らなかった"},
        503: unavailable_response,
        504: {"model": ErrorResponse, "description": "説明文の生成がタイムアウトした"},
    },
    openapi_extra={"requestBody": {"required": True, "content": {"multipart/form-data": {"schema": {
        "type": "object",
        "required": ["title", "image"],
        "properties": {
            "title": {"type": "string", "minLength": 1, "maxLength": MAX_TITLE_LENGTH},
            "image": {"type": "string", "format": "binary", "description": "JPEG・PNG・WebP、最大5 MiB"},
        },
    }}}}},
)
async def generate_listing_description(request: Request, response: Response, _user: CurrentUser):
    media_type = request.headers.get("content-type", "").partition(";")[0].strip().lower()
    if media_type != "multipart/form-data":
        return error_response(415, "UNSUPPORTED_MEDIA_TYPE", "商品名と写真はmultipart/form-dataで送ってください。")

    generator: GeminiListingDescriptions | None = request.app.state.listing_descriptions
    if generator is None:
        return error_response(503, "LISTING_DESCRIPTION_UNAVAILABLE", "現在、商品説明を生成できません。")

    parser = LimitedMultipartParser(
        request, max_body_bytes=MAX_FORM_BYTES, max_files=1, max_fields=1, max_part_size=1024,
    )
    try:
        form = await parser.parse()
        try:
            title = form.get("title")
            image = form.get("image")
            if not isinstance(title, str) or not 1 <= len(title.strip()) <= MAX_TITLE_LENGTH:
                return error_response(422, "VALIDATION_ERROR", "入力内容を確認してください。", fields=[
                    ErrorField(field="title", message=f"商品名は1〜{MAX_TITLE_LENGTH}文字で入力してください。"),
                ])
            if not isinstance(image, UploadFile):
                raise InvalidItemImage("JPEG・PNG・WebPの写真を1枚選んでください。")
            photo = await image.read(MAX_ITEM_IMAGE_BYTES + 1)
            if len(photo) > MAX_ITEM_IMAGE_BYTES:
                raise ItemBodyTooLarge(f"写真は{MAX_ITEM_IMAGE_MIB} MiBまでです。", field="image")
        finally:
            await form.close()

        description = await generator.generate(title.strip(), await prepare_item_image(photo))
    except ItemBodyTooLarge as error:
        fields = [ErrorField(field=error.field, message=error.message)] if error.field else None
        return error_response(413, "PAYLOAD_TOO_LARGE", error.message, fields=fields)
    except (MultiPartException, FormParserError):
        return error_response(422, "VALIDATION_ERROR", "商品名と写真1枚を送ってください。")
    except InvalidItemImage as error:
        return error_response(422, "VALIDATION_ERROR", "入力内容を確認してください。", fields=[
            ErrorField(field="image", message=str(error)),
        ])
    except InvalidListingDescription:
        return error_response(502, "LISTING_DESCRIPTION_INVALID", "商品説明を生成できませんでした。")
    except ListingDescriptionTimedOut:
        return error_response(504, "LISTING_DESCRIPTION_TIMEOUT", "商品説明の生成に時間がかかっています。")
    except ListingDescriptionUnavailable:
        return error_response(503, "LISTING_DESCRIPTION_UNAVAILABLE", "現在、商品説明を生成できません。")

    response.headers["Cache-Control"] = "private, no-store"
    return description
