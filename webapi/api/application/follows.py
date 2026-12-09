"""フォロー関係と、フォロー先のユーザー・出品一覧。"""

from dataclasses import dataclass
from datetime import datetime
from typing import Protocol
from uuid import UUID

from .catalog import ItemCursor, ItemSummary


class OwnFollow(Exception):
    pass


class FollowsUnavailable(Exception):
    pass


@dataclass(frozen=True, slots=True)
class FollowedUser:
    id: UUID
    nickname: str | None
    followed_at: datetime


@dataclass(frozen=True, slots=True)
class FollowedUserCursor:
    followed_at: datetime
    user_id: UUID


class FollowRepository(Protocol):
    async def is_following(self, follower_id: UUID, followee_id: UUID) -> bool: ...

    async def add(self, follower_id: UUID, followee_id: UUID) -> None: ...

    async def remove(self, follower_id: UUID, followee_id: UUID) -> None: ...

    async def list_users(
        self, follower_id: UUID, limit: int, cursor: FollowedUserCursor | None,
    ) -> list[FollowedUser]: ...


class FollowingCatalog(Protocol):
    async def list_listed_items(
        self, category_id: int | None, limit: int, cursor: ItemCursor | None, *, followed_by: UUID,
    ) -> list[ItemSummary]: ...


class Follows:
    def __init__(self, repository: FollowRepository, catalog: FollowingCatalog):
        self.repository = repository
        self.catalog = catalog

    async def is_following(self, user_id: UUID, target_id: UUID) -> bool:
        return await self.repository.is_following(user_id, target_id)

    async def follow(self, user_id: UUID, target_id: UUID) -> None:
        if user_id == target_id:
            raise OwnFollow
        await self.repository.add(user_id, target_id)

    async def unfollow(self, user_id: UUID, target_id: UUID) -> None:
        await self.repository.remove(user_id, target_id)

    async def list_users(
        self, user_id: UUID, limit: int, cursor: FollowedUserCursor | None,
    ) -> tuple[list[FollowedUser], FollowedUserCursor | None]:
        rows = await self.repository.list_users(user_id, limit + 1, cursor)
        users = rows[:limit]
        next_cursor = None
        if len(rows) > limit:
            last = users[-1]
            next_cursor = FollowedUserCursor(last.followed_at, last.id)
        return users, next_cursor

    async def list_items(
        self, user_id: UUID, limit: int, cursor: ItemCursor | None,
    ) -> tuple[list[ItemSummary], ItemCursor | None]:
        rows = await self.catalog.list_listed_items(None, limit + 1, cursor, followed_by=user_id)
        items = rows[:limit]
        next_cursor = None
        if len(rows) > limit:
            last = items[-1]
            next_cursor = ItemCursor(last.created_at, last.id, None)
        return items, next_cursor
