from datetime import datetime
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel

from ..application.users import (
    IdentityServiceUnavailable,
    InvalidIdentityToken,
    RegisterUser,
    UserRepositoryUnavailable,
)


router = APIRouter()
bearer = HTTPBearer(auto_error=False, bearerFormat="Firebase ID token")


class UserResponse(BaseModel):
    id: UUID
    created_at: datetime


def error_response(status: int, code: str, message: str) -> JSONResponse:
    headers = {"WWW-Authenticate": "Bearer"} if status == 401 else None
    return JSONResponse(
        status_code=status,
        content={"error": {"code": code, "message": message, "fields": []}},
        headers=headers,
    )


@router.put(
    "/users/me",
    response_model=UserResponse,
    responses={401: {"description": "Firebase ID token required"}, 503: {"description": "Service unavailable"}},
)
async def put_current_user(
    request: Request,
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer)],
):
    register_user: RegisterUser | None = request.app.state.register_user

    try:
        if credentials is None:
            raise InvalidIdentityToken
        if register_user is None:
            raise IdentityServiceUnavailable
        user = await register_user.execute(credentials.credentials)
    except InvalidIdentityToken:
        return error_response(401, "UNAUTHENTICATED", "ログインしてください。")
    except IdentityServiceUnavailable:
        return error_response(503, "AUTH_UNAVAILABLE", "現在ログインを確認できません。")
    except UserRepositoryUnavailable:
        return error_response(503, "DATABASE_UNAVAILABLE", "ユーザー情報を保存または取得できません。")

    return {"id": user.id, "created_at": user.created_at}
