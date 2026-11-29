from datetime import datetime
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Request
from fastapi.exceptions import RequestValidationError
from fastapi.routing import APIRoute
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator
from pydantic.json_schema import SkipJsonSchema

from ..application.users import (
    IdentityServiceUnavailable,
    InvalidIdentityToken,
    ProfileChanges,
    RegisterUser,
    UpdateProfile,
    UserRepositoryUnavailable,
)
from ..domain.models import User
from .errors import ErrorField, ErrorResponse, error_response


bearer = HTTPBearer(auto_error=False, bearerFormat="Firebase ID token")


class UserResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    created_at: datetime
    nickname: str | None
    bio: str | None


class UpdateProfileRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, str_strip_whitespace=True)

    nickname: Annotated[str, Field(min_length=1, max_length=30)] | SkipJsonSchema[None] = Field(
        default_factory=lambda: None, description="指定時は1〜30文字"
    )
    bio: Annotated[str | None, Field(max_length=500, description="空文字列またはnullで削除")] = None

    @field_validator("nickname")
    @classmethod
    def require_nickname_value(cls, value: str | None) -> str:
        if value is None:
            raise ValueError("ニックネームは1〜30文字で入力してください。")
        return value

    @model_validator(mode="after")
    def require_changes(self):
        if not self.model_fields_set:
            raise ValueError("更新する項目を指定してください。")
        return self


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


class UserRoute(AuthenticatedRoute):
    def get_route_handler(self):
        handler = super().get_route_handler()

        async def handle(request: Request):
            try:
                return await handler(request)
            except RequestValidationError as error:
                messages = {
                    "nickname": "ニックネームは1〜30文字で入力してください。",
                    "bio": "自己紹介文は500文字以内で入力してください。",
                }
                field_names = dict.fromkeys(
                    str(issue["loc"][1]) for issue in error.errors()
                    if len(issue["loc"]) > 1 and issue["loc"][0] == "body"
                )
                fields = [ErrorField(field=name, message=messages[name]) for name in field_names if name in messages]
                return error_response(422, "VALIDATION_ERROR", "更新する項目と入力内容を確認してください。", fields=fields)

        return handle


router = APIRouter(route_class=UserRoute)
unauthenticated_response = {"model": ErrorResponse, "description": "Firebase IDトークンが必要"}
unavailable_response = {"model": ErrorResponse, "description": "Service unavailable"}


@router.put(
    "/users/me",
    response_model=UserResponse,
    responses={401: unauthenticated_response, 503: unavailable_response},
)
async def put_current_user(user: CurrentUser):
    return user


def get_update_profile(request: Request) -> UpdateProfile:
    return request.app.state.update_profile


@router.patch(
    "/users/me/profile",
    response_model=UserResponse,
    responses={401: unauthenticated_response, 422: {"model": ErrorResponse}, 503: unavailable_response},
)
async def patch_profile(
    payload: UpdateProfileRequest,
    user: CurrentUser,
    update_profile: Annotated[UpdateProfile, Depends(get_update_profile)],
):
    changes: ProfileChanges = {}
    if payload.nickname is not None:
        changes["nickname"] = payload.nickname
    if "bio" in payload.model_fields_set:
        changes["bio"] = payload.bio or None
    return await update_profile.execute(user, changes)
