"""拦截群内 guest bot 广告回复：删回复、删召唤、永久封禁召唤者。"""

from __future__ import annotations

from telegram import Chat, Message, User
from telegram.constants import ChatMemberStatus
from telegram.ext import ContextTypes

from utils.guest_bot_message import (
    caller_is_bannable,
    guest_bot_caller_chat,
    guest_bot_caller_user,
    guest_query_id,
    is_guest_bot_reply,
    summon_message_id,
)
from utils.logger import logger


class GuestBotHandler:
    """处理发送者为 guest bot、带 guest_* 元数据的群消息。"""

    async def handle(self, message: Message, context: ContextTypes.DEFAULT_TYPE) -> bool:
        """若是 guest 广告回复则处置并返回 True。"""
        if not is_guest_bot_reply(message):
            return False

        caller = guest_bot_caller_user(message)
        caller_chat = guest_bot_caller_chat(message) or message.chat
        query_id = guest_query_id(message)

        logger.warning(
            "[GUEST_BOT_SPAM] 检测到 guest bot 回复 | "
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
            summon_id = summon_message_id(message)
            if summon_id is not None:
                await self._delete_message_safe(context, message.chat.id, summon_id)
            else:
                logger.info(
                    "[GUEST_BOT_SPAM] 未定位召唤消息，已删除 guest 回复并仍将封禁召唤者 "
                    f"chat_id={message.chat.id} caller_id={caller.id}"
                )
            await self._ban_caller_permanently(message.chat, caller, context)
        else:
            logger.info(
                "[GUEST_BOT_SPAM] 召唤者为管理员/群主：已删除 guest 回复，保留召唤消息，不封禁 "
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
