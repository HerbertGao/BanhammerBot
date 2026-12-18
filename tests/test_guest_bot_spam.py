"""Guest bot 召唤广告拦截测试。"""

from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from telegram import Chat, Message, Update, User
from telegram.constants import ChatMemberStatus

from bot import BanhammerBot
from handlers.guest_bot_handler import GuestBotHandler
from utils.guest_bot_message import (
    guest_bot_caller_user,
    guest_query_id,
    is_guest_bot_reply,
    summon_message_id,
)


def _guest_reply_message(
    *,
    caller_id: int = 501,
    chat_id: int = -100123,
    guest_message_id: int = 99,
    summon_id: int | None = 55,
    admin_caller: bool = False,
) -> Message:
    guest_bot = User(id=900001, first_name="AdBot", is_bot=True, username="adbot")
    caller = User(id=caller_id, first_name="Caller", is_bot=False)
    chat = Chat(id=chat_id, type="supergroup")

    message = MagicMock(spec=Message)
    message.message_id = guest_message_id
    message.chat = chat
    message.from_user = guest_bot
    message.via_bot = None
    message.guest_query_id = "guest-query-abc"
    message.guest_bot_caller_user = caller
    message.guest_bot_caller_chat = chat
    message.api_kwargs = {}
    message.reply_to_message = None
    message.external_reply = None

    if summon_id is not None:
        summon = MagicMock(spec=Message)
        summon.message_id = summon_id
        summon.chat = chat
        message.reply_to_message = summon

    return message


class TestGuestBotMessageHelpers:
    def test_reads_guest_fields_from_api_kwargs(self):
        caller = User(id=42, first_name="U", is_bot=False)
        message = MagicMock(spec=Message)
        message.from_user = User(id=1, first_name="B", is_bot=True)
        message.via_bot = None
        message.guest_query_id = None
        message.guest_bot_caller_user = None
        message.api_kwargs = {
            "guest_query_id": "q-1",
            "guest_bot_caller_user": caller.to_dict(),
        }

        assert guest_query_id(message) == "q-1"
        assert guest_bot_caller_user(message).id == 42
        assert is_guest_bot_reply(message) is True

    def test_summon_message_id_from_external_reply_dict(self):
        chat = Chat(id=-100, type="supergroup")
        message = MagicMock(spec=Message)
        message.chat = chat
        message.reply_to_message = None
        message.external_reply = None
        message.api_kwargs = {
            "external_reply": {"chat": {"id": -100, "type": "supergroup"}, "message_id": 77}
        }
        assert summon_message_id(message) == 77


class TestGuestBotHandler:
    @pytest.fixture
    def handler(self):
        return GuestBotHandler()

    @pytest.mark.asyncio
    async def test_deletes_reply_summon_and_permanent_ban(self, handler):
        message = _guest_reply_message()
        context = MagicMock()
        context.bot.delete_message = AsyncMock()
        context.bot.ban_chat_member = AsyncMock()
        context.bot.get_chat_member = AsyncMock(
            return_value=MagicMock(status=ChatMemberStatus.MEMBER)
        )

        handled = await handler.handle(message, context)

        assert handled is True
        context.bot.delete_message.assert_any_await(chat_id=message.chat.id, message_id=99)
        context.bot.delete_message.assert_any_await(chat_id=message.chat.id, message_id=55)
        context.bot.ban_chat_member.assert_awaited_once_with(chat_id=message.chat.id, user_id=501)
        ban_kwargs = context.bot.ban_chat_member.await_args.kwargs
        assert "until_date" not in ban_kwargs

    @pytest.mark.asyncio
    async def test_admin_caller_keeps_summon_no_ban(self, handler):
        message = _guest_reply_message(summon_id=55)
        context = MagicMock()
        context.bot.delete_message = AsyncMock()
        context.bot.ban_chat_member = AsyncMock()
        context.bot.get_chat_member = AsyncMock(
            return_value=MagicMock(status=ChatMemberStatus.ADMINISTRATOR)
        )

        handled = await handler.handle(message, context)

        assert handled is True
        assert context.bot.delete_message.await_count == 1
        context.bot.delete_message.assert_awaited_once_with(chat_id=message.chat.id, message_id=99)
        context.bot.ban_chat_member.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_summon_not_found_still_bans_caller(self, handler):
        message = _guest_reply_message(summon_id=None)
        context = MagicMock()
        context.bot.delete_message = AsyncMock()
        context.bot.ban_chat_member = AsyncMock()
        context.bot.get_chat_member = AsyncMock(
            return_value=MagicMock(status=ChatMemberStatus.MEMBER)
        )

        await handler.handle(message, context)

        context.bot.delete_message.assert_awaited_once()
        context.bot.ban_chat_member.assert_awaited_once()


class TestBotIntegrationGuestBot:
    @pytest.fixture
    def bot_instance(self, temp_db_path):
        with patch("bot.Config") as mock_config:
            mock_config.BOT_TOKEN = "test_token_123456"
            mock_config.BLACKLIST_CONFIG = {
                "auto_ban_on_blacklist": True,
                "ban_duration": 0,
                "log_actions": False,
            }
            mock_config.ADMIN_USER_IDS = [999]
            mock_config.LOG_LEVEL = "INFO"
            mock_config.CLEF_ENABLED = False

            bot = BanhammerBot()
            bot.db.db_path = temp_db_path
            bot.db.init_database()
            return bot

    @pytest.mark.asyncio
    async def test_non_guest_bot_message_skipped(self, bot_instance):
        update = MagicMock(spec=Update)
        update.message = MagicMock(spec=Message)
        update.message.from_user = User(id=123, first_name="OtherBot", is_bot=True)
        update.message.via_bot = None
        update.message.guest_query_id = None
        update.message.guest_bot_caller_user = None
        update.message.api_kwargs = {}
        update.message.chat = Chat(id=-100, type="supergroup")

        with patch.object(
            bot_instance.guest_bot_handler, "handle", new_callable=AsyncMock, return_value=False
        ) as guest_mock:
            with patch.object(
                bot_instance.blacklist_handler, "check_blacklist", new_callable=AsyncMock
            ) as blacklist_mock:
                await bot_instance._handle_message(update, MagicMock())

        guest_mock.assert_awaited_once()
        blacklist_mock.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_guest_bot_handled_before_blacklist(self, bot_instance):
        update = MagicMock(spec=Update)
        update.message = _guest_reply_message()

        with patch.object(
            bot_instance.guest_bot_handler, "handle", new_callable=AsyncMock, return_value=True
        ) as guest_mock:
            with patch.object(
                bot_instance.blacklist_handler, "check_blacklist", new_callable=AsyncMock
            ) as blacklist_mock:
                await bot_instance._handle_message(update, MagicMock())

        guest_mock.assert_awaited_once()
        blacklist_mock.assert_not_awaited()
