import logging
from datetime import UTC
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncEngine

from ..application.users import UserRepositoryUnavailable
from ..domain.models import User


logger = logging.getLogger(__name__)


class MySQLUserRepository:
    def __init__(self, engine: AsyncEngine):
        self.engine = engine

    async def get_or_create(self, user: User) -> User:
        try:
            async with self.engine.begin() as connection:
                # 同じUIDのリクエストが並行しても、既存のIDと登録日時を維持する。
                await connection.execute(
                    text("""
                        INSERT INTO users (id, firebase_uid) VALUES (:id, :uid)
                        ON DUPLICATE KEY UPDATE id = id
                    """),
                    {"id": str(user.id), "uid": user.firebase_uid},
                )
                result = await connection.execute(
                    text("SELECT id, firebase_uid, created_at FROM users WHERE firebase_uid = :uid"),
                    {"uid": user.firebase_uid},
                )
                row = result.mappings().one()
                return User(
                    id=UUID(row["id"]),
                    firebase_uid=row["firebase_uid"],
                    created_at=row["created_at"].replace(tzinfo=UTC),
                )
        except SQLAlchemyError as error:
            logger.warning("User storage unavailable: %s", type(error).__name__)
            raise UserRepositoryUnavailable from error
