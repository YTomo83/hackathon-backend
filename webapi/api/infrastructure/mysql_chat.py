"""MySQL に会話とメッセージを保存し、本人の会話だけを読み出す。"""

import logging
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from uuid import UUID, uuid4

from sqlalchemy import RowMapping, text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from ..application.catalog import ItemNotFound
from ..application.chat import (
    ChatUnavailable, Conversation, ConversationCursor, ConversationNotFound, ConversationPage,
    ItemConversation, Message, MessageIdConflict, MessagePage, SentMessage,
)
from ..application.purchases import ItemSold, OwnItem


logger = logging.getLogger(__name__)

PARTICIPANT = "(c.questioner_id = :user_id OR i.seller_id = :user_id)"
CONVERSATION_SELECT = """
    SELECT c.id, i.id AS item_id, i.title AS item_title, i.status AS item_status,
           c.last_message_at,
           CASE WHEN c.questioner_id = :user_id THEN seller.nickname ELSE questioner.nickname END AS other_nickname,
           CASE WHEN c.questioner_id = :user_id THEN 'seller' ELSE 'questioner' END AS other_role
    FROM conversations AS c
    JOIN items AS i ON i.id = c.item_id
    JOIN users AS seller ON seller.id = i.seller_id
    JOIN users AS questioner ON questioner.id = c.questioner_id
"""
MESSAGE_COLUMNS = "id, sender_id, client_message_id, body, created_at"


def conversation_from_row(row: RowMapping) -> Conversation:
    return Conversation(
        UUID(row["id"]), UUID(row["item_id"]), row["item_title"], row["item_status"],
        row["other_nickname"], row["other_role"], row["last_message_at"].replace(tzinfo=UTC),
    )


def message_from_row(row: RowMapping) -> Message:
    return Message(
        str(row["id"]), UUID(row["sender_id"]), UUID(row["client_message_id"]),
        row["body"], row["created_at"].replace(tzinfo=UTC),
    )


