"""ユーザー間のフォロー関係をMySQLに保存する。"""

import logging
from datetime import UTC
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncEngine

from ..application.follows import FollowedUser, FollowedUserCursor, FollowsUnavailable
from ..application.users import UserNotFound


logger = logging.getLogger(__name__)


class MySQLFollowRepository:
    def __init__(self, engine: AsyncEngine):
        self.engine = engine

    async def is_following(self, follower_id: UUID, followee_id: UUID) -> bool:
        parameters = {"follower_id": str(follower_id), "followee_id": str(followee_id)}
        try:
            async with self.engine.connect() as connection:
                result = await connection.execute(text("""
                    SELECT EXISTS (
                        SELECT 1 FROM user_follows AS f
                        WHERE f.follower_id = :follower_id AND f.followee_id = u.id
                    )
                    FROM users AS u WHERE u.id = :followee_id
                """), parameters)
                following = result.scalar_one_or_none()
                if following is None:
                    raise UserNotFound
                return bool(following)
        except SQLAlchemyError as error:
            logger.warning("Follow status unavailable: %s", type(error).__name__)
            raise FollowsUnavailable from error

    async def add(self, follower_id: UUID, followee_id: UUID) -> None:
        parameters = {"follower_id": str(follower_id), "followee_id": str(followee_id)}
        try:
            async with self.engine.begin() as connection:
                result = await connection.execute(
                    text("SELECT id FROM users WHERE id = :followee_id FOR SHARE"), parameters,
                )
                if result.scalar_one_or_none() is None:
                    raise UserNotFound
                # 複合主キーで重複を防ぎ、再送では初回のフォロー日時を保持する。
                await connection.execute(text("""
                    INSERT INTO user_follows (follower_id, followee_id, created_at)
                    VALUES (:follower_id, :followee_id, UTC_TIMESTAMP(6))
                    ON DUPLICATE KEY UPDATE created_at = created_at
                """), parameters)
        except SQLAlchemyError as error:
            logger.warning("Follow write unavailable: %s", type(error).__name__)
            raise FollowsUnavailable from error

    async def remove(self, follower_id: UUID, followee_id: UUID) -> None:
        try:
            async with self.engine.begin() as connection:
                await connection.execute(text("""
                    DELETE FROM user_follows WHERE follower_id = :follower_id AND followee_id = :followee_id
                """), {"follower_id": str(follower_id), "followee_id": str(followee_id)})
        except SQLAlchemyError as error:
            logger.warning("Follow removal unavailable: %s", type(error).__name__)
            raise FollowsUnavailable from error

    async def list_users(
        self, follower_id: UUID, limit: int, cursor: FollowedUserCursor | None,
    ) -> list[FollowedUser]:
        conditions = ["f.follower_id = :follower_id"]
        parameters: dict[str, object] = {"follower_id": str(follower_id), "limit": limit}
        if cursor is not None:
            conditions.append("(f.created_at < :at OR (f.created_at = :at AND f.followee_id < :id))")
            parameters.update(at=cursor.followed_at.replace(tzinfo=None), id=str(cursor.user_id))
        where = " AND ".join(conditions)
        try:
            async with self.engine.connect() as connection:
                result = await connection.execute(text(f"""
                    SELECT u.id, u.nickname, f.created_at AS followed_at
                    FROM user_follows AS f JOIN users AS u ON u.id = f.followee_id
                    WHERE {where}
                    ORDER BY f.created_at DESC, f.followee_id DESC
                    LIMIT :limit
                """), parameters)
                return [
                    FollowedUser(UUID(row["id"]), row["nickname"], row["followed_at"].replace(tzinfo=UTC))
                    for row in result.mappings()
                ]
        except SQLAlchemyError as error:
            logger.warning("Follow list unavailable: %s", type(error).__name__)
            raise FollowsUnavailable from error
