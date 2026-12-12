"""リクエスト本文の容量を制限し、multipart の終端を検証する。"""

from collections.abc import AsyncGenerator

from fastapi import Request
from starlette.datastructures import UploadFile
from starlette.formparsers import MultiPartException, MultiPartParser
from starlette.requests import ClientDisconnect


class ItemBodyTooLarge(MultiPartException):
    def __init__(self, message: str, field: str | None = None):
        super().__init__(message)
        self.field = field


async def read_limited_upload(
    part: UploadFile, max_bytes: int, *, message: str, field: str | None = None,
) -> bytes:
    data = await part.read(max_bytes + 1)
    if len(data) > max_bytes:
        raise ItemBodyTooLarge(message, field=field)
    return data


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


class LimitedMultipartParser(MultiPartParser):
    def __init__(
        self, request: Request, *, max_body_bytes: int, max_files: int, max_fields: int, max_part_size: int
    ):
        self.complete = False
        self.received_bytes = 0
        super().__init__(
            request.headers, self.complete_body(request, max_body_bytes),
            max_files=max_files, max_fields=max_fields, max_part_size=max_part_size,
        )

    def on_end(self) -> None:
        super().on_end()
        self.complete = True

    async def complete_body(self, request: Request, max_body_bytes: int) -> AsyncGenerator[bytes, None]:
        async for chunk in limited_body(request, max_body_bytes):
            self.received_bytes += len(chunk)
            yield chunk
        if not self.complete:
            raise MultiPartException("送信が途中で中断されました。")
