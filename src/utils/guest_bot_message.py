"""从 Message 读取 Telegram Guest Bot 回复上的元数据（Bot API 10.0+）。

python-telegram-bot 22.5 可能不把 guest_* 声明为属性，字段会留在 ``api_kwargs`` 里；
22.8+ 则会有正式属性。两种来源都读。
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, Optional

from telegram import Chat, Message, User
from telegram.ext import filters

from utils.telegram_identity import is_service_user_id


def _raw_api_kwargs(message: Message) -> Mapping[str, Any]:
    """PTB 22.5 用 MappingProxyType 存未声明字段，不能只用 ``isinstance(..., dict)``。"""
    raw = getattr(message, "api_kwargs", None)
    if isinstance(raw, Mapping):
        return raw
    return {}


def _de_json_user(data: Any) -> Optional[User]:
    if isinstance(data, User):
        return data
    if isinstance(data, dict):
        return User.de_json(data, None)
    return None


def _de_json_chat(data: Any) -> Optional[Chat]:
    if isinstance(data, Chat):
        return data
    if isinstance(data, dict):
        return Chat.de_json(data, None)
    return None


def guest_query_id(message: Message) -> Optional[str]:
    """guest_query_id，非空表示这是一条 guest 召唤产生的群消息。"""
    direct = getattr(message, "guest_query_id", None)
    if isinstance(direct, str) and direct.strip():
        return direct.strip()
    raw = _raw_api_kwargs(message).get("guest_query_id")
    if isinstance(raw, str) and raw.strip():
        return raw.strip()
    return None


def guest_bot_caller_user(message: Message) -> Optional[User]:
    """发出召唤消息的用户（不是 guest bot 自身）。"""
    direct = getattr(message, "guest_bot_caller_user", None)
    user = _de_json_user(direct)
    if user is not None:
        return user
    return _de_json_user(_raw_api_kwargs(message).get("guest_bot_caller_user"))


def guest_bot_caller_chat(message: Message) -> Optional[Chat]:
    """触发 guest 回复的聊天（通常与 message.chat 相同）。"""
    direct = getattr(message, "guest_bot_caller_chat", None)
    chat = _de_json_chat(direct)
    if chat is not None:
        return chat
    return _de_json_chat(_raw_api_kwargs(message).get("guest_bot_caller_chat"))


def is_guest_bot_reply(message: Message) -> bool:
    """发送者是 bot，且带有 guest 召唤元数据（与 inline 的 via_bot 用户消息区分）。"""
    sender = message.from_user
    if sender is None or not sender.is_bot:
        return False
    # inline 结果由用户名义发出，走 via_bot 路径
    if message.via_bot:
        return False
    return guest_query_id(message) is not None or guest_bot_caller_user(message) is not None


def summon_message_id(message: Message) -> Optional[int]:
    """尽量定位召唤消息在当群的 message_id。

    优先 ``reply_to_message``，其次 ``external_reply.message_id``（含 api_kwargs 原始 dict）。
    """
    chat = message.chat
    chat_id = getattr(chat, "id", None)
    if not isinstance(chat_id, int):
        return None

    reply = message.reply_to_message
    if reply is not None:
        reply_chat = getattr(reply, "chat", None) or chat
        reply_chat_id = getattr(reply_chat, "id", None)
        reply_mid = getattr(reply, "message_id", None)
        if reply_chat_id == chat_id and isinstance(reply_mid, int) and reply_mid > 0:
            return reply_mid

    external = getattr(message, "external_reply", None)
    if external is not None:
        ext_chat = getattr(external, "chat", None)
        ext_mid = getattr(external, "message_id", None)
        ext_chat_id = getattr(ext_chat, "id", None) if ext_chat is not None else chat_id
        if ext_chat_id == chat_id and isinstance(ext_mid, int) and ext_mid > 0:
            return ext_mid

    raw_ext = _raw_api_kwargs(message).get("external_reply")
    if isinstance(raw_ext, dict):
        ext_mid = raw_ext.get("message_id")
        ext_chat_raw = raw_ext.get("chat")
        ext_chat_id = chat_id
        if isinstance(ext_chat_raw, dict):
            maybe_id = ext_chat_raw.get("id")
            if isinstance(maybe_id, int):
                ext_chat_id = maybe_id
        if ext_chat_id == chat_id and isinstance(ext_mid, int) and ext_mid > 0:
            return ext_mid

    return None


class GuestBotReplyFilter(filters.MessageFilter):
    """群组内 guest bot 回复（含以 / 开头的文本），用于最高优先级 handler。"""

    def filter(self, message: Message) -> bool:
        return is_guest_bot_reply(message)


guest_bot_reply_filter = GuestBotReplyFilter()


def caller_is_bannable(caller: User) -> bool:
    """召唤者是否允许封禁（排除 bot 与服务身份）。"""
    if caller.is_bot:
        return False
    return not is_service_user_id(caller.id)
