from typing import Protocol, TypedDict

from ..domain.models import User


class InvalidIdentityToken(Exception):
    pass


class IdentityServiceUnavailable(Exception):
    pass


class UserRepositoryUnavailable(Exception):
    pass


class IdentityVerifier(Protocol):
    async def verify(self, token: str) -> str: ...


class ProfileChanges(TypedDict, total=False):
    nickname: str
    bio: str | None


class UserRepository(Protocol):
    async def get_or_create(self, user: User) -> User: ...

    async def update_profile(self, firebase_uid: str, changes: ProfileChanges) -> User: ...


class RegisterUser:
    def __init__(self, identity: IdentityVerifier, users: UserRepository):
        self.identity = identity
        self.users = users

    async def execute(self, token: str) -> User:
        uid = await self.identity.verify(token)
        return await self.users.get_or_create(User(firebase_uid=uid))


class UpdateProfile:
    def __init__(self, users: UserRepository):
        self.users = users

    async def execute(self, user: User, changes: ProfileChanges) -> User:
        return await self.users.update_profile(user.firebase_uid, changes)
