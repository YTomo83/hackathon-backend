"""一覧ページのカーソルをURLで渡すための共通処理。"""

from base64 import b64decode, urlsafe_b64encode
from binascii import Error as Base64Error
from datetime import datetime, timedelta
from typing import Annotated, TypeVar

from fastapi import Query
from pydantic import BaseModel, ValidationError


CursorQuery = Annotated[str | None, Query(min_length=1, max_length=256, pattern=r"^[A-Za-z0-9_-]+$")]
PageLimit = Annotated[int, Query(ge=1, le=100)]
Payload = TypeVar("Payload", bound=BaseModel)


class InvalidCursor(Exception):
    pass


def encode_cursor_payload(payload: BaseModel, *, exclude_defaults: bool = False) -> str:
    data = payload.model_dump_json(exclude_defaults=exclude_defaults)
    return urlsafe_b64encode(data.encode()).decode().rstrip("=")


def decode_cursor_payload(token: str, model: type[Payload]) -> Payload:
    try:
        padded_token = token + "=" * (-len(token) % 4)
        return model.model_validate_json(b64decode(padded_token, altchars=b"-_", validate=True))
    except (Base64Error, ValidationError) as error:
        raise InvalidCursor from error


def valid_cursor_timestamp(timestamp: datetime) -> bool:
    # MySQLのDATETIMEが扱える範囲のUTC日時に限定する。
    return timestamp.year >= 1000 and timestamp.utcoffset() == timedelta(0)
