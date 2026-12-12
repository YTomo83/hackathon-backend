"""業務APIで共通のエラーレスポンス。"""

from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field


class ErrorField(BaseModel):
    field: str
    message: str


class ErrorDetail(BaseModel):
    code: str
    message: str
    fields: list[ErrorField] = Field(default_factory=list)


class ErrorResponse(BaseModel):
    error: ErrorDetail


def error_response(
    status: int, code: str, message: str, *, fields: list[ErrorField] | None = None
) -> JSONResponse:
    body = ErrorResponse(error=ErrorDetail(code=code, message=message, fields=fields or []))
    headers = {"WWW-Authenticate": "Bearer"} if status == 401 else None
    return JSONResponse(status_code=status, content=body.model_dump(), headers=headers)


def item_not_found_response() -> JSONResponse:
    return error_response(404, "ITEM_NOT_FOUND", "商品が見つかりません。")


def item_sold_response() -> JSONResponse:
    return error_response(409, "ITEM_SOLD", "この商品は売り切れです。")


def user_not_found_response() -> JSONResponse:
    return error_response(404, "USER_NOT_FOUND", "ユーザーが見つかりません。")


def invalid_list_cursor_response() -> JSONResponse:
    return error_response(422, "VALIDATION_ERROR", "同じ一覧で取得したカーソルを指定してください。")


def invalid_user_list_response() -> JSONResponse:
    return error_response(422, "VALIDATION_ERROR", "ユーザーIDまたは一覧の指定を確認してください。")