class MySQLChatRepository:
    def __init__(self, engine: AsyncEngine):
        self.engine = engine

    @asynccontextmanager
    async def _transaction(self):
        try:
            async with self.engine.begin() as connection:
                yield connection
        except SQLAlchemyError as error:
            logger.warning("Chat storage unavailable: %s", type(error).__name__)
            raise ChatUnavailable from error

    async def find_item_conversation(self, user_id: UUID, item_id: UUID) -> ItemConversation:
        async with self._transaction() as connection:
            result = await connection.execute(text("""
                SELECT i.seller_id, i.title, i.status, seller.nickname, c.id AS conversation_id
                FROM items AS i
                JOIN users AS seller ON seller.id = i.seller_id
                LEFT JOIN conversations AS c ON c.item_id = i.id AND c.questioner_id = :user_id
                WHERE i.id = :item_id
            """), {"user_id": str(user_id), "item_id": str(item_id)})
            row = result.mappings().one_or_none()
            if row is None:
                raise ItemNotFound
            if row["seller_id"] == str(user_id):
                raise OwnItem
            conversation_id = row["conversation_id"]
            return ItemConversation(
                item_id, row["title"], row["status"], row["nickname"],
                UUID(conversation_id) if conversation_id is not None else None,
            )

    async def list_conversations(
        self, user_id: UUID, limit: int, cursor: ConversationCursor | None,
    ) -> ConversationPage:
        parameters = {"user_id": str(user_id), "limit": limit + 1}
        condition = ""
        if cursor is not None:
            condition = """
                AND (c.last_message_at < :last_message_at
                     OR (c.last_message_at = :last_message_at AND c.id < :cursor_id))
            """
            parameters.update(last_message_at=cursor.last_message_at.replace(tzinfo=None), cursor_id=str(cursor.id))
        async with self._transaction() as connection:
            result = await connection.execute(text(f"""
                {CONVERSATION_SELECT}
                WHERE {PARTICIPANT} {condition}
                ORDER BY c.last_message_at DESC, c.id DESC LIMIT :limit
            """), parameters)
            rows = result.mappings().all()
            conversations = [conversation_from_row(row) for row in rows[:limit]]
            next_cursor = None
            if len(rows) > limit:
                last = conversations[-1]
                next_cursor = ConversationCursor(last.last_message_at, last.id)
            return ConversationPage(conversations, next_cursor)

    async def list_messages(
        self, user_id: UUID, conversation_id: UUID, limit: int,
        before_id: int | None, after_id: int | None,
    ) -> MessagePage:
        parameters = {"user_id": str(user_id), "conversation_id": str(conversation_id), "limit": limit + 1}
        condition = ""
        order = "DESC"
        if after_id is not None:
            condition = "AND id > :boundary"
            order = "ASC"
            parameters["boundary"] = after_id
        elif before_id is not None:
            condition = "AND id < :boundary"
            parameters["boundary"] = before_id

        async with self._transaction() as connection:
            result = await connection.execute(text(f"""
                {CONVERSATION_SELECT}
                WHERE c.id = :conversation_id AND {PARTICIPANT}
            """), parameters)
            row = result.mappings().one_or_none()
            if row is None:
                raise ConversationNotFound
            conversation = conversation_from_row(row)
            result = await connection.execute(text(f"""
                SELECT {MESSAGE_COLUMNS} FROM messages
                WHERE conversation_id = :conversation_id {condition}
                ORDER BY id {order} LIMIT :limit
            """), parameters)
            rows = result.mappings().all()
            messages = [message_from_row(row) for row in rows[:limit]]
            if order == "DESC":
                messages.reverse()
            return MessagePage(conversation, messages, len(rows) > limit)

    async def send_message(
        self, user_id: UUID, target_id: UUID, *, from_item: bool, client_message_id: UUID, body: str,
    ) -> SentMessage:
        parameters = {"user_id": str(user_id), "client_message_id": str(client_message_id)}
        if from_item:
            parameters["item_id"] = str(target_id)
        else:
            parameters["conversation_id"] = str(target_id)
            parameters["item_id"] = await self._find_reply_item_id(parameters)

        async with self._transaction() as connection:
            # 購入確定も先に商品をロックする。販売状態の判定から送信確定までを直列化する。
            result = await connection.execute(text("""
                SELECT seller_id, status FROM items WHERE id = :item_id FOR UPDATE
            """), parameters)
            item = result.mappings().one_or_none()
            if item is None:
                raise ItemNotFound

            conversation_id = await self._conversation_for_send(
                connection, parameters, from_item=from_item, seller_id=item["seller_id"],
            )
            if conversation_id is not None:
                parameters["conversation_id"] = conversation_id
                previous = await self._find_sent_message(connection, parameters)
                if previous is not None:
                    if previous.body != body:
                        raise MessageIdConflict
                    return SentMessage(UUID(conversation_id), previous, created=False)

            if item["status"] != "listed":
                raise ItemSold
            return await self._insert_message(connection, parameters, user_id, client_message_id, body)

    async def _find_reply_item_id(self, parameters: dict[str, str]) -> str:
        # 返信先の商品は別のトランザクションで特定し、送信時は最初に商品行をロックする。
        async with self._transaction() as connection:
            result = await connection.execute(text(f"""
                SELECT c.item_id FROM conversations AS c
                JOIN items AS i ON i.id = c.item_id
                WHERE c.id = :conversation_id AND {PARTICIPANT}
            """), parameters)
            item_id = result.scalar_one_or_none()
            if item_id is None:
                raise ConversationNotFound
            return item_id

    @staticmethod
    async def _conversation_for_send(
        connection: AsyncConnection, parameters: dict[str, str], *, from_item: bool, seller_id: str,
    ) -> str | None:
        user_id = parameters["user_id"]
        if from_item:
            if seller_id == user_id:
                raise OwnItem
            result = await connection.execute(text("""
                SELECT id FROM conversations WHERE item_id = :item_id AND questioner_id = :user_id
            """), parameters)
            return result.scalar_one_or_none()

        result = await connection.execute(text("""
            SELECT questioner_id FROM conversations
            WHERE id = :conversation_id AND item_id = :item_id
        """), parameters)
        questioner_id = result.scalar_one_or_none()
        if questioner_id is None or user_id not in (questioner_id, seller_id):
            raise ConversationNotFound
        return parameters["conversation_id"]

    @staticmethod
    async def _insert_message(
        connection: AsyncConnection, parameters: dict[str, str], user_id: UUID, client_message_id: UUID, body: str,
    ) -> SentMessage:
        sent_at = datetime.now(UTC)
        values: dict[str, str | datetime] = {**parameters, "body": body, "sent_at": sent_at.replace(tzinfo=None)}
        conversation_id = parameters.get("conversation_id")
        if conversation_id is None:
            conversation_id = str(uuid4())
            values["conversation_id"] = conversation_id
            await connection.execute(text("""
                INSERT INTO conversations (id, item_id, questioner_id, created_at, last_message_at)
                VALUES (:conversation_id, :item_id, :user_id, :sent_at, :sent_at)
            """), values)

        inserted = await connection.execute(text("""
            INSERT INTO messages (conversation_id, sender_id, client_message_id, body, created_at)
            VALUES (:conversation_id, :user_id, :client_message_id, :body, :sent_at)
        """), values)
        await connection.execute(text("""
            UPDATE conversations SET last_message_at = GREATEST(last_message_at, :sent_at)
            WHERE id = :conversation_id
        """), values)
        message = Message(str(inserted.lastrowid), user_id, client_message_id, body, sent_at)
        return SentMessage(UUID(conversation_id), message, created=True)

    async def _find_sent_message(self, connection: AsyncConnection, parameters: dict[str, str]) -> Message | None:
        result = await connection.execute(text(f"""
            SELECT {MESSAGE_COLUMNS} FROM messages
            WHERE conversation_id = :conversation_id AND sender_id = :user_id
                  AND client_message_id = :client_message_id
        """), parameters)
        previous = result.mappings().one_or_none()
        return message_from_row(previous) if previous is not None else None
