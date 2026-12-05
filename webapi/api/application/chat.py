"""商品への質問と、参加者本人の会話を扱う。"""

from dataclasses import dataclass
from datetime import datetime
from typing import Protocol
from uuid import UUID

from ..domain.models import ItemStatus


class ConversationNotFound(Exception):
    pass


class MessageIdConflict(Exception):
    pass


class ChatUnavailable(Exception):
    pass


@dataclass(frozen=True, slots=True)
class ItemConversation:
    item_id: UUID
    item_title: str
    item_status: ItemStatus
    other_nickname: str | None
    conversation_id: UUID | None


@dataclass(frozen=True, slots=True)
class Conversation:
    id: UUID
    item_id: UUID
    item_title: str
    item_status: ItemStatus
    other_nickname: str | None
    other_role: str
    last_message_at: datetime


@dataclass(frozen=True, slots=True)
class ConversationCursor:
    last_message_at: datetime
    id: UUID


@dataclass(frozen=True, slots=True)
class ConversationPage:
    conversations: list[Conversation]
    next_cursor: ConversationCursor | None


@dataclass(frozen=True, slots=True)
class Message:
    id: str  # MySQL の BIGINT を JavaScript でも精度を失わずに扱う。
    sender_id: UUID
    client_message_id: UUID
    body: str
    created_at: datetime


@dataclass(frozen=True, slots=True)
class MessagePage:
    conversation: Conversation
    messages: list[Message]
    has_more: bool


@dataclass(frozen=True, slots=True)
class SentMessage:
    conversation_id: UUID
    message: Message
    created: bool


class ChatRepository(Protocol):
    async def find_item_conversation(self, user_id: UUID, item_id: UUID) -> ItemConversation: ...

    async def list_conversations(
        self, user_id: UUID, limit: int, cursor: ConversationCursor | None,
    ) -> ConversationPage: ...

    async def list_messages(
        self, user_id: UUID, conversation_id: UUID, limit: int,
        before_id: int | None, after_id: int | None,
    ) -> MessagePage: ...

    async def send_message(
        self, user_id: UUID, target_id: UUID, *, from_item: bool, client_message_id: UUID, body: str,
    ) -> SentMessage: ...
