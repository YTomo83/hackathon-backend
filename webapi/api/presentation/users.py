from datetime import datetime
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Request
from fastapi.routing import APIRoute
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel

from ..application.users import (
    IdentityServiceUnavailable,
    InvalidIdentityToken,
    RegisterUser,
    UserRepositoryUnavailable,
)
from ..domain.models import User
from .errors import ErrorResponse, error_response


bearer = HTTPBearer(auto_error=False, bearerFormat="Firebase ID token")


class UserResponse(BaseModel):
    id: UUID
    created_at: datetime


async def get_current_user(
    request: Request,
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer)],
) -> User:
    if credentials is None:
        raise InvalidIdentityToken
    register_user: RegisterUser | None = request.app.state.register_user
    if register_user is None:
        raise IdentityServiceUnavailable
    return await register_user.execute(credentials.credentials)


CurrentUser = Annotated[User, Depends(get_current_user)]


class AuthenticatedRoute(APIRoute):
    def get_route_handler(self):
        handler = super().get_route_handler()

        async def handle(request: Request):
            try:
                return await handler(request)
            except InvalidIdentityToken:
                return error_response(401, "UNAUTHENTICATED", "ログインしてください。")
            except IdentityServiceUnavailable:
                return error_response(503, "AUTH_UNAVAILABLE", "現在ログインを確認できません。")
            except UserRepositoryUnavailable:
                return error_response(503, "DATABASE_UNAVAILABLE", "ユーザー情報を保存または取得できません。")

        return handle


router = APIRouter(route_class=AuthenticatedRoute)
unauthenticated_response = {"model": ErrorResponse, "description": "Firebase IDトークンが必要"}


@router.put(
    "/users/me",
    response_model=UserResponse,
    responses={401: unauthenticated_response, 503: {"model": ErrorResponse, "description": "Service unavailable"}},
)
async def put_current_user(user: CurrentUser):
    return {"id": user.id, "created_at": user.created_at}
