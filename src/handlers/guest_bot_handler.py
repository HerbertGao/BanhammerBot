"""拦截群内 guest bot 回复：clef 判定 spam 后删回复，并按规则封禁召唤者。"""

from __future__ import annotations

from typing import Optional

from telegram import Chat, Message, User
from telegram.constants import ChatMemberStatus
from telegram.ext import ContextTypes

from config import Config
from handlers.clef_handler import build_message_state, message_text_for_scoring, plain_message_text
from services.clef_client import ClefClient, clef_client
from utils.guest_bot_message import (
    caller_is_bannable,
    guest_bot_caller_chat,
    guest_bot_caller_user,
    guest_query_id,
    is_guest_bot_reply,
)
from utils.logger import logger


def guest_reply_state(message: Message) -> str:
    """送入 clef 的 state：仅 guest 回复正文（含说明、按钮等），不含召唤者资料。"""
    body = message_text_for_scoring(message, plain_message_text(message))
    state = build_message_state("", "", body)
    return str(state)


class GuestBotHandler:
    """处理发送者为 guest bot、带 guest_* 元数据的群消息。"""

    def __init__(self, client: Optional[ClefClient] = None):
        self.clef = client if client is not None else clef_client

    async def handle(self, message: Message, context: ContextTypes.DEFAULT_TYPE) -> bool:
        """识别 guest 回复；clef 判 spam 后才删除/封禁。始终返回 True 以阻断后续 handler。"""
        if not is_guest_bot_reply(message):
            return False

        caller = guest_bot_caller_user(message)
        caller_chat = guest_bot_caller_chat(message) or message.chat
        query_id = guest_query_id(message)

        state = guest_reply_state(message)
        score = await self.clef.score_profile(state)

        if score is None:
            logger.info(
                "[GUEST_BOT_SPAM] clef 未评分（fail-open），放行 guest 回复 | "
                f"chat_id={message.chat.id} guest_message_id={message.message_id} "
                f"caller_id={caller.id if caller else None} guest_query_id={query_id}"
            )
            return True

        logger.info(
            "[GUEST_BOT_SPAM] clef 评分 guest 回复 | "
            f"chat_id={message.chat.id} guest_message_id={message.message_id} "
            f"is_ad={score.is_ad:.4f} threshold={Config.CLEF_AUTO_KICK_THRESHOLD:.2f}"
        )

        if not score.should_auto_kick():
            logger.info(
                "[GUEST_BOT_SPAM] 未达 spam 阈值，放行 | "
                f"chat_id={message.chat.id} guest_message_id={message.message_id}"
            )
            return True

        logger.warning(
            "[GUEST_BOT_SPAM] clef 判定 spam，处置 guest 回复 | "
            f"chat_id={message.chat.id} guest_message_id={message.message_id} "
            f"guest_bot_id={message.from_user.id if message.from_user else None} "
            f"caller_id={caller.id if caller else None} guest_query_id={query_id}"
        )

        await self._delete_message_safe(context, message.chat.id, message.message_id)

        if caller is None or not caller_is_bannable(caller):
            logger.warning(
                "[GUEST_BOT_SPAM] 无有效召唤者，已删除 guest 回复，跳过封禁 "
                f"chat_id={message.chat.id}"
            )
            return True

        if not self._caller_chat_matches(caller_chat, message.chat):
            logger.warning(
                "[GUEST_BOT_SPAM] guest_bot_caller_chat 与当前群不一致，仅删除回复 "
                f"expected={message.chat.id} got={getattr(caller_chat, 'id', None)}"
            )
            return True

        caller_is_admin = await self._is_admin_or_creator(message.chat.id, caller.id, context)

        if not caller_is_admin:
            await self._ban_caller_permanently(message.chat, caller, context)
        else:
            logger.info(
                "[GUEST_BOT_SPAM] 召唤者为管理员/群主：已删除 guest 回复，不封禁 "
                f"chat_id={message.chat.id} caller_id={caller.id}"
            )

        return True

    @staticmethod
    def _caller_chat_matches(caller_chat: Chat, message_chat: Chat) -> bool:
        caller_id = getattr(caller_chat, "id", None)
        message_id = getattr(message_chat, "id", None)
        if not isinstance(caller_id, int) or not isinstance(message_id, int):
            return True
        return caller_id == message_id

    async def _is_admin_or_creator(
        self, chat_id: int, user_id: int, context: ContextTypes.DEFAULT_TYPE
    ) -> bool:
        try:
            member = await context.bot.get_chat_member(chat_id=chat_id, user_id=user_id)
            return member.status in (ChatMemberStatus.ADMINISTRATOR, ChatMemberStatus.OWNER)
        except Exception as e:
            logger.error(
                f"检查召唤者管理员身份失败 chat_id={chat_id} user_id={user_id}: {e}",
                exc_info=True,
            )
            return False

    async def _ban_caller_permanently(
        self, chat: Chat, caller: User, context: ContextTypes.DEFAULT_TYPE
    ) -> None:
        try:
            await context.bot.ban_chat_member(chat_id=chat.id, user_id=caller.id)
            logger.info(
                "[GUEST_BOT_SPAM] 已永久封禁召唤者 "
                f"chat_id={chat.id} caller_id={caller.id} username={caller.username}"
            )
        except Exception as e:
            logger.error(
                f"永久封禁召唤者失败 chat_id={chat.id} caller_id={caller.id}: {e}",
                exc_info=True,
            )

    async def _delete_message_safe(
        self, context: ContextTypes.DEFAULT_TYPE, chat_id: int, message_id: int
    ) -> None:
        try:
            await context.bot.delete_message(chat_id=chat_id, message_id=message_id)
            logger.info(f"[GUEST_BOT_SPAM] 已删除消息 chat_id={chat_id} message_id={message_id}")
        except Exception as e:
            logger.error(
                f"删除消息失败 chat_id={chat_id} message_id={message_id}: {e}",
                exc_info=True,
            )
