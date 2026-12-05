"""Firebase 認証が必要な質問・メッセージ API。"""

from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, Query, Request, Response
from fastapi.exceptions import RequestValidationError
from pydantic import AwareDatetime, BaseModel, ConfigDict, Field

from ..application.catalog import ItemNotFound
from ..application.chat import (
    ChatRepository, ChatUnavailable, ConversationCursor, ConversationNotFound, MessageIdConflict, SentMessage,
)
from ..application.purchases import ItemSold, OwnItem
from ..domain.models import ItemStatus
from .cursors import CursorQuery, InvalidCursor, PageLimit, decode_cursor_payload, encode_cursor_payload, valid_cursor_timestamp
from .errors import ErrorResponse, error_response
from .users import AuthenticatedRoute, CurrentUser, unauthenticated_response


class ChatRoute(AuthenticatedRoute):
    def get_route_handler(self):
        handler = super().get_route_handler()

        async def handle(request: Request):
            try:
                response = await handler(request)
            except (RequestValidationError, InvalidCursor):
                message = "本文は1〜1,000文字で入力し、送信IDを指定してください。" if request.method == "POST" else "会話IDや履歴の取得条件を確認してください。"
                response = error_response(422, "VALIDATION_ERROR", message)
            except ItemNotFound:
                response = error_response(404, "ITEM_NOT_FOUND", "商品が見つかりません。")
            except ConversationNotFound:
                response = error_response(404, "CONVERSATION_NOT_FOUND", "会話が見つかりません。")
            except ItemSold:
                response = error_response(409, "ITEM_SOLD", "売り切れのためメッセージを送信できません。")
            except OwnItem:
                response = error_response(403, "OWN_ITEM", "自分の出品には質問できません。")
            except MessageIdConflict:
                response = error_response(409, "MESSAGE_ID_CONFLICT", "同じ送信IDですでに別のメッセージが保存されています。")
            except ChatUnavailable:
                response = error_response(503, "DATABASE_UNAVAILABLE", "メッセージを読み込みまたは送信できませんでした。")
            response.headers["Cache-Control"] = "no-store"
            return response

        return handle


class ItemConversationResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    item_id: UUID
    item_title: str
    item_status: ItemStatus
    other_nickname: str | None
    conversation_id: UUID | None


class ConversationResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    item_id: UUID
    item_title: str
    item_status: ItemStatus
    other_nickname: str | None
    other_role: Literal["seller", "questioner"]
    last_message_at: AwareDatetime


class ConversationCursorPayload(BaseModel):
    last_message_at: AwareDatetime
    id: UUID


class ConversationPageResponse(BaseModel):
    conversations: list[ConversationResponse]
    next_cursor: str | None


class MessageResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    sender_id: UUID
    client_message_id: UUID
    body: str
    created_at: AwareDatetime


class MessagePageResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    conversation: ConversationResponse
    messages: list[MessageResponse]
    has_more: bool


class SendMessageRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    client_message_id: UUID
    body: Annotated[str, Field(min_length=1, max_length=1000, strict=True)]


class SentMessageResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    conversation_id: UUID
    message: MessageResponse


def get_chat(request: Request) -> ChatRepository:
    return request.app.state.chat


Chat = Annotated[ChatRepository, Depends(get_chat)]
MessageBoundary = Annotated[int | None, Query(ge=1, le=2**64 - 1)]
router = APIRouter(
    route_class=ChatRoute, tags=["chat"],
    responses={
        401: unauthenticated_response,
        **{status: {"model": ErrorResponse} for status in (403, 404, 409, 422, 503)},
    },
)


@router.get("/items/{item_id}/conversation", response_model=ItemConversationResponse)
async def get_item_conversation(item_id: UUID, user: CurrentUser, chat: Chat):
    return await chat.find_item_conversation(user.id, item_id)


@router.get("/conversations", response_model=ConversationPageResponse)
async def list_conversations(user: CurrentUser, chat: Chat, limit: PageLimit = 20, cursor: CursorQuery = None):
    page_cursor = None
    if cursor is not None:
        payload = decode_cursor_payload(cursor, ConversationCursorPayload)
        if not valid_cursor_timestamp(payload.last_message_at):
            raise InvalidCursor
        page_cursor = ConversationCursor(payload.last_message_at, payload.id)

    page = await chat.list_conversations(user.id, limit, page_cursor)
    next_cursor = None
    if page.next_cursor is not None:
        last = page.next_cursor
        next_cursor = encode_cursor_payload(ConversationCursorPayload(last_message_at=last.last_message_at, id=last.id))
    return {"conversations": page.conversations, "next_cursor": next_cursor}


@router.get("/conversations/{conversation_id}/messages", response_model=MessagePageResponse)
async def list_messages(
    conversation_id: UUID, user: CurrentUser, chat: Chat,
    limit: PageLimit = 30, before_id: MessageBoundary = None, after_id: MessageBoundary = None,
):
    if before_id is not None and after_id is not None:
        raise InvalidCursor
    return await chat.list_messages(user.id, conversation_id, limit, before_id, after_id)


@router.post(
    "/items/{item_id}/conversation/messages", response_model=SentMessageResponse, status_code=201,
    responses={200: {"model": SentMessageResponse}},
)
async def send_item_message(item_id: UUID, payload: SendMessageRequest, user: CurrentUser, chat: Chat, response: Response):
    result = await chat.send_message(user.id, item_id, from_item=True, **payload.model_dump())
    return sent_response(result, response)


@router.post(
    "/conversations/{conversation_id}/messages", response_model=SentMessageResponse, status_code=201,
    responses={200: {"model": SentMessageResponse}},
)
async def reply(conversation_id: UUID, payload: SendMessageRequest, user: CurrentUser, chat: Chat, response: Response):
    result = await chat.send_message(user.id, conversation_id, from_item=False, **payload.model_dump())
    return sent_response(result, response)


def sent_response(result: SentMessage, response: Response) -> SentMessage:
    if not result.created:
        response.status_code = 200
    return result
